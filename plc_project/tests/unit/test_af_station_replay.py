"""Offline decisions from the real KUKA ST60 YAML, independent of emitted SCL."""
import shutil
from pathlib import Path

import pytest

import yaml

from plc_engine.af.station.replay import (
    StationReplay,
    compare_replays,
    replay_cell,
    replay_scenario,
)
from plc_engine.af.station.spec import Workspace

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"
TASK = {"TaskNo": 7, "ToolNo": 1, "JobNo": 5}


def runner() -> StationReplay:
    return StationReplay(Workspace(WORKSPACE), "ST60")


def test_replay_scenario_returns_versioned_trace() -> None:
    ws = Workspace(WORKSPACE)
    result = replay_scenario(ws, "ST60", [{"host": {**TASK, "Start": True}, "status": {}}])
    assert result["schema"] == "af-replay/1"
    assert result["spec_hash"] == ws.spec_hash()
    assert result["final_step"] == 10
    assert result["trace"][0]["step"] == 10


def until(replay: StationReplay, target: int, *, status: dict, limit: int = 80,
          dt_ms: int = 100) -> None:
    for _ in range(limit):
        if replay.step == target:
            return
        replay.scan(host=TASK, status=status, dt_ms=dt_ms)
    raise AssertionError(f"did not reach step {target}: {replay.step}")


def start(replay: StationReplay, status: dict) -> None:
    replay.scan(host={**TASK, "Start": True}, status=status)


def test_matching_tool_runs_without_pick_or_place() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
              "Robot.Running": True}
    start(replay, status)
    until(replay, 32, status=status)
    calls = [action["call"] for scan in replay.trace for action in scan.actions]
    assert calls == ["Batt.JobStart", "Robot.RunJob"]
    assert replay.vars["TaskNo"] == 7
    assert replay.vars["HandTool"] == 1


def test_other_tool_is_placed_before_requested_tool_is_picked() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 2,
              "Dock[2].Opened": True, "Robot.WaitRelease": True,
              "Dock[2].ToolPresent": True, "Clamp.AtB": True, "Robot.Done": True,
              "Dock[2].Closed": True}
    start(replay, status)
    until(replay, 20, status=status)
    calls = [action for scan in replay.trace for action in scan.actions]
    assert [item["call"] for item in calls[:3]] == ["Dock.Open", "Robot.Place", "Clamp.B"]
    assert replay.vars["HandTool"] == 0
    assert replay.stack == []


def test_replay_detects_removed_place_rule(tmp_path: Path) -> None:
    """An independent tool-order invariant fails when the YAML drops PLACE."""
    copy = tmp_path / "workspace"
    shutil.copytree(WORKSPACE, copy, ignore=shutil.ignore_patterns("generated"))
    path = copy / "stations" / "ST60.yaml"
    original = path.read_text(encoding="utf-8")
    wrong = original.replace('call: PLACE, return: 20', 'goto: 20', 1)
    assert wrong != original
    path.write_text(wrong, encoding="utf-8")
    replay = StationReplay(Workspace(copy), "ST60")
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 2}
    start(replay, status)
    until(replay, 20, status=status)
    calls = [a["call"] for scan in replay.trace for a in scan.actions]
    with pytest.raises(AssertionError, match="place tool before picking"):
        assert "Robot.Place" in calls, "place tool before picking"


def test_pre_job_battery_swap_waits_for_feedback_before_return() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "Batt.LowBattery": True,
              "Robot.InPos": True}
    start(replay, status)
    until(replay, 61, status=status)
    for _ in range(5):
        replay.scan(host=TASK, status=status)
    assert replay.step == 61
    assert replay.stack == [12]
    status["IO.BattSt_SwapDone"] = True
    until(replay, 12, status=status, limit=10)
    assert replay.stack == []
    assert any(a["call"] == "Batt.SwapDone" for scan in replay.trace for a in scan.actions)


def test_mid_job_battery_request_holds_and_resumes_from_recorded_segment() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
              "Robot.Running": True, "Batt.Remaining": 500_000,
              "Batt.SinceLastSwap": 500_000, "Robot.Suspended": True,
              "Robot.Segment": 17, "Robot.InPos": True,
              "IO.BattSt_SwapDone": True}
    start(replay, status)
    until(replay, 32, status=status)
    replay.scan(host=TASK, status={**status, "Batt.LowPulse": True})
    until(replay, 54, status=status, limit=80)
    replay.scan(host=TASK, status=status)
    calls = [action for scan in replay.trace for action in scan.actions]
    assert [item["call"] for item in calls].index("Robot.Hold") < [item["call"] for item in calls].index("Robot.ToBattery")
    assert {"call": "Robot.RunJob", "args": [5, 17]} in calls
    assert replay.vars["ReqState"] == 4
    assert replay.vars["BreakSeg"] == 17


