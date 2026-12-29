"""Deep verification for CODESYS V3.5 L1 bundles: TC6 cross-references + real IronPLC probe."""
from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from xml.etree import ElementTree as ET

from .tc6_xml import TC6_NS

_STD_IEC_FBS = frozenset({
    "TON", "TOF", "TP", "CTU", "CTD", "CTUD", "R_TRIG", "F_TRIG",
})
_IEC_PRIMITIVES = frozenset({
    "BOOL", "BYTE", "WORD", "DWORD", "LWORD",
    "SINT", "USINT", "INT", "UINT", "DINT", "UDINT", "LINT", "ULINT",
    "REAL", "LREAL", "TIME", "DATE", "DT", "TOD", "STRING", "WSTRING",
})
_IEC_KEYWORDS = frozenset({
    "IF", "THEN", "ELSIF", "ELSE", "END_IF",
    "CASE", "OF", "END_CASE",
    "FOR", "TO", "BY", "DO", "END_FOR",
    "WHILE", "END_WHILE",
    "REPEAT", "UNTIL", "END_REPEAT",
    "EXIT", "RETURN", "CONTINUE",
    "AND", "OR", "XOR", "NOT", "MOD",
    "TRUE", "FALSE", "NULL",
})
_IEC_BUILTINS = frozenset({
    "ABS", "SQRT", "LN", "LOG", "EXP", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN", "EXPT",
    "MIN", "MAX", "LIMIT", "MUX", "SEL", "SHL", "SHR", "ROL", "ROR",
    "LEN", "LEFT", "RIGHT", "MID", "CONCAT", "INSERT", "DELETE", "REPLACE", "FIND",
    "ADR", "SIZEOF",
})
_TYPE_CONVERSION_RE = re.compile(r"^[A-Z0-9_]+_TO_[A-Z0-9_]+$", re.IGNORECASE)
_TYPED_LITERAL_RE = re.compile(
    r"\b(?:T|TIME|DT|DATE|TOD|LT|LTIME|BYTE|WORD|DWORD|LWORD|SINT|USINT|INT|UINT|DINT|UDINT|LINT|ULINT|REAL|LREAL|BOOL|STRING|WSTRING|16|8|2)#[0-9A-Za-z_.:+-]+\b",
    re.IGNORECASE,
)
_BASED_NUM_RE = re.compile(r"\b(?:2|8|16)#[0-9A-Fa-f_]+\b")
_PAREN_LHS_ASSIGN_RE = re.compile(r"\)\s*:=")
_IRONPLC_BIN = Path(__file__).resolve().parents[3] / ".devctl/ironplc-0.241.0/bin/ironplcc.exe"
_IRONPLC_SHA256 = "2dd5fde06e65e216fa5fb677c42b427ebc91a3cceb15b61c008b3e0ff35d599a"


def verify_tc6_cross_refs(xml_text: str) -> dict[str, Any]:
    """Verify uniqueness and referential integrity across DUTs, GVLs, POUs, tasks, and folders."""
    errors: list[str] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        return {"passed": False, "errors": [f"XML 解析失败: {exc}"]}

    ns = {"tc6": TC6_NS}
    duts = [el.attrib.get("name", "") for el in root.findall("tc6:types/tc6:dataTypes/tc6:dataType", ns)]
    pous_el = root.findall("tc6:types/tc6:pous/tc6:pou", ns)
    pous = [el.attrib.get("name", "") for el in pous_el]
    pou_types = {el.attrib.get("name", ""): el.attrib.get("pouType", "") for el in pous_el}
    gvls = [
        el.attrib.get("name", "")
        for el in root.findall(
            "tc6:instances/tc6:configurations/tc6:configuration/tc6:resource/tc6:globalVars",
            ns,
        )
    ]

    for label, names in (("dataType", duts), ("pou", pous), ("globalVars", gvls)):
        if len(names) != len(set(names)):
            errors.append(f"重复定义的 {label} 名称")

    known_types = set(duts) | set(pous) | _STD_IEC_FBS
    for derived in root.findall(".//tc6:derived", ns):
        ref = derived.attrib.get("name", "")
        if ref not in known_types:
            errors.append(f"悬空 derived 类型引用: {ref}")

    for inst in root.findall(
        "tc6:instances/tc6:configurations/tc6:configuration/tc6:resource/tc6:task/tc6:pouInstance",
        ns,
    ):
        tname = inst.attrib.get("typeName", "")
        if pou_types.get(tname) != "program":
            errors.append(f"任务引用了非 PROGRAM 类型的 POU: {tname}")

    all_objects = set(duts) | set(pous) | set(gvls)
    for elem in root.iter():
        local_tag = elem.tag.rsplit("}", 1)[-1]
        if local_tag == "Object":
            oname = elem.attrib.get("Name", "")
            if oname not in all_objects:
                errors.append(f"ProjectStructure 引用了不存在的对象: {oname}")

    return {
        "passed": len(errors) == 0,
        "dut_count": len(duts),
        "gvl_count": len(gvls),
        "pou_count": len(pous),
        "errors": errors,
    }


