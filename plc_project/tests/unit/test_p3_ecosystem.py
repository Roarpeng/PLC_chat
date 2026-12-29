"""P3 milestone tests: CODESYS L2 script CLI, Inovance/TwinCAT3 adapters, PID/Motion/Multi-Task IR."""
from __future__ import annotations

import hashlib
import io
import json
import re
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc.opcua_monitor import TwinCatSymbolAddressMapper, create_address_mapper
from plc_engine.af.station import build as af_build
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.hardware import check_hardware_fit
from plc_engine.ir import extract_af_ir
from plc_engine.targets import codesys, compile_for_binding, inovance, twincat3
from plc_engine.targets.codesys import lint as cds_lint
from plc_engine.targets.codesys.l2_bridge import detect_codesys_cli, run_codesys_l2_compile

PLC_PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = PLC_PROJECT_ROOT.parent / "af-workspace"
DRIVERS_DIR = PLC_PROJECT_ROOT / "plc_engine" / "af" / "station" / "drivers"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


# ---------------------------------------------------------------- 1. codesys_script_cli L2 Bridge


def test_codesys_l2_bridge_honest_unavailable_and_mock_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENCONTROL_CODESYS_EXE", raising=False)
    ws = Workspace(WORKSPACE)

    probe = detect_codesys_cli(str(tmp_path / "nonexistent_codesys.exe"))
    assert probe["available"] is False

    out_unavail = run_codesys_l2_compile(
        ws,
        tmp_path / "l2_unavail",
        codesys_exe=str(tmp_path / "nonexistent_codesys.exe"),
    )
    assert out_unavail["ok"] is False
    assert out_unavail["delivery_level"] == "L1"
    assert out_unavail["ide_compiled"] is False
    assert out_unavail["code"] == "codesys_cli_unavailable"
    assert Path(out_unavail["script_path"]).is_file()
    assert Path(out_unavail["tc6_xml_path"]).is_file()

    # Fake CODESYS.exe + mocked subprocess runner producing .projectarchive & receipt.json
    fake_exe = tmp_path / "CODESYS.exe"
    fake_exe.write_text("stub", encoding="utf-8")

    def _fake_runner(cmd, **kwargs):
        script_arg = next(arg for arg in cmd if arg.startswith("--runscript="))
        script_text = Path(script_arg.split("=", 1)[1]).read_text(encoding="utf-8")
        proj_m = re.search(r'PROJECT_PATH = r"""([^"]+)"""', script_text)
        arch_m = re.search(r'ARCHIVE_PATH = r"""([^"]+)"""', script_text)
        rcpt_m = re.search(r'RECEIPT_PATH = r"""([^"]+)"""', script_text)
        assert proj_m and arch_m and rcpt_m
        Path(proj_m.group(1)).write_bytes(b"CODESYS_PROJ")
        archive_bytes = b"PK_FAKE_PROJECTARCHIVE_BINARY"
        Path(arch_m.group(1)).write_bytes(archive_bytes)
        Path(rcpt_m.group(1)).write_text(
            json.dumps(
                {
                    "ok": True,
                    "delivery_level": "L2",
                    "ide_compiled": True,
                    "error_count": 0,
                    "warning_count": 0,
                    "messages": ["Build complete: 0 error(s), 0 warning(s)"],
                }
            ),
            encoding="utf-8",
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

    out_ok = run_codesys_l2_compile(
        ws,
        tmp_path / "l2_ok",
        binding=ws.get_binding("codesys-ethercat"),
        codesys_exe=str(fake_exe),
        profile="CODESYS V3.5 SP19",
        runner=_fake_runner,
    )
    assert out_ok["ok"] is True
    assert out_ok["delivery_level"] == "L2"
    assert out_ok["ide_compiled"] is True
    assert out_ok["error_count"] == 0
    assert out_ok["archive_sha256"] == hashlib.sha256(b"PK_FAKE_PROJECTARCHIVE_BINARY").hexdigest()

    # Gateway /hardware/codesys-cli & /codesys/l2-compile (respecting H002 fit gate!)
    client = TestClient(app)
    cli_res = client.get("/api/v1/plc/af-workspace/hardware/codesys-cli")
    assert cli_res.status_code == 200
    assert "available" in cli_res.json()["data"]

    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "P3_L2项目", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]
    # Unbound safety fails H002
    blocked = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/codesys/l2-compile",
        json={"binding_id": "codesys-ethercat"},
    )
    assert blocked.status_code == 422
    assert "H002" in blocked.json()["detail"]

    # Bind safety -> returns honest L1 result when CODESYS.exe absent on host
    assert (
        client.put(
            f"/api/v1/plc/af-workspace/projects/{pid}/bindings/codesys-safe",
            json={
                "target": "codesys",
                "controller_model_id": "codesys_v35_generic",
                "safety_channels": [
                    {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%IX99.0"}
                ],
            },
        ).status_code
        == 200
    )
    # Unallowlisted client codesys_exe must be rejected (422), while server-allowlisted missing path -> honest L1
    rejected_l2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/codesys/l2-compile",
        json={"binding_id": "codesys-safe", "codesys_exe": str(tmp_path / "missing.exe")},
    )
    assert rejected_l2.status_code == 422

    monkeypatch.setenv("CODESYS_CLI_EXE", str(tmp_path / "missing.exe"))
    l2_res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/codesys/l2-compile",
        json={"binding_id": "codesys-safe", "codesys_exe": str(tmp_path / "missing.exe")},
    )
    assert l2_res.status_code == 200
    assert l2_res.json()["data"]["code"] == "codesys_cli_unavailable"
    assert l2_res.json()["data"]["delivery_level"] == "L1"


