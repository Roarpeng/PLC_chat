"""Non-bench examples exercise continuous claims, manual intent and power loss."""

from copy import deepcopy

import pytest
import yaml

from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import mode_analysis
from plc_engine.af.station import build
from plc_engine.af.station.coordination import Coordinator, describe
from plc_engine.af.station.replay import replay_cell
from plc_engine.af.station.spec import SpecError, Workspace
from tests.contracts.test_coordination import make, states


@pytest.fixture(scope="module")
def files():
    source = make()[1]
    cell = yaml.safe_load(source["cell.yaml"])
    for i, signal in enumerate(cell["signals"].values()):
        signal["address"] = f"%{signal['dir']}{i + 2}.0"
    rules = cell["coordination"]
    rules["restart"] = "review_idle"
    outer = rules["resources"][0]
    inner = deepcopy(outer)
    inner["name"] = "独立测量通道"
    rules["resources"].append(inner)
    for m in outer["members"]:
        m["hold"] = [12, 13, 14]
    for m in inner["members"]:
        m.update(request=[13], hold=[14], release={"Latch.Ready": True})
    key = next(k for k in source if k.startswith("stations/") and "instances:" in source[k])
    st = yaml.safe_load(source[key])
    st["steps"][2]["next"] = 13
    st["steps"].insert(3, {"name": "等待通道", "step": 13, "wait": "Latch.Ready", "next": 14})
    return {
        **source,
        key: yaml.safe_dump(st, allow_unicode=True),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True),
    }


@pytest.fixture(scope="module")
def ws(files):
    return Workspace.from_files(files)


@pytest.mark.parametrize("case", ["cross", "inverted", "skip", "bypass", "shared_entry", "action"])
def test_bad_paths(files, case):
    data = yaml.safe_load(files["cell.yaml"])
    outer, inner = data["coordination"]["resources"]
    if case == "cross":
        outer["members"][0]["hold"] = [12, 13]
    if case == "inverted":
        data["coordination"]["resources"].reverse()
    if case == "skip":
        outer["members"][0]["hold"] = [12, 14]
    if case == "shared_entry":
        inner["members"][0].update(request=[10], hold=[12])
    if case == "action":
        inner["members"][0].update(request=[12], hold=[13])
    candidate = {**files, "cell.yaml": yaml.safe_dump(data, allow_unicode=True)}
    if case == "bypass":
        k = next(k for k in files if k.startswith("stations/") and "instances:" in files[k])
        st = yaml.safe_load(files[k])
        st["steps"][0]["when"][0]["goto"] = 13
        candidate[k] = yaml.safe_dump(st, allow_unicode=True)
    with pytest.raises(SpecError):
        Workspace.from_files(candidate)


def test_real_order_and_scoped_release(ws):
    coordinator = Coordinator(ws)

    def advance(step, ready=False):
        frame = states(ws, step, 10, True)
        frame["Bay6"]["observations"]["Latch.Ready"] = ready
        denied, c = coordinator.tick(frame, {"TaskNo": 17}, 100, {})
        assert not c["locked"]
        return [z["owner"] for z in c["zones"]], denied

    assert advance(10)[0] == ["Bay6", None]
    assert advance(12)[0] == ["Bay6", None]
    both, denied = advance(13)
    assert both == ["Bay6", "Bay6"] and ("Bay6", 13) not in denied
    assert advance(14, True)[0] == both
    assert advance(0)[0] == both
    assert advance(0, True)[0] == ["Bay6", None]
    assert advance(0, True)[0] == ["Bay5", None]
    summary = describe(ws)
    assert summary["controls"][0]["members"][0]["children"] == ["独立测量通道"]
    out = build.compile_workspace(ws)
    scl = "\n".join(v for k, v in out["files"].items() if k.endswith(".scl"))
    for marker in (
        "z2_iOwner <> 1",
        "i_bPermit2",
        "z2_m2_bCheckExit := TRUE",
        "iReason := 9",
        "iTripStep := -1",
    ):
        assert marker in scl


