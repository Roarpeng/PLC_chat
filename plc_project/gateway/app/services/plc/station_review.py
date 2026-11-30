"""Step-scoped proposals, blueprint graph projection, reference index, and port validation."""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import MappingNode, SequenceNode

from plc_engine.af.station.spec import SpecError, Workspace

EDITABLE = {"name", "wait", "stable_ms", "timeout_ms", "next"}
ALL_STEP_FIELDS = {
    "name", "wait", "stable", "stable_ms", "after", "next",
    "do", "then", "when", "call", "return", "timeout_ms", "on_timeout",
    "tool_on", "no_guard",
}
FIELD_LABELS = {
    "name": "步骤名称",
    "wait": "等待条件",
    "stable": "稳定时间表达式",
    "stable_ms": "连续确认时间（ms）",
    "after": "延时表达式",
    "timeout_ms": "超时时间（ms）",
    "on_timeout": "超时处理",
    "next": "后继步骤",
    "do": "进入动作",
    "then": "离开动作",
    "when": "周期检查条件",
    "call": "调用子流程",
    "return": "返回标志",
    "tool_on": "工具使能",
    "no_guard": "跳过常驻监视",
}

_PREFIX_RE = re.compile(r"\b(IO|Port|Host|Param)\.([A-Za-z_]\w*)")
_DOTTED_RE = re.compile(r"\b([A-Za-z_]\w*)(?:\[([^\]]+)\])?\.([A-Za-z_]\w*)")
_IDENT_TOKEN_RE = re.compile(r"\b([A-Za-z_]\w*)\b")


def station_nodes(ws: Workspace) -> dict[str, tuple[Path, MappingNode]]:
    result = {}
    for path in sorted((ws.root / "stations").glob("*.yaml")):
        node = yaml.compose(path.read_text(encoding="utf-8"))
        if isinstance(node, MappingNode):
            sid = next(value.value for key, value in node.value if key.value == "station")
            result[sid] = (path, node)
    return result


def _station_subflows(st: Any) -> list[dict[str, Any]]:
    steps_by_no = {s.step: s for s in st.steps}
    callers: dict[str, list[dict[str, Any]]] = {}
    for step in st.steps:
        if step.call:
            callers.setdefault(step.call, []).append({
                "step": step.step, "name": step.name, "field": "call", "return_step": step.next,
            })
        for h in step.when:
            if h.call:
                callers.setdefault(h.call, []).append({
                    "step": step.step, "name": step.name, "field": "when",
                    "return_step": h.return_ if h.return_ is not None else step.next,
                })
    for h in st.guards:
        if h.call:
            callers.setdefault(h.call, []).append({
                "step": None, "name": "常驻监视", "field": "guards", "return_step": h.return_,
            })

    subflows: list[dict[str, Any]] = []
    for seq_name, entry in st.sequences.items():
        visited: set[int] = set()
        exits: set[int] = set()
        frontier = [entry]
        while frontier:
            cur = frontier.pop()
            if cur in visited or cur not in steps_by_no:
                continue
            visited.add(cur)
            step_obj = steps_by_no[cur]
            if step_obj.return_:
                exits.add(cur)
                continue
            if step_obj.next is not None and not step_obj.call:
                frontier.append(step_obj.next)
            for h in step_obj.when:
                if h.goto is not None:
                    frontier.append(h.goto)
            if step_obj.on_timeout is not None and step_obj.on_timeout.goto is not None:
                frontier.append(step_obj.on_timeout.goto)
        subflows.append({
            "name": seq_name,
            "entry": entry,
            "steps": sorted(visited),
            "exits": sorted(exits),
            "callers": callers.get(seq_name, []),
        })
    return subflows


