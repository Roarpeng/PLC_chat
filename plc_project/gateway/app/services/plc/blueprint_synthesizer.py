"""Two-stage AI + algorithm NL-to-Blueprint synthesizer for AF V3.0 workspaces."""
from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import Any

import yaml

from gateway.app.services.plc import blueprint_io_binder
from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings
from plc_engine.af.station import build as af_build
from plc_engine.af.station import graph as af_graph
from plc_engine.af.station.spec import SCL_RESERVED, SCL_TYPES, SpecError, Workspace, check_identifier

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
            "actions": list((spec.get("actions") or {}).keys()),
            "status": list((spec.get("status") or {}).keys()),
        }
    return {"drivers": drivers_out, "raw": raw}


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
            r"[，,。；;\n、]+|并且|然后|接着|随后|同时|配有|配备|带有|包含|采用|配合|搭配|加上"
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
            used_spans.append(span)
            label_m = re.search(rf"([\u4e00-\u9fffA-Za-z0-9]{{0,4}}{re.escape(matched_kw)}[\u4e00-\u9fffA-Za-z0-9]{{0,2}})", clause, re.IGNORECASE)
            raw_label = (label_m.group(1) if label_m else matched_kw).strip("的与和及有加")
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
                        "dir": sig_def["dir"],
                        "type": sig_def["type"],
                        "component": rule["component"],
                        "label": f"{raw_label}{sig_def['desc']}",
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
                            **({"reaction": alarm_reaction} if alarm_reaction != "abort" else {}),
                        },
                    }
                ],
                "timeout_ms": 10000,
                "on_timeout": {
                    "alarm": {
                        "component": wdev["component"],
                        "problem": "动作超时",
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


def _deterministic_craft_plan(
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
        "project_name": re.sub(r"[^A-Za-z0-9_]", "_", project_name).strip("_") or f"AF_{uuid.uuid4().hex[:6]}",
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


def _normalize_llm_plan(raw_plan: dict[str, Any], prompt: str, facts: dict[str, Any] | None, answers: dict[str, Any] | None, project_name: str, registry_text: str) -> dict[str, Any]:
    """Validate and normalize an LLM-proposed craft plan onto the deterministic schema."""
    base = _deterministic_craft_plan(prompt, facts, answers, project_name=project_name, registry_text=registry_text)
    if not isinstance(raw_plan, dict):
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
        devices_out: list[dict[str, Any]] = []
        for dev in st.get("devices") or []:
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
                    sig_name = _safe_ident(f"{sid}_{dev_id}_{sig_def['suffix']}", f"{sid}_{sig_def['suffix']}", used_sig_ids)
                    io_pins[sig_def["pin"]] = sig_name
                    signals.append({
                        "name": sig_name,
                        "pin": sig_def["pin"],
                        "dir": sig_def["dir"],
                        "type": sig_def["type"],
                        "component": rule["component"],
                        "label": f"{label}{sig_def['desc']}",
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
    sys_prompt = (
        "你是西门子 TIA Portal V19 Automation Framework V3.0 蓝图架构师。"
        "请从用户的工艺描述与资料摘要中提取工位(ST01..)、所属Unit/EM、标准CM驱动设备与安全接口。"
        f"可用驱动仅限: {sorted(k for k in catalog['drivers'] if k not in {'req_id', 'alarm_manager'})}。"
        "仅输出合法 JSON 对象，格式: "
        '{"project_summary": "...", "stations": [{"id": "ST01", "name": "...", "unit": "Unit1", "em_index": 0, '
        '"shared": false, "stop_step": null, "devices": [{"id": "FeedCyl", "driver": "actuator_2pos", "label": "上料气缸"}]}], '
        '"safety": {"inputs": {"EStopOk": "Bool"}, "outputs": {"PlcSafeReady": "Bool"}}}'
    )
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
            timeout_s=15.0,
            max_tokens=1600,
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
        plan = _deterministic_craft_plan(prompt, facts, answers, project_name=project_name, registry_text=reg_text)

    return {
        "status": "analyzed",
        "source": source,
        "project_summary": plan["project_summary"],
        "af_version": "3.0",
        "stations": [
            {
                "id": st["id"],
                "number": st["number"],
                "name": st["name"],
                "unit": st["unit"],
                "em_index": st["em_index"],
                "shared": st.get("shared", False),
                "stop_step": st.get("stop_step"),
                "fault_step": st.get("fault_step", 999),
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


def _compile_plan_to_files(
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

    cell_stations: dict[int, str] = {}
    components: dict[str, dict[str, Any]] = {}
    comp_counters: dict[int, int] = {}
    signals: dict[str, dict[str, Any]] = {}
    station_files: dict[str, str] = {}

    multi_station = len(stations_plan) > 1
    first_sid = stations_plan[0]["id"]
    handshakes_plan = list(plan.get("handshakes") or [])

    # Register components & logical signals
    for st in stations_plan:
        num = int(st["number"])
        sid = st["id"]
        cell_stations[num] = st["name"]
        for dev in st.get("devices") or []:
            comp_name = dev["component"]
            if comp_name not in components:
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

    cell_name_raw = re.sub(r"[^A-Za-z0-9_]", "_", str(plan.get("project_name") or project_name)).strip("_")
    if not cell_name_raw or not re.match(r"^[A-Za-z_]", cell_name_raw):
        cell_name_raw = f"AF_{uuid.uuid4().hex[:6]}"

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
    """Bind confident 1-to-1 document IO matches cleanly and verify."""
    view = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=False)
    bindings: list[dict[str, Any]] = []
    for row in view.get("rows") or []:
        sug = row.get("suggestion")
        if row.get("status") == "suggested" and sug and float(sug.get("score") or 0) >= 0.30:
            bindings.append({
                "signal": row["signal"],
                "address": sug["address"],
                "tag_name": sug.get("tag_name") or row["signal"],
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
                "dir": s["dir"],
                "type": s["type"],
                "component": rule["component"],
                "label": f"{label_override or rule['default_label']}{s['desc']}",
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
        if isinstance(c, dict) and c.get("station") == st_num
    ]
    next_comp_no = (max(existing_nums) if existing_nums else 0) + 1

    st_devices = st_doc.setdefault("devices", {})
    for dev in parsed_devs:
        comp_name = dev["component"]
        if comp_name not in components:
            components[comp_name] = {"station": st_num, "number": next_comp_no}
            next_comp_no += 1
        for sig in dev.get("signals") or []:
            entry: dict[str, Any] = {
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
        st_devices[dev["id"]] = {
            "driver": dev["driver"],
            "label": label_override or dev["label"],
            "io": dev["io_pins"],
            **({"params": dev["params"]} if dev.get("params") else {}),
        }

    updated = {
        **files,
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        st_rel: yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False),
    }
    _verify_blueprint_files(updated)
    return updated
