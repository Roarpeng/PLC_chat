"""Semantic risk classification (SAFETY_CRITICAL / PROCESS_LOGIC / TIMING_ONLY) and audit tickets."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any

import yaml

from gateway.app.config import get_settings

RISK_SAFETY_CRITICAL = "SAFETY_CRITICAL"
RISK_PROCESS_LOGIC = "PROCESS_LOGIC"
RISK_TIMING_ONLY = "TIMING_ONLY"

TIMING_ONLY_STEP_FIELDS = frozenset({"stable_ms", "timeout_ms", "after", "name", "requirement"})
_SAFETY_SIGNAL_RE = re.compile(
    r"(?:safety|estop|e_stop|emergency|door|curtain|guard|datafromsafety|急停|安全门|光栅|安全回路)",
    re.IGNORECASE,
)


def parse_cell_and_stations(files: dict[str, str]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Parse cell.yaml and station/type YAMLs into {station_id: doc}."""
    cell = yaml.safe_load(files["cell.yaml"]) if "cell.yaml" in files else {}
    stations: dict[str, dict[str, Any]] = {}
    for name, content in files.items():
        if name.startswith("stations/") and name.endswith(".yaml"):
            data = yaml.safe_load(content)
            if isinstance(data, dict) and data.get("station"):
                instances = [
                    item
                    for item in (data.get("instances") or [])
                    if isinstance(item, dict) and item.get("id")
                ]
                if instances:
                    for item in instances:
                        stations[str(item["id"])] = {**data, "instance": item}
                else:
                    stations[str(data["station"])] = data
    return cell if isinstance(cell, dict) else {}, stations


def _is_safety_signal(name: str, spec: Any) -> bool:
    if _SAFETY_SIGNAL_RE.search(name):
        return True
    if isinstance(spec, dict):
        text = " ".join(
            str(spec.get(k) or "") for k in ("label", "component", "tag_name", "address")
        )
        if _SAFETY_SIGNAL_RE.search(text):
            return True
    return False


_PACKML_HOOK_FIELDS: tuple[str, ...] = (
    "stop_step",
    "fault_step",
    "reset_step",
    "start_step",
    "hold_step",
    "suspend_step",
    "complete_step",
)
_SAFETY_DEVICE_PARAMS: tuple[str, ...] = (
    "i_bSingleFeedback",
    "i_tHeartbeatTimeout",
    "i_tMismatchTime",
)


def _alarm_reactions(field: str, value: Any) -> list[Any]:
    if field == "on_timeout":
        if not isinstance(value, dict):
            return []
        alarm = value.get("alarm")
        goto = value.get("goto")
        if isinstance(alarm, dict):
            reaction = "none" if goto is not None else (alarm.get("reaction") or "abort")
            return [(reaction, goto)]
        return [("missing_alarm", goto)]
    if field == "when" and isinstance(value, list):
        out: list[Any] = []
        for h in value:
            if isinstance(h, dict):
                alarm = h.get("alarm")
                if isinstance(alarm, dict):
                    explicit = (
                        h.get("goto") is not None
                        or h.get("call") is not None
                        or h.get("return") is not None
                    )
                    reaction = "none" if explicit else (alarm.get("reaction") or "abort")
                    out.append((reaction, h.get("goto"), h.get("call")))
        return out
    return []