def _scan_references(ws: Workspace) -> dict[str, dict[str, Any]]:
    references: dict[str, dict[str, Any]] = {}
    seen_uses: dict[str, set[tuple[Any, ...]]] = {}

    def record(key: str, kind: str, provider: str, station: str, step_no: int | None,
               field: str, context: str) -> None:
        entry = references.setdefault(key, {"provider": provider, "kind": kind, "uses": []})
        sig = (station, step_no, field, context)
        bucket = seen_uses.setdefault(key, set())
        if sig not in bucket:
            bucket.add(sig)
            entry["uses"].append({
                "station": station,
                "step": step_no,
                "field": field,
                "context": context[:200],
            })

    def scan_text(sid: str, step_no: int | None, field: str, text: str,
                  device_names: set[str], var_names: set[str]) -> None:
        if not text:
            return
        for kind, name in _PREFIX_RE.findall(text):
            if kind == "IO":
                signal = ws.cell.signals.get(name)
                if signal and signal.dir == "Q" and signal.owner_station:
                    provider = signal.owner_station
                elif signal:
                    provider = ws.cell.stations.get(signal.station, "外部接口")
                else:
                    provider = "外部接口"
                record(f"IO.{name}", "IO", provider, sid, step_no, field, text)
            elif kind == "Port":
                link = next((lk for lk in ws.cell.links.values() if lk.target == f"{sid}.{name}"), None)
                provider = link.source if link else sid
                record(f"{sid}.Port.{name}", "Port", provider, sid, step_no, field, text)
            elif kind == "Host":
                provider = ws.cell.host.owner_station or "上位机接口"
                record(f"Host.{name}", "Host", provider, sid, step_no, field, text)
            elif kind == "Param":
                record(f"Param.{name}", "Param", "上位机参数", sid, step_no, field, text)

        for dev, _idx, member in _DOTTED_RE.findall(text):
            if dev in {"IO", "Port", "Host", "Param"}:
                continue
            if dev in device_names or dev in {"Req", "Alarm"}:
                record(f"{sid}.Device.{dev}.{member}", "Device", f"{sid}.{dev}", sid, step_no, field, text)

        stripped = _DOTTED_RE.sub(" ", text)
        for token in _IDENT_TOKEN_RE.findall(stripped):
            if token in var_names:
                record(f"{sid}.Var.{token}", "Var", sid, sid, step_no, field, text)

    def scan_statements(sid: str, step_no: int | None, field: str, stmts: tuple[Any, ...],
                        device_names: set[str], var_names: set[str]) -> None:
        for stmt in stmts:
            if stmt.set:
                scan_text(sid, step_no, field, stmt.set, device_names, var_names)
            if stmt.value is not None:
                scan_text(sid, step_no, field, str(stmt.value), device_names, var_names)
            if stmt.call:
                scan_text(sid, step_no, field, stmt.call, device_names, var_names)
            if stmt.index is not None:
                scan_text(sid, step_no, field, str(stmt.index), device_names, var_names)
            for arg in stmt.args:
                scan_text(sid, step_no, field, str(arg), device_names, var_names)
            if stmt.if_:
                scan_text(sid, step_no, field, stmt.if_, device_names, var_names)
            if stmt.do:
                scan_statements(sid, step_no, field, stmt.do, device_names, var_names)

    def scan_handlers(sid: str, step_no: int | None, field: str, handlers: tuple[Any, ...],
                      device_names: set[str], var_names: set[str]) -> None:
        for h in handlers:
            scan_text(sid, step_no, field, h.if_, device_names, var_names)
            scan_statements(sid, step_no, field, h.do, device_names, var_names)
            if h.alarm and h.alarm.extra is not None:
                scan_text(sid, step_no, field, str(h.alarm.extra), device_names, var_names)
            if h.alarm and isinstance(h.alarm.station, str) and h.alarm.station:
                scan_text(sid, step_no, field, h.alarm.station, device_names, var_names)

    for sid, station in ws.stations.items():
        device_names = set(station.devices)
        var_names = set(station.vars)
        scan_handlers(sid, None, "guards", station.guards, device_names, var_names)
        if station.tool:
            scan_text(sid, None, "tool.signal", f"IO.{station.tool.signal}", device_names, var_names)
            if station.tool.allow:
                scan_text(sid, None, "tool.allow", station.tool.allow, device_names, var_names)
        for step in station.steps:
            scan_statements(sid, step.step, "do", step.do, device_names, var_names)
            scan_statements(sid, step.step, "then", step.then, device_names, var_names)
            if step.wait:
                scan_text(sid, step.step, "wait", step.wait, device_names, var_names)
            if step.stable:
                scan_text(sid, step.step, "stable", step.stable, device_names, var_names)
            if step.after:
                scan_text(sid, step.step, "after", step.after, device_names, var_names)
            scan_handlers(sid, step.step, "when", step.when, device_names, var_names)

    host_owner = ws.cell.host.owner_station or ws.cell.host.step_station or "Host"
    owner_st = ws.stations.get(host_owner)
    owner_devs = set(owner_st.devices) if owner_st else set()
    owner_vars = set(owner_st.vars) if owner_st else set()
    for field_name, st_spec in ws.cell.host.status.items():
        scan_text(host_owner, None, f"host.status.{field_name}", st_spec.value, owner_devs, owner_vars)

    return references


