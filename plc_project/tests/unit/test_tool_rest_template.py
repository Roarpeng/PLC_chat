"""Tests for pure Tool-Rest / Pick-Place Gatekeeper station template (zero motion, strict mutex, SS_CC_PP ErrorID)."""
from __future__ import annotations

from pathlib import Path
from typing import Any
import json

import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_intake, blueprint_nl, blueprint_projects as bp, blueprint_synthesizer, flow_template_service
from plc_engine.af.flow_templates import (
    TOOL_REST_COMPONENTS,
    TOOL_REST_PROBLEMS,
    format_tool_rest_error_id,
    get_template,
    match_templates_by_name,
)
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.replay import StationReplay
from plc_engine.af.station.spec import Workspace


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def _scan_until(
    runner: StationReplay,
    target_step: int,
    *,
    status: dict[str, Any],
    ports: dict[str, Any],
    host: dict[str, Any] | None = None,
    limit: int = 40,
    dt_ms: int = 100,
    enter: bool = True,
) -> None:
    for _ in range(limit):
        if runner.step == target_step:
            if enter and runner.previous_step != target_step:
                # Execute one entry scan on target_step so step.do initializes outputs/vars
                runner.scan(host=host or {}, status=status, ports=ports, dt_ms=dt_ms)
            return
        runner.scan(host=host or {}, status=status, ports=ports, dt_ms=dt_ms)
    raise AssertionError(f"Did not reach step {target_step}; stuck at {runner.step}, ports={runner.ports}")


def test_tool_rest_name_matching_vs_paired_robot_pick_place() -> None:
    # Pure tool-rest / gatekeeper naming matches std.tool_rest_station first
    pure_hits = match_templates_by_name("工具休息工位")
    assert pure_hits[0]["template_id"] == "std.tool_rest_station"
    assert pure_hits[0]["suggested_mode"] == "station_only"

    pure_pp = match_templates_by_name("1号工具取放工位 纯工位互斥")
    assert pure_pp[0]["template_id"] == "std.tool_rest_station"

    # Paired robot + tool-dock naming continues to rank std.pick_place_station first
    paired_hits = match_templates_by_name("工具休息工位 旋转气缸保护 KUKA机器人")
    assert paired_hits[0]["template_id"] == "std.pick_place_station"


def test_zero_motion_devices_capability_pruning_and_scl_compile() -> None:
    tpl = get_template("std.tool_rest_station")
    assert tpl is not None

    # Minimal station: single sensor, no dock, no ToolId -> zero ghost IO, zero motion devices
    files_min = tpl.instantiate(
        {},
        "MinRestCell",
        name="极简工具休息位",
        mode="station_only",
        profile={"has_dock": False, "part_sensor": "single", "has_tool_id": False, "exclusive_slot": False},
    )
    ws_min = Workspace.from_files(files_min)
    st_min = ws_min.stations["ST01"]
    assert set(st_min.devices.keys()) == {"PartPresent"}
    for forbidden in ("Robot", "ServoZ", "Gripper", "VacValve", "BlowValve", "Dock", "ToolId", "PartEmpty"):
        assert forbidden not in st_min.devices
    assert st_min.ports["ErrorID"].type == "DInt"
    comp_min = compile_workspace(ws_min)
    assert len(comp_min.blocks) > 0

    # Full station: Dock + Dual sensor + ToolId + Exclusive Slot
    files_full = tpl.instantiate(
        {},
        "FullRestCell",
        name="全功能工具休息工位",
        mode="station_only",
        profile={"has_dock": True, "part_sensor": "dual", "has_tool_id": True, "exclusive_slot": True},
        params={"bound_tool_id": 2, "debounce_ms": 80, "t_dock_ms": 2500, "t_handover_ms": 6000, "t_settle_ms": 100},
    )
    ws_full = Workspace.from_files(files_full)
    st_full = ws_full.stations["ST01"]
    assert set(st_full.devices.keys()) == {"PartPresent", "PartEmpty", "Dock", "DockCloseSen", "ToolId"}
    assert st_full.devices["Dock"].params.get("i_bProtHasFeedback") is True
    assert st_full.devices["Dock"].io["i_bProtExtPos"] == "ST01_Dock_AtOpen"
    assert st_full.devices["Dock"].io["i_bToolPosA"] == st_full.devices["Dock"].io["i_bToolPosB"]
    assert st_full.devices["DockCloseSen"].io["i_bRaw"] == "ST01_Dock_AtClose"
    assert set(st_full.ports.keys()) >= {
        "Req_Pick",
        "Req_Place",
        "Req_ToolID",
        "Op_Done",
        "Reset",
        "Allow_Pick",
        "Allow_Place",
        "Done",
        "Ready",
        "Present",
        "Current_ToolID",
        "ErrorID",
    }
    assert TOOL_REST_PROBLEMS.items() <= ws_full.cell.problems.items()
    comp_full = compile_workspace(ws_full)
    assert len(comp_full.blocks) > 0
    scl_blobs = "\n".join(comp_full.files.values())
    assert "o_port_ErrorID : DInt;" in scl_blobs
    assert "o_port_Allow_Pick : Bool;" in scl_blobs
    assert "o_port_Allow_Place : Bool;" in scl_blobs


