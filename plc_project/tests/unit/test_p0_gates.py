"""P0 milestone tests: scan-boundary IO, deterministic ordering, bit access, full ST check, semantic risk, and hardware fit blocking."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import semantic_diff
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.targets import codesys
from plc_engine.targets.codesys import lint as cds_lint
from plc_engine.targets.codesys.transpile import (
    _build_runtime_programs,
    normalize_st_line,
    render_pou_st,
)
from plc_engine.targets.codesys.verify import verify_core_st_with_ironplc, verify_full_st_bundle

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def test_codesys_deterministic_unit_and_em_numeric_ordering() -> None:
    units = [
        {
            "station": "ST10",
            "unit_index": 10,
            "em_index": 10,
            "unit_init": "U10_Init",
            "em_init": "U10Em10_Init",
            "call_unit": "U10_CallUnit",
            "call_equipment": "U10Em10_CallEquipment",
        },
        {
            "station": "ST02",
            "unit_index": 2,
            "em_index": 10,
            "unit_init": "U2_Init",
            "em_init": "U2Em10_Init",
            "call_unit": "U2_CallUnit",
            "call_equipment": "U2Em10_CallEquipment",
        },
        {
            "station": "ST01",
            "unit_index": 2,
            "em_index": 2,
            "unit_init": "U2_Init",
            "em_init": "U2Em2_Init",
            "call_unit": "U2_CallUnit",
            "call_equipment": "U2Em2_CallEquipment",
        },
    ]
    block_groups = {
        "CentralFunctions_Init": "01_CentralFunctions",
        "U2_Init": "02_Units/U2",
        "U10_Init": "02_Units/U10",
        "U2Em2_Init": "02_Units/U2/U2Em2",
        "U2Em10_Init": "02_Units/U2/U2Em10",
        "U10Em10_Init": "02_Units/U10/U10Em10",
    }
    instance_names = {
        "CentralFunctions_DB",
        "U2_CallUnit_DB",
        "U10_CallUnit_DB",
        "U2Em2_CallEquipment_DB",
        "U2Em10_CallEquipment_DB",
        "U10Em10_CallEquipment_DB",
    }
    startup, main = _build_runtime_programs(block_groups, units, instance_names)
    startup_st = render_pou_st(startup)
    main_st = render_pou_st(main)

    assert (
        startup_st.index("CentralFunctions_Init();")
        < startup_st.index("U2_Init();")
        < startup_st.index("U10_Init();")
        < startup_st.index("U2Em2_Init();")
        < startup_st.index("U2Em10_Init();")
        < startup_st.index("U10Em10_Init();")
    )
    assert (
        main_st.index("PRG_IoRead();")
        < main_st.index("CentralFunctions_DB();")
        < main_st.index("U2_CallUnit_DB();")
        < main_st.index("U10_CallUnit_DB();")
        < main_st.index("U2Em2_CallEquipment_DB();")
        < main_st.index("U2Em10_CallEquipment_DB();")
        < main_st.index("U10Em10_CallEquipment_DB();")
        < main_st.index("PRG_IoWrite();")
    )


def test_codesys_bit_access_read_and_write_0_to_31() -> None:
    assert normalize_st_line("b0 := dwStatus.%X0;") == "b0 := ((dwStatus AND BYTE#16#01) <> 0);"
    assert normalize_st_line("b7 := dwStatus.%X7;") == "b7 := ((dwStatus AND BYTE#16#80) <> 0);"
    assert normalize_st_line("b8 := dwStatus.%X8;") == "b8 := ((dwStatus AND WORD#16#0100) <> 0);"
    assert normalize_st_line("b15 := dwStatus.%X15;") == "b15 := ((dwStatus AND WORD#16#8000) <> 0);"
    assert normalize_st_line("b16 := dwStatus.%X16;") == "b16 := ((dwStatus AND DWORD#16#00010000) <> 0);"
    assert normalize_st_line("b31 := dwStatus.%X31;") == "b31 := ((dwStatus AND DWORD#16#80000000) <> 0);"

    assert normalize_st_line("#tmp.%X3 := TRUE;") == "tmp := tmp OR BYTE#16#08;"
    assert normalize_st_line('"DB_A".wWord.%X12 := FALSE;') == "DB_A.wWord := DB_A.wWord AND NOT WORD#16#1000;"
    assert (
        normalize_st_line("dwOut.%X24 := #bFlag;")
        == "IF (bFlag) THEN dwOut := dwOut OR DWORD#16#01000000; ELSE dwOut := dwOut AND NOT DWORD#16#01000000; END_IF;"
    )

    bundle = codesys.compile_workspace(Workspace(WORKSPACE))
    test_pou = "\n".join([
        "FUNCTION_BLOCK FB_BitProbe",
        "VAR_INPUT",
        "    bFlag : BOOL;",
        "END_VAR",
        "VAR",
        "    dwWord : DWORD := DWORD#16#0;",
        "    bHit : BOOL;",
        "END_VAR",
        normalize_st_line("bHit := dwWord.%X16;"),
        normalize_st_line("dwWord.%X3 := TRUE;"),
        normalize_st_line("dwWord.%X12 := FALSE;"),
        normalize_st_line("dwWord.%X24 := bFlag;"),
        "END_FUNCTION_BLOCK",
        "",
    ])
    files = dict(bundle["files"])
    files["generated/codesys/pou/99_Library/FB_BitProbe.st"] = test_pou
    groups = json.loads(files["generated/codesys/block-groups.json"])
    groups["FB_BitProbe"] = "99_Library"
    assert cds_lint.lint_codesys(files, groups, bundle["source_map"]) == []
    assert verify_full_st_bundle(files)["passed"] is True


def test_full_st_static_verifier_catches_real_defects_and_systime_dependency() -> None:
    bundle = codesys.compile_workspace(Workspace(WORKSPACE))
    manifest = bundle["manifest"]
    assert manifest["verification"]["ironplc"]["scope"] == "helpers_only"
    assert verify_core_st_with_ironplc(bundle["files"])["scope"] == "helpers_only"
    assert manifest["verification"]["full_st_static"]["passed"] is True
    assert manifest["sys_time_dependency"]["uses_sys_time"] is True
    assert "FB_AF_BatteryMon" in manifest["sys_time_dependency"]["callers"]
    assert any("FB_AF_BatteryMon" in w for w in manifest["warnings"])

    seq_key = "generated/codesys/pou/02_Units/U1_ST60/U1Em1_ST60/U1Em1_ST60_Sequence.st"

    # 1. Undeclared type
    bad_type = dict(bundle["files"])
    bad_type[seq_key] = bad_type[seq_key].replace("VAR\n", "VAR\n    xBad : NonExistentType;\n", 1)
    res_type = verify_full_st_bundle(bad_type)
    assert res_type["passed"] is False
    assert any("NonExistentType" in e for e in res_type["errors"])

    # 2. Undeclared identifier
    bad_ident = dict(bundle["files"])
    bad_ident[seq_key] = bad_ident[seq_key].replace("END_FUNCTION_BLOCK", "ghostVar := TRUE;\nEND_FUNCTION_BLOCK")
    res_ident = verify_full_st_bundle(bad_ident)
    assert res_ident["passed"] is False
    assert any("ghostVar" in e for e in res_ident["errors"])

    # 3. Interleaved IF / CASE nesting mismatch
    bad_nest = dict(bundle["files"])
    bad_nest[seq_key] = bad_nest[seq_key].replace(
        "END_FUNCTION_BLOCK",
        "IF TRUE THEN\nCASE 1 OF\n1: o_iStep := 0;\nEND_IF;\nEND_CASE;\nEND_FUNCTION_BLOCK",
    )
    res_nest = verify_full_st_bundle(bad_nest)
    assert res_nest["passed"] is False
    assert any("END_IF" in e or "END_CASE" in e for e in res_nest["errors"])

    # 4. Invalid GVL member reference
    bad_gvl = dict(bundle["files"])
    bad_gvl["generated/codesys/pou/00_Global/PRG_IoRead.st"] += ""
    bad_gvl[seq_key] = bad_gvl[seq_key].replace("END_FUNCTION_BLOCK", "o_bDone := Units.NoSuchMember;\nEND_FUNCTION_BLOCK")
    res_gvl = verify_full_st_bundle(bad_gvl)
    assert res_gvl["passed"] is False
    assert any("NoSuchMember" in e for e in res_gvl["errors"])

    # 5. Invalid parenthesized assignment LHS `) :=`
    bad_lhs = dict(bundle["files"])
    bad_lhs[seq_key] = bad_lhs[seq_key].replace("END_FUNCTION_BLOCK", "((o_bDone)) := TRUE;\nEND_FUNCTION_BLOCK")
    res_lhs = verify_full_st_bundle(bad_lhs)
    assert res_lhs["passed"] is False
    assert any(") :=" in e for e in res_lhs["errors"])


def test_semantic_risk_classifier_and_safety_audit_ticket() -> None:
    proj = bp.create_project("风险分级测试", "kuka")
    pid = proj["project_id"]
    chat = bp.create_conversation(pid, "风险审查")
    cid = chat["id"]
    head = proj["spec_hash"]

    # 1. TIMING_ONLY: changing stable_ms applies without confirm_safety
    p_timing = bp.propose(pid, cid, head, {"kind": "step", "station": "ST60", "step": 53, "changes": {"stable_ms": 400}})
    assert p_timing["graph_diff"]["risk_level"] == semantic_diff.RISK_TIMING_ONLY
    assert p_timing["graph_diff"]["requires_second_confirmation"] is False
    res_timing = bp.apply(pid, cid, p_timing["proposal_id"])
    assert res_timing["state"] == "applied"
    assert res_timing["risk_level"] == semantic_diff.RISK_TIMING_ONLY
    head = res_timing["spec_hash"]

    # 2. PROCESS_LOGIC: inserting a step applies without confirm_safety
    p_proc = bp.propose(
        pid,
        cid,
        head,
        {"kind": "insert_step", "station": "ST60", "after_step": 31, "new_step": {"step": 35, "name": "临时过渡", "do": [], "then": []}},
    )
    assert p_proc["graph_diff"]["risk_level"] == semantic_diff.RISK_PROCESS_LOGIC
    res_proc = bp.apply(pid, cid, p_proc["proposal_id"])
    assert res_proc["state"] == "applied"
    head = res_proc["spec_hash"]

    # 3. SAFETY_CRITICAL: deleting step 35 blocks without confirm_safety, succeeds with confirm_safety=True & writes audit log
    p_del = bp.propose(pid, cid, head, {"kind": "delete_step", "station": "ST60", "step": 35})
    assert p_del["graph_diff"]["risk_level"] == semantic_diff.RISK_SAFETY_CRITICAL
    assert p_del["graph_diff"]["requires_second_confirmation"] is True
    with pytest.raises(SpecError, match="SAFETY_CRITICAL"):
        bp.apply(pid, cid, p_del["proposal_id"])

    res_del = bp.apply(
        pid,
        cid,
        p_del["proposal_id"],
        confirm_safety=True,
        safety_ack_reason="确认清理临时测试步",
        confirmed_by="lead_eng",
    )
    assert res_del["state"] == "applied"
    ticket = res_del["safety_audit_ticket"]
    assert ticket["risk_level"] == "SAFETY_CRITICAL"
    assert ticket["confirmed_by"] == "lead_eng"
    assert len(ticket["digest"]) == 64

    audit_file = bp._root(pid) / "audit" / "safety_confirmations.jsonl"
    assert audit_file.is_file()
    entries = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert entries[-1]["digest"] == ticket["digest"]

    # 4. Direct classifier checks for guards, tool.allow, stop_step/fault_step, safety signal, interlock link
    base_files = bp.read_project(pid)["files"]
    st60 = yaml.safe_load(base_files["stations/ST60.yaml"])
    cell = yaml.safe_load(base_files["cell.yaml"])

    def classify_mutation(mutator) -> dict:
        nf = dict(base_files)
        ncell = copy.deepcopy(cell)
        nst = copy.deepcopy(st60)
        mutator(ncell, nst)
        nf["cell.yaml"] = yaml.safe_dump(ncell, allow_unicode=True, sort_keys=False)
        nf["stations/ST60.yaml"] = yaml.safe_dump(nst, allow_unicode=True, sort_keys=False)
        diff = bp._compute_graph_diff(base_files, nf, {"spec_hash": "x"})
        return diff

    assert classify_mutation(lambda c, s: s.setdefault("guards", []).append({"if": "FALSE", "goto": 999}))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mutation(lambda c, s: s.__setitem__("stop_step", 900))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mutation(lambda c, s: s.__setitem__("tool", {"allow": "FALSE"}))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mutation(lambda c, s: c["signals"].__setitem__("Safety_GateOk", {"dir": "I", "label": "安全门"}))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mutation(lambda c, s: c.setdefault("links", {}).__setitem__("L_IL", {"source": "ST60.A", "target": "ST60.B", "role": "interlock", "relation": "il"}))["risk_level"] == "SAFETY_CRITICAL"


def test_hardware_fit_default_unbound_and_hard_blocks_all_exports() -> None:
    proj = bp.create_project("硬件门禁硬阻断", "kuka")
    pid = proj["project_id"]
    h = proj["spec_hash"]

    # Default profile MUST NOT have fake %I0.0 safety address!
    default_prof = bp.get_hardware_profile(pid)
    assert default_prof["safety_channels"][0]["physical_address"] == ""

    # H002 unbound safety channel blocks release_scope, start_native, export_codesys_l1, build_codesys_zip
    scope = bp.release_scope(pid, h)
    assert any("H002_SAFETY_CHANNEL_UNBOUND" in b for b in scope["blockers"])
    with pytest.raises(SpecError, match="H002_SAFETY_CHANNEL_UNBOUND"):
        bp.start_native(pid, h, confirmation=scope["fingerprint"])
    with pytest.raises(SpecError, match="H002_SAFETY_CHANNEL_UNBOUND"):
        bp.export_codesys_l1(pid)
    with pytest.raises(SpecError, match="H002_SAFETY_CHANNEL_UNBOUND"):
        bp.build_codesys_zip(pid)

    # F_DI on non-F CPU (H002_SAFETY_F_CPU_REQUIRED) -> blocked!
    bp.save_hardware_profile(
        pid,
        {
            "controller_model_id": "siemens_s7_1511",
            "profile_name": "S7-1511",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "F_DI",
                    "physical_address": "%I100.0",
                }
            ],
        },
    )
    assert any("H002_SAFETY_F_CPU_REQUIRED" in b for b in bp.release_scope(pid, h)["blockers"])
    with pytest.raises(SpecError, match="H002_SAFETY_F_CPU_REQUIRED"):
        bp.export_codesys_l1(pid)

    # Bind valid hardwired safety channel on S7-1511 (max_di=256) -> passes CODESYS export
    bp.save_hardware_profile(
        pid,
        {
            "controller_model_id": "siemens_s7_1511",
            "profile_name": "S7-1511",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "HARDWIRED_SAFETY_RELAY",
                    "physical_address": "%I0.0",
                }
            ],
        },
    )
    assert bp.export_codesys_l1(pid)["hardware_fit"]["passed"] is True

    # Exceed DI capacity (H006_DI_CAPACITY_EXCEEDED: >256 DI signals on S7-1511) -> blocked!
    files = bp.read_project(pid)["files"]
    cell = yaml.safe_load(files["cell.yaml"])
    comp_name = next(iter(cell["components"]))
    st_num = next(iter(cell["stations"]))
    for i in range(260):
        cell["signals"][f"Extra_DI_{i}"] = {
            "dir": "I",
            "type": "Bool",
            "station": st_num,
            "component": comp_name,
            "label": f"扩展输入 {i}",
        }
    files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
    bp._commit_project_files(pid, bp._root(pid), files, "超出DI容量")
    new_h = bp.read_project(pid)["spec_hash"]
    assert any("H006_DI_CAPACITY_EXCEEDED" in b for b in bp.release_scope(pid, new_h)["blockers"])
    with pytest.raises(SpecError, match="H006_DI_CAPACITY_EXCEEDED"):
        bp.export_codesys_l1(pid)
    with pytest.raises(SpecError, match="H006_DI_CAPACITY_EXCEEDED"):
        bp.build_codesys_zip(pid)
    assert hashlib.sha256(b"").hexdigest()  # sanity keep hashlib used
