"""Gateway service for Standard Flow-Node Templates: match, preview, instantiate, tune, guard, detach & custom CRUD."""
from __future__ import annotations

import copy
import inspect
import json
import re
import threading
import uuid
from pathlib import Path
from typing import Any

import yaml

from gateway.app.services.plc import project_store
from plc_engine.af.flow_templates import (
    STANDARD_TOOL_REST_STATION_TEMPLATE,
    CustomStationTemplate,
    get_template,
    list_templates,
    match_templates_by_name,
    registry,
    unregister_template,
)
from plc_engine.af.station.spec import SpecError, Workspace

_SAFE_TUNABLE_STEP_FIELDS = {"name", "requirement", "timeout_ms", "stable_ms"}
_SKELETON_PROTECTED_FIELDS = {"do", "then", "wait", "after", "next", "when", "call", "return", "on_timeout"}
_CUSTOM_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{2,64}$")
_CUSTOM_LOCK = threading.RLock()


def _custom_templates_path() -> Path:
    return project_store.projects_root().parent / "custom_flow_templates.json"


def _read_custom_specs() -> list[dict[str, Any]]:
    path = _custom_templates_path()
    if not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [item for item in raw if isinstance(item, dict) and item.get("id")]
    except (OSError, ValueError):
        return []
    return []


def _write_custom_specs(items: list[dict[str, Any]]) -> None:
    path = _custom_templates_path()
    project_store._atomic_write(path, json.dumps(items, ensure_ascii=False, indent=2))


def _sync_custom_templates() -> list[dict[str, Any]]:
    """Keep process registry synchronized with custom templates under current PLC_WORK_DIR."""
    with _CUSTOM_LOCK:
        specs = _read_custom_specs()
        desired_ids = {str(s["id"]) for s in specs}
        for existing in list(registry.list_templates(include_subflows=True)):
            if getattr(existing, "is_custom", False) and existing.id not in desired_ids:
                unregister_template(existing.id)
        for spec in specs:
            try:
                registry.register(CustomStationTemplate(spec))
            except Exception:  # noqa: BLE001
                continue
        return specs


def list_custom_templates() -> list[dict[str, Any]]:
    with _CUSTOM_LOCK:
        specs = _sync_custom_templates()
        return [
            t.to_schema_dict()
            for t in registry.list_templates()
            if getattr(t, "is_custom", False) and any(s.get("id") == t.id for s in specs)
        ]


def _normalize_custom_payload(payload: dict[str, Any], *, template_id: str | None = None) -> dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise SpecError("自定义模板名称不能为空", code="invalid_request")
    base_id = str(payload.get("base_template_id") or "std.pick_place_station").strip()
    if base_id not in {"std.tool_rest_station", "std.pick_place_station", "std.general_work_station", "custom.snapshot"}:
        raise SpecError(
            "自定义模板仅支持基于 std.tool_rest_station、std.pick_place_station、std.general_work_station 或 custom.snapshot 创建",
            code="invalid_request",
        )
    try:
        raw_ver = payload.get("version")
        version = 1 if raw_ver is None else int(raw_ver)
    except (TypeError, ValueError) as exc:
        raise SpecError(f"模板版本号必须是整数: {payload.get('version')!r}", code="invalid_request") from exc
    if isinstance(payload.get("version"), bool) or version < 1:
        raise SpecError("模板版本号必须是正整数", code="invalid_request")
    short_badge = str(payload.get("short_badge") or "CUSTOM v1").strip()[:24] or "CUSTOM v1"
    raw_id = template_id or str(payload.get("id") or "").strip()
    if not raw_id:
        raw_id = f"custom.{uuid.uuid4().hex[:8]}"
    if not raw_id.startswith("custom."):
        raw_id = f"custom.{raw_id}"
    if not _CUSTOM_ID_RE.fullmatch(raw_id):
        raise SpecError("模板 ID 仅允许字母、数字、点、下划线和连字符", code="invalid_request")
    raw_kw = payload.get("keywords")
    if isinstance(raw_kw, str):
        keywords = [k.strip() for k in re.split(r"[,，、;\s]+", raw_kw) if k.strip()]
    elif isinstance(raw_kw, list):
        keywords = [str(k).strip() for k in raw_kw if str(k).strip()]
    else:
        keywords = []
    if not keywords:
        keywords = [name]

    default_profile = dict(payload.get("default_profile") or {})
    default_params = dict(payload.get("default_params") or {})
    default_hooks = dict(payload.get("default_hooks") or {})
    base_tpl = registry.get(base_id)
    if base_tpl is not None:
        param_defs = {p.key: p for p in getattr(base_tpl, "params", ())}
        for pk, pv in list(default_params.items()):
            pdef = param_defs.get(pk)
            if pdef is None or pv is None:
                continue
            if pdef.type == "int":
                if isinstance(pv, bool):
                    raise SpecError(f"默认参数 {pk} 不能为布尔值", code="invalid_request")
                try:
                    ival = int(pv)
                except (TypeError, ValueError) as exc:
                    raise SpecError(f"默认参数 {pk} 必须是整数: {pv!r}", code="invalid_request") from exc
                if pdef.min is not None and ival < pdef.min:
                    raise SpecError(f"默认参数 {pk}={ival} 小于最小值 {pdef.min}", code="invalid_request")
                if pdef.max is not None and ival > pdef.max:
                    raise SpecError(f"默认参数 {pk}={ival} 大于最大值 {pdef.max}", code="invalid_request")
                default_params[pk] = ival
            elif pdef.type == "bool":
                if not isinstance(pv, bool):
                    raise SpecError(f"默认参数 {pk} 必须是布尔值: {pv!r}", code="invalid_request")
                default_params[pk] = pv

    snapshot = copy.deepcopy(payload["station_snapshot"]) if isinstance(payload.get("station_snapshot"), dict) else None
    return {
        "id": raw_id,
        "version": version,
        "name": name,
        "short_badge": short_badge,
        "category": str(payload.get("category") or "自定义工位模板").strip() or "自定义工位模板",
        "description": str(payload.get("description") or f"基于 {base_id} 的可复用工位模板").strip(),
        "base_template_id": base_id,
        "keywords": keywords,
        "default_profile": default_profile,
        "default_params": default_params,
        "default_hooks": default_hooks,
        **({"station_snapshot": snapshot} if snapshot is not None else {}),
    }


def create_custom_template(payload: dict[str, Any]) -> dict[str, Any]:
    with _CUSTOM_LOCK:
        specs = _sync_custom_templates()
        item = _normalize_custom_payload(payload)
        if any(str(s.get("id")) == item["id"] for s in specs):
            raise SpecError(f"自定义模板 {item['id']} 已存在", code="duplicate")
        specs.append(item)
        _write_custom_specs(specs)
        tpl = CustomStationTemplate(item)
        registry.register(tpl)
        return tpl.to_schema_dict()


