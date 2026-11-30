"""Blueprint identity, concurrent conversations, and scan handshake contracts."""
from __future__ import annotations

import pytest

from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import project_store
from plc_engine.af.station.spec import SpecError


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def test_blank_project_gets_identity_then_two_station_handshake() -> None:
    project = bp.create_project("双站交接")
    assert project["spec_hash"] == ""
    chat = bp.create_conversation(project["project_id"], "创建工艺")
    proposal = bp.propose(project["project_id"], chat["id"], "", {
        "kind": "create_stations", "prompt": "上料站发出就绪后，加工站接收任务并回执"})
    assert {item["station"] for item in proposal["preview"]["project"]["stations"]} == {"ST01", "ST02"}
    saved = bp.apply(project["project_id"], chat["id"], proposal["proposal_id"])
    assert saved["state"] == "applied"
    assert bp.apply(project["project_id"], chat["id"], proposal["proposal_id"])["idempotent"] is True
    scans = [{"host": {"Start": True}}] + [{"host": {}} for _ in range(14)] + \
        [{"host": {"Start": True}}] + [{"host": {}} for _ in range(14)]
    result = bp.replay(project["project_id"], scans)
    assert set(result["final"]) == {"ST01", "ST02"}
    ack_high = [item for item in result["trace"] if item["links"]["Ack"]]
    assert ack_high
    assert result["trace"][-1]["links"] == {"Ready": False, "Ack": False}
    steps = [item["stations"]["ST02"]["step"] for item in result["trace"]]
    assert sum(1 for index, step in enumerate(steps)
               if step == 10 and (index == 0 or steps[index - 1] != 10)) == 2


def test_scoped_wait_insertion_uses_linked_port_and_preserves_saved_version() -> None:
    project = bp.create_project("插入等待")
    pid = project["project_id"]
    chat = bp.create_conversation(pid, "创建")
    created = bp.propose(pid, chat["id"], "", {"kind": "create_stations",
        "prompt": "上料站发出就绪后，加工站接收任务并回执"})
    bp.apply(pid, chat["id"], created["proposal_id"])
    saved = bp.read_project(pid)
    draft = bp.propose(pid, chat["id"], saved["spec_hash"], {
        "kind": "step", "station": "ST02", "step": 10, "prompt": "在这条关系上插入等待步骤"})
    import yaml
    steps = {step["step"]: step for step in yaml.safe_load(draft["files"]["stations/ST02.yaml"])["steps"]}
    inserted = steps[10]["next"]
    assert inserted not in (0, 10, 20, 30)
    assert steps[inserted]["wait"] == "Port.ReadyIn"
    assert steps[inserted]["next"] == 20
    assert bp.read_project(pid)["spec_hash"] == saved["spec_hash"]
    assert "ST01.Ready" in draft["preview"]["project"]["references"]["ST02.Port.ReadyIn"]["provider"]


def test_project_isolation_conflict_and_rebase() -> None:
    first = bp.create_project("KUKA A", "kuka")
    second = bp.create_project("KUKA B", "kuka")
    assert first["spec_hash"] == second["spec_hash"]
    pid = second["project_id"]
    left = bp.create_conversation(pid, "换电")
    right = bp.create_conversation(pid, "故障恢复")
    with pytest.raises(SpecError, match="不属于"):
        bp.conversation(first["project_id"], left["id"])
    base = second["spec_hash"]
    one = bp.propose(pid, left["id"], base, {"kind": "step", "station": "ST60", "step": 53,
                                             "prompt": "换电完成连续保持半秒", "changes": {"stable_ms": 500}})
    two = bp.propose(pid, right["id"], base, {"kind": "step", "station": "ST60", "step": 53,
                                              "prompt": "换电完成连续保持 600 毫秒", "changes": {"stable_ms": 600}})
    assert bp.apply(pid, left["id"], one["proposal_id"])["state"] == "applied"
    conflict = bp.apply(pid, right["id"], two["proposal_id"])
    assert conflict["state"] == "conflict"
    assert bp.proposal(pid, right["id"], two["proposal_id"])["state"] == "draft"
    rebased = bp.rebase(pid, right["id"], two["proposal_id"])
    assert rebased["base_hash"] == one["candidate_hash"]
    assert bp.apply(pid, right["id"], rebased["proposal_id"])["state"] == "applied"
    assert bp.read_project(first["project_id"])["spec_hash"] == base
    with pytest.raises(SpecError, match="不属于"):
        bp.version(first["project_id"], rebased["candidate_hash"])


