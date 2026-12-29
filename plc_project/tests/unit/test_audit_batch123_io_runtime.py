"""Audit batch 1/2/3 verification tests for IO, hardware fit, replay, PackML, OPC UA & drift gates."""
from __future__ import annotations

import asyncio
import shutil
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import (
    blueprint_bindings,
    blueprint_io_binder,
    blueprint_projects as bp,
    delivery_check,
    live_drift,
    openness_session,
    runtime_debug,
    runtime_evidence,
    runtime_expressions as rex,
)
from gateway.app.services.plc.opcua_monitor import (
    CodesysSymbolAddressMapper,
    OpcUaSession,
    Value,
)
from plc_engine.af.station.packml import (
    MODE_MAINTENANCE,
    MODE_MANUAL,
    MODE_PRODUCTION,
    STATE_ABORTED,
    STATE_EXECUTE,
    STATE_STOPPED,
    UnitController,
)
from plc_engine.af.station.replay import MAX_REPLAY_SCANS, StationReplay, replay_cell, replay_scenario
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.hardware import check_hardware_fit
from plc_engine.hardware.bindings import HardwareBindingSpec
from plc_engine.ir import extract_af_ir
from plc_engine.targets import traces

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


# ---------------------------------------------------------------- 1. Live Drift & Delivery Ticket


def test_live_drift_fail_closed_and_no_keep_alive_spawn() -> None:
    unreach = live_drift.evaluate_live_drift(
        expected_identity="abc",
        live_identity=None,
        reachable=False,
        error="refused",
    )
    assert unreach["status"] == "unreachable"
    assert unreach["drifted"] is True
    assert unreach["requires_force_confirm"] is True

    created_sessions: list[OpcUaSession] = []

    class _SpySession(OpcUaSession):
        async def connect(self) -> dict[str, object]:
            created_sessions.append(self)
            assert self.keep_alive is False
            assert self.username == "op" and self.password == "pw"
            self.connected = True
            return {"connected": True}

        async def read(self, paths: list[str]) -> dict[str, Value]:
            return {
                '"DIAG_DB".sBuildIdentity': Value(value="abc", good=True),
                '"DIAG_DB".diHeartbeat': Value(value=7, good=True),
            }

        async def close(self) -> None:
            self._closed = True

    res = asyncio.run(
        live_drift.probe_live_plc_drift(
            "opc.tcp://10.0.0.10:4840",
            "abc",
            username="op",
            password="pw",
            session_factory=_SpySession,
        )
    )
    assert res["status"] == "clean"
    assert created_sessions and created_sessions[0]._keep_alive_task is None


def test_runtime_debug_endpoint_validation_and_block_hash_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    proj = bp.create_project("端点校验", "kuka")
    pid = proj["project_id"]
    client = TestClient(app)

    bad_drift = client.post(
        f"/api/v1/plc/af-runtime/projects/{pid}/drift-check",
        json={"endpoint": "http://127.0.0.1:4840"},
    )
    assert bad_drift.status_code == 422

    bad_conn = client.post(
        f"/api/v1/plc/af-runtime/projects/{pid}/connect",
        json={"endpoint": "file:///etc/passwd"},
    )
    assert bad_conn.status_code == 422

    # map_for_files populates manifest.files for block-hash diffing
    table = runtime_debug.monitor_map(pid)
    assert table.get("manifest", {}).get("files")

    async def _fake_probe(*args, expected_block_hashes=None, live_block_hashes=None, **kwargs):
        return live_drift.evaluate_live_drift(
            expected_identity="same",
            live_identity="same",
            expected_block_hashes=expected_block_hashes,
            live_block_hashes=live_block_hashes,
        )

    monkeypatch.setattr(live_drift, "probe_live_plc_drift", _fake_probe)
    first_scl = next(iter(table["manifest"]["files"]))
    drift_res = asyncio.run(
        runtime_debug.check_pre_download_drift(
            pid,
            endpoint="opc.tcp://192.168.1.10:4840",
            live_block_hashes={first_scl: "tampered_hash"},
        )
    )
    assert drift_res["status"] == "drifted"
    assert first_scl in drift_res["changed_blocks"]


