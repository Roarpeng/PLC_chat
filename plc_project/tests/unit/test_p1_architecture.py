"""P1 milestone tests: 1xN vendor-neutral bindings, split drivers, native IR->ST AST emitter, CLI & API."""
from __future__ import annotations

import io
import json
import re
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from plc_engine.af.station import build as af_build
from plc_engine.af.station.spec import Workspace
from plc_engine.hardware.bindings import strip_hardware_from_cell_yaml
from plc_engine.ir import extract_af_ir
from plc_engine.targets import (
    codesys,
    compile_af,
    compile_all_bindings,
    compile_for_binding,
    projection,
)
from plc_engine.targets.codesys import lint as cds_lint

PLC_PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = PLC_PROJECT_ROOT.parent / "af-workspace"
DRIVERS_DIR = PLC_PROJECT_ROOT / "plc_engine" / "af" / "station" / "drivers"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def test_pure_cell_yaml_and_binding_orthogonality() -> None:
    cell_text = (WORKSPACE / "cell.yaml").read_text(encoding="utf-8")
    assert "tia_version" not in cell_text
    assert "cpu_type_id" not in cell_text
    assert "%I" not in cell_text
    assert "%Q" not in cell_text

    ws = Workspace(WORKSPACE)
    assert {"siemens-s7-1511", "codesys-ethercat"} <= set(ws.bindings)

    ws_siemens = ws.with_binding("siemens-s7-1511")
    ws_codesys = ws.with_binding("codesys-ethercat")

    assert ws_siemens.spec_hash() == ws.spec_hash()
    assert ws_codesys.spec_hash() == ws.spec_hash()
    assert extract_af_ir(ws_siemens).ir_hash() == extract_af_ir(ws_codesys).ir_hash() == extract_af_ir(ws).ir_hash()


def test_strip_hardware_from_legacy_cell_yaml() -> None:
    legacy_cell = yaml.safe_dump(
        {
            "schema": "cell/1",
            "name": "LegacyLine",
            "profile": {"tia_version": "V19", "cpu_type_id": "6ES7 515-2FM02-0AB0"},
            "stations": {"ST01": "工位一"},
            "signals": {
                "iPart": {
                    "dir": "I",
                    "type": "Bool",
                    "station": "ST01",
                    "component": "传感器",
                    "address": "%I10.2",
                    "tag_name": "DI_Part",
                },
                "qValve": {
                    "dir": "Q",
                    "type": "Bool",
                    "station": "ST01",
                    "component": "气缸",
                    "address": "%Q4.0",
                },
            },
        },
        allow_unicode=True,
        sort_keys=False,
    )
    clean_text, binding = strip_hardware_from_cell_yaml(legacy_cell, default_binding_id="legacy-s7")
    assert "tia_version" not in clean_text
    assert "cpu_type_id" not in clean_text
    assert "%I10.2" not in clean_text
    assert "%Q4.0" not in clean_text
    assert binding.binding_id == "legacy-s7"
    assert binding.target == "siemens"
    assert binding.controller_model_id == "siemens_s7_1515f"
    assert binding.profile["tia_version"] == "V19"
    assert binding.io_bindings["iPart"]["address"] == "%I10.2"
    assert binding.io_bindings["qValve"]["address"] == "%Q4.0"


def test_driver_library_split_and_iec_purity() -> None:
    ws = Workspace(WORKSPACE)
    expected_sources = {drv.source for drv in ws.registry.drivers.values()} | {
        "UDT_AF",
        "AF_UnitModeStateManager",
    }
    siemens_dir = DRIVERS_DIR / "siemens"
    codesys_dir = DRIVERS_DIR / "codesys"
    assert siemens_dir.is_dir() and codesys_dir.is_dir()

    leak_patterns = [
        re.compile(r"\bREGION\b|\bEND_REGION\b"),
        re.compile(r"\b(?:DB_ANY|DTL|SInt|USInt|UInt|UDInt)\b"),
        re.compile(r"\b(?:RD_SYS_T|T_DIFF|WR_SYS_T)\b"),
        re.compile(r"\.%X\d+\b"),
    ]

    for src in sorted(expected_sources):
        stem = Path(src).stem
        assert (siemens_dir / f"{stem}.scl").is_file(), f"缺少 Siemens 驱动 {stem}.scl"
        st_path = codesys_dir / f"{stem}.st"
        assert st_path.is_file(), f"缺少 CODESYS 驱动 {stem}.st"
        st_text = st_path.read_text(encoding="utf-8")
        stripped = cds_lint._strip_comments_and_strings(st_text)
        for pat in leak_patterns:
            assert not pat.search(stripped), f"CODESYS 驱动 {src}.st 存在西门子方言残留: {pat.pattern}"