def test_layout_does_not_change_spec_or_source() -> None:
    project = bp.create_project("KUKA", "kuka")
    before = bp.read_project(project["project_id"])
    bp.save_view(project["project_id"], {"viewport": {"x": 17, "y": 9, "zoom": 1.2},
                                          "collapsed": ["电池子流程"]})
    after = bp.read_project(project["project_id"])
    assert (before["spec_hash"], before["source_sha256"]) == (after["spec_hash"], after["source_sha256"])


def test_kuka_resume_confirmation_changes_only_selected_wait() -> None:
    import yaml

    project = bp.create_project("KUKA 续作", "kuka")
    chat = bp.create_conversation(project["project_id"], "换电续作")
    draft = bp.propose(project["project_id"], chat["id"], project["spec_hash"],
                       {"kind": "step", "station": "ST60", "step": 53,
                        "prompt": "换电完成信号连续保持半秒才允许从断点续作"})
    steps = {step["step"]: step for step in yaml.safe_load(draft["files"]["stations/ST60.yaml"])["steps"]}
    assert steps[53]["stable_ms"] == 500
    assert steps[61]["stable_ms"] == 300
    scans = []
    for index in range(130):
        scans.append({"dt_ms": 100, "host": {"Start": index == 0, "TaskNo": 7, "ToolNo": 1, "JobNo": 5},
                      "status": {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
                                 "Robot.Running": True, "Robot.ToolRun": True, "Robot.Done": index >= 75,
                                 "Robot.Suspended": True, "Robot.Segment": 17, "Robot.InPos": True,
                                 "Robot.WaitRelease": True, "Clamp.AtB": True,
                                 "Dock[1].Opened": True, "Dock[1].Closed": True, "Dock[1].ToolPresent": True,
                                 "Batt.LowPulse": index == 20, "Batt.Remaining": 500000,
                                 "Batt.SinceLastSwap": 500000,
                                 "IO.BattSt_SwapDone": index >= 60 or 40 <= index < 44}})
    before = bp.replay(project["project_id"], scans, station="ST60")
    after = bp.replay(project["project_id"], scans, station="ST60", conversation_id=chat["id"],
                      proposal_id=draft["proposal_id"])
    assert any(a["step"] == 54 and b["step"] == 53 for a, b in zip(before["trace"], after["trace"]))


def test_ambiguous_kuka_confirmation_lists_waits_only() -> None:
    project = bp.create_project("KUKA 消歧", "kuka")
    chat = bp.create_conversation(project["project_id"], "换电")
    result = bp.propose(project["project_id"], chat["id"], project["spec_hash"],
                        {"kind": "step", "prompt": "换电确认改为半秒"})
    assert result["kind"] == "clarify"
    assert [candidate["step"] for candidate in result["candidates"]] == [53, 61]


def test_existing_import_keeps_project_identity_and_marks_unrestored_objects() -> None:
    pid = project_store.new_project_id()
    project_store.put_project({"id": pid, "project_name": "导入的 TIA", "canvas":
                               {"project_name": "导入的 TIA", "blocks": {"FB_A": {}, "DB_B": {}},
                                "tags": {}, "hmi_widgets": {}}})
    assert any(item["id"] == pid for item in bp.importable_projects())
    attached = bp.attach_project(pid)
    assert attached["project_id"] == pid
    assert attached["imported_objects"] == ["DB_B", "FB_A"]
    assert attached["spec_hash"] == ""
    assert attached["pending_relations"]
    with pytest.raises(SpecError, match="尚无可执行"):
        bp.replay(pid, [])


