"""Natural-language intent parsing, LLM integration, and disambiguation for AF blueprints."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

import yaml

from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from gateway.app.services.plc.station_review import parse_request
from plc_engine.af.station.spec import SpecError, Workspace

_STEP_NUM_RE = re.compile(r"步骤\s*(\d+)")
_STATION_ID_RE = re.compile(r"\b(ST\d{1,4})\b", re.IGNORECASE)
_LINK_PORTS_RE = re.compile(
    r"\b([A-Za-z0-9_]+\.[A-Za-z0-9_]+)\s*(?:到|->|→|至|与|连到|连接到)\s*([A-Za-z0-9_]+\.[A-Za-z0-9_]+)"
)
_NEXT_STEP_RE = re.compile(r"(?:后继(?:步骤)?|下一步|跳转到?)(?:改为|改成|设为)?\s*(\d+)")
_WAIT_EXPR_RE = re.compile(r"(?:等待(?:条件)?)(?:改为|改成|设为)\s*[“\"]?([A-Za-z0-9_.!\s\[\]<>=-]+?)[”\"]?$")
_CODEGEN_FORBIDDEN_RE = re.compile(
    r"(FUNCTION_BLOCK|END_FUNCTION_BLOCK|VAR_INPUT|VAR_OUTPUT|<SW\.Blocks\.|<\?xml\b)",
    re.IGNORECASE,
)


def llm_status() -> dict[str, Any]:
    """Return current LLM configuration status without exposing secrets."""
    env_vars = ["DEEPSEEK_API_KEY", "PLC_LLM_BASE_URL", "PLC_LLM_API_KEY", "PLC_LLM_MODEL"]
    settings = llm_settings()
    if not settings:
        return {
            "configured": False,
            "model": "",
            "base_url": "",
            "env_vars": env_vars,
            "reason": "未配置 LLM（请设置 DEEPSEEK_API_KEY，或完整设置 PLC_LLM_BASE_URL / PLC_LLM_API_KEY / PLC_LLM_MODEL）",
        }
    return {
        "configured": True,
        "model": settings["model"],
        "base_url": settings["base_url"],
        "env_vars": env_vars,
        "reason": "",
    }


def _parse_duration_ms(text: str) -> int | None:
    match = re.search(r"半秒|\d+(?:\.\d+)?\s*(?:毫秒|ms|分钟|秒|s)", text, re.IGNORECASE)
    if not match:
        return None
    value = match.group()
    if value == "半秒":
        return 500
    amount = float(re.search(r"\d+(?:\.\d+)?", value).group())
    lower = value.lower()
    factor = 1 if ("毫秒" in value or "ms" in lower) else 60000 if "分钟" in value else 1000
    return round(amount * factor)


def parse_step_nl(prompt: str) -> dict[str, Any] | None:
    """Parse single-step parameter edits from natural language."""
    text = (prompt or "").strip()
    if not text:
        return None
    basic = parse_request(text)
    if basic:
        return basic
    timeout_m = re.search(r"(?:超时|timeout)(?:时间)?(?:改为|改成|设为|调为)?\s*(\d+(?:\.\d+)?\s*(?:毫秒|ms|分钟|秒|s))", text, re.IGNORECASE)
    if timeout_m:
        ms = _parse_duration_ms(timeout_m.group(1))
        if ms is not None:
            return {"timeout_ms": ms}
    nxt = _NEXT_STEP_RE.search(text)
    if nxt:
        return {"next": int(nxt.group(1))}
    wait_m = _WAIT_EXPR_RE.search(text)
    if wait_m:
        return {"wait": wait_m.group(1).strip()}
    return None


_SYNTH_DEVICE_HINT_RE = re.compile(
    r"气缸|单电控|电磁阀|电机|传送带|皮带|传感器|光电|接近开关|伺服|滑台|视觉|相机|拍照|扫码|拧紧|压装|压力|温度|模拟量|机器人|机械手|受控停止|stop_step|EM0|Unit\d+",
    re.IGNORECASE,
)


def simple_transfer(name: str, prompt: str, registry: str) -> dict[str, str]:
    """Only the explicit four-phase transfer grammar. Never discard extra operations."""
    sentence = prompt.strip().rstrip("。.")
    match = re.fullmatch(
        r"([\w-]{1,16}站)(?:发出|发送)就绪(?:请求|信号)?(?:后)?[，,]\s*([\w-]{1,16}站)(?:接收(?:任务|工件|请求|信号)?(?:后|并)?)?(?:回执|应答|确认)",
        sentence,
    )
    if not match:
        match = re.fullmatch(
            r"([\w-]{1,16}?)就绪后[，,]?\s*([\w-]{1,16}站)接单(?:并|后)?回执", sentence
        )
    names = [val if val.endswith("站") else val + "站" for val in match.groups()] if match else []
    if not match or names[0] == names[1] or _SYNTH_DEVICE_HINT_RE.search(sentence):
        raise SpecError(
            "仅支持两站就绪交接，例如「上料站发出就绪请求后，加工站接收并回执」。包含其他动作时请用工艺分析。"
        )
    files = build_multi_station_craft(name, sentence, registry, {"station_names": names})
    for path in files:
        if path.startswith("stations/"):
            doc = yaml.safe_load(files[path])
            doc["steps"][1]["requirement"] = sentence
            files[path] = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)
    return files


def build_multi_station_craft(
    name: str,
    prompt: str,
    registry: str,
    config: dict[str, Any] | None = None,
    facts: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Generate a single- or multi-station AF V3.0 workspace from natural language + optional parsed facts."""
    cfg = config or {}
    explicit_names = cfg.get("station_names")
    if isinstance(explicit_names, list) and len(explicit_names) >= 2:
        station_names = [str(item).strip() for item in explicit_names if str(item).strip()]
    else:
        station_names = list(dict.fromkeys(re.findall(r"[\u4e00-\u9fffA-Za-z0-9_]{2,10}站", prompt)))

    has_doc_facts = bool((facts or {}).get("io_entries") or (facts or {}).get("host_comm"))
    has_device_or_v3_hints = bool(_SYNTH_DEVICE_HINT_RE.search(prompt or "")) or bool(cfg.get("answers"))
    if len(station_names) < 2 or has_device_or_v3_hints or has_doc_facts:
        from gateway.app.services.plc import blueprint_synthesizer

        res = blueprint_synthesizer.synthesize_blueprint(
            name,
            prompt,
            registry_text=registry,
            facts=facts,
            answers=cfg.get("answers"),
            config=cfg,
            auto_bind_io=bool((facts or {}).get("io_entries")),
            use_llm=False,
        )
        return res["files"]

    if len(station_names) < 2:
        raise SpecError("请在工艺描述中明确两个执行工站，例如上料站和加工站")

    relation = str(cfg.get("relation") or "工件交接")
    request_hold = str(cfg.get("request_hold") or "until_ack")
    request_reset = str(cfg.get("request_reset") or "after_ack")
    ack_reset = str(cfg.get("ack_reset") or "after_request_low")
    next_accept = str(cfg.get("next_accept") or "after_ack_low")

    stations_map = {index + 1: label for index, label in enumerate(station_names)}
    links: dict[str, dict[str, Any]] = {}
    handshakes: dict[str, dict[str, Any]] = {}
    station_files: dict[str, str] = {}

    # Build station port tables and sequential handshakes ST01 <-> ST02 <-> ...
    ports_by_sid: dict[str, dict[str, dict[str, str]]] = {}
    steps_by_sid: dict[str, list[dict[str, Any]]] = {}
    for index, label in enumerate(station_names):
        sid = f"ST{index + 1:02d}"
        ports_by_sid[sid] = {}
        steps_by_sid[sid] = []

    for index in range(len(station_names) - 1):
        up_sid = f"ST{index + 1:02d}"
        dn_sid = f"ST{index + 2:02d}"
        req_out = "Ready" if index == 0 else f"ReadyTo{dn_sid}"
        req_in = "ReadyIn" if index == 0 else f"ReadyFrom{up_sid}"
        ack_out = "Ack" if index == 0 else f"AckTo{up_sid}"
        ack_in = "AckIn" if index == 0 else f"AckFrom{dn_sid}"

        ports_by_sid[up_sid][req_out] = {"direction": "out", "type": "Bool", "label": "就绪请求"}
        ports_by_sid[up_sid][ack_in] = {"direction": "in", "type": "Bool", "label": "接收回执"}
        ports_by_sid[dn_sid][req_in] = {"direction": "in", "type": "Bool", "label": "就绪请求"}
        ports_by_sid[dn_sid][ack_out] = {"direction": "out", "type": "Bool", "label": "接收回执"}

        req_link_id = "Ready" if len(station_names) == 2 else f"Ready_{index + 1}"
        ack_link_id = "Ack" if len(station_names) == 2 else f"Ack_{index + 1}"
        hs_id = "Transfer" if len(station_names) == 2 else f"Transfer_{index + 1}"
        rel_name = relation if len(station_names) == 2 else f"{relation}_{index + 1}"
        links[req_link_id] = {
            "source": f"{up_sid}.{req_out}",
            "target": f"{dn_sid}.{req_in}",
            "relation": rel_name,
            "role": "request",
        }
        links[ack_link_id] = {
            "source": f"{dn_sid}.{ack_out}",
            "target": f"{up_sid}.{ack_in}",
            "relation": rel_name,
            "role": "ack",
        }
        handshakes[hs_id] = {
            "relation": rel_name,
            "request": req_link_id,
            "ack": ack_link_id,
            "request_hold": request_hold,
            "request_reset": request_reset,
            "ack_reset": ack_reset,
            "next_accept": next_accept,
        }

    # Build deterministic steps for each station
    for index, label in enumerate(station_names):
        sid = f"ST{index + 1:02d}"
        if index == 0:
            req_out = "Ready" if len(station_names) == 2 else "Ready"
            ack_in = "AckIn" if len(station_names) == 2 else "AckIn"
            steps = [
                {"step": 0, "name": "等待任务", "when": [{"if": "Host.Start", "goto": 10}]},
                {"step": 10, "name": "发出就绪", "do": [{"set": f"Port.{req_out}", "value": True}], "next": 20},
                {"step": 20, "name": "等待接收回执", "wait": f"Port.{ack_in}", "next": 30},
                {
                    "step": 30,
                    "name": "撤回就绪",
                    "do": [{"set": f"Port.{req_out}", "value": False}],
                    "wait": f"NOT Port.{ack_in}",
                    "next": 0,
                },
            ]
        elif index == len(station_names) - 1:
            req_in = "ReadyIn" if index == 1 else f"ReadyFromST{index:02d}"
            ack_out = "Ack" if index == 1 else f"AckToST{index:02d}"
            steps = [
                {"step": 0, "name": "等待就绪", "when": [{"if": f"Port.{req_in}", "goto": 10}]},
                {"step": 10, "name": "接收并回执", "do": [{"set": f"Port.{ack_out}", "value": True}], "next": 20},
                {"step": 20, "name": "等待请求复位", "wait": f"NOT Port.{req_in}", "next": 30},
                {"step": 30, "name": "复位回执", "do": [{"set": f"Port.{ack_out}", "value": False}], "next": 0},
            ]
        else:
            prev_sid = f"ST{index:02d}"
            next_sid = f"ST{index + 2:02d}"
            in_req = "ReadyIn" if index == 1 else f"ReadyFrom{prev_sid}"
            out_ack = "Ack" if index == 1 else f"AckTo{prev_sid}"
            out_req = f"ReadyTo{next_sid}"
            in_ack = f"AckFrom{next_sid}"
            steps = [
                {"step": 0, "name": "等待上站就绪", "when": [{"if": f"Port.{in_req}", "goto": 10}]},
                {"step": 10, "name": "接收并回执", "do": [{"set": f"Port.{out_ack}", "value": True}], "next": 20},
                {"step": 20, "name": "等待上站复位", "wait": f"NOT Port.{in_req}", "next": 30},
                {"step": 30, "name": "复位上站回执", "do": [{"set": f"Port.{out_ack}", "value": False}], "next": 40},
                {"step": 40, "name": "发出下站就绪", "do": [{"set": f"Port.{out_req}", "value": True}], "next": 50},
                {"step": 50, "name": "等待下站回执", "wait": f"Port.{in_ack}", "next": 60},
                {
                    "step": 60,
                    "name": "撤回下站就绪",
                    "do": [{"set": f"Port.{out_req}", "value": False}],
                    "wait": f"NOT Port.{in_ack}",
                    "next": 0,
                },
            ]
        station_doc = {
            "schema": "station/1",
            "station": sid,
            "number": index + 1,
            "name": label,
            "ports": ports_by_sid[sid],
            "steps": steps,
        }
        station_files[f"stations/{sid}.yaml"] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)

    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": f"AF_{uuid.uuid4().hex[:8]}",
        "title": name,
        "profile": {"tia_version": "V19"},
        "stations": stations_map,
        "components": {},
        "problems": {},
        "signals": {},
        "host": {"status": {}, "step_station": "ST01", "fault_rule": "any"},
        "links": links,
        "handshakes": handshakes,
    }
    return {
        "af-driver-registry.yaml": registry,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        **station_files,
    }


