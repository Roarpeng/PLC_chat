"""Slot-driven multi-turn LLM intake interview for clarifying new PLC blueprint logic.

AI 在此仅作为工艺逻辑访谈与结构化澄清助手，严禁输出 SCL/LAD/XML 代码；
最终蓝图与 PLC 程序完全由后端确定性合成与编译器生成。
"""
from __future__ import annotations

import copy
import json
import time
import uuid
from pathlib import Path
from typing import Any

from gateway.app.services.plc import blueprint_nl, blueprint_synthesizer, coordination, craft_draft, patch_dsl, workflow
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from plc_engine.af.station.spec import SpecError

DOMAINS: tuple[str, ...] = ("architecture", "stations", "devices", "safety", "interfaces")
MAX_GUIDED_TURNS = 5


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _default_spec() -> dict[str, Any]:
    return {
        "project_summary": "",
        "structure": None,
        "process": None,
        "stations": [],
        "calls": [],
        "safety": {
            "inputs": {},
            "outputs": {},
            "fault_reaction": None,
            "homing": "",
        },
        "host": {"notes": ""},
    }


def _empty_session(project_id: str) -> dict[str, Any]:
    return {
        "session_id": uuid.uuid4().hex[:12],
        "project_id": project_id,
        "turn_count": 0,
        "messages": [],
        "spec": _default_spec(),
        "domain_status": {d: "incomplete" for d in DOMAINS},
        "blocking_gaps": [],
        "assumptions": [],
        "ready_to_generate": False,
        "completeness_pct": 0,
        "interview_mode": "guided",
        "turn_budget": MAX_GUIDED_TURNS,
        "remaining_turns": MAX_GUIDED_TURNS,
        "warnings": [],
        "craft_draft": craft_draft.build_craft_draft(_default_spec(), "", [], []),
        "preview_analysis": None,
        "updated_at": _now_iso(),
    }


def _session_path(project_root: Path) -> Path:
    return project_root / "intake_session.json"


