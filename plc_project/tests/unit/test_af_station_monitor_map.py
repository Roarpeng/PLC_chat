"""Blueprint element ↔ runtime variable mapping: every element resolves to a readable OPC UA variable.

调试闭环的契约：蓝图上的每个元素（当前步、条件、动作、Unit 模式/状态、报警、信号、设备引脚）
都能在映射表里找到变量；表是确定性的，并且不改变存量链的输出文件。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from plc_engine.af.station import monitor_map
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.spec import Workspace

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"


def _leaves(node: Any, out: list[str]) -> None:
    """Collect every variable key used by a monitor AST node."""
    if isinstance(node, (list, tuple)):
        if len(node) == 2 and node[0] == "var" and isinstance(node[1], str):
            out.append(node[1])
            return
        for item in node:
            _leaves(item, out)
    elif isinstance(node, dict):
        for value in node.values():
            _leaves(value, out)


def _all_leaves(value: Any, out: list[str]) -> None:
    if isinstance(value, (list, tuple)):
        _leaves(value, out)
    elif isinstance(value, dict):
        for item in value.values():
            _all_leaves(item, out)


@pytest.fixture(scope="module")
def table() -> dict[str, Any]:
    return compile_workspace(Workspace(WORKSPACE)).monitor_map


def test_table_is_deterministic_and_has_schema() -> None:
    first = compile_workspace(Workspace(WORKSPACE)).monitor_map
    second = compile_workspace(Workspace(WORKSPACE)).monitor_map
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)
    assert first["schema"] == monitor_map.SCHEMA
    assert list(first["variables"]) == sorted(first["variables"])


def test_mapping_is_not_part_of_the_emitted_files() -> None:
    files = compile_workspace(Workspace(WORKSPACE)).files
    assert not [name for name in files if "monitor" in name.lower()]


def test_every_referenced_variable_is_registered(table: dict[str, Any]) -> None:
    used: list[str] = []
    _all_leaves(table["stations"], used)
    for station in table["stations"]:
        used += list(station["sequence"].values()) + list(station["unitState"].values())
        used += list(station["unitCommands"].values()) + list(station["report"].values()) + list(station["diag"].values())
        used += [station["stepName"]]
        for device in station["devices"].values():
            for instance in device["instances"]:
                used += list(instance["commands"].values()) + list(instance["status"].values())
    missing = sorted({key for key in used if key not in table["variables"]})
    assert missing == []
    assert used


def test_station_state_lives_in_the_global_dbs(table: dict[str, Any]) -> None:
    station = table["stations"][0]
    variables = table["variables"]
    assert variables[station["sequence"]["step"]]["db"] == station["sequenceDb"]
    assert variables[station["sequence"]["step"]]["path"] == "stat_iStep"
    assert variables[station["stepName"]]["path"] == "status.stepName"
    assert variables[station["stepName"]]["type"] == "WString"
    assert variables[station["unitState"]["state"]]["db"] == "Units"
    assert variables[station["diag"]["fault"]]["db"] == "DB_AF_OPC_Diag"
    assert variables[station["diag"]["step"]]["path"] == f"{station['id']}.iCurrentStep"


def test_array_device_has_one_instance_per_index(table: dict[str, Any]) -> None:
    dock = table["stations"][0]["devices"]["Dock"]
    assert dock["array"] is True and dock["count"] == 3
    assert [instance["index"] for instance in dock["instances"]] == [1, 2, 3]
    first = dock["instances"][0]["status"]["Opened"]
    assert first == '"U1Em1_ST60_ControlNodes".Dock[1].status.Opened'
    assert table["variables"][first]["kind"] == "status"


def test_step_conditions_are_expressions_over_variables(table: dict[str, Any]) -> None:
    idle = next(step for step in table["stations"][0]["steps"] if step["number"] == 0)
    handler = idle["handlers"][0]
    assert tuple(handler["condition"][:2]) == ("bin", "OR")
    leaves: list[str] = []
    _leaves(handler["condition"], leaves)
    # 上位机的启动沿在线读不到临时量，映射到命令位的电平。
    assert '"DB_Host".Cmd.Start' in leaves
    assert all(key in table["variables"] for key in leaves)
    assert json.dumps(idle["wait"], sort_keys=True) == json.dumps(
        {"condition": ["lit", "TRUE"], "stable": ["lit", "T#0ms"], "hasNext": False}, sort_keys=True)


def test_actions_point_at_command_pins_and_variables(table: dict[str, Any]) -> None:
    sets = [action for step in table["stations"][0]["steps"] for action in step["onEnter"] if action["kind"] == "set"]
    assert sets
    target = sets[0]["target"]
    assert target[0] == "var" and table["variables"][target[1]]["kind"] == "variable"
    commands = [
        write
        for step in table["stations"][0]["steps"]
        for action in [*step["onEnter"], *step["then"], *[item for h in step["handlers"] for item in h["actions"]]]
        if action["kind"] == "command"
        for write in action.get("writes", [])
    ]
    assert commands
    assert all(table["variables"][write["variable"]]["kind"] == "command" for write in commands)


def test_signals_and_host_interface_are_mapped(table: dict[str, Any]) -> None:
    assert all(entry["variable"].startswith('"IoImage".') for entry in table["signals"].values())
    assert set(table["host"]["commands"]) == {"Start", "Cancel", "Reset"}
    assert table["host"]["task"]["TaskNo"] == '"DB_Host".Task.TaskNo'


def test_enums_name_every_packml_state(table: dict[str, Any]) -> None:
    states = table["enums"]["unitState"]
    assert states["4"] == "Idle" and states["6"] == "Execute" and len(states) == 17
    assert table["enums"]["mode"] == {"1": "Production", "2": "Maintenance", "3": "Manual"}
