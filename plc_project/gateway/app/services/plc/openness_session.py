"""Client for resident TiaOpenness.Server ``serve`` mode + one-shot fallback.

Environment:
  RESEARCHOS_TIA_SESSION_URL   default http://127.0.0.1:8791
  RESEARCHOS_TIA_SESSION_TOKEN optional bearer token
  RESEARCHOS_TIA_SESSION=0     resident session is not used automatically (compile / writeback go one-shot)
  RESEARCHOS_TIA_RUNTIME=0     debug loop off (simulation, download, OPC UA monitoring)

调试闭环（仿真、下载、在线监控）没有一次性 CLI 替代：仿真实例随注册它的进程退出而消失，
下载要在打开着的工程上做。所以它按需拉起常驻会话，不受 RESEARCHOS_TIA_SESSION=0 约束，
但用完即关工程（/close），不把工程锁留给后续的一次性 CLI。
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

_lock = threading.RLock()
_operation_lock = threading.RLock()
_session_proc: subprocess.Popen[str] | None = None


def openness_operation_lock() -> threading.RLock:
    """Global reentrant lock serializing TIA Openness / PLCSIM session operations."""
    return _operation_lock

_DEFAULT_SESSION_URL = "http://127.0.0.1:8791"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def session_enabled() -> bool:
    return os.getenv("RESEARCHOS_TIA_SESSION", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def runtime_debug_enabled() -> bool:
    """调试闭环总开关：关掉后仿真、下载、监控接口一律明确拒绝，不会去拉起常驻会话。"""
    return os.getenv("RESEARCHOS_TIA_RUNTIME", "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _validated_worker_url() -> str:
    """校验后的会话/worker 基址（SSRF 收口，_post/_get 统一取用）。

    scheme 限 http/https 且必须带主机名；默认基址必须 loopback——
    非 loopback 主机仅当操作者通过 RESEARCHOS_TIA_SESSION_URL 显式配置时
    放行（本机/局域网 openness worker 是合法拓扑，不硬禁私网）。
    不符抛 ValueError（调用方按「会话不可达 → 一次性 CLI 回退」降级）。
    """
    from urllib.parse import urlparse

    explicit = os.getenv("RESEARCHOS_TIA_SESSION_URL", "").strip()
    url = (explicit or _DEFAULT_SESSION_URL).rstrip("/")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError(f"会话基址非法（需 http(s)://host[:port]）: {url!r}")
    if not explicit and host not in _LOOPBACK_HOSTS:
        raise ValueError(f"会话基址必须指向 loopback 主机: {url!r}")
    return url


def session_base_url() -> str:
    return _validated_worker_url()


def session_token() -> str:
    return os.getenv("RESEARCHOS_TIA_SESSION_TOKEN", "").strip()


def _headers() -> dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "application/json"}
    tok = session_token()
    if tok:
        h["Authorization"] = f"Bearer {tok}"
    return h


def _post(path: str, body: dict[str, Any], timeout_s: float = 120.0) -> dict[str, Any]:
    import urllib.error
    import urllib.request

    try:
        base = _validated_worker_url()
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "unreachable": True}
    req = urllib.request.Request(
        f"{base}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers=_headers(),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            payload = {"ok": False, "error": raw or str(exc)}
        if isinstance(payload, dict):
            payload.setdefault("ok", False)
            return payload
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "unreachable": True}
    try:
        data = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return {"ok": False, "error": raw}
    return data if isinstance(data, dict) else {"ok": False, "error": "invalid json"}


def _get(path: str, timeout_s: float = 10.0) -> dict[str, Any]:
    import urllib.request

    try:
        base = _validated_worker_url()
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "unreachable": True}
    req = urllib.request.Request(
        f"{base}{path}",
        headers=_headers(),
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw else {}
        return data if isinstance(data, dict) else {"ok": False}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc), "unreachable": True}


def health() -> dict[str, Any]:
    return _get("/health")


def _find_server_exe() -> Path | None:
    from agents.plc.tia.openness_cli import find_openness_exe, openness_server_project

    exe = find_openness_exe()
    if exe and exe.is_file():
        return exe
    csproj = openness_server_project()
    hint = csproj.parent / "bin" / "Release" / "net481" / "TiaOpenness.Server.exe"
    return hint if hint.is_file() else None


def ensure_session_running(*, required: bool = False) -> bool:
    """Start resident serve process if not reachable. Returns True if healthy.

    ``required=True``：调用方只有常驻会话这一条路（调试闭环），所以不看 RESEARCHOS_TIA_SESSION——
    那个开关管的是"编译/写回要不要自动走会话"，关掉它意味着回退一次性 CLI，而调试闭环没有替代路径。
    RESEARCHOS_TIA_RUNTIME=0 仍然整体关闭调试闭环。
    """
    if required and not runtime_debug_enabled():
        return False
    if not session_enabled() and not required:
        return False
    h = health()
    if h.get("ok") or h.get("status") == "ok":
        return True
    exe = _find_server_exe()
    if exe is None:
        return False
    global _session_proc
    with _lock:
        h_inner = health()
        if h_inner.get("ok") or h_inner.get("status") == "ok":
            return True
        if _session_proc is None or _session_proc.poll() is not None:
            port = "8791"
            try:
                from urllib.parse import urlparse

                port = str(urlparse(session_base_url()).port or 8791)
            except Exception:  # noqa: BLE001
                pass
            args = [str(exe), "serve", "--host", "127.0.0.1", "--port", port]
            tok = session_token()
            if tok:
                args.extend(["--token", tok])
            _session_proc = subprocess.Popen(
                args,
                cwd=str(exe.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                text=True,
            )
        for _ in range(40):
            time.sleep(0.25)
            h3 = health()
            if h3.get("ok") or h3.get("status") == "ok":
                return True
            if _session_proc is not None and _session_proc.poll() is not None:
                return False
        return False


def stop_session() -> None:
    """Terminate the resident TiaOpenness.Server process if started by this gateway."""
    global _session_proc
    with _lock:
        proc = _session_proc
        _session_proc = None
    if proc is None:
        return
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5.0)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass


def ensure_project_open(project_path: str, *, plc_name: str = "", required: bool = False) -> dict[str, Any]:
    # required=True：调用方只有常驻会话这一条路（调试闭环），不看“自动走会话”的开关。
    if not ensure_session_running(required=required):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post(
        "/open",
        {"project": project_path, "plc": plc_name},
        timeout_s=300.0,
    )


def compile_plc(
    project_path: str = "",
    *,
    plc_name: str = "",
    blocks: list[str] | str | None = None,
    required: bool = False,
) -> dict[str, Any]:
    if not ensure_session_running(required=required):
        return {"ok": False, "fallback": True}
    body: dict[str, Any] = {"project": project_path, "plc": plc_name}
    if blocks:
        body["blocks"] = "|".join(blocks) if isinstance(blocks, list) else str(blocks)
    return _post("/compile-plc", body, timeout_s=300.0)


def compile_hmi(project_path: str = "", *, hmi_name: str = "") -> dict[str, Any]:
    if not ensure_session_running():
        return {"ok": False, "fallback": True}
    return _post("/compile-hmi", {"project": project_path, "hmi": hmi_name}, timeout_s=600.0)


def save_project(project_path: str = "") -> dict[str, Any]:
    if not ensure_session_running():
        return {"ok": False, "fallback": True}
    return _post("/save", {"project": project_path}, timeout_s=120.0)


def generate_from_source(
    project_path: str,
    scl_path: str,
    *,
    plc_name: str = "",
    software_unit: str = "",
) -> dict[str, Any]:
    if not ensure_session_running():
        return {"ok": False, "fallback": True}
    body: dict[str, Any] = {"project": project_path, "scl": scl_path, "plc": plc_name}
    if software_unit:
        body["unit"] = software_unit
    return _post(
        "/generate-from-source",
        body,
        timeout_s=300.0,
    )


def import_xml(
    project_path: str,
    xml_path: str,
    *,
    kind: str = "auto",
    hmi_name: str = "",
    software_unit: str = "",
) -> dict[str, Any]:
    if not ensure_session_running():
        return {"ok": False, "fallback": True}
    body: dict[str, Any] = {"project": project_path, "xml": xml_path, "kind": kind, "hmi": hmi_name}
    if software_unit:
        body["unit"] = software_unit
    return _post(
        "/import-xml",
        body,
        timeout_s=300.0,
    )


def fast_writeback(body: dict[str, Any], timeout_s: float = 300.0) -> dict[str, Any]:
    """向常驻服务 POST 发送 /fast-writeback 请求。

    入参需满足 FastWritebackRequest 契约（scl_path, interfaceChanged,
    hasUdtOrGlobalDbChange, blockNames, 等）。
    """
    if not ensure_session_running():
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    payload = dict(body)
    if "scl_path" in payload and "scl" not in payload:
        payload["scl"] = payload["scl_path"]
    if "project_path" in payload and "project" not in payload:
        payload["project"] = payload["project_path"]
    if "software_unit" in payload and "unit" not in payload:
        payload["unit"] = payload["software_unit"]

    resp = _post("/fast-writeback", payload, timeout_s=timeout_s)
    if isinstance(resp, dict):
        if "success" in resp and "ok" not in resp:
            resp["ok"] = bool(resp.get("success"))
        elif "ok" in resp and "success" not in resp:
            resp["success"] = bool(resp.get("ok"))
    return resp


# ---------------------------------------------------------------- 调试闭环：仿真 / 下载 / 在线
# 常驻 serve 进程同时持有 PLCSIM Advanced 实例（实例随注册它的进程退出而消失），
# 所以这些调用和写回、编译走同一个会话。


def plc_sim_status() -> dict[str, Any]:
    """仿真器状态：网络模式、网卡与建议地址、持有的实例、环境诊断。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post("/plcsim/status", {}, timeout_s=60.0)


