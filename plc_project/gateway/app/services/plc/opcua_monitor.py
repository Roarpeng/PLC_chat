"""OPC UA 监控会话（只读）。

调试闭环的监控通道：连到 CPU 的 OPC UA 服务器，按映射表里的符号路径批量读取和订阅变量。
只读：这里没有任何写节点、方法调用的入口，运行状态永远只看不改。

asyncua 按需导入：没装 ``runtime`` extra 时 connect() 报 OpcUaUnavailable，其余接口不受影响。
接口形态按 asyncua 2.1（read_attributes / create_subscription / subscribe_data_change）。
"""

from __future__ import annotations

import asyncio
import logging
from time import monotonic
import re
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("researchos.gateway.opcua")

#: CPU 的最短发布间隔默认 1000 ms；比它更短的订阅请求会被服务器抬高。
DEFAULT_INTERVAL_MS = 1000
#: 一次 read 服务请求的节点数上限。
CHUNK = 200


class OpcUaUnavailable(RuntimeError):
    """asyncua 没有安装。"""


@dataclass
class Value:
    value: Any = None
    good: bool = False
    timestamp: str = ""
    received: float = field(default_factory=monotonic)


_SEGMENT_QUOTE_RE = re.compile(r'^(?:"([^"]+)"|([A-Za-z_]\w*))(\[[^\]]+\])?$')


def to_s7_node_id(path: str) -> str:
    """将 SCL 风格路径（\"IoImage\".In.Part / \"DB\".Dock[1].commands.Open）转为 S7-1500 OPC UA 规范引号路径。"""
    text = path.strip()
    if not text:
        return text
    parts = text.split(".")
    quoted: list[str] = []
    for part in parts:
        m = _SEGMENT_QUOTE_RE.fullmatch(part.strip())
        if not m:
            return text
        ident = m.group(1) or m.group(2)
        suffix = m.group(3) or ""
        quoted.append(f'"{ident}"{suffix}')
    return ".".join(quoted)


def _library() -> tuple[Any, Any]:
    try:
        from asyncua import Client, ua
    except ImportError as exc:  # pragma: no cover - 取决于环境
        raise OpcUaUnavailable("asyncua is not installed; install the 'runtime' extra") from exc
    return Client, ua


def _data_value(result: Any) -> Value:
    """read_attributes 的一个结果 → Value；坏质量或异常都算没有数据。"""
    if isinstance(result, Exception):
        return Value()
    status = getattr(result, "StatusCode", None)
    good = status is None or bool(getattr(status, "is_good", lambda: True)())
    variant = getattr(result, "Value", None)
    stamp = getattr(result, "SourceTimestamp", None)
    return Value(
        value=getattr(variant, "Value", variant),
        good=good,
        timestamp=stamp.isoformat() if stamp else "",
    )