def test_projection_integrates_enriched_ir() -> None:
    ws = Workspace(WORKSPACE)
    files = {
        path: ws.read_text(path)
        for path in ["af-driver-registry.yaml", "cell.yaml", *ws.station_rel_paths()]
    }
    model = projection.project(files)
    assert model.ir is not None
    assert model.ir.ir_hash() == extract_af_ir(ws).ir_hash()
    assert len(model.ir.stations) == len(ws.stations)


def test_native_codesys_emitter_independent_from_siemens_and_multitask(monkeypatch: pytest.MonkeyPatch) -> None:
    ws = Workspace(WORKSPACE)

    def _boom(*args, **kwargs):  # pragma: no cover - must never be called
        raise RuntimeError("siemens_called")

    monkeypatch.setattr(af_build, "compile_workspace", _boom)

    direct_bundle = codesys.compile_workspace(ws)
    assert direct_bundle["manifest"]["emitter"] == "native_ir_st_ast"

    target, bound_bundle = compile_for_binding(ws, "codesys-ethercat")
    assert target == "codesys"
    assert bound_bundle["manifest"]["emitter"] == "native_ir_st_ast"
    assert bound_bundle["manifest"]["binding_id"] == "codesys-ethercat"
    assert bound_bundle["manifest"]["spec_hash"] == ws.spec_hash()

    tasks_doc = json.loads(bound_bundle["files"]["generated/codesys/codesys-tasks.json"])
    task_names = {t["name"]: t for t in tasks_doc["tasks"]}
    assert {"Task_Fast", "Task_Main"} <= set(task_names)
    assert task_names["Task_Fast"]["interval"] == "T#2ms"
    assert task_names["Task_Main"]["interval"] == "T#10ms"

    project_xml = bound_bundle["files"]["generated/codesys/project.xml"]
    assert 'name="Task_Fast"' in project_xml
    assert 'name="Task_Main"' in project_xml
    assert 'typeName="PRG_AF_Fast"' in project_xml