def test_api_conflict_and_cross_project_job_lookup() -> None:
    from fastapi.testclient import TestClient
    from gateway.app.main import app

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    a = client.post(base, json={"name": "A", "source": "kuka"}).json()["data"]
    b = client.post(base, json={"name": "B", "source": "kuka"}).json()["data"]
    first = client.post(f"{base}/{b['project_id']}/conversations", json={"title": "甲"}).json()["data"]
    second = client.post(f"{base}/{b['project_id']}/conversations", json={"title": "乙"}).json()["data"]
    operation = {"kind": "step", "station": "ST60", "step": 53, "changes": {"stable_ms": 500}}
    one = client.post(f"{base}/{b['project_id']}/proposals", json={"conversation_id": first["id"],
                      "base_hash": b["spec_hash"], "operation": operation}).json()["data"]
    two = client.post(f"{base}/{b['project_id']}/proposals", json={"conversation_id": second["id"],
                      "base_hash": b["spec_hash"], "operation": {**operation, "changes": {"stable_ms": 600}}}).json()["data"]
    assert client.post(f"{base}/{b['project_id']}/proposals/{first['id']}/{one['proposal_id']}/apply").status_code == 200
    response = client.post(f"{base}/{b['project_id']}/proposals/{second['id']}/{two['proposal_id']}/apply")
    assert response.status_code == 409 and response.json()["detail"]["state"] == "conflict"
    assert client.get(f"{base}/{a['project_id']}/proposals/{first['id']}/{one['proposal_id']}").status_code == 404
    assert client.get(f"{base}/{a['project_id']}/native/foreign-job").status_code == 404


def test_ac01_project_crud_tia_import_and_object_states() -> None:
    from fastapi.testclient import TestClient
    from gateway.app.main import app

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"

    proj_a = client.post(base, json={"name": "产线 A", "source": "blank"}).json()["data"]
    kuka_files = bp.create_project("KUKA模板", "kuka")["files"]
    xml_doc = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<Document><SW.Blocks.FB><AttributeList><Name>FB_Shared</Name></AttributeList></SW.Blocks.FB></Document>"
    )
    proj_b = client.post(
        f"{base}/import-tia",
        json={
            "name": "导入产线 B",
            "xml_files": {"FB_Shared.xml": xml_doc},
            "canvas": {"blocks": {"Legacy_DB": {"block_type": "DB"}}},
            "af_files": kuka_files,
        },
    ).json()["data"]

    assert proj_b["source"] == "tia"
    assert set(proj_b["imported_objects"]) >= {"FB_Shared", "Legacy_DB"}
    states_by_id = {item["id"]: item for item in proj_b["object_states"]}
    assert states_by_id["ST60"]["restored"] is True
    assert states_by_id["ST60"]["editable"] is True
    assert states_by_id["FB_Shared"]["restored"] is False
    assert states_by_id["Legacy_DB"]["restored"] is False

    renamed = client.patch(f"{base}/{proj_a['project_id']}", json={"name": "产线 A-改"}).json()["data"]
    assert renamed["name"] == "产线 A-改"

    # Cross-project archive isolation
    assert client.get(f"{base}/{proj_a['project_id']}/native/job-from-b/archive").status_code == 409

    # Delete project cascades cleanly
    deleted = client.delete(f"{base}/{proj_a['project_id']}").json()["data"]
    assert deleted["deleted"] == proj_a["project_id"]
    assert client.get(f"{base}/{proj_a['project_id']}").status_code == 404