def test_delivery_check_ticket_binds_drift_and_caps_1024(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        delivery_check,
        "inspect",
        lambda pid, jid, target, opts: {
            "project_id": pid,
            "job_id": jid,
            "target": target,
            "options": dict(opts),
            "blockers": (
                ["drift"]
                if isinstance(opts.get("live_drift"), dict)
                and opts["live_drift"].get("drifted")
                and not opts.get("acknowledge_drift")
                else []
            ),
            "digest": bp._map_digest({"pid": pid, "jid": jid, "target": target, "opts": opts}),
        },
    )

    delivery_check._tickets.clear()
    opts = {
        "target_address": "192.168.1.50",
        "acknowledge_drift": True,
        "drift_endpoint": "opc.tcp://192.168.1.50:4840",
        "live_drift": {"status": "drifted", "drifted": True, "live_identity": "xyz"},
    }
    prep = delivery_check.prepare("p1", "j1", "device", opts)
    ticket = prep["ticket"]

    # Mutating acknowledge_drift / drift_endpoint / live_drift must fail consume()
    with pytest.raises(SpecError):
        delivery_check.consume(
            "p1", "j1", "device", {**opts, "acknowledge_drift": False}, ticket
        )

    prep2 = delivery_check.prepare("p1", "j1", "device", opts)
    with pytest.raises(SpecError):
        delivery_check.consume(
            "p1", "j1", "device", {**opts, "drift_endpoint": "opc.tcp://192.168.1.99:4840"}, prep2["ticket"]
        )

    prep3 = delivery_check.prepare("p1", "j1", "device", opts)
    consumed = delivery_check.consume("p1", "j1", "device", opts, prep3["ticket"])
    assert consumed["options"]["acknowledge_drift"] is True

    # Ticket cap <= 1024
    delivery_check._tickets.clear()
    for i in range(1050):
        delivery_check.prepare("p1", "j1", "plcsim", {"instance_name": f"sim_{i}"})
    assert len(delivery_check._tickets) <= 1024


