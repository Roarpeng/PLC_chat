"""CraftSpec whiteboard data model, defaults, and zero-LLM patch persistence."""
from __future__ import annotations

import copy
import re
import uuid
from typing import Any

VALID_KINDS = frozenset({"check", "actuate", "robot", "interlock", "delay", "fault", "process"})
VALID_ON_FAIL = frozenset({"alarm", "hold", "retry", "skip"})

DEFAULT_INTERLOCKS: tuple[dict[str, str], ...] = (
    {
        "id": "il_pick_place_mutex",
        "label": "取 / 放请求严格互斥（空位禁取、满位禁放）",
        "status": "assumed",
        "category": "mutex",
    },
    {
        "id": "il_dual_feedback",
        "label": "执行件双到位防矛盾与信号防抖（默认 200ms）",
        "status": "assumed",
        "category": "sensor",
    },
    {
        "id": "il_zone_release",
        "label": "共享干涉区许可与关盖/离位后释放",
        "status": "pending",
        "category": "safety",
    },
    {
        "id": "il_host_dedup",
        "label": "上位机重复 TaskNo/ReqId 去重与心跳断线停机",
        "status": "pending",
        "category": "interface",
    },
    {
        "id": "il_power_resume",
        "label": "急停/断电中断后记断点并人工确认（禁盲目回原）",
        "status": "pending",
        "category": "recovery",
    },
    {
        "id": "il_safety_readonly",
        "label": "急停与安全门仅只读接入（AF-05 / AF-16）",
        "status": "confirmed",
        "category": "safety",
    },
)

STANDARD_NODES: tuple[dict[str, Any], ...] = (
    {"id": "std_arrive", "kind": "check", "label": "到位确认", "device_hint": "到位传感器", "condition": "到位=1", "stable_ms": 200, "timeout_ms": 5000, "on_fail": "alarm"},
    {"id": "std_dual_chk", "kind": "check", "label": "双反馈防矛盾检测", "device_hint": "双到位传感器", "condition": "伸出=1且缩回=0", "stable_ms": 200, "timeout_ms": 5000, "on_fail": "alarm"},
    {"id": "std_present", "kind": "check", "label": "在位检测", "device_hint": "在位光电", "condition": "在位=1", "stable_ms": 200, "timeout_ms": 3000, "on_fail": "alarm"},
    {"id": "std_tool_id", "kind": "check", "label": "ToolID 核验", "device_hint": "工具识别", "condition": "ToolID=TaskToolNo", "stable_ms": 150, "timeout_ms": 3000, "on_fail": "alarm"},
    {"id": "std_cyl_ext", "kind": "actuate", "label": "保护气缸伸出", "device_hint": "保护气缸", "condition": "伸出输出=1", "stable_ms": None, "timeout_ms": 5000, "on_fail": "alarm"},
    {"id": "std_cyl_ret", "kind": "actuate", "label": "保护气缸缩回", "device_hint": "保护气缸", "condition": "缩回输出=1", "stable_ms": None, "timeout_ms": 5000, "on_fail": "alarm"},
    {"id": "std_clamp", "kind": "actuate", "label": "快换盘锁紧/松开", "device_hint": "快换盘", "condition": "锁紧确认=1", "stable_ms": 150, "timeout_ms": 3000, "on_fail": "alarm"},
    {"id": "std_robot_move", "kind": "robot", "label": "机器人移动至工位", "device_hint": "KUKA机器人", "condition": "InPos=1", "stable_ms": None, "timeout_ms": 15000, "on_fail": "alarm"},
    {"id": "std_zone_lock", "kind": "interlock", "label": "申请并锁定共享干涉区", "device_hint": "干涉区仲裁", "condition": "ZoneClear=1", "stable_ms": None, "timeout_ms": 10000, "on_fail": "hold"},
    {"id": "std_delay", "kind": "delay", "label": "稳定延时保持", "device_hint": "定时器", "condition": "保持 200ms", "stable_ms": 200, "timeout_ms": 200, "on_fail": "skip"},
    {"id": "std_fault", "kind": "fault", "label": "异常报警并人工复位", "device_hint": "报警管理", "condition": "SS_CC_PP", "stable_ms": None, "timeout_ms": None, "on_fail": "hold"},
)


