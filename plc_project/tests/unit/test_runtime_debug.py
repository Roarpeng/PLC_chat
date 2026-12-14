"""Debug-loop pure logic: monitor expression evaluation and blueprint state computation.

表达式求值与蓝图状态计算都不碰网络和 PLC，用固定输入验证语义：
未知值不当成假、阻塞定位给出具体变量、下载必须显式确认。
"""
from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from gateway.app.services.plc import openness_session as session
from gateway.app.services.plc import runtime_debug as runtime
from gateway.app.services.plc import runtime_expressions as rex


def test_time_literals_parse_to_milliseconds() -> None:
    assert rex.parse_time_ms("T#0ms") == 0
    assert rex.parse_time_ms("T#500ms") == 500
    assert rex.parse_time_ms("T#2s") == 2000
    assert rex.parse_time_ms("T#1m30s") == 90000
    assert rex.parse_time_ms("T#1h") == 3600000
    assert rex.parse_time_ms("T#1D2h") == 93600000
    assert rex.parse_time_ms("500") is None


def test_boolean_operators_treat_unknown_like_scl_short_circuit() -> None:
    values = {"a": True, "b": False}
    assert rex.evaluate(("var", "a"), values) is True
    assert rex.evaluate(("var", "missing"), values) is None
    assert rex.evaluate(("bin", "AND", ("var", "b"), ("var", "missing")), values) is False
    assert rex.evaluate(("bin", "AND", ("var", "a"), ("var", "missing")), values) is None
    assert rex.evaluate(("bin", "OR", ("var", "a"), ("var", "missing")), values) is True
    assert rex.evaluate(("bin", "OR", ("var", "b"), ("var", "missing")), values) is None
    assert rex.evaluate(("un", "NOT", ("var", "missing")), values) is None


def test_comparisons_and_integer_division() -> None:
    values = {"n": 7, "tool": 3, "elapsed": dt.timedelta(milliseconds=1500)}
    assert rex.evaluate(("bin", "/", ("var", "n"), ("lit", "2")), values) == 3
    assert rex.evaluate(("bin", "=", ("var", "tool"), ("lit", "3")), values) is True
    assert rex.evaluate(("bin", "<>", ("var", "tool"), ("lit", "3")), values) is False
    assert rex.evaluate(("bin", ">=", ("var", "elapsed"), ("lit", "T#1500ms")), values) is True
    assert rex.evaluate(("bin", ">=", ("var", "elapsed"), ("lit", "T#2s")), values) is False


def test_pick_selects_the_variable_named_by_a_runtime_index() -> None:
    values = {"dockNo": 2, "d1": False, "d2": True}
    node = ("pick", ("var", "dockNo"), {"1": ("var", "d1"), "2": ("var", "d2"), "3": ("var", "missing")})
    assert rex.evaluate(node, values) is True
    assert rex.evaluate(node, {"dockNo": 1, "d1": False}) is False
    assert rex.evaluate(node, {"dockNo": 9, "d1": True}) is None


def test_blocking_lists_the_false_side_of_an_and() -> None:
    values = {"start": True, "ready": False, "part": False}
    node = ("bin", "AND", ("var", "start"), ("bin", "AND", ("var", "ready"), ("var", "part")))
    assert rex.evaluate(node, values) is False
    assert rex.blocking(node, values) == ["ready", "part"]
    assert rex.blocking(("bin", "OR", ("var", "start"), ("var", "ready")), {"start": False, "ready": False}) == ["start", "ready"]


def test_json_value_normalizes_opc_types() -> None:
    assert rex.json_value(dt.timedelta(seconds=1, milliseconds=250)) == 1250
    assert rex.json_value(float("nan")) is None
    assert rex.json_value(1.23456789) == 1.234568
    assert rex.json_value(b"\x01\x02") == "0102"


