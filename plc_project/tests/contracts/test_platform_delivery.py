"""Independent versions, repeatable target probes and read-only evidence."""

import json
import shutil
from types import SimpleNamespace

import pytest
import yaml

from gateway.app.services.plc import (
    blueprint_evidence as ev,
)
from gateway.app.services.plc import (
    blueprint_nl as nl,
)
from gateway.app.services.plc import (
    blueprint_projects as bp,
)
from gateway.app.services.plc import runtime_evidence as live
from gateway.app.services.plc import station_workspace as svc
from gateway.app.services.plc.blueprint_positions import reserve_position
from plc_engine.af.methods import library
from plc_engine.af.station.replay import replay_cell
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.targets import iron
from plc_engine.targets.projection import ordered, project
from tests.unit.test_af_station_types import _files


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "isolated"))


def pair(reverse=False):
    files = nl.simple_transfer(
        "中转验证", "给料站发出就绪信号后，包装站接收并确认。", _files()["af-driver-registry.yaml"]
    )
    if reverse:
        for sid, idx in [("ST01", 2), ("ST02", 1)]:
            key = f"stations/{sid}.yaml"
            doc = yaml.safe_load(files[key])
            doc.update(unit="Pack", em_index=idx)
            files[key] = yaml.safe_dump(doc, allow_unicode=True)
    return files


def test_neutral_projection_and_order(monkeypatch):
    f = pair(True)
    model = project({k: v for k, v in f.items() if "registry" not in k})
    assert [x.id for x in ordered(model)] == ["ST02", "ST01"]
    with pytest.raises(SpecError):
        nl.simple_transfer("a", "包装站发出就绪后，输送站接收并确认，再压装", "")
    scans = [{"host": {"Start": v}} for v in ([True] * 14 + [False]) * 2]
    for rev in (False, True):
        files = pair(rev)
        ref = replay_cell(Workspace.from_files(files), scans)
        assert not ref["handshake_violations"]
        assert ref["trace"][1]["stations"]["ST02"]["step"] == (0 if rev else 10)
        assert sum(row["stations"]["ST01"]["step"] == 10 for row in ref["trace"]) == 4
        assert ref["trace"][-1]["stations"]["ST02"]["step"] == 0
        monkeypatch.setenv("PLC_AF_TARGET", "siemens")
        new = svc.preview(files)
        monkeypatch.setenv("PLC_AF_TARGET", "legacy")
        old = svc.preview(files)
        assert new["source_sha256"] == old["source_sha256"]
        assert new["manifest"] == old["manifest"]
    monkeypatch.setenv("PLC_AF_TARGET", "nonsense")
    with pytest.raises(SpecError):
        svc.preview(f)


def test_spare_position():
    files = _files()
    new = reserve_position(files, "ST02", "北侧备用")
    assert files["stations/ST00.yaml"] == new["stations/ST00.yaml"]
    a, b = map(Workspace.from_files, [files, new])
    assert b.stations["ST03"].reserved
    assert a.cell.links == b.cell.links and a.cell.host == b.cell.host
    assert all(b.cell.signals[k] == s for k, s in a.cell.signals.items())
    fresh = set(b.cell.signals) - set(a.cell.signals)
    assert len(fresh) == 4 and all(
        b.cell.signals[k].manual_only and not b.cell.signals[k].address for k in fresh
    )
    preview = svc.preview(new)
    assert bp._compute_graph_diff(files, new, preview)["touched_stations"] == ["ST03"]
    assert "北侧备用" in bp._release_blockers(preview)[0]
    with pytest.raises(ValueError):
        iron.handshake(project(new), [True])


def test_copy_and_scope_do_not_authorize_different_versions():
    p = bp.create_project("验证", source="yaml", files=pair())
    pid, h = p["project_id"], p["spec_hash"]
    c = bp.copy_project(pid, h)
    cid = c["project_id"]
    assert cid != pid and c["files"] == p["files"]
    scope = bp.release_scope(pid, h)
    assert bp.release_scope(pid, h) == scope
    assert any("CPU" in reason for reason in scope["blockers"])
    with pytest.raises(SpecError, match="CPU"):
        bp.start_native(pid, h, confirmation=scope["fingerprint"])
    with pytest.raises(SpecError, match="确认已失效"):
        bp.start_native(pid, h)
    with pytest.raises(SpecError, match="确认已失效"):
        bp.start_native(cid, h, confirmation=scope["fingerprint"])
    chat = bp.create_conversation(pid, "monitor")
    op = {
        "kind": "monitor_endpoint",
        "endpoint": "opc.tcp://localhost:12345",
        "cpu": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5",
    }
    candidate = bp.propose(pid, chat["id"], h, op)
    result = bp.apply(pid, chat["id"], candidate["proposal_id"])
    with pytest.raises(SpecError, match="确认已失效"):
        bp.start_native(pid, h, confirmation=scope["fingerprint"])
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
    assert not bp.release_scope(pid, result["spec_hash"])["blockers"]
    assert bp.read_project(cid)["spec_hash"] == h
    assert bp.read_project(pid)["spec_hash"] == result["spec_hash"] != h
    ws = Workspace.from_files(candidate["files"])
    from plc_engine.af.station.emit import compile_workspace

    code = compile_workspace(ws)
    marker = code.monitor_map["identity"]["expected"]
    assert marker in "".join(code.files.values()) and len(marker) == 64
    assert marker == compile_workspace(ws).monitor_map["identity"]["expected"]


