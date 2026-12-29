"""True semantic CraftSpec whiteboard -> AF V3.0 YAML compiler.

Consumes every meaningful whiteboard control:
- Shared StationType + instances (e.g. T01 -> ST01, ST02 share one step program!)
- Distinct station device mapping from station.devices and step.device_hint
- Interlocks (pick/place mutex + ReadySen empty/full guard, dual-feedback debounce & mismatch guard,
  real ST00 ZoneOwner arbitration + Zone_Req/Zone_Grant ports/links, single+multi-station Host TaskNo dedup,
  BreakStep per-step checkpoint & recovery_mode review_reset/auto_home/resume_step, toggleable read-only safety)
- Node properties (kind, condition AF expr / ToolID=TaskToolNo, device_hint, stable_ms, timeout_ms, on_fail=alarm/hold/retry/skip)
- Real AF drivers: robot_job, process_device, actuator_2pos, digital_sensor, tool_id_pins, analog_in, etc.
"""
from __future__ import annotations

import re
from typing import Any

import yaml

from gateway.app.services.plc.synthesizer_catalog import (
    _DEVICE_PATTERNS,
    _HOME_ACTION,
    _device_ascii_hint,
    _safe_ident,
    default_registry_text,
    load_driver_catalog,
)
from plc_engine.af.station import expr as af_expr
from plc_engine.af.station.schema_models import _ALARM_TYPES, _HOST_TYPES

from .model import normalize_step, sanitize_cell_name

_NEGATIVE_CHECK_RE = re.compile(
    r"(?:=0|在位\s*=\s*0|到位\s*=\s*0|无工具|空位|未到位|不满足|断开|\bNOT\b|\bFALSE\b)",
    re.IGNORECASE,
)

_GENERIC_HINTS = frozenset({"", "定时器", "报警管理", "干涉区仲裁"})


def _interlock_entry(draft: dict[str, Any], il_id: str) -> dict[str, Any] | None:
    for item in draft.get("interlocks") or []:
        if isinstance(item, dict) and item.get("id") == il_id:
            return item
    return None


def _interlock_active(draft: dict[str, Any], il_id: str) -> bool:
    item = _interlock_entry(draft, il_id)
    if item is None:
        return False
    return item.get("status") in {"confirmed", "assumed"}


def _safety_readonly_active(draft: dict[str, Any], safety: dict[str, Any]) -> bool:
    entry = _interlock_entry(draft, "il_safety_readonly")
    if entry is not None:
        if safety.get("estop_readonly") is False:
            return False
        return entry.get("status") in {"confirmed", "assumed"}
    return bool(safety.get("estop_readonly", True))


def _infer_station_role_kind(item: dict[str, Any]) -> str:
    dev_strs = [
        (d.get("label") or d.get("id") or "") if isinstance(d, dict) else str(d)
        for d in (item.get("devices") or [])
    ]
    text = f"{item.get('id', '')} {item.get('name', '')} {' '.join(dev_strs)}".upper()
    if item.get("role") == "robot" or "KUKA" in text or "机器人" in text:
        return "robot"
    if any(k in text for k in ("测试作业", "作业设备", "拧紧机", "视觉设备", "JOB_DEV")) or any(
        isinstance(d, dict) and d.get("driver") == "process_device" for d in (item.get("devices") or [])
    ):
        return "job_device"
    return "rest_or_station"


def _expand_station_groups(draft: dict[str, Any]) -> list[dict[str, Any]]:
    """Group instances by station entry so count>1 compiles as ONE shared AF station type."""
    raw_stations = [s for s in (draft.get("stations") or []) if isinstance(s, dict) and s.get("name")]
    if not raw_stations:
        return [{
            "type_id": "ST01",
            "base_name": "主工位",
            "role_kind": "rest_or_station",
            "raw_devices": [],
            "devices_text": "",
            "instances": [{"id": "ST01", "number": 1, "name": "主工位"}],
        }]
    groups: list[dict[str, Any]] = []
    seq = 1
    type_seq = 1
    for item in raw_stations:
        cnt = max(1, min(16, int(item.get("count") or 1)))
        base_name = str(item["name"]).strip()
        role_kind = _infer_station_role_kind(item)
        instances: list[dict[str, Any]] = []
        for idx in range(1, cnt + 1):
            sid = f"ST{seq:02d}"
            inst_name = f"{base_name} {idx}" if cnt > 1 else base_name
            instances.append({"id": sid, "number": seq, "name": inst_name})
            seq += 1
        type_id = f"T{type_seq:02d}" if cnt > 1 else instances[0]["id"]
        if cnt > 1:
            type_seq += 1
        raw_devs = list(item.get("devices") or [])
        dev_texts = [
            (d.get("label") or d.get("id") or "") if isinstance(d, dict) else str(d)
            for d in raw_devs
        ]
        groups.append({
            "type_id": type_id,
            "base_name": base_name,
            "role_kind": role_kind,
            "raw_devices": raw_devs,
            "devices_text": " ".join(dev_texts),
            "instances": instances,
        })
    return groups


def _match_rule_for_text(text: str) -> dict[str, Any] | None:
    lower = text.lower()
    for rule in _DEVICE_PATTERNS:
        for kw in rule["keywords"]:
            if (kw.isascii() and kw in lower) or (not kw.isascii() and kw in text):
                return rule
    return None


def _default_pin_defs_for_driver(driver: str, role_kind: str = "rest_or_station") -> list[tuple[str, str, str, str, str, str]]:
    if driver == "actuator_2pos":
        if role_kind == "robot":
            return [
                ("i_bAtA", "ClampAtA", "I", "快换盘", "夹紧到位", "Bool"),
                ("i_bAtB", "ClampAtB", "I", "快换盘", "松开到位", "Bool"),
                ("o_qA", "ClampA", "Q", "快换盘", "夹紧输出", "Bool"),
                ("o_qB", "ClampB", "Q", "快换盘", "松开输出", "Bool"),
            ]
        return [
            ("i_bAtA", "AtA", "I", "气缸", "伸出到位", "Bool"),
            ("i_bAtB", "AtB", "I", "气缸", "缩回到位", "Bool"),
            ("o_qA", "CmdA", "Q", "气缸", "伸出输出", "Bool"),
            ("o_qB", "CmdB", "Q", "气缸", "缩回输出", "Bool"),
        ]
    rule = next((r for r in _DEVICE_PATTERNS if r["driver"] == driver), None)
    if rule is None:
        return []
    return [
        (s["pin"], s["suffix"], s["dir"], rule["component"], s["desc"], s["type"])
        for s in (rule.get("signals") or [])
    ]