def plc_sim_start(
    *,
    name: str = "af_plcsim",
    article: str = "",
    network_mode: str = "TCPIPSingleAdapter",
    adapter: str = "",
) -> dict[str, Any]:
    """启动仿真实例。

    默认 TCP/IP 单适配器的本机绑定：TIA 只在 PLCSIM 虚拟网卡上搜得到实例，而且不需要管理员。
    adapter 只在多适配器模式下有意义，留空由桥接自动挑最“本地”的网卡。
    """
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    body: dict[str, Any] = {"name": name, "networkMode": network_mode}
    if article:
        body["article"] = article
    if adapter:
        body["adapter"] = adapter
    return _post("/plcsim/start", body, timeout_s=180.0)


def plc_sim_operate(action: str, *, ip: str = "", mask: str = "", gateway: str = "") -> dict[str, Any]:
    """run / stop / memoryReset / powerOff / unregister / ipSuite。只有只读与运行控制，不含写变量。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post("/plcsim/operate", {"action": action, "ip": ip, "mask": mask, "gateway": gateway}, timeout_s=60.0)


def plc_sim_read(tag: str, *, data_type: str = "") -> dict[str, Any]:
    """经 PLCSIM API 只读一个标签（仿真专用的备用监控通道；主通道是 OPC UA）。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    body: dict[str, Any] = {"tag": tag}
    if data_type:
        body["dataType"] = data_type
    return _post("/plcsim/read", body, timeout_s=30.0)


