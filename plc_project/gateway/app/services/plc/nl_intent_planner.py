"""Workspace-aware NL intent planner and LLM disambiguation flow."""
from __future__ import annotations

import json
import re
from typing import Any

from gateway.app.services.plc import patch_dsl
from gateway.app.services.plc.llm_explain import chat_completion_raw
from plc_engine.af.station.spec import SpecError, Workspace


def _nl():
    from gateway.app.services.plc import blueprint_nl as nl_mod

    return nl_mod


def _build_rich_workspace_summary(ws: Workspace, scope_info: dict[str, Any]) -> dict[str, Any]:
    """Build complete structured blueprint summary (roles, shared types, devices, steps, links, guards) for LLM understanding."""
    type_instances: dict[str, list[str]] = {}
    for sid, stype in ws.station_types.items():
        type_instances.setdefault(stype, []).append(sid)

    def _dump_item(val: Any) -> Any:
        if val is None:
            return None
        if hasattr(val, "model_dump"):
            return val.model_dump(exclude_none=True)
        return val

    stations_summary: list[dict[str, Any]] = []
    for sid, st in ws.stations.items():
        stype = ws.station_types.get(sid, "")
        stations_summary.append({
            "station": sid,
            "name": st.name,
            "number": st.number,
            "role": st.role,
            "location": getattr(st, "location", "") or ws.cell.stations.get(st.number, ""),
            "station_type": stype,
            "shared_instances": type_instances.get(stype, [sid]) if stype else [sid],
            "devices": {
                dname: {
                    "driver": dev.driver,
                    "label": dev.label,
                    "device_id": getattr(dev, "device_id", ""),
                    "location": getattr(dev, "location", ""),
                }
                for dname, dev in st.devices.items()
            },
            "ports": {pname: _dump_item(p) for pname, p in st.ports.items()},
            "guards": [_dump_item(g) for g in st.guards],
            "steps": [
                {
                    "step": s.step,
                    "name": s.name,
                    "do": [_dump_item(stmt) for stmt in s.do],
                    "wait": s.wait,
                    "stable_ms": s.stable_ms,
                    "timeout_ms": s.timeout_ms,
                    "then": [_dump_item(stmt) for stmt in s.then],
                    "next": s.next,
                    "when": [_dump_item(h) for h in s.when],
                    "on_timeout": _dump_item(s.on_timeout),
                }
                for s in st.steps
            ],
        })
    return {
        "scope": scope_info,
        "links": {lid: _dump_item(lk) for lid, lk in ws.cell.links.items()},
        "handshakes": {hid: _dump_item(hs) for hid, hs in ws.cell.handshakes.items()},
        "components": list(ws.cell.components.keys()),
        "problems": list(ws.cell.problems.keys()),
        "stations": stations_summary,
    }


