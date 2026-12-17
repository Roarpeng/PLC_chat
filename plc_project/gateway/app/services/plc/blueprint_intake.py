"""Slot-driven multi-turn LLM intake interview for clarifying new PLC blueprint logic.

AI 在此仅作为工艺逻辑访谈与结构化澄清助手，严禁输出 SCL/LAD/XML 代码；
最终蓝图与 PLC 程序完全由后端确定性合成与编译器生成。
"""
from __future__ import annotations

import copy
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any

from gateway.app.services.plc import blueprint_nl, blueprint_synthesizer, workflow,coordination
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from plc_engine.af.station.spec import SpecError

DOMAINS: tuple[str, ...] = ("architecture", "stations", "devices", "safety", "interfaces")
_CODEGEN_FORBIDDEN_RE = re.compile(
    r"(FUNCTION_BLOCK|END_FUNCTION_BLOCK|VAR_INPUT|VAR_OUTPUT|<SW\.Blocks\.|<\?xml\b)",
    re.IGNORECASE,
)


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
        if isinstance(reaction, str) and reaction.strip().lower() in {"abort", "stop"}:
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
                    {"id": "servo_cyl", "label": "伺服轴 + 夹紧气缸", "value": "配置单轴运动(motion_axis)与夹紧气缸(actuator_2pos)"},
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
    if turn_count > 1 and spec.get("workflow") and not (spec_patch or {}).get("workflow"):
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
    if not raw or _CODEGEN_FORBIDDEN_RE.search(raw):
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


