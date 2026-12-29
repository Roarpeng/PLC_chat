"""Offline-only checks for missing observations and release separation."""

import pytest
import yaml

from plc_engine.af.station.replay import StationReplay
from plc_engine.af.station.spec import Workspace
from tests.unit.test_af_station_types import _files


def example():
    files = _files()
    cell = yaml.safe_load(files["cell.yaml"])
    cell.update(
        stations={1: "检测位"},
        signals={
            "Rate": {"dir": "I", "type": "Real", "station": 1, "component": "量测", "label": "读数"}
        },
        components={"量测": {"station": "self", "number": 1}},
        links={},
        handshakes={},
        host={},
    )
    station = {
        "schema": "station/1",
        "station": "Meter",
        "name": "检测位",
        "number": 1,
        "devices": {
            "Probe": {"driver": "analog_in", "component": "量测", "io": {"i_rRaw": "Rate"}}
        },
        "vars": {"Sampling": "Bool", "SampleReady": "Bool", "Measured": "Real", "Latch": "Bool"},
        "steps": [
            {"step": 0, "name": "就绪", "when": [{"if": "Host.Start", "goto": 2}]},
            {
                "step": 2,
                "name": "采集",
                "do": [{"set": "Sampling", "value": True}, {"set": "Measured", "value": "IO.Rate"}],
                "when": [{"if": "Host.Start", "do": [{"set": "Measured", "value": "IO.Rate"}]}],
                "wait": "Host.Cancel",
                "then": [
                    {"set": "Sampling", "value": False},
                    {"set": "SampleReady", "value": True},
                ],
                "next": 0,
            },
        ],
    }
    return {
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True),
        "af-driver-registry.yaml": files["af-driver-registry.yaml"],
        "stations/Meter.yaml": yaml.safe_dump(station, allow_unicode=True),
    }


@pytest.mark.parametrize(
    "reading,expected", [(None, False), (0.0, True), (1.25, True), (False, False)]
)
def test_capture_data_cannot_turn_missing_into_zero(reading, expected):
    runner = StationReplay(Workspace.from_files(example()), "Meter")
    runner.scan(host={"Start": True})
    runner.scan(status={"IO.Rate": reading} if reading is not None else {})
    last = runner.scan(
        host={"Cancel": True}, status={"IO.Rate": reading} if reading is not None else {}
    )
    assert last.step == 0 and runner.vars["SampleReady"] is expected
    assert last.capture["complete"] and last.capture["valid"] is expected
    assert last.capture["unbound"] == ["Rate"]
    if not expected:
        assert runner.vars["Measured"] is None


def test_unknown_does_not_execute_conditional_paths():
    files = example()
    st = yaml.safe_load(files["stations/Meter.yaml"])
    st["steps"][0]["when"] = [{"if": "NOT Probe.Error", "goto": 2}]
    st["steps"][1]["do"].append({"if": "NOT Probe.Error", "do": [{"set": "Latch", "value": True}]})
    st["guards"] = [
        {
            "if": "NOT Probe.Hi",
            "alarm": {"component": "量测", "problem": "动作超时", "reaction": "abort"},
        }
    ]
    st["steps"].append({"step": 999, "name": "故障", "when": [{"if": "Host.Reset", "goto": 0}]})
    files["stations/Meter.yaml"] = yaml.safe_dump(st, allow_unicode=True)
    r = StationReplay(Workspace.from_files(files), "Meter")
    assert r.scan().step == 0
    assert r.scan(status={"Probe.Hi": True, "Probe.Error": False}).step == 2
    r.scan(status={"Probe.Hi": True})
    assert not r.vars["Latch"]
    assert r.scan(status={"Probe.Hi": False}).step == 999


def test_capture_loss_is_latched_and_zero_is_not_missing():
    r = StationReplay(Workspace.from_files(example()), "Meter")
    r.scan(host={"Start": True})
    r.scan(status={"IO.Rate": 0})
    r.scan(status={})
    end = r.scan(status={"IO.Rate": 0}, host={"Cancel": True})
    assert end.capture["first_issue"] == {"Rate": 3}
    assert not r.vars["SampleReady"] and end.capture["complete"]


