"""Gateway service for Standard Flow-Node Templates: match, preview, instantiate, tune, guard, detach & custom CRUD."""
from __future__ import annotations

import inspect
import json
import re
import uuid
from pathlib import Path
from typing import Any

import yaml

from gateway.app.services.plc import project_store
from plc_engine.af.flow_templates import (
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
    if base_id not in {"std.pick_place_station", "std.general_work_station"}:
        raise SpecError("自定义模板仅支持基于 std.pick_place_station 或 std.general_work_station 创建", code="invalid_request")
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
    return {
        "id": raw_id,
        "version": int(payload.get("version") or 1),
        "name": name,
        "short_badge": short_badge,
        "category": str(payload.get("category") or "自定义工位模板").strip() or "自定义工位模板",
        "description": str(payload.get("description") or f"基于 {base_id} 的可复用工位模板").strip(),
        "base_template_id": base_id,
        "keywords": keywords,
        "default_profile": dict(payload.get("default_profile") or {}),
        "default_params": dict(payload.get("default_params") or {}),
        "default_hooks": dict(payload.get("default_hooks") or {}),
    }


def create_custom_template(payload: dict[str, Any]) -> dict[str, Any]:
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
    specs = _sync_custom_templates()
    remaining = [s for s in specs if str(s.get("id")) != template_id]
    if len(remaining) == len(specs):
        raise SpecError(f"未找到自定义模板 {template_id}", code="dangling_ref")
    _write_custom_specs(remaining)
    unregister_template(template_id)
    return {"deleted": template_id}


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
    active_nodes = [n for n in (st_doc.get("flow_nodes") or []) if isinstance(n, dict) and not n.get("detached")]
    if not active_nodes:
        raise SpecError(f"工站 {station_id} 当前未挂载标准流程节点，暂不可存为标准模板", code="invalid_request", station=station_id)

    tids = {str(n.get("template") or "") for n in active_nodes}
    if any(t in {"std.pick_pair", "std.place_pair", "std.pick_place_station"} for t in tids):
        base_id = "std.pick_place_station"
    elif "std.general_work_station" in tids:
        base_id = "std.general_work_station"
    else:
        base_id = "std.general_work_station"

    merged_profile: dict[str, Any] = {}
    merged_params: dict[str, Any] = {}
    merged_hooks: dict[str, Any] = {}
    for node in active_nodes:
        merged_profile.update(dict(node.get("profile") or {}))
        merged_params.update(dict(node.get("params") or {}))
        merged_hooks.update(dict(node.get("hooks") or {}))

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
    }
    return create_custom_template(create_payload)


def list_flow_templates(include_subflows: bool = False) -> list[dict[str, Any]]:
    _sync_custom_templates()
    return list_templates(include_subflows=include_subflows)


def match_flow_templates(name: str, prompt: str = "", include_subflows: bool = False) -> dict[str, Any]:
    _sync_custom_templates()
    matches = match_templates_by_name(name, prompt, include_subflows=include_subflows)
    top = matches[0] if matches else None
    return {
        "query": name,
        "matches": matches,
        "top_match": top,
    }


def _resolve_template(template_id: str | None, name: str = "", prompt: str = "") -> tuple[Any, dict[str, Any] | None]:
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
    mode = str(operation.get("mode") or "pair")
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
    mode = str(operation.get("mode") or "pair")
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
        kwargs["instance_count"] = int(operation.get("instance_count") or 1)
    if "wire_to_scheduler" in sig.parameters and operation.get("wire_to_scheduler") is not None:
        kwargs["wire_to_scheduler"] = bool(operation.get("wire_to_scheduler"))

    return tpl.instantiate(files, project_name, **kwargs)


def tune_flow_node(files: dict[str, str], operation: dict[str, Any]) -> dict[str, str]:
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


_DOCK_STATION_RE = re.compile(r"工具休息|休息工?位|刀库")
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
            tid = "std.pick_place_station"
            reason = f"识别到「{type_name}」存在工具取放交互，成套匹配标准取料 + 放料 00–70 双流程模板"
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

        tpl = get_template(tid)
        if tpl is None:
            continue
        profile = tpl.infer_profile(infer_src)
        if hand_is_robot and "controller" in profile:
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


def auto_apply_recommended_flow_templates(
    files: dict[str, str],
    project_name: str,
    prompt_text: str = "",
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Best-effort apply recommended Pick/Place flow templates onto synthesized blueprint files."""
    recommendations = recommend_flow_templates_for_workspace(files, prompt_text)
    if not recommendations:
        return files, []
    current = dict(files)
    applied: list[dict[str, Any]] = []
    for op in recommendations:
        try:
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