def overview(ws: Workspace) -> dict[str, Any]:
    paths = station_nodes(ws)
    references = _scan_references(ws)

    subflows_by_station = {sid: _station_subflows(st) for sid, st in ws.stations.items()}
    guards_by_station = {
        sid: [h.model_dump(by_alias=True) for h in st.guards]
        for sid, st in ws.stations.items()
    }

    regions_map: dict[str, list[str]] = {}
    for sid, st in ws.stations.items():
        reg = st.region or "默认区域"
        regions_map.setdefault(reg, []).append(sid)
    regions = [{"id": reg, "label": reg, "stations": sids} for reg, sids in regions_map.items()]

    nodes: list[dict[str, Any]] = []
    for sid, st in ws.stations.items():
        nodes.append({
            "id": f"station:{sid}",
            "node_id": sid,
            "kind": "station",
            "station": sid,
            "number": st.number,
            "label": st.name or sid,
            "region": st.region or "默认区域",
            "executable": True,
            "ports": [
                {
                    "id": f"{sid}.{pname}",
                    "name": pname,
                    "direction": p.direction,
                    "type": p.type,
                    "label": p.label or pname,
                }
                for pname, p in st.ports.items()
            ],
            "subflows": list(st.sequences.keys()),
        })
        for dname, dev in st.devices.items():
            nodes.append({
                "id": f"device:{sid}.{dname}",
                "node_id": f"{sid}.{dname}",
                "kind": "device",
                "station": sid,
                "name": dname,
                "driver": dev.driver,
                "label": dev.label or dname,
                "count": dev.count,
                "executable": False,
            })

    station_numbers = {st.number for st in ws.stations.values()}
    has_host_node = False
    for loc_num, loc_name in sorted(ws.cell.stations.items()):
        loc_signals = [name for name, sg in ws.cell.signals.items() if sg.station == loc_num]
        if loc_num == 9 or "上位机" in loc_name:
            has_host_node = True
            nodes.append({
                "id": f"host:{loc_num}",
                "node_id": f"host:{loc_num}",
                "kind": "host",
                "number": loc_num,
                "label": loc_name,
                "executable": False,
                "signals": loc_signals,
                "status_fields": list(ws.cell.host.status.keys()),
            })
        elif loc_num not in station_numbers:
            if loc_signals and ("换电" in loc_name or "接口" in loc_name or "反馈" in loc_name):
                nodes.append({
                    "id": f"interface:{loc_num}",
                    "node_id": f"interface:{loc_num}",
                    "kind": "interface",
                    "number": loc_num,
                    "label": loc_name,
                    "executable": False,
                    "signals": loc_signals,
                    "provides": [f"IO.{n}" for n in loc_signals if ws.cell.signals[n].dir == "I"],
                    "consumes": [f"IO.{n}" for n in loc_signals if ws.cell.signals[n].dir == "Q"],
                })
            else:
                nodes.append({
                    "id": f"location:{loc_num}",
                    "node_id": f"location:{loc_num}",
                    "kind": "location",
                    "number": loc_num,
                    "label": loc_name,
                    "executable": False,
                    "signals": loc_signals,
                    "components": [c for c, comp in ws.cell.components.items() if comp.station == loc_num],
                })
    if not has_host_node:
        nodes.append({
            "id": "host:Host",
            "node_id": "Host",
            "kind": "host",
            "label": "上位机接口",
            "executable": False,
            "signals": [],
            "status_fields": list(ws.cell.host.status.keys()),
        })

    bundles: dict[str, dict[str, Any]] = {}
    for link_id, link in ws.cell.links.items():
        src_sid, _, src_port = link.source.partition(".")
        tgt_sid, _, tgt_port = link.target.partition(".")
        port_type = (
            ws.stations[src_sid].ports[src_port].type
            if src_sid in ws.stations and src_port in ws.stations[src_sid].ports
            else "Bool"
        )
        bundle = bundles.setdefault(link.relation, {
            "id": link.relation,
            "relation": link.relation,
            "sources": set(),
            "targets": set(),
            "regions": set(),
            "links": [],
            "handshakes": [],
        })
        bundle["sources"].add(src_sid)
        bundle["targets"].add(tgt_sid)
        for s in (src_sid, tgt_sid):
            if s in ws.stations:
                bundle["regions"].add(ws.stations[s].region or "默认区域")
        bundle["links"].append({
            "id": link_id,
            "source": link.source,
            "target": link.target,
            "source_station": src_sid,
            "source_port": src_port,
            "target_station": tgt_sid,
            "target_port": tgt_port,
            "relation": link.relation,
            "role": link.role,
            "type": port_type,
            "write_owner": src_sid,
        })
    for hs_id, hs in ws.cell.handshakes.items():
        bundle = bundles.setdefault(hs.relation, {
            "id": hs.relation,
            "relation": hs.relation,
            "sources": set(),
            "targets": set(),
            "regions": set(),
            "links": [],
            "handshakes": [],
        })
        bundle["handshakes"].append({"id": hs_id, **hs.model_dump()})
    relations = [
        {
            "id": item["id"],
            "relation": item["relation"],
            "sources": sorted(item["sources"]),
            "targets": sorted(item["targets"]),
            "regions": sorted(item["regions"]),
            "links": item["links"],
            "handshakes": item["handshakes"],
        }
        for item in bundles.values()
    ]

    return {
        "name": ws.cell.name,
        "title": ws.cell.title or ws.cell.name,
        "profile": ws.cell.profile,
        "locations": ws.cell.stations,
        "links": {name: link.model_dump() for name, link in ws.cell.links.items()},
        "handshakes": {name: handshake.model_dump() for name, handshake in ws.cell.handshakes.items()},
        "references": references,
        "host": ws.cell.host.model_dump(),
        "signal_count": len(ws.cell.signals),
        "signals": {name: signal.model_dump() for name, signal in ws.cell.signals.items()},
        "nodes": nodes,
        "regions": regions,
        "relations": relations,
        "subflows": subflows_by_station,
        "guards": guards_by_station,
        "stations": [
            {
                **station.model_dump(by_alias=True),
                "file": str(paths[sid][0].relative_to(ws.root)).replace("\\", "/"),
                "subflows": subflows_by_station[sid],
                "guards": guards_by_station[sid],
            }
            for sid, station in ws.stations.items()
        ],
    }


