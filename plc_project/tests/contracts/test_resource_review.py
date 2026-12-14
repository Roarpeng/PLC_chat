"""Offline-only resource analysis against an unrelated two-station transfer."""

import pytest

from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import method_cases
from gateway.app.services.plc import resource_review as rr
from plc_engine.af.methods import resources as engine
from plc_engine.af.station.spec import SpecError, Workspace
from tests.contracts.test_platform_delivery import pair


@pytest.fixture
def example(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "isolated"))
    p = bp.create_project("资源复核", "yaml", pair())
    pid = p["project_id"]
    replay = bp.replay(pid, [{"host": {"Start": True, "TaskNo": 28}, "dt_ms": 25}] * 10)
    zone = engine.Resource(
        name="Shared",
        members=[
            engine.Claim(station="ST01", request=[30], hold=[10], release={"Port.AckIn": True}),
            engine.Claim(station="ST02", request=[10], hold=[20], release={"Port.ReadyIn": False}),
        ],
    )
    check = engine.Checkpoint(station="ST02", pause=2, inspect=8, owner="controller", point=10)
    request = rr.Review(
        scenario=engine.Scenario(resources=[zone]),
        checkpoint=check,
        spec_hash=p["spec_hash"],
        replay_id=replay["replay_id"],
    )
    return pid, request, Workspace.from_files(p["files"]), replay["trace"]


def test_wait_without_double_hold_and_recovery(example):
    pid, req, _, _ = example
    report = rr.analyze(pid, req)
    zone = report["history"][2]["resources"]["Shared"]
    assert (
        zone["kind"] == "waiting"
        and zone["owners"][0]["station"] == "ST01"
        and zone["blocked"] == ["ST02"]
    )
    assert zone["owners"][0]["inputs"][0]["observed"] is False
    assert report["history"][3]["resources"]["Shared"]["released"] == ["ST01"]
    assert not any(r["kind"] == "conflict" for r in report["events"])
    assert report["recovery"]["eligible"] and report["recovery"]["ack_scan"] == 3
    assert report["recovery"]["reset_scan"] == 7
    req.checkpoint.inspect = 4
    assert not rr.analyze(pid, req)["recovery"]["eligible"]


def test_missing_never_means_released(example):
    _, req, ws, frames = example
    del frames[3]["stations"]["ST01"]["observations"]["Port.AckIn"]
    r = engine.analyze(ws, req.scenario, frames)
    assert r["history"][3]["resources"]["Shared"]["kind"] == "unknown"
    assert not engine.recover(ws, req.scenario, frames, r, req.checkpoint)["eligible"]
    with pytest.raises(SpecError):
        engine.analyze(ws, req.scenario, frames[1:])


def test_overlap_cycles_and_counterfactual(example):
    pid, req, ws, frames = example
    req.scenario.delay_resource = "Shared"
    req.scenario.delay_station = "ST01"
    req.scenario.delay_until = 4
    report = rr.analyze(pid, req)
    assert report["hypothetical"]
    assert report["history"][3]["resources"]["Shared"]["kind"] == "conflict"
    assert not report["recovery"]["eligible"]
    assert engine.cycles({"X": {"Y"}, "Y": {"Z"}, "Z": {"Y"}}) == ["Y", "Z"]
    other = req.scenario.resources[0].model_copy(deep=True)
    other.name = "Other"
    other.members[0].request = [10]
    other.members[0].hold = [20]
    other.members[1].request = [20]
    other.members[1].hold = [10]
    r = engine.analyze(ws, engine.Scenario(resources=[req.scenario.resources[0], other]), frames)
    assert r["history"][1]["cycle"] == ["ST01", "ST02"]


def test_wrong_events_stale_version_and_task(example):
    pid, req, ws, frames = example
    for event in (
        "late",
        "cancel",
        "repeat",
        "wrong_instance",
        "wrong_task",
        "wrong_request",
        "wrong_point",
    ):
        req.checkpoint.event = event
        result = rr.analyze(pid, req)["recovery"]
        assert not result["eligible"]
        if event != "cancel":
            assert result["event_check"]["blocked"]
    req.checkpoint.event = "normal"
    frames[4]["host"]["cmd"]["TaskNo"] = 29
    r = engine.analyze(ws, req.scenario, frames)
    assert not engine.recover(ws, req.scenario, frames, r, req.checkpoint)["eligible"]
    other = bp.copy_project(pid, req.spec_hash)
    with pytest.raises(SpecError):
        rr.analyze(other["project_id"], req)
    req.scenario.resources[0].members[0].hold = [30]
    with pytest.raises(SpecError):
        rr.analyze(pid, req)


