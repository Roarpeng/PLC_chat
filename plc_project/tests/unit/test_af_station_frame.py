"""The Automation Framework structure around the step engine: Unit, EM, CM, OBs, alarm reactions."""
from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from plc_engine.af.station import build, lint
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.replay import StationReplay
from plc_engine.af.station.spec import SpecError, Workspace

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"
LEGACY = Path(__file__).resolve().parents[1] / "fixtures" / "af_station" / "legacy_FB_ST60_Auto.scl"
SCL = "generated/scl/"
SEQUENCE = SCL + "33_U1Em1_ST60_Sequence.scl"
EQUIPMENT = SCL + "34_U1Em1_ST60_CallEquipment.scl"
CALL_UNIT = SCL + "21_U1_ST60_CallUnit.scl"
NODES = '"U1Em1_ST60_ControlNodes"'


@pytest.fixture(scope="module")
def workspace() -> Workspace:
    return Workspace(WORKSPACE)


@pytest.fixture(scope="module")
def compiled(workspace: Workspace) -> dict:
    return build.compile_workspace(workspace)


def _engine(text: str) -> list[str]:
    """Statements of the step engine, from the first one to the end of its section."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "#tmp_bEnter := (#stat_iStep <> #stat_iPrevStep);")
    end = next(i for i, line in enumerate(lines) if line.strip().startswith("// ===== 4."))
    return lines[start:end]


def _as_legacy(lines: list[str], workspace: Workspace) -> list[str]:
    """Rewrite the references of the new Sequence back to where the old station block kept them."""
    pins = {
        (name, alias): pin
        for name, spec in workspace.stations["ST60"].devices.items()
        for alias, pin in workspace.registry.drivers[spec.driver].status.items()
    }
    pins |= {("Req", alias): pin for alias, pin in workspace.registry.drivers["req_id"].status.items()}

    def status(match: re.Match[str]) -> str:
        return f"#stat_{match[1]}{match[2] or ''}.{pins[(match[1], match[3])]}"

    out: list[str] = []
    for line in lines:
        if line == "      ELSE":
            break  # 许可为假的分支是新加的，缩进和 IF #i_bEnable 对齐的只有它
        if re.fullmatch(r"\s*#tmp_iAlmReaction := \d;", line):
            continue
        line = line.removeprefix("    ")
        line = re.sub(rf"{NODES}\.Sig_(\w+)\.status\.signal", r"#i_s_\1", line)
        line = re.sub(rf"{NODES}\.(\w+)(\[[^\]]+\])?\.commands\.", r"#stat_cmd\1\2.", line)
        line = re.sub(rf"{NODES}\.(\w+)(\[[^\]]+\])?\.status\.(\w+)", status, line)
        line = line.replace('"U1Em1_ST60_Alarms".', "#stat_Alarm.")
        out.append(line)
    return out


def test_step_text_is_the_old_one_except_for_where_references_point(workspace: Workspace, compiled: dict) -> None:
    """The move into the AF frame must not change a single decision of the steps."""
    old = _engine(LEGACY.read_text(encoding="utf-8"))
    new = _as_legacy(_engine(compiled["files"][SEQUENCE]), workspace)
    while old and not old[-1].strip():
        old.pop()
    while new and not new[-1].strip():
        new.pop()
    differing = [(number, a, b) for number, (a, b) in enumerate(zip(old, new), 1) if a != b]
    assert differing[:5] == []
    assert len(old) == len(new)


def test_ob_numbers_follow_the_af_rule(compiled: dict) -> None:
    obs = {ob["name"]: ob for ob in compiled["manifest"]["obs"]}
    assert {name: ob["number"] for name, ob in obs.items()} == {
        "Main": 1, "Startup": 100,
        "U1_ST60_Startup": 1000, "U1_ST60_Main": 1001,
        "U1Em1_ST60_Startup": 1010, "U1Em1_ST60_Main": 1011,
    }
    assert obs["Main"]["calls"] == "CentralFunctions_DB"
    assert obs["U1_ST60_Main"]["calls"] == "U1_ST60_CallUnit_DB"
    assert obs["U1Em1_ST60_Main"]["calls"] == "U1Em1_ST60_CallEquipment_DB"
    xml = compiled["files"]["generated/ob/U1Em1_ST60_Main.xml"]
    assert "<Number>1011</Number>" in xml and "<SecondaryType>ProgramCycle</SecondaryType>" in xml
    assert '<CallInfo Name="U1Em1_ST60_CallEquipment" BlockType="FB">' in xml
    assert '<Component Name="U1Em1_ST60_CallEquipment_DB" />' in xml
    startup = compiled["files"]["generated/ob/U1_ST60_Startup.xml"]
    assert "<SecondaryType>Startup</SecondaryType>" in startup and "<Call " not in startup
    from xml.etree import ElementTree

    for ob in obs.values():
        root = ElementTree.fromstring(compiled["files"][ob["file"]].encode("utf-8"))
        block = root.find("SW.Blocks.OB")
        assert block is not None and block.findtext("AttributeList/Number") == str(ob["number"])
        assert len(block.findall("ObjectList/SW.Blocks.CompileUnit")) == 1
    # 时间戳会让同一份输入生成不同的字节
    assert all("<Created>" not in text for name, text in compiled["files"].items() if name.endswith(".xml"))


def test_every_unit_and_em_has_its_blocks(compiled: dict) -> None:
    blocks = set(compiled["manifest"]["blocks"])
    assert {
        "Data", "Units", "HmiControlInterface", "IoImage", "IoMapping", "CentralFunctions", "CentralFunctions_DB",
        "AF_UnitModeStateManager",
        "U1_ST60_Config", "U1_ST60_Alarms", "Unit1Ems", "U1_ST60_CallUnit", "U1_ST60_CallUnit_DB",
        "U1Em1_ST60_ControlNodes", "U1Em1_ST60_Config", "U1Em1_ST60_HmiInterface", "U1Em1_ST60_Alarms",
        "U1Em1_ST60_CollectAlarms", "U1Em1_ST60_StepToString", "U1Em1_ST60_Sequence", "U1Em1_ST60_Sequence_DB",
        "U1Em1_ST60_CallEquipment", "U1Em1_ST60_CallEquipment_DB",
    } <= blocks
    assert set(compiled["manifest"]["types"]) <= blocks
    unit = compiled["manifest"]["af"]["units"][0]
    assert (unit["unit"], unit["em"], unit["index"]) == ("U1_ST60", "U1Em1_ST60", 1)
    assert unit["jobs"] == {"Main": 1, "PICK": 2, "PLACE": 3, "SWAP_NOW": 4}
    assert "Robot" in unit["cms"] and "Sig_EE_Trigger" in unit["cms"]


def test_sequence_touches_only_its_control_nodes_and_alarm_status(compiled: dict) -> None:
    text = compiled["files"][SEQUENCE].split('DATA_BLOCK "U1Em1_ST60_Sequence_DB"')[0]
    body = text.split("   BEGIN", 1)[1]
    assert {"U1Em1_ST60_ControlNodes"} <= set(re.findall(r'"([^"]+)"', body)) <= {"U1Em1_ST60_ControlNodes", "U1Em1_ST60_Alarms"}
    assert "#inst" not in body and "IoImage" not in body
    assert "IF #i_bEnable THEN" in body
    assert "#o_iAlmReaction := #tmp_iAlmReaction;" in body
    # 返回栈在初始步骤和故障步骤清空，报警把步序从序列中间带走后不会留下作废的返回地址
    assert "IF (#stat_iStep = 0) OR (#stat_iStep = 999) THEN\n          #stat_iRetSp := 0;" in body


def test_call_equipment_runs_sensors_then_sequence_then_actuators(compiled: dict) -> None:
    text = compiled["files"][EQUIPMENT]
    order = [text.index(marker) for marker in (
        "// ===== 1. Unit 的模式与状态", "#instToolId(", "#instBatt(", "#instReq(",
        "// ===== 3. 步序许可", '"U1Em1_ST60_Sequence_DB"(', "// ===== 5. 手动模式",
        "// ===== 6. 执行器类 CM", "#instRobot(", "#instDock[1](", "#instClamp(",
        '"IoImage".Out.EE_Trigger :=', '"U1Em1_ST60_CollectAlarms"(', "// ===== 8. 上报",
    )]
    assert order == sorted(order)
    assert 'instRobot : "FB_AF_RobotJob";' in text
    assert 'i_Sts := "DB_Robot".Sts,' in text and 'o_Cmd => "DB_Robot".Cmd,' in text
    # 固定参数走 Config，随运行变化的参数直接接表达式
    assert 'i_tMaxMoveTime := "U1Em1_ST60_Config".Robot.i_tMaxMoveTime,' in text
    assert 'i_rJobVmin := "DB_Host".Par.JobVmin,' in text
    assert "i_tMaxMoveTime : Time := T#90s;" in compiled["files"][SCL + "30_U1Em1_ST60_Config.scl"]
    # 生产步骤只在 Execute 里走，故障恢复在 Aborted 和 Clearing 里走
    assert ('#tmp_bEnable := (#tmp_iMode = 1) AND ((#tmp_iState = 6) OR (((#tmp_iState = 9) OR (#tmp_iState = 1)) '
            'AND ("U1Em1_ST60_Sequence_DB".o_iStep <> 0)));') in text
    assert '#tmp_bAbort := (#tmp_iState = 8) AND ("U1Em1_ST60_Sequence_DB".o_iStep <> 999);' in text
    # 扳机只在生产模式的 Execute 里接通
    assert ('"IoImage".Out.EE_Trigger := "U1Em1_ST60_ControlNodes".Sig_EE_Trigger.commands.signal '
            "AND (#tmp_iMode = 1) AND (#tmp_iState = 6);") in text
    assert '"DB_Host".Sts.FaultStation := "U1Em1_ST60_Alarms".o_First.Station;' in text


def test_manual_mode_takes_commands_from_the_hmi_interface(compiled: dict) -> None:
    text = compiled["files"][EQUIPMENT]
    manual = text.split("IF (#tmp_iMode = 3) THEN", 1)[1].split("END_IF;", 1)[0]
    taken, followed = manual.split("ELSE", 1)
    assert '"U1Em1_ST60_ControlNodes".Clamp.commands.i_bCmdA := "U1Em1_ST60_HmiInterface".Clamp.i_bCmdA;' in taken
    assert '"U1Em1_ST60_HmiInterface".Clamp.i_bReset := FALSE;' in taken
    # 其它模式下 HMI 接口跟随当前命令，一次性命令不跟
    assert '"U1Em1_ST60_HmiInterface".Clamp.i_bCmdA := "U1Em1_ST60_ControlNodes".Clamp.commands.i_bCmdA;' in followed
    assert '"U1Em1_ST60_HmiInterface".Robot.i_bStart := FALSE;' in followed
    assert "EE_Trigger" not in manual


def test_unit_state_comes_only_from_the_mode_state_manager(compiled: dict) -> None:
    text = compiled["files"][CALL_UNIT]
    assert 'instManager : "AF_UnitModeStateManager";' in text
    assert '"Units".U1_ST60.unitState := #instManager.o_iState;' in text
    assert '"Units".U1_ST60.unitMode := #instManager.o_iMode;' in text
    assert "ControlNodes" not in text
    writers = [name for name, source in compiled["files"].items()
               if SCL in name and re.search(r'^\s*"Units"\.\w+\.\w+ :=', source, re.MULTILINE)]
    assert writers == [CALL_UNIT]
    config = compiled["files"][SCL + "20_U1_ST60_Config.scl"]
    assert "autoRun : Bool := TRUE;" in config
    # ST60 有自己的故障步骤，复位由步序处理；没有停止路径，也没有保持类报警
    assert "clearOnHostReset : Bool := FALSE;" in config
    assert "stopEnabled : Bool := FALSE;" in config and "holdEnabled : Bool := FALSE;" in config


def test_alarm_table_carries_the_reaction(compiled: dict) -> None:
    alarms = compiled["alarms"]
    assert {alarm["reaction"] for alarm in alarms} <= {"abort", "none"}
    assert any(alarm["reaction"] == "abort" for alarm in alarms)
    header = compiled["files"]["generated/alarms.csv"].splitlines()[0]
    assert header.endswith("Unit 反应")


def test_structure_check_passes_and_catches_violations(workspace: Workspace) -> None:
    result = compile_workspace(workspace)

    def check(files: dict[str, str], obs: list[dict] | None = None, blocks: list[str] | None = None) -> set[str]:
        found = lint.lint(files, blocks or result.blocks, result.units, obs or result.obs, result.drivers)
        return {item["rule"] for item in found}

    assert check(result.files) == set()

    sequence = result.files[SEQUENCE]
    with_io = sequence.replace("#o_iStep := #stat_iStep;", '#o_iStep := #stat_iStep;\n      "IoImage".Out.EE_Trigger := TRUE;')
    assert check({**result.files, SEQUENCE: with_io}) == {"AF-02", "AF-06"}
    other_em = sequence.replace("#o_iStep := #stat_iStep;", '#o_iStep := #stat_iStep;\n      "U2Em1_X_ControlNodes".A.commands.b := TRUE;')
    assert "AF-01" in check({**result.files, SEQUENCE: other_em})

    equipment = result.files[EQUIPMENT]
    writes_units = equipment.replace("// ===== 8. 上报 =====", '// ===== 8. 上报 =====\n      "Units".U1_ST60.unitState := 6;')
    assert check({**result.files, EQUIPMENT: writes_units}) == {"AF-09", "AF-10"}
    late_sensor = equipment.replace("// ===== 7. 报警 =====", "// ===== 7. 报警 =====\n      #instToolId(")
    assert check({**result.files, EQUIPMENT: late_sensor}) == {"AF-08"}

    call_unit = result.files[CALL_UNIT]
    forced = call_unit.replace("unitState := #instManager.o_iState;", "unitState := 6;")
    assert check({**result.files, CALL_UNIT: forced}) == {"AF-09"}

    renumbered = [dict(ob, number=1002) if ob["name"] == "U1_ST60_Main" else ob for ob in result.obs]
    assert check(result.files, obs=renumbered) == {"AF-04"}
    assert check(result.files, blocks=[b for b in result.blocks if b != "U1Em1_ST60_StepToString"]) == {"AF-07"}


def test_generated_tree_in_the_repository_is_current(workspace: Workspace, compiled: dict) -> None:
    """af-workspace/generated is committed; it must be what the compiler produces now."""
    on_disk = {
        path.relative_to(WORKSPACE).as_posix(): path.read_text(encoding="utf-8")
        for path in (WORKSPACE / "generated").rglob("*")
        if path.is_file() and not any(part.startswith(".") for part in path.relative_to(WORKSPACE).parts)
    }
    assert sorted(on_disk) == sorted(compiled["files"])
    assert [name for name in on_disk if on_disk[name] != compiled["files"][name]] == []


# ---------------------------------------------------------------- alarm reactions

def _minimal(tmp_path: Path, steps: str, extra: str = "") -> Path:
    root = tmp_path / "ws"
    shutil.copytree(WORKSPACE, root, ignore=shutil.ignore_patterns("generated", "stations"))
    (root / "stations").mkdir()
    (root / "stations" / "ST10.yaml").write_text(
        "schema: station/1\nstation: ST10\nnumber: 0\n" + extra + "steps:\n" + steps, encoding="utf-8",
    )
    cell = yaml.safe_load((root / "cell.yaml").read_text(encoding="utf-8"))
    cell["host"] = {"status": {}}
    cell["signals"] = {}
    (root / "cell.yaml").write_text(yaml.safe_dump(cell, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return root


IDLE = '  - { step: 0, name: 空闲, when: [ { if: "Host.Start", goto: 10 } ] }\n'
FAULT = '  - { step: 999, name: 故障, no_guard: true, when: [ { if: "Host.Reset", goto: 0 } ] }\n'


def _alarm(reaction: str = "", tail: str = "") -> str:
    reaction = f", reaction: {reaction}" if reaction else ""
    return f'{{ if: "Host.Cancel", alarm: {{ component: 任务, problem: 数据非法{reaction} }}{tail} }}'


def test_hold_alarm_keeps_the_step_and_asks_the_unit_to_hold(tmp_path: Path) -> None:
    root = _minimal(tmp_path, IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm('hold')} ], after: \"T#1s\", next: 0 }}\n")
    compiled = build.compile_workspace(Workspace(root))
    sequence = compiled["files"][SCL + "33_U1Em1_ST10_Sequence.scl"]
    raised = sequence.split("#tmp_bAlmRaise := TRUE;", 1)[1].split("END_IF;", 1)[0]
    assert "#tmp_iAlmReaction := 3;" in raised
    assert "#stat_iStep :=" not in raised and "#tmp_bJump := TRUE;" in raised
    assert [alarm["reaction"] for alarm in compiled["alarms"]] == ["hold"]
    assert "holdEnabled : Bool := TRUE;" in compiled["files"][SCL + "20_U1_ST10_Config.scl"]
    # 没有故障步骤的工站：中止落在初始步骤，上位机复位直接清除
    assert "clearOnHostReset : Bool := TRUE;" in compiled["files"][SCL + "20_U1_ST10_Config.scl"]
    equipment = compiled["files"][SCL + "34_U1Em1_ST10_CallEquipment.scl"]
    assert '#tmp_bEnable := (#tmp_iMode = 1) AND (#tmp_iState = 6);' in equipment
    assert '#tmp_bAbort := (#tmp_iState = 8) AND ("U1Em1_ST10_Sequence_DB".o_iStep <> 0);' in equipment


def test_stop_alarm_needs_a_stop_step(tmp_path: Path) -> None:
    steps = IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm('stop')} ], after: \"T#1s\", next: 0 }}\n"
    with pytest.raises(SpecError, match="stop_step") as caught:
        build.compile_workspace(Workspace(_minimal(tmp_path, steps)))
    assert caught.value.diagnostics[0]["code"] == "missing_stop_step"


def test_stop_alarm_goes_through_the_stop_path(tmp_path: Path) -> None:
    steps = (IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm('stop')} ], after: \"T#1s\", next: 0 }}\n"
             '  - { step: 900, name: 停止, after: "T#200ms", next: 0 }\n')
    compiled = build.compile_workspace(Workspace(_minimal(tmp_path, steps, "stop_step: 900\n")))
    sequence = compiled["files"][SCL + "33_U1Em1_ST10_Sequence.scl"]
    assert "IF #i_bStop THEN\n          #stat_iStep := 900;" in sequence
    raised = sequence.split("#tmp_bAlmRaise := TRUE;", 1)[1].split("END_IF;", 1)[0]
    assert "#tmp_iAlmReaction := 2;" in raised and "#stat_iStep := 900;" in raised
    equipment = compiled["files"][SCL + "34_U1Em1_ST10_CallEquipment.scl"]
    # 停止路径在 Stopping 里走；已经在停止路径上或在初始步骤时不再强制跳转
    assert ('#tmp_bStop := (#tmp_iState = 7) AND ("U1Em1_ST10_Sequence_DB".o_iStep <> 0) '
            'AND ("U1Em1_ST10_Sequence_DB".o_iStep <> 900);') in equipment
    assert "i_bStop := #tmp_bStop" in equipment
    assert "stopEnabled : Bool := TRUE;" in compiled["files"][SCL + "20_U1_ST10_Config.scl"]


def test_reaction_cannot_be_combined_with_an_explicit_target(tmp_path: Path) -> None:
    steps = IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm('hold', ', goto: 0')} ], after: \"T#1s\", next: 0 }}\n"
    with pytest.raises(SpecError) as caught:
        build.compile_workspace(Workspace(_minimal(tmp_path, steps)))
    assert caught.value.diagnostics[0]["code"] == "reaction_with_target"


def test_abort_alarm_needs_a_fault_step_and_reports_reaction_one(tmp_path: Path) -> None:
    steps = IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm()} ], after: \"T#1s\", next: 0 }}\n"
    with pytest.raises(SpecError, match="999"):
        build.compile_workspace(Workspace(_minimal(tmp_path, steps)))
    compiled = build.compile_workspace(Workspace(_minimal(tmp_path / "ok", steps + FAULT)))
    raised = compiled["files"][SCL + "33_U1Em1_ST10_Sequence.scl"].split("#tmp_bAlmRaise := TRUE;", 1)[1].split("END_IF;", 1)[0]
    assert "#tmp_iAlmReaction := 1;" in raised and "#stat_iStep := 999;" in raised


def test_hold_alarm_is_rejected_on_the_recovery_path(tmp_path: Path) -> None:
    steps = (IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm()} ], after: \"T#1s\", next: 0 }}\n"
             f"  - {{ step: 999, name: 故障, no_guard: true, when: [ {_alarm('hold')} ], after: \"T#1s\", next: 0 }}\n")
    with pytest.raises(SpecError) as caught:
        build.compile_workspace(Workspace(_minimal(tmp_path, steps)))
    assert caught.value.diagnostics[0]["code"] == "hold_outside_production"


def test_replay_refuses_reactions_it_cannot_follow(tmp_path: Path) -> None:
    root = _minimal(tmp_path, IDLE + f"  - {{ step: 10, name: 运行, when: [ {_alarm('hold')} ], after: \"T#1s\", next: 0 }}\n")
    replay = StationReplay(Workspace(root), "ST10")
    replay.scan(host={"Start": True})
    replay.scan(host={})
    with pytest.raises(ValueError, match="hold"):
        replay.scan(host={"Cancel": True})


def test_replay_drops_stale_return_addresses_at_the_fault_step(tmp_path: Path) -> None:
    """An alarm inside a called sequence leaves a return address behind; four of them used to fill the stack."""
    steps = (IDLE
             + "  - { step: 10, name: 调用, call: SUB, next: 0 }\n"
             + f"  - {{ step: 100, name: 子流程, when: [ {_alarm()} ], after: \"T#10s\", return: true }}\n"
             + FAULT)
    root = _minimal(tmp_path, steps, "sequences: { SUB: 100 }\n")
    build.compile_workspace(Workspace(root))
    replay = StationReplay(Workspace(root), "ST10")
    for _ in range(6):
        assert replay.scan(host={"Start": True}).step == 10
        assert replay.scan(host={}).step == 100
        assert replay.scan(host={"Cancel": True}).step == 999
        assert replay.scan(host={"Reset": True}).step == 0
        replay.scan(host={})
        assert replay.stack == []


def test_two_stations_get_two_units(tmp_path: Path) -> None:
    from tests.unit.test_af_station_compiler import _two_station_files

    compiled = build.compile_workspace(Workspace.from_files(_two_station_files()))
    numbers = {ob["name"]: ob["number"] for ob in compiled["manifest"]["obs"]}
    assert numbers["U1_ST01_Main"] == 1001 and numbers["U1Em1_ST01_Main"] == 1011
    assert numbers["U2_ST02_Main"] == 2001 and numbers["U2Em1_ST02_Main"] == 2011
    units = compiled["files"][SCL + "10_Global_Units.scl"]
    assert 'U1_ST01 : "AF_typeUnitStatus";' in units and 'U2_ST02 : "AF_typeUnitStatus";' in units
    # 一个 EM 的块不引用另一个 EM 的 ControlNodes，站间只走 Relations
    for name, text in compiled["files"].items():
        if "_U2Em1_ST02_" in name:
            assert "U1Em1_ST01" not in text, name
    assert json.loads(compiled["files"]["generated/manifest.json"])["af"]["violations"] == []


def _many_stations(count: int) -> dict[str, str]:
    cell = {
        "schema": "cell/1", "af_version": "3.0", "name": "LongLine", "title": "多工站测试单元",
        "profile": {"tia_version": "V19"},
        "stations": {number: f"工站{number:02d}" for number in range(1, count + 1)},
        "components": {}, "problems": {}, "signals": {}, "host": {"status": {}},
    }
    files = {
        "af-driver-registry.yaml": (WORKSPACE / "af-driver-registry.yaml").read_text(encoding="utf-8"),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
    }
    for number in range(1, count + 1):
        files[f"stations/ST{number:02d}.yaml"] = (
            f"schema: station/1\nstation: ST{number:02d}\nnumber: {number}\nsteps:\n"
            "  - { step: 0, name: 空闲, next: 10 }\n  - { step: 10, name: 运行, next: 0 }\n")
    return files


def test_units_above_nine_continue_the_numbering_with_five_digits() -> None:
    compiled = build.compile_workspace(Workspace.from_files(_many_stations(32)))
    numbers = {ob["name"]: ob["number"] for ob in compiled["manifest"]["obs"]}
    assert numbers["U9_ST09_Main"] == 9001 and numbers["U9Em1_ST09_Main"] == 9011
    assert numbers["U10_ST10_Startup"] == 10000 and numbers["U10Em1_ST10_Main"] == 10011
    assert numbers["U32_ST32_Main"] == 32001 and numbers["U32Em1_ST32_Main"] == 32011
    assert len(set(numbers.values())) == len(numbers) == 2 + 32 * 4
    assert max(numbers.values()) <= 32767
    assert compiled["manifest"]["af"]["violations"] == []


def test_more_stations_than_ob_numbers_allow_are_rejected() -> None:
    with pytest.raises(SpecError) as caught:
        build.compile_workspace(Workspace.from_files(_many_stations(33)))
    assert caught.value.diagnostics[0]["code"] == "too_many_stations"


def test_ob_numbers_match_the_af_allocator_for_units_one_to_nine() -> None:
    from plc_engine.af import af_numbering
    from plc_engine.af.station.scope import CENTRAL_OBS, em_ob_numbers, unit_ob_numbers

    assert (CENTRAL_OBS["Main"], CENTRAL_OBS["Startup"]) == (1, 100)
    for unit in range(1, 10):
        expected = af_numbering.get_unit_ob_numbers(unit)
        assert unit_ob_numbers(unit) == (expected.startup, expected.main)
        for em in (1, 2, 99):
            expected = af_numbering.get_em_ob_numbers(unit, em)
            assert em_ob_numbers(unit, em) == (expected.startup, expected.main)