def test_tool_rest_replay_pick_place_mutex_dock_and_error_ids() -> None:
    tpl = get_template("std.tool_rest_station")
    assert tpl is not None
    files = tpl.instantiate(
        {},
        "ReplayRestCell",
        name="1号工具休息工位",
        mode="station_only",
        profile={"has_dock": True, "part_sensor": "dual", "has_tool_id": True, "exclusive_slot": True},
        params={"bound_tool_id": 2, "debounce_ms": 50, "t_dock_ms": 1000, "t_handover_ms": 3000, "t_settle_ms": 50},
    )
    ws = Workspace.from_files(files)
    r = StationReplay(ws, "ST01")

    idle_ports: dict[str, Any] = {
        "Req_Pick": False,
        "Req_Place": False,
        "Req_ToolID": 0,
        "Op_Done": False,
        "Reset": False,
    }
    status: dict[str, Any] = {
        "Alarm.Active": False,
        "Dock.Closed": True,
        "DockCloseSen.Active": True,
        "Dock.Opened": False,
        "PartPresent.Active": True,
        "PartEmpty.Active": False,
        "ToolId.Valid": True,
        "ToolId.ToolNo": 2,
    }

    # 1. Idle self-check closes dock and enters Step 5 with Ready=True, Allow=False, Present=True, Current_ToolID=2
    _scan_until(r, 5, status=status, ports=idle_ports, dt_ms=60)
    assert r.ports["Ready"] is True
    assert r.ports["Allow_Pick"] is False
    assert r.ports["Allow_Place"] is False
    assert r.ports["Present"] is True
    assert r.ports["Current_ToolID"] == 2
    assert r.ports["ErrorID"] == 0

    # 2. Pick request opens Dock BEFORE setting Allow_Pick=True; Allow_Place remains False
    pick_ports = {**idle_ports, "Req_Pick": True, "Req_ToolID": 2}
    _scan_until(r, 10, status=status, ports=pick_ports, dt_ms=50)
    assert r.step == 10
    assert r.ports["Ready"] is False
    assert r.ports["Allow_Pick"] is False
    assert r.ports["Allow_Place"] is False
    assert any(a.get("call") == "Dock.Open" for a in r.trace[-1].actions)

    # Once Dock finishes opening, enter Step 20 -> Allow_Pick=True, Allow_Place=False
    status = {**status, "Dock.Closed": False, "DockCloseSen.Active": False, "Dock.Opened": True}
    _scan_until(r, 20, status=status, ports=pick_ports, dt_ms=50)
    assert r.ports["Allow_Pick"] is True
    assert r.ports["Allow_Place"] is False

    # Robot picks tool and signals Op_Done -> closes Dock -> Step 40 Done=True -> back to idle
    status = {**status, "PartPresent.Active": False, "PartEmpty.Active": True, "ToolId.Valid": False, "ToolId.ToolNo": 0}
    pick_done_ports = {**pick_ports, "Op_Done": True}
    _scan_until(r, 30, status=status, ports=pick_done_ports, dt_ms=60)
    assert r.ports["Allow_Pick"] is False
    assert any(a.get("call") == "Dock.Close" for a in r.trace[-1].actions)

    status = {**status, "Dock.Closed": True, "DockCloseSen.Active": True, "Dock.Opened": False}
    _scan_until(r, 40, status=status, ports=pick_done_ports, dt_ms=50)
    assert r.ports["Present"] is False
    assert r.ports["Current_ToolID"] == 0
    assert r.ports["Done"] is True

    _scan_until(r, 5, status=status, ports=idle_ports, dt_ms=60)
    assert r.ports["Done"] is False
    assert r.ports["Ready"] is True

    # 3. Exclusive slot rejects placing wrong ToolID=5 with DInt SS_CC_PP = 10124
    bad_place = {**idle_ports, "Req_Place": True, "Req_ToolID": 5}
    r.scan(status=status, ports=bad_place, dt_ms=50)
    assert r.step == 999
    assert r.ports["Allow_Pick"] is False
    assert r.ports["Allow_Place"] is False
    assert r.ports["ErrorID"] == format_tool_rest_error_id(1, TOOL_REST_COMPONENTS["logic"], 24)  # 10124

    # Reset back to idle via Port.Reset (pulse 1 scan then return to idle)
    r.scan(host={"Reset": True}, status=status, ports=idle_ports, dt_ms=50)
    assert r.step == 0
    assert r.ports["ErrorID"] == 0
    _scan_until(r, 5, status=status, ports=idle_ports, dt_ms=60)

    # 4. Dual simultaneous Req_Pick & Req_Place -> strict mutex fault 10121
    mutex_conflict = {**idle_ports, "Req_Pick": True, "Req_Place": True, "Req_ToolID": 2}
    r.scan(status=status, ports=mutex_conflict, dt_ms=50)
    assert r.step == 999
    assert r.ports["Allow_Pick"] is False
    assert r.ports["Allow_Place"] is False
    assert r.ports["ErrorID"] == format_tool_rest_error_id(1, TOOL_REST_COMPONENTS["logic"], 21)  # 10121

    r.scan(host={"Reset": True}, status=status, ports=idle_ports, dt_ms=50)
    assert r.step == 0
    _scan_until(r, 5, status=status, ports=idle_ports, dt_ms=60)

    # 5. Valid Place ToolID=2 -> Dock opens -> Allow_Place=True -> Tool placed & ToolId mismatches (Tool 9 instead of 2) -> ErrorID=10303
    good_place = {**idle_ports, "Req_Place": True, "Req_ToolID": 2}
    _scan_until(r, 50, status=status, ports=good_place, dt_ms=50)
    status = {**status, "Dock.Closed": False, "DockCloseSen.Active": False, "Dock.Opened": True}
    _scan_until(r, 60, status=status, ports=good_place, dt_ms=50)
    assert r.ports["Allow_Place"] is True
    assert r.ports["Allow_Pick"] is False

    status = {**status, "PartPresent.Active": True, "PartEmpty.Active": False, "ToolId.Valid": True, "ToolId.ToolNo": 9}
    _scan_until(r, 70, status=status, ports={**good_place, "Op_Done": True}, dt_ms=60)
    status = {**status, "Dock.Closed": True, "DockCloseSen.Active": True, "Dock.Opened": False}
    r.scan(status=status, ports={**good_place, "Op_Done": True}, dt_ms=50)
    assert r.step == 999
    assert r.ports["ErrorID"] == format_tool_rest_error_id(1, TOOL_REST_COMPONENTS["tool_id"], 3)  # 10303

    # Reset and verify valid ToolID=2 Place completes cleanly
    status = {**status, "PartPresent.Active": False, "PartEmpty.Active": True, "ToolId.Valid": False, "ToolId.ToolNo": 0}
    r.scan(host={"Reset": True}, status=status, ports=idle_ports, dt_ms=50)
    assert r.step == 0
    _scan_until(r, 5, status=status, ports=idle_ports, dt_ms=60)
    _scan_until(r, 50, status=status, ports=good_place, dt_ms=50)
    status = {**status, "Dock.Closed": False, "DockCloseSen.Active": False, "Dock.Opened": True}
    _scan_until(r, 60, status=status, ports=good_place, dt_ms=50)
    status = {**status, "PartPresent.Active": True, "PartEmpty.Active": False, "ToolId.Valid": True, "ToolId.ToolNo": 2}
    _scan_until(r, 70, status=status, ports={**good_place, "Op_Done": True}, dt_ms=60)
    status = {**status, "Dock.Closed": True, "DockCloseSen.Active": True, "Dock.Opened": False}
    _scan_until(r, 80, status=status, ports={**good_place, "Op_Done": True}, dt_ms=50, enter=False)
    assert r.ports["Present"] is True
    assert r.ports["Current_ToolID"] == 2
    assert r.ports["Done"] is True


