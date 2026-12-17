"""Unit tests for LLM-first blueprint NL Understanding Gate and two-step confirm_plan."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from gateway.app.services.plc import blueprint_nl, blueprint_projects as bp
from tests.unit.test_af_station_types import _files


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def _create_process_project() -> tuple[str, str]:
    project = bp.create_project("共享工位单元")
    pid = project["project_id"]
    chat = bp.create_conversation(pid, "初始化")
    proposal = bp.propose(pid, chat["id"], "", {"kind": "import_files", "files": _files()})
    bp.apply(pid, chat["id"], proposal["proposal_id"])
    return pid, bp.read_project(pid)["spec_hash"]


def _create_single_unshared_project() -> tuple[str, str]:
    import yaml
    from gateway.app.services.plc import blueprint_synthesizer

    project = bp.create_project("单工站单元")
    pid = project["project_id"]
    chat = bp.create_conversation(pid, "初始化")
    files = {
        "af-driver-registry.yaml": blueprint_synthesizer.default_registry_text(),
        "cell.yaml": yaml.safe_dump({
            "schema": "cell/1",
            "af_version": "3.0",
            "name": "SingleCell",
            "title": "单工站",
            "stations": {1: "主工位"},
            "components": {},
            "problems": {},
            "signals": {},
            "host": {"status": {"Step": {"type": "Int", "value": "Step", "label": "当前步"}}, "step_station": "ST01"},
            "links": {},
            "handshakes": {},
        }, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump({
            "schema": "station/1",
            "station": "ST01",
            "number": 1,
            "name": "主工位",
            "unit": "Unit1",
            "steps": [
                {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
                {"step": 10, "name": "等待触发", "wait": "TRUE", "stable_ms": 100, "next": 0},
                {"step": 999, "name": "故障复位", "no_guard": True, "when": [{"if": "NOT Alarm.Active", "goto": 0}]},
            ],
        }, allow_unicode=True, sort_keys=False),
    }
    proposal = bp.propose(pid, chat["id"], "", {"kind": "import_files", "files": files})
    bp.apply(pid, chat["id"], proposal["proposal_id"])
    return pid, bp.read_project(pid)["spec_hash"]


def test_nl_gate_requires_llm_without_silent_regex_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: None)
    pid, spec_hash = _create_single_unshared_project()
    chat = bp.create_conversation(pid, "改步骤")

    res = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "把第10步保持改为 500 毫秒", "require_llm": True},
    )
    assert res["kind"] == "llm_required"
    assert "DEEPSEEK_API_KEY" in res["message"]
    assert bp.proposals(pid, chat["id"]) == []


def test_nl_gate_blocks_unmapped_clauses_and_remembers_pending_intent(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    pid, spec_hash = _create_single_unshared_project()
    chat = bp.create_conversation(pid, "复合修改")

    turns = iter([
        # Turn 1: 即使识别出了步 10 stable_ms，后半句无法映射时必须整条拦截，不能只改一半
        json.dumps({
            "understood_summary": "将 ST01 第 10 步防抖设为 500ms",
            "operations": [{"kind": "step", "station": "ST01", "step": 10, "changes": {"stable_ms": 500}}],
            "ambiguities": [],
            "missing_slots": [],
            "unmapped_clauses": ["同时增加自定义温度 PID 控制"],
            "questions": ["标准工站目前只支持数字/状态步骤，自定义 PID 请先添加模拟量通道，是否仅执行第10步防抖修改？"],
            "candidates": [],
        }),
        # Turn 2: 收到上下文补充后确认执行单步
        json.dumps({
            "understood_summary": "仅将 ST01 第 10 步防抖设为 500ms",
            "operations": [{"kind": "step", "station": "ST01", "step": 10, "changes": {"stable_ms": 500}}],
            "ambiguities": [],
            "missing_slots": [],
            "unmapped_clauses": [],
            "questions": [],
            "candidates": [],
        }),
    ])
    monkeypatch.setattr(blueprint_nl, "chat_completion_raw", lambda *args, **kwargs: (next(turns), {}))

    r1 = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "把ST01步10保持改500毫秒，同时增加自定义温度PID控制", "require_llm": True, "use_llm": True},
    )
    assert r1["kind"] == "clarify"
    assert "同时增加自定义温度 PID 控制" in r1["unmapped_clauses"]
    assert bp.proposals(pid, chat["id"]) == []
    assert bp.conversation(pid, chat["id"])["pending_intent"]["original_prompt"]

    r2 = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "好的，只改第10步防抖到500毫秒", "require_llm": True, "use_llm": True},
    )
    assert r2["state"] == "draft"
    assert bp.conversation(pid, chat["id"]).get("pending_intent") is None


def test_nl_gate_two_step_confirmation_for_shared_type_and_process(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    pid, spec_hash = _create_process_project()
    chat = bp.create_conversation(pid, "修改共享工位")

    monkeypatch.setattr(
        blueprint_nl,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "understood_summary": "将工具位保护气缸伸出步骤（Step 10）超时从 5000ms 调整为 7000ms",
                "operations": [{"kind": "step", "station": "ST01", "step": 10, "changes": {"timeout_ms": 7000}}],
                "ambiguities": [],
                "missing_slots": [],
                "unmapped_clauses": [],
                "questions": [],
                "candidates": [],
            }),
            {},
        ),
    )

    plan_resp = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "把工具位步10气缸伸出超时改为7秒", "require_llm": True, "use_llm": True},
    )
    assert plan_resp["kind"] == "confirm_plan"
    assert plan_resp["impact_level"] == "high"
    assert set(plan_resp["affected_stations"]) == {"ST01", "ST02"}
    assert any("T01" in r for r in plan_resp["impact_reasons"])
    assert bp.proposals(pid, chat["id"]) == []

    # 取消计划后再重新触发确认
    cancelled = bp.propose(pid, chat["id"], spec_hash, {"kind": "cancel_plan"})
    assert cancelled["kind"] == "cancelled"

    plan_resp2 = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "把工具位步10气缸伸出超时改为7秒", "require_llm": True, "use_llm": True},
    )
    assert plan_resp2["kind"] == "confirm_plan"

    draft = bp.propose(pid, chat["id"], spec_hash, {"kind": "confirm_plan", "plan_id": plan_resp2["plan_id"]})
    assert draft["state"] == "draft"
    assert "timeout_ms: 7000" in draft["diff"]


def test_normalize_candidates_filters_strings_enriches_details_and_carries_pending_intent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    pid, spec_hash = _create_process_project()
    chat = bp.create_conversation(pid, "候选步骤详情测试")

    turns = iter([
        # Turn 1: clarify returns mix of invalid strings + valid station/step dicts
        json.dumps({
            "understood_summary": "需确认针对哪个工位的步骤调整",
            "operations": [],
            "ambiguities": [{"text": "多个工位存在相关步骤", "reason": "请确认目标步骤"}],
            "missing_slots": [],
            "unmapped_clauses": [],
            "questions": ["请先确认要修改哪个工位的步骤？"],
            "candidates": [
                "修改步骤",
                "插入步骤",
                {"station": "ST01", "step": 10},
            ],
        }),
        # Turn 2: triggered when user clicks '选择此步骤' (kind='step', empty prompt)
        json.dumps({
            "understood_summary": "将 ST01 第 10 步超时调整为 7000ms",
            "operations": [{"kind": "step", "station": "ST01", "step": 10, "changes": {"timeout_ms": 7000}}],
            "ambiguities": [],
            "missing_slots": [],
            "unmapped_clauses": [],
            "questions": [],
            "candidates": [],
        }),
    ])
    captured_prompts: list[str] = []

    def fake_llm(messages, *args, **kwargs):
        captured_prompts.append(json.loads(messages[1]["content"])["prompt"])
        return (next(turns), {})

    monkeypatch.setattr(blueprint_nl, "chat_completion_raw", fake_llm)

    r1 = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "把保护气缸伸出超时改为7秒", "require_llm": True, "use_llm": True},
    )
    assert r1["kind"] == "clarify"
    # String candidates must be discarded; valid step candidate enriched from ws
    assert len(r1["candidates"]) == 1
    cand = r1["candidates"][0]
    assert cand["station"] == "ST01"
    assert cand["step"] == 10
    assert cand["name"]
    assert cand["call_path"]
    assert cand["behavior_diff"]

    # Simulates legacy caller or '选择此步骤' sending kind='step' with empty prompt
    r2 = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "step", "station": "ST01", "step": 10, "prompt": ""},
    )
    assert r2["kind"] == "confirm_plan"
    assert "把保护气缸伸出超时改为7秒" in captured_prompts[1]


def test_nl_gate_exposes_flow_templates_and_validates_attach_existing(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    pid, spec_hash = _create_process_project()
    chat = bp.create_conversation(pid, "植入标准流程模板")

    seen_payloads: list[dict] = []

    def fake_llm(messages, *args, **kwargs):
        seen_payloads.append(json.loads(messages[1]["content"]))
        return (
            json.dumps({
                "understood_summary": "将工具休息工位 ST01 挂载标准放料流程模板（带定位保护气缸）",
                "operations": [
                    {
                        "kind": "instantiate_flow_node",
                        "template_id": "std.place_pair",
                        "mode": "attach_existing",
                        "station": "ST01",
                        "hand_station": "none",
                        "name": "工具休息工位",
                        "profile": {"has_fixture": True, "part_sensor": "single"},
                    }
                ],
                "ambiguities": [],
                "missing_slots": [],
                "unmapped_clauses": [],
                "questions": [],
                "candidates": [],
            }),
            {},
        )

    monkeypatch.setattr(blueprint_nl, "chat_completion_raw", fake_llm)
    res = bp.propose(
        pid,
        chat["id"],
        spec_hash,
        {"kind": "nl", "prompt": "工具休息工位 ST01 按标准放料逻辑控制保护气缸", "require_llm": True, "use_llm": True},
    )
    assert res["kind"] == "confirm_plan"
    assert "ST01" in res["affected_stations"]
    assert "ST02" in res["affected_stations"]
    assert {t["id"] for t in seen_payloads[0]["flow_templates"]} >= {
        "std.pick_place_station",
        "std.general_work_station",
    }
