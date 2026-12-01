"""Automation Framework structure checks on the generated project.

发射器按 AF 的结构生成，这里反过来只看生成出来的文本，核对结构有没有被改坏。
每次编译都跑，有一条不过就不出产物。
"""
from __future__ import annotations

import re
from typing import Any
from xml.etree import ElementTree

from .scope import (
    CENTRAL_DB,
    CENTRAL_FB,
    DATA_DB,
    HMI_DB,
    IO_DB,
    IO_FC,
    MANAGER_BLOCK,
    MODE_MANUAL,
    UNITS_DB,
    Names,
)

RULES = {
    "AF-01": "数据单向流动：一个 EM 的块只能引用自己的 ControlNodes，EM 以外的块不引用任何 ControlNodes",
    "AF-02": "Sequence 只发命令：不出现 IO 地址、IO 映像、驱动实例和驱动块",
    "AF-03": "手动模式：CM 的命令在 CallEquipment 里按 Unit 的模式切到 HMI 接口",
    "AF-04": "OB 齐全，编号符合 ueet 规则",
    "AF-05": "生成的程序不包含也不改动安全程序",
    "AF-06": "Sequence 只读写本 EM 的 ControlNodes，报警块只读",
    "AF-07": "每个 Unit、EM 的块齐全",
    "AF-08": "CallEquipment 的顺序：模式状态、传感器类 CM、许可、Sequence、手动、执行器类 CM、报警、上报",
    "AF-09": "模式与状态只由 AF_UnitModeStateManager 给出，只在 CallUnit 里写进 Units",
    "AF-10": "EM 不写 Units 和 Unit 的 HMI 接口，Unit 不碰 EM 的 ControlNodes",
}

_WRITE = re.compile(r'^\s*"(?P<db>[^"]+)"(?P<path>(?:\.[A-Za-z_]\w*(?:\[[^\]]*\])?)+)\s*:=\s*(?P<value>.*)$')
_OUT_PARAM = re.compile(r'=>\s*"(?P<db>[^"]+)"(?P<path>(?:\.[A-Za-z_]\w*(?:\[[^\]]*\])?)*)')
_QUOTED = re.compile(r'"([^"]+)"')
_SECTION = re.compile(r"^// ===== (\d+)\. ")


def _body(text: str) -> list[str]:
    """Statements of the first logic block in a source file, comments at the end of a line removed."""
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == "BEGIN"), None)
    if start is None:
        return []
    out: list[str] = []
    for line in lines[start + 1:]:
        stripped = line.strip()
        if stripped.startswith("END_FUNCTION"):
            break
        out.append(stripped)
    return out


def _code(line: str) -> str:
    return "" if line.startswith("//") else line


def _writes(body: list[str]) -> list[tuple[str, str, str]]:
    """``(data block, member path, assigned value)`` of every write to a global data block."""
    found: list[tuple[str, str, str]] = []
    for line in map(_code, body):
        match = _WRITE.match(line)
        if match:
            found.append((match["db"], match["path"], match["value"].rstrip(";").strip()))
        found += [(item["db"], item["path"], "") for item in _OUT_PARAM.finditer(line)]
    return found


def _refs(body: list[str]) -> set[str]:
    return {name for line in map(_code, body) for name in _QUOTED.findall(line)}


def _sections(body: list[str]) -> list[tuple[int, list[str]]]:
    sections: list[tuple[int, list[str]]] = []
    for line in body:
        match = _SECTION.match(line)
        if match:
            sections.append((int(match[1]), []))
        elif sections:
            sections[-1][1].append(line)
    return sections