def test_cancel_and_no_robot_response_have_distinct_outcomes() -> None:
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
              "Robot.Running": True}
    cancelled = runner()
    start(cancelled, status)
    until(cancelled, 32, status=status)
    cancelled.scan(host={**TASK, "Cancel": True}, status=status)
    until(cancelled, 950, status=status)
    assert cancelled.step == 950
    cancelled.scan(host=TASK, status={**status, "Robot.Ready": True})
    assert any(a["call"] == "Robot.Cancel" for scan in cancelled.trace for a in scan.actions)

    stalled = runner()
    start(stalled, status)
    until(stalled, 31, status=status)
    for _ in range(8):
        stalled.scan(host=TASK, status={**status, "Robot.Running": False}, dt_ms=10_000)
    assert stalled.step == 999
    assert any(scan.alarm == "机器人程序/动作超时" for scan in stalled.trace)


def test_ignore_window_defers_swap_until_job_finishes() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
              "Robot.Running": True, "Batt.Remaining": 1_000,
              "Batt.SinceLastSwap": 500_000, "Robot.InPos": True,
              "IO.BattSt_SwapDone": True}
    start(replay, status)
    until(replay, 32, status=status)
    replay.scan(host=TASK, status={**status, "Batt.LowPulse": True})
    until(replay, 42, status=status)
    replay.scan(host=TASK, status=status)
    assert replay.step == 32
    assert replay.vars["Deferred"] is True
    assert not any(a["call"] == "Robot.Hold" for scan in replay.trace for a in scan.actions)
    replay.scan(host=TASK, status={**status, "Robot.Done": True})
    until(replay, 61, status={**status, "Robot.Done": True})
    assert replay.stack == [110]


def test_short_swap_interval_faults_before_robot_is_held() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
              "Robot.Running": True, "Batt.Remaining": 500_000,
              "Batt.SinceLastSwap": 1_000}
    start(replay, status)
    until(replay, 32, status=status)
    replay.scan(host=TASK, status={**status, "Batt.LowPulse": True})
    until(replay, 42, status=status)
    result = replay.scan(host=TASK, status=status)
    assert result.step == 999
    assert result.alarm == "电池/条件不满足"
    assert not any(a["call"] == "Robot.Hold" for scan in replay.trace for a in scan.actions)


def test_wrong_tool_identity_faults_before_clamp_confirmation() -> None:
    replay = runner()
    status = {"Robot.CanAccept": True, "Dock[1].Opened": True,
              "Robot.WaitClamp": True, "Clamp.AtA": True}
    start(replay, status)
    until(replay, 203, status=status)
    result = replay.scan(host=TASK, status={**status, "ToolId.Valid": True,
                                            "ToolId.ToolNo": 2})
    assert result.step == 999
    assert result.alarm == "工具识别针/识别不符"
    assert not any(a["call"] == "Robot.Clamped" for scan in replay.trace for a in scan.actions)


def test_fault_reset_returns_to_idle_after_robot_feedback() -> None:
    replay = runner()
    replay.scan(status={"Robot.Fault": True})
    assert replay.step == 999
    replay.scan(host={"Reset": True}, status={"Robot.Fault": True})
    assert replay.step == 998
    until(replay, 997, status={"Robot.Fault": False})
    until(replay, 0, status={"Robot.Done": True})
    assert any(a["call"] == "Robot.Ack" for scan in replay.trace for a in scan.actions)