def run_intake_turn(
    project_id: str,
    project_root: Path,
    message: str,
    *,
    selected_options: dict[str, str] | None = None,
    facts: dict[str, Any] | None = None,
    project_name: str = "",
    registry_text: str = "",
) -> dict[str, Any]:
    """Run one turn of slot-driven LLM craft interview without generating PLC code."""
    reg_text = registry_text.strip() or blueprint_synthesizer.default_registry_text()
    catalog = blueprint_synthesizer.load_driver_catalog(reg_text)
    available_drivers = sorted(k for k in catalog["drivers"] if k not in {"req_id", "alarm_manager"})
    session = get_intake_session(project_id, project_root)
    status = blueprint_nl.llm_status()
    settings = llm_settings()
    if settings is None:
        return {
            "status": "llm_required",
            "message": "新建任务的工艺引导与细化需要接入 LLM，请先配置 DEEPSEEK_API_KEY 或 PLC_LLM_* 环境变量。",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }

    clean_msg = (message or "").strip()
    opts = dict(selected_options or {})
    if not clean_msg and not opts:
        raise SpecError("请输入工艺描述或选择至少一项澄清选项")

    opt_desc = "; ".join(f"{k}={v}" for k, v in opts.items())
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
        "你是西门子 TIA Portal V19 AF V3.0 蓝图架构访谈助手。职责：通过深入、逐题递进的工程追问，把工艺结构与底层 IO 控制逻辑彻底问透。\n"
        "严格红线：严禁输出任何 SCL、LAD、OB XML 或代码片段！仅输出严格 JSON 对象。\n"
        f"可用标准 CM 驱动仅限: {available_drivers}。\n"
        "架构与角色规范：\n"
        "1. 两层节点与职责边界：协调多个工位的主控设为 structure='process'（ST00 调度节点只发端口请求与收完成回执，绝不直接挂物理传感器或执行元件）。\n"
        "   - 若存在「工具休息工位 / 刀库 / 工具取放工位」与「KUKA/机械臂」协同：休息工位仅负责本工位状态、传感、ToolID、可选锁紧/保护盖及取放互斥准入（对应内置 `std.tool_rest_station` 标准工位模板，不含任何运动控制）；机器人（robot_job）专职移动与搬运。\n"
        "   - 同类工位（如 2 个工具休息工位）用工位类型 + instances 多实例共用步序。\n"
        "2. 相同元器件共用只读标准驱动 FB，每个设备实例可带 device_id 与 location。\n"
        "3. **必须深入采访 IO 控制细节（不要跳过！）**：除超时毫秒数、未提供具体 PLC 地址(%I/%Q)可放入 assumptions 外，下列 IO 与控制归属必须通过追问明确后才可置 ready_to_generate=true：\n"
        "   - (a) 工位检测与机构 IO：在位传感是单路光电还是双传感互锁？是否带保护盖/锁紧气缸（`dock`/`actuator_2pos`/`valve_1sol`）及其待机开闭姿态与双到位反馈？\n"
        "   - (b) 工具 ID 识别：是否有硬件编码销/RFID（`tool_id_pins`）还是纯由上位机任务号（`JobNo`/`ToolNo`）指定，工位是否专属固定工具？\n"
        "   - (c) 搬运末端控制归属：机器人快换/夹爪是由 PLC 直接输出电磁阀并读取夹紧/松开到位 IO，还是机器人自控、PLC 仅通过通讯交互完成信号？\n"
        "   - (d) 自动化测试作业设备与安全 IO：作业设备启动/完成/OK/NG 的 IO 或通讯信号极性；急停与安全门触发时各机构的受控停机/安全复位要求。\n"
        "4. **单题实时动态追问规范**：每次只提出 **1 个最关键的当前待确认问题**（`blocking_gaps` 尽量只保留 1 条核心问题，避免一次抛出一长串问题；选项提供 2–4 个典型工程方案），并在收到用户刚提交的答案（见 `recent_selected_options` 与 `new_user_message`）后，结合已确认的槽位实时推导并更新下一道最需要确认的问题。\n"
        "输出 JSON 格式：\n"
        "{\n"
        '  "assistant_reply": "简要复述刚确认的结论，并自然引出下一个最核心的问题（或宣布全部确认就绪）",\n'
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
    user_payload = json.dumps(
        {
            "current_spec": session.get("spec") or _default_spec(),
            "driver_capabilities":{k:catalog["drivers"][k]["capabilities"] for k in available_drivers},
            "previous_gaps": prev_gaps,
            "recent_selected_options": opts,
            "answered_questions": answered_pairs,
            "existing_assumptions": session.get("assumptions") or [],
            "history": [m for m in (session.get("source_turns") or session.get("messages", [])) if m.get("role") == "user"],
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
            timeout_s=100.0,
            max_tokens=8000,
            json_mode=True,
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "llm_error",
            "message": f"LLM 调用失败，未改动访谈状态：{str(exc)[:240]}",
            "llm_status": status,
            "session": session,
            "preview_analysis": session.get("preview_analysis"),
        }

    if _CODEGEN_FORBIDDEN_RE.search(raw or ""):
        return {
            "status": "llm_error",
            "message": "AI 返回包含原始 PLC 代码片段，已被安全边界拦截，请重新补充工艺描述。",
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

    merged_spec = _merge_spec(session.get("spec") or _default_spec(), parsed.get("spec_patch") or {})
    merged_assumptions = _merge_assumptions(session.get("assumptions") or [], parsed.get("assumptions") or [])
    llm_gaps = parsed.get("blocking_gaps") if isinstance(parsed.get("blocking_gaps"), list) else []
    gaps, domain_status, pct, ready = _validate_intake_state(
        merged_spec, llm_gaps, merged_assumptions, set(catalog["drivers"])
    )

    session["turn_count"] = int(session.get("turn_count") or 0) + 1
    messages = list(session.get("messages") or [])
    sources = list(session.get("source_turns") or [m for m in messages if m.get("role")=="user"])
    questions = {str(gap.get("id")):str(gap.get("question") or "")
                 for gap in session.get("blocking_gaps") or [] if isinstance(gap,dict) and gap.get("question")}
    turn = {"role":"user","content":user_display,"at":_now_iso(),"selected_options":opts}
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
    combined_prompt = "\n".join(
        str(m["content"]) for m in sources if str(m.get("content") or "").strip()
    )
    session["combined_prompt"] = combined_prompt
    parsed_patch = parsed.get("spec_patch") or {}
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

        det_patch = _deterministic_repair_workflow(working_spec, str(last_exc))
        if det_patch is not None:
            repaired, cand_spec, retry_exc = _attempt(det_patch)
            if not repaired and retry_exc is not None and str(retry_exc) != str(last_exc):
                working_spec = cand_spec
                last_exc = retry_exc

        if not repaired and working_spec.get("workflow"):
            for _round in range(2):
                repair_patch = _try_repair_intake_workflow(
                    working_spec, str(last_exc), combined_prompt, settings, available_drivers, catalog,
                )
                if repair_patch is None:
                    break
                repaired, cand_spec, retry_exc = _attempt(repair_patch)
                if repaired:
                    break
                assert retry_exc is not None
                det_after = _deterministic_repair_workflow(cand_spec, str(retry_exc))
                if det_after is not None:
                    working_spec = cand_spec
                    repaired, cand_spec, post_det_exc = _attempt(det_after)
                    if repaired:
                        break
                    if post_det_exc is not None:
                        retry_exc = post_det_exc
                if str(retry_exc) == str(last_exc):
                    break
                working_spec = cand_spec
                last_exc = retry_exc

        if not repaired:
            preview_analysis = None
            session["spec"] = working_spec
            gaps, domain_status, pct, ready = _validate_intake_state(
                working_spec, llm_gaps, merged_assumptions, set(catalog["drivers"])
            )
            gaps.insert(
                0,
                {
                    "id": "workflow",
                    "domain": "stations",
                    "question": str(last_exc),
                    "reason": "工序预检未通过，可点击下方按钮自动整理修复，或补充/更正相关工序说明。",
                    "options": [],
                },
            )
            session["blocking_gaps"] = gaps
            ready = session["ready_to_generate"] = False
            domain_status["stations"] = "incomplete"
            session["domain_status"] = domain_status
            session["completeness_pct"] = min(pct, 90)
            reply = messages[-1]["content"] = f"已保留需求，但工序预检未通过：{last_exc}"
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
