"""Tests for zero-LLM CraftSpec whiteboard, arrow-flow parser, soft quotes, and CODESYS L1 export API."""
from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest

from gateway.app.services.plc import blueprint_intake, blueprint_nl, blueprint_projects as bp, craft_draft
from tests.unit.test_af_station_types import _files


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def test_parse_arrow_flows_handles_mixed_arrows_and_commas() -> None:
    text = (
        "请求取工具--->检测是否有工具->保护气缸伸出-->保护气缸伸出到位-->机器人移动-->快换盘锁紧-->保护气缸缩回\n"
        "请求放工具-->检测无工具-->保护气缸伸出，伸出到位，机器人移动，快换盘松开，保护气缸缩回"
    )
    flows = craft_draft.parse_arrow_flows(text)
    assert len(flows) == 2
    assert flows[0]["title"] == "请求取工具"
    assert flows[0]["steps"][0]["label"] == "检测是否有工具"
    assert flows[0]["steps"][-1]["label"] == "保护气缸缩回"
    assert flows[1]["title"] == "请求放工具"
    assert any(s["label"] == "快换盘松开" for s in flows[1]["steps"])


def test_craft_draft_patch_persists_without_llm() -> None:
    project = bp.create_project("白板零延迟测试")
    pid = project["project_id"]
    res = bp.update_intake_draft(
        pid,
        {
            "stations": [{"id": "ST01", "name": "休息工位", "count": 2, "role": "station", "devices": ["保护气缸"]}],
            "parse_flow_text": "请求取工具 -> 检测在位 -> 开盖 -> 锁紧 -> 关盖",
            "safety": {"fault_reaction": "stop", "recovery_mode": "review_reset", "debounce_ms": 200},
        },
    )
    draft = res["craft_draft"]
    assert draft["stations"][0]["count"] == 2
    assert len(draft["flows"]) == 1
    assert draft["flows"][0]["steps"][1]["label"] == "开盖"
    assert draft["safety"]["estop_readonly"] is True


def test_intake_softens_bad_source_quote_without_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "m", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)
    monkeypatch.setattr(
        blueprint_intake,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "assistant_reply": "已按你的描述整理完毕。",
                "spec_patch": {
                    "structure": "process",
                    "safety": {"fault_reaction": "stop"},
                    "workflow": {
                        "selector": "none",
                        "groups": [
                            {
                                "id": "dock",
                                "name": "休息工位",
                                "instances": [{"id": "ST01", "name": "休息位1", "number": 1, "key": None, "io": {}}],
                                "devices": [{"id": "Present", "label": "在位传感器", "driver": "digital_sensor"}],
                            }
                        ],
                        "operations": [
                            {
                                "group": "dock",
                                "action": "all_on",
                                "devices": ["Present"],
                                "label": "检测在位",
                                "source_quote": "LLM 自己改写的不存在于原文的引用句",
                            }
                        ],
                    },
                },
                "blocking_gaps": [],
                "assumptions": [],
                "ready_to_generate": True,
            }),
            {},
        ),
    )
    project = bp.create_project("软引用测试")
    res = bp.intake_turn(project["project_id"], "休息工位检测有工具就放行")
    assert res["status"] == "ready"
    assert res["session"]["ready_to_generate"] is True
    assert any("软提示" in w for w in res["session"]["warnings"])


def test_export_codesys_l1_and_zip_download() -> None:
    from plc_engine.af.station.spec import SpecError

    project = bp.create_project("CODESYS导出测试", source="yaml", files=_files())
    pid = project["project_id"]
    with pytest.raises(SpecError, match="H002_SAFETY_CHANNEL_UNBOUND"):
        bp.export_codesys_l1(pid)

    bp.save_hardware_profile(
        pid,
        {
            "controller_model_id": "codesys_v35_generic",
            "profile_name": "CODESYS V3.5",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "HARDWIRED_SAFETY_RELAY",
                    "physical_address": "%IX0.0",
                    "safety_module": "Pilz PNOZ",
                }
            ],
        },
    )
    summary = bp.export_codesys_l1(pid)
    assert summary["manifest"]["delivery_level"] == "L1"
    assert summary["manifest"]["target"] == "codesys_v3.5"
    assert summary["lint_report"]["passed"] is True
    assert any(f.endswith("project.xml") for f in summary["files"])

    filename, data = bp.build_codesys_zip(pid)
    assert filename.endswith(".zip")
    with zipfile.ZipFile(BytesIO(data), "r") as zf:
        names = zf.namelist()
        assert "generated/codesys/project.xml" in names
        assert "generated/codesys/manifest.json" in names


