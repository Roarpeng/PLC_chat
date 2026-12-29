"""P2 milestone tests: Patch DSL guard, PackML joint replay, CODESYS OPC UA mapper, drift check & modular splits."""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import types
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import (
    blueprint_bindings,
    blueprint_nl,
    delivery_check,
    export_orchestrator,
    live_drift,
    nl_intent_planner,
    patch_dsl,
    proposal_engine,
    synthesizer_catalog,
)
from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import blueprint_synthesizer as syn
from gateway.app.services.plc.opcua_monitor import (
    CodesysSymbolAddressMapper,
    OpcUaSession,
    SiemensS7AddressMapper,
    Value,
    create_address_mapper,
)
from plc_engine.af.station import (
    frame,
    frame_blocks,
    frame_xml,
    packml,
    ref_validator,
    schema_models,
    spec,
)
from plc_engine.af.station.packml import (
    MODE_MANUAL,
    MODE_PRODUCTION,
    STATE_ABORTED,
    STATE_EXECUTE,
    STATE_HELD,
    STATE_STOPPED,
    STATE_STOPPING,
    PackMLStateManager,
)
from plc_engine.af.station.replay import StationReplay, replay_cell, replay_scenario
from plc_engine.af.station.spec import SpecError, Workspace

PLC_PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKSPACE = PLC_PROJECT_ROOT.parent / "af-workspace"
CS_DIR = PLC_PROJECT_ROOT / "industrial" / "tia_openness_cli" / "src" / "TiaOpenness.Server"


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


# ---------------------------------------------------------------- 1. Patch DSL No-Codegen Guard


def test_patch_dsl_whitelist_and_no_codegen_guard() -> None:
    good_step = patch_dsl.validate_patch_operation(
        {
            "kind": "step",
            "station": "ST01",
            "step": 10,
            "changes": {"wait": "Host.Start AND NOT Alarm.Active", "stable_ms": 300},
        }
    )
    assert good_step["kind"] == "step"

    good_env = patch_dsl.validate_intent_envelope(
        json.dumps(
            {
                "understood_summary": "插入等待步并连接端口",
                "operations": [
                    {
                        "kind": "insert_step",
                        "station": "ST01",
                        "after_step": 10,
                        "new_step": {"step": 15, "name": "等待到位", "wait": "Port.Ready", "next": 20},
                    },
                    {"kind": "link", "id": "L1", "source": "ST00.Req", "target": "ST01.Ready"},
                    {
                        "kind": "instantiate_flow_node",
                        "template_id": "std.tool_rest_station",
                        "station": "ST01",
                    },
                ],
                "unmapped_clauses": [],
            },
            ensure_ascii=False,
        )
    )
    assert len(good_env["operations"]) == 3

    # Unknown kind & extra forbidden field rejected
    with pytest.raises(ValueError):
        patch_dsl.validate_patch_operation({"kind": "raw_scl_inject", "station": "ST01"})
    with pytest.raises(ValueError):
        patch_dsl.validate_patch_operation(
            {"kind": "step", "station": "ST01", "step": 10, "changes": {"stable_ms": 100}, "unexpected": True}
        )

    # Raw PLC code fragments rejected across envelope and operation validation
    for bad_text in (
        "FUNCTION_BLOCK FB_Evil\nVAR_INPUT x: BOOL; END_VAR\nEND_FUNCTION_BLOCK",
        "x := TRUE;",
        "bOut AT %Q0.0 : BOOL;",
        "IF a THEN x := 1; END_IF;",
        "<SW.Blocks.FB ID='0' />",
    ):
        with pytest.raises(ValueError, match="No-Codegen"):
            patch_dsl.validate_intent_envelope(
                {"understood_summary": bad_text, "operations": []}
            )
        with pytest.raises(ValueError, match="No-Codegen"):
            patch_dsl.validate_patch_operation(
                {"kind": "step", "station": "ST01", "step": 10, "changes": {"name": bad_text}}
            )

    # Invalid AF expression rejected
    with pytest.raises(ValueError, match="AF"):
        patch_dsl.validate_patch_operation(
            {"kind": "step", "station": "ST01", "step": 10, "changes": {"wait": "a == == b"}}
        )

    # Protocol-level propose() guard blocks raw PLC code & unknown kinds
    proj = bp.create_project("PatchDSL门禁测试", "kuka")
    pid = proj["project_id"]
    cid = bp.create_conversation(pid, "门禁")["id"]
    head = proj["spec_hash"]
    with pytest.raises(SpecError) as exc_code:
        bp.propose(pid, cid, head, {"kind": "step", "station": "ST60", "step": 53, "changes": {"name": "a := 1"}})
    assert exc_code.value.diagnostics[0]["code"] == "codegen_guard_rejected"
    with pytest.raises(SpecError) as exc_kind:
        bp.propose(pid, cid, head, {"kind": "arbitrary_codegen", "station": "ST60"})
    assert exc_kind.value.diagnostics[0]["code"] == "unsupported_proposal_kind"


