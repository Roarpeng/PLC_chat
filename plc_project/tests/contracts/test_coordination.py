import pytest

from gateway.app.services.plc import blueprint_intake as intake
from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import blueprint_synthesizer as synth
from gateway.app.services.plc import coordination
from plc_engine.af.station import build
from plc_engine.af.station.coordination import Coordinator, describe
from plc_engine.af.station.replay import StationReplay
from plc_engine.af.station.spec import SpecError, Workspace
from tests.unit.test_workflow import fixture


def sample():
    spec, _ = fixture(2)
    group = spec["workflow"]["groups"][0]
    group["devices"][0]["driver"] = "process_device"
    for inst in group["instances"]:
        inst["io"] = {}
    spec["workflow"]["operations"] = [
        {
            "group": "Buffer",
            "devices": ["Latch"],
            "label": "外部工序",
            "action": "invoke",
            "command": "Start",
            "arguments": {"job": 7},
            "requires": {"Ready": True},
            "feedback": {"Done": True, "Error": False},
            "timeout_ms": 2500,
        }
    ]
    spec["coordination"] = {
        "priority": "listed",
        "recovery": "review_reset",
        "timeout_ms": 2000,
        "resources": [
            {
                "name": "共享测量头",
                "members": [
                    {
                        "station": i,
                        "request": ["核对外部工序前提"],
                        "hold": ["外部工序"],
                        "release": {"Latch.Done": True},
                    }
                    for i in ("Bay6", "Bay5")
                ],
            }
        ],
    }
    return spec


def make():
    spec = sample()
    prompt = "共享区按列出顺序占用，异常人工复核复位"
    facts = {"io_entries": []}
    preview = intake._build_preview_analysis(
        spec, prompt, facts, "测量", synth.default_registry_text()
    )
    out = synth.synthesize_blueprint(
        "测量", prompt, facts=facts, plan_override=preview["plan"], use_llm=False
    )
    return preview, out["files"]


@pytest.fixture(scope="module")
def files():
    return make()[1]


@pytest.fixture(scope="module")
def ws(files):
    import yaml

    cell = yaml.safe_load(files["cell.yaml"])
    for i, signal in enumerate(cell["signals"].values()):
        signal["address"] = f"%{signal['dir']}{i + 2}.0"
    return Workspace.from_files({**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True)})


def test_intake_to_manifest_and_release_block(files, ws):
    preview, generated = make()
    assert generated == files
    free = Workspace.from_files(files)
    assert preview["coordination"] == describe(free)
    assert preview["coordination"]["controls"][0]["members"][0]["request"] == 10
    assert bp._release_blockers(bp._preview(files))
    result = build.compile_workspace(ws)
    assert result["manifest"]["coordination"] == describe(ws)
    assert not result["manifest"]["af"]["violations"]
    scl = "\n".join(v for k, v in result["files"].items() if k.endswith(".scl"))
    for marker in (
        "DB_AF_Resources",
        "diReviewEpoch",
        "i_bPermit1",
        "stat_release1",
        "z1_diTask",
        "bReadyForReview",
    ):
        assert marker in scl
    with pytest.raises(SpecError, match="全单元"):
        StationReplay(ws, "Bay6")


def test_natural_language_incomplete():
    with pytest.raises(SpecError):
        coordination.attach({}, {}, "这两台共享区需要防干涉")
    with pytest.raises(SpecError):
        coordination.attach({}, sample(), "没有相关要求")


@pytest.mark.parametrize(
    "update",
    [
        {"hold": [14]},
        {"request": [10, 12]},
        {"release": {"Latch.Done": 0}},
        {"release": {"Latch.Unknown": False}},
        {"station": "Bay5"},
    ],
)
def test_invalid_declarations(files, update):
    policy = sample()["coordination"]
    policy["resources"][0]["members"][0].update(update)
    with pytest.raises(SpecError):
        coordination.bind(files, policy, "共享区")


def states(ws, x, y, done=False):
    return {
        sid: {
            "step": {"Bay6": x, "Bay5": y}.get(sid, 0),
            "observations": {"Latch.Done": done, "Alarm.Active": False},
            "ports": {},
        }
        for sid in ws.stations
    }


