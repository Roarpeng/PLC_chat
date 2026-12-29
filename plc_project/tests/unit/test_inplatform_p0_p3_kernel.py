"""Comprehensive tests for P0-P3 kernel, macros, templates, and Step 4 review generalization."""
from __future__ import annotations

import json
from pathlib import Path
from shutil import copytree
from typing import Any

import pytest
import yaml

from gateway.app.services.plc import flow_template_service
from plc_engine.af.flow_templates import get_template
from plc_engine.af.methods import feedback, library, resources as res_methods, service
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.replay import _station_uses_packml, replay_cell, replay_scenario, workspace_uses_packml
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.hardware.bindings import HardwareBindingSpec, TaskConfigSpec
from plc_engine.hardware.fit_check import check_hardware_fit
from plc_engine.ir import extract_af_ir
from plc_engine.targets import iron
from plc_engine.targets.projection import project as project_exec

PLC_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = PLC_ROOT / "plc_engine" / "af" / "station" / "drivers" / "af-driver-registry.yaml"


def _reg() -> str:
    return REGISTRY_PATH.read_text(encoding="utf-8")


def _base_files(
    *,
    cell_extra: dict[str, Any] | None = None,
    station_extra: dict[str, Any] | None = None,
) -> dict[str, str]:
    cell: dict[str, Any] = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "KernelCell",
        "stations": {1: "工位1"},
        "components": {"元件1": {"station": 1, "number": 1}},
        "problems": {"动作超时": 1, "数据非法": 7},
        "signals": {},
    }
    if cell_extra:
        cell.update(cell_extra)
    st: dict[str, Any] = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "name": "工位1",
        "steps": [
            {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 10},
            {"step": 10, "name": "运行", "wait": "TRUE", "next": 0},
        ],
    }
    if station_extra:
        st.update(station_extra)
    return {
        "af-driver-registry.yaml": _reg(),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st, allow_unicode=True, sort_keys=False),
    }


# ---------------- 1. Tooling Macro Sync ----------------

def test_graphflow_macros_match_agents_md() -> None:
    macros_doc = json.loads((PLC_ROOT / ".graphflow" / "macros.json").read_text(encoding="utf-8"))
    by_id = {m["id"]: m for m in macros_doc["macros"]}
    assert "launch_plc_stack" in by_id
    assert "stop_plc_stack" in by_id
    assert "status_plc_stack" in by_id
    assert "devctl.py up gateway" in by_id["launch_plc_stack"]["steps"][0]
    assert "devctl.py up web" in by_id["launch_plc_stack"]["steps"][0]
    assert "devctl.py down --all" in by_id["stop_plc_stack"]["steps"][0]
    assert "devctl.py status" in by_id["status_plc_stack"]["steps"][0]
    for mid in ("launch_plc_stack", "stop_plc_stack", "status_plc_stack"):
        assert (PLC_ROOT / by_id[mid]["scriptPath"]).is_file()


# ---------------- 2. Port optionality, Host.cmds, external_dbs, with_binding tasks ----------------

def test_port_optionality_and_strict_unlinked_default() -> None:
    # Strict when both unlinked_allowed=False and port.optional=False
    strict_files = _base_files(
        station_extra={
            "unlinked_allowed": False,
            "ports": {"InA": {"direction": "in", "type": "Bool"}},
        }
    )
    with pytest.raises(SpecError) as exc:
        Workspace.from_files(strict_files)
    assert exc.value.diagnostics[0]["code"] == "unlinked_port"

    # Optional port passes even when unlinked_allowed=False
    opt_files = _base_files(
        station_extra={
            "unlinked_allowed": False,
            "ports": {"InA": {"direction": "in", "type": "Bool", "optional": True}},
        }
    )
    ws_opt = Workspace.from_files(opt_files)
    assert ws_opt.stations["ST01"].ports["InA"].optional is True


