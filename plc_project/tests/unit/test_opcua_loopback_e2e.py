"""Real asyncua.Server loopback end-to-end tests for read-only OPC UA debugging."""
from __future__ import annotations

import asyncio
import copy
import socket
from typing import Any

import pytest
import yaml
from asyncua import Server, ua

from gateway.app.routers import runtime_debug as runtime_router
from gateway.app.services.plc import opcua_monitor as ua_mon
from gateway.app.services.plc import runtime_debug as runtime
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.spec import Workspace
from tests.unit.test_af_station_types import _files


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _default_ua_value(var_meta: dict[str, Any]) -> tuple[Any, ua.VariantType]:
    t = str(var_meta.get("type") or "Bool")
    if t == "Bool":
        return False, ua.VariantType.Boolean
    if t in ("Int", "DInt", "Byte", "Word"):
        return 0, ua.VariantType.Int32
    if t in ("Real", "LReal"):
        return 0.0, ua.VariantType.Float
    if t == "Time":
        return 0, ua.VariantType.Int32
    return "", ua.VariantType.String


def _compiled_map(endpoint: str) -> dict[str, Any]:
    files = _files()
    cell = yaml.safe_load(files["cell.yaml"])
    cell.setdefault("profile",{})["monitor_endpoint"] = endpoint
    files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True)
    t01 = yaml.safe_load(files["stations/T01.yaml"])
    t01["instances"][0]["location"] = "A区夹具位"
    t01["instances"][0]["devices"] = {"Cyl": {"device_id": "ST01-YV01", "location": "A区左侧气缸"}}
    t01["instances"][1]["location"] = "B区夹具位"
    t01["instances"][1]["devices"] = {"Cyl": {"device_id": "ST02-YV01", "location": "B区右侧气缸"}}
    files["stations/T01.yaml"] = yaml.safe_dump(t01, allow_unicode=True, sort_keys=False)
    res = compile_workspace(Workspace.from_files(files))
    return copy.deepcopy(res.monitor_map)