def update_custom_template(template_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with _CUSTOM_LOCK:
        specs = _sync_custom_templates()
        idx = next((i for i, s in enumerate(specs) if str(s.get("id")) == template_id), None)
        if idx is None:
            raise SpecError(f"未找到自定义模板 {template_id}", code="dangling_ref")
        merged = {**specs[idx], **payload, "id": template_id}
        item = _normalize_custom_payload(merged, template_id=template_id)
        specs[idx] = item
        _write_custom_specs(specs)
        tpl = CustomStationTemplate(item)
        registry.register(tpl)
        return tpl.to_schema_dict()


def delete_custom_template(template_id: str) -> dict[str, Any]:
    with _CUSTOM_LOCK:
        specs = _sync_custom_templates()
        remaining = [s for s in specs if str(s.get("id")) != template_id]
        if len(remaining) == len(specs):
            raise SpecError(f"未找到自定义模板 {template_id}", code="dangling_ref")
        _write_custom_specs(remaining)
        unregister_template(template_id)
        return {"deleted": template_id}


def _collect_station_snapshot(
    files: dict[str, str],
    ws: Workspace,
    station_id: str,
    st_doc: dict[str, Any],
) -> dict[str, Any]:
    cell_doc = yaml.safe_load(files["cell.yaml"]) or {}
    st_model = ws.stations[station_id]
    st_num = int(st_model.number)
    source_key = str(st_doc.get("station") or station_id)

    # Resolve devices for the specific station_id (handling multi-instance types cleanly)
    devices_snap = copy.deepcopy(st_doc.get("devices") or {})
    if st_doc.get("instances"):
        inst_entry = next(
            (i for i in st_doc["instances"] if isinstance(i, dict) and str(i.get("id")) == station_id),
            None,
        )
        if inst_entry:
            inst_io = inst_entry.get("io") or {}
            inst_devs = inst_entry.get("devices") or {}
            for dname, dspec in devices_snap.items():
                if not isinstance(dspec, dict):
                    continue
                if dname in inst_io:
                    dspec["io"] = copy.deepcopy(inst_io[dname])
                if dname in inst_devs and isinstance(inst_devs[dname], dict):
                    dspec.update(copy.deepcopy(inst_devs[dname]))

    # Collect referenced signals and components
    referenced_sigs: set[str] = set()
    for dspec in devices_snap.values():
        if not isinstance(dspec, dict):
            continue
        io_val = dspec.get("io")
        if isinstance(io_val, dict):
            referenced_sigs.update(str(v) for v in io_val.values() if isinstance(v, str) and not v.startswith("@"))
        elif isinstance(io_val, list):
            for elem in io_val:
                if isinstance(elem, dict):
                    referenced_sigs.update(str(v) for v in elem.values() if isinstance(v, str) and not v.startswith("@"))
    tool_doc = st_doc.get("tool")
    if isinstance(tool_doc, dict) and tool_doc.get("signal"):
        referenced_sigs.add(str(tool_doc["signal"]))

    cell_signals = cell_doc.get("signals") or {}
    signals_snap: dict[str, Any] = {}
    for sname, sspec in cell_signals.items():
        if not isinstance(sspec, dict):
            continue
        if (
            sname in referenced_sigs
            or sspec.get("station") == st_num
            or sspec.get("owner_station") == station_id
            or sname.startswith(f"{station_id}_")
            or sname.startswith(f"{source_key}_")
        ):
            signals_snap[sname] = copy.deepcopy(sspec)

    referenced_comps: set[str] = {
        str(s.get("component"))
        for s in signals_snap.values()
        if isinstance(s, dict) and s.get("component")
    }
    for dspec in devices_snap.values():
        if isinstance(dspec, dict) and dspec.get("component"):
            referenced_comps.add(str(dspec["component"]))
    for g in st_doc.get("guards") or []:
        if isinstance(g, dict) and isinstance(g.get("alarm"), dict) and g["alarm"].get("component"):
            referenced_comps.add(str(g["alarm"]["component"]))
    for s in st_doc.get("steps") or []:
        if not isinstance(s, dict):
            continue
        for h in s.get("when") or []:
            if isinstance(h, dict) and isinstance(h.get("alarm"), dict) and h["alarm"].get("component"):
                referenced_comps.add(str(h["alarm"]["component"]))
        if isinstance(s.get("on_timeout"), dict) and isinstance(s["on_timeout"].get("alarm"), dict):
            comp = s["on_timeout"]["alarm"].get("component")
            if comp:
                referenced_comps.add(str(comp))

    cell_comps = cell_doc.get("components") or {}
    comps_snap = {
        cname: copy.deepcopy(cell_comps[cname])
        for cname in referenced_comps
        if cname in cell_comps
    }

    snapshot: dict[str, Any] = {
        "source_station": station_id,
        "source_key": source_key,
        "role": str(st_doc.get("role") or "station"),
        "region": str(st_doc.get("region") or "R1"),
        "devices": devices_snap,
        "ports": copy.deepcopy(st_doc.get("ports") or {}),
        "vars": copy.deepcopy(st_doc.get("vars") or {}),
        "guards": copy.deepcopy(st_doc.get("guards") or []),
        "sequences": copy.deepcopy(st_doc.get("sequences") or {}),
        "steps": copy.deepcopy(st_doc.get("steps") or []),
        "initial_step": int(st_doc.get("initial_step", 0)),
        "stop_step": st_doc.get("stop_step"),
        "fault_step": int(st_doc.get("fault_step", 999)),
        "tool": copy.deepcopy(tool_doc) if isinstance(tool_doc, dict) else None,
        "signals": signals_snap,
        "components": comps_snap,
        "problems": copy.deepcopy(cell_doc.get("problems") or {}),
    }
    for opt_key in ("reset_step", "start_step", "hold_step", "suspend_step", "complete_step"):
        if st_doc.get(opt_key) is not None:
            snapshot[opt_key] = int(st_doc[opt_key])
    return snapshot


def save_station_as_custom_template(
    files: dict[str, str],
    station_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if not files or "cell.yaml" not in files:
        raise SpecError("当前工程尚未生成蓝图，无法保存为模板", code="invalid_request")
    ws = Workspace.from_files(files)
    if station_id not in ws.station_files:
        raise SpecError(f"工站 {station_id} 不存在", code="dangling_ref", station=station_id)
    st_doc = yaml.safe_load(files[ws.station_files[station_id]]) or {}
    all_nodes = [n for n in (st_doc.get("flow_nodes") or []) if isinstance(n, dict)]
    active_nodes = [n for n in all_nodes if not n.get("detached")]
    ref_nodes = active_nodes or all_nodes

    tids = {str(n.get("template") or "") for n in ref_nodes}
    if "std.tool_rest_station" in tids:
        base_id = "std.tool_rest_station"
    elif any(t in {"std.pick_pair", "std.place_pair", "std.pick_place_station"} for t in tids):
        base_id = "std.pick_place_station"
    elif "std.general_work_station" in tids:
        base_id = "std.general_work_station"
    else:
        base_id = "custom.snapshot" if not ref_nodes else "std.general_work_station"

    merged_profile: dict[str, Any] = {}
    merged_params: dict[str, Any] = {}
    merged_hooks: dict[str, Any] = {}
    for node in ref_nodes:
        merged_profile.update(dict(node.get("profile") or {}))
        merged_params.update(dict(node.get("params") or {}))
        merged_hooks.update(dict(node.get("hooks") or {}))

    snapshot = _collect_station_snapshot(files, ws, station_id, st_doc)
    st_name = str(st_doc.get("name") or station_id)
    create_payload = {
        "name": str(payload.get("name") or f"{st_name}模板").strip(),
        "short_badge": payload.get("short_badge") or "CUSTOM v1",
        "description": payload.get("description") or f"从工站「{st_name}」保存的自定义标准工位模板",
        "base_template_id": base_id,
        "keywords": payload.get("keywords") or [st_name, str(payload.get("name") or st_name)],
        "default_profile": merged_profile,
        "default_params": merged_params,
        "default_hooks": merged_hooks,
        "station_snapshot": snapshot,
    }
    return create_custom_template(create_payload)


def list_flow_templates(include_subflows: bool = False) -> list[dict[str, Any]]:
    with _CUSTOM_LOCK:
        _sync_custom_templates()
        return list_templates(include_subflows=include_subflows)


def match_flow_templates(name: str, prompt: str = "", include_subflows: bool = False) -> dict[str, Any]:
    with _CUSTOM_LOCK:
        _sync_custom_templates()
        matches = match_templates_by_name(name, prompt, include_subflows=include_subflows)
        top = matches[0] if matches else None
        return {
            "query": name,
            "matches": matches,
            "top_match": top,
        }


def _resolve_template(template_id: str | None, name: str = "", prompt: str = "") -> tuple[Any, dict[str, Any] | None]:
    with _CUSTOM_LOCK:
        _sync_custom_templates()
        tid = str(template_id or "").strip()
        if not tid or tid == "auto":
            matches = match_templates_by_name(name, prompt)
            if not matches:
                raise SpecError(
                    f"未能根据名称「{name or prompt}」自动匹配到标准流程模板，请手动选择模板",
                    code="template_not_matched",
                )
            top = matches[0]
            tpl = get_template(top["template_id"])
            if tpl is None:
                raise SpecError(f"未找到标准流程模板 {top['template_id']}", code="dangling_ref")
            return tpl, top
        tpl = get_template(tid)
        if tpl is None:
            raise SpecError(f"未知标准流程模板：{tid}", code="dangling_ref")
        matches = match_templates_by_name(name, prompt, include_subflows=True) if (name or prompt) else []
        top = next((m for m in matches if m["template_id"] == tid), None)
        return tpl, top


def preview_flow_template(operation: dict[str, Any]) -> dict[str, Any]:
    name = str(operation.get("name") or "")
    prompt = str(operation.get("prompt") or "")
    tpl, matched = _resolve_template(operation.get("template_id"), name, prompt)
    profile = dict(operation.get("profile") or {})
    if not profile and matched and matched.get("inferred_profile"):
        profile = dict(matched["inferred_profile"])
    params = dict(operation.get("params") or {})
    roles = tuple(getattr(tpl, "roles", ("pair",)) or ("pair",))
    default_mode = "pair" if "pair" in roles else "station_only"
    mode = str(operation.get("mode") or default_mode)
    if mode not in roles and mode != "attach_existing":
        mode = default_mode
    preview = tpl.preview(name=name, mode=mode, profile=profile, params=params)
    if matched:
        preview["matched"] = matched
    return preview


def instantiate_flow_node(
    files: dict[str, str],
    project_name: str,
    operation: dict[str, Any],
) -> dict[str, str]:
    name = str(operation.get("name") or operation.get("label") or "").strip()
    prompt = str(operation.get("prompt") or "").strip()
    tpl, matched = _resolve_template(operation.get("template_id"), name, prompt)
    profile = dict(operation.get("profile") or {})
    if not profile and matched and matched.get("inferred_profile"):
        profile = dict(matched["inferred_profile"])
    roles = tuple(getattr(tpl, "roles", ("pair",)) or ("pair",))
    default_mode = "pair" if "pair" in roles else "station_only"
    mode = str(operation.get("mode") or default_mode)
    if mode not in roles and mode != "attach_existing":
        mode = default_mode
    station_id = str(operation.get("station") or "").strip()
    hand_station = str(operation.get("hand_station") or "").strip()
    params = dict(operation.get("params") or {})
    hooks = dict(operation.get("hooks") or {})

    kwargs: dict[str, Any] = {
        "name": name,
        "mode": mode,
        "station_id": station_id,
        "hand_station": hand_station,
        "profile": profile,
        "params": params,
        "hooks": hooks,
    }
    sig = inspect.signature(tpl.instantiate)
    if "instance_count" in sig.parameters and operation.get("instance_count") is not None:
        raw_cnt = operation.get("instance_count")
        if isinstance(raw_cnt, bool):
            raise SpecError(f"instance_count 不能为布尔值: {raw_cnt!r}", code="invalid_request")
        try:
            kwargs["instance_count"] = int(raw_cnt)
        except (TypeError, ValueError) as exc:
            raise SpecError(f"instance_count 必须是整数: {raw_cnt!r}", code="invalid_request") from exc
    if "wire_to_scheduler" in sig.parameters and operation.get("wire_to_scheduler") is not None:
        kwargs["wire_to_scheduler"] = bool(operation.get("wire_to_scheduler"))

    return tpl.instantiate(files, project_name, **kwargs)


def tune_flow_node(files: dict[str, str], operation: dict[str, Any]) -> dict[str, str]:
    with _CUSTOM_LOCK:
        _sync_custom_templates()
        ws = Workspace.from_files(files)
        station_id = str(operation.get("station") or "").strip()
        if station_id not in ws.stations:
            raise SpecError(f"工站 {station_id or '(未指定)'} 不存在", code="dangling_ref")
        st_path = ws.station_files[station_id]
        st_doc = yaml.safe_load(files[st_path])
        flow_nodes = list(st_doc.get("flow_nodes") or [])
        if not flow_nodes:
            raise SpecError(f"工站 {station_id} 当前未挂载标准流程节点", code="invalid_request", station=station_id)

        node_id = str(operation.get("node_id") or "").strip()
        if not node_id and len(flow_nodes) == 1:
            node_id = str(flow_nodes[0].get("id") or "")
        target = next((n for n in flow_nodes if n.get("id") == node_id), None)
        if target is None:
            raise SpecError(f"工站 {station_id} 中未找到流程节点 {node_id}", code="dangling_ref", station=station_id)
        if target.get("detached"):
            raise SpecError(
                f"流程节点「{target.get('label') or node_id}」已拆解为普通步骤，请在单步编辑中修改。",
                code="flow_node_detached",
                station=station_id,
            )

        tpl = get_template(str(target.get("template") or ""))
        if tpl is None:
            raise SpecError(f"未知流程模板 {target.get('template')}", code="dangling_ref", station=station_id)

        return tpl.rebuild_station(
            files,
            station_id=station_id,
            node_id=node_id,
            profile=operation.get("profile") if isinstance(operation.get("profile"), dict) else None,
            params=operation.get("params") if isinstance(operation.get("params"), dict) else None,
            hooks=operation.get("hooks") if isinstance(operation.get("hooks"), dict) else None,
            label=operation.get("label"),
            sync_peer=bool(operation.get("sync_peer", True)),
        )


def detach_flow_node(files: dict[str, str], operation: dict[str, Any]) -> dict[str, str]:
    ws = Workspace.from_files(files)
    station_id = str(operation.get("station") or "").strip()
    if station_id not in ws.stations:
        raise SpecError(f"工站 {station_id or '(未指定)'} 不存在", code="dangling_ref")
    st_path = ws.station_files[station_id]
    st_doc = yaml.safe_load(files[st_path])
    flow_nodes = list(st_doc.get("flow_nodes") or [])
    node_id = str(operation.get("node_id") or "").strip()
    if not node_id and len(flow_nodes) == 1:
        node_id = str(flow_nodes[0].get("id") or "")
    idx = next((i for i, n in enumerate(flow_nodes) if n.get("id") == node_id), None)
    if idx is None:
        raise SpecError(f"工站 {station_id} 中未找到流程节点 {node_id}", code="dangling_ref", station=station_id)

    node = dict(flow_nodes[idx])
    node["detached"] = True
    node["locked_steps"] = []
    flow_nodes[idx] = node
    st_doc["flow_nodes"] = flow_nodes
    out = {**files, st_path: yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)}
    Workspace.from_files(out)
    return out


def assert_step_mutation_allowed(
    station_doc: dict[str, Any],
    step_no: int,
    *,
    kind: str,
    changes: dict[str, Any] | None = None,
) -> None:
    """Enforce locked safety skeleton invariants on attached flow-template steps."""
    station_id = str(station_doc.get("station") or "")
    for node in station_doc.get("flow_nodes") or []:
        if not isinstance(node, dict) or node.get("detached"):
            continue
        locked = set(int(x) for x in (node.get("locked_steps") or []))
        if step_no not in locked:
            continue
        label = str(node.get("label") or node.get("template") or node.get("id") or "标准流程")
        if kind == "delete_step":
            raise SpecError(
                f"步骤 {step_no} 属于「{label}」的安全骨架步骤，禁止删除；请通过「模板微调」修改参数，或先执行「拆解为普通步骤」。",
                code="flow_skeleton_locked",
                station=station_id,
                step=step_no,
            )
        if kind in {"step", "edit_step"}:
            changed_keys = {str(k) for k, v in (changes or {}).items() if v is not None}
            blocked = sorted(changed_keys & _SKELETON_PROTECTED_FIELDS)
            if blocked:
                raise SpecError(
                    f"步骤 {step_no} 属于「{label}」的安全骨架步骤，字段 {', '.join(blocked)} 已锁定；可在右侧「模板微调」调整超时/稳定时间，或点击「拆解为普通步骤」后自由编辑。",
                    code="flow_skeleton_locked",
                    station=station_id,
                    step=step_no,
                )
            disallowed = sorted(changed_keys - _SAFE_TUNABLE_STEP_FIELDS)
            if disallowed:
                raise SpecError(
                    f"步骤 {step_no} 安全骨架仅允许微调名称/延时/超时（禁止修改 {', '.join(disallowed)}）",
                    code="flow_skeleton_locked",
                    station=station_id,
                    step=step_no,
                )


_DOCK_STATION_RE = re.compile(r"工具休息|休息工?位|刀库|工具取放|工具座")
_HAND_STATION_RE = re.compile(r"机器人|机械臂|机器臂|机械手|搬运|执行器")


def find_default_hand_station(ws: Workspace) -> tuple[str, bool]:
    """Locate the primary robot/handler station ID and whether it uses robot_job."""
    for sid, st in ws.stations.items():
        if st.role == "process":
            continue
        if any(d.driver == "robot_job" for d in st.devices.values()):
            return sid, True
        if any(fn.role == "hand" and not fn.detached for fn in getattr(st, "flow_nodes", ())):
            return sid, "Robot" in st.devices
    for sid, st in ws.stations.items():
        if st.role != "process" and _HAND_STATION_RE.search(st.name or ""):
            return sid, any(d.driver == "robot_job" for d in st.devices.values())
    return "", False


def _has_real_working_steps(st_doc: dict[str, Any]) -> bool:
    """Return True if station already contains non-placeholder working steps beyond idle/stop/fault."""
    initial_step = int(st_doc.get("initial_step", 0))
    fault_step = int(st_doc.get("fault_step", 999))
    stop_step = st_doc.get("stop_step")
    skip = {initial_step, fault_step}
    if stop_step is not None:
        skip.add(int(stop_step))
    for step in st_doc.get("steps") or []:
        if not isinstance(step, dict):
            continue
        sno = int(step.get("step", -1))
        if sno in skip or step.get("placeholder"):
            continue
        return True
    return False


def recommend_flow_templates_for_workspace(
    files: dict[str, str],
    prompt_text: str = "",
) -> list[dict[str, Any]]:
    """Recommend station-level flow templates (atomic Pick+Place or General Work) for stations."""
    if not files or "cell.yaml" not in files:
        return []
    _sync_custom_templates()
    ws = Workspace.from_files(files)
    hand_sid, hand_is_robot = find_default_hand_station(ws)
    hand_file = ws.station_files.get(hand_sid, "") if hand_sid else ""

    seen_files: set[str] = set()
    ops: list[dict[str, Any]] = []

    for sid, st in ws.stations.items():
        if st.role == "process":
            continue
        st_path = ws.station_files[sid]
        if st_path in seen_files or (hand_file and st_path == hand_file):
            continue
        seen_files.add(st_path)

        st_doc = yaml.safe_load(files[st_path])
        type_name = str((st_doc or {}).get("name") or st.name or sid)
        mounted = {
            fn.template
            for fn in getattr(st, "flow_nodes", ())
            if not getattr(fn, "detached", False)
        }
        infer_src = f"{type_name} {st.name} {prompt_text}"

        tid = ""
        reason = ""
        if _DOCK_STATION_RE.search(f"{type_name} {st.name}"):
            tid = "std.tool_rest_station"
            reason = f"识别到「{type_name}」为工具休息/纯取放工位，植入标准互斥仲裁模板（零运动耦合，KUKA专职移动搬运）"
        else:
            matches = match_templates_by_name(type_name)
            if matches and float(matches[0].get("confidence") or 0) >= 0.7:
                tid = str(matches[0]["template_id"])
                reason = str(matches[0].get("reason") or f"按工位命名「{type_name}」匹配标准工位模板")

        if not tid:
            continue
        if tid == "std.pick_place_station" and {"std.pick_pair", "std.place_pair"}.issubset(mounted):
            continue
        if tid in mounted:
            continue
        if tid == "std.general_work_station" and _has_real_working_steps(st_doc or {}):
            continue

        tpl = get_template(tid)
        if tpl is None:
            continue
        profile = tpl.infer_profile(infer_src)
        if tid == "std.tool_rest_station":
            sensors_cnt = sum(1 for d in st.devices.values() if d.driver == "digital_sensor")
            profile["has_dock"] = any(d.driver in {"dock", "actuator_2pos", "valve_1sol"} for d in st.devices.values()) or bool(
                profile.get("has_dock") and ("旋转气缸" in infer_src or "保护" in infer_src or "防尘盖" in infer_src or "锁紧" in infer_src)
            )
            profile["part_sensor"] = "dual" if sensors_cnt >= 2 else profile.get("part_sensor", "single")
            profile["has_tool_id"] = any(d.driver == "tool_id_pins" for d in st.devices.values()) or bool(profile.get("has_tool_id", False))
        elif hand_is_robot and "controller" in profile:
            profile["controller"] = "robot_job"
        ops.append(
            {
                "kind": "instantiate_flow_node",
                "template_id": tid,
                "mode": "attach_existing",
                "station": sid,
                **({"hand_station": hand_sid} if hand_sid and tid == "std.pick_place_station" else {}),
                "name": type_name,
                "prompt": f"为 {type_name}（{sid}）自动植入 {tpl.name}（{tpl.short_badge}）",
                "profile": profile,
                "reason": reason,
            }
        )
    return ops


def _next_free_step_num(used: set[int], start: int) -> int:
    cand = start
    while cand in used:
        cand += 1
    used.add(cand)
    return cand


def _rewrite_scheduler_for_tool_rest(
    st00: dict[str, Any],
    inst_tool_map: dict[str, tuple[int, int, str]],
) -> None:
    """Rewrite synthesized ST00 Op*_Req/Done steps to drive Req_Pick/Allow_Pick/Op_Done & Req_Place/Allow_Place."""
    raw_steps = list(st00.get("steps") or [])
    if not raw_steps or not inst_tool_map:
        return

    step_by_no: dict[int, dict[str, Any]] = {int(s["step"]): dict(s) for s in raw_steps if isinstance(s, dict) and "step" in s}
    used_nos = set(step_by_no.keys())

    def _find_req_port(step_doc: dict[str, Any]) -> tuple[str, str] | None:
        for stmt in step_doc.get("do") or []:
            if isinstance(stmt, dict) and stmt.get("value") is True:
                target = str(stmt.get("set") or "")
                if target.startswith("Port.") and target.endswith("_Req"):
                    body = target[len("Port.") :]
                    sid, _, pname = body.partition("_")
                    if sid in inst_tool_map:
                        return sid, pname
        return None

    def _step_calls_robot_place(step_doc: dict[str, Any]) -> bool:
        name = str(step_doc.get("name") or "")
        return ("放回" in name or "place" in name.lower()) and any(
            isinstance(st, dict) and str(st.get("set") or "").endswith("_Req") and str(st.get("set") or "")[5:].partition("_")[0] not in inst_tool_map
            for st in (step_doc.get("do") or [])
        )

    def _step_calls_robot_clamp_or_pick_end(step_doc: dict[str, Any]) -> bool:
        name = str(step_doc.get("name") or "")
        return any(k in name for k in ("夹紧", "作业设备", "机器人作业", "lock_ack"))

    # Group occurrences by instance id in ascending step order
    occurrences: dict[str, list[int]] = {sid: [] for sid in inst_tool_map}
    for sno in sorted(step_by_no):
        hit = _find_req_port(step_by_no[sno])
        if hit:
            occurrences[hit[0]].append(sno)

    # Track old -> replacement step target so predecessors stay linked cleanly
    redirect: dict[int, int] = {}

    for sid, req_steps in occurrences.items():
        if not req_steps:
            continue
        st_num, tool_id, dock_label = inst_tool_map[sid]
        err_when = [{"if": f"Port.{sid}_ErrorID <> 0", "alarm": {"component": "工位响应", "problem": "外部故障", "extra": st_num, "reaction": "abort"}}]

        # Walk complete branch for this instance up to 890/0/999 (regardless of step number ordering)
        first_sno = req_steps[0]
        branch_steps: list[int] = []
        cur = first_sno
        seen_walk: set[int] = set()
        while cur in step_by_no and cur not in seen_walk and cur not in {0, 890, 999}:
            seen_walk.add(cur)
            branch_steps.append(cur)
            nxt = step_by_no[cur].get("next")
            if nxt is None:
                break
            cur = int(nxt)
        branch_set = set(branch_steps)

        def _splice_before(target_sno: int, entry_sno: int, exit_sno: int, skip_sources: set[int]) -> None:
            """Rewire any predecessor inside branch_set pointing at target_sno -> entry_sno."""
            for bsno in list(branch_set):
                if bsno in skip_sources or bsno not in step_by_no:
                    continue
                if step_by_no[bsno].get("next") == target_sno:
                    step_by_no[bsno]["next"] = entry_sno
                for h in step_by_no[bsno].get("when") or []:
                    if isinstance(h, dict) and h.get("goto") == target_sno:
                        h["goto"] = entry_sno
            step_by_no[exit_sno]["next"] = target_sno

        # Find ack-clear companion immediately after each req step
        req_pairs: list[tuple[int, int | None]] = []
        for rs in req_steps:
            nxt = step_by_no[rs].get("next")
            ack_step = int(nxt) if (nxt is not None and int(nxt) in step_by_no and "撤销" in str(step_by_no[int(nxt)].get("name") or "")) else None
            req_pairs.append((rs, ack_step))

        # Locate robot pick/clamp completion and robot place step inside this exact branch order
        robot_place_pos = next((i for i, sno in enumerate(branch_steps) if _step_calls_robot_place(step_by_no[sno])), None)
        robot_place_sno = branch_steps[robot_place_pos] if robot_place_pos is not None else None

        # Pre-pick/post-place classification
        first_rs, first_ack = req_pairs[0]
        after_first_pick = step_by_no[first_ack].get("next") if first_ack is not None else step_by_no[first_rs].get("next")
        if len(req_pairs) >= 2 and (robot_place_pos is None or req_pairs[-1][0] in branch_steps[robot_place_pos:]):
            last_rs, last_ack = req_pairs[-1]
            middle_pre_pick = [(rs, ack) for rs, ack in req_pairs[1:-1]]
        else:
            last_rs, last_ack = (req_pairs[-1] if len(req_pairs) >= 2 else (None, None))
            middle_pre_pick = [(rs, ack) for rs, ack in req_pairs[1:] if rs != last_rs]

        # Skip middle pre-pick steps and relink cleanly
        skip_set: set[int] = set()
        for rs, ack in middle_pre_pick:
            skip_set.add(rs)
            if ack is not None:
                skip_set.add(ack)
        next_after_pick_req = after_first_pick
        while next_after_pick_req is not None and int(next_after_pick_req) in skip_set:
            nx = step_by_no[int(next_after_pick_req)].get("next")
            next_after_pick_req = int(nx) if nx is not None else None
        for rs, _ in middle_pre_pick:
            if next_after_pick_req is not None:
                redirect[rs] = int(next_after_pick_req)

        step_by_no[first_rs] = {
            "step": first_rs,
            "name": f"请求{dock_label} 允许取工具(ID={tool_id})",
            "do": [
                {"set": f"Port.{sid}_Req_ToolID", "value": tool_id},
                {"set": f"Port.{sid}_Req_Place", "value": False},
                {"set": f"Port.{sid}_Req_Pick", "value": True},
            ],
            "when": err_when,
            "wait": f"Port.{sid}_Allow_Pick",
            "timeout_ms": 30000,
            "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": st_num, "reaction": "abort"}},
            "next": next_after_pick_req,
        }
        if first_ack is not None:
            step_by_no.pop(first_ack, None)
            branch_set.discard(first_ack)
        for s_del in skip_set:
            step_by_no.pop(s_del, None)
            branch_set.discard(s_del)

        # 2. Insert Pick Op_Done handshake right after robot picks + clamps (before test/work or place)
        clamp_or_pick_pos = None
        scan_limit = robot_place_pos if robot_place_pos is not None else len(branch_steps)
        for idx_b in range(scan_limit):
            sno = branch_steps[idx_b]
            if sno not in step_by_no or sno == first_rs:
                continue
            sname = str(step_by_no[sno].get("name") or "")
            if any(k in sname for k in ("夹紧", "取工具", "lock_ack", "pick")) and "放回" not in sname:
                # Advance past its companion "撤销" step if present
                clamp_or_pick_pos = idx_b
                if idx_b + 1 < scan_limit and "撤销" in str(step_by_no.get(branch_steps[idx_b + 1], {}).get("name") or ""):
                    clamp_or_pick_pos = idx_b + 1

        post_clamp_target = None
        if clamp_or_pick_pos is not None:
            anchor_sno = branch_steps[clamp_or_pick_pos]
            if anchor_sno in step_by_no and step_by_no[anchor_sno].get("next") is not None:
                post_clamp_target = int(step_by_no[anchor_sno]["next"])
        elif robot_place_sno is not None:
            post_clamp_target = robot_place_sno

        if post_clamp_target is not None and post_clamp_target in step_by_no:
            pick_done_sno = _next_free_step_num(used_nos, 900)
            pick_clr_sno = _next_free_step_num(used_nos, pick_done_sno + 1)
            step_by_no[pick_done_sno] = {
                "step": pick_done_sno,
                "name": f"通知{dock_label} 取走完成",
                "do": [{"set": f"Port.{sid}_Op_Done", "value": True}],
                "when": err_when,
                "wait": f"Port.{sid}_Done",
                "timeout_ms": 30000,
                "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": st_num, "reaction": "abort"}},
                "then": [
                    {"set": f"Port.{sid}_Req_Pick", "value": False},
                    {"set": f"Port.{sid}_Op_Done", "value": False},
                ],
                "next": pick_clr_sno,
            }
            step_by_no[pick_clr_sno] = {
                "step": pick_clr_sno,
                "name": f"等待{dock_label} 取收尾清零",
                "wait": f"NOT Port.{sid}_Done",
                "next": post_clamp_target,
            }
            _splice_before(post_clamp_target, pick_done_sno, pick_clr_sno, {pick_done_sno, pick_clr_sno})
            branch_set.update({pick_done_sno, pick_clr_sno})

        # 3. Insert Req_Place right before robot_place_sno & replace last Op step with Place Op_Done
        if robot_place_sno is not None and robot_place_sno in step_by_no:
            place_req_sno = _next_free_step_num(used_nos, 920)
            step_by_no[place_req_sno] = {
                "step": place_req_sno,
                "name": f"请求{dock_label} 允许放回工具(ID={tool_id})",
                "do": [
                    {"set": f"Port.{sid}_Req_ToolID", "value": tool_id},
                    {"set": f"Port.{sid}_Req_Pick", "value": False},
                    {"set": f"Port.{sid}_Req_Place", "value": True},
                ],
                "when": err_when,
                "wait": f"Port.{sid}_Allow_Place",
                "timeout_ms": 30000,
                "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": st_num, "reaction": "abort"}},
                "next": robot_place_sno,
            }
            _splice_before(robot_place_sno, place_req_sno, place_req_sno, {place_req_sno})
            branch_set.add(place_req_sno)

        if last_rs is not None and last_rs in step_by_no:
            last_end_next = step_by_no[last_ack].get("next") if (last_ack is not None and last_ack in step_by_no) else step_by_no[last_rs].get("next")
            place_clr_sno = last_ack if (last_ack is not None and last_ack in step_by_no) else _next_free_step_num(used_nos, 940)
            step_by_no[last_rs] = {
                "step": last_rs,
                "name": f"通知{dock_label} 放回完成并核验ID",
                "do": [{"set": f"Port.{sid}_Op_Done", "value": True}],
                "when": err_when,
                "wait": f"Port.{sid}_Done",
                "timeout_ms": 30000,
                "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": st_num, "reaction": "abort"}},
                "then": [
                    {"set": f"Port.{sid}_Req_Place", "value": False},
                    {"set": f"Port.{sid}_Op_Done", "value": False},
                ],
                "next": place_clr_sno,
            }
            step_by_no[place_clr_sno] = {
                "step": place_clr_sno,
                "name": f"等待{dock_label} 放收尾清零",
                "wait": f"NOT Port.{sid}_Done",
                "next": last_end_next,
            }

    # Fix any dangling redirect pointers & clean Step 0 / Step 999 resets
    for sdoc in step_by_no.values():
        if sdoc.get("next") in redirect:
            sdoc["next"] = redirect[sdoc["next"]]
        for h in sdoc.get("when") or []:
            if isinstance(h, dict) and h.get("goto") in redirect:
                h["goto"] = redirect[h["goto"]]

    if 0 in step_by_no:
        s0_do = [stmt for stmt in (step_by_no[0].get("do") or []) if not (isinstance(stmt, dict) and any(str(stmt.get("set") or "").startswith(f"Port.{sid}_") for sid in inst_tool_map))]
        s0_when = [
            hw for hw in (step_by_no[0].get("when") or [])
            if not (isinstance(hw, dict) and any(f"Port.{sid}_Reset" in str(hw.get("if") or "") for sid in inst_tool_map))
        ]
        for sid in inst_tool_map:
            s0_do.append({"if": f"Port.{sid}_ErrorID = 0", "do": [{"set": f"Port.{sid}_Reset", "value": False}]})
            s0_when.append({"if": f"Port.{sid}_Reset AND (Port.{sid}_ErrorID = 0)", "do": [{"set": f"Port.{sid}_Reset", "value": False}]})
            s0_when.append({"if": f"Host.Reset AND (Port.{sid}_ErrorID <> 0)", "do": [{"set": f"Port.{sid}_Reset", "value": True}]})
        step_by_no[0]["do"] = s0_do
        if s0_when:
            step_by_no[0]["when"] = s0_when

    if 999 in step_by_no:
        s999_do = [stmt for stmt in (step_by_no[999].get("do") or []) if not (isinstance(stmt, dict) and any(str(stmt.get("set") or "").startswith(f"Port.{sid}_Op") for sid in inst_tool_map))]
        for sid in inst_tool_map:
            s999_do.extend([
                {"set": f"Port.{sid}_Req_Pick", "value": False},
                {"set": f"Port.{sid}_Req_Place", "value": False},
                {"set": f"Port.{sid}_Op_Done", "value": False},
            ])
        step_by_no[999]["do"] = s999_do
        s999_when = list(step_by_no[999].get("when") or [])
        if s999_when and isinstance(s999_when[0], dict):
            w_do = list(s999_when[0].get("do") or [])
            for sid in inst_tool_map:
                w_do.append({"set": f"Port.{sid}_Reset", "value": True})
            s999_when[0]["do"] = w_do
            step_by_no[999]["when"] = s999_when

    st00["steps"] = [step_by_no[k] for k in sorted(step_by_no)]


