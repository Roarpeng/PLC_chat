"""Station compiler: expression language, reference checks, graph checks, deterministic emission."""
from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
import yaml

from plc_engine.af.station import build, expr
from plc_engine.af.station.emit import compile_workspace
from plc_engine.af.station.spec import SpecError, Workspace

WORKSPACE = Path(__file__).resolve().parents[3] / "af-workspace"
SEQUENCE = "generated/scl/33_U1Em1_ST60_Sequence.scl"
EQUIPMENT = "generated/scl/34_U1Em1_ST60_CallEquipment.scl"


class _Names:
    """Resolver that echoes names, so assertions are about structure rather than SCL prefixes."""

    def ref(self, name: str, index: str | None, member: str | None, write: bool) -> str:
        return name + (f"[{index}]" if index is not None else "") + (f".{member}" if member else "")


def _scl(text: str) -> str:
    return expr.to_scl(expr.parse(text), _Names())


@pytest.mark.parametrize(("text", "expected"), [
    ("A AND B OR C", "((A AND B) OR C)"),
    ("A OR B AND C", "(A OR (B AND C))"),
    ("A && !B", "(A AND NOT (B))"),
    ("A = 1 AND B <> 2", "((A = 1) AND (B <> 2))"),
    ("A + B * 2 >= 10", "((A + (B * 2)) >= 10)"),
    ("NOT (A OR B)", "NOT ((A OR B))"),
    ("TRUE", "TRUE"),
    ("T#1500ms", "T#1500ms"),
    ("Dock[DockNo].Opened", "Dock[DockNo].Opened"),
    ("Host.Start", "Host.Start"),
])
def test_expression_compiles_with_expected_structure(text: str, expected: str) -> None:
    assert _scl(text) == expected


@pytest.mark.parametrize("text", ["A $ B", "A AND", "(A", "A B", "A.", "Dock[]", ""])
def test_expression_errors_are_reported(text: str) -> None:
    with pytest.raises(expr.ExprError):
        expr.parse(text)


@pytest.fixture(scope="module")
def workspace() -> Workspace:
    return Workspace(WORKSPACE)


def test_workspace_compiles_twice_with_identical_output(workspace: Workspace) -> None:
    first = compile_workspace(workspace)
    second = compile_workspace(Workspace(WORKSPACE))
    assert first.files == second.files
    assert first.blocks == second.blocks
    assert first.alarms == second.alarms


def test_source_map_resolves_step_and_combined_source_lines(workspace: Workspace) -> None:
    import json

    compiled = build.compile_workspace(workspace)
    mapping = json.loads(compiled["files"]["generated/source-map.json"])
    assert mapping["spec_hash"] == workspace.spec_hash()
    source = compiled["files"][SEQUENCE]
    line_no = next(i for i, line in enumerate(source.splitlines(), 1)
                   if "#tmp_bReturn := TRUE;" in line)
    entry = next(item for item in mapping["entries"] if
                 item["scl_file"] == SEQUENCE
                 and item["scl_line"] == line_no)
    assert (entry["yaml_file"], entry["step"], entry["field"]) == (
        "stations/ST60.yaml", 61, "wait",
    )
    assert entry["yaml_line"] > 0
    assert mapping["entries"][0]["native_line"] == 1
    assert all(a["native_line"] < b["native_line"] for a, b in
               zip(mapping["entries"], mapping["entries"][1:]))


def test_source_map_uses_station_yaml_filename_not_station_id(tmp_path: Path) -> None:
    import json

    shutil.copytree(WORKSPACE, tmp_path / "workspace", ignore=shutil.ignore_patterns("generated"))
    renamed = tmp_path / "workspace" / "stations" / "tool_cell.yaml"
    (tmp_path / "workspace" / "stations" / "ST60.yaml").rename(renamed)
    compiled = build.compile_workspace(Workspace(tmp_path / "workspace"))
    mapping = json.loads(compiled["files"]["generated/source-map.json"])
    assert any(row.get("step") == 61 and row["yaml_file"] == "stations/tool_cell.yaml"
               for row in mapping["entries"])