def port_check(
    ws: Workspace,
    source: str,
    target: str | None = None,
    role: str | None = None,
    relation: str | None = None,
) -> dict[str, Any]:
    """Validate port compatibility, direction, data type, and single-writer ownership."""
    src_sid, sep, src_port = (source or "").partition(".")
    if not sep or src_sid not in ws.stations or src_port not in ws.stations[src_sid].ports:
        return {
            "valid": False,
            "reason": f"源端口 {source} 不存在",
            "location": {"station": src_sid or None, "port": src_port or None, "link_id": None},
            "compatible_targets": [],
        }
    src_p = ws.stations[src_sid].ports[src_port]
    if src_p.direction != "out":
        return {
            "valid": False,
            "reason": f"源端口 {source} 是输入端口 (in)，只能从输出端口 (out) 发起连接",
            "location": {"station": src_sid, "port": src_port, "link_id": None},
            "compatible_targets": [],
        }

    compatible: list[dict[str, Any]] = []
    for tgt_sid, st in ws.stations.items():
        if tgt_sid == src_sid:
            continue
        for pname, p in st.ports.items():
            if p.direction == "in" and p.type == src_p.type:
                existing = next(
                    ((lid, lk) for lid, lk in ws.cell.links.items() if lk.target == f"{tgt_sid}.{pname}"),
                    None,
                )
                compatible.append({
                    "target": f"{tgt_sid}.{pname}",
                    "station": tgt_sid,
                    "port": pname,
                    "direction": "in",
                    "type": p.type,
                    "label": p.label or pname,
                    "occupied_by": existing[0] if existing else None,
                    "occupied_source": existing[1].source if existing else None,
                    "write_owner": src_sid,
                })

    if not target:
        return {
            "valid": True,
            "source": source,
            "direction": src_p.direction,
            "type": src_p.type,
            "write_owner": src_sid,
            "role": role or "data",
            "relation": relation or "",
            "compatible_targets": compatible,
        }

    tgt_sid, tsep, tgt_port = target.partition(".")
    if not tsep or tgt_sid not in ws.stations or tgt_port not in ws.stations[tgt_sid].ports:
        return {
            "valid": False,
            "reason": f"目标端口 {target} 不存在",
            "location": {"station": tgt_sid or None, "port": tgt_port or None, "link_id": None},
            "compatible_targets": compatible,
        }
    tgt_p = ws.stations[tgt_sid].ports[tgt_port]
    if tgt_sid == src_sid:
        return {
            "valid": False,
            "reason": f"站间连接不能连接同一工站 {src_sid}",
            "location": {"station": tgt_sid, "port": tgt_port, "link_id": None},
            "compatible_targets": compatible,
        }
    if tgt_p.direction != "in":
        return {
            "valid": False,
            "reason": f"目标端口 {target} 方向为 {tgt_p.direction}，必须是输入端口 (in)",
            "location": {"station": tgt_sid, "port": tgt_port, "link_id": None},
            "compatible_targets": compatible,
        }
    if tgt_p.type != src_p.type:
        return {
            "valid": False,
            "reason": f"端口类型不匹配：{source} ({src_p.type}) 与 {target} ({tgt_p.type})",
            "location": {"station": tgt_sid, "port": tgt_port, "link_id": None},
            "compatible_targets": compatible,
        }
    existing = next(
        ((lid, lk) for lid, lk in ws.cell.links.items() if lk.target == target),
        None,
    )
    if existing and existing[1].source != source:
        return {
            "valid": False,
            "reason": f"目标端口 {target} 已有写入方 {existing[1].source}（关系 {existing[0]}）",
            "location": {"station": tgt_sid, "port": tgt_port, "link_id": existing[0]},
            "compatible_targets": compatible,
        }
    return {
        "valid": True,
        "source": source,
        "target": target,
        "direction": f"{src_p.direction}->{tgt_p.direction}",
        "type": src_p.type,
        "write_owner": src_sid,
        "role": role or "data",
        "relation": relation or "",
        "compatible_targets": compatible,
    }


