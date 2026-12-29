"""Step-scoped proposals, blueprint graph projection, reference index, and port validation."""
from __future__ import annotations

import difflib
import json
import re
from pathlib import Path
from typing import Any

import yaml
from yaml.nodes import MappingNode, SequenceNode

from plc_engine.af.station import expr
from plc_engine.af.station.schema_models import Station
from plc_engine.af.station.spec import SpecError, Workspace

EDITABLE = {"name", "requirement", "wait", "stable_ms", "timeout_ms", "next"}
ALL_STEP_FIELDS = {
    "name", "requirement", "wait", "stable", "stable_ms", "after", "next",
    "do", "then", "when", "call", "return", "timeout_ms", "on_timeout",
    "tool_on", "no_guard",
}
FIELD_LABELS = {
    "name": "步骤名称",
    "requirement": "工艺依据",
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
    """YAML node of every station, keyed by station id.

    工位类型的多个实例指向同一个文件：步序只有一份，改一个实例的步骤，同类型的全部实例跟着变。
    """
    result: dict[str, tuple[Path, MappingNode]] = {}
    composed: dict[str, tuple[Path, MappingNode]] = {}
    for sid in sorted(ws.stations):
        rel = ws.station_files[sid]
        if rel not in composed:
            path = ws.root / rel
            node = yaml.compose(ws.read_text(rel))
            if not isinstance(node, MappingNode):
                raise SpecError(f"{Path(rel).name} 的顶层必须是一个映射", code="yaml_structure", file=rel)
            composed[rel] = (path, node)
        result[sid] = composed[rel]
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
            "flow_nodes": [fn.model_dump() for fn in st.flow_nodes],
        })
        st_plan = ws.plans.get(sid, {})
        for dname, dev in st.devices.items():
            planned = st_plan.get(dname)
            ids = [x for x in (planned.device_ids if planned else ()) if x]
            locs = list(dict.fromkeys(x for x in (planned.locations if planned else ()) if x))
            nodes.append({
                "id": f"device:{sid}.{dname}",
                "node_id": f"{sid}.{dname}",
                "kind": "device",
                "station": sid,
                "name": dname,
                "driver": dev.driver,
                "label": dev.label or dname,
                "count": dev.count,
                "device_id": ids[0] if len(ids) == 1 else (", ".join(ids) if ids else ""),
                "device_ids": ids,
                "location": ", ".join(locs),
                "component": (planned.component if planned else "") or dev.component,
                "executable": False,
            })

    station_numbers = {st.number for st in ws.stations.values()}
    has_host_node = False
    for loc_num, loc_name in sorted(ws.cell.stations.items()):
        loc_signals = [name for name, sg in ws.cell.signals.items() if sg.station == loc_num]
        if "上位机" in loc_name or "host" in loc_name.lower():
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

    # 同类型的实例：界面上标出「实例 2/3」，并说明这份步序是共用的
    group_by_type: dict[str, list[dict[str, Any]]] = {}
    for sid, st in ws.stations.items():
        type_id = ws.station_types.get(sid)
        if type_id is not None:
            group_by_type.setdefault(type_id, []).append({"station": sid, "number": st.number, "name": st.name})

    device_index: dict[str, dict[str, Any]] = {}
    for sid, st_plan in sorted(ws.plans.items()):
        st_obj = ws.stations[sid]
        for dname, planned in st_plan.items():
            if dname == "Req":
                continue
            for pos, dev_id in enumerate(planned.device_ids):
                if not dev_id:
                    continue
                loc = planned.locations[pos] if pos < len(planned.locations) else ""
                device_index[dev_id] = {
                    "device_id": dev_id,
                    "station": sid,
                    "station_name": st_obj.name or sid,
                    "device": dname,
                    "index": (pos + 1) if planned.is_array else None,
                    "driver": planned.spec.driver,
                    "label": planned.spec.label or dname,
                    "location": loc or ws.cell.stations.get(st_obj.number, st_obj.name or sid),
                }

    def condition_trees(station: Station) -> dict[str, tuple]:
        # Share the compiler's operator precedence with the read-only analysis views.
        texts = {h.if_ for h in station.guards}
        for step in station.steps:
            texts.update(h.if_ for h in step.when)
            if step.wait:
                texts.add(step.wait)
        return {text: expr.parse(text) for text in sorted(texts) if text}

    def _station_devices_payload(sid: str, station: Station) -> dict[str, Any]:
        st_plan = ws.plans.get(sid, {})
        out: dict[str, Any] = {}
        for dname, dev in station.devices.items():
            dumped = dev.model_dump(by_alias=True)
            planned = st_plan.get(dname)
            if planned is not None:
                ids = [x for x in planned.device_ids if x]
                locs = list(dict.fromkeys(x for x in planned.locations if x))
                dumped["device_id"] = list(ids) if planned.is_array else (ids[0] if ids else "")
                dumped["location"] = list(planned.locations) if planned.is_array else (", ".join(locs) if locs else "")
                dumped["component"] = planned.component or dev.component
            out[dname] = dumped
        return out

    from plc_engine.af.station.coordination import describe
    return {
        "coordination":describe(ws),
        "name": ws.cell.name,
        "title": ws.cell.title or ws.cell.name,
        "profile": ws.effective_profile(),
        "locations": ws.cell.stations,
        "device_index": device_index,
        "links": {name: link.model_dump() for name, link in ws.cell.links.items()},
        "handshakes": {name: handshake.model_dump() for name, handshake in ws.cell.handshakes.items()},
        "references": references,
        "host": ws.cell.host.model_dump(),
        "params": {name: param.model_dump() for name, param in ws.cell.params.items()},
        "external_dbs": dict(getattr(ws.cell, "external_dbs", {}) or {}),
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
                "devices": _station_devices_payload(sid, station),
                "condition_trees": condition_trees(station),
                "file": str(paths[sid][0].relative_to(ws.root)).replace("\\", "/"),
                "subflows": subflows_by_station[sid],
                "guards": guards_by_station[sid],
                "station_type": ws.station_types.get(sid),
                "station_type_name": ws.station_type_names.get(ws.station_types[sid]) if sid in ws.station_types else None,
                "instances": group_by_type.get(ws.station_types[sid], []) if sid in ws.station_types else [],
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
        if field == "requirement" and not isinstance(value, str):
            raise SpecError(f"{FIELD_LABELS[field]}必须是文本")
    path, document = station_nodes(ws)[station_id]
    file = path.relative_to(ws.root).as_posix()
    text = files[file]
    steps = next(value for key, value in document.value if key.value == "steps")
    if not isinstance(steps, SequenceNode):
        raise SpecError("步骤列表格式无效")
    node = next(item for item in steps.value if isinstance(item, MappingNode) and
                any(key.value == "step" and int(value.value) == step_no for key, value in item.value))
    # 文本改写和 patch_step_extended 共用一套：只动被改的那几个字段，新字段紧跟在这一步最后一个字段后面
    text = _apply_edits(text, _step_field_edits(text, node, changes))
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


class _FlowLayout(Exception):
    """步骤列表写成了行内流程样式，按文本定位不可靠，调用方退回整体重写。"""


def _line_start(text: str, index: int) -> int:
    return text.rfind("\n", 0, index) + 1


def _block_end(text: str, index: int) -> int:
    """``index`` 处的字段内容到哪一行结束：返回那一行换行之后的位置（下一行的行首）。

    块式集合的结束标记会落在下一个 token 所在行的缩进上，那一行本身不属于这个字段。
    """
    start = _line_start(text, index)
    if not text[start:index].strip():
        return start
    newline = text.find("\n", index)
    return len(text) if newline == -1 else newline + 1


def _apply_edits(text: str, edits: list[tuple[int, int, str]]) -> str:
    """从后往前套用互不重叠的文本替换，文件里其余内容（包括注释）原样保留。"""
    for start, end, value in sorted(edits, key=lambda edit: (edit[0], edit[1]), reverse=True):
        text = text[:start] + value + text[end:]
    return text


_LIST_FIELDS = {"do", "then", "when"}


def _node_value(node: yaml.Node) -> Any:
    """节点对应的 Python 值（和 yaml.safe_load 的结果同构），用来和新值逐条比较。"""
    return yaml.constructor.SafeConstructor().construct_document(node)


def _dash_column(text: str, index: int) -> int | None:
    """``index`` 所在的条目是不是以短横线开头；是的话返回短横线所在的列。"""
    line_start = _line_start(text, index)
    prefix = text[line_start:index]
    stripped = prefix.lstrip(" ")
    if not stripped.startswith("-"):
        return None
    return len(prefix) - len(stripped)


def _list_field_edits(text: str, node: yaml.Node, value: Any) -> list[tuple[int, int, str]] | None:
    """动作 / 处理器列表按条目改：两头没变的条目连同它们之间的注释原样留着，只重写中间变掉的一段。

    逐条比较新旧列表，取公共前缀和公共后缀，中间一段整体重写。结构对不上（旧值不是块式列表）
    时返回 None，由调用方整体替换。
    """
    if not isinstance(value, list) or not isinstance(node, SequenceNode):
        return None
    items = node.value
    old_items = [_node_value(item) for item in items]
    start = 0
    while start < len(items) and start < len(value) and old_items[start] == value[start]:
        start += 1
    end_old, end_new = len(items), len(value)
    while end_old > start and end_new > start and old_items[end_old - 1] == value[end_new - 1]:
        end_old -= 1
        end_new -= 1
    if start == end_old and start == end_new:
        return []
    if node.flow_style or not items:
        return None
    dash_col = _dash_column(text, items[0].start_mark.index)
    if dash_col is None:
        return None
    pad = " " * dash_col
    if end_new == start:
        if start == 0 and end_old == len(items):
            # 整栏都删了：交给调用方整体写成空列表，免得只剩一个没有条目的键
            return None
        # 只删其中一段：整行删掉，后面的注释留给下一条
        return [
            (
                _line_start(text, items[start].start_mark.index),
                _block_end(text, items[end_old - 1].end_mark.index),
                "",
            )
        ]
    block = "".join(f"{pad}- {_literal(item)}\n" for item in value[start:end_new])
    if start == len(items):
        # 接在列表末尾
        position = _block_end(text, items[-1].end_mark.index)
        return [(position, position, block if position == 0 or text[position - 1] == "\n" else "\n" + block)]
    if start == end_old:
        # 插在第 start 条之前
        position = _line_start(text, items[start].start_mark.index)
        return [(position, position, block)]
    # 换掉中间一段：第一条沿用原条目前的短横线，其余各占一行。
    # 块式条目的结束标记落在下一条的开头，把中间的换行和缩进也吃掉了，要原样补回来。
    head = _literal(value[start])
    rest = "".join(f"\n{pad}- {_literal(item)}" for item in value[start + 1:end_new])
    last = items[end_old - 1]
    end = last.end_mark.index
    if "\n" in text[_content_end(last):end]:
        rest += "\n" + text[_line_start(text, end):end]
    return [(items[start].start_mark.index, end, head + rest)]


def _is_block_collection(node: yaml.Node) -> bool:
    return isinstance(node, (SequenceNode, MappingNode)) and not node.flow_style


def _content_end(node: yaml.Node) -> int:
    """节点里最后一个实际内容之后的位置，不含后面跟着的注释行和空行。"""
    if isinstance(node, SequenceNode) and node.value:
        return _content_end(node.value[-1])
    if isinstance(node, MappingNode) and node.value:
        return _content_end(node.value[-1][1])
    return node.end_mark.index


_PLAIN_TEXT = re.compile(r"\w[\w.]*")


def _flow_text(value: Any) -> str | None:
    """简单结构写成源文件惯用的行内样式：键、变量名和名字不加引号，表达式和其余字符串加引号；写不出来的返回 None。"""
    if isinstance(value, str):
        return value if _PLAIN_TEXT.fullmatch(value) else json.dumps(value, ensure_ascii=False)
    if value is None or isinstance(value, (bool, int, float)):
        return json.dumps(value)
    if isinstance(value, list):
        parts = [_flow_text(item) for item in value]
        if None in parts:
            return None
        return "[ " + ", ".join(parts) + " ]" if parts else "[]"
    if isinstance(value, dict) and value:
        parts = [(key, _flow_text(item)) for key, item in value.items()]
        if any(not isinstance(key, str) or not _PLAIN_TEXT.fullmatch(key) or text is None for key, text in parts):
            return None
        return "{ " + ", ".join(f"{key}: {text}" for key, text in parts) + " }"
    return None


def _literal(value: Any) -> str:
    """值写进 YAML 的文本：能用行内样式就用，并且重新解析必须等于原值，否则退回 JSON 字面量。"""
    text = _flow_text(value)
    if text is not None:
        try:
            if yaml.safe_load(text) == value:
                return text
        except yaml.YAMLError:
            pass
    return json.dumps(value, ensure_ascii=False)


def _step_field_edits(text: str, node: MappingNode, changes: dict[str, Any]) -> list[tuple[int, int, str]]:
    """把对一个步骤各字段的修改（设值、新增，``None`` 表示删除）换算成原文本上的替换区间。"""
    fields = {key.value: (key, value) for key, value in node.value}
    edits: list[tuple[int, int, str]] = []
    added: list[str] = []
    for field, value in changes.items():
        if value is None:
            # 删掉整个字段，连同它所在的行。整体重写会把文件里的注释全部丢掉。
            if field in fields:
                key_node, value_node = fields[field]
                start, end = key_node.start_mark.index, value_node.end_mark.index
                if node.flow_style:
                    if text.rfind(",", 0, start) > text.rfind("{", 0, start):
                        start = text.rfind(",", 0, start)
                    else:
                        following = text.find(",", end)
                        if following != -1:
                            end = following + 1
                else:
                    start = _line_start(text, start)
                    end = _block_end(text, value_node.end_mark.index)
                edits.append((start, end, ""))
            continue
        literal = _literal(value)
        if field in fields:
            key_node, target = fields[field]
            if field in _LIST_FIELDS:
                item_edits = _list_field_edits(text, target, value)
                if item_edits is not None:
                    edits += item_edits
                    continue
            if _is_block_collection(target):
                # 键和值不在同一行：从键后面（冒号之前）整段换成一行字面量，否则它会和下一行粘在一起
                edits.append((key_node.end_mark.index, _block_end(text, _content_end(target)), f": {literal}\n"))
            else:
                edits.append((target.start_mark.index, target.end_mark.index, literal))
        else:
            added.append(f"{field}: {literal}")
    if added:
        if node.flow_style:
            edits.append((node.end_mark.index - 1, node.end_mark.index - 1, ", " + ", ".join(added)))
        else:
            step_key = next(key for key, _ in node.value if key.value == "step")
            insertion = "".join(" " * step_key.start_mark.column + item + "\n" for item in added)
            # 紧跟在这一步最后一个字段后面。块式步骤的结束标记落在下一步所在行，从那里插会隔着一个空行，
            # 读起来像是下一步的字段。
            position = _block_end(text, _content_end(node))
            edits.append((position, position, ("" if position == 0 or text[:position].endswith("\n") else "\n") + insertion))
    return edits


def _steps_sequence(text: str) -> tuple[MappingNode, SequenceNode]:
    document = yaml.compose(text)
    steps = next(
        (value for key, value in document.value if key.value == "steps" and isinstance(value, SequenceNode)),
        None,
    ) if isinstance(document, MappingNode) else None
    if steps is None:
        raise SpecError("步骤列表格式无效")
    return document, steps


def _find_step_node(steps: SequenceNode, step_no: int) -> MappingNode | None:
    return next(
        (
            item for item in steps.value
            if isinstance(item, MappingNode)
            and any(key.value == "step" and int(value.value) == step_no for key, value in item.value)
        ),
        None,
    )


_STEP_FIELD_ORDER = (
    "requirement", "do", "then", "wait", "stable", "stable_ms", "after", "next", "when", "call", "return",
    "timeout_ms", "on_timeout", "tool_on", "no_guard",
)


def _step_block(new_step: dict[str, Any], dash_col: int) -> str:
    """新步骤的 YAML 文本；值按源文件惯用的行内写法，写不出来的用 JSON 字面量（JSON 是 YAML 的子集）。"""
    keys = ["step", "name"]
    keys += [key for key in _STEP_FIELD_ORDER if key in new_step]
    keys += [key for key in new_step if key not in keys]
    pad = " " * dash_col
    lines = [f"{pad}- step: {int(new_step['step'])}"]
    lines += [f"{pad}  {key}: {_literal(new_step[key])}" for key in keys[1:] if new_step[key] is not None]
    return "\n".join(lines) + "\n"


def insert_step_text(text: str, after_step: int | None, new_step: dict[str, Any]) -> str:
    """在 ``after_step`` 之后插入新步骤，并把顺序出口接上（新步骤接 ``after_step`` 原来的下一步）。"""
    try:
        return _insert_step_in_place(text, after_step, new_step)
    except _FlowLayout:
        data = yaml.safe_load(text)
        step = dict(new_step)
        if after_step is not None:
            prior = next((item for item in data["steps"] if item["step"] == int(after_step)), None)
            step = {**step, "next": prior["next"]}
            prior["next"] = step["step"]
        data["steps"].append(step)
        data["steps"].sort(key=lambda item: item["step"])
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _insert_step_in_place(text: str, after_step: int | None, new_step: dict[str, Any]) -> str:
    _, steps = _steps_sequence(text)
    if steps.flow_style or not steps.value:
        raise _FlowLayout
    prior = None if after_step is None else _find_step_node(steps, int(after_step))
    if after_step is not None and prior is None:
        raise SpecError(f"步骤 {after_step} 不存在")
    edits: list[tuple[int, int, str]] = []
    if prior is not None:
        pointing = _find_step_field(prior, "next")
        if pointing is None:
            raise SpecError(f"步骤 {after_step} 没有顺序出口，不能在它后面插入")
        # 新步骤接上前一步原来的顺序出口，前一步改为走向新步骤
        new_step = {**new_step, "next": int(pointing.value)}
        edits += _step_field_edits(text, prior, {"next": int(new_step["step"])})
        # 紧跟前一步的最后一行。块式步骤的结束标记落在下一步所在行，两步之间可能隔着空行和分节注释，
        # 从那里插会把新步骤归到下一节里。
        anchor = _block_end(text, _content_end(prior))
    else:
        anchor = steps.end_mark.index
    # `_apply_edits` uses pre-edit coordinates on `text`, so keep `position` in pre-edit coordinates.
    position = anchor
    # 缩进照着已有的步骤写：取第一步所在行里短横线前的空格数
    first = steps.value[0]
    prefix = text[_line_start(text, first.start_mark.index):first.start_mark.index]
    if not prefix.lstrip(" ").startswith("-"):
        raise _FlowLayout
    dash_col = len(prefix) - len(prefix.lstrip(" "))
    # 块式步骤的结束标记落在下一步所在行的缩进上；行内样式（一行写完的步骤）结束在行中间，要挪到下一行行首
    if text[_line_start(text, position):position].strip():
        newline = text.find("\n", position)
        position = len(text) if newline == -1 else newline + 1
    else:
        position = _line_start(text, position)
    if position >= len(text):
        # 插在文件末尾：末尾没有换行时先补一个
        lead = "\n" if text and not text.endswith("\n") else ""
        edits.append((len(text), len(text), lead + _step_block(new_step, dash_col)))
    else:
        # 插在前一步最后一行的后面；两步之间原有的空行和分节注释留给后面的步骤
        edits.append((position, position, _step_block(new_step, dash_col)))
    return _apply_edits(text, edits)


def delete_step_text(text: str, step_no: int, *, bridge_next: int | None, bridge: bool) -> str:
    """删掉一个步骤；``bridge`` 为真时把指向它的顺序出口改接到 ``bridge_next``。注释原样保留。"""
    try:
        return _delete_step_in_place(text, step_no, bridge_next=bridge_next, bridge=bridge)
    except _FlowLayout:
        data = yaml.safe_load(text)
        target = next((item for item in data["steps"] if item["step"] == int(step_no)), None)
        if target is None:
            raise SpecError(f"步骤 {step_no} 不存在") from None
        if bridge and target.get("next") is not None:
            for item in data["steps"]:
                if item.get("next") == step_no:
                    item["next"] = bridge_next
        data["steps"] = [item for item in data["steps"] if item["step"] != step_no]
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)