def test_download_device_fallback_endpoint_and_openness_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    probed: list[str] = []

    async def _fake_check(pid, jid="", *, endpoint="", **kwargs):
        probed.append(endpoint)
        return {"status": "drifted", "drifted": True, "summary": "drifted"}

    monkeypatch.setattr(runtime_debug, "check_pre_download_drift", _fake_check)
    res = asyncio.run(
        runtime_debug.download(
            "missing-proj",
            "j1",
            target="device",
            confirm=True,
            target_address="192.168.10.20",
        )
    )
    assert res["ok"] is False and res["code"] == "live_drift_detected"
    assert probed == ["opc.tcp://192.168.10.20:4840"]

    # Verify openness_operation_lock is acquired around online_config / online_scan
    lock_events: list[str] = []

    class _SpyLock:
        def __enter__(self):
            lock_events.append("enter")
            return self

        def __exit__(self, *args):
            lock_events.append("exit")

    monkeypatch.setattr(openness_session, "openness_operation_lock", lambda: _SpyLock())
    monkeypatch.setattr(openness_session, "ensure_project_open", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(openness_session, "close_project", lambda: {"ok": True})
    monkeypatch.setattr(openness_session, "online_config", lambda *a, **kw: {"ok": True})
    assert runtime_debug.online_config("x.ap19")["ok"] is True
    assert lock_events == ["enter", "enter", "exit", "exit"]


# ---------------------------------------------------------------- 2. Hardware Fit Gate, IO Overlap & 1xN Bindings


def test_fit_check_h002_counts_memory_cycle_and_overlaps(tmp_path: Path) -> None:
    ir = extract_af_ir(Workspace(WORKSPACE))

    # Case-insensitive f_do / profisafe requires F-CPU
    for ch_type in ("f_di", "f_do", "ProfiSafe"):
        res = check_hardware_fit(
            ir,
            {
                "controller_model_id": "siemens_s7_1511",
                "safety_channels": [{"logical_signal": "EStop", "channel_type": ch_type, "physical_address": "%I0.0"}],
            },
        )
        assert any(f["code"] == "H002_SAFETY_F_CPU_REQUIRED" for f in res["findings"])

    # Any unbound safety channel fails even if another is bound
    partial = check_hardware_fit(
        ir,
        {
            "controller_model_id": "siemens_s7_1515f",
            "safety_channels": [
                {"logical_signal": "EStop1", "channel_type": "F_DI", "physical_address": "%I100.0"},
                {"logical_signal": "EStop2", "channel_type": "F_DI", "physical_address": ""},
            ],
        },
    )
    assert partial["passed"] is False
    assert any(f["code"] == "H002_SAFETY_CHANNEL_UNBOUND" for f in partial["findings"])

    # Safety channel wrong direction (%Q for F_DI) & overlap with ir.signals
    wrong_dir = check_hardware_fit(
        ir,
        {
            "controller_model_id": "siemens_s7_1515f",
            "safety_channels": [
                {"logical_signal": "EStop", "channel_type": "F_DI", "physical_address": "%Q0.0"}
            ],
        },
    )
    assert any(f["code"] == "H002_SAFETY_DIRECTION_MISMATCH" for f in wrong_dir["findings"])

    # Byte/bit overlap between safety channel (%IB0) and bound signal (%I0.1), plus direction mismatch & servo_axis count
    fake_ir = SimpleNamespace(
        stations=[
            SimpleNamespace(
                devices=[SimpleNamespace(driver="servo_axis", count=10)],
                steps=[SimpleNamespace(step=i) for i in range(10)],
            )
        ],
        signals=[
            SimpleNamespace(name="S_DI", direction="I", sig_type="Bool", address="%I0.1"),
            SimpleNamespace(name="S_AI", direction="I", sig_type="Real", address="%ID4"),
            SimpleNamespace(name="S_BAD_DIR", direction="Q", sig_type="Bool", address="%I1.0"),
        ],
        pid_loops=[SimpleNamespace(loop_id="PID1", sample_ms=1)],
        motion_axes=[],
        tasks=[SimpleNamespace(name="Fast", task_type="cyclic", interval="T#500us")],
    )
    fit = check_hardware_fit(
        fake_ir,
        {
            "controller_model_id": "siemens_s7_1511",
            "safety_channels": [
                {"logical_signal": "EStop", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%IB0"}
            ],
        },
    )
    codes = {f["code"] for f in fit["findings"]}
    assert "H004_IO_ADDRESS_CONFLICT" in codes
    assert "H005_IO_DIRECTION_MISMATCH" in codes
    assert "H006_AXES_CAPACITY_EXCEEDED" in codes
    assert "H006_CYCLE_TIME_TOO_FAST" in codes
    assert fit["usage"]["di"] == 1 and fit["usage"]["ai"] == 1
    assert fit["usage"]["axes"] == 10


def test_bindings_validation_target_match_and_case_collision() -> None:
    proj = bp.create_project("绑定门禁", "kuka")
    pid = proj["project_id"]

    # Target/controller mismatch rejected
    with pytest.raises(ValueError):
        HardwareBindingSpec(
            binding_id="bad_mismatch",
            target="siemens",
            controller_model_id="codesys_v35_generic",
        )

    with pytest.raises(SpecError):
        blueprint_bindings.save_binding(
            pid,
            "bad_mismatch",
            {"target": "siemens", "controller_model_id": "codesys_v35_generic"},
        )

    # Save valid binding with io_bindings and verify ws.with_binding reaches check_hardware_fit
    res = blueprint_bindings.save_binding(
        pid,
        "LineA",
        {
            "target": "siemens",
            "controller_model_id": "siemens_s7_1511",
            "io_bindings": {"EE_Trigger": {"address": "%Q0.0"}},
            "safety_channels": [
                {"logical_signal": "EStop", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%I99.0"}
            ],
        },
    )
    assert res["fit"]["usage"]["unbound"] < len(bp.read_project(pid)["project"]["signals"])

    # Case-insensitive Windows binding_id collision rejected before write
    with pytest.raises(SpecError, match="大小写"):
        blueprint_bindings.save_binding(
            pid,
            "linea",
            {"target": "siemens", "controller_model_id": "siemens_s7_1511"},
        )

    # Corrupt YAML in bindings/ wrapped as SpecError in list_bindings
    bdir = bp._root(pid) / "bindings"
    (bdir / "broken.yaml").write_text("target: [not_valid", encoding="utf-8")
    with pytest.raises(SpecError) as exc_info:
        blueprint_bindings.list_bindings(pid)
    assert exc_info.value.diagnostics[0]["code"] == "invalid_binding"


def test_io_binder_overlaps_collisions_alias_and_tag_preservation() -> None:
    files = {
        rel: (WORKSPACE / rel).read_text(encoding="utf-8")
        for rel in ("cell.yaml", "af-driver-registry.yaml", "stations/ST60.yaml")
    }
    facts = {
        "io_entries": [
            {"id": "1", "name": "TagA", "logical_address": "%ID0", "dir": "I", "data_type": "Real", "source_file": "a.xlsx"},
            {"id": "2", "name": "TagB", "logical_address": "%I0.1", "dir": "I", "data_type": "Bool", "source_file": "a.xlsx"},
            {"id": "3", "name": "TagQ0", "logical_address": "%Q0.0", "dir": "Q", "data_type": "Bool", "source_file": "a.xlsx"},
            {"id": "4", "name": "TagQ1", "logical_address": "%Q0.1", "dir": "Q", "data_type": "Bool", "source_file": "a.xlsx"},
            {"id": "5", "name": "TagDup1", "logical_address": "%I5.0", "dir": "I", "data_type": "Bool", "source_file": "a.xlsx"},
            {"id": "6", "name": "TagDup2", "logical_address": "%I5.0", "dir": "I", "data_type": "Bool", "source_file": "b.xlsx"},
        ],
        "collisions": [{"address": "%I5.0", "entries": []}],
    }

    # Ambiguous facts["collisions"] rejected
    with pytest.raises(SpecError) as amb_exc:
        blueprint_io_binder.apply_io_bindings(files, [{"signal": "EE_ToolPin1", "address": "%I5.0"}], facts)
    assert amb_exc.value.diagnostics[0]["code"] == "ambiguous_io_address"

    # Byte/bit overlap (%ID0 vs %I0.1) rejected
    with pytest.raises(SpecError) as ov_exc:
        blueprint_io_binder.apply_io_bindings(
            files,
            [
                {"signal": "Batt_Voltage", "address": "%ID0"},
                {"signal": "EE_ToolPin1", "address": "%I0.1"},
            ],
            facts,
        )
    assert ov_exc.value.diagnostics[0]["code"] == "io_address_overlap"

    # Alias collision rejected
    with pytest.raises(SpecError) as alias_exc:
        blueprint_io_binder.apply_io_bindings(
            files,
            [
                {"signal": "EE_Trigger", "address": "%Q0.0", "tag_name": "SharedAlias"},
                {"signal": "Dock1_ProtExt", "address": "%Q0.1", "tag_name": "sharedalias"},
            ],
            facts,
        )
    assert alias_exc.value.diagnostics[0]["code"] == "duplicate_tag_name"

    # Preserve tag_name when unbinding without explicit clear, and drop when tag_name=""
    bound = blueprint_io_binder.apply_io_bindings(
        files,
        [{"signal": "EE_Trigger", "address": "%Q0.0", "tag_name": "KeptTag"}],
        facts,
    )
    unbound_keep = blueprint_io_binder.apply_io_bindings(
        bound,
        [{"signal": "EE_Trigger", "address": ""}],
        facts,
    )
    assert yaml.safe_load(unbound_keep["cell.yaml"])["signals"]["EE_Trigger"]["tag_name"] == "KeptTag"
    unbound_clear = blueprint_io_binder.apply_io_bindings(
        unbound_keep,
        [{"signal": "EE_Trigger", "address": "", "tag_name": ""}],
        facts,
    )
    assert "tag_name" not in yaml.safe_load(unbound_clear["cell.yaml"])["signals"]["EE_Trigger"]


# ---------------------------------------------------------------- 3. Replay, PackML & Traces


def test_replay_packml_multistep_stop_clear_tool_on_ton_div_and_scope(tmp_path: Path) -> None:
    reg = (WORKSPACE / "af-driver-registry.yaml").read_text(encoding="utf-8")
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "ReplayFixCell",
        "profile": {"tia_version": "V19"},
        "stations": {1: "工站"},
        "components": {"扳机": {"station": 1, "number": 1}, "任务": {"station": 1, "number": 2}},
        "problems": {"超时": 1},
        "signals": {"Trig": {"dir": "Q", "station": 1, "component": "扳机"}},
        "host": {"status": {}},
    }
    st = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "stop_step": 900,
        "tool": {"signal": "Trig"},
        "vars": {"NegDiv": "Int"},
        "steps": [
            {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
            {
                "step": 10,
                "name": "作业",
                "tool_on": True,
                "do": [{"set": "NegDiv", "value": "-7 / 2"}],
                "when": [{"if": "Host.Cancel", "alarm": {"component": "任务", "problem": "超时", "reaction": "stop"}}],
                "after": "T#200ms",
                "next": 0,
            },
            {"step": 900, "name": "停机1", "after": "T#100ms", "next": 901},
            {"step": 901, "name": "停机2", "after": "T#100ms", "next": 0},
            {"step": 999, "name": "故障", "no_guard": True, "when": [{"if": "Host.Reset", "goto": 998}]},
            {"step": 998, "name": "清障中", "no_guard": True, "after": "T#100ms", "next": 0},
        ],
    }
    ws = Workspace.from_files({
        "af-driver-registry.yaml": reg,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st, allow_unicode=True, sort_keys=False),
    })

    # Multi-step stop_step (900 -> 901 -> 0) completes without livelock + TON ET=0 on rising edge
    res = replay_scenario(
        ws,
        "ST01",
        [
            {"host": {"Start": True}, "status": {}, "hmi": {}},               # 0 -> 10 (Execute)
            {"host": {"Cancel": True}, "status": {}, "hmi": {}},              # 10 -> 900 (stop alarm), NegDiv=-3
            {"host": {}, "status": {}, "dt_ms": 100, "hmi": {}},              # Stopping, enter 900
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},              # TON rising edge ET=0 at 900
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},              # 900 -> 901
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},              # TON rising edge ET=0 at 901
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},              # TON rising edge ET=0 at 901
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},              # 901 -> 0 (NOT livelocked at 900!)
            {"host": {}, "status": {}, "hmi": {}},                            # Unit transitions to Stopped
        ],
        packml=True,
    )
    assert res["vars"]["NegDiv"] == -3
    assert res["simulation_scope"]["packml"] is True
    assert res["trace"][0]["tool_on"] is True
    assert res["trace"][1]["tool_on"] is False
    assert res["trace"][7]["step"] == 0
    assert res["trace"][8]["unit"]["state"] == STATE_STOPPED

    # tool_on must be False in Maintenance mode even when step_state == 1
    r_maint = StationReplay(ws, "ST01", packml=True)
    r_maint.scan(host={"Start": True}, hmi={})  # Execute in Production -> step 10
    r_maint.scan(hmi={"cmdStop": True})         # Stopping -> 900
    for _ in range(7):
        r_maint.scan(dt_ms=150, hmi={})
    r_maint.scan(host={"Reset": True}, hmi={"modeRequest": MODE_MAINTENANCE})
    assert r_maint.unit_ctrl.manager.mode == MODE_MAINTENANCE
    maint_run = r_maint.scan(host={"Start": True}, hmi={})
    assert maint_run.step == 10 and maint_run.tool_on is False

    # Multi-step fault recovery (999 -> 998 -> 0) sets cmd_clear upon leaving 999
    r_fault = StationReplay(ws, "ST01", packml=True)
    r_fault.scan(hmi={"cmdAbort": True})  # Execute -> Aborting, EM jumps to 999
    r_fault.scan(hmi={})                  # Aborting -> Aborted
    assert r_fault.unit_ctrl.manager.state == STATE_ABORTED
    r_fault.scan(host={"Reset": True}, hmi={})  # 999 -> 998 -> sets cmd_clear=True
    assert r_fault.step == 998 and r_fault.em_report()["cmd_clear"] is True

    # Scan count cap <= 5000
    with pytest.raises(SpecError):
        replay_scenario(ws, "ST01", [{}] * (MAX_REPLAY_SCANS + 1))
    with pytest.raises(SpecError):
        replay_cell(ws, [{}] * (MAX_REPLAY_SCANS + 1))

    # traces.py: pre-ack cancel resets owner; empty model.protocols returns []
    hist = traces.audit_requests([
        {"requests": ["R1"], "ack": False},
        {"requests": [], "ack": False},       # pre-ack cancel -> resets owner=None
        {"requests": ["R2"], "ack": False},   # new valid request must not inherit R1
    ])
    assert hist[1]["issues"] == ["回执前撤销"] and hist[1]["owner"] is None
    assert hist[2]["issues"] == [] and hist[2]["owner"] == "R2"
    assert traces.scenarios(SimpleNamespace(protocols=())) == []


