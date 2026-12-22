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
    # Single-question focus: keep at most 1 highest-priority gap per guided turn.
    assert len(turn1["session"]["blocking_gaps"]) == 1
    assert turn1["session"]["interview_mode"] == "guided"
    assert turn1["session"]["turn_budget"] == blueprint_intake.MAX_GUIDED_TURNS
    gap_domains = {g["domain"] for g in turn1["session"]["blocking_gaps"]}
    assert gap_domains <= {"architecture", "safety"}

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


def test_intake_auto_repairs_internal_workflow_gap(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr("gateway.app.services.plc.blueprint_synthesizer.llm_settings", lambda: None)

    broken_group = [
        {
            "id": "tool_dock",
            "name": "工具位",
            "devices": [{"id": "ToolPresent", "label": "工具在位", "driver": "digital_sensor"}],
            "instances": [{"id": "ST01", "name": "工具位1", "number": 1, "key": 1}],
        },
        {
            "id": "robot",
            "name": "机器人",
            "devices": [
                {"id": "Robot", "label": "KUKA机器人", "driver": "robot_job"},
                {"id": "ClampValve", "label": "快换阀", "driver": "valve_1sol"},
            ],
            "instances": [{"id": "ST02", "name": "机器人单元", "number": 2, "key": None, "io": {"Robot": [None], "ClampValve": [None, None]}}],
        },
        {
            "id": "job_device",
            "name": "作业设备",
            "devices": [{"id": "JobDevice", "label": "作业设备", "driver": "process_device"}],
            "instances": [{"id": "ST03", "name": "作业设备单元", "number": 3, "key": None}],
        },
    ]
    broken_ops = [
        {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "工具在位"},
        {"group": "robot", "action": "pick", "devices": ["Robot"], "label": "取工具"},
        {"group": "robot", "action": "lock_ack", "devices": ["Robot", "ClampValve"], "label": "夹紧工具并回执"},
        {"group": "robot", "action": "run", "devices": ["Robot"], "label": "作业"},
        {"group": "robot", "action": "release_ack", "devices": ["Robot", "ClampValve"], "label": "松开并回执"},
        {"group": "robot", "action": "place", "devices": ["Robot"], "label": "放回工具"},
    ]
    fixed_ops = [
        broken_ops[0],
        broken_ops[1],
        broken_ops[2],
        {
            "group": "job_device",
            "action": "invoke",
            "devices": ["JobDevice"],
            "command": "Start",
            "arguments": {"job": 1},
            "requires": {"Ready": True},
            "feedback": {"Done": True},
            "timeout_ms": 10000,
            "label": "启动作业设备",
        },
        broken_ops[3],
        broken_ops[5],
        broken_ops[4],
    ]

    calls = iter([
        json.dumps({
            "assistant_reply": "整理完成。",
            "spec_patch": {
                "project_summary": "自修复测试",
                "structure": "process",
                "safety": {"fault_reaction": "abort"},
                "stations": broken_group,
                "workflow": {"selector": "JobNo", "groups": broken_group, "operations": broken_ops},
            },
            "blocking_gaps": [],
            "assumptions": [],
            "ready_to_generate": True,
        }),
        json.dumps({
            "spec_patch": {
                "workflow": {"selector": "JobNo", "groups": broken_group, "operations": fixed_ops},
            }
        }),
    ])
    call_count = 0

    def fake_single(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return next(calls), {}

    monkeypatch.setattr(blueprint_intake, "chat_completion_raw", fake_single)

    proj = bp.create_project("Workflow自修测试")
    res = bp.intake_turn(proj["project_id"], "按作业号去拿工具并执行作业再放回")
    # Fast interactive contract: never block on silent multi-round LLM repairs during intake.
    assert call_count == 1
    assert res["status"] == "refining"
    assert res["session"]["blocking_gaps"][0]["id"] == "workflow"
    assert len(res["session"]["blocking_gaps"][0]["options"]) == 2
    assert res["session"]["craft_draft"]["stations"]
    assert res["session"]["warnings"]


def test_deterministic_fast_repair_converges_without_extra_llm_call(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr("gateway.app.services.plc.blueprint_synthesizer.llm_settings", lambda: None)

    groups = [
        {
            "id": "tool_dock",
            "name": "工具休息工位",
            "devices": [{"id": "ToolPresent", "label": "工具在位检测", "driver": "digital_sensor"}],
            "instances": [
                {"id": "ST01", "name": "工位1", "number": 1, "key": 1, "io": {"ToolPresent": [None]}},
                {"id": "ST02", "name": "工位2", "number": 2, "key": 2, "io": {"ToolPresent": [None]}},
            ],
        },
        {
            "id": "robot",
            "name": "机器人",
            "devices": [
                {"id": "Robot", "label": "KUKA机器人", "driver": "robot_job"},
                {"id": "ClampValve", "label": "快换夹紧/松开阀", "driver": "valve_1sol"},
            ],
            "instances": [{"id": "ST03", "name": "机器人单元", "number": 3, "key": None, "io": {"ClampValve": [None, None]}}],
        },
        {
            "id": "job_device",
            "name": "作业设备",
            "devices": [{"id": "JobDevice", "label": "工具侧作业设备", "driver": "process_device"}],
            "instances": [{"id": "ST04", "name": "作业设备单元", "number": 4, "key": None, "io": {"JobDevice": [None]}}],
        },
    ]
    swapped_ops = [
        {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "工具在位"},
        {"group": "robot", "action": "pick", "devices": ["Robot"], "label": "取工具"},
        {"group": "robot", "action": "lock_ack", "devices": ["Robot", "ClampValve"], "label": "夹紧工具并回执"},
        {
            "group": "job_device",
            "action": "invoke",
            "devices": ["JobDevice"],
            "command": "Start",
            "arguments": {"job": "JobNo"},
            "requires": {"Ready": True},
            "feedback": {"Done": True},
            "timeout_ms": 30000,
            "label": "启动作业设备",
        },
        {"group": "robot", "action": "run", "devices": ["Robot"], "label": "作业"},
        {"group": "robot", "action": "release_ack", "devices": ["Robot", "ClampValve"], "label": "松开工具并回执"},
        {"group": "robot", "action": "place", "devices": ["Robot"], "label": "放回工具"},
    ]

    llm_call_count = 0

    def fake_llm(*args, **kwargs):
        nonlocal llm_call_count
        llm_call_count += 1
        return (
            json.dumps({
                "assistant_reply": "梳理完成。",
                "spec_patch": {
                    "project_summary": "双工位取工具测试",
                    "structure": "process",
                    "safety": {"fault_reaction": "abort"},
                    "stations": groups,
                    "workflow": {"selector": "JobNo", "groups": groups, "operations": swapped_ops},
                },
                "blocking_gaps": [],
                "assumptions": [],
                "ready_to_generate": True,
            }),
            {},
        )

    monkeypatch.setattr(blueprint_intake, "chat_completion_raw", fake_llm)
    proj = bp.create_project("确定性快修测试")
    res = bp.intake_turn(proj["project_id"], "按作业号去拿工具并执行作业再放回")
    assert llm_call_count == 1
    assert res["status"] == "ready"
    assert res["session"]["ready_to_generate"] is True
    assert res["session"]["blocking_gaps"] == []
    assert res["preview_analysis"] is not None


def test_intake_workflow_two_round_carry_forward_repair(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr("gateway.app.services.plc.blueprint_synthesizer.llm_settings", lambda: None)

    groups = [
        {
            "id": "tool_dock",
            "name": "工具休息工位",
            "devices": [{"id": "ToolPresent", "label": "工具在位检测", "driver": "digital_sensor"}],
            "instances": [
                {"id": "ST01", "name": "工位1", "number": 1, "key": 1},
                {"id": "ST02", "name": "工位2", "number": 2, "key": 2},
            ],
        },
        {
            "id": "job_device",
            "name": "作业设备",
            "devices": [{"id": "JobDevice", "label": "作业设备", "driver": "process_device"}],
            "instances": [{"id": "ST03", "name": "作业设备单元", "number": 3, "key": None}],
        },
    ]
    base_op = {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "等待工具在位"}
    bad_invoke = {
        "group": "job_device",
        "action": "invoke",
        "devices": ["JobDevice"],
        "command": "Start",
        "arguments": {"job": "bad_param"},
        "requires": {"Ready": True},
        "feedback": {"Done": True},
        "timeout_ms": 10000,
        "label": "启动作业设备",
    }
    good_invoke = {**bad_invoke, "arguments": {"job": "JobNo"}}

    responses = iter([
        # Main turn: missing JobDevice op altogether
        json.dumps({
            "assistant_reply": "整理完成。",
            "spec_patch": {
                "project_summary": "多轮递进修复测试",
                "structure": "process",
                "safety": {"fault_reaction": "abort"},
                "stations": groups,
                "workflow": {"selector": "JobNo", "groups": groups, "operations": [base_op]},
            },
            "blocking_gaps": [],
            "assumptions": [],
            "ready_to_generate": True,
        }),
        # Repair Round 1: adds JobDevice op, but with bad argument string
        json.dumps({
            "spec_patch": {
                "workflow": {"selector": "JobNo", "groups": groups, "operations": [base_op, bad_invoke]},
            }
        }),
        # Repair Round 2: fixes argument using Round 1's carried-forward error
        json.dumps({
            "spec_patch": {
                "workflow": {"selector": "JobNo", "groups": groups, "operations": [base_op, good_invoke]},
            }
        }),
    ])
    call_count = 0

    def fake_two_round(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        return next(responses), {}

    monkeypatch.setattr(blueprint_intake, "chat_completion_raw", fake_two_round)

    proj = bp.create_project("递进修复测试")
    res = bp.intake_turn(proj["project_id"], "按作业号检查工位并启动作业设备")
    # Fast interactive contract: single LLM call per turn, honest warning & whiteboard draft.
    assert call_count == 1
    assert res["status"] == "refining"
    assert res["session"]["warnings"]
    assert res["session"]["blocking_gaps"][0]["id"] == "workflow"
    assert res["session"]["craft_draft"]["flows"]

def test_workflow_check_coverage_ignores_clamp_dual_sensors_and_single_override() -> None:
    from gateway.app.services.plc import workflow as wf_mod

    spec = {
        "workflow": {
            "selector": "ToolNo",
            "groups": [
                {
                    "id": "Dock",
                    "name": "休息工位",
                    "instances": [{"id": "ST01", "name": "休息位1", "number": 1, "key": 1, "io": {}}],
                    "devices": [
                        {"id": "Present", "label": "在位光电", "driver": "digital_sensor"},
                        {"id": "Cover", "label": "保护盖气缸", "driver": "actuator_2pos"},
                    ],
                },
                {
                    "id": "Cell",
                    "name": "作业位",
                    "instances": [{"id": "ST02", "name": "作业位", "number": 2, "key": None, "io": {}}],
                    "devices": [{"id": "Robot", "label": "机器人", "driver": "robot_job"}],
                },
            ],
            "operations": [
                {"group": "Dock", "action": "all_on", "devices": ["Present"], "label": "检查在位"},
                {"group": "Dock", "action": "extend", "devices": ["Cover"], "label": "开盖"},
                {"group": "Cell", "action": "pick", "devices": ["Robot"], "label": "取工具"},
                {"group": "Cell", "action": "run", "devices": ["Robot"], "label": "执行作业"},
                {"group": "Cell", "action": "place", "devices": ["Robot"], "label": "放工具"},
            ],
        }
    }
    # Clamp/cover dual sensors must NOT falsely trigger dual tool-presence requirement.
    wf_mod.check_coverage(spec, "夹紧/松开到位为两个独立传感器，每个休息工位配置 1 路在位光电，取工具和放回工具。")
    # Explicit later single-sensor override must clear earlier wording.
    wf_mod.check_coverage(spec, "两路信号联合检测在位；后续改为：仅使用 1 路在位光电传感器判断在位")


def test_intake_switches_to_redescribe_mode_at_turn_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "deepseek-test", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr(
        blueprint_intake,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "assistant_reply": "请继续确认。",
                "spec_patch": {},
                "blocking_gaps": [
                    {
                        "id": "gap_repeat",
                        "domain": "devices",
                        "question": "请确认某个细节？",
                        "reason": "test",
                        "options": [{"id": "a", "label": "方案A", "value": "A"}],
                    }
                ],
                "assumptions": [],
                "ready_to_generate": False,
            }),
            {},
        ),
    )
    project = bp.create_project("轮次预算测试")
    pid = project["project_id"]
    last = None
    for idx in range(blueprint_intake.MAX_GUIDED_TURNS):
        last = bp.intake_turn(pid, f"补充说明 {idx}")
    assert last is not None
    assert last["session"]["interview_mode"] == "redescribe"
    assert last["session"]["remaining_turns"] == 0
    assert len(last["session"]["blocking_gaps"]) >= 1

    # Submitting a full rewrite must NOT trigger the canned "已追问 N 轮" loop again,
    # and must replace stale coordination / combined_prompt.
    rewrite_msg = "[工位运行逻辑完整重写，请以此覆盖早期冲突条件]\n休息工位有1个保护气缸和2个到位传感器，按取放顺序运行。"
    rewritten = bp.intake_turn(pid, rewrite_msg)
    assert "避免继续冗长追问" not in rewritten["assistant_reply"]
    assert rewritten["session"]["combined_prompt"] == rewrite_msg
    assert rewritten["session"]["interview_mode"] == "guided"
