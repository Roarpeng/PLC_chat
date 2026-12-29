"""Comprehensive tests for P0-P3 in-platform intake, synthesis, CraftDraftBoard, NL planner, and doc parsing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from gateway.app.services.plc import (
    blueprint_docs,
    blueprint_intake,
    blueprint_nl,
    blueprint_projects as bp,
    blueprint_synthesizer,
    craft_draft,
    workflow,
)
from plc_engine.af.station import build as af_build
from plc_engine.af.station.spec import SpecError, Workspace


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


# ------------------------------------------------------------------ Task 1: Offline Deterministic Intake & Fixes

def test_offline_deterministic_intake_and_require_llm_preserved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: None)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: None)

    project = bp.create_project("确定性访谈")
    pid = project["project_id"]
    root = bp._root(pid)

    # Default require_llm=True still returns llm_required when LLM is unconfigured
    req_res = blueprint_intake.run_intake_turn(pid, root, "上料工位检测工件在位后气缸推出")
    assert req_res["status"] == "llm_required"

    # Explicit require_llm=False or use_llm=False runs deterministic intake cleanly
    det_res = blueprint_intake.run_intake_turn(
        pid,
        root,
        "ST01 上料工位检测工件在位后气缸推出，保压2秒",
        require_llm=False,
    )
    assert det_res["status"] == "ok"
    assert det_res["engine"] == "deterministic"
    sess = det_res["session"]
    assert sess["turn_count"] == 1
    assert sess["spec"]["stations"]
    assert sess["completeness_pct"] > 0
    assert isinstance(sess["blocking_gaps"], list)
    assert det_res["preview_analysis"] is not None
    assert det_res["craft_draft"]["stations"]

    # Second turn confirming safety via use_llm=False
    det_res2 = blueprint_intake.run_intake_turn(
        pid,
        root,
        "采用受控停机",
        selected_options={"gap_safety_reaction": "stop"},
        use_llm=False,
    )
    assert det_res2["status"] == "ok"
    assert det_res2["engine"] == "deterministic"
    assert det_res2["session"]["turn_count"] == 2
    assert det_res2["session"]["ready_to_generate"] is True


def test_intake_uses_servo_axis_and_reuses_workflow_on_non_workflow_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "m", "api_key": "k", "base_url": "https://example.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)

    # Check servo_axis gap option instead of nonexistent motion_axis
    gaps, *_ = blueprint_intake._validate_intake_state(
        {"stations": [{"id": "ST01", "devices": []}]},
        [],
        [],
        set(blueprint_synthesizer.load_driver_catalog()["drivers"]),
    )
    dev_gap = next(g for g in gaps if g["domain"] == "devices")
    opts_text = json.dumps(dev_gap["options"], ensure_ascii=False)
    assert "servo_axis" in opts_text
    assert "motion_axis" not in opts_text

    # Turn 1 creates workflow, Turn 2 updates only safety/host/architecture without re-emitting workflow
    groups = [
        {
            "id": "dock",
            "name": "工位",
            "instances": [{"id": "ST01", "name": "工位1", "number": 1, "key": None, "io": {}}],
            "devices": [{"id": "Present", "label": "在位传感器", "driver": "digital_sensor"}],
        }
    ]
    ops = [{"group": "dock", "action": "all_on", "devices": ["Present"], "label": "检测在位"}]
    spec = {
        "structure": "process",
        "stations": groups,
        "workflow": {"selector": "none", "groups": groups, "operations": ops},
        "safety": {"fault_reaction": "stop"},
    }
    preview = blueprint_intake._validate_and_preview_workflow(
        spec,
        {"safety": {"fault_reaction": "stop"}, "host": {"notes": "MES"}, "architecture": "process"},
        turn_count=2,
        combined_prompt="检测在位",
        clean_msg="采用受控停机",
        facts=None,
        project_name="WorkflowReuse",
        reg_text=blueprint_synthesizer.default_registry_text(),
    )
    assert preview["routes"]


# ------------------------------------------------------------------ Task 2: 13 Drivers, Delete Device, Deterministic Synthesis

def test_all_13_registry_drivers_supported_in_catalog_and_synthesize() -> None:
    reg = blueprint_synthesizer.default_registry_text()
    catalog = blueprint_synthesizer.load_driver_catalog(reg)["drivers"]
    expected_13 = {
        "actuator_2pos", "valve_1sol", "motor_dol", "servo_axis", "digital_sensor",
        "analog_in", "process_device", "dock", "robot_job", "tool_id_pins",
        "pid_loop", "motion_multiaxis", "battery_mon",
    }
    pattern_drivers = {r["driver"] for r in blueprint_synthesizer._DEVICE_PATTERNS}
    assert expected_13 <= set(catalog)
    assert expected_13 <= pattern_drivers

    servo_rule = next(r for r in blueprint_synthesizer._DEVICE_PATTERNS if r["driver"] == "servo_axis")
    assert any(s["type"] == "Real" for s in servo_rule["signals"])
    assert {"i_rTargetPos", "i_rVelocity"} <= set(servo_rule.get("cmd_pins") or {})
    assert "o_rActPos" in (servo_rule.get("status_pins") or {})

    proc_rule = next(r for r in blueprint_synthesizer._DEVICE_PATTERNS if r["driver"] == "process_device")
    assert any(s["type"] == "Int" for s in proc_rule["signals"])

    # Verify the 4 newly added drivers synthesize and compile cleanly
    for drv in ("dock", "pid_loop", "motion_multiaxis", "battery_mon"):
        base = blueprint_synthesizer.synthesize_blueprint(
            f"Cell_{drv}", "ST01 配有光电传感器", use_llm=False, auto_bind_io=False
        )["files"]
        added = blueprint_synthesizer.add_device_to_workspace(
            base, "ST01", f"新增{drv}", driver=drv, device_id=f"Dev_{drv}"
        )
        ws = Workspace.from_files(added)
        assert f"Dev_{drv}" in ws.stations["ST01"].devices
        compiled = af_build.compile_workspace(ws)
        assert compiled["manifest"]["af"]["violations"] == []


def test_add_and_delete_device_from_workspace() -> None:
    res = blueprint_synthesizer.synthesize_blueprint(
        "DelDevCell", "ST01 有上料气缸", use_llm=False, auto_bind_io=False
    )
    files = res["files"]

    # Adding explicit sensor with explicit driver & device_id
    files2 = blueprint_synthesizer.add_device_to_workspace(
        files, "ST01", "安全光栅", driver="digital_sensor", device_id="LightCurtain"
    )
    st01 = yaml.safe_load(files2["stations/ST01.yaml"])
    assert "LightCurtain" in st01["devices"]
    assert st01["devices"]["LightCurtain"]["device_id"] == "LightCurtain"
    cell2 = yaml.safe_load(files2["cell.yaml"])
    assert "ST01_LightCurtain_In" in cell2["signals"]

    # Deleting a device still referenced in steps must raise device_in_use
    cyl_key = next(k for k, v in st01["devices"].items() if v["driver"] == "actuator_2pos")
    with pytest.raises(SpecError, match="引用") as exc_in_use:
        blueprint_synthesizer.delete_device_from_workspace(files2, "ST01", cyl_key)
    assert exc_in_use.value.diagnostics[0]["code"] == "device_in_use"

    # Deleting unreferenced LightCurtain succeeds and cleans up owned signals
    files3 = blueprint_synthesizer.delete_device_from_workspace(files2, "ST01", "LightCurtain")
    st01_after = yaml.safe_load(files3["stations/ST01.yaml"])
    cell_after = yaml.safe_load(files3["cell.yaml"])
    assert "LightCurtain" not in st01_after["devices"]
    assert "ST01_LightCurtain_In" not in cell_after["signals"]


def test_deterministic_split_dwell_requirements_fault999_and_analog_thresholds() -> None:
    res = blueprint_synthesizer.synthesize_blueprint(
        "SeqCell",
        "ST01 检测工件在位后气缸推出，保压2秒后缩回，压力传感器上限85下限10",
        use_llm=False,
        auto_bind_io=False,
    )
    files = res["files"]
    ws = Workspace.from_files(files)
    st = ws.stations["ST01"]
    drivers = {d.driver for d in st.devices.values()}
    assert {"digital_sensor", "actuator_2pos", "analog_in"} <= drivers
    # Cylinder must NOT be misnamed "件在位后气缸推出"
    cyl = next(d for d in st.devices.values() if d.driver == "actuator_2pos")
    assert "件在位" not in cyl.label

    # Dwell step T#2000ms and requirement traceability populated
    assert any(s.after == "T#2000ms" for s in st.steps)
    working = [s for s in st.steps if s.step not in (0, 900, 999)]
    assert all(bool(s.requirement) for s in working)

    # Fault step 999 has "Host.Reset AND NOT Alarm.Active"
    fault_step = next(s for s in st.steps if s.step == 999)
    assert fault_step.when[0].if_ == "Host.Reset AND NOT Alarm.Active"

    # Analog threshold guard emitted
    assert any("HiHi" in g.if_ or "LoLo" in g.if_ for g in st.guards)

    # Workflow analog threshold guard
    wf_group = {
        "id": "Press",
        "name": "压装站",
        "instances": [{"id": "ST01", "name": "压装站1", "number": 1, "key": None, "io": {}}],
        "devices": [
            {"id": "Force", "label": "压力传感", "driver": "analog_in", "thresholds": {"hihi": 90.0, "lolo": 5.0}},
            {"id": "PressCyl", "label": "压装气缸", "driver": "actuator_2pos"},
        ],
    }
    wf_spec = {
        "structure": "process",
        "safety": {"fault_reaction": "abort"},
        "stations": [wf_group],
        "workflow": {
            "selector": "none",
            "groups": [wf_group],
            "operations": [{"group": "Press", "action": "extend", "devices": ["PressCyl"], "label": "压装伸出"}],
        },
    }
    wf_plan = workflow.plan_for(
        wf_spec["workflow"],
        {"unit": "Unit1", "project_name": "WFAnalog", "process": {"id": "ST00", "name": "调度", "number": 0, "em_index": 0}},
        "压装伸出",
        None,
        {"safety_reaction": "abort"},
        blueprint_synthesizer.default_registry_text(),
    )
    wf_files = blueprint_synthesizer._compile_plan_to_files(wf_plan, blueprint_synthesizer.default_registry_text(), "WFAnalog")
    wf_ws = Workspace.from_files(wf_files)
    assert any("Force.HiHi" in g.if_ for g in wf_ws.stations["ST01"].guards)


# ------------------------------------------------------------------ Task 3: Zero Fake Toggles in CraftDraftBoard

def test_craft_draft_fault_reaction_confirmed_and_estop_toggleable() -> None:
    unconfirmed = craft_draft.build_craft_draft({"safety": {}}, "", [], [])
    assert unconfirmed["safety"]["fault_reaction"] == "stop"
    assert unconfirmed["safety"]["fault_reaction_confirmed"] is False

    confirmed_spec = craft_draft.apply_craft_draft_patch(
        {"safety": {}},
        {
            "stations": [{"id": "S1", "name": "测试站", "count": 1, "devices": [{"id": "Sen1", "driver": "digital_sensor", "label": "传感器1"}]}],
            "flows": [{"id": "f1", "title": "主流程", "steps": [{"kind": "check", "label": "检查传感器1", "device_hint": "Sen1"}]}],
            "interlocks": [
                {"id": "il_safety_readonly", "label": "急停只读", "status": "pending", "category": "safety"},
            ],
            "safety": {"fault_reaction": "hold", "recovery_mode": "resume_step"},
        },
    )
    draft = craft_draft.build_craft_draft(confirmed_spec, "", [], [])
    assert draft["safety"]["fault_reaction"] == "hold"
    assert draft["safety"]["fault_reaction_confirmed"] is True
    assert draft["safety"]["recovery_mode"] == "resume_step"
    assert draft["safety"]["estop_readonly"] is False

    files = craft_draft.compile_draft_to_workspace_files("ToggleCell", draft, blueprint_synthesizer.default_registry_text())
    cell = yaml.safe_load(files["cell.yaml"])
    assert "safety_inputs" not in cell
    assert "safety_outputs" not in cell


def test_craft_compiler_full_semantics_devices_expr_interlocks_and_recovery() -> None:
    draft = {
        "schema": "opencontrol-craft-draft/2",
        "stations": [
            {
                "id": "work",
                "name": "装配工位",
                "count": 1,
                "role": "station",
                "devices": [
                    {"id": "PartSen", "driver": "digital_sensor", "label": "工件光电"},
                    {"id": "DoorSen", "driver": "digital_sensor", "label": "安全门开关"},
                    {"id": "LiftCyl", "driver": "actuator_2pos", "label": "顶升气缸"},
                    {"id": "ClampCyl", "driver": "actuator_2pos", "label": "快换盘"},
                    {"id": "ToolId", "driver": "tool_id_pins", "label": "工具识别"},
                ],
            },
            {
                "id": "rob",
                "name": "KUKA机器人站",
                "count": 1,
                "role": "robot",
                "devices": [{"id": "Robot", "driver": "robot_job", "label": "KUKA机器人"}],
            },
            {
                "id": "proc",
                "name": "拧紧作业站",
                "count": 1,
                "role": "station",
                "devices": [{"id": "JobDev", "driver": "process_device", "label": "测试作业设备"}],
            },
        ],
        "flows": [
            {
                "id": "f_work",
                "title": "装配工位流程",
                "steps": [
                    {"id": "s1", "kind": "check", "label": "ToolID核验", "device_hint": "工具识别", "condition": "ToolID=TaskToolNo", "on_fail": "retry"},
                    {"id": "s2", "kind": "check", "label": "条件表达检查", "device_hint": "工件光电", "condition": "PartSen.Active AND DoorSen.Active", "on_fail": "skip"},
                    {"id": "s3", "kind": "actuate", "label": "快换盘锁紧/松开", "device_hint": "快换盘", "condition": "锁紧确认=1"},
                    {"id": "s4", "kind": "interlock", "label": "申请共享干涉区", "device_hint": "干涉区仲裁"},
                    {"id": "s5", "kind": "fault", "label": "异常判定", "condition": "NOT PartSen.Active", "on_fail": "skip"},
                ],
            },
            {
                "id": "f_rob",
                "title": "KUKA机器人站流程",
                "steps": [{"id": "r1", "kind": "robot", "label": "机器人执行任务"}],
            },
            {
                "id": "f_proc",
                "title": "拧紧作业站流程",
                "steps": [{"id": "p1", "kind": "process", "label": "拧紧作业"}],
            },
        ],
        "interlocks": [
            {"id": "il_pick_place_mutex", "label": "取放互斥", "status": "confirmed", "category": "mutex"},
            {"id": "il_dual_feedback", "label": "双反馈", "status": "confirmed", "category": "sensor"},
            {"id": "il_zone_release", "label": "干涉区", "status": "confirmed", "category": "safety"},
            {"id": "il_host_dedup", "label": "TaskNo去重", "status": "confirmed", "category": "interface"},
            {"id": "il_power_resume", "label": "断点恢复", "status": "confirmed", "category": "recovery"},
            {"id": "il_safety_readonly", "label": "安全只读", "status": "confirmed", "category": "safety"},
        ],
        "safety": {
            "fault_reaction": "stop",
            "recovery_mode": "resume_step",
            "estop_readonly": True,
            "debounce_ms": 200,
            "default_timeout_ms": 5000,
        },
    }

    files = craft_draft.compile_draft_to_workspace_files("FullBoardCell", draft, blueprint_synthesizer.default_registry_text())
    ws = Workspace.from_files(files)
    st01 = ws.stations["ST01"]
    st02 = ws.stations["ST02"]
    st03 = ws.stations["ST03"]
    st00 = ws.stations["ST00"]

    # Distinct devices preserved
    assert {"PartSen", "DoorSen", "LiftCyl", "ClampCyl", "ToolId"} <= set(st01.devices)
    steps_by_no = {s.step: s for s in st01.steps}

    # ToolID=TaskToolNo + retry
    assert steps_by_no[10].wait == "ToolId.Valid AND ToolId.ToolNo = Host.ToolNo"
    assert "RetryCnt_10" in st01.vars
    assert steps_by_no[10].on_timeout is not None and steps_by_no[10].on_timeout.goto == 15
    assert 15 in steps_by_no

    # Valid AF expression + skip
    assert steps_by_no[20].wait == "PartSen.Active AND DoorSen.Active"
    assert steps_by_no[20].on_timeout is not None and steps_by_no[20].on_timeout.goto == 30

    # std_clamp "快换盘锁紧/松开" compiles to .A
    assert steps_by_no[30].do[0].call == "ClampCyl.A"

    # Interlock step uses Port.Zone_Req & Port.Zone_Grant
    assert any(stmt.set == "Port.Zone_Req" and stmt.value is True for stmt in steps_by_no[40].do)
    assert steps_by_no[40].wait == "Port.Zone_Grant"
    assert "ZoneOwner" in st00.vars
    assert "ST01_Zone_Req_Link" in ws.cell.links
    assert "ST01_Zone_Grant_Link" in ws.cell.links

    # Fault node honors on_fail="skip"
    assert steps_by_no[50].when[0].goto == 60

    # BreakStep written per step & resume_step branches in step 0
    assert "BreakStep" in st01.vars
    assert any(stmt.set == "BreakStep" and stmt.value == 10 for stmt in steps_by_no[10].do)
    assert any(h.goto == 20 and "BreakStep = 20" in h.if_ for h in steps_by_no[0].when)

    # Fault step 999 uses Host.Reset AND NOT Alarm.Active
    assert steps_by_no[999].when[0].if_ == "Host.Reset AND NOT Alarm.Active"
    assert st00.steps[-1].when[0].if_ == "Host.Reset AND NOT Alarm.Active"

    # Robot station uses Robot.RunJob + Robot.Done
    r_step = next(s for s in st02.steps if s.step == 10)
    assert r_step.do[0].call == "Robot.RunJob" and r_step.wait == "Robot.Done"

    # Job device station uses JobDev.Start + JobDev.Done
    p_step = next(s for s in st03.steps if s.step == 10)
    assert p_step.do[0].call == "JobDev.Start" and p_step.wait == "JobDev.Done"

    compiled = af_build.compile_workspace(ws)
    assert compiled["manifest"]["af"]["violations"] == []


def test_craft_compiler_single_station_host_dedup_and_recovery_modes() -> None:
    for mode in ("review_reset", "auto_home", "resume_step"):
        draft = {
            "schema": "opencontrol-craft-draft/2",
            "stations": [{"id": "s1", "name": "单站", "count": 1, "role": "station", "devices": ["保护气缸", "在位光电"]}],
            "flows": [
                {
                    "id": "f1",
                    "title": "取料流程",
                    "steps": [
                        {"id": "a1", "kind": "check", "label": "检测有工具", "device_hint": "在位光电"},
                        {"id": "a2", "kind": "actuate", "label": "保护气缸伸出", "device_hint": "保护气缸"},
                    ],
                }
            ],
            "interlocks": [
                {"id": "il_pick_place_mutex", "label": "互斥", "status": "confirmed", "category": "mutex"},
                {"id": "il_host_dedup", "label": "去重", "status": "confirmed", "category": "interface"},
                {"id": "il_power_resume", "label": "断点", "status": "confirmed", "category": "recovery"},
                {"id": "il_safety_readonly", "label": "安全", "status": "confirmed", "category": "safety"},
            ],
            "safety": {"fault_reaction": "stop", "recovery_mode": mode, "estop_readonly": True},
        }
        files = craft_draft.compile_draft_to_workspace_files(f"Single_{mode}", draft, blueprint_synthesizer.default_registry_text())
        ws = Workspace.from_files(files)
        st01 = ws.stations["ST01"]
        assert "LastTaskNo" in st01.vars
        assert "OpMutexBusy" in st01.vars
        s0 = next(s for s in st01.steps if s.step == 0)
        assert any("LastTaskNo" in h.if_ for h in s0.when)
        assert any("Active" in h.if_ for h in s0.when)
        if mode == "auto_home":
            s900 = next(s for s in st01.steps if s.step == 900)
            assert any(stmt.call and stmt.call.endswith(".B") for stmt in s900.do)


# ------------------------------------------------------------------ Task 4: NL Planner, Scope, & Doc Parser

def test_nl_scope_split_enforcement_step_regex_and_add_device_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    scope = blueprint_nl._scope_defaults("ST01:10")
    assert scope == {"station": "ST01", "step": 10, "link_id": None, "level": "step"}

    res = blueprint_synthesizer.synthesize_blueprint(
        "NLScopeCell",
        "上料站配有上料气缸；加工站配有拧紧机",
        use_llm=False,
        auto_bind_io=False,
    )
    files = res["files"]
    ws = Workspace.from_files(files)

    # Fix "把ST01第20步超时改为3500ms"
    edit_res = blueprint_nl.resolve_nl_intent(
        ws,
        files,
        "NLScopeCell",
        {"kind": "nl", "prompt": "把ST01第20步超时改为3500ms"},
        scope="project",
    )
    assert edit_res["status"] == "resolved"
    assert edit_res["operation"]["kind"] == "step"
    assert edit_res["operation"]["station"] == "ST01"
    assert edit_res["operation"]["step"] == 20
    assert edit_res["operation"]["changes"] == {"timeout_ms": 3500}

    # Fix "在ST01增加一个光电传感器PhotoSen"
    add_res = blueprint_nl.resolve_nl_intent(
        ws,
        files,
        "NLScopeCell",
        {"kind": "nl", "prompt": "在ST01增加一个光电传感器PhotoSen"},
        scope="project",
    )
    assert add_res["status"] == "resolved"
    assert add_res["operation"]["kind"] == "add_device"
    assert add_res["operation"]["station"] == "ST01"
    assert add_res["operation"]["driver"] == "digital_sensor"
    assert add_res["operation"]["label"] == "光电传感器"
    assert add_res["operation"]["device_id"] == "PhotoSen"

    # Enforce conversation station scope when user doesn't mention another station
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: {"model": "m", "api_key": "k", "base_url": "https://api.example.com/v1"})
    monkeypatch.setattr(
        blueprint_nl,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "understood_summary": "误指到ST02",
                "operations": [{"kind": "step", "station": "ST02", "step": 10, "changes": {"timeout_ms": 4000}}],
                "ambiguities": [],
                "missing_slots": [],
                "unmapped_clauses": [],
                "questions": [],
                "candidates": [],
            }),
            {},
        ),
    )
    blocked = blueprint_nl.resolve_nl_intent(
        ws,
        files,
        "NLScopeCell",
        {"kind": "nl", "prompt": "把第10步超时改为4秒", "use_llm": True},
        scope="ST01:10",
    )
    assert blocked["status"] == "clarify"
    assert any("ST01" in c for c in blocked["unmapped_clauses"])


def test_blueprint_docs_filters_non_host_dbs_and_sanitizes_nested_structs() -> None:
    scl = """