def pulse(ws, *, boot=False, reset=False, missing=False, task=0):
    status = {
        sid: {"Alarm.Active": False, "Latch.Done": True, "Latch.Ready": True} for sid in ws.stations
    }
    if missing:
        del status["Bay5"]["Latch.Ready"]
    return {
        "host": {"Reset": reset, "TaskNo": task, "Start": False, "Cancel": False},
        "power_cycle": boot,
        "status": status,
        "resource_review": {"station": "*", "step": -1, "task": 0, "epoch": 1, "confirm": reset},
    }


def test_boot_wipes_grants_requires_all_contacts_and_new_edges(ws):
    scans = [
        pulse(ws, task=123),
        pulse(ws, boot=True, reset=True),
        pulse(ws, reset=True),
        pulse(ws, missing=True),
        pulse(ws, reset=True),
        pulse(ws),
        pulse(ws, reset=True, task=123),
        pulse(ws),
        pulse(ws, reset=True),
        pulse(ws),
    ]
    trace = replay_cell(ws, scans)["trace"]
    state = [f["coordination"] for f in trace]
    assert state[1]["blackout"]["task"] == 123
    assert all(c["locked"] for c in state[1:8])
    assert state[4]["pending_exit"] == [{"zone": 2, "station": "Bay5"}]
    assert state[4]["refusal"] and state[6]["refusal"]
    assert state[8]["reviewed"]
    assert all(s["step"] == 0 for frame in trace[8:] for s in frame["stations"].values())
    assert not state[9]["reviewed"]


def test_bad_restart_event(ws):
    with pytest.raises(SpecError):
        replay_cell(ws, [{"power_cycle": "false"}])
    with pytest.raises(SpecError):
        replay_cell(Workspace.from_files(make()[1]), [{"power_cycle": True}])


def test_manual_does_not_mutate_or_miss_unknown(ws):
    frame = replay_cell(ws, [pulse(ws)])["trace"][0]
    first = "Bay6/Latch.Start"
    other = "Bay5/Latch.Start"
    clean = deepcopy(frame)
    assert not mode_analysis.analyze(ws, frame, [first])["rows"]
    hits = mode_analysis.analyze(ws, frame, [first, other])["rows"]
    assert {r["zone"] for r in hits} == {z.name for z in ws.coordination.resources}
    assert frame == clean
    frame["stations"]["Bay5"]["observations"].pop("Latch.Ready")
    frame["coordination"]["zones"][0]["owner"] = "Bay5"
    assert {r["type"] for r in mode_analysis.analyze(ws, frame, [first])["rows"]} == {
        "unknown",
        "conflict",
    }
    for bad in ([first, first], ["not-a-command"], []):
        with pytest.raises(SpecError):
            mode_analysis.analyze(ws, frame, bad)


def test_drill_is_saved_separately_and_bound_to_source(ws, files, tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    project = bp.create_project("独立测量", source="yaml", files=files)
    pid = project["project_id"]
    original = bp.replay(pid, [pulse(ws), pulse(ws, reset=True), pulse(ws)])
    req = mode_analysis.Inspect(
        spec_hash=project["spec_hash"], scan=1, replay_id=original["replay_id"], restart=True
    )
    trial = mode_analysis.inspect(pid, req)
    saved = bp.analysis_trace(pid, req.spec_hash, trial["replay_id"])
    assert saved["drill"]["origin"] == req.replay_id
    assert all(f["coordination"]["locked"] for f in saved["trace"])
    assert bp.analysis_trace(pid, req.spec_hash, req.replay_id)["trace"] == original["trace"]
    for update in (
        {"replay_id": trial["replay_id"]},
        {"scan": 3},
        {"actions": ["Bay5/Latch.Start"]},
    ):
        with pytest.raises(SpecError):
            mode_analysis.inspect(pid, req.model_copy(update=update))
