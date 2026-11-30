"""Exercise actual chat, draft persistence, replay API and generated artifacts."""
import copy
import json

import pytest
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc.greenfield_session import registry
from plc_engine.af.greenfield_ir import GreenfieldIR
from plc_engine.af.tool_cell import Run, ToolCell, advance, interview, replay, scenario
from plc_engine.af.tool_cell_emit import emit
from tools.probe_kuka_job_cell import DESCRIPTION, DECISIONS
from tests.contracts.test_kuka_service_trace import Event, check_service_trace


PREFIX = "/api/v1/plc/canvas/greenfield"


@pytest.fixture
def cell():
    return interview(ToolCell(), DECISIONS)


@pytest.fixture
def client():
    registry.reset()
    with TestClient(app) as client:
        yield client
    registry.reset()


def create(client):
    sid = client.get(PREFIX + "/state").json()["data"]["session_id"]
    initial = client.post(PREFIX + "/chat", json={"session_id": sid, "message": DESCRIPTION})
    assert initial.status_code == 200
    before = initial.json()["data"]["state"]
    result = client.post(PREFIX + "/chat", json={"session_id": sid, "message": DECISIONS})
    assert result.status_code == 200
    return sid, before, result.json()["data"]["state"]


def test_interview_changes_ir_and_roundtrips_with_pending_field_bindings(client):
    sid, before, after = create(client)
    assert len(after["ir"]["ems"]) == 8
    assert after["ir"]["cms"] == []
    assert before["report"]["ir_sha256"] != after["report"]["ir_sha256"]
    assert after["ir"]["tool_cell"]["decisions"]["resume_owner"] == "host"
    assert len(before["report"]["open_questions"]) == 8
    assert len(after["report"]["open_questions"]) == 4
    draft = client.post(PREFIX + "/draft/export", json={"session_id": sid}).json()["data"]["payload"]
    restored = GreenfieldIR.from_dict(draft["ir"])
    assert restored.to_dict() == after["ir"]
    other = client.post(PREFIX + "/draft/import", json={"payload": draft})
    assert other.status_code == 200
    assert other.json()["data"]["ir"]["tool_cell"] == after["ir"]["tool_cell"]
    assert all(v == 0 for v in after["counters"].values())


def test_decisions_are_atomic_and_old_hash_is_rejected(client):
    sid, _, state = create(client)
    cell = ToolCell.from_dict(state["ir"]["tool_cell"])
    request = {"session_id": sid, "expected_hash": cell.digest(),
               "changes": {"service_order": ["attachment", "battery"]}, "reason": "试验优先级变更"}
    result = client.post(PREFIX + "/tool-cell/decisions", json=request)
    assert result.status_code == 200
    changed = result.json()["data"]["ir"]["tool_cell"]
    assert changed["decisions"]["resume_owner"] == "host"
    assert changed["version"] == cell.version + 1
    assert client.post(PREFIX + "/tool-cell/decisions", json=request).status_code >= 400
    request["expected_hash"] = ToolCell.from_dict(changed).digest()
    request["changes"] = {"dispatch": "invalid", "battery_on_tool": False}
    assert client.post(PREFIX + "/tool-cell/decisions", json=request).status_code >= 400
    assert client.get(PREFIX + "/state", params={"session_id": sid}).json()["data"]["ir"]["tool_cell"] == changed


def test_replay_from_product_satisfies_independent_oracle(client):
    sid, _, state = create(client)
    cell = ToolCell.from_dict(state["ir"]["tool_cell"])
    body = {"session_id": sid, "expected_hash": cell.digest(), "events": scenario(), "valid_points": ["P30"]}
    result = client.post(PREFIX + "/tool-cell/replay", json=body)
    assert result.status_code == 200
    trace = result.json()["data"]["run"]["trace"]
    start = next(i for i, e in enumerate(trace) if e["phase"] == "working")
    end = next(i for i, e in enumerate(trace) if e["kind"] == "resumed")
    events = [Event("working", task="J07")]
    events += [Event(e["kind"], e["value"], task=e["task"], tool=e["tool"])
               for e in trace[start+1:end] if e["kind"] != "returned"]
    events.append(Event("resume", "P30", task="J07"))
    check_service_trace(events, {"P30"})
    assert result.json()["data"]["run"]["phase"] == "idle"
    review = client.get(PREFIX + "/tool-cell/review", params={"session_id": sid}).json()["data"]
    assert review["manifest"]["spec_hash"] == cell.digest()
    assert review["manifest"]["native_compile"] == "unverified"
    assert "FB_ToolCell_Dispatch" in review["artifacts"]["generated/scl/FB_ToolCell_Dispatch.scl"]
    assert client.get(PREFIX + "/state", params={"session_id": sid}).json()["data"]["counters"]["writebacks"] == 0


@pytest.mark.parametrize("index,changes", [
    (5, {"kind": "service_start", "value": "battery"}),
    (6, {"value": "attachment"}),
    (7, {"value": "attachment"}),
    (10, {"task": "old-task"}),
    (10, {"value": "missing"}),
    (11, {"value": "P20"}),
    (12, {"kind": "done"}),
])
def test_invalid_event_never_mutates_run(cell, index, changes):
    run = replay(cell, scenario()[:index], ["P30"])
    before = copy.deepcopy(run)
    event = {**scenario()[index], **changes}
    with pytest.raises(ValueError):
        advance(cell, run, event, ["P30"])
    assert run == before