def test_ac02_conversations_scope_discard_conflict_and_three_way_rebase() -> None:
    from fastapi.testclient import TestClient
    from gateway.app.main import app

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    proj = client.post(base, json={"name": "KUKA 多对话", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]
    base_hash = proj["spec_hash"]

    c1 = client.post(
        f"{base}/{pid}/conversations",
        json={"title": "换电", "scope": {"level": "step", "station": "ST60", "step": 53}},
    ).json()["data"]
    c2 = client.post(
        f"{base}/{pid}/conversations",
        json={"title": "备选修改", "scope": {"level": "station", "station": "ST60"}},
    ).json()["data"]

    # Update scope, rename, close & reopen conversation
    patched = client.patch(
        f"{base}/{pid}/conversations/{c2['id']}",
        json={"title": "故障与备选", "status": "closed"},
    ).json()["data"]
    assert patched["title"] == "故障与备选"
    assert patched["status"] == "closed"
    reopened = client.patch(f"{base}/{pid}/conversations/{c2['id']}", json={"status": "open"}).json()["data"]
    assert reopened["status"] == "open"

    # Propose & discard a draft
    to_discard = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": c2["id"],
            "base_hash": base_hash,
            "operation": {"kind": "step", "station": "ST60", "step": 52, "changes": {"stable_ms": 150}},
        },
    ).json()["data"]
    disc = client.post(f"{base}/{pid}/proposals/{c2['id']}/{to_discard['proposal_id']}/discard").json()["data"]
    assert disc["state"] == "discarded"
    assert client.get(f"{base}/{pid}/conversations/{c2['id']}").json()["data"]["drafts"] == []
    listed = client.get(f"{base}/{pid}/conversations/{c2['id']}/proposals").json()["data"]["proposals"]
    assert any(item["proposal_id"] == to_discard["proposal_id"] and item["state"] == "discarded" for item in listed)

    # Conflict + 3-way rebase with collision detection
    p1 = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": c1["id"],
            "base_hash": base_hash,
            "operation": {"kind": "step", "station": "ST60", "step": 53, "changes": {"stable_ms": 500}},
        },
    ).json()["data"]
    p2 = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": c2["id"],
            "base_hash": base_hash,
            "operation": {"kind": "step", "station": "ST60", "step": 53, "changes": {"stable_ms": 700}},
        },
    ).json()["data"]
    p3_non_colliding = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": c2["id"],
            "base_hash": base_hash,
            "operation": {"kind": "step", "station": "ST60", "step": 52, "changes": {"stable_ms": 250}},
        },
    ).json()["data"]

    assert client.post(f"{base}/{pid}/proposals/{c1['id']}/{p1['proposal_id']}/apply").status_code == 200
    # Applied proposal cannot be rebased
    assert client.post(f"{base}/{pid}/proposals/{c1['id']}/{p1['proposal_id']}/rebase").status_code == 422

    # Conflicting apply returns 409 with current_diff, proposal_diff, conflict_details
    conflict_res = client.post(f"{base}/{pid}/proposals/{c2['id']}/{p2['proposal_id']}/apply")
    assert conflict_res.status_code == 409
    detail = conflict_res.json()["detail"]
    assert detail["state"] == "conflict"
    assert detail["current_diff"] and detail["proposal_diff"]
    assert any(item["step"] == 53 and item["collision"] for item in detail["conflict_details"])

    # Rebase colliding proposal -> supersedes old, produces draft with rebased_from.collisions
    rebased_col = client.post(f"{base}/{pid}/proposals/{c2['id']}/{p2['proposal_id']}/rebase").json()["data"]
    assert rebased_col["state"] == "draft"
    assert rebased_col["rebased_from"]["collisions"]
    assert bp.proposal(pid, c2["id"], p2["proposal_id"])["state"] == "superseded"

    # Rebase non-colliding proposal -> merges cleanly with empty collisions
    rebased_clean = client.post(
        f"{base}/{pid}/proposals/{c2['id']}/{p3_non_colliding['proposal_id']}/rebase"
    ).json()["data"]
    assert rebased_clean["rebased_from"]["collisions"] == []

    # Delete conversation does not alter saved head spec_hash
    head_before = client.get(f"{base}/{pid}").json()["data"]["spec_hash"]
    client.delete(f"{base}/{pid}/conversations/{c2['id']}")
    assert client.get(f"{base}/{pid}").json()["data"]["spec_hash"] == head_before