def _table(station: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema": "af.monitor-map/1",
        "enums": {"mode": {"1": "Production", "3": "Manual"}, "unitState": {"4": "Idle", "6": "Execute"}},
        "stations": [station],
        "variables": {
            "seq.step": {"label": "当前步骤", "type": "Int"},
            "seq.state": {"label": "步骤状态", "type": "Int"},
            "seq.job": {"label": "Job", "type": "Int"},
            "seq.elapsed": {"label": "已过时间", "type": "Time"},
            "seq.wait": {"label": "稳定时间", "type": "Time"},
            "unit.mode": {"label": "模式", "type": "Int"},
            "unit.state": {"label": "状态", "type": "Int"},
            "unit.prev": {"label": "上一状态", "type": "Int"},
            "hmi.name": {"label": "步骤名", "type": "WString"},
            "diag.fault": {"label": "故障", "type": "Bool"},
            "diag.code": {"label": "故障码", "type": "Word"},
            "report.alarm": {"label": "报警", "type": "Bool"},
            "cmd.open": {"label": "Dock.i_bOpen", "type": "Bool"},
            "sig.ready": {"label": "就绪", "type": "Bool"},
            "sig.part": {"label": "有料", "type": "Bool"},
        },
    }


def _station() -> dict[str, Any]:
    wait = ("bin", "AND", ("var", "sig.ready"), ("var", "sig.part"))
    return {
        "id": "S1", "name": "工站", "unit": "U1_S1",
        "sequence": {"step": "seq.step", "stepState": "seq.state", "job": "seq.job", "stepElapsed": "seq.elapsed", "waitElapsed": "seq.wait"},
        "stepName": "hmi.name",
        "unitState": {"mode": "unit.mode", "state": "unit.state", "previousState": "unit.prev"},
        "report": {"alarmActive": "report.alarm"},
        "diag": {"fault": "diag.fault", "blockCode": "diag.code"},
        "alarms": {"active": "report.alarm"},
        "devices": {"Dock": {"instances": [{"commands": {"open": "cmd.open"}}]}},
        "guards": [],
        "steps": [
            {"number": 0, "name": "空闲", "wait": {"condition": ("lit", "TRUE"), "hasNext": False}, "handlers": []},
            {"number": 10, "name": "等待上料", "wait": {"condition": wait, "stable": ("lit", "T#0ms"), "hasNext": True}, "handlers": []},
            {"number": 20, "name": "加工", "wait": {"condition": ("lit", "TRUE"), "hasNext": True}, "handlers": []},
        ],
    }


def test_station_state_reports_blocked_step_with_the_false_variables() -> None:
    values = {"seq.step": 10, "seq.state": 1, "seq.job": 1, "hmi.name": "等待上料", "unit.mode": 1, "unit.state": 6,
              "unit.prev": 4, "sig.ready": True, "sig.part": False, "diag.fault": False, "report.alarm": False,
              "cmd.open": True, "seq.elapsed": dt.timedelta(seconds=3)}
    state = runtime.station_state(_station(), _table(_station()), values, _table(_station())["enums"])
    assert state["blocked"] is True
    assert [item["variable"] for item in state["blockedBy"]] == ["sig.part"]
    assert state["step"] == {"number": 10, "name": "等待上料", "state": 1}
    assert state["mode"] == {"code": 1, "name": "Production"} and state["unitState"] == {"code": 6, "name": "Execute"}
    assert state["stepElapsedMs"] == 3000
    assert state["commands"] == {"cmd.open": True}
    assert [step["current"] for step in state["steps"]] == [False, True, False]
    assert [step["waitSatisfied"] for step in state["steps"]] == [True, False, True]


def test_station_state_is_not_blocked_when_idle_or_without_data() -> None:
    table = _table(_station())
    idle = runtime.station_state(_station(), table, {"seq.step": 10, "seq.state": 0, "sig.ready": False}, table["enums"])
    assert idle["blocked"] is False
    unknown = runtime.station_state(_station(), table, {"seq.step": 10, "seq.state": 1, "sig.ready": True}, table["enums"])
    assert unknown["blocked"] is False
    assert unknown["steps"][1]["waitSatisfied"] is None