def _llm_understand_intent(
    ws: Workspace,
    prompt: str,
    scope_info: dict[str, Any],
    *,
    history: list[dict[str, Any]] | None = None,
    pending_intent: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """LLM-first intent understanding producing IntentEnvelope JSON (strictly forbids SCL/XML code)."""
    status = _nl().llm_status()
    settings = _nl().llm_settings()
    if not status["configured"] or not settings:
        return None, status

    from gateway.app.services.plc import flow_template_service

    summary = _nl()._build_rich_workspace_summary(ws, scope_info)
    template_catalog = [
        {
            "id": t["id"],
            "short_badge": t["short_badge"],
            "name": t["name"],
            "description": t["description"],
            "capabilities": [
                {"key": c["key"], "label": c["label"], "default": c["default"], "options": c.get("options")}
                for c in t.get("capabilities") or []
            ],
            "params": [{"key": p["key"], "label": p["label"], "default": p["default"]} for p in t.get("params") or []],
        }
        for t in flow_template_service.list_flow_templates()
    ]
    system = (
        "你是 AF-PLC 蓝图工作台的修改意图理解守门员。你的职责是**充分理解用户自然语言修改意图后，再映射为结构化蓝图操作 JSON**。\n"
        "严格红线：\n"
        "1. 严禁输出任何 SCL、LAD、XML 代码或变量强制写命令。\n"
        "2. 若指令中有任何分句/需求你无法映射为确定操作，必须填入 `unmapped_clauses` 并追问，绝不允许静默忽略后半句！\n"
        "3. 若定位有歧义（如未说明工站/步骤且上下文不唯一）或缺少关键数值参数，填入 `ambiguities` / `missing_slots` / `questions`。\n"
        "4. **标准工位模板优先**：当用户描述纯工位取放/工具休息工位（不带外部运动控制，只输出 `Allow_Pick`/`Allow_Place` 与 `ErrorID`）时优先选用 `std.tool_rest_station`；描述机器人/机械手成套双侧取放联动时选用 `std.pick_place_station`；描述加工/检测/装配单站工艺时选用 `std.general_work_station`。并用 `instantiate_flow_node`（已有工位用 `mode='attach_existing'`）或 `tune_flow_node` 整体植入/微调，**不要**只建半边或从零手工拼接底层握手端口！仅当模板之外仍有额外特有工艺要求时再附带 `add_device`/`step` 或在 `unmapped_clauses` 中提示差额确认。\n"
        "5. 允许输出多个原子操作（放入 `operations` 列表，支持跨工站/多步骤复合修改）；单步改参数优先用 kind='step' 或 'edit_step'，加设备用 kind='add_device'。\n"
        "可用 operation 格式：\n"
        '- {"kind": "instantiate_flow_node", "template_id": "std.tool_rest_station", "mode": "station_only", "station": "ST01", "name": "工具休息工位", "profile": {"has_dock": true, "has_tool_id": true, "part_sensor": "single"}, "params": {}}\n'
        '- {"kind": "instantiate_flow_node", "template_id": "std.pick_place_station", "mode": "attach_existing", "station": "ST01", "hand_station": "ST03", "name": "工具休息工位", "profile": {"controller": "robot_job", "end_effector": "gripper", "has_fixture": true, "part_sensor": "single"}, "params": {}}\n'
        '- {"kind": "tune_flow_node", "station": "ST01", "node_id": "fn_place_T01", "profile": {...}, "params": {...}}\n'
        '- {"kind": "detach_flow_node", "station": "ST01", "node_id": "fn_place_T01"}\n'
        '- {"kind": "step", "station": "ST01", "step": 10, "changes": {"name": "...", "wait": "...", "stable_ms": 500, "timeout_ms": 3000, "next": 20}}\n'
        '- {"kind": "edit_step", "station": "ST01", "step": 10, "changes": {"do": [...], "then": [...], "when": [...], "on_timeout": {...}}, "guards": [...]}\n'
        '- {"kind": "insert_step", "station": "ST01", "after_step": 10, "new_step": {"step": 15, "name": "...", "wait": "...", "timeout_ms": 5000, "next": 20}}\n'
        '- {"kind": "delete_step", "station": "ST01", "step": 15}\n'
        '- {"kind": "link", "id": "Link_...", "source": "ST00.X", "target": "ST01.Y", "relation": "...", "role": "request|ack|interlock|data"}\n'
        '- {"kind": "unlink", "id": "Link_..."}\n'
        '- {"kind": "add_device", "station": "ST01", "prompt": "...", "driver": "...", "label": "...", "device_id": "...", "location": "..."}\n'
        '- {"kind": "update_device", "station": "ST01", "device": "Cyl", "device_id": "...", "location": "...", "label": "..."}\n'
        "仅输出合法 JSON 对象：\n"
        '{"understood_summary": "用简洁工程语言复述你理解的完整修改目标", "operations": [...], '
        '"ambiguities": [{"text": "...", "reason": "..."}], "missing_slots": ["..."], '
        '"unmapped_clauses": ["..."], "questions": ["需要向工程师确认的具体问题"], '
        '"candidates": [{"station": "ST01", "step": 10, "name": "...", "behavior_diff": "..."}]}'
    )
    user = json.dumps(
        {
            "prompt": prompt,
            "pending_intent": pending_intent or {},
            "recent_history": (history or [])[-6:],
            "flow_templates": template_catalog,
            "workspace": summary,
        },
        ensure_ascii=False,
    )
    last_err = "LLM 输出未通过结构校验"
    for _ in range(2):
        try:
            raw, _usage = (getattr(_nl(), "chat_completion_raw", None) or chat_completion_raw)(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                settings,
                timeout_s=25.0,
                max_tokens=1400,
                json_mode=True,
            )
            parsed = patch_dsl.validate_intent_envelope(raw)
            return parsed, status
        except Exception as exc:  # noqa: BLE001
            last_err = f"LLM 调用或解析异常：{str(exc)[:180]}"
            continue
    return None, {**status, "error": last_err}


def _explicitly_mentioned_stations(ws: Workspace | None, prompt: str) -> set[str]:
    text = (prompt or "").strip()
    if not text:
        return set()
    mentioned = {m.upper() for m in _nl()._STATION_ID_RE.findall(text)}
    if ws is not None:
        for sid, st in ws.stations.items():
            st_name = (st.name or "").strip()
            if len(st_name) >= 2 and st_name in text:
                mentioned.add(sid)
    return mentioned


def _extract_add_device_fields(prompt: str) -> dict[str, str]:
    """Extract clean driver, label, and explicit device_id from an add-device NL prompt."""
    from gateway.app.services.plc.synthesizer_catalog import _DEVICE_PATTERNS

    text = (prompt or "").strip()
    if not text:
        return {}
    out: dict[str, str] = {}
    ignore_tokens = {"MS", "S", "IO", "DB", "AF", "PLC", "KUKA", "ABB", "FANUC", "PID", "CNC"}
    ascii_cands = re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,31}", text)
    for tok in ascii_cands:
        up = tok.upper()
        if re.fullmatch(r"ST\d{1,4}", up) or up in ignore_tokens:
            continue
        out["device_id"] = tok
        break

    lower = text.lower()
    matched_kw = ""
    for rule in _DEVICE_PATTERNS:
        for kw in rule["keywords"]:
            if (kw.isascii() and kw in lower) or (not kw.isascii() and kw in text):
                out["driver"] = rule["driver"]
                matched_kw = kw
                break
        if matched_kw:
            break
    if matched_kw:
        out["label"] = matched_kw
    return out