def test_cli_binding_and_all_bindings_flags(capsys: pytest.CaptureFixture[str]) -> None:
    assert af_build.main([str(WORKSPACE), "--binding", "codesys-ethercat", "--check"]) == 0
    out_single = json.loads(capsys.readouterr().out)
    assert out_single["target"] == "codesys"
    assert out_single["binding_id"] == "codesys-ethercat"

    assert af_build.main([str(WORKSPACE), "--all-bindings", "--check"]) == 0
    out_all = json.loads(capsys.readouterr().out)
    assert {"siemens-s7-1511", "codesys-ethercat"} <= set(out_all["bindings"])

    proc = subprocess.run(
        [sys.executable, "-m", "plc_engine.af.station", str(WORKSPACE), "--binding", "codesys-ethercat", "--check"],
        cwd=str(PLC_PROJECT_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_payload = json.loads(proc.stdout)
    assert cli_payload["target"] == "codesys"
    assert cli_payload["binding_id"] == "codesys-ethercat"

    ws = Workspace(WORKSPACE)
    all_bundles = compile_all_bindings(ws)
    assert all_bundles["siemens-s7-1511"]["target"] == "siemens"
    assert all_bundles["codesys-ethercat"]["target"] == "codesys"
    assert compile_af(ws, target="siemens")[0] == "siemens"


def test_gateway_bindings_crud_concurrent_export_and_h002_gate() -> None:
    client = TestClient(app)
    created = client.post("/api/v1/plc/af-workspace/projects", json={"name": "P1多后端项目", "source": "kuka"})
    assert created.status_code == 200, created.text
    proj = created.json()["data"]
    pid = proj["project_id"]
    orig_hash = proj["spec_hash"]

    listed = client.get(f"/api/v1/plc/af-workspace/projects/{pid}/bindings")
    assert listed.status_code == 200
    binding_ids = {b["binding_id"] for b in listed.json()["data"]["bindings"]}
    assert {"siemens-s7-1511", "codesys-ethercat"} <= binding_ids

    # PUT new binding orthogonally without mutating logical spec_hash
    put_res = client.put(
        f"/api/v1/plc/af-workspace/projects/{pid}/bindings/custom-codesys",
        json={
            "target": "codesys",
            "display_name": "自定义 CODESYS",
            "controller_model_id": "codesys_v35_generic",
            "tasks": [{"name": "Task_Main", "type": "cyclic", "interval": "T#10ms", "priority": 10, "pou_instance": "PRG_AF_Main"}],
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%IX1.0"}
            ],
        },
    )
    assert put_res.status_code == 200, put_res.text
    proj_after = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    assert proj_after["spec_hash"] == orig_hash

    del_res = client.delete(f"/api/v1/plc/af-workspace/projects/{pid}/bindings/custom-codesys")
    assert del_res.status_code == 200

    # Bind safety channels on two concurrent targets before exporting (preserving spec_hash)
    s_safe = client.put(
        f"/api/v1/plc/af-workspace/projects/{pid}/bindings/siemens-safe",
        json={
            "target": "siemens",
            "controller_model_id": "siemens_s7_1511",
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%I99.0"}
            ],
        },
    )
    assert s_safe.status_code == 200, s_safe.text
    c_safe = client.put(
        f"/api/v1/plc/af-workspace/projects/{pid}/bindings/codesys-safe",
        json={
            "target": "codesys",
            "controller_model_id": "codesys_v35_generic",
            "tasks": [
                {"name": "Task_Fast", "type": "cyclic", "interval": "T#2ms", "priority": 2, "pou_instance": "PRG_AF_Fast"},
                {"name": "Task_Main", "type": "cyclic", "interval": "T#10ms", "priority": 10, "pou_instance": "PRG_AF_Main"},
            ],
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%IX99.0"}
            ],
        },
    )
    assert c_safe.status_code == 200, c_safe.text

    # Concurrent exports for Siemens & CODESYS on the same project (zero PLC_AF_TARGET pollution)
    def _export(bid: str) -> tuple[dict, bytes]:
        c = TestClient(app)
        exp = c.post(f"/api/v1/plc/af-workspace/projects/{pid}/export", params={"binding_id": bid})
        assert exp.status_code == 200, exp.text
        dl = c.get(f"/api/v1/plc/af-workspace/projects/{pid}/export/download", params={"binding_id": bid})
        assert dl.status_code == 200, dl.text
        return exp.json()["data"], dl.content

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_s = pool.submit(_export, "siemens-safe")
        f_c = pool.submit(_export, "codesys-safe")
        s_meta, s_zip = f_s.result()
        c_meta, c_zip = f_c.result()

    assert s_meta["target"] == "siemens"
    assert c_meta["target"] == "codesys"
    assert s_meta["spec_hash"] == c_meta["spec_hash"] == orig_hash
    with zipfile.ZipFile(io.BytesIO(s_zip)) as zs:
        assert "generated/manifest.json" in zs.namelist()
    with zipfile.ZipFile(io.BytesIO(c_zip)) as zc:
        assert "generated/codesys/project.xml" in zc.namelist()

    # Unbound safety channel must fail H002 hard gate with HTTP 422
    bad_put = client.put(
        f"/api/v1/plc/af-workspace/projects/{pid}/bindings/unsafe-codesys",
        json={
            "target": "codesys",
            "controller_model_id": "codesys_v35_generic",
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": ""}
            ],
        },
    )
    assert bad_put.status_code == 200
    blocked = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/export",
        params={"binding_id": "unsafe-codesys"},
    )
    assert blocked.status_code == 422
    assert "H002" in blocked.json()["detail"]
