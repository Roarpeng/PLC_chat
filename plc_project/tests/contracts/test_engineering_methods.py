"""Method revisions and timing counterexamples against real workspace snapshots."""

import json
from pathlib import Path
from shutil import copytree

import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_projects as bp
from plc_engine.af.methods import feedback, library
from plc_engine.af.station.replay import StationReplay
from plc_engine.af.station.spec import SpecError, Workspace


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "storage"))
    folder = copytree(library.CATALOG, tmp_path / "catalog")
    monkeypatch.setattr(library, "CATALOG", folder)
    return folder


def case(a, b, ms):
    return library.Case(label="interval", a=a, b=b, duration_ms=ms)


def test_version_pin_and_private_cases(catalog):
    first = bp.create_project("original", source="kuka")
    pid = first["project_id"]
    spec = first["spec_hash"]
    old = bp.version(pid, spec)
    first_ref = old["method_lock"][0]
    assert first_ref["version"] == 1
    rule = json.loads((catalog / "dual_feedback.v1.json").read_text(encoding="utf8"))
    (catalog / "v2.json").write_text(
        json.dumps({**rule, "version": 2, "title": "新版"}), encoding="utf8"
    )
    private = bp._root(pid) / "methods"
    private.mkdir()
    (private / "owned.json").write_text(
        json.dumps({**rule, "id": "customer_only", "title": "私有"}), encoding="utf8"
    )
    assert len(library.lock(bp._root(pid))) == 4
    second = bp.create_project("other", source="kuka")
    assert second["spec_hash"] == spec
    view = bp.method_review(second["project_id"], spec)
    assert len(view["methods"]) == 3 and view["methods"][0]["definition"]["version"] == 2
    assert "私有" not in str(view)
    original = bp.method_review(pid, spec)
    assert original["locked"] and original["methods"][0]["ref"] == first_ref
    replay = bp.replay(pid, [{"host": {}}])
    assert replay["method_lock"] == old["method_lock"]
    (catalog / "dual_feedback.v1.json").write_text(
        json.dumps({**rule, "title": "changed"}), encoding="utf8"
    )
    with pytest.raises(SpecError, match="dual_feedback v1"):
        bp.replay(pid, [{}])
    (catalog / "dual_feedback.v1.json").unlink()
    with pytest.raises(SpecError, match="dual_feedback v1"):
        bp.start_native(pid, spec)
    assert bp.jobs(pid) == []


def test_review_targets_come_from_saved_steps(catalog):
    client = TestClient(app)
    p = bp.create_project("service", source="kuka")
    url = "/api/v1/plc/af-workspace/projects/" + p["project_id"] + "/methods/review"
    payload = {"spec_hash": p["spec_hash"], "samples": [case(False, True, 2000).model_dump()]}
    data = client.post(url, json=payload).json()["data"]
    indexed = {item["ref"]["id"]: item for item in data["methods"]}
    devices = indexed["instance_identity"]["instances"]
    dock2 = next(d for d in devices if d["device"] == "Dock[2]")
    assert "Dock2_ToolPosA" in dock2["signals"]
    assert "Dock1_ToolPosA" not in dock2["signals"]
    valid, old, duplicate, cancelled, wrong_point = indexed["task_resume"]["traces"]
    assert valid["accepted"] == [3]
    assert duplicate["accepted"] == [4] and len(duplicate["blocked"]) == 2
    for trace in [old, cancelled, wrong_point]:
        assert not trace["accepted"] and trace["blocked"]
    targets = data["methods"][0]["targets"]
    assert len(targets) == 3
    target = targets[1]
    assert target["inputs"] == ["Dock2_ToolPosA", "Dock2_ToolPosB"]
    assert (target["step"], target["stable_ms"], target["mismatch_ms"]) == (205, 300, 2000)
    assert target["experiment"]["first_ms"] == {"either": 300, "both": None, "mismatch": 2000}
    assert target["experiment"]["divergence_ms"] == 300
    assert client.post(url, json={"spec_hash": "0" * 64}).status_code == 422
    assert (
        client.post(
            url,
            json={**payload, "samples": [{"label": "A", "a": "0", "b": False, "duration_ms": 400}]},
        ).status_code
        == 422
    )
    assert bp.read_project(p["project_id"])["spec_hash"] == p["spec_hash"]