def parse_request(text: str) -> dict[str, Any] | None:
    """Only accept one explicit, supported edit. All other requests need clarification."""
    text = text.strip()
    if any(word in text for word in ("所有", "全部", "以及", "同时", "不要", "取消", "删除")):
        return None
    rename = re.fullmatch(r"(?:把)?(?:步骤)?(?:名称|名字)(?:改为|改成|设为)\s*[“\"]?(.+?)[”\"]?", text)
    if rename:
        return {"name": rename.group(1)}
    matches = list(re.finditer(r"半秒|\d+(?:\.\d+)?\s*(?:毫秒|ms|分钟|秒|s)", text, re.IGNORECASE))
    if len(matches) != 1:
        return None
    value = matches[0].group()
    if value == "半秒":
        milliseconds = 500
    else:
        amount = float(re.search(r"\d+(?:\.\d+)?", value).group())
        factor = 1 if "毫秒" in value or "ms" in value.lower() else 60000 if "分钟" in value else 1000
        milliseconds = round(amount * factor)
    if "超时" in text:
        return {"timeout_ms": milliseconds}
    if any(word in text for word in ("连续", "保持", "稳定", "确认")):
        return {"stable_ms": milliseconds}
    return None


def patch_step(ws: Workspace, files: dict[str, str], station_id: str, step_no: int,
               changes: dict[str, Any]) -> dict[str, Any]:
    if station_id not in ws.stations:
        raise SpecError("工站不存在，请重新选择")
    station = ws.stations[station_id]
    step = next((item for item in station.steps if item.step == step_no), None)
    if step is None or not changes or set(changes) - EDITABLE:
        raise SpecError("请选择存在的步骤，并指定名称、等待条件、确认时间、超时或后继步骤")
    if "stable_ms" in changes and (not step.wait or step.stable is not None):
        raise SpecError("该步骤没有固定确认时间的等待条件，请在源码中审查其计时表达式")
    if "timeout_ms" in changes and step.on_timeout is None:
        raise SpecError("该步骤尚未定义超时处理，请先补充超时后的去向与报警")
    for field, value in changes.items():
        if field in {"stable_ms", "timeout_ms", "next"} and (
            type(value) is not int or value < 0 or value > 86_400_000
        ):
            raise SpecError(f"{FIELD_LABELS[field]}必须是有效的非负整数")
        if field in {"name", "wait"} and (not isinstance(value, str) or not value.strip()):
            raise SpecError(f"{FIELD_LABELS[field]}不能为空")
    path, document = station_nodes(ws)[station_id]
    file = path.relative_to(ws.root).as_posix()
    text = files[file]
    steps = next(value for key, value in document.value if key.value == "steps")
    if not isinstance(steps, SequenceNode):
        raise SpecError("步骤列表格式无效")
    node = next(item for item in steps.value if isinstance(item, MappingNode) and
                any(key.value == "step" and int(value.value) == step_no for key, value in item.value))
    fields = {key.value: value for key, value in node.value}
    replacements = []
    added = []
    for field, value in changes.items():
        literal = json.dumps(value, ensure_ascii=False)
        if field in fields:
            target = fields[field]
            replacements.append((target.start_mark.index, target.end_mark.index, literal))
        else:
            added.append(f"{field}: {literal}")
    if added:
        if node.flow_style:
            replacements.append((node.end_mark.index - 1, node.end_mark.index - 1, ", " + ", ".join(added)))
        else:
            step_key = next(key for key, _ in node.value if key.value == "step")
            insertion = "".join(" " * step_key.start_mark.column + value + "\n" for value in added)
            position = node.end_mark.index
            line_start = position - node.end_mark.column
            if not text[line_start:position].strip():
                position = line_start
            replacements.append((position, position,
                                 ("" if text[:position].endswith("\n") else "\n") + insertion))
    for start, end, value in sorted(replacements, reverse=True):
        text = text[:start] + value + text[end:]
    candidate = {**files, file: text}
    before = step.model_dump(by_alias=True)
    return {
        "files": candidate, "station": station_id, "step": step_no, "name": step.name,
        "changes": [{"field": field, "label": FIELD_LABELS[field], "before": before[field], "after": value}
                    for field, value in changes.items() if before[field] != value],
        "similar_steps": [{"step": item.step, "name": item.name} for item in station.steps
                          if item.step != step_no and item.name == step.name],
        "diff": "".join(difflib.unified_diff(files[file].splitlines(True), text.splitlines(True),
                                           fromfile=file, tofile=file)),
    }