# ---------------------------------------------------------------- 4. OPC UA, Expressions & Evidence


def test_opcua_namespace_var_prefix_badnodeid_and_close_race(monkeypatch: pytest.MonkeyPatch) -> None:
    cds = CodesysSymbolAddressMapper(device_prefix="|var|")
    assert cds.to_wire_path('"IoImage".In.Part') == "|var|Application.IoImage.In.Part"
    cds_dev = CodesysSymbolAddressMapper(device_prefix="PLC1")
    assert cds_dev.to_wire_path("PLC1.Application.GVL.x") == "PLC1.Application.GVL.x"

    calls: list[str] = []
    raise_timeout = {"flag": False}

    class _BadStatus:
        name = "BadNodeIdUnknown"
        value = 0x80340000

        def is_good(self) -> bool:
            return False

    class _GoodStatus:
        def is_good(self) -> bool:
            return True

    class _FakeDV:
        def __init__(self, val, good: bool) -> None:
            self.StatusCode = _GoodStatus() if good else _BadStatus()
            self.Value = SimpleNamespace(Value=val)
            self.SourceTimestamp = None

    class _FakeNode:
        def __init__(self, nid: str) -> None:
            self.nid = nid

        async def read_value(self) -> object:
            if self.nid == "NS":
                return ["urn:0", "urn:1", "urn:2", "urn:siemens:simatic-s7-opcua"]
            return "PLC"

    class _FakeClient:
        def __init__(self, url: str, timeout: int = 8) -> None:
            self.url = url

        async def connect(self) -> None:
            return None

        async def disconnect(self) -> None:
            return None

        def get_node(self, nid: object) -> _FakeNode:
            return _FakeNode(str(nid))

        async def read_attributes(self, nodes: list[_FakeNode], attr: object) -> list[_FakeDV]:
            calls.extend(n.nid for n in nodes)
            if raise_timeout["flag"]:
                raise TimeoutError("timed out")
            out = []
            for n in nodes:
                if '"' in n.nid:
                    out.append(_FakeDV(None, False))  # triggers raw=True fallback
                else:
                    out.append(_FakeDV(123, True))
            return out

    fake_ua = types.SimpleNamespace(
        ObjectIds=types.SimpleNamespace(
            Server_ServerStatus_BuildInfo_ProductName="PROD",
            Server_NamespaceArray="NS",
            Server_ServerStatus_State="STATE",
        ),
        AttributeIds=types.SimpleNamespace(Value="VAL"),
    )
    monkeypatch.setitem(sys.modules, "asyncua", types.SimpleNamespace(Client=_FakeClient, ua=fake_ua))

    async def _run() -> None:
        # Explicit user namespace=5 must be honored
        sess = OpcUaSession("opc.tcp://127.0.0.1:4840", namespace=5, keep_alive=False)
        info = await sess.connect()
        assert info["namespace"] == 5 and sess.namespace == 5
        vals = await sess.read(["DB.Sig"])
        assert vals["DB.Sig"].good is True and vals["DB.Sig"].value == 123
        assert any('ns=5;s="DB"."Sig"' == c for c in calls)
        assert any("ns=5;s=DB.Sig" == c for c in calls)

        # Timeout aborts fallback reads without per-item fanout
        calls.clear()
        raise_timeout["flag"] = True
        with pytest.raises(TimeoutError):
            await sess.read(["DB.A", "DB.B", "DB.C"])
        assert len(calls) == 3  # single batch attempt only, no fallback fanout

        await sess.close()

    asyncio.run(_run())