def _hook_step_numbers(st: dict[str, Any]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for key in _PACKML_HOOK_FIELDS:
        val = st.get(key)
        if key == "fault_step" and val is None:
            val = 999
        out[key] = int(val) if isinstance(val, int) and not isinstance(val, bool) else val
    return out


def classify_graph_diff(
    old_files: dict[str, str],
    new_files: dict[str, str],
    graph_diff: dict[str, Any],
) -> dict[str, Any]:
    """Classify a blueprint proposal diff into SAFETY_CRITICAL, PROCESS_LOGIC, or TIMING_ONLY."""
    if not old_files or "cell.yaml" not in old_files:
        return {
            "risk_level": RISK_PROCESS_LOGIC,
            "requires_second_confirmation": False,
            "reasons": [
                {
                    "rule": "initial_blueprint_creation",
                    "level": RISK_PROCESS_LOGIC,
                    "where": "cell.yaml",
                    "message": "从空白工程创建初始工艺蓝图",
                }
            ],
            "summary": "初始蓝图生成（PROCESS_LOGIC）",
        }

    old_cell, old_stations = parse_cell_and_stations(old_files)
    new_cell, new_stations = parse_cell_and_stations(new_files)
    reasons: list[dict[str, str]] = []

    def add_safety(rule: str, where: str, message: str) -> None:
        reasons.append({
            "rule": rule,
            "level": RISK_SAFETY_CRITICAL,
            "where": where,
            "message": message,
        })

    # 1. Guards changed
    for sid in sorted(set(old_stations) | set(new_stations)):
        o_guards = (old_stations.get(sid) or {}).get("guards") or []
        n_guards = (new_stations.get(sid) or {}).get("guards") or []
        if o_guards != n_guards:
            add_safety("guards_changed", sid, f"工站 {sid} 常驻安全监视 guards 发生变更")

    # 2. Safety config or safety signals changed
    if (
        (old_cell.get("safety") or {}) != (new_cell.get("safety") or {})
        or (old_cell.get("safety_inputs") or {}) != (new_cell.get("safety_inputs") or {})
        or (old_cell.get("safety_outputs") or {}) != (new_cell.get("safety_outputs") or {})
    ):
        add_safety("safety_signal_changed", "cell.yaml", "cell.safety / safety_inputs / safety_outputs 安全配置发生变更")
    old_sigs = old_cell.get("signals") or {}
    new_sigs = new_cell.get("signals") or {}
    for sig_name in sorted(set(old_sigs) | set(new_sigs)):
        o_sig = old_sigs.get(sig_name)
        n_sig = new_sigs.get(sig_name)
        if o_sig != n_sig and (_is_safety_signal(sig_name, o_sig) or _is_safety_signal(sig_name, n_sig)):
            add_safety("safety_signal_changed", sig_name, f"安全相关信号 {sig_name} 发生变更")

    # 3. Tool / tool.allow changed
    for sid in sorted(set(old_stations) | set(new_stations)):
        o_tool = (old_stations.get(sid) or {}).get("tool") or {}
        n_tool = (new_stations.get(sid) or {}).get("tool") or {}
        if o_tool != n_tool:
            add_safety("tool_allow_changed", sid, f"工站 {sid} tool / tool.allow 允许条件发生变更")

    # 4. stop_step, fault_step, or PackML hook steps changed (number OR step body)
    for sid in sorted(set(old_stations) | set(new_stations)):
        o_st = old_stations.get(sid) or {}
        n_st = new_stations.get(sid) or {}
        o_hooks = _hook_step_numbers(o_st) if o_st else {}
        n_hooks = _hook_step_numbers(n_st) if n_st else {}
        if o_st and n_st and o_hooks != n_hooks:
            add_safety("stop_or_fault_step_changed", sid, f"工站 {sid} stop_step / fault_step / PackML 钩子步号发生变更")
        hook_nos = {
            sno
            for hooks in (o_hooks, n_hooks)
            for sno in hooks.values()
            if isinstance(sno, int)
        }
        if hook_nos and o_st and n_st:
            o_steps_by_no = {s.get("step"): s for s in (o_st.get("steps") or []) if isinstance(s, dict)}
            n_steps_by_no = {s.get("step"): s for s in (n_st.get("steps") or []) if isinstance(s, dict)}
            for sno in sorted(hook_nos):
                if o_steps_by_no.get(sno) != n_steps_by_no.get(sno):
                    add_safety(
                        "stop_or_fault_step_changed",
                        f"{sid}#{sno}",
                        f"工站 {sid} 安全/PackML 钩子步骤 {sno} 内容发生变更",
                    )

    # 4b. Safety-relevant device params changed
    for sid in sorted(set(old_stations) & set(new_stations)):
        o_devs = (old_stations[sid].get("devices") or {})
        n_devs = (new_stations[sid].get("devices") or {})
        for dname in sorted(set(o_devs) & set(n_devs)):
            o_params = (o_devs[dname] or {}).get("params") or {}
            n_params = (n_devs[dname] or {}).get("params") or {}
            for pkey in _SAFETY_DEVICE_PARAMS:
                if o_params.get(pkey) != n_params.get(pkey):
                    add_safety(
                        "safety_device_param_changed",
                        f"{sid}.{dname}.{pkey}",
                        f"工站 {sid} 设备 {dname} 安全参数 {pkey} 发生变更",
                    )

    # 5. Interlock links, coordination, or allocations changed
    for item in graph_diff.get("added_links") or []:
        if item.get("role") == "interlock":
            add_safety("interlock_changed", str(item.get("id") or "link"), "新增互锁链路 (role=interlock)")
    for item in graph_diff.get("removed_links") or []:
        if item.get("role") == "interlock":
            add_safety("interlock_changed", str(item.get("id") or "link"), "删除互锁链路 (role=interlock)")
    for item in graph_diff.get("modified_links") or []:
        before = item.get("before") or {}
        after = item.get("after") or {}
        if before.get("role") == "interlock" or after.get("role") == "interlock":
            add_safety("interlock_changed", str(item.get("id") or "link"), "修改互锁链路 (role=interlock)")
    if (old_cell.get("coordination") or {}) != (new_cell.get("coordination") or {}):
        add_safety("interlock_changed", "cell.yaml", "全局资源协调/互锁策略 coordination 发生变更")
    if (old_cell.get("allocations") or {}) != (new_cell.get("allocations") or {}):
        add_safety("interlock_changed", "cell.yaml", "共享资源分配 allocations 发生变更")

    # 6. Removed station, step, or device
    if graph_diff.get("removed_stations"):
        add_safety(
            "removed_step_or_device",
            ",".join(graph_diff["removed_stations"]),
            f"删除工站: {', '.join(graph_diff['removed_stations'])}",
        )
    if graph_diff.get("removed_steps"):
        labels = [f"{s['station']}#{s['step']}" for s in graph_diff["removed_steps"]]
        add_safety(
            "removed_step_or_device",
            labels[0],
            f"删除工艺步骤: {', '.join(labels)}",
        )
    for sid in sorted(set(old_stations) & set(new_stations)):
        o_devs = set((old_stations[sid].get("devices") or {}).keys())
        n_devs = set((new_stations[sid].get("devices") or {}).keys())
        removed_devs = sorted(o_devs - n_devs)
        if removed_devs:
            add_safety(
                "removed_step_or_device",
                sid,
                f"工站 {sid} 删除设备: {', '.join(removed_devs)}",
            )

    # 7. Step safety flags / alarm reactions changed
    for mod in graph_diff.get("modified_steps") or []:
        field = str(mod.get("field") or "")
        sid = str(mod.get("station") or "")
        sno = mod.get("step")
        if field in {"no_guard", "tool_on"}:
            add_safety(
                "step_safety_flag_changed",
                f"{sid}#{sno}",
                f"工站 {sid} 步骤 {sno} 安全标志 {field} 发生变更",
            )
        elif field in {"on_timeout", "when"}:
            before_rx = _alarm_reactions(field, mod.get("before"))
            after_rx = _alarm_reactions(field, mod.get("after"))
            if before_rx != after_rx and (
                before_rx  # deleting on_timeout/when alarm or changing/bypassing existing alarm reaction
                or any(isinstance(r, tuple) and r[1] is not None for r in after_rx)
            ):
                add_safety(
                    "step_safety_flag_changed",
                    f"{sid}#{sno}",
                    f"工站 {sid} 步骤 {sno} 超时/报警反应发生变更",
                )

    if reasons:
        return {
            "risk_level": RISK_SAFETY_CRITICAL,
            "requires_second_confirmation": True,
            "reasons": reasons,
            "summary": f"安全关键变更（需二次签核）：{reasons[0]['message']}",
        }

    # Check TIMING_ONLY
    mod_steps = list(graph_diff.get("modified_steps") or [])
    structural_clean = (
        not (graph_diff.get("added_stations") or [])
        and not (graph_diff.get("removed_stations") or [])
        and not (graph_diff.get("added_steps") or [])
        and not (graph_diff.get("removed_steps") or [])
        and not (graph_diff.get("added_links") or [])
        and not (graph_diff.get("removed_links") or [])
        and not (graph_diff.get("modified_links") or [])
        and (old_cell.get("signals") or {}) == (new_cell.get("signals") or {})
        and (old_cell.get("host") or {}) == (new_cell.get("host") or {})
        and (old_cell.get("safety") or {}) == (new_cell.get("safety") or {})
        and (old_cell.get("safety_inputs") or {}) == (new_cell.get("safety_inputs") or {})
        and (old_cell.get("safety_outputs") or {}) == (new_cell.get("safety_outputs") or {})
        and (old_cell.get("handshakes") or {}) == (new_cell.get("handshakes") or {})
        and all(
            (old_stations.get(sid) or {}).get(part) == (new_stations.get(sid) or {}).get(part)
            for sid in (set(old_stations) | set(new_stations))
            for part in ("ports", "devices", "instance", "vars", "sequences")
        )
    )
    if structural_clean and mod_steps and all(
        str(m.get("field") or "") in TIMING_ONLY_STEP_FIELDS for m in mod_steps
    ):
        fields_touched = sorted({str(m.get("field") or "") for m in mod_steps})
        return {
            "risk_level": RISK_TIMING_ONLY,
            "requires_second_confirmation": False,
            "reasons": [
                {
                    "rule": "timing_params_only",
                    "level": RISK_TIMING_ONLY,
                    "where": ",".join(graph_diff.get("touched_stations") or []),
                    "message": f"仅修改时序/描述字段 ({', '.join(fields_touched)})",
                }
            ],
            "summary": f"仅时序/描述参数变更（{', '.join(fields_touched)}）",
        }

    return {
        "risk_level": RISK_PROCESS_LOGIC,
        "requires_second_confirmation": False,
        "reasons": [
            {
                "rule": "process_logic_change",
                "level": RISK_PROCESS_LOGIC,
                "where": ",".join(graph_diff.get("touched_stations") or []) or "cell.yaml",
                "message": "普通工艺步序或站间协同变更",
            }
        ],
        "summary": "工艺逻辑变更（PROCESS_LOGIC）",
    }


def build_safety_audit_ticket(
    project_id: str,
    proposal_id: str,
    base_hash: str,
    candidate_hash: str,
    risk_assessment: dict[str, Any],
    *,
    confirmed_by: str = "",
    reason: str = "",
) -> dict[str, Any]:
    """Create a tamper-evident safety confirmation audit ticket."""
    core = {
        "ticket_id": uuid.uuid4().hex,
        "project_id": project_id,
        "proposal_id": proposal_id,
        "base_hash": base_hash,
        "candidate_hash": candidate_hash,
        "risk_level": RISK_SAFETY_CRITICAL,
        "reasons": risk_assessment.get("reasons") or [],
        "confirmed_by": (confirmed_by or "").strip() or "operator",
        "reason": (reason or "").strip(),
        "confirmed_at": datetime.now(UTC).isoformat(),
    }
    secret = (get_settings().jwt_secret or "").encode("utf-8")
    payload = json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")
    digest = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return {**core, "digest": digest, "signature_alg": "HMAC-SHA256"}