def test_upgrade_requires_bound_inputs_and_driver_health():
    from gateway.app.services.plc.quality import upgrade_sampling
    from plc_engine.af.station.emit import compile_workspace

    files = upgrade_sampling(example())

    def source():
        code = compile_workspace(Workspace.from_files(files))
        return "\n".join(s for k, s in code.files.items() if k.endswith("Sequence.scl"))

    assert "待绑定采集通道" in source()
    assert "#stat_v_SampleReady := #stat_v_SampleValid" in source()
    cell = yaml.safe_load(files["cell.yaml"])
    cell["signals"]["Rate"].update(address="%ID16", tag_name="AnalogValue", type="Real")
    files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True)
    assert "待绑定采集通道" not in source()
    assert "Probe.status.Error" in source()
    r = StationReplay(Workspace.from_files(files), "Meter")
    r.scan(host={"Start": True})
    r.scan(status={"IO.Rate": 7.0, "Probe.Error": True})
    last = r.scan(host={"Cancel": True}, status={"IO.Rate": 0, "Probe.Error": False})
    assert last.capture["complete"] and not last.capture["valid"]


def test_unknown_negation_short_circuit_and_date_independent_windows():
    runner = StationReplay(Workspace.from_files(example()), "Meter")
    runner.scan()
    assert runner._value("NOT Probe.Error") is None
    assert runner._value("NOT Host.Start") is None
    assert runner._value("NOT (IO.Rate > 0)") is None
    assert runner._value("FALSE AND Probe.Error") is False
    assert runner._value("Probe.Error OR TRUE") is True


@pytest.fixture
def offline(tmp_path, monkeypatch):
    import hashlib

    from gateway.app.services.plc import blueprint_projects as bp
    from tests.contracts.test_platform_delivery import pair
    from tools import build_station_v19 as native

    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "isolated"))
    files = pair()
    cell = yaml.safe_load(files["cell.yaml"])
    cell["profile"].update(
        cpu_type_id="OrderNumber:6ES7 511-1AK01-0AB0/V2.5",
        monitor_endpoint="opc.tcp://10.1.2.3:4840",
        delivery_address="10.1.2.3",
    )
    files["cell.yaml"] = yaml.safe_dump(cell)
    proj = bp.create_project("虚拟交付", source="yaml", files=files)
    pid, h = proj["project_id"], proj["spec_hash"]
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
    scope = bp.release_scope(pid, h)

    def fake_build(workspace, output, name):
        file = output / name / (name + ".ap19")
        file.parent.mkdir(parents=True)
        file.write_bytes(b"fixture")
        archive = output / (name + ".zap19")
        archive.write_bytes(b"verified")
        receipt = {"state": "Success", "errorCount": 0, "warningCount": 0}
        return {
            "ok": True,
            "project": str(file),
            "archive": str(archive),
            "spec_hash": h,
            "source_sha256": scope["source"],
            "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "compile": receipt,
            "compile_after_reopen": receipt,
        }

    monkeypatch.setattr(native, "build", fake_build)
    job = bp.start_native(pid, h, confirmation=scope["fingerprint"])
    jid = job["job_id"]
    bp._native_futures[jid].result(timeout=30)
    return pid, jid, "device", {"target_address": "10.1.2.3"}


def test_review_is_scoped_and_single_use(offline):
    from gateway.app.services.plc import delivery_check as checks
    from plc_engine.af.station.spec import SpecError

    report = checks.prepare(*offline)
    assert not report["blockers"]
    with pytest.raises(SpecError):
        checks.consume(*offline[:3], {"target_address": "10.1.2.9"}, report["ticket"])
    with pytest.raises(SpecError):
        checks.consume(*offline, report["ticket"])
    report = checks.prepare(*offline)
    assert checks.consume(*offline, report["ticket"])["digest"] == report["digest"]
    with pytest.raises(SpecError):
        checks.consume(*offline, report["ticket"])


def test_expired_ticket_cannot_be_reused(offline,monkeypatch):
    from gateway.app.services.plc import delivery_check as checks
    from plc_engine.af.station.spec import SpecError
    now=[1.0]
    monkeypatch.setattr(checks.time,"monotonic",lambda:now[0])
    review=checks.prepare(*offline)
    now[0]+=301
    with pytest.raises(SpecError):
        checks.consume(*offline,review["ticket"])