def classify_step_kind(label: str) -> str:
    if any(k in label for k in ("申请", "释放", "互锁", "许可", "仲裁", "互斥")):
        return "interlock"
    if any(k in label for k in ("延时", "保持", "保压", "停留", "等待时间", "防抖")):
        return "delay"
    if any(k in label for k in ("报警", "复位", "急停", "暂停", "超时", "故障")):
        return "fault"
    if any(k in label for k in ("检测", "是否", "有工具", "无工具", "到位", "确认", "读取", "核验", "识别")):
        return "check"
    if any(k in label for k in ("伸出", "缩回", "锁紧", "松开", "夹紧", "打开", "关闭")):
        return "actuate"
    if any(k in label for k in ("机器人", "移动", "抬起", "安全位", "等待点", "移动人")):
        return "robot"
    return "process"


def default_device_hint(label: str, kind: str) -> str:
    if "保护气缸" in label or "保护盖" in label or "防尘盖" in label:
        return "保护气缸"
    if "快换" in label or "快还" in label or "夹紧" in label or "锁紧" in label or "松开" in label:
        return "快换盘"
    if "工具" in label and ("ID" in label.upper() or "识别" in label or "核验" in label):
        return "工具识别"
    if "在位" in label or "是否有工具" in label:
        return "在位传感器"
    if "到位" in label:
        return "到位传感器"
    if kind == "robot":
        return "KUKA机器人"
    if kind == "interlock":
        return "干涉区仲裁"
    if kind == "fault":
        return "报警管理"
    return ""


def normalize_step(raw: dict[str, Any], fallback_id: str) -> dict[str, Any]:
    """Normalize a single CraftSpec flow node into the canonical rich-yet-light schema."""
    label = str(raw.get("label") or "").strip()[:40]
    kind = str(raw.get("kind") or classify_step_kind(label)).strip().lower()
    if kind not in VALID_KINDS:
        kind = classify_step_kind(label)
    on_fail = str(raw.get("on_fail") or ("skip" if kind == "delay" else "alarm")).strip().lower()
    if on_fail not in VALID_ON_FAIL:
        on_fail = "alarm"

    def _opt_ms(val: Any, default: int | None) -> int | None:
        if val is None or val == "":
            return default
        try:
            n = int(float(val))
            return max(0, min(120000, n))
        except (TypeError, ValueError):
            return default

    default_stable = 200 if kind in {"check", "delay"} else None
    default_timeout = 15000 if kind == "robot" else 5000 if kind in {"check", "actuate", "interlock"} else None
    return {
        "id": str(raw.get("id") or fallback_id)[:32],
        "kind": kind,
        "label": label,
        "device_hint": str(raw.get("device_hint") or default_device_hint(label, kind))[:32],
        "condition": str(raw.get("condition") or "")[:64],
        "stable_ms": _opt_ms(raw.get("stable_ms"), default_stable),
        "timeout_ms": _opt_ms(raw.get("timeout_ms"), default_timeout),
        "on_fail": on_fail,
    }


def stations_from_spec(spec: dict[str, Any]) -> list[dict[str, Any]]:
    wf = spec.get("workflow")
    raw_groups = (wf.get("groups") if isinstance(wf, dict) else None) or spec.get("stations") or []
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_groups, 1):
        if not isinstance(item, dict):
            continue
        instances = item.get("instances") or []
        count = len(instances) if isinstance(instances, list) and instances else 1
        devices: list[Any] = []
        device_texts: list[str] = []
        for d in item.get("devices") or []:
            if isinstance(d, dict):
                did = str(d.get("id") or "").strip()
                drv = str(d.get("driver") or "").strip()
                lbl = str(d.get("label") or did).strip()
                if drv:
                    devices.append({"id": did, "driver": drv, "label": lbl})
                elif lbl:
                    devices.append(lbl)
                if lbl or did:
                    device_texts.append(lbl or did)
            elif str(d).strip():
                devices.append(str(d).strip())
                device_texts.append(str(d).strip())
        out.append({
            "id": str(item.get("id") or f"ST{idx:02d}"),
            "name": str(item.get("name") or f"工位 {idx}"),
            "count": count,
            "role": "robot" if any("机器人" in x or "KUKA" in x.upper() for x in device_texts) else "station",
            "devices": devices[:8],
            "exclusive_note": "",
        })
    return out


