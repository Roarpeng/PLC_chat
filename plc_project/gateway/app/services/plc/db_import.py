"""SCL DATA_BLOCK text -> Canvas DB block import (contract docs/24 B 线).

``parse_db_scl`` reads the TIA-exported SCL dialect of a global DB::

    DATA_BLOCK "DB1900_Communication_PC"
    { S7_Optimized_Access := 'FALSE' }
    VERSION : 0.1
       STRUCT
          Send : Struct          // nested -> dotted path Send.Heart
             Heart : Bool;   // 心跳
             Spare : Array[0..21] of Byte;
          END_STRUCT;
       END_STRUCT;

    BEGIN
       Send.Heart := TRUE;
    END_DATA_BLOCK

Nested ``Struct`` members flatten to dotted paths (``Send.Heart``),
``Array[a..b] of X`` keeps its textual type, ``//`` (and ``(* *)``) line
comments become variable comments, and ``BEGIN`` assignments land both in
``initial_assignments`` and on the matching interface entry's
``initial_value``. The original unit text is preserved as ``scl_body`` so
``db_to_canvas_block`` can carry it verbatim onto the canvas block.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# Name : Rest — Rest may be Struct / Array[..] of X / simple type [:= initial].
_MEMBER_RE = re.compile(r'^(?:"([^"]+)"|([A-Za-z_]\w*))\s*:\s*(.+)$')
_HEADER_RE = re.compile(r'(?i)^DATA_BLOCK\s+(?:"([^"]+)"|([A-Za-z_]\w*))')
_OPT_ACCESS_RE = re.compile(r"(?i)\bS7_Optimized_Access\s*:=\s*['\"]?(TRUE|FALSE)['\"]?")
_ARRAY_OF_STRUCT_RE = re.compile(r"(?i)^Array\s*\[[^\]]+\]\s*of\s+Struct$")
_ASSIGN_RE = re.compile(
    r'^((?:"[^"]+"|[A-Za-z_]\w*)(?:\.(?:"[^"]+"|[A-Za-z_]\w*)|\[\d+\])*)\s*:=\s*(.+?);?\s*$'
)


class DBImportRejected(ValueError):
    """Import rejected before any canvas mutation; the router maps it to HTTP 400."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _strip_multiline_block_comments(text: str) -> str:
    """Blank out multiline ``(* ... *)`` comments while preserving newlines and single-line comments."""
    out: list[str] = []
    i = 0
    n = len(text)
    quote: str | None = None
    in_line_comment = False

    while i < n:
        ch = text[i]
        if in_line_comment:
            out.append(ch)
            if ch == "\n":
                in_line_comment = False
            i += 1
            continue
        if quote is not None:
            out.append(ch)
            if quote == "'" and ch == "$" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and text[i + 1] == "'":
                    out.append(text[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            in_line_comment = True
            out.append("//")
            i += 2
            continue
        if ch == "(" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*)", i + 2)
            span_end = n if end == -1 else end + 2
            segment = text[i:span_end]
            if "\n" in segment or end == -1:
                out.extend("\n" if c == "\n" else " " for c in segment)
            else:
                out.append(segment)
            i = span_end
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _strip_attribute_pragmas(code: str) -> str:
    """Remove TIA attribute pragmas ``{ ... }`` outside quoted literals."""
    out: list[str] = []
    i = 0
    n = len(code)
    quote: str | None = None
    while i < n:
        ch = code[i]
        if quote is not None:
            out.append(ch)
            if quote == "'" and ch == "$" and i + 1 < n:
                out.append(code[i + 1])
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and code[i + 1] == "'":
                    out.append(code[i + 1])
                    i += 2
                    continue
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "{":
            j = i + 1
            p_quote: str | None = None
            while j < n:
                pch = code[j]
                if p_quote is not None:
                    if p_quote == "'" and pch == "$" and j + 1 < n:
                        j += 2
                        continue
                    if pch == p_quote:
                        if p_quote == "'" and j + 1 < n and code[j + 1] == "'":
                            j += 2
                            continue
                        p_quote = None
                else:
                    if pch in ("'", '"'):
                        p_quote = pch
                    elif pch == "}":
                        j += 1
                        break
                j += 1
            out.append(" ")
            i = j
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _comment_slash_index(code: str) -> int:
    """Index of a ``//`` comment start that is not inside a single- or double-quoted literal."""
    quote: str | None = None
    i = 0
    n = len(code)
    while i < n - 1:
        ch = code[i]
        if quote is not None:
            if quote == "'" and ch == "$":
                i += 2
                continue
            if ch == quote:
                if quote == "'" and i + 1 < n and code[i + 1] == "'":
                    i += 2
                    continue
                quote = None
        else:
            if ch in ("'", '"'):
                quote = ch
            elif ch == "/" and code[i + 1] == "/":
                return i
        i += 1
    return -1


def _split_line_comment(line: str) -> tuple[str, str]:
    """Split one SCL line into (code, comment); strips // and (* *) comments."""
    code = line
    comment = ""
    while True:
        block = re.search(r"\(\*(.*?)\*\)", code)
        if not block:
            break
        if not comment:
            comment = block.group(1).strip()
        code = code[: block.start()] + code[block.end() :]
    idx = _comment_slash_index(code)
    if idx >= 0:
        inline = code[idx + 2 :].strip()
        comment = inline or comment
        code = code[:idx]
    return code, comment.strip()


def _norm_type(raw: str) -> str:
    """Normalize a type spelling: ``Array [ 0 .. 21 ] of Byte`` -> ``Array[0..21] of Byte``."""
    t = re.sub(r"\s+", " ", raw.strip())
    t = re.sub(r"\s*\[\s*", "[", t)
    t = re.sub(r"\s*\]", "]", t)
    t = re.sub(r"\s*\.\.\s*", "..", t)
    t = re.sub(r"(?i)\]\s*of\b", "] of", t)
    t = re.sub(r"(?i)^array\b", "Array", t)
    t = re.sub(r"(?i)\bof\b", "of", t)
    return t.strip()


def _parse_struct_members(
    lines: list[str], idx: int, prefix: str, interface: list[dict[str, Any]]
) -> int:
    """Parse STRUCT members from ``lines[idx:]`` until the matching END_STRUCT.

    ``lines[idx]`` is the first member line (the STRUCT keyword itself was
    consumed by the caller). Returns the index just past the END_STRUCT line.
    Nested Structs recurse and emit dotted-path leaf variables.
    """
    i = idx
    while i < len(lines):
        code, comment = _split_line_comment(lines[i])
        stripped = _strip_attribute_pragmas(code).strip()
        if not stripped:
            i += 1
            continue
        if stripped.upper().rstrip(";").strip() == "END_STRUCT":
            return i + 1
        match = _MEMBER_RE.match(stripped)
        if match:
            var = (match.group(1) or match.group(2) or "").strip()
            rest = match.group(3).strip()
            initial = ""
            if ":=" in rest:
                rest, initial = (part.strip() for part in rest.split(":=", 1))
                initial = initial.rstrip(";").strip()
            rest = rest.rstrip(";").strip()
            full = f"{prefix}.{var}" if prefix else var
            if rest.upper() == "STRUCT":
                i = _parse_struct_members(lines, i + 1, full, interface)
                continue
            if _ARRAY_OF_STRUCT_RE.match(rest):
                interface.append(
                    {
                        "name": full,
                        "data_type": _norm_type(rest),
                        "comment": comment,
                        "initial_value": initial,
                        "section": "VAR",
                    }
                )
                # Consume inner Struct ... END_STRUCT so it does not truncate the enclosing Struct.
                i = _parse_struct_members(lines, i + 1, full, [])
                continue
            interface.append(
                {
                    "name": full,
                    "data_type": _norm_type(rest),
                    "comment": comment,
                    "initial_value": initial,
                    "section": "VAR",
                }
            )
        i += 1
    return i  # unterminated STRUCT — tolerate and stop at unit end


def _norm_assign_path(raw_path: str) -> str:
    return re.sub(r'"([^"]+)"', r"\1", raw_path)


def _parse_one_db(lines: list[str], raw_lines: list[str] | None = None) -> dict[str, Any]:
    """Parse one DATA_BLOCK unit; ``lines[0]`` is the DATA_BLOCK header line."""
    code, _ = _split_line_comment(lines[0])
    header = _HEADER_RE.match(code.strip())
    if header is None:
        raise DBImportRejected(
            "DB_PARSE_FAILED", f"DATA_BLOCK 头无法解析：{code.strip()!r}"
        )
    name = header.group(1) or header.group(2) or ""

    optimized_access = "TRUE"
    interface: list[dict[str, Any]] = []
    struct_seen = False
    i = 1
    while i < len(lines):
        line_code, _ = _split_line_comment(lines[i])
        opt_match = _OPT_ACCESS_RE.search(line_code)
        if opt_match:
            optimized_access = opt_match.group(1).upper()
        stripped = _strip_attribute_pragmas(line_code).strip().rstrip(";").strip()
        if stripped.upper() == "STRUCT":
            struct_seen = True
            i = _parse_struct_members(lines, i + 1, "", interface)
            break
        if stripped.upper() == "BEGIN":
            break
        i += 1

    initial_assignments: dict[str, str] = {}
    var_by_path = {v["name"]: v for v in interface}
    in_begin = False
    for line in lines[i:]:
        line_code, _ = _split_line_comment(line)
        stripped = line_code.strip()
        if not stripped:
            continue
        keyword = stripped.upper().rstrip(";").strip()
        if keyword == "BEGIN":
            in_begin = True
            continue
        if keyword.startswith("END_DATA_BLOCK"):
            in_begin = False
            continue
        if not in_begin:
            continue
        assign = _ASSIGN_RE.match(stripped)
        if assign:
            raw_path, value = assign.group(1), assign.group(2).strip()
            path = _norm_assign_path(raw_path)
            initial_assignments[path] = value
            target = var_by_path.get(path)
            if target is not None and not target["initial_value"]:
                target["initial_value"] = value

    if not interface and not struct_seen:
        raise DBImportRejected(
            "DB_PARSE_FAILED", f"DB {name!r} 未解析到 STRUCT 成员（无变量）"
        )

    body_lines = raw_lines if raw_lines is not None else lines
    return {
        "name": name,
        "optimized_access": optimized_access,
        "interface": interface,
        "initial_assignments": initial_assignments,
        "scl_body": "\n".join(body_lines).strip(),
    }


def _split_db_units(text: str) -> list[tuple[list[str], list[str]]]:
    """Split text into DATA_BLOCK units as ``(cleaned_lines, raw_lines)`` pairs."""
    cleaned = _strip_multiline_block_comments(text)
    raw_all = text.splitlines()
    clean_all = cleaned.splitlines()
    units: list[tuple[list[str], list[str]]] = []
    cur_clean: list[str] | None = None
    cur_raw: list[str] | None = None
    for clean_line, raw_line in zip(clean_all, raw_all):
        code, _ = _split_line_comment(clean_line)
        if re.match(r"(?i)^\s*DATA_BLOCK\b", code):
            if cur_clean is not None and cur_raw is not None:
                units.append((cur_clean, cur_raw))
            cur_clean = [clean_line]
            cur_raw = [raw_line]
        elif cur_clean is not None and cur_raw is not None:
            cur_clean.append(clean_line)
            cur_raw.append(raw_line)
    if cur_clean is not None and cur_raw is not None:
        units.append((cur_clean, cur_raw))
    return units


def parse_db_scl_all(text: str) -> list[dict[str, Any]]:
    """Parse every DATA_BLOCK unit in ``text`` (external-source files may hold several)."""
    units = _split_db_units(text)
    if not units:
        raise DBImportRejected(
            "DB_PARSE_FAILED", "文本中未找到 DATA_BLOCK 声明（SCL DB 导入需要 DATA_BLOCK 单元）"
        )
    return [_parse_one_db(clean_unit, raw_unit) for clean_unit, raw_unit in units]


def parse_db_scl(text: str) -> dict[str, Any]:
    """Parse SCL DATA_BLOCK text -> ``{name, interface, initial_assignments, scl_body}``.

    interface entries: ``{name: 点路径(Send.Heart), data_type, comment,
    initial_value, section: "VAR"}``; ``initial_assignments`` maps raw BEGIN
    paths (incl. array elements like ``Send.Spare[0]``) to raw value text.
    """
    return parse_db_scl_all(text)[0]


def read_db_text(path: str | Path) -> str:
    """Read an exported .scl/.txt DB file; TIA exports may be UTF-8 (BOM) or ANSI/GBK."""
    data = Path(path).read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")