def test_block_order_respects_dependencies(workspace: Workspace) -> None:
    result = compile_workspace(workspace)
    blocks = result.blocks
    assert blocks[:3] == ["UDT_RobotCmd", "UDT_RobotSts", "UDT_AF_Alarm"]
    # 数据类型全部排在第一个程序块之前
    assert blocks[:len(result.types)] == result.types
    assert blocks.index("FB_AF_Actuator2Pos") < blocks.index("FB_AF_Dock")
    assert blocks.index("FB_AF_Dock") < blocks.index("U1Em1_ST60_ControlNodes")
    assert blocks.index("AF_UnitModeStateManager") < blocks.index("U1_ST60_CallUnit") < blocks.index("U1Em1_ST60_Sequence")
    assert blocks.index("FB_AF_Alarm") < blocks.index("U1Em1_ST60_Alarms") < blocks.index("U1Em1_ST60_Sequence")
    assert (blocks.index("U1Em1_ST60_Sequence") < blocks.index("U1Em1_ST60_Sequence_DB")
            < blocks.index("U1Em1_ST60_CallEquipment") < blocks.index("CentralFunctions"))
    assert blocks[-1] == "CentralFunctions_DB"
    assert len(blocks) == len(set(blocks))


def test_every_output_signal_is_written_exactly_once(workspace: Workspace) -> None:
    """A driver-driven signal that also got a station-level output would be overwritten with FALSE."""
    files = compile_workspace(workspace).files
    writes: dict[str, int] = {}
    for file_name, text in files.items():
        if "/scl/" not in file_name:
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith('"IoImage".Out.'):
                name = stripped.split(".Out.")[1].split(" ")[0]
            elif '=> "IoImage".Out.' in stripped:
                name = stripped.split('=> "IoImage".Out.')[1].rstrip(",);")
            else:
                continue
            assert file_name == EQUIPMENT, "输出只在 CallEquipment 里写"
            writes[name] = writes.get(name, 0) + 1
    outputs = sorted(name for name, signal in workspace.cell.signals.items() if signal.dir == "Q")
    assert writes == {name: 1 for name in outputs}


def test_alarm_triple_is_resolved_from_names(workspace: Workspace) -> None:
    alarms = build.compile_workspace(workspace)["alarms"]
    by_key = {(a["component"], a["problem"], a["station"]): a for a in alarms}
    heartbeat = by_key[("机器人通信", "通信丢失", "7")]
    assert (heartbeat["component_no"], heartbeat["problem_no"]) == (2, 6)
    # 工位号是变量的报警，表里记变量名而不是 SCL
    assert by_key[("保护气缸", "动作超时", "DockNo")]["component_no"] == 1
    assert by_key[("电池", "条件不满足", "8")]["problem_no"] == 4
    assert len({a["id"] for a in alarms}) == len(alarms)


def test_station_block_contains_the_engine_skeleton(workspace: Workspace) -> None:
    files = compile_workspace(workspace).files
    text = files[SEQUENCE]
    for needle in (
        "CASE #stat_iStep OF", "#stat_iRet[#stat_iRetSp] := 30;",
        '"U1Em1_ST60_ControlNodes".Sig_EE_Trigger.commands.signal :=', "#o_bAlmRaise := #tmp_bAlmRaise;",
        '"U1Em1_ST60_ControlNodes".Req.commands.i_bNew := TRUE;',
    ):
        assert needle in text, needle
    # 驱动实例、报警块和给上位机的状态在 CallEquipment 里
    equipment = files[EQUIPMENT]
    for needle in (
        'instRobot : "FB_AF_RobotJob";', 'i_Sts := "DB_Robot".Sts,', "#instReq(", "#instDock[3](",
        '"U1Em1_ST60_CollectAlarms"(', '"DB_Host".Sts.FaultStation := "U1Em1_ST60_Alarms".o_First.Station;',
    ):
        assert needle in equipment, needle
    assert '"U1Em1_ST60_Alarms"(' in files["generated/scl/32_U1Em1_ST60_CollectAlarms.scl"]


