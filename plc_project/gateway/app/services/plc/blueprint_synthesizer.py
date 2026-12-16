"""Two-stage AI + algorithm NL-to-Blueprint synthesizer for AF V3.0 workspaces."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import yaml

from gateway.app.services.plc import blueprint_io_binder
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from plc_engine.af.station import build as af_build
from plc_engine.af.station import graph as af_graph
from plc_engine.af.station.spec import (
    SCL_RESERVED,
    SCL_TYPES,
    SpecError,
    Workspace,
    _DEVICE_ID_RE,
    _PHYSICAL_INPUT_DRIVERS,
    check_identifier,
)

_DRIVER_TAG_PREFIX: dict[str, str] = {
    "actuator_2pos": "YV",
    "valve_1sol": "YV",
    "motor_dol": "M",
    "servo_axis": "SV",
    "digital_sensor": "BG",
    "analog_in": "BP",
    "process_device": "PD",
    "dock": "DK",
    "robot_job": "RB",
    "tool_id_pins": "ID",
    "battery_mon": "BM",
}


def _allocate_device_id(station_id: str, driver: str, used_tag_ids: set[str]) -> str:
    prefix = _DRIVER_TAG_PREFIX.get(driver, "DEV")
    seq = 1
    while True:
        candidate = f"{station_id}-{prefix}{seq:02d}"
        if candidate.lower() not in used_tag_ids:
            used_tag_ids.add(candidate.lower())
            return candidate
        seq += 1


def _collect_used_device_ids(ws: Workspace) -> set[str]:
    used: set[str] = set()
    for st_plan in ws.plans.values():
        for dev in st_plan.values():
            if dev.name == "Req":
                continue
            for raw in dev.device_ids:
                if raw.strip():
                    used.add(raw.strip().lower())
    return used

_DEFAULT_REGISTRY_PATH = (
    Path(__file__).resolve().parents[4] / "plc_engine" / "af" / "station" / "drivers" / "af-driver-registry.yaml"
)

_ASCII_IDENT_RE = re.compile(r"[^A-Za-z0-9_]+")
_STATION_HEADER_RE = re.compile(r"(ST\d{1,4})\s*[:：]?\s*([^\n，,。；;]{1,24})?", re.IGNORECASE)
_STATION_NAME_RE = re.compile(r"([\u4e00-\u9fffA-Za-z0-9_]{2,12}(?:工位|工站|站|单元))")

# Ordered from most specific phrases to generic fallbacks so compound terms match accurately.
_DEVICE_PATTERNS: tuple[dict[str, Any], ...] = (
    {
        "driver": "analog_in",
        "keywords": ("压力传感器", "温度传感器", "流量传感器", "称重传感器", "模拟量传感器", "压力检测", "温度检测", "称重", "模拟量", "pressure", "weight", "analog"),
        "default_id": "AnalogIn",
        "default_label": "模拟量检测",
        "component": "模拟量传感器",
        "signals": [
            {"pin": "i_rRaw", "suffix": "Raw", "dir": "I", "type": "Real", "desc": "模拟量输入"},
        ],
        "action_step": {"kind": "analog_check"},
        # 只监视、不动作：调度节点不调用它，物理工位把它放在常驻监视或步骤条件里
        "services": [],
    },
    {
        "driver": "valve_1sol",
        "keywords": ("单电控气缸", "单电控阀", "单电控", "吹气阀", "真空阀", "真空吸盘", "吸盘阀", "电磁阀", "solenoid", "valve", "vacuum"),
        "default_id": "Valve",
        "default_label": "电磁阀",
        "component": "电磁阀",
        "signals": [
            {"pin": "i_bAtWork", "suffix": "WorkPos", "dir": "I", "type": "Bool", "desc": "工作到位"},
            {"pin": "i_bAtHome", "suffix": "HomePos", "dir": "I", "type": "Bool", "desc": "原位到位"},
            {"pin": "o_qWork", "suffix": "Out", "dir": "Q", "type": "Bool", "desc": "工作电磁阀输出"},
        ],
        "action_step": {"kind": "valve"},
        "services": [
            {"name": "Work", "label": "工作", "action": "Work", "done": "AtWork", "phase": "forward", "timeout_ms": 4000},
            {"name": "Home", "label": "复位", "action": "Home", "done": "AtHome", "phase": "return", "timeout_ms": 4000},
        ],
    },
    {
        "driver": "actuator_2pos",
        "keywords": ("上料气缸", "夹紧气缸", "定位气缸", "阻挡气缸", "顶升气缸", "推料气缸", "压紧气缸", "双电控气缸", "气缸", "夹爪", "cylinder", "clamp", "actuator"),
        "default_id": "Cyl",
        "default_label": "气缸",
        "component": "气缸执行器",
        "signals": [
            {"pin": "i_bAtA", "suffix": "AtA", "dir": "I", "type": "Bool", "desc": "伸出到位"},
            {"pin": "i_bAtB", "suffix": "AtB", "dir": "I", "type": "Bool", "desc": "缩回到位"},
            {"pin": "o_qA", "suffix": "CmdA", "dir": "Q", "type": "Bool", "desc": "伸出电磁阀"},
            {"pin": "o_qB", "suffix": "CmdB", "dir": "Q", "type": "Bool", "desc": "缩回电磁阀"},
        ],
        "action_step": {"kind": "actuator_2pos"},
        "services": [
            {"name": "Extend", "label": "伸出", "action": "A", "done": "AtA", "phase": "forward", "timeout_ms": 5000},
            {"name": "Retract", "label": "缩回", "action": "B", "done": "AtB", "phase": "return", "timeout_ms": 5000},
        ],
    },
    {
        "driver": "servo_axis",
        "keywords": ("伺服轴", "伺服模组", "伺服滑台", "伺服电机", "定位轴", "伺服", "滑台", "模组", "servo", "axis", "gantry"),
        "default_id": "Servo",
        "default_label": "伺服轴",
        "component": "伺服定位轴",
        "signals": [
            {"pin": "i_bHwReady", "suffix": "Ready", "dir": "I", "type": "Bool", "desc": "驱动器就绪"},
            {"pin": "i_bHwHomed", "suffix": "Homed", "dir": "I", "type": "Bool", "desc": "回原点完成"},
            {"pin": "i_bHwInPos", "suffix": "InPos", "dir": "I", "type": "Bool", "desc": "定位完成"},
            {"pin": "o_qEnable", "suffix": "Enable", "dir": "Q", "type": "Bool", "desc": "伺服使能"},
            {"pin": "o_qHome", "suffix": "Home", "dir": "Q", "type": "Bool", "desc": "回原点指令"},
            {"pin": "o_qMoveAbs", "suffix": "MoveAbs", "dir": "Q", "type": "Bool", "desc": "绝对定位启动"},
        ],
        "action_step": {"kind": "servo"},
        "services": [
            {"name": "Move", "label": "定位", "action": "MoveAbs", "args": [100.0, 50.0], "done": "InPos", "phase": "forward", "timeout_ms": 15000},
            {"name": "Stop", "label": "停止", "action": "Stop", "done": "NOT Busy", "phase": "return", "timeout_ms": 3000},
        ],
    },
    {
        "driver": "process_device",
        "keywords": ("视觉拍照", "视觉检测", "视觉相机", "视觉", "相机", "拍照", "扫码枪", "扫码", "打标机", "打标", "拧紧机", "拧紧", "压装机", "压装", "检测仪", "vision", "camera", "scanner", "torque", "press"),
        "default_id": "Proc",
        "default_label": "工艺设备",
        "component": "工艺检测设备",
        "signals": [
            {"pin": "i_bDevReady", "suffix": "Ready", "dir": "I", "type": "Bool", "desc": "设备就绪"},
            {"pin": "i_bDevDone", "suffix": "Done", "dir": "I", "type": "Bool", "desc": "执行完成"},
            {"pin": "i_bDevOk", "suffix": "Ok", "dir": "I", "type": "Bool", "desc": "结果合格"},
            {"pin": "i_bDevNg", "suffix": "Ng", "dir": "I", "type": "Bool", "desc": "结果不合格"},
            {"pin": "o_qStart", "suffix": "Start", "dir": "Q", "type": "Bool", "desc": "触发启动"},
        ],
        "action_step": {"kind": "process"},
        "services": [
            {"name": "Start", "label": "执行", "action": "Start", "args": [1], "done": "Done", "phase": "forward", "timeout_ms": 10000, "alarm_when": ("Ng", "识别不符")},
            {"name": "Abort", "label": "中止", "action": "Abort", "done": "NOT Busy", "phase": "return", "timeout_ms": 3000},
        ],
    },
    {
        "driver": "motor_dol",
        "keywords": ("传送带", "输送带", "皮带线", "皮带", "滚筒线", "滚筒", "变频电机", "电机", "马达", "风机", "水泵", "conveyor", "motor", "belt"),
        "default_id": "Motor",
        "default_label": "输送电机",
        "component": "输送电机",
        "signals": [
            {"pin": "i_bRunning", "suffix": "RunFb", "dir": "I", "type": "Bool", "desc": "运行反馈"},
            {"pin": "i_bOverload", "suffix": "Overload", "dir": "I", "type": "Bool", "desc": "过载报警"},
            {"pin": "o_qFwd", "suffix": "RunCmd", "dir": "Q", "type": "Bool", "desc": "正转运行输出"},
        ],
        "action_step": {"kind": "motor"},
        "services": [
            {"name": "Run", "label": "运行", "action": "Fwd", "done": "Running", "phase": "forward", "timeout_ms": 3000},
            {"name": "Stop", "label": "停止", "action": "Stop", "done": "NOT Running", "phase": "return", "timeout_ms": 3000},
        ],
    },
    {
        "driver": "digital_sensor",
        "keywords": ("光电传感器", "接近传感器", "接近开关", "光电开关", "物料检测", "到位检测", "到位传感器", "光电", "传感器", "光栅", "sensor", "photo", "prox"),
        "default_id": "Sensor",
        "default_label": "光电传感器",
        "component": "数字传感器",
        "signals": [
            {"pin": "i_bRaw", "suffix": "In", "dir": "I", "type": "Bool", "desc": "检测输入"},
        ],
        "action_step": {"kind": "sensor_wait"},
        "services": [
            {"name": "Wait", "label": "等待检测", "action": None, "done": "Active", "phase": "forward", "timeout_ms": 5000, "problem": "条件不满足"},
        ],
    },
    {
        "driver": "tool_id_pins",
        "keywords": ("工具识别针", "工具ID识别", "tool_id_pins"),
        "default_id": "ToolId",
        "default_label": "工具识别",
        "component": "工具识别",
        "signals": [
            {"pin": "i_bPin1", "suffix": "Pin1", "dir": "I", "type": "Bool", "desc": "编码位1"},
            {"pin": "i_bPin2", "suffix": "Pin2", "dir": "I", "type": "Bool", "desc": "编码位2"},
            {"pin": "i_bClamped", "suffix": "Clamped", "dir": "I", "type": "Bool", "desc": "夹紧确认"},
        ],
        "services": [],
    },
    {
        "driver": "robot_job",
        "keywords": ("机器人", "机械手", "机械臂", "kuka", "abb", "fanuc", "robot"),
        "default_id": "Robot",
        "default_label": "工业机器人",
        "component": "工业机器人",
        "signals": [],
        "db_io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"},
        "action_step": {"kind": "robot"},
        "services": [
            {"name": "RunJob", "label": "执行作业", "action": "RunJob", "args": [1, 1], "done": "Done", "phase": "forward", "timeout_ms": 20000},
            {"name": "ToWait", "label": "回等待点", "action": "ToWait", "done": "Done", "phase": "return", "timeout_ms": 20000},
        ],
    },
)

_LABEL_HINTS = {
    "上料": "Feed",
    "下料": "Unload",
    "出料": "Out",
    "入料": "In",
    "夹紧": "Clamp",
    "定位": "Locate",
    "阻挡": "Stop",
    "顶升": "Lift",
    "推料": "Push",
    "压紧": "Press",
    "旋转": "Rotate",
    "视觉": "Vision",
    "拍照": "Camera",
    "扫码": "Scan",
    "打标": "Mark",
    "拧紧": "Torque",
    "压装": "PressFit",
    "传送带": "Conv",
    "输送": "Conv",
    "皮带": "Belt",
    "光电": "Photo",
    "物料": "Part",
    "到位": "Present",
    "压力": "Press",
    "温度": "Temp",
    "真空": "Vac",
    "吹气": "Blow",
}

_PROBLEMS = {
    "动作超时": 1,
    "状态不一致": 2,
    "识别不符": 3,
    "条件不满足": 4,
    "外部故障": 5,
    "通信丢失": 6,
    "数据非法": 7,
    "命令被拒绝": 8,
}


def default_registry_text() -> str:
    """Return built-in AF V3.0 driver registry YAML text."""
    return _DEFAULT_REGISTRY_PATH.read_text(encoding="utf-8")


def load_driver_catalog(registry_text: str = "") -> dict[str, Any]:
    """Load driver definitions and summarize their pins/actions/statuses for synthesis."""
    raw = registry_text.strip() or default_registry_text()
    data = yaml.safe_load(raw) or {}
    from .capabilities import declarations
    drivers_out: dict[str, dict[str, Any]] = {}
    for name, spec in (data.get("drivers") or {}).items():
        if not isinstance(spec, dict):
            continue
        drivers_out[name] = {
            "block": spec.get("block", ""),
            "archetype": spec.get("archetype", ""),
            "home_action": spec.get("home_action"),
            "pins_in": {
                pin: {
                    "type": ps.get("type", "Bool"),
                    "kind": ps.get("kind", "io"),
                    "optional": bool(ps.get("optional", False)),
                }
                for pin, ps in (spec.get("pins_in") or {}).items()
                if isinstance(ps, dict)
            },
            "pins_out": {
                pin: {
                    "type": ps.get("type", "Bool"),
                    "kind": ps.get("kind", "status"),
                    "optional": bool(ps.get("optional", False)),
                }
                for pin, ps in (spec.get("pins_out") or {}).items()
                if isinstance(ps, dict)
            },
            "capabilities":declarations(spec),
            "actions": list((spec.get("actions") or {}).keys()),
            "status": list((spec.get("status") or {}).keys()),
        }
    return {"drivers": drivers_out, "raw": raw}


def _cell_identifier(project_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", project_name).strip("_")
    if cleaned and cleaned[0].isalpha() and len(cleaned) <= 48:
        return cleaned
    return "AF_" + hashlib.sha256(project_name.encode("utf-8")).hexdigest()[:12]


def _safe_ident(candidate: str, fallback: str, used: set[str]) -> str:
    cleaned = _ASCII_IDENT_RE.sub("_", candidate).strip("_")
    if not cleaned or not re.match(r"^[A-Za-z_]", cleaned):
        cleaned = f"{fallback}_{cleaned}" if cleaned else fallback
    if cleaned.lower() in {k.lower() for k in SCL_RESERVED}:
        cleaned = f"{cleaned}_1"
    base = cleaned[:28]
    name = base
    idx = 2
    while name in used or name.lower() in {k.lower() for k in SCL_RESERVED}:
        name = f"{base}_{idx}"
        idx += 1
    used.add(name)
    return name


def _device_ascii_hint(phrase: str, default_id: str) -> str:
    parts: list[str] = []
    for cn, en in _LABEL_HINTS.items():
        if cn in phrase and en not in parts:
            parts.append(en)
    if parts:
        base = "".join(parts[:2])
        return base if default_id.lower() in base.lower() else f"{base}{default_id}"
    ascii_tokens = re.findall(r"[A-Za-z][A-Za-z0-9]{1,12}", phrase)
    if ascii_tokens:
        return "".join(tok.capitalize() for tok in ascii_tokens[:2])
    return default_id


def _split_station_clauses(prompt: str) -> list[dict[str, str]]:
    """Split a prompt into named stations or fall back to one main station ST01."""
    text = str(prompt or "").strip()
    if not text:
        raise SpecError("请提供工艺描述或上传工艺资料后再分析蓝图", code="empty_prompt")

    # Explicit ST01: ... ST02: ... sections
    explicit_matches = list(re.finditer(r"\b(ST\d{1,4})\b\s*[:：]?", text, re.IGNORECASE))
    if explicit_matches:
        segments: list[dict[str, str]] = []
        seen_sids: set[str] = set()
        for idx, match in enumerate(explicit_matches):
            sid = match.group(1).upper()
            if sid in seen_sids:
                continue
            seen_sids.add(sid)
            start = match.end()
            end = explicit_matches[idx + 1].start() if idx + 1 < len(explicit_matches) else len(text)
            seg_text = text[start:end].strip(" ：:，,。；;\n")
            name_m = re.match(r"^([\u4e00-\u9fffA-Za-z0-9_]{2,10}(?:工位|工站|站|单元))", seg_text)
            label = name_m.group(1) if name_m and name_m.group(1) else sid
            segments.append({"id": sid, "name": label, "text": seg_text or text})
        if segments:
            return segments

    # Detect distinct "...工位 / ...站" tokens
    named = list(dict.fromkeys(_STATION_NAME_RE.findall(text)))
    # Filter overly generic tokens unless at least 2 distinct stations appear
    filtered = [n for n in named if n not in {"工位", "工站", "站", "单元"}]
    if len(filtered) >= 2:
        segments = []
        positions: list[tuple[int, str]] = []
        for label in filtered:
            pos = text.find(label)
            if pos >= 0:
                positions.append((pos, label))
        positions.sort(key=lambda item: item[0])
        for idx, (pos, label) in enumerate(positions):
            next_pos = positions[idx + 1][0] if idx + 1 < len(positions) else len(text)
            seg_text = text[pos:next_pos].strip()
            segments.append({"id": f"ST{idx + 1:02d}", "name": label, "text": seg_text})
        return segments

    single_name = filtered[0] if filtered else "主加工工站"
    return [{"id": "ST01", "name": single_name, "text": text}]


def _extract_devices_from_text(
    text: str,
    sid: str,
    catalog: dict[str, Any],
    used_dev_ids: set[str],
    used_sig_ids: set[str],
) -> list[dict[str, Any]]:
    """Deterministically extract CM devices and logical IO signals from Chinese/English phrases."""
    clauses = [
        c.strip()
        for c in re.split(
            r"[，,。；;\n、]+|并且|然后|接着|随后|同时|配有|配备|带有|包含|采用|配合|搭配|加上|各有|都有|装有"
            r"|[和与及](?=[^传感器]*?(?:气缸|阀|电机|传送带|皮带|传感器|光电|伺服|视觉|相机|扫码|拧紧|压装|压力|温度|机器人))",
            text,
        )
        if c.strip()
    ]
    devices: list[dict[str, Any]] = []
    seen_labels: set[str] = set()

    for clause in clauses:
        lower = clause.lower()
        used_spans: list[tuple[int, int]] = []
        for rule in _DEVICE_PATTERNS:
            matched_kw: str | None = None
            span: tuple[int, int] | None = None
            for kw in rule["keywords"]:
                idx_pos = lower.find(kw) if kw.isascii() else clause.find(kw)
                if idx_pos >= 0:
                    cand_span = (idx_pos, idx_pos + len(kw))
                    if any(not (cand_span[1] <= s or cand_span[0] >= e) for s, e in used_spans):
                        continue
                    matched_kw = kw
                    span = cand_span
                    break
            if not matched_kw or span is None:
                continue
            label_m = re.search(rf"([\u4e00-\u9fffA-Za-z0-9]{{0,4}}{re.escape(matched_kw)}[\u4e00-\u9fffA-Za-z0-9]{{0,2}})", clause, re.IGNORECASE)
            # 设备名里的字不能再当另一台设备：「压装气缸」是一台气缸，不是「压装机 + 气缸」
            used_spans.append((min(span[0], label_m.start()), max(span[1], label_m.end())) if label_m else span)
            raw_label = (label_m.group(1) if label_m else matched_kw).strip("的与和及有加")
            # 「两个在位传感器」里的数量词不属于设备名
            raw_label = _COUNT_PREFIX_RE.sub("", raw_label).strip("的与和及有加")
            if len(raw_label) > 16:
                raw_label = matched_kw
            if not raw_label or raw_label in seen_labels:
                continue
            seen_labels.add(raw_label)
            hint = _device_ascii_hint(raw_label, rule["default_id"])
            dev_id = _safe_ident(hint, rule["default_id"], used_dev_ids)

            io_pins: dict[str, str] = {}
            signals: list[dict[str, Any]] = []
            if rule.get("db_io"):
                io_pins = dict(rule["db_io"])
            else:
                for sig_def in rule["signals"]:
                    sig_name = _safe_ident(f"{sid}_{dev_id}_{sig_def['suffix']}", f"{sid}_{sig_def['suffix']}", used_sig_ids)
                    io_pins[sig_def["pin"]] = sig_name
                    signals.append({
                        "name": sig_name,
                        "pin": sig_def["pin"],
                        "suffix": sig_def["suffix"],
                        "dir": sig_def["dir"],
                        "type": sig_def["type"],
                        "component": rule["component"],
                        "label": f"{raw_label}{sig_def['desc']}",
                        "desc": sig_def["desc"],
                    })

            params: dict[str, Any] = {}
            if rule["driver"] == "actuator_2pos" and ("单感应" in text or "单反馈" in text):
                params["i_bSingleFeedback"] = True
            devices.append({
                "id": dev_id,
                "driver": rule["driver"],
                "label": raw_label,
                "component": rule["component"],
                "io_pins": io_pins,
                "signals": signals,
                "params": params,
            })

    return devices


def _match_io_preview(devices: list[dict[str, Any]], facts: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Compute non-mutating keyword match preview between planned signals and uploaded IO facts."""
    entries = list((facts or {}).get("io_entries") or [])
    if not entries:
        return []
    preview: list[dict[str, Any]] = []
    taken: set[str] = set()
    for dev in devices:
        for sig in dev.get("signals") or []:
            sig_label = str(sig.get("label") or "")
            sig_dir = sig.get("dir", "I")
            sig_type = sig.get("type", "Bool")
            best_score = 0.0
            best_entry: dict[str, Any] | None = None
            for entry in entries:
                addr = str(entry.get("logical_address") or "").upper()
                if not addr or addr in taken:
                    continue
                if entry.get("dir") != sig_dir:
                    continue
                etype = str(entry.get("data_type") or "Bool")
                if sig_type != etype and not (sig_type == "Bool" and etype == "Bool"):
                    continue
                score, _reason = blueprint_io_binder._score_candidate(
                    sig["name"], sig_label, dev["component"], "", entry
                )
                if score > best_score:
                    best_score = score
                    best_entry = entry
            if best_entry is not None and best_score >= 0.30:
                addr = str(best_entry["logical_address"]).upper()
                taken.add(addr)
                preview.append({
                    "signal": sig["name"],
                    "dir": sig_dir,
                    "label": sig_label,
                    "address": addr,
                    "tag_name": best_entry.get("name", ""),
                    "source_file": best_entry.get("source_file", ""),
                    "score": round(best_score, 3),
                })
    return preview