@dataclass
class OpcUaSession:
    """到一个 PLC 的一条 OPC UA 会话。"""

    endpoint: str
    namespace: int = 3
    username: str = ""
    password: str = ""
    interval_ms: int = DEFAULT_INTERVAL_MS
    connected: bool = False
    server: dict[str, Any] = field(default_factory=dict)
    last_error: str = ""
    mode: str = ""
    latest: dict[str, Value] = field(default_factory=dict)
    generation: int = 0
    _client: Any = None
    _subscription: Any = None
    _paths: list[str] = field(default_factory=list)
    _wire_to_key: dict[str, str] = field(default_factory=dict)
    _key_to_wire: dict[str, str] = field(default_factory=dict)
    _poll_task: asyncio.Task[None] | None = None
    _keep_alive_task: asyncio.Task[None] | None = None
    _closed: bool = True

    def node_id(self, path: str, *, wire: str | None = None) -> str:
        target = wire if wire is not None else self._key_to_wire.get(path, to_s7_node_id(path))
        return f"ns={self.namespace};s={target}"

    def _register_wire(self, key: str, wire: str) -> None:
        self._key_to_wire[key] = wire
        self._wire_to_key[wire] = key
        self._wire_to_key[key] = key

    def _nodes(self, paths: list[str], *, raw: bool = False) -> list[Any]:
        nodes: list[Any] = []
        for path in paths:
            wire = path if raw else to_s7_node_id(path)
            self._register_wire(path, wire)
            nodes.append(self._client.get_node(self.node_id(path, wire=wire)))
        return nodes

    async def connect(self) -> dict[str, Any]:
        client_cls, ua = _library()
        self._closed = False
        client = client_cls(url=self.endpoint, timeout=8)
        if self.username:
            client.set_user(self.username)
            client.set_password(self.password)
        await client.connect()
        self._client = client
        self.namespace = await self._resolve_namespace(client, ua)
        info: dict[str, Any] = {"namespace": self.namespace}
        try:
            info["name"] = str(await client.get_node(ua.ObjectIds.Server_ServerStatus_BuildInfo_ProductName).read_value())
        except Exception as exc:  # noqa: BLE001 - 服务器名只是提示，读不到不影响监控
            info["warning"] = str(exc)[:200]
        self.server = info
        self.latest.clear()
        self.generation += 1
        self.connected = True
        self.last_error = ""
        if self._keep_alive_task is None or self._keep_alive_task.done():
            self._keep_alive_task = asyncio.create_task(self._keep_alive())
        return {"connected": True, "endpoint": self.endpoint, **info}

    async def _resolve_namespace(self, client: Any, ua: Any) -> int:
        """符号节点所在的命名空间：优先匹配 simatic-s7-opcua（S7-1500 标准为 ns=3），避免误中 ns=1。"""
        try:
            uris = await client.get_node(ua.ObjectIds.Server_NamespaceArray).read_value()
            names = [str(uri).lower() for uri in uris]
        except Exception:  # noqa: BLE001
            return self.namespace
        for index, name in enumerate(names):
            if "simatic-s7-opcua" in name:
                return index
        for index, name in enumerate(names):
            if index > 1 and ("s7-1500" in name or "s71200" in name or "s7-1200" in name):
                return index
        return self.namespace if self.namespace < len(names) else min(3, max(len(names) - 1, 0))

    async def _disconnect_client(self) -> None:
        """仅清理订阅与底层连接，不取消保活任务自身。"""
        await self._drop_subscription()
        try:
            if self._client is not None:
                await self._client.disconnect()
        except Exception as exc:  # noqa: BLE001 - 关闭阶段的断开失败没有补救动作，记日志即可
            logger.debug("OPC UA disconnect ignored: %s", exc)
        self._client = None
        self.connected = False

    async def close(self) -> None:
        self._closed = True
        for task in (self._poll_task, self._keep_alive_task):
            if task is not None and not task.done():
                task.cancel()
        self._poll_task = self._keep_alive_task = None
        await self._disconnect_client()

    async def _drop_subscription(self) -> None:
        try:
            if self._subscription is not None:
                await self._subscription.delete()
        except Exception as exc:  # noqa: BLE001 - 会话可能已经断了，订阅随之失效
            logger.debug("OPC UA subscription delete ignored: %s", exc)
        self._subscription = None

    async def read(self, paths: list[str]) -> dict[str, Value]:
        """一次性读取；整批失败时逐个读，遇到 BadNodeIdUnknown 自动尝试未加引号路径。"""
        if not self.connected or self._client is None:
            raise ConnectionError("OPC UA session is not connected")
        _, ua = _library()
        wanted = list(dict.fromkeys(paths))
        out: dict[str, Value] = {}
        for start in range(0, len(wanted), CHUNK):
            chunk = wanted[start:start + CHUNK]
            try:
                results: list[Any] = await self._client.read_attributes(self._nodes(chunk), ua.AttributeIds.Value)
            except Exception:  # noqa: BLE001
                results = []
                for path in chunk:
                    try:
                        res = (await self._client.read_attributes(self._nodes([path]), ua.AttributeIds.Value))[0]
                    except Exception as inner:  # noqa: BLE001
                        res = inner
                    val = _data_value(res)
                    if not val.good and to_s7_node_id(path) != path:
                        try:
                            raw_res = (await self._client.read_attributes(self._nodes([path], raw=True), ua.AttributeIds.Value))[0]
                            raw_val = _data_value(raw_res)
                            if raw_val.good:
                                self._register_wire(path, path)
                                res = raw_res
                        except Exception:  # noqa: BLE001
                            pass
                    results.append(res)
            out.update(zip(chunk, (_data_value(result) for result in results), strict=True))
        self.latest.update(out)
        return out

    async def subscribe(self, paths: list[str]) -> dict[str, Any]:
        """订阅一批变量的数据变化；订阅不可用时退回定时读取。"""
        if not self.connected or self._client is None:
            raise ConnectionError("OPC UA session is not connected")
        self._paths = list(dict.fromkeys(paths))
        await self._drop_subscription()
        self.mode = "polling"
        try:
            _library()
            self._subscription = await self._client.create_subscription(self.interval_ms, _ChangeHandler(self))
            handles = await self._subscription.subscribe_data_change(self._nodes(self._paths))
            rejected = [handle for handle in (handles if isinstance(handles, list) else [handles])
                        if not isinstance(handle, int)]
            self.mode = "subscription"
            if rejected:
                logger.warning("OPC UA rejected %s monitored items", len(rejected))
        except Exception as exc:  # noqa: BLE001
            logger.warning("OPC UA subscription failed, polling instead: %s", exc)
            self.last_error = str(exc)[:300]
            await self._drop_subscription()
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_loop())
        # 立刻读一遍，订阅推送之前界面就有数据。
        try:
            await self.read(self._paths)
        except Exception as exc:  # noqa: BLE001
            self.last_error = str(exc)[:300]
        return {"mode": self.mode, "variables": len(self._paths), "intervalMs": self.interval_ms}

    async def _poll_loop(self) -> None:
        """订阅模式下做低频兜底读取（补漏、刷新质量）；轮询模式下就是主通道。"""
        period = max(self.interval_ms, 1000) / 1000 * (5 if self.mode == "subscription" else 1)
        while not self._closed:
            try:
                await asyncio.sleep(period)
                if self._paths and self.connected:
                    await self.read(self._paths)
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)[:300]

    async def _keep_alive(self) -> None:
        """断线后按 2 s → 30 s 退避重连并恢复订阅。"""
        delay = 2.0
        while not self._closed:
            await asyncio.sleep(delay)
            if self._closed:
                return
            try:
                _, ua = _library()
                if self._client is None:
                    raise ConnectionError("OPC UA client disconnected")
                await self._client.get_node(ua.ObjectIds.Server_ServerStatus_State).read_value()
                delay = 2.0
            except asyncio.CancelledError:
                return
            except Exception as exc:  # noqa: BLE001
                self.connected = False
                self.latest.clear()
                self.last_error = str(exc)[:300]
                delay = min(delay * 2, 30.0)
                try:
                    await self._disconnect_client()
                    await self.connect()
                    if self._paths:
                        await self.subscribe(self._paths)
                except Exception as inner:  # noqa: BLE001
                    self.connected = False
                    self.last_error = str(inner)[:300]

    def values(self) -> dict[str, Any]:
        now = monotonic()
        # Subscriptions report changes only. A complete poll refreshes unchanged values every five periods.
        ttl = 7 * max(1, self.interval_ms / 1000)
        return {path: item.value for path, item in self.latest.items() if item.good and now - item.received <= ttl}

    def status(self) -> dict[str, Any]:
        return {
            "connected": self.connected, "endpoint": self.endpoint, "mode": self.mode,
            "server": self.server, "variables": len(self._paths), "lastError": self.last_error or None,
        }


class _ChangeHandler:
    """订阅回调：按节点符号路径记下最新值（data.monitored_item 是带质量和时间戳的 DataValue）。"""

    def __init__(self, session: OpcUaSession) -> None:
        self.session = session
        self.generation = session.generation

    async def datachange_notification(self, node: Any, value: Any, data: Any) -> None:
        if self.generation != self.session.generation or not self.session.connected:
            return
        raw_id = str(getattr(getattr(node, "nodeid", None), "Identifier", ""))
        path = self.session._wire_to_key.get(raw_id, raw_id)
        notification = getattr(data, "monitored_item", None)
        data_value = getattr(notification, "Value", notification)
        stamp = getattr(data_value, "SourceTimestamp", None)
        status = getattr(data_value, "StatusCode", None)
        self.session.latest[path] = Value(
            value=value,
            good=status is None or bool(getattr(status, "is_good", lambda: True)()),
            timestamp=stamp.isoformat() if stamp else "",
        )