def _try_compile_af_expr(
    cond_text: str,
    devices: dict[str, dict[str, Any]],
    station_vars: dict[str, str],
    ports: dict[str, Any],
    registry_drivers: dict[str, Any],
) -> str | None:
    """Return cond_text if it is already a valid AF expression referencing declared entities, else None."""
    clean = re.split(r"[（(]否则", cond_text or "")[0].strip()
    if not clean:
        return None
    try:
        ast = af_expr.parse(clean)
    except af_expr.ExprError:
        return None
    for name, _idx, member in af_expr.iter_refs(ast):
        if name == "Host":
            if member not in _HOST_TYPES:
                return None
        elif name == "Alarm":
            if member not in _ALARM_TYPES:
                return None
        elif name == "Port":
            if member not in ports:
                return None
        elif name in {"Step", "StepState"}:
            if member is not None:
                return None
        elif name in station_vars:
            if member is not None:
                return None
        elif name in devices:
            drv = devices[name]["driver"]
            statuses = (registry_drivers.get(drv) or {}).get("status") or {}
            if not member or member not in statuses:
                return None
        else:
            return None
    return clean


def _resolve_step_device_plan(
    group: dict[str, Any],
    steps_source: list[dict[str, Any]],
    *,
    dual_fb_on: bool,
    default_timeout: int,
    debounce_ms: int,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Build distinct station device specs from group.raw_devices and step device_hints."""
    role_kind = group["role_kind"]
    planned: list[dict[str, Any]] = []
    used_ids: set[str] = set()
    step_dev_map: dict[int, str] = {}

    def _add_dev(
        pref_id: str,
        driver: str,
        label: str,
        comp: str,
        *,
        params: dict[str, Any] | None = None,
        db_io: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        dev_id = _safe_ident(pref_id, pref_id or "Dev", used_ids)
        rule = next((r for r in _DEVICE_PATTERNS if r["driver"] == driver), None)
        eff_params = dict((rule or {}).get("default_params") or {})
        if driver == "digital_sensor":
            eff_params.setdefault("i_tOnDelay", f"T#{debounce_ms}ms")
            eff_params.setdefault("i_tOffDelay", f"T#{debounce_ms}ms")
        elif driver == "actuator_2pos":
            eff_params["i_bSingleFeedback"] = not dual_fb_on
            eff_params["i_tTimeout"] = f"T#{default_timeout}ms"
        elif driver == "process_device":
            eff_params["i_tTimeout"] = f"T#{max(default_timeout, 10000)}ms"
        elif driver == "robot_job":
            eff_params["i_tMaxMoveTime"] = "T#90s"
            eff_params["i_tHeartbeatTimeout"] = "T#3s"
        if params:
            eff_params.update(params)
        item = {
            "id": dev_id,
            "driver": driver,
            "label": label,
            "component": comp,
            "pin_defs": _default_pin_defs_for_driver(driver, role_kind),
            "params": eff_params,
            "db_io": db_io or ((rule or {}).get("db_io") if driver == "robot_job" else None),
        }
        planned.append(item)
        return item

    # 1. Primary role device defaults so robot/job_device contracts always stay intact
    if role_kind == "robot":
        _add_dev("Robot", "robot_job", "KUKA 机器人", "机器人")
        _add_dev("ClampCyl", "actuator_2pos", "末端快换盘", "快换盘")
    elif role_kind == "job_device":
        _add_dev("JobDev", "process_device", group["base_name"], "测试设备")

    # 2. Explicit devices declared on station (dict or string)
    for raw_dev in group.get("raw_devices") or []:
        if isinstance(raw_dev, dict):
            drv = str(raw_dev.get("driver") or "").strip()
            lbl = str(raw_dev.get("label") or raw_dev.get("id") or "").strip()
            did = str(raw_dev.get("id") or "").strip()
            if not drv:
                rule = _match_rule_for_text(lbl)
                drv = rule["driver"] if rule else "digital_sensor"
            if drv == "robot_job" and any(d["driver"] == "robot_job" for d in planned):
                continue
            if drv == "process_device" and role_kind == "job_device" and any(d["driver"] == "process_device" for d in planned):
                continue
            if drv == "actuator_2pos" and role_kind == "robot" and any(d["id"] == "ClampCyl" for d in planned) and any(
                k in lbl for k in ("快换", "夹紧", "夹爪")
            ):
                continue
            rule = next((r for r in _DEVICE_PATTERNS if r["driver"] == drv), None)
            comp = (rule or {}).get("component") or lbl or drv
            pref = did or _device_ascii_hint(lbl, (rule or {}).get("default_id") or "Dev")
            _add_dev(pref, drv, lbl or did or drv, comp)
        else:
            txt = str(raw_dev).strip()
            if not txt:
                continue
            rule = _match_rule_for_text(txt)
            if rule is None:
                continue
            drv = rule["driver"]
            if drv == "robot_job" and any(d["driver"] == "robot_job" for d in planned):
                continue
            if drv == "process_device" and role_kind == "job_device" and any(d["driver"] == "process_device" for d in planned):
                continue
            if drv == "actuator_2pos" and role_kind == "robot" and any(d["id"] == "ClampCyl" for d in planned) and any(
                k in txt for k in ("快换", "夹紧", "夹爪")
            ):
                continue
            if drv == "actuator_2pos" and not any(d["driver"] == "actuator_2pos" for d in planned) and "保护" in txt:
                _add_dev("CoverCyl", "actuator_2pos", txt, "保护气缸")
            else:
                pref = _device_ascii_hint(txt, rule["default_id"])
                _add_dev(pref, drv, txt, rule["component"])

    # 3. Map each step's device_hint to an existing device OR instantiate a distinct device
    def _find_matching(hint: str, label: str, kind: str, cond: str) -> dict[str, Any] | None:
        hint_clean = hint.strip()
        if hint_clean in _GENERIC_HINTS:
            hint_clean = ""
        # ToolID check -> tool_id_pins
        if kind == "check" and (
            any(k in f"{hint_clean} {label} {cond}".upper() for k in ("TOOLID", "TOOLNO"))
            or any(k in label for k in ("识别", "核验"))
        ):
            existing = next((d for d in planned if d["driver"] == "tool_id_pins"), None)
            return existing or _add_dev("ToolId", "tool_id_pins", "工具 ID 识别", "工具识别")

        if kind == "robot":
            existing_rb = next((d for d in planned if d["driver"] == "robot_job"), None)
            if existing_rb is not None:
                return existing_rb
            existing_rp = next((d for d in planned if d["id"] == "RobotPermit"), None)
            return existing_rp or _add_dev("RobotPermit", "digital_sensor", "机器人到位/许可", "机器人")

        if kind == "process":
            existing_pd = next((d for d in planned if d["driver"] == "process_device"), None)
            if existing_pd is not None:
                return existing_pd

        if kind == "actuate":
            if hint_clean:
                exact = next((d for d in planned if d["driver"] in {"actuator_2pos", "valve_1sol", "dock"} and (d["id"] == hint_clean or d["label"] == hint_clean)), None)
                if exact is not None:
                    return exact
                # Distinct named cylinder/valve (e.g. "快换盘" vs "保护气缸", "夹紧气缸" vs "顶升气缸")
                for d in planned:
                    if d["driver"] in {"actuator_2pos", "valve_1sol", "dock"}:
                        if (hint_clean in d["label"] or d["label"] in hint_clean) or (
                            hint_clean in {"保护气缸", "保护盖"} and d["id"] == "CoverCyl"
                        ) or ("快换" in hint_clean and d["id"] == "ClampCyl"):
                            return d
                rule = _match_rule_for_text(hint_clean)
                drv = rule["driver"] if rule and rule["driver"] in {"actuator_2pos", "valve_1sol", "dock"} else "actuator_2pos"
                pref = "CoverCyl" if "保护" in hint_clean and "CoverCyl" not in used_ids else (
                    "ClampCyl" if "快换" in hint_clean and "ClampCyl" not in used_ids else _device_ascii_hint(hint_clean, "Cyl")
                )
                comp = "保护气缸" if "保护" in hint_clean else ("快换盘" if "快换" in hint_clean else "气缸执行器")
                return _add_dev(pref, drv, hint_clean, comp)
            existing_act = next((d for d in planned if d["driver"] in {"actuator_2pos", "valve_1sol", "dock"}), None)
            if existing_act is not None:
                return existing_act
            pref = "ClampCyl" if role_kind == "robot" else "CoverCyl"
            return _add_dev(pref, "actuator_2pos", "保护/执行气缸", "保护气缸")

        if kind == "check":
            if "双反馈" in hint_clean or "伸出=1" in cond or "缩回=0" in cond:
                existing_act = next((d for d in planned if d["driver"] == "actuator_2pos"), None)
                if existing_act is not None:
                    return existing_act
            if hint_clean:
                exact = next((d for d in planned if d["id"] == hint_clean or d["label"] == hint_clean), None)
                if exact is not None:
                    return exact
                # Reuse single generic sensor only if the hint itself is generic
                is_generic_sensor = hint_clean in {"到位传感器", "在位传感器", "传感器", "双到位传感器"}
                for d in planned:
                    if d["driver"] == "digital_sensor" and d["id"] != "RobotPermit":
                        if is_generic_sensor or hint_clean in d["label"] or d["label"] in hint_clean:
                            return d
                pref = "ReadySen" if is_generic_sensor and "ReadySen" not in used_ids else _device_ascii_hint(hint_clean, "Sen")
                return _add_dev(pref, "digital_sensor", hint_clean, "传感器")
            existing_sen = next((d for d in planned if d["driver"] == "digital_sensor" and d["id"] != "RobotPermit"), None)
            if existing_sen is not None:
                return existing_sen
            return _add_dev("ReadySen", "digital_sensor", "在位/到位传感器", "传感器")
        return None

    for idx, node in enumerate(steps_source):
        hint = str(node.get("device_hint") or "").strip()
        label = str(node.get("label") or "").strip()
        kind = str(node.get("kind") or "process")
        cond = str(node.get("condition") or "").strip()
        matched = _find_matching(hint, label, kind, cond)
        if matched is not None:
            step_dev_map[idx] = matched["id"]

    # Ensure standard baseline devices when rest_or_station has no explicit steps
    if role_kind == "rest_or_station" and not steps_source:
        if not any(d["driver"] == "digital_sensor" and d["id"] != "RobotPermit" for d in planned):
            _add_dev("ReadySen", "digital_sensor", "在位/到位传感器", "传感器")
        if not any(d["driver"] == "actuator_2pos" for d in planned):
            _add_dev("CoverCyl", "actuator_2pos", "保护/执行气缸", "保护气缸")
        if not any(d["id"] == "RobotPermit" for d in planned):
            _add_dev("RobotPermit", "digital_sensor", "机器人到位/许可", "机器人")

    # Analog / tool_id checks from group.devices_text
    dev_text = group.get("devices_text") or ""
    if any(k in dev_text.upper() for k in ("TOOLID", "识别", "ID")) and not any(d["driver"] == "tool_id_pins" for d in planned):
        _add_dev("ToolId", "tool_id_pins", "工具 ID 识别", "工具识别")
    if any(k in dev_text for k in ("模拟量", "电压", "电流", "扭矩", "压力")) and not any(d["driver"] == "analog_in" for d in planned):
        _add_dev("ProcessAnalog", "analog_in", "工艺模拟量采集", "测试设备" if role_kind == "job_device" else "模拟量传感器")

    return planned, step_dev_map


def _build_node_steps(
    use_steps: list[dict[str, Any]],
    *,
    is_multi: bool,
    fault_reaction: str,
    default_timeout: int,
    debounce_ms: int,
    devices: dict[str, dict[str, Any]],
    station_vars: dict[str, str],
    ports: dict[str, Any],
    registry_drivers: dict[str, Any],
    step_dev_map: dict[int, str],
    zone_release_on: bool,
    resume_on: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], bool]:
    """Compile CraftSpec flow nodes into AF steps + extra retry steps."""
    body_steps: list[dict[str, Any]] = []
    extra_steps: list[dict[str, Any]] = []
    used_zone_interlock = False

    def _alarm_doc(comp: str, prob: str, *, explicit_goto: bool = False) -> dict[str, Any]:
        doc: dict[str, Any] = {"component": comp, "problem": prob}
        if not explicit_goto and fault_reaction == "hold":
            doc["reaction"] = "hold"
        elif not explicit_goto and fault_reaction == "stop":
            doc["reaction"] = "stop"
        return doc

    def _first_dev(drv: str, fallback: str = "") -> str:
        for did, d in devices.items():
            if d["driver"] == drv:
                return did
        return fallback

    for idx, node in enumerate(use_steps):
        step_no = (idx + 1) * 10
        next_no = (idx + 2) * 10 if idx + 1 < len(use_steps) else (len(use_steps) + 1) * 10 if is_multi else 0
        kind = node.get("kind", "process")
        label = str(node.get("display_name") or node["label"])[:48]
        raw_label = str(node["label"])
        t_ms = int(node.get("timeout_ms") or default_timeout)
        stable_ms = int(node["stable_ms"]) if node.get("stable_ms") is not None else debounce_ms
        on_fail = str(node.get("on_fail") or "alarm")
        cond_raw = str(node.get("condition") or "").strip()
        expected_cond = re.split(r"[（(]否则", cond_raw)[0].strip()
        target_dev = step_dev_map.get(idx, "")
        req_text = " | ".join(
            part for part in (
                str(node.get("device_hint") or "").strip(),
                cond_raw,
            ) if part
        )

        entry: dict[str, Any] = {"step": step_no, "name": label}
        if req_text:
            entry["requirement"] = req_text[:120]

        def _attach_timeout(comp: str, prob: str) -> None:
            if on_fail == "skip":
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = {"alarm": _alarm_doc(comp, prob, explicit_goto=True), "goto": next_no}
            elif on_fail == "retry":
                retry_step_no = step_no + 5
                var_name = f"RetryCnt_{step_no}"
                station_vars[var_name] = "Int"
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = {"alarm": _alarm_doc(comp, prob, explicit_goto=True), "goto": retry_step_no}
                extra_steps.append({
                    "step": retry_step_no,
                    "name": f"{label[:24]}重试判定",
                    "do": [{"set": var_name, "value": f"{var_name} + 1"}],
                    "when": [
                        {"if": f"{var_name} < 3", "goto": step_no},
                        {"if": f"{var_name} >= 3", "alarm": _alarm_doc(comp, prob)},
                    ],
                })
            elif on_fail == "hold" and fault_reaction == "stop":
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = {"alarm": _alarm_doc(comp, prob, explicit_goto=True), "goto": 900}
            elif on_fail == "hold":
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = {"alarm": {"component": comp, "problem": prob, "reaction": "hold"}}
            else:
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = {"alarm": _alarm_doc(comp, prob)}

        af_cond = _try_compile_af_expr(expected_cond, devices, station_vars, ports, registry_drivers)

        if kind == "actuate":
            cyl_id = target_dev or _first_dev("actuator_2pos", "CoverCyl")
            cyl_drv = (devices.get(cyl_id) or {}).get("driver", "actuator_2pos")
            has_extend = any(k in raw_label for k in ("伸出", "打开", "夹紧", "锁紧"))
            has_retract = any(k in raw_label for k in ("缩回", "关闭", "松开", "复位"))
            cond_retract = any(k in expected_cond for k in ("缩回=1", "松开=1", "关闭=1")) and not any(
                k in expected_cond for k in ("伸出=1", "锁紧=1", "夹紧=1")
            )
            is_retract = (has_retract and not has_extend) or cond_retract
            if cyl_drv == "valve_1sol":
                entry["do"] = [{"call": f"{cyl_id}.Home" if is_retract else f"{cyl_id}.Work"}]
                entry["wait"] = af_cond or (f"{cyl_id}.AtHome" if is_retract else f"{cyl_id}.AtWork")
            elif cyl_drv == "dock":
                entry["do"] = [{"call": f"{cyl_id}.Close" if is_retract else f"{cyl_id}.Open"}]
                entry["wait"] = af_cond or (f"{cyl_id}.Closed" if is_retract else f"{cyl_id}.Opened")
            else:
                entry["do"] = [{"call": f"{cyl_id}.B" if is_retract else f"{cyl_id}.A"}]
                entry["wait"] = af_cond or (f"{cyl_id}.AtB" if is_retract else f"{cyl_id}.AtA")
            if stable_ms > 0:
                entry["stable_ms"] = stable_ms
            comp_label = "快换盘" if "Clamp" in cyl_id or "快换" in raw_label else "保护气缸"
            _attach_timeout(comp_label, "动作超时")

        elif kind == "check":
            sen_id = target_dev or _first_dev("digital_sensor", "ReadySen")
            if re.search(r"ToolId\s*=\s*(?:Host\.)?Task?ToolNo|ToolID\s*=\s*TaskToolNo", expected_cond, re.IGNORECASE) or (
                "ToolId" in devices and any(k in raw_label.upper() for k in ("TOOLID", "识别", "核验"))
            ):
                entry["wait"] = "ToolId.Valid AND ToolId.ToolNo = Host.ToolNo"
            elif af_cond:
                entry["wait"] = af_cond
            elif "伸出=1" in expected_cond and "缩回=0" in expected_cond and sen_id in devices and devices[sen_id]["driver"] == "actuator_2pos":
                entry["wait"] = f"{sen_id}.AtA AND NOT {sen_id}.AtB"
            elif sen_id in devices and devices[sen_id]["driver"] == "actuator_2pos":
                entry["wait"] = f"{sen_id}.AtB" if _NEGATIVE_CHECK_RE.search(f"{expected_cond} {raw_label}") else f"{sen_id}.AtA"
            elif _NEGATIVE_CHECK_RE.search(f"{expected_cond} {raw_label}"):
                entry["wait"] = f"NOT {sen_id}.Active"
            else:
                entry["wait"] = f"{sen_id}.Active"
            if stable_ms > 0:
                entry["stable_ms"] = stable_ms
            _attach_timeout("传感器", "条件不满足")

        elif kind == "robot":
            rb_id = target_dev if target_dev in devices and devices[target_dev]["driver"] == "robot_job" else _first_dev("robot_job")
            if rb_id:
                entry["do"] = [{"call": f"{rb_id}.RunJob", "args": [1, 1]}]
                entry["wait"] = af_cond or f"{rb_id}.Done"
            else:
                rp_id = target_dev or ("RobotPermit" if "RobotPermit" in devices else _first_dev("digital_sensor", "ReadySen"))
                entry["wait"] = af_cond or f"{rp_id}.Active"
            _attach_timeout("机器人", "动作超时")

        elif kind == "delay":
            entry["after"] = f"T#{max(100, stable_ms or t_ms or 200)}ms"

        elif kind == "fault":
            fault_cond = af_cond or "NOT StepOk"
            if af_cond is None:
                entry["do"] = [{"set": "StepOk", "value": False}]
                entry["wait"] = "StepOk"
            else:
                entry["wait"] = f"NOT ({af_cond})"
            if on_fail == "skip":
                entry["when"] = [{"if": fault_cond, "goto": next_no}]
            elif on_fail == "retry":
                retry_step_no = step_no + 5
                var_name = f"RetryCnt_{step_no}"
                station_vars[var_name] = "Int"
                entry["when"] = [{"if": fault_cond, "goto": retry_step_no}]
                extra_steps.append({
                    "step": retry_step_no,
                    "name": f"{label[:24]}重试判定",
                    "do": [{"set": var_name, "value": f"{var_name} + 1"}],
                    "when": [
                        {"if": f"{var_name} < 3", "goto": step_no},
                        {"if": f"{var_name} >= 3", "alarm": _alarm_doc("工位", "条件不满足")},
                    ],
                })
            elif on_fail == "hold" and fault_reaction == "stop":
                entry["when"] = [{"if": fault_cond, "alarm": _alarm_doc("工位", "条件不满足", explicit_goto=True), "goto": 900}]
            elif on_fail == "hold":
                entry["when"] = [{"if": fault_cond, "alarm": {"component": "工位", "problem": "条件不满足", "reaction": "hold"}}]
            else:
                entry["when"] = [{"if": fault_cond, "alarm": _alarm_doc("工位", "条件不满足")}]

        elif kind == "interlock":
            if is_multi and zone_release_on:
                used_zone_interlock = True
                entry["do"] = [{"set": "Port.Zone_Req", "value": True}]
                entry["wait"] = "Port.Zone_Grant"
            else:
                station_vars["ZoneLocked"] = "Bool"
                entry["do"] = [{"set": "ZoneLocked", "value": True}]
                entry["wait"] = af_cond or "ZoneLocked"
            _attach_timeout("工位", "条件不满足")

        else:
            # kind == "process" (or fallback)
            pd_id = target_dev if target_dev in devices and devices[target_dev]["driver"] == "process_device" else _first_dev("process_device")
            if pd_id:
                entry["do"] = [{"call": f"{pd_id}.Start", "args": [1]}]
                entry["wait"] = af_cond or f"{pd_id}.Done"
                entry["when"] = [{"if": f"{pd_id}.Ng", "alarm": _alarm_doc("测试设备", "识别不符")}]
                _attach_timeout("测试设备", "动作超时")
            else:
                entry["after"] = f"T#{max(100, stable_ms or 200)}ms"

        if resume_on and not entry.get("call"):
            entry.setdefault("do", []).append({"set": "BreakStep", "value": step_no})

        entry["next"] = next_no
        body_steps.append(entry)

    return body_steps, extra_steps, used_zone_interlock


def _build_group_yaml(
    group: dict[str, Any],
    steps_source: list[dict[str, Any]],
    *,
    is_multi: bool,
    fault_reaction: str,
    recovery_mode: str,
    default_timeout: int,
    debounce_ms: int,
    mutex_on: bool,
    dual_fb_on: bool,
    zone_release_on: bool,
    host_dedup_on: bool,
    resume_on: bool,
    signals: dict[str, dict[str, Any]],
    registry_drivers: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    instances = group["instances"]
    is_shared_type = len(instances) > 1
    role_kind = group["role_kind"]

    def _inst_sig(inst: dict[str, Any], suffix: str, direction: str, comp: str, label: str, sig_type: str = "Bool") -> str:
        name = f"{inst['id']}_{suffix}"
        entry: dict[str, Any] = {
            "dir": direction,
            "station": inst["number"],
            "component": comp,
            "label": f"{inst['name']}{label}",
        }
        if sig_type != "Bool":
            entry["type"] = sig_type
        if direction == "Q":
            entry["owner_station"] = inst["id"]
        signals[name] = entry
        return name

    planned_devs, step_dev_map = _resolve_step_device_plan(
        group,
        steps_source,
        dual_fb_on=dual_fb_on,
        default_timeout=default_timeout,
        debounce_ms=debounce_ms,
    )

    devices: dict[str, dict[str, Any]] = {}
    inst_io_overrides: dict[str, dict[str, dict[str, str]]] = {inst["id"]: {} for inst in instances}
    guards: list[dict[str, Any]] = []
    station_vars: dict[str, str] = {"StepOk": "Bool"}
    if resume_on:
        station_vars["BreakStep"] = "Int"
        station_vars["BreakSeg"] = "Int"
        station_vars["HandTool"] = "Int"
    if not is_multi and host_dedup_on:
        station_vars["LastTaskNo"] = "DInt"

    for dev in planned_devs:
        dev_id = dev["id"]
        doc: dict[str, Any] = {"driver": dev["driver"], "label": dev["label"]}
        if dev.get("db_io"):
            if is_shared_type:
                for inst in instances:
                    inst_io_overrides[inst["id"]][dev_id] = {
                        pin: re.sub(
                            r"^@DB_([A-Za-z0-9_]+)\.",
                            lambda m, n=inst["number"]: f"@DB_{m.group(1)}{n}.",
                            str(ref),
                        )
                        for pin, ref in dev["db_io"].items()
                    }
            else:
                doc["io"] = dict(dev["db_io"])
        else:
            all_maps: list[dict[str, str]] = []
            for inst in instances:
                io_map: dict[str, str] = {}
                for pin, suffix, direction, comp, sig_label, sig_type in dev["pin_defs"]:
                    io_map[pin] = _inst_sig(inst, f"{dev_id}_{suffix}", direction, comp, sig_label, sig_type)
                all_maps.append(io_map)
                inst_io_overrides[inst["id"]][dev_id] = io_map
            if all_maps:
                doc["io"] = all_maps[0]
        if dev.get("params"):
            doc["params"] = dev["params"]
        devices[dev_id] = doc

        if dev["driver"] == "robot_job":
            guards.extend([
                {"if": f"{dev_id}.HeartbeatLost", "alarm": {"component": "机器人", "problem": "通信丢失"}},
                {"if": f"{dev_id}.Fault", "alarm": {"component": "机器人", "problem": "外部故障", "extra": f"{dev_id}.ErrorCode"}},
            ])
        elif dual_fb_on and dev["driver"] == "actuator_2pos":
            comp = "快换盘" if "Clamp" in dev_id else "保护气缸"
            guards.append({"if": f"{dev_id}.Impossible", "alarm": {"component": comp, "problem": "状态不一致"}})

    ports: dict[str, dict[str, str]] = {}
    if is_multi:
        ports["Run_Req"] = {"direction": "in", "type": "Bool"}
        ports["Run_Done"] = {"direction": "out", "type": "Bool"}
        if zone_release_on:
            ports["Zone_Req"] = {"direction": "out", "type": "Bool", "category": "interlock"}
            ports["Zone_Grant"] = {"direction": "in", "type": "Bool", "category": "interlock"}

    effective_steps = list(steps_source)
    if not effective_steps and role_kind == "rest_or_station":
        effective_steps = [
            {"kind": "check", "label": "检测在位", "display_name": "检测在位", "stable_ms": debounce_ms, "timeout_ms": default_timeout},
            {"kind": "actuate", "label": "保护气缸伸出", "display_name": "保护气缸伸出", "timeout_ms": default_timeout},
            {"kind": "actuate", "label": "保护气缸缩回", "display_name": "保护气缸缩回", "timeout_ms": default_timeout},
        ]
    elif not effective_steps and role_kind == "robot":
        effective_steps = [
            {"kind": "robot", "label": "机器人执行作业", "display_name": "机器人执行作业", "timeout_ms": max(default_timeout, 10000)},
            {"kind": "actuate", "label": "快换盘锁紧", "display_name": "快换盘锁紧", "device_hint": "快换盘", "timeout_ms": default_timeout},
            {"kind": "actuate", "label": "快换盘松开", "display_name": "快换盘松开", "device_hint": "快换盘", "timeout_ms": default_timeout},
        ]
    elif not effective_steps and role_kind == "job_device":
        effective_steps = [
            {"kind": "process", "label": "启动测试作业", "display_name": "启动测试作业", "timeout_ms": max(default_timeout, 10000)},
        ]

    # Re-resolve step_dev_map if default steps were synthesized
    if not steps_source and effective_steps:
        _, step_dev_map = _resolve_step_device_plan(
            group,
            effective_steps,
            dual_fb_on=dual_fb_on,
            default_timeout=default_timeout,
            debounce_ms=debounce_ms,
        )

    body_steps, extra_steps, used_zone_interlock = _build_node_steps(
        effective_steps,
        is_multi=is_multi,
        fault_reaction=fault_reaction,
        default_timeout=default_timeout,
        debounce_ms=debounce_ms,
        devices=devices,
        station_vars=station_vars,
        ports=ports,
        registry_drivers=registry_drivers,
        step_dev_map=step_dev_map,
        zone_release_on=zone_release_on,
        resume_on=resume_on,
    )

    if is_multi and zone_release_on and not used_zone_interlock and body_steps:
        # Inject an explicit Zone_Req / Zone_Grant acquisition step before step 10
        body_steps.insert(
            0,
            {
                "step": 5,
                "name": "申请共享干涉区许可",
                "do": [{"set": "Port.Zone_Req", "value": True}],
                "wait": "Port.Zone_Grant",
                "timeout_ms": max(default_timeout, 10000),
                "on_timeout": {"alarm": {"component": "工位", "problem": "条件不满足"}},
                "next": body_steps[0]["step"],
            },
        )
        used_zone_interlock = True

    first_exec_step = body_steps[0]["step"] if body_steps else 10
    last_done_step = (len(effective_steps) + 1) * 10
    start_cond = "Port.Run_Req" if is_multi else "Host.Start"

    reset_vars_do: list[dict[str, Any]] = []
    for vname in sorted(station_vars):
        if vname.startswith("RetryCnt_"):
            reset_vars_do.append({"set": vname, "value": 0})
    if "ZoneLocked" in station_vars:
        reset_vars_do.append({"set": "ZoneLocked", "value": False})
    if is_multi and zone_release_on:
        reset_vars_do.append({"set": "Port.Zone_Req", "value": False})

    # Pick/place mutex & ReadySen empty/full guard
    presence_sen = next(
        (did for did, d in devices.items() if d["driver"] == "digital_sensor" and did != "RobotPermit"),
        None,
    )
    mutex_guard = " AND NOT OpMutexBusy" if (mutex_on and role_kind == "rest_or_station") else ""
    reset_mutex_do = [{"set": "OpMutexBusy", "value": False}] if (mutex_on and role_kind == "rest_or_station") else []
    idle_when: list[dict[str, Any]] = []

    if mutex_on and role_kind == "rest_or_station":
        station_vars["OpMutexBusy"] = "Bool"
        if presence_sen:
            flow_text = " ".join(str(n.get("display_name") or n.get("label") or "") for n in effective_steps)
            is_pick_flow = any(k in flow_text for k in ("取工具", "取料", "有工具"))
            is_place_flow = any(k in flow_text for k in ("放工具", "放回", "放料", "无工具"))
            if is_pick_flow and not is_place_flow:
                idle_when.append({
                    "if": f"{start_cond} AND NOT {presence_sen}.Active",
                    "alarm": {"component": "传感器", "problem": "条件不满足"},
                })
                mutex_guard += f" AND {presence_sen}.Active"
            elif is_place_flow and not is_pick_flow:
                idle_when.append({
                    "if": f"{start_cond} AND {presence_sen}.Active",
                    "alarm": {"component": "传感器", "problem": "条件不满足"},
                })
                mutex_guard += f" AND NOT {presence_sen}.Active"

    if not is_multi and host_dedup_on:
        idle_when.append({
            "if": "Host.Start AND Host.TaskNo <> 0 AND Host.TaskNo = LastTaskNo",
            "alarm": {"component": "任务去重", "problem": "条件不满足"},
        })

    # Resume / break-step handling in step 0
    start_do: list[dict[str, Any]] = []
    if not is_multi and host_dedup_on:
        start_do.append({"set": "LastTaskNo", "value": "Host.TaskNo"})
    if mutex_on and role_kind == "rest_or_station":
        start_do.append({"set": "OpMutexBusy", "value": True})

    if resume_on:
        if recovery_mode == "resume_step":
            for bstep in body_steps:
                if bstep["step"] >= 10:
                    idle_when.append({
                        "if": f"{start_cond} AND BreakStep = {bstep['step']}{mutex_guard}",
                        **({"do": list(start_do)} if start_do else {}),
                        "goto": bstep["step"],
                    })
        elif recovery_mode == "review_reset":
            idle_when.append({
                "if": "Host.Reset AND BreakStep <> 0",
                "do": [{"set": "BreakStep", "value": 0}],
            })
            idle_when.append({
                "if": f"{start_cond} AND BreakStep <> 0",
                "alarm": {"component": "工位", "problem": "条件不满足"},
            })

    if not is_multi and host_dedup_on and body_steps:
        body_steps[0].setdefault("do", []).append({"set": "LastTaskNo", "value": "Host.TaskNo"})
    if mutex_on and role_kind == "rest_or_station" and body_steps:
        body_steps[0].setdefault("do", []).append({"set": "OpMutexBusy", "value": True})

    start_guard = f"{start_cond} AND BreakStep = 0{mutex_guard}" if (resume_on and recovery_mode == "review_reset") else f"{start_cond}{mutex_guard}"
    idle_when.append({
        "if": start_guard,
        **({"do": start_do} if start_do else {}),
        "goto": first_exec_step,
    })

    home_calls: list[dict[str, Any]] = []
    for dev_id, ddoc in devices.items():
        drv = ddoc["driver"]
        if drv in _HOME_ACTION:
            home_calls.append({"call": f"{dev_id}.{_HOME_ACTION[drv]}"})

    end_cleanup_do: list[dict[str, Any]] = [*reset_mutex_do, *reset_vars_do]
    if resume_on:
        end_cleanup_do.append({"set": "BreakStep", "value": 0})

    if is_multi:
        idle_step: dict[str, Any] = {"step": 0, "name": "空闲", "when": idle_when}
        done_step = {
            "step": last_done_step,
            "name": "完成回执",
            "do": [{"set": "Port.Run_Done", "value": True}, *end_cleanup_do],
            "wait": "NOT Port.Run_Req",
            "then": [{"set": "Port.Run_Done", "value": False}],
            "next": 0,
        }
        af_steps = [idle_step, *body_steps, *extra_steps, done_step]
    else:
        if end_cleanup_do and body_steps:
            for bstep in body_steps:
                if bstep.get("next") == 0:
                    bstep.setdefault("then", []).extend(end_cleanup_do)
        af_steps = [{"step": 0, "name": "空闲", "when": idle_when}, *body_steps, *extra_steps]

    if fault_reaction == "stop":
        stop_do: list[dict[str, Any]] = [*reset_mutex_do, *reset_vars_do]
        if recovery_mode == "auto_home":
            stop_do.extend(home_calls)
            if resume_on:
                stop_do.append({"set": "BreakStep", "value": 0})
        stop_when: list[dict[str, Any]] = [{"if": "Host.Reset", "goto": 0}]
        if resume_on and recovery_mode == "review_reset":
            stop_when = [
                {"if": "Host.Reset AND BreakStep = 0", "goto": 0},
                {"if": "Host.Reset AND BreakStep <> 0", "do": [{"set": "BreakStep", "value": 0}], "goto": 0},
            ]
        stop_doc: dict[str, Any] = {
            "step": 900,
            "name": "受控停机",
            "no_guard": True,
            **({"do": stop_do} if stop_do else {}),
            "when": stop_when,
        }
        af_steps.append(stop_doc)

    fault_do: list[dict[str, Any]] = [*reset_mutex_do, *reset_vars_do]
    if recovery_mode == "auto_home":
        fault_do.extend(home_calls)
        if resume_on:
            fault_do.append({"set": "BreakStep", "value": 0})
    fault_doc: dict[str, Any] = {
        "step": 999,
        "name": "故障停机与复位",
        "no_guard": True,
        **({"do": fault_do} if fault_do else {}),
        "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
    }
    af_steps.append(fault_doc)

    station_doc: dict[str, Any] = {
        "schema": "station/1",
        "station": group["type_id"],
        "number": instances[0]["number"],
        "name": group["base_name"],
        "unit": "Unit1",
        "em_index": instances[0]["number"],
        "vars": station_vars,
        "devices": devices,
        "steps": af_steps,
    }
    if guards:
        station_doc["guards"] = guards
    if is_shared_type:
        station_doc["instances"] = [
            {
                "id": inst["id"],
                "name": inst["name"],
                "number": inst["number"],
                "em_index": inst["number"],
                "io": inst_io_overrides[inst["id"]],
            }
            for inst in instances
        ]
    if ports:
        station_doc["ports"] = ports
    if fault_reaction == "stop":
        station_doc["stop_step"] = 900
    return station_doc, instances


def _assign_flows_to_groups(
    raw_flows: list[dict[str, Any]],
    groups: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Assign each whiteboard flow to its matching station group without blind duplication."""
    assigned: dict[str, list[dict[str, Any]]] = {g["type_id"]: [] for g in groups}
    if not raw_flows or not groups:
        return assigned

    rest_groups = [g for g in groups if g["role_kind"] == "rest_or_station"]
    default_target = rest_groups[0]["type_id"] if rest_groups else groups[0]["type_id"]

    for fl in raw_flows:
        title = str(fl.get("title") or "").strip()
        if not any(isinstance(st, dict) and str(st.get("label") or "").strip() for st in (fl.get("steps") or [])):
            continue
        matched_group: dict[str, Any] | None = None
        if title:
            for g in groups:
                base = str(g.get("base_name") or "").strip()
                tid = str(g.get("type_id") or "").strip()
                short_base = re.sub(r"(?:工位|工站|站|单元)$", "", base)
                if (
                    (base and base in title)
                    or (tid and tid in title)
                    or (len(short_base) >= 2 and short_base in title)
                ):
                    matched_group = g
                    break
        target_id = matched_group["type_id"] if matched_group else default_target
        assigned[target_id].append(fl)
    return assigned


def compile_draft_to_workspace_files(
    project_name: str,
    draft: dict[str, Any],
    registry_text: str,
) -> dict[str, str]:
    """Deterministically compile CraftSpec whiteboard into a true semantic AF V3.0 workspace."""
    raw_flows = [fl for fl in (draft.get("flows") or []) if isinstance(fl, dict) and (fl.get("steps") or [])]
    if not raw_flows and not (draft.get("stations") or []):
        raise ValueError("白板中至少需要一个工位或一条动作流，才能直接生成蓝图。")

    reg_text = (registry_text or "").strip() or default_registry_text()
    registry_drivers = load_driver_catalog(reg_text)["drivers"]

    groups = _expand_station_groups(draft)
    flow_map = _assign_flows_to_groups(raw_flows, groups)
    steps_by_group: dict[str, list[dict[str, Any]]] = {}
    for g in groups:
        g_flows = flow_map.get(g["type_id"]) or []
        g_steps: list[dict[str, Any]] = []
        for fl in g_flows:
            title = str(fl.get("title") or "").strip()
            for st in fl.get("steps") or []:
                if isinstance(st, dict) and str(st.get("label") or "").strip():
                    node = normalize_step(st, f"s_{len(g_steps) + 1}")
                    node["display_name"] = (
                        f"{title}：{node['label']}"
                        if title and len(g_flows) > 1 and not node["label"].startswith(title[:2])
                        else node["label"]
                    )
                    g_steps.append(node)
        steps_by_group[g["type_id"]] = g_steps

    flat_instances = [inst for g in groups for inst in g["instances"]]
    is_multi = len(flat_instances) >= 2

    safety = draft.get("safety") or {}
    raw_reaction = str(safety.get("fault_reaction") or "abort").strip().lower()
    fault_reaction = raw_reaction if raw_reaction in {"stop", "hold", "abort"} else "abort"
    recovery_mode = str(safety.get("recovery_mode") or "review_reset").strip().lower()
    if recovery_mode not in {"review_reset", "auto_home", "resume_step"}:
        recovery_mode = "review_reset"
    default_timeout = int(safety.get("default_timeout_ms") or 5000)
    debounce_ms = int(safety.get("debounce_ms") or 200)

    mutex_on = _interlock_active(draft, "il_pick_place_mutex")
    dual_fb_on = _interlock_active(draft, "il_dual_feedback")
    zone_release_on = _interlock_active(draft, "il_zone_release")
    host_dedup_on = _interlock_active(draft, "il_host_dedup")
    resume_on = _interlock_active(draft, "il_power_resume")
    safety_ro_on = _safety_readonly_active(draft, safety)

    signals: dict[str, dict[str, Any]] = {}
    files: dict[str, str] = {"af-driver-registry.yaml": reg_text}
    cell_stations: dict[int, str] = {0: "单元调度" if is_multi else "单元级"}

    for g in groups:
        for inst in g["instances"]:
            cell_stations[inst["number"]] = inst["name"]
        st_steps = steps_by_group.get(g["type_id"]) or []
        st_doc, _ = _build_group_yaml(
            g,
            st_steps,
            is_multi=is_multi,
            fault_reaction=fault_reaction,
            recovery_mode=recovery_mode,
            default_timeout=default_timeout,
            debounce_ms=debounce_ms,
            mutex_on=mutex_on,
            dual_fb_on=dual_fb_on,
            zone_release_on=zone_release_on,
            host_dedup_on=host_dedup_on,
            resume_on=resume_on,
            signals=signals,
            registry_drivers=registry_drivers,
        )
        files[f"stations/{g['type_id']}.yaml"] = yaml.safe_dump(st_doc, sort_keys=False, allow_unicode=True)

    links: dict[str, dict[str, Any]] = {}
    handshakes: dict[str, dict[str, Any]] = {}
    host_status: dict[str, dict[str, Any]] = {}

    if is_multi:
        process_ports: dict[str, dict[str, str]] = {}
        proc_vars: dict[str, str] = {}
        proc_guards: list[dict[str, Any]] = []
        idle_when: list[dict[str, Any]] = []
        if host_dedup_on:
            proc_vars["LastTaskNo"] = "DInt"
            idle_when.append({
                "if": "Host.Start AND Host.TaskNo <> 0 AND Host.TaskNo = LastTaskNo",
                "alarm": {"component": "任务去重", "problem": "条件不满足"},
            })
        idle_when.append({"if": "Host.Start", "goto": 10})
        proc_steps: list[dict[str, Any]] = [{"step": 0, "name": "空闲", "when": idle_when}]
        if zone_release_on:
            proc_vars["ZoneOwner"] = "Int"

        for idx, inst in enumerate(flat_instances):
            sid, number, inst_name = inst["id"], inst["number"], inst["name"]
            req_port = f"{sid}_Run_Req"
            done_port = f"{sid}_Run_Done"
            process_ports[req_port] = {"direction": "out", "type": "Bool"}
            process_ports[done_port] = {"direction": "in", "type": "Bool"}
            links[f"{sid}_Run"] = {
                "source": f"ST00.{req_port}",
                "target": f"{sid}.Run_Req",
                "relation": f"{inst_name}协作",
                "role": "request",
            }
            links[f"{sid}_Run_Ack"] = {
                "source": f"{sid}.Run_Done",
                "target": f"ST00.{done_port}",
                "relation": f"{inst_name}协作",
                "role": "ack",
            }
            handshakes[f"{sid}_Run"] = {
                "relation": f"{inst_name}协作",
                "request": f"{sid}_Run",
                "ack": f"{sid}_Run_Ack",
            }

            if zone_release_on:
                z_req_port = f"{sid}_Zone_Req"
                z_grant_port = f"{sid}_Zone_Grant"
                process_ports[z_req_port] = {"direction": "in", "type": "Bool", "category": "interlock"}
                process_ports[z_grant_port] = {"direction": "out", "type": "Bool", "category": "interlock"}
                links[f"{sid}_Zone_Req_Link"] = {
                    "source": f"{sid}.Zone_Req",
                    "target": f"ST00.{z_req_port}",
                    "relation": "共享干涉区仲裁",
                    "role": "interlock",
                }
                links[f"{sid}_Zone_Grant_Link"] = {
                    "source": f"ST00.{z_grant_port}",
                    "target": f"{sid}.Zone_Grant",
                    "relation": "共享干涉区仲裁",
                    "role": "interlock",
                }
                proc_guards.append({
                    "if": f"ZoneOwner = 0 AND Port.{z_req_port}",
                    "do": [
                        {"set": "ZoneOwner", "value": number},
                        {"set": f"Port.{z_grant_port}", "value": True},
                    ],
                })
                proc_guards.append({
                    "if": f"ZoneOwner = {number} AND NOT Port.{z_req_port}",
                    "do": [
                        {"set": f"Port.{z_grant_port}", "value": False},
                        {"set": "ZoneOwner", "value": 0},
                    ],
                })

            base = 10 + 2 * idx
            last = idx == len(flat_instances) - 1
            req_do: list[dict[str, Any]] = [{"set": f"Port.{req_port}", "value": True}]
            if idx == 0 and host_dedup_on:
                req_do.insert(0, {"set": "LastTaskNo", "value": "Host.TaskNo"})
            proc_steps.append({
                "step": base,
                "name": f"请求 {inst_name}",
                "do": req_do,
                "wait": f"Port.{done_port}",
                "timeout_ms": max(default_timeout * 2, 15000),
                "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": number}},
                "then": [{"set": f"Port.{req_port}", "value": False}],
                "next": base + 1,
            })
            proc_steps.append({
                "step": base + 1,
                "name": f"等待 {inst_name} 撤销",
                "wait": f"NOT Port.{done_port}",
                "next": 0 if last else base + 2,
            })
            host_status[f"{sid}_Step"] = {
                "type": "Int",
                "value": "Step",
                "label": f"{inst_name}当前步",
                "owner_station": sid,
            }

        fault_do_st00: list[dict[str, Any]] = [{"set": f"Port.{inst['id']}_Run_Req", "value": False} for inst in flat_instances]
        if zone_release_on:
            fault_do_st00.extend({"set": f"Port.{inst['id']}_Zone_Grant", "value": False} for inst in flat_instances)
            fault_do_st00.append({"set": "ZoneOwner", "value": 0})
        if fault_reaction == "stop":
            proc_steps.append({
                "step": 900,
                "name": "受控停机",
                "no_guard": True,
                "do": list(fault_do_st00),
                "when": [{"if": "Host.Reset", "goto": 0}],
            })
        proc_steps.append({
            "step": 999,
            "name": "故障停机与复位",
            "no_guard": True,
            "do": fault_do_st00,
            "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
        })
        st00_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": "ST00",
            "number": 0,
            "name": "单元调度",
            "unit": "Unit1",
            "em_index": 0,
            "role": "process",
            "ports": process_ports,
            "steps": proc_steps,
        }
        if proc_vars:
            st00_doc["vars"] = proc_vars
        if proc_guards:
            st00_doc["guards"] = proc_guards
        if fault_reaction == "stop":
            st00_doc["stop_step"] = 900
        files["stations/ST00.yaml"] = yaml.safe_dump(st00_doc, sort_keys=False, allow_unicode=True)
        host_cfg: dict[str, Any] = {
            "status": {"Step": {"type": "Int", "value": "Step", "label": "调度节点当前步"}, **host_status},
            "step_station": "ST00",
            "fault_rule": "any",
            "owner_station": "ST00",
        }
    else:
        host_cfg = {
            "status": {
                "State": {"type": "Int", "value": "StepState", "label": "单元状态"},
                "Step": {"type": "Int", "value": "Step", "label": "当前步骤"},
                "Fault": {"type": "Bool", "value": "Alarm.Active", "label": "有故障"},
            }
        }

    cell_doc: dict[str, Any] = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": sanitize_cell_name(project_name),
        "title": project_name or "openControl 工程",
        "profile": {
            "tia_version": "V19",
            "cpu_type_id": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5",
        },
        "stations": cell_stations,
        "components": {
            "工位响应": {"station": 0, "number": 1},
            "任务去重": {"station": 0, "number": 2},
            "工位": {"station": "self", "number": 1},
            "保护气缸": {"station": "self", "number": 2},
            "传感器": {"station": "self", "number": 3},
            "机器人": {"station": "self", "number": 4},
            "快换盘": {"station": "self", "number": 5},
            "测试设备": {"station": "self", "number": 6},
            "工具识别": {"station": "self", "number": 7},
            "气缸": {"station": "self", "number": 8},
            "气缸执行器": {"station": "self", "number": 9},
            "数字传感器": {"station": "self", "number": 10},
            "模拟量传感器": {"station": "self", "number": 11},
            "电磁阀": {"station": "self", "number": 12},
            "伺服定位轴": {"station": "self", "number": 13},
            "输送电机": {"station": "self", "number": 14},
            "工具停靠座": {"station": "self", "number": 15},
            "PID控制回路": {"station": "self", "number": 16},
            "多轴运动控制": {"station": "self", "number": 17},
            "电池状态监测": {"station": "self", "number": 18},
            "工艺检测设备": {"station": "self", "number": 19},
        },
        "problems": {
            "动作超时": 1,
            "条件不满足": 2,
            "状态不一致": 3,
            "通信丢失": 4,
            "外部故障": 5,
            "识别不符": 6,
            "数据非法": 7,
            "命令被拒绝": 8,
        },
        "params": {},
        "signals": signals,
        **({"safety_inputs": {"EStopOk": "Bool", "SafetyDoorClosed": "Bool"}} if safety_ro_on else {}),
        **({"safety_outputs": {"PlcSafeReady": "Bool"}} if safety_ro_on else {}),
        "host": host_cfg,
    }
    if links:
        cell_doc["links"] = links
        cell_doc["handshakes"] = handshakes

    files["cell.yaml"] = yaml.safe_dump(cell_doc, sort_keys=False, allow_unicode=True)
    return files