def test_versioned_decision_and_explicit_upgrade(tmp_path, monkeypatch):
    catalog = shutil.copytree(library.CATALOG, tmp_path / "catalog")
    monkeypatch.setattr(library, "CATALOG", catalog)
    p = bp.create_project("交接")
    pid = p["project_id"]
    chat = bp.create_conversation(pid, "说明")["id"]
    d = bp.propose(
        pid, chat, "", {"kind": "simple_transfer", "prompt": "装配站发出就绪后，取料站回执"}
    )
    h = bp.apply(pid, chat, d["proposal_id"])["spec_hash"]
    event = {"task": "a", "request": "r", "instance": "ST02"}
    body = ev.Decision(
        spec_hash=h,
        owner="controller",
        reason="测试",
        events=[
            dict(**event, kind="pause", point="10"),
            {**event, "kind": "ack", "task": "old"},
            dict(**event, kind="ack"),
            dict(**event, kind="resume", point="10"),
        ],
        save=True,
    )
    proof = ev.review(pid, body)
    assert proof["accepted"] == [4] and proof["blocked"][0]["index"] == 2
    report = ev.evidence(pid, h)
    assert len(report["requirements"][0]["matches"]) == 2
    assert len(report["decisions"]) == 1
    rule = json.loads((catalog / "task_resume.v1.json").read_text(encoding="utf8"))
    (catalog / "v2.json").write_text(json.dumps({**rule, "version": 2}), encoding="utf8")
    new = ev.evidence(pid, h)
    assert new["methods"] != new["available"]
    op = bp.propose(pid, chat, h, {"kind": "pin_methods", "expected": new["available"]})
    h2 = bp.apply(pid, chat, op["proposal_id"])["spec_hash"]
    assert ev.evidence(pid, h2)["methods"] == new["available"]
    assert ev.evidence(pid, h)["methods"] == report["methods"]
    assert ev.evidence(pid, h2)["decisions"] == []
    with pytest.raises(SpecError, match="版本已变化"):
        ev.review(pid, body)


def test_runtime_disagreement_gaps_and_reconnect(monkeypatch):
    clock = [0]
    monkeypatch.setattr(live, "monotonic", lambda: clock[0])
    info = {"key": "ID", "heartbeat": "H", "expected": "A", "endpoint": "opc.tcp://one"}
    state = {
        "map": {"identity": info, "build": {"project_id": "p", "job_id": "j", "spec_hash": "x"}},
        "project_id": "p",
        "job_id": "j",
    }
    s = SimpleNamespace(connected=True, generation=1, endpoint="opc.tcp://one", interval_ms=500)

    def ok(id, beat):
        return live.verify(state, s, {"ID": id, "H": beat})["verified"]

    assert not ok(None, 0) and not ok("B", 1) and not ok("A", 2) and ok("A", 3)
    clock[0] = 6
    assert not ok("A", 3)
    s.generation = 2
    assert not ok("A", 7) and ok("A", 8)
    s.endpoint = "opc.tcp://two"
    assert not ok("A", 9)
    s.connected = False
    assert not ok("A", 10)