def _validate_and_classify_operations(
    ws: Workspace,
    raw_ops: Any,
    *,
    scope_info: dict[str, Any] | None = None,
    prompt: str = "",
) -> tuple[list[dict[str, Any]], list[str], str, list[str], list[str], list[dict[str, Any]]]:
    """Deterministically validate LLM-proposed operations and classify risk impact."""
    if not isinstance(raw_ops, list):
        return [], ["LLM 未给出结构化操作列表"], "low", [], [], []

    scoped_sid = (scope_info or {}).get("station")
    mentioned_sids = _explicitly_mentioned_stations(ws, prompt)

    type_instances: dict[str, list[str]] = {}
    for sid, stype in ws.station_types.items():
        type_instances.setdefault(stype, []).append(sid)

    allowed_kinds = {
        "step", "edit_step", "insert_step", "delete_step",
        "link", "unlink", "add_device", "update_device",
        "instantiate_flow_node", "tune_flow_node", "detach_flow_node",
    }
    validated: list[dict[str, Any]] = []
    gaps: list[str] = []
    candidates: list[dict[str, Any]] = []
    impact_reasons: list[str] = []
    affected_stations: set[str] = set()
    high_impact = False

    for idx, item in enumerate(raw_ops):
        if not isinstance(item, dict):
            gaps.append(f"第 {idx + 1} 项操作格式无效")
            continue
        kind = str(item.get("kind") or "")
        if kind not in allowed_kinds:
            gaps.append(f"不支持的操作类型 {kind!r}")
            continue

        if kind in {"step", "edit_step", "insert_step", "delete_step", "add_device", "update_device"}:
            sid = str(item.get("station") or "").strip()
            if sid not in ws.stations:
                gaps.append(f"目标工站 {sid or '(未指定)'} 不存在，请从现有工站中选择")
                for real_sid, st in ws.stations.items():
                    candidates.append({"station": real_sid, "step": 0, "name": st.name, "behavior_diff": f"{real_sid} · {st.name}"})
                continue
            if scoped_sid and sid != scoped_sid and sid not in mentioned_sids:
                gaps.append(f"当前对话限定在工站 {scoped_sid}，但操作指向 {sid}；如需跨站修改请在指令中明确提及 {sid}")
                continue
            st = ws.stations[sid]
            stype = ws.station_types.get(sid, "")
            siblings = type_instances.get(stype, [sid]) if stype else [sid]
            affected_stations.update(siblings)
            if len(siblings) > 1:
                high_impact = True
                reason = f"修改共享工位类型 {stype}，将同步影响 {len(siblings)} 个实例（{', '.join(siblings)}）"
                if reason not in impact_reasons:
                    impact_reasons.append(reason)
            if st.role == "process":
                high_impact = True
                reason = f"修改逻辑调度节点 {sid}（{st.name}）的流程协同逻辑"
                if reason not in impact_reasons:
                    impact_reasons.append(reason)

            step_nos = {s.step for s in st.steps}
            if kind in {"step", "edit_step", "delete_step"}:
                step_no = item.get("step")
                if step_no is None or int(step_no) not in step_nos:
                    gaps.append(f"{sid} 中不存在步骤 {step_no!r}，请明确具体步号")
                    for s in st.steps[:6]:
                        candidates.append({"station": sid, "step": s.step, "name": s.name, "behavior_diff": f"{sid} · 步 {s.step} · {s.name}"})
                    continue
            if kind == "delete_step":
                high_impact = True
                impact_reasons.append(f"删除 {sid} 的步骤 {item.get('step')}")
            if kind == "edit_step":
                changes = item.get("changes") or {}
                if "guards" in item or (isinstance(changes, dict) and (set(changes) & {"on_timeout", "when"})):
                    high_impact = True
                    impact_reasons.append(f"修改 {sid} 步骤 {item.get('step')} 的守卫/超时报警或跳转条件")
            if kind == "add_device" and st.role == "process":
                driver = str(item.get("driver") or "").strip()
                if driver and driver not in {"robot_job", "monitor"}:
                    gaps.append(f"调度节点 {sid} 禁止挂载底层物理设备（{driver}），请选择物理工位")
                    for real_sid, real_st in ws.stations.items():
                        if real_st.role != "process":
                            candidates.append({"station": real_sid, "step": 0, "name": real_st.name, "behavior_diff": f"物理工位 {real_sid} · {real_st.name}"})
                    continue
            if kind == "update_device":
                dev_name = str(item.get("device") or "").strip()
                if dev_name not in st.devices:
                    gaps.append(f"工站 {sid} 中不存在设备 {dev_name!r}")
                    continue
        elif kind == "unlink":
            lid = str(item.get("id") or "")
            if lid not in ws.cell.links:
                gaps.append(f"站间连线 {lid!r} 不存在")
                continue
            high_impact = True
            impact_reasons.append(f"断开站间协作连线 {lid}")
        elif kind == "link":
            src_raw = str(item.get("source") or "").strip()
            tgt_raw = str(item.get("target") or "").strip()
            src_sid, src_sep, src_port = src_raw.partition(".")
            tgt_sid, tgt_sep, tgt_port = tgt_raw.partition(".")
            if not src_sep or src_sid not in ws.stations or src_port not in ws.stations[src_sid].ports:
                gaps.append(f"连线起点 {src_raw or '(未指定)'} 不存在，请指定有效的工站输出端口")
                continue
            if not tgt_sep or tgt_sid not in ws.stations or tgt_port not in ws.stations[tgt_sid].ports:
                gaps.append(f"连线终点 {tgt_raw or '(未指定)'} 不存在，请指定有效的工站输入端口")
                continue
            if ws.stations[src_sid].ports[src_port].direction != "out":
                gaps.append(f"连线起点 {src_raw} 必须是 out 方向端口")
                continue
            if ws.stations[tgt_sid].ports[tgt_port].direction != "in":
                gaps.append(f"连线终点 {tgt_raw} 必须是 in 方向端口")
                continue
            high_impact = True
            impact_reasons.append(f"新增站间连线 {src_raw} → {tgt_raw}")
            affected_stations.add(src_sid)
            affected_stations.add(tgt_sid)
        elif kind in {"tune_flow_node", "detach_flow_node"}:
            sid = str(item.get("station") or "").strip()
            if sid not in ws.stations:
                gaps.append(f"目标工站 {sid or '(未指定)'} 不存在，请从现有工站中选择")
                for real_sid, st in ws.stations.items():
                    if st.role != "process":
                        candidates.append({"station": real_sid, "step": 0, "name": st.name, "behavior_diff": f"{real_sid} · {st.name}"})
                continue
            if scoped_sid and sid != scoped_sid and sid not in mentioned_sids:
                gaps.append(f"当前对话限定在工站 {scoped_sid}，但操作指向 {sid}；如需跨站修改请在指令中明确提及 {sid}")
                continue
            st = ws.stations[sid]
            if not getattr(st, "flow_nodes", ()):
                gaps.append(f"{sid} 未挂载标准流程节点")
                continue
            stype = ws.station_types.get(sid, "")
            affected_stations.update(type_instances.get(stype, [sid]) if stype else [sid])
            high_impact = True
            if kind == "detach_flow_node":
                impact_reasons.append(f"拆解 {sid} 的标准流程节点模板为普通步骤")
            else:
                impact_reasons.append(f"微调 {sid} 标准流程节点参数与硬件能力开关")
        elif kind == "instantiate_flow_node":
            mode = str(item.get("mode") or "pair")
            if mode == "attach_existing":
                sid = str(item.get("station") or "").strip()
                if sid not in ws.stations:
                    gaps.append(f"植入目标工位 {sid or '(未指定)'} 不存在，请先明确要挂载到哪台物理工位")
                    for real_sid, real_st in ws.stations.items():
                        if real_st.role != "process":
                            candidates.append({"station": real_sid, "step": 0, "name": real_st.name, "behavior_diff": f"挂载到已有工位 {real_sid} · {real_st.name}"})
                    continue
                if scoped_sid and sid != scoped_sid and sid not in mentioned_sids:
                    gaps.append(f"当前对话限定在工站 {scoped_sid}，但操作指向 {sid}；如需跨站修改请在指令中明确提及 {sid}")
                    continue
                st = ws.stations[sid]
                if st.role == "process":
                    gaps.append(f"调度节点 {sid} 不支持挂载物理取放模板，请选择物理工位")
                    continue
                stype = ws.station_types.get(sid, "")
                siblings = type_instances.get(stype, [sid]) if stype else [sid]
                affected_stations.update(siblings)
                hand_sid = str(item.get("hand_station") or "").strip()
                if hand_sid and hand_sid != "none":
                    if hand_sid not in ws.stations:
                        gaps.append(f"配对执行器工位 {hand_sid} 不存在")
                        continue
                    affected_stations.add(hand_sid)
            high_impact = True
            impact_reasons.append(f"从标准流程节点库植入流程「{item.get('name') or item.get('template_id') or '标准流程'}」")

        validated.append(item)

    if len(validated) > 1 or len(affected_stations) > 1:
        high_impact = True
        if not any("复合" in r for r in impact_reasons):
            impact_reasons.append(f"涉及 {len(validated)} 项关联操作 / {len(affected_stations) or 1} 个工站")

    dedup_reasons = list(dict.fromkeys(impact_reasons))
    return validated, gaps, ("high" if high_impact else "low"), dedup_reasons, sorted(affected_stations), candidates


