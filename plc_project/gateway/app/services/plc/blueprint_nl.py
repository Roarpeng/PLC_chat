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


def llm_status() -> dict[str, Any]:
    """Return current LLM configuration status without exposing secrets."""
    settings = llm_settings()
    if not settings:
        return {
            "configured": False,
            "model": "",
            "base_url": "",
            "reason": "未配置 LLM 端点（PLC_LLM_* / DEEPSEEK_API_KEY），当前使用确定性规则解析",
        }
    return {
        "configured": True,
        "model": settings["model"],
        "base_url": settings["base_url"],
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
                "candidates": llm_op.get("candidates") if isinstance(llm_op.get("candidates"), list) else [],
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
) -> dict[str, Any]:
    """Resolve explicit or natural-language operations into deterministic blueprint edits or clarify prompts."""
    kind = operation.get("kind", "step")
    explicit_kinds = {
        "import_files", "restore", "edit_step", "insert_step", "delete_step",
        "reorder_steps", "set_step_exits", "link", "unlink", "update_link", "upsert_port",
        "delete_port", "upsert_handshake", "delete_handshake", "bind_io", "add_device", "batch",
    }
    if kind in explicit_kinds:
        return {"status": "resolved", "operation": operation, "llm_status": llm_status()}

    scope_info = _scope_defaults(scope)
    prompt = str(operation.get("prompt") or "").strip()

    # Multi-clause partial-proposal support for compound NL requests (`;` / `；`)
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