def compute_step_call_paths(ws: Workspace, station_id: str) -> dict[int, dict[str, Any]]:
    """Trace call path and downstream transition context for every step in a station."""
    st = ws.stations[station_id]
    steps_by_no = {s.step: s for s in st.steps}

    # Map each sequence entry to steps inside that sequence
    seq_membership: dict[int, str] = {}
    seq_callers: dict[str, list[int]] = {}
    for step in st.steps:
        if step.call:
            seq_callers.setdefault(step.call, []).append(step.step)
        for h in step.when:
            if h.call:
                seq_callers.setdefault(h.call, []).append(step.step)

    for seq_name, entry in st.sequences.items():
        stack = [entry]
        seen: set[int] = set()
        while stack:
            cur = stack.pop()
            if cur in seen or cur not in steps_by_no:
                continue
            seen.add(cur)
            seq_membership.setdefault(cur, seq_name)
            s_obj = steps_by_no[cur]
            if s_obj.return_:
                continue
            if s_obj.next is not None and not s_obj.call:
                stack.append(s_obj.next)
            for h in s_obj.when:
                if h.goto is not None:
                    stack.append(h.goto)

    info: dict[int, dict[str, Any]] = {}
    for step in st.steps:
        seq_name = seq_membership.get(step.step)
        next_step = steps_by_no.get(step.next) if step.next is not None else None
        if seq_name:
            callers = ", ".join(str(c) for c in sorted(set(seq_callers.get(seq_name, []))))
            if seq_name == "SWAP_NOW" or "换电" in step.name:
                call_path = "换电子流程 (返回调用处)"
            else:
                call_path = f"子流程 {seq_name} (返回调用处{f' ← {callers}' if callers else ''})"
            next_label = "返回调用处" if step.return_ else (
                f"{next_step.step} · {next_step.name}" if next_step else ""
            )
        else:
            next_label = f"{next_step.step} · {next_step.name}" if next_step else ""
            if next_step and "断点续作" in next_step.name:
                call_path = "作业中换电 (断点续作)"
            elif "换电" in step.name:
                call_path = f"主流程 ({step.step} · {step.name} → {next_label or '下一步'})"
            else:
                call_path = f"主流程 ({step.step} · {step.name})"
        info[step.step] = {
            "sequence": seq_name,
            "call_path": call_path,
            "next_step": None if step.return_ else step.next,
            "next_name": "返回调用处" if step.return_ else (next_step.name if next_step else ""),
        }
    return info