def online_config(project_path: str = "", *, plc_name: str = "") -> dict[str, Any]:
    """下载对话框的接口树：PG/PC 接口 → 目标接口 → 地址。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post("/online/config", {"project": project_path, "plc": plc_name}, timeout_s=120.0)


def online_scan(project_path: str = "", *, plc_name: str = "") -> dict[str, Any]:
    """逐个 PC 接口搜索可达设备（每个接口约 5 s）。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post("/online/scan", {"project": project_path, "plc": plc_name}, timeout_s=180.0)


def set_cpu_address(project_path: str, ip: str, mask: str = "", *, plc_name: str = "") -> dict[str, Any]:
    """改写工程里 CPU 的 PROFINET 地址（持久；仿真期间的临时替换走 download 的 simulation_address）。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post(
        "/online/cpu-address",
        {"project": project_path, "plc": plc_name, "ip": ip, "mask": mask},
        timeout_s=120.0,
    )


def set_opc_ua(project_path: str, enable: bool, *, plc_name: str = "") -> dict[str, Any]:
    """打开/关闭 CPU 的 OPC UA 服务器（打开时已购许可对齐到所需许可；之后需硬件编译）。"""
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    return _post(
        "/online/opc-ua",
        {"project": project_path, "plc": plc_name, "enable": bool(enable)},
        timeout_s=120.0,
    )


def download(
    project_path: str,
    *,
    target: str = "plcsim",
    confirm: bool = False,
    plc_name: str = "",
    pc_interface: str = "",
    target_interface: str = "",
    target_address: str = "",
    simulation_address: dict[str, str] | None = None,
    enable_opc_ua: bool | None = None,
    compile_hardware: bool | None = None,
) -> dict[str, Any]:
    """下载到仿真（plcsim）或真机（device）。

    下载必须由人触发：只有界面上的显式动作才应把 confirm 置真，AI 侧不得代调。
    simulation_address 只在本次下载期间替换 CPU 地址，结束后由桥接恢复原地址。
    """
    if not ensure_session_running(required=True):
        return {"ok": False, "fallback": True, "error": "session unavailable"}
    body: dict[str, Any] = {
        "project": project_path,
        "plc": plc_name,
        "target": target,
        "confirm": bool(confirm),
    }
    if pc_interface:
        body["pcInterface"] = pc_interface
    if target_interface:
        body["targetInterface"] = target_interface
    if target_address:
        body["targetAddress"] = target_address
    if simulation_address:
        body["simulationAddress"] = simulation_address
    if enable_opc_ua is not None:
        body["enableOpcUa"] = bool(enable_opc_ua)
    if compile_hardware is not None:
        body["compileHardware"] = bool(compile_hardware)
    return _post("/online/download", body, timeout_s=600.0)


def close_project() -> dict[str, Any]:
    """关掉会话里打开的工程，释放 .apXX 锁。仿真实例不受影响——它属于进程，不属于工程。"""
    return _post("/close", {}, timeout_s=120.0)
