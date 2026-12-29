"""Deterministic Siemens AF V3.0 SCL -> Standard CODESYS V3.5 IEC 61131-3 ST transpiler.

Preserves the full Automation Framework hierarchy and semantics:
  CentralFunctions -> Global -> Unit -> EM -> CM
without importing Siemens-only constructs (OBs, S7_Optimized_Access, TON_TIME, B#16#, DTL, .%Xn).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

_IDENT_RE = re.compile(r"[A-Za-z_]\w*")
_BLOCK_START_RE = re.compile(
    r'^(TYPE|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK)\s+"?([A-Za-z_]\w*)"?(?:\s*:\s*([A-Za-z_]\w*))?\s*$',
    re.IGNORECASE,
)
_BLOCK_END_RE = re.compile(
    r"^END_(TYPE|FUNCTION_BLOCK|FUNCTION|DATA_BLOCK)\s*$",
    re.IGNORECASE,
)
_INSTANCE_DB_TYPE_RE = re.compile(r'^"([A-Za-z_]\w*)"\s*$')
_VAR_SECTION_RE = re.compile(
    r"^(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR_GLOBAL|VAR)\s*$",
    re.IGNORECASE,
)
_NESTED_STRUCT_FIELD_RE = re.compile(
    r"^([A-Za-z_]\w*)\s*:\s*(?:(Array\s*\[[^\]]+\]\s*of)\s+)?Struct\s*$",
    re.IGNORECASE,
)
_BIT_ACCESS_RE = re.compile(r"([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\.%X([0-9]|[12][0-9]|3[01])\b")
_BIT_ASSIGN_RE = re.compile(
    r'^([#"]?[A-Za-z_]\w*"?(?:\."?[A-Za-z_]\w*"?)*)\.%X([0-9]|[12][0-9]|3[01])\s*:=\s*(.+?)\s*;\s*$'
)
_SIEMENS_BYTE_HEX_RE = re.compile(r"\bB#16#([0-9A-Fa-f]+)\b")
_SIEMENS_WORD_HEX_RE = re.compile(r"\bW#16#([0-9A-Fa-f]+)\b")
_SIEMENS_DWORD_HEX_RE = re.compile(r"\bDW#16#([0-9A-Fa-f]+)\b")
_WSTRING_LIT_RE = re.compile(r"WSTRING#'([^']*)'")
_RD_SYS_T_RE = re.compile(
    r'([A-Za-z_]\w*)\s*:=\s*"RD_SYS_T"\s*\(\s*OUT\s*=>\s*([A-Za-z_]\w*)\s*\)\s*;'
)
_T_DIFF_RE = re.compile(
    r'"T_DIFF"\s*\(\s*IN1\s*:=\s*([^,]+?)\s*,\s*IN2\s*:=\s*([^)]+?)\s*\)'
)
_LTIME_TO_TIME_RE = re.compile(r"\bLTIME_TO_TIME\s*\(\s*([^)]+?)\s*\)")
_QUOTED_REF_RE = re.compile(r'"([A-Za-z_]\w*)"')
_HASH_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9_])#([A-Za-z_]\w*)")
_SIEMENS_IO_ADDR_RE = re.compile(r"^%([IQ])([BWDX]?)(\d+(?:\.\d+)?)$", re.IGNORECASE)

_IEC_TYPE_MAP = {
    "bool": "BOOL",
    "byte": "BYTE",
    "word": "WORD",
    "dword": "DWORD",
    "lword": "LWORD",
    "sint": "SINT",
    "usint": "USINT",
    "int": "INT",
    "uint": "UINT",
    "dint": "DINT",
    "udint": "UDINT",
    "lint": "LINT",
    "ulint": "ULINT",
    "real": "REAL",
    "lreal": "LREAL",
    "time": "TIME",
    "ltime": "TIME",
    "dtl": "DT",
    "dt": "DT",
    "string": "STRING",
    "wstring": "WSTRING",
    "ton_time": "TON",
    "tof_time": "TOF",
    "tp_time": "TP",
    "ctu_int": "CTU",
    "ctd_int": "CTD",
    "ctud_int": "CTUD",
    "r_trig": "R_TRIG",
    "f_trig": "F_TRIG",
}

_SYSTEM_HELPERS: tuple[tuple[str, str, str, list[tuple[str, list[str]]], list[str]], ...] = (
    (
        "AF_ReadSysTime",
        "DT",
        "99_Library",
        [],
        [
            "(* Standard CODESYS V3.5 placeholder: bind SysTimeRtc.SysTimeRtcHighResGet or CAA DTUtil *)",
            "(* during L2 target commissioning for wall-clock alarm/battery timestamps. *)",
            "AF_ReadSysTime := DT#1970-01-01-00:00:00;",
        ],
    ),
    (
        "AF_DiffTime",
        "TIME",
        "99_Library",
        [("VAR_INPUT", ["in1 : DT;", "in2 : DT;"])],
        [
            "IF in1 >= in2 THEN",
            "    AF_DiffTime := in1 - in2;",
            "ELSE",
            "    AF_DiffTime := T#0ms;",
            "END_IF;",
        ],
    ),
)


@dataclass
class VarDecl:
    name: str
    data_type: str
    initial: str = ""
    comment: str = ""
    address: str = ""


@dataclass
class StructuredDut:
    name: str
    folder: str
    fields: list[VarDecl] = field(default_factory=list)
    raw_file: str = ""


@dataclass
class StructuredGvl:
    name: str
    folder: str
    qualified_only: bool = True
    variables: list[VarDecl] = field(default_factory=list)
    raw_file: str = ""


@dataclass
class StructuredPou:
    name: str
    pou_type: str  # "program" | "functionBlock" | "function"
    folder: str
    return_type: str = ""
    sections: list[tuple[str, list[VarDecl]]] = field(default_factory=list)
    body: list[str] = field(default_factory=list)
    source_scl_file: str = ""
    raw_file: str = ""


@dataclass
class RawBlock:
    kind: str  # TYPE | FUNCTION_BLOCK | FUNCTION | DATA_BLOCK
    name: str
    return_type: str
    lines: list[str]
    source_scl_file: str


def to_codesys_io_address(address: str) -> str:
    """Normalize Siemens %I0.0 / %Q0.1 / %IW64 addresses to standard CODESYS IEC syntax."""
    addr = address.strip()
    match = _SIEMENS_IO_ADDR_RE.fullmatch(addr)
    if not match:
        return addr
    area, width, offset = match.group(1).upper(), match.group(2).upper(), match.group(3)
    if not width and "." in offset:
        width = "X"
    return f"%{area}{width}{offset}"


def _split_code_comment(line: str) -> tuple[str, str]:
    """Split an SCL/ST line into (code, comment) without touching strings."""
    in_single = False
    in_double = False
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "/" and not in_single and not in_double and i + 1 < len(line) and line[i + 1] == "/":
            return line[:i], line[i + 2 :].strip()
        i += 1
    return line, ""


def _bit_mask_literal(bit: int) -> str:
    """Return an IEC 61131-3 typed bitstring mask literal for bit 0..31."""
    if bit <= 7:
        return f"BYTE#16#{1 << bit:02X}"
    if bit <= 15:
        return f"WORD#16#{1 << bit:04X}"
    return f"DWORD#16#{1 << bit:08X}"


def _natural_key(name: str) -> tuple[tuple[int, int | str], ...]:
    """Natural numeric sort fallback key (e.g. Unit2 < Unit10)."""
    parts = re.split(r"(\d+)", name)
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in parts
        if part
    )


def _transform_expr_segment(seg: str) -> str:
    """Convert Siemens SCL expression tokens inside non-string code segments."""
    out = _QUOTED_REF_RE.sub(r"\1", seg)
    out = _HASH_PREFIX_RE.sub(r"\1", out)
    out = _SIEMENS_BYTE_HEX_RE.sub(r"BYTE#16#\1", out)
    out = _SIEMENS_WORD_HEX_RE.sub(r"WORD#16#\1", out)
    out = _SIEMENS_DWORD_HEX_RE.sub(r"DWORD#16#\1", out)
    out = _BIT_ACCESS_RE.sub(
        lambda m: f"(({m.group(1)} AND {_bit_mask_literal(int(m.group(2)))}) <> 0)",
        out,
    )
    return out


def _transform_code_preserving_strings(code: str) -> str:
    """Apply expression conversions outside single-quoted string literals."""
    parts: list[str] = []
    i = 0
    buf: list[str] = []
    in_str = False
    while i < len(code):
        ch = code[i]
        if ch == "'":
            if not in_str:
                parts.append(_transform_expr_segment("".join(buf)))
                buf = [ch]
                in_str = True
            else:
                buf.append(ch)
                parts.append("".join(buf))
                buf = []
                in_str = False
        else:
            buf.append(ch)
        i += 1
    if buf:
        chunk = "".join(buf)
        parts.append(chunk if in_str else _transform_expr_segment(chunk))
    return "".join(parts)


def normalize_type(raw_type: str) -> str:
    """Normalize a Siemens SCL type declaration to standard IEC 61131-3 / CODESYS V3.5."""
    t = _QUOTED_REF_RE.sub(r"\1", raw_type.strip())
    arr_match = re.fullmatch(r"Array\s*\[([^\]]+)\]\s*of\s+(.+)", t, re.IGNORECASE)
    if arr_match:
        inner = normalize_type(arr_match.group(2))
        return f"ARRAY[{arr_match.group(1).strip()}] OF {inner}"
    low = t.lower()
    if low in _IEC_TYPE_MAP:
        return _IEC_TYPE_MAP[low]
    return t


def normalize_st_line(line: str) -> str:
    """Convert one SCL body line into clean standard IEC 61131-3 ST."""
    code, comment = _split_code_comment(line)
    raw_stripped = code.strip()
    if not raw_stripped:
        return f"// {comment}" if comment else ""
    if raw_stripped.startswith("{") and raw_stripped.endswith("}"):
        return ""

    # System time / duration helpers (Siemens-specific built-ins)
    fixed = raw_stripped
    fixed = _WSTRING_LIT_RE.sub(r'WSTRING#"\1"', fixed)
    if '"RD_SYS_T"' in fixed:
        m = _RD_SYS_T_RE.search(_HASH_PREFIX_RE.sub(r"\1", fixed))
        if m:
            indent = code[: len(code) - len(code.lstrip())]
            note = f" // {comment}" if comment else " // CODESYS: bind SysTimeRtc in L2"
            return f"{indent}{m.group(2)} := AF_ReadSysTime(); {m.group(1)} := 0;{note}"
    if '"T_DIFF"' in fixed:
        fixed = _T_DIFF_RE.sub(lambda m: f"AF_DiffTime(in1 := {m.group(1)}, in2 := {m.group(2)})", fixed)
    fixed = _LTIME_TO_TIME_RE.sub(r"\1", fixed)

    leading = code[: len(code) - len(code.lstrip())]
    bit_assign = _BIT_ASSIGN_RE.match(fixed)
    if bit_assign:
        target = _transform_code_preserving_strings(bit_assign.group(1)).strip()
        bit = int(bit_assign.group(2))
        rhs = _transform_code_preserving_strings(bit_assign.group(3)).strip()
        mask = _bit_mask_literal(bit)
        if rhs.upper() == "TRUE":
            stmt = f"{target} := {target} OR {mask};"
        elif rhs.upper() == "FALSE":
            stmt = f"{target} := {target} AND NOT {mask};"
        else:
            stmt = f"IF ({rhs}) THEN {target} := {target} OR {mask}; ELSE {target} := {target} AND NOT {mask}; END_IF;"
        if comment:
            return f"{leading}{stmt}  // {comment}"
        return f"{leading}{stmt}"

    transformed = _transform_code_preserving_strings(fixed).strip()
    if comment:
        return f"{leading}{transformed}  // {comment}"
    return f"{leading}{transformed}"


def _parse_var_decl(line: str) -> VarDecl | None:
    """Parse a single SCL variable declaration line into VarDecl."""
    code, comment = _split_code_comment(line)
    stripped = code.strip()
    if not stripped or stripped.startswith("{"):
        return None
    if stripped.endswith(";"):
        stripped = stripped[:-1].strip()
    if ":" not in stripped:
        return None
    name, _, rest = stripped.partition(":")
    name = name.strip()
    if not _IDENT_RE.fullmatch(name):
        return None
    initial = ""
    if ":=" in rest:
        type_part, _, init_part = rest.partition(":=")
        initial = _transform_code_preserving_strings(init_part.strip())
    else:
        type_part = rest
    return VarDecl(
        name=name,
        data_type=normalize_type(type_part),
        initial=initial,
        comment=comment,
    )


def _split_blocks(scl_files: dict[str, str]) -> list[RawBlock]:
    """Split all SCL files into individual TYPE / FUNCTION_BLOCK / FUNCTION / DATA_BLOCK units."""
    blocks: list[RawBlock] = []
    for path in sorted(scl_files):
        text = scl_files[path]
        lines = text.splitlines()
        cur_kind = ""
        cur_name = ""
        cur_ret = ""
        cur_lines: list[str] = []
        for raw in lines:
            stripped = raw.strip()
            if not cur_kind:
                m = _BLOCK_START_RE.match(stripped)
                if m:
                    cur_kind = m.group(1).upper()
                    cur_name = m.group(2)
                    cur_ret = normalize_type(m.group(3)) if m.group(3) else ""
                    cur_lines = []
                continue
            end_m = _BLOCK_END_RE.match(stripped)
            if end_m and end_m.group(1).upper() == cur_kind:
                blocks.append(RawBlock(cur_kind, cur_name, cur_ret, cur_lines, path))
                cur_kind = ""
                cur_name = ""
                cur_ret = ""
                cur_lines = []
            else:
                cur_lines.append(raw)
        if cur_kind:
            raise ValueError(f"未闭合的 SCL 块 {cur_kind} {cur_name}（{path}）")
    return blocks


def _extract_struct_fields(
    lines: list[str],
    owner_name: str,
    folder: str,
    hoisted_duts: list[StructuredDut],
    init_values: dict[str, str] | None = None,
) -> list[VarDecl]:
    """Parse STRUCT fields, hoisting anonymous inline structs into named CODESYS DUTs."""
    fields: list[VarDecl] = []
    i = 0
    while i < len(lines):
        code, comment = _split_code_comment(lines[i])
        stripped = code.strip()
        if not stripped or stripped.startswith("{") or stripped.upper() in {"STRUCT", "END_STRUCT;"}:
            i += 1
            continue
        nested = _NESTED_STRUCT_FIELD_RE.match(stripped)
        if nested:
            field_name = nested.group(1)
            array_prefix = nested.group(2)
            nested_lines: list[str] = []
            depth = 1
            i += 1
            while i < len(lines) and depth > 0:
                ncode, _ = _split_code_comment(lines[i])
                nstrip = ncode.strip()
                if _NESTED_STRUCT_FIELD_RE.match(nstrip) or nstrip.upper() == "STRUCT":
                    depth += 1
                elif nstrip.upper().startswith("END_STRUCT"):
                    depth -= 1
                    if depth == 0:
                        i += 1
                        break
                nested_lines.append(lines[i])
                i += 1
            dut_name = f"ST_{owner_name}_{field_name}"
            nested_fields = _extract_struct_fields(
                nested_lines, dut_name, folder, hoisted_duts, init_values=None
            )
            hoisted_duts.append(StructuredDut(name=dut_name, folder=folder, fields=nested_fields))
            if array_prefix:
                arr_range = re.search(r"\[([^\]]+)\]", array_prefix).group(1).strip()
                field_type = f"ARRAY[{arr_range}] OF {dut_name}"
            else:
                field_type = dut_name
            fields.append(VarDecl(name=field_name, data_type=field_type, comment=comment))
            continue
        decl = _parse_var_decl(lines[i])
        if decl is not None:
            if init_values and decl.name in init_values and not decl.initial:
                decl.initial = init_values[decl.name]
            fields.append(decl)
        i += 1
    return fields


def _extract_db_body_inits(begin_lines: list[str]) -> dict[str, str]:
    """Collect simple scalar initial assignments in DATA_BLOCK BEGIN section."""
    inits: dict[str, str] = {}
    for line in begin_lines:
        code, _ = _split_code_comment(line)
        stripped = code.strip().rstrip(";").strip()
        if ":=" in stripped:
            lhs, _, rhs = stripped.partition(":=")
            lhs = lhs.strip()
            if _IDENT_RE.fullmatch(lhs):
                inits[lhs] = _transform_code_preserving_strings(rhs.strip())
    return inits


def _parse_data_block(
    block: RawBlock,
    folder: str,
    hoisted_duts: list[StructuredDut],
    instance_vars: list[VarDecl],
) -> StructuredGvl | None:
    """Convert a Siemens DATA_BLOCK into either a qualified_only GVL or an instance var."""
    struct_idx = -1
    begin_idx = len(block.lines)
    for i, raw in enumerate(block.lines):
        stripped = _split_code_comment(raw)[0].strip()
        if stripped.upper() == "BEGIN":
            begin_idx = i
            break
        if stripped.upper() == "STRUCT" and struct_idx < 0:
            struct_idx = i

    if struct_idx < 0:
        for raw in block.lines[:begin_idx]:
            stripped = _split_code_comment(raw)[0].strip()
            if not stripped or stripped.startswith("{") or stripped.upper().startswith("VERSION"):
                continue
            m = _INSTANCE_DB_TYPE_RE.match(stripped)
            if m:
                instance_vars.append(
                    VarDecl(
                        name=block.name,
                        data_type=m.group(1),
                        comment=f"AF instance DB ({folder})",
                    )
                )
                return None
        return StructuredGvl(name=block.name, folder=folder, qualified_only=True, variables=[])

    # Slice the outer STRUCT ... END_STRUCT;
    struct_lines: list[str] = []
    depth = 1
    for raw in block.lines[struct_idx + 1 : begin_idx]:
        nstrip = _split_code_comment(raw)[0].strip()
        if _NESTED_STRUCT_FIELD_RE.match(nstrip) or nstrip.upper() == "STRUCT":
            depth += 1
        elif nstrip.upper().startswith("END_STRUCT"):
            depth -= 1
            if depth == 0:
                break
        struct_lines.append(raw)
    inits = _extract_db_body_inits(block.lines[begin_idx + 1 :])
    fields = _extract_struct_fields(struct_lines, block.name, folder, hoisted_duts, init_values=inits)
    return StructuredGvl(name=block.name, folder=folder, qualified_only=True, variables=fields)


def _parse_pou(block: RawBlock, folder: str) -> StructuredPou:
    """Convert a Siemens FUNCTION_BLOCK / FUNCTION into a standard IEC 61131-3 POU."""
    is_void_func = block.kind == "FUNCTION" and block.return_type.lower() == "void"
    if block.kind == "FUNCTION_BLOCK":
        pou_type = "functionBlock"
        return_type = ""
    elif is_void_func:
        pou_type = "program"
        return_type = ""
    else:
        pou_type = "function"
        return_type = block.return_type or "BOOL"

    sections: list[tuple[str, list[VarDecl]]] = []
    body: list[str] = []
    cur_section = ""
    cur_vars: list[VarDecl] = []
    in_body = False
    for raw in block.lines:
        code, _ = _split_code_comment(raw)
        stripped = code.strip()
        if not in_body:
            if stripped.upper() == "BEGIN":
                in_body = True
                continue
            if not stripped or stripped.startswith("{") or stripped.upper().startswith("VERSION"):
                continue
            if stripped.upper() in {"NON_RETAIN", "RETAIN"}:
                continue
            sec_m = _VAR_SECTION_RE.match(stripped)
            if sec_m:
                cur_section = sec_m.group(1).upper()
                cur_vars = []
                continue
            if stripped.upper() == "END_VAR":
                if cur_section:
                    sections.append((cur_section, cur_vars))
                cur_section = ""
                cur_vars = []
                continue
            if cur_section:
                decl = _parse_var_decl(raw)
                if decl is not None:
                    cur_vars.append(decl)
        else:
            st_line = normalize_st_line(raw)
            if block.name == "CentralFunctions" and st_line.strip() == "IoMapping();":
                st_line = "// I/O image read/write scheduled at scan boundaries in PRG_AF_Main (PRG_IoRead / PRG_IoWrite)."
            body.append(st_line)
    # Trim trailing blank lines while keeping internal vertical rhythm intact.
    while body and not body[-1].strip():
        body.pop()
    return StructuredPou(
        name=block.name,
        pou_type=pou_type,
        folder=folder,
        return_type=return_type,
        sections=sections,
        body=body,
        source_scl_file=block.source_scl_file,
    )


def _render_var_decl(var: VarDecl) -> str:
    at_part = f" AT {var.address}" if var.address else ""
    init_part = f" := {var.initial}" if var.initial else ""
    comment_part = f"  // {var.comment}" if var.comment else ""
    return f"    {var.name}{at_part} : {var.data_type}{init_part};{comment_part}"


def render_dut_st(dut: StructuredDut) -> str:
    lines = [f"TYPE {dut.name} :", "STRUCT"]
    for var in dut.fields:
        lines.append(_render_var_decl(var))
    lines.extend(["END_STRUCT", "END_TYPE", ""])
    return "\n".join(lines)


def render_gvl_st(gvl: StructuredGvl) -> str:
    lines: list[str] = []
    if gvl.qualified_only:
        lines.append("{attribute 'qualified_only'}")
    lines.append("VAR_GLOBAL")
    for var in gvl.variables:
        lines.append(_render_var_decl(var))
    lines.extend(["END_VAR", ""])
    return "\n".join(lines)


def render_pou_st(pou: StructuredPou) -> str:
    if pou.pou_type == "functionBlock":
        header = f"FUNCTION_BLOCK {pou.name}"
        footer = "END_FUNCTION_BLOCK"
    elif pou.pou_type == "program":
        header = f"PROGRAM {pou.name}"
        footer = "END_PROGRAM"
    else:
        header = f"FUNCTION {pou.name} : {pou.return_type}"
        footer = "END_FUNCTION"

    lines = [header]
    for sec_name, vars_list in pou.sections:
        lines.append(sec_name)
        for var in vars_list:
            lines.append(_render_var_decl(var))
        lines.append("END_VAR")
    lines.append("")
    lines.extend(pou.body)
    lines.extend([footer, ""])
    return "\n".join(lines)


def _folder_for_block(name: str, block_groups: dict[str, str], kind: str) -> str:
    if name in block_groups:
        return block_groups[name]
    if kind == "TYPE":
        return "99_Library"
    return "00_Global"


def _build_helper_pous() -> list[StructuredPou]:
    pous: list[StructuredPou] = []
    for name, ret_type, folder, raw_sections, body in _SYSTEM_HELPERS:
        sections: list[tuple[str, list[VarDecl]]] = []
        for sec_name, decls in raw_sections:
            parsed = [d for d in (_parse_var_decl(line) for line in decls) if d is not None]
            sections.append((sec_name, parsed))
        pous.append(
            StructuredPou(
                name=name,
                pou_type="function",
                folder=folder,
                return_type=ret_type,
                sections=sections,
                body=list(body),
            )
        )
    return pous


def _build_io_layer(signals: dict[str, Any]) -> tuple[StructuredGvl, StructuredPou, StructuredPou]:
    """Emit standard CODESYS GVL_IO (only place holding %I/%Q) plus scan-boundary PRG_IoRead / PRG_IoWrite."""
    io_vars: list[VarDecl] = []
    read_body: list[str] = [
        "// Physical I/O addresses exist ONLY in GVL_IO (AF-11 / CDS-04).",
        "// PRG_IoRead runs at scan start so all Units/EMs observe consistent inputs.",
    ]
    write_body: list[str] = [
        "// Physical I/O addresses exist ONLY in GVL_IO (AF-11 / CDS-04).",
        "// PRG_IoWrite runs at scan end so CallEquipment outputs flush in the same scan (0-scan delay).",
    ]
    for sig_name in sorted(signals):
        sig = signals[sig_name]
        if isinstance(sig, dict):
            direction = sig["dir"]
            sig_type = normalize_type(sig.get("type", "Bool"))
            label = sig.get("label", "")
            raw_addr = (sig.get("address", "") or "").strip()
        else:
            direction = sig.dir
            sig_type = normalize_type(sig.type or "Bool")
            label = sig.label or ""
            raw_addr = (sig.address or "").strip()
        if raw_addr:
            cds_addr = to_codesys_io_address(raw_addr)
            io_vars.append(
                VarDecl(name=sig_name, data_type=sig_type, address=cds_addr, comment=label)
            )
            if direction == "I":
                read_body.append(f"IoImage.In.{sig_name} := GVL_IO.{sig_name};")
            else:
                write_body.append(f"GVL_IO.{sig_name} := IoImage.Out.{sig_name};")
        else:
            note = f"// [Unbound] {sig_name} ({direction} {sig_type}) {label}".rstrip()
            if direction == "I":
                read_body.append(note)
            else:
                write_body.append(note)
    gvl_io = StructuredGvl(name="GVL_IO", folder="00_Global", qualified_only=True, variables=io_vars)
    prg_read = StructuredPou(name="PRG_IoRead", pou_type="program", folder="00_Global", body=read_body)
    prg_write = StructuredPou(name="PRG_IoWrite", pou_type="program", folder="00_Global", body=write_body)
    return gvl_io, prg_read, prg_write


def _ordered_units(units: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        units,
        key=lambda u: (
            int(u.get("unit_index", u.get("index", 0))),
            int(u.get("em_index", 0)),
            str(u.get("station", "")),
        ),
    )


def _dedup_ordered(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _build_runtime_programs(
    block_groups: dict[str, str],
    units: list[dict[str, Any]],
    instance_names: set[str],
) -> tuple[StructuredPou, StructuredPou]:
    """Synthesize PRG_AF_Startup and PRG_AF_Main replacing Siemens OBs in deterministic (unit_index, em_index) order."""
    ordered_units = _ordered_units(units)
    init_calls: list[str] = []
    # Strict top-down AF Init order: CentralFunctions -> Unit (unit_index) -> EM (unit_index, em_index).
    if "CentralFunctions_Init" in block_groups:
        init_calls.append("CentralFunctions_Init();")

    unit_init_candidates = [
        str(u.get("unit_init") or "")
        for u in ordered_units
        if str(u.get("unit_init") or "") in block_groups
    ]
    unit_init_fallback = sorted(
        (
            n for n, folder in block_groups.items()
            if n.endswith("_Init") and n != "CentralFunctions_Init" and folder.count("/") <= 1
        ),
        key=_natural_key,
    )
    em_init_candidates = [
        str(u.get("em_init") or "")
        for u in ordered_units
        if str(u.get("em_init") or "") in block_groups
    ]
    em_init_fallback = sorted(
        (
            n for n, folder in block_groups.items()
            if n.endswith("_Init") and n != "CentralFunctions_Init" and folder.count("/") >= 2
        ),
        key=_natural_key,
    )
    for name in _dedup_ordered([*unit_init_candidates, *unit_init_fallback, *em_init_candidates, *em_init_fallback]):
        call_line = f"{name}();"
        if call_line not in init_calls:
            init_calls.append(call_line)

    startup_prg = StructuredPou(
        name="PRG_AF_Startup",
        pou_type="program",
        folder="01_CentralFunctions",
        body=[
            "// Executed once on first scan of Task_Main (replaces Siemens Startup OB100 / [uu][ee]2/6).",
            *init_calls,
        ],
    )

    main_body = [
        "// AF cyclic scheduler (replaces Siemens Main OB1 / [uu][ee]3/7).",
        "// Strict scan order: First-scan Init -> PRG_IoRead -> CentralFunctions -> Unit CallUnit -> EM CallEquipment -> PRG_IoWrite.",
        "IF NOT bInitialized THEN",
        "    PRG_AF_Startup();",
        "    bInitialized := TRUE;",
        "END_IF;",
        "",
        "PRG_IoRead();",
    ]
    if "CentralFunctions_DB" in instance_names:
        main_body.append("CentralFunctions_DB();")

    unit_db_candidates = [
        f"{u.get('call_unit')}_DB"
        for u in ordered_units
        if u.get("call_unit") and f"{u.get('call_unit')}_DB" in instance_names
    ]
    unit_db_fallback = sorted(
        (n for n in instance_names if n.endswith("_CallUnit_DB")),
        key=_natural_key,
    )
    for unit_name in _dedup_ordered([*unit_db_candidates, *unit_db_fallback]):
        main_body.append(f"{unit_name}();")

    em_db_candidates = [
        f"{u.get('call_equipment')}_DB"
        for u in ordered_units
        if u.get("call_equipment") and f"{u.get('call_equipment')}_DB" in instance_names
    ]
    em_db_fallback = sorted(
        (n for n in instance_names if n.endswith("_CallEquipment_DB")),
        key=_natural_key,
    )
    for em_name in _dedup_ordered([*em_db_candidates, *em_db_fallback]):
        main_body.append(f"{em_name}();")

    main_body.append("PRG_IoWrite();")

    main_prg = StructuredPou(
        name="PRG_AF_Main",
        pou_type="program",
        folder="01_CentralFunctions",
        sections=[("VAR", [VarDecl(name="bInitialized", data_type="BOOL", initial="FALSE")])],
        body=main_body,
    )
    return startup_prg, main_prg


def instance_vars_or(names: set[str]) -> set[str]:
    return names


def transpile_af_to_codesys(
    scl_files: dict[str, str],
    block_groups: dict[str, str],
    units: list[dict[str, Any]],
    signals: dict[str, Any],
) -> tuple[list[StructuredDut], list[StructuredGvl], list[StructuredPou]]:
    """Transform a compiled AF V3.0 SCL workspace into pure CODESYS V3.5 AF structures."""
    raw_blocks = _split_blocks(scl_files)
    duts: list[StructuredDut] = []
    gvls: list[StructuredGvl] = []
    pous: list[StructuredPou] = []
    instance_vars: list[VarDecl] = []

    for block in raw_blocks:
        folder = _folder_for_block(block.name, block_groups, block.kind)
        if block.kind == "TYPE":
            struct_lines: list[str] = []
            depth = 0
            for raw in block.lines:
                stripped = _split_code_comment(raw)[0].strip()
                if stripped.upper() == "STRUCT":
                    depth += 1
                    if depth == 1:
                        continue
                elif stripped.upper().startswith("END_STRUCT"):
                    depth -= 1
                    if depth == 0:
                        break
                if depth >= 1:
                    struct_lines.append(raw)
            fields = _extract_struct_fields(struct_lines, block.name, folder, duts)
            duts.append(StructuredDut(name=block.name, folder=folder, fields=fields))
        elif block.kind == "DATA_BLOCK":
            gvl = _parse_data_block(block, folder, duts, instance_vars)
            if gvl is not None:
                gvls.append(gvl)
        elif block.kind in {"FUNCTION_BLOCK", "FUNCTION"}:
            # Replace IoMapping with our clean CODESYS %IX/%QX -> IoImage bridge.
            if block.name == "IoMapping":
                continue
            pous.append(_parse_pou(block, folder))

    gvl_io, prg_io_read, prg_io_write = _build_io_layer(signals)
    gvls.insert(0, gvl_io)
    pous.extend([prg_io_read, prg_io_write])

    instance_gvl = StructuredGvl(
        name="GVL_AF_Instances",
        folder="00_Global",
        qualified_only=False,
        variables=sorted(instance_vars, key=lambda v: v.name),
    )
    gvls.append(instance_gvl)

    pous.extend(_build_helper_pous())
    startup_prg, main_prg = _build_runtime_programs(
        block_groups, units, {v.name for v in instance_vars}
    )
    pous.extend([startup_prg, main_prg])

    return duts, gvls, pous