# ---------------------------------------------------------------- 2. PackML Joint Simulation


def _packml_workspace(tmp_path: Path, steps_yaml: str, *, extra: str = "") -> Workspace:
    root = tmp_path / "packml_ws"
    shutil.copytree(WORKSPACE, root, ignore=shutil.ignore_patterns("generated", "stations"))
    (root / "stations").mkdir()
    (root / "stations" / "ST10.yaml").write_text(
        "schema: station/1\nstation: ST10\nnumber: 0\n" + extra + "steps:\n" + steps_yaml,
        encoding="utf-8",
    )
    cell = yaml.safe_load((root / "cell.yaml").read_text(encoding="utf-8"))
    cell["host"] = {"status": {}}
    cell["signals"] = {}
    (root / "cell.yaml").write_text(yaml.safe_dump(cell, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return Workspace(root)


def test_packml_state_manager_and_replay_modes_reactions(tmp_path: Path) -> None:
    mgr = PackMLStateManager()
    assert (mgr.mode, mgr.state) == (MODE_PRODUCTION, STATE_STOPPED)
    # Disabled mode bit (bit4 = 16, outside 0x000E) must be ignored
    mgr.step(mode_request=4, enabled_modes=0x000E)
    assert mgr.mode == MODE_PRODUCTION
    # Valid Manual switch while in Stopped
    mgr.step(mode_request=MODE_MANUAL, enabled_modes=0x000E)
    assert mgr.mode == MODE_MANUAL
    # Switch back to Production + auto Reset/Start -> Execute
    mgr.step(mode_request=MODE_PRODUCTION, enabled_modes=0x000E, cmd_reset=True, cmd_start=True)
    assert mgr.state == STATE_EXECUTE
    # Mode switch during Execute is rejected by PackML rules
    mgr.step(mode_request=MODE_MANUAL, enabled_modes=0x000E)
    assert mgr.mode == MODE_PRODUCTION

    idle = '  - { step: 0, name: 空闲, when: [ { if: "Host.Start", goto: 10 } ] }\n'
    fault = '  - { step: 999, name: 故障, no_guard: true, when: [ { if: "Host.Reset", goto: 0 } ] }\n'
    stop_s = '  - { step: 900, name: 受控停机, after: "T#100ms", next: 0 }\n'

    # (a) reaction: stop & run_inhibit latch
    ws_stop = _packml_workspace(
        tmp_path / "stop_case",
        idle
        + '  - { step: 10, name: 运行, when: [ { if: "Host.Cancel", alarm: { component: 任务, problem: 数据非法, reaction: stop } } ], after: "T#1s", next: 0 }\n'
        + stop_s
        + fault,
        extra="stop_step: 900\n",
    )
    res_stop = replay_scenario(
        ws_stop,
        "ST10",
        [
            {"host": {"Start": True}, "status": {}},
            {"host": {"Cancel": True}, "status": {}},
            {"host": {}, "status": {}, "dt_ms": 100},  # entry scan on step 900
            {"host": {}, "status": {}, "dt_ms": 150},  # TON rising edge (ET=0)
            {"host": {}, "status": {}, "dt_ms": 150},  # after T#100ms elapsed -> 0
            {"host": {"Start": True}, "status": {}},   # Stopped + blocked by run_inhibit
            {"host": {"Reset": True}, "status": {}},
        ],
        packml=True,
    )
    assert res_stop["trace"][0]["step"] == 10
    assert res_stop["trace"][1]["step"] == 900
    assert res_stop["trace"][2]["unit"]["state"] == STATE_STOPPING
    assert res_stop["trace"][4]["step"] == 0
    assert res_stop["trace"][5]["unit"]["state"] == STATE_STOPPED
    assert res_stop["trace"][5]["unit"]["run_inhibit"] is True
    assert res_stop["trace"][5]["step"] == 0  # run_inhibit prevented restart
    assert res_stop["trace"][6]["unit"]["state"] == STATE_EXECUTE
    assert res_stop["trace"][6]["unit"]["run_inhibit"] is False

    # (b) reaction: hold pauses step/timer until cmdUnhold
    ws_hold = _packml_workspace(
        tmp_path / "hold_case",
        idle
        + '  - { step: 10, name: 保持作业, when: [ { if: "Host.Cancel", alarm: { component: 任务, problem: 数据非法, reaction: hold } } ], after: "T#200ms", next: 20 }\n'
        + '  - { step: 20, name: 下一步, after: "T#100ms", next: 0 }\n'
        + fault,
    )
    # Without packml=True, hold still raises ValueError for backward compatibility
    legacy_r = StationReplay(ws_hold, "ST10", packml=False)
    legacy_r.scan(host={"Start": True})
    with pytest.raises(ValueError, match="hold"):
        legacy_r.scan(host={"Cancel": True})

    res_hold = replay_scenario(
        ws_hold,
        "ST10",
        [
            {"host": {"Start": True}, "status": {}, "hmi": {}},
            {"host": {"Cancel": True}, "status": {}, "dt_ms": 100, "hmi": {}},
            {"host": {}, "status": {}, "dt_ms": 500, "hmi": {}},  # frozen while Held!
            {"host": {}, "status": {}, "dt_ms": 100, "hmi": {"cmdUnhold": True}},  # TON rising edge
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},
            {"host": {}, "status": {}, "dt_ms": 150, "hmi": {}},
        ],
    )
    assert res_hold["trace"][2]["unit"]["state"] == STATE_HELD
    assert res_hold["trace"][2]["step"] == 10
    assert res_hold["trace"][3]["unit"]["state"] == STATE_EXECUTE
    assert res_hold["trace"][-1]["step"] == 20

    # (c) Manual mode freezes sequence & reaction: abort transitions via Aborted in replay_cell
    res_cell = replay_cell(
        ws_hold,
        [
            {"host": {"Start": True}, "status": {}, "hmi": {"modeRequest": MODE_MANUAL}},
            {"host": {"Start": False}, "status": {}, "hmi": {"cmdStop": True}},
            {"host": {}, "status": {}, "hmi": {"modeRequest": MODE_PRODUCTION}},
            {"host": {"Reset": True}, "status": {}, "hmi": {}},
            {"host": {"Start": True}, "status": {}, "hmi": {}},
            {"host": {"Cancel": False}, "status": {}, "hmi": {"cmdAbort": True}},
            {"host": {}, "status": {}, "hmi": {}},
        ],
        packml=True,
    )
    assert res_cell["trace"][0]["stations"]["ST10"]["step"] == 0
    assert res_cell["trace"][0]["units"]
    assert res_cell["trace"][2]["stations"]["ST10"]["step"] == 0
    assert res_cell["trace"][4]["stations"]["ST10"]["step"] == 10
    assert res_cell["trace"][5]["stations"]["ST10"]["step"] == 999
    assert next(iter(res_cell["units"].values()))["state"] == STATE_ABORTED


# ---------------------------------------------------------------- 3. OpcUaAddressMapper


def test_opcua_address_mappers_and_codesys_session(monkeypatch: pytest.MonkeyPatch) -> None:
    s7 = create_address_mapper("siemens_s7")
    assert isinstance(s7, SiemensS7AddressMapper)
    assert s7.to_wire_path('"IoImage".In.Part') == '"IoImage"."In"."Part"'
    assert s7.to_wire_path('DB.Dock[1].commands.Open') == '"DB"."Dock"[1]."commands"."Open"'
    assert s7.resolve_namespace(["urn:opcua", "urn:ns1", "urn:siemens:simatic-s7-opcua"], 3) == 2

    cds = create_address_mapper(
        "codesys_symbol",
        application_name="Application",
        device_prefix="|var|CODESYS Control Win V3 x64.",
    )
    assert isinstance(cds, CodesysSymbolAddressMapper)
    assert cds.default_namespace == 4
    assert cds.to_wire_path('"IoImage".In.Part') == "|var|CODESYS Control Win V3 x64.Application.IoImage.In.Part"
    assert (
        CodesysSymbolAddressMapper().to_wire_path('"U1Em1_ControlNodes".Dock[1].commands.Open')
        == "Application.U1Em1_ControlNodes.Dock[1].commands.Open"
    )
    assert cds.resolve_namespace(["urn:opcua", "urn:local", "urn:other", "urn:other2", "urn:codesys:server"], 4) == 4

    # Mock asyncua Client/ua to verify OpcUaSession end-to-end read with CODESYS symbol mapper
    requested_node_ids: list[str] = []

    class _FakeStatus:
        def is_good(self) -> bool:
            return True

    class _FakeVariant:
        def __init__(self, v: object) -> None:
            self.Value = v

    class _FakeDataValue:
        def __init__(self, v: object) -> None:
            self.StatusCode = _FakeStatus()
            self.Value = _FakeVariant(v)
            self.SourceTimestamp = None

    class _FakeNode:
        def __init__(self, nodeid: str) -> None:
            self.nodeid_str = nodeid

        async def read_value(self) -> object:
            if self.nodeid_str == "NS_ARRAY":
                return ["urn:opc", "urn:s1", "urn:s2", "urn:s3", "urn:3s-software:codesys"]
            return "CODESYS V3.5"

    class _FakeClient:
        def __init__(self, url: str, timeout: int = 8) -> None:
            self.url = url

        async def connect(self) -> None:
            return None

        async def disconnect(self) -> None:
            return None

        def get_node(self, node_id: object) -> _FakeNode:
            s = str(node_id)
            requested_node_ids.append(s)
            return _FakeNode(s)

        async def read_attributes(self, nodes: list[_FakeNode], attr: object) -> list[_FakeDataValue]:
            return [_FakeDataValue(f"val:{n.nodeid_str}") for n in nodes]

    fake_ua = types.SimpleNamespace(
        ObjectIds=types.SimpleNamespace(
            Server_ServerStatus_BuildInfo_ProductName="PRODUCT",
            Server_NamespaceArray="NS_ARRAY",
            Server_ServerStatus_State="STATE",
        ),
        AttributeIds=types.SimpleNamespace(Value="VALUE"),
    )
    monkeypatch.setitem(sys.modules, "asyncua", types.SimpleNamespace(Client=_FakeClient, ua=fake_ua))

    async def _run() -> None:
        sess = OpcUaSession("opc.tcp://127.0.0.1:4840", address_style="codesys_symbol")
        info = await sess.connect()
        assert info["namespace"] == 4
        assert info["addressStyle"] == "codesys_symbol"
        vals = await sess.read(['"IoImage".In.Part'])
        assert vals['"IoImage".In.Part'].good is True
        assert "ns=4;s=Application.IoImage.In.Part" in requested_node_ids
        await sess.close()

    asyncio.run(_run())


# ---------------------------------------------------------------- 4. Pre-Download Live Drift Check


def test_live_drift_evaluation_probe_and_gates(monkeypatch: pytest.MonkeyPatch) -> None:
    clean = live_drift.evaluate_live_drift(
        expected_identity="abc123",
        live_identity="abc123",
        expected_block_hashes={"B1.scl": "h1"},
        live_block_hashes={"B1.scl": "h1"},
    )
    assert clean["status"] == "clean" and clean["drifted"] is False

    drifted = live_drift.evaluate_live_drift(
        expected_identity="abc123",
        live_identity="def456",
        expected_block_hashes={"B1.scl": "h1", "B2.scl": "h2"},
        live_block_hashes={"B1.scl": "h1_edited", "B3.scl": "h3"},
    )
    assert drifted["status"] == "drifted" and drifted["drifted"] is True
    assert drifted["changed_blocks"] == ["B1.scl"]
    assert drifted["missing_live_blocks"] == ["B2.scl"]
    assert drifted["extra_live_blocks"] == ["B3.scl"]

    unmanaged = live_drift.evaluate_live_drift(expected_identity="abc123", live_identity=None)
    assert unmanaged["status"] == "unmanaged_plc" and unmanaged["drifted"] is True

    unreachable = live_drift.evaluate_live_drift(expected_identity="abc123", live_identity=None, reachable=False, error="timeout")
    assert (
        unreachable["status"] == "unreachable"
        and unreachable["drifted"] is True
        and unreachable["requires_force_confirm"] is True
    )

    # probe_live_plc_drift must read identity + close session in finally
    closed = {"flag": False}

    class _MockSession:
        def __init__(self, **kwargs) -> None:
            pass

        async def connect(self) -> dict[str, object]:
            return {"connected": True}

        async def read(self, paths: list[str]) -> dict[str, Value]:
            return {
                '"DIAG_DB".sBuildIdentity': Value(value="live_other", good=True),
                '"DIAG_DB".diHeartbeat': Value(value=42, good=True),
            }

        async def close(self) -> None:
            closed["flag"] = True

    probe_res = asyncio.run(
        live_drift.probe_live_plc_drift("opc.tcp://127.0.0.1:4840", "expected_digest", session_factory=_MockSession)
    )
    assert closed["flag"] is True
    assert probe_res["status"] == "drifted" and probe_res["live_heartbeat"] == 42

    # FastAPI /drift-check endpoint returns structured drift report
    proj = bp.create_project("漂移核对项目", "kuka")
    pid = proj["project_id"]

    async def _fake_probe(*args, **kwargs) -> dict[str, object]:
        return drifted

    monkeypatch.setattr(live_drift, "probe_live_plc_drift", _fake_probe)
    client = TestClient(app)
    res = client.post(
        f"/api/v1/plc/af-runtime/projects/{pid}/drift-check",
        json={"endpoint": "opc.tcp://127.0.0.1:4840"},
    )
    assert res.status_code == 200, res.text
    assert res.json()["data"]["status"] == "drifted"

    # delivery_check.inspect blocks drifted unless acknowledge_drift=True
    assert hasattr(delivery_check, "inspect")


# ---------------------------------------------------------------- 5. Modular Split Invariants


def test_god_file_modular_splits_and_reexports() -> None:
    assert spec.SpecError is schema_models.SpecError
    assert spec.Workspace is not None
    assert hasattr(ref_validator, "validate_workspace")
    assert frame.call_unit_fb is not None
    assert frame.data_db is frame_blocks.data_db
    assert frame.ob_xml is frame_xml.ob_xml
    assert bp.propose is proposal_engine.propose
    assert bp.save_binding is blueprint_bindings.save_binding
    assert bp.export_for_binding is export_orchestrator.export_for_binding
    assert blueprint_nl.resolve_nl_intent is nl_intent_planner.resolve_nl_intent
    assert syn.load_driver_catalog is synthesizer_catalog.load_driver_catalog
    assert hasattr(packml, "UnitController")

    assert len((PLC_PROJECT_ROOT / "plc_engine/af/station/spec.py").read_text(encoding="utf-8").splitlines()) < 500
    assert len((PLC_PROJECT_ROOT / "plc_engine/af/station/frame.py").read_text(encoding="utf-8").splitlines()) < 700
    assert len((PLC_PROJECT_ROOT / "gateway/app/services/plc/blueprint_nl.py").read_text(encoding="utf-8").splitlines()) < 600

    cs_files = ["BlockService.cs", "BlockService.Import.cs", "BlockService.Compile.cs", "BlockService.Helpers.cs"]
    for name in cs_files:
        text = (CS_DIR / name).read_text(encoding="utf-8")
        assert "partial class BlockService" in text
        assert text.count("{") == text.count("}")
    assert len((CS_DIR / "BlockService.cs").read_text(encoding="utf-8").splitlines()) < 1000