def test_no_release_or_changed_task_parameters_block_review(example):
    _, req, ws, frames = example
    report = engine.analyze(ws, req.scenario, frames)
    frames[1]["host"]["cmd"]["JobNo"] = 1
    frames[2]["host"]["cmd"]["JobNo"] = 2
    result = engine.recover(ws, req.scenario, frames, report, req.checkpoint)
    assert not result["eligible"] and any("任务参数" in x for x in result["reasons"])
    for r in frames:
        r["host"]["cmd"].pop("JobNo", None)
    for r in frames:
        if r["stations"]["ST02"]["step"] == 20:
            r["stations"]["ST02"]["step"] = 30
    report = engine.analyze(ws, req.scenario, frames)
    result = engine.recover(ws, req.scenario, frames, report, req.checkpoint)
    assert not result["eligible"] and any("缺少中断实例释放" in x for x in result["reasons"])


def test_resource_method_lifecycle(example):
    pid, req, ws, _frames = example
    report = rr.analyze(pid, req)
    with pytest.raises(SpecError):
        rr.save(pid, req)
    req.expected_digest = report["digest"]
    saved = rr.save(pid, req)
    assert rr.options(pid, req.spec_hash)["saved"] == [saved]
    draft = rr.save(
        pid,
        rr.SaveMethod(**req.model_dump(), author="fixture", title="区域复核", reason="交接验证"),
        method=True,
    )
    assert len(rr.options(pid, req.spec_hash)["drafts"]) == 1
    pins = method_cases.approve(
        pid,
        method_cases.Approval(
            spec_hash=req.spec_hash,
            draft_id=draft["draft_id"],
            digest=draft["digest"],
            confirm=True,
        ),
    )
    chat = bp.create_conversation(pid, "锁定")["id"]
    proposal = bp.propose(
        pid, chat, req.spec_hash, {"kind": "pin_methods", "expected": pins["available"]}
    )
    new = bp.apply(pid, chat, proposal["proposal_id"])["spec_hash"]
    with pytest.raises(SpecError):
        rr.save(pid, req)
    opts = rr.options(pid, new)
    assert not opts["saved"] and not opts["replays"] and len(opts["locked"]) == 1
    methods = bp.method_review(pid, new)["methods"]
    assert not method_cases.blockers(ws, methods)
    assert method_cases.blockers(Workspace.from_files(pair(True)), methods)


def test_http_projection_does_not_trust_browser_evidence(example):
    from fastapi.testclient import TestClient
    from gateway.app.main import app

    pid, req, _, _ = example
    url = f"/api/v1/plc/af-workspace/projects/{pid}/resources"
    client = TestClient(app)
    metadata = client.get(url, params={"spec_hash": req.spec_hash}).json()["data"]
    assert metadata["devices"]["ST02"]["contacts"]["Port.ReadyIn"]["provider"] == "ST01.Ready"
    body = req.model_dump()
    response = client.post(url + "/analyze", json=body)
    assert response.status_code == 200
    digest = response.json()["data"]["digest"]
    assert client.post(url + "/analyze", json={**body, "trace": []}).status_code == 422
    assert client.post(url + "/save", json={**body, "expected_digest": digest}).status_code == 200
    body["checkpoint"]["point"] = 30
    assert client.post(url + "/save", json={**body, "expected_digest": digest}).status_code == 422


def test_changed_evidence_invalidates_method_before_approval(example):
    pid, req, _, _ = example
    req.expected_digest = rr.analyze(pid, req)["digest"]
    draft = rr.save(
        pid,
        rr.SaveMethod(**req.model_dump(), author="test", title="共享", reason="复核"),
        method=True,
    )
    path = bp._root(pid) / "replays" / (req.replay_id + ".json")
    row = bp._read(path)
    row["trace"][2]["dt_ms"] += 1
    bp._write(path, row)
    with pytest.raises(SpecError, match="证据"):
        method_cases.approve(
            pid,
            method_cases.Approval(
                spec_hash=req.spec_hash,
                draft_id=draft["draft_id"],
                digest=draft["digest"],
                confirm=True,
            ),
        )


def test_device_uses_come_from_actual_steps():
    from gateway.app.services.plc.capabilities import describe
    from tests.unit.test_af_station_types import _files

    devices = describe(Workspace.from_files(_files()))
    cylinders = [d for d in devices if d["device"] == "Cyl"]
    assert {d["station"] for d in cylinders} == {"ST01", "ST02"}
    for d in cylinders:
        assert any(u["kind"] == "command" and u["step"] == 10 for u in d["uses"])
        assert any(u["kind"] == "feedback" and u["ref"] == "AtA" for u in d["uses"])