def test_return_steps_wait_before_popping_and_idle_zero_is_reachable(workspace: Workspace) -> None:
    text = compile_workspace(workspace).files[SEQUENCE]
    label = " " * 14  # 步序引擎在 Unit 的许可里面，比以前多缩进一层
    battery_return = text.split(f"{label}61:", 1)[1].split(f"{label}100:", 1)[0]
    assert '#tmp_bWaitCond := "U1Em1_ST60_ControlNodes".Sig_BattSt_SwapDone.status.signal;' in battery_return
    assert "#tmp_tWaitPt := T#300ms;" in battery_return
    assert "#tmp_bReturn := TRUE;" in battery_return
    assert "#stat_iStep := #stat_iRet" not in battery_return
    assert "IF (NOT #tmp_bJump) AND #tmp_bHasNext THEN" in text
    assert "IF #tmp_bReturn THEN" in text
    assert "#stat_iStep := #stat_iRet[#stat_iRetSp];" in text
    idle_return = text.split(f"{label}130:", 1)[1].split(f"{label}200:", 1)[0]
    assert "#tmp_bHasNext := TRUE;" in idle_return
    assert "#tmp_iNext := 0;" in idle_return
    enter = text.index("#tmp_bEnter := (#stat_iStep <> #stat_iPrevStep);")
    remember = text.index("#stat_iPrevStep := #stat_iStep;")
    dispatch = text.index("CASE #stat_iStep OF")
    assert enter < remember < dispatch
    assert text.count("#stat_iPrevStep := #stat_iStep;") == 1


def test_spec_hash_tracks_content(tmp_path: Path) -> None:
    before = Workspace(WORKSPACE).spec_hash()
    assert Workspace(_copy(tmp_path)).spec_hash() == before
    _edit_station(tmp_path / "ws", "name: 空闲", "name: 待机")
    assert Workspace(tmp_path / "ws").spec_hash() != before


def _copy(tmp_path: Path) -> Path:
    target = tmp_path / "ws"
    shutil.copytree(WORKSPACE, target, ignore=shutil.ignore_patterns("generated"))
    return target


def _edit_station(root: Path, old: str, new: str) -> None:
    path = root / "stations" / "ST60.yaml"
    text = path.read_text(encoding="utf-8")
    assert old in text, f"测试要替换的文本不存在: {old}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _rejects(tmp_path: Path, old: str, new: str, message: str) -> None:
    root = _copy(tmp_path)
    _edit_station(root, old, new)
    with pytest.raises(SpecError, match=message):
        build.compile_workspace(Workspace(root))


def test_unreachable_step_is_rejected(tmp_path: Path) -> None:
    _rejects(tmp_path, "  # ============ 取消 ============",
             "  - { step: 777, name: 孤立步骤, next: 0 }\n\n  # ============ 取消 ============", "走不到")


def test_jump_to_missing_step_is_rejected(tmp_path: Path) -> None:
    _rejects(tmp_path, "goto: 950 } ]", "goto: 4242 } ]", "不存在的步骤 4242")


IDLE = '  - { step: 0, when: [ { if: "Host.Start", goto: 10 } ] }\n'


def _minimal(tmp_path: Path, steps: str) -> Path:
    """The real cell files with a single tiny station, for testing graph rules in isolation."""
    root = _copy(tmp_path)
    for path in (root / "stations").glob("*.yaml"):
        path.unlink()
    (root / "stations" / "ST01.yaml").write_text(
        "schema: station/1\nstation: ST01\nnumber: 0\nsteps:\n" + steps, encoding="utf-8")
    cell = yaml.safe_load((root / "cell.yaml").read_text(encoding="utf-8"))
    cell["host"] = {"status": {}}  # 单元级状态引用了真实工站的变量和设备
    (root / "cell.yaml").write_text(yaml.safe_dump(cell, allow_unicode=True), encoding="utf-8")
    return root