def test_outcome_folding_and_flow_hints() -> None:
    flows = craft_draft.parse_arrow_flows(
        "请求取工具 -> 检测是否有工具 -> 有工具 -> 保护气缸伸出 -> 机器人移动 -> 快换盘锁紧"
    )
    steps = flows[0]["steps"]
    # "有工具" must be folded into "检测是否有工具" instead of creating a bogus standalone step!
    assert len(steps) == 4
    assert steps[0]["kind"] == "check"
    assert "空位禁取" in steps[0]["condition"]
    hints = craft_draft.compute_flow_hints(flows)
    assert any("到位确认" in h["message"] for h in hints)
    assert any("许可确认" in h["suggested_node"]["label"] for h in hints)


def test_suggest_nodes_fast_paths_without_llm() -> None:
    res_arrow = craft_draft.suggest_nodes_from_text("双反馈检测 -> 延时200ms -> 申请干涉区")
    assert res_arrow["source"] == "local_arrow"
    assert len(res_arrow["nodes"]) == 3

    res_rule = craft_draft.suggest_nodes_from_text("ToolID核验，防抖150ms，超时3s报警")
    assert res_rule["source"] == "local_rule"
    assert res_rule["nodes"][0]["stable_ms"] == 150
    assert res_rule["nodes"][0]["timeout_ms"] == 3000


def test_commit_craft_draft_compiles_to_valid_af_and_codesys_l1() -> None:
    from plc_engine.af.station.spec import Workspace
    from plc_engine.targets import codesys

    project = bp.create_project("白板直转蓝图测试")
    pid = project["project_id"]
    bp.update_intake_draft(
        pid,
        {
            "stations": [
                {"id": "tool_rest", "name": "工具休息工位", "count": 2, "role": "station", "devices": ["保护气缸"]},
                {"id": "robot", "name": "KUKA机器人作业工位", "count": 1, "role": "robot", "devices": ["KUKA机器人", "快换夹紧气缸"]},
                {"id": "job_device", "name": "测试作业设备", "count": 1, "role": "station", "devices": ["测试作业设备"]},
            ],
            "parse_flow_text": "请求取工具 -> 检测是否有工具 -> 有工具 -> 保护气缸伸出 -> 伸出到位 -> 机器人移动 -> 快换盘锁紧 -> 保护气缸缩回",
            "interlocks": [
                {"id": "il_pick_place_mutex", "label": "取放互斥", "status": "confirmed", "category": "mutex"},
                {"id": "il_dual_feedback", "label": "双反馈防矛盾", "status": "confirmed", "category": "sensor"},
                {"id": "il_host_dedup", "label": "重复TaskNo去重", "status": "confirmed", "category": "interface"},
                {"id": "il_power_resume", "label": "断点恢复", "status": "confirmed", "category": "recovery"},
            ],
            "safety": {"fault_reaction": "stop", "recovery_mode": "review_reset", "debounce_ms": 200},
        },
    )
    committed = bp.commit_craft_draft(pid)
    assert committed["spec_hash"]
    ws = Workspace.from_files(committed["files"])
    assert ws.cell.af_version == "3.0"
    # T01 is a TRUE shared station type expanded to ST01 & ST02 (single step template, isolated IO!)
    assert "stations/T01.yaml" in committed["files"]
    assert set(ws.stations) == {"ST00", "ST01", "ST02", "ST03", "ST04"}
    assert ws.stations["ST00"].role == "process"
    assert "LastTaskNo" in ws.stations["ST00"].vars
    assert ws.stations["ST01"].name == "工具休息工位 1"
    assert ws.stations["ST02"].name == "工具休息工位 2"
    assert ws.stations["ST03"].name == "KUKA机器人作业工位"
    assert ws.stations["ST03"].devices["Robot"].driver == "robot_job"
    assert ws.stations["ST04"].name == "测试作业设备"
    assert ws.stations["ST04"].devices["JobDev"].driver == "process_device"
    cds_bundle = codesys.compile_workspace(ws)
    assert cds_bundle["lint_report"]["passed"] is True
    assert cds_bundle["manifest"]["delivery_level"] == "L1"
    assert cds_bundle["manifest"]["verification"]["tc6_deep"]["passed"] is True
    assert any("AF_ReadSysTime" in w for w in cds_bundle["manifest"]["warnings"])
