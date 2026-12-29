"""Unified engineering document parsing and provenance store for AF Blueprint projects.

Supports three core engineering document families:
1. Excel / CSV IO tables (``.xlsx``, ``.xlsm``, ``.csv``)
2. TIA Portal printed PDFs (PLC Tag tables & Standard-Access DB tables via ``pdf_import``)
3. Host-computer communication tables (``.xlsx``, ``.xlsm``, ``.csv``, ``.scl``, ``.db``, ``.txt``)

All parsing happens strictly in memory before any persistent write; rows that cannot be
used at all (a physical IO point without a name, duplicate physical addresses, a direction
column that contradicts the address, overlapping DB byte.bit offsets) fail closed with
structured diagnostics pointing to the exact file, sheet, and row.

Only physical IO (``%I`` / ``%Q``) is ever adopted from an IO table. Variables that are not
physical IO — bit-memory intermediates (``%M…``), DB variables, symbols without an address —
are counted (``non_io_count``) and dropped; they are not a defect in the document and must
not stop the workflow (product decision 2026-12-07).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import uuid
from pathlib import Path
from typing import Any

from gateway.app.services.plc import blueprint_projects, db_import, pdf_import, station_workspace
from plc_engine.af.station.spec import SpecError

SUPPORTED_EXTENSIONS = frozenset({".xlsx", ".xlsm", ".csv", ".pdf", ".scl", ".txt", ".db"})
VALID_DOC_KINDS = frozenset({"auto", "io_excel", "tia_pdf", "host_comm", "db_scl"})

_IO_ADDR_NORM_RE = re.compile(r"^%?([IQ])([XBWD]?)(\d+(?:\.\d+)?)$", re.IGNORECASE)
#: An address that was *meant* to be physical IO but is malformed (``%I10``, ``%IB0.1``): not adopted,
#: but worth a warning because a real IO point may have been lost to a typo.
_IO_LIKE_RE = re.compile(r"^%?[IQ](?![A-Za-z_])", re.IGNORECASE)
_NON_IO_WARNING_LIMIT = 20
_OFFSET_RE = re.compile(r"^(\d+)(?:\.(\d))?$")
_ARRAY_TYPE_RE = re.compile(r"^Array\[(-?\d+)\.\.(-?\d+)\]\s+of\s+([A-Za-z0-9_]+(?:\[\d+\])?)$", re.IGNORECASE)
_STRING_TYPE_RE = re.compile(r"^String(?:\[(\d+)\])?$", re.IGNORECASE)
_MAX_XLSX_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
_MAX_XLSX_ZIP_ENTRIES = 500
_MAX_TABULAR_SHEETS = 40
_MAX_TABULAR_ROWS = 50_000
_MAX_TABULAR_COLS = 256
_WINDOWS_ILLEGAL_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

_IO_HEADER_ALIASES: dict[str, str] = {
    "name": "name",
    "tag name": "name",
    "tagname": "name",
    "symbol": "name",
    "symbol name": "name",
    "变量名": "name",
    "标签": "name",
    "标签名": "name",
    "符号": "name",
    "符号名": "name",
    "信号名": "name",
    "点位名": "name",
    "path": "path",
    "路径": "path",
    "tag table": "path",
    "data type": "data_type",
    "datatype": "data_type",
    "type": "data_type",
    "数据类型": "data_type",
    "类型": "data_type",
    "logical address": "logical_address",
    "logicaladdress": "logical_address",
    "logicaladdress(absolute)": "logical_address",
    "address": "logical_address",
    "io address": "logical_address",
    "plc address": "logical_address",
    "地址": "logical_address",
    "物理地址": "logical_address",
    "io地址": "logical_address",
    "plc地址": "logical_address",
    "点位地址": "logical_address",
    "dir": "dir",
    "direction": "dir",
    "io type": "dir",
    "方向": "dir",
    "输入输出": "dir",
    "信号类型": "dir",
    "comment": "comment",
    "description": "comment",
    "desc": "comment",
    "label": "comment",
    "注释": "comment",
    "说明": "comment",
    "描述": "comment",
    "备注": "comment",
    "station": "station",
    "station_hint": "station",
    "工站": "station",
    "工位": "station",
    "区域": "station",
}

_HOST_HEADER_ALIASES: dict[str, str] = {
    "db": "db_name",
    "db_name": "db_name",
    "dbname": "db_name",
    "数据块": "db_name",
    "块名": "db_name",
    "section": "section",
    "struct": "section",
    "结构": "section",
    "分组": "section",
    "direction": "direction",
    "dir": "direction",
    "方向": "direction",
    "流向": "direction",
    "读写": "direction",
    "field": "field_name",
    "field_name": "field_name",
    "fieldname": "field_name",
    "name": "field_name",
    "tag": "field_name",
    "变量名": "field_name",
    "字段": "field_name",
    "字段名": "field_name",
    "信号名": "field_name",
    "data type": "data_type",
    "datatype": "data_type",
    "data_type": "data_type",
    "type": "data_type",
    "数据类型": "data_type",
    "类型": "data_type",
    "offset": "offset",
    "byte.bit": "offset",
    "address": "offset",
    "偏移": "offset",
    "偏移量": "offset",
    "字节偏移": "offset",
    "地址": "offset",
    "default": "default",
    "start value": "default",
    "init": "default",
    "默认值": "default",
    "初始值": "default",
    "comment": "comment",
    "description": "comment",
    "label": "comment",
    "说明": "comment",
    "注释": "comment",
    "描述": "comment",
}

_TYPE_CANONICAL: dict[str, str] = {
    "bool": "Bool",
    "byte": "Byte",
    "word": "Word",
    "dword": "DWord",
    "int": "Int",
    "dint": "DInt",
    "uint": "UInt",
    "usint": "USInt",
    "sint": "SInt",
    "udint": "UDInt",
    "real": "Real",
    "lreal": "LReal",
    "time": "Time",
    "char": "Char",
    "string": "String",
}

_BIT_SIZES: dict[str, int] = {
    "Bool": 1,
    "Byte": 8,
    "USInt": 8,
    "SInt": 8,
    "Char": 8,
    "Word": 16,
    "Int": 16,
    "UInt": 16,
    "DWord": 32,
    "DInt": 32,
    "UDInt": 32,
    "Real": 32,
    "Time": 32,
    "LReal": 64,
}


def _norm_header(raw: Any) -> str:
    return " ".join(str(raw or "").strip().lower().split())


def _cell_str(raw: Any) -> str:
    if raw is None:
        return ""
    return str(raw).strip()


def _canon_type(raw: str) -> str:
    text = raw.strip()
    if not text:
        return ""
    lower = text.lower()
    if lower in _TYPE_CANONICAL:
        return _TYPE_CANONICAL[lower]
    m_str = _STRING_TYPE_RE.match(text)
    if m_str:
        return f"String[{m_str.group(1)}]" if m_str.group(1) else "String"
    m_arr = _ARRAY_TYPE_RE.match(text)
    if m_arr:
        elem = _canon_type(m_arr.group(3)) or m_arr.group(3)
        return f"Array[{m_arr.group(1)}..{m_arr.group(2)}] of {elem}"
    return text


def _bit_size(dtype: str) -> int | None:
    if dtype in _BIT_SIZES:
        return _BIT_SIZES[dtype]
    m_str = _STRING_TYPE_RE.match(dtype)
    if m_str:
        length = int(m_str.group(1)) if m_str.group(1) else 254
        return (length + 2) * 8
    m_arr = _ARRAY_TYPE_RE.match(dtype)
    if m_arr:
        lo, hi = int(m_arr.group(1)), int(m_arr.group(2))
        elem_type = _canon_type(m_arr.group(3))
        elem = _bit_size(elem_type)
        if elem is not None and hi >= lo:
            if elem_type == "Bool":
                return hi - lo + 1
            return (hi - lo + 1) * max(elem, 8)
    return None


def _normalize_io_address(raw: str) -> tuple[str, str, str] | None:
    """Return ``(normalized_address, dir, width)`` or ``None``."""
    text = raw.strip().upper().replace(" ", "")
    m = _IO_ADDR_NORM_RE.match(text)
    if not m:
        return None
    direction, width, num = m.group(1), m.group(2), m.group(3)
    if width in ("", "X"):
        if "." not in num:
            return None
        byte_s, bit_s = num.split(".", 1)
        bit_no = int(bit_s)
        if bit_no > 7:
            return None
        return f"%{direction}{int(byte_s)}.{bit_no}", direction, ""
    if "." in num:
        return None
    return f"%{direction}{width}{int(num)}", direction, width


def _infer_type_from_addr(width: str) -> str:
    if width in ("", "X"):
        return "Bool"
    if width == "B":
        return "Byte"
    if width == "W":
        return "Int"
    if width == "D":
        return "Real"
    return "Bool"


def _normalize_dir(raw: str) -> str | None:
    text = raw.strip().upper()
    if text in {"I", "IN", "INPUT", "DI", "AI", "输入"}:
        return "I"
    if text in {"Q", "O", "OUT", "OUTPUT", "DO", "AQ", "输出"}:
        return "Q"
    return None


def _sanitize_filename(filename: str | None) -> str:
    raw = (filename or "upload").replace("\\", "/")
    base = raw.rsplit("/", 1)[-1].strip()
    cleaned = _WINDOWS_ILLEGAL_CHARS_RE.sub("_", base).strip(". ")
    return cleaned or "upload"


def _read_tabular_sheets(data: bytes, filename: str) -> list[tuple[str, list[list[Any]]]]:
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        decoded = None
        for enc in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
            try:
                decoded = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if decoded is None:
            raise SpecError(f"{filename}: CSV 编码无法识别（仅支持 UTF-8 / GBK）", code="doc_encoding_error", file=filename)
        rows: list[list[Any]] = []
        try:
            for idx, row in enumerate(csv.reader(io.StringIO(decoded)), 1):
                if idx > _MAX_TABULAR_ROWS:
                    raise SpecError(
                        f"{filename}: CSV 行数超过上限 {_MAX_TABULAR_ROWS}",
                        code="doc_too_large",
                        file=filename,
                    )
                if len(row) > _MAX_TABULAR_COLS:
                    raise SpecError(
                        f"{filename}: CSV 列数超过上限 {_MAX_TABULAR_COLS}",
                        code="doc_too_large",
                        file=filename,
                    )
                rows.append(list(row))
        except csv.Error as exc:
            raise SpecError(f"{filename}: CSV 格式错误: {exc}", code="doc_parse_failed", file=filename) from exc
        return [("CSV", rows)]

    from zipfile import BadZipFile, ZipFile
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        with ZipFile(io.BytesIO(data), "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_XLSX_ZIP_ENTRIES:
                raise SpecError(
                    f"{filename}: Excel 归档条目数 ({len(infos)}) 超过上限 {_MAX_XLSX_ZIP_ENTRIES}",
                    code="doc_too_large",
                    file=filename,
                )
            total_uncompressed = sum(max(0, info.file_size) for info in infos)
            if total_uncompressed > _MAX_XLSX_UNCOMPRESSED_BYTES:
                raise SpecError(
                    f"{filename}: Excel 解压总大小超过 100 MB 上限",
                    code="doc_too_large",
                    file=filename,
                )
    except (BadZipFile, OSError) as exc:
        raise SpecError(f"{filename}: 无法打开 Excel 工作簿: {exc}", code="doc_parse_failed", file=filename) from exc

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (InvalidFileException, BadZipFile, OSError, KeyError) as exc:
        raise SpecError(f"{filename}: 无法打开 Excel 工作簿: {exc}", code="doc_parse_failed", file=filename) from exc

    sheets: list[tuple[str, list[list[Any]]]] = []
    try:
        if len(wb.sheetnames) > _MAX_TABULAR_SHEETS:
            raise SpecError(
                f"{filename}: Excel 工作表数 ({len(wb.sheetnames)}) 超过上限 {_MAX_TABULAR_SHEETS}",
                code="doc_too_large",
                file=filename,
            )
        for title in wb.sheetnames:
            ws = wb[title]
            sheet_rows: list[list[Any]] = []
            for idx, r in enumerate(ws.iter_rows(values_only=True), 1):
                if idx > _MAX_TABULAR_ROWS:
                    raise SpecError(
                        f"{filename} [{title}]: 工作表行数超过上限 {_MAX_TABULAR_ROWS}",
                        code="doc_too_large",
                        file=filename,
                    )
                row_list = list(r)
                if len(row_list) > _MAX_TABULAR_COLS:
                    raise SpecError(
                        f"{filename} [{title}]: 工作表列数超过上限 {_MAX_TABULAR_COLS}",
                        code="doc_too_large",
                        file=filename,
                    )
                sheet_rows.append(row_list)
            sheets.append((title, sheet_rows))
    finally:
        wb.close()
    return sheets


def _detect_tabular_kind(sheets: list[tuple[str, list[list[Any]]]]) -> str:
    for _, rows in sheets:
        for row in rows[:25]:
            normed = {_norm_header(c) for c in row if _cell_str(c)}
            has_host_cols = any(h in normed for h in ("offset", "偏移", "偏移量", "byte.bit", "db", "db_name", "数据块", "field", "字段", "字段名"))
            has_io_addr = any(h in normed for h in ("logical address", "logicaladdress", "物理地址", "io地址", "plc地址"))
            if has_host_cols and not has_io_addr:
                return "host_comm"
    return "io_excel"


def detect_doc_kind(filename: str, data: bytes, hint: str = "auto") -> str:
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise SpecError(
            f"不支持的文件类型 {suffix or '(无后缀)'}，支持: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
            code="unsupported_doc_type",
            file=filename,
        )
    if hint not in VALID_DOC_KINDS:
        raise SpecError(f"不支持的资料类型声明: {hint}", code="invalid_doc_kind", file=filename)
    if hint != "auto":
        return hint
    if suffix == ".pdf":
        return "tia_pdf"
    if suffix in {".scl", ".db", ".txt"}:
        return "db_scl"

    sheets = _read_tabular_sheets(data, filename)
    return _detect_tabular_kind(sheets)


def _find_header(rows: list[list[Any]], aliases: dict[str, str], required: set[str]) -> tuple[int, dict[int, str]] | None:
    for r_idx, row in enumerate(rows[:25]):
        mapping: dict[int, str] = {}
        for c_idx, cell in enumerate(row):
            field = aliases.get(_norm_header(cell))
            if field and field not in mapping.values():
                mapping[c_idx] = field
        if required <= set(mapping.values()):
            return r_idx, mapping
    return None


def parse_io_spreadsheet_bytes(
    data: bytes,
    filename: str,
    *,
    sheets: list[tuple[str, list[list[Any]]]] | None = None,
) -> dict[str, Any]:
    """Parse an Excel/CSV IO table strictly in memory with provenance and duplicate checks.

    Only physical IO (``%I`` / ``%Q``) rows become entries. Every other named row is a non-IO
    variable: counted in ``non_io_count`` and dropped, never a reason to reject the document.
    """
    sheets = sheets if sheets is not None else _read_tabular_sheets(data, filename)
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    non_io_rows: list[tuple[str, int, str, str]] = []
    seen_addrs: dict[str, tuple[str, int]] = {}
    matched_sheets = 0

    for sheet_name, rows in sheets:
        found = _find_header(rows, _IO_HEADER_ALIASES, {"name", "logical_address"})
        if found is None:
            continue
        matched_sheets += 1
        hdr_row, mapping = found
        for row_idx in range(hdr_row + 1, len(rows)):
            raw_row = rows[row_idx]
            excel_row = row_idx + 1
            if not any(_cell_str(c) for c in raw_row):
                continue
            if _find_header([raw_row], _IO_HEADER_ALIASES, {"name", "logical_address"}) is not None:
                continue
            raw_map = {field: _cell_str(raw_row[col]) if col < len(raw_row) else "" for col, field in mapping.items()}
            name = raw_map.get("name", "")
            raw_addr = raw_map.get("logical_address", "")
            if not name and not raw_addr:
                continue
            normed = _normalize_io_address(raw_addr)
            if normed is None:
                # 不是物理 IO 的变量（%M 中间变量、DB 变量、没写地址的符号）不采用，只计数。
                non_io_rows.append((sheet_name, excel_row, name, raw_addr))
                continue
            if not name:
                errors.append({
                    "code": "io_missing_name",
                    "file": filename,
                    "sheet": sheet_name,
                    "row": excel_row,
                    "column": "name",
                    "message": f"{filename} [{sheet_name}] 第 {excel_row} 行缺少变量名",
                })
                continue
            addr, addr_dir, width = normed
            raw_dir = raw_map.get("dir", "")
            if raw_dir:
                explicit_dir = _normalize_dir(raw_dir)
                if explicit_dir is None or explicit_dir != addr_dir:
                    errors.append({
                        "code": "io_direction_mismatch",
                        "file": filename,
                        "sheet": sheet_name,
                        "row": excel_row,
                        "column": "dir",
                        "message": f"{filename} [{sheet_name}] 第 {excel_row} 行方向 {raw_dir!r} 与地址 {addr} 不一致",
                    })
                    continue
            if addr in seen_addrs:
                prev_sheet, prev_row = seen_addrs[addr]
                errors.append({
                    "code": "duplicate_io_address",
                    "file": filename,
                    "sheet": sheet_name,
                    "row": excel_row,
                    "column": "logical_address",
                    "message": f"{filename} [{sheet_name}] 第 {excel_row} 行物理地址 {addr} 与 [{prev_sheet}] 第 {prev_row} 行重复",
                })
                continue
            seen_addrs[addr] = (sheet_name, excel_row)
            dtype = _canon_type(raw_map.get("data_type", "")) or _infer_type_from_addr(width)
            entries.append({
                "id": f"io_{uuid.uuid4().hex[:10]}",
                "name": name,
                "logical_address": addr,
                "dir": addr_dir,
                "data_type": dtype,
                "comment": raw_map.get("comment", ""),
                "station_hint": raw_map.get("station", ""),
                "path": raw_map.get("path", "") or sheet_name,
                "source_file": filename,
                "source_sheet": sheet_name,
                "source_row": excel_row,
            })

    if matched_sheets == 0:
        raise SpecError(
            f"{filename}: 未识别到包含“变量名/Name”与“地址/Logical Address”的 IO 表头",
            code="io_header_missing",
            file=filename,
        )
    if errors:
        raise SpecError(errors[0]["message"], diagnostics=errors, code=errors[0]["code"], file=filename)
    non_io_count = len(non_io_rows)
    if not entries and not non_io_count:
        raise SpecError(f"{filename}: IO 表中没有有效点位行", code="io_empty", file=filename)
    warnings: list[str] = []
    if not entries:
        warnings.append(f"{filename}: 没有解析到物理 IO 变量（%I/%Q），{non_io_count} 个非 IO 变量未采用")
    suspicious = [
        f"[{sheet}] 第 {row} 行 {name or '(未命名)'} 地址 {raw_addr!r}"
        for sheet, row, name, raw_addr in non_io_rows
        if raw_addr and _IO_LIKE_RE.match(raw_addr.replace(" ", ""))
    ]
    if suspicious:
        shown = "；".join(suspicious[:_NON_IO_WARNING_LIMIT])
        if len(suspicious) > _NON_IO_WARNING_LIMIT:
            shown += f"；等 {len(suspicious)} 条"
        warnings.append(f"{filename}: 以下变量地址像物理 IO 但写法不合法，已按非 IO 变量处理（未采用）：{shown}")
    return {"io_entries": entries, "host_comm": [], "db_blocks": [], "non_io_count": non_io_count, "warnings": warnings}


def _infer_comm_direction(section: str, field_name: str, raw_dir: str = "") -> str:
    text = f"{raw_dir} {section} {field_name}".lower()
    if any(k in text for k in ("par", "param", "参数", "配方", "recipe", "setting")):
        return "param"
    if any(k in text for k in ("sts", "status", "send", "tohost", "to_host", "plc->host", "plc->", "状态", "反馈", "上报")):
        return "status"
    if any(k in text for k in ("cmd", "recv", "fromhost", "from_host", "host->plc", "host->", "命令", "控制", "下发")):
        return "cmd"
    return "status"


_HOST_DB_NAME_RE = re.compile(
    r"(?:^|[_\-\s\d])(?:host|mes|wms|pc|scada|upper)(?:[_\-\s\d]|$)|上位机|communication_pc|db_host",
    re.IGNORECASE,
)


def _is_host_db(db_name: str) -> bool:
    return bool(_HOST_DB_NAME_RE.search(db_name or ""))


def _sanitize_struct_field(name: str) -> tuple[str, str]:
    """Return ``(section, sanitized_field_name)`` while keeping single-level section.field names intact."""
    if "." not in name:
        clean = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_") or name
        return "", clean
    if name.count(".") >= 2:
        section = name.split(".", 1)[0]
        clean = re.sub(r"[^A-Za-z0-9_]+", "_", name).strip("_") or name
        return section, clean
    section, _, field = name.partition(".")
    clean_field = re.sub(r"[^A-Za-z0-9_]+", "_", field).strip("_") or field
    return section, clean_field


def _db_struct_to_host_comm(db_block: dict[str, Any], filename: str, sheet: str) -> list[dict[str, Any]]:
    db_name = str(db_block.get("name") or "DB_Host")
    out: list[dict[str, Any]] = []
    for idx, m in enumerate(db_block.get("members") or [], 1):
        name = str(m.get("name") or "")
        if not name:
            continue
        section, field = _sanitize_struct_field(name)
        dtype = _canon_type(str(m.get("data_type") or "Bool"))
        initial = m.get("initial_value")
        if initial in (None, ""):
            initial = m.get("start_value")
        out.append({
            "id": f"hc_{uuid.uuid4().hex[:10]}",
            "db_name": db_name,
            "section": section,
            "field_name": field,
            "symbol_path": name,
            "full_name": name,
            "direction": _infer_comm_direction(section, field),
            "data_type": dtype,
            "offset": "" if m.get("offset") is None else str(m["offset"]),
            "default": "" if initial is None else str(initial),
            "comment": str(m.get("comment") or ""),
            "source_file": filename,
            "source_sheet": sheet,
            "source_row": idx,
        })
    return out


def parse_tia_pdf_bytes(data: bytes, filename: str) -> dict[str, Any]:
    """Parse TIA Portal exported PLC Tag table PDF or Standard-Access DB PDF.

    Same rule as the spreadsheet parser: only physical IO (``%I`` / ``%Q``) is adopted; the other
    variables of a tag table are counted in ``non_io_count`` and dropped.
    """
    io_rows, db_structs, errs, non_io_count = pdf_import.parse_pdf_bytes_detailed(data, filename)
    if errs:
        diags = [
            {
                "code": e.code,
                "message": e.message,
                "file": e.file,
                "row": e.row,
                "column": e.column,
            }
            for e in errs
        ]
        raise SpecError(diags[0]["message"], diagnostics=diags, code=diags[0]["code"], file=filename)

    io_entries: list[dict[str, Any]] = []
    seen_addrs: set[str] = set()
    for idx, item in enumerate(io_rows, 1):
        normed = _normalize_io_address(item.get("logical_address", ""))
        if normed is None:
            # PDF 解析器只提取 %I/%Q 行；万一漏进别的地址，同样按非 IO 变量处理。
            non_io_count += 1
            continue
        addr, addr_dir, width = normed
        if addr in seen_addrs:
            raise SpecError(
                f"{filename}: PDF 中物理地址 {addr} 重复",
                code="duplicate_io_address",
                file=filename,
            )
        seen_addrs.add(addr)
        io_entries.append({
            "id": f"io_{uuid.uuid4().hex[:10]}",
            "name": item.get("name", ""),
            "logical_address": addr,
            "dir": addr_dir,
            "data_type": _canon_type(item.get("data_type", "")) or _infer_type_from_addr(width),
            "comment": item.get("comment", ""),
            "station_hint": "",
            "path": item.get("path", "PLC_IO"),
            "source_file": filename,
            "source_sheet": item.get("path", "PDF"),
            "source_row": idx,
        })

    host_comm: list[dict[str, Any]] = []
    tagged_blocks: list[dict[str, Any]] = []
    for db in db_structs:
        db_name = str(db.get("name") or "PDF_DB")
        role = "host" if _is_host_db(db_name) else "device_db"
        tagged = {**db, "role": role}
        tagged_blocks.append(tagged)
        if role == "host":
            host_comm.extend(_db_struct_to_host_comm(tagged, filename, db_name))

    warnings: list[str] = []
    if not io_entries and non_io_count:
        warnings.append(f"{filename}: 没有解析到物理 IO 变量（%I/%Q），{non_io_count} 个非 IO 变量未采用")
    return {"io_entries": io_entries, "host_comm": host_comm, "db_blocks": tagged_blocks, "non_io_count": non_io_count, "warnings": warnings}


def parse_host_comm_bytes(
    data: bytes,
    filename: str,
    *,
    sheets: list[tuple[str, list[list[Any]]]] | None = None,
) -> dict[str, Any]:
    """Parse an Excel/CSV host communication table with S7 offset overlap validation."""
    sheets = sheets if sheets is not None else _read_tabular_sheets(data, filename)
    entries: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    spans_by_db: dict[str, list[tuple[int, int, str, int, str]]] = {}
    matched_sheets = 0

    for sheet_name, rows in sheets:
        found = _find_header(rows, _HOST_HEADER_ALIASES, {"field_name", "data_type"})
        if found is None:
            continue
        matched_sheets += 1
        hdr_row, mapping = found
        for row_idx in range(hdr_row + 1, len(rows)):
            raw_row = rows[row_idx]
            excel_row = row_idx + 1
            if not any(_cell_str(c) for c in raw_row):
                continue
            if _find_header([raw_row], _HOST_HEADER_ALIASES, {"field_name", "data_type"}) is not None:
                continue
            raw_map = {field: _cell_str(raw_row[col]) if col < len(raw_row) else "" for col, field in mapping.items()}
            field_name = raw_map.get("field_name", "")
            raw_dtype = raw_map.get("data_type", "")
            if not field_name and not raw_dtype:
                continue
            if not field_name:
                errors.append({
                    "code": "host_comm_missing_field",
                    "file": filename,
                    "sheet": sheet_name,
                    "row": excel_row,
                    "column": "field_name",
                    "message": f"{filename} [{sheet_name}] 第 {excel_row} 行缺少字段名",
                })
                continue
            dtype = _canon_type(raw_dtype)
            bits = _bit_size(dtype)
            if bits is None:
                errors.append({
                    "code": "unsupported_type",
                    "file": filename,
                    "sheet": sheet_name,
                    "row": excel_row,
                    "column": "data_type",
                    "message": f"{filename} [{sheet_name}] 第 {excel_row} 行不支持的数据类型 {raw_dtype!r}",
                })
                continue
            db_name = raw_map.get("db_name", "") or "DB_Host"
            section = raw_map.get("section", "")
            direction = _infer_comm_direction(section, field_name, raw_map.get("direction", ""))
            offset = raw_map.get("offset", "")
            if offset:
                m_off = _OFFSET_RE.match(offset.strip())
                if not m_off:
                    errors.append({
                        "code": "invalid_offset",
                        "file": filename,
                        "sheet": sheet_name,
                        "row": excel_row,
                        "column": "offset",
                        "message": f"{filename} [{sheet_name}] 第 {excel_row} 行偏移 {offset!r} 格式不合法（应为 byte 或 byte.bit）",
                    })
                    continue
                byte_no = int(m_off.group(1))
                bit_no = int(m_off.group(2)) if m_off.group(2) is not None else 0
                if bit_no > 7 or (dtype != "Bool" and bit_no != 0):
                    errors.append({
                        "code": "invalid_offset",
                        "file": filename,
                        "sheet": sheet_name,
                        "row": excel_row,
                        "column": "offset",
                        "message": f"{filename} [{sheet_name}] 第 {excel_row} 行非 Bool 类型偏移 {offset} 的位偏移必须为 0",
                    })
                    continue
                start_bit = byte_no * 8 + bit_no
                end_bit = start_bit + bits
                overlap = False
                for prev_start, prev_end, prev_sheet, prev_row, prev_field in spans_by_db.get(db_name, []):
                    if start_bit < prev_end and prev_start < end_bit:
                        errors.append({
                            "code": "host_comm_offset_overlap",
                            "file": filename,
                            "sheet": sheet_name,
                            "row": excel_row,
                            "column": "offset",
                            "message": (
                                f"{filename} [{sheet_name}] 第 {excel_row} 行 {db_name}.{field_name} 偏移 {offset} "
                                f"与 [{prev_sheet}] 第 {prev_row} 行 {prev_field} 重叠"
                            ),
                        })
                        overlap = True
                        break
                if overlap:
                    continue
                spans_by_db.setdefault(db_name, []).append((start_bit, end_bit, sheet_name, excel_row, field_name))

            raw_field = field_name
            sym_path = f"{section}.{raw_field}" if section else raw_field
            if "." in raw_field:
                _, field_name = _sanitize_struct_field(raw_field)
            entries.append({
                "id": f"hc_{uuid.uuid4().hex[:10]}",
                "db_name": db_name,
                "section": section,
                "field_name": field_name,
                "symbol_path": sym_path,
                "full_name": sym_path,
                "direction": direction,
                "data_type": dtype,
                "offset": offset,
                "default": raw_map.get("default", ""),
                "comment": raw_map.get("comment", ""),
                "source_file": filename,
                "source_sheet": sheet_name,
                "source_row": excel_row,
            })

    if matched_sheets == 0:
        raise SpecError(
            f"{filename}: 未识别到包含“字段名/Name”与“数据类型/Data Type”的通信表头",
            code="host_comm_header_missing",
            file=filename,
        )
    if errors:
        raise SpecError(errors[0]["message"], diagnostics=errors, code=errors[0]["code"], file=filename)
    if not entries:
        raise SpecError(f"{filename}: 上位机通信表中没有有效字段行", code="host_comm_empty", file=filename)
    return {"io_entries": [], "host_comm": entries, "db_blocks": [], "warnings": []}


def parse_db_scl_bytes(data: bytes, filename: str) -> dict[str, Any]:
    text = None
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise SpecError(f"{filename}: DB SCL 文本编码无法识别", code="doc_encoding_error", file=filename)
    try:
        units = db_import.parse_db_scl_all(text)
    except db_import.DBImportRejected as exc:
        raise SpecError(f"{filename}: {exc.message}", code=exc.code, file=filename) from exc

    db_blocks: list[dict[str, Any]] = []
    host_comm: list[dict[str, Any]] = []
    for unit in units:
        members = [
            {
                "name": item.get("name", ""),
                "data_type": item.get("data_type", "Bool"),
                "initial_value": item.get("initial_value", ""),
                "comment": item.get("comment", ""),
            }
            for item in (unit.get("interface") or [])
        ]
        db_name = str(unit.get("name") or "DB_Imported")
        role = "host" if _is_host_db(db_name) else "device_db"
        block = {
            "name": db_name,
            "role": role,
            "optimized_access": unit.get("optimized_access", "TRUE"),
            "members": members,
            "initial_assignments": unit.get("initial_assignments") or {},
            "scl_body": unit.get("scl_body", ""),
        }
        db_blocks.append(block)
        if role == "host":
            host_comm.extend(_db_struct_to_host_comm(block, filename, block["name"]))
    return {"io_entries": [], "host_comm": host_comm, "db_blocks": db_blocks, "warnings": []}


def _docs_dir(project_id: str) -> Path:
    root = blueprint_projects._root(project_id)
    folder = root / "documents"
    (folder / "raw").mkdir(parents=True, exist_ok=True)
    (folder / "parsed").mkdir(parents=True, exist_ok=True)
    return folder


def _restore_zero_offsets(facts: dict[str, Any]) -> dict[str, Any]:
    """Older imports kept 0 in DB members but lost it on the communication row."""
    offsets: dict[tuple[str, str], list[Any]] = {}
    for block in facts.get("db_blocks") or []:
        for member in block.get("members") or []:
            key = (block.get("name"), member.get("name"))
            offsets.setdefault(key, []).append(member.get("offset"))
    for item in facts.get("host_comm") or []:
        key = (item.get("db_name"), item.get("full_name"))
        if (str(item.get("source_file", "")).lower().endswith(".pdf")
                and item.get("offset") == "" and key[1] and offsets.get(key) == [0]):
            item["offset"] = "0"
    return facts


def _rebuild_facts(folder: Path, docs_index: list[dict[str, Any]]) -> dict[str, Any]:
    io_entries: list[dict[str, Any]] = []
    host_comm: list[dict[str, Any]] = []
    db_blocks: list[dict[str, Any]] = []
    addr_sources: dict[str, list[dict[str, Any]]] = {}

    for meta in docs_index:
        parsed_file = folder / "parsed" / f"{meta['doc_id']}.json"
        if not parsed_file.is_file():
            continue
        parsed = json.loads(parsed_file.read_text(encoding="utf-8"))
        for item in parsed.get("io_entries") or []:
            io_entries.append(item)
            addr_sources.setdefault(item["logical_address"], []).append({
                "doc_id": meta["doc_id"],
                "file": item.get("source_file", meta["filename"]),
                "row": item.get("source_row"),
                "name": item.get("name", ""),
            })
        host_comm.extend(_restore_zero_offsets(parsed).get("host_comm") or [])
        db_blocks.extend(parsed.get("db_blocks") or [])

    collisions = [
        {"address": addr, "entries": items}
        for addr, items in sorted(addr_sources.items())
        if len(items) > 1
    ]
    facts = {
        "io_entries": io_entries,
        "host_comm": host_comm,
        "db_blocks": db_blocks,
        "collisions": collisions,
    }
    blueprint_projects._write(folder / "facts.json", facts)
    return facts


def get_facts(project_id: str) -> dict[str, Any]:
    with blueprint_projects._project_lock(project_id):
        folder = _docs_dir(project_id)
        facts = blueprint_projects._read(folder / "facts.json")
        if facts is None:
            docs_index = blueprint_projects._read(folder / "index.json", [])
            facts = _rebuild_facts(folder, docs_index)
        return _restore_zero_offsets(facts)


def list_documents(project_id: str) -> dict[str, Any]:
    with blueprint_projects._project_lock(project_id):
        folder = _docs_dir(project_id)
        docs_index = blueprint_projects._read(folder / "index.json", [])
        facts = blueprint_projects._read(folder / "facts.json")
        if facts is None:
            facts = _rebuild_facts(folder, docs_index)
        return {
            "documents": docs_index,
            "facts_summary": {
                "doc_count": len(docs_index),
                "io_count": len(facts.get("io_entries") or []),
                "host_comm_count": len(facts.get("host_comm") or []),
                "db_count": len(facts.get("db_blocks") or []),
                "collision_count": len(facts.get("collisions") or []),
            },
            "facts": _restore_zero_offsets(facts),
        }


def upload_document(
    project_id: str,
    filename: str,
    data: bytes,
    doc_kind: str = "auto",
) -> dict[str, Any]:
    from gateway.app.config import get_settings

    safe_name = _sanitize_filename(filename)
    if not data:
        raise SpecError(f"{safe_name}: 上传文件为空", code="empty_file", file=safe_name)
    max_mb = max(1, int(get_settings().plc_upload_max_mb))
    if len(data) > max_mb * 1024 * 1024:
        raise SpecError(
            f"{safe_name}: 上传文件体积超过上限 {max_mb} MB",
            code="file_too_large",
            file=safe_name,
        )
    suffix = Path(safe_name).suffix.lower()
    if doc_kind == "auto" and suffix in {".xlsx", ".xlsm", ".csv"}:
        sheets = _read_tabular_sheets(data, safe_name)
        resolved_kind = _detect_tabular_kind(sheets)
    else:
        sheets = None
        resolved_kind = detect_doc_kind(safe_name, data, doc_kind)
    if resolved_kind == "io_excel":
        parsed = parse_io_spreadsheet_bytes(data, safe_name, sheets=sheets)
    elif resolved_kind == "tia_pdf":
        parsed = parse_tia_pdf_bytes(data, safe_name)
    elif resolved_kind == "host_comm":
        parsed = parse_host_comm_bytes(data, safe_name, sheets=sheets)
    elif resolved_kind == "db_scl":
        parsed = parse_db_scl_bytes(data, safe_name)
    else:
        raise SpecError(f"不支持的资料类型: {resolved_kind}", code="invalid_doc_kind", file=safe_name)

    with blueprint_projects._project_lock(project_id):
        folder = _docs_dir(project_id)
        doc_id = f"doc_{uuid.uuid4().hex[:12]}"
        (folder / "raw" / f"{doc_id}_{safe_name}").write_bytes(data)
        blueprint_projects._write(folder / "parsed" / f"{doc_id}.json", parsed)

        docs_index: list[dict[str, Any]] = blueprint_projects._read(folder / "index.json", [])
        meta = {
            "doc_id": doc_id,
            "filename": safe_name,
            "doc_kind": resolved_kind,
            "size_bytes": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "uploaded_at": station_workspace._now(),
            "stats": {
                "io_count": len(parsed.get("io_entries") or []),
                # IO 表里没有被采用的非 IO 变量数（%M 中间变量等）；其他资料类型恒为 0。
                "non_io_count": int(parsed.get("non_io_count") or 0),
                "host_comm_count": len(parsed.get("host_comm") or []),
                "db_count": len(parsed.get("db_blocks") or []),
            },
            "warnings": parsed.get("warnings") or [],
        }
        docs_index.append(meta)
        blueprint_projects._write(folder / "index.json", docs_index)
        facts = _rebuild_facts(folder, docs_index)
        blueprint_projects._touch_project_store(project_id)
        return {
            "document": meta,
            "parsed": parsed,
            "facts": facts,
        }


def delete_document(project_id: str, doc_id: str) -> dict[str, Any]:
    with blueprint_projects._project_lock(project_id):
        folder = _docs_dir(project_id)
        docs_index: list[dict[str, Any]] = blueprint_projects._read(folder / "index.json", [])
        target = next((item for item in docs_index if item["doc_id"] == doc_id), None)
        if target is None:
            raise SpecError(f"资料 {doc_id} 不存在", code="not_found")
        remaining = [item for item in docs_index if item["doc_id"] != doc_id]
        raw_path = folder / "raw" / f"{doc_id}_{target['filename']}"
        if raw_path.is_file():
            raw_path.unlink()
        parsed_path = folder / "parsed" / f"{doc_id}.json"
        if parsed_path.is_file():
            parsed_path.unlink()
        blueprint_projects._write(folder / "index.json", remaining)
        facts = _rebuild_facts(folder, remaining)
        blueprint_projects._touch_project_store(project_id)
        return {"deleted": doc_id, "documents": remaining, "facts": facts}