def _two_station_ws() -> Workspace:
    reg = (WORKSPACE / "af-driver-registry.yaml").read_text(encoding="utf-8")
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "TwoStationReplay",
        "title": "双站回放单元",
        "profile": {"tia_version": "V19"},
        "stations": {1: "上料站", 2: "加工站", 9: "上位机接口"},
        "components": {},
        "problems": {},
        "signals": {},
        "host": {
            "status": {
                "St1Step": {"type": "Int", "value": "Step", "owner_station": "ST01"},
                "St2Step": {"type": "Int", "value": "Step", "owner_station": "ST02"},
            },
            "step_station": "ST01",
            "fault_rule": "any",
        },
        "links": {
            "Ready": {"source": "ST01.Ready", "target": "ST02.ReadyIn", "relation": "工件交接", "role": "request"},
            "Ack": {"source": "ST02.Ack", "target": "ST01.AckIn", "relation": "工件交接", "role": "ack"},
        },
        "handshakes": {
            "Transfer": {
                "relation": "工件交接",
                "request": "Ready",
                "ack": "Ack",
                "request_hold": "until_ack",
                "request_reset": "after_ack",
                "ack_reset": "after_request_low",
                "next_accept": "after_ack_low",
            }
        },
    }
    st01 = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "name": "上料站",
        "ports": {
            "Ready": {"direction": "out", "type": "Bool"},
            "AckIn": {"direction": "in", "type": "Bool"},
        },
        "steps": [
            {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
            {"step": 10, "name": "发出就绪", "do": [{"set": "Port.Ready", "value": True}], "next": 20},
            {"step": 20, "name": "等待回执", "wait": "Port.AckIn", "next": 30},
            {"step": 30, "name": "撤回就绪", "do": [{"set": "Port.Ready", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
        ],
    }
    st02 = {
        "schema": "station/1",
        "station": "ST02",
        "number": 2,
        "name": "加工站",
        "ports": {
            "ReadyIn": {"direction": "in", "type": "Bool"},
            "Ack": {"direction": "out", "type": "Bool"},
        },
        "steps": [
            {"step": 0, "name": "等待就绪", "when": [{"if": "Port.ReadyIn", "goto": 10}]},
            {"step": 10, "name": "发送回执", "do": [{"set": "Port.Ack", "value": True}], "next": 20},
            {"step": 20, "name": "等待撤回", "wait": "NOT Port.ReadyIn", "next": 30},
            {"step": 30, "name": "复位回执", "do": [{"set": "Port.Ack", "value": False}], "next": 0},
        ],
    }
    return Workspace.from_files({
        "af-driver-registry.yaml": reg,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st01, allow_unicode=True, sort_keys=False),
        "stations/ST02.yaml": yaml.safe_dump(st02, allow_unicode=True, sort_keys=False),
    })


def test_missing_condition_refs_report_observed_none_and_providers() -> None:
    ws = Workspace(WORKSPACE)
    # 1. Host.Start missing on step 0 -> observed is None, not False
    idle_missing = replay_scenario(ws, "ST60", [{"host": {}, "status": {}}])
    cond0 = idle_missing["trace"][0]["condition"]
    assert cond0["observed"] is None
    assert "Host.Start" in cond0["missing"]
    assert any(p["source"] == "上位机接口" for p in cond0["providers"])

    # When Host.Start is explicitly False, observed is False and missing is empty
    idle_false = replay_scenario(ws, "ST60", [{"host": {"Start": False}, "status": {}}])
    assert idle_false["trace"][0]["condition"]["observed"] is False
    assert idle_false["trace"][0]["condition"]["missing"] == []

    # 2. IO.BattSt_SwapDone missing on step 53 -> observed is None, provider traces to 换电位
    replay = runner()
    status = {"Robot.CanAccept": True, "Batt.LowBattery": True, "Robot.InPos": True}
    start(replay, status)
    until(replay, 61, status=status)
    scan_61 = replay.scan(host=TASK, status=status)
    assert scan_61.condition is not None
    assert scan_61.condition["observed"] is None
    assert scan_61.condition["missing"] == ["IO.BattSt_SwapDone"]
    assert scan_61.condition["providers"][0]["source"] == "换电位"
    assert scan_61.condition["timeout_ms"] == 3600000
    assert "guards" in scan_61.condition

    # 3. Negated Device ref missing ("NOT Dock[DockNo].ToolPresent" at step 205) must still be observed=None
    replay_pick = runner()
    pick_status = {
        "Robot.CanAccept": True, "Dock[1].Opened": True, "Robot.WaitClamp": True,
        "Clamp.AtA": True,
    }
    start(replay_pick, pick_status)
    until(replay_pick, 203, status=pick_status)
    until(replay_pick, 205, status={**pick_status, "ToolId.Valid": True, "ToolId.ToolNo": 1, "Robot.Done": True})
    scan_205 = replay_pick.scan(host=TASK, status={**pick_status, "ToolId.Valid": True, "ToolId.ToolNo": 1, "Robot.Done": True})
    assert scan_205.condition is not None
    assert scan_205.condition["step"] == 205
    assert scan_205.condition["observed"] is None
    assert scan_205.condition["missing"] == ["Dock[1].ToolPresent"]

    # 4. Port.* missing in standalone replay_scenario -> observed=None, provider=ST01.Ready
    ws2 = _two_station_ws()
    res_port = replay_scenario(ws2, "ST02", [{"host": {}, "status": {}}])
    cond_port = res_port["trace"][0]["condition"]
    assert cond_port["observed"] is None
    assert cond_port["missing"] == ["Port.ReadyIn"]
    assert cond_port["providers"][0]["endpoint"] == "ST01.Ready"


def test_tool_on_requires_step_state_running() -> None:
    reg = (WORKSPACE / "af-driver-registry.yaml").read_text(encoding="utf-8")
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "ToolStateCell",
        "profile": {"tia_version": "V19"},
        "stations": {1: "工站"},
        "components": {"扳机": {"station": 1, "number": 1}},
        "problems": {},
        "signals": {"Trig": {"dir": "Q", "station": 1, "component": "扳机"}},
        "host": {"status": {}},
    }
    st = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "tool": {"signal": "Trig"},
        "steps": [
            {"step": 0, "tool_on": True, "when": [{"if": "Host.Start", "goto": 10}]},
            {"step": 10, "tool_on": True, "wait": "Host.Reset", "next": 0},
        ],
    }
    ws = Workspace.from_files({
        "af-driver-registry.yaml": reg,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st, allow_unicode=True, sort_keys=False),
    })
    res = replay_scenario(ws, "ST01", [
        {"host": {"Start": False, "Reset": False}, "status": {}},
        {"host": {"Start": True, "Reset": False}, "status": {}},
    ])
    # Step 0 has StepState == 0 -> tool_on must be False even though YAML step has tool_on: true
    assert res["trace"][0]["step"] == 0 and res["trace"][0]["tool_on"] is False
    # Step 10 has StepState == 1 -> tool_on is True
    assert res["trace"][1]["step"] == 10 and res["trace"][1]["tool_on"] is True