def _read_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return copy.deepcopy(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return copy.deepcopy(default)


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def get_intake_session(project_id: str, project_root: Path) -> dict[str, Any]:
    session = _read_json(_session_path(project_root), None)
    if not isinstance(session, dict):
        session = _empty_session(project_id)
    session.setdefault("warnings", [])
    session["craft_draft"] = craft_draft.build_craft_draft(
        session.get("spec") or _default_spec(),
        str(session.get("combined_prompt") or ""),
        session.get("assumptions") or [],
        session.get("warnings") or [],
    )
    return session


def update_craft_draft(project_id: str, project_root: Path, patch: dict[str, Any]) -> dict[str, Any]:
    """Apply direct zero-LLM user edits to the CraftSpec whiteboard (<10ms)."""
    try:
        patch_dsl.assert_no_plc_code(patch, field_path="craft_draft_patch")
    except ValueError as exc:
        raise SpecError(str(exc), code="codegen_guard_rejected") from exc

    session = get_intake_session(project_id, project_root)
    updated_spec = craft_draft.apply_craft_draft_patch(session.get("spec") or _default_spec(), patch)
    if "flows" in patch or "parse_flow_text" in patch:
        updated_spec.pop("workflow", None)
    session["spec"] = updated_spec
    session["preview_analysis"] = None

    gaps = [
        g for g in (session.get("blocking_gaps") or [])
        if isinstance(g, dict) and g.get("id") != "workflow"
    ]
    safety = updated_spec.get("safety") or {}
    domain_status = dict(session.get("domain_status") or {d: "incomplete" for d in DOMAINS})
    if safety.get("fault_reaction") in {"stop", "hold", "abort"}:
        gaps = [g for g in gaps if g.get("domain") != "safety"]
        domain_status["safety"] = "complete"
    override = updated_spec.get("craft_draft_override") or {}
    if isinstance(override.get("stations"), list) and override["stations"]:
        gaps = [g for g in gaps if g.get("domain") != "stations"]
        domain_status["stations"] = "complete"
    session["blocking_gaps"] = gaps
    session["domain_status"] = domain_status
    score_map = {"complete": 1.0, "assumed": 0.75, "incomplete": 0.0}
    session["completeness_pct"] = round(
        sum(score_map.get(domain_status.get(d, "incomplete"), 0.0) for d in DOMAINS) / len(DOMAINS) * 100
    )
    session["ready_to_generate"] = bool(
        not gaps
        and (updated_spec.get("stations") or override.get("stations"))
        and safety.get("fault_reaction") in {"stop", "hold", "abort"}
    )

    session["craft_draft"] = craft_draft.build_craft_draft(
        updated_spec,
        str(session.get("combined_prompt") or ""),
        session.get("assumptions") or [],
        session.get("warnings") or [],
    )
    session["updated_at"] = _now_iso()
    _write_json(_session_path(project_root), session)
    return session


def reset_intake_session(project_id: str, project_root: Path) -> dict[str, Any]:
    session = _empty_session(project_id)
    _write_json(_session_path(project_root), session)
    return session


def _merge_spec(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(current)
    if not isinstance(patch, dict):
        return merged
    if isinstance(patch.get("project_summary"), str) and patch["project_summary"].strip():
        merged["project_summary"] = patch["project_summary"].strip()
    structure = patch.get("structure")
    if isinstance(structure, str) and structure.strip().lower() in {"process", "line"}:
        merged["structure"] = structure.strip().lower()
    if isinstance(patch.get("process"), dict) and patch["process"]:
        merged["process"] = copy.deepcopy(patch["process"])
    if isinstance(patch.get("stations"), list) and patch["stations"]:
        merged["stations"] = copy.deepcopy(patch["stations"])
    if isinstance(patch.get("calls"), list) and patch["calls"]:
        merged["calls"] = copy.deepcopy(patch["calls"])
    if "coordination" in patch:
        merged["coordination"]=copy.deepcopy(patch.get("coordination"))
    if isinstance(patch.get("workflow"), dict) and patch["workflow"]:
        merged["workflow"] = copy.deepcopy(patch["workflow"])
        merged["structure"] = "process"
        merged["stations"] = merged["workflow"].get("groups") or []
    if isinstance(patch.get("safety"), dict):
        safety = merged.setdefault("safety", {})
        p_safety = patch["safety"]
        if isinstance(p_safety.get("inputs"), dict):
            safety.setdefault("inputs", {}).update(p_safety["inputs"])
        if isinstance(p_safety.get("outputs"), dict):
            safety.setdefault("outputs", {}).update(p_safety["outputs"])
        reaction = p_safety.get("fault_reaction")
        if isinstance(reaction, str) and reaction.strip().lower() in {"abort", "stop", "hold"}:
            safety["fault_reaction"] = reaction.strip().lower()
        if isinstance(p_safety.get("homing"), str) and p_safety["homing"].strip():
            safety["homing"] = p_safety["homing"].strip()
    if isinstance(patch.get("host"), dict):
        merged.setdefault("host", {}).update(patch["host"])
    return merged


def _merge_assumptions(
    existing: list[dict[str, Any]],
    incoming: list[Any],
) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for item in existing:
        if isinstance(item, dict) and item.get("id"):
            by_id[str(item["id"])] = dict(item)
    for idx, raw in enumerate(incoming):
        if not isinstance(raw, dict):
            continue
        aid = str(raw.get("id") or f"assumption_{len(by_id) + idx + 1}")
        prev = by_id.get(aid, {})
        by_id[aid] = {
            "id": aid,
            "domain": str(raw.get("domain") or prev.get("domain") or "devices"),
            "field": str(raw.get("field") or prev.get("field") or aid),
            "label": str(raw.get("label") or prev.get("label") or aid),
            "value": raw.get("value", prev.get("value", "")),
            "confirmed": bool(raw.get("confirmed", prev.get("confirmed", False))),
        }
    return list(by_id.values())


def _normalize_gap(raw: Any, idx: int) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    question = str(raw.get("question") or "").strip()
    if not question:
        return None
    domain = str(raw.get("domain") or "stations").strip().lower()
    if domain not in DOMAINS:
        domain = "stations"
    options_out: list[dict[str, str]] = []
    for o_idx, opt in enumerate(raw.get("options") or []):
        if isinstance(opt, dict) and str(opt.get("label") or "").strip():
            oid = str(opt.get("id") or f"opt_{o_idx + 1}")
            options_out.append({
                "id": oid,
                "label": str(opt["label"]).strip(),
                "value": str(opt.get("value") or opt["label"]).strip(),
            })
    return {
        "id": str(raw.get("id") or f"gap_{domain}_{idx + 1}"),
        "domain": domain,
        "question": question,
        "reason": str(raw.get("reason") or "").strip(),
        "options": options_out[:4],
    }


def _validate_intake_state(
    spec: dict[str, Any],
    llm_gaps: list[Any],
    assumptions: list[dict[str, Any]],
    catalog_drivers: set[str],
) -> tuple[list[dict[str, Any]], dict[str, str], int, bool]:
    """Deterministically enforce L1 blocking gaps and compute 5-domain completeness."""
    gaps: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, raw in enumerate(llm_gaps):
        item = _normalize_gap(raw, idx)
        if item and item["id"] not in seen_ids:
            seen_ids.add(item["id"])
            gaps.append(item)

    stations = [s for s in (spec.get("stations") or []) if isinstance(s, dict)]
    structure = spec.get("structure")
    has_multi_instance = any(len(s.get("instances") or []) > 1 for s in stations)
    if not stations and not any(g["domain"] == "stations" for g in gaps):
        gaps.append({
            "id": "gap_stations_list",
            "domain": "stations",
            "question": "请描述单元内有哪些物理工位及各自承担的工艺动作？",
            "reason": "必须至少确定 1 个物理工位及其动作逻辑后，才能生成 AF V3.0 蓝图。",
            "options": [
                {"id": "single_loading", "label": "单工位上下料/装配", "value": "包含 1 个物理工位 ST01 负责上料、定位夹紧与检测"},
                {"id": "process_multi", "label": "调度节点 + 同型多工位", "value": "ST00 调度节点协调 2 个同型物理工位 ST01/ST02"},
            ],
        })

    if (len(stations) >= 2 or has_multi_instance) and structure not in {"process", "line"}:
        if not any(g["domain"] == "architecture" for g in gaps):
            gaps.append({
                "id": "gap_architecture_structure",
                "domain": "architecture",
                "question": "多个物理工位之间应如何组织协作？",
                "reason": "调度节点只负责串联/调度，不直接操作底层；流水线则由相邻工位直接握手。",
                "options": [
                    {"id": "process", "label": "调度节点 + 物理工位", "value": "采用 ST00 逻辑调度节点统一串联协调各物理工位"},
                    {"id": "line", "label": "相邻工位直接握手", "value": "按工艺顺序由上一工位完成信号触发下一工位"},
                ],
            })

    all_devices = [d for s in stations for d in (s.get("devices") or []) if isinstance(d, dict)]
    unknown_drivers = [
        str(d.get("driver") or "")
        for d in all_devices
        if str(d.get("driver") or "") not in catalog_drivers
    ]
    if stations and (not all_devices or unknown_drivers):
        if not any(g["domain"] == "devices" for g in gaps):
            gaps.append({
                "id": "gap_devices_cm",
                "domain": "devices",
                "question": (
                    f"存在未匹配标准驱动的设备（{', '.join(unknown_drivers)}），请确认具体执行元件类型。"
                    if unknown_drivers
                    else "请为每个物理工位补充主要执行元件（如气缸、伺服轴、光电传感器、视觉等）。"
                ),
                "reason": "相同元器件将共用只读标准驱动 FB 并分配全局唯一设备编号（device_id）。",
                "options": [
                    {"id": "cyl_sensor", "label": "气缸 + 到位传感器", "value": "每个物理工位配置双控气缸(actuator_2pos)与光电到位传感器(digital_sensor)"},
                    {"id": "servo_cyl", "label": "伺服轴 + 夹紧气缸", "value": "配置单轴运动(servo_axis)与夹紧气缸(actuator_2pos)"},
                ],
            })

    safety = spec.get("safety") or {}
    if not safety.get("fault_reaction") and not any(g["domain"] == "safety" for g in gaps):
        gaps.append({
            "id": "gap_safety_reaction",
            "domain": "safety",
            "question": "发生急停、安全门触发或步序超时时，工位应采取哪种安全停机策略？",
            "reason": "决定每个工位是否生成受控停机路径（stop_step）与安全接口（EStopOk/SafetyDoorClosed）。",
            "options": [
                {"id": "stop", "label": "受控停机 (stop_step)", "value": "安全触发时安全完成当前关键动作后停在安全停机步（推荐）"},
                {"id": "abort", "label": "立即中止 (abort)", "value": "安全或报警触发后立即切换至 Aborting/Aborted 并复位输出"},
            ],
        })

    gaps = gaps[:3]
    domain_status: dict[str, str] = {}
    gap_domains = {g["domain"] for g in gaps}
    assumption_domains = {a.get("domain") for a in assumptions if not a.get("confirmed")}

    for dom in DOMAINS:
        if dom in gap_domains:
            domain_status[dom] = "incomplete"
        elif dom in assumption_domains:
            domain_status[dom] = "assumed"
        elif dom == "architecture":
            domain_status[dom] = "complete" if (structure in {"process", "line"} or len(stations) == 1) else "incomplete"
        elif dom == "stations":
            domain_status[dom] = "complete" if stations else "incomplete"
        elif dom == "devices":
            domain_status[dom] = "complete" if (all_devices and not unknown_drivers) else "incomplete"
        elif dom == "safety":
            domain_status[dom] = "complete" if safety.get("fault_reaction") else "incomplete"
        else:
            domain_status[dom] = "assumed" if (spec.get("host") or {}).get("notes") == "" else "complete"

    score_map = {"complete": 1.0, "assumed": 0.75, "incomplete": 0.0}
    pct = round(sum(score_map[v] for v in domain_status.values()) / len(DOMAINS) * 100)
    ready = len(gaps) == 0 and bool(stations) and bool(all_devices) and not unknown_drivers
    return gaps, domain_status, pct, ready


def _validate_and_preview_workflow(
    spec: dict[str, Any],
    spec_patch: dict[str, Any],
    turn_count: int,
    combined_prompt: str,
    clean_msg: str,
    facts: dict[str, Any] | None,
    project_name: str,
    reg_text: str,
) -> dict[str, Any]:
    patch_nonempty = {k for k, v in (spec_patch or {}).items() if v not in (None, {}, [], "")}
    only_non_workflow = patch_nonempty <= {
        "safety",
        "host",
        "architecture",
        "structure",
        "process",
        "project_summary",
    }
    if turn_count > 1 and spec.get("workflow") and not (spec_patch or {}).get("workflow") and not only_non_workflow:
        raise SpecError("补充条件尚未合入现有工序，请重新核对完整流程。")
    if coordination.requested(combined_prompt) and not spec.get("coordination"):
        raise SpecError("共享资源或恢复约束尚未落实，请明确区域、参与方、申请与占用步骤、释放反馈、优先级、时限和复位策略。")
    workflow.check_coverage(spec, combined_prompt)
    return _build_preview_analysis(
        spec, combined_prompt or clean_msg, facts, project_name, reg_text,
    )


def _deterministic_repair_workflow(spec: dict[str, Any], error_text: str) -> dict[str, Any] | None:
    """Apply safe, zero-cost structural fixes to spec.workflow when the fix is unambiguous."""
    wf = spec.get("workflow")
    if not isinstance(wf, dict):
        return None
    raw_groups = wf.get("groups")
    raw_ops = wf.get("operations")
    if not isinstance(raw_groups, list) or not isinstance(raw_ops, list):
        return None
    if "缺少对应的交接请求" not in (error_text or ""):
        return None

    wf_copy = copy.deepcopy(wf)
    ops = wf_copy.get("operations") or []
    drivers: dict[tuple[str, str], str] = {}
    for group in wf_copy.get("groups") or []:
        if not isinstance(group, dict):
            continue
        gid = str(group.get("id") or "")
        for dev in group.get("devices") or []:
            if isinstance(dev, dict):
                drivers[(gid, str(dev.get("id") or ""))] = str(dev.get("driver") or "")

    pending: dict[tuple[str, str], str] = {}
    changed = False
    i = 0
    while i < len(ops):
        op = ops[i]
        if not isinstance(op, dict):
            i += 1
            continue
        devs = op.get("devices")
        if not isinstance(devs, list) or not devs:
            i += 1
            continue
        actor = (str(op.get("group") or ""), str(devs[0]))
        if drivers.get(actor) != "robot_job":
            i += 1
            continue
        action = op.get("action")
        if action in ("lock_ack", "release_ack"):
            if pending.get(actor) == action:
                pending.pop(actor, None)
                i += 1
                continue
            expected_prev = "pick" if action == "lock_ack" else "place"
            if actor not in pending and i + 1 < len(ops) and isinstance(ops[i + 1], dict):
                nxt = ops[i + 1]
                nxt_devs = nxt.get("devices")
                nxt_actor = (
                    str(nxt.get("group") or ""),
                    str(nxt_devs[0]) if isinstance(nxt_devs, list) and nxt_devs else "",
                )
                if nxt.get("action") == expected_prev and nxt_actor == actor:
                    ops[i], ops[i + 1] = ops[i + 1], ops[i]
                    changed = True
                    i += 2
                    continue
        elif action in ("pick", "place"):
            pending[actor] = "lock_ack" if action == "pick" else "release_ack"
        i += 1

    return {"workflow": wf_copy} if changed else None


def _try_repair_intake_workflow(
    merged_spec: dict[str, Any],
    error_text: str,
    combined_prompt: str,
    settings: dict[str, Any],
    available_drivers: list[str],
    catalog: dict[str, Any],
) -> dict[str, Any] | None:
    """Attempt one silent LLM structural repair on spec.workflow before surfacing a gap to user."""
    repair_sys = (
        "你是 AF V3.0 工站工序 JSON 结构修复助手。当前 workflow 未通过后台预检。\n"
        "严禁输出任何 SCL/LAD/XML 代码，仅输出严格 JSON 对象："
        '{"spec_patch": {"workflow": {...}}} 或完整的 {"spec_patch": {...}}。\n'
        "常见修复原则：\n"
        "1. groups 中的每台设备必须在 operations 中至少使用一次；未被任何动作或条件用到的设备请补充对应操作（如 process_device 用 invoke），或从 groups 移除冗余占位；\n"
        "2. invoke.arguments 允许填写具名数字/布尔常量或主机任务变量（Host.JobNo / Host.ToolNo / Host.TaskNo）；\n"
        "3. 未提供点表时可省略 io 或留空 {}；robot_job 不写离散 io；\n"
        "4. lock_ack/release_ack 仅允许 [robot_job, actuator_2pos 或 valve_1sol, 可选 digital_sensor]，且配对顺序必须为 pick 必须在 lock_ack 之前、place 必须在 release_ack 之前；\n"
        "5. 不要丢失用户已确认的工艺逻辑、选位方式和故障策略。"
    )
    repair_sys += workflow.INSTRUCTIONS
    repair_payload = json.dumps(
        {
            "validation_error": error_text,
            "current_spec": merged_spec,
            "combined_prompt": combined_prompt,
            "driver_capabilities": {k: catalog["drivers"][k]["capabilities"] for k in available_drivers},
        },
        ensure_ascii=False,
    )
    try:
        raw, _usage = chat_completion_raw(
            [{"role": "system", "content": repair_sys}, {"role": "user", "content": repair_payload}],
            settings,
            timeout_s=60.0,
            max_tokens=8000,
            json_mode=True,
        )
    except Exception:  # noqa: BLE001
        return None
    if not raw:
        return None
    try:
        patch_dsl.assert_clean_intake_text(raw)
    except ValueError:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        return None
    patch = parsed.get("spec_patch")
    if isinstance(patch, dict):
        return patch
    if isinstance(parsed.get("workflow"), dict):
        return {"workflow": parsed["workflow"]}
    return None


def _build_preview_analysis(
    spec: dict[str, Any],
    prompt_text: str,
    facts: dict[str, Any] | None,
    project_name: str,
    registry_text: str,
) -> dict[str, Any] | None:
    if not (spec.get("stations") or []):
        return None
    structure = spec.get("structure") or "line"
    safety = spec.get("safety") or {}
    answers = {
        "structure_mode": structure,
        "safety_reaction": safety.get("fault_reaction") or "abort",
    }
    raw_plan = {
        "workflow": spec.get("workflow"),
        "coordination":spec.get("coordination"),
        "project_summary": spec.get("project_summary") or prompt_text,
        "structure": structure,
        "process": spec.get("process") or {"name": "单元调度"},
        "stations": spec.get("stations") or [],
        "calls": spec.get("calls") or [],
        "safety": {
            "inputs": safety.get("inputs") or {},
            "outputs": safety.get("outputs") or {},
        },
    }
    normalized = blueprint_synthesizer._normalize_llm_plan(
        raw_plan,
        prompt_text,
        facts,
        answers,
        project_name or "AF_Cell",
        registry_text,
    )
    if normalized.get("routes") or normalized.get("coordination"):
        files = blueprint_synthesizer._compile_plan_to_files(normalized, registry_text, project_name)
        ws, _ = blueprint_synthesizer._verify_blueprint_files(files)
        normalized["matched_io_preview"] = [
            {"signal": name, "dir": sig.dir, "tag_name": sig.tag_name, "label": sig.label,
             "address": item["logical_address"], "source_file": item["source_file"], "score": 1}
            for name, sig in ws.cell.signals.items() if sig.tag_name
            for item in (facts or {}).get("io_entries", []) if item["name"] == sig.tag_name
        ]
    return {
        "status": "analyzed",
        "routes": normalized.get("routes", []),
        **({"coordination":coordination.describe(ws)} if normalized.get("coordination") else {}),
        "selector": normalized.get("selector"),
        "source": "llm",
        "project_summary": normalized["project_summary"],
        "af_version": "3.0",
        "structure": normalized.get("structure", structure),
        "process": normalized.get("process"),
        "calls": normalized.get("calls") or [],
        "stations": [
            {
                "id": st["id"],
                "number": st["number"],
                "name": st["name"],
                "unit": st["unit"],
                "em_index": st.get("em_index"),
                "shared": st.get("shared", False),
                "stop_step": st.get("stop_step"),
                "fault_step": st.get("fault_step", 999),
                "instances": st.get("instances") or [],
                "services": [
                    {
                        "key": svc["key"],
                        "device": svc["device"],
                        "name": svc["name"],
                        "title": svc["title"],
                        "phase": svc["phase"],
                    }
                    for svc in st.get("services") or []
                ],
                "devices": [
                    {
                        "id": d["id"],
                        "driver": d["driver"],
                        "label": d["label"],
                        "io_pins": d["io_pins"],
                    }
                    for d in st["devices"]
                ],
            }
            for st in normalized["stations"]
        ],
        "handshakes": normalized["handshakes"],
        "safety": normalized["safety"],
        "allocations": normalized.get("allocations") or {},
        "host_params": normalized["host_params"],
        "host_status": normalized["host_status"],
        "matched_io_preview": normalized["matched_io_preview"],
        "device_preview": normalized.get("device_preview") or [],
        "clarifications": normalized.get("clarifications") or [],
        "plan": normalized,
    }


def _run_deterministic_intake_turn(
    project_root: Path,
    session: dict[str, Any],
    clean_msg: str,
    opts: dict[str, str],
    *,
    facts: dict[str, Any] | None,
    project_name: str,
    reg_text: str,
    catalog: dict[str, Any],
    status: dict[str, Any],
) -> dict[str, Any]:
    """Execute a zero-LLM deterministic intake turn using _deterministic_craft_plan + craft/parser."""
    opt_desc = "; ".join(
        f"{k}={v}" for k, v in opts.items() if not (k == "workflow" and v in {"accept_latest", "redescribe"})
    )
    user_display = (
        clean_msg
        if not opt_desc
        else (f"{clean_msg}\n[已选澄清项] {opt_desc}" if clean_msg else f"[已选澄清项] {opt_desc}")
    )
    is_rewrite = clean_msg.startswith("[工位运行逻辑完整重写") or opts.get("workflow") in {"accept_latest", "redescribe"}

    messages = list(session.get("messages") or [])
    sources = list(session.get("source_turns") or [m for m in messages if m.get("role") == "user"])
    questions = {
        str(gap.get("id")): str(gap.get("question") or "")
        for gap in session.get("blocking_gaps") or []
        if isinstance(gap, dict) and gap.get("question")
    }
    turn_rec = {"role": "user", "content": user_display, "at": _now_iso(), "selected_options": opts}
    if user_display:
        messages.append(turn_rec)
        sources.append({**turn_rec, "questions": questions})
    session["source_turns"] = sources

    if is_rewrite and clean_msg:
        combined_prompt = clean_msg
        session["source_turns"] = [{**turn_rec, "questions": {}}]
    else:
        combined_prompt = "\n".join(
            str(m.get("content") or "") for m in sources if str(m.get("content") or "").strip()
        )
    session["combined_prompt"] = combined_prompt

    base_spec = copy.deepcopy(session.get("spec") or _default_spec())
    if is_rewrite:
        for stale_key in ("workflow", "stations", "calls", "process", "coordination", "craft_draft_override"):
            base_spec.pop(stale_key, None)

    answers: dict[str, Any] = {}
    if opts.get("gap_safety_reaction") in {"stop", "hold", "abort"}:
        answers["safety_reaction"] = opts["gap_safety_reaction"]
    elif (base_spec.get("safety") or {}).get("fault_reaction") in {"stop", "hold", "abort"}:
        answers["safety_reaction"] = base_spec["safety"]["fault_reaction"]
    elif any(tok in combined_prompt.lower() for tok in ("受控停止", "受控停机", "stop_step")):
        answers["safety_reaction"] = "stop"
    elif any(tok in combined_prompt.lower() for tok in ("立即中止", "abort")):
        answers["safety_reaction"] = "abort"

    if opts.get("gap_architecture_structure") in {"process", "line"}:
        answers["structure_mode"] = opts["gap_architecture_structure"]
    elif base_spec.get("structure") in {"process", "line"}:
        answers["structure_mode"] = base_spec["structure"]

    spec_patch: dict[str, Any] = {}
    warnings: list[str] = []
    if combined_prompt.strip():
        try:
            det_plan = blueprint_synthesizer._deterministic_craft_plan(
                combined_prompt,
                facts=facts,
                answers=answers,
                project_name=project_name or "AF_Cell",
                registry_text=reg_text,
            )
            spec_patch = {
                "project_summary": det_plan.get("project_summary") or combined_prompt[:80],
                "structure": det_plan.get("structure") or "line",
                "process": det_plan.get("process"),
                "stations": det_plan.get("stations") or [],
                "calls": det_plan.get("calls") or [],
                "safety": {
                    "inputs": (det_plan.get("safety") or {}).get("inputs") or {},
                    "outputs": (det_plan.get("safety") or {}).get("outputs") or {},
                    **({"fault_reaction": answers["safety_reaction"]} if answers.get("safety_reaction") else {}),
                },
            }
        except SpecError as exc:
            warnings.append(str(exc))
    elif answers.get("safety_reaction") or answers.get("structure_mode"):
        spec_patch = {
            **({"structure": answers["structure_mode"]} if answers.get("structure_mode") else {}),
            **({"safety": {"fault_reaction": answers["safety_reaction"]}} if answers.get("safety_reaction") else {}),
        }

    merged_spec = _merge_spec(base_spec, spec_patch)
    parsed_flows = craft_draft.parse_arrow_flows(combined_prompt)
    if parsed_flows:
        override = dict(merged_spec.get("craft_draft_override") or {})
        if not override.get("flows"):
            override["flows"] = parsed_flows
        merged_spec["craft_draft_override"] = override

    merged_assumptions = list(session.get("assumptions") or [])
    gaps, domain_status, pct, ready = _validate_intake_state(
        merged_spec, [], merged_assumptions, set(catalog["drivers"])
    )
    preview_analysis: dict[str, Any] | None = None
    if merged_spec.get("stations"):
        try:
            preview_analysis = _build_preview_analysis(
                merged_spec, combined_prompt or clean_msg, facts, project_name, reg_text,
            )
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"确定性预览提示：{exc}")

    session["turn_count"] = int(session.get("turn_count") or 0) + 1
    session["remaining_turns"] = max(0, MAX_GUIDED_TURNS - int(session["turn_count"]))
    session["turn_budget"] = MAX_GUIDED_TURNS
    session["interview_mode"] = "guided"
    session["spec"] = merged_spec
    session["assumptions"] = merged_assumptions
    session["blocking_gaps"] = gaps[:1] if not ready else []
    session["domain_status"] = domain_status
    session["completeness_pct"] = pct
    session["ready_to_generate"] = ready
    session["warnings"] = warnings
    draft_state = craft_draft.build_craft_draft(
        merged_spec, combined_prompt, merged_assumptions, warnings
    )
    session["craft_draft"] = draft_state
    session["preview_analysis"] = preview_analysis

    reply = (
        f"已按确定性规则解析 {len(merged_spec.get('stations') or [])} 个工位并更新工艺草稿。"
        if ready
        else f"已按确定性规则提取工艺草稿，仍待确认：{gaps[0]['question']}" if gaps
        else "已按确定性规则更新工艺草稿。"
    )
    messages.append({"role": "assistant", "content": reply, "at": _now_iso()})
    session["messages"] = messages[-30:]
    session["updated_at"] = _now_iso()
    _write_json(_session_path(project_root), session)

    return {
        "status": "ok",
        "engine": "deterministic",
        "assistant_reply": reply,
        "session": session,
        "preview_analysis": preview_analysis,
        "craft_draft": draft_state,
        "llm_status": status,
    }


def run_intake_turn(
    project_id: str,
    project_root: Path,
    message: str,
    *,
    selected_options: dict[str, str] | None = None,
    facts: dict[str, Any] | None = None,
    project_name: str = "",
    registry_text: str = "",
    use_llm: bool = True,
    require_llm: bool = True,
) -> dict[str, Any]:
    """Run one turn of slot-driven LLM or deterministic craft interview without generating PLC code."""
    reg_text = registry_text.strip() or blueprint_synthesizer.default_registry_text()
    catalog = blueprint_synthesizer.load_driver_catalog(reg_text)
    available_drivers = sorted(k for k in catalog["drivers"] if k not in {"req_id", "alarm_manager"})
    session = get_intake_session(project_id, project_root)
    status = blueprint_nl.llm_status()
    settings = llm_settings()
    clean_msg = (message or "").strip()
    opts = dict(selected_options or {})

    if not use_llm or (settings is None and not require_llm):
        if not clean_msg and not opts:
            raise SpecError("请输入工艺描述或选择至少一项澄清选项")
        return _run_deterministic_intake_turn(
            project_root,
            session,
            clean_msg,
            opts,
            facts=facts,
            project_name=project_name,
            reg_text=reg_text,
            catalog=catalog,
            status=status,
        )

    if settings is None:
        return {
            "status": "llm_required",
            "message": "新建任务的工艺引导与细化需要接入 LLM，请先配置 DEEPSEEK_API_KEY 或 PLC_LLM_* 环境变量。",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }

    if not clean_msg and not opts:
        raise SpecError("请输入工艺描述或选择至少一项澄清选项")

    is_accept_latest = opts.get("workflow") == "accept_latest"
    is_redescribe_opt = opts.get("workflow") == "redescribe"
    if is_redescribe_opt and not clean_msg:
        session["interview_mode"] = "redescribe"
        session["ready_to_generate"] = False
        session["preview_analysis"] = None
        session["warnings"] = []
        session["blocking_gaps"] = [
            {
                "id": "gap_redescribe_logic",
                "domain": "stations",
                "question": "请一次性描述各工位的完整运行逻辑（将覆盖此前冲突描述）。",
                "reason": "可直接按「工位清单与归属 → 正常动作顺序 → 互锁/双反馈防呆 → 故障/急停/断点恢复」一段写清，提交后直接生成蓝图。",
                "options": [],
            }
        ]
        reply = "已切换为完整重写模式，请在下方直接描述各工位的完整运行逻辑。"
        messages = list(session.get("messages") or [])
        messages.append({"role": "assistant", "content": reply, "at": _now_iso()})
        session["messages"] = messages[-30:]
        session["updated_at"] = _now_iso()
        _write_json(_session_path(project_root), session)
        return {
            "status": "refining",
            "assistant_reply": reply,
            "session": session,
            "preview_analysis": None,
            "llm_status": status,
        }

    is_rewrite = clean_msg.startswith("[工位运行逻辑完整重写") or bool(is_redescribe_opt and clean_msg) or bool(is_accept_latest and clean_msg)
    opt_desc = "; ".join(
        f"{k}={v}" for k, v in opts.items() if not (k == "workflow" and v in {"accept_latest", "redescribe"})
    )
    user_display = clean_msg if not opt_desc else (f"{clean_msg}\n[已选澄清项] {opt_desc}" if clean_msg else f"[已选澄清项] {opt_desc}")

    io_summary = [
        {
            "address": e.get("logical_address"),
            "dir": e.get("dir"),
            "type": e.get("data_type"),
            "name": e.get("name"),
            "comment": e.get("comment"),
        }
        for e in ((facts or {}).get("io_entries") or [])
    ]
    system_prompt = (
        "你是西门子 TIA Portal V19 / CODESYS V3.5 AF 架构的资深工控需求访谈工程师。"
        "职责：用极少但极其精准的追问（整场最多 5 轮），把工站结构、互锁防呆、IO 控制归属与异常恢复彻底问透。\n"
        "严格红线：严禁输出任何 SCL、ST、LAD、OB XML 或代码片段！仅输出严格 JSON 对象。\n"
        f"可用标准 CM 驱动仅限: {available_drivers}。\n"
        f"当前轮次预算：本轮是第 {int(session.get('turn_count') or 0) + 1}/{MAX_GUIDED_TURNS} 轮。"
        "严禁重复追问 `already_asked_questions` 中已问过的主题！若用户最新回答与早期回答冲突，严格以最新回答为准并覆盖旧假设，绝不拿旧矛盾反复卡住流程。\n"
        "架构与角色规范：\n"
        "1. 两层节点与职责边界：协调多个工位的主控设为 structure='process'（ST00 调度节点只发端口请求与收完成回执，绝不直接挂物理传感器或执行元件）。\n"
        "   - 若存在「工具休息工位 / 刀库 / 工具取放工位」与「KUKA/机械臂」协同：休息工位仅负责本工位状态、传感、ToolID、可选锁紧/保护盖及取放互斥准入（对应内置 `std.tool_rest_station` 标准工位模板，不含任何运动控制）；机器人（robot_job）专职移动与搬运。\n"
        "   - 精确尊重用户要求的工位数量（如用户说 2 个休息位就建 2 个，严禁套样例变成 3 个或擅自塞入未提及的换电位）。\n"
        "2. 相同元器件共用只读标准驱动 FB，每个设备实例可带 device_id 与 location。\n"
        "3. **必须深入采访 IO 控制细节（高价值、深细节追问优先级，每次只挑 1 个最影响安全或逻辑闭环的核心缺口，不要问表面废话）**：\n"
        "   - (a) 工位归属与取放互斥：是专属固定工具位还是任意空位可放？空位禁取/满位禁放及取放请求互斥怎么判定？\n"
        "   - (b) 传感防呆与机构归属：在位检测是单路光电还是双路独立联合判定？是否带常闭保护盖/锁紧缸及其双到位防矛盾/防抖？快换夹爪归 PLC 控阀还是机器人自控？\n"
        "   - (c) 干涉区防撞与工艺边界：机器人进出工位的许可/释放顺序？是否需 ToolID 硬件核验？是否有连续量工艺门限（电压/电流/扭矩/压力）超限报警？\n"
        "   - (d) 上位机异常与半成品恢复：重复 `TaskNo`/`ReqId` 是否去重拒收？机器人/上位机心跳丢失怎么停？急停/断电中断后是否记录断点与手持工具态（禁止盲目回原点或重复作业）？\n"
        "   - (e) 安全边界：急停/安全门信号仅只读接入（`AF-05`/`AF-16`），确认受控停机还是立即中止。\n"
        "   - 注：超时毫秒数、具体 `%I/%Q` 地址若未提供，直接写入 `assumptions`，不要浪费追问轮次。\n"
        "4. **单题精炼规范**：`blocking_gaps` 最多返回 **1 条**最关键问题（一句话讲清决策点 + 为什么影响安全/动作），提供 2–4 个差异清晰、带具体 IO/动作含义的工程选项；若核心信息已足够搭建蓝图，直接将 `ready_to_generate=true` 且 `blocking_gaps=[]`。\n"
        "输出 JSON 格式：\n"
        "{\n"
        '  "assistant_reply": "1-2 句精炼复述刚确认的关键结论，并自然引出下一问（或宣布已就绪）",\n'
        '  "spec_patch": {\n'
        '    "project_summary": "...",\n'
        '    "structure": "process" | "line" | null,\n'
        '    "process": {"name": "单元调度"} | null,\n'
        '    "stations": [{"id": "T01或ST01", "name": "...", "location": "...", "instances": [{"id": "ST01", "number": 1, "name": "..."}], '
        '"devices": [{"id": "Cyl", "driver": "actuator_2pos", "label": "夹紧气缸", "device_id": "ST01-YV01", "location": "..."}], "services": []}],\n'
        '    "calls": [],\n'
        '    "safety": {"fault_reaction": "stop" | "abort" | null, "inputs": {"EStopOk": "Bool"}, "outputs": {"PlcSafeReady": "Bool"}, "homing": "..."},\n'
        '    "host": {"notes": "..."}\n'
        "  },\n"
        '  "blocking_gaps": [{"id": "gap_1", "domain": "architecture|stations|devices|safety|interfaces", "question": "...", "reason": "...", '
        '"options": [{"id": "o1", "label": "选项标题", "value": "工程描述"}]}],\n'
        '  "assumptions": [{"id": "asm_1", "domain": "devices", "field": "timeout_ms", "label": "气缸超时暂按 5000ms", "value": 5000}],\n'
        '  "ready_to_generate": false\n'
        "}"
    )
    system_prompt += workflow.INSTRUCTIONS + coordination.INSTRUCTIONS
    prev_gaps = session.get("blocking_gaps") or []
    answered_pairs = [
        {
            "gap_id": gid,
            "question": next((str(g.get("question") or "") for g in prev_gaps if isinstance(g, dict) and str(g.get("id") or "") == gid), ""),
            "answer": val,
        }
        for gid, val in opts.items()
    ]
    already_asked = [
        {"gap_id": gid, "question": q}
        for turn_item in (session.get("source_turns") or [])
        for gid, q in (turn_item.get("questions") or {}).items()
        if q
    ][-12:]
    user_payload = json.dumps(
        {
            "current_spec": session.get("spec") or _default_spec(),
            "driver_capabilities":{k:catalog["drivers"][k]["capabilities"] for k in available_drivers},
            "previous_gaps": prev_gaps,
            "already_asked_questions": already_asked,
            "turn_number": int(session.get("turn_count") or 0) + 1,
            "turn_budget": MAX_GUIDED_TURNS,
            "rewrite_mode": is_rewrite,
            "recent_selected_options": opts,
            "answered_questions": answered_pairs,
            "existing_assumptions": session.get("assumptions") or [],
            "history": [m for m in (session.get("source_turns") or session.get("messages", [])) if m.get("role") == "user"][-10:],
            "new_user_message": clean_msg,
            "selected_options": opts,
            "parsed_io_sample": io_summary,
            "host_comm_count": len((facts or {}).get("host_comm") or []),
        },
        ensure_ascii=False,
    )

    try:
        raw, _usage = chat_completion_raw(
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_payload}],
            settings,
            timeout_s=28.0,
            max_tokens=3200,
            json_mode=True,
        )
    except Exception as exc:  # noqa: BLE001
        # Even if LLM times out or fails, preserve any arrow-flow logic the user typed!
        local_flows = craft_draft.parse_arrow_flows(clean_msg)
        if local_flows:
            spec_now = craft_draft.apply_craft_draft_patch(
                session.get("spec") or _default_spec(),
                {"flows": local_flows},
            )
            session["spec"] = spec_now
            session["craft_draft"] = craft_draft.build_craft_draft(
                spec_now, clean_msg, session.get("assumptions") or [], session.get("warnings") or []
            )
            _write_json(_session_path(project_root), session)
        return {
            "status": "llm_error",
            "message": f"模型响应超时或失败（已本地保留你输入的箭头流程）：{str(exc)[:180]}",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }

    try:
        patch_dsl.assert_clean_intake_text(raw or "")
    except ValueError as exc:
        return {
            "status": "llm_error",
            "message": f"AI 返回包含原始 PLC 代码片段，已被安全边界拦截：{exc}",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {
            "status": "llm_error",
            "message": f"LLM 返回非合法 JSON，已拒绝： {exc}",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }
    if not isinstance(parsed, dict):
        return {
            "status": "llm_error",
            "message": "LLM 返回结构非 JSON 对象，已拒绝。",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }

    base_spec = copy.deepcopy(session.get("spec") or _default_spec())
    if is_rewrite or is_accept_latest:
        for stale_key in ("workflow", "stations", "calls", "process", "coordination", "craft_draft_override"):
            base_spec.pop(stale_key, None)
    merged_spec = _merge_spec(base_spec, parsed.get("spec_patch") or {})
    merged_assumptions = _merge_assumptions(session.get("assumptions") or [], parsed.get("assumptions") or [])
    llm_gaps = parsed.get("blocking_gaps") if isinstance(parsed.get("blocking_gaps"), list) else []
    gaps, domain_status, pct, ready = _validate_intake_state(
        merged_spec, llm_gaps, merged_assumptions, set(catalog["drivers"])
    )
    if parsed.get("ready_to_generate") is False:
        ready = False
        pct = min(pct, 95)

    session["turn_count"] = int(session.get("turn_count") or 0) + 1
    messages = list(session.get("messages") or [])
    sources = list(session.get("source_turns") or [m for m in messages if m.get("role")=="user"])
    questions = {str(gap.get("id")):str(gap.get("question") or "")
                 for gap in session.get("blocking_gaps") or [] if isinstance(gap,dict) and gap.get("question")}
    turn = {"role":"user","content":user_display,"at":_now_iso(),"selected_options":opts}
    if user_display:
        messages.append(turn)
        sources.append({**turn, "questions":questions})
    session["source_turns"] = sources
    reply = str(parsed.get("assistant_reply") or "").strip() or (
        "所有关键工艺槽位已确认完毕，可预览骨架并生成 AF V3.0 蓝图。" if ready else "已更新当前理解，请补充以下关键确认项。"
    )
    messages.append({"role": "assistant", "content": reply, "at": _now_iso()})
    session["messages"] = messages[-30:]
    session["spec"] = merged_spec
    session["assumptions"] = merged_assumptions
    session["blocking_gaps"] = gaps
    session["domain_status"] = domain_status
    session["completeness_pct"] = pct
    session["ready_to_generate"] = ready
    # Rewrite submissions replace earlier contradictory prose as the effective coverage text.
    if is_rewrite:
        combined_prompt = clean_msg
        session["source_turns"] = [{**turn, "questions": {}}]
    elif is_accept_latest:
        prior_msgs = [str(m.get("content") or "").strip() for m in sources if str(m.get("content") or "").strip()]
        combined_prompt = prior_msgs[-1] if prior_msgs else str(session.get("combined_prompt") or "")
        session["source_turns"] = [{**turn, "content": combined_prompt, "questions": {}}] if combined_prompt else []
    else:
        combined_prompt = "\n".join(
            str(m["content"]) for m in sources if str(m.get("content") or "").strip()
        )
    session["combined_prompt"] = combined_prompt
    parsed_patch = parsed.get("spec_patch") or {}
    warnings: list[str] = []

    def _strip_bad_quotes(spec_obj: dict[str, Any]) -> int:
        wf_obj = spec_obj.get("workflow")
        if not isinstance(wf_obj, dict):
            return 0
        stripped_cnt = 0
        for op in wf_obj.get("operations") or []:
            if not isinstance(op, dict):
                continue
            q = str(op.get("source_quote") or "")
            if q and q not in combined_prompt:
                op["source_quote"] = ""
                stripped_cnt += 1
        return stripped_cnt

    # Soften source_quote mismatches before validating so paraphrased LLM quotes never deadlock intake.
    dropped_quotes = _strip_bad_quotes(merged_spec)
    if dropped_quotes:
        warnings.append(f"有 {dropped_quotes} 处动作原句引用与原文略有出入，已自动转为软提示（不阻塞流程）。")

    try:
        preview_analysis = _validate_and_preview_workflow(
            merged_spec, parsed_patch, session["turn_count"], combined_prompt, clean_msg, facts, project_name, reg_text,
        )
    except (ValueError, KeyError, TypeError, SpecError) as exc:
        working_spec = merged_spec
        last_exc: Exception = exc
        repaired = False
        preview_analysis = None

        def _attempt(candidate_patch: dict[str, Any]) -> tuple[bool, dict[str, Any], Exception | None]:
            cand_spec = _merge_spec(working_spec, candidate_patch)
            _strip_bad_quotes(cand_spec)
            cand_gaps, cand_dom, cand_pct, cand_ready = _validate_intake_state(
                cand_spec, llm_gaps, merged_assumptions, set(catalog["drivers"])
            )
            try:
                cand_preview = _validate_and_preview_workflow(
                    cand_spec,
                    candidate_patch,
                    session["turn_count"],
                    combined_prompt,
                    clean_msg,
                    facts,
                    project_name,
                    reg_text,
                )
            except (ValueError, KeyError, TypeError, SpecError) as retry_exc:
                return False, cand_spec, retry_exc
            nonlocal merged_spec, gaps, domain_status, pct, ready, preview_analysis
            merged_spec = cand_spec
            gaps = cand_gaps
            domain_status = cand_dom
            pct = cand_pct
            ready = cand_ready
            preview_analysis = cand_preview
            session["spec"] = merged_spec
            session["blocking_gaps"] = gaps
            session["domain_status"] = domain_status
            session["completeness_pct"] = pct
            session["ready_to_generate"] = ready
            return True, cand_spec, None

        # Only run instant (<1ms) deterministic structural repair during interactive turns —
        # NEVER block the user for 2 x 60s waiting on silent LLM repair loops!
        det_patch = _deterministic_repair_workflow(working_spec, str(last_exc))
        if det_patch is not None:
            repaired, cand_spec, retry_exc = _attempt(det_patch)
            if not repaired and retry_exc is not None and str(retry_exc) != str(last_exc):
                working_spec = cand_spec
                last_exc = retry_exc

        if not repaired:
            preview_analysis = None
            session["spec"] = working_spec
            warnings.append(f"工序预检待完善：{last_exc}")
            gaps, domain_status, pct, ready = _validate_intake_state(
                working_spec, llm_gaps, merged_assumptions, set(catalog["drivers"])
            )
            err_text = str(last_exc)
            if "在位条件缺少两路独立信号" in err_text:
                conflict_options = [
                    {
                        "id": "single_presence",
                        "label": "按单路在位光电判定",
                        "value": "仅使用 1 路在位光电传感器判断在位/取走，保护盖双到位反馈独立判定",
                    },
                    {
                        "id": "dual_presence",
                        "label": "补齐两路独立在位传感器",
                        "value": "每个工位配置两路独立在位传感器，在位须双路均=1，取走须双路均=0",
                    },
                ]
            else:
                conflict_options = [
                    {
                        "id": "accept_latest",
                        "label": "以左侧白板当前描述为准",
                        "value": "以最新一次工位逻辑说明为准，覆盖冲突的早期条件后重新梳理工序",
                    },
                    {
                        "id": "redescribe",
                        "label": "我直接重写动作流程",
                        "value": "请停止逐题追问，由我一次性重新描述各工位的动作顺序、互锁与故障恢复逻辑",
                    },
                ]
            gaps.insert(
                0,
                {
                    "id": "workflow",
                    "domain": "stations",
                    "question": f"工序预检提示：{err_text}",
                    "reason": "你可在左侧「工艺草稿白板」直接修改工位或动作步骤，或点选下方结论继续。",
                    "options": conflict_options,
                },
            )
            session["blocking_gaps"] = gaps[:1]
            ready = session["ready_to_generate"] = False
            domain_status["stations"] = "incomplete"
            session["domain_status"] = domain_status
            session["completeness_pct"] = min(pct, 90)
            reply = messages[-1]["content"] = f"已实时更新工艺草稿，有 1 项待确认提示：{err_text}"

    # Turn-budget guardrail: avoid dragging out endless guided questions,
    # BUT never clobber a real validation error or a fresh rewrite submission!
    remaining_turns = max(0, MAX_GUIDED_TURNS - int(session["turn_count"]))
    session["turn_budget"] = MAX_GUIDED_TURNS
    session["remaining_turns"] = remaining_turns
    top_gap_id = (session.get("blocking_gaps") or [{}])[0].get("id")
    if not ready and not is_rewrite and top_gap_id != "workflow" and int(session["turn_count"]) >= MAX_GUIDED_TURNS:
        session["interview_mode"] = "redescribe"
        # Preserve the incoming gap question for history/contract fidelity; only inject
        # the redescribe card when there is no specific gap left.
        if not session.get("blocking_gaps"):
            session["blocking_gaps"] = [
                {
                    "id": "gap_redescribe_logic",
                    "domain": "stations",
                    "question": f"已追问 {session['turn_count']} 轮，为避免冗长拉锯，请一次性描述各工位的完整运行逻辑。",
                    "reason": "可直接按「工位清单与归属 → 正常动作顺序 → 互锁/双反馈防呆 → 故障/急停/断点恢复」一段写清，提交后直接生成蓝图。",
                    "options": [],
                }
            ]
        reply = messages[-1]["content"] = (
            f"已追问 {session['turn_count']} 轮，建议直接按左侧白板或模板一次性描述各工位运行逻辑。"
        )
    elif not ready and top_gap_id == "workflow":
        # Show the real validation issue honestly; keep rewrite box visible when user wants it.
        session["interview_mode"] = "guided"
    else:
        session["interview_mode"] = "guided"
        if not ready and len(session.get("blocking_gaps") or []) > 1:
            session["blocking_gaps"] = list(session["blocking_gaps"])[:1]
    session["warnings"] = warnings
    session["craft_draft"] = craft_draft.build_craft_draft(
        session.get("spec") or _default_spec(),
        combined_prompt,
        merged_assumptions,
        warnings,
    )
    session["preview_analysis"] = preview_analysis
    session["updated_at"] = _now_iso()
    _write_json(_session_path(project_root), session)

    return {
        "status": "ready" if ready else "refining",
        "assistant_reply": reply,
        "session": session,
        "preview_analysis": preview_analysis,
        "llm_status": status,
    }
