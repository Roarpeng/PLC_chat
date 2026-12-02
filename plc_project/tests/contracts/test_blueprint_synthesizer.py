"""P3 contracts: Two-stage NL-to-Blueprint synthesis, AF V3.0 validation, auto IO binding, and self-heal loop."""
from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_synthesizer


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def _make_xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for title, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=title)
        ws.title = title
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _create_blank_project(client: TestClient, name: str = "SynthCell") -> str:
    resp = client.post(
        "/api/v1/plc/af-workspace/projects",
        json={"name": name, "source": "blank"},
    )
    assert resp.status_code == 200
    return resp.json()["data"]["project_id"]


def test_stage1_analyze_and_answers_update_plan() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "Stage1Analyze")

    prompt = "上料工位有夹紧气缸、视觉拍照、传送带和光电传感器"
    res1 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/analyze",
        json={"prompt": prompt, "use_llm": False},
    )
    assert res1.status_code == 200
    data1 = res1.json()["data"]
    assert data1["af_version"] == "3.0"
    assert len(data1["stations"]) == 1
    drivers = {d["driver"] for d in data1["stations"][0]["devices"]}
    assert drivers == {"actuator_2pos", "process_device", "motor_dol", "digital_sensor"}
    clar_ids = {c["id"] for c in data1["clarifications"]}
    assert "safety_reaction" in clar_ids
    assert "cylinder_feedback" in clar_ids

    res2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/analyze",
        json={
            "prompt": prompt,
            "answers": {"safety_reaction": "stop", "cylinder_feedback": "single"},
            "use_llm": False,
        },
    )
    assert res2.status_code == 200
    data2 = res2.json()["data"]
    assert data2["safety"]["reaction"] == "stop"
    assert data2["safety"]["stop_step"] == 900
    assert data2["stations"][0]["stop_step"] == 900
    cyl_params = next(
        d["params"] for d in data2["plan"]["stations"][0]["devices"] if d["driver"] == "actuator_2pos"
    )
    assert cyl_params.get("i_bSingleFeedback") is True
    assert all(c["id"] not in {"safety_reaction", "cylinder_feedback"} for c in data2["clarifications"])


def test_single_station_four_device_synthesis_af_v3_lint_zero() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "SingleStation4Dev")

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={
            "prompt": "ST01 主工位包括上料气缸、视觉拍照、传送带和光电传感器",
            "use_llm": False,
            "auto_bind_io": False,
        },
    )
    assert res.status_code == 200
    data = res.json()["data"]
    manifest = data["manifest"]
    assert manifest["af"]["violations"] == []
    assert manifest["af"]["ob_rule"] == "[uu][ee][t]"

    ob_nums = {int(ob["number"]) for ob in manifest["obs"]}
    # Central OBs (1, 100) + Unit1/EM0 [uu][ee][t] OBs (11002, 11003, 11006, 11007)
    assert {1, 100, 11002, 11003, 11006, 11007}.issubset(ob_nums)

    block_names = set(manifest["blocks"])
    assert {
        "FB_AF_Actuator2Pos",
        "FB_AF_ProcessDevice",
        "FB_AF_Motor",
        "FB_AF_DigitalSensor",
    }.issubset(block_names)


def test_multi_em_safety_stop_and_incremental_add_device() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "MultiEmStop")

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={
            "prompt": "上料站配有上料气缸；加工站配有拧紧机，安全门断开触发受控停止",
            "answers": {"layout_mode": "multi_em", "safety_reaction": "stop"},
            "use_llm": False,
            "auto_bind_io": False,
        },
    )
    assert res.status_code == 200
    data = res.json()["data"]
    manifest = data["manifest"]
    assert manifest["af"]["violations"] == []
    assert data["compiled_summary"]["stations"] == ["ST01", "ST02"]

    ob_nums = {int(ob["number"]) for ob in manifest["obs"]}
    # Unit1 EM0 (11006, 11007) and EM1 (11016, 11017)
    assert {11002, 11003, 11006, 11007, 11016, 11017}.issubset(ob_nums)

    scl_paths = set(data["scl"].keys())
    assert any("DataFromSafety" in p for p in scl_paths)
    assert any("DataFromStandard" in p for p in scl_paths)

    # Incremental add_device via NL propose + apply
    conv = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/conversations",
        json={"title": "AddDevice", "scope": "station:ST01"},
    )
    assert conv.status_code == 200
    cid = conv.json()["data"]["id"]
    prop = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": data["spec_hash"],
            "operation": {"kind": "nl", "prompt": "给 ST01 增加光电传感器", "station": "ST01"},
        },
    )
    assert prop.status_code == 200, prop.text
    prop_data = prop.json()["data"]
    assert prop_data["state"] == "draft"

    applied = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop_data['proposal_id']}/apply",
    )
    assert applied.status_code == 200, applied.text
    state_after = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    st01_yaml = yaml.safe_load(state_after["files"]["stations/ST01.yaml"])
    drivers = {dev["driver"] for dev in st01_yaml["devices"].values()}
    assert "digital_sensor" in drivers