@pytest.mark.asyncio
async def test_download_requires_explicit_confirmation() -> None:
    result = await runtime.download("p", "j", target="plcsim")
    assert result["ok"] is False and result["code"] == "confirm_required"


def test_simulation_address_follows_the_mapped_adapter() -> None:
    status = {"heldInstance": {"mappedAdapter": "vEthernet (Default Switch)"},
              "netInterfaces": [{"name": "以太网 2", "suggestedInstanceIp": "169.254.0.200"},
                                {"name": "vEthernet (Default Switch)", "suggestedInstanceIp": "172.26.48.200", "suggestedMask": "255.255.240.0"}]}
    assert runtime.simulation_address(status) == {"ip": "172.26.48.200", "mask": "255.255.240.0"}
    assert runtime.simulation_address({"heldInstance": None}) is None


def test_default_endpoint_falls_back_to_the_last_download_endpoint(monkeypatch) -> None:
    """单适配器（本机绑定）下实例没有映射网卡：端点取最近一次下载返回的，没有就留空让界面要。"""
    monkeypatch.setattr(runtime, "plc_sim_status", lambda: {"ok": True, "heldInstance": None})
    monkeypatch.setattr(runtime, "_last_download_endpoint", "")
    assert runtime.default_endpoint() == ""
    monkeypatch.setattr(runtime, "_last_download_endpoint", "opc.tcp://192.168.0.1:4840")
    assert runtime.default_endpoint() == "opc.tcp://192.168.0.1:4840"
    # 有映射网卡时仍优先用映射网卡子网里的地址。
    monkeypatch.setattr(runtime, "plc_sim_status", lambda: {
        "ok": True, "heldInstance": {"mappedAdapter": "Ethernet1 2"},
        "netInterfaces": [{"name": "Ethernet1 2", "suggestedInstanceIp": "192.168.100.200", "suggestedMask": "255.255.255.0"}]})
    assert runtime.default_endpoint() == "opc.tcp://192.168.100.200:4840"


def test_simulator_start_defaults_to_the_local_single_adapter() -> None:
    """TIA 只在 PLCSIM 虚拟网卡上搜得到实例，这个绑定也不需要管理员——网关和桥接的默认必须一致。"""
    import inspect

    from gateway.app.routers import runtime_debug as router_module

    assert inspect.signature(session.plc_sim_start).parameters["network_mode"].default == "TCPIPSingleAdapter"
    assert router_module.PlcSimStartIn().network_mode == "TCPIPSingleAdapter"


def test_snapshot_without_session_says_so() -> None:
    assert runtime.snapshot()["reason"] == "not_connected"


def test_router_is_registered_and_monitor_is_read_only() -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from gateway.app.routers import runtime_debug as router_module

    app = FastAPI()
    app.include_router(router_module.router)
    with TestClient(app) as client:
        assert client.get("/api/v1/plc/af-runtime/session").json()["data"]["connected"] is False
        assert client.get("/api/v1/plc/af-runtime/snapshot").json()["ok"] is False
        refused = client.post("/api/v1/plc/af-runtime/projects/p/download", json={"job_id": "j", "target": "plcsim"})
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "confirm_required"
    # 只读：路由里没有任何写变量的入口。
    sources = [route.path for route in router_module.router.routes]
    assert not [path for path in sources if "write" in path or "force" in path]


def test_debug_loop_needs_the_resident_session_even_when_automatic_session_is_off(monkeypatch) -> None:
    """RESEARCHOS_TIA_SESSION=0 只管“编译/写回要不要自动走会话”；调试闭环没有一次性替代。"""
    monkeypatch.delenv("RESEARCHOS_TIA_RUNTIME", raising=False)
    monkeypatch.setenv("RESEARCHOS_TIA_SESSION", "0")
    calls: list[str] = []
    monkeypatch.setattr(session, "health", lambda: {"ok": True, "status": "ok"})
    monkeypatch.setattr(session, "_post", lambda path, body, timeout_s=60.0: calls.append(path) or {"ok": True})
    assert session.plc_sim_status()["ok"] is True
    assert calls == ["/plcsim/status"]
    # 一次性路径的调用方仍然受开关约束。
    assert session.compile_plc("x") == {"ok": False, "fallback": True}
    assert calls == ["/plcsim/status"]


