"""Hardware Profile catalog and deterministic Fit Gate (H001~H007) unit tests."""
from __future__ import annotations

from pathlib import Path

from plc_engine.af.station.spec import Workspace
from plc_engine.hardware import check_hardware_fit, get_controller, list_controllers
from plc_engine.ir import extract_af_ir

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


def test_catalog_contains_siemens_and_codesys_targets() -> None:
    ctrls = list_controllers()
    ids = {c["model_id"] for c in ctrls}
    assert {"siemens_s7_1511", "siemens_s7_1515f", "codesys_v35_generic"} <= ids
    assert get_controller("codesys_v35_generic")["delivery_level"] == "L1"
    assert get_controller("siemens_s7_1515f")["supports_safety_f_cpu"] is True


def test_hardware_fit_checks_safety_channel_and_f_cpu_rules() -> None:
    ir = extract_af_ir(Workspace(WORKSPACE))

    # Unknown controller -> H001
    bad_ctrl = check_hardware_fit(ir, {"controller_model_id": "unknown_plc"})
    assert bad_ctrl["passed"] is False
    assert any(f["code"] == "H001_CONTROLLER_UNKNOWN" for f in bad_ctrl["findings"])

    # Missing safety channel -> H002
    no_safety = check_hardware_fit(ir, {"controller_model_id": "siemens_s7_1511", "safety_channels": []})
    assert no_safety["passed"] is False
    assert any(f["code"] == "H002_SAFETY_CHANNEL_UNBOUND" for f in no_safety["findings"])

    # F_DI on non-F CPU -> H002_SAFETY_F_CPU_REQUIRED
    bad_fdi = check_hardware_fit(
        ir,
        {
            "controller_model_id": "siemens_s7_1511",
            "safety_channels": [{"logical_signal": "Safety.EStopOk", "channel_type": "F_DI", "physical_address": "%I100.0"}],
        },
    )
    assert bad_fdi["passed"] is False
    assert any(f["code"] == "H002_SAFETY_F_CPU_REQUIRED" for f in bad_fdi["findings"])

    # Same IR bound to S7-1515F (F_DI) and CODESYS V3.5 (hardwired relay) both pass!
    ok_siemens = check_hardware_fit(
        ir,
        {
            "controller_model_id": "siemens_s7_1515f",
            "safety_channels": [{"logical_signal": "Safety.EStopOk", "channel_type": "F_DI", "physical_address": "%I100.0"}],
        },
    )
    assert ok_siemens["passed"] is True
    assert ok_siemens["target_family"] == "siemens"

    ok_codesys = check_hardware_fit(
        ir,
        {
            "controller_model_id": "codesys_v35_generic",
            "safety_channels": [{"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%IX0.0"}],
        },
    )
    assert ok_codesys["passed"] is True
    assert ok_codesys["target_family"] == "codesys"
    assert any(f["code"] == "H007_ROBOT_COMM_NOTE" for f in ok_codesys["findings"])
