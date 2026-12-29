"""Tests for extensible Flow-Node Templates: matching, pruning, AF compile, tune, lock, detach, API, and NL."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_nl, blueprint_projects as bp, flow_template_service
from plc_engine.af.flow_templates import (
    FlowTemplateRegistry,
    NameMatchRule,
    get_template,
    match_templates_by_name,
)
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.spec import SpecError, Workspace


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def test_registry_extensibility_and_name_auto_matching() -> None:
    custom_reg = FlowTemplateRegistry()

    @dataclass
    class MockPressTemplate:
        id: str = "std.press_fit"
        version: int = 1
        name: str = "标准伺服压装流程"
        short_badge: str = "STD-PRESS v1"
        category: str = "工艺装配"
        description: str = "压装检测闭环"
        roles: tuple[str, ...] = ("station_only",)
        capabilities: tuple = ()
        params: tuple = ()
        hooks: tuple = ()
        match_rules: NameMatchRule = NameMatchRule(keywords=("压装", "press"))

        def default_profile(self) -> dict[str, Any]:
            return {"has_force": True}

        def default_params(self) -> dict[str, Any]:
            return {}

        def default_hooks(self) -> dict[str, dict[str, Any]]:
            return {}

        def to_schema_dict(self) -> dict[str, Any]:
            return {"id": self.id, "name": self.name}

        def infer_profile(self, text: str) -> dict[str, Any]:
            return {"has_force": True}

        def preview(self, **kwargs: Any) -> dict[str, Any]:
            return {}

        def instantiate(self, files: dict[str, str], project_name: str, **kwargs: Any) -> dict[str, str]:
            return files

        def rebuild_station(self, files: dict[str, str], **kwargs: Any) -> dict[str, str]:
            return files

    custom_reg.register(MockPressTemplate())
    hits = custom_reg.match_by_name("ST03 轴承压装站")
    assert len(hits) == 1
    assert hits[0].template_id == "std.press_fit"

    pick_hits = match_templates_by_name("真空上料取料位")
    assert pick_hits[0]["template_id"] == "std.pick_place_station"
    assert pick_hits[0]["inferred_profile"]["end_effector"] == "vacuum"
    assert pick_hits[0]["inferred_profile"]["has_fixture"] is True

    place_hits = match_templates_by_name("带治具下料放料站")
    assert place_hits[0]["template_id"] == "std.pick_place_station"
    assert place_hits[0]["inferred_profile"]["has_fixture"] is True

    work_hits = match_templates_by_name("视觉检测拧紧工位")
    assert work_hits[0]["template_id"] == "std.general_work_station"
    assert work_hits[0]["inferred_profile"]["has_result_ok"] is True

    rob_hits = match_templates_by_name("机器人取料工位")
    assert rob_hits[0]["template_id"] == "std.pick_place_station"
    assert rob_hits[0]["inferred_profile"]["controller"] == "robot_job"


def test_capability_pruning_zero_ghost_io_and_af_compile() -> None:
    pick = get_template("std.pick_pair")
    assert pick is not None

    # Single sensor + no fixture -> zero PartEmpty, zero Fixture signals
    files_min = pick.instantiate(
        {},
        "MinPickCell",
        name="极简取料位",
        mode="pair",
        profile={
            "controller": "plc_direct",
            "end_effector": "gripper",
            "has_fixture": False,
            "part_sensor": "single",
            "force_guard": False,
        },
    )
    ws_min = Workspace.from_files(files_min)
    assert set(ws_min.stations["ST01"].devices.keys()) == {"PartPresent"}
    assert not any("Fix" in sig or "PartEmpty" in sig for sig in ws_min.cell.signals)
    comp_min = compile_workspace(ws_min)
    assert len(comp_min.blocks) > 0

    # Robot mode + vacuum + dual sensor + fixture + force guard
    files_full = pick.instantiate(
        {},
        "FullRobPickCell",
        name="机器人真空取料位",
        mode="pair",
        profile={
            "controller": "robot_job",
            "end_effector": "vacuum",
            "has_fixture": True,
            "part_sensor": "dual",
            "force_guard": True,
        },
        params={"stable_ms": 150, "retry_limit": 2},
    )
    ws_full = Workspace.from_files(files_full)
    assert set(ws_full.stations["ST01"].devices.keys()) == {"PartPresent", "PartEmpty", "Fixture"}
    assert set(ws_full.stations["ST10"].devices.keys()) == {"Robot", "VacValve", "BlowValve", "ForceOk"}
    assert "ServoZ" not in ws_full.stations["ST10"].devices
    assert any(s.step == 145 for s in ws_full.stations["ST10"].steps)
    comp_full = compile_workspace(ws_full)
    assert len(comp_full.blocks) > 0


def test_1_to_n_pick_and_place_pair_and_safety_skeleton_lock() -> None:
    client = TestClient(app)
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "CellPP", "source": "blank"}).json()["data"]
    pid = proj["project_id"]
    conv = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/conversations",
        json={"title": "主对话", "scope": "project"},
    ).json()["data"]
    cid = conv["id"]

    # Default catalog hides standalone half-side templates and exposes station-level ones
    tpl_res = client.get("/api/v1/plc/af-workspace/flow-templates")
    assert tpl_res.status_code == 200
    tpl_ids = {t["id"] for t in tpl_res.json()["data"]["templates"]}
    assert tpl_ids >= {"std.pick_place_station", "std.general_work_station"}
    assert "std.pick_pair" not in tpl_ids
    assert "std.place_pair" not in tpl_ids

    sub_res = client.get("/api/v1/plc/af-workspace/flow-templates?include_subflows=true")
    assert sub_res.status_code == 200
    assert {t["id"] for t in sub_res.json()["data"]["templates"]} >= {
        "std.pick_place_station",
        "std.general_work_station",
        "std.pick_pair",
        "std.place_pair",
    }

    match_res = client.post("/api/v1/plc/af-workspace/flow-templates/match", json={"name": "真空取料位"})
    assert match_res.status_code == 200
    assert match_res.json()["data"]["top_match"]["template_id"] == "std.pick_place_station"

    preview_res = client.post(
        "/api/v1/plc/af-workspace/flow-templates/preview",
        json={"template_id": "auto", "name": "真空取料位", "mode": "pair"},
    )
    assert preview_res.status_code == 200
    assert len(preview_res.json()["data"]["steps"]) == 16

    # 1. Propose & apply atomic Pick+Place station from blank project
    p1 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": "",
            "operation": {
                "kind": "instantiate_flow_node",
                "template_id": "auto",
                "name": "真空上料取料位",
                "mode": "pair",
            },
        },
    )
    assert p1.status_code == 200
    prop1 = p1.json()["data"]
    a1 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop1['proposal_id']}/apply",
        json={},
    )
    assert a1.status_code == 200
    head1 = a1.json()["data"]["spec_hash"]

    # 2. Attach second Pick+Place station to same Hand ST10 (1-to-2)
    p2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": head1,
            "operation": {
                "kind": "instantiate_flow_node",
                "template_id": "std.pick_place_station",
                "name": "下料放料站",
                "mode": "attach_hand",
                "hand_station": "ST10",
                "profile": {"end_effector": "vacuum", "has_fixture": True},
            },
        },
    )
    assert p2.status_code == 200
    prop2 = p2.json()["data"]
    assert prop2["graph_diff"]["risk_level"] == "SAFETY_CRITICAL"
    a2_blocked = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop2['proposal_id']}/apply",
        json={},
    )
    assert a2_blocked.status_code == 422
    a2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop2['proposal_id']}/apply",
        json={"confirm_safety": True, "safety_ack_reason": "测试附加第二工站并建立互锁"},
    )
    assert a2.status_code == 200
    rec2 = bp.read_project(pid)
    assert [s["station"] for s in rec2["project"]["stations"]] == ["ST01", "ST02", "ST10"]
    assert len(rec2["project"]["stations"][2]["flow_nodes"]) == 4

    # 3. Verify safety skeleton lock on Pick Step 160 of ST01
    bad_edit = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": rec2["spec_hash"],
            "operation": {
                "kind": "edit_step",
                "station": "ST01",
                "step": 160,
                "changes": {"wait": "TRUE"},
            },
        },
    )
    assert bad_edit.status_code == 422

    bad_del = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": rec2["spec_hash"],
            "operation": {"kind": "delete_step", "station": "ST01", "step": 160},
        },
    )
    assert bad_del.status_code == 422

    # 4. Micro-tune ST01 via tune_flow_node (L1 param + L2 hook + capability toggle)
    p3 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": rec2["spec_hash"],
            "operation": {
                "kind": "tune_flow_node",
                "station": "ST01",
                "node_id": "fn_pick_ST01",
                "params": {"stable_ms": 180, "t_act_ms": 2000},
                "hooks": {"on_pre_pick": {"extra_wait": "Host.Start"}},
                "profile": {"has_fixture": False},
            },
        },
    )
    assert p3.status_code == 200
    prop3 = p3.json()["data"]
    assert prop3["graph_diff"]["risk_level"] == "SAFETY_CRITICAL"
    a3 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop3['proposal_id']}/apply",
        json={"confirm_safety": True, "safety_ack_reason": "测试移除夹具设备"},
    )
    assert a3.status_code == 200
    rec3 = bp.read_project(pid)
    st01 = next(s for s in rec3["project"]["stations"] if s["station"] == "ST01")
    st10 = next(s for s in rec3["project"]["stations"] if s["station"] == "ST10")
    assert "Fixture" not in (st01.get("devices") or {})
    step140 = next(s for s in st10["steps"] if s["step"] == 140)
    assert step140["stable_ms"] == 180
    step100 = next(s for s in st01["steps"] if s["step"] == 100)
    assert "Host.Start" in (step100.get("wait") or "")

    # 5. Detach escape hatch allows deleting or mutating Step 60 freely
    p4 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": rec3["spec_hash"],
            "operation": {"kind": "detach_flow_node", "station": "ST01", "node_id": "fn_pick_ST01"},
        },
    )
    assert p4.status_code == 200
    prop4 = p4.json()["data"]
    a4 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop4['proposal_id']}/apply",
        json={},
    )
    assert a4.status_code == 200
    rec4 = bp.read_project(pid)
    st01_detached = next(s for s in rec4["project"]["stations"] if s["station"] == "ST01")
    assert st01_detached["flow_nodes"][0]["detached"] is True


def test_nl_fast_paths_for_flow_templates() -> None:
    res_blank = blueprint_nl.resolve_nl_intent(
        None,
        {},
        "NLCell",
        {"kind": "nl", "prompt": "新建真空上料取料位"},
    )
    assert res_blank["status"] == "resolved"
    assert res_blank["operation"]["kind"] == "instantiate_flow_node"
    assert res_blank["operation"]["template_id"] == "std.pick_place_station"

    tpl = get_template("std.pick_place_station")
    assert tpl is not None
    files = tpl.instantiate({}, "NLCell", name="取放工位", mode="pair")
    ws = Workspace.from_files(files)
    res_tune = blueprint_nl.resolve_nl_intent(
        ws,
        files,
        "NLCell",
        {"kind": "nl", "prompt": "把 ST01 取料稳定延时改成 160ms"},
    )
    assert res_tune["status"] == "resolved"
    assert res_tune["operation"]["kind"] == "tune_flow_node"
    assert res_tune["operation"]["params"]["stable_ms"] == 160


def _sample_tool_dock_cell_files() -> dict[str, str]:
    from gateway.app.services.plc import blueprint_synthesizer as synth

    groups = [
        {
            "id": "tool_dock",
            "name": "工具休息工位",
            "devices": [
                {"id": "ToolPresent", "label": "工具在位检测", "driver": "digital_sensor"},
                {"id": "ToolId", "label": "工具ID识别", "driver": "tool_id_pins"},
            ],
            "instances": [
                {"id": "ST01", "name": "工具休息工位1", "number": 1, "key": 1, "io": {"ToolPresent": [None], "ToolId": [None, None, None]}},
                {"id": "ST02", "name": "工具休息工位2", "number": 2, "key": 2, "io": {"ToolPresent": [None], "ToolId": [None, None, None]}},
            ],
        },
        {
            "id": "robot",
            "name": "机器人",
            "devices": [
                {"id": "Robot", "label": "KUKA机器人", "driver": "robot_job"},
                {"id": "ClampValve", "label": "快换夹紧/松开阀", "driver": "valve_1sol"},
            ],
            "instances": [
                {"id": "ST03", "name": "机器人单元", "number": 3, "key": None, "io": {"ClampValve": [None, None]}},
            ],
        },
    ]
    ops = [
        {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "等待工具在位"},
        {"group": "tool_dock", "action": "identify", "devices": ["ToolId"], "label": "识别工具编号"},
        {"group": "robot", "action": "pick", "devices": ["Robot"], "label": "取工具"},
        {"group": "robot", "action": "lock_ack", "devices": ["Robot", "ClampValve"], "label": "夹紧工具并回执"},
        {"group": "robot", "action": "run", "devices": ["Robot"], "label": "执行作业"},
        {"group": "robot", "action": "place", "devices": ["Robot"], "label": "放回工具"},
        {"group": "robot", "action": "release_ack", "devices": ["Robot", "ClampValve"], "label": "松开工具并回执"},
    ]
    spec = {
        "structure": "process",
        "safety": {"fault_reaction": "abort"},
        "stations": groups,
        "workflow": {"selector": "JobNo", "groups": groups, "operations": ops},
    }
    from gateway.app.services.plc import blueprint_intake

    preview_res = blueprint_intake._build_preview_analysis(
        spec,
        "KUKA机器人到工具休息工位取工具和放回工具",
        {"io_entries": []},
        "DockCell",
        synth.default_registry_text(),
    )
    return synth._compile_plan_to_files(preview_res["plan"], "", "DockCell")


def test_tool_dock_keywords_attach_existing_multi_instance_and_auto_apply() -> None:
    dock_hits = match_templates_by_name("工具休息工位 旋转气缸保护 KUKA机器人")
    assert dock_hits[0]["template_id"] == "std.pick_place_station"
    assert dock_hits[0]["inferred_profile"]["has_fixture"] is True
    assert dock_hits[0]["inferred_profile"]["controller"] == "robot_job"

    pick_hits = match_templates_by_name("机器人拿取工具位")
    assert pick_hits[0]["template_id"] == "std.pick_place_station"
    assert pick_hits[0]["inferred_profile"]["controller"] == "robot_job"

    base_files = _sample_tool_dock_cell_files()
    updated_files, applied = flow_template_service.auto_apply_recommended_flow_templates(
        base_files,
        "DockCell",
        "KUKA机器人到工具休息工位取工具和放回工具，带旋转气缸保护",
    )
    assert [a["template_id"] for a in applied] == ["std.tool_rest_station"]
    ws = Workspace.from_files(updated_files)
    assert {n.template for n in ws.stations["ST01"].flow_nodes} == {"std.tool_rest_station"}
    assert [s.step for s in ws.stations["ST01"].steps] == [0, 5, 10, 20, 30, 40, 50, 60, 70, 80, 999]
    assert set(ws.stations["ST01"].ports.keys()) >= {
        "Req_Pick",
        "Req_Place",
        "Req_ToolID",
        "Op_Done",
        "Allow_Pick",
        "Allow_Place",
        "Done",
        "ErrorID",
    }
    assert ws.stations["ST03"].flow_nodes == ()  # Robot ST03 stays dedicated to move & handle

    tuned_files = flow_template_service.tune_flow_node(
        updated_files,
        {
            "station": "ST01",
            "node_id": "fn_rest_T01",
            "params": {"t_handover_ms": 6200},
            "sync_peer": True,
        },
    )
    ws_tuned = Workspace.from_files(tuned_files)
    step_20 = next(s for s in ws_tuned.stations["ST01"].steps if s.step == 20)
    assert step_20.timeout_ms == 6200
    assert len(compile_workspace(ws_tuned).blocks) > 0


def test_pick_place_multi_instance_and_general_work_and_custom_crud() -> None:
    pp = get_template("std.pick_place_station")
    assert pp is not None
    files_multi = pp.instantiate(
        {},
        "MultiDockCell",
        name="工具休息站",
        mode="pair",
        instance_count=3,
        profile={"controller": "robot_job", "has_fixture": True, "part_sensor": "single"},
    )
    ws_multi = Workspace.from_files(files_multi)
    assert {"ST01", "ST02", "ST03", "ST10"}.issubset(ws_multi.stations.keys())
    assert {n.template for n in ws_multi.stations["ST01"].flow_nodes} == {"std.pick_pair", "std.place_pair"}
    assert len(ws_multi.stations["ST10"].flow_nodes) == 6  # 3 Pick + 3 Place
    assert len(compile_workspace(ws_multi).blocks) > 0

    work = get_template("std.general_work_station")
    assert work is not None
    files_work = work.instantiate(
        {},
        "WorkCell",
        name="视觉拍照检测工位",
        mode="station_only",
        instance_count=2,
        profile={"has_fixture": False, "has_part_sensor": True, "has_result_ok": True},
    )
    ws_work = Workspace.from_files(files_work)
    assert {"ST01", "ST02"}.issubset(ws_work.stations.keys())
    assert "Fixture" not in ws_work.stations["ST01"].devices
    assert "WorkOk" in ws_work.stations["ST01"].devices
    assert len(compile_workspace(ws_work).blocks) > 0

    # Rebuild work station with fixture enabled & release on fault
    files_work_rebuilt = work.rebuild_station(
        files_work,
        station_id="ST01",
        node_id="fn_work_T01",
        profile={"has_fixture": True, "fault_fixture_policy": "release"},
        params={"work_dwell_ms": 1200},
    )
    ws_rebuilt = Workspace.from_files(files_work_rebuilt)
    assert "Fixture" in ws_rebuilt.stations["ST01"].devices
    assert next(s for s in ws_rebuilt.stations["ST01"].steps if s.step == 20).stable_ms == 1200
    assert len(compile_workspace(ws_rebuilt).blocks) > 0

    # REST Custom Template CRUD + Save station as template
    client = TestClient(app)
    created_res = client.post(
        "/api/v1/plc/af-workspace/flow-templates/custom",
        json={
            "name": "定制真空换爪位",
            "short_badge": "VAC-DOCK",
            "base_template_id": "std.pick_place_station",
            "keywords": ["换爪位", "定制换爪"],
            "default_profile": {"end_effector": "vacuum", "has_fixture": False},
        },
    )
    assert created_res.status_code == 200
    custom_tpl = created_res.json()["data"]["template"]
    cid = custom_tpl["id"]
    assert custom_tpl["is_custom"] is True

    m_custom = match_templates_by_name("定制换爪工站")
    assert m_custom[0]["template_id"] == cid

    upd_res = client.put(
        f"/api/v1/plc/af-workspace/flow-templates/custom/{cid}",
        json={"name": "定制真空换爪位Pro", "base_template_id": "std.pick_place_station", "keywords": ["换爪Pro"]},
    )
    assert upd_res.status_code == 200
    assert upd_res.json()["data"]["template"]["name"] == "定制真空换爪位Pro"

    # Save an applied project's station as custom template
    proj = client.post("/api/v1/plc/af-workspace/projects", json={"name": "SaveTplCell", "source": "blank"}).json()["data"]
    pid = proj["project_id"]
    conv = client.post(f"/api/v1/plc/af-workspace/projects/{pid}/conversations", json={"title": "c", "scope": "project"}).json()["data"]
    prop = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": "",
            "operation": {"kind": "instantiate_flow_node", "template_id": "std.general_work_station", "name": "拧紧站", "mode": "station_only"},
        },
    ).json()["data"]
    client.post(f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{conv['id']}/{prop['proposal_id']}/apply", json={})

    saved_res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/stations/ST01/save-as-template",
        json={"name": "产线标准拧紧模板", "keywords": ["产线拧紧"]},
    )
    assert saved_res.status_code == 200
    saved_tpl = saved_res.json()["data"]["template"]
    assert saved_tpl["base_template_id"] == "std.general_work_station"

    del_res = client.delete(f"/api/v1/plc/af-workspace/flow-templates/custom/{cid}")
    assert del_res.status_code == 200
    assert get_template(cid) is None
