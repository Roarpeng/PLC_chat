"""Automation Framework structure checks on the generated project.

发射器按 AF 的结构生成，这里反过来只看生成出来的文本，核对结构有没有被改坏。
每次编译都跑，有一条不过就不出产物。
"""
from __future__ import annotations

import re
from typing import Any
from xml.etree import ElementTree

from .scope import (
    ALLOCATION_DB,
    CENTRAL_DB,
    CENTRAL_FB,
    CENTRAL_INIT_FC,
    DATA_DB,
    HMI_DB,
    IO_DB,
    IO_FC,
    MANAGER_BLOCK,
    MODE_MANUAL,
    SAFETY_IN_DB,
    SAFETY_OUT_DB,
    UNITS_DB,
    Names,
)

RULES = {
    "AF-01": "数据单向流动：一个 EM 的块只能引用自己的 ControlNodes，EM 以外的块不引用任何 ControlNodes",
    "AF-02": "Sequence 只发命令：不出现 IO 地址、IO 映像、驱动实例和驱动块",
    "AF-03": "手动模式：CM 的命令在 CallEquipment 里按 Unit 的模式切到 HMI 接口",
    "AF-04": "OB 齐全，编号符合 AF V3.0 [uu][ee][t] 规则（且不超过 32767）",
    "AF-05": "生成的程序不包含也不改动安全程序",
    "AF-06": "Sequence 只读写本 EM 的 ControlNodes，报警块只读",
    "AF-07": "每个 Unit、EM 及全局/中央块齐全",
    "AF-08": "CallEquipment 的顺序：模式状态、传感器类 CM、许可、Sequence、手动、执行器类 CM、报警、上报",
    "AF-09": "模式与状态只由 AF_UnitModeStateManager 给出，只在 CallUnit 里写进 Units",
    "AF-10": "EM 不写 Units 和 Unit 的 HMI 接口，Unit 不碰 EM 的 ControlNodes",
    "AF-11": "物理地址 %I/%Q 只允许出现在 Global 的 IoMapping 中，其余块只通过 IoImage 读写",
    "AF-12": "所有 Startup OB 必须实质调用对应层级的 Init 初始化函数，不允许空壳",
    "AF-13": "同 Unit 内多个 EM 之间保持完全隔离，不得跨 EM 访问 ControlNodes、Alarms 或 Sequence_DB",
    "AF-14": "所有非 UDT 程序块和 OB 必须归属于 AF V3.0 标准目录分组（00_Global / 01_CentralFunctions / 02_Units / 99_Library）",
    "AF-15": "存在共享 EM 时必须生成 Global Allocation 仲裁数据块",
    "AF-16": "安全边界隔离：标准程序禁止写入 DataFromSafety，仅可读取",
    "AF-17": "逻辑节点纯净性：role=process 调度节点禁止写物理输出或实例化底层现场设备驱动",
    "AF-18": "物理设备唯一标识：所有声明的设备编号（device_id）必须在全单元内保持唯一",
}

_PHYSICAL_FIELD_BLOCKS = frozenset({
    "FB_AF_Actuator2Pos",
    "FB_AF_Valve1Sol",
    "FB_AF_Motor",
    "FB_AF_ServoAxis",
    "FB_AF_Dock",
    "FB_AF_DigitalSensor",
    "FB_AF_AnalogIn",
    "FB_AF_ProcessDevice",
    "FB_AF_ToolId",
    "FB_AF_BatteryMon",
    "FB_AF_PidLoop",
    "FB_AF_MotionMultiAxis",
})

_RAW_IO_ADDR = re.compile(r"%[IQ][BWD]?\d+(?:\.\d+)?")
_TYPE_DECL = re.compile(r'^\s*TYPE\s+"([^"]+)"', re.MULTILINE)