# ---------------------------------------------------------------- 2. Inovance & TwinCAT 3 Adapters (1xN)


def test_inovance_twincat3_targets_and_4way_concurrent_export(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Workspace(WORKSPACE)
    assert {"siemens-s7-1511", "codesys-ethercat", "inovance-ac800", "beckhoff-twincat3"} <= set(ws.bindings)

    hashes = {ws.with_binding(bid).spec_hash() for bid in ("siemens-s7-1511", "codesys-ethercat", "inovance-ac800", "beckhoff-twincat3")}
    ir_hashes = {extract_af_ir(ws.with_binding(bid)).ir_hash() for bid in ("siemens-s7-1511", "codesys-ethercat", "inovance-ac800", "beckhoff-twincat3")}
    assert len(hashes) == 1
    assert len(ir_hashes) == 1

    # TwinCAT ADS OPC UA address mapper
    tc_mapper = create_address_mapper("twincat_ads")
    assert isinstance(tc_mapper, TwinCatSymbolAddressMapper)
    assert tc_mapper.default_namespace == 4
    assert tc_mapper.to_wire_path('"IoImage".In.Part') == "PLC1.IoImage.In.Part"
    assert tc_mapper.resolve_namespace(["urn:opc", "urn:s1", "urn:s2", "urn:s3", "urn:beckhoff:twincat"], 4) == 4

    def _boom(*args, **kwargs):  # pragma: no cover - must never be called for Inovance or TwinCAT 3
        raise RuntimeError("siemens_called")

    monkeypatch.setattr(af_build, "compile_workspace", _boom)

    tgt_in, bundle_in = compile_for_binding(ws, "inovance-ac800")
    assert tgt_in == "inovance"
    assert bundle_in["manifest"]["target"] == "inovance_inoproshop"
    assert bundle_in["manifest"]["vendor"] == "Inovance"
    assert bundle_in["manifest"]["emitter"] == "native_ir_st_ast"
    assert "generated/inovance/project.xml" in bundle_in["files"]
    assert "generated/inovance/inoproshop-config.json" in bundle_in["files"]

    tgt_tc, bundle_tc = compile_for_binding(ws, "beckhoff-twincat3")
    assert tgt_tc == "twincat3"
    assert bundle_tc["manifest"]["target"] == "beckhoff_twincat3"
    assert bundle_tc["manifest"]["vendor"] == "Beckhoff"
    assert bundle_tc["manifest"]["emitter"] == "native_ir_st_ast"
    assert "generated/twincat3/GVLs/00_Global/GVL_IO.TcGVL" in bundle_tc["files"]
    fast_task_xml = bundle_tc["files"]["generated/twincat3/Tasks/Task_Fast.TcTTO"]
    assert 'CycleTime="20000"' in fast_task_xml
    ET.fromstring(fast_task_xml)
    plcproj = next(v for k, v in bundle_tc["files"].items() if k.endswith(".plcproj"))
    ET.fromstring(plcproj)
    # Determinism check
    _, bundle_tc_2 = compile_for_binding(ws, "beckhoff-twincat3")
    assert bundle_tc["files"] == bundle_tc_2["files"]

    # Un-monkeypatch Siemens for 4-way concurrent Gateway export test
    monkeypatch.undo()
    client = TestClient(app)
    created = client.post("/api/v1/plc/af-workspace/projects", json={"name": "P3四厂商并行", "source": "kuka"}).json()["data"]
    pid = created["project_id"]

    for bid, tgt, addr in (
        ("b-siemens", "siemens", "%I99.0"),
        ("b-codesys", "codesys", "%IX99.0"),
        ("b-inovance", "inovance", "%IX99.0"),
        ("b-twincat", "twincat3", "%I*"),
    ):
        res = client.put(
            f"/api/v1/plc/af-workspace/projects/{pid}/bindings/{bid}",
            json={
                "target": tgt,
                "safety_channels": [
                    {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": addr}
                ],
            },
        )
        assert res.status_code == 200, res.text

    def _export(bid: str) -> tuple[dict, bytes]:
        c = TestClient(app)
        exp = c.post(f"/api/v1/plc/af-workspace/projects/{pid}/export", params={"binding_id": bid})
        assert exp.status_code == 200, exp.text
        dl = c.get(f"/api/v1/plc/af-workspace/projects/{pid}/export/download", params={"binding_id": bid})
        assert dl.status_code == 200
        return exp.json()["data"], dl.content

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_export, ["b-siemens", "b-codesys", "b-inovance", "b-twincat"]))

    assert [r[0]["target"] for r in results] == ["siemens", "codesys", "inovance", "twincat3"]
    expected_markers = [
        "generated/manifest.json",
        "generated/codesys/project.xml",
        "generated/inovance/inoproshop-config.json",
        "generated/twincat3/Tasks/Task_Main.TcTTO",
    ]
    for (_, zip_bytes), marker in zip(results, expected_markers, strict=True):
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
            assert marker in zf.namelist()