def _strip_st_comments_and_strings(text: str) -> str:
    """Strip (* ... *) / // comments and single/double-quoted string literals."""
    text = re.sub(r"\(\*.*?\*\)", " ", text, flags=re.DOTALL)
    out: list[str] = []
    for line in text.splitlines():
        i = 0
        in_single = False
        in_double = False
        buf: list[str] = []
        while i < len(line):
            ch = line[i]
            if ch == "'" and not in_double:
                in_single = not in_single
                buf.append(" ")
            elif ch == '"' and not in_single:
                in_double = not in_double
                buf.append(" ")
            elif ch == "/" and not in_single and not in_double and i + 1 < len(line) and line[i + 1] == "/":
                break
            elif in_single or in_double:
                buf.append(" ")
            else:
                buf.append(ch)
            i += 1
        out.append("".join(buf))
    return "\n".join(out)


def _strip_named_call_pins(text: str) -> str:
    """Mask formal pin names in `callee(pin := arg, out => var)` while preserving top-level assignments."""
    chars = list(text)
    n = len(chars)
    paren_depth = 0
    i = 0
    while i < n:
        ch = chars[i]
        if ch == "(":
            paren_depth += 1
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            i += 1
            continue
        if paren_depth > 0 and (ch == "(" or ch == "," or chars[i - 1] in ("(", ",", " ", "\t", "\n")):
            m = re.match(r"([A-Za-z_]\w*)\s*(?::=|=>)", text[i:])
            if m:
                # Only treat as formal pin if preceded (ignoring whitespace) by '(' or ','
                j = i - 1
                while j >= 0 and text[j] in " \t\n\r":
                    j -= 1
                if j >= 0 and text[j] in ("(", ","):
                    for k in range(i, i + len(m.group(1))):
                        chars[k] = " "
                    i += len(m.group(0))
                    continue
        i += 1
    return "".join(chars)


def _check_type_ref(raw_type: str, known_types: set[str], where: str, errors: list[str]) -> None:
    t = raw_type.strip()
    upper = t.upper()
    if upper in _IEC_PRIMITIVES or upper in _STD_IEC_FBS:
        return
    if re.fullmatch(r"W?STRING\s*(?:\[\s*\d+\s*\])?", upper):
        return
    arr_m = re.fullmatch(r"ARRAY\s*\[([^\]]+)\]\s*OF\s+(.+)", t, re.IGNORECASE)
    if arr_m:
        for dim in arr_m.group(1).split(","):
            lo, sep, hi = dim.strip().partition("..")
            if not sep:
                errors.append(f"{where}: 非法数组维度 {dim.strip()}")
            else:
                try:
                    if int(lo.strip()) > int(hi.strip()):
                        errors.append(f"{where}: 数组下界大于上界 {dim.strip()}")
                except ValueError:
                    errors.append(f"{where}: 数组边界非整数 {dim.strip()}")
        _check_type_ref(arr_m.group(2), known_types, where, errors)
        return
    if t.lower() not in known_types:
        errors.append(f"{where}: 引用了未声明的类型 '{t}'")


def _parse_var_section_lines(
    lines: list[str],
    target_dict: dict[str, str],
    where: str,
    errors: list[str],
) -> None:
    for raw in lines:
        s = raw.strip()
        if not s or s.startswith("{"):
            continue
        if s.endswith(";"):
            s = s[:-1].strip()
        if ":" not in s:
            continue
        lhs, _, rhs = s.partition(":")
        name_part = lhs.split(" AT ")[0].split("\tAT ")[0].strip()
        if " AT " in lhs.upper():
            name_part = re.split(r"\s+AT\s+", lhs, maxsplit=1, flags=re.IGNORECASE)[0].strip()
        type_part = rhs.split(":=", 1)[0].strip()
        for single_name in [p.strip() for p in name_part.split(",") if p.strip()]:
            if not re.fullmatch(r"[A-Za-z_]\w*", single_name):
                errors.append(f"{where}: 非法变量名 '{single_name}'")
                continue
            key = single_name.lower()
            if key in target_dict:
                errors.append(f"{where}: 重复声明变量 '{single_name}'")
            else:
                target_dict[key] = type_part