def test_runtime_switch_off_disables_the_whole_debug_loop(monkeypatch) -> None:
    monkeypatch.setenv("RESEARCHOS_TIA_RUNTIME", "0")
    monkeypatch.setattr(session, "health", lambda: {"ok": True, "status": "ok"})
    monkeypatch.setattr(session, "_post", lambda *args, **kwargs: pytest.fail("关闭状态下不得调用桥接"))
    plcsim = runtime.bridge_status()["plcsim"]
    assert plcsim["ok"] is False
    assert plcsim["error"]["code"] == "runtime_unavailable"
    assert "RESEARCHOS_TIA_RUNTIME=0" in plcsim["error"]["message"]
    # 其它功能不受这个开关影响。
    assert session.ensure_session_running(required=False) is True


def test_unavailable_bridge_is_explained_instead_of_a_bare_fallback(monkeypatch) -> None:
    monkeypatch.delenv("RESEARCHOS_TIA_RUNTIME", raising=False)
    monkeypatch.setattr(session, "health", lambda: {"ok": False, "error": "connection refused", "unreachable": True})
    monkeypatch.setattr(session, "_find_server_exe", lambda: None)
    plcsim = runtime.bridge_status()["plcsim"]
    assert plcsim["fallback"] is None
    assert plcsim["error"]["code"] == "runtime_unavailable"
    assert "常驻桥接不可用" in plcsim["error"]["message"]


def test_monitor_map_carries_the_source_map_for_diagnosis(monkeypatch) -> None:
    """调试映射表同时带“每个 SCL 行 ↔ 蓝图步骤/字段”，诊断时才能从卡住的步骤翻到块代码。"""
    from types import SimpleNamespace

    from plc_engine.af.station import emit, source_map
    from plc_engine.af.station.spec import Workspace

    compiled = SimpleNamespace(
        monitor_map={"schema": "af.monitor-map/1", "stations": [], "variables": {}},
        files={"scl/10_ST60_Sequence.scl": "CASE 10 OF\n"},
    )
    calls: list[tuple[Any, Any]] = []
    monkeypatch.setattr(runtime.bp, "read_project", lambda pid: {"files": {"cell.yaml": "cell:"}})
    monkeypatch.setattr(Workspace, "from_files", classmethod(lambda cls, files: "ws"))
    monkeypatch.setattr(emit, "compile_workspace", lambda ws: compiled)
    monkeypatch.setattr(
        source_map, "build_source_map",
        lambda ws, files: calls.append((ws, files)) or {"entries": [{"scl_file": "scl/10_ST60_Sequence.scl", "scl_line": 1, "step": 10, "field": "wait"}]},
    )
    table = runtime.monitor_map("p")
    assert table["sourceMap"]["entries"][0] == {"scl_file": "scl/10_ST60_Sequence.scl", "scl_line": 1, "step": 10, "field": "wait"}
    # 源映射基于同一次确定性编译的产物；生成器自己的表不被改写。
    assert calls == [("ws", compiled.files)]
    assert "sourceMap" not in compiled.monitor_map


def test_connect_failure_names_the_endpoint_and_explains_a_timeout() -> None:
    """asyncua 的超时异常 str() 是空的——界面不能只拿到一个 connect_failed。"""
    text = runtime.connect_failure_text(TimeoutError(), "opc.tcp://172.26.48.200:4840")
    assert "opc.tcp://172.26.48.200:4840" in text
    assert "TimeoutError" in text
    assert "还没下载" in text
    assert runtime.connect_failure_text(RuntimeError("BadCertificate"), "opc.tcp://x") == "OPC UA 连不上 opc.tcp://x：BadCertificate"