def test_loop_without_exit_is_rejected(tmp_path: Path) -> None:
    root = _minimal(tmp_path, IDLE + "  - { step: 10, next: 20 }\n  - { step: 20, next: 10 }\n")
    with pytest.raises(SpecError, match="没有出口的循环"):
        build.compile_workspace(Workspace(root))


def test_loop_with_an_exit_is_accepted(tmp_path: Path) -> None:
    root = _minimal(tmp_path, IDLE + '  - { step: 10, when: [ { if: "Host.Cancel", goto: 0 } ], next: 20 }\n'
                                "  - { step: 20, next: 10 }\n")
    build.compile_workspace(Workspace(root))


def test_unknown_variable_is_rejected(tmp_path: Path) -> None:
    _rejects(tmp_path, "HandTool = ToolNo", "HandTool = ToolNoooo", "ToolNoooo")


def test_array_device_needs_an_index(tmp_path: Path) -> None:
    _rejects(tmp_path, 'call: Dock.Open, index: "DockNo"', "call: Dock.Open", "必须给 index")


def test_dock_alarm_needs_a_station(tmp_path: Path) -> None:
    _rejects(tmp_path, "on_timeout: { alarm: { component: 快换盘, problem: 动作超时 } }, next: 203",
             "on_timeout: { alarm: { component: 保护气缸, problem: 动作超时 } }, next: 203", "必须用 station")


def test_reserved_scl_word_is_rejected_before_tia(tmp_path: Path) -> None:
    """Time and AT are reserved in SCL. They only fail inside TIA, a minute per attempt."""
    _rejects(tmp_path, "  BreakSeg: Int       # 断点段号，由 PLC 记录（R4）",
             "  BreakSeg: Int       # 断点段号\n  At: Bool", "保留字")


def test_yaml_boolean_key_is_reported(tmp_path: Path) -> None:
    """Bare on/off/yes/no read as booleans in YAML; the loader must say so instead of failing oddly."""
    _rejects(tmp_path, "    when:\n      - { if: \"Host.Cancel OR CancelQueued\", goto: 950 }",
             "    on:\n      - { if: \"Host.Cancel OR CancelQueued\", goto: 950 }", "布尔值")


def test_generated_scl_has_no_doubled_quotes(workspace: Workspace) -> None:
    """""X"" means a type was quoted twice; TIA rejects it, so catch it here."""
    doubled = [(name, line.strip()[:80]) for name, text in compile_workspace(workspace).files.items()
               if "/scl/" in name for line in text.splitlines() if '""' in line]
    assert doubled == []


@pytest.mark.parametrize("opener, closer, flags", [
    ("IF", "END_IF", 0), ("CASE", "END_CASE", 0), ("FOR", "END_FOR", 0),
    # 博途的写法：外层 STRUCT 大写，内层 Struct 首字母大写
    ("STRUCT", "END_STRUCT", re.IGNORECASE),
])
def test_control_structures_are_balanced(workspace: Workspace, opener: str, closer: str, flags: int) -> None:
    """An unclosed IF only shows up in TIA as 'Incomplete instruction', a minute per attempt."""
    files = compile_workspace(workspace).files
    unbalanced = {}
    for name, text in files.items():
        if "/scl/" not in name:
            continue
        code = "\n".join(re.sub(r"//.*$", "", line) for line in text.splitlines())
        opened = len(re.findall(rf"(?<![A-Za-z_]){opener}(?![A-Za-z_])", code, flags))
        closed = len(re.findall(rf"(?<![A-Za-z_]){closer}(?![A-Za-z_])", code, flags))
        if opened != closed:
            unbalanced[name] = (opened, closed)
    assert unbalanced == {}