def _upgrade_synthesized_tool_rest_station(
    files: dict[str, str],
    project_name: str,
    op: dict[str, Any],
) -> dict[str, str]:
    """Upgrade a freshly synthesized tool-rest station (and ST00 caller) in place to std.tool_rest_station."""
    ws = Workspace.from_files(files)
    sid = str(op.get("station") or "").strip()
    if sid not in ws.station_files:
        return instantiate_flow_node(files, project_name, op)
    st_path = ws.station_files[sid]
    st_doc = yaml.safe_load(files[st_path]) or {}
    st_ports = st_doc.get("ports") or {}
    st_flow_nodes = [n for n in (st_doc.get("flow_nodes") or []) if isinstance(n, dict) and not n.get("detached")]
    # Only replace in-place if this station was synthesized with generic Op*_Req/Op*_Done ports and has no active template yet
    if st_flow_nodes or not st_ports or not all(str(p).endswith(("_Req", "_Done")) for p in st_ports):
        return instantiate_flow_node(files, project_name, op)

    out_files = dict(files)
    cell = yaml.safe_load(out_files["cell.yaml"])
    st_key = str(st_doc["station"])
    st_num = int(st_doc["number"])
    inst_entries = [inst for inst in (st_doc.get("instances") or []) if isinstance(inst, dict) and inst.get("id")]
    inst_ids = [str(inst["id"]) for inst in inst_entries] or [st_key]

    # Snapshot original device -> physical signal mapping before clearing legacy Op ports
    preserved_io: dict[str, dict[str, dict[str, str]]] = {}
    preserved_signals: dict[str, dict[str, Any]] = {}
    orig_sigs = cell.get("signals") or {}
    for iid in inst_ids:
        inst_obj = next((x for x in inst_entries if str(x.get("id")) == iid), None)
        io_src = (inst_obj.get("io") if inst_obj else st_doc.get("io")) or {}
        if not io_src and not inst_obj:
            io_src = {dname: (dspec.get("io") or {}) for dname, dspec in (st_doc.get("devices") or {}).items() if isinstance(dspec, dict)}
        preserved_io[iid] = copy.deepcopy(io_src)
        for binds in io_src.values():
            if isinstance(binds, dict):
                for sname in binds.values():
                    if isinstance(sname, str) and sname in orig_sigs:
                        preserved_signals[sname] = copy.deepcopy(orig_sigs[sname])

    # Remove legacy Op* links, handshakes, and ST00 ports cleanly
    sched_path = next(
        (p for p, raw in sorted(out_files.items()) if p.startswith("stations/") and isinstance((d := yaml.safe_load(raw)), dict) and d.get("role") == "process"),
        "",
    )
    sched_doc = yaml.safe_load(out_files[sched_path]) if sched_path else None
    prefixes = tuple(f"{iid}_Op" for iid in inst_ids)
    for k in list((cell.get("links") or {}).keys()):
        if k.startswith(prefixes):
            cell["links"].pop(k, None)
    for k in list((cell.get("handshakes") or {}).keys()):
        if k.startswith(prefixes):
            cell["handshakes"].pop(k, None)
    if isinstance(sched_doc, dict):
        for k in list((sched_doc.get("ports") or {}).keys()):
            if k.startswith(prefixes):
                sched_doc["ports"].pop(k, None)
        # Keep intermediate Workspace.from_files happy by removing dead steps referencing dropped ST01_Op* ports
        kept_sched_steps = []
        for s in (sched_doc.get("steps") or []):
            if not isinstance(s, dict):
                continue
            ns = copy.deepcopy(s)
            if "do" in ns:
                ns["do"] = [st for st in ns["do"] if not (isinstance(st, dict) and any(str(st.get("set") or "").startswith(f"Port.{px}") for px in prefixes))]
            if "then" in ns:
                ns["then"] = [st for st in ns["then"] if not (isinstance(st, dict) and any(str(st.get("set") or "").startswith(f"Port.{px}") for px in prefixes))]
            if isinstance(ns.get("wait"), str) and any(px in ns["wait"] for px in prefixes):
                ns["wait"] = "TRUE"
            kept_sched_steps.append(ns)
        sched_doc["steps"] = kept_sched_steps
        out_files[sched_path] = yaml.safe_dump(sched_doc, allow_unicode=True, sort_keys=False)

    legacy_components = [
        str(dspec.get("component") or "")
        for dspec in (st_doc.get("devices") or {}).values()
        if isinstance(dspec, dict) and dspec.get("component")
    ]
    st_doc["ports"] = {}
    st_doc["steps"] = [
        {"step": 0, "name": "待命分流", "when": []},
        {"step": 999, "name": "故障等待复位", "no_guard": True, "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}]},
    ]
    st_doc["devices"] = {}
    for inst in inst_entries:
        inst["io"] = {}
        inst["devices"] = {}

    out_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)
    out_files[st_path] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)

    upgraded = instantiate_flow_node(out_files, project_name, op)

    # Restore original physical IO signal names & drop unused auto-generated duplicate signals, move steps cleanly to 0..80, 999
    cell_up = yaml.safe_load(upgraded["cell.yaml"])
    st_up = yaml.safe_load(upgraded[st_path])
    up_sigs = cell_up.setdefault("signals", {})
    inst_up = [inst for inst in (st_up.get("instances") or []) if isinstance(inst, dict) and inst.get("id")]

    for idx_i, iid in enumerate(inst_ids):
        orig_dev_io = preserved_io.get(iid) or {}
        target_io = next((x.setdefault("io", {}) for x in inst_up if x["id"] == iid), None)
        target_devs = next((x.setdefault("devices", {}) for x in inst_up if x["id"] == iid), None)
        # Match digital_sensor -> PartPresent (and PartEmpty if dual)
        sensor_sigs = [
            next(iter(binds.values()))
            for dname, binds in orig_dev_io.items()
            if (st_doc.get("devices") or {}).get(dname, {}).get("driver") == "digital_sensor" or ("present" in dname.lower() or "传感" in dname or "empty" in dname.lower())
            if isinstance(binds, dict) and binds
        ]
        # Re-read preserved original digital_sensor IO from preserved_signals
        for dev_key, gen_pin, pref_orig_hint in (("PartPresent", "i_bRaw", "Present"), ("PartEmpty", "i_bRaw", "Empty")):
            cand_orig = next(
                (sname for sname in preserved_signals if sname.startswith(f"{iid}_") and pref_orig_hint.lower() in sname.lower()),
                "",
            )
            gen_dev_io = (target_io.get(dev_key) if target_io is not None else (st_up.get("devices", {}).get(dev_key, {}).get("io"))) or {}
            gen_sig = gen_dev_io.get(gen_pin) if isinstance(gen_dev_io, dict) else ""
            if cand_orig and gen_sig and cand_orig != gen_sig and gen_sig in up_sigs:
                comp_ref = up_sigs[gen_sig]["component"]
                up_sigs[cand_orig] = {**preserved_signals[cand_orig], "component": comp_ref}
                up_sigs.pop(gen_sig, None)
                if target_io is not None:
                    for d_binds in target_io.values():
                        if isinstance(d_binds, dict):
                            for pk, pv in list(d_binds.items()):
                                if pv == gen_sig:
                                    d_binds[pk] = cand_orig
                for d_spec in (st_up.get("devices") or {}).values():
                    if isinstance(d_spec, dict) and isinstance(d_spec.get("io"), dict):
                        for pk, pv in list(d_spec["io"].items()):
                            if pv == gen_sig:
                                d_spec["io"][pk] = cand_orig
        # Restore preserved ToolId addresses/manual_only metadata
        for sname, sspec in preserved_signals.items():
            if sname.startswith(f"{iid}_ToolId_") and sname in up_sigs:
                for attr in ("address", "tag_name", "manual_only"):
                    if attr in sspec:
                        up_sigs[sname][attr] = sspec[attr]

    for comp_name in set(legacy_components):
        if comp_name not in {s.get("component") for s in up_sigs.values() if isinstance(s, dict)}:
            (cell_up.get("components") or {}).pop(comp_name, None)

    # Rebuild std.tool_rest_station directly at steps 0..80, 999
    eff_profile = dict((st_up.get("flow_nodes") or [{}])[0].get("profile") or STANDARD_TOOL_REST_STATION_TEMPLATE.default_profile())
    eff_params = dict((st_up.get("flow_nodes") or [{}])[0].get("params") or STANDARD_TOOL_REST_STATION_TEMPLATE.default_params())
    eff_hooks = dict((st_up.get("flow_nodes") or [{}])[0].get("hooks") or STANDARD_TOOL_REST_STATION_TEMPLATE.default_hooks())
    up_comps = cell_up.get("components") or {}
    comps_map = {
        "logic": (f"{st_key}_逻辑仲裁", int((up_comps.get(f"{st_key}_逻辑仲裁") or {}).get("number") or 1)),
        "sensor": (f"{st_key}_在位传感", int((up_comps.get(f"{st_key}_在位传感") or {}).get("number") or 2)),
        "tool_id": (f"{st_key}_ToolID识别", int((up_comps.get(f"{st_key}_ToolID识别") or {}).get("number") or 3)),
        "dock": (f"{st_key}_锁紧防尘盖", int((up_comps.get(f"{st_key}_锁紧防尘盖") or {}).get("number") or 10)),
    }
    rest_steps, locked = STANDARD_TOOL_REST_STATION_TEMPLATE._build_steps(
        profile=eff_profile,
        params=eff_params,
        hooks=eff_hooks,
        comps=comps_map,
        st_num=st_num,
        multi_instance=len(inst_entries) > 0,
        base_step=0,
        include_fault=True,
    )
    st_up["steps"] = rest_steps
    st_up["flow_nodes"][0]["step_range"] = [0, 80]
    st_up["flow_nodes"][0]["locked_steps"] = locked

    upgraded["cell.yaml"] = yaml.safe_dump(cell_up, allow_unicode=True, sort_keys=False)
    upgraded[st_path] = yaml.safe_dump(st_up, allow_unicode=True, sort_keys=False)

    # Finally rewrite original pre-cleaned ST00 steps to drive the new std.tool_rest_station interface cleanly
    if sched_path and sched_path in files:
        orig_sched = yaml.safe_load(files[sched_path])
        cur_sched = yaml.safe_load(upgraded[sched_path])
        orig_sched["ports"] = cur_sched.get("ports") or {}
        inst_tool_map = {
            iid: (
                int((next((x for x in inst_entries if x["id"] == iid), {})).get("number") or st_num),
                idx + 1,
                str((next((x for x in inst_entries if x["id"] == iid), {})).get("name") or iid),
            )
            for idx, iid in enumerate(inst_ids)
        }
        _rewrite_scheduler_for_tool_rest(orig_sched, inst_tool_map)
        upgraded[sched_path] = yaml.safe_dump(orig_sched, allow_unicode=True, sort_keys=False)

    Workspace.from_files(upgraded)
    return upgraded


def auto_apply_recommended_flow_templates(
    files: dict[str, str],
    project_name: str,
    prompt_text: str = "",
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Best-effort apply recommended flow templates onto synthesized blueprint files."""
    recommendations = recommend_flow_templates_for_workspace(files, prompt_text)
    if not recommendations:
        return files, []
    current = dict(files)
    applied: list[dict[str, Any]] = []
    for op in recommendations:
        try:
            if op["template_id"] == "std.general_work_station":
                ws_cur = Workspace.from_files(current)
                st_path = ws_cur.station_files.get(str(op.get("station") or ""))
                st_doc = yaml.safe_load(current[st_path]) if st_path and st_path in current else {}
                if _has_real_working_steps(st_doc or {}):
                    continue
            if op["template_id"] == "std.tool_rest_station":
                current = _upgrade_synthesized_tool_rest_station(current, project_name, op)
            else:
                current = instantiate_flow_node(current, project_name, op)
            applied.append(
                {
                    "template_id": op["template_id"],
                    "station": op["station"],
                    "hand_station": op.get("hand_station") or "",
                    "name": op["name"],
                    "reason": op.get("reason") or "",
                }
            )
        except (SpecError, KeyError, ValueError):
            continue
    return current, applied