@pytest.mark.asyncio
async def test_download_powers_an_off_instance_back_on(monkeypatch) -> None:
    """关机的实例仍在注册表里（state=Off）：下载前要重新上电，不能当成“已在运行”。"""
    monkeypatch.setattr(runtime.delivery, "consume", lambda *args: {"project_path": r"C:\build\x.ap19"})
    started: list[dict[str, Any]] = []
    monkeypatch.setattr(runtime, "plc_sim_start", lambda **kw: started.append(kw) or {"ok": True, "reused": True})
    states = iter([
        {"ok": True, "heldInstance": {"name": "af_plcsim", "state": "Off", "ips": ["0.0.0.0"]}},
        {"ok": True, "heldInstance": {"name": "af_plcsim", "state": "Stop", "ips": ["172.26.48.200"], "mappedAdapter": "vEthernet (Default Switch)"},
              "netInterfaces": [{"name": "vEthernet (Default Switch)", "suggestedInstanceIp": "172.26.48.200", "suggestedMask": "255.255.240.0"}]},
    ])
    monkeypatch.setattr(runtime, "plc_sim_status", lambda: next(states))
    sent: dict[str, Any] = {}

    def fake_download(path: str, **body: Any) -> dict[str, Any]:
        sent.update(body)
        return {"ok": True}

    monkeypatch.setattr(session, "ensure_project_open", lambda path, plc_name="", required=False: {"ok": True})
    monkeypatch.setattr(session, "close_project", lambda: {"ok": True})
    monkeypatch.setattr(session, "compile_plc", lambda path, plc_name="", required=False: {"ok": True})
    monkeypatch.setattr(session, "download", fake_download)
    assert (await runtime.download("p", "j", target="plcsim", confirm=True))["ok"] is True
    assert started == [{}]
    # 仿真实例地址只在本次下载期间替换 CPU 地址，并顺带打开 CPU 的 OPC UA 服务器。
    assert sent["simulation_address"] == {"ip": "172.26.48.200", "mask": "255.255.240.0"}
    assert sent["enable_opc_ua"] is True


@pytest.mark.asyncio
async def test_download_remembers_the_endpoint_of_a_successful_download(monkeypatch) -> None:
    """单适配器（本机绑定）下实例用工程里 CPU 的地址：桥接返回的端点要记住，留空端点重连时才连得上。"""
    monkeypatch.setattr(runtime.delivery, "consume", lambda *args: {"project_path": r"C:\build\x.ap19"})
    monkeypatch.setattr(runtime, "_last_download_endpoint", "")
    monkeypatch.setattr(runtime, "plc_sim_status", lambda: {"ok": True, "heldInstance": {"name": "af_plcsim", "state": "Stop", "ips": ["0.0.0.0"]}})
    monkeypatch.setattr(session, "ensure_project_open", lambda path, plc_name="", required=False: {"ok": True})
    monkeypatch.setattr(session, "close_project", lambda: {"ok": True})
    monkeypatch.setattr(session, "compile_plc", lambda path, plc_name="", required=False: {"ok": True})
    monkeypatch.setattr(session, "download", lambda path, **body: {"ok": True, "opcUaEndpoint": "opc.tcp://192.168.0.1:4840"})
    assert (await runtime.download("p", "j", target="plcsim", confirm=True))["ok"] is True
    assert runtime.default_endpoint() == "opc.tcp://192.168.0.1:4840"

    # 没成功的下载不留下端点。
    monkeypatch.setattr(session, "download", lambda path, **body: {"ok": False, "opcUaEndpoint": "opc.tcp://10.0.0.1:4840"})
    await runtime.download("p", "j", target="plcsim", confirm=True)
    assert runtime.default_endpoint() == "opc.tcp://192.168.0.1:4840"