def test_build_removes_outputs_it_no_longer_produces(tmp_path: Path) -> None:
    """A renamed block must not leave its old source next to the new one."""
    out = tmp_path / "out"
    build.build(WORKSPACE, out)
    stale = out / "generated" / "scl" / "01_lib_FB_AF_Old.scl"
    state = out / "generated" / "scl" / ".mimosa" / "hook-state.json"
    for path in (stale, state):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("stale", encoding="utf-8")
    build.build(WORKSPACE, out)
    assert not stale.exists()
    assert state.exists()  # 工具自己的状态文件不是编译器的产物，不动
    def visible(folder: Path) -> list[str]:
        return sorted(p.relative_to(out).as_posix() for p in folder.rglob("*")
                      if p.is_file() and ".mimosa" not in p.parts)

    assert visible(out / "generated") == sorted(build.compile_workspace(Workspace(WORKSPACE))["files"])


def test_cli_check_mode_reports_blocks(capsys: pytest.CaptureFixture[str]) -> None:
    assert build.main([str(WORKSPACE), "--check"]) == 0
    reported = capsys.readouterr().out
    assert '"U1Em1_ST60_Sequence"' in reported and '"DB_AF_OPC_Diag"' in reported


def _two_station_files(
    *,
    registry: str | None = None,
    st01_steps: list[dict] | None = None,
    st02_steps: list[dict] | None = None,
    links: dict | None = None,
    handshakes: dict | None = None,
    host: dict | None = None,
    st01_ports: dict | None = None,
    st02_ports: dict | None = None,
    st01_guards: list[dict] | None = None,
    st01_devices: dict | None = None,
    st02_devices: dict | None = None,
    signals: dict | None = None,
) -> dict[str, str]:
    reg = registry if registry is not None else (WORKSPACE / "af-driver-registry.yaml").read_text(encoding="utf-8")
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "TwoStationCell",
        "title": "双站测试单元",
        "profile": {"tia_version": "V19"},
        "stations": {1: "上料站", 2: "加工站", 5: "外部供料", 9: "上位机接口"},
        "components": {"供料位": {"station": 5, "number": 1}},
        "problems": {"超时": 1},
        "signals": signals if signals is not None else {},
        "host": host if host is not None else {"status": {}, "step_station": "ST01", "fault_rule": "any"},
        "links": links if links is not None else {
            "Ready": {"source": "ST01.Ready", "target": "ST02.ReadyIn", "relation": "工件交接", "role": "request"},
            "Ack": {"source": "ST02.Ack", "target": "ST01.AckIn", "relation": "工件交接", "role": "ack"},
        },
        "handshakes": handshakes if handshakes is not None else {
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
        "region": "ZoneA",
        "devices": st01_devices or {},
        "ports": st01_ports if st01_ports is not None else {
            "Ready": {"direction": "out", "type": "Bool", "category": "command", "label": "就绪"},
            "AckIn": {"direction": "in", "type": "Bool", "category": "feedback", "label": "回执"},
        },
        "guards": st01_guards or [],
        "steps": st01_steps if st01_steps is not None else [
            {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
            {"step": 10, "name": "发出就绪", "do": [{"set": "Port.Ready", "value": True}], "next": 20},
            {"step": 20, "name": "等回执", "wait": "Port.AckIn", "next": 30},
            {"step": 30, "name": "撤回就绪", "do": [{"set": "Port.Ready", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
        ],
    }
    st02 = {
        "schema": "station/1",
        "station": "ST02",
        "number": 2,
        "name": "加工站",
        "region": "ZoneB",
        "devices": st02_devices or {},
        "ports": st02_ports if st02_ports is not None else {
            "ReadyIn": {"direction": "in", "type": "Bool", "category": "command", "label": "就绪输入"},
            "Ack": {"direction": "out", "type": "Bool", "category": "feedback", "label": "回执输出"},
        },
        "steps": st02_steps if st02_steps is not None else [
            {"step": 0, "name": "等就绪", "when": [{"if": "Port.ReadyIn", "goto": 10}]},
            {"step": 10, "name": "发回执", "do": [{"set": "Port.Ack", "value": True}], "next": 20},
            {"step": 20, "name": "等请求复位", "wait": "NOT Port.ReadyIn", "next": 30},
            {"step": 30, "name": "复位回执", "do": [{"set": "Port.Ack", "value": False}], "next": 0},
        ],
    }
    return {
        "af-driver-registry.yaml": reg,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st01, allow_unicode=True, sort_keys=False),
        "stations/ST02.yaml": yaml.safe_dump(st02, allow_unicode=True, sort_keys=False),
    }


def test_from_files_validates_two_station_handshake_and_optional_alarm_req() -> None:
    minimal_reg = yaml.safe_dump({"version": 1, "archetypes": ["discrete"], "drivers": {}}, sort_keys=False)
    files = _two_station_files(
        registry=minimal_reg,
        host={
            "status": {
                "St1Step": {"type": "Int", "value": "Step", "owner_station": "ST01"},
                "St2Step": {"type": "Int", "value": "Step", "owner_station": "ST02"},
            },
            "step_station": "ST01",
            "fault_rule": "any",
        },
    )
    ws = Workspace.from_files(files)
    assert ws.stations["ST01"].ports["Ready"].id == "ST01.Ready"
    assert ws.stations["ST01"].ports["Ready"].category == "command"
    assert ws.cell.links["Ready"].id == "Ready"
    compiled = build.compile_workspace(ws)
    first = compiled["files"]["generated/scl/34_U1Em1_ST01_CallEquipment.scl"]
    second = compiled["files"]["generated/scl/34_U2Em1_ST02_CallEquipment.scl"]
    central = compiled["files"]["generated/scl/90_CentralFunctions.scl"]
    # 站间信号只经过 Relations：发出方写，接收方读
    assert '"Relations".ST01_Ready := "U1Em1_ST01_Sequence_DB".o_port_Ready;' in first
    assert 'i_port_ReadyIn := "Relations".ST01_Ready' in second
    assert '"DB_AF_OPC_Diag".ST01.iCurrentStep' in central
    assert '"DB_AF_OPC_Diag".ST02.iCurrentStep' in central
    assert '"DB_Host".Sts.St1Step := "U1Em1_ST01_Sequence_DB".o_iStep;' in first
    assert '"DB_Host".Sts.St2Step := "U2Em1_ST02_Sequence_DB".o_iStep;' in second
    assert "FB_AF_Alarm" not in compiled["manifest"]["blocks"]
    assert "U1Em1_ST01_Alarms" not in compiled["manifest"]["blocks"]


def test_cells_json_and_manifest_metadata(workspace: Workspace, tmp_path: Path) -> None:
    import json

    compiled = build.compile_workspace(workspace)
    cells = json.loads(compiled["files"]["generated/cells.json"])
    assert "ST60" in cells["executable_stations"]
    assert cells["executable_stations"]["ST60"]["executable"] is True
    assert cells["interfaces"]["5"]["node_type"] == "external_interface"
    assert cells["interfaces"]["9"]["node_type"] == "host"
    assert cells["interfaces"]["7"]["node_type"] == "device"
    assert cells["interfaces"]["1"]["node_type"] == "location"
    assert compiled["manifest"]["io_binding"] == "pending"
    assert len(compiled["manifest"]["source_sha256"]) == 64

    # When all signals carry physical addresses, io_binding becomes "bound"
    root = _copy(tmp_path)
    cell_path = root / "cell.yaml"
    cell_data = yaml.safe_load(cell_path.read_text(encoding="utf-8"))
    for idx, sg in enumerate(cell_data["signals"].values()):
        sg["address"] = f"%{'I' if sg['dir'] == 'I' else 'Q'}{idx}.0"
    cell_path.write_text(yaml.safe_dump(cell_data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    bound_compiled = build.compile_workspace(Workspace(root))
    assert bound_compiled["manifest"]["io_binding"] == "bound"


def test_source_map_covers_guards_devices_and_main_links(workspace: Workspace) -> None:
    import json

    compiled = build.compile_workspace(workspace)
    mapping = json.loads(compiled["files"]["generated/source-map.json"])
    entries = mapping["entries"]
    assert any(e.get("field") == "guards" and e["yaml_file"] == "stations/ST60.yaml" for e in entries)
    assert any(e.get("field") == "device" and e.get("device") == "Robot" for e in entries)
    assert any(e.get("step") == 53 and e.get("field") == "stable_ms" for e in entries)
    assert any(e.get("step") == 53 and e.get("field") == "timeout_ms" for e in entries)
    assert any(e.get("step") == 53 and e.get("field") == "then" for e in entries)

    two = build.compile_workspace(Workspace.from_files(_two_station_files()))
    two_map = json.loads(two["files"]["generated/source-map.json"])["entries"]
    assert any(
        e["scl_file"] == "generated/scl/34_U2Em1_ST02_CallEquipment.scl"
        and e.get("field") == "links"
        and e.get("link_id") == "Ready"
        and e["yaml_file"] == "cell.yaml"
        for e in two_map
    )


def test_structured_diagnostics_on_errors(tmp_path: Path) -> None:
    # 1. Port type mismatch on link
    bad_type = _two_station_files(
        st02_ports={
            "ReadyIn": {"direction": "in", "type": "Int"},
            "Ack": {"direction": "out", "type": "Bool"},
        },
        st02_steps=[
            {"step": 0, "when": [{"if": "Port.ReadyIn = 1", "goto": 10}]},
            {"step": 10, "do": [{"set": "Port.Ack", "value": True}], "next": 20},
            {"step": 20, "wait": "Port.ReadyIn = 0", "next": 30},
            {"step": 30, "do": [{"set": "Port.Ack", "value": False}], "next": 0},
        ],
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(bad_type)
    diag = exc_info.value.diagnostics[0]
    assert diag["code"] == "port_type_mismatch"
    assert diag["link_id"] == "Ready"
    assert diag["station"] == "ST02"
    assert diag["port"] == "ReadyIn"

    # 2. Dangling ref on link
    dangling = _two_station_files(
        links={
            "Ready": {"source": "ST01.Ready", "target": "ST02.NoSuchPort", "relation": "工件交接", "role": "request"},
            "Ack": {"source": "ST02.Ack", "target": "ST01.AckIn", "relation": "工件交接", "role": "ack"},
        }
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(dangling)
    assert exc_info.value.diagnostics[0]["code"] == "dangling_ref"
    assert exc_info.value.diagnostics[0]["link_id"] == "Ready"
    assert exc_info.value.diagnostics[0]["port"] == "NoSuchPort"

    # 3. Illegal write to input port + step diagnostic
    illegal_write = _two_station_files(
        st02_steps=[
            {"step": 0, "when": [{"if": "Port.ReadyIn", "goto": 10}]},
            {"step": 10, "do": [{"set": "Port.ReadyIn", "value": False}, {"set": "Port.Ack", "value": True}], "next": 20},
            {"step": 20, "wait": "NOT Port.ReadyIn", "next": 30},
            {"step": 30, "do": [{"set": "Port.Ack", "value": False}], "next": 0},
        ]
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(illegal_write)
    d = exc_info.value.diagnostics[0]
    assert d["code"] == "illegal_write"
    assert d["station"] == "ST02"
    assert d["step"] == 10
    assert d["port"] == "ReadyIn"

    # 4. Assignment RHS/LHS type mismatch & non-Bool wait
    rhs_mismatch = _two_station_files(
        st01_steps=[
            {"step": 0, "when": [{"if": "Host.Start", "goto": 10}]},
            {"step": 10, "do": [{"set": "Port.Ready", "value": 123}], "next": 20},
            {"step": 20, "wait": "Port.AckIn", "next": 30},
            {"step": 30, "do": [{"set": "Port.Ready", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
        ]
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(rhs_mismatch)
    assert exc_info.value.diagnostics[0]["code"] == "type_mismatch"
    assert exc_info.value.diagnostics[0]["step"] == 10

    non_bool_wait = _two_station_files(
        st01_steps=[
            {"step": 0, "when": [{"if": "Host.Start", "goto": 10}]},
            {"step": 10, "do": [{"set": "Port.Ready", "value": True}], "next": 20},
            {"step": 20, "wait": "Host.JobNo", "next": 30},
            {"step": 30, "do": [{"set": "Port.Ready", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
        ]
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(non_bool_wait)
    assert exc_info.value.diagnostics[0]["code"] == "type_mismatch"
    assert exc_info.value.diagnostics[0]["step"] == 20

    # 5. Unreachable step diagnostic
    root = _copy(tmp_path)
    _edit_station(
        root,
        "  # ============ 取消 ============",
        "  - { step: 777, name: 孤立步骤, next: 0 }\n\n  # ============ 取消 ============",
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace(root)
    assert exc_info.value.diagnostics[0]["code"] == "unreachable_step"
    assert exc_info.value.diagnostics[0]["step"] == 777

    # 6. @DB.Member multi-writer conflict across stations
    multi_db = _two_station_files(
        st01_devices={"R1": {"driver": "robot_job", "io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"}}},
        st02_devices={"R2": {"driver": "robot_job", "io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"}}},
    )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(multi_db)
    assert exc_info.value.diagnostics[0]["code"] == "multi_writer"
    assert exc_info.value.diagnostics[0]["port"] == "@DB_Robot.Cmd"

    # 7. Guard call without return_
    guard_no_ret = _two_station_files(
        st01_guards=[{"if": "Host.Cancel", "call": "ABORT"}],
    )
    # Add ABORT sequence to ST01
    st01_data = yaml.safe_load(guard_no_ret["stations/ST01.yaml"])
    st01_data["sequences"] = {"ABORT": 40}
    st01_data["steps"].append({"step": 40, "return": True})
    guard_no_ret["stations/ST01.yaml"] = yaml.safe_dump(st01_data, allow_unicode=True, sort_keys=False)
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(guard_no_ret)
    assert exc_info.value.diagnostics[0]["code"] == "guard_call_missing_return"


@pytest.mark.parametrize("case", ["drop_before_ack", "missing_ack_low", "ack_reset_before_req_low"])
def test_handshake_behavioral_invariants_reject_violations(case: str) -> None:
    if case == "drop_before_ack":
        files = _two_station_files(
            st01_steps=[
                {"step": 0, "when": [{"if": "Host.Start", "goto": 10}]},
                {"step": 10, "do": [{"set": "Port.Ready", "value": True}], "next": 30},
                {"step": 30, "do": [{"set": "Port.Ready", "value": False}], "wait": "NOT Port.AckIn", "next": 0},
            ]
        )
    elif case == "missing_ack_low":
        files = _two_station_files(
            st01_steps=[
                {"step": 0, "when": [{"if": "Host.Start", "goto": 10}]},
                {"step": 10, "do": [{"set": "Port.Ready", "value": True}], "next": 20},
                {"step": 20, "wait": "Port.AckIn", "next": 30},
                {"step": 30, "do": [{"set": "Port.Ready", "value": False}], "next": 0},
            ]
        )
    else:
        files = _two_station_files(
            st02_steps=[
                {"step": 0, "when": [{"if": "Port.ReadyIn", "goto": 10}]},
                {"step": 10, "do": [{"set": "Port.Ack", "value": True}], "next": 30},
                {"step": 30, "do": [{"set": "Port.Ack", "value": False}], "next": 0},
            ]
        )
    with pytest.raises(SpecError) as exc_info:
        Workspace.from_files(files)
    assert exc_info.value.diagnostics[0]["code"] == "handshake_violation"