@pytest.mark.skipif(not (iron.TOOL_DIR / "ironplcc.exe").exists(), reason="pinned IronPLC missing")
def test_compiled_st_against_reference():
    for rev in (False, True):
        report = iron.handshake(project(pair(rev)), ([True] * 14 + [False]) * 2)
        assert report["first_difference"] is None and len(report["trace"]) == 30
    station = {
        "station": "Inspect",
        "number": 1,
        "devices": {"X": {"driver": "digital_sensor"}, "Y": {"driver": "digital_sensor"}},
        "steps": [{"step": 9, "wait": "NOT X.Active AND NOT Y.Active", "stable_ms": 300}],
    }
    model = project({"cell.yaml": "{}", "stations/A.yaml": yaml.safe_dump(station)})
    report = iron.predicate(
        model,
        "Inspect",
        9,
        [
            {"a": a, "b": False, "dt_ms": 100}
            for a in [False, True, False, None, False, False, False]
        ],
    )
    assert not report["first_difference"]
    assert [x["observed"]["met"] for x in report["trace"]] == [False] * 6 + [True]
    with pytest.raises(ValueError):
        iron.predicate(model, "Inspect", 9, [{"a": "TRUE", "b": True, "dt_ms": 10}])


def test_pair_ownership_and_trace_contract():
    from plc_engine.targets.traces import compare_capture, scenarios

    pair_files = nl.simple_transfer(
        "移交", "上料就绪后加工站接单并回执", _files()["af-driver-registry.yaml"]
    )
    examples = scenarios(project(pair_files))
    assert not examples[0]["trace"][-1]["owner"]
    assert all(ex["trace"][-1]["issues"] for ex in examples[1:])
    assert examples[-1]["trace"][-1]["owner"] == examples[-1]["request"]
    job = {
        "project_id": "x",
        "spec_hash": "abc",
        "source_sha256": "sha",
        "job_id": "123",
        "state": "done",
    }
    result = dict(
        **job,
        source_hash="p",
        scope="handshake",
        trace=[{"scan": 1, "inputs": {"Start": True}, "observed": {"ready": True}}],
    )
    assert compare_capture(result, {}, {})["status"] == "pending"
    other = dict(
        **job,
        target="PLCSIM",
        probe="p",
        scope="handshake",
        trace=[{"scan": 1, "inputs": {"Start": True}, "observed": {"ready": False}}],
    )
    assert compare_capture(result, other, job)["differences"][0]["scan"] == 1
    other["trace"][0]["observed"]["ready"] = True
    assert compare_capture(result, other, job)["status"] == "matched"
    with pytest.raises(ValueError):
        compare_capture(result, {**other, "project_id": "z"}, job)
    with pytest.raises(ValueError):
        compare_capture(result, {**other, "trace": []}, job)
    other["trace"][0]["inputs"]["Start"] = 1
    with pytest.raises(ValueError):
        compare_capture(result, other, job)


def test_trial_records_are_version_scoped_and_never_auto_accept():
    p = bp.create_project("交付", source="yaml", files=pair())
    trial = ev.Trial(
        spec_hash=p["spec_hash"],
        phase="pilot",
        observer="fixture",
        exercise="反例",
        duration_seconds=50,
        help_count=1,
        clarification_count=3,
        finding="记录",
        category="question",
        critical_omission=True,
    )
    pid = p["project_id"]
    result = ev.trial(pid, trial)
    assert result["status"] == "需重测"
    assert ev.evidence(pid, p["spec_hash"])["trials"] == [result]
    other = bp.copy_project(pid, p["spec_hash"])
    assert not ev.evidence(other["project_id"], p["spec_hash"])["trials"]


def test_long_interview_preserves_requirements_and_questions(monkeypatch):
    from gateway.app.services.plc import blueprint_intake as intake

    pid = bp.create_project("长访谈")["project_id"]
    monkeypatch.setattr(intake, "llm_settings", lambda: {"model": "mock"})
    monkeypatch.setattr(
        intake,
        "chat_completion_raw",
        lambda *a, **kw: (
            json.dumps(
                {
                    "spec_patch": {},
                    "blocking_gaps": [
                        {
                            "id": "action",
                            "domain": "stations",
                            "question": "检测后怎样处理？",
                            "reason": "确认步骤",
                            "options": [],
                        }
                    ],
                }
            ),
            {},
        ),
    )
    for i in range(18):
        session = bp.intake_turn(pid, f"明确需求 {i}。")["session"]
    assert len(session["messages"]) == 30
    assert "明确需求 0。" in session["combined_prompt"]
    assert len(session["source_turns"]) == 18
    assert session["source_turns"][-1]["questions"]["action"] == "检测后怎样处理？"


def test_references_do_not_mix_template_instances():
    refs = ev._step_objects(Workspace.from_files(_files()))
    for sid in ("ST01", "ST02"):
        touched = [
            row
            for (station, _), objects in refs.items()
            if station == sid
            for row in objects.values()
            if row["pins"]
        ]
        assert touched
        assert all(
            sig["key"].startswith(sid + "_")
            for row in touched
            for pin in row["pins"]
            for sig in pin["signals"]
        )
