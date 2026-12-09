"""Unit tests for slot-driven multi-turn LLM intake interview and L2 assumptions."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_intake, blueprint_nl, blueprint_projects as bp
from plc_engine.af.station.spec import SpecError


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def test_intake_prompts_llm_configuration_when_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: None)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: None)
    project = bp.create_project("未配LLM项目")
    pid = project["project_id"]

    res = bp.intake_turn(pid, "创建一个两工位装配单元")
    assert res["status"] == "llm_required"
    assert "DEEPSEEK_API_KEY" in res["message"]
    assert res["llm_status"]["configured"] is False

    with pytest.raises(SpecError, match="配置 LLM"):
        bp.generate_blueprint(pid, "创建一个两工位装配单元", require_llm=True)


def test_intake_blocks_raw_plc_codegen_from_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: {"model": "m", "api_key": "k", "base_url": "https://example.com/v1"})
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: {"model": "m", "api_key": "k", "base_url": "https://example.com/v1"})
    monkeypatch.setattr(
        blueprint_intake,
        "chat_completion_raw",
        lambda *args, **kwargs: ('FUNCTION_BLOCK "Evil" BEGIN END_FUNCTION_BLOCK', {}),
    )
    project = bp.create_project("拦截代码测试")
    res = bp.intake_turn(project["project_id"], "上料站压装")
    assert res["status"] == "llm_error"
    assert "原始 PLC 代码" in res["message"]


def test_intake_multi_turn_interview_validator_and_assumptions(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr("gateway.app.services.plc.blueprint_synthesizer.llm_settings", lambda: None)

    responses = iter([
        # Turn 1: 即使 LLM 误标 ready_to_generate=True，缺 fault_reaction 与多站 structure 时确定性门禁仍拦截为 L1 gap
        json.dumps({
            "assistant_reply": "已识别两个同型工具位，但需确认协作结构与安全停机策略。",
            "spec_patch": {
                "project_summary": "工具管理双实例单元",
                "stations": [
                    {
                        "id": "T01",
                        "name": "工具位",
                        "instances": [
                            {"id": "ST01", "number": 1, "name": "工具位 1"},
                            {"id": "ST02", "number": 2, "name": "工具位 2"},
                        ],
                        "devices": [
                            {"id": "Cyl", "driver": "actuator_2pos", "label": "保护气缸"},
                        ],
                    }
                ],
            },
            "blocking_gaps": [],
            "assumptions": [
                {"id": "asm_cyl_timeout", "domain": "devices", "field": "timeout_ms", "label": "气缸超时暂按 5000ms", "value": 5000}
            ],
            "ready_to_generate": True,
        }),
        # Turn 2: 补全 structure="process" 与 safety.fault_reaction="stop" -> 收敛为 ready
        json.dumps({
            "assistant_reply": "逻辑架构与安全停机策略已确认完毕，可以生成 AF V3.0 蓝图。",
            "spec_patch": {
                "structure": "process",
                "process": {"name": "单元总控"},
                "safety": {
                    "fault_reaction": "stop",
                    "inputs": {"EStopOk": "Bool", "SafetyDoorClosed": "Bool"},
                    "outputs": {"PlcSafeReady": "Bool"},
                    "homing": "回原先缩回所有保护气缸",
                },
            },
            "blocking_gaps": [],
            "assumptions": [],
            "ready_to_generate": True,
        }),
    ])
    monkeypatch.setattr(blueprint_intake, "chat_completion_raw", lambda *args, **kwargs: (next(responses), {}))

    project = bp.create_project("双工具位引导")
    pid = project["project_id"]

    turn1 = bp.intake_turn(pid, "两个工具位各有保护气缸")
    assert turn1["status"] == "refining"
    assert turn1["session"]["ready_to_generate"] is False
    gap_domains = {g["domain"] for g in turn1["session"]["blocking_gaps"]}
    assert {"architecture", "safety"} <= gap_domains

    turn2 = bp.intake_turn(
        pid,
        "采用ST00总控调度，安全门触发受控停机",
        selected_options={"gap_safety_reaction": "stop"},
    )
    assert turn2["status"] == "ready"
    assert turn2["session"]["ready_to_generate"] is True
    assert turn2["preview_analysis"] is not None
    assert turn2["preview_analysis"]["structure"] == "process"
    assert len(turn2["preview_analysis"]["device_preview"]) == 2

    generated = bp.generate_blueprint(pid, "", auto_bind_io=False, use_llm=False, require_llm=True)
    assert generated["compiled_summary"]["lint_violations"] == 0
    assert len(generated["assumptions"]) == 1
    assert generated["assumptions"][0]["confirmed"] is False

    loaded = bp.read_project(pid)
    assert len(loaded["assumptions"]) == 1
    acked = bp.acknowledge_assumptions(pid, ["asm_cyl_timeout"])
    assert acked["assumptions"][0]["confirmed"] is True


def test_intake_api_endpoints_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: None)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: None)
    client = TestClient(app)

    llm_resp = client.get("/api/v1/plc/af-workspace/llm/status")
    assert llm_resp.status_code == 200
    assert llm_resp.json()["data"]["configured"] is False

    proj = bp.create_project("API 引导")
    pid = proj["project_id"]
    turn = client.post(f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/intake/turn", json={"message": "测试工艺"})
    assert turn.status_code == 200
    assert turn.json()["data"]["status"] == "llm_required"

    reset = client.delete(f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/intake")
    assert reset.status_code == 200
    assert reset.json()["data"]["session"]["turn_count"] == 0
