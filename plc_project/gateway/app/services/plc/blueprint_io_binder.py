"""Entity IO & host-communication binding engine (AI-assisted + deterministic validation)."""
from __future__ import annotations

import json
import re
from typing import Any

import yaml

from gateway.app.services.plc import blueprint_docs
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from plc_engine.af.station import build as af_build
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


def build_io_binding_view(
    ws: Workspace,
    facts: dict[str, Any],
    *,
    use_llm: bool = False,
) -> dict[str, Any]:
    """Build per-signal IO binding state and 1-to-1 AI/heuristic suggestions."""
    io_entries: list[dict[str, Any]] = list(facts.get("io_entries") or [])
    addr_counts: dict[str, int] = {}
    for sig in ws.cell.signals.values():
        addr = sig.address.strip().upper()
        if addr:
            addr_counts[addr] = addr_counts.get(addr, 0) + 1

    bound_addrs = set(addr_counts)
    duplicates = {item["address"] for item in facts.get("collisions", [])}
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
            if entry["logical_address"] in bound_addrs or entry["logical_address"] in duplicates:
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
    for score, sig_name, entry, reason in scored_pairs:
        addr = entry["logical_address"]
        if sig_name in suggestions or addr in taken_addrs:
            continue
        stem = re.sub(r"^ST\d+_", "", sig_name, flags=re.I)
        exact = (ws.cell.signals[sig_name].tag_name or sig_name).casefold() == entry["name"].casefold()
        ambiguous = not exact and len(repeated[stem]) > 1
        taken_addrs.add(addr)
        suggestions[sig_name] = {
            "entry_id": entry["id"],
            "address": addr,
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
        unused_entries = [e for e in io_entries if e["logical_address"] not in taken_addrs
                          and e["logical_address"] not in duplicates]
        if still_unmatched and unused_entries:
            by_id = {e["id"]: e for e in unused_entries}
            llm_picks = _llm_suggest_unmatched(still_unmatched, unused_entries)
            for sig_name, entry_id in llm_picks.items():
                sig = ws.cell.signals.get(sig_name)
                entry = by_id.get(entry_id)
                if (sig is None or sig.manual_only or sig.address.strip() or sig.tag_name.strip() or sig_name in suggestions
                        or entry is None or entry["logical_address"] in taken_addrs):
                    continue
                if entry["dir"] != sig.dir or not _type_compatible(sig.type, entry.get("data_type", "")):
                    continue
                stem = re.sub(r"^ST\d+_", "", sig_name, flags=re.I)
                needs_review = len(repeated[stem]) > 1
                taken_addrs.add(entry["logical_address"])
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
        if addr:
            normed = blueprint_docs._normalize_io_address(addr)
            is_conflict = (
                addr_counts.get(addr, 0) > 1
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
    entries_by_addr: dict[str, dict[str, Any]] = {}
    for entry in facts.get("io_entries") or []:
        entries_by_addr.setdefault(str(entry["logical_address"]).upper(), entry)

    for item in bindings:
        sig_name = str(item.get("signal") or "").strip()
        if sig_name not in signals:
            raise SpecError(f"信号 {sig_name} 不存在", code="dangling_ref", file="cell.yaml")
        sig = signals[sig_name]
        raw_addr = str(item.get("address") or "").strip()
        if not raw_addr:
            sig["address"] = ""
            sig.pop("tag_name", None)
            sig.pop("source_file", None)
            sig.pop("source_row", None)
            sig.pop("data_type", None)
            continue

        normed = blueprint_docs._normalize_io_address(raw_addr)
        if normed is None:
            raise SpecError(
                f"信号 {sig_name}: 物理地址 {raw_addr!r} 格式不合法",
                code="invalid_io_address",
                file="cell.yaml",
            )
        addr, addr_dir, _ = normed
        if addr_dir != sig.get("dir"):
            raise SpecError(
                f"信号 {sig_name}: 方向为 {sig.get('dir')}，不能绑定地址 {addr}",
                code="io_direction_mismatch",
                file="cell.yaml",
            )

        is_manual = bool(item.get("manual")) and allow_manual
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
        if (sig_type == "Bool") != ("." in addr):
            # Bool 点位是位地址，其余类型是字节、字或双字地址
            raise SpecError(
                f"信号 {sig_name}: 类型为 {sig_type}，不能绑定地址 {addr}",
                code="io_address_form_mismatch",
                file="cell.yaml",
            )

        sig["address"] = addr
        tag_name = str(item.get("tag_name") or "").strip()
        if tag_name:
            sig["tag_name"] = tag_name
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

    updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    ws = Workspace.from_files(updated)
    af_build.compile_workspace(ws)
    return updated


def _default_for_type(dtype: str) -> str:
    return {"Bool": "FALSE", "Int": "0", "DInt": "0", "Real": "0.0", "Time": "T#0ms"}.get(dtype, "0")


def apply_host_comm_to_cell(
    files: dict[str, str],
    items: list[dict[str, Any]],
) -> dict[str, str]:
    """Sync parsed host-communication fields (params/status) into ``cell.yaml`` and verify compilation."""
    if "cell.yaml" not in files:
        raise SpecError("项目尚无可执行规格 (cell.yaml)", code="missing_file")
    cell = yaml.safe_load(files["cell.yaml"])
    ws_before = Workspace.from_files(files)
    first_station = sorted(ws_before.stations)[0]
    multi_station = len(ws_before.stations) > 1
    params = cell.setdefault("params", {})
    host = cell.setdefault("host", {})
    host_status = host.setdefault("status", {})

    for item in items:
        field_name = str(item.get("field_name") or "").strip()
        check_identifier(field_name, f"上位机通信字段 {field_name}", file="cell.yaml")
        dtype = blueprint_docs._canon_type(str(item.get("data_type") or "Bool"))
        if dtype not in SCL_TYPES:
            raise SpecError(f"上位机字段 {field_name}: AF 蓝图仅支持 {sorted(SCL_TYPES)}，当前为 {dtype}", code="unsupported_type", file="cell.yaml")
        direction = str(item.get("direction") or "status").strip().lower()
        label = str(item.get("label") or item.get("comment") or field_name)
        if direction == "param":
            default_val = str(item.get("default") or "").strip() or _default_for_type(dtype)
            params[field_name] = {"type": dtype, "default": default_val, "label": label}
        elif direction == "status":
            val_expr = str(item.get("value") or "").strip() or _default_for_type(dtype)
            entry: dict[str, Any] = {"type": dtype, "value": val_expr, "label": label}
            owner = str(item.get("owner_station") or "").strip()
            if owner:
                entry["owner_station"] = owner
            elif multi_station and not host.get("owner_station"):
                entry["owner_station"] = first_station
            host_status[field_name] = entry
        else:
            # cmd fields already map to DB_Host.Cmd (Start/Cancel/Reset) or remain in DB contract
            continue

    updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    ws_after = Workspace.from_files(updated)
    af_build.compile_workspace(ws_after)
    return updated
