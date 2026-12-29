"""Regression tests for Audit Batch 1 & 2 kernel, templates, IO overlap, IR, lint, and review fixes."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest
import yaml

from gateway.app.services.plc import flow_template_service, mode_analysis, station_review
from plc_engine.af.flow_templates import get_template
from plc_engine.af.methods import resources as res_methods
from plc_engine.af.station import coordination, expr, graph, lint
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.replay import StationReplay
from plc_engine.af.station.schema_models import find_io_overlaps, parse_io_address
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.hardware.bindings import HardwareBindingSpec
from plc_engine.ir import extract_af_ir
from plc_engine.targets.projection import project as project_exec

REGISTRY_PATH = Path(__file__).resolve().parents[2] / "plc_engine" / "af" / "station" / "drivers" / "af-driver-registry.yaml"


def _minimal_cell(**extra: Any) -> dict[str, Any]:
    cell: dict[str, Any] = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "AuditCell",
        "stations": {1: "工位1"},
        "components": {"元件1": {"station": 1, "number": 1}},
        "problems": {"动作超时": 1},
        "signals": {},
    }
    cell.update(extra)
    return cell


def _minimal_ws_files(*, cell_extra: dict[str, Any] | None = None, station_extra: dict[str, Any] | None = None) -> dict[str, str]:
    cell = _minimal_cell(**(cell_extra or {}))
    st: dict[str, Any] = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "name": "工位1",
        "steps": [
            {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 10},
            {"step": 10, "name": "执行", "wait": "TRUE", "next": 0},
        ],
    }
    if station_extra:
        st.update(station_extra)
    return {
        "af-driver-registry.yaml": REGISTRY_PATH.read_text(encoding="utf-8"),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st, allow_unicode=True, sort_keys=False),
    }


# ---------------- 1. STD-REST safety & logic ----------------

def test_tool_rest_dock_wiring_mutex_guards_exclusive_zero_and_attach_existing() -> None:
    tpl = get_template("std.tool_rest_station")
    assert tpl is not None
    files = tpl.instantiate(
        {},
        "RestSafetyCell",
        name="安全休息位",
        mode="station_only",
        profile={"has_dock": True, "part_sensor": "dual", "has_tool_id": True, "exclusive_slot": True},
        params={"bound_tool_id": 0, "debounce_ms": 20, "t_dock_ms": 1000, "t_handover_ms": 3000, "t_settle_ms": 20},
    )
    ws = Workspace.from_files(files)
    st = ws.stations["ST01"]
    # Dock_AtOpen wires to i_bProtExtPos with i_bProtHasFeedback=True; Dock_AtClose wires to DockCloseSen
    assert st.devices["Dock"].params.get("i_bProtHasFeedback") is True
    assert st.devices["Dock"].io["i_bProtExtPos"] == "ST01_Dock_AtOpen"
    assert st.devices["Dock"].io["i_bToolPosA"] == "ST01_PartPresent_In"
    assert st.devices["Dock"].io["i_bToolPosB"] == "ST01_PartPresent_In"
    assert st.devices["DockCloseSen"].io["i_bRaw"] == "ST01_Dock_AtClose"
    assert any("PartPresent.Active AND PartEmpty.Active" in g.if_ for g in st.guards)
    # S30 checks Req_Place and S70 checks Req_Pick
    s30 = next(s for s in st.steps if s.step == 30)
    s70 = next(s for s in st.steps if s.step == 70)
    assert any(h.if_ == "Port.Req_Place" for h in s30.when)
    assert any(h.if_ == "Port.Req_Pick" for h in s70.when)

    # exclusive_slot=True with bound_tool_id=0 rejects Place instead of silently allowing all tools
    r = StationReplay(ws, "ST01")
    idle_ports = {"Req_Pick": False, "Req_Place": False, "Req_ToolID": 0, "Op_Done": False, "Reset": False}
    status = {
        "Alarm.Active": False,
        "Dock.Closed": True,
        "DockCloseSen.Active": True,
        "Dock.Opened": False,
        "PartPresent.Active": False,
        "PartEmpty.Active": True,
        "ToolId.Valid": False,
        "ToolId.ToolNo": 0,
    }
    for _ in range(5):
        r.scan(status=status, ports=idle_ports, dt_ms=30)
        if r.step == 5 and r.previous_step == 5:
            break
    r.scan(status=status, ports={**idle_ports, "Req_Place": True, "Req_ToolID": 1}, dt_ms=30)
    assert r.step == 999
    assert r.ports["ErrorID"] == 10124

    # Port.Reset clears ErrorID and returns to step 0
    r.scan(status=status, ports={**idle_ports, "Reset": True}, dt_ms=30)
    assert r.step == 0
    assert r.ports["ErrorID"] == 0

    # Stale Current_ToolID cleared when PartPresent.Active AND NOT ToolId.Valid
    status_present = {**status, "PartPresent.Active": True, "PartEmpty.Active": False, "ToolId.Valid": True, "ToolId.ToolNo": 3}
    for _ in range(6):
        r.scan(status=status_present, ports=idle_ports, dt_ms=30)
    assert r.ports["Current_ToolID"] == 3
    status_lost_id = {**status_present, "ToolId.Valid": False, "ToolId.ToolNo": 0}
    for _ in range(6):
        r.scan(status=status_lost_id, ports=idle_ports, dt_ms=30)
    assert r.ports["Current_ToolID"] == 0

    # attach_existing updates fault step 999 with ErrorID, Port.Reset, and output clears
    base_files = _minimal_ws_files(
        station_extra={
            "steps": [
                {"step": 0, "name": "空闲", "when": []},
                {"step": 999, "name": "故障", "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
            "fault_step": 999,
        }
    )
    attached = tpl.instantiate(base_files, "AttachCell", mode="attach_existing", station_id="ST01")
    ws_att = Workspace.from_files(attached)
    s999 = next(s for s in ws_att.stations["ST01"].steps if s.step == 999)
    assert any(st.set == "Port.Allow_Pick" and st.value is False for st in s999.do)
    assert any("Port.Reset" in h.if_ for h in s999.when)
    assert any(h.if_ == "Alarm.Active" for h in s999.when)


# ---------------- 2. Canonical IO address & byte/bit overlap ----------------

def test_parse_io_address_and_find_io_overlaps() -> None:
    for bad in ("", "%I0.8", "%Q2.9", "%I10", "%IB0.1", "%IX0", "%IW0.1", "%M0.0"):
        with pytest.raises(SpecError):
            parse_io_address(bad)

    p1 = parse_io_address("%I00.0")
    p2 = parse_io_address("%IX0.0")
    assert p1["canonical"] == "%I0.0"
    assert p1["canonical"] == p2["canonical"]
    assert p1["iec_canonical"] == "%IX0.0" == p2["iec_canonical"]
    assert (p1["area"], p1["start_bit"], p1["end_bit"]) == ("I", 0, 1)

    pw = parse_io_address("%IW0")
    assert (pw["area"], pw["start_bit"], pw["end_bit"]) == ("I", 0, 16)
    pb = parse_io_address("%IB1")
    assert (pb["area"], pb["start_bit"], pb["end_bit"]) == ("I", 8, 16)
    pd = parse_io_address("%ID0")
    assert (pd["area"], pd["start_bit"], pd["end_bit"]) == ("I", 0, 32)

    with pytest.raises(SpecError):
        parse_io_address("%IX0.0", target_family="siemens")
    assert parse_io_address("%IX0.0", target_family="codesys")["canonical"] == "%I0.0"
    assert parse_io_address("%I*", target_family="twincat3")["is_wildcard"] is True
    with pytest.raises(SpecError):
        parse_io_address("%I*", target_family="codesys")

    overlaps = find_io_overlaps([
        ("w0", "I", "%IW0"),
        ("bit0", "I", "%I0.0"),
        ("b1", "I", "%IB1"),
        ("w1", "I", "%IW1"),
        ("d0", "I", "%ID0"),
        ("b2", "I", "%IB2"),
        ("b4", "I", "%IB4"),
        ("q0", "Q", "%Q0.0"),
        ("tc1", "I", "%I*"),
        ("tc2", "I", "%I*"),
    ])
    pairs = {frozenset((ov["first_name"], ov["second_name"])) for ov in overlaps}
    assert frozenset({"w0", "bit0"}) in pairs
    assert frozenset({"w0", "b1"}) in pairs
    assert frozenset({"w0", "w1"}) in pairs
    assert frozenset({"w0", "d0"}) in pairs
    assert frozenset({"w1", "b2"}) in pairs
    assert all("b4" not in pair for pair in pairs)
    assert all("q0" not in pair and "tc1" not in pair and "tc2" not in pair for pair in pairs)


def test_check_cell_overlaps_and_workspace_with_binding() -> None:
    files = _minimal_ws_files(
        cell_extra={
            "signals": {
                "WordIn": {"dir": "I", "type": "Int", "station": 1, "component": "元件1", "address": "%IW0"},
                "BitIn": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.3"},
            }
        }
    )
    with pytest.raises(SpecError) as exc:
        Workspace.from_files(files)
    assert exc.value.diagnostics[0]["code"] == "io_address_overlap"

    base_files = _minimal_ws_files(
        cell_extra={
            "signals": {
                "SigIn": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
            }
        }
    )
    ws = Workspace.from_files(base_files)
    b_codesys = HardwareBindingSpec(
        binding_id="cs",
        target="codesys",
        io_bindings={"SigIn": {"address": "%IX0.0"}},
    )
    assert ws.with_binding(b_codesys).cell.signals["SigIn"].address == "%IX0.0"

    b_tc3 = HardwareBindingSpec(
        binding_id="tc3",
        target="twincat3",
        io_bindings={"SigIn": {"address": "%I*"}},
    )
    assert ws.with_binding(b_tc3).cell.signals["SigIn"].address == "%I*"

    b_unknown = HardwareBindingSpec(
        binding_id="bad",
        target="siemens",
        io_bindings={"NonExistentSig": {"address": "%I0.0"}},
    )
    with pytest.raises(SpecError):
        ws.with_binding(b_unknown)


# ---------------- 3. STD-P&P & Flow Template Service ----------------

@pytest.mark.parametrize("count", [1, 4, 5, 8])
def test_std_pick_place_multi_instance_no_step_collision(count: int) -> None:
    tpl = get_template("std.pick_place_station")
    assert tpl is not None
    files = tpl.instantiate(
        {},
        f"Cell{count}",
        name="多工位",
        mode="pair",
        instance_count=count,
        profile={"controller": "plc_direct", "has_fixture": True},
    )
    ws = Workspace.from_files(files)
    assert len(compile_workspace(ws).blocks) > 0


def test_pick_place_dual_to_single_and_station_only_and_custom_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    pp = get_template("std.pick_place_station")
    assert pp is not None

    # dual -> single removes PartEmpty guard & multi-instance orphan signals
    files_dual = pp.instantiate(
        {},
        "TuneCell",
        name="双传感位",
        mode="pair",
        instance_count=2,
        profile={"part_sensor": "dual", "has_fixture": False},
    )
    files_single = pp.rebuild_station(
        files_dual,
        station_id="ST01",
        node_id="",
        profile={"part_sensor": "single"},
    )
    ws_single = Workspace.from_files(files_single)
    assert not any("PartEmpty" in k for k in ws_single.cell.signals)
    assert all("PartEmpty" not in g.if_ for g in ws_single.stations["ST01"].guards)

    # station_only has distinct Pick and Place entry conditions on s0
    files_so = pp.instantiate({}, "SoloCell", name="独立位", mode="station_only")
    ws_so = Workspace.from_files(files_so)
    s0 = next(s for s in ws_so.stations["ST01"].steps if s.step == 0)
    goto_conds = {h.goto: h.if_ for h in s0.when if h.goto in {100, 200}}
    assert goto_conds[100] != goto_conds[200]
    assert "NOT" in goto_conds[200]

    # Custom template validation & provenance
    with pytest.raises(SpecError):
        flow_template_service.create_custom_template({
            "name": "坏参数",
            "base_template_id": "std.tool_rest_station",
            "default_params": {"debounce_ms": "not_int"},
        })
    created = flow_template_service.create_custom_template({
        "name": "合法定制",
        "base_template_id": "std.tool_rest_station",
        "default_params": {"debounce_ms": 80},
    })
    cid = created["id"]
    out = flow_template_service.instantiate_flow_node({}, "CustomCell", {"template_id": cid, "name": "定制位"})
    ws_c = Workspace.from_files(out)
    assert ws_c.stations["ST01"].flow_nodes[0].custom_template_id == cid
    flow_template_service.delete_custom_template(cid)


# ---------------- 4. AfProjectIR & projection.py ----------------

def test_ir_preserves_array_instances_safety_and_packml_and_projection_aligns() -> None:
    files = _minimal_ws_files(
        cell_extra={
            "stations": {1: "工位1", 2: "工位2"},
            "signals": {
                "I1": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                "I2": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                "I3": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                "I4": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
            },
            "safety_inputs": {"EStopOk": "Bool"},
            "safety_outputs": {"AllowRun": "Bool"},
        },
        station_extra={
            "devices": {
                "Cyl": {
                    "driver": "actuator_2pos",
                    "count": 2,
                    "device_id": "YV",
                    "location": "A区",
                    "io": [
                        {"i_bAtA": "I1", "i_bAtB": "I2"},
                        {"i_bAtA": "I3", "i_bAtB": "I4"},
                    ],
                }
            },
            "steps": [
                {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 10},
                {"step": 10, "name": "执行", "wait": "TRUE", "next": 0},
                {"step": 50, "name": "复位钩子", "wait": "TRUE", "next": 0},
            ],
            "reset_step": 50,
        },
    )
    ws = Workspace.from_files(files)
    ir1 = extract_af_ir(ws)
    cyl = next(d for d in ir1.stations[0].devices if d.name == "Cyl")
    assert len(cyl.instance_io_bindings) == 2
    assert dict(cyl.instance_io_bindings[1]) == {"i_bAtA": "I3", "i_bAtB": "I4"}
    assert cyl.device_ids == ("YV-1", "YV-2")
    assert ir1.stations[0].reset_step == 50
    assert ir1.safety_inputs == (("EStopOk", "Bool"),)
    assert ir1.safety_outputs == (("AllowRun", "Bool"),)

    files2 = copy.deepcopy(files)
    cell2 = yaml.safe_load(files2["cell.yaml"])
    cell2["safety_inputs"]["DoorOk"] = "Bool"
    files2["cell.yaml"] = yaml.safe_dump(cell2, allow_unicode=True, sort_keys=False)
    ir2 = extract_af_ir(Workspace.from_files(files2))
    assert ir1.ir_hash() != ir2.ir_hash()

    exe = project_exec(files)
    assert exe.units[0].data()["devices"]["Cyl"]["device_id"] == ["YV-1", "YV-2"]


# ---------------- 5. station_review & mode_analysis ----------------

def test_station_review_and_mode_analysis_fixes() -> None:
    files = _minimal_ws_files(
        cell_extra={
            "stations": {1: "工位1", 2: "工位2"},
            "signals": {
                "I1": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.0"},
                "I2": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.1"},
                "I3": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.2"},
                "I4": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.3"},
            },
        },
        station_extra={
            "devices": {
                "Cyl": {
                    "driver": "actuator_2pos",
                    "count": 2,
                    "io": [
                        {"i_bAtA": "I1", "i_bAtB": "I2"},
                        {"i_bAtA": "I3", "i_bAtB": "I4"},
                    ],
                },
                "Valve": {
                    "driver": "valve_1sol",
                    "io": {"i_bAtWork": "I1", "i_bAtHome": "I2"},
                },
            },
            "steps": [
                {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 5},
                {"step": 5, "name": "伸出", "do": [{"call": "Cyl.A", "index": 1}], "wait": "Cyl[1].AtA", "next": 0},
            ],
        },
    )
    ws = Workspace.from_files(files)
    # station_nodes works strictly in memory
    nodes = station_review.station_nodes(ws)
    assert "ST01" in nodes

    # _insert_step_in_place keeps valid YAML when prior.next grows from 1 digit (0) to 3 digits (100)
    raw_st = files["stations/ST01.yaml"]
    inserted = station_review.insert_step_text(
        raw_st,
        after_step=5,
        new_step={"step": 100, "name": "新步骤", "wait": "TRUE"},
    )
    parsed = yaml.safe_load(inserted)
    assert [s["step"] for s in parsed["steps"]] == [0, 5, 100]

    # patch_step_exits resolves multi-instance station file (stations/T01.yaml)
    from tests.unit.test_af_station_types import _files as type_files
    tfiles = type_files()
    patched = station_review.patch_step_exits(tfiles, "ST01", [{"step": 10, "next": 11}])
    assert "stations/T01.yaml" in patched

    # mode_analysis array-device matching & no empty device_id false conflict
    coord_files = _minimal_ws_files(
        cell_extra={
            "stations": {1: "工位1", 2: "工位2"},
            "signals": {
                "I1": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.0"},
                "I2": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.1"},
                "I3": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.2"},
                "I4": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1", "address": "%I0.3"},
            },
            "coordination": {
                "timeout_ms": 500,
                "priority": "listed",
                "recovery": "review_reset",
                "source": "test",
                "resources": [
                    {
                        "name": "Z1",
                        "members": [
                            {"station": "ST01", "request": [10], "hold": [20], "release": {"Cyl[1].AtA": True}},
                            {"station": "ST02", "request": [10], "hold": [20], "release": {"Cyl2.AtA": True}},
                        ],
                    }
                ],
            },
        },
        station_extra={
            "devices": {
                "Cyl": {
                    "driver": "actuator_2pos",
                    "count": 2,
                    "io": [
                        {"i_bAtA": "I1", "i_bAtB": "I2"},
                        {"i_bAtA": "I3", "i_bAtB": "I4"},
                    ],
                },
                "Valve": {
                    "driver": "valve_1sol",
                    "io": {"i_bAtWork": "I1", "i_bAtHome": "I2"},
                },
            },
            "steps": [
                {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 5},
                {"step": 5, "name": "伸出", "do": [{"call": "Cyl.A", "index": 1}], "wait": "Cyl[1].AtA", "next": 10},
                {"step": 10, "name": "申请", "wait": "TRUE", "next": 20},
                {"step": 20, "name": "占用", "wait": "TRUE", "next": 0},
                {"step": 999, "name": "故障", "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
            ],
            "fault_step": 999,
        },
    )
    st02_doc = {
        "schema": "station/1",
        "station": "ST02",
        "number": 2,
        "name": "工位2",
        "devices": {"Cyl2": {"driver": "actuator_2pos", "io": {"i_bAtA": "I1", "i_bAtB": "I2"}}},
        "steps": [
            {"step": 0, "name": "空闲", "wait": "Host.Start", "next": 10},
            {"step": 10, "name": "申请", "wait": "TRUE", "next": 20},
            {"step": 20, "name": "占用", "wait": "TRUE", "next": 0},
            {"step": 999, "name": "故障", "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
        ],
        "fault_step": 999,
    }
    coord_files["stations/ST02.yaml"] = yaml.safe_dump(st02_doc, allow_unicode=True, sort_keys=False)
    ws_coord = Workspace.from_files(coord_files)
    cmds = mode_analysis.commands(ws_coord)
    assert cmds["ST01/Cyl[1].A"]["steps"] == [5]
    assert cmds["ST01/Cyl[2].A"]["steps"] == []
    assert cmds["ST01/Cyl[1].A"]["device"] == ""
    assert cmds["ST01/Valve.Work"]["device"] == ""
    frame = {
        "scan": 1,
        "coordination": {
            "locked": False,
            "zones": [{"name": "Z1", "owner": None, "waiting": []}],
        },
        "stations": {
            "ST01": {"step": 0, "observations": {"Cyl[1].AtA": True}},
            "ST02": {"step": 0, "observations": {"Cyl2.AtA": True}},
        },
    }
    res = mode_analysis.analyze(ws_coord, frame, ["ST01/Cyl[1].A", "ST01/Valve.Work"])
    assert not any(r["type"] == "conflict" and r["zone"] == "" for r in res["rows"])


# ---------------- 6. ref_validator, lint, expr, graph, resources, registry ----------------

def test_batch_kernel_validator_lint_expr_graph_resources_and_registry() -> None:
    # expr fixes
    assert expr.parse("A AND B   ") == ("bin", "AND", ("ref", "A", None, None), ("ref", "B", None, None))
    assert expr.parse("t#1.5s") == ("lit", "t#1.5s")
    for bad_expr in ("T#abc", "AND", "A = OR"):
        with pytest.raises(expr.ExprError):
            expr.parse(bad_expr)

    # graph: multiple calls in when + PackML hooks reachability
    st_graph = Workspace.from_files(_minimal_ws_files(
        station_extra={
            "sequences": {"S1": 100, "S2": 200},
            "steps": [
                {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "call": "S1"}, {"if": "Host.Cancel", "call": "S2"}], "next": 0},
                {"step": 100, "name": "S1", "return": True},
                {"step": 200, "name": "S2", "return": True},
                {"step": 300, "name": "复位钩子", "wait": "TRUE", "next": 0},
            ],
            "reset_step": 300,
        }
    ))
    assert st_graph.stations["ST01"].reset_step == 300

    # ref_validator: timeout_ms <= 0 rejected
    with pytest.raises(SpecError):
        Workspace.from_files(_minimal_ws_files(
            station_extra={
                "steps": [
                    {"step": 0, "name": "空闲", "wait": "Host.Start", "timeout_ms": 0, "on_timeout": {"alarm": {"component": "元件1", "problem": "动作超时"}}, "next": 0},
                ]
            }
        ))

    # ref_validator: pins_out writing @DataFromSafety.* rejected
    with pytest.raises(SpecError):
        Workspace.from_files(_minimal_ws_files(
            station_extra={
                "devices": {
                    "Rob": {"driver": "robot_job", "io": {"i_Sts": "@DB_R.Sts", "o_Cmd": "@DataFromSafety.Cmd"}}
                }
            }
        ))

    # ref_validator: Statement(set=...) writing driver-driven Q or tool.signal rejected
    with pytest.raises(SpecError):
        Workspace.from_files(_minimal_ws_files(
            cell_extra={
                "signals": {
                    "InA": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                    "InB": {"dir": "I", "type": "Bool", "station": 1, "component": "元件1"},
                    "OutQ": {"dir": "Q", "type": "Bool", "station": 1, "component": "元件1"},
                }
            },
            station_extra={
                "devices": {"V": {"driver": "valve_1sol", "io": {"i_bAtWork": "InA", "i_bAtHome": "InB", "o_qWork": "OutQ"}}},
                "steps": [
                    {"step": 0, "name": "空闲", "do": [{"set": "IO.OutQ", "value": True}], "wait": "TRUE", "next": 0},
                ],
            },
        ))

    # ref_validator: motion_axes master cycle rejected
    with pytest.raises(SpecError):
        Workspace.from_files(_minimal_ws_files(
            cell_extra={
                "tasks": [{"name": "Task_Fast", "type": "cyclic", "interval": "T#4ms"}],
                "motion_axes": {
                    "Ax1": {"station": "ST01", "axis_id": 1, "mode": "gear_slave", "master_axis": "Ax2", "task": "Task_Fast"},
                    "Ax2": {"station": "ST01", "axis_id": 2, "mode": "gear_slave", "master_axis": "Ax1", "task": "Task_Fast"},
                },
            }
        ))

    # resources: UDT-bound robot_job contact is resolved
    ws_rob = Workspace.from_files(_minimal_ws_files(
        station_extra={
            "devices": {"Rob": {"driver": "robot_job", "io": {"i_Sts": "@DB_R.Sts", "o_Cmd": "@DB_R.Cmd"}}}
        }
    ))
    cat = res_methods.catalog(ws_rob)
    assert coordination.unresolved(cat["ST01"]["contacts"]["Rob.Ready"]) is False

    # lint: strips comments, checks all blocks, catches inline & VAR_IN_OUT DataFromSafety writes
    files_lint = _minimal_ws_files()
    comp = compile_workspace(Workspace.from_files(files_lint))
    bad_scl = dict(comp.files)
    sample_scl_key = next(k for k in bad_scl if k.endswith("_CentralFunctions.scl"))
    bad_scl[sample_scl_key] += (
        '\nFUNCTION "HelperLeak" : Void\nVAR_IN_OUT\n  io_safe : Bool;\nEND_VAR\nBEGIN\n'
        '  IF TRUE THEN "DataFromSafety".EStop := FALSE; END_IF;\n'
        '  #inst(io_safe := "DataFromSafety".EStop);\n'
        'END_FUNCTION\n'
    )
    violations = lint.lint(
        bad_scl,
        comp.blocks,
        comp.units,
        comp.obs,
        comp.drivers,
        block_groups=comp.block_groups,
    )
    assert any(v["rule"] == "AF-16" and "DataFromSafety" in v["message"] for v in violations)

    # af-driver-registry.yaml has no duplicate keys
    raw_reg = REGISTRY_PATH.read_text(encoding="utf-8")
    assert raw_reg.count("\n  pid_loop:\n") == 1
    assert raw_reg.count("\n  motion_multiaxis:\n") == 1