DATA_BLOCK "DB_Robot"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   STRUCT
      Cmd : Struct
         ProgNo : Int := 0;
      END_STRUCT;
   END_STRUCT;
BEGIN
END_DATA_BLOCK

DATA_BLOCK "DB_Host_MES"
{ S7_Optimized_Access := 'FALSE' }
VERSION : 0.1
   STRUCT
      Par : Struct
         Recipe : Struct
            TorqueLimit : Real := 12.5;
         END_STRUCT;
      END_STRUCT;
      Sts : Struct
         Ready : Bool := FALSE;
      END_STRUCT;
   END_STRUCT;
BEGIN
END_DATA_BLOCK
""".encode("utf-8")

    parsed = blueprint_docs.parse_db_scl_bytes(scl, "multi_db.scl")
    roles = {b["name"]: b["role"] for b in parsed["db_blocks"]}
    assert roles == {"DB_Robot": "device_db", "DB_Host_MES": "host"}

    # DB_Robot must NOT leak into host_comm
    assert all(item["db_name"] == "DB_Host_MES" for item in parsed["host_comm"])
    by_sym = {item["symbol_path"]: item for item in parsed["host_comm"]}
    assert "Par.Recipe.TorqueLimit" in by_sym
    assert by_sym["Par.Recipe.TorqueLimit"]["field_name"] == "Par_Recipe_TorqueLimit"
    assert by_sym["Sts.Ready"]["field_name"] == "Ready"

    # CSV nested host_comm sanitization
    csv_data = "DB,方向,字段名,数据类型,偏移\nDB_Host,param,A.B.C,Int,0\n".encode("utf-8")
    csv_parsed = blueprint_docs.parse_host_comm_bytes(csv_data, "nested.csv")
    assert csv_parsed["host_comm"][0]["field_name"] == "A_B_C"
    assert csv_parsed["host_comm"][0]["symbol_path"] == "A.B.C"