_WRITE = re.compile(r'(?<![A-Za-z0-9_])"(?P<db>[^"]+)"(?P<path>(?:\.[A-Za-z_]\w*(?:\[[^\]]*\])?)*)\s*:=\s*(?P<value>[^;]*)')
_OUT_PARAM = re.compile(r'=>\s*"(?P<db>[^"]+)"(?P<path>(?:\.[A-Za-z_]\w*(?:\[[^\]]*\])?)*)')
_QUOTED = re.compile(r'"([^"]+)"')
_SECTION = re.compile(r"^// ===== (\d+)\. ")
_END_BLOCK_RE = re.compile(r"^\s*END_(?:FUNCTION_BLOCK|FUNCTION|ORGANIZATION_BLOCK|DATA_BLOCK)\b")
_BLOCK_HDR_RE = re.compile(r'^\s*(?:FUNCTION_BLOCK|FUNCTION)\s+"?([A-Za-z_]\w*)"?')
_VAR_DECL_RE = re.compile(r'^\s*([A-Za-z_]\w*)\s*:\s*"?([A-Za-z_]\w*)"?')
_CALL_PIN_DB_RE = re.compile(r'(?P<pin>[A-Za-z_]\w*)\s*:=\s*"(?P<db>[^"]+)"(?P<path>(?:\.[A-Za-z_]\w*(?:\[[^\]]*\])?)*)')
_CALL_HEADER_RE = re.compile(r'(?:#(?P<inst>[A-Za-z_]\w*)|"(?P<blk>[^"]+)")\s*\(')


def _strip_block_comments(text: str) -> str:
    """Strip (* ... *) comments while preserving newlines and string literals."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_sq = False
    in_dq = False
    depth = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if depth > 0:
            if ch == "(" and nxt == "*":
                depth += 1
                i += 2
                continue
            if ch == "*" and nxt == ")":
                depth -= 1
                out.append(" ")
                i += 2
                continue
            if ch == "\n":
                out.append("\n")
            i += 1
            continue
        if in_sq:
            out.append(ch)
            if ch == "$" and nxt:
                out.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            out.append(ch)
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "(" and nxt == "*":
            depth = 1
            i += 2
            continue
        if ch == "'":
            in_sq = True
        elif ch == '"':
            in_dq = True
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_line_comment(line: str) -> str:
    """Strip // ... comments outside SCL string/quoted identifiers."""
    in_sq = False
    in_dq = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        nxt = line[i + 1] if i + 1 < n else ""
        if in_sq:
            if ch == "$" and nxt:
                i += 2
                continue
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == '"':
                in_dq = False
            i += 1
            continue
        if ch == "'":
            in_sq = True
        elif ch == '"':
            in_dq = True
        elif ch == "/" and nxt == "/":
            return line[:i]
        i += 1
    return line


def _body(text: str) -> list[str]:
    """Statements of every logic block in a source file, preserving section headers."""
    cleaned = _strip_block_comments(text)
    out: list[str] = []
    in_block = False
    for line in cleaned.splitlines():
        stripped = line.strip()
        if not in_block:
            if stripped == "BEGIN":
                in_block = True
            continue
        if _END_BLOCK_RE.match(stripped):
            in_block = False
            continue
        out.append(stripped)
    return out


def _code(line: str) -> str:
    return _strip_line_comment(line).strip()


def _collect_inout_metadata(scl: dict[str, str]) -> tuple[dict[str, set[str]], dict[str, dict[str, str]]]:
    """Collect declared VAR_IN_OUT parameter names per block and instance variable types per file."""
    inout_by_block: dict[str, set[str]] = {}
    inst_types_by_file: dict[str, dict[str, str]] = {}
    for fname, text in scl.items():
        cleaned = _strip_block_comments(text)
        cur_block = ""
        section = ""
        file_insts: dict[str, str] = {}
        for raw_line in cleaned.splitlines():
            line = _strip_line_comment(raw_line).strip()
            if not line:
                continue
            m_blk = _BLOCK_HDR_RE.match(line)
            if m_blk:
                cur_block = m_blk.group(1)
                section = ""
                continue
            if _END_BLOCK_RE.match(line):
                cur_block = ""
                section = ""
                continue
            if line == "BEGIN":
                section = ""
                continue
            if line.startswith("VAR_IN_OUT"):
                section = "VAR_IN_OUT"
                continue
            if line.startswith("VAR"):
                section = "VAR"
                continue
            if line == "END_VAR":
                section = ""
                continue
            if section in ("VAR_IN_OUT", "VAR"):
                m_var = _VAR_DECL_RE.match(line)
                if m_var:
                    vname, vtype = m_var.group(1), m_var.group(2)
                    if section == "VAR_IN_OUT" and cur_block:
                        inout_by_block.setdefault(cur_block, set()).add(vname)
                    elif section == "VAR":
                        file_insts[vname] = vtype
        inst_types_by_file[fname] = file_insts
    return inout_by_block, inst_types_by_file


