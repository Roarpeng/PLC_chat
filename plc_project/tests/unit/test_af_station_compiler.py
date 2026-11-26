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


def test_block_order_respects_dependencies(workspace: Workspace) -> None:
    blocks = compile_workspace(workspace).blocks
    assert blocks[:3] == ["UDT_RobotCmd", "UDT_RobotSts", "UDT_AF_Alarm"]
    assert blocks.index("FB_AF_Actuator2Pos") < blocks.index("FB_AF_Dock")
    assert blocks.index("FB_AF_Dock") < blocks.index("FB_ST60_Auto")
    assert blocks.index("FB_ST60_Auto") < blocks.index("DB_ST60_Data") < blocks.index("FB_AF_Main")
    assert blocks[-1] == "DB_AF_OPC_Diag"
    assert len(blocks) == len(set(blocks))


def test_every_output_signal_is_written_exactly_once(workspace: Workspace) -> None:
    """A driver-driven signal that also got a station-level output would be overwritten with FALSE."""
    main = compile_workspace(workspace).files["generated/scl/30_FB_AF_Main.scl"]
    writes: dict[str, int] = {}
    for line in main.splitlines():
        if line.strip().startswith('"DB_ST60_IO".Out.'):
            name = line.strip().split(".Out.")[1].split(" ")[0]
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
    text = compile_workspace(workspace).files["generated/scl/10_FB_ST60_Auto.scl"]
    for needle in (
        "CASE #stat_iStep OF", "#stat_Alarm(i_bRaise", "#stat_Req(i_bNew", "FOR #tmp_i := 1 TO 3 DO",
        "#stat_iRet[#stat_iRetSp] := 30;", "#o_s_EE_Trigger :=", 'stat_Robot : "FB_AF_RobotJob";',
        'i_Robot_i_Sts : "UDT_RobotSts"', "#o_x_FaultStation := #stat_Alarm.o_First.Station;",
    ):
        assert needle in text, needle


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
    assert '"FB_ST60_Auto"' in reported and '"DB_AF_OPC_Diag"' in reported