@pytest.mark.asyncio
async def test_opcua_loopback_live_status_blocking_fault_and_keepalive(monkeypatch: pytest.MonkeyPatch) -> None:
    port = _free_port()
    endpoint = f"opc.tcp://127.0.0.1:{port}/freeopcua/server/"
    table = _compiled_map(endpoint)
    table["build"] = {"project_id":"loopback_proj","job_id":"frozen","spec_hash":"versionA"}

    server = Server()
    await server.init()
    server.set_endpoint(endpoint)
    server.set_server_name("SIMATIC S7-1500 Loopback")
    # 故意先注册 decoy namespace (ns=2)，验证客户端按 simatic-s7-opcua 选中 ns=3
    await server.register_namespace("urn:SIMATIC.S7-1500.OPC-UAServer:decoy")
    s7_ns = await server.register_namespace("http://www.siemens.com/simatic-s7-opcua")
    assert s7_ns == 3

    objects = server.nodes.objects
    ua_nodes: dict[str, Any] = {}
    for var_key, meta in table["variables"].items():
        s7_id = ua_mon.to_s7_node_id(var_key)
        init_val, vtype = _default_ua_value(meta)
        node = await objects.add_variable(
            ua.NodeId(s7_id, s7_ns),
            var_key,
            init_val,
            varianttype=vtype,
        )
        await node.set_writable()
        ua_nodes[var_key] = node

    # 初始化各工站实时状态：ST00 运行在 10（等待 ST01.Extend_Done），ST01 阻塞在 Cyl.AtA，ST02 触发 12 步保护气缸超时报警
    st00 = next(s for s in table["stations"] if s["id"] == "ST00")
    st01 = next(s for s in table["stations"] if s["id"] == "ST01")
    st02 = next(s for s in table["stations"] if s["id"] == "ST02")

    await ua_nodes[st00["sequence"]["step"]].write_value(ua.Variant(10, ua.VariantType.Int32))
    await ua_nodes[st00["sequence"]["stepState"]].write_value(ua.Variant(1, ua.VariantType.Int32))
    await ua_nodes[st00["unitState"]["mode"]].write_value(ua.Variant(1, ua.VariantType.Int32))
    await ua_nodes[st00["unitState"]["state"]].write_value(ua.Variant(6, ua.VariantType.Int32))

    await ua_nodes[st01["sequence"]["step"]].write_value(ua.Variant(10, ua.VariantType.Int32))
    await ua_nodes[st01["sequence"]["stepState"]].write_value(ua.Variant(1, ua.VariantType.Int32))
    await ua_nodes[st01["unitState"]["mode"]].write_value(ua.Variant(1, ua.VariantType.Int32))
    await ua_nodes[st01["unitState"]["state"]].write_value(ua.Variant(6, ua.VariantType.Int32))

    # ST02 报警定位：找 ST02 alarmTable 中关于保护气缸的条目
    st02_alarm = st02["alarmTable"][0]
    await ua_nodes[st02["sequence"]["step"]].write_value(ua.Variant(999, ua.VariantType.Int32))
    await ua_nodes[st02["sequence"]["stepState"]].write_value(ua.Variant(2, ua.VariantType.Int32))
    await ua_nodes[st02["diag"]["fault"]].write_value(ua.Variant(True, ua.VariantType.Boolean))
    await ua_nodes[st02["report"]["alarmActive"]].write_value(ua.Variant(True, ua.VariantType.Boolean))
    await ua_nodes[st02["alarms"]["active"]].write_value(ua.Variant(True, ua.VariantType.Boolean))
    await ua_nodes[st02["alarms"]["station"]].write_value(ua.Variant(int(st02_alarm["stationNo"]), ua.VariantType.Int32))
    await ua_nodes[st02["alarms"]["component"]].write_value(ua.Variant(int(st02_alarm["componentNo"]), ua.VariantType.Int32))
    await ua_nodes[st02["alarms"]["problem"]].write_value(ua.Variant(int(st02_alarm["problemNo"]), ua.VariantType.Int32))

    monkeypatch.setattr(runtime, "monitor_map", lambda pid,job: copy.deepcopy(table))
    identity = table["identity"]
    await ua_nodes[identity["key"]].write_value(ua.Variant(identity["expected"],ua.VariantType.String))

    async with server:
        try:
            conn = await runtime.connect("loopback_proj", endpoint, namespace=1, interval_ms=500, job_id="frozen")
            assert conn["ok"] is True
            assert conn["namespace"] == 3
            assert conn["subscription"]["mode"] == "subscription"

            # 等超过 2.3s 验证 _keep_alive 首轮检查不会自杀或断开
            await asyncio.sleep(1)
            assert not runtime.snapshot()["stations"]
            await ua_nodes[identity["heartbeat"]].write_value(ua.Variant(1,ua.VariantType.Int32))
            await asyncio.sleep(1.4)
            st = runtime.status()
            assert st["connected"] is True
            assert st["lastError"] is None

            snap = runtime.snapshot()
            assert snap["ok"] is True
            assert snap["connected"] is True
            assert snap["verification"]["verified"] and snap["timeline"]
            by_id = {item["id"]: item for item in snap["stations"]}

            # ST00 逻辑调度工站：阻塞于握手回执变量
            assert by_id["ST00"]["step"]["number"] == 10
            assert by_id["ST00"]["blocked"] is True
            assert by_id["ST00"]["blockedBy"][0]["expected"] == "TRUE"
            assert by_id["ST00"]["blockedBy"][0]["provider"]["station"] == "ST01"
            assert any("Extend_Done" in event["summary"] for event in snap["timeline"])

            # ST01 物理工站：步 10 阻塞于 Cyl.AtA，且携带 ST01-YV01 / A区左侧气缸 定位信息
            assert by_id["ST01"]["step"]["number"] == 10
            assert by_id["ST01"]["blocked"] is True
            assert by_id["ST01"]["blockedBy"][0]["deviceId"] == "ST01-YV01"
            assert by_id["ST01"]["blockedBy"][0]["location"] == "A区左侧气缸"
            assert by_id["ST01"]["blockedBy"][0]["expected"] == "TRUE"

            # ST02 物理工站：故障精确定位到 ST02-YV01 @ B区右侧气缸
            resolved = by_id["ST02"]["resolvedAlarm"]
            assert resolved is not None
            assert resolved["active"] is True
            assert resolved["deviceId"] == "ST02-YV01"
            assert resolved["physicalLocation"] == "B区右侧气缸"
            assert "ST02-YV01 @ B区右侧气缸" in resolved["summary"]

            # 订阅推送变更测试：将 ST01 的 Cyl.AtA 置 TRUE，等待推送后 ST01 解除阻塞
            at_a_key = st01["devices"]["Cyl"]["instances"][0]["io"]["i_bAtA"]
            sig_var = table["signals"][at_a_key]["variable"]
            # monitor_map 步 10 等待的是 ControlNodes 中的传感器/状态变量（在 blockedBy 里）
            blocker_key = by_id["ST01"]["blockedBy"][0]["variable"]
            await ua_nodes[blocker_key].write_value(ua.Variant(True, ua.VariantType.Boolean))
            await ua_nodes[sig_var].write_value(ua.Variant(True, ua.VariantType.Boolean))
            await asyncio.sleep(0.8)
            snap_after = runtime.snapshot()
            st01_after = next(s for s in snap_after["stations"] if s["id"] == "ST01")
            assert st01_after["blocked"] is False
        finally:
            await runtime.disconnect()


def test_runtime_router_exposes_no_variable_write_or_force_endpoints() -> None:
    paths = [getattr(route, "path", "") for route in runtime_router.router.routes]
    forbidden_tokens = ("write", "force", "set-value", "poke", "override")
    for path in paths:
        lower = path.lower()
        for token in forbidden_tokens:
            assert token not in lower, f"forbidden write endpoint exposed: {path}"