def test_contiguous_intervals_and_missing_values():
    compare = feedback.compare
    assert compare([case(False, True, 299)], 300, 2000)["divergence_ms"] is None
    trace = compare(
        [case(True, True, 50), case(False, True, 299), case(False, False, 350)], 300, 2000
    )
    assert trace["first_ms"] == {"either": 350, "both": 649, "mismatch": None}
    trace = compare(
        [case(False, True, 299), case(None, True, 5), case(False, True, 299)], 300, 2000
    )
    assert trace["intervals"][1]["either"] is None and trace["divergence_ms"] is None
    assert compare([case(False, False, 500)], 300, 2000)["divergence_ms"] is None


def test_receipt_bound_to_the_reviewed_source(catalog, monkeypatch):
    import tools.build_station_v19 as native

    p = bp.create_project("校验交付", source="kuka")
    pid = p["project_id"]
    bp.save_hardware_profile(
        pid,
        {
            "controller_model_id": "siemens_s7_1511",
            "profile_name": "S7-1511",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "HARDWIRED_SAFETY_RELAY",
                    "physical_address": "%I0.0",
                }
            ],
        },
    )
    monkeypatch.setattr(
        native,
        "build",
        lambda *args: {"ok": True, "source_sha256": "different", "spec_hash": p["spec_hash"]},
    )
    job = bp.start_native(pid, p["spec_hash"], p["source_sha256"], confirmation=bp.release_scope(pid,p["spec_hash"])["fingerprint"])
    bp._native_futures[job["job_id"]].result(timeout=20)
    result = bp.job(pid, job["job_id"])
    assert result["state"] == "failed" and "不一致" in result["error"]
    with pytest.raises(SpecError):
        bp.saved_monitor_map(pid, job["job_id"])


def test_placeholders_block_build_but_identical_explicit_timing_is_legal(catalog):
    import yaml

    from gateway.app.services.plc import blueprint_synthesizer as synth

    project = bp.create_project("待确认", source="kuka")
    files = project["files"].copy()
    sample = {"step": 401, "name": "等待", "after": "T#500ms", "next": 0}
    # Use a simple standalone station with the same registered drivers.
    st = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "name": "计时工位",
        "steps": [
            {"step": 0, "when": [{"if": "Host.Start", "goto": 401}]},
            {**sample, "placeholder": True},
        ],
    }
    data = {
        "af-driver-registry.yaml": files["af-driver-registry.yaml"],
        "stations/ST01.yaml": yaml.safe_dump(st, allow_unicode=True, sort_keys=False),
        "cell.yaml": yaml.safe_dump(
            {
                "schema": "cell/1",
                "af_version": "3.0",
                "name": "ClockCell",
                "title": "计时",
                "profile": {"tia_version": "V19"},
                "stations": {1: "计时"},
                "components": {},
                "signals": {},
                "problems": {},
            }
        ),
    }
    p = bp.create_project("计时", source="yaml", files=data)
    assert p["release_blockers"]
    pid = p["project_id"]
    with pytest.raises(SpecError, match="占位"):
        bp.start_native(pid, p["spec_hash"])
    chat = bp.create_conversation(pid, "工程计时")
    proposal = bp.propose(
        pid,
        chat["id"],
        p["spec_hash"],
        {"kind": "edit_step", "station": "ST01", "step": 401, "changes": {"after": "T#500ms"}},
    )
    bp.apply(pid, chat["id"], proposal["proposal_id"])
    confirmed = bp.read_project(pid)
    assert not confirmed["release_blockers"]
    assert confirmed["spec_hash"] != p["spec_hash"] and bp.jobs(pid) == []
    with pytest.raises(SpecError, match="源码"):
        bp.start_native(pid, confirmed["spec_hash"], "wrong-source")
    assert synth._build_service_station_steps([synth._placeholder_service()], [])[1]["placeholder"]


@pytest.mark.parametrize("missing", [{}, {"Dock[2].ToolPresent": None}])
def test_missing_negated_feedback_cannot_release_a_wait(missing):
    runner = StationReplay(Workspace(Path(__file__).resolve().parents[3] / "af-workspace"), "ST60")
    runner.step = 205
    runner.vars["DockNo"] = 2
    for _ in range(7):
        scan = runner.scan(status=missing, dt_ms=100)
        assert scan.step == 205 and scan.condition["observed"] is None
    for _ in range(4):
        scan = runner.scan(status={"Dock[2].ToolPresent": False}, dt_ms=100)
    assert runner.step == 206