def test_multiple_jobs_are_driven_by_host_not_alphabet(cell):
    events = []
    for i, tool in enumerate(["B", "A", "C"]):
        job = {"task": f"J{i}", "tool": tool, "program": "W1"}
        events += [dict(job, kind=k) for k in ("job", "tool_verified", "work_ready", "done", "host_ack")]
    run = replay(cell, events, [])
    assert run.phase == "idle"
    assert [e["tool"] for e in run.trace if e["kind"] == "job"] == ["B", "A", "C"]
    with pytest.raises(ValueError, match="已完成"):
        advance(cell, run, events[0], [])


def test_repeated_request_cannot_restart_service(cell):
    events = scenario()
    events.insert(10, copy.deepcopy(events[4]))
    run = replay(cell, events, ["P30"])
    assert sum(e["kind"] == "service_start" for e in run.trace) == 2


@pytest.mark.parametrize("kind", ["fault", "cancel", "disconnect"])
def test_fault_requires_external_reconciliation(cell, kind):
    run = replay(cell, scenario()[:6], ["P30"])
    run = advance(cell, run, dict(scenario()[6], kind=kind), ["P30"])
    with pytest.raises(ValueError):
        advance(cell, run, scenario()[6], ["P30"])
    assert run.phase == "fault"


def test_source_generation_is_idempotent_and_priority_changes_are_visible(cell):
    from plc_engine.scl_precheck import precheck_block
    from tools.export_tool_cell_v19 import acceptance_source
    restored = ToolCell.from_dict(json.loads(json.dumps(cell.__dict__)))
    assert emit(cell) == emit(restored)
    source = emit(cell)["artifacts"]["generated/scl/FB_ToolCell_Dispatch.scl"]
    assert precheck_block("FB_ToolCell_Dispatch", source, set()) == []
    native = acceptance_source(cell)
    assert native == acceptance_source(restored)
    assert precheck_block("KUKA_AI_Acceptance", native, set()) == []
    other = interview(cell, "改为先换附件再换电")
    assert other.decisions["resume_owner"] == "host"
    assert emit(cell)["artifacts"] != emit(other)["artifacts"]
    assert cell.decisions["service_order"] == ["battery", "attachment"]


def test_acceptance_ob_uses_only_the_new_project_default_culture():
    import xml.etree.ElementTree as ET
    from tools.export_tool_cell_v19 import acceptance_ob
    root = ET.fromstring(acceptance_ob())
    assert {item.text for item in root.findall(".//Culture")} == {"en-US"}
    assert 'Name="FB_AF_Main_DB"' in acceptance_ob()


def test_priority_revision_changes_the_product_scenario(client):
    sid, _, state = create(client)
    cell = ToolCell.from_dict(state["ir"]["tool_cell"])
    result = client.post(PREFIX + "/tool-cell/decisions", json={
        "session_id": sid, "expected_hash": cell.digest(),
        "changes": {"service_order": ["attachment", "battery"]}, "reason": "试验先换附件再换电",
    })
    assert result.status_code == 200
    review = client.get(PREFIX + "/tool-cell/review", params={"session_id": sid}).json()["data"]
    starts = [e["value"] for e in review["scenario"] if e["kind"] == "service_start"]
    assert starts == ["attachment", "battery"]
    assert "generated/scl/FB_ToolCell_Dispatch.scl" in review["diffs"]
    body = {"session_id": sid, "expected_hash": review["manifest"]["spec_hash"],
            "events": review["scenario"], "valid_points": ["P30"]}
    assert client.post(PREFIX + "/tool-cell/replay", json=body).status_code == 200


def test_unbound_profile_cannot_be_frozen_or_delivered(client):
    sid, _, _ = create(client)
    session = registry.get(sid)
    session.engineering_summary_shown = True
    result = client.post(PREFIX + "/confirm", json={"session_id": sid, "explicit": True})
    assert result.status_code >= 400
    assert client.post(PREFIX + "/generate", json={"session_id": sid}).status_code >= 400


def test_rejects_new_requests_from_a_stale_resume_phase(cell):
    run = replay(cell, scenario()[:12], ["P30"])
    request = dict(scenario()[3], request_id="new", value="attachment")
    changed = advance(cell, run, request, ["P30"])
    assert changed.phase == "pausing"
    assert changed.point == ""
    assert changed.pending == ["attachment"]
    with pytest.raises(ValueError):
        advance(cell, changed, scenario()[12], ["P30"])


@pytest.mark.parametrize("quote,expected_status", [("耗材优先处理", 200), ("用户未说过的话", 400)])
def test_model_patch_requires_literal_evidence_and_changes_actual_ir(client, monkeypatch, quote, expected_status):
    from gateway.app.services.plc import greenfield_chat as chat
    sid, _, state = create(client)
    monkeypatch.setenv("RESEARCHOS_DISABLE_LLM", "0")
    monkeypatch.setattr(chat, "llm_settings", lambda: {"model": "test"})
    monkeypatch.setattr(chat, "chat_completion_raw", lambda *args, **kwargs: (
        json.dumps({"changes": {"service_order": {
            "value": ["attachment", "battery"], "quote": quote,
        }}}), {},
    ))
    result = client.post(PREFIX + "/chat", json={"session_id": sid, "message": "改为耗材优先处理"})
    assert result.status_code == expected_status
    current = client.get(PREFIX + "/state", params={"session_id": sid}).json()["data"]["ir"]
    if expected_status == 200:
        assert current["tool_cell"]["decisions"]["service_order"] == ["attachment", "battery"]
        assert current["tool_cell"]["decisions"]["resume_owner"] == "host"
    else:
        assert current == state["ir"]