def test_host_cmds_and_external_dbs_in_validator_and_scl() -> None:
    files = _base_files(
        cell_extra={
            "host": {
                "cmds": {
                    "ModeAuto": {"type": "Bool", "comment": "自动模式命令", "offset": "0.3", "init": False},
                    "TargetRecipe": {"type": "Int", "comment": "目标配方号", "init": 1},
                }
            },
            "external_dbs": {
                "DB_Recipe": {
                    "fields": {
                        "RecipeId": {"type": "Int", "comment": "配方编号", "init": 1},
                        "EnableCheck": "Bool",
                    }
                }
            },
        },
        station_extra={
            "steps": [
                {"step": 0, "name": "空闲", "wait": "Host.Start AND Host.ModeAuto AND (Host.TargetRecipe > 0)", "next": 10},
                {"step": 10, "name": "运行", "wait": "TRUE", "next": 0},
            ]
        },
    )
    ws = Workspace.from_files(files)
    assert ws.cell.host.cmds["ModeAuto"].type == "Bool"
    assert "DB_Recipe" in ws.cell.external_dbs

    from plc_engine.af.station.frame_blocks import host_db, telegram_dbs
    from plc_engine.af.station.frame import Em
    from plc_engine.af.station.scope import Scope, station_names

    host_scl = host_db(ws)
    assert "Start : Bool" in host_scl
    assert "Cancel : Bool" in host_scl
    assert "Reset : Bool" in host_scl
    assert "ModeAuto : Bool := FALSE;" in host_scl
    assert "TargetRecipe : Int := 1;" in host_scl

    names = station_names(ws)["ST01"]
    sc = Scope(ws, ws.stations["ST01"], ws.plans["ST01"], names)
    em = Em(ws, ws.stations["ST01"], ws.plans["ST01"], names, sc)
    tdbs = telegram_dbs([em])
    assert "DB_Recipe" in tdbs
    assert any("RecipeId : Int := 1;" in line for line in tdbs["DB_Recipe"])
    assert any("EnableCheck : Bool;" in line for line in tdbs["DB_Recipe"])

    # Invalid Host.<unknown> still rejected
    bad = _base_files(
        station_extra={
            "steps": [
                {"step": 0, "name": "空闲", "wait": "Host.NoSuchCmd", "next": 0},
            ]
        }
    )
    with pytest.raises(SpecError):
        Workspace.from_files(bad)