def flows_from_workflow(spec: dict[str, Any]) -> list[dict[str, Any]]:
    wf = spec.get("workflow")
    if not isinstance(wf, dict):
        return []
    ops = wf.get("operations") or []
    if not isinstance(ops, list) or not ops:
        return []
    steps = [
        normalize_step(
            {"id": f"wf_s{idx}", "label": str(op.get("label") or op.get("action") or f"步骤 {idx}")},
            f"wf_s{idx}",
        )
        for idx, op in enumerate(ops, 1)
        if isinstance(op, dict)
    ]
    return [{"id": "flow_wf", "title": "当前合成工艺流", "steps": steps}] if steps else []


def compute_flow_hints(flows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compute non-blocking engineering hints between adjacent flow steps."""
    hints: list[dict[str, Any]] = []
    for flow in flows:
        steps = flow.get("steps") or []
        for i in range(len(steps) - 1):
            cur = steps[i]
            nxt = steps[i + 1]
            if cur.get("kind") == "actuate" and nxt.get("kind") == "robot":
                hints.append({
                    "flow_id": flow["id"],
                    "insert_after": i,
                    "message": f"「{cur['label']}」后紧跟机器人动作，建议插入到位确认",
                    "suggested_node": normalize_step(
                        {
                            "id": f"hint_{uuid.uuid4().hex[:6]}",
                            "kind": "check",
                            "label": f"{cur['label']}到位确认",
                            "device_hint": cur.get("device_hint") or "到位传感器",
                            "condition": "到位=1",
                            "stable_ms": 200,
                            "timeout_ms": 5000,
                            "on_fail": "alarm",
                        },
                        f"hint_{i}",
                    ),
                })
            elif cur.get("kind") == "robot" and any(k in nxt.get("label", "") for k in ("锁紧", "松开", "夹紧")):
                hints.append({
                    "flow_id": flow["id"],
                    "insert_after": i,
                    "message": f"「{nxt['label']}」前建议先确认机器人到位许可（防撞）",
                    "suggested_node": normalize_step(
                        {
                            "id": f"hint_{uuid.uuid4().hex[:6]}",
                            "kind": "check",
                            "label": "机器人到位许可确认",
                            "device_hint": "KUKA机器人",
                            "condition": "InPos=1",
                            "stable_ms": 100,
                            "timeout_ms": 5000,
                            "on_fail": "alarm",
                        },
                        f"hint_{i}",
                    ),
                })
    return hints


def apply_craft_draft_patch(spec: dict[str, Any], patch: dict[str, Any], parse_fn: Any) -> dict[str, Any]:
    """Persist direct zero-LLM whiteboard edits cleanly inside spec['craft_draft_override']."""
    updated = copy.deepcopy(spec)
    override = copy.deepcopy(updated.get("craft_draft_override")) if isinstance(updated.get("craft_draft_override"), dict) else {}

    if isinstance(patch.get("stations"), list):
        clean_stations: list[dict[str, Any]] = []
        for idx, item in enumerate(patch["stations"], 1):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            clean_devs: list[Any] = []
            for d in (item.get("devices") or []):
                if isinstance(d, dict):
                    did = str(d.get("id") or "").strip()[:24]
                    drv = str(d.get("driver") or "").strip()[:32]
                    lbl = str(d.get("label") or "").strip()[:40]
                    if did or drv or lbl:
                        clean_devs.append({"id": did, "driver": drv, "label": lbl})
                elif str(d).strip():
                    clean_devs.append(str(d).strip()[:32])
            clean_stations.append({
                "id": str(item.get("id") or f"ST{idx:02d}")[:24],
                "name": name[:40],
                "count": max(1, min(16, int(item.get("count") or 1))),
                "role": str(item.get("role") or "station"),
                "devices": clean_devs[:8],
                "exclusive_note": str(item.get("exclusive_note") or "")[:80],
            })
        override["stations"] = clean_stations

    if isinstance(patch.get("parse_flow_text"), str) and patch["parse_flow_text"].strip():
        parsed = parse_fn(patch["parse_flow_text"])
        if parsed:
            override["flows"] = parsed
    elif isinstance(patch.get("flows"), list):
        clean_flows: list[dict[str, Any]] = []
        for f_idx, flow in enumerate(patch["flows"], 1):
            if not isinstance(flow, dict):
                continue
            steps = [
                normalize_step(step, f"s_{uuid.uuid4().hex[:6]}_{s_idx}")
                for s_idx, step in enumerate(flow.get("steps") or [], 1)
                if isinstance(step, dict) and str(step.get("label") or "").strip()
            ]
            clean_flows.append({
                "id": str(flow.get("id") or f"flow_{f_idx}"),
                "title": str(flow.get("title") or f"流程 {f_idx}")[:24],
                "steps": steps,
            })
        override["flows"] = clean_flows

    if isinstance(patch.get("interlocks"), list):
        clean_il: list[dict[str, str]] = []
        safety_ro_status: str | None = None
        for item in patch["interlocks"]:
            if not isinstance(item, dict) or not str(item.get("label") or "").strip():
                continue
            status = str(item.get("status") or "pending")
            if status not in {"pending", "assumed", "confirmed"}:
                status = "pending"
            il_id = str(item.get("id") or f"il_{uuid.uuid4().hex[:6]}")
            if il_id == "il_safety_readonly":
                safety_ro_status = status
            clean_il.append({
                "id": il_id,
                "label": str(item["label"]).strip()[:80],
                "status": status,
                "category": str(item.get("category") or "custom"),
            })
        override["interlocks"] = clean_il
        if safety_ro_status is not None:
            safety_ov = dict(override.get("safety") or {})
            safety_ov["estop_readonly"] = safety_ro_status in {"confirmed", "assumed"}
            override["safety"] = safety_ov

    if isinstance(patch.get("safety"), dict):
        safety_ov = dict(override.get("safety") or {})
        ps = patch["safety"]
        if ps.get("fault_reaction") in {"stop", "hold", "abort"}:
            safety_ov["fault_reaction"] = ps["fault_reaction"]
            safety_ov["fault_reaction_confirmed"] = True
            updated.setdefault("safety", {})["fault_reaction"] = ps["fault_reaction"]
        if ps.get("recovery_mode") in {"review_reset", "auto_home", "resume_step"}:
            safety_ov["recovery_mode"] = ps["recovery_mode"]
        if isinstance(ps.get("debounce_ms"), (int, float)):
            safety_ov["debounce_ms"] = max(0, min(5000, int(ps["debounce_ms"])))
        if isinstance(ps.get("default_timeout_ms"), (int, float)):
            safety_ov["default_timeout_ms"] = max(200, min(120000, int(ps["default_timeout_ms"])))
        if "estop_readonly" in ps and isinstance(ps["estop_readonly"], bool):
            safety_ov["estop_readonly"] = ps["estop_readonly"]
            if isinstance(override.get("interlocks"), list):
                for item in override["interlocks"]:
                    if isinstance(item, dict) and item.get("id") == "il_safety_readonly":
                        item["status"] = "confirmed" if ps["estop_readonly"] else "pending"
        elif "estop_readonly" not in safety_ov:
            safety_ov["estop_readonly"] = True
        override["safety"] = safety_ov

    updated["craft_draft_override"] = override
    return updated


def sanitize_cell_name(project_name: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_]+", "_", project_name or "openControl_Cell").strip("_") or "openControl_Cell"
    return safe if safe[0].isalpha() else f"Cell_{safe}"
