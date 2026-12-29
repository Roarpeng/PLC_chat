"""Entity IO & host-communication binding engine (AI-assisted + deterministic validation)."""
from __future__ import annotations

import json
import re
from typing import Any

import yaml

from gateway.app.services.plc import blueprint_docs
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from plc_engine.af.station import build as af_build
from plc_engine.af.station.schema_models import find_io_overlaps, parse_io_address
from plc_engine.af.station.spec import SCL_TYPES, SpecError, Workspace, check_identifier

_PREFIX_RE = re.compile(r"^(?:di|dq|do|ai|aq|in|out|sig|i|q)_+", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z0-9]+|[\u4e00-\u9fff]+")


def _strip_prefix(name: str) -> str:
    return _PREFIX_RE.sub("", name.strip()).lower()


def _tokens(text: str) -> set[str]:
    out: set[str] = set()
    for part in _TOKEN_RE.findall(text):
        # Split CamelCase ASCII tokens
        subs = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", part).lower().split()
        for sub in subs:
            if sub:
                out.add(sub)
        out.add(part.lower())
    return out


def _type_compatible(sig_type: str, doc_type: str) -> bool:
    if not doc_type or sig_type == doc_type:
        return True
    if sig_type == "Real" and doc_type in {"Real", "LReal", "Int", "DInt", "UInt", "Word", "DWord"}:
        return True
    if sig_type == "DInt" and doc_type in {"DInt", "Int", "UDInt", "Word", "DWord"}:
        return True
    if sig_type == "Int" and doc_type in {"Int", "UInt", "USInt", "SInt", "Word", "Byte"}:
        return True
    return False


def _score_candidate(
    sig_name: str,
    sig_label: str,
    sig_component: str,
    station_name: str,
    entry: dict[str, Any],
) -> tuple[float, str]:
    entry_name = str(entry.get("name") or "")
    entry_comment = str(entry.get("comment") or "")
    entry_station = str(entry.get("station_hint") or "")

    if sig_name.lower() == entry_name.lower():
        return 0.98, "符号名完全匹配"

    s_bare = _strip_prefix(sig_name)
    e_bare = _strip_prefix(entry_name)
    if s_bare and e_bare and s_bare == e_bare:
        return 0.92, "去除前缀后符号名匹配"

    sig_toks = _tokens(f"{sig_name} {sig_label} {sig_component}")
    ent_toks = _tokens(f"{entry_name} {entry_comment} {entry_station}")
    overlap = sig_toks & ent_toks
    union = sig_toks | ent_toks
    score = (len(overlap) / len(union)) * 0.85 if union else 0.0

    if s_bare and e_bare and (s_bare in e_bare or e_bare in s_bare):
        score = max(score, 0.78)
    if sig_label and entry_comment and (sig_label in entry_comment or entry_comment in sig_label):
        score = max(score, 0.86)
    if station_name and entry_station and (station_name in entry_station or entry_station in station_name):
        score = min(0.95, score + 0.08)

    reason = f"关键词匹配: {', '.join(sorted(overlap)[:4])}" if overlap else "方向与数据类型兼容"
    return round(score, 3), reason


def _confidence_bucket(score: float) -> str:
    if score >= 0.85:
        return "high"
    if score >= 0.55:
        return "medium"
    return "low"


def _llm_suggest_unmatched(
    unmatched: list[dict[str, Any]],
    available: list[dict[str, Any]],
) -> dict[str, str]:
    settings = llm_settings()
    if not settings or not unmatched or not available:
        return {}
    by_id = {e["id"]: e for e in available}
    system = (
        "仅匹配工位、设备用途、动作方向均明确一致的 IO。编号、注释冲突或多解时省略该项。"
        "仅输出 JSON 对象：{逻辑信号名: 物理条目id}，只能从给定候选 id 中选择，禁止捏造。"
    )
    payload = {
        "signals": unmatched[:40],
        "candidates": [
            {
                "id": e["id"],
                "name": e["name"],
                "dir": e["dir"],
                "data_type": e["data_type"],
                "address": e["logical_address"],
                "comment": e["comment"],
            }
            for e in available
        ],
    }
    try:
        raw, _ = chat_completion_raw(
            [{"role": "system", "content": system}, {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}],
            settings,
            timeout_s=15.0,
            max_tokens=500,
            json_mode=True,
        )
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return {}
        return {str(k): str(v) for k, v in parsed.items() if str(v) in by_id}
    except Exception:  # noqa: BLE001
        return {}


