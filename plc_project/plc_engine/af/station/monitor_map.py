"""蓝图元素 ↔ 运行时变量对应表（调试监控映射）。

调试闭环要求蓝图上的每个元素都能在运行时找到一个可读变量：当前步、条件真假、动作/命令输出、
Unit 模式/状态、报警。所有生成的 DB 默认对 OPC UA 开放（DBAccessibleFromOPCUA），所以这里不改
PLC 代码，只做“哪个元素 → 哪个变量 → 哪个节点”的确定性映射。

* 变量以绝对操作数为键（``"DB".Member`` / ``"DB".Arr[1].status.x``），节点 id 由网关按服务器
  实际的命名空间索引拼出（S7-1500 默认 ns=3）。
* 条件表达式以 JSON 形式的 AST 下发，叶子是变量键；求值在网关用实时值做。步序引擎里等待条件
  是临时量（tmp_bWaitCond），在线读不到，求值放在网关侧正好补上。
* 动态下标（``Dock[DockNo].Opened``）展开成每个下标一个变量，运行时先算下标再选。

本模块和 emit.py 一样不碰博途、不调模型；同一份 YAML 生成的表逐字节相同。
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

from . import expr, frame, graph
from .scope import (
    ALARM_DEVICE,
    ALARM_MEMBERS,
    DIAG_DB,
    HMI_DB,
    HOST_DB,
    HOST_EDGE,
    HOST_LABEL,
    HOST_LEVEL,
    IO_DB,
    MODE_MAINTENANCE,
    MODE_MANUAL,
    MODE_PRODUCTION,
    REACTION_CODE,
    RELATIONS_DB,
    STATE_ABORTED,
    STATE_ABORTING,
    STATE_CLEARING,
    STATE_COMPLETE,
    STATE_COMPLETING,
    STATE_EXECUTE,
    STATE_HELD,
    STATE_HOLDING,
    STATE_IDLE,
    STATE_RESETTING,
    STATE_STARTING,
    STATE_STOPPED,
    STATE_STOPPING,
    STATE_SUSPENDED,
    STATE_SUSPENDING,
    STATE_UNHOLDING,
    STATE_UNSUSPENDING,
    UNITS_DB,
    Scope,
    relation_member,
)
from .spec import AlarmRef, DevUse, Statement, Workspace, alarm_reaction

__all__ = ["SCHEMA", "MonitorScope", "block_hashes", "build"]

SCHEMA = "af.monitor-map/1"


def block_hashes(files: Mapping[str, str]) -> dict[str, str]:
    """Deterministic SHA-256 digests of emitted program blocks (``.scl`` / ``.st``)."""
    return {
        str(name): hashlib.sha256(text.encode("utf-8")).hexdigest()
        for name, text in sorted(files.items())
        if str(name).endswith((".scl", ".st")) and isinstance(text, str)
    }

MODE_NAMES = {MODE_PRODUCTION: "Production", MODE_MAINTENANCE: "Maintenance", MODE_MANUAL: "Manual"}

STATE_NAMES = {
    STATE_CLEARING: "Clearing", STATE_STOPPED: "Stopped", STATE_STARTING: "Starting", STATE_IDLE: "Idle",
    STATE_SUSPENDED: "Suspended", STATE_EXECUTE: "Execute", STATE_STOPPING: "Stopping", STATE_ABORTING: "Aborting",
    STATE_ABORTED: "Aborted", STATE_HOLDING: "Holding", STATE_HELD: "Held", STATE_UNHOLDING: "Unholding",
    STATE_SUSPENDING: "Suspending", STATE_UNSUSPENDING: "Unsuspending", STATE_RESETTING: "Resetting",
    STATE_COMPLETING: "Completing", STATE_COMPLETE: "Complete",
}

STEP_STATE_NAMES = {0: "Idle", 1: "Running", 2: "Fault"}

_ALARM_TYPES = {"Active": "Bool", "Station": "Int", "Component": "Int", "Problem": "Int", "Extra": "Int", "Count": "DInt"}

# 键 → (实例 DB 成员, 类型, 标签, 类别)
_SEQUENCE = {
    "step": ("stat_iStep", "Int", "当前步骤", "step"),
    "previousStep": ("stat_iPrevStep", "Int", "上一扫描周期的步骤", "step"),
    "stepState": ("o_iState", "Int", "步骤状态：0 空闲，1 运行，2 故障", "step"),
    "job": ("o_iJob", "Int", "当前 Job：1 主流程，2 起是各个序列", "step"),
    "stepElapsed": ("stat_tonStep.ET", "Time", "步骤内已经过的时间", "timer"),
    "waitElapsed": ("stat_tonWait.ET", "Time", "等待条件已经稳定的时间", "timer"),
    "waitStable": ("stat_tonWait.Q", "Bool", "等待条件已稳定够久", "timer"),
    "returnDepth": ("stat_iRetSp", "Int", "调用返回栈深度", "step"),
    "alarmRaised": ("o_bAlmRaise", "Bool", "本扫描周期产生了一条报警", "alarm"),
    "alarmStation": ("o_iAlmStation", "Int", "报警工位", "alarm"),
    "alarmComponent": ("o_iAlmComponent", "Int", "报警执行元件", "alarm"),
    "alarmProblem": ("o_iAlmProblem", "Int", "报警问题", "alarm"),
    "alarmExtra": ("o_iAlmExtra", "Int", "报警附加码", "alarm"),
    "alarmReaction": ("o_iAlmReaction", "Int", "报警要求的反应：0 步序自己处理，1 中止，2 停止，3 保持", "alarm"),
    "alarmTaskNo": ("o_diAlmTaskNo", "DInt", "报警关联的任务号", "alarm"),
    "alarmReqId": ("o_diAlmReqId", "DInt", "报警关联的请求编号", "alarm"),
}

_UNIT = {
    "mode": ("unitMode", "Int", "Unit 的模式：1 生产，2 维护，3 手动"),
    "state": ("unitState", "Int", "Unit 的状态，PackML 编号"),
    "previousState": ("prevState", "Int", "上一个状态，PackML 编号"),
    "transitionCount": ("transitionCount", "DInt", "状态切换累计次数"),
}

_UNIT_COMMANDS = {
    "modeRequest": ("modeRequest", "Int", "请求的模式：1 生产，2 维护，3 手动，0 不切换"),
    "reset": ("cmdReset", "Bool", "复位"), "start": ("cmdStart", "Bool", "启动"), "stop": ("cmdStop", "Bool", "停止"),
    "hold": ("cmdHold", "Bool", "保持"), "unhold": ("cmdUnhold", "Bool", "解除保持"),
    "suspend": ("cmdSuspend", "Bool", "挂起"), "unsuspend": ("cmdUnsuspend", "Bool", "解除挂起"),
    "abort": ("cmdAbort", "Bool", "中止"), "clear": ("cmdClear", "Bool", "清除"),
}

_REPORT = {
    "linked": ("isLinked", "Bool", "EM 当前已接入 Unit 协同"),
    "abortRequest": ("cmdAbort", "Bool", "EM 要求 Unit 中止"),
    "stopRequest": ("cmdStop", "Bool", "EM 要求 Unit 停止"),
    "holdRequest": ("cmdHold", "Bool", "EM 要求 Unit 保持"),
    "suspendRequest": ("cmdSuspend", "Bool", "EM 要求 Unit 挂起"),
    "clearRequest": ("cmdClear", "Bool", "EM 已经离开故障步骤，要求 Unit 清除"),
    "atInitial": ("atInitial", "Bool", "步序在初始步骤"),
    "atAbortStep": ("atAbortStep", "Bool", "步序在中止的落点"),
    "alarmActive": ("alarmActive", "Bool", "有首出故障"),
    "step": ("stepNo", "Int", "当前步骤"),
    "stepState": ("stepState", "Int", "0 空闲，1 运行，2 故障"),
    "job": ("jobNo", "Int", "当前 Job"),
    "activeJob": ("activeJobNo", "Int", "当前激活的 Job 编号"),
    "blockCode": ("blockCode", "Word", "首出故障的编码"),
}

_DIAG = {
    "step": ("iCurrentStep", "Int", "当前步骤"), "stepState": ("iState", "Int", "0 空闲，1 运行，2 故障"),
    "fault": ("bFault", "Bool", "有故障"), "blockCode": ("wBlockCode", "Word", "首出故障的编码"),
    "unitMode": ("iUnitMode", "Int", "Unit 的模式"), "unitState": ("iUnitState", "Int", "Unit 的状态，PackML 编号"),
}


class MonitorScope(Scope):
    """步序语言的引用在这里一律落到全局 DB 里的绝对操作数，每个引用都是一个可在线读的变量。"""

    def host_edge(self, member: str) -> str:
        # 上升沿是 Sequence 里的临时量；监控读上位机命令位的电平。
        return f'"{HOST_DB}".Cmd.{member}'

    def host_level(self, member: str) -> str:
        return f'"{HOST_DB}".Task.{member}'

    def param(self, member: str) -> str:
        return f'"{HOST_DB}".Par.{member}'

    def port(self, member: str, outgoing: bool) -> str:
        if outgoing:
            return f'"{self.names.sequence_db}".o_port_{member}'
        return f'"{RELATIONS_DB}".{relation_member(self.ws, self.st.station, member)}'

    def step(self) -> str:
        return f'"{self.names.sequence_db}".stat_iStep'

    def step_state(self) -> str:
        return f'"{self.names.sequence_db}".o_iState'

    def variable(self, name: str) -> str:
        return f'"{self.names.sequence_db}".stat_v_{name}'

    def signal(self, name: str) -> str:
        return f'"{IO_DB}".{"In" if self.ws.cell.signals[name].dir == "I" else "Out"}.{name}'

    def describe(self, name: str, index: str | None, member: str | None) -> tuple[str, str, str] | None:
        """``(类型, 标签, 类别)``；引用无效时返回 None，原因由 ref() 给出。"""
        ws = self.ws
        if name == "Host":
            if member in HOST_EDGE:
                return "Bool", HOST_LABEL[member], "host"
            if member in HOST_LEVEL:
                return HOST_LEVEL[member], f"上位机：任务{member}", "host"
            return None
        if name == "Param":
            spec = ws.cell.params.get(member or "")
            return None if spec is None else (spec.type, spec.label or str(member), "param")
        if name == "IO":
            signal = ws.cell.signals.get(member or "")
            return None if signal is None else (signal.type, frame._label(ws, str(member)), "signal")
        if name == "Port":
            port = self.st.ports.get(member or "") if index is None else None
            return None if port is None else (port.type, port.label or str(member), "port")
        if name == "Step":
            return "Int", "当前步骤", "step"
        if name == "StepState":
            return "Int", "步骤状态：0 空闲，1 运行，2 故障", "step"
        if name == ALARM_DEVICE:
            spec = _ALARM_TYPES.get(member or "")
            return None if spec is None else (spec, f"报警 {member}", "alarm")
        device = self.devices.get(name)
        if device is not None and member in device.driver.status:
            typ = device.driver.pins_out[device.driver.status[member]].type
            label = device.spec.label or device.name
            return typ, f"{label}{f'[{index}]' if index else ''}.{member}", "status"
        if index is None and member is None and name in self.st.vars:
            return self.st.vars[name], f"变量 {name}", "variable"
        return None


class _Registry:
    """变量登记：绝对操作数 → 节点路径、类型、标签、类别。第一次登记的标签生效。"""

    def __init__(self) -> None:
        self.variables: dict[str, dict[str, Any]] = {}

    def add(
        self,
        operand: str,
        typ: str,
        label: str,
        kind: str,
        station: str,
        *,
        device_id: str = "",
        location: str = "",
    ) -> str:
        if operand not in self.variables:
            db, _, path = operand.partition(".")
            entry: dict[str, Any] = {
                "node": operand,
                "db": db.strip('"'),
                "path": path,
                "type": typ,
                "label": label,
                "kind": kind,
                "station": station,
            }
            if device_id:
                entry["deviceId"] = device_id
            if location:
                entry["location"] = location
            self.variables[operand] = entry
        else:
            existing = self.variables[operand]
            if device_id and not existing.get("deviceId"):
                existing["deviceId"] = device_id
            if location and not existing.get("location"):
                existing["location"] = location
        return operand


# ---------------------------------------------------------------- 表达式

def _node(node: tuple, sc: MonitorScope, reg: _Registry) -> tuple:
    """步序表达式 → 监控 AST：lit / var / un / bin / pick。叶子是变量键。"""
    kind = node[0]
    if kind == "lit":
        return "lit", node[1]
    if kind == "un":
        return "un", node[1], _node(node[2], sc, reg)
    if kind == "bin":
        return "bin", node[1], _node(node[2], sc, reg), _node(node[3], sc, reg)
    name, index_node, member = node[1], node[2], node[3]
    device = sc.devices.get(name)
    if device is not None and device.is_array and index_node is not None and index_node[0] != "lit":
        # 运行时才知道的下标：每个下标一个变量，先算下标再选。
        return ("pick", _node(index_node, sc, reg),
                {str(i): _leaf(sc, reg, name, str(i), member) for i in range(1, device.count + 1)})
    return _leaf(sc, reg, name, index_node[1] if index_node is not None else None, member)


def _leaf(sc: MonitorScope, reg: _Registry, name: str, index: str | None, member: str | None) -> tuple:
    operand = sc.ref(name, index, member, False)
    described = sc.describe(name, index, member) or (
        "", name + (f"[{index}]" if index else "") + (f".{member}" if member else ""), "ref")
    reg.add(operand, described[0], described[1], described[2], sc.st.station)
    return "var", operand


def _expression(value: Any, sc: MonitorScope, reg: _Registry) -> tuple:
    if isinstance(value, bool):
        return "lit", "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return "lit", str(value)
    return _node(expr.parse(str(value)), sc, reg)


# ---------------------------------------------------------------- 语句、处理器、步骤

def _index(device: DevUse, raw: int | str | None) -> tuple[str | None, tuple | None]:
    """``(常量下标, 动态下标的表达式节点)``，两者至多一个非空；非数组设备两者皆空。"""
    if raw is None or not device.is_array:
        return None, None
    node = expr.parse(str(raw))
    if node[0] == "lit":
        return node[1], None
    return None, node


def _writes(sc: MonitorScope, reg: _Registry, device: DevUse, index: int | None, statement: Statement) -> list[dict[str, Any]]:
    """一条设备动作写了哪些命令引脚、各写了什么；顺序与生成的 SCL 一致。"""
    _, _, action_name = statement.call.partition(".")
    action = device.driver.actions[action_name]
    bound = {name: _expression(arg, sc, reg) for name, arg in zip(action.params, statement.args, strict=True)}
    target = f'"{sc.names.control_nodes}".{device.name}{f"[{index}]" if index is not None else ""}.commands'
    writes: list[dict[str, Any]] = []
    for pin, value in action.cmd.items():
        if isinstance(value, str) and value.startswith("{") and value.endswith("}") and value[1:-1] in bound:
            ast = bound[value[1:-1]]
        else:
            ast = _expression(value, sc, reg)
        label = f"{device.spec.label or device.name}{f'[{index}]' if index is not None else ''}.{pin}"
        writes.append({
            "variable": reg.add(f"{target}.{pin}", device.driver.pins_in[pin].type, label, "command", sc.st.station),
            "value": ast,
        })
    return writes


def _statement(sc: MonitorScope, reg: _Registry, s: Statement) -> dict[str, Any]:
    if s.call is not None:
        device_name, _, action_name = s.call.partition(".")
        device = sc.devices[device_name]
        fixed, dynamic = _index(device, s.index)
        entry: dict[str, Any] = {"kind": "command", "device": device_name, "action": action_name}
        if dynamic is not None:
            entry["index"] = {"kind": "dynamic", "expression": _node(dynamic, sc, reg)}
            entry["writesByIndex"] = {
                str(i): _writes(sc, reg, device, i, s) for i in range(1, device.count + 1)
            }
        else:
            entry["index"] = {"kind": "static", "value": int(fixed)} if fixed is not None else {"kind": "none"}
            entry["writes"] = _writes(sc, reg, device, int(fixed) if fixed is not None else None, s)
        return entry
    if s.set is not None:
        node = expr.parse(str(s.set))
        if node[0] != "ref":
            raise ValueError(f"赋值左边必须是引用：{s.set}")
        return {"kind": "set", "target": _node(node, sc, reg), "value": _expression(s.value, sc, reg)}
    if s.if_ is not None:
        return {"kind": "if", "condition": _expression(s.if_, sc, reg), "then": [_statement(sc, reg, item) for item in s.do]}
    raise ValueError("语句必须是 set、call 或 if")


def _alarm(ref: AlarmRef, sc: MonitorScope, explicit_target: bool) -> dict[str, Any]:
    ws = sc.ws
    component = ws.cell.components[ref.component]
    problem = ws.cell.problems[ref.problem]
    if ref.station != "":
        station = str(ref.station)
    elif component.station == "self":
        station = str(sc.st.number)
    else:
        station = str(component.station)
    return {
        "component": ref.component, "componentNo": component.number,
        "problem": ref.problem, "problemNo": problem,
        "station": station, "extra": ref.extra if ref.extra is not None else 0,
        "reaction": alarm_reaction(ref, explicit_target),
    }


def _handler(sc: MonitorScope, reg: _Registry, h: Any, step: Any | None) -> dict[str, Any]:
    explicit = h.goto is not None or h.call is not None
    entry: dict[str, Any] = {
        "condition": _expression(h.if_, sc, reg),
        "actions": [_statement(sc, reg, item) for item in h.do],
        "alarm": _alarm(h.alarm, sc, explicit) if h.alarm is not None else None,
        "goto": h.goto, "call": h.call, "return": h.return_,
    }
    if h.alarm is not None and not explicit:
        # 没写去向的报警：abort/stop 落到故障步骤或停止路径的入口，hold 留在本步骤。
        target = graph.alarm_target(sc.st, h.alarm, False, step)
        entry["alarmGoto"] = target if target is not None else step
    return entry


def _step(sc: MonitorScope, reg: _Registry, s: Any) -> dict[str, Any]:
    st = sc.st
    entry: dict[str, Any] = {
        "id": f"step:{st.station}:{s.step}", "kind": "step", "number": s.step, "name": s.name,
        "onEnter": [_statement(sc, reg, item) for item in s.do],
        "then": [_statement(sc, reg, item) for item in s.then],
        "handlers": [_handler(sc, reg, h, s.step) for h in s.when],
        "next": s.next, "return": s.return_, "call": s.call,
        "toolOn": s.tool_on, "noGuard": s.no_guard,
    }
    if s.call is not None:
        return entry
    if s.after is not None:
        condition, stable = ("lit", "TRUE"), _expression(s.after, sc, reg)
    else:
        condition = _expression(s.wait, sc, reg) if s.wait is not None else ("lit", "TRUE")
        stable = _expression(s.stable, sc, reg) if s.stable is not None else ("lit", f"T#{s.stable_ms}ms")
    entry["wait"] = {"condition": condition, "stable": stable, "hasNext": s.next is not None or s.return_}
    if s.timeout_ms is not None and s.on_timeout is not None:
        explicit = s.on_timeout.goto is not None
        entry["timeout"] = {
            "ms": s.timeout_ms,
            "goto": s.on_timeout.goto if explicit else graph.alarm_target(st, s.on_timeout.alarm, False, s.step),
            "alarm": _alarm(s.on_timeout.alarm, sc, explicit),
        }
    return entry


# ---------------------------------------------------------------- 工站与整表

def _cmd_pins(device: DevUse) -> list[tuple[str, str]]:
    return [(pin, spec.type) for pin, spec in device.driver.pins_in.items() if spec.kind == "cmd"]


def _status(device: DevUse) -> list[tuple[str, str]]:
    return [(alias, device.driver.pins_out[pin].type) for alias, pin in device.driver.status.items()]


def _device(device: DevUse, names: Any, reg: _Registry, sid: str) -> dict[str, Any]:
    """一个 CM 的命令引脚和状态引脚；数组设备按 1..count 每个下标各列一份，附带唯一 deviceId 与物理位置。"""
    base = f'"{names.control_nodes}".{device.name}'
    label = device.spec.label or device.name
    instances: list[dict[str, Any]] = []
    for pos, index in enumerate(range(1, device.count + 1) if device.is_array else [None]):
        suffix, shown = (f"[{index}]", f"[{index}]") if index is not None else ("", "")
        dev_id = device.device_ids[pos] if pos < len(device.device_ids) else ""
        loc = device.locations[pos] if pos < len(device.locations) else ""
        binds = device.io[pos] if pos < len(device.io) else {}
        instances.append({
            "index": index,
            "deviceId": dev_id,
            "location": loc,
            "io": dict(binds),
            "commands": {
                pin: reg.add(
                    f"{base}{suffix}.commands.{pin}", typ, f"{label}{shown}.{pin}", "command", sid,
                    device_id=dev_id, location=loc,
                )
                for pin, typ in _cmd_pins(device)
            },
            "status": {
                alias: reg.add(
                    f"{base}{suffix}.status.{alias}", typ, f"{label}{shown}.{alias}", "status", sid,
                    device_id=dev_id, location=loc,
                )
                for alias, typ in _status(device)
            },
        })
    return {
        "driver": device.spec.driver,
        "block": device.driver.block,
        "label": label,
        "component": device.component,
        "array": device.is_array,
        "count": device.count if device.is_array else 1,
        "instances": instances,
    }


def _station(em: frame.Em, reg: _Registry) -> dict[str, Any]:
    sc = MonitorScope(em.ws, em.st, em.devices, em.names)
    st, n, sid = em.st, em.names, em.st.station
    unit = f'"{UNITS_DB}".{n.unit}.'
    station_loc = em.ws.cell.stations.get(st.number, st.name or sid)
    return {
        "id": sid, "name": st.name or sid, "number": st.number, "role": st.role,
        "stationType": em.ws.station_types.get(sid), "location": station_loc,
        "unit": n.unit, "unitIndex": n.index, "em": n.em, "emMember": n.em_member,
        "sequenceDb": n.sequence_db, "controlNodes": n.control_nodes, "hmiDb": n.hmi,
        "alarmsDb": n.em_alarms if em.has_alarm else None,
        "initialStep": st.initial_step, "faultStep": st.fault_step, "stopStep": st.stop_step,
        "sequence": {
            key: reg.add(f'"{n.sequence_db}".{member}', typ, label, kind, sid)
            for key, (member, typ, label, kind) in _SEQUENCE.items()
        },
        "stepName": reg.add(f'"{n.hmi}".status.stepName', "WString", "当前步骤的名称", "step", sid),
        "unitState": {
            key: reg.add(unit + member, typ, label, "unit", sid)
            for key, (member, typ, label) in _UNIT.items()
        },
        "unitCommands": {
            key: reg.add(f'"{HMI_DB}".{n.unit}.{member}', typ, label, "command", sid)
            for key, (member, typ, label) in _UNIT_COMMANDS.items()
        },
        "report": {
            key: reg.add(f'"{n.ems_db}".{n.em_member}.{member}', typ, label, "report", sid)
            for key, (member, typ, label) in _REPORT.items()
        },
        "diag": {
            key: reg.add(f'"{DIAG_DB}".{sid}.{member}', typ, label, "diag", sid)
            for key, (member, typ, label) in _DIAG.items()
        },
        "alarms": {
            key.lower(): reg.add(f'"{n.em_alarms}".{member}', _ALARM_TYPES[key], f"首出故障 {key}", "alarm", sid)
            for key, member in ALARM_MEMBERS.items()
        } if em.has_alarm else {},
        "devices": {name: _device(device, n, reg, sid) for name, device in em.devices.items()},
        "variables": {
            name: reg.add(f'"{n.sequence_db}".stat_v_{name}', typ, f"变量 {name}", "variable", sid)
            for name, typ in st.vars.items()
        },
        "ports": {
            name: reg.add(
                f'"{n.sequence_db}".o_port_{name}' if port.direction == "out" else sc.port(name, False),
                port.type, port.label or name, "port", sid)
            for name, port in st.ports.items()
        },
        "steps": [_step(sc, reg, s) for s in sorted(st.steps, key=lambda item: item.step)],
        "guards": [_handler(sc, reg, h, None) for h in st.guards],
        "alarmTable": [
            {
                **item,
                "componentNo": item["component_no"],
                "problemNo": item["problem_no"],
                "stationNo": item["station"],
                "stationId": item.get("station_id", sid),
                "stationName": item.get("station_name", st.name or sid),
                "deviceId": item.get("device_id", ""),
                "physicalLocation": item.get("physical_location", ""),
                "id": f"alarm:{sid}:{number}",
                "kind": "alarm",
            }
            for number, item in enumerate(em.sc.alarms, 1)
        ],
    }


def build(ws: Workspace, ems: list[frame.Em]) -> dict[str, Any]:
    """整张表：工站（含步骤、动作、报警）、信号、上位机接口、变量登记、枚举。顺序全部确定。"""
    reg = _Registry()
    stations = [_station(em, reg) for em in ems]
    by_id = {s["id"]: s for s in stations}
    for link in ws.cell.links.values():
        target, port = link.target.split(".")
        source, pin = link.source.split(".")
        key = by_id[target]["ports"][port]
        reg.variables[key]["provider"] = dict(station=source, name=by_id[source]["name"], port=pin,
                                               role=link.role, relation=link.relation)

    sig_meta: dict[str, tuple[str, str]] = {}
    device_index: dict[str, dict[str, Any]] = {}
    for st_entry in stations:
        for dev_name, dev_info in st_entry["devices"].items():
            if dev_name == "Req":
                continue
            for inst in dev_info["instances"]:
                dev_id = inst.get("deviceId") or ""
                loc = inst.get("location") or st_entry["location"]
                if dev_id:
                    device_index[dev_id] = {
                        "deviceId": dev_id,
                        "location": loc,
                        "station": st_entry["id"],
                        "stationNumber": st_entry["number"],
                        "stationName": st_entry["name"],
                        "stationType": st_entry.get("stationType") or "",
                        "device": dev_name,
                        "index": inst.get("index"),
                        "driver": dev_info["driver"],
                        "block": dev_info["block"],
                        "label": dev_info["label"],
                        "component": dev_info.get("component") or "",
                        "io": inst.get("io") or {},
                    }
                for sig_ref in (inst.get("io") or {}).values():
                    if isinstance(sig_ref, str) and not sig_ref.startswith("@"):
                        sig_meta.setdefault(sig_ref, (dev_id, loc))

    signals: dict[str, Any] = {}
    for name in sorted(ws.cell.signals):
        signal = ws.cell.signals[name]
        member = "In" if signal.dir == "I" else "Out"
        label = frame._label(ws, name)
        s_dev_id, s_loc = sig_meta.get(name, ("", ws.cell.stations.get(signal.station, "")))
        signals[name] = {
            "dir": signal.dir, "type": signal.type, "label": label,
            "address": signal.address, "tag": signal.tag_name.strip() or name,
            "deviceId": s_dev_id, "location": s_loc,
            "variable": reg.add(
                f'"{IO_DB}".{member}.{name}', signal.type, label, "signal", str(signal.station),
                device_id=s_dev_id, location=s_loc,
            ),
        }

    host: dict[str, Any] = {
        "commands": {
            name: reg.add(f'"{HOST_DB}".Cmd.{name}', "Bool", HOST_LABEL[name], "host", "")
            for name in HOST_EDGE
        },
        "task": {
            name: reg.add(f'"{HOST_DB}".Task.{name}', typ, f"上位机：任务{name}", "host", "")
            for name, typ in HOST_LEVEL.items()
        },
        "params": {
            name: reg.add(f'"{HOST_DB}".Par.{name}', spec.type, spec.label or name, "param", "")
            for name, spec in ws.cell.params.items()
        },
        "status": {
            name: reg.add(f'"{HOST_DB}".Sts.{name}', spec.type, spec.label or name, "host", "")
            for name, spec in ws.cell.host.status.items()
        },
    }

    return {
        "schema": SCHEMA,
        "opcUa": {"defaultNamespace": 3, "nodeId": "ns={namespace};s={node}"},
        "enums": {
            "mode": {str(k): v for k, v in MODE_NAMES.items()},
            "unitState": {str(k): v for k, v in STATE_NAMES.items()},
            "stepState": {str(k): v for k, v in STEP_STATE_NAMES.items()},
            "reaction": {str(k): v for k, v in REACTION_CODE.items()},
        },
        "locations": {str(num): title for num, title in sorted(ws.cell.stations.items())},
        "deviceIndex": device_index,
        "stations": stations,
        "signals": signals,
        "host": host,
        "variables": {key: reg.variables[key] for key in sorted(reg.variables)},
    }