def test_document_aware_synthesis_and_auto_io_binding() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "DocAwareCell")

    io_xlsx = _make_xlsx({
        "IO分配表": [
            ["信号名", "方向", "数据类型", "地址", "注释"],
            ["FeedCyl_AtA", "I", "Bool", "%I0.0", "上料气缸伸出到位"],
            ["FeedCyl_AtB", "I", "Bool", "%I0.1", "上料气缸缩回到位"],
            ["FeedCyl_CmdA", "Q", "Bool", "%Q0.0", "上料气缸伸出电磁阀"],
            ["FeedCyl_CmdB", "Q", "Bool", "%Q0.1", "上料气缸缩回电磁阀"],
            ["Photo_PartIn", "I", "Bool", "%I0.2", "光电传感器检测输入"],
        ],
    })
    host_xlsx = _make_xlsx({
        "上位机通讯表": [
            ["方向", "字段名", "数据类型", "偏移", "说明"],
            ["Param", "RecipeBatch", "Int", "0", "配方批次号"],
            ["Status", "OkPartCount", "DInt", "4", "合格品计数"],
        ],
    })
    up1 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("io_list.xlsx", io_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"doc_kind": "io_excel"},
    )
    assert up1.status_code == 200
    up2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("host_comm.xlsx", host_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"doc_kind": "host_comm"},
    )
    assert up2.status_code == 200

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={
            "prompt": "ST01 上料气缸配合光电传感器检测来料",
            "auto_bind_io": True,
            "use_llm": False,
        },
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["manifest"]["af"]["violations"] == []
    assert len(data["auto_bound_io"]) >= 3

    io_mapping_scl = "\n".join(
        text for path, text in data["scl"].items() if "IoMapping" in path
    )
    assert "%I0.0" in io_mapping_scl or "%Q0.0" in io_mapping_scl

    # Inspect generated PLC_IO.xml and DB_Host in manifest + SCL
    assert "generated/tags/PLC_IO.xml" in data["manifest"]["files"]
    host_scl = "\n".join(text for path, text in data["scl"].items() if "DB_Host" in path)
    assert "RecipeBatch" in host_scl
    assert "OkPartCount" in host_scl


def test_self_heal_loop_llm_success_and_deterministic_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        blueprint_synthesizer,
        "llm_settings",
        lambda: {"base_url": "http://mock-llm", "api_key": "mock", "model": "mock-model"},
    )

    broken_files = {
        "cell.yaml": yaml.safe_dump(
            {
                "schema": "cell/1",
                "af_version": "3.0",
                "name": "BrokenCell",
                "stations": {1: "上料工位"},
                "components": {"气缸执行器": {"station": 1, "number": 1}},
                "problems": {"动作超时": 1},
                "signals": {},
            },
            allow_unicode=True,
        ),
        "stations/ST01.yaml": yaml.safe_dump(
            {
                "schema": "station/1",
                "station": "ST01",
                "number": 1,
                "name": "上料工位",
                "steps": [
                    {"step": 0, "name": "空闲", "next": 9999},  # dangling step triggers graph error
                ],
            },
            allow_unicode=True,
        ),
    }

    valid_bundle = blueprint_synthesizer.synthesize_blueprint(
        "HealedCell",
        "ST01 配有上料气缸",
        use_llm=False,
    )["files"]

    # Case A: first LLM repair returns valid files -> repair_rounds == 1, fallback_used is None
    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "cell.yaml": valid_bundle["cell.yaml"],
                "stations/ST01.yaml": valid_bundle["stations/ST01.yaml"],
            }),
            {},
        ),
    )
    res_ok = blueprint_synthesizer.synthesize_blueprint(
        "HealedCell",
        "ST01 配有上料气缸",
        use_llm=True,
        candidate_files_override=broken_files,
        max_repair_rounds=3,
    )
    assert res_ok["repair_rounds"] == 1
    assert res_ok["fallback_used"] is None
    assert res_ok["compiled_summary"]["lint_violations"] == 0

    # Case B: LLM repair keeps returning invalid files -> falls back to deterministic_verified
    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "cell.yaml": broken_files["cell.yaml"],
                "stations/ST01.yaml": broken_files["stations/ST01.yaml"],
            }),
            {},
        ),
    )
    res_fb = blueprint_synthesizer.synthesize_blueprint(
        "FallbackCell",
        "ST01 配有上料气缸",
        use_llm=True,
        candidate_files_override=broken_files,
        max_repair_rounds=2,
    )
    assert res_fb["repair_rounds"] == 2
    assert res_fb["fallback_used"] == "deterministic_verified"
    assert res_fb["compiled_summary"]["lint_violations"] == 0