def _addr_span(addr: str) -> tuple[str, int, int] | None:
    try:
        parsed = parse_io_address(addr)
    except SpecError:
        return None
    if parsed["is_wildcard"]:
        return None
    return (str(parsed["area"]), int(parsed["start_bit"]), int(parsed["end_bit"]))


def _overlaps_any(span: tuple[str, int, int] | None, taken: list[tuple[str, int, int]]) -> bool:
    if span is None:
        return False
    area, start_bit, end_bit = span
    return any(t_area == area and t_start < end_bit and start_bit < t_end for t_area, t_start, t_end in taken)


def build_io_binding_view(
    ws: Workspace,
    facts: dict[str, Any],
    *,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Build per-signal IO binding state and 1-to-1 AI/heuristic suggestions."""
    io_entries: list[dict[str, Any]] = list(facts.get("io_entries") or [])
    addr_counts: dict[str, int] = {}
    valid_bound_entries: list[tuple[str, str, str]] = []
    bound_spans: list[tuple[str, int, int]] = []
    alias_owners: dict[str, list[str]] = {}
    wildcard_addrs: set[str] = set()
    for sig_name, sig in ws.cell.signals.items():
        addr = sig.address.strip().upper()
        if addr:
            try:
                parsed_sig_addr = parse_io_address(addr)
            except SpecError:
                parsed_sig_addr = None
            if parsed_sig_addr and parsed_sig_addr["is_wildcard"]:
                wildcard_addrs.add(sig_name)
            else:
                addr_counts[addr] = addr_counts.get(addr, 0) + 1
                span = _addr_span(addr)
                if span is not None:
                    valid_bound_entries.append((sig_name, sig.dir, addr))
                    bound_spans.append(span)
        eff_tag = sig.tag_name.strip() or (sig_name if addr else "")
        if eff_tag:
            alias_owners.setdefault(eff_tag.casefold(), []).append(sig_name)

    overlapping_signals: set[str] = set()
    for ov in find_io_overlaps(valid_bound_entries):
        overlapping_signals.add(ov["first_name"])
        overlapping_signals.add(ov["second_name"])
    duplicate_aliases = {k for k, owners in alias_owners.items() if len(owners) > 1}

    bound_addrs = set(addr_counts)
    duplicates = {str(item["address"]).strip().upper() for item in facts.get("collisions", []) if item.get("address")}
    name_counts: dict[str, int] = {}
    for entry in io_entries:
        key = entry["name"].casefold()
        name_counts[key] = name_counts.get(key, 0) + 1
    scored_pairs: list[tuple[float, str, dict[str, Any], str]] = []
    for sig_name, sig in ws.cell.signals.items():
        if sig.address.strip() or sig.manual_only:
            continue
        station_name = str(ws.cell.stations.get(sig.station, sig.station))
        for entry in io_entries:
            entry_addr = str(entry["logical_address"]).strip().upper()
            entry_is_wild = entry_addr in {"%I*", "%Q*"}
            entry_span = None if entry_is_wild else _addr_span(entry_addr)
            if not entry_is_wild and (entry_addr in bound_addrs or entry_addr in duplicates or _overlaps_any(entry_span, bound_spans)):
                continue
            if entry["dir"] != sig.dir or not _type_compatible(sig.type, entry.get("data_type", "")):
                continue
            # A named but unbound PLC tag is a reviewed constraint, never a fuzzy hint.
            required = sig.tag_name.strip()
            if required and entry["name"].casefold() != required.casefold():
                continue
            score, reason = _score_candidate(required or sig_name, sig.label, sig.component, station_name, entry)
            if required and name_counts[required.casefold()] != 1:
                continue
            if score >= 0.30:
                scored_pairs.append((score, sig_name, entry, reason))

    scored_pairs.sort(key=lambda item: (-item[0], item[1], item[2]["logical_address"]))
    # The same device on several stations needs a confirmed tag or an operator
    # decision. A semantic match alone cannot distinguish its physical instance.
    repeated: dict[str, set[int]] = {}
    for name, sig in ws.cell.signals.items():
        stem = re.sub(r"^ST\d+_", "", name, flags=re.I)
        repeated.setdefault(stem, set()).add(sig.station)
    suggestions: dict[str, dict[str, Any]] = {}
    taken_addrs: set[str] = set(bound_addrs)
    taken_spans: list[tuple[str, int, int]] = list(bound_spans)
    for score, sig_name, entry, reason in scored_pairs:
        addr = str(entry["logical_address"]).strip().upper()
        is_wild = addr in {"%I*", "%Q*"}
        span = None if is_wild else _addr_span(addr)
        if sig_name in suggestions or (not is_wild and (addr in taken_addrs or _overlaps_any(span, taken_spans))):
            continue
        stem = re.sub(r"^ST\d+_", "", sig_name, flags=re.I)
        exact = (ws.cell.signals[sig_name].tag_name or sig_name).casefold() == entry["name"].casefold()
        ambiguous = not exact and len(repeated[stem]) > 1
        if not is_wild:
            taken_addrs.add(addr)
        if span is not None:
            taken_spans.append(span)
        suggestions[sig_name] = {
            "entry_id": entry["id"],
            "address": entry["logical_address"],
            "tag_name": entry["name"],
            "score": score,
            "confidence": _confidence_bucket(min(score, 0.84) if ambiguous else score),
            "reason": reason,
            "source": "rule",
            "source_file": entry.get("source_file", ""),
            "source_row": entry.get("source_row"),
        }

    if use_llm:
        still_unmatched = [
            {"signal": name, "dir": sig.dir, "type": sig.type, "label": sig.label, "component": sig.component}
            for name, sig in ws.cell.signals.items()
            if not sig.manual_only and not sig.address.strip() and not sig.tag_name.strip() and name not in suggestions
        ]
        unused_entries = [
            e for e in io_entries
            if (str(e["logical_address"]).strip().upper() in {"%I*", "%Q*"} or (
                str(e["logical_address"]).strip().upper() not in taken_addrs
                and str(e["logical_address"]).strip().upper() not in duplicates
                and not _overlaps_any(_addr_span(str(e["logical_address"])), taken_spans)
            ))
        ]
        if still_unmatched and unused_entries:
            by_id = {e["id"]: e for e in unused_entries}
            llm_picks = _llm_suggest_unmatched(still_unmatched, unused_entries)
            for sig_name, entry_id in llm_picks.items():
                sig = ws.cell.signals.get(sig_name)
                entry = by_id.get(entry_id)
                if (sig is None or sig.manual_only or sig.address.strip() or sig.tag_name.strip() or sig_name in suggestions
                        or entry is None):
                    continue
                e_addr = str(entry["logical_address"]).strip().upper()
                e_wild = e_addr in {"%I*", "%Q*"}
                e_span = None if e_wild else _addr_span(e_addr)
                if not e_wild and (e_addr in taken_addrs or _overlaps_any(e_span, taken_spans)):
                    continue
                if entry["dir"] != sig.dir or not _type_compatible(sig.type, entry.get("data_type", "")):
                    continue
                stem = re.sub(r"^ST\d+_", "", sig_name, flags=re.I)
                needs_review = len(repeated[stem]) > 1
                if not e_wild:
                    taken_addrs.add(e_addr)
                if e_span is not None:
                    taken_spans.append(e_span)
                suggestions[sig_name] = {
                    "entry_id": entry["id"],
                    "address": entry["logical_address"],
                    "tag_name": entry["name"],
                    "score": 0.75,
                    "confidence": "medium",
                    "reason": "多工位同类信号，请核对工位与点表注释" if needs_review else "AI 语义推荐匹配",
                    "requires_review": needs_review,
                    "source": "llm",
                    "source_file": entry.get("source_file", ""),
                    "source_row": entry.get("source_row"),
                }

    rows: list[dict[str, Any]] = []
    bound_count = 0
    conflict_count = 0
    suggested_high = 0
    for sig_name, sig in ws.cell.signals.items():
        addr = sig.address.strip().upper()
        suggestion = suggestions.get(sig_name)
        eff_tag = sig.tag_name.strip() or (sig_name if addr else "")
        if addr:
            if sig_name in wildcard_addrs:
                parsed_w = parse_io_address(addr)
                is_conflict = (
                    (bool(eff_tag) and eff_tag.casefold() in duplicate_aliases)
                    or parsed_w["area"] != sig.dir
                )
            else:
                normed = blueprint_docs._normalize_io_address(addr)
                is_conflict = (
                    addr_counts.get(addr, 0) > 1
                    or sig_name in overlapping_signals
                    or (bool(eff_tag) and eff_tag.casefold() in duplicate_aliases)
                    or normed is None
                    or normed[1] != sig.dir
                )
            status = "conflict" if is_conflict else "bound"
            if is_conflict:
                conflict_count += 1
            else:
                bound_count += 1
        elif suggestion is not None:
            status = "suggested"
            if suggestion["confidence"] == "high":
                suggested_high += 1
        else:
            status = "unbound"

        rows.append({
            "signal": sig_name,
            "dir": sig.dir,
            "type": sig.type,
            "station": ws.cell.stations.get(sig.station, str(sig.station)),
            "component": sig.component,
            "label": sig.label,
            "address": addr,
            "tag_name": sig.tag_name or (sig_name if addr else ""),
            "source_file": sig.source_file,
            "source_row": sig.source_row,
            "status": status,
            "suggestion": suggestion,
        })

    total = len(rows)
    host_obj = getattr(ws.cell, "host", None)
    host_status_obj = getattr(host_obj, "status", None) or {}
    host_cmds_obj = getattr(host_obj, "cmds", None) or {}
    params_obj = getattr(ws.cell, "params", None) or {}
    external_dbs_obj = getattr(ws.cell, "external_dbs", None) or {}
    return {
        "summary": {
            "total": total,
            "bound": bound_count,
            "pending": total - bound_count,
            "suggested_high": suggested_high,
            "conflicts": conflict_count,
        },
        "rows": rows,
        "available_entries": io_entries,
        "host_comm": facts.get("host_comm") or [],
        "db_blocks": facts.get("db_blocks") or [],
        "collisions": facts.get("collisions") or [],
        "host_status": {k: v.model_dump() if hasattr(v, "model_dump") else v for k, v in host_status_obj.items()},
        "host_cmds": {k: v.model_dump() if hasattr(v, "model_dump") else v for k, v in host_cmds_obj.items()},
        "params": {k: v.model_dump() if hasattr(v, "model_dump") else v for k, v in params_obj.items()},
        "external_dbs": dict(external_dbs_obj),
    }


def apply_io_bindings(
    files: dict[str, str],
    bindings: list[dict[str, Any]],
    facts: dict[str, Any],
    *,
    allow_manual: bool = False,
) -> dict[str, str]:
    """Validate and apply physical IO address bindings into ``cell.yaml``, returning updated YAML files."""
    if "cell.yaml" not in files:
        raise SpecError("项目尚无可执行规格 (cell.yaml)", code="missing_file")
    cell = yaml.safe_load(files["cell.yaml"])
    signals = cell.get("signals") or {}
    collision_addrs = {
        str(c.get("address") or "").strip().upper()
        for c in (facts.get("collisions") or [])
        if isinstance(c, dict) and c.get("address")
    }
    entries_by_addr: dict[str, dict[str, Any]] = {}
    for entry in facts.get("io_entries") or []:
        key = str(entry["logical_address"]).strip().upper()
        if key in entries_by_addr:
            collision_addrs.add(key)
        else:
            entries_by_addr[key] = entry

    for item in bindings:
        sig_name = str(item.get("signal") or "").strip()
        if sig_name not in signals:
            raise SpecError(f"信号 {sig_name} 不存在", code="dangling_ref", file="cell.yaml")
        sig = signals[sig_name]
        raw_addr = str(item.get("address") or "").strip()
        if not raw_addr:
            sig["address"] = ""
            if "tag_name" in item:
                new_tag = str(item.get("tag_name") or "").strip()
                if new_tag:
                    sig["tag_name"] = new_tag
                else:
                    sig.pop("tag_name", None)
            sig.pop("source_file", None)
            sig.pop("source_row", None)
            sig.pop("data_type", None)
            continue

        try:
            parsed = parse_io_address(raw_addr)
        except SpecError as exc:
            raise SpecError(
                f"信号 {sig_name}: {exc}",
                code="invalid_io_address",
                file="cell.yaml",
            ) from exc
        addr, addr_dir = str(parsed["canonical"]), str(parsed["area"])
        if addr_dir != sig.get("dir"):
            raise SpecError(
                f"信号 {sig_name}: 方向为 {sig.get('dir')}，不能绑定地址 {addr}",
                code="io_direction_mismatch",
                file="cell.yaml",
            )

        item_manual = item.get("manual")
        is_manual = allow_manual and (True if item_manual is None else bool(item_manual))
        if not is_manual and addr in collision_addrs:
            raise SpecError(
                f"信号 {sig_name}: 物理地址 {addr} 在已上传的工程资料中存在冲突（多份资料定义不一致），请先解决冲突或手工确认",
                code="ambiguous_io_address",
                file="cell.yaml",
            )
        doc_entry = entries_by_addr.get(addr)
        if doc_entry is None and not is_manual:
            raise SpecError(
                f"信号 {sig_name}: 地址 {addr} 不在已上传的工程资料中，禁止无来源臆造 IO 地址",
                code="unsourced_io_address",
                file="cell.yaml",
            )

        sig_type = str(sig.get("type") or "Bool")
        doc_type = str(doc_entry.get("data_type") or "") if doc_entry is not None else ""
        if doc_type and not _type_compatible(sig_type, doc_type):
            raise SpecError(
                f"信号 {sig_name}: 类型为 {sig_type}，不能绑定数据类型为 {doc_type} 的点位 {addr}",
                code="io_type_mismatch",
                file="cell.yaml",
            )
        if not parsed["is_wildcard"] and (sig_type == "Bool") != (parsed["width"] == "X"):
            # Bool 点位是位地址，其余类型是字节、字或双字地址
            raise SpecError(
                f"信号 {sig_name}: 类型为 {sig_type}，不能绑定地址 {addr}",
                code="io_address_form_mismatch",
                file="cell.yaml",
            )

        sig["address"] = addr
        if "tag_name" in item:
            tag_name = str(item.get("tag_name") or "").strip()
            if tag_name:
                sig["tag_name"] = tag_name
            else:
                sig.pop("tag_name", None)
        elif str(sig.get("tag_name") or "").strip():
            pass  # Preserve existing tag_name unless explicitly cleared
        elif doc_entry and doc_entry.get("name"):
            sig["tag_name"] = str(doc_entry["name"])
        else:
            sig["tag_name"] = sig_name

        if doc_entry is not None:
            sig["source_file"] = str(doc_entry.get("source_file") or "")
            # 变量表沿用点表的数据类型：Real 信号绑到 Int 的字点位时，点位在 PLC 里仍是 Int
            if doc_type and doc_type != sig_type:
                sig["data_type"] = doc_type
            else:
                sig.pop("data_type", None)
            if doc_entry.get("source_row") is not None:
                sig["source_row"] = int(doc_entry["source_row"])
        elif is_manual:
            sig["source_file"] = "manual"
            sig.pop("data_type", None)
            sig.pop("source_row", None)

    overlap_entries = [
        (name, str(s.get("dir") or ""), str(s.get("address") or "").strip())
        for name, s in signals.items()
        if isinstance(s, dict) and str(s.get("address") or "").strip()
    ]
    overlaps = find_io_overlaps(overlap_entries)
    if overlaps:
        raise SpecError(
            overlaps[0]["message"],
            diagnostics=[{"code": "io_address_overlap", "message": ov["message"], "file": "cell.yaml"} for ov in overlaps],
            code="io_address_overlap",
            file="cell.yaml",
        )

    seen_aliases: dict[str, str] = {}
    for name, s in signals.items():
        if not isinstance(s, dict):
            continue
        eff_tag = str(s.get("tag_name") or "").strip() or (name if str(s.get("address") or "").strip() else "")
        if not eff_tag:
            continue
        key = eff_tag.casefold()
        if key in seen_aliases:
            raise SpecError(
                f"信号 {name} 与 {seen_aliases[key]} 的 PLC 标签名 {eff_tag!r} 冲突",
                code="duplicate_tag_name",
                file="cell.yaml",
            )
        seen_aliases[key] = name

    updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    ws = Workspace.from_files(updated)
    af_build.compile_workspace(ws)
    return updated


def _default_for_type(dtype: str) -> str:
    return {"Bool": "FALSE", "Int": "0", "DInt": "0", "Real": "0.0", "Time": "T#0ms"}.get(dtype, "0")


_S7_HOST_TYPE_MAP: dict[str, str] = {
    "Bool": "Bool",
    "Byte": "Int",
    "Word": "Int",
    "UInt": "Int",
    "USInt": "Int",
    "SInt": "Int",
    "Int": "Int",
    "DWord": "DInt",
    "UDInt": "DInt",
    "DInt": "DInt",
    "Real": "Real",
    "LReal": "Real",
    "Time": "Time",
}


def _is_constant_expr(val: str) -> bool:
    s = val.strip()
    if not s:
        return True
    if s.upper() in {"TRUE", "FALSE"}:
        return True
    if re.fullmatch(r"T#[A-Za-z0-9_.+-]+", s, re.IGNORECASE):
        return True
    return bool(re.fullmatch(r"[+-]?\d+(?:\.\d+)?", s))


def _is_complex_s7_type(dtype: str) -> bool:
    low = dtype.strip().lower()
    return low.startswith(("string", "wstring", "array[")) or low == "char"


def apply_host_comm_to_cell(
    files: dict[str, str],
    items: list[dict[str, Any]],
) -> dict[str, str]:
    """Sync parsed host-communication fields (params/status/cmds + String/Array external DBs) into ``cell.yaml``."""
    if "cell.yaml" not in files:
        raise SpecError("项目尚无可执行规格 (cell.yaml)", code="missing_file")
    cell = yaml.safe_load(files["cell.yaml"])
    ws_before = Workspace.from_files(files)
    first_station = sorted(ws_before.stations)[0]
    multi_station = len(ws_before.stations) > 1
    params = cell.setdefault("params", {})
    host = cell.setdefault("host", {})
    host_status = host.setdefault("status", {})
    host_cmds = host.setdefault("cmds", {})

    for item in items:
        field_name = str(item.get("field_name") or "").strip()
        check_identifier(field_name, f"上位机通信字段 {field_name}", file="cell.yaml")
        raw_dtype = blueprint_docs._canon_type(str(item.get("data_type") or "Bool"))
        direction = str(item.get("direction") or "status").strip().lower()
        label = str(item.get("label") or item.get("comment") or field_name)

        if _is_complex_s7_type(raw_dtype):
            # String / Array S7 types go into external_dbs so DB layout is preserved without breaking AF SCL_TYPES
            ext_dbs = cell.setdefault("external_dbs", {})
            raw_db = str(item.get("db_name") or "DB_Host_Ext").strip() or "DB_Host_Ext"
            ext_db_name = "DB_Host_Ext" if raw_db == "DB_Host" else raw_db
            check_identifier(ext_db_name, f"外部数据块 {ext_db_name}", file="cell.yaml")
            db_entry = ext_dbs.setdefault(ext_db_name, {"name": ext_db_name, "members": []})
            members = db_entry.setdefault("members", [])
            if isinstance(members, dict):
                members[field_name] = {
                    "type": raw_dtype,
                    "comment": label,
                    **({"init": item["default"]} if item.get("default") not in (None, "") else {}),
                }
            else:
                existing_m = next((m for m in members if isinstance(m, dict) and m.get("name") == field_name), None)
                m_payload = {
                    "name": field_name,
                    "type": raw_dtype,
                    "comment": label,
                    **({"offset": str(item["offset"])} if item.get("offset") not in (None, "") else {}),
                    **({"init": item["default"]} if item.get("default") not in (None, "") else {}),
                }
                if existing_m is not None:
                    existing_m.update(m_payload)
                else:
                    members.append(m_payload)
            continue

        dtype = _S7_HOST_TYPE_MAP.get(raw_dtype, raw_dtype)
        if dtype not in SCL_TYPES:
            raise SpecError(f"上位机字段 {field_name}: AF 蓝图仅支持 {sorted(SCL_TYPES)}，当前为 {raw_dtype}", code="unsupported_type", file="cell.yaml")

        if direction == "param":
            default_val = str(item.get("default") or "").strip() or _default_for_type(dtype)
            params[field_name] = {"type": dtype, "default": default_val, "label": label}
        elif direction == "cmd":
            cmd_entry: dict[str, Any] = {"type": dtype, "comment": label}
            if item.get("offset") not in (None, ""):
                cmd_entry["offset"] = str(item["offset"])
            init_val = item.get("init") if "init" in item else item.get("default")
            if init_val not in (None, ""):
                cmd_entry["init"] = init_val
            host_cmds[field_name] = cmd_entry
        elif direction == "status":
            existing_status = host_status.get(field_name) if isinstance(host_status.get(field_name), dict) else None
            existing_val = str((existing_status or {}).get("value") or "").strip()
            explicit_val = str(item.get("value") or "").strip()
            if explicit_val:
                val_expr = explicit_val
            elif existing_val and not _is_constant_expr(existing_val):
                val_expr = existing_val
            else:
                val_expr = existing_val or _default_for_type(dtype)
            entry: dict[str, Any] = {"type": dtype, "value": val_expr, "label": label}
            owner = str(item.get("owner_station") or "").strip()
            if owner:
                entry["owner_station"] = owner
            elif existing_status and existing_status.get("owner_station"):
                entry["owner_station"] = existing_status["owner_station"]
            elif multi_station and not host.get("owner_station"):
                entry["owner_station"] = first_station
            host_status[field_name] = entry

    updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    ws_after = Workspace.from_files(updated)
    af_build.compile_workspace(ws_after)
    return updated


_RESERVED_SYSTEM_DBS = frozenset({
    "DB_Host",
    "IoImage",
    "Data",
    "Units",
    "HmiControlInterface",
    "Relations",
    "Allocation",
    "CentralFunctions_DB",
    "DB_AF_OPC_Diag",
    "DataFromSafety",
    "DataFromStandard",
})


def bind_db_blocks_to_cell(
    files: dict[str, str],
    db_blocks: list[dict[str, Any]],
) -> dict[str, str]:
    """Bind parsed DB blocks into ``cell.yaml -> external_dbs`` and verify compilation."""
    if "cell.yaml" not in files:
        raise SpecError("项目尚无可执行规格 (cell.yaml)", code="missing_file")
    if not db_blocks:
        raise SpecError("请提供至少一个要绑定的外部数据块", code="invalid_request")

    cell = yaml.safe_load(files["cell.yaml"])
    ext_dbs = cell.setdefault("external_dbs", {})

    for block in db_blocks:
        if not isinstance(block, dict):
            continue
        db_name = str(block.get("name") or block.get("db_name") or "").strip()
        check_identifier(db_name, f"外部数据块 {db_name}", file="cell.yaml")
        if db_name in _RESERVED_SYSTEM_DBS:
            raise SpecError(f"数据块名称 {db_name} 为框架保留块名，请更换名称或通过上位机通信同步", code="name_conflict", file="cell.yaml")

        raw_members = block.get("members") if block.get("members") is not None else block.get("fields")
        norm_members: list[dict[str, Any]] = []
        if isinstance(raw_members, dict):
            for fname, fspec in raw_members.items():
                fname_s = str(fname).strip()
                check_identifier(fname_s, f"数据块 {db_name} 成员 {fname_s}", file="cell.yaml")
                if isinstance(fspec, str):
                    norm_members.append({"name": fname_s, "type": blueprint_docs._canon_type(fspec) or "Bool"})
                elif isinstance(fspec, dict):
                    raw_t = str(fspec.get("type") or fspec.get("data_type") or "Bool")
                    m_doc: dict[str, Any] = {
                        "name": fname_s,
                        "type": blueprint_docs._canon_type(raw_t) or raw_t,
                    }
                    if fspec.get("comment") or fspec.get("label"):
                        m_doc["comment"] = str(fspec.get("comment") or fspec.get("label"))
                    init_val = fspec.get("init") if "init" in fspec else (fspec.get("initial_value") if "initial_value" in fspec else fspec.get("default"))
                    if init_val not in (None, ""):
                        m_doc["init"] = init_val
                    if fspec.get("offset") not in (None, ""):
                        m_doc["offset"] = str(fspec["offset"])
                    norm_members.append(m_doc)
        elif isinstance(raw_members, list):
            for m in raw_members:
                if not isinstance(m, dict):
                    continue
                fname_s = str(m.get("name") or "").strip()
                if not fname_s:
                    continue
                check_identifier(fname_s, f"数据块 {db_name} 成员 {fname_s}", file="cell.yaml")
                raw_t = str(m.get("type") or m.get("data_type") or "Bool")
                m_doc = {
                    "name": fname_s,
                    "type": blueprint_docs._canon_type(raw_t) or raw_t,
                }
                if m.get("comment") or m.get("label"):
                    m_doc["comment"] = str(m.get("comment") or m.get("label"))
                init_val = m.get("init") if "init" in m else (m.get("initial_value") if "initial_value" in m else m.get("default"))
                if init_val not in (None, ""):
                    m_doc["init"] = init_val
                if m.get("offset") not in (None, ""):
                    m_doc["offset"] = str(m["offset"])
                norm_members.append(m_doc)

        db_record: dict[str, Any] = {
            "name": db_name,
            "members": norm_members,
        }
        if block.get("db_number") is not None:
            db_record["db_number"] = int(block["db_number"])
        if block.get("optimized_access") is not None:
            db_record["optimized"] = str(block["optimized_access"]).upper() == "TRUE"
        if block.get("source_file"):
            db_record["source_file"] = str(block["source_file"])
        if block.get("comment") or block.get("description"):
            db_record["comment"] = str(block.get("comment") or block.get("description"))
        ext_dbs[db_name] = db_record

    updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    ws_after = Workspace.from_files(updated)
    af_build.compile_workspace(ws_after)
    return updated