@pytest.mark.asyncio
async def test_download_reaches_the_resident_session_even_when_the_automatic_session_is_off(monkeypatch) -> None:
    """默认配置关着“自动走常驻会话”的开关；调试闭环没有一次性替代路径，打开工程和编译都不能被它挡住。"""
    monkeypatch.delenv("RESEARCHOS_TIA_RUNTIME", raising=False)
    monkeypatch.setenv("RESEARCHOS_TIA_SESSION", "0")
    monkeypatch.setattr(runtime.delivery, "consume", lambda *args: {"project_path": r"C:\build\x.ap19"})
    monkeypatch.setattr(runtime, "plc_sim_status", lambda: {"ok": True, "heldInstance": {"name": "af_plcsim", "state": "Stop", "ips": ["0.0.0.0"]}})
    paths: list[str] = []

    def fake_post(path: str, body: dict[str, Any], timeout_s: float = 120.0) -> dict[str, Any]:
        paths.append(path)
        return {"ok": True, "opcUaEndpoint": "opc.tcp://192.168.0.1:4840"} if path == "/online/download" else {"ok": True}

    monkeypatch.setattr(session, "health", lambda: {"ok": True, "status": "ok"})
    monkeypatch.setattr(session, "_post", fake_post)
    assert (await runtime.download("p", "j", target="plcsim", confirm=True))["ok"] is True
    assert paths == ["/open", "/compile-plc", "/online/download", "/close"]
    # 普通调用方仍然受开关约束。
    assert session.compile_plc("x") == {"ok": False, "fallback": True}


@pytest.mark.asyncio
async def test_download_closes_the_build_project_after_use(monkeypatch) -> None:
    """工程打开→编译→下载→关闭：不把 .ap19 锁留给后续的一次性 CLI，成败都关。"""
    events: list[tuple[str, ...]] = []
    monkeypatch.setattr(runtime.delivery, "consume", lambda *args: {"project_path": r"C:\build\x.ap19"})
    monkeypatch.setattr(session, "ensure_project_open", lambda path, plc_name="", required=False: events.append(("open", path)) or {"ok": True})
    monkeypatch.setattr(session, "close_project", lambda: events.append(("close",)) or {"ok": True})
    monkeypatch.setattr(session, "compile_plc", lambda path, plc_name="", required=False: {"ok": False, "error": "scl"})
    monkeypatch.setattr(session, "download", lambda path, **body: events.append(("download",)) or {"ok": True})
    failed = await runtime.download("p", "j", target="device", confirm=True)
    assert failed == {"ok": False, "stage": "compile", "compile": {"ok": False, "error": "scl"}}
    assert events == [("open", r"C:\build\x.ap19"), ("close",)]

    events.clear()
    monkeypatch.setattr(session, "compile_plc", lambda path, plc_name="", required=False: {"ok": True})
    done = await runtime.download("p", "j", target="device", confirm=True)
    assert done["ok"] is True
    assert events == [("open", r"C:\build\x.ap19"), ("download",), ("close",)]

    events.clear()
    monkeypatch.setattr(session, "ensure_project_open", lambda path, plc_name="", required=False: {"ok": False, "error": "already open elsewhere"})
    blocked = await runtime.download("p", "j", target="device", confirm=True)
    assert blocked == {"ok": False, "stage": "open", "message": "already open elsewhere"}
    assert events == []


def test_to_s7_node_id_quotes_segments_and_preserves_array_index() -> None:
    from gateway.app.services.plc import opcua_monitor as ua_mon

    assert ua_mon.to_s7_node_id('"DB_Cell_ControlNodes".ST01_Cyl.status.atA') == '"DB_Cell_ControlNodes"."ST01_Cyl"."status"."atA"'
    assert ua_mon.to_s7_node_id('"DB_HMI".Dock[1].commands.Open') == '"DB_HMI"."Dock"[1]."commands"."Open"'
    assert ua_mon.to_s7_node_id('DB_Global_IoImage.In.PartPresent') == '"DB_Global_IoImage"."In"."PartPresent"'
    assert ua_mon.to_s7_node_id("custom/path") == "custom/path"