def lint(files: dict[str, str], blocks: list[str], units: list[dict[str, Any]], obs: list[dict[str, Any]],
         drivers: list[str]) -> list[dict[str, str]]:
    """Returns the violations, an empty list when the project keeps to the structure."""
    findings: list[dict[str, str]] = []

    def fail(rule: str, where: str, message: str) -> None:
        findings.append({"rule": rule, "where": where, "message": message})

    scl = {name: text for name, text in files.items() if "/scl/" in name}
    bodies = {name: _body(text) for name, text in scl.items()}
    owner_em: dict[str, dict[str, Any]] = {}
    owner_unit: dict[str, dict[str, Any]] = {}
    for unit in units:
        for name in scl:
            stem = name.rsplit("/", 1)[-1]
            if f"_{unit['em']}_" in stem:
                owner_em[name] = unit
            elif f"_{unit['unit']}_" in stem:
                owner_unit[name] = unit

    # AF-01、AF-10：谁能碰谁
    for name, body in bodies.items():
        nodes = {ref for ref in _refs(body) if ref.endswith("_ControlNodes")}
        own = {owner_em[name]["control_nodes"]} if name in owner_em else set()
        if nodes - own:
            rule = "AF-10" if name in owner_unit else "AF-01"
            fail(rule, name, f"引用了不属于自己的 ControlNodes: {sorted(nodes - own)}")
        if name in owner_em:
            for db, path, _ in _writes(body):
                if db in (UNITS_DB, HMI_DB):
                    fail("AF-10", name, f'EM 的块写了 "{db}"{path}')

    all_blocks = set(blocks)
    for required in (DATA_DB, UNITS_DB, HMI_DB, IO_DB, IO_FC, MANAGER_BLOCK, CENTRAL_FB, CENTRAL_DB):
        if required not in all_blocks:
            fail("AF-07", required, "缺少这个块")
    if any("safety" in block.lower() for block in blocks):
        fail("AF-05", "blocks", "生成的块里出现了安全程序的块")

    manager_users = [name for name, text in scl.items() if f'"{MANAGER_BLOCK}"' in text and "_lib_" not in name]
    for unit in units:
        names = Names(unit["station"], unit["index"])
        sequence = bodies.get(unit["sequence_file"], [])
        equipment = bodies.get(unit["call_equipment_file"], [])
        call_unit = bodies.get(unit["call_unit_file"], [])

        # AF-07
        required = [
            names.unit_config, names.unit_alarms, names.ems_db, names.call_unit, names.call_unit_db,
            names.control_nodes, names.em_config, names.hmi, names.collect_alarms, names.step_to_string,
            names.sequence, names.sequence_db, names.call_equipment, names.call_equipment_db,
        ]
        if unit["has_alarms"]:
            required.append(names.em_alarms)
        for block in required:
            if block not in all_blocks:
                fail("AF-07", block, "缺少这个块")

        # AF-02、AF-06
        allowed = {names.control_nodes, names.em_alarms}
        extra = _refs(sequence) - allowed
        if extra:
            rule = "AF-02" if extra & ({IO_DB} | set(drivers)) else "AF-06"
            fail(rule, names.sequence, f"Sequence 引用了 {sorted(extra)}")
        for line in map(_code, sequence):
            if "#inst" in line or re.search(r"%[IQM][\dXBWD]", line):
                fail("AF-02", names.sequence, f"Sequence 里出现了驱动实例或 IO 地址: {line}")
            if line.startswith(f'"{names.em_alarms}"('):
                fail("AF-06", names.sequence, "Sequence 里调用了报警块")
        for db, path, _ in _writes(sequence):
            if db != names.control_nodes:
                fail("AF-06", names.sequence, f'Sequence 写了 "{db}"{path}')
            elif ".status" in path:
                fail("AF-06", names.sequence, f'Sequence 写了 CM 的状态 "{db}"{path}')

        # AF-03
        hmi_text = scl.get(f"generated/scl/30_{names.em}_HmiInterface.scl", "")
        has_commands = any(line.strip().endswith("Struct") and not line.strip().startswith("status ")
                           for line in hmi_text.splitlines())
        has_branch = f"IF (#tmp_iMode = {MODE_MANUAL}) THEN" in equipment
        if has_commands and not has_branch:
            fail("AF-03", names.call_equipment, "CM 有命令，但 CallEquipment 没有手动模式的分支")

        # AF-08
        sections = _sections(equipment)
        if [number for number, _ in sections] != list(range(1, 9)):
            fail("AF-08", names.call_equipment, f"分节应当是 1 到 8，现在是 {[number for number, _ in sections]}")
        for number, lines in sections:
            for line in map(_code, lines):
                if line.startswith("#inst") and line.rstrip().endswith("(") and number not in (2, 6):
                    fail("AF-08", names.call_equipment, f"第 {number} 节里调用了 CM: {line}")
                if line.startswith(f'"{names.sequence_db}"(') and number != 4:
                    fail("AF-08", names.call_equipment, f"Sequence 在第 {number} 节被调用")
                if line.startswith(f'"{names.collect_alarms}"(') and number != 7:
                    fail("AF-08", names.call_equipment, f"报警收集在第 {number} 节被调用")
            for db, path, _ in _writes(lines):
                if db == IO_DB and path.startswith(".Out.") and number != 6:
                    fail("AF-08", names.call_equipment, f'第 {number} 节写了输出 "{db}"{path}')
                if db == names.ems_db and number != 8:
                    fail("AF-08", names.call_equipment, f'第 {number} 节写了上报接口 "{db}"{path}')
        called = [line for line in map(_code, equipment) if line.startswith(f'"{names.sequence_db}"(')]
        if len(called) != 1:
            fail("AF-08", names.call_equipment, f"Sequence 应当被调用一次，现在是 {len(called)} 次")

        # AF-09
        for name, body in bodies.items():
            for db, path, value in _writes(body):
                if db != UNITS_DB or not path.startswith(f".{names.unit}."):
                    continue
                member = path.rsplit(".", 1)[-1]
                if name != unit["call_unit_file"]:
                    fail("AF-09", name, f'只有 {names.call_unit} 可以写 "{db}"{path}')
                elif member in ("unitMode", "unitState") and value != f"#instManager.o_i{member.removeprefix('unit')}":
                    fail("AF-09", names.call_unit, f'"{db}"{path} 必须直接取自模式状态管理块，现在是 {value}')
        written = {path.rsplit(".", 1)[-1] for db, path, _ in _writes(call_unit) if db == UNITS_DB}
        if not {"unitMode", "unitState"} <= written:
            fail("AF-09", names.call_unit, "CallUnit 没有把模式和状态写进 Units")
        if unit["call_unit_file"] not in manager_users:
            fail("AF-09", names.call_unit, f"CallUnit 没有使用 {MANAGER_BLOCK}")
        for db, path, _ in _writes(call_unit):
            if db == names.ems_db:
                fail("AF-10", names.call_unit, f'Unit 写了 EM 的上报接口 "{db}"{path}')

    for name in manager_users:
        if name not in {unit["call_unit_file"] for unit in units}:
            fail("AF-09", name, f"只有 CallUnit 可以使用 {MANAGER_BLOCK}")

    # AF-04
    by_name = {ob["name"]: ob for ob in obs}
    # 编号规则在这里再写一遍，不用发射器的函数：中央 Main 1 / Startup 100，Unit u000 / u001，EM1 u010 / u011
    expected: dict[str, int] = {"Main": 1, "Startup": 100}
    for unit in units:
        base = unit["index"] * 1000
        expected |= {
            f"{unit['unit']}_Startup": base, f"{unit['unit']}_Main": base + 1,
            f"{unit['em']}_Startup": base + 10, f"{unit['em']}_Main": base + 11,
        }
    for name, number in expected.items():
        ob = by_name.get(name)
        if ob is None:
            fail("AF-04", name, f"缺少 OB{number}")
            continue
        text = files.get(ob.get("file", ""), "")
        try:
            ElementTree.fromstring(text.encode("utf-8"))
        except ElementTree.ParseError as exc:
            fail("AF-04", name, f"OB 的 XML 不合法，TIA 导不进去: {exc}")
            continue
        if ob["number"] != number or f"<Number>{number}</Number>" not in text or f"<Name>{name}</Name>" not in text:
            fail("AF-04", name, f"OB 编号应当是 {number}")
    for name in sorted(set(by_name) - set(expected)):
        fail("AF-04", name, "多出来的 OB")
    numbers = [ob["number"] for ob in obs]
    if len(numbers) != len(set(numbers)):
        fail("AF-04", "obs", f"OB 编号重复: {sorted(numbers)}")
    return findings