def _delete_step_in_place(text: str, step_no: int, *, bridge_next: int | None, bridge: bool) -> str:
    _, steps = _steps_sequence(text)
    if steps.flow_style:
        raise _FlowLayout
    node = _find_step_node(steps, int(step_no))
    if node is None:
        raise SpecError(f"步骤 {step_no} 不存在")
    if node.flow_style:
        raise _FlowLayout
    edits: list[tuple[int, int, str]] = []
    if bridge:
        for item in steps.value:
            if isinstance(item, MappingNode) and item is not node:
                pointing = _find_step_field(item, "next")
                if pointing is not None and int(pointing.value) == step_no:
                    edits += _step_field_edits(text, item, {"next": bridge_next})
    # 这一步所在的行（短横线所在行到它的最后一个字段）整段删掉，后面的注释留给下一步
    edits.append((_line_start(text, node.start_mark.index), _block_end(text, node.end_mark.index), ""))
    return _apply_edits(text, edits)


def _find_step_field(node: MappingNode, field: str):
    return next((value for key, value in node.value if key.value == field), None)


def _resolve_station_file(files: dict[str, str], station_id: str) -> str:
    direct = f"stations/{station_id}.yaml"
    if direct in files:
        doc = yaml.safe_load(files[direct])
        if isinstance(doc, dict) and doc.get("station") == station_id and not doc.get("instances"):
            return direct
    for rel in sorted(files):
        if not (rel.startswith("stations/") and rel.endswith(".yaml")):
            continue
        doc = yaml.safe_load(files[rel])
        if not isinstance(doc, dict):
            continue
        instances = doc.get("instances") or []
        if instances:
            if any(isinstance(inst, dict) and inst.get("id") == station_id for inst in instances):
                return rel
        elif doc.get("station") == station_id:
            return rel
    raise SpecError(f"工站 {station_id} 不存在", code="dangling_ref", station=station_id)


def patch_step_exits(files: dict[str, str], station_id: str, edits: list[dict[str, Any]]) -> dict[str, str]:
    """一次改掉多个步骤的顺序出口（``[{"step": 50, "next": 52}, ...]``，``next`` 为空表示不接）。

    挪动步骤顺序时，逐个改会经过“有步骤走不到”的中间状态而被校验拦下，所以必须整体成案。
    """
    path = _resolve_station_file(files, station_id)
    text = files[path]
    _, steps = _steps_sequence(text)
    replacements: list[tuple[int, int, str]] = []
    for item in edits:
        node = _find_step_node(steps, int(item["step"]))
        if node is None:
            raise SpecError(f"{station_id}: 步骤 {item['step']} 不存在")
        following = item.get("next")
        replacements += _step_field_edits(
            text, node, {"next": None if following is None else int(following)}
        )
    return {**files, path: _apply_edits(text, replacements)}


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
    if step.placeholder and (changes.get("wait") or changes.get("after")):
        changes = {**changes, "placeholder": None}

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

    if can_ast_patch:
        text = _apply_edits(text, _step_field_edits(text, node, changes))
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