def _check_balanced_delimiters(clean: str, where: str, errors: list[str]) -> None:
    for opener, closer, label in (("(", ")", "圆括号"), ("[", "]", "方括号")):
        depth = 0
        for ch in clean:
            if ch == opener:
                depth += 1
            elif ch == closer:
                depth -= 1
                if depth < 0:
                    errors.append(f"{where}: 多余的 '{closer}'（{label}不配对）")
                    break
        if depth > 0:
            errors.append(f"{where}: 未闭合的 '{opener}'（{label}不配对）")


def _check_control_flow_nesting(clean: str, where: str, errors: list[str]) -> None:
    stack: list[str] = []
    token_re = re.compile(
        r"\b(ELSIF|ELSE|END_IF|IF|CASE|END_CASE|FOR|END_FOR|WHILE|END_WHILE|REPEAT|UNTIL|END_REPEAT)\b",
        re.IGNORECASE,
    )
    for m in token_re.finditer(clean):
        tok = m.group(1).upper()
        if tok in {"IF", "CASE", "FOR", "WHILE", "REPEAT"}:
            stack.append(tok)
        elif tok == "ELSIF":
            if not stack or stack[-1] != "IF":
                errors.append(f"{where}: ELSIF 缺少匹配的 IF")
        elif tok == "ELSE":
            if not stack or stack[-1] not in {"IF", "CASE"}:
                errors.append(f"{where}: ELSE 缺少匹配的 IF/CASE")
        elif tok == "UNTIL":
            if not stack or stack[-1] != "REPEAT":
                errors.append(f"{where}: UNTIL 缺少匹配的 REPEAT")
        elif tok.startswith("END_"):
            expected = tok[4:]
            if not stack or stack[-1] != expected:
                actual = stack[-1] if stack else "空"
                errors.append(f"{where}: {tok} 与当前块 '{actual}' 不匹配")
                if expected in stack:
                    while stack and stack[-1] != expected:
                        stack.pop()
                    if stack:
                        stack.pop()
            else:
                stack.pop()
    if stack:
        errors.append(f"{where}: 存在未闭合控制块 {stack}")