def _writes(body: list[str]) -> list[tuple[str, str, str]]:
    """``(data block, member path, assigned value)`` of every write to a global data block."""
    found: list[tuple[str, str, str]] = []
    for line in map(_code, body):
        if not line:
            continue
        for match in _WRITE.finditer(line):
            found.append((match["db"], match["path"], match["value"].strip()))
        found += [(item["db"], item["path"], "") for item in _OUT_PARAM.finditer(line)]
    return found


def _safety_inout_writes(
    body: list[str],
    inout_by_block: dict[str, set[str]],
    file_insts: dict[str, str],
) -> list[tuple[str, str]]:
    """Detect VAR_IN_OUT call bindings passing DataFromSafety by reference."""
    found: list[tuple[str, str]] = []
    for line in map(_code, body):
        if SAFETY_IN_DB not in line or ":=" not in line:
            continue
        m_hdr = _CALL_HEADER_RE.search(line)
        callee_blk = ""
        if m_hdr:
            if m_hdr.group("inst"):
                callee_blk = file_insts.get(m_hdr.group("inst"), "")
            elif m_hdr.group("blk"):
                callee_blk = m_hdr.group("blk")
        declared_inouts = inout_by_block.get(callee_blk, set()) if callee_blk else set()
        for m in _CALL_PIN_DB_RE.finditer(line):
            if m.group("db") != SAFETY_IN_DB:
                continue
            pin = m.group("pin")
            if pin in declared_inouts or pin.lower().startswith(("io_", "iq_")):
                found.append((pin, m.group("path")))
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