def test_tool_rest_multi_instance_and_custom_template_api() -> None:
    tpl = get_template("std.tool_rest_station")
    assert tpl is not None
    files_multi = tpl.instantiate(
        {},
        "MultiRestCell",
        name="工具休息工位",
        mode="station_only",
        instance_count=3,
        profile={"has_dock": True, "part_sensor": "single", "has_tool_id": True},
    )
    ws_multi = Workspace.from_files(files_multi)
    assert {"ST01", "ST02", "ST03"}.issubset(ws_multi.stations.keys())
    comp = compile_workspace(ws_multi)
    assert len(comp.blocks) > 0

    # Rebuild / tune capability off without ghost IO
    rebuilt = tpl.rebuild_station(
        files_multi,
        station_id="ST01",
        node_id="fn_rest_T01",
        profile={"has_dock": False},
        params={"t_handover_ms": 4500},
    )
    ws_rebuilt = Workspace.from_files(rebuilt)
    assert "Dock" not in ws_rebuilt.stations["ST01"].devices
    assert next(s for s in ws_rebuilt.stations["ST01"].steps if s.step == 20).timeout_ms == 4500
    assert len(compile_workspace(ws_rebuilt).blocks) > 0

    # REST API custom template based on std.tool_rest_station + save-as-template
    client = TestClient(app)
    res_create = client.post(
        "/api/v1/plc/af-workspace/flow-templates/custom",
        json={
            "name": "工厂标准刀库休息位",
            "short_badge": "REST-CUS",
            "base_template_id": "std.tool_rest_station",
            "keywords": ["刀库标准位", "定制休息位"],
            "default_profile": {"has_dock": True, "has_tool_id": True, "exclusive_slot": True},
        },
    )
    assert res_create.status_code == 200
    cid = res_create.json()["data"]["template"]["id"]
    hits = flow_template_service.match_flow_templates("定制休息位")
    assert hits["top_match"]["template_id"] == cid

    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "RestSaveCell", "source": "blank"}).json()["data"]
    pid = proj["project_id"]
    conv = client.post(f"/api/v1/plc/af-workspace/projects/{pid}/conversations", json={"title": "c", "scope": "project"}).json()["data"]
    prop = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": "",
            "operation": {"kind": "instantiate_flow_node", "template_id": "std.tool_rest_station", "name": "休息工位", "mode": "station_only"},
        },
    ).json()["data"]
    apply_res = client.post(f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{conv['id']}/{prop['proposal_id']}/apply", json={})
    assert apply_res.status_code == 200

    saved_res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/stations/ST01/save-as-template",
        json={"name": "车间标准休息位模板", "keywords": ["车间休息位"]},
    )
    assert saved_res.status_code == 200
    assert saved_res.json()["data"]["template"]["base_template_id"] == "std.tool_rest_station"
    saved_id = saved_res.json()["data"]["template"]["id"]

    assert client.delete(f"/api/v1/plc/af-workspace/flow-templates/custom/{cid}").status_code == 200
    assert client.delete(f"/api/v1/plc/af-workspace/flow-templates/custom/{saved_id}").status_code == 200


