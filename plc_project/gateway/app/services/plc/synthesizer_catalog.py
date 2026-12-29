"""Device pattern catalog, identifier sanitizers, and naming helpers for AF synthesis."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

import yaml

from plc_engine.af.station.spec import SCL_RESERVED, Workspace

_DRIVER_TAG_PREFIX: dict[str, str] = {
    "actuator_2pos": "YV",
    "valve_1sol": "YV",
    "motor_dol": "M",
    "servo_axis": "SV",
    "motion_multiaxis": "MA",
    "pid_loop": "PID",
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


_DEVICE_PATTERNS: tuple[dict[str, Any], ...] = (
    {
        "driver": "battery_mon",
        "keywords": ("电池监测", "电池监控", "电量监测", "电池寿命", "battery_mon", "battery"),
        "default_id": "BattMon",
        "default_label": "电池监测",
        "component": "电池状态监测",
        "signals": [
            {"pin": "i_rVoltage", "suffix": "Volt", "dir": "I", "type": "Real", "desc": "电池电压"},
            {"pin": "i_rCurrent", "suffix": "Curr", "dir": "I", "type": "Real", "desc": "工作电流"},
        ],
        "default_params": {
            "i_bToolRunning": False,
            "i_rJobVmin": 20.0,
            "i_rJobImin": 0.5,
            "i_rLowCurrent": 1.0,
            "i_tLowDelay": "T#500ms",
            "i_tPlanJobTime": "T#60s",
        },
        "action_step": {"kind": "battery_mon"},
        "services": [],
    },
    {
        "driver": "pid_loop",
        "keywords": ("pid闭环", "pid控制", "pid调节", "pid回路", "恒温控制", "pid_loop", "pid"),
        "default_id": "Pid",
        "default_label": "PID调节",
        "component": "PID控制回路",
        "signals": [
            {"pin": "i_rProcessValue", "suffix": "PV", "dir": "I", "type": "Real", "desc": "过程反馈值"},
            {"pin": "o_rOutput", "suffix": "CV", "dir": "Q", "type": "Real", "desc": "控制输出值"},
        ],
        "action_step": {"kind": "pid_loop"},
        "services": [
            {"name": "SetTarget", "label": "设定目标", "action": "SetTarget", "args": [50.0], "done": "NOT Fault", "phase": "forward", "timeout_ms": 3000},
            {"name": "Disable", "label": "关闭", "action": "Disable", "done": None, "phase": "return", "timeout_ms": 3000},
        ],
    },
    {
        "driver": "motion_multiaxis",
        "keywords": ("多轴同步", "多轴插补", "电子齿轮", "电子凸轮", "多轴运动", "motion_multiaxis", "multiaxis"),
        "default_id": "MultiAxis",
        "default_label": "多轴运动",
        "component": "多轴运动控制",
        "signals": [],
        "action_step": {"kind": "motion_multiaxis"},
        "services": [
            {"name": "MoveAbs", "label": "同步定位", "action": "MoveAbs", "args": [100.0, 50.0], "done": "InPosition", "phase": "forward", "timeout_ms": 15000},
            {"name": "Stop", "label": "停止", "action": "Stop", "done": "NOT Busy", "phase": "return", "timeout_ms": 3000},
        ],
    },
    {
        "driver": "dock",
        "keywords": ("工具停靠座", "工具座", "休眠座", "停靠座", "dock"),
        "default_id": "Dock",
        "default_label": "工具停靠座",
        "component": "工具停靠座",
        "signals": [
            {"pin": "i_bProtExtPos", "suffix": "ProtExtPos", "dir": "I", "type": "Bool", "desc": "保护盖伸出到位"},
            {"pin": "i_bToolPosA", "suffix": "ToolPosA", "dir": "I", "type": "Bool", "desc": "工具在位A"},
            {"pin": "i_bToolPosB", "suffix": "ToolPosB", "dir": "I", "type": "Bool", "desc": "工具在位B"},
            {"pin": "o_qProtExt", "suffix": "ProtExt", "dir": "Q", "type": "Bool", "desc": "保护盖打开输出"},
            {"pin": "o_qProtRet", "suffix": "ProtRet", "dir": "Q", "type": "Bool", "desc": "保护盖关闭输出"},
        ],
        "action_step": {"kind": "dock"},
        "services": [
            {"name": "Open", "label": "打开", "action": "Open", "done": "Opened", "phase": "forward", "timeout_ms": 5000},
            {"name": "Close", "label": "关闭", "action": "Close", "done": "Closed", "phase": "return", "timeout_ms": 5000},
        ],
    },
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
            {"pin": "i_rHwActPos", "suffix": "HwActPos", "dir": "I", "type": "Real", "desc": "实际位置反馈"},
            {"pin": "o_qEnable", "suffix": "Enable", "dir": "Q", "type": "Bool", "desc": "伺服使能"},
            {"pin": "o_qHome", "suffix": "Home", "dir": "Q", "type": "Bool", "desc": "回原点指令"},
            {"pin": "o_qMoveAbs", "suffix": "MoveAbs", "dir": "Q", "type": "Bool", "desc": "绝对定位启动"},
            {"pin": "o_rCmdPos", "suffix": "CmdPos", "dir": "Q", "type": "Real", "desc": "目标位置输出"},
            {"pin": "o_rCmdVel", "suffix": "CmdVel", "dir": "Q", "type": "Real", "desc": "目标速度输出"},
        ],
        "cmd_pins": {"i_rTargetPos": "Real", "i_rVelocity": "Real"},
        "status_pins": {"o_rActPos": "Real"},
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
            {"pin": "i_iDevErrCode", "suffix": "ErrCode", "dir": "I", "type": "Int", "desc": "故障代码"},
            {"pin": "o_qStart", "suffix": "Start", "dir": "Q", "type": "Bool", "desc": "触发启动"},
            {"pin": "o_iCmdJobNo", "suffix": "CmdJobNo", "dir": "Q", "type": "Int", "desc": "下发程序号"},
        ],
        "cmd_pins": {"i_iJobNo": "Int"},
        "status_pins": {"o_iErrorCode": "Int"},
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
        "keywords": ("光电传感器", "接近传感器", "接近开关", "光电开关", "物料检测", "到位检测", "到位传感器", "在位检测", "工件在位", "物料在位", "检测在位", "光电", "传感器", "光栅", "sensor", "photo", "prox"),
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
    "停靠": "Dock",
    "电池": "Batt",
    "多轴": "MultiAxis",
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


_PROCESS_NAME_RE = re.compile(
    r"process(?:\s*节点)?|单元调度(?:节点)?|调度(?:节点|工站|站)?|主控(?:节点)?|总控(?:节点)?",
    re.IGNORECASE,
)


_STATION_ID_RE = re.compile(r"(?<![A-Za-z0-9_])(ST\d{1,4})(?![A-Za-z0-9_])", re.IGNORECASE)


_COUNT_PREFIX_RE = re.compile(r"^(?:总共|一共|共有|共|设有|配有|包括)?\s*([一二两三四五六七八九十]{1,3}|\d+)\s*[个台座套组条处]")


_COUNT_IN_NAME_RE = re.compile(
    r"(?:总共|一共|共有|共|设有|配有|包括)?(?<![A-Za-z0-9_])\s*(\d{1,3}|[一二两三四五六七八九十]{1,3})\s*[个台座套组条处]"
)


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


_HOME_ACTION = {
    "actuator_2pos": "B",
    "valve_1sol": "Home",
    "motor_dol": "Stop",
    "servo_axis": "Stop",
    "motion_multiaxis": "Stop",
    "process_device": "Abort",
    "dock": "Close",
    "pid_loop": "Disable",
}


_RESET_DRIVERS = {
    "actuator_2pos",
    "valve_1sol",
    "motor_dol",
    "analog_in",
    "servo_axis",
    "motion_multiaxis",
    "process_device",
    "dock",
}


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
