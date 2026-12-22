"""Vendor-neutral AF-IR, deep TC6 cross-reference verification, and real cross-target scan parity."""
from __future__ import annotations

from pathlib import Path

from plc_engine.af.station.replay import replay_cell
from plc_engine.af.station.spec import Workspace
from plc_engine.ir import extract_af_ir
from plc_engine.targets import codesys, iron
from plc_engine.targets.codesys.verify import verify_tc6_cross_refs
from plc_engine.targets.projection import project
from tests.unit.test_af_station_types import _files

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


def test_af_ir_is_vendor_neutral_and_deterministic() -> None:
    ws = Workspace(WORKSPACE)
    ir1 = extract_af_ir(ws)
    ir2 = extract_af_ir(Workspace(WORKSPACE))
    assert ir1.schema == "opencontrol-af-ir/1"
    assert ir1.ir_hash() == ir2.ir_hash()
    raw_text = str(ir1.to_dict())
    assert "S7_Optimized_Access" not in raw_text
    assert "%IX" not in raw_text
    assert "%QX" not in raw_text
    assert codesys.compile_workspace(ws)["manifest"]["ir_hash"] == ir1.ir_hash()


def test_tc6_deep_verifier_catches_dangling_refs_and_duplicates() -> None:
    ws = Workspace(WORKSPACE)
    xml_ok = codesys.compile_workspace(ws)["files"]["generated/codesys/project.xml"]
    ok_res = verify_tc6_cross_refs(xml_ok)
    assert ok_res["passed"] is True
    assert ok_res["errors"] == []

    broken_derived = xml_ok.replace('name="UDT_AF_Alarm" />', 'name="MISSING_TYPE_XYZ" />', 1)
    bad1 = verify_tc6_cross_refs(broken_derived)
    assert bad1["passed"] is False
    assert any("MISSING_TYPE_XYZ" in e for e in bad1["errors"])

    broken_obj = xml_ok.replace('<Object Name="PRG_AF_Main" />', '<Object Name="GHOST_POU" />', 1)
    bad2 = verify_tc6_cross_refs(broken_obj)
    assert bad2["passed"] is False
    assert any("GHOST_POU" in e for e in bad2["errors"])


def test_cross_target_scan_parity_af_replay_vs_ironplc_vm() -> None:
    """Compare real AF reference replay against compiled IronPLC VM on the same scan sequence."""
    from gateway.app.services.plc import blueprint_nl as nl

    files = nl.simple_transfer(
        "中转验证",
        "给料站发出就绪信号后，包装站接收并确认。",
        _files()["af-driver-registry.yaml"],
    )
    ws = Workspace.from_files(files)
    model = project(files)

    start_pattern = [True] * 14 + [False]
    af_scans = [{"host": {"Start": v}} for v in start_pattern]
    af_trace = replay_cell(ws, af_scans)
    assert not af_trace["handshake_violations"]

    iron_bin = Path(__file__).resolve().parents[2] / ".devctl/ironplc-0.241.0/bin/ironplcc.exe"
    if not iron_bin.is_file():
        return
    iron_res = iron.handshake(model, start_pattern)
    assert iron_res["first_difference"] is None
    assert len(iron_res["trace"]) == len(start_pattern)
    assert all(not row["differences"] for row in iron_res["trace"])
