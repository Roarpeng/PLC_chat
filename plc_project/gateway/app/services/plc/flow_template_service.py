"""Gateway service for Standard Flow-Node Templates: match, preview, instantiate, tune, guard, detach."""
from __future__ import annotations

from typing import Any

import yaml

from plc_engine.af.flow_templates import get_template, list_templates, match_templates_by_name
from plc_engine.af.station.spec import SpecError, Workspace

_SAFE_TUNABLE_STEP_FIELDS = {"name", "requirement", "timeout_ms", "stable_ms"}
_SKELETON_PROTECTED_FIELDS = {"do", "then", "wait", "after", "next", "when", "call", "return", "on_timeout"}


def list_flow_templates() -> list[dict[str, Any]]:
    return list_templates()


def match_flow_templates(name: str, prompt: str = "") -> dict[str, Any]:
    matches = match_templates_by_name(name, prompt)
    top = matches[0] if matches else None
    return {
        "query": name,
        "matches": matches,
        "top_match": top,
    }


def _resolve_template(template_id: str | None, name: str = "", prompt: str = "") -> tuple[Any, dict[str, Any] | None]:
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
    matches = match_templates_by_name(name, prompt) if (name or prompt) else []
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

    return tpl.instantiate(
        files,
        project_name,
        name=name,
        mode=mode,
        station_id=station_id,
        hand_station=hand_station,
        profile=profile,
        params=params,
        hooks=hooks,
    )


def tune_flow_node(files: dict[str, str], operation: dict[str, Any]) -> dict[str, str]:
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