def _summarize_step_actions(step_obj: Any) -> str:
    parts: list[str] = []
    for stmt in (getattr(step_obj, "do", None) or [])[:4]:
        raw = stmt.model_dump(exclude_none=True) if hasattr(stmt, "model_dump") else stmt
        if not isinstance(raw, dict):
            continue
        if "call" in raw:
            args = ", ".join(str(a) for a in (raw.get("args") or []))
            parts.append(f"{raw['call']}({args})")
        elif "set" in raw:
            parts.append(f"{raw['set']} := {raw.get('value')}")
    return "；".join(parts)


def _normalize_candidates(ws: Workspace | None, raw_candidates: Any) -> list[dict[str, Any]]:
    """Filter out malformed/string candidates and enrich valid step candidates with concrete logic."""
    if not isinstance(raw_candidates, list):
        return []
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    call_path_cache: dict[str, dict[int, dict[str, Any]]] = {}

    for item in raw_candidates:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("station") or "").strip()
        if not sid:
            continue
        raw_step = item.get("step")
        try:
            step_no = int(raw_step) if raw_step is not None else 0
        except (TypeError, ValueError):
            step_no = 0
        key = (sid, step_no)
        if key in seen:
            continue
        seen.add(key)

        entry = dict(item)
        entry["station"] = sid
        entry["step"] = step_no
        entry["name"] = str(item.get("name") or "").strip()

        if ws is not None and sid in ws.stations:
            st = ws.stations[sid]
            entry["station_name"] = st.name
            if sid not in call_path_cache:
                call_path_cache[sid] = compute_step_call_paths(ws, sid)
            call_paths = call_path_cache[sid]
            step_obj = next((s for s in st.steps if s.step == step_no), None)
            if step_obj is not None:
                if not entry["name"]:
                    entry["name"] = step_obj.name
                cp_text = str(item.get("call_path") or call_paths.get(step_no, {}).get("call_path") or "").strip()
                if cp_text:
                    entry["call_path"] = cp_text
                wait_text = str(step_obj.wait or "").strip()
                if wait_text:
                    entry["wait"] = wait_text
                actions_text = _summarize_step_actions(step_obj)
                if actions_text:
                    entry["actions"] = actions_text
                if step_obj.timeout_ms is not None:
                    entry["timeout_ms"] = step_obj.timeout_ms
                if not str(entry.get("behavior_diff") or "").strip():
                    detail_bits = [bit for bit in (f"等待：{wait_text}" if wait_text else "", f"动作：{actions_text}" if actions_text else "") if bit]
                    entry["behavior_diff"] = "；".join(detail_bits) or f"{cp_text or sid} · 步 {step_no} · {entry['name']}"
            elif not entry["name"]:
                entry["name"] = st.name
        result.append(entry)
    return result