def test_generate_blueprint_power_tool_cell_auto_applies_tool_rest_and_deep_io_interview(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_synthesizer, "llm_settings", lambda: None)

    captured_payloads: list[dict[str, Any]] = []
    groups = [
        {
            "id": "tool_dock",
            "name": "工具休息工位",
            "devices": [
                {"id": "ToolPresent", "label": "工具在位检测", "driver": "digital_sensor"},
                {"id": "ToolId", "label": "工具ID识别", "driver": "tool_id_pins"},
            ],
            "instances": [
                {"id": "ST01", "name": "工具休息工位1", "number": 1, "key": 1, "io": {"ToolPresent": [None], "ToolId": [None, None, None]}},
                {"id": "ST02", "name": "工具休息工位2", "number": 2, "key": 2, "io": {"ToolPresent": [None], "ToolId": [None, None, None]}},
            ],
        },
        {
            "id": "robot",
            "name": "KUKA机器臂",
            "devices": [
                {"id": "Robot", "label": "KUKA搬运机器人", "driver": "robot_job"},
                {"id": "ClampValve", "label": "快换夹紧/松开阀", "driver": "valve_1sol"},
            ],
            "instances": [{"id": "ST03", "name": "KUKA搬运单元", "number": 3, "key": None, "io": {"ClampValve": [None, None]}}],
        },
        {
            "id": "job_device",
            "name": "自动化测试设备",
            "devices": [{"id": "JobDevice", "label": "工具测试台", "driver": "process_device"}],
            "instances": [{"id": "ST04", "name": "自动化测试工装", "number": 4, "key": None, "io": {"JobDevice": [None, None, None, None, None]}}],
        },
    ]
    ops = [
        {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "等待工具在位"},
        {"group": "tool_dock", "action": "identify", "devices": ["ToolId"], "label": "识别工具编号"},
        {"group": "robot", "action": "pick", "devices": ["Robot"], "label": "搬运取工具"},
        {"group": "robot", "action": "lock_ack", "devices": ["Robot", "ClampValve"], "label": "夹紧工具并回执"},
        {"group": "job_device", "action": "invoke", "devices": ["JobDevice"], "command": "Start", "arguments": {"job": "JobNo"}, "requires": {"Ready": True}, "feedback": {"Done": True}, "timeout_ms": 30000, "label": "启动自动化测试设备"},
        {"group": "robot", "action": "run", "devices": ["Robot"], "label": "搬运并执行测试作业"},
        {"group": "robot", "action": "place", "devices": ["Robot"], "label": "搬运放回工具"},
        {"group": "robot", "action": "release_ack", "devices": ["Robot", "ClampValve"], "label": "松开工具并回执"},
        {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "确认工具放回在位"},
    ]

    llm_turns = iter([
        json.dumps({
            "assistant_reply": "已识别电动工具测试单元（上位机+KUKA搬运+2个工具休息位+测试设备），请先确认休息工位 IO 与机构配置。",
            "spec_patch": {"project_summary": "电动工具自动化测试单元", "structure": "process", "stations": groups},
            "blocking_gaps": [
                {
                    "id": "gap_rest_io",
                    "domain": "devices",
                    "question": "工具休息工位是否有硬件 ToolID 编码销及保护锁紧气缸？",
                    "reason": "决定休息工位的 IO 控制边界（纯工位仲裁，不含移动）。",
                    "options": [
                        {"id": "id_only", "label": "单光电 + 硬件 ToolID 识别，无锁紧气缸", "value": "单在位光电+ToolID编码销，无锁紧气缸"},
                    ],
                }
            ],
            "assumptions": [],
            "ready_to_generate": False,
        }),
        json.dumps({
            "assistant_reply": "已确认休息工位 IO（单光电+ToolID，无锁紧气缸），现确认全部工艺并可生成蓝图。",
            "spec_patch": {
                "structure": "process",
                "safety": {"fault_reaction": "abort"},
                "workflow": {"selector": "JobNo", "groups": groups, "operations": ops},
            },
            "blocking_gaps": [],
            "assumptions": [],
            "ready_to_generate": True,
        }),
    ])

    def fake_llm(messages: list[dict[str, str]], *args: Any, **kwargs: Any) -> tuple[str, dict[str, Any]]:
        captured_payloads.append({"system": messages[0]["content"], "user": json.loads(messages[1]["content"])})
        return next(llm_turns), {}

    monkeypatch.setattr(blueprint_intake, "chat_completion_raw", fake_llm)

    proj = bp.create_project("电动工具自动化测试单元")
    pid = proj["project_id"]

    t1 = bp.intake_turn(
        pid,
        "电动工具自动化测试单元，由1个kuka机器臂，2个工具休息工位，1个上位机构成。上位机发送任务，kuka机器臂取拿取指定的任务工具，执行自动化测试作业，完成作业任务后。放回工具。",
    )
    assert t1["status"] == "refining"
    assert any(g["id"] == "gap_rest_io" for g in t1["session"]["blocking_gaps"])
    assert "std.tool_rest_station" in captured_payloads[0]["system"]
    assert "必须深入采访 IO 控制细节" in captured_payloads[0]["system"]

    t2 = bp.intake_turn(
        pid,
        "",
        selected_options={
            "gap_rest_io": "单在位光电+ToolID编码销，无锁紧气缸",
            "gap_safety_reaction": "立即中止 (abort)",
        },
    )
    assert t2["status"] == "ready"
    assert captured_payloads[1]["user"]["recent_selected_options"]["gap_rest_io"] == "单在位光电+ToolID编码销，无锁紧气缸"
    assert len(captured_payloads[1]["user"]["answered_questions"]) == 2

    # Calling generate_blueprint WITHOUT passing auto_apply_flow_templates defaults to True and builds ST01/ST02 as std.tool_rest_station
    gen = bp.generate_blueprint(pid, "", plan_override=t2["preview_analysis"]["plan"], auto_bind_io=False, use_llm=False, require_llm=True)
    assert "std.tool_rest_station" in [a["template_id"] for a in gen["applied_flow_templates"]]

    stations = {s["station"]: s for s in gen["project"]["stations"]}
    assert stations["ST01"]["flow_nodes"][0]["template"] == "std.tool_rest_station"
    assert stations["ST02"]["flow_nodes"][0]["template"] == "std.tool_rest_station"
    assert "Robot" not in stations["ST01"]["devices"]
    assert "ServoZ" not in stations["ST01"]["devices"]
    assert set(stations["ST01"]["ports"]) >= {"Req_Pick", "Req_Place", "Req_ToolID", "Op_Done", "Allow_Pick", "Allow_Place", "Done", "ErrorID"}
    assert not stations["ST03"]["flow_nodes"]  # KUKA stays purely dedicated to move/handling
    st00_steps_text = json.dumps(stations["ST00"]["steps"], ensure_ascii=False)
    assert "ST01_Req_Pick" in st00_steps_text and "ST01_Allow_Pick" in st00_steps_text
    assert "ST01_Req_Place" in st00_steps_text and "ST01_Allow_Place" in st00_steps_text
    assert "ST02_Req_Pick" in st00_steps_text and "ST02_Allow_Place" in st00_steps_text
    assert gen["compiled_summary"]["lint_violations"] == 0
