"""Natural-language intent parsing, LLM integration, and disambiguation for AF blueprints."""
from __future__ import annotations

import re
import uuid
from typing import Any

import yaml

from gateway.app.services.plc import llm_providers
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings  # noqa: F401
from gateway.app.services.plc.station_review import parse_request
from plc_engine.af.station.spec import SpecError, Workspace

_STEP_NUM_RE = re.compile(r"(?:步骤|第|步)\s*(\d+)\s*步?")
_STATION_ID_RE = re.compile(r"(?<![A-Za-z0-9_])(ST\d{1,4})(?![A-Za-z0-9_])", re.IGNORECASE)
_LINK_PORTS_RE = re.compile(
    r"\b([A-Za-z0-9_]+\.[A-Za-z0-9_]+)\s*(?:到|->|→|至|与|连到|连接到)\s*([A-Za-z0-9_]+\.[A-Za-z0-9_]+)"
)
_NEXT_STEP_RE = re.compile(r"(?:后继(?:步骤)?|下一步|跳转到?)(?:改为|改成|设为)?\s*(\d+)")
_WAIT_EXPR_RE = re.compile(r"(?:等待(?:条件)?)(?:改为|改成|设为)\s*[“\"]?([A-Za-z0-9_.!\s\[\]<>=-]+?)[”\"]?$")


def llm_status(role: str = "default") -> dict[str, Any]:
    """Return current LLM configuration status without exposing secrets."""
    env_vars = ["DEEPSEEK_API_KEY", "PLC_LLM_BASE_URL", "PLC_LLM_API_KEY", "PLC_LLM_MODEL"]
    try:
        role_bindings = llm_providers.get_role_bindings()
    except Exception:  # noqa: BLE001
        role_bindings = {r: "" for r in llm_providers.ROLES}

    if role == "default":
        settings = llm_settings()
    else:
        try:
            settings = llm_settings(role=role)
        except TypeError:
            settings = llm_settings()

    if not settings:
        return {
            "configured": False,
            "model": "",
            "base_url": "",
            "env_vars": env_vars,
            "reason": "未配置 LLM（可在右上角模型配置中添加提供商，或设置 DEEPSEEK_API_KEY / PLC_LLM_BASE_URL / PLC_LLM_API_KEY / PLC_LLM_MODEL）",
            "provider_id": "",
            "provider_type": "",
            "preset_id": "",
            "role_bindings": role_bindings,
            "has_secret": False,
            "masked_key": "",
        }

    safe_base_url = re.sub(r"://[^/@]+@", "://***@", str(settings.get("base_url") or ""))
    raw_key = str(settings.get("api_key") or "")
    has_secret = bool(settings["has_secret"]) if "has_secret" in settings else bool(raw_key)
    masked_key = str(settings.get("masked_key") or (llm_providers.mask_api_key(raw_key) if raw_key else ""))
    provider_type = str(settings.get("provider_type") or settings.get("protocol") or "openai_compatible")
    return {
        "configured": True,
        "model": str(settings.get("model") or ""),
        "base_url": safe_base_url,
        "env_vars": env_vars,
        "reason": "",
        "provider_id": str(settings.get("provider_id") or ""),
        "provider_type": provider_type,
        "preset_id": str(settings.get("preset_id") or ""),
        "role_bindings": role_bindings,
        "has_secret": has_secret,
        "masked_key": masked_key,
    }


def _parse_duration_ms(text: str) -> int | None:
    match = re.search(
        r"半秒|(?<![a-zA-Z])\d+(?:\.\d+)?\s*(?:毫秒|ms(?![a-zA-Z])|分钟|秒|s(?![a-zA-Z]))",
        text,
        re.IGNORECASE,
    )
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
    timeout_m = re.search(
        r"(?:超时|timeout)(?:时间)?(?:改为|改成|设为|调为)?\s*((?<![a-zA-Z])\d+(?:\.\d+)?\s*(?:毫秒|ms(?![a-zA-Z])|分钟|秒|s(?![a-zA-Z])))",
        text,
        re.IGNORECASE,
    )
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
            req_out = "Ready"
            ack_in = "AckIn"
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
            parts.append(f"{raw['set']} = {raw.get('value')}")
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
        station_val = scope.get("station")
        step_val = scope.get("step")
        if isinstance(station_val, str):
            m_dict = re.fullmatch(r"\s*(ST\d{1,4})\s*:\s*(\d+)\s*", station_val, re.IGNORECASE)
            if m_dict:
                station_val = m_dict.group(1).upper()
                if step_val is None:
                    step_val = int(m_dict.group(2))
        return {
            "station": station_val,
            "step": step_val,
            "link_id": scope.get("link_id"),
            "level": scope.get("level") or ("step" if step_val is not None else "station" if station_val else "project"),
        }
    if isinstance(scope, str):
        raw = scope.strip()
        m_st_step = re.fullmatch(r"(ST\d{1,4})\s*:\s*(\d+)", raw, re.IGNORECASE)
        if m_st_step:
            return {
                "station": m_st_step.group(1).upper(),
                "step": int(m_st_step.group(2)),
                "link_id": None,
                "level": "step",
            }
        m_st_pref = re.fullmatch(r"station\s*:\s*(ST\d{1,4})", raw, re.IGNORECASE)
        if m_st_pref:
            return {"station": m_st_pref.group(1).upper(), "step": None, "link_id": None, "level": "station"}
        if raw.upper().startswith("ST"):
            return {"station": raw.upper(), "step": None, "link_id": None, "level": "station"}
    return {"station": None, "step": None, "link_id": None, "level": "project"}

# Backward-compatible facade re-exports
from gateway.app.services.plc.nl_intent_planner import (  # noqa: F401
    _build_rich_workspace_summary,
    _llm_fallback,
    _llm_understand_intent,
    _resolve_single_nl,
    _validate_and_classify_operations,
    resolve_nl_intent,
)