def verify_full_st_bundle(files: dict[str, str]) -> dict[str, Any]:
    """Static IEC 61131-3 ST verification across ALL generated .st files (DUTs, GVLs, POUs)."""
    st_files = {k: v for k, v in sorted(files.items()) if k.endswith(".st")}
    errors: list[str] = []
    dut_table: dict[str, dict[str, str]] = {}
    gvl_table: dict[str, tuple[bool, dict[str, str]]] = {}
    pou_table: dict[str, dict[str, Any]] = {}

    # Pass 1: parse declarations of all DUTs, GVLs, and POUs.
    for path, content in st_files.items():
        clean = _strip_st_comments_and_strings(content)
        lines = clean.splitlines()
        rel_parts = path.split("/")
        stem = Path(path).stem

        if "/dut/" in path:
            cur_dut = ""
            decl_lines: list[str] = []
            in_struct = False
            for ln in lines:
                s = ln.strip()
                if not cur_dut:
                    m = re.match(r"^TYPE\s+([A-Za-z_]\w*)\s*:", s, re.IGNORECASE)
                    if m:
                        cur_dut = m.group(1)
                    continue
                if s.upper() == "STRUCT":
                    in_struct = True
                    continue
                if s.upper().startswith("END_STRUCT"):
                    in_struct = False
                    continue
                if s.upper() == "END_TYPE":
                    fields: dict[str, str] = {}
                    _parse_var_section_lines(decl_lines, fields, path, errors)
                    if cur_dut.lower() in dut_table:
                        errors.append(f"{path}: 重复定义的 DUT '{cur_dut}'")
                    dut_table[cur_dut.lower()] = fields
                    cur_dut = ""
                    decl_lines = []
                    continue
                if in_struct:
                    decl_lines.append(ln)
        elif "/gvl/" in path:
            qualified_only = "qualified_only" in content
            vars_map: dict[str, str] = {}
            in_var = False
            var_lines: list[str] = []
            for ln in lines:
                s = ln.strip()
                if s.upper() == "VAR_GLOBAL":
                    in_var = True
                    continue
                if s.upper() == "END_VAR":
                    in_var = False
                    continue
                if in_var:
                    var_lines.append(ln)
            _parse_var_section_lines(var_lines, vars_map, path, errors)
            gvl_table[stem.lower()] = (qualified_only, vars_map)
        elif "/pou/" in path or len(rel_parts) >= 1:
            pou_kind = ""
            pou_name = ""
            ret_type = ""
            pou_vars: dict[str, str] = {}
            sec_lines: list[str] = []
            body_lines: list[str] = []
            in_sec = False
            saw_var_block = False
            for ln in lines:
                s = ln.strip()
                if not pou_name:
                    m = re.match(
                        r"^(FUNCTION_BLOCK|PROGRAM|FUNCTION)\s+([A-Za-z_]\w*)(?:\s*:\s*([A-Za-z_]\w*(?:\[[^\]]+\])?))?",
                        s,
                        re.IGNORECASE,
                    )
                    if m:
                        pou_kind = m.group(1).upper()
                        pou_name = m.group(2)
                        ret_type = (m.group(3) or "").strip()
                    continue
                if re.match(r"^END_(FUNCTION_BLOCK|PROGRAM|FUNCTION)\b", s, re.IGNORECASE):
                    break
                if re.match(r"^(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR)\b", s, re.IGNORECASE):
                    in_sec = True
                    saw_var_block = True
                    sec_lines = []
                    continue
                if s.upper() == "END_VAR":
                    _parse_var_section_lines(sec_lines, pou_vars, path, errors)
                    in_sec = False
                    sec_lines = []
                    continue
                if in_sec:
                    sec_lines.append(ln)
                else:
                    body_lines.append(ln)
            if not pou_name:
                errors.append(f"{path}: 未识别到有效的 PROGRAM / FUNCTION_BLOCK / FUNCTION 头")
            else:
                if pou_name.lower() in pou_table:
                    errors.append(f"{path}: 重复定义的 POU '{pou_name}'")
                pou_table[pou_name.lower()] = {
                    "path": path,
                    "name": pou_name,
                    "kind": pou_kind,
                    "return_type": ret_type,
                    "vars": pou_vars,
                    "body": "\n".join(body_lines),
                    "saw_var_block": saw_var_block,
                }

    known_types = set(dut_table) | {
        k for k, v in pou_table.items() if v["kind"] == "FUNCTION_BLOCK"
    }
    unqualified_gvl_members: set[str] = set()
    for gvl_name, (qualified_only, gvars) in gvl_table.items():
        for vtype in gvars.values():
            _check_type_ref(vtype, known_types, f"GVL {gvl_name}", errors)
        if not qualified_only:
            unqualified_gvl_members.update(gvars.keys())
    for dut_name, fields in dut_table.items():
        for ftype in fields.values():
            _check_type_ref(ftype, known_types, f"DUT {dut_name}", errors)

    # Pass 2: type check POU interfaces + validate POU bodies.
    for pou_key, info in pou_table.items():
        path = info["path"]
        if info["kind"] == "FUNCTION":
            if not info["return_type"]:
                errors.append(f"{path}: FUNCTION 缺少返回类型")
            else:
                _check_type_ref(info["return_type"], known_types, path, errors)
        for vtype in info["vars"].values():
            _check_type_ref(vtype, known_types, path, errors)

        body = info["body"]
        _check_balanced_delimiters(body, path, errors)
        _check_control_flow_nesting(body, path, errors)
        if _PAREN_LHS_ASSIGN_RE.search(body):
            errors.append(f"{path}: 检测到非法左值表达式赋值 `) :=`")

        visible_roots = (
            set(info["vars"].keys())
            | set(gvl_table.keys())
            | unqualified_gvl_members
            | set(pou_table.keys())
            | {k.lower() for k in _IEC_KEYWORDS}
            | {k.lower() for k in _IEC_BUILTINS}
        )
        if info["kind"] == "FUNCTION":
            visible_roots.add(pou_key)

        body_norm = re.sub(r"\bW?STRING#\s*", " 0 ", body, flags=re.IGNORECASE)
        body_norm = _TYPED_LITERAL_RE.sub(" 0 ", body_norm)
        body_norm = _BASED_NUM_RE.sub(" 0 ", body_norm)
        body_norm = _strip_named_call_pins(body_norm)
        # Remove CASE labels like `10:` or `10, 20:` and check remaining dotted chains.
        for chain_m in re.finditer(r"(?<![A-Za-z0-9_.])([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)", body_norm):
            chain = chain_m.group(1)
            parts = chain.split(".")
            root_id = parts[0]
            root_low = root_id.lower()
            if root_low in visible_roots or _TYPE_CONVERSION_RE.fullmatch(root_id):
                if root_low in gvl_table and len(parts) >= 2:
                    _, gvars = gvl_table[root_low]
                    member_low = parts[1].lower()
                    if member_low not in gvars:
                        errors.append(f"{path}: GVL '{root_id}' 不存在成员 '{parts[1]}'")
                continue
            errors.append(f"{path}: 未声明的标识符 '{root_id}'（于 '{chain}'）")

    ext_compiler = None
    plc_bin = shutil.which("plc")
    if plc_bin:
        ext_compiler = {"name": "rusty", "path": plc_bin}

    return {
        "checked": True,
        "passed": len(errors) == 0,
        "scope": "full_bundle",
        "engine": "opencontrol_st_static_analyzer",
        "external_compiler": ext_compiler,
        "files_checked": len(st_files),
        "duts_checked": len(dut_table),
        "gvls_checked": len(gvl_table),
        "pous_checked": len(pou_table),
        "error_count": len(errors),
        "errors": errors[:50],
    }