def test_ac03_clarify_persistence_partial_proposal_and_replay_compare() -> None:
    from fastapi.testclient import TestClient
    from gateway.app.main import app

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    proj = client.post(base, json={"name": "KUKA 消歧对比", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]
    conv = client.post(f"{base}/{pid}/conversations", json={"title": "消歧"}).json()["data"]

    # Ambiguous prompt -> clarify persisted into conversation messages with call_path
    clarify = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": proj["spec_hash"],
            "operation": {"kind": "step", "prompt": "换电确认改为半秒"},
        },
    ).json()["data"]
    assert clarify["kind"] == "clarify"
    assert [c["step"] for c in clarify["candidates"]] == [53, 61]
    assert "断点续作" in clarify["candidates"][0]["call_path"]
    assert "返回调用处" in clarify["candidates"][1]["call_path"]

    reloaded = client.get(f"{base}/{pid}/conversations/{conv['id']}").json()["data"]
    assert any(m.get("kind") == "clarify" and len(m.get("candidates", [])) == 2 for m in reloaded["messages"])

    # Compound NL with 1 deterministic + 1 ambiguous part -> partial proposal
    partial = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": proj["spec_hash"],
            "operation": {"kind": "nl", "prompt": "把 ST60 步骤 52 连续保持 200 毫秒；换电确认改为半秒"},
        },
    ).json()["data"]
    assert partial["partial"] is True
    assert len(partial["unresolved"]) == 1
    assert partial["graph_diff"]["modified_steps"][0]["step"] == 52

    # Scoped step 53 proposal + replay compare + persisted replay history
    draft = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": proj["spec_hash"],
            "operation": {
                "kind": "step",
                "station": "ST60",
                "prompt": "换电完成信号连续保持半秒才允许从断点续作",
            },
        },
    ).json()["data"]
    assert draft["graph_diff"]["modified_steps"] == [
        {"station": "ST60", "step": 53, "field": "stable_ms", "before": 300, "after": 500}
    ]
    scans = [
        {
            "dt_ms": 100,
            "host": {"Start": index == 0, "TaskNo": 7, "ToolNo": 1, "JobNo": 5},
            "status": {
                "Robot.CanAccept": True,
                "ToolId.Valid": True,
                "ToolId.ToolNo": 1,
                "Robot.Running": True,
                "Robot.ToolRun": True,
                "Robot.Done": index >= 75,
                "Robot.Suspended": True,
                "Robot.Segment": 17,
                "Robot.InPos": True,
                "Robot.WaitRelease": True,
                "Clamp.AtB": True,
                "Dock[1].Opened": True,
                "Dock[1].Closed": True,
                "Dock[1].ToolPresent": True,
                "Batt.LowPulse": index == 20,
                "Batt.Remaining": 500000,
                "Batt.SinceLastSwap": 500000,
                "IO.BattSt_SwapDone": index >= 60 or 40 <= index < 44,
            },
        }
        for index in range(130)
    ]
    cmp_res = client.post(
        f"{base}/{pid}/replay/compare",
        json={
            "scans": scans,
            "station": "ST60",
            "conversation_id": conv["id"],
            "proposal_id": draft["proposal_id"],
        },
    ).json()["data"]
    assert cmp_res["comparison"]["divergent"] is True
    assert cmp_res["comparison"]["first_divergence"]["base_step"] == 54
    assert cmp_res["comparison"]["first_divergence"]["candidate_step"] == 53
    history = client.get(f"{base}/{pid}/replays").json()["data"]["replays"]
    assert any(item["replay_id"] == cmp_res["replay_id"] for item in history)