def patch_step_extended(
    ws: Workspace,
    files: dict[str, str],
    station_id: str,
    step_no: int,
    changes: dict[str, Any],
) -> dict[str, Any]:
    """Edit any valid step field while preserving YAML comments whenever possible."""
    if station_id not in ws.stations:
        raise SpecError(f"工站 {station_id} 不存在")
    station = ws.stations[station_id]
    step = next((item for item in station.steps if item.step == step_no), None)
    if step is None:
        raise SpecError(f"{station_id}: 步骤 {step_no} 不存在")
    if not isinstance(changes, dict) or not changes or (set(changes) - ALL_STEP_FIELDS):
        raise SpecError("步骤修改字段不合法")

    scalar_only = all(
        k in EDITABLE and v is not None and not isinstance(v, (dict, list))
        for k, v in changes.items()
    )
    if scalar_only and (
        ("stable_ms" not in changes or (step.wait and step.stable is None))
        and ("timeout_ms" not in changes or step.on_timeout is not None)
    ):
        return patch_step(ws, files, station_id, step_no, changes)

    path, document = station_nodes(ws)[station_id]
    file = path.relative_to(ws.root).as_posix()
    text = files[file]

    can_ast_patch = True
    steps_node = next((value for key, value in document.value if key.value == "steps"), None)
    if not isinstance(steps_node, SequenceNode):
        can_ast_patch = False
    else:
        node = next(
            (
                item for item in steps_node.value
                if isinstance(item, MappingNode)
                and any(key.value == "step" and int(value.value) == step_no for key, value in item.value)
            ),
            None,
        )
        if node is None:
            can_ast_patch = False

    if can_ast_patch and all(v is not None for v in changes.values()):
        fields = {key.value: value for key, value in node.value}
        replacements: list[tuple[int, int, str]] = []
        added: list[str] = []
        for field, value in changes.items():
            literal = json.dumps(value, ensure_ascii=False)
            if field in fields:
                target = fields[field]
                replacements.append((target.start_mark.index, target.end_mark.index, literal))
            else:
                added.append(f"{field}: {literal}")
        if added:
            if node.flow_style:
                replacements.append((node.end_mark.index - 1, node.end_mark.index - 1, ", " + ", ".join(added)))
            else:
                step_key = next(key for key, _ in node.value if key.value == "step")
                insertion = "".join(" " * step_key.start_mark.column + item + "\n" for item in added)
                position = node.end_mark.index
                line_start = position - node.end_mark.column
                if not text[line_start:position].strip():
                    position = line_start
                replacements.append((
                    position,
                    position,
                    ("" if text[:position].endswith("\n") else "\n") + insertion,
                ))
        for start, end, value in sorted(replacements, reverse=True):
            text = text[:start] + value + text[end:]
    else:
        data = yaml.safe_load(text)
        match = next((item for item in data["steps"] if item["step"] == step_no), None)
        if match is None:
            raise SpecError(f"{file}: 步骤 {step_no} 不存在")
        for field, value in changes.items():
            if value is None:
                match.pop(field, None)
            else:
                match[field] = value
        text = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)

    candidate = {**files, file: text}
    before = step.model_dump(by_alias=True)
    return {
        "files": candidate,
        "station": station_id,
        "step": step_no,
        "name": step.name,
        "changes": [
            {
                "field": field,
                "label": FIELD_LABELS.get(field, field),
                "before": before.get(field),
                "after": value,
            }
            for field, value in changes.items()
            if before.get(field) != value
        ],
        "diff": "".join(difflib.unified_diff(files[file].splitlines(True), text.splitlines(True),
                                             fromfile=file, tofile=file)),
    }