def _llm_fallback(
    ws: Workspace | None,
    prompt: str,
    scope_info: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    status = _nl().llm_status()
    if not status["configured"]:
        return None, status
    settings = _nl().llm_settings()
    if not settings:
        return None, status

    summary: dict[str, Any] = {"scope": scope_info, "stations": []}
    if ws is not None:
        summary["links"] = {lid: lk.model_dump() for lid, lk in ws.cell.links.items()}
        summary["stations"] = [
            {
                "station": sid,
                "name": st.name,
                "ports": {pname: p.model_dump() for pname, p in st.ports.items()},
                "steps": [{"step": s.step, "name": s.name, "wait": s.wait, "stable_ms": s.stable_ms, "next": s.next} for s in st.steps],
            }
            for sid, st in ws.stations.items()
        ]
    system = (
        "你是 AF-PLC 蓝图工作台的意图解析器。将用户自然语言转换为一个合法的 JSON 操作对象。"
        "仅输出 JSON，字段只能是 kind 与对应参数："
        'kind="step" (station, step, changes), kind="insert_step" (station, after_step, new_step), '
        'kind="delete_step" (station, step), kind="link" (id, source, target, relation, role), '
        '或 kind="clarify" (message, candidates)。'
    )
    user = json.dumps({"prompt": prompt, "workspace": summary}, ensure_ascii=False)
    for _ in range(2):
        try:
            raw, _usage = (getattr(_nl(), "chat_completion_raw", None) or chat_completion_raw)(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                settings,
                timeout_s=20.0,
                max_tokens=600,
                json_mode=True,
            )
            validated = patch_dsl.validate_patch_operation(raw)
            return validated, status
        except Exception:  # noqa: BLE001,S112
            continue
    return None, {**status, "error": "LLM 输出未通过结构校验，已安全回退"}


def _resolve_single_nl(
    ws: Workspace | None,
    files: dict[str, str],
    project_name: str,
    operation: dict[str, Any],
    scope_info: dict[str, Any],
    registry_text: str,
) -> dict[str, Any]:
    kind = operation.get("kind", "step")
    prompt = str(operation.get("prompt") or "").strip()

    if not files:
        if kind in {"nl", "step"} and prompt:
            from gateway.app.services.plc import flow_template_service

            if any(k in prompt for k in ("流程节点", "工位节点", "标准工位", "标准取料", "标准放料", "标准取放", "通用作业", "取料位", "放料位", "取放位", "取料站", "放料站", "取料流程", "放料流程")):
                matches = flow_template_service.match_flow_templates(prompt).get("matches") or []
                if matches:
                    top = matches[0]
                    return {
                        "status": "resolved",
                        "operation": {
                            "kind": "instantiate_flow_node",
                            "template_id": top["template_id"],
                            "name": prompt,
                            "prompt": prompt,
                            "mode": "pair",
                            "profile": top.get("inferred_profile") or {},
                        },
                        "llm_status": _nl().llm_status(),
                    }
        if kind in {"create_stations", "nl", "step"}:
            return {
                "status": "resolved",
                "operation": {
                    "kind": "create_stations",
                    "prompt": prompt,
                    **{k: v for k, v in operation.items() if k not in {"kind", "prompt"}},
                },
                "llm_status": _nl().llm_status(),
            }
        raise SpecError("项目尚无可执行工站规格")

    if ws is None:
        raise SpecError("项目尚无可执行工站规格")

    # Flow-node fast-paths: create / tune / detach standard pick-place templates
    if kind in {"nl", "step"} and prompt:

        station_m = _nl()._STATION_ID_RE.search(prompt)
        req_sid = operation.get("station") or (station_m.group(1).upper() if station_m else None) or scope_info.get("station")

        if any(k in prompt for k in ("拆解", "脱离模板")) and ("模板" in prompt or "流程" in prompt) and req_sid and req_sid in ws.stations:
            st_obj = ws.stations[req_sid]
            active_nodes = [fn for fn in getattr(st_obj, "flow_nodes", ()) if not fn.detached]
            if active_nodes:
                return {
                    "status": "resolved",
                    "operation": {
                        "kind": "detach_flow_node",
                        "station": req_sid,
                        "node_id": active_nodes[0].id,
                        "prompt": prompt,
                    },
                    "llm_status": _nl().llm_status(),
                }

        if any(k in prompt for k in ("新建", "创建", "添加", "增加", "植入", "挂载", "套用")) and any(
            k in prompt for k in ("流程节点", "工位节点", "标准工位", "通用作业", "标准取料", "标准放料", "标准取放", "取放模板", "取料流程", "放料流程", "取料位", "放料位", "取放位", "取料站", "放料站", "工具休息", "休息工位", "休息位", "取工具", "放回工具")
        ):
            from gateway.app.services.plc import flow_template_service

            matches = flow_template_service.match_flow_templates(prompt).get("matches") or []
            if matches:
                top = matches[0]
                if req_sid and req_sid in ws.stations and ws.stations[req_sid].role != "process":
                    from gateway.app.services.plc import flow_template_service

                    hand_sid, hand_is_robot = flow_template_service.find_default_hand_station(ws)
                    inferred = dict(top.get("inferred_profile") or {})
                    if hand_is_robot:
                        inferred["controller"] = "robot_job"
                    return {
                        "status": "resolved",
                        "operation": {
                            "kind": "instantiate_flow_node",
                            "template_id": top["template_id"],
                            "name": ws.stations[req_sid].name or prompt,
                            "prompt": prompt,
                            "mode": "attach_existing",
                            "station": req_sid,
                            **({"hand_station": hand_sid} if hand_sid else {}),
                            "profile": inferred,
                        },
                        "llm_status": _nl().llm_status(),
                    }
                hand_candidates = [
                    sid
                    for sid, st in ws.stations.items()
                    if any(fn.role == "hand" for fn in getattr(st, "flow_nodes", ()))
                ]
                return {
                    "status": "resolved",
                    "operation": {
                        "kind": "instantiate_flow_node",
                        "template_id": top["template_id"],
                        "name": prompt,
                        "prompt": prompt,
                        "mode": "attach_hand" if hand_candidates else "pair",
                        **({"hand_station": hand_candidates[0]} if hand_candidates else {}),
                        "profile": top.get("inferred_profile") or {},
                    },
                    "llm_status": _nl().llm_status(),
                }

        if req_sid and req_sid in ws.stations and any(k in prompt for k in ("稳定延时", "吹气延时", "重试", "抓取超时", "放料超时", "应答超时", "撤出超时")):
            st_obj = ws.stations[req_sid]
            active_nodes = [fn for fn in getattr(st_obj, "flow_nodes", ()) if not fn.detached]
            if active_nodes:
                params_patch: dict[str, Any] = {}
                dur_ms = _nl()._parse_duration_ms(prompt)
                if dur_ms is not None:
                    if "稳定" in prompt:
                        params_patch["stable_ms"] = dur_ms
                    elif "吹气" in prompt or "破真空" in prompt:
                        params_patch["blow_ms"] = dur_ms
                    elif "应答" in prompt:
                        params_patch["t_ack_ms"] = dur_ms
                    elif "撤出" in prompt:
                        params_patch["t_clear_ms"] = dur_ms
                    elif "脱出" in prompt or "离位" in prompt:
                        params_patch["t_exit_ms"] = dur_ms
                    elif "请求" in prompt or "接近" in prompt:
                        params_patch["t_req_ms"] = dur_ms
                    else:
                        params_patch["t_act_ms"] = dur_ms
                retry_m = re.search(r"重试\s*(\d+)\s*次?", prompt)
                if retry_m:
                    params_patch["retry_limit"] = int(retry_m.group(1))
                if params_patch:
                    return {
                        "status": "resolved",
                        "operation": {
                            "kind": "tune_flow_node",
                            "station": req_sid,
                            "node_id": active_nodes[0].id,
                            "params": params_patch,
                            "prompt": prompt,
                        },
                        "llm_status": _nl().llm_status(),
                    }

    if kind == "update_device":
        station_id = operation.get("station") or scope_info.get("station")
        device_name = str(operation.get("device") or "").strip()
        if not station_id or not device_name:
            raise SpecError("update_device 需要指定工站与设备名称")
        return {
            "status": "resolved",
            "operation": {
                "kind": "update_device",
                "station": station_id,
                "device": device_name,
                **({"device_id": operation["device_id"]} if "device_id" in operation else {}),
                **({"location": operation["location"]} if "location" in operation else {}),
                **({"label": operation["label"]} if "label" in operation else {}),
            },
            "llm_status": _nl().llm_status(),
        }

    # 0) Add CM device to existing station
    if kind in {"nl", "add_device"} and any(k in prompt for k in ("增加", "添加", "新增")) and _nl()._SYNTH_DEVICE_HINT_RE.search(prompt) and "步骤" not in prompt and "端口" not in prompt:
        station_m = _nl()._STATION_ID_RE.search(prompt)
        mentioned_sids = _explicitly_mentioned_stations(ws, prompt)
        scoped_sid = scope_info.get("station")
        explicit_sid = station_m.group(1).upper() if station_m else None
        if scoped_sid and not (mentioned_sids - {scoped_sid}):
            station_id = scoped_sid
        else:
            station_id = operation.get("station") or explicit_sid or scoped_sid
        if not station_id:
            non_process = [(sid, st) for sid, st in ws.stations.items() if st.role != "process"]
            if len(non_process) == 1:
                station_id = non_process[0][0]
            elif len(ws.stations) == 1:
                station_id = next(iter(ws.stations))
            else:
                return {
                    "status": "clarify",
                    "message": "请选择要添加执行元件的目标物理工位：",
                    "candidates": [{"station": sid, "label": st.name} for sid, st in (non_process or list(ws.stations.items()))],
                    "llm_status": _nl().llm_status(),
                }
        extracted = _extract_add_device_fields(prompt)
        eff_driver = operation.get("driver") or extracted.get("driver")
        eff_label = operation.get("label") or extracted.get("label")
        eff_device_id = operation.get("device_id") or extracted.get("device_id")
        return {
            "status": "resolved",
            "operation": {
                "kind": "add_device",
                "station": station_id,
                "prompt": prompt,
                **({"driver": eff_driver} if eff_driver else {}),
                **({"label": eff_label} if eff_label else {}),
                **({"device_id": eff_device_id} if eff_device_id else {}),
                **({"location": operation["location"]} if operation.get("location") else {}),
            },
            "llm_status": _nl().llm_status(),
        }

    # 1) Insert wait step along a relation or after a step
    if kind in {"step", "nl"} and "插入" in prompt and "等待" in prompt:
        station_m = _nl()._STATION_ID_RE.search(prompt)
        step_m = _nl()._STEP_NUM_RE.search(prompt)
        station_id = operation.get("station") or (station_m.group(1).upper() if station_m else None) or scope_info["station"]
        after_step = operation.get("step") if operation.get("step") is not None else (
            int(step_m.group(1)) if step_m else scope_info["step"]
        )
        if not station_id or after_step is None:
            return {
                "status": "clarify",
                "message": "请先进入目标工站并选中要在其后插入等待的步骤",
                "candidates": [],
                "llm_status": _nl().llm_status(),
            }
        station_spec = ws.stations.get(station_id)
        if station_spec is None:
            raise SpecError(f"工站 {station_id} 不存在")
        input_ports = [name for name, port in station_spec.ports.items() if port.direction == "in"]
        mentioned = [name for name in input_ports if name in prompt]
        if not mentioned and scope_info.get("link_id") and scope_info["link_id"] in ws.cell.links:
            lk = ws.cell.links[scope_info["link_id"]]
            tgt_sid, _, tgt_port = lk.target.partition(".")
            if tgt_sid == station_id and tgt_port in input_ports:
                mentioned = [tgt_port]
        if len(mentioned) != 1 and len(input_ports) != 1:
            return {
                "status": "clarify",
                "message": "请在请求中写明要等待的输入端口",
                "candidates": [
                    {
                        "station": station_id,
                        "port": pname,
                        "location": {"station": station_id, "port": pname, "step": int(after_step)},
                    }
                    for pname in input_ports
                ],
                "llm_status": _nl().llm_status(),
            }
        port_name = mentioned[0] if len(mentioned) == 1 else input_ports[0]
        next_number = max(step.step for step in station_spec.steps) + 10
        new_step: dict[str, Any] = {"step": next_number, "name": f"等待 {port_name}", "wait": f"Port.{port_name}"}
        if "超时" in prompt:
            ms = _nl()._parse_duration_ms(prompt)
            if ms:
                new_step["timeout_ms"] = ms
                if ws.cell.components and ws.cell.problems:
                    comp = next(iter(ws.cell.components))
                    prob = next(iter(ws.cell.problems))
                    new_step["on_timeout"] = {"alarm": {"component": comp, "problem": prob}}
        return {
            "status": "resolved",
            "operation": {
                "kind": "insert_step",
                "station": station_id,
                "after_step": int(after_step),
                "new_step": new_step,
                "prompt": prompt,
            },
            "llm_status": _nl().llm_status(),
        }

    # 2) Delete step NL
    if kind in {"step", "nl"} and ("删除" in prompt and "步骤" in prompt):
        station_m = _nl()._STATION_ID_RE.search(prompt)
        step_m = _nl()._STEP_NUM_RE.search(prompt)
        station_id = operation.get("station") or (station_m.group(1).upper() if station_m else None) or scope_info["station"]
        step_no = operation.get("step") if operation.get("step") is not None else (
            int(step_m.group(1)) if step_m else scope_info["step"]
        )
        if station_id and step_no is not None:
            return {
                "status": "resolved",
                "operation": {
                    "kind": "delete_step",
                    "station": station_id,
                    "step": int(step_no),
                    "prompt": prompt,
                },
                "llm_status": _nl().llm_status(),
            }

    # 3) Link ports NL
    if kind in {"nl", "step"}:
        link_m = _nl()._LINK_PORTS_RE.search(prompt)
        if link_m and any(k in prompt for k in ("连接", "连线", "绑定端口", "联锁")):
            src, tgt = link_m.group(1), link_m.group(2)
            link_id = re.sub(r"[^A-Za-z0-9_]", "_", f"Link_{src}_{tgt}")
            return {
                "status": "resolved",
                "operation": {
                    "kind": "link",
                    "id": link_id,
                    "source": src,
                    "target": tgt,
                    "relation": "互锁" if "联锁" in prompt else "工件交接",
                    "role": "interlock" if "联锁" in prompt else "data",
                    "prompt": prompt,
                },
                "llm_status": _nl().llm_status(),
            }

    # 4) Step edits & KUKA disambiguation
    mentioned_sids = _explicitly_mentioned_stations(ws, prompt)
    scoped_sid = scope_info.get("station")
    station_m = _nl()._STATION_ID_RE.search(prompt)
    explicit_sid = station_m.group(1).upper() if station_m else None
    if scoped_sid and not (mentioned_sids - {scoped_sid}):
        station_id = scoped_sid
    else:
        station_id = operation.get("station") or explicit_sid or scoped_sid
    step_no = operation.get("step") if operation.get("step") is not None else scope_info["step"]
    if step_no is None:
        step_m = _nl()._STEP_NUM_RE.search(prompt)
        if step_m:
            step_no = int(step_m.group(1))

    changes = operation.get("changes") or _nl().parse_step_nl(prompt)

    if station_id and step_no is not None and changes:
        return {
            "status": "resolved",
            "operation": {
                "kind": "step",
                "station": station_id,
                "step": int(step_no),
                "prompt": prompt,
                "changes": changes,
            },
            "llm_status": _nl().llm_status(),
        }

    # Search candidate steps when step_no is omitted (or only station/project scope given)
    if kind in {"step", "nl"} and step_no is None:
        swap_confirmation = "换电" in prompt and any(word in prompt for word in ("确认", "完成", "回执"))
        target_stations = [station_id] if (station_id and station_id in ws.stations) else list(ws.stations.keys())
        candidates: list[dict[str, Any]] = []
        gaps: list[str] = []
        for sid in target_stations:
            if scoped_sid and sid != scoped_sid and sid not in mentioned_sids:
                gaps.append(f"当前对话限定在工站 {scoped_sid}，但操作指向 {sid}；如需跨站修改请在指令中明确提及 {sid}")
                continue
            st = ws.stations[sid]
            call_paths = _nl().compute_step_call_paths(ws, sid)
            for stp in st.steps:
                matched = False
                if swap_confirmation and stp.wait and ("换电完成" in stp.name or "SwapDone" in stp.wait) or not swap_confirmation and stp.name and stp.name in prompt:
                    matched = True
                if matched:
                    candidates.append(_nl()._enrich_candidate(ws, sid, stp, call_paths[stp.step], changes))

        # Disambiguate when caller explicitly names "断点续作" or "子流程"/"SWAP_NOW"
        if len(candidates) > 1 and "断点续作" in prompt:
            narrowed = [c for c in candidates if "断点续作" in c["call_path"] or "断点续作" in c["next_name"]]
            if len(narrowed) == 1:
                candidates = narrowed
        elif len(candidates) > 1 and ("子流程" in prompt or "SWAP_NOW" in prompt):
            narrowed = [c for c in candidates if "子流程" in c["call_path"]]
            if len(narrowed) == 1:
                candidates = narrowed

        if len(candidates) == 1 and changes:
            picked = candidates[0]
            return {
                "status": "resolved",
                "operation": {
                    "kind": "step",
                    "station": picked["station"],
                    "step": picked["step"],
                    "prompt": prompt,
                    "changes": changes,
                },
                "llm_status": _nl().llm_status(),
            }
        if len(candidates) > 1 or (candidates and not changes):
            return {
                "status": "clarify",
                "message": "请选择要修改的步骤（以下路径存在差异）：" if len(candidates) > 1 else "请明确要修改的参数值：",
                "candidates": candidates,
                "llm_status": _nl().llm_status(),
            }
        if gaps and not candidates:
            return {
                "status": "clarify",
                "message": gaps[0],
                "candidates": [],
                "llm_status": _nl().llm_status(),
            }

    # 5) Try LLM fallback for arbitrary free-form requests
    llm_op, status = _nl()._llm_fallback(ws, prompt, scope_info)
    if llm_op:
        if llm_op.get("kind") == "clarify":
            return {
                "status": "clarify",
                "message": str(llm_op.get("message") or "请进一步明确修改意图"),
                "candidates": _nl()._normalize_candidates(ws, llm_op.get("candidates")),
                "llm_status": status,
            }
        op_sid = llm_op.get("station")
        if scoped_sid and op_sid and op_sid != scoped_sid and op_sid not in mentioned_sids:
            return {
                "status": "clarify",
                "message": f"当前对话限定在工站 {scoped_sid}，不能跨站修改 {op_sid}",
                "candidates": [],
                "llm_status": status,
            }
        return {"status": "resolved", "operation": llm_op, "llm_status": status}

    if changes and station_id and step_no is not None:
        return {
            "status": "resolved",
            "operation": {
                "kind": "step",
                "station": station_id,
                "step": int(step_no),
                "prompt": prompt,
                "changes": changes,
            },
            "llm_status": status,
        }

    return {
        "status": "clarify",
        "message": (
            "无法确定唯一的修改目标，请补充工站/步骤或明确修改字段（例如“换电完成连续保持 500 毫秒”）。"
        ),
        "candidates": [],
        "llm_status": status,
    }


def resolve_nl_intent(
    ws: Workspace | None,
    files: dict[str, str],
    project_name: str,
    operation: dict[str, Any],
    scope: str | dict[str, Any] | None = "project",
    registry_text: str = "",
    *,
    history: list[dict[str, Any]] | None = None,
    pending_intent: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve explicit or natural-language operations into deterministic blueprint edits, confirm_plan, or clarify."""
    kind = operation.get("kind", "step")
    explicit_kinds = {
        "import_files", "restore", "edit_step", "insert_step", "delete_step",
        "reorder_steps", "set_step_exits", "link", "unlink", "update_link", "upsert_port",
        "delete_port", "upsert_handshake", "delete_handshake", "bind_io",
        "add_device", "update_device", "delete_device", "reserve_position",
        "activate_position", "delete_position", "upsert_guard", "delete_guard",
        "upsert_var", "delete_var", "set_station_meta", "monitor_endpoint", "pin_methods",
        "simple_transfer", "capture_quality", "coordinate", "batch",
        "instantiate_flow_node", "tune_flow_node", "detach_flow_node",
    }
    if kind in explicit_kinds:
        return {"status": "resolved", "operation": operation, "llm_status": _nl().llm_status()}

    scope_info = _nl()._scope_defaults(scope)
    prompt = str(operation.get("prompt") or "").strip()
    if kind == "step" and not prompt and not operation.get("changes") and isinstance(pending_intent, dict):
        carried = str(pending_intent.get("original_prompt") or "").strip()
        if carried:
            prompt = f"针对 {operation.get('station', '')} 步 {operation.get('step', '')} 继续处理：{carried}".strip()
            operation = {**operation, "kind": "nl", "prompt": prompt, "use_llm": True}
            kind = "nl"
    require_llm = bool(operation.get("require_llm"))
    use_llm_gate = require_llm or bool(operation.get("use_llm"))

    if require_llm and _nl().llm_settings() is None:
        return {
            "status": "llm_required",
            "message": "当前未配置 LLM，无法理解自由自然语言修改指令。请先配置 DEEPSEEK_API_KEY 或 PLC_LLM_*，或使用右侧步骤表单 / 快捷添加元件。",
            "llm_status": _nl().llm_status(),
        }

    # LLM-first understanding gate when explicitly requested (e.g. from Blueprint UI composer)
    if ws is not None and files and use_llm_gate and _nl().llm_settings() is not None:
        envelope, u_status = _nl()._llm_understand_intent(
            ws,
            prompt,
            scope_info,
            history=history,
            pending_intent=pending_intent,
        )
        if envelope is None:
            if require_llm:
                return {
                    "status": "llm_required",
                    "message": str(u_status.get("error") or "LLM 语义解析失败，请重试或使用步骤表单精确修改。"),
                    "llm_status": u_status,
                }
        else:
            understood = str(envelope.get("understood_summary") or prompt).strip()
            ambiguities = [a for a in (envelope.get("ambiguities") or []) if a]
            missing_slots = [str(x) for x in (envelope.get("missing_slots") or []) if str(x).strip()]
            unmapped = [str(x) for x in (envelope.get("unmapped_clauses") or []) if str(x).strip()]
            questions = [str(q) for q in (envelope.get("questions") or []) if str(q).strip()]
            raw_candidates = _nl()._normalize_candidates(ws, envelope.get("candidates") or [])

            validated_ops, val_gaps, impact_level, impact_reasons, affected_stations, val_candidates = (
                _nl()._validate_and_classify_operations(
                    ws,
                    envelope.get("operations") or [],
                    scope_info=scope_info,
                    prompt=prompt,
                )
            )
            all_unmapped = list(dict.fromkeys(unmapped + val_gaps))
            all_candidates = raw_candidates or _nl()._normalize_candidates(ws, val_candidates)

            if ambiguities or missing_slots or all_unmapped or not validated_ops:
                clarify_parts = []
                if questions:
                    clarify_parts.append("；".join(questions))
                if all_unmapped:
                    clarify_parts.append(f"以下意图尚未能确定映射：{'；'.join(all_unmapped)}")
                if missing_slots:
                    clarify_parts.append(f"缺少参数：{', '.join(missing_slots)}")
                message = "。".join(clarify_parts) or "尚未完全理解您的修改意图，请进一步说明或选择目标步骤。"
                return {
                    "status": "clarify",
                    "understood_summary": understood,
                    "message": message,
                    "questions": questions,
                    "ambiguities": ambiguities,
                    "missing_slots": missing_slots,
                    "unmapped_clauses": all_unmapped,
                    "candidates": all_candidates,
                    "pending_intent": {
                        "original_prompt": prompt,
                        "understood_summary": understood,
                        "partial_operations": validated_ops,
                        "questions": questions,
                        "missing_slots": missing_slots,
                        "unmapped_clauses": all_unmapped,
                    },
                    "llm_status": u_status,
                }

            for op in validated_ops:
                op.setdefault("prompt", prompt)

            if impact_level == "high" and not operation.get("confirmed_plan"):
                return {
                    "status": "confirm_plan",
                    "understood_summary": understood,
                    "operations": validated_ops,
                    "impact_level": impact_level,
                    "impact_reasons": impact_reasons,
                    "affected_stations": affected_stations,
                    "message": f"该修改影响范围较大（{'；'.join(impact_reasons)}），请先确认执行计划后再生成变更提案。",
                    "llm_status": u_status,
                }

            effective_op = (
                validated_ops[0]
                if len(validated_ops) == 1
                else {"kind": "batch", "operations": validated_ops, "prompt": prompt}
            )
            return {
                "status": "resolved",
                "operation": effective_op,
                "understood_summary": understood,
                "llm_status": u_status,
            }

    # Multi-clause partial-proposal support for compound NL requests (`;` / `；`) when offline/rule mode
    if kind == "nl" and files and any(sep in prompt for sep in ("；", ";")):
        clauses = [c.strip() for c in re.split(r"[；;]+", prompt) if c.strip()]
        if len(clauses) > 1:
            resolved_ops: list[dict[str, Any]] = []
            unresolved: list[dict[str, Any]] = []
            for clause in clauses:
                sub = _nl()._resolve_single_nl(
                    ws, files, project_name, {"kind": "nl", "prompt": clause}, scope_info, registry_text
                )
                if sub["status"] == "resolved":
                    resolved_ops.append(sub["operation"])
                else:
                    unresolved.append({
                        "prompt": clause,
                        "message": sub.get("message", ""),
                        "candidates": sub.get("candidates", []),
                    })
            if resolved_ops and unresolved:
                return {
                    "status": "partial",
                    "operation": {"kind": "batch", "operations": resolved_ops, "prompt": prompt},
                    "unresolved": unresolved,
                    "llm_status": _nl().llm_status(),
                }
            if resolved_ops and not unresolved:
                return {
                    "status": "resolved",
                    "operation": {"kind": "batch", "operations": resolved_ops, "prompt": prompt},
                    "llm_status": _nl().llm_status(),
                }
            return {
                "status": "clarify",
                "message": "多条请求均存在歧义，请逐条确认：",
                "candidates": unresolved[0].get("candidates", []) if unresolved else [],
                "unresolved": unresolved,
                "llm_status": _nl().llm_status(),
            }

    return _nl()._resolve_single_nl(ws, files, project_name, operation, scope_info, registry_text)