def test_expressions_and_evidence_fixes() -> None:
    # No lossy bool coercion (2 = TRUE must NOT be True)
    assert rex.evaluate(("bin", "=", ("lit", "2"), ("lit", "TRUE")), {}) is None
    # Negative integer division truncates toward zero
    assert rex.evaluate(("bin", "/", ("lit", "-7"), ("lit", "2")), {}) == -3
    # OverflowError caught in pick
    assert rex.evaluate(("pick", ("var", "x"), {"1": ("lit", "1")}), {"x": float("inf")}) is None
    # De Morgan blocking & expected_hints
    not_or = ("un", "NOT", ("bin", "OR", ("var", "a"), ("var", "b")))
    assert rex.blocking(not_or, {"a": True, "b": False}) == ["a"]
    assert rex.expected_hints(not_or, {"a": True, "b": False}) == {"a": "FALSE"}
    # AST depth cap <= 64
    deep: tuple = ("var", "x")
    for _ in range(70):
        deep = ("un", "NOT", deep)
    with pytest.raises(ValueError, match="depth"):
        rex.evaluate(deep, {"x": True})

    # Subscription fallback poll interval <= 2s aligns with 3s heartbeat expiry without flapping
    sess = SimpleNamespace(connected=True, endpoint="opc.tcp://127.0.0.1:4840", generation=1, interval_ms=1000, mode="subscription")
    state = {
        "project_id": "p",
        "job_id": "j",
        "map": {
            "build": {"project_id": "p", "job_id": "j", "spec_hash": "h"},
            "identity": {"endpoint": "opc.tcp://127.0.0.1:4840", "key": "id", "heartbeat": "hb", "expected": "exp"},
        },
        "pulse": (1, 10, 100.0, True),
    }
    import gateway.app.services.plc.runtime_evidence as rev
    orig_mono = rev.monotonic
    try:
        rev.monotonic = lambda: 102.0  # within 3s TTL after <=2s subscription poll
        assert runtime_evidence.verify(state, sess, {"id": "exp", "hb": 10})["verified"] is True
        rev.monotonic = lambda: 104.0  # > 3s expires cleanly
        assert runtime_evidence.verify(state, sess, {"id": "exp", "hb": 10})["verified"] is False
    finally:
        rev.monotonic = orig_mono
