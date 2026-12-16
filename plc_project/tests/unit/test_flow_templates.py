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
    assert pick_hits[0]["template_id"] == "std.pick_pair"
    assert pick_hits[0]["inferred_profile"]["end_effector"] == "vacuum"
    assert pick_hits[0]["inferred_profile"]["has_fixture"] is True

    place_hits = match_templates_by_name("带治具下料放料站")
    assert place_hits[0]["template_id"] == "std.place_pair"
    assert place_hits[0]["inferred_profile"]["has_fixture"] is True

    rob_hits = match_templates_by_name("机器人取料工位")
    assert rob_hits[0]["template_id"] == "std.pick_pair"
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

    # Check template endpoints
    tpl_res = client.get("/api/v1/plc/af-workspace/flow-templates")
    assert tpl_res.status_code == 200
    assert {t["id"] for t in tpl_res.json()["data"]["templates"]} >= {"std.pick_pair", "std.place_pair"}

    match_res = client.post("/api/v1/plc/af-workspace/flow-templates/match", json={"name": "真空取料位"})
    assert match_res.status_code == 200
    assert match_res.json()["data"]["top_match"]["template_id"] == "std.pick_pair"

    preview_res = client.post(
        "/api/v1/plc/af-workspace/flow-templates/preview",
        json={"template_id": "auto", "name": "真空取料位", "mode": "pair"},
    )
    assert preview_res.status_code == 200
    assert len(preview_res.json()["data"]["steps"]) == 8

    # 1. Propose & apply Pick pair from blank project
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

    # 2. Attach Place station to same Hand ST10 (1-to-2)
    p2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": head1,
            "operation": {
                "kind": "instantiate_flow_node",
                "template_id": "std.place_pair",
                "name": "下料放料站",
                "mode": "attach_hand",
                "hand_station": "ST10",
                "profile": {"end_effector": "vacuum", "has_fixture": True},
            },
        },
    )
    assert p2.status_code == 200
    prop2 = p2.json()["data"]
    a2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop2['proposal_id']}/apply",
        json={},
    )
    assert a2.status_code == 200
    rec2 = bp.read_project(pid)
    assert [s["station"] for s in rec2["project"]["stations"]] == ["ST01", "ST02", "ST10"]
    assert len(rec2["project"]["stations"][2]["flow_nodes"]) == 2

    # 3. Verify safety skeleton lock on Step 60 of ST01
    bad_edit = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": rec2["spec_hash"],
            "operation": {
                "kind": "edit_step",
                "station": "ST01",
                "step": 60,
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
            "operation": {"kind": "delete_step", "station": "ST01", "step": 60},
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
    a3 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop3['proposal_id']}/apply",
        json={},
    )
    assert a3.status_code == 200
    rec3 = bp.read_project(pid)
    st01 = next(s for s in rec3["project"]["stations"] if s["station"] == "ST01")
    st10 = next(s for s in rec3["project"]["stations"] if s["station"] == "ST10")
    assert "Fixture" not in (st01.get("devices") or {})
    step140 = next(s for s in st10["steps"] if s["step"] == 140)
    assert step140["stable_ms"] == 180
    assert "Host.Start" in (st01["steps"][0].get("wait") or "")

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
    assert res_blank["operation"]["template_id"] == "std.pick_pair"

    pick = get_template("std.pick_pair")
    assert pick is not None
    files = pick.instantiate({}, "NLCell", name="取料工位", mode="pair")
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