def test_ac04_ac05_large_24_station_three_region_graph_and_layout() -> None:
    import yaml

    registry = (bp._KUKA / "af-driver-registry.yaml").read_text(encoding="utf-8")
    regions = ["上料区", "加工区", "下线区"]
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "AF_Line24",
        "title": "24 站三区总装线",
        "profile": {"tia_version": "V19"},
        "stations": {i + 1: f"工站{i + 1:02d}" for i in range(24)},
        "components": {"公共安全": {"station": 1, "number": 1}},
        "problems": {"条件不满足": 1},
        "signals": {
            "CommonPermit": {
                "dir": "I",
                "type": "Bool",
                "station": 1,
                "component": "公共安全",
                "label": "全线公共许可",
            }
        },
        "host": {"status": {}, "step_station": "ST01", "fault_rule": "any"},
        "links": {
            "CrossInterlock": {
                "source": "ST01.PermitOut",
                "target": "ST12.PermitIn",
                "relation": "跨区联锁",
                "role": "interlock",
            },
            "HandoverReq": {
                "source": "ST09.Ready",
                "target": "ST10.ReadyIn",
                "relation": "工件交接",
                "role": "request",
            },
            "HandoverAck": {
                "source": "ST10.Ack",
                "target": "ST09.AckIn",
                "relation": "工件交接",
                "role": "ack",
            },
        },
        "handshakes": {
            "Transfer_9_10": {
                "relation": "工件交接",
                "request": "HandoverReq",
                "ack": "HandoverAck",
            }
        },
    }
    files: dict[str, str] = {
        "af-driver-registry.yaml": registry,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
    }
    for i in range(24):
        sid = f"ST{i + 1:02d}"
        reg = regions[i // 8]
        ports: dict[str, dict[str, str]] = {}
        steps: list[dict[str, object]] = [
            {"step": 0, "name": "空闲", "wait": "IO.CommonPermit", "next": 10},
            {"step": 10, "name": "运行", "next": 0},
        ]
        if sid == "ST01":
            ports["PermitOut"] = {"direction": "out", "type": "Bool", "label": "跨区许可输出"}
            steps[0] = {"step": 0, "name": "空闲", "do": [{"set": "Port.PermitOut", "value": True}], "wait": "IO.CommonPermit", "next": 10}
        elif sid == "ST12":
            ports["PermitIn"] = {"direction": "in", "type": "Bool", "label": "跨区许可输入"}
            steps[0] = {"step": 0, "name": "等待许可", "wait": "Port.PermitIn AND IO.CommonPermit", "next": 10}
        elif sid == "ST09":
            ports["Ready"] = {"direction": "out", "type": "Bool", "label": "就绪"}
            ports["AckIn"] = {"direction": "in", "type": "Bool", "label": "回执"}
            steps = [
                {"step": 0, "name": "等待", "when": [{"if": "Host.Start AND IO.CommonPermit", "goto": 10}]},
                {"step": 10, "name": "发就绪", "do": [{"set": "Port.Ready", "value": True}], "next": 20},
                {"step": 20, "name": "等回执", "wait": "Port.AckIn", "next": 30},
                {"step": 30, "name": "复位", "do": [{"set": "Port.Ready", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
            ]
        elif sid == "ST10":
            ports["ReadyIn"] = {"direction": "in", "type": "Bool", "label": "就绪"}
            ports["Ack"] = {"direction": "out", "type": "Bool", "label": "回执"}
            steps = [
                {"step": 0, "name": "等就绪", "when": [{"if": "Port.ReadyIn AND IO.CommonPermit", "goto": 10}]},
                {"step": 10, "name": "回执", "do": [{"set": "Port.Ack", "value": True}], "next": 20},
                {"step": 20, "name": "等复位", "wait": "NOT Port.ReadyIn", "next": 30},
                {"step": 30, "name": "复位", "do": [{"set": "Port.Ack", "value": False}], "next": 0},
            ]
        files[f"stations/{sid}.yaml"] = yaml.safe_dump(
            {"schema": "station/1", "station": sid, "number": i + 1, "name": f"工站{i + 1:02d}", "region": reg, "ports": ports, "steps": steps},
            allow_unicode=True,
            sort_keys=False,
        )

    proj = bp.create_project("24站产线", "yaml", files)
    overview = proj["project"]
    assert len(overview["stations"]) == 24
    assert [r["id"] for r in overview["regions"]] == regions
    assert len(overview["references"]["IO.CommonPermit"]["uses"]) == 24
    rel_map = {r["relation"]: r for r in overview["relations"]}
    assert rel_map["跨区联锁"]["regions"] == ["上料区", "加工区"]
    assert len(rel_map["工件交接"]["links"]) == 2
    assert len(rel_map["工件交接"]["handshakes"]) == 1

    # Replay with missing permission on ST12 -> blocked condition identifies Port.PermitIn -> ST01
    rep = bp.replay(proj["project_id"], [{"host": {}, "status": {"ST12": {"IO.CommonPermit": False}}}])
    cond = rep["trace"][0]["stations"]["ST12"]["condition"]
    assert cond["observed"] is False
    assert any(p["endpoint"] == "ST01.PermitOut" for p in cond["providers"])

    # Saving view preserves spec_hash and source_sha256
    bp.save_view(proj["project_id"], {"collapsed": ["下线区"], "positions": {"ST01": {"x": 10, "y": 20}}})
    reloaded = bp.read_project(proj["project_id"])
    assert (reloaded["spec_hash"], reloaded["source_sha256"]) == (proj["spec_hash"], proj["source_sha256"])


def test_ac07_port_check_manual_operations_and_batch_atomic_rollback() -> None:
    from fastapi.testclient import TestClient
    from gateway.app.main import app

    client = TestClient(app)
    base = "/api/v1/plc/af-workspace/projects"
    proj = client.post(base, json={"name": "端口与批量编辑", "source": "blank"}).json()["data"]
    pid = proj["project_id"]
    conv = client.post(f"{base}/{pid}/conversations", json={"title": "联调"}).json()["data"]

    created = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": "",
            "operation": {"kind": "create_stations", "prompt": "上料站发出就绪后，加工站接收任务并回执"},
        },
    ).json()["data"]
    applied = client.post(f"{base}/{pid}/proposals/{conv['id']}/{created['proposal_id']}/apply").json()["data"]
    head = applied["spec_hash"]

    # Add an Int port and Bool port on ST01/ST02 via batch
    add_ports = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": head,
            "operation": {
                "kind": "batch",
                "operations": [
                    {"kind": "upsert_port", "station": "ST01", "name": "PartCode", "direction": "out", "type": "Int", "label": "零件码"},
                    {"kind": "upsert_port", "station": "ST02", "name": "PartCodeIn", "direction": "in", "type": "Int", "label": "零件码输入"},
                    {"kind": "link", "id": "PartCodeLink", "source": "ST01.PartCode", "target": "ST02.PartCodeIn", "relation": "工件交接", "role": "data"},
                ],
            },
        },
    ).json()["data"]
    head = client.post(f"{base}/{pid}/proposals/{conv['id']}/{add_ports['proposal_id']}/apply").json()["data"]["spec_hash"]

    # port-check: valid vs type mismatch vs already occupied
    ok_check = client.post(f"{base}/{pid}/port-check", json={"source": "ST01.PartCode", "target": "ST02.PartCodeIn"}).json()["data"]
    assert ok_check["valid"] is True and ok_check["write_owner"] == "ST01"
    bad_type = client.post(f"{base}/{pid}/port-check", json={"source": "ST01.PartCode", "target": "ST02.ReadyIn"}).json()["data"]
    assert bad_type["valid"] is False and bad_type["location"]["station"] == "ST02"

    # Atomic batch failure (second op creates dangling Port reference) rolls back completely
    bad_batch = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": conv["id"],
            "base_hash": head,
            "operation": {
                "kind": "batch",
                "operations": [
                    {"kind": "edit_step", "station": "ST02", "step": 10, "changes": {"name": "新名称"}},
                    {"kind": "edit_step", "station": "ST02", "step": 20, "changes": {"wait": "Port.NonExistent"}},
                ],
            },
        },
    )
    assert bad_batch.status_code == 422
    assert bad_batch.json()["detail"]["diagnostics"]
    assert client.get(f"{base}/{pid}").json()["data"]["spec_hash"] == head