def test_arbitration_and_transfer(ws):
    co = Coordinator(ws)

    def step(x, y, done=False):
        return co.tick(states(ws, x, y, done), {"TaskNo": 81}, 100, {})

    denied, out = step(10, 10)
    assert denied == {("Bay5", 10)} and out["zones"][0]["owner"] == "Bay6"
    assert step(12, 10, True)[1]["zones"][0]["owner"] == "Bay6"
    assert step(14, 10, None)[1]["zones"][0]["owner"] == "Bay6"
    assert step(14, 10, True)[1]["zones"][0]["owner"] == "Bay5"


@pytest.mark.parametrize(
    "event,reason", [({"Cancel": True}, "cancel"), ({"TaskNo": 99}, "task_changed")]
)
def test_interruption_keeps_original_task(ws, event, reason):
    co = Coordinator(ws)
    co.tick(states(ws, 10, 0), {"TaskNo": 81}, 100, {})
    _, out = co.tick(states(ws, 12, 0), {"TaskNo": 81, **event}, 100, {})
    assert out["checkpoint"]["reason"] == reason and out["checkpoint"]["task"] == 81


def test_ungranted_entry_and_timeout(ws):
    co = Coordinator(ws)
    assert (
        co.tick(states(ws, 12, 0), {"TaskNo": 81}, 50, {})[1]["checkpoint"]["reason"] == "conflict"
    )
    co = Coordinator(ws)
    for i in range(21):
        out = co.tick(states(ws, 10, 10), {"TaskNo": 81}, 100, {})[1]
        assert out["locked"] == (i == 20)
    assert out["checkpoint"]["reason"] == "wait_timeout"


def test_release_fault_rearm_requires_fresh_reset_and_exact_checkpoint(ws):
    co = Coordinator(ws)

    def tick(x, done=False, review=None):
        previous = states(ws, x, 0, done)
        if x == 999:
            for sid in previous:
                previous[sid]["step"] = ws.stations[sid].fault_step
        return co.tick(previous, {"TaskNo": 81, "Reset": bool(review)}, 1000, review or {})[1]

    tick(10)
    tick(12)
    assert not tick(14)["locked"]
    assert not tick(14)["locked"]
    cp = tick(14)["checkpoint"]
    assert cp["reason"] == "release_timeout"
    valid = {**cp, "confirm": True}
    assert tick(999, False, valid)["refusal"]
    tick(999, True)
    assert tick(999, True, {**valid, "epoch": 2})["refusal"]
    assert tick(999, True, valid)["locked"]
    tick(999, True)
    assert tick(999, False, valid)["refusal"]
    tick(999, True)
    assert tick(999, True, valid)["reviewed"]


def test_interview_cannot_bypass_review_or_drop_policy(tmp_path, monkeypatch):
    import json

    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    monkeypatch.setattr(intake, "llm_settings", lambda: {"model": "mock"})
    monkeypatch.setattr(
        intake,
        "chat_completion_raw",
        lambda *a, **k: (json.dumps({"spec_patch": sample(), "ready_to_generate": True}), {}),
    )
    pid = bp.create_project("独立测量")["project_id"]
    answer = bp.intake_turn(pid, "按作业号选择仓位，共享区互斥占用，复核后复位")
    assert answer["status"] == "ready", answer["session"]["blocking_gaps"]
    plan = answer["preview_analysis"]["plan"]
    with pytest.raises(SpecError, match="资源预览"):
        bp.generate_blueprint(pid, "", use_llm=False)
    with pytest.raises(SpecError, match="预览"):
        bp.generate_blueprint(pid, "", plan_override={**plan, "coordination": None}, use_llm=False)
    result = bp.generate_blueprint(pid, "", plan_override=plan, use_llm=False)
    project = bp.read_project(pid)
    assert project["project"]["coordination"]["timeout_ms"] == 2000
    assert project["spec_hash"] == result["spec_hash"]
    assert len(bp.versions(pid)) == 1