def lint(
    files: dict[str, str],
    blocks: list[str],
    units: list[dict[str, Any]],
    obs: list[dict[str, Any]],
    drivers: list[str],
    *,
    block_groups: dict[str, str] | None = None,
) -> list[dict[str, str]]:
    """Returns the violations, an empty list when the project keeps to the AF V3.0 structure."""
    findings: list[dict[str, str]] = []

    def fail(rule: str, where: str, message: str) -> None:
        findings.append({"rule": rule, "where": where, "message": message})

    def unit_names(unit: dict[str, Any]) -> Names:
        return Names(
            unit["station"],
            int(unit["index"]),
            unit_id=str(unit.get("unit_id") or ""),
            em_index=int(unit["em_index"]) if unit.get("em_index") is not None else 1,
        )

    scl = {name: text for name, text in files.items() if "/scl/" in name}
    bodies = {name: _body(text) for name, text in scl.items()}
    inout_by_block, inst_types_by_file = _collect_inout_metadata(scl)
    owner_em: dict[str, dict[str, Any]] = {}
    owner_unit: dict[str, dict[str, Any]] = {}
    for unit in units:
        for name in scl:
            stem = name.rsplit("/", 1)[-1]
            if f"_{unit['em']}_" in stem:
                owner_em[name] = unit
            elif f"_{unit['unit']}_" in stem:
                owner_unit[name] = unit

    # AF-01、AF-10、AF-13、AF-16：谁能碰谁
    all_em_control_nodes = {u["control_nodes"] for u in units}
    all_em_alarms = {unit_names(u).em_alarms for u in units}
    all_em_seq_dbs = {unit_names(u).sequence_db for u in units}
    for name, body in bodies.items():
        refs = _refs(body)
        nodes = {ref for ref in refs if ref.endswith("_ControlNodes")}
        own = {owner_em[name]["control_nodes"]} if name in owner_em else set()
        if nodes - own:
            if name in owner_em and (nodes - own) <= all_em_control_nodes:
                fail("AF-13", name, f"跨 EM 引用了其它 EM 的 ControlNodes: {sorted(nodes - own)}")
            else:
                rule = "AF-10" if name in owner_unit else "AF-01"
                fail(rule, name, f"引用了不属于自己的 ControlNodes: {sorted(nodes - own)}")
        if name in owner_em:
            unames = unit_names(owner_em[name])
            foreign_alarms = (refs & all_em_alarms) - {unames.em_alarms}
            foreign_seqs = (refs & all_em_seq_dbs) - {unames.sequence_db}
            if foreign_alarms or foreign_seqs:
                fail("AF-13", name, f"跨 EM 引用了其它 EM 的块: {sorted(foreign_alarms | foreign_seqs)}")
            for db, path, _ in _writes(body):
                if db in (UNITS_DB, HMI_DB):
                    fail("AF-10", name, f'EM 的块写了 "{db}"{path}')
        # AF-11: 物理地址只能出现在 IoMapping
        if not name.endswith(f"_{IO_FC}.scl"):
            for line in map(_code, body):
                if _RAW_IO_ADDR.search(line):
                    fail("AF-11", name, f"非 IoMapping 块出现了物理 IO 地址: {line}")
        # AF-16: 禁止写 DataFromSafety（含内联赋值与 VAR_IN_OUT 引用传递）
        for db, path, _ in _writes(body):
            if db == SAFETY_IN_DB:
                fail("AF-16", name, f'标准程序写了安全输入块 "{db}"{path}')
        for pin, path in _safety_inout_writes(body, inout_by_block, inst_types_by_file.get(name, {})):
            fail("AF-16", name, f'标准程序通过 VAR_IN_OUT 参数 {pin} 传入安全输入块 "{SAFETY_IN_DB}"{path}')

    all_blocks = set(blocks)
    for required in (DATA_DB, UNITS_DB, HMI_DB, IO_DB, IO_FC, MANAGER_BLOCK, CENTRAL_FB, CENTRAL_DB, CENTRAL_INIT_FC):
        if required not in all_blocks:
            fail("AF-07", required, "缺少这个块")
    if any("safety" in block.lower() and block not in {SAFETY_IN_DB, SAFETY_OUT_DB} for block in blocks):
        fail("AF-05", "blocks", "生成的块里出现了安全程序的块")
    if any(unit.get("shared") for unit in units) and ALLOCATION_DB not in all_blocks:
        fail("AF-15", ALLOCATION_DB, "存在共享 EM，但缺少 Allocation 仲裁数据块")

    manager_users = [name for name, text in scl.items() if f'"{MANAGER_BLOCK}"' in text and "_lib_" not in name]
    checked_units: set[str] = set()
    for unit in units:
        names = unit_names(unit)
        sequence = bodies.get(unit["sequence_file"], [])
        equipment = bodies.get(unit["call_equipment_file"], [])
        call_unit = bodies.get(unit["call_unit_file"], [])

        # AF-07
        required = [
            names.unit_config, names.unit_alarms, names.ems_db, names.unit_init, names.call_unit, names.call_unit_db,
            names.control_nodes, names.em_config, names.hmi, names.collect_alarms, names.step_to_string,
            names.em_init, names.sequence, names.sequence_db, names.call_equipment, names.call_equipment_db,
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
        if unit["unit"] not in checked_units:
            checked_units.add(unit["unit"])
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

    # AF-04、AF-12: AF V3.0 [uu][ee][t] 编号 + Startup OB 非空调用
    by_name = {ob["name"]: ob for ob in obs}
    expected: dict[str, int] = {"Main": 1, "Startup": 100}
    optional_prodiag: dict[str, int] = {"CentralFunctions_ProDiag": 250, "ProDiag": 250, "Safety_ProDiag": 251}
    for unit in units:
        unames = unit_names(unit)
        uu = unames.index + 10
        ee = unames.em_index
        expected[f"{unames.unit}_Startup"] = uu * 1000 + 2
        expected[f"{unames.unit}_Main"] = uu * 1000 + 3
        expected[f"{unames.em}_Startup"] = uu * 1000 + ee * 10 + 6
        expected[f"{unames.em}_Main"] = uu * 1000 + ee * 10 + 7
        optional_prodiag[f"{unames.unit}_ProDiag"] = uu * 1000 + 4
        optional_prodiag[f"{unames.em}_ProDiag"] = uu * 1000 + ee * 10 + 8

    def _validate_ob_xml(ob: dict[str, Any], expected_num: int | None = None) -> None:
        text = files.get(ob.get("file", ""), "")
        try:
            ElementTree.fromstring(text.encode("utf-8"))
        except ElementTree.ParseError as exc:
            fail("AF-04", ob["name"], f"OB 的 XML 不合法，TIA 导不进去: {exc}")
            return
        num = ob["number"]
        if num <= 0 or num > 32767 or (expected_num is not None and num != expected_num) or f"<Number>{num}</Number>" not in text or f"<Name>{ob['name']}</Name>" not in text:
            exp_desc = f"应当是 {expected_num}" if expected_num is not None else "应在 1..32767 范围内"
            fail("AF-04", ob["name"], f"OB 编号{exp_desc}（当前 {num}）")

    for name, number in expected.items():
        ob = by_name.get(name)
        if ob is None:
            fail("AF-04", name, f"缺少 OB{number}")
            continue
        _validate_ob_xml(ob, number)
        text = files.get(ob.get("file", ""), "")
        if ob.get("type") == "Startup" and "<Call " not in text:
            fail("AF-12", name, "Startup OB 未调用初始化块")
    for name in sorted(set(by_name) - set(expected)):
        ob = by_name[name]
        ob_type = str(ob.get("type") or "")
        if name in optional_prodiag:
            _validate_ob_xml(ob, optional_prodiag[name])
        elif ob_type in {"CyclicInterrupt", "Cyclic", "TimeOfDayInterrupt", "ProDiag"}:
            _validate_ob_xml(ob, None)
        else:
            fail("AF-04", name, "多出来的 OB")
    numbers = [ob["number"] for ob in obs]
    if len(numbers) != len(set(numbers)):
        fail("AF-04", "obs", f"OB 编号重复: {sorted(numbers)}")

    # AF-17、AF-18: 逻辑调度节点纯净性 & 设备唯一物理标识
    seen_device_ids: dict[str, str] = {}
    for unit in units:
        names = unit_names(unit)
        equipment = bodies.get(unit["call_equipment_file"], [])
        if unit.get("role") == "process":
            for db, path, _ in _writes(equipment):
                if db == IO_DB and path.startswith(".Out."):
                    fail("AF-17", names.call_equipment, f'调度工站禁止写物理输出 "{db}"{path}')
            for line in map(_code, equipment):
                for phys_blk in _PHYSICAL_FIELD_BLOCKS:
                    if f'"{phys_blk}"' in line:
                        fail("AF-17", names.call_equipment, f"调度工站禁止实例化底层现场设备驱动 {phys_blk}")
        for dev in unit.get("devices") or []:
            for inst in dev.get("instances") or []:
                dev_id = str(inst.get("device_id") or "").strip()
                if not dev_id:
                    continue
                key = dev_id.lower()
                if key in seen_device_ids:
                    fail("AF-18", unit["station"], f"设备编号 {dev_id!r} 与 {seen_device_ids[key]} 重复")
                else:
                    seen_device_ids[key] = f"{unit['station']}.{dev.get('device', '')}"

    # AF-14: 标准目录分组
    if block_groups is not None:
        udt_names = {
            m.group(1)
            for name, text in scl.items()
            for m in _TYPE_DECL.finditer(text)
        }
        valid_roots = ("00_Global", "01_CentralFunctions", "02_Units/", "99_Library")
        for block in blocks:
            if block in udt_names:
                continue
            grp = block_groups.get(block, "")
            if not grp or not grp.startswith(valid_roots):
                fail("AF-14", block, f"块未分配到合法的 AF V3.0 目录分组: {grp!r}")
        for ob in obs:
            grp = block_groups.get(ob["name"], "")
            if not grp or not grp.startswith(valid_roots):
                fail("AF-14", ob["name"], f"OB 未分配到合法的 AF V3.0 目录分组: {grp!r}")
    return findings