def _enrich_candidate(
    ws: Workspace,
    sid: str,
    step_obj: Any,
    call_info: dict[str, Any],
    proposed_changes: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current_val = {}
    if proposed_changes:
        dumped = step_obj.model_dump(by_alias=True)
        current_val = {k: dumped.get(k) for k in proposed_changes}
    next_name = call_info.get("next_name") or ""
    if proposed_changes and "stable_ms" in proposed_changes:
        old_ms = step_obj.stable_ms
        new_ms = proposed_changes["stable_ms"]
        if call_info.get("sequence"):
            behavior_diff = (
                f"{call_info['call_path']}：连续保持 {new_ms} ms 后{next_name or '继续'}（原 {old_ms} ms）"
            )
        else:
            behavior_diff = (
                f"{call_info['call_path']}：连续保持 {new_ms} ms 后才进入 {next_name or '下一步'}（原 {old_ms} ms）"
            )
    else:
        behavior_diff = f"{call_info['call_path']}：目标步骤 {step_obj.step} · {step_obj.name}"

    return {
        "station": sid,
        "step": step_obj.step,
        "name": step_obj.name,
        "call_path": call_info["call_path"],
        "next_step": call_info["next_step"],
        "next_name": next_name,
        "current_value": current_val,
        "proposed_value": proposed_changes or {},
        "behavior_diff": behavior_diff,
        "location": {
            "station": sid,
            "step": step_obj.step,
            "field": next(iter(proposed_changes), "step") if proposed_changes else "step",
        },
    }


def _scope_defaults(scope: str | dict[str, Any] | None) -> dict[str, Any]:
    if isinstance(scope, dict):
        return {
            "station": scope.get("station"),
            "step": scope.get("step"),
            "link_id": scope.get("link_id"),
            "level": scope.get("level") or "project",
        }
    if isinstance(scope, str) and scope.startswith("ST"):
        return {"station": scope, "step": None, "link_id": None, "level": "station"}
    return {"station": None, "step": None, "link_id": None, "level": "project"}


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
    status = llm_status()
    settings = llm_settings()
    if not status["configured"] or not settings:
        return None, status

    from gateway.app.services.plc import flow_template_service

    summary = _build_rich_workspace_summary(ws, scope_info)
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
            raw, _usage = chat_completion_raw(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                settings,
                timeout_s=25.0,
                max_tokens=1400,
                json_mode=True,
            )
            if _CODEGEN_FORBIDDEN_RE.search(raw or ""):
                last_err = "LLM 返回包含原始 PLC 代码片段，已被安全边界拒绝"
                continue
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and "operations" in parsed:
                return parsed, status
        except Exception as exc:  # noqa: BLE001
            last_err = f"LLM 调用或解析异常：{str(exc)[:180]}"
            continue
    return None, {**status, "error": last_err}


def _validate_and_classify_operations(
    ws: Workspace,
    raw_ops: Any,
) -> tuple[list[dict[str, Any]], list[str], str, list[str], list[str], list[dict[str, Any]]]:
    """Deterministically validate LLM-proposed operations and classify risk impact."""
    if not isinstance(raw_ops, list):
        return [], ["LLM 未给出结构化操作列表"], "low", [], [], []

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
            if kind in {"tune_flow_node", "detach_flow_node"}:
                if not getattr(st, "flow_nodes", ()):
                    gaps.append(f"{sid} 未挂载标准流程节点")
                    continue
            if kind == "detach_flow_node":
                high_impact = True
                impact_reasons.append(f"拆解 {sid} 的标准流程节点模板为普通步骤")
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
            high_impact = True
            impact_reasons.append(f"新增站间连线 {item.get('source')} → {item.get('target')}")
            src_sid = str(item.get("source") or "").split(".")[0]
            tgt_sid = str(item.get("target") or "").split(".")[0]
            if src_sid in ws.stations:
                affected_stations.add(src_sid)
            if tgt_sid in ws.stations:
                affected_stations.add(tgt_sid)
        elif kind in {"tune_flow_node", "detach_flow_node"}:
            sid = str(item.get("station") or "").strip()
            if sid not in ws.stations:
                gaps.append(f"目标工站 {sid or '(未指定)'} 不存在，请从现有工站中选择")
                for real_sid, st in ws.stations.items():
                    if st.role != "process":
                        candidates.append({"station": real_sid, "step": 0, "name": st.name, "behavior_diff": f"{real_sid} · {st.name}"})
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
    status = llm_status()
    if not status["configured"]:
        return None, status
    settings = llm_settings()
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
            raw, _usage = chat_completion_raw(
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                settings,
                timeout_s=20.0,
                max_tokens=600,
                json_mode=True,
            )
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("kind") in {
                "step", "edit_step", "insert_step", "delete_step", "link", "unlink", "clarify", "create_stations"
            }:
                return parsed, status
        except Exception:  # noqa: BLE001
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
                        "llm_status": llm_status(),
                    }
        if kind in {"create_stations", "nl", "step"}:
            return {
                "status": "resolved",
                "operation": {
                    "kind": "create_stations",
                    "prompt": prompt,
                    **{k: v for k, v in operation.items() if k not in {"kind", "prompt"}},
                },
                "llm_status": llm_status(),
            }
        raise SpecError("项目尚无可执行工站规格")

    if ws is None:
        raise SpecError("项目尚无可执行工站规格")

    # Flow-node fast-paths: create / tune / detach standard pick-place templates
    if kind in {"nl", "step"} and prompt:
        from plc_engine.af.flow_templates import match_templates_by_name

        station_m = _STATION_ID_RE.search(prompt)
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
                    "llm_status": llm_status(),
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
                        "llm_status": llm_status(),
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
                    "llm_status": llm_status(),
                }

        if req_sid and req_sid in ws.stations and any(k in prompt for k in ("稳定延时", "吹气延时", "重试", "抓取超时", "放料超时", "应答超时", "撤出超时")):
            st_obj = ws.stations[req_sid]
            active_nodes = [fn for fn in getattr(st_obj, "flow_nodes", ()) if not fn.detached]
            if active_nodes:
                params_patch: dict[str, Any] = {}
                dur_ms = _parse_duration_ms(prompt)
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
                        "llm_status": llm_status(),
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
            "llm_status": llm_status(),
        }

    # 0) Add CM device to existing station
    if kind in {"nl", "add_device"} and any(k in prompt for k in ("增加", "添加", "新增")) and _SYNTH_DEVICE_HINT_RE.search(prompt) and "步骤" not in prompt and "端口" not in prompt:
        station_m = _STATION_ID_RE.search(prompt)
        station_id = operation.get("station") or (station_m.group(1).upper() if station_m else None) or scope_info["station"]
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
                    "llm_status": llm_status(),
                }
        return {
            "status": "resolved",
            "operation": {
                "kind": "add_device",
                "station": station_id,
                "prompt": prompt,
                **({"driver": operation["driver"]} if operation.get("driver") else {}),
                **({"label": operation["label"]} if operation.get("label") else {}),
                **({"device_id": operation["device_id"]} if operation.get("device_id") else {}),
                **({"location": operation["location"]} if operation.get("location") else {}),
            },
            "llm_status": llm_status(),
        }

    # 1) Insert wait step along a relation or after a step
    if kind in {"step", "nl"} and "插入" in prompt and "等待" in prompt:
        station_m = _STATION_ID_RE.search(prompt)
        step_m = _STEP_NUM_RE.search(prompt)
        station_id = operation.get("station") or (station_m.group(1).upper() if station_m else None) or scope_info["station"]
        after_step = operation.get("step") if operation.get("step") is not None else (
            int(step_m.group(1)) if step_m else scope_info["step"]
        )
        if not station_id or after_step is None:
            return {
                "status": "clarify",
                "message": "请先进入目标工站并选中要在其后插入等待的步骤",
                "candidates": [],
                "llm_status": llm_status(),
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
                "llm_status": llm_status(),
            }
        port_name = mentioned[0] if len(mentioned) == 1 else input_ports[0]
        next_number = max(step.step for step in station_spec.steps) + 10
        new_step: dict[str, Any] = {"step": next_number, "name": f"等待 {port_name}", "wait": f"Port.{port_name}"}
        if "超时" in prompt:
            ms = _parse_duration_ms(prompt)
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
            "llm_status": llm_status(),
        }

    # 2) Delete step NL
    if kind in {"step", "nl"} and ("删除" in prompt and "步骤" in prompt):
        station_m = _STATION_ID_RE.search(prompt)
        step_m = _STEP_NUM_RE.search(prompt)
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
                "llm_status": llm_status(),
            }

    # 3) Link ports NL
    if kind in {"nl", "step"}:
        link_m = _LINK_PORTS_RE.search(prompt)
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
                "llm_status": llm_status(),
            }

    # 4) Step edits & KUKA disambiguation
    station_id = operation.get("station") or scope_info["station"]
    if not station_id:
        station_m = _STATION_ID_RE.search(prompt)
        if station_m:
            station_id = station_m.group(1).upper()
    step_no = operation.get("step") if operation.get("step") is not None else scope_info["step"]
    if step_no is None:
        step_m = _STEP_NUM_RE.search(prompt)
        if step_m:
            step_no = int(step_m.group(1))

    changes = operation.get("changes") or parse_step_nl(prompt)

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
            "llm_status": llm_status(),
        }

    # Search candidate steps when step_no is omitted (or only station/project scope given)
    if kind in {"step", "nl"} and step_no is None:
        swap_confirmation = "换电" in prompt and any(word in prompt for word in ("确认", "完成", "回执"))
        target_stations = [station_id] if (station_id and station_id in ws.stations) else list(ws.stations.keys())
        candidates: list[dict[str, Any]] = []
        for sid in target_stations:
            st = ws.stations[sid]
            call_paths = compute_step_call_paths(ws, sid)
            for stp in st.steps:
                matched = False
                if swap_confirmation and stp.wait and ("换电完成" in stp.name or "SwapDone" in stp.wait):
                    matched = True
                elif not swap_confirmation and stp.name and stp.name in prompt:
                    matched = True
                if matched:
                    candidates.append(_enrich_candidate(ws, sid, stp, call_paths[stp.step], changes))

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
                "llm_status": llm_status(),
            }
        if len(candidates) > 1 or (candidates and not changes):
            return {
                "status": "clarify",
                "message": "请选择要修改的步骤（以下路径存在差异）：" if len(candidates) > 1 else "请明确要修改的参数值：",
                "candidates": candidates,
                "llm_status": llm_status(),
            }

    # 5) Try LLM fallback for arbitrary free-form requests
    llm_op, status = _llm_fallback(ws, prompt, scope_info)
    if llm_op:
        if llm_op.get("kind") == "clarify":
            return {
                "status": "clarify",
                "message": str(llm_op.get("message") or "请进一步明确修改意图"),
                "candidates": _normalize_candidates(ws, llm_op.get("candidates")),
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
        "add_device", "update_device", "reserve_position", "monitor_endpoint", "pin_methods",
        "simple_transfer", "capture_quality", "coordinate", "batch",
        "instantiate_flow_node", "tune_flow_node", "detach_flow_node",
    }
    if kind in explicit_kinds:
        return {"status": "resolved", "operation": operation, "llm_status": llm_status()}

    scope_info = _scope_defaults(scope)
    prompt = str(operation.get("prompt") or "").strip()
    if kind == "step" and not prompt and not operation.get("changes") and isinstance(pending_intent, dict):
        carried = str(pending_intent.get("original_prompt") or "").strip()
        if carried:
            prompt = f"针对 {operation.get('station', '')} 步 {operation.get('step', '')} 继续处理：{carried}".strip()
            operation = {**operation, "kind": "nl", "prompt": prompt, "use_llm": True}
            kind = "nl"
    require_llm = bool(operation.get("require_llm"))
    use_llm_gate = require_llm or bool(operation.get("use_llm"))

    if require_llm and llm_settings() is None:
        return {
            "status": "llm_required",
            "message": "当前未配置 LLM，无法理解自由自然语言修改指令。请先配置 DEEPSEEK_API_KEY 或 PLC_LLM_*，或使用右侧步骤表单 / 快捷添加元件。",
            "llm_status": llm_status(),
        }

    # LLM-first understanding gate when explicitly requested (e.g. from Blueprint UI composer)
    if ws is not None and files and use_llm_gate and llm_settings() is not None:
        envelope, u_status = _llm_understand_intent(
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
            raw_candidates = _normalize_candidates(ws, envelope.get("candidates") or [])

            validated_ops, val_gaps, impact_level, impact_reasons, affected_stations, val_candidates = (
                _validate_and_classify_operations(ws, envelope.get("operations") or [])
            )
            all_unmapped = list(dict.fromkeys(unmapped + val_gaps))
            all_candidates = raw_candidates or _normalize_candidates(ws, val_candidates)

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
                sub = _resolve_single_nl(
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
                    "llm_status": llm_status(),
                }
            if resolved_ops and not unresolved:
                return {
                    "status": "resolved",
                    "operation": {"kind": "batch", "operations": resolved_ops, "prompt": prompt},
                    "llm_status": llm_status(),
                }
            return {
                "status": "clarify",
                "message": "多条请求均存在歧义，请逐条确认：",
                "candidates": unresolved[0].get("candidates", []) if unresolved else [],
                "unresolved": unresolved,
                "llm_status": llm_status(),
            }

    return _resolve_single_nl(ws, files, project_name, operation, scope_info, registry_text)