def test_ac08_versioned_builds_and_historical_archive_download(monkeypatch) -> None:
    import hashlib
    from pathlib import Path

    proj = bp.create_project("KUKA 交付", "kuka")
    pid = proj["project_id"]
    v1_hash = proj["spec_hash"]
    conv = bp.create_conversation(pid, "交付对话")
    p = bp.propose(
        pid,
        conv["id"],
        v1_hash,
        {"kind": "step", "station": "ST60", "step": 53, "changes": {"stable_ms": 500}},
    )
    v2_hash = bp.apply(pid, conv["id"], p["proposal_id"])["spec_hash"]
    assert v2_hash != v1_hash

    def fake_native_build(workspace: Path, output: Path, name: str) -> dict:
        archive_file = output / "archive" / f"{name}.zap19"
        archive_file.parent.mkdir(parents=True, exist_ok=True)
        archive_file.write_bytes(b"zap19-v1-snapshot")
        return {
            "ok": True,
            "spec_hash": v1_hash,
            "source_sha256": "deadbeef",
            "io_binding": "pending",
            "archive": str(archive_file),
            "archive_sha256": hashlib.sha256(archive_file.read_bytes()).hexdigest(),
        }

    import tools.build_station_v19 as build_v19

    monkeypatch.setattr(build_v19, "build", fake_native_build)

    # Build the historical v1 snapshot even though head is v2
    job_rec = bp.start_native(pid, v1_hash)
    assert job_rec["is_historical"] is True
    assert job_rec["io_binding"]["status"] == "pending"

    # Wait for thread pool completion (exits immediately once done)
    for _ in range(200):
        cur = bp.job(pid, job_rec["job_id"])
        if cur["state"] != "running":
            break
        __import__("time").sleep(0.05)

    done_job = bp.job(pid, job_rec["job_id"])
    assert done_job["state"] == "done"
    assert done_job["is_historical"] is True
    archive_file = bp.archive(pid, job_rec["job_id"])
    assert archive_file.read_bytes() == b"zap19-v1-snapshot"
    assert any(j["job_id"] == job_rec["job_id"] and j["is_historical"] for j in bp.jobs(pid))