def test_replay_cell_tracks_two_stations_host_main_and_handshake_cycles() -> None:
    from plc_engine.af.station.build import compile_workspace

    ws = _two_station_ws()
    assert compile_workspace(ws)["manifest"] == compile_workspace(_two_station_ws())["manifest"]
    scans = [{"host": {"Start": True}}] + [{"host": {}} for _ in range(12)] + \
        [{"host": {"Start": True}}] + [{"host": {}} for _ in range(12)]
    res = replay_cell(ws, scans)
    assert res["schema"] == "af-cell-replay/1"
    assert [
        (scan["stations"]["ST01"]["step"], scan["stations"]["ST02"]["step"])
        for scan in res["trace"][:4]
    ] == [(10, 0), (10, 10), (20, 10), (20, 20)]
    assert res["handshake_violations"] == []
    assert res["trace"][-1]["handshakes"]["Transfer"]["transactions"] == 2
    assert res["trace"][-1]["handshakes"]["Transfer"]["state"] == "idle"
    assert res["trace"][1]["host"]["status"] == {"St1Step": 10, "St2Step": 10}
    assert res["trace"][1]["main"]["o_bFault"] is False
    assert res["trace"][1]["main"]["o_iStep"] == 10
    assert set(res["trace"][1]["main"]["opc_diag"]) == {"ST01", "ST02"}
    assert set(res["final"]) == {"ST01", "ST02"}


def test_compare_replays_single_and_cell(tmp_path: Path) -> None:
    ws_base = Workspace(WORKSPACE)
    copy_dir = tmp_path / "ws"
    shutil.copytree(WORKSPACE, copy_dir, ignore=shutil.ignore_patterns("generated"))
    st_path = copy_dir / "stations" / "ST60.yaml"
    st_path.write_text(
        st_path.read_text(encoding="utf-8").replace("stable_ms: 300", "stable_ms: 500", 1),
        encoding="utf-8",
    )
    ws_cand = Workspace(copy_dir)

    scans = [
        {
            "dt_ms": 100,
            "host": {"Start": index == 0, "TaskNo": 7, "ToolNo": 1, "JobNo": 5},
            "status": {
                "Robot.CanAccept": True, "ToolId.Valid": True, "ToolId.ToolNo": 1,
                "Robot.Running": True, "Robot.ToolRun": True, "Robot.Done": index >= 75,
                "Robot.Suspended": True, "Robot.Segment": 17, "Robot.InPos": True,
                "Robot.WaitRelease": True, "Clamp.AtB": True,
                "Dock[1].Opened": True, "Dock[1].Closed": True, "Dock[1].ToolPresent": True,
                "Batt.LowPulse": index == 20, "Batt.Remaining": 500000,
                "Batt.SinceLastSwap": 500000,
                "IO.BattSt_SwapDone": index >= 60 or 40 <= index < 44,
            },
        }
        for index in range(80)
    ]
    base_res = replay_scenario(ws_base, "ST60", scans)
    cand_res = replay_scenario(ws_cand, "ST60", scans)

    same = compare_replays(base_res, base_res)
    assert same["divergent"] is False
    assert same["first_diff_scan"] == 0
    assert same["diffs"] == []

    diff = compare_replays(base_res, cand_res)
    assert diff["divergent"] is True
    assert diff["first_diff_scan"] > 0
    assert diff["station"] == "ST60"
    assert "ST60" in diff["summary"]
    assert diff["diffs"]

    # Multi-station cell comparison
    ws2 = _two_station_ws()
    cell_a = replay_cell(ws2, [{"host": {"Start": True}}, {"host": {}}, {"host": {}}])
    cell_b = replay_cell(ws2, [{"host": {"Start": False}}, {"host": {}}, {"host": {}}])
    cell_diff = compare_replays(cell_a, cell_b)
    assert cell_diff["divergent"] is True
    assert cell_diff["first_diff_scan"] == 1
    assert cell_diff["station"] == "ST01"