# ---------------------------------------------------------------- 3. First-Class PID, Multi-Axis Motion & Multi-Period Tasks


def _build_pid_motion_files(
    *,
    extra_cell: dict | None = None,
) -> dict[str, str]:
    reg = yaml.safe_load((DRIVERS_DIR / "af-driver-registry.yaml").read_text(encoding="utf-8"))
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "ProcessMotionCell",
        "stations": {1: "热压伺服站"},
        "components": {"温控": {"station": 1, "number": 1}},
        "problems": {"超温": 1},
        "signals": {
            "iTemp": {"dir": "I", "type": "Real", "station": 1, "component": "温控", "label": "温度反馈", "address": "%ID10"},
            "qHeater": {"dir": "Q", "type": "Real", "station": 1, "component": "温控", "label": "加热输出", "address": "%QD10"},
        },
        "host": {"status": {}},
        "links": {},
        "handshakes": {},
        "pid_loops": {
            "HeaterTemp": {
                "station": "ST01",
                "pv_signal": "iTemp",
                "cv_signal": "qHeater",
                "sp_default": 180.0,
                "kp": 2.5,
                "ti_s": 12.0,
                "td_s": 0.5,
                "out_min": 0.0,
                "out_max": 100.0,
                "sample_ms": 10,
                "task": "Task_Fast",
                "label": "热压温控回路",
            }
        },
        "motion_axes": {
            "MasterAxis": {
                "station": "ST01",
                "axis_id": 1,
                "mode": "positioning",
                "max_velocity": 1200.0,
                "max_accel": 6000.0,
                "task": "Task_Fast",
            },
            "FollowerAxis": {
                "station": "ST01",
                "axis_id": 2,
                "mode": "gear_slave",
                "master_axis": "MasterAxis",
                "gear_ratio": 2.5,
                "max_velocity": 2400.0,
                "max_accel": 8000.0,
                "task": "Task_Fast",
            },
        },
        "motion_groups": {
            "SyncPair": {
                "station": "ST01",
                "axes": ["MasterAxis", "FollowerAxis"],
                "interpolation": "gear_sync",
                "task": "Task_Fast",
            }
        },
        "tasks": [
            {"name": "Task_Fast", "type": "cyclic", "interval": "T#2ms", "priority": 2, "pou_instance": "PRG_AF_Fast", "role": "fast"},
            {"name": "Task_Main", "type": "cyclic", "interval": "T#10ms", "priority": 10, "pou_instance": "PRG_AF_Main", "role": "main"},
        ],
    }
    if extra_cell:
        cell.update(extra_cell)

    st01 = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "name": "热压伺服站",
        "steps": [
            {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
            {"step": 10, "name": "恒温等待", "after": "T#500ms", "next": 0},
        ],
    }
    return {
        "af-driver-registry.yaml": yaml.safe_dump(reg, allow_unicode=True, sort_keys=False),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st01, allow_unicode=True, sort_keys=False),
    }