def test_rejects_tamper_and_wrong_target(offline):
    from pathlib import Path

    from gateway.app.services.plc import delivery_check as checks
    from plc_engine.af.station.spec import SpecError

    wrong = checks.prepare(*offline[:3], {"target_address": "10.1.2.4"})
    assert wrong["blockers"] and "ticket" not in wrong
    approved = checks.prepare(*offline)
    Path(approved["project_path"]).write_bytes(b"changed")
    with pytest.raises(SpecError):
        checks.consume(*offline, approved["ticket"])
    assert "ticket" not in checks.prepare(*offline)


@pytest.mark.asyncio
async def test_confirmation_flag_alone_cannot_open_bridge(monkeypatch):
    from gateway.app.services.plc import runtime_debug as runtime
    from plc_engine.af.station.spec import SpecError

    monkeypatch.setattr(runtime, "_open_build_project", lambda *_: pytest.fail("不得打开工程"))
    with pytest.raises(SpecError):
        await runtime.download("fake", "fake", target="device", confirm=True)


def test_driver_declarations_generate_service_and_validate_parameters():
    from plc_engine.af.station.emit import compile_workspace
    from plc_engine.af.station.spec import SpecError
    from tests.unit.test_workflow import fixture, generate

    spec, _ = fixture(1)
    group = spec["workflow"]["groups"][0]
    group["devices"][0]["driver"] = "process_device"
    group["instances"][0]["io"] = {}
    op = {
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
    spec["workflow"]["operations"] = [op]
    ws = Workspace.from_files(generate(spec, {"io_entries": []})["files"])
    assert ws.stations["Bay5"].steps[1].wait == "Latch.Ready"
    step = ws.stations["Bay5"].steps[2]
    assert step.wait == "Latch.Done AND NOT Latch.Error" and step.do[0].args == (7,)
    assert step.timeout_ms == 2500 and compile_workspace(ws).files
    for invalid in [
        {"arguments": {"job": True}},
        {"feedback": {"Missing": True}},
        {"command": "Fake"},
        {"feedback": {"Error": False}},
        {"timeout_ms": None},
    ]:
        spec["workflow"]["operations"] = [{**op, **invalid}]
        with pytest.raises(SpecError):
            generate(spec, {"io_entries": []})


def test_private_counterexample_approval_pinning_and_drift(tmp_path, monkeypatch):
    from gateway.app.services.plc import blueprint_projects as bp
    from gateway.app.services.plc import method_cases as cases
    from plc_engine.af.methods import library
    from plc_engine.af.station.spec import SpecError

    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "sandbox"))
    p = bp.create_project("试用", "kuka")
    pid, h = p["project_id"], p["spec_hash"]
    t = bp.method_review(pid, h)["methods"][0]["targets"][0]
    body = cases.Draft(
        spec_hash=h,
        station=t["station"],
        step=t["step"],
        instance=t.get("instance"),
        title="交接反例",
        author="test",
        reason="保留双路核对",
        samples=[library.Case(label="检测", a=False, b=True, duration_ms=500)],
    )
    draft = cases.prepare(pid, body)
    assert bp.method_review(pid,h)["drafts"]==[draft]
    assert not any(x["scope"] == "project" for x in library.lock(bp._root(pid)))
    approval = cases.Approval(
        spec_hash=h, draft_id=draft["draft_id"], digest=draft["digest"], confirm=True
    )
    with pytest.raises(SpecError):
        cases.approve(pid, approval.model_copy(update={"digest": "wrong"}))
    result = cases.approve(pid, approval)
    assert bp.method_review(pid,h)["drafts"]==[]
    with pytest.raises(SpecError):
        cases.approve(pid, approval)
    assert not any(x["scope"] == "project" for x in bp.version(pid, h)["method_lock"])
    chat = bp.create_conversation(pid, "锁定")
    op = bp.propose(pid, chat["id"], h, {"kind": "pin_methods", "expected": result["available"]})
    new = bp.apply(pid, chat["id"], op["proposal_id"])["spec_hash"]
    view = bp.method_review(pid, new)
    private = next(m for m in view["methods"] if m["ref"]["scope"] == "project")
    assert private["saved_experiment"]["divergence_ms"] == 300 and len(private["targets"]) == 1
    assert not cases.blockers(Workspace.from_files(p["files"]), [private])
    private["definition"]["binding"]["stable_ms"] += 1
    assert cases.blockers(Workspace.from_files(p["files"]), [private])
    other = bp.create_project("别的项目", "kuka")
    assert not any(x["scope"] == "project" for x in library.lock(bp._root(other["project_id"])))