def test_pick_blocking_and_expected_hints() -> None:
    pick_node = (
        "pick",
        ("var", "idx"),
        {
            "1": ("bin", "AND", ("var", "dock1_open"), ("un", "NOT", ("var", "dock1_busy"))),
            "2": ("var", "dock2_open"),
        },
    )
    vals = {"idx": 1, "dock1_open": False, "dock1_busy": True, "dock2_open": True}
    assert rex.evaluate(pick_node, vals) is False
    assert rex.blocking(pick_node, vals) == ["idx", "dock1_open", "dock1_busy"]
    hints = rex.expected_hints(pick_node, vals)
    assert hints == {"dock1_open": "TRUE", "dock1_busy": "FALSE"}

    cmp_node = ("bin", ">=", ("var", "elapsed"), ("lit", "T#2s"))
    assert rex.expected_hints(cmp_node, {"elapsed": dt.timedelta(milliseconds=500)}) == {"elapsed": ">= T#2s"}


def test_station_state_reports_wait_unknown_blocked_device_and_resolved_alarm() -> None:
    station = _station()
    station["id"] = "ST01"
    station["name"] = "工具位 1"
    station["location"] = "A区夹具工位"
    station["alarms"] = {
        "active": "report.alarm",
        "station": "alarm.station",
        "component": "alarm.comp",
        "problem": "alarm.prob",
        "extra": "alarm.extra",
    }
    station["alarmTable"] = [
        {
            "stationNo": 1,
            "componentNo": 2,
            "problemNo": 1,
            "component": "保护气缸",
            "problem": "动作超时",
            "step": 10,
            "where": "步 10 伸出等待",
            "device": "Cyl",
            "deviceId": "ST01-YV01",
            "physicalLocation": "A区夹具气缸",
        }
    ]
    station["steps"] = [
        {
            "number": 10,
            "name": "伸出",
            "wait": {"hasNext": True, "condition": ("var", "sig.ready")},
            "handlers": [],
        }
    ]
    table = _table(station)
    table["locations"] = {"1": "A区夹具工位"}
    table["variables"]["sig.ready"] = {"label": "传感器到位", "type": "Bool", "deviceId": "ST01-BG01", "location": "A区左侧"}
    table["variables"]["alarm.station"] = {"label": "报警工站号", "type": "Int"}
    table["variables"]["alarm.comp"] = {"label": "报警元件", "type": "Int"}
    table["variables"]["alarm.prob"] = {"label": "报警问题", "type": "Int"}
    table["variables"]["alarm.extra"] = {"label": "附加", "type": "Int"}
    enums = {"mode": {"1": "生产"}, "unitState": {"6": "执行中"}, "stepState": {"1": "运行", "2": "故障"}}

    # 1. sig.ready 缺失 → waitUnknown + missingVariables
    unknown_st = runtime.station_state(
        station, table, {"seq.step": 10, "seq.state": 1, "unit.mode": 1, "unit.state": 6}, enums
    )
    assert unknown_st["waitUnknown"] is True
    assert unknown_st["blocked"] is False
    assert [m["variable"] for m in unknown_st["missingVariables"]] == ["sig.ready"]

    # 2. sig.ready=False → blockedBy 带 expected / deviceId / location
    blocked_st = runtime.station_state(
        station,
        table,
        {"seq.step": 10, "seq.state": 1, "sig.ready": False, "diag.fault": False, "report.alarm": False},
        enums,
    )
    assert blocked_st["blocked"] is True
    assert blocked_st["waitUnknown"] is False
    assert blocked_st["blockedBy"][0]["expected"] == "TRUE"
    assert blocked_st["blockedBy"][0]["deviceId"] == "ST01-BG01"
    assert blocked_st["blockedBy"][0]["location"] == "A区左侧"

    # 3. AlarmActive=True → resolvedAlarm 精确定位到 ST01-YV01 @ A区夹具气缸
    fault_st = runtime.station_state(
        station,
        table,
        {
            "seq.step": 10,
            "seq.state": 2,
            "diag.fault": True,
            "report.alarm": True,
            "alarm.station": 1,
            "alarm.comp": 2,
            "alarm.prob": 1,
        },
        enums,
    )
    assert fault_st["resolvedAlarm"]["deviceId"] == "ST01-YV01"
    assert fault_st["resolvedAlarm"]["physicalLocation"] == "A区夹具气缸"
    assert "ST01-YV01 @ A区夹具气缸" in fault_st["resolvedAlarm"]["summary"]