def test_pid_motion_multitask_ir_and_cross_target_compile() -> None:
    # 1. Verify new .st drivers contain zero Siemens dialect leaks
    leak_re = re.compile(r"\b(?:REGION|END_REGION|DB_ANY|DTL|RD_SYS_T|T_DIFF)\b|\.%X\d+\b|#[A-Za-z_]")
    for name in ("FB_AF_PidLoop.st", "FB_AF_MotionMultiAxis.st"):
        text = cds_lint._strip_comments_and_strings((DRIVERS_DIR / "codesys" / name).read_text(encoding="utf-8"))
        assert not leak_re.search(text), f"{name} contains Siemens dialect leak"

    files = _build_pid_motion_files()
    ws = Workspace.from_files(files)
    ir = extract_af_ir(ws)
    assert len(ir.pid_loops) == 1 and ir.pid_loops[0].loop_id == "HeaterTemp"
    assert len(ir.motion_axes) == 2 and ir.motion_axes[0].master_axis == "MasterAxis"
    assert len(ir.motion_groups) == 1 and ir.motion_groups[0].axes == ("MasterAxis", "FollowerAxis")
    assert len(ir.tasks) == 2 and {t.name for t in ir.tasks} == {"Task_Fast", "Task_Main"}

    # Compiles cleanly across CODESYS, Inovance, and TwinCAT 3 with Task_Fast -> PRG_AF_Fast
    b_cds = codesys.compile_workspace(ws)
    fast_st = b_cds["files"]["generated/codesys/pou/01_CentralFunctions/PRG_AF_Fast.st"]
    assert "instPID_HeaterTemp" in fast_st
    assert "IoImage.In.iTemp" in fast_st
    assert "IoImage.Out.qHeater" in fast_st
    assert "instAxis_MasterAxis" in fast_st
    assert "instAxis_FollowerAxis" in fast_st
    assert "i_rMasterPos := GVL_AF_Motion.MasterAxis.rActPos" in fast_st
    assert "GVL_AF_Motion.SyncPair_SyncOk" in fast_st
    assert "generated/codesys/gvl/00_Global/GVL_AF_PID.st" in b_cds["files"]
    assert "generated/codesys/gvl/00_Global/GVL_AF_Motion.st" in b_cds["files"]
    assert "generated/codesys/pou/99_Library/FB_AF_PidLoop.st" in b_cds["files"]
    assert "generated/codesys/pou/99_Library/FB_AF_MotionMultiAxis.st" in b_cds["files"]

    b_in = inovance.compile_workspace(ws)
    assert b_in["manifest"]["target"] == "inovance_inoproshop"
    assert "generated/inovance/pou/01_CentralFunctions/PRG_AF_Fast.st" in b_in["files"]

    b_tc = twincat3.compile_workspace(ws)
    assert b_tc["manifest"]["target"] == "beckhoff_twincat3"
    assert "generated/twincat3/POUs/01_CentralFunctions/PRG_AF_Fast.TcPOU" in b_tc["files"]
    assert 'CycleTime="20000"' in b_tc["files"]["generated/twincat3/Tasks/Task_Fast.TcTTO"]
    tc_gvl_io = b_tc["files"]["generated/twincat3/GVLs/00_Global/GVL_IO.TcGVL"]
    assert "AT %I*" in tc_gvl_io and "AT %Q*" in tc_gvl_io

    # Fit check counts first-class motion_axes against controller max_axes (S7-1511 max_axes=8)
    many_axes = {
        f"Ax{i}": {"station": "ST01", "axis_id": i, "mode": "positioning"}
        for i in range(1, 10)
    }
    ws_9 = Workspace.from_files(_build_pid_motion_files(extra_cell={"motion_axes": many_axes, "motion_groups": {}}))
    fit = check_hardware_fit(
        extract_af_ir(ws_9),
        {
            "controller_model_id": "siemens_s7_1511",
            "safety_channels": [{"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%I99.0"}],
        },
    )
    assert fit["passed"] is False
    assert any(f["code"] == "H006_AXES_CAPACITY_EXCEEDED" for f in fit["findings"])

    # Invalid PID / motion configs rejected cleanly by ref_validator
    with pytest.raises(SpecError):
        Workspace.from_files(_build_pid_motion_files(extra_cell={"pid_loops": {"Bad": {"station": "ST01", "pv_signal": "missing", "cv_signal": "qHeater"}}}))
    with pytest.raises(SpecError):
        Workspace.from_files(_build_pid_motion_files(extra_cell={"pid_loops": {"Bad": {"station": "ST01", "pv_signal": "iTemp", "cv_signal": "qHeater", "out_min": 50.0, "out_max": 10.0}}}))
    with pytest.raises(SpecError):
        Workspace.from_files(_build_pid_motion_files(extra_cell={"motion_axes": {"A1": {"station": "ST01", "axis_id": 1}, "A2": {"station": "ST01", "axis_id": 1}}, "motion_groups": {}}))
    with pytest.raises(SpecError):
        Workspace.from_files(_build_pid_motion_files(extra_cell={"motion_axes": {"S1": {"station": "ST01", "axis_id": 2, "mode": "gear_slave", "master_axis": "S1"}}, "motion_groups": {}}))