def verify_core_st_with_ironplc(files: dict[str, str]) -> dict[str, Any]:
    """Run real ironplcc.exe compilation on a pure IEC 61131-3 subset generated from the bundle."""
    scope_detail = "Real generated AF_ReadSysTime.st + AF_DiffTime.st + Task_Main"
    if not _IRONPLC_BIN.is_file():
        return {
            "checked": False,
            "passed": False,
            "scope": "helpers_only",
            "scope_detail": scope_detail,
            "reason": "未检测到本机 ironplcc.exe，跳过第三方编译检查",
        }
    if hashlib.sha256(_IRONPLC_BIN.read_bytes()).hexdigest() != _IRONPLC_SHA256:
        return {
            "checked": False,
            "passed": False,
            "scope": "helpers_only",
            "scope_detail": scope_detail,
            "reason": "ironplcc.exe 哈希不匹配，拒绝执行",
        }

    # Actually compile real generated pure IEC 61131-3 helper POUs emitted in this bundle!
    helper_parts: list[str] = []
    for rel in sorted(files):
        if rel.endswith(("/AF_ReadSysTime.st", "/AF_DiffTime.st")):
            helper_parts.append(files[rel])
    if not helper_parts:
        return {
            "checked": False,
            "passed": False,
            "scope": "helpers_only",
            "scope_detail": scope_detail,
            "reason": "产物中未找到纯 IEC 61131-3 辅助函数",
        }
    ansi_re = __import__("re").compile(r"\x1b\[[0-9;]*m")
    # Convert // comments to IEC (* ... *) only in the temporary probe file so strict Ed.2 parsers pass.
    def _to_iec_comments(text: str) -> str:
        lines = []
        for ln in text.splitlines():
            if "//" in ln:
                code, _, cmt = ln.partition("//")
                lines.append(f"{code}(* {cmt.strip()} *)")
            else:
                lines.append(ln)
        return "\n".join(lines)

    harness = "\n".join([
        *[_to_iec_comments(part) for part in helper_parts],
        "PROGRAM OpenControlVerify",
        "VAR",
        "    dtNow : DT := DT#1970-01-01-00:00:00;",
        "    tDiff : TIME := T#0ms;",
        "END_VAR",
        "dtNow := AF_ReadSysTime();",
        "tDiff := AF_DiffTime(in1 := dtNow, in2 := dtNow);",
        "END_PROGRAM",
        "CONFIGURATION VerifyCfg",
        "RESOURCE VerifyRes ON PLC",
        "TASK Task_Main(INTERVAL := T#10ms, PRIORITY := 10);",
        "PROGRAM MainInst WITH Task_Main : OpenControlVerify;",
        "END_RESOURCE",
        "END_CONFIGURATION",
        "",
    ])
    with TemporaryDirectory(prefix="oc-iron-") as tmp:
        root = Path(tmp)
        src = root / "verify.st"
        out = root / "verify.iplc"
        src.write_text(harness, encoding="utf-8")
        try:
            proc = subprocess.run(
                [str(_IRONPLC_BIN), "compile", "-o", str(out), str(src)],
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=12,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"checked": False, "passed": False, "reason": f"ironplcc 执行失败: {exc}"}
        if proc.returncode != 0:
            raw_msg = ansi_re.sub("", proc.stderr or proc.stdout or "编译失败")
            # Normalize temporary directory path so manifest.json stays byte-for-byte deterministic!
            raw_msg = raw_msg.replace(str(src), "verify.st").replace(f"\\\\?\\{src}", "verify.st")
            return {
                "checked": True,
                "passed": False,
                "version": "0.241.0",
                "scope": "helpers_only",
                "scope_detail": scope_detail,
                "reason": raw_msg.strip()[:400],
            }
    return {
        "checked": True,
        "passed": True,
        "version": "0.241.0",
        "scope": "helpers_only",
        "scope_detail": scope_detail,
        "reason": "",
    }