def test_with_binding_propagates_tasks_to_ir_and_fit_check() -> None:
    ws = Workspace.from_files(_base_files())
    binding = HardwareBindingSpec(
        binding_id="fast_s7_1511",
        target="siemens",
        controller_model_id="siemens_s7_1511",
        tasks=[TaskConfigSpec(name="FastOB", type="cyclic", interval="T#1ms", priority=5)],
    )
    bound_ws = ws.with_binding(binding)
    ir = extract_af_ir(bound_ws)
    assert bound_ws.spec_hash() == ws.spec_hash()
    assert ir.ir_hash() == extract_af_ir(ws).ir_hash()
    assert any(t.name == "FastOB" and t.interval == "T#1ms" for t in getattr(bound_ws, "_binding_tasks", ()))

    safety = {
        "controller_model_id": "siemens_s7_1511",
        "safety_channels": [
            {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%I0.0"}
        ],
    }
    fit_ws = check_hardware_fit(bound_ws, safety)
    assert fit_ws["passed"] is False
    assert any(f["code"] == "H006_CYCLE_TIME_TOO_FAST" for f in fit_ws["findings"])

    fit_prof = check_hardware_fit(
        ir,
        {**safety, "tasks": [t.model_dump() for t in bound_ws._binding_tasks]},
    )
    assert fit_prof["passed"] is False
    assert any(f["code"] == "H006_CYCLE_TIME_TOO_FAST" for f in fit_prof["findings"])


# ---------------- 3. Auto-PackML Replay ----------------

def test_auto_packml_replay_on_stop_hold_and_explicit_false() -> None:
    files = _base_files(
        station_extra={
            "stop_step": 900,
            "steps": [
                {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
                {
                    "step": 10,
                    "name": "运行",
                    "when": [
                        {"if": "Host.Cancel", "alarm": {"component": "元件1", "problem": "数据非法", "reaction": "stop"}},
                    ],
                    "after": "T#1s",
                    "next": 0,
                },
                {"step": 900, "name": "受控停机", "after": "T#100ms", "next": 0},
                {"step": 999, "name": "故障", "no_guard": True, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
        }
    )
    ws = Workspace.from_files(files)
    assert _station_uses_packml(ws.stations["ST01"]) is True
    assert workspace_uses_packml(ws) is True
    assert workspace_uses_packml(ws, "ST01") is True

    # Default packml=None without hmi preserves ValueError contract (test_workflow.py)
    with pytest.raises(ValueError, match="stop"):
        replay_cell(ws, [{"host": {"Start": True}}, {"host": {"Cancel": True}}])

    # Explicit packml=True or hmi-triggered PackML succeeds on stop/hold/suspend
    res_sc = replay_scenario(
        ws,
        "ST01",
        [{"host": {"Start": True}}, {"host": {"Cancel": True}}, {"host": {}}],
        packml=True,
    )
    assert res_sc["simulation_scope"]["packml"] is True
    assert res_sc["trace"][1]["step"] == 900

    res_cell = replay_cell(
        ws,
        [{"host": {"Start": True}}, {"host": {"Cancel": True}}, {"host": {}}],
        packml=True,
    )
    assert res_cell["simulation_scope"]["packml"] is True
    assert res_cell["trace"][1]["stations"]["ST01"]["step"] == 900

    # Explicit packml=False keeps raising ValueError
    with pytest.raises(ValueError, match="stop"):
        replay_scenario(ws, "ST01", [{"host": {"Start": True}}, {"host": {"Cancel": True}}], packml=False)
    with pytest.raises(ValueError, match="stop"):
        replay_cell(ws, [{"host": {"Start": True}}, {"host": {"Cancel": True}}], packml=False)


# ---------------- 4. Custom Templates, wire_to_scheduler, tune preservation, auto_apply ----------------

def test_save_any_station_as_custom_template_and_materialize_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    files = _base_files(
        cell_extra={
            "host": {
                "status": {
                    "StepNow": {"type": "Int", "value": "Step"},
                }
            },
            "signals": {
                "ST01_Sens": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "label": "ST01 检测"},
                "ST01_Out": {"dir": "Q", "type": "Bool", "station": 1, "component": "元件1", "label": "ST01 输出"},
            },
        },
        station_extra={
            "devices": {"Sen": {"driver": "digital_sensor", "label": "传感器", "io": {"i_bRaw": "ST01_Sens"}}},
            "vars": {"CycleCnt": "Int"},
            "ports": {"Ready": {"id": "ST01.Ready", "direction": "out", "type": "Bool"}},
            "sequences": {"SUB": 100},
            "guards": [{"if": "CycleCnt > 99", "alarm": {"component": "元件1", "problem": "数据非法"}}],
            "tool": {"signal": "ST01_Out", "allow": "Sen.Active"},
            "stop_step": 900,
            "steps": [
                {"step": 0, "name": "待命", "do": [{"set": "CycleCnt", "value": 0}], "wait": "Host.Start AND Sen.Active", "next": 10},
                {"step": 10, "name": "调用子流程", "call": "SUB", "tool_on": True, "next": 0},
                {"step": 100, "name": "子流程", "do": [{"set": "CycleCnt", "value": "CycleCnt + 1"}], "return": True},
                {"step": 900, "name": "停止", "wait": "TRUE", "next": 0},
                {"step": 999, "name": "故障", "no_guard": True, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
        },
    )
    # Zero flow_nodes station saves & materializes cleanly onto ST02 with remapped ST02_* signals
    saved = flow_template_service.save_station_as_custom_template(
        files, "ST01", {"name": "定制工艺站", "keywords": ["定制工艺"]}
    )
    assert saved["has_snapshot"] is True
    out = flow_template_service.instantiate_flow_node(
        files, "SnapCell", {"template_id": saved["id"], "name": "二号定制站"}
    )
    ws_out = Workspace.from_files(out)
    assert "ST02" in ws_out.stations
    st2 = ws_out.stations["ST02"]
    assert "CycleCnt" in st2.vars
    assert "SUB" in st2.sequences
    assert st2.stop_step == 900
    assert st2.devices["Sen"].io["i_bRaw"] == "ST02_Sens"
    assert st2.tool is not None and st2.tool.signal == "ST02_Out"
    assert len(st2.guards) == 1
    assert len(compile_workspace(ws_out).blocks) > 0
    flow_template_service.delete_custom_template(saved["id"])


def test_wire_to_scheduler_false_and_true_and_tune_preservation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))

    # 1. wire_to_scheduler=False -> NO dead ST00
    rest_tpl = get_template("std.tool_rest_station")
    assert rest_tpl is not None
    rest_no_sched = rest_tpl.instantiate({}, "NoSchedRest", mode="station_only", wire_to_scheduler=False)
    ws_no = Workspace.from_files(rest_no_sched)
    assert "ST00" not in ws_no.stations

    # 2. wire_to_scheduler=True -> real ST00 + handshakes + links + runnable replay
    rest_wired = rest_tpl.instantiate(
        {},
        "WiredRest",
        mode="station_only",
        profile={"has_dock": False, "has_tool_id": False, "part_sensor": "single"},
        params={"debounce_ms": 20},
        wire_to_scheduler=True,
    )
    ws_rw = Workspace.from_files(rest_wired)
    assert "ST00" in ws_rw.stations
    assert "HS_Rest_ST01_Op" in ws_rw.cell.handshakes
    assert len(compile_workspace(ws_rw).blocks) > 0

    work_tpl = get_template("std.general_work_station")
    assert work_tpl is not None
    work_wired = work_tpl.instantiate(
        {},
        "WiredWork",
        mode="station_only",
        profile={"has_fixture": False, "has_part_sensor": False},
        params={"work_dwell_ms": 20},
        wire_to_scheduler=True,
    )
    ws_ww = Workspace.from_files(work_wired)
    assert "ST00" in ws_ww.stations
    assert "HS_Sched_ST01" in ws_ww.cell.handshakes
    sim = replay_cell(ws_ww, [{"host": {"Start": i == 0}, "dt_ms": 50} for i in range(15)])
    assert not sim["handshake_violations"]
    assert sim["trace"][-1]["handshakes"]["HS_Sched_ST01"]["transactions"] >= 1

    # 3. tune_flow_node preserves instances[*].devices, params, custom extra devices, and user steps
    multi_work = work_tpl.instantiate({}, "MultiWork", mode="station_only", instance_count=2)
    t01 = yaml.safe_load(multi_work["stations/T01.yaml"])
    t01["instances"][0]["devices"]["PartPresent"]["device_id"] = "CUSTOM-BG-01"
    t01["instances"][0]["devices"]["PartPresent"]["location"] = "ZoneA-Slot1"
    t01["devices"]["PartPresent"]["params"] = {"i_tOnDelay": "T#88ms"}
    t01["devices"]["AuxLamp"] = {"driver": "digital_sensor", "label": "辅助传感", "io": {"i_bRaw": "ST01_PartPresent_In"}}
    for s in t01["steps"]:
        if s["step"] == 40:
            s["next"] = 55
    t01["steps"].append({"step": 55, "name": "用户自定义步", "wait": "TRUE", "next": 0})
    multi_work["stations/T01.yaml"] = yaml.safe_dump(t01, allow_unicode=True, sort_keys=False)

    tuned = flow_template_service.tune_flow_node(
        multi_work,
        {"station": "ST01", "node_id": "fn_work_T01", "params": {"work_dwell_ms": 300}},
    )
    t01_after = yaml.safe_load(tuned["stations/T01.yaml"])
    assert t01_after["instances"][0]["devices"]["PartPresent"]["device_id"] == "CUSTOM-BG-01"
    assert t01_after["instances"][0]["devices"]["PartPresent"]["location"] == "ZoneA-Slot1"
    assert t01_after["devices"]["PartPresent"]["params"] == {"i_tOnDelay": "T#88ms"}
    assert "AuxLamp" in t01_after["devices"]
    assert any(s["step"] == 40 and s.get("next") == 55 for s in t01_after["steps"])
    assert any(s["step"] == 55 for s in t01_after["steps"])


def test_auto_apply_skips_std_work_when_real_steps_exist() -> None:
    files = _base_files(
        station_extra={
            "name": "视觉检测装配站",
            "steps": [
                {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 10},
                {"step": 10, "name": "拍照检测", "wait": "TRUE", "next": 20},
                {"step": 20, "name": "输出合格", "wait": "TRUE", "next": 0},
            ],
        }
    )
    updated, applied = flow_template_service.auto_apply_recommended_flow_templates(files, "WorkCell", "视觉检测装配")
    assert all(a["template_id"] != "std.general_work_station" for a in applied)
    ws = Workspace.from_files(updated)
    assert all(s.step < 100 for s in ws.stations["ST01"].steps)


# ---------------- 5. Step 4 Kernel Generalization ----------------

def test_coordination_accepts_std_rest_fault_reset_and_skips_reserved() -> None:
    rest_tpl = get_template("std.tool_rest_station")
    assert rest_tpl is not None
    files = rest_tpl.instantiate(
        {},
        "CoordRestCell",
        mode="station_only",
        profile={"has_dock": False, "has_tool_id": False, "part_sensor": "single"},
        wire_to_scheduler=False,
    )
    files = rest_tpl.instantiate(
        files,
        "CoordRestCell",
        mode="station_only",
        profile={"has_dock": False, "has_tool_id": False, "part_sensor": "single"},
        wire_to_scheduler=False,
    )
    cell = yaml.safe_load(files["cell.yaml"])
    # Add reserved station ST09 without fault step + 2 active members in coordination policy
    cell["stations"][9] = "预留工位"
    cell["coordination"] = {
        "timeout_ms": 2000,
        "priority": "listed",
        "recovery": "review_reset",
        "source": "test",
        "resources": [
            {
                "name": "RestGate",
                "members": [
                    {"station": "ST01", "request": [10], "hold": [20], "release": {"Port.Op_Done": True}},
                    {"station": "ST02", "request": [10], "hold": [20], "release": {"Port.Op_Done": True}},
                ],
            }
        ],
    }
    for sid in ("ST01", "ST02"):
        st_doc = yaml.safe_load(files[f"stations/{sid}.yaml"])
        for s in st_doc["steps"]:
            if s["step"] == 10:
                s.pop("do", None)
                s.pop("when", None)
                s.pop("then", None)
                s["wait"] = "TRUE"
        files[f"stations/{sid}.yaml"] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)
    st09 = {
        "schema": "station/1",
        "station": "ST09",
        "number": 9,
        "reserved": True,
        "steps": [{"step": 0, "name": "预留", "next": 0}],
    }
    files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
    files["stations/ST09.yaml"] = yaml.safe_dump(st09, allow_unicode=True, sort_keys=False)

    ws = Workspace.from_files(files)
    assert ws.coordination is not None


def test_resources_recover_without_taskno_or_finished() -> None:
    files = _base_files(
        cell_extra={
            "stations": {1: "站1", 2: "站2"},
            "links": {
                "Req": {"source": "ST01.Req", "target": "ST02.ReqIn", "relation": "交接", "role": "request"},
                "Ack": {"source": "ST02.Ack", "target": "ST01.AckIn", "relation": "交接", "role": "ack"},
            },
            "handshakes": {
                "HS": {"relation": "交接", "request": "Req", "ack": "Ack"}
            },
        },
        station_extra={
            "ports": {"Req": {"direction": "out", "type": "Bool"}, "AckIn": {"direction": "in", "type": "Bool"}},
            "steps": [
                {"step": 0, "when": [{"if": "Host.Start", "goto": 10}]},
                {"step": 10, "do": [{"set": "Port.Req", "value": True}], "next": 20},
                {"step": 20, "wait": "Port.AckIn", "next": 30},
                {"step": 30, "do": [{"set": "Port.Req", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
                {"step": 999, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
        },
    )
    st02 = {
        "schema": "station/1",
        "station": "ST02",
        "number": 2,
        "ports": {"ReqIn": {"direction": "in", "type": "Bool"}, "Ack": {"direction": "out", "type": "Bool"}},
        "steps": [
            {"step": 0, "when": [{"if": "Port.ReqIn", "goto": 10}]},
            {"step": 10, "do": [{"set": "Port.Ack", "value": True}], "next": 20},
            {"step": 20, "wait": "NOT Port.ReqIn", "next": 30},
            {"step": 30, "do": [{"set": "Port.Ack", "value": False}], "next": 0},
            {"step": 999, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
        ],
    }
    files["stations/ST02.yaml"] = yaml.safe_dump(st02, allow_unicode=True, sort_keys=False)
    ws = Workspace.from_files(files)
    trace = replay_cell(ws, [{"host": {"Start": i == 0}} for i in range(10)])["trace"]
    zone = res_methods.Resource(
        name="Z",
        members=[
            res_methods.Claim(station="ST01", request=[30], hold=[10], release={"Port.AckIn": True}),
            res_methods.Claim(station="ST02", request=[10], hold=[20], release={"Port.ReqIn": False}),
        ],
    )
    scenario = res_methods.Scenario(resources=[zone])
    report = res_methods.analyze(ws, scenario, trace)
    cp = res_methods.Checkpoint(station="ST02", pause=2, inspect=8, owner="controller", point=10)
    rec = res_methods.recover(ws, scenario, trace, report, cp)
    assert rec["eligible"] is True
    assert rec["step_completed_scan"] is not None


def test_feedback_targets_expanded_patterns_and_library_archive_and_service_events(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    files = _base_files(
        cell_extra={
            "signals": {
                "S1": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                "S2": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                "CA": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                "CB": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
            }
        },
        station_extra={
            "devices": {
                "Sen1": {"driver": "digital_sensor", "io": {"i_bRaw": "S1"}},
                "Sen2": {"driver": "digital_sensor", "io": {"i_bRaw": "S2"}},
                "Cyl": {"driver": "actuator_2pos", "io": {"i_bAtA": "CA", "i_bAtB": "CB"}},
            },
            "steps": [
                {"step": 0, "wait": "Sen1.Active AND Sen2.Active", "stable_ms": 50, "next": 10},
                {"step": 10, "wait": "(Sen1.Active AND NOT Sen2.Active) AND Cyl.AtA", "stable_ms": 50, "next": 20},
                {"step": 20, "wait": "Cyl.AtA AND NOT Cyl.AtB", "stable_ms": 50, "next": 0},
            ],
        },
    )
    ws = Workspace.from_files(files)
    tgts = feedback.targets(ws)
    assert {(t["step"], tuple(t["inputs"]), t["rule"]) for t in tgts} == {
        (0, ("S1", "S2"), "both"),
        (10, ("S1", "S2"), "both"),
        (20, ("CA", "CB"), "both"),
    }

    # service.project_task_events
    ev_res = service.project_task_events(ws)
    assert ev_res["accepted"] == [3]
    assert ev_res["blocked"] == []
    assert ev_res["pending"] is False

    # library archive skip + methods_archive fallback
    proj_dir = tmp_path / "proj"
    (proj_dir / "methods").mkdir(parents=True)
    (proj_dir / "methods_archive").mkdir(parents=True)
    folder = copytree(library.CATALOG, tmp_path / "catalog")
    monkeypatch.setattr(library, "CATALOG", folder)
    base_rule = json.loads((folder / "dual_feedback.v1.json").read_text(encoding="utf-8"))
    custom_rule = {**base_rule, "id": "custom_check", "title": "归档测试"}
    (proj_dir / "methods" / "custom_check.v1.json").write_text(json.dumps(custom_rule), encoding="utf-8")
    locked = library.lock(proj_dir)
    custom_ref = next(r for r in locked if r["id"] == "custom_check")

    # Archive by moving to methods_archive with approval="archived"
    (proj_dir / "methods" / "custom_check.v1.json").unlink()
    (proj_dir / "methods_archive" / "custom_check.v1.json").write_text(
        json.dumps({**custom_rule, "approval": "archived"}), encoding="utf-8"
    )
    assert all(r["id"] != "custom_check" for r in library.lock(proj_dir))
    resolved = library.resolve(proj_dir, locked)
    assert any(item["ref"] == custom_ref for item in resolved)


def test_iron_status_probe_targets_and_broadened_probes() -> None:
    st_info = iron.iron_status()
    assert set(st_info.keys()) >= {"available", "version", "tool_dir", "tools"}

    # STD-REST#70 + compound AND + outer parens + actuator_2pos
    rest_tpl = get_template("std.tool_rest_station")
    assert rest_tpl is not None
    rest_files = rest_tpl.instantiate(
        {},
        "IronRest",
        mode="station_only",
        profile={"has_dock": True, "part_sensor": "dual", "has_tool_id": True},
        wire_to_scheduler=False,
    )
    model_rest = project_exec(rest_files)
    probe_list = iron.list_probe_targets(model_rest)
    assert any(t["kind"] == "predicate" and t["step"] == 70 and t["runnable"] is True for t in probe_list)

    # 2-station handshake with external IO + devices + step 999 no_guard
    files_hs = _base_files(
        cell_extra={
            "stations": {1: "站1", 2: "站2"},
            "signals": {"InS": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"}},
            "links": {
                "Req": {"source": "ST01.Req", "target": "ST02.ReqIn", "relation": "交接", "role": "request"},
                "Ack": {"source": "ST02.Ack", "target": "ST01.AckIn", "relation": "交接", "role": "ack"},
            },
            "handshakes": {"HS": {"relation": "交接", "request": "Req", "ack": "Ack"}},
        },
        station_extra={
            "devices": {"Sen": {"driver": "digital_sensor", "io": {"i_bRaw": "InS"}}},
            "ports": {"Req": {"direction": "out", "type": "Bool"}, "AckIn": {"direction": "in", "type": "Bool"}},
            "steps": [
                {"step": 0, "when": [{"if": "Host.Start AND Sen.Active", "goto": 10}]},
                {"step": 10, "do": [{"set": "Port.Req", "value": True}], "next": 20},
                {"step": 20, "wait": "Port.AckIn", "next": 30},
                {"step": 30, "do": [{"set": "Port.Req", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
                {"step": 999, "no_guard": True, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
        },
    )
    files_hs["stations/ST02.yaml"] = yaml.safe_dump(
        {
            "schema": "station/1",
            "station": "ST02",
            "number": 2,
            "ports": {"ReqIn": {"direction": "in", "type": "Bool"}, "Ack": {"direction": "out", "type": "Bool"}},
            "steps": [
                {"step": 0, "when": [{"if": "Port.ReqIn", "goto": 10}]},
                {"step": 10, "do": [{"set": "Port.Ack", "value": True}], "next": 20},
                {"step": 20, "wait": "NOT Port.ReqIn", "next": 30},
                {"step": 30, "do": [{"set": "Port.Ack", "value": False}], "next": 0},
                {"step": 999, "no_guard": True, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
        },
        allow_unicode=True,
        sort_keys=False,
    )
    model_hs = project_exec(files_hs)
    hs_targets = iron.list_probe_targets(model_hs)
    assert any(t["kind"] == "handshake" and set(t["station_pair"]) == {"ST01", "ST02"} for t in hs_targets)

    if st_info["available"]:
        pred_res = iron.predicate(
            model_rest,
            "ST01",
            70,
            [{"a": True, "b": False, "dt_ms": 100}],
        )
        assert pred_res["first_difference"] is None
        hs_res = iron.handshake(model_hs, ([True] * 8 + [False]) * 2, station_pair=("ST01", "ST02"))
        assert hs_res["first_difference"] is None