def _build_station_steps_from_devices(
    sid: str,
    devices: list[dict[str, Any]],
    *,
    has_upstream: bool = False,
    has_downstream: bool = False,
    upstream_req: str = "ReadyIn",
    upstream_ack: str = "Ack",
    downstream_req: str = "Ready",
    downstream_ack: str = "AckIn",
    use_stop_step: bool = False,
    alarm_reaction: str = "abort",
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Synthesize deterministic cyclic step sequence & ports for a station from its CM devices."""
    ports: dict[str, dict[str, str]] = {}
    if has_upstream:
        ports[upstream_req] = {"direction": "in", "type": "Bool", "label": "上游就绪请求"}
        ports[upstream_ack] = {"direction": "out", "type": "Bool", "label": "下游接收回执"}
    if has_downstream:
        ports[downstream_req] = {"direction": "out", "type": "Bool", "label": "本工位完成请求"}
        ports[downstream_ack] = {"direction": "in", "type": "Bool", "label": "下游接收回执"}

    steps: list[dict[str, Any]] = []
    start_cond = f"Port.{upstream_req}" if has_upstream else "Host.Start"
    steps.append({
        "step": 0,
        "name": "等待任务" if not has_upstream else "等待上游交接",
        "when": [{"if": start_cond, "goto": 10}],
    })

    step_no = 10
    if has_upstream:
        steps.append({
            "step": step_no,
            "name": "接收并回执",
            "do": [{"set": f"Port.{upstream_ack}", "value": True}],
            "wait": f"NOT Port.{upstream_req}",
            "then": [{"set": f"Port.{upstream_ack}", "value": False}],
            "next": step_no + 10,
        })
        step_no += 10

    # Wait on digital sensors / analog thresholds first if present
    sensor_devs = [d for d in devices if d["driver"] == "digital_sensor"]
    for sdev in sensor_devs:
        steps.append({
            "step": step_no,
            "name": f"等待{sdev['label']}",
            "wait": f"{sdev['id']}.Active",
            "timeout_ms": 5000,
            "on_timeout": {
                "alarm": {
                    "component": sdev["component"],
                    "problem": "条件不满足",
                    "device": sdev["id"],
                    **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                }
            },
            "next": step_no + 10,
        })
        step_no += 10

    # Forward / work actions for actuators, valves, motors, servos, process devices
    work_devs = [d for d in devices if d["driver"] != "digital_sensor"]
    for wdev in work_devs:
        drv = wdev["driver"]
        if drv == "actuator_2pos":
            steps.append({
                "step": step_no,
                "name": f"{wdev['label']}动作到位",
                "do": [{"call": f"{wdev['id']}.A"}],
                "wait": f"{wdev['id']}.AtA",
                "timeout_ms": 5000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        elif drv == "valve_1sol":
            steps.append({
                "step": step_no,
                "name": f"{wdev['label']}工作",
                "do": [{"call": f"{wdev['id']}.Work"}],
                "wait": f"{wdev['id']}.AtWork",
                "timeout_ms": 4000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        elif drv == "motor_dol":
            steps.append({
                "step": step_no,
                "name": f"启动{wdev['label']}",
                "do": [{"call": f"{wdev['id']}.Fwd"}],
                "wait": f"{wdev['id']}.Running",
                "timeout_ms": 3000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        elif drv == "servo_axis":
            steps.append({
                "step": step_no,
                "name": f"{wdev['label']}定位",
                "do": [{"call": f"{wdev['id']}.MoveAbs", "args": [100.0, 50.0]}],
                "wait": f"{wdev['id']}.InPos",
                "timeout_ms": 15000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        elif drv == "process_device":
            steps.append({
                "step": step_no,
                "name": f"执行{wdev['label']}",
                "do": [{"call": f"{wdev['id']}.Start", "args": [1]}],
                "wait": f"{wdev['id']}.Done",
                "when": [
                    {
                        "if": f"{wdev['id']}.Ng",
                        "alarm": {
                            "component": wdev["component"],
                            "problem": "识别不符",
                            "device": wdev["id"],
                            **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                        },
                    }
                ],
                "timeout_ms": 10000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        elif drv == "analog_in":
            steps.append({
                "step": step_no,
                "name": f"检查{wdev['label']}量程",
                "wait": f"NOT {wdev['id']}.HiHi AND NOT {wdev['id']}.LoLo",
                "timeout_ms": 3000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "数据非法",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        elif drv == "robot_job":
            steps.append({
                "step": step_no,
                "name": f"执行{wdev['label']}作业",
                "do": [{"call": f"{wdev['id']}.RunJob", "args": [1, 1]}],
                "wait": f"{wdev['id']}.Done",
                "timeout_ms": 20000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
        step_no += 10

    # If station had zero devices at all, insert a placeholder production step
    if not sensor_devs and not work_devs:
        steps.append({
            "step": step_no,
            "name": "工站节拍执行",
            "placeholder": True,
            "after": "T#500ms",
            "next": step_no + 10,
        })
        step_no += 10

    # Return / stop outputs at end of cycle
    cleanup_calls: list[dict[str, Any]] = []
    for wdev in reversed(work_devs):
        drv = wdev["driver"]
        if drv == "actuator_2pos":
            steps.append({
                "step": step_no,
                "name": f"{wdev['label']}复位",
                "do": [{"call": f"{wdev['id']}.B"}],
                "wait": f"{wdev['id']}.AtB",
                "timeout_ms": 5000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
                        "device": wdev["id"],
                        **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                    }
                },
                "next": step_no + 10,
            })
            cleanup_calls.append({"call": f"{wdev['id']}.B"})
            step_no += 10
        elif drv == "valve_1sol":
            cleanup_calls.append({"call": f"{wdev['id']}.Home"})
        elif drv == "motor_dol":
            cleanup_calls.append({"call": f"{wdev['id']}.Stop"})
        elif drv == "servo_axis":
            cleanup_calls.append({"call": f"{wdev['id']}.Stop"})
        elif drv == "process_device":
            cleanup_calls.append({"call": f"{wdev['id']}.Abort"})

    if cleanup_calls and not has_downstream:
        steps.append({
            "step": step_no,
            "name": "输出归位",
            "do": cleanup_calls,
            "next": 0,
        })
    elif has_downstream:
        steps.append({
            "step": step_no,
            "name": "发出完成交接",
            "do": [*cleanup_calls, {"set": f"Port.{downstream_req}", "value": True}],
            "wait": f"Port.{downstream_ack}",
            "next": step_no + 10,
        })
        steps.append({
            "step": step_no + 10,
            "name": "撤回完成请求",
            "do": [{"set": f"Port.{downstream_req}", "value": False}],
            "wait": f"NOT Port.{downstream_ack}",
            "next": 0,
        })
    else:
        # Patch last production step next -> 0 cleanly
        steps[-1]["next"] = 0

    reset_calls: list[dict[str, Any]] = []
    for wdev in devices:
        if wdev["driver"] in {"actuator_2pos", "valve_1sol", "motor_dol", "analog_in", "servo_axis", "process_device"}:
            reset_calls.append({"call": f"{wdev['id']}.Reset"})

    if use_stop_step:
        steps.append({
            "step": 900,
            "name": "受控停止",
            "no_guard": True,
            "do": cleanup_calls,
            "next": 0,
        })

    fault_do = [*cleanup_calls, *reset_calls]
    steps.append({
        "step": 999,
        "name": "故障停机与复位",
        "no_guard": True,
        **({"do": fault_do} if fault_do else {}),
        "when": [{"if": "NOT Alarm.Active", "goto": 0}],
    })
    return steps, ports


# ------------------------------------------------- 调度节点 + 物理工位（工位类型与实例）

# 调度节点只发请求、等回执；物理工位各有自己的步序，对调度节点暴露“服务”（动作 + 完成状态）。
# 同型的物理工位是一份步序（工位类型）的多个实例：步骤只写一次，实例各有工位号、名字和接线。

_PROCESS_NAME_RE = re.compile(
    r"process(?:\s*节点)?|单元调度(?:节点)?|调度(?:节点|工站|站)?|主控(?:节点)?|总控(?:节点)?",
    re.IGNORECASE,
)
_STATION_ID_RE = re.compile(r"(?<![A-Za-z0-9_])(ST\d{1,4})(?![A-Za-z0-9_])", re.IGNORECASE)
_COUNT_PREFIX_RE = re.compile(r"^(?:总共|一共|共有|共|设有|配有|包括)?\s*([一二两三四五六七八九十]{1,3}|\d+)\s*[个台座套组条处]")
# 「协调两个工具位」：数量夹在动词后面，数量之前的都不是工位名；「ST01 组装站」里的 01 是编号，不是数量
_COUNT_IN_NAME_RE = re.compile(
    r"(?:总共|一共|共有|共|设有|配有|包括)?(?<![A-Za-z0-9_])\s*(\d{1,3}|[一二两三四五六七八九十]{1,3})\s*[个台座套组条处]"
)
# 「共有 4 个装配工位」：数量写在工位名前面，数字和量词之间还可能有空格
_COUNT_BEFORE_RE = re.compile(
    r"(?:总共|一共|共有|共|设有|配有|分为|分成|包括|有)?\s*(?<![A-Za-z0-9_])(\d{1,3}|[一二两三四五六七八九十]{1,3})\s*$"
)
_MEASURE_WORD_RE = re.compile(r"^[个台座套组条处]")
_TRAILING_NUMBER_RE = re.compile(r"[\s_\-]*(\d+)$")
_CN_COUNTS = {"一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WORKSTATION_SUFFIXES = (
    "工位|工站|站|单元|换电位|作业位|附件位|上料位|下料位|缓存位|暂存位|装配位|检测位|装夹位|取料位|放料位|待料位|过渡位|工具位"
)
_WORKSTATION_NAME_RE = re.compile(rf"[\u4e00-\u9fffA-Za-z0-9_]{{0,12}}(?:{_WORKSTATION_SUFFIXES})")
_WORKSTATION_SUFFIX_RE = re.compile(rf"(?:{_WORKSTATION_SUFFIXES})$")
# 这些“…工位 / …站”是在说类别，不是某个具体的工位
_GENERIC_STATION_PREFIXES = (
    "物理", "各", "每", "所有", "全部", "其它", "其他", "执行", "相邻", "上游", "下游", "同", "本", "该",
    "下述", "以下", "对应", "整体", "整个", "一个", "单个", "多个", "这个", "那个", "新的", "各台", "各条",
)
_NAME_REJECT_WORDS = ("各", "每", "所有", "全部", "请求", "调度", "协调", "控制", "管理", "包括", "包含", "需要", "要求")
_NAME_PREFIX_LIMIT = 6
_PROCESS_DEFAULT_ID = "ST00"
_PROCESS_DEFAULT_NAME = "单元调度"
_PROCESS_COMPONENT = "工位响应"
_TYPE_ID_PREFIX = "T"
# 故障 / 停止时让设备回原位的动作，和传统流水线生成保持一致
_HOME_ACTION = {
    "actuator_2pos": "B",
    "valve_1sol": "Home",
    "motor_dol": "Stop",
    "servo_axis": "Stop",
    "process_device": "Abort",
}
_RESET_DRIVERS = {"actuator_2pos", "valve_1sol", "motor_dol", "analog_in", "servo_axis", "process_device"}


def _count_value(token: str) -> int:
    """「4」「四」「十二」「二十」→ 数量；认不出是 0。"""
    if token.isdigit():
        return int(token)
    if "十" in token:
        left, _, right = token.partition("十")
        return (_CN_COUNTS.get(left, 1) if left else 1) * 10 + (_CN_COUNTS.get(right, 0) if right else 0)
    return _CN_COUNTS.get(token, 0)


def _station_count(name: str) -> tuple[int, str]:
    """「三个工具位」→ (3, 工具位)；「工具位 2」→ (1, 工具位 2)；「有三个工具位」→ (3, 工具位)。"""
    count = 1
    base = re.sub(r"^[有为是]+", "", name.strip())
    match = _COUNT_PREFIX_RE.match(base)
    if match:
        count = _count_value(match.group(1))
        base = base[match.end():].strip()
    return (count if count > 0 else 1), base


def _counted_name(name: str) -> tuple[int, str]:
    """「三个工具位」「协调两个工具位」→ (数量, 去掉数量的工位名)。"""
    found = _COUNT_IN_NAME_RE.search(name)
    if found and found.start() > 0:
        name = name[found.start():]
    return _station_count(name)


def _plausible_station_name(name: str) -> bool:
    """「上料工位」「换电位」是一个工位；「按任务依次请求各工位」只是在说工位这个类别。"""
    prefix = _WORKSTATION_SUFFIX_RE.sub("", _counted_name(name)[1])
    if not prefix:
        # 光秃秃的「工位 / 站 / 单元」是类别词；「换电位」这种本身就是一个工位的名字
        return _counted_name(name)[1] not in {"工位", "工站", "站", "单元"}
    if len(prefix) > _NAME_PREFIX_LIMIT or prefix.startswith(_GENERIC_STATION_PREFIXES):
        return False
    return not any(word in prefix for word in _NAME_REJECT_WORDS)


def _station_base_name(name: str) -> str:
    """同类工位的名字只差结尾的编号：去掉编号就是工位类型的名字。"""
    return _TRAILING_NUMBER_RE.sub("", name).strip() or name.strip()


def _safe_station_id(candidate: Any, fallback: str, used: set[str]) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "", str(candidate or "")).upper()
    if not cleaned or not re.match(r"^[A-Z_]", cleaned) or cleaned in used:
        cleaned = fallback
    index = 2
    base = cleaned
    while cleaned in used:
        cleaned = f"{base}{index}"
        index += 1
    used.add(cleaned)
    return cleaned


def _process_prompt_plan(text: str) -> dict[str, Any] | None:
    """Find the process node and the physical workstations in a prompt, in order of appearance.

    Returns ``None`` when no process node is mentioned (the classic adjacent-handshake line applies).
    """
    taken: list[tuple[int, int]] = []
    markers: list[dict[str, Any]] = []

    def free(span: tuple[int, int]) -> bool:
        return all(span[1] <= start or span[0] >= end for start, end in taken)

    for match in _PROCESS_NAME_RE.finditer(text):
        if free(match.span()):
            markers.append({"pos": match.start(), "end": match.end(), "kind": "process", "name": match.group(0)})
            taken.append(match.span())
    for match in _STATION_ID_RE.finditer(text):
        if free(match.span()):
            markers.append({"pos": match.start(), "end": match.end(), "kind": "id", "id": match.group(1).upper()})
            taken.append(match.span())
    has_process = any(item["kind"] == "process" for item in markers)
    pos = 0
    while (match := _WORKSTATION_NAME_RE.search(text, pos)) is not None:
        pos = match.end()
        if not free(match.span()):
            # 「单元调度协调两个工具位」：名字把前面的调度节点也带上了，往后挪一个字再找
            pos = match.start() + 1
            continue
        if not _plausible_station_name(match.group(0)):
            continue
        name, start = match.group(0), match.start()
        counted = _COUNT_BEFORE_RE.search(text[:start])
        measure = _MEASURE_WORD_RE.match(name)
        if counted and measure:
            name, start = name[measure.end():], counted.start()
            count, base = _count_value(counted.group(1)), name.strip()
        else:
            count, base = _counted_name(name)
        numbered = bool(
            re.search(r"(?<![A-Za-z0-9_])ST\d{1,4}\s*$", text[:match.start()], re.IGNORECASE)
            or re.match(r"\s*\d{1,3}(?![A-Za-z0-9_])", text[match.end():])
        )
        # 「一个装配单元：调度节点负责…」说的是整个单元。有调度节点时，不带数量的「…单元」是容器，不是工位
        if has_process and base.endswith("单元") and count < 2 and not numbered:
            continue
        markers.append({"pos": start, "end": match.end(), "kind": "name", "name": base, "count": count})
        taken.append((start, match.end()))
    if not has_process:
        return None

    markers.sort(key=lambda item: item["pos"])
    # 「ST01 上料工位：…」里的编号和名字是同一个工站
    entries: list[dict[str, Any]] = []
    index = 0
    while index < len(markers):
        marker = markers[index]
        nxt = markers[index + 1] if index + 1 < len(markers) else None
        if marker["kind"] == "id" and nxt is not None and nxt["kind"] != "id" and nxt["pos"] - marker["end"] <= 2:
            entries.append({**marker, "name": nxt["name"], "count": nxt.get("count", 1), "kind": nxt["kind"], "end": nxt["end"]})
            index += 2
        else:
            entries.append(dict(marker))
            index += 1
    # 「工具位 2：…」名字后面紧跟的编号是实例号，属于名字
    for entry in entries:
        digits = re.match(r"\s*(\d{1,3})(?![A-Za-z0-9_])", text[entry["end"]:])
        if entry["kind"] == "name" and digits:
            entry["name"] = f"{entry['name']}{digits.group(1)}"
            entry["end"] += digits.end()
    for position, entry in enumerate(entries):
        entry["text"] = text[entry["end"]:entries[position + 1]["pos"] if position + 1 < len(entries) else len(text)]
        entry["text"] = entry["text"].strip(" ：:，,。；;\n")

    process: dict[str, Any] | None = None
    station_entries: list[dict[str, Any]] = []
    for entry in entries:
        if entry["kind"] == "process":
            if process is None:
                process = {"id": entry.get("id") or _PROCESS_DEFAULT_ID, "name": entry["name"] or _PROCESS_DEFAULT_NAME, "text": entry["text"]}
            else:
                process["text"] = f"{process['text']}；{entry['text']}"
        else:
            station_entries.append(entry)
    assert process is not None
    if not station_entries:
        # 只说了调度节点和一堆设备：剩下的描述当成一个主工位
        station_entries = [{"id": None, "name": "主加工工位", "text": text, "kind": "name"}]

    used_ids = {process["id"], *(entry["id"] for entry in station_entries if entry.get("id"))}
    stations: list[dict[str, Any]] = []
    for entry in station_entries:
        name = entry.get("name") or ""
        count, base = _station_count(name)
        stations.append({
            "id": entry.get("id"),
            "name": name,
            "base": _station_base_name(base),
            "count": max(count, int(entry.get("count") or 0)),
            "text": entry["text"],
        })
    # 没写编号的工位按出现顺序取第一个空着的编号
    for idx, item in enumerate(stations, 1):
        if not item["id"]:
            free_no = 1
            while f"ST{free_no:02d}" in used_ids:
                free_no += 1
            item["id"] = f"ST{free_no:02d}"
            used_ids.add(item["id"])
    return {"process": process, "stations": stations}


def _placeholder_service() -> dict[str, Any]:
    """A workstation whose devices were not recognised still gets one timed service the process node can request."""
    return {
        "key": "Cycle", "device": "", "name": "Cycle", "title": "工位节拍", "action": None, "args": [],
        "done": None, "phase": "forward", "timeout_ms": None, "problem": "条件不满足",
        "alarm_expr": None, "alarm_problem": None, "after": "T#500ms", "component": "工位节拍",
    }


def _device_services(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Services a workstation exposes for its devices, from the shared driver templates."""
    services: list[dict[str, Any]] = []
    for dev in devices:
        rule = next((item for item in _DEVICE_PATTERNS if item["driver"] == dev["driver"]), None)
        for template in (rule or {}).get("services") or []:
            done = template.get("done")
            done_expr = None
            if done:
                done_expr = f"{dev['id']}.{done}" if not done.startswith("NOT ") else f"NOT {dev['id']}.{done[4:]}"
            alarm_when, problem = template.get("alarm_when") or (None, None)
            services.append({
                "key": f"{dev['id']}_{template['name']}",
                "device": dev["id"],
                "name": template["name"],
                "title": f"{dev['label']}{template['label']}",
                "action": template.get("action"),
                "args": list(template.get("args") or []),
                "done": done_expr,
                "phase": template.get("phase", "forward"),
                "timeout_ms": template.get("timeout_ms"),
                "problem": template.get("problem", "动作超时"),
                "alarm_expr": f"{dev['id']}.{alarm_when[0]}" if alarm_when else None,
                "alarm_problem": alarm_when[1] if alarm_when else None,
            })
    return services


def _service_ports(service: dict[str, Any]) -> tuple[str, str]:
    return f"{service['key']}_Req", f"{service['key']}_Done"


def _call_entry(instance: dict[str, Any], service: dict[str, Any]) -> dict[str, Any]:
    """One request from the process node to a workstation instance."""
    return {
        "station": instance["id"],
        "station_name": instance["name"],
        "number": instance["number"],
        "service": service["key"],
        "title": f"{instance['name']} {service['title']}",
        # 工位里的动作有自己的超时；调度节点多等一会儿，等不到就报“工位无响应”，附加码是工位号
        "timeout_ms": (service.get("timeout_ms") or 10000) + 2000,
    }


def _default_calls(types: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Call order when the prompt does not say: every instance's forward services in order, then the return services back."""
    calls: list[dict[str, Any]] = []

    def add(instance: dict[str, Any], phase: str) -> None:
        station_type = next(st for st in types if any(inst["id"] == instance["id"] for inst in st["instances"]))
        for service in station_type["services"]:
            if service["phase"] == phase:
                calls.append(_call_entry(instance, service))

    instances = [inst for st in types for inst in st["instances"]]
    for instance in instances:
        add(instance, "forward")
    for instance in reversed(instances):
        add(instance, "return")
    return calls


def _build_service_station_steps(
    services: list[dict[str, Any]],
    devices: list[dict[str, Any]],
    *,
    use_stop_step: bool = False,
    alarm_reaction: str = "abort",
) -> list[dict[str, Any]]:
    """A workstation that answers the process node: idle → requested service → acknowledge → idle."""
    reaction = {"reaction": alarm_reaction} if alarm_reaction != "abort" else {}

    idle_handlers = [{"if": f"Port.{service['key']}_Req", "goto": 10 + 2 * idx} for idx, service in enumerate(services)]
    steps: list[dict[str, Any]] = [{"step": 0, "name": "空闲", **({"when": idle_handlers} if idle_handlers else {})}]
    for idx, service in enumerate(services):
        dev = next((item for item in devices if item["id"] == service["device"]), None)
        component = dev["component"] if dev else service["component"]
        number = 10 + 2 * idx
        action: dict[str, Any] = {"step": number, "name": service["title"]}
        if service["action"]:
            action["do"] = [{"call": f"{service['device']}.{service['action']}", **({"args": service["args"]} if service["args"] else {})}]
        if service.get("after"):
            action["after"] = service["after"]
            if not service.get("device") and service["key"] == "Cycle":
                action["placeholder"] = True
        elif service["done"]:
            action["wait"] = service["done"]
        if service["timeout_ms"]:
            action["timeout_ms"] = service["timeout_ms"]
            action["on_timeout"] = {"alarm": {"component": component, "problem": service["problem"], **({"device": service["device"]} if service.get("device") else {}), **reaction}}
        if service["alarm_expr"]:
            action["when"] = [{"if": service["alarm_expr"], "alarm": {"component": component, "problem": service["alarm_problem"] or "识别不符", **({"device": service["device"]} if service.get("device") else {}), **reaction}}]
        action["next"] = number + 1
        steps.append(action)
        steps.append({
            "step": number + 1,
            "name": f"{service['title']}完成回执",
            "do": [{"set": f"Port.{service['key']}_Done", "value": True}],
            "wait": f"NOT Port.{service['key']}_Req",
            "then": [{"set": f"Port.{service['key']}_Done", "value": False}],
            "next": 0,
        })

    home_calls = [{"call": f"{dev['id']}.{_HOME_ACTION[dev['driver']]}"} for dev in devices if dev["driver"] in _HOME_ACTION]
    reset_calls = [{"call": f"{dev['id']}.Reset"} for dev in devices if dev["driver"] in _RESET_DRIVERS]
    drop_acks = [{"set": f"Port.{service['key']}_Done", "value": False} for service in services]
    if use_stop_step:
        steps.append({"step": 900, "name": "受控停止", "no_guard": True, "do": [*home_calls, *drop_acks], "next": 0})
    fault_do = [*home_calls, *reset_calls, *drop_acks]
    steps.append({
        "step": 999,
        "name": "故障停机与复位",
        "no_guard": True,
        **({"do": fault_do} if fault_do else {}),
        "when": [{"if": "NOT Alarm.Active", "goto": 0}],
    })
    return steps


def _name_then(name: str, word: str) -> str:
    """「工具位回执撤销」「工位 1 回执撤销」：名字以数字或字母结尾时中间补一个空格。"""
    return f"{name} {word}" if name[-1:].isascii() else f"{name}{word}"


def _build_process_steps(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The process node: per call, raise the request and wait for the acknowledge, then let the handshake settle."""
    steps: list[dict[str, Any]] = [{"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]}]
    for idx, call in enumerate(calls):
        number = 10 + 2 * idx
        last = idx == len(calls) - 1
        request = f"Port.{call['station']}_{call['service']}_Req"
        done = f"Port.{call['station']}_{call['service']}_Done"
        steps.append({
            "step": number,
            "name": f"请求{call['title']}",
            "do": [{"set": request, "value": True}],
            "wait": done,
            "timeout_ms": call["timeout_ms"],
            "on_timeout": {"alarm": {"component": _PROCESS_COMPONENT, "problem": "动作超时", "extra": call["number"]}},
            "then": [{"set": request, "value": False}],
            "next": number + 1,
        })
        steps.append({
            "step": number + 1,
            "name": _name_then(f"等待{call['station_name']}", "回执撤销"),
            "wait": f"NOT {done}",
            "next": 0 if last else number + 2,
        })
    if not calls:
        steps.append({"step": 10, "name": "节拍执行", "after": "T#500ms", "placeholder": True, "next": 0})
    drop_requests = [{"set": f"Port.{call['station']}_{call['service']}_Req", "value": False} for call in calls]
    steps.append({
        "step": 999,
        "name": "故障停机与复位",
        "no_guard": True,
        **({"do": drop_requests} if drop_requests else {}),
        "when": [{"if": "NOT Alarm.Active", "goto": 0}],
    })
    return steps


def _process_craft_plan(
    segments: dict[str, Any],
    answers: dict[str, Any],
    *,
    prompt: str = "",
    project_name: str = "AF_Cell",
    registry_text: str = "",
) -> dict[str, Any]:
    """Deterministic plan: process node + workstation types (one step sequence each) + their instances."""
    catalog = load_driver_catalog(registry_text)
    text = str(prompt or "").strip()
    stop_step = 900 if str(answers.get("safety_reaction") or "") == "stop" else None

    used_sig_ids: set[str] = set()
    used_ids = {segments["process"]["id"]}

    def extract(dev_text: str, sid: str) -> list[dict[str, Any]]:
        found = _extract_devices_from_text(dev_text, sid, catalog, set(), used_sig_ids)
        if not found and len(segments["stations"]) == 1:
            found = _extract_devices_from_text(text, sid, catalog, set(), used_sig_ids)
        if str(answers.get("cylinder_feedback") or "") == "single":
            for dev in found:
                if dev["driver"] == "actuator_2pos":
                    dev.setdefault("params", {})["i_bSingleFeedback"] = True
        return found

    # 名字只差编号的工位先归成一组：并列写出来的几个工位，设备描述通常只跟在这串的最后
    groups: list[dict[str, Any]] = []
    for item in segments["stations"]:
        group = next((candidate for candidate in groups if candidate["base"] == item["base"]), None)
        if group is None:
            group = {"base": item["base"], "items": []}
            groups.append(group)
        group["items"].append(item)

    types: list[dict[str, Any]] = []
    next_instance = 0
    for group in groups:
        per_item = [extract(item["text"], item["id"]) for item in group["items"]]
        if any(not devices for devices in per_item):
            # 有的没写设备：同组共用一份设备描述
            merged = extract("；".join(item["text"] for item in group["items"] if item["text"]), group["items"][0]["id"])
            per_item = [merged] * len(group["items"])
        buckets: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        for item, devices in zip(group["items"], per_item):
            signature = tuple(dev["driver"] for dev in devices)
            bucket = next((b for b in buckets if tuple(d["driver"] for d in b[0]) == signature), None)
            if bucket is None:
                buckets.append((devices, [item]))
            else:
                bucket[1].append(item)
        for devices, items in buckets:
            station_type = {
                "id": f"{_TYPE_ID_PREFIX}{len(types) + 1:02d}",
                "name": group["base"] or items[0]["name"] or items[0]["id"],
                "base_name": group["base"],
                "devices": devices,
                "services": _device_services(devices) or [_placeholder_service()],
                "instances": [],
            }
            types.append(station_type)
            for item in items:
                trailing = _TRAILING_NUMBER_RE.search(item["name"])
                for k in range(item["count"]):
                    next_instance += 1
                    station_type["instances"].append({
                        "id": _safe_station_id(item["id"] if item["count"] == 1 else f"ST{next_instance:02d}", f"ST{next_instance:02d}", used_ids),
                        "name": (item["name"] or group["base"]) if item["count"] == 1 else f"{group['base']} {k + 1}",
                        "number": int(trailing.group(1)) + k if trailing else None,
                    })

    instances = [inst for st in types for inst in st["instances"]]
    numbers = [inst["number"] for inst in instances]
    # 名字里的编号直接当工位号；缺号、重号或占了 0（单元级）时改按出现顺序编号
    if any(number is None for number in numbers) or len(set(numbers)) != len(numbers) or 0 in numbers:
        for position, inst in enumerate(instances, 1):
            inst["number"] = position

    return {
        "project_name": _cell_identifier(project_name),
        "title": project_name,
        "af_version": "3.0",
        "structure": "process",
        "unit": "Unit1",
        "process": {
            "id": segments["process"]["id"],
            "name": segments["process"]["name"],
            "number": 0,
            "unit": "Unit1",
            "em_index": 0,
        },
        "stations": [
            {
                "id": st["id"],
                "name": st["name"],
                "number": st["instances"][0]["number"],
                "unit": "Unit1",
                "fault_step": 999,
                "stop_step": stop_step,
                "instances": [dict(inst) for inst in st["instances"]],
                "devices": st["devices"],
                "services": st["services"],
            }
            for st in types
        ],
        "calls": _default_calls(types),
        "handshakes": [],
        "allocations": {},
    }


def _line_craft_plan(
    prompt: str,
    facts: dict[str, Any] | None = None,
    answers: dict[str, Any] | None = None,
    *,
    project_name: str = "AF_Cell",
    registry_text: str = "",
) -> dict[str, Any]:
    """Build a deterministic, verifiable craft plan dict from natural language + parsed doc facts."""
    catalog = load_driver_catalog(registry_text)
    ans = dict(answers or {})
    text = str(prompt or "").strip()
    segments = _split_station_clauses(text)

    used_dev_ids: set[str] = set()
    used_sig_ids: set[str] = set()

    # Determine AF V3.0 Unit/EM layout
    layout_mode = str(ans.get("layout_mode") or "").strip().lower()
    if not layout_mode:
        if any(tok in text.lower() for tok in ("em0", "多em", "同一unit", "单unit")):
            layout_mode = "multi_em"
        else:
            layout_mode = "multi_em" if len(segments) > 1 and "分unit" not in text.lower() else "multi_unit"

    # Determine safety reaction
    safety_reaction = str(ans.get("safety_reaction") or "").strip().lower()
    if not safety_reaction:
        if any(tok in text.lower() for tok in ("受控停止", "stop_step", "安全门", "光栅", "stop")):
            safety_reaction = "stop"
        else:
            safety_reaction = "abort"

    shared_requested = bool(ans.get("shared_em")) or any(
        tok in text for tok in ("共享", "Allocation", "互斥占用", "复用")
    )

    stations_plan: list[dict[str, Any]] = []
    for idx, seg in enumerate(segments):
        sid = seg["id"]
        devices = _extract_devices_from_text(seg["text"], sid, catalog, used_dev_ids, used_sig_ids)
        if not devices and idx == 0 and len(segments) == 1:
            devices = _extract_devices_from_text(text, sid, catalog, used_dev_ids, used_sig_ids)

        if ans.get("cylinder_feedback") == "single":
            for d in devices:
                if d["driver"] == "actuator_2pos":
                    d.setdefault("params", {})["i_bSingleFeedback"] = True

        unit_name = "Unit1" if layout_mode == "multi_em" else f"Unit{idx + 1}"
        em_idx = idx if layout_mode == "multi_em" else 0
        shared = bool(shared_requested and len(segments) > 1 and idx == len(segments) - 1)
        stations_plan.append({
            "id": sid,
            "number": idx + 1,
            "name": seg["name"],
            "unit": unit_name,
            "em_index": em_idx,
            "shared": shared,
            "stop_step": 900 if safety_reaction == "stop" else None,
            "fault_step": 999,
            "devices": devices,
        })

    # Handshakes between adjacent stations
    handshakes: list[dict[str, Any]] = []
    for idx in range(len(stations_plan) - 1):
        up = stations_plan[idx]["id"]
        dn = stations_plan[idx + 1]["id"]
        handshakes.append({
            "id": "Transfer" if len(stations_plan) == 2 else f"Transfer_{idx + 1}",
            "relation": "工件交接",
            "from": up,
            "to": dn,
            "request_port": "Ready" if idx == 0 else f"ReadyTo{dn}",
            "target_req_port": "ReadyIn" if idx == 0 else f"ReadyFrom{up}",
            "ack_port": "Ack" if idx == 0 else f"AckTo{up}",
            "target_ack_port": "AckIn" if idx == 0 else f"AckFrom{dn}",
        })

    # Safety DB contract (DataFromSafety / DataFromStandard)
    safety_inputs: dict[str, str] = {}
    safety_outputs: dict[str, str] = {}
    if safety_reaction == "stop" or any(tok in text for tok in ("急停", "安全门", "光栅", "安全", "Safety")):
        safety_inputs["EStopOk"] = "Bool"
        safety_inputs["SafetyDoorClosed"] = "Bool"
        safety_outputs["PlcSafeReady"] = "Bool"

    # Allocations for shared EMs
    allocations: dict[str, list[str]] = {}
    if shared_requested and len(stations_plan) > 1:
        shared_st = next((s for s in stations_plan if s.get("shared")), stations_plan[-1])
        allocations[shared_st["id"]] = [s["id"] for s in stations_plan if s["id"] != shared_st["id"]]

    # Host comm summary incorporating uploaded host_comm facts if present
    host_params: dict[str, dict[str, Any]] = {
        "CycleTimeoutMs": {"type": "Int", "default": "10000", "label": "节拍超时时间(ms)"},
    }
    host_status: dict[str, dict[str, Any]] = {
        "State": {"type": "Int", "value": "StepState", "label": "工站状态"},
        "Step": {"type": "Int", "value": "Step", "label": "当前步号"},
    }
    for hc in (facts or {}).get("host_comm") or []:
        fname = str(hc.get("field_name") or "").strip()
        if not fname:
            continue
        try:
            check_identifier(fname, fname)
        except SpecError:
            continue
        dtype = str(hc.get("data_type") or "Bool")
        if dtype not in SCL_TYPES:
            continue
        direction = str(hc.get("direction") or "status").lower()
        label = str(hc.get("comment") or hc.get("label") or fname)
        if direction == "param":
            host_params[fname] = {"type": dtype, "default": blueprint_io_binder._default_for_type(dtype), "label": label}
        elif direction == "status":
            host_status[fname] = {
                "type": dtype,
                "value": blueprint_io_binder._default_for_type(dtype),
                "label": label,
                "owner_station": stations_plan[0]["id"],
            }

    all_devices = [d for st in stations_plan for d in st["devices"]]
    matched_preview = _match_io_preview(all_devices, facts)

    clarifications: list[dict[str, Any]] = []
    if "safety_reaction" not in ans and not any(tok in text.lower() for tok in ("受控停止", "stop_step")):
        clarifications.append({
            "id": "safety_reaction",
            "question": "异常或安全停机策略如何配置？",
            "default": safety_reaction,
            "options": [
                {"id": "stop", "label": "安全停机 (stop_step=900)", "description": "生成受控停止路径并挂接 DataFromSafety/DataFromStandard"},
                {"id": "abort", "label": "故障中止 (fault_step=999)", "description": "立即切至故障停机步等待人工复位"},
            ],
        })
    if "layout_mode" not in ans and len(stations_plan) > 1:
        clarifications.append({
            "id": "layout_mode",
            "question": "多工位在 AF V3.0 中的 Unit / EM 组织方式？",
            "default": layout_mode,
            "options": [
                {"id": "multi_em", "label": "同 Unit 多 EM (Unit1 + EM0/EM1...)", "description": "共享单元级 OB100x 与统一模式状态管理"},
                {"id": "multi_unit", "label": "独立 Unit (Unit1 / Unit2...)", "description": "每个工位拥有独立 Unit 与单元模式状态"},
            ],
        })
    if "cylinder_feedback" not in ans and any(d["driver"] == "actuator_2pos" for d in all_devices):
        clarifications.append({
            "id": "cylinder_feedback",
            "question": "双电控气缸的磁性开关配置方式？",
            "default": "double",
            "options": [
                {"id": "double", "label": "双磁性开关 (伸出+缩回到位)", "description": "检测 AtA 与 AtB 两个物理传感器"},
                {"id": "single", "label": "单磁性开关 (i_bSingleFeedback)", "description": "仅检测伸出到位，缩回位由内部反相计算"},
            ],
        })

    return {
        "project_name": _cell_identifier(project_name),
        "title": project_name,
        "af_version": "3.0",
        "stations": stations_plan,
        "handshakes": handshakes,
        "safety": {
            "inputs": safety_inputs,
            "outputs": safety_outputs,
            "reaction": safety_reaction,
            "stop_step": 900 if safety_reaction == "stop" else None,
        },
        "allocations": allocations,
        "host_params": host_params,
        "host_status": host_status,
        "matched_io_preview": matched_preview,
        "clarifications": clarifications,
        "project_summary": (
            f"已识别 {len(stations_plan)} 个工位、{len(all_devices)} 个标准 CM 设备、"
            f"{sum(len(d.get('signals') or []) for d in all_devices)} 个逻辑 IO 信号"
            + (f"（预匹配 {len(matched_preview)} 条资料物理地址）" if matched_preview else "")
        ),
    }


def _structure_clarification(current: str) -> dict[str, Any]:
    return {
        "id": "structure_mode",
        "question": "多个工位之间怎么组织？",
        "default": current,
        "options": [
            {
                "id": "process",
                "label": "调度节点 + 物理工位",
                "description": "process 节点只发请求、等回执；每个物理工位有自己的步序，同型工位是一份步序的多个实例",
            },
            {
                "id": "line",
                "label": "相邻工位直接握手",
                "description": "上料站 → 加工站 → 下料站依次交接，没有单独的调度节点",
            },
        ],
    }


def _process_from_line_prompt(text: str) -> dict[str, Any]:
    """The user chose the process structure for a prompt that names stations but no process node."""
    stations = []
    for segment in _split_station_clauses(text):
        base = _station_base_name(_station_count(segment["name"])[1])
        stations.append({"id": segment["id"], "name": segment["name"], "base": base, "count": 1, "text": segment["text"]})
    return {
        "process": {"id": _PROCESS_DEFAULT_ID, "name": _PROCESS_DEFAULT_NAME, "text": ""},
        "stations": stations,
    }


def _process_plan_tail(plan: dict[str, Any], prompt: str, facts: dict[str, Any] | None, answers: dict[str, Any] | None) -> dict[str, Any]:
    """Safety interface, host interface and open questions, on top of a process-structure plan."""
    text = str(prompt or "").strip()
    ans = dict(answers or {})
    reaction = str(ans.get("safety_reaction") or "").strip().lower()
    if not reaction:
        reaction = "stop" if any(tok in text.lower() for tok in ("受控停止", "stop_step", "安全门", "光栅", "stop")) else "abort"
    safety_inputs: dict[str, str] = {}
    safety_outputs: dict[str, str] = {}
    if reaction == "stop" or any(tok in text for tok in ("急停", "安全门", "光栅", "安全", "Safety")):
        safety_inputs["EStopOk"] = "Bool"
        safety_inputs["SafetyDoorClosed"] = "Bool"
        safety_outputs["PlcSafeReady"] = "Bool"
    plan["safety"] = {"inputs": safety_inputs, "outputs": safety_outputs, "reaction": reaction, "stop_step": 900 if reaction == "stop" else None}
    for station_type in plan["stations"]:
        station_type["stop_step"] = plan["safety"]["stop_step"]

    owner = plan["process"]["id"]
    host_params: dict[str, dict[str, Any]] = {"CycleTimeoutMs": {"type": "Int", "default": "10000", "label": "节拍超时时间(ms)"}}
    host_status: dict[str, dict[str, Any]] = {
        "State": {"type": "Int", "value": "StepState", "label": "工站状态"},
        "Step": {"type": "Int", "value": "Step", "label": "调度节点当前步"},
    }
    for hc in (facts or {}).get("host_comm") or []:
        fname = str(hc.get("field_name") or "").strip()
        if not fname:
            continue
        try:
            check_identifier(fname, fname)
        except SpecError:
            continue
        dtype = str(hc.get("data_type") or "Bool")
        if dtype not in SCL_TYPES:
            continue
        direction = str(hc.get("direction") or "status").lower()
        label = str(hc.get("comment") or hc.get("label") or fname)
        if direction == "param":
            host_params[fname] = {"type": dtype, "default": blueprint_io_binder._default_for_type(dtype), "label": label}
        elif direction == "status":
            host_status[fname] = {"type": dtype, "value": blueprint_io_binder._default_for_type(dtype), "label": label, "owner_station": owner}
    plan["host_params"] = host_params
    plan["host_status"] = host_status

    all_devices = [dev for station_type in plan["stations"] for dev in station_type["devices"]]
    instances = [inst for station_type in plan["stations"] for inst in station_type["instances"]]
    used_tag_ids: set[str] = set()
    device_preview: list[dict[str, Any]] = []
    for station_type in plan["stations"]:
        for inst in station_type["instances"]:
            for dev in station_type["devices"]:
                tag_id = _allocate_device_id(inst["id"], dev["driver"], used_tag_ids)
                device_preview.append({
                    "device_id": tag_id,
                    "station": inst["id"],
                    "station_name": inst.get("name") or inst["id"],
                    "device": dev["id"],
                    "driver": dev["driver"],
                    "label": dev["label"],
                    "location": inst.get("name") or inst["id"],
                })
    plan["device_preview"] = device_preview
    plan["matched_io_preview"] = _match_io_preview(all_devices, facts)
    clarifications: list[dict[str, Any]] = []
    if "safety_reaction" not in ans and not any(tok in text.lower() for tok in ("受控停止", "stop_step")):
        clarifications.append({
            "id": "safety_reaction",
            "question": "异常或安全停机策略如何配置？",
            "default": reaction,
            "options": [
                {"id": "stop", "label": "安全停机 (stop_step=900)", "description": "生成受控停止路径并挂接 DataFromSafety/DataFromStandard"},
                {"id": "abort", "label": "故障中止 (fault_step=999)", "description": "立即切至故障停机步等待人工复位"},
            ],
        })
    if "cylinder_feedback" not in ans and any(dev["driver"] == "actuator_2pos" for dev in all_devices):
        clarifications.append({
            "id": "cylinder_feedback",
            "question": "双电控气缸的磁性开关配置方式？",
            "default": "double",
            "options": [
                {"id": "double", "label": "双磁性开关 (伸出+缩回到位)", "description": "检测 AtA 与 AtB 两个物理传感器"},
                {"id": "single", "label": "单磁性开关 (i_bSingleFeedback)", "description": "仅检测伸出到位，缩回位由内部反相计算"},
            ],
        })
    plan["clarifications"] = clarifications
    plan["project_summary"] = (
        f"调度节点 {plan['process']['name']} + {len(plan['stations'])} 类物理工位（{len(instances)} 个实例）、"
        f"{len(all_devices)} 个共用驱动的设备、{len(plan['calls'])} 次服务调用"
    )
    return plan


def _deterministic_craft_plan(
    prompt: str,
    facts: dict[str, Any] | None = None,
    answers: dict[str, Any] | None = None,
    *,
    project_name: str = "AF_Cell",
    registry_text: str = "",
) -> dict[str, Any]:
    """Deterministic plan in whichever structure the prompt asks for: process node + workstations, or an adjacent line."""
    text = str(prompt or "").strip()
    if not text:
        raise SpecError("请提供工艺描述或上传工艺资料后再分析蓝图", code="empty_prompt")
    ans = dict(answers or {})
    mode = str(ans.get("structure_mode") or "").strip().lower()
    segments = None if mode == "line" else _process_prompt_plan(text)
    if segments is None and mode == "process":
        segments = _process_from_line_prompt(text)
    if segments is not None:
        plan = _process_craft_plan(
            segments, ans, prompt=text, project_name=project_name, registry_text=registry_text or default_registry_text(),
        )
        return _process_plan_tail(plan, prompt, facts, ans)
    plan = _line_craft_plan(prompt, facts, answers, project_name=project_name, registry_text=registry_text)
    plan["structure"] = "line"
    if len(plan["stations"]) > 1 and "structure_mode" not in ans:
        plan["clarifications"].append(_structure_clarification("line"))
    return plan


def _normalize_devices(
    raw_devices: Any,
    catalog: dict[str, Any],
    prefix: str,
    used_dev_ids: set[str],
    used_sig_ids: set[str],
) -> list[dict[str, Any]]:
    """Devices proposed by the model, kept only when they are registry drivers with a known device pattern."""
    devices_out: list[dict[str, Any]] = []
    for dev in raw_devices or []:
        if not isinstance(dev, dict):
            continue
        drv = str(dev.get("driver") or "").strip()
        if drv not in catalog:
            continue
        rule = next((r for r in _DEVICE_PATTERNS if r["driver"] == drv), None)
        if rule is None:
            continue
        dev_id = _safe_ident(str(dev.get("id") or rule["default_id"]), rule["default_id"], used_dev_ids)
        label = str(dev.get("label") or rule["default_label"]).strip()
        io_pins: dict[str, str] = {}
        signals: list[dict[str, Any]] = []
        if rule.get("db_io"):
            io_pins = dict(rule["db_io"])
        else:
            for sig_def in rule["signals"]:
                sig_name = _safe_ident(f"{prefix}_{dev_id}_{sig_def['suffix']}", f"{prefix}_{sig_def['suffix']}", used_sig_ids)
                io_pins[sig_def["pin"]] = sig_name
                signals.append({
                    "name": sig_name,
                    "pin": sig_def["pin"],
                    "suffix": sig_def["suffix"],
                    "dir": sig_def["dir"],
                    "type": sig_def["type"],
                    "component": rule["component"],
                    "label": f"{label}{sig_def['desc']}",
                    "desc": sig_def["desc"],
                })
        devices_out.append({
            "id": dev_id,
            "driver": drv,
            "label": label,
            "component": rule["component"],
            "io_pins": io_pins,
            "signals": signals,
            "params": dict(dev.get("params") or {}),
        })
    return devices_out


def _normalize_services(raw_services: Any, devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Services the model listed for a workstation; each must be an action of one of its devices.

    模型没有列服务的设备按模板补上，保证每个设备都至少能被调度节点请求到。
    """
    by_id = {dev["id"]: dev for dev in devices}
    templates = _device_services(devices)
    out: list[dict[str, Any]] = []
    for item in raw_services or []:
        if not isinstance(item, dict):
            continue
        dev = by_id.get(str(item.get("device") or "").strip())
        if dev is None:
            continue
        name = str(item.get("name") or item.get("service") or "").strip()
        action = str(item.get("action") or "").strip()
        match = next(
            (
                svc for svc in templates
                if svc["device"] == dev["id"] and (
                    name in {svc["name"], f"{dev['id']}.{svc['name']}", svc["action"], svc["title"]}
                    or (not name and action == svc["action"])
                )
            ),
            None,
        )
        if match is None:
            continue
        out.append({**match, **({"title": str(item["label"]).strip()} if item.get("label") else {})})
    listed = {svc["device"] for svc in out}
    out.extend(svc for svc in templates if svc["device"] not in listed)
    return out or templates


def _normalize_calls(raw_calls: Any, types: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Call order proposed by the model: every entry must name an existing instance and one of its services."""
    by_type = {st["id"]: st for st in types}
    type_of = {inst["id"]: st for st in types for inst in st["instances"]}
    instance_of = {inst["id"]: inst for st in types for inst in st["instances"]}
    out: list[dict[str, Any]] = []
    for item in raw_calls or []:
        if not isinstance(item, dict):
            continue
        service_name = str(item.get("service") or "").strip()
        type_id = str(item.get("type") or "").strip()
        station_id = str(item.get("station") or item.get("instance") or "").strip()
        if type_id in by_type:
            # 指定了类型：each（或没写实例）就是每个实例各一次，否则只取点名的那个实例
            targets = [inst for inst in by_type[type_id]["instances"] if item.get("each") or not station_id or inst["id"] == station_id]
        else:
            targets = [instance_of[station_id]] if station_id in instance_of else []
        for inst in targets:
            service = next(
                (svc for svc in type_of[inst["id"]]["services"] if service_name in {svc["key"], svc["name"], svc["title"], f"{svc['device']}.{svc['name']}"}),
                None,
            )
            if service is not None:
                out.append(_call_entry(inst, service))
    return out


def _build_process_plan_from_raw(
    raw_plan: dict[str, Any],
    base: dict[str, Any],
    prompt: str,
    facts: dict[str, Any] | None,
    answers: dict[str, Any] | None,
    registry_text: str,
) -> dict[str, Any]:
    catalog = load_driver_catalog(registry_text)["drivers"]
    raw_stations = raw_plan.get("stations")
    if not isinstance(raw_stations, list) or not raw_stations:
        raise ValueError("no stations")
    process = dict(base["process"])
    if isinstance(raw_plan.get("process"), dict):
        proposed = str(raw_plan["process"].get("name") or "").strip()
        if proposed:
            process["name"] = proposed

    used_ids = {process["id"]}
    used_sig_ids: set[str] = set()
    candidates: list[dict[str, Any]] = []
    next_no = 0
    for idx, st in enumerate(raw_stations):
        if not isinstance(st, dict):
            continue
        raw_instances = [item for item in (st.get("instances") or []) if isinstance(item, dict)]
        instances: list[dict[str, Any]] = []
        if raw_instances:
            for item in raw_instances:
                next_no += 1
                number = item.get("number")
                instances.append({
                    "id": _safe_station_id(item.get("id"), f"ST{next_no:02d}", used_ids),
                    "name": str(item.get("name") or "").strip() or f"{st.get('name') or '工位'} {len(instances) + 1}",
                    "number": int(number) if isinstance(number, int) and not isinstance(number, bool) and number >= 0 else None,
                })
        else:
            next_no += 1
            name = str(st.get("name") or "").strip()
            trailing = _TRAILING_NUMBER_RE.search(name)
            instances.append({
                "id": _safe_station_id(st.get("id"), f"ST{next_no:02d}", used_ids),
                "name": name or f"ST{next_no:02d}",
                "number": int(trailing.group(1)) if trailing else None,
            })
        devices = _normalize_devices(st.get("devices"), catalog, instances[0]["id"], set(), used_sig_ids)
        services = _normalize_services(st.get("services"), devices) or [_placeholder_service()]
        candidates.append({
            "base_name": _station_base_name(_station_count(str(st.get("name") or instances[0]["name"]))[1]),
            "name": _station_count(str(st.get("name") or instances[0]["name"]))[1],
            "devices": devices,
            "services": services,
            "instances": instances,
        })
    if not candidates:
        raise ValueError("no usable stations")

    # 名字只差编号、设备也一样的工位是同一个类型：一份步序，多个实例
    types: list[dict[str, Any]] = []
    for candidate in candidates:
        signature = tuple(dev["driver"] for dev in candidate["devices"])
        existing = next(
            (st for st in types if st["base_name"] == candidate["base_name"] and tuple(d["driver"] for d in st["devices"]) == signature),
            None,
        )
        if existing is None:
            types.append({**candidate, "id": f"{_TYPE_ID_PREFIX}{len(types) + 1:02d}"})
        else:
            existing["instances"].extend(candidate["instances"])

    instances = [inst for st in types for inst in st["instances"]]
    numbers = [inst["number"] for inst in instances]
    if any(number is None for number in numbers) or len(set(numbers)) != len(numbers) or 0 in numbers:
        for position, inst in enumerate(instances, 1):
            inst["number"] = position

    plan = {
        **base,
        "structure": "process",
        "process": process,
        "stations": [
            {
                "id": st["id"],
                "name": st["name"],
                "number": st["instances"][0]["number"],
                "unit": base["unit"],
                "fault_step": 999,
                "stop_step": base.get("safety", {}).get("stop_step"),
                "instances": [dict(inst) for inst in st["instances"]],
                "devices": st["devices"],
                "services": st["services"],
            }
            for st in types
        ],
        "calls": _normalize_calls(raw_plan.get("calls"), types) or _default_calls(types),
        "handshakes": [],
        "allocations": {},
    }
    plan = _process_plan_tail(plan, prompt, facts, answers)
    if raw_plan.get("project_summary"):
        plan["project_summary"] = str(raw_plan["project_summary"])
    return plan


def _normalize_llm_plan(raw_plan: dict[str, Any], prompt: str, facts: dict[str, Any] | None, answers: dict[str, Any] | None, project_name: str, registry_text: str) -> dict[str, Any]:
    from .coordination import attach
    return attach(_normalize_base_plan(raw_plan,prompt,facts,answers,project_name,registry_text),raw_plan,prompt)


def _normalize_base_plan(raw_plan, prompt, facts, answers, project_name, registry_text):
    if isinstance(raw_plan, dict) and raw_plan.get("workflow"):
        from .workflow import plan_for

        base = dict(unit="Unit1", project_name=project_name, process={
            "id": _PROCESS_DEFAULT_ID, "name": (raw_plan.get("process") or {}).get("name") or _PROCESS_DEFAULT_NAME,
            "number": 0, "em_index": 0,
        })
        return plan_for(raw_plan["workflow"], base, prompt, facts, answers, registry_text)
    """Validate and normalize an LLM-proposed craft plan onto the deterministic schema."""
    base = _deterministic_craft_plan(prompt, facts, answers, project_name=project_name, registry_text=registry_text)
    if not isinstance(raw_plan, dict):
        return base
    structure = str(raw_plan.get("structure") or "").strip().lower()
    if structure == "process" or (base.get("structure") == "process" and structure != "line"):
        try:
            return _build_process_plan_from_raw(raw_plan, base, prompt, facts, answers, registry_text)
        except (SpecError, ValueError, TypeError, KeyError, IndexError):
            # 模型给的规划对不上规格：退回确定性规划，它一定能编译
            return base
    catalog = load_driver_catalog(registry_text)["drivers"]
    raw_stations = raw_plan.get("stations")
    if not isinstance(raw_stations, list) or not raw_stations:
        return base

    used_dev_ids: set[str] = set()
    used_sig_ids: set[str] = set()
    norm_stations: list[dict[str, Any]] = []
    for idx, st in enumerate(raw_stations):
        if not isinstance(st, dict):
            continue
        sid = _safe_ident(str(st.get("id") or f"ST{idx + 1:02d}").upper(), f"ST{idx + 1:02d}", set())
        devices_out = _normalize_devices(st.get("devices"), catalog, sid, used_dev_ids, used_sig_ids)
        if not devices_out:
            return base
        norm_stations.append({
            "id": sid,
            "number": int(st.get("number") or (idx + 1)),
            "name": str(st.get("name") or sid),
            "unit": str(st.get("unit") or base["stations"][0]["unit"]),
            "em_index": int(st.get("em_index")) if st.get("em_index") is not None else idx,
            "shared": bool(st.get("shared", False)),
            "stop_step": st.get("stop_step", base["safety"].get("stop_step")),
            "fault_step": 999,
            "devices": devices_out,
        })
    if not norm_stations:
        return base

    base["stations"] = norm_stations
    if isinstance(raw_plan.get("safety"), dict):
        s_in = raw_plan["safety"].get("inputs")
        s_out = raw_plan["safety"].get("outputs")
        if isinstance(s_in, dict):
            base["safety"]["inputs"] = {k: v for k, v in s_in.items() if v in SCL_TYPES}
        if isinstance(s_out, dict):
            base["safety"]["outputs"] = {k: v for k, v in s_out.items() if v in SCL_TYPES}
    all_devs = [d for st in norm_stations for d in st["devices"]]
    base["matched_io_preview"] = _match_io_preview(all_devs, facts)
    if raw_plan.get("project_summary"):
        base["project_summary"] = str(raw_plan["project_summary"])
    return base


def _try_llm_analyze(
    prompt: str,
    facts: dict[str, Any] | None,
    answers: dict[str, Any] | None,
    registry_text: str,
) -> dict[str, Any] | None:
    settings = llm_settings()
    if settings is None:
        return None
    catalog = load_driver_catalog(registry_text)
    io_summary = [
        {
            "address": e.get("logical_address"),
            "dir": e.get("dir"),
            "type": e.get("data_type"),
            "name": e.get("name"),
            "comment": e.get("comment"),
        }
        for e in ((facts or {}).get("io_entries") or [])[:40]
    ]
    drivers = sorted(k for k in catalog["drivers"] if k not in {"req_id", "alarm_manager"})
    sys_prompt = (
        "你是西门子 TIA Portal V19 Automation Framework V3.0 蓝图架构师。请从用户的工艺描述与资料摘要中提取单元结构、"
        "工位、标准 CM 驱动设备与安全接口。"
        f"可用驱动仅限: {drivers}。仅输出合法 JSON 对象，不要输出其它文字。\n"
        "结构一（描述里有调度节点 / process 节点 / 主控 / 总控，由它统一协调各工位时用这种）："
        "调度节点只发请求、等回执，不直接操作设备；每个物理工位有自己的步序；"
        "名字只差编号、设备也相同的工位是同一个类型的多个实例，步序只写一份。格式：\n"
        '{"project_summary": "...", "structure": "process", "process": {"name": "单元调度"}, '
        '"stations": [{"id": "T01", "name": "工具位", '
        '"instances": [{"id": "ST01", "number": 1, "name": "工具位 1"}, {"id": "ST02", "number": 2, "name": "工具位 2"}], '
        '"devices": [{"id": "ProtCyl", "driver": "actuator_2pos", "label": "保护气缸"}], '
        '"services": [{"name": "Extend", "device": "ProtCyl", "label": "保护气缸伸出"}]}], '
        '"calls": [{"station": "ST01", "service": "ProtCyl_Extend"}, {"type": "T01", "service": "ProtCyl_Retract", "each": true}], '
        '"safety": {"inputs": {"EStopOk": "Bool"}, "outputs": {"PlcSafeReady": "Bool"}}}\n'
        "stations 里每项是一个工位类型：id 用 T01、T02…；instances 是它的实例，id 用 ST01、ST02…，number 是工位号（调度节点占 0）。"
        "services 可以省略，会按设备自动给出；要写时 name 只能用 Extend、Retract、Work、Home、Run、Stop、Move、Start、Abort、RunJob、ToWait、Wait 之一，"
        'device 写设备 id。calls 是调度节点依次发出的请求，service 写成 "设备id_服务名"；可以省略，也可以用 {"type": "T01", "service": "...", "each": true} 表示每个实例各请求一次。\n'
        "结构二（相邻工位直接握手、依次交接，没有调度节点）格式：\n"
        '{"project_summary": "...", "structure": "line", "stations": [{"id": "ST01", "name": "...", "unit": "Unit1", "em_index": 0, '
        '"shared": false, "stop_step": null, "devices": [{"id": "FeedCyl", "driver": "actuator_2pos", "label": "上料气缸"}]}], '
        '"safety": {"inputs": {"EStopOk": "Bool"}, "outputs": {"PlcSafeReady": "Bool"}}}'
    )
    from .coordination import INSTRUCTIONS
    sys_prompt+=INSTRUCTIONS+"此处 coordination 在返回对象顶层。"
    user_payload = json.dumps(
        {
            "craft_prompt": prompt,
            "user_answers": answers or {},
            "parsed_io_sample": io_summary,
            "host_comm_count": len((facts or {}).get("host_comm") or []),
        },
        ensure_ascii=False,
    )
    try:
        raw, _ = chat_completion_raw(
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_payload}],
            settings,
            timeout_s=20.0,
            max_tokens=2400,
            json_mode=True,
        )
        return json.loads(raw)
    except Exception:
        return None


def analyze_craft_requirements(
    prompt: str,
    *,
    facts: dict[str, Any] | None = None,
    registry_text: str = "",
    answers: dict[str, Any] | None = None,
    use_llm: bool = True,
    project_name: str = "AF_Cell",
) -> dict[str, Any]:
    """Stage 1: Parse NL + uploaded document facts into a structured plan, preview, and clarifications."""
    reg_text = registry_text.strip() or default_registry_text()
    source = "deterministic"
    llm_raw = _try_llm_analyze(prompt, facts, answers, reg_text) if use_llm else None
    if llm_raw is not None:
        plan = _normalize_llm_plan(llm_raw, prompt, facts, answers, project_name, reg_text)
        source = "llm"
    else:
        from .coordination import attach
        plan = attach(_deterministic_craft_plan(prompt, facts, answers, project_name=project_name, registry_text=reg_text),{},prompt)

    from plc_engine.af.flow_templates import match_templates_by_name

    def _station_tpl_match(st: dict[str, Any]) -> dict[str, Any] | None:
        hits = match_templates_by_name(str(st.get("name") or ""), prompt)
        return hits[0] if hits else None

    return {
        "status": "analyzed",
        "source": source,
        "project_summary": plan["project_summary"],
        "af_version": "3.0",
        # process：调度节点 + 物理工位（工位类型与实例）；line：相邻工位直接握手
        "structure": plan.get("structure", "line"),
        "process": plan.get("process"),
        "calls": plan.get("calls") or [],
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
                "flow_template_match": _station_tpl_match(st),
                "services": [
                    {"key": svc["key"], "device": svc["device"], "name": svc["name"], "title": svc["title"], "phase": svc["phase"]}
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
            for st in plan["stations"]
        ],
        "handshakes": plan["handshakes"],
        "safety": plan["safety"],
        "allocations": plan.get("allocations") or {},
        "host_params": plan["host_params"],
        "host_status": plan["host_status"],
        "matched_io_preview": plan["matched_io_preview"],
        "clarifications": plan["clarifications"],
        "plan": plan,
    }


def _compile_process_plan_to_files(
    plan: dict[str, Any],
    registry_text: str,
    project_name: str,
) -> dict[str, str]:
    """Compile a process-structure plan: one process station, one file per workstation type shared by its instances."""
    from . import workflow

    routed = bool(plan.get("routes"))
    registry=load_driver_catalog(registry_text)["drivers"] if routed else {}
    sample_status: dict[str, Any] = {}
    process = plan.get("process") or {}
    types = plan.get("stations") or []
    if not process.get("id") or not types:
        raise SpecError("调度结构需要一个调度节点和至少一个物理工位", code="empty_plan")
    safety_cfg = plan.get("safety") or {}
    alarm_reaction = "stop" if safety_cfg.get("reaction") == "stop" else "abort"
    process_id = str(process["id"])
    unit = str(plan.get("unit") or "Unit1")

    cell_stations: dict[int, str] = {int(process.get("number") or 0): str(process.get("name") or process_id)}
    # 调度节点自己只报一种故障：工位没有回执
    components: dict[str, dict[str, Any]] = {_PROCESS_COMPONENT: {"station": int(process.get("number") or 0), "number": 1}}
    signals: dict[str, dict[str, Any]] = {}
    links: dict[str, dict[str, Any]] = {}
    handshakes: dict[str, dict[str, Any]] = {}
    process_ports: dict[str, dict[str, str]] = {}
    station_files: dict[str, str] = {}
    used_sig_ids: set[str] = set()
    used_tag_ids: set[str] = set()

    known = {(inst["id"], svc["key"]) for st in types for inst in st.get("instances") or [] for svc in st.get("services") or []}
    calls = [call for call in plan.get("calls") or [] if (call.get("station"), call.get("service")) in known]
    called = {(call["station"], call["service"]) for call in calls}

    for station_type in types:
        type_id = str(station_type["id"])
        type_name = str(station_type.get("name") or type_id)
        instances = station_type.get("instances") or []
        services = station_type.get("services") or []
        # 每个设备是一个执行元件，装在报警所在的工位（station: self）：实例各自报自己的工位号，元件号在类型内统一
        devices: list[dict[str, Any]] = []
        for position, dev in enumerate(station_type.get("devices") or [], 1):
            component = f"{type_name}{dev['label']}"
            if component in components:
                component = f"{component}_{position}"
            components[component] = {"station": "self", "number": position}
            devices.append({**dev, "component": component})

        instance_docs: list[dict[str, Any]] = []
        for inst in instances:
            inst_id = str(inst["id"])
            number = int(inst["number"])
            inst_name = str(inst.get("name") or inst_id)
            inst_loc = str(inst.get("location") or inst_name)
            cell_stations[number] = inst_name
            io_doc: dict[str, Any] = {}
            dev_overrides: dict[str, Any] = {}
            for dev in devices:
                tag_id = _allocate_device_id(inst_id, dev["driver"], used_tag_ids)
                dev_overrides[dev["id"]] = {
                    "device_id": tag_id,
                    "location": inst_loc,
                    "component": dev["component"],
                }
                if not dev.get("signals"):
                    # 报文类设备（如机器人）没有逻辑信号：只有一个实例时共用一份报文，多个实例各用各的
                    shared = {pin: ref for pin, ref in dev["io_pins"].items()}
                    if len(instances) > 1 and any(str(ref).startswith("@DB_") for ref in shared.values()):
                        io_doc[dev["id"]] = {
                            pin: re.sub(r"^@DB_([A-Za-z0-9_]+)\.", lambda match, n=number: f"@DB_{match.group(1)}{n}.", str(ref))
                            for pin, ref in shared.items()
                        }
                    continue
                pins: dict[str, str] = {}
                for sig in dev["signals"]:
                    name = _safe_ident(f"{inst_id}_{dev['id']}_{sig['suffix']}", f"{inst_id}_{sig['suffix']}", used_sig_ids)
                    pins[sig["pin"]] = name
                    entry: dict[str, Any] = {
                        "dir": sig["dir"], "station": number, "component": dev["component"], "label": f"{inst_name}{sig['label']}",
                    }
                    if sig.get("type", "Bool") != "Bool":
                        entry["type"] = sig["type"]
                    if routed:
                        symbol = inst["pins"][dev["id"]].get(sig["pin"])
                        if symbol:
                            entry["tag_name"] = symbol
                        else:
                            entry["manual_only"] = True
                    if sig["dir"] == "Q":
                        entry["owner_station"] = inst_id
                    signals[name] = entry
                io_doc[dev["id"]] = pins
            instance_docs.append({
                "id": inst_id,
                "number": number,
                "name": inst_name,
                "location": inst_loc,
                **({"io": io_doc} if io_doc else {}),
                **({"devices": dev_overrides} if dev_overrides else {}),
            })

        ports: dict[str, dict[str, str]] = {}
        for service in services:
            request, done = _service_ports(service)
            ports[request] = {"direction": "in", "type": "Bool", "label": f"{service['title']}请求", "category": "command"}
            ports[done] = {"direction": "out", "type": "Bool", "label": f"{service['title']}完成", "category": "feedback"}
        for inst in instances:
            inst_id = str(inst["id"])
            inst_name = str(inst.get("name") or inst_id)
            relation = f"{inst_name}服务"
            for service in services:
                key = f"{inst_id}_{service['key']}"
                request, done = _service_ports(service)
                process_ports[f"{key}_Req"] = {"direction": "out", "type": "Bool", "label": f"{inst_name} {service['title']}", "category": "command"}
                process_ports[f"{key}_Done"] = {"direction": "in", "type": "Bool", "label": f"{inst_name} {service['title']}回执", "category": "feedback"}
                links[key] = {"source": f"{process_id}.{key}_Req", "target": f"{inst_id}.{request}", "relation": relation, "role": "request"}
                links[f"{key}_Ack"] = {"source": f"{inst_id}.{done}", "target": f"{process_id}.{key}_Done", "relation": relation, "role": "ack"}
                if (inst_id, service["key"]) in called:
                    # 握手登记只给调度节点真的在调用的服务：登记了就会静态核对四阶段握手，没被调用的服务没有请求方可查
                    handshakes[key] = {"relation": relation, "request": key, "ack": f"{key}_Ack"}

        stop_step = station_type.get("stop_step")
        devices_yaml: dict[str, Any] = {}
        for dev in devices:
            entry: dict[str, Any] = {"driver": dev["driver"], "label": dev["label"], "component": dev["component"]}
            if dev.get("params"):
                entry["params"] = dev["params"]
            if not dev.get("signals") and len(instances) <= 1:
                entry["io"] = dev["io_pins"]
            devices_yaml[dev["id"]] = entry
        station_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": type_id,
            "number": int(instances[0]["number"]),
            "name": type_name,
            "unit": unit,
            **({"fault_step": int(station_type.get("fault_step") or 999)} if station_type.get("fault_step", 999) != 999 else {}),
            **({"stop_step": int(stop_step)} if stop_step is not None else {}),
            "instances": instance_docs,
            **({"devices": devices_yaml} if devices_yaml else {}),
            **({"ports": ports} if ports else {}),
            **(workflow.station_logic(station_type, devices, instance_docs, alarm_reaction, plan["selector"], sample_status,registry)
               if routed else {"steps": _build_service_station_steps(services, devices, use_stop_step=stop_step is not None, alarm_reaction=alarm_reaction)}),
        }
        station_files[f"stations/{type_id}.yaml"] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)

    drop_requests = [{"set": f"Port.{call['station']}_{call['service']}_Req", "value": False} for call in calls]
    process_steps = _build_process_steps(calls)
    if safety_cfg.get("stop_step") is not None:
        # HMI 的停止在任何步骤都能接受：调度节点停下来的同时撤掉所有请求
        process_steps.insert(-1, {"step": 900, "name": "受控停止", "no_guard": True, **({"do": drop_requests} if drop_requests else {}), "next": 0})
    process_doc: dict[str, Any] = {
        "schema": "station/1",
        "station": process_id,
        "number": int(process.get("number") or 0),
        "name": str(process.get("name") or _PROCESS_DEFAULT_NAME),
        "unit": unit,
        "em_index": int(process.get("em_index") or 0),
        "role": "process",
        **({"stop_step": int(safety_cfg["stop_step"])} if safety_cfg.get("stop_step") is not None else {}),
        **({"ports": process_ports} if process_ports else {}),
        "steps": process_steps,
    }
    if routed:
        process_doc.update(workflow.schedule(plan, _PROCESS_COMPONENT))
        for name, ty in (("Finished", "Bool"), ("ActiveTaskNo", "DInt")):
            sample_status[name] = dict(type=ty, value=name, owner_station=process_id)
    station_files[f"stations/{process_id}.yaml"] = yaml.safe_dump(process_doc, allow_unicode=True, sort_keys=False)

    host_status: dict[str, Any] = {}
    for key, value in (plan.get("host_status") or {}).items():
        host_status[key] = {**value, "owner_station": value.get("owner_station") or process_id}
    # 多个步序同时跑，只报一个“当前步”定位不了故障：每个实例的当前步都报给上位机
    for station_type in types:
        for inst in station_type.get("instances") or []:
            host_status[f"{inst['id']}_Step"] = {
                "type": "Int", "value": "Step", "label": _name_then(inst.get("name") or inst["id"], "当前步"), "owner_station": inst["id"],
            }

    cell_name_raw = _cell_identifier(str(plan.get("project_name") or project_name))
    cell_doc: dict[str, Any] = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": cell_name_raw,
        "title": str(plan.get("title") or project_name),
        "profile": {"tia_version": "V19", "cpu_type_id": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5"},
        "stations": cell_stations,
        "components": components,
        "problems": _PROBLEMS,
        "params": plan.get("host_params") or {},
        "signals": signals,
        **({"safety_inputs": safety_cfg["inputs"]} if safety_cfg.get("inputs") else {}),
        **({"safety_outputs": safety_cfg["outputs"]} if safety_cfg.get("outputs") else {}),
        "links": links,
        "handshakes": handshakes,
        "host": {"status": {**host_status, **sample_status}, "step_station": process_id, "fault_rule": "any", "owner_station": process_id},
    }
    return {
        "af-driver-registry.yaml": registry_text.strip() or default_registry_text(),
        "cell.yaml": yaml.safe_dump(cell_doc, allow_unicode=True, sort_keys=False),
        **station_files,
    }


def _compile_plan_to_files(plan,registry_text,project_name,config=None):
    from .coordination import from_plan
    files=_compile_base_files(plan,registry_text,project_name,config)
    return from_plan(plan,files)


def _compile_base_files(
    plan: dict[str, Any],
    registry_text: str,
    project_name: str,
    config: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Compile normalized plan dict into valid AF V3.0 cell.yaml + stations/*.yaml files."""
    cfg = config or {}
    stations_plan = plan.get("stations") or []
    if not stations_plan:
        raise SpecError("蓝图规划至少需要 1 个工位", code="empty_plan")
    if plan.get("structure") == "process":
        return _compile_process_plan_to_files(plan, registry_text, project_name)

    cell_stations: dict[int, str] = {}
    components: dict[str, dict[str, Any]] = {}
    comp_counters: dict[int, int] = {}
    signals: dict[str, dict[str, Any]] = {}
    station_files: dict[str, str] = {}

    multi_station = len(stations_plan) > 1
    first_sid = stations_plan[0]["id"]
    handshakes_plan = list(plan.get("handshakes") or [])

    # Register components & logical signals
    used_tag_ids: set[str] = set()
    for st in stations_plan:
        num = int(st["number"])
        sid = st["id"]
        st_loc = str(st.get("name") or sid)
        cell_stations[num] = st["name"]
        for dev in st.get("devices") or []:
            dev["device_id"] = _allocate_device_id(sid, dev["driver"], used_tag_ids)
            dev["location"] = str(dev.get("location") or st_loc)
            comp_name = dev["component"]
            if comp_name in components:
                comp_name = f"{dev['label']}_{dev['id']}" if dev.get("label") else f"{comp_name}_{dev['id']}"
                if comp_name in components:
                    comp_name = f"{sid}_{dev['id']}"
            dev["component"] = comp_name
            comp_no = comp_counters.get(num, 0) + 1
            comp_counters[num] = comp_no
            components[comp_name] = {"station": num, "number": comp_no}
            for sig in dev.get("signals") or []:
                sig_entry: dict[str, Any] = {
                    "dir": sig["dir"],
                    "station": num,
                    "component": comp_name,
                    "label": sig["label"],
                }
                if sig.get("type", "Bool") != "Bool":
                    sig_entry["type"] = sig["type"]
                if sig["dir"] == "Q" and multi_station:
                    sig_entry["owner_station"] = sid
                signals[sig["name"]] = sig_entry

    # Fallback component so timeout/safety alarms always resolve cleanly
    if not components:
        first_num = int(stations_plan[0]["number"])
        cell_stations[first_num] = stations_plan[0]["name"]
        components["工站控制"] = {"station": first_num, "number": 1}

    # Build handshakes/links dictionary keyed by station index
    links_dict: dict[str, dict[str, Any]] = {}
    handshakes_dict: dict[str, dict[str, Any]] = {}
    up_ports_by_sid: dict[str, dict[str, str]] = {}
    dn_ports_by_sid: dict[str, dict[str, str]] = {}
    for idx, hs in enumerate(handshakes_plan):
        up_sid = hs["from"]
        dn_sid = hs["to"]
        req_id = "Ready" if len(handshakes_plan) == 1 else f"Ready_{idx + 1}"
        ack_id = "Ack" if len(handshakes_plan) == 1 else f"Ack_{idx + 1}"
        rel = str(hs.get("relation") or cfg.get("relation") or "工件交接")
        links_dict[req_id] = {
            "source": f"{up_sid}.{hs['request_port']}",
            "target": f"{dn_sid}.{hs['target_req_port']}",
            "relation": rel,
            "role": "request",
        }
        links_dict[ack_id] = {
            "source": f"{dn_sid}.{hs['ack_port']}",
            "target": f"{up_sid}.{hs['target_ack_port']}",
            "relation": rel,
            "role": "ack",
        }
        handshakes_dict[hs["id"]] = {
            "relation": rel,
            "request": req_id,
            "ack": ack_id,
            "request_hold": str(cfg.get("request_hold") or "until_ack"),
            "request_reset": str(cfg.get("request_reset") or "after_ack"),
            "ack_reset": str(cfg.get("ack_reset") or "after_request_low"),
            "next_accept": str(cfg.get("next_accept") or "after_ack_low"),
        }
        up_ports_by_sid[dn_sid] = {"req": hs["target_req_port"], "ack": hs["ack_port"]}
        dn_ports_by_sid[up_sid] = {"req": hs["request_port"], "ack": hs["target_ack_port"]}

    safety_cfg = plan.get("safety") or {}
    alarm_reaction = "stop" if safety_cfg.get("reaction") == "stop" else "abort"

    # Build each station YAML
    for st in stations_plan:
        sid = st["id"]
        has_up = sid in up_ports_by_sid
        has_dn = sid in dn_ports_by_sid
        up_info = up_ports_by_sid.get(sid, {})
        dn_info = dn_ports_by_sid.get(sid, {})
        stop_step = st.get("stop_step")
        steps, ports = _build_station_steps_from_devices(
            sid,
            st.get("devices") or [],
            has_upstream=has_up,
            has_downstream=has_dn,
            upstream_req=up_info.get("req", "ReadyIn"),
            upstream_ack=up_info.get("ack", "Ack"),
            downstream_req=dn_info.get("req", "Ready"),
            downstream_ack=dn_info.get("ack", "AckIn"),
            use_stop_step=stop_step is not None,
            alarm_reaction=alarm_reaction,
        )
        devices_yaml: dict[str, Any] = {}
        for dev in st.get("devices") or []:
            entry: dict[str, Any] = {
                "driver": dev["driver"],
                "label": dev["label"],
                "io": dev["io_pins"],
                "device_id": dev["device_id"],
                "location": dev["location"],
                "component": dev["component"],
            }
            if dev.get("params"):
                entry["params"] = dev["params"]
            devices_yaml[dev["id"]] = entry

        station_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": sid,
            "number": int(st["number"]),
            "name": st["name"],
            "unit": str(st.get("unit") or "Unit1"),
            "em_index": int(st["em_index"]) if st.get("em_index") is not None else 0,
            "shared": bool(st.get("shared", False)),
            "fault_step": int(st.get("fault_step") or 999),
            **({"stop_step": int(stop_step)} if stop_step is not None else {}),
            **({"devices": devices_yaml} if devices_yaml else {}),
            **({"ports": ports} if ports else {}),
            "steps": steps,
        }
        station_files[f"stations/{sid}.yaml"] = yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False)

    # Host status ownership if multi-station
    host_status_out: dict[str, Any] = {}
    for k, v in (plan.get("host_status") or {}).items():
        entry = dict(v)
        if multi_station and not entry.get("owner_station"):
            entry["owner_station"] = first_sid
        host_status_out[k] = entry

    cell_name_raw = _cell_identifier(str(plan.get("project_name") or project_name))

    cell_doc: dict[str, Any] = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": cell_name_raw,
        "title": str(plan.get("title") or project_name),
        "profile": {"tia_version": "V19", "cpu_type_id": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5"},
        "stations": cell_stations,
        "components": components,
        "problems": _PROBLEMS,
        "params": plan.get("host_params") or {},
        "signals": signals,
        **({"safety_inputs": safety_cfg["inputs"]} if safety_cfg.get("inputs") else {}),
        **({"safety_outputs": safety_cfg["outputs"]} if safety_cfg.get("outputs") else {}),
        **({"allocations": plan["allocations"]} if plan.get("allocations") else {}),
        "host": {
            "status": host_status_out,
            "step_station": first_sid,
            "fault_rule": "any",
            **({"owner_station": first_sid} if multi_station else {}),
        },
        **({"links": links_dict} if links_dict else {}),
        **({"handshakes": handshakes_dict} if handshakes_dict else {}),
    }
    return {
        "af-driver-registry.yaml": registry_text.strip() or default_registry_text(),
        "cell.yaml": yaml.safe_dump(cell_doc, allow_unicode=True, sort_keys=False),
        **station_files,
    }


def _verify_blueprint_files(files: dict[str, str]) -> tuple[Workspace, dict[str, Any]]:
    ws = Workspace.from_files(files)
    for st in ws.stations.values():
        af_graph.check_graph(st)
    compiled = af_build.compile_workspace(ws)
    return ws, compiled


def _try_llm_repair(
    files: dict[str, str],
    error_message: str,
) -> dict[str, str] | None:
    settings = llm_settings()
    if settings is None:
        return None
    sys_prompt = (
        "你是西门子 Automation Framework V3.0 规格修复专家。"
        "下面给出的 cell.yaml 与 stations/*.yaml 未通过静态检查或 AF-01~AF-16 Linter。"
        "请只修复出错的部分，并返回完整 JSON 映射 {\"cell.yaml\": \"...\", \"stations/ST01.yaml\": \"...\"}。"
    )
    user_payload = json.dumps(
        {
            "error": error_message,
            "files": {k: v for k, v in files.items() if k != "af-driver-registry.yaml"},
        },
        ensure_ascii=False,
    )
    try:
        raw, _ = chat_completion_raw(
            [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_payload}],
            settings,
            timeout_s=15.0,
            max_tokens=2400,
            json_mode=True,
        )
        patched = json.loads(raw)
        if not isinstance(patched, dict) or "cell.yaml" not in patched:
            return None
        merged = dict(files)
        for k, v in patched.items():
            if isinstance(k, str) and isinstance(v, str) and (k == "cell.yaml" or k.startswith("stations/")):
                merged[k] = v
        return merged
    except Exception:
        return None


def _auto_bind_matched_io(
    files: dict[str, str],
    ws: Workspace,
    facts: dict[str, Any],
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Bind confident 1-to-1 document IO matches cleanly and verify.

    和上传资料后的自动绑定用同一把尺子：只绑符号名对得上的高置信匹配；只是关键词沾边的留给
    AI 语义那一轮和人，免得生成时就把拿不准的点位写死。
    """
    view = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=False)
    bindings: list[dict[str, Any]] = []
    for row in view.get("rows") or []:
        sug = row.get("suggestion")
        if row.get("status") != "suggested" or not sug:
            continue
        if sug.get("confidence") != "high" and sug.get("source") != "llm":
            continue
        bindings.append({
            "signal": row["signal"],
            "address": sug["address"],
            "tag_name": sug.get("tag_name") or row["signal"],
            "method": "ai" if sug.get("source") == "llm" else "rule",
            "score": sug.get("score"),
            "reason": sug.get("reason") or "",
        })
    if not bindings:
        return files, []
    try:
        bound_files = blueprint_io_binder.apply_io_bindings(files, bindings, facts, allow_manual=False)
        return bound_files, bindings
    except Exception:
        return files, []


def synthesize_blueprint(
    project_name: str,
    prompt: str,
    *,
    registry_text: str = "",
    facts: dict[str, Any] | None = None,
    answers: dict[str, Any] | None = None,
    plan_override: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    auto_bind_io: bool = True,
    use_llm: bool = True,
    max_repair_rounds: int = 3,
    candidate_files_override: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Stage 2: Compile NL plan into verified AF V3.0 workspace with up to 3 repair rounds and deterministic fallback."""
    reg_text = registry_text.strip() or default_registry_text()
    analysis = (
        {"plan": plan_override, "source": "override", "status": "analyzed"}
        if plan_override is not None
        else analyze_craft_requirements(
            prompt,
            facts=facts,
            registry_text=reg_text,
            answers=answers,
            use_llm=use_llm,
            project_name=project_name,
        )
    )
    plan = analysis["plan"]
    from .coordination import requested
    if requested(prompt) and not plan.get("coordination"):
        raise SpecError("需求包含资源或恢复约束，须先完成互锁工艺核对")
    if plan.get("coordination") and candidate_files_override is not None:
        raise SpecError("含资源约束的工程须从确认后的规划生成，不能以替代文件跳过校验")
    repair_log: list[str] = []
    repair_rounds = 0
    fallback_used: str | None = None

    if candidate_files_override is not None:
        files = {
            "af-driver-registry.yaml": reg_text,
            **candidate_files_override,
        }
    else:
        files = _compile_plan_to_files(plan, reg_text, project_name, config=config)

    ws: Workspace | None = None
    compiled: dict[str, Any] | None = None

    while True:
        try:
            ws, compiled = _verify_blueprint_files(files)
            break
        except Exception as exc:
            if plan.get("routes") or plan.get("coordination"):
                raise SpecError(f"已确认工序校验失败，未替换为默认流程：{exc}", code="workflow_invalid") from exc
            repair_log.append(str(exc))
            if repair_rounds >= max_repair_rounds:
                det_plan = _deterministic_craft_plan(
                    prompt, facts, answers, project_name=project_name, registry_text=reg_text
                )
                files = _compile_plan_to_files(det_plan, reg_text, project_name, config=config)
                ws, compiled = _verify_blueprint_files(files)
                fallback_used = "deterministic_verified"
                break
            repair_rounds += 1
            repaired = _try_llm_repair(files, str(exc)) if use_llm else None
            if repaired is not None:
                files = repaired
            else:
                det_plan = _deterministic_craft_plan(
                    prompt, facts, answers, project_name=project_name, registry_text=reg_text
                )
                files = _compile_plan_to_files(det_plan, reg_text, project_name, config=config)
                fallback_used = "deterministic_verified"

    assert ws is not None and compiled is not None

    auto_bound_io: list[dict[str, Any]] = []
    if auto_bind_io and (facts or {}).get("io_entries"):
        files, auto_bound_io = _auto_bind_matched_io(files, ws, facts or {})
        ws, compiled = _verify_blueprint_files(files)

    # Sync non-conflicting host communication parameters/statuses from parsed docs if available
    if (facts or {}).get("host_comm"):
        valid_items = [
            item
            for item in (facts or {}).get("host_comm", [])
            if str(item.get("direction") or "").lower() in {"param", "status"}
            and str(item.get("data_type") or "Bool") in SCL_TYPES
        ]
        if valid_items:
            try:
                files = blueprint_io_binder.apply_host_comm_to_cell(files, valid_items)
                ws, compiled = _verify_blueprint_files(files)
            except Exception:
                pass

    return {
        "files": files,
        "analysis": analysis,
        "repair_rounds": repair_rounds,
        "repair_log": repair_log,
        "fallback_used": fallback_used,
        "auto_bound_io": auto_bound_io,
        "compiled_summary": {
            "af_version": "3.0",
            "stations": list(ws.stations.keys()),
            "ob_plan": (compiled.get("manifest") or {}).get("obs", []),
            "lint_violations": 0,
        },
    }


def add_device_to_workspace(
    files: dict[str, str],
    *,
    station_id: str,
    prompt: str,
    driver_override: str = "",
    label_override: str = "",
    device_id: str = "",
    location: str = "",
) -> dict[str, str]:
    """Incrementally add a standard CM device (and its signals/component) into an existing station YAML."""
    ws = Workspace.from_files(files)
    if station_id not in ws.stations:
        raise SpecError(f"工站 {station_id} 不存在", code="dangling_ref")

    cell = yaml.safe_load(files["cell.yaml"])
    st_rel = ws.station_files[station_id]
    st_doc = yaml.safe_load(files[st_rel])

    used_dev_ids = set(st_doc.get("devices", {}).keys())
    used_sig_ids = set((cell.get("signals") or {}).keys())
    used_tag_ids = _collect_used_device_ids(ws)
    catalog = load_driver_catalog(files.get("af-driver-registry.yaml", ""))

    parsed_devs = _extract_devices_from_text(prompt, station_id, catalog, used_dev_ids, used_sig_ids)
    if not parsed_devs and driver_override:
        rule = next((r for r in _DEVICE_PATTERNS if r["driver"] == driver_override), None)
        if rule is None:
            raise SpecError(f"未知标准驱动类型 {driver_override}", code="dangling_ref")
        dev_id = _safe_ident(rule["default_id"], rule["default_id"], used_dev_ids)
        signals = [
            {
                "name": _safe_ident(f"{station_id}_{dev_id}_{s['suffix']}", station_id, used_sig_ids),
                "pin": s["pin"],
                "suffix": s["suffix"],
                "dir": s["dir"],
                "type": s["type"],
                "component": rule["component"],
                "label": f"{label_override or rule['default_label']}{s['desc']}",
                "desc": s["desc"],
            }
            for s in rule["signals"]
        ]
        parsed_devs = [
            {
                "id": dev_id,
                "driver": driver_override,
                "label": label_override or rule["default_label"],
                "component": rule["component"],
                "io_pins": dict(rule["db_io"]) if rule.get("db_io") else {s["pin"]: s["name"] for s in signals},
                "signals": signals,
                "params": {},
            }
        ]
    if not parsed_devs:
        raise SpecError("未能从描述中识别出可添加的标准执行元件（气缸/电磁阀/电机/视觉/伺服/传感器等）", code="invalid_request")

    st_num = int(st_doc["number"])
    multi_station = len(ws.stations) > 1
    components = cell.setdefault("components", {})
    signals_map = cell.setdefault("signals", {})
    existing_nums = [
        int(c["number"])
        for c in components.values()
        if isinstance(c, dict) and c.get("number") is not None and (c.get("station") == st_num or c.get("station") == "self")
    ]
    next_comp_no = (max(existing_nums) if existing_nums else 0) + 1

    # 工位类型：设备加在类型上，每个实例各接一套自己的信号（接线写在各实例的 io 里）
    instances = [item for item in (st_doc.get("instances") or []) if isinstance(item, dict) and item.get("id")]
    instance_io = [(item, str(item["id"]), int(item["number"]), item.setdefault("io", {})) for item in instances]
    if st_doc.get("role") == "process":
        drivers_map = catalog["drivers"]
        for dev in parsed_devs:
            pins = (drivers_map.get(dev["driver"]) or {}).get("pins_out") or {}
            has_phys_out = any(pin.get("kind") == "io" and pin.get("type") in SCL_TYPES for pin in pins.values())
            is_phys_in = dev["driver"] in _PHYSICAL_INPUT_DRIVERS
            binds_phys_io = bool(dev.get("signals"))
            if has_phys_out or is_phys_in or binds_phys_io:
                raise SpecError(
                    f"调度工站 {station_id} 不能直接拥有执行机构（{dev['label']} / {dev['driver']}）。"
                    "调度节点只通过端口请求物理工位；请把它添加到对应的物理工位",
                    code="process_owns_device",
                    station=station_id,
                )

    explicit_tag = device_id.strip()
    if explicit_tag:
        if not _DEVICE_ID_RE.fullmatch(explicit_tag):
            raise SpecError(f"设备编号 {explicit_tag!r} 格式不合法（仅允许字母、数字及 _ . : -）", code="invalid_device_id", station=station_id)
        if not instance_io and explicit_tag.lower() in used_tag_ids:
            raise SpecError(f"设备编号 {explicit_tag!r} 已存在，请使用全局唯一编号", code="duplicate_device_id", station=station_id)

    st_devices = st_doc.setdefault("devices", {})
    for idx_dev, dev in enumerate(parsed_devs):
        comp_name = dev["component"]
        if comp_name in components:
            eff_label = label_override or dev["label"]
            candidate_comp = f"{eff_label}_{dev['id']}" if eff_label else f"{comp_name}_{dev['id']}"
            comp_name = candidate_comp if candidate_comp not in components else f"{station_id}_{dev['id']}"
        components[comp_name] = {"station": "self" if instance_io else st_num, "number": next_comp_no}
        next_comp_no += 1
        if instance_io:
            # 解析时按“工站 id_设备_后缀”起的原型名不算占用，真正的信号名是每个实例一套
            for sig in dev.get("signals") or []:
                used_sig_ids.discard(sig["name"])
            for inst_doc_item, inst_id, inst_num, own_io in instance_io:
                pins: dict[str, str] = {}
                for sig in dev.get("signals") or []:
                    name = _safe_ident(f"{inst_id}_{dev['id']}_{sig['suffix']}", f"{inst_id}_{sig['suffix']}", used_sig_ids)
                    pins[sig["pin"]] = name
                    entry = {
                        "dir": sig["dir"],
                        "station": inst_num,
                        "component": comp_name,
                        "label": f"{name}{sig['desc']}",
                    }
                    if sig.get("type", "Bool") != "Bool":
                        entry["type"] = sig["type"]
                    if sig["dir"] == "Q":
                        entry["owner_station"] = inst_id
                    signals_map[name] = entry
                if pins:
                    own_io[dev["id"]] = pins
                if explicit_tag and idx_dev == 0:
                    inst_tag = f"{inst_id}-{explicit_tag}"
                    if inst_tag.lower() in used_tag_ids:
                        raise SpecError(f"设备编号 {inst_tag!r} 已存在", code="duplicate_device_id", station=inst_id)
                    used_tag_ids.add(inst_tag.lower())
                else:
                    inst_tag = _allocate_device_id(inst_id, dev["driver"], used_tag_ids)
                inst_loc = location.strip() or str(inst_doc_item.get("location") or inst_doc_item.get("name") or inst_id)
                inst_doc_item.setdefault("devices", {})[dev["id"]] = {
                    "device_id": inst_tag,
                    "location": inst_loc,
                    "component": comp_name,
                }
            st_devices[dev["id"]] = {
                "driver": dev["driver"],
                "label": label_override or dev["label"],
                "component": comp_name,
                **({"params": dev["params"]} if dev.get("params") else {}),
                **({"io": dev["io_pins"]} if not dev.get("signals") and len(instance_io) == 1 else {}),
            }
            continue
        for sig in dev.get("signals") or []:
            entry = {
                "dir": sig["dir"],
                "station": st_num,
                "component": comp_name,
                "label": sig["label"],
            }
            if sig.get("type", "Bool") != "Bool":
                entry["type"] = sig["type"]
            if sig["dir"] == "Q" and multi_station:
                entry["owner_station"] = station_id
            signals_map[sig["name"]] = entry
        if explicit_tag and idx_dev == 0:
            assigned_tag = explicit_tag
            used_tag_ids.add(assigned_tag.lower())
        else:
            assigned_tag = _allocate_device_id(station_id, dev["driver"], used_tag_ids)
        assigned_loc = location.strip() or str(st_doc.get("name") or station_id)
        st_devices[dev["id"]] = {
            "driver": dev["driver"],
            "label": label_override or dev["label"],
            "io": dev["io_pins"],
            "device_id": assigned_tag,
            "location": assigned_loc,
            "component": comp_name,
            **({"params": dev["params"]} if dev.get("params") else {}),
        }

    updated = {
        **files,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        st_rel: yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False),
    }
    _verify_blueprint_files(updated)
    return updated


def update_device_metadata(
    files: dict[str, str],
    *,
    station_id: str,
    device_name: str,
    device_id: str | None = None,
    location: str | None = None,
    label: str | None = None,
) -> dict[str, str]:
    """Update device_id / physical location / label on an existing station or station-type instance device."""
    ws = Workspace.from_files(files)
    if station_id not in ws.stations:
        raise SpecError(f"工站 {station_id} 不存在", code="dangling_ref")
    if device_name not in ws.stations[station_id].devices:
        raise SpecError(f"工站 {station_id} 没有设备 {device_name}", code="dangling_ref")

    st_rel = ws.station_files[station_id]
    st_doc = yaml.safe_load(files[st_rel])
    instances = [item for item in (st_doc.get("instances") or []) if isinstance(item, dict) and item.get("id")]
    target_inst = next((item for item in instances if str(item.get("id")) == station_id), None)

    if device_id is not None and device_id.strip():
        if not _DEVICE_ID_RE.fullmatch(device_id.strip()):
            raise SpecError(f"设备编号 {device_id.strip()!r} 格式不合法", code="invalid_device_id", station=station_id)

    if target_inst is not None:
        dev_ov = target_inst.setdefault("devices", {}).setdefault(device_name, {})
        if device_id is not None:
            dev_ov["device_id"] = device_id.strip()
        if location is not None:
            dev_ov["location"] = location.strip()
        if label is not None:
            dev_ov["label"] = label.strip()
    else:
        dev_doc = (st_doc.get("devices") or {}).get(device_name)
        if not isinstance(dev_doc, dict):
            raise SpecError(f"设备 {device_name} 配置不可编辑", code="invalid_request")
        if device_id is not None:
            dev_doc["device_id"] = device_id.strip()
        if location is not None:
            dev_doc["location"] = location.strip()
        if label is not None:
            dev_doc["label"] = label.strip()

    updated = {**files, st_rel: yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)}
    _verify_blueprint_files(updated)
    return updated
