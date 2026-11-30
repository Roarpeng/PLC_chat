"""Deterministic SCL emission for a station workspace (AF three-layer skeleton).

L3 驱动库原样拷贝；L2 的步序块、数据块和 IO 映射由 YAML 生成；L1 主控块只做接线和诊断汇总。
同一份 YAML 编译两次，输出逐字节相同。本模块不碰博途，也不调用任何模型。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import expr
from .spec import (
    RESERVED,
    SCL_TYPES,
    AlarmRef,
    DevUse,
    Handler,
    SpecError,
    Statement,
    Station,
    Step,
    Workspace,
    check_identifier,
    plan_devices,
)

HOST_EDGE = ("Start", "Cancel", "Reset")
HOST_LABEL = {"Start": "上位机：启动任务", "Cancel": "上位机：取消任务", "Reset": "上位机：故障复位"}
HOST_LEVEL: dict[str, str] = {"TaskNo": "DInt", "ToolNo": "Int", "JobNo": "Int"}
ALARM_DEVICE = "Alarm"
ALARM_DRIVER = "alarm_manager"
ALARM_BLOCK = "FB_AF_Alarm"
ALARM_MEMBERS = {
    "Active": "#stat_Alarm.o_bActive",
    "Station": "#stat_Alarm.o_First.Station",
    "Component": "#stat_Alarm.o_First.Component",
    "Problem": "#stat_Alarm.o_First.Problem",
    "Extra": "#stat_Alarm.o_First.Extra",
    "Count": "#stat_Alarm.o_diCount",
}
REQ_DEVICE = "Req"
REQ_DRIVER = "req_id"
RET_DEPTH = 4
UDT_FILE = "UDT_AF.scl"
UDT_BLOCKS = ("UDT_RobotCmd", "UDT_RobotSts", "UDT_AF_Alarm")
HOST_DB = "DB_Host"
DIAG_DB = "DB_AF_OPC_Diag"


# ---------------------------------------------------------------- name resolution

class Scope:
    """Resolves every reference of the step language and records the alarms that get raised."""

    def __init__(self, ws: Workspace, st: Station, devices: dict[str, DevUse]) -> None:
        self.ws = ws
        self.st = st
        self.devices = devices
        self.alarms: list[dict[str, Any]] = []

    def ref(self, name: str, index: str | None, member: str | None, write: bool) -> str:
        where = self.st.station
        sfile = getattr(self.ws, "station_files", {}).get(where, f"stations/{where}.yaml")
        if name == "Host":
            if member in HOST_EDGE or member in HOST_LEVEL:
                if write:
                    raise SpecError(f"{where}: Host.{member} 只能读", code="illegal_write", file=sfile, station=where)
                return f"#tmp_h_{member}" if member in HOST_EDGE else f"#i_h_{member}"
            raise SpecError(f"{where}: 上位机没有 {member} 这个字段", code="dangling_ref", file=sfile, station=where)
        if name == "Param":
            if member not in self.ws.cell.params:
                raise SpecError(f"{where}: 参数 {member} 没有在 cell.yaml 里定义", code="dangling_ref", file=sfile, station=where)
            return f"#i_p_{member}"
        if name == "IO":
            signal = self.ws.cell.signals.get(member)
            if signal is None:
                raise SpecError(f"{where}: 信号 {member} 没有在 cell.yaml 里定义", code="dangling_ref", file=sfile, station=where)
            if write and signal.dir != "Q":
                raise SpecError(f"{where}: 信号 {member} 是输入，不能写", code="illegal_write", file=sfile, station=where)
            if signal.dir == "Q":
                owner = signal.owner_station or next(iter(sorted(self.ws.stations)))
                if where != owner:
                    raise SpecError(f"{where}: 输出 IO.{member} 的写入方是 {owner}", code="illegal_write", file=sfile, station=where)
                return f"#o_s_{member}"
            return f"#i_s_{member}"
        if name == "Port":
            port = self.st.ports.get(member or "") if index is None else None
            if port is None:
                raise SpecError(f"{where}: 端口 Port.{member} 没有定义", code="dangling_ref", file=sfile, station=where, port=member or "")
            if write and port.direction != "out":
                raise SpecError(f"{where}: 输入端口 Port.{member} 不能写", code="illegal_write", file=sfile, station=where, port=member or "")
            return f"#stat_port_{member}" if port.direction == "out" else f"#i_port_{member}"
        if name == "Step" and index is None and member is None:
            return "#stat_iStep"
        if name == "StepState" and index is None and member is None:
            return "#tmp_iState"
        if name == ALARM_DEVICE:
            if ALARM_DRIVER not in self.ws.registry.drivers:
                raise SpecError(f"{where}: 使用了 Alarm.{member}，但注册表缺少 {ALARM_DRIVER} 驱动", code="missing_alarm_driver", file=sfile, station=where)
            if member not in ALARM_MEMBERS:
                raise SpecError(f"{where}: Alarm.{member} 不存在", code="dangling_ref", file=sfile, station=where)
            return ALARM_MEMBERS[member]
        device = self.devices.get(name)
        if device is not None:
            if index is not None and not device.is_array:
                raise SpecError(f"{where}: {name} 不是数组设备，不能带下标", code="invalid_ref", file=sfile, station=where)
            if index is None and device.is_array:
                raise SpecError(f"{where}: {name} 是数组设备，引用时必须带下标", code="invalid_ref", file=sfile, station=where)
            pin = device.driver.status.get(member)
            if pin is None:
                raise SpecError(f"{where}: 驱动 {device.spec.driver} 没有状态 {member}", code="dangling_ref", file=sfile, station=where)
            return f"#stat_{name}{f'[{index}]' if index is not None else ''}.{pin}"
        if index is None and member is None:
            if name in self.st.vars:
                return f"#stat_v_{name}"
            raise SpecError(f"{where}: 变量 {name} 没有定义", code="dangling_ref", file=sfile, station=where)
        suffix = f"[{index}]" if index is not None else ""
        raise SpecError(f"{where}: 无法识别的引用 {name}{suffix}{f'.{member}' if member else ''}", code="dangling_ref", file=sfile, station=where)


# ---------------------------------------------------------------- small helpers

def _indent(lines: list[str], level: int) -> list[str]:
    pad = "    " * level
    return [pad + line if line else line for line in lines]


def _decl(name: str, typ: str, comment: str = "", init: str = "") -> str:
    left = f"{name} : {typ}{f' := {init}' if init else ''};"
    return f"{left:<50}// {comment}" if comment else left


def _scl(value: Any, sc: Scope, write: bool = False) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    try:
        node = expr.parse(str(value))
    except expr.ExprError as exc:
        raise SpecError(f"{sc.st.station}: {exc}") from None
    if write and node[0] != "ref":
        raise SpecError(f"{sc.st.station}: 赋值左边必须是变量或输出信号：{value}")
    return expr.to_scl(node, sc, write)


def _type(typ: str) -> str:
    """Basic types and the Struct keyword stay bare; user-defined types must be quoted in SCL."""
    return typ if typ in SCL_TYPES or typ == "Struct" else f'"{typ}"'


def _array_type(typ: str, device: DevUse) -> str:
    return f"Array[1..{device.count}] of {_type(typ)}" if device.is_array else _type(typ)


def _jump(target: int) -> list[str]:
    return [f"#stat_iStep := {target};", "#tmp_bJump := TRUE;"]


def _push(entry: int, ret: int) -> list[str]:
    return [
        f"IF (#stat_iRetSp < {RET_DEPTH}) THEN",
        "    #stat_iRetSp := #stat_iRetSp + 1;",
        f"    #stat_iRet[#stat_iRetSp] := {ret};",
        "END_IF;",
    ] + _jump(entry)


def _pop() -> list[str]:
    return [
        "IF (#stat_iRetSp > 0) THEN",
        "    #stat_iStep := #stat_iRet[#stat_iRetSp];",
        "    #stat_iRetSp := #stat_iRetSp - 1;",
        "    #tmp_bJump := TRUE;",
        "END_IF;",
    ]


# ---------------------------------------------------------------- statements

def _action(s: Statement, sc: Scope) -> list[str]:
    device_name, _, action_name = s.call.partition(".")
    device = sc.devices.get(device_name)
    if device is None or not action_name:
        raise SpecError(f"{sc.st.station}: 没有设备 {device_name}")
    action = device.driver.actions.get(action_name)
    if action is None:
        raise SpecError(f"{sc.st.station}: 设备 {device_name} 没有动作 {action_name}")
    if len(s.args) != len(action.params):
        raise SpecError(
            f"{sc.st.station}: {s.call} 需要 {len(action.params)} 个参数，给了 {len(s.args)} 个"
        )
    bound = {name: _scl(arg, sc) for name, arg in zip(action.params, s.args)}
    target = f"#stat_cmd{device_name}"
    if s.index is not None:
        if not device.is_array:
            raise SpecError(f"{sc.st.station}: {device_name} 不是数组设备，不能带 index")
        target += f"[{_scl(s.index, sc)}]"
    elif device.is_array:
        raise SpecError(f"{sc.st.station}: {device_name} 是数组设备，调用 {action_name} 时必须给 index")
    out = []
    for pin, value in action.cmd.items():
        if isinstance(value, str) and value.startswith("{") and value.endswith("}") and value[1:-1] in bound:
            text = bound[value[1:-1]]
        else:
            if isinstance(value, str) and "{" in value:
                raise SpecError(f"{sc.st.station}: {s.call} 的占位符只能单独占一个值")
            text = _scl(value, sc)
        out.append(f"{target}.{pin} := {text};")
    return out


def _stmts(stmts: tuple[Statement, ...], sc: Scope) -> list[str]:
    out: list[str] = []
    for s in stmts:
        if s.call is not None:
            out += _action(s, sc)
        elif s.set is not None:
            out.append(f"{_scl(s.set, sc, write=True)} := {_scl(s.value, sc)};")
        elif s.if_ is not None:
            out.append(f"IF {_scl(s.if_, sc)} THEN")
            out += _indent(_stmts(s.do, sc), 1)
            out.append("END_IF;")
        else:
            raise SpecError(f"{sc.st.station}: 语句必须是 set、call 或 if")
    return out


def _alarm(ref: AlarmRef, sc: Scope, where: str) -> list[str]:
    component = sc.ws.cell.components.get(ref.component)
    problem = sc.ws.cell.problems.get(ref.problem)
    if component is None or problem is None:
        raise SpecError(f"{sc.st.station}: {where} 的报警 {ref.component}/{ref.problem} 没有在 cell.yaml 里定义")
    if ref.station == "":
        if component.station == "dock":
            raise SpecError(
                f"{sc.st.station}: {where}: 执行元件 {ref.component} 属于工具休息工位，报警时必须用 station 给出工位"
            )
        station = str(component.station)
    else:
        station = _scl(ref.station, sc)
    sc.alarms.append({
        "where": where,
        "component": ref.component, "component_no": component.number,
        "problem": ref.problem, "problem_no": problem,
        "station": station if ref.station == "" else str(ref.station),
    })
    return [
        "#tmp_bAlmRaise := TRUE;",
        f"#tmp_iAlmStation := {station};",
        f"#tmp_iAlmComponent := {component.number};",
        f"#tmp_iAlmProblem := {problem};",
        f"#tmp_iAlmExtra := {_scl(ref.extra, sc) if ref.extra is not None else '0'};",
    ]


def _handlers(handlers: tuple[Handler, ...], sc: Scope, step: Step | None, where: str) -> list[str]:
    out: list[str] = []
    for number, h in enumerate(handlers):
        if not (h.do or h.alarm is not None or h.goto is not None or h.call is not None):
            raise SpecError(f"{sc.st.station}: {where} 的第 {number + 1} 个 on 处理器没有动作")
        out.append(f"{'IF' if number == 0 else 'ELSIF'} ({_scl(h.if_, sc)}) THEN")
        body = _stmts(h.do, sc)
        if h.alarm is not None:
            body += _alarm(h.alarm, sc, where)
        if h.call is not None:
            entry = sc.st.sequences.get(h.call)
            ret = h.return_ if h.return_ is not None else (step.next if step is not None else None)
            if entry is None or ret is None:
                raise SpecError(
                    f"{sc.st.station}: {where} 调用 {h.call} 时，序列必须已定义，并且要有 return 或所在步骤的 next"
                )
            body += _push(entry, ret)
        elif h.goto is not None:
            body += _jump(h.goto)
        elif h.alarm is not None:
            body += _jump(sc.st.fault_step)
        out += _indent(body, 1)
    out.append("END_IF;")
    return out


def _step_block(s: Step, sc: Scope) -> list[str]:
    st = sc.st
    label = f"步骤 {s.step} {s.name}".rstrip()
    out = [f"{s.step}:"]
    if s.name:
        out.append(f"    // {s.name}")
    if s.call is not None:
        entry = st.sequences.get(s.call)
        if entry is None or s.next is None:
            raise SpecError(f"{st.station}: {label} 是调用步骤，序列必须已定义，并且要用 next 给出返回步骤")
        enter = _stmts(s.do, sc) + _push(entry, s.next)
    else:
        enter = _stmts(s.do, sc)
    if enter:
        out += ["    IF #tmp_bEnter THEN", *_indent(enter, 2), "    END_IF;"]
    if s.when:
        out += ["    IF NOT #tmp_bJump THEN", *_indent(_handlers(s.when, sc, s, label), 2), "    END_IF;"]
    if s.call is None:
        if s.after is not None and s.wait is not None:
            raise SpecError(f"{st.station}: {label} 的 after 和 wait 不能同时写")
        if (s.timeout_ms is None) != (s.on_timeout is None):
            raise SpecError(f"{st.station}: {label} 的 timeout_ms 和 on_timeout 必须成对出现")
        if s.after is not None:
            condition, stable = "TRUE", _scl(s.after, sc)
        else:
            condition = _scl(s.wait, sc) if s.wait is not None else "TRUE"
            if s.stable is not None:
                stable = _scl(s.stable, sc)
            else:
                stable = f"T#{s.stable_ms}ms"
        out.append(f"    #tmp_bWaitCond := {condition};")
        out.append(f"    #tmp_tWaitPt := {stable};")
        if s.next is not None or s.return_:
            out.append("    #tmp_bHasNext := TRUE;")
        if s.return_:
            out.append("    #tmp_bReturn := TRUE;")
        if s.next is not None:
            out.append(f"    #tmp_iNext := {s.next};")
        if s.timeout_ms is not None and s.on_timeout is not None:
            goto = s.on_timeout.goto if s.on_timeout.goto is not None else st.fault_step
            out += [
                "    #tmp_bHasTimeout := TRUE;",
                f"    #tmp_tTimeout := T#{s.timeout_ms}ms;",
                f"    #tmp_iOnTimeout := {goto};",
            ]
    return out


# ---------------------------------------------------------------- devices

def _default(ps: Any, sc: Scope) -> str:
    """Value for an input pin that the device left unbound: the registry default, else a zero."""
    if ps.init is not None:
        return _scl(ps.init, sc)
    return {"Bool": "FALSE", "Int": "0", "DInt": "0", "Real": "0.0"}.get(ps.type, "0")


def _device_call(device: DevUse, sc: Scope) -> list[str]:
    suffix = "[#tmp_i]" if device.is_array else ""
    bound = {pin for binds in device.io for pin in binds}

    def io_ref(pin: str, out: bool) -> str:
        return f"#{'o' if out else 'i'}_{device.name}_{pin}{suffix}"

    args: list[str] = []
    for pin, ps in device.driver.pins_in.items():
        if ps.kind == "cmd":
            value = f"#stat_cmd{device.name}{suffix}.{pin}"
        elif ps.kind == "param":
            if pin in device.spec.params:
                value = _scl(device.spec.params[pin], sc)
            elif ps.init is not None:
                value = _scl(ps.init, sc)
            else:
                raise SpecError(f"{sc.st.station}: 设备 {device.name} 必须给出参数 {pin}")
        else:
            value = io_ref(pin, False) if pin in bound else _default(ps, sc)
        args.append(f"{pin} := {value}")
    args += [f"{pin} => {io_ref(pin, True)}" for pin, ps in device.driver.pins_out.items()
             if ps.kind == "io" and pin in bound]
    head = f"#stat_{device.name}{suffix}"
    lines = [f"{head}(", *[f"    {arg}," for arg in args[:-1]], f"    {args[-1]});"] if args else [f"{head}();"]
    oneshot = sorted({pin for action in device.driver.actions.values() for pin in action.oneshot})
    lines += [f"#stat_cmd{device.name}{suffix}.{pin} := FALSE;" for pin in oneshot]
    if device.is_array:
        return [f"FOR #tmp_i := 1 TO {device.count} DO", *_indent(lines, 1), "END_FOR;"]
    return lines


def _device_output_signals(devices: dict[str, DevUse]) -> set[str]:
    """Signals driven by a driver block. They must not also get a station-level output, which would overwrite them."""
    return {
        binds[pin]
        for device in devices.values() if device.name != REQ_DEVICE
        for pin, ps in device.driver.pins_out.items() if ps.kind == "io"
        for binds in device.io if pin in binds
    }


# ---------------------------------------------------------------- station FB

def _station_fb(ws: Workspace, st: Station, devices: dict[str, DevUse]) -> tuple[str, Scope]:
    sc = Scope(ws, st, devices)
    real = [d for d in devices.values() if d.name != REQ_DEVICE]
    req = devices.get(REQ_DEVICE)
    alarm_driver = ws.registry.drivers.get(ALARM_DRIVER)
    has_alarm = alarm_driver is not None and alarm_driver.block == ALARM_BLOCK
    station_names = ws.cell.stations
    owned = _device_output_signals(devices)
    for name in owned:
        if name not in ws.cell.signals:
            continue
        signal = ws.cell.signals[name]
        owner = signal.owner_station or next(iter(sorted(ws.stations)))
        if owner != st.station:
            raise SpecError(f"{st.station}: 驱动输出 {name} 的写入方是 {owner}", code="illegal_write", station=st.station)

    inputs = [_decl(f"i_h_{name}", "Bool", HOST_LABEL[name]) for name in HOST_EDGE]
    inputs += [_decl(f"i_h_{name}", typ, f"上位机：任务{name}") for name, typ in HOST_LEVEL.items()]
    inputs += [_decl(f"i_p_{name}", ps.type, ps.label or name) for name, ps in ws.cell.params.items()]
    inputs += [_decl(f"i_port_{name}", port.type, port.label or name)
               for name, port in st.ports.items() if port.direction == "in"]
    outputs: list[str] = []
    outputs += [_decl(f"o_port_{name}", port.type, port.label or name)
                for name, port in st.ports.items() if port.direction == "out"]
    for name, sg in ws.cell.signals.items():
        line = _decl(
            f"{'o' if sg.dir == 'Q' else 'i'}_s_{name}", sg.type,
            sg.label or f"{station_names.get(sg.station, sg.station)} {sg.component}",
        )
        if sg.dir == "I":
            inputs.append(line)
        elif name not in owned and st.station == (sg.owner_station or next(iter(sorted(ws.stations)))):
            outputs.append(line)
    for device in real:
        label = device.spec.label or device.name
        bound = {pin for binds in device.io for pin in binds}
        for pin, ps in device.driver.pins_in.items():
            if ps.kind == "io" and pin in bound:
                inputs.append(_decl(f"i_{device.name}_{pin}", _array_type(ps.type, device), f"{label}.{pin}"))
        for pin, ps in device.driver.pins_out.items():
            if ps.kind == "io" and pin in bound:
                outputs.append(_decl(f"o_{device.name}_{pin}", _array_type(ps.type, device), f"{label}.{pin}"))
    outputs += [
        _decl("o_iStep", "Int", "当前步骤"),
        _decl("o_iState", "Int", "0 空闲，1 运行，2 故障"),
        _decl("o_wBlockCode", "Word", "首出故障的编码"),
    ]
    default_host_owner = ws.cell.host.owner_station or next(iter(sorted(ws.stations)))
    host_outputs = [
        (name, status) for name, status in ws.cell.host.status.items()
        if (status.owner_station or default_host_owner) == st.station
    ]
    outputs += [_decl(f"o_x_{name}", status.type, status.label or name) for name, status in host_outputs]

    statics = [
        _decl("stat_iStep", "Int", "当前步骤", str(st.initial_step)),
        _decl("stat_iPrevStep", "Int", "上一扫描周期的步骤", "-1"),
        _decl("stat_tonStep", "TON_TIME", "步骤内已经过的时间"),
        _decl("stat_tonWait", "TON_TIME", "等待条件的稳定时间"),
        _decl("stat_iRet", f"Array[1..{RET_DEPTH}] of Int", "调用返回栈"),
        _decl("stat_iRetSp", "Int", "返回栈指针"),
    ]
    statics += [_decl(f"stat_h_{name}", "Bool", f"上一扫描周期的 {name}") for name in HOST_EDGE]
    statics += [_decl(f"stat_v_{name}", typ, f"变量 {name}") for name, typ in st.vars.items()]
    statics += [_decl(f"stat_port_{name}", port.type, port.label or name)
                for name, port in st.ports.items() if port.direction == "out"]
    for device in devices.values():
        label = "请求编号" if device.name == REQ_DEVICE else (device.spec.label or device.name)
        statics.append(_decl(
            f"stat_{device.name}", _array_type(device.driver.block, device), label,
        ))
        cmd = [(pin, ps.type) for pin, ps in device.driver.pins_in.items() if ps.kind == "cmd"]
        if cmd:
            statics.append(f"stat_cmd{device.name} : {_array_type('Struct', device)}")
            statics += [f"    {pin} : {typ};" for pin, typ in cmd]
            statics.append("END_STRUCT;")
    if has_alarm:
        statics.append(_decl("stat_Alarm", f'"{ALARM_BLOCK}"', "报警管理"))

    temps = [
        _decl("tmp_h_Start", "Bool", "上位机启动的上升沿"), _decl("tmp_h_Cancel", "Bool", "取消的上升沿"),
        _decl("tmp_h_Reset", "Bool", "复位的上升沿"), _decl("tmp_i", "Int", "循环下标"),
        _decl("tmp_bEnter", "Bool", "本扫描周期刚进入当前步骤"), _decl("tmp_bJump", "Bool", "本扫描周期已经转移"),
        _decl("tmp_bWaitCond", "Bool", "当前步骤的等待条件"), _decl("tmp_tWaitPt", "Time", "等待条件的稳定时间"),
        _decl("tmp_iNext", "Int", "等待满足后去的步骤"), _decl("tmp_bHasNext", "Bool", "当前步骤有后继或返回"),
        _decl("tmp_bReturn", "Bool", "等待满足后返回调用方"), _decl("tmp_bHasTimeout", "Bool", "当前步骤有超时"),
        _decl("tmp_tTimeout", "Time", "当前步骤的超时时间"), _decl("tmp_iOnTimeout", "Int", "超时后去的步骤"),
        _decl("tmp_bAlmRaise", "Bool", "本扫描周期要产生的报警"), _decl("tmp_iAlmStation", "Int", "报警工位"),
        _decl("tmp_iAlmComponent", "Int", "报警执行元件"), _decl("tmp_iAlmProblem", "Int", "报警问题"),
        _decl("tmp_iAlmExtra", "Int", "报警附加码"), _decl("tmp_iState", "Int", "单元状态"),
        _decl("tmp_wStation", "Word", "首出故障的工位码"), _decl("tmp_wComponent", "Word", "首出故障的元件码"),
    ]

    body: list[str] = []
    add = body.append
    add("// ===== 1. 上位机命令：取上升沿 =====")
    for name in HOST_EDGE:
        add(f"#tmp_h_{name} := #i_h_{name} AND NOT #stat_h_{name};")
        add(f"#stat_h_{name} := #i_h_{name};")
    add("")
    add("// ===== 2. 设备调用 =====")
    for device in real:
        body += _device_call(device, sc)
    add("")
    add("// ===== 3. 步序引擎 =====")
    for line in ("#tmp_bAlmRaise := FALSE;", "#tmp_bEnter := (#stat_iStep <> #stat_iPrevStep);",
                 "#stat_iPrevStep := #stat_iStep;",
                 "#tmp_bJump := FALSE;", "#tmp_bWaitCond := FALSE;", "#tmp_tWaitPt := T#0ms;",
                 "#tmp_iNext := 0;", "#tmp_bHasNext := FALSE;", "#tmp_bReturn := FALSE;",
                 "#tmp_bHasTimeout := FALSE;", "#tmp_tTimeout := T#24h;"):
        add(line)
    guarded = sorted({s.step for s in st.steps if s.no_guard} | {st.fault_step})
    if st.guards:
        add(f"IF {' AND '.join(f'(#stat_iStep <> {n})' for n in guarded)} THEN")
        body += _indent(_handlers(st.guards, sc, None, "常驻监视"), 1)
        add("END_IF;")
    add("IF NOT #tmp_bJump THEN")
    add("    CASE #stat_iStep OF")
    for s in sorted(st.steps, key=lambda item: item.step):
        body += _indent(_step_block(s, sc), 1)
    add("    END_CASE;")
    add("END_IF;")
    add("")
    add("// 定时器：进入步骤的那个扫描周期复位")
    add("#stat_tonStep(IN := (NOT #tmp_bEnter) AND (NOT #tmp_bJump), PT := T#24h);")
    add("#stat_tonWait(IN := #tmp_bWaitCond AND (NOT #tmp_bEnter) AND (NOT #tmp_bJump), PT := #tmp_tWaitPt);")
    add("IF (NOT #tmp_bJump) AND #tmp_bHasNext THEN")
    add("    IF #tmp_bWaitCond AND #stat_tonWait.Q THEN")
    then_steps = [s for s in st.steps if s.then]
    if then_steps:
        add("        CASE #stat_iStep OF")
        for s in sorted(then_steps, key=lambda item: item.step):
            add(f"        {s.step}:")
            body += _indent(_stmts(s.then, sc), 3)
        add("        END_CASE;")
    add("        IF #tmp_bReturn THEN")
    body += _indent(_pop(), 3)
    add("        ELSE")
    add("            #stat_iStep := #tmp_iNext;")
    add("            #tmp_bJump := TRUE;")
    add("        END_IF;")
    add("    ELSIF #tmp_bHasTimeout AND (#stat_tonStep.ET >= #tmp_tTimeout) THEN")
    timed = sorted((s for s in st.steps if s.on_timeout is not None), key=lambda item: item.step)
    if timed:
        add("        CASE #stat_iStep OF")
        for s in timed:
            add(f"        {s.step}:")
            body += _indent(_alarm(s.on_timeout.alarm, sc, f"步骤 {s.step} {s.name}".rstrip()), 3)
        add("        END_CASE;")
    add("        #stat_iStep := #tmp_iOnTimeout;")
    add("        #tmp_bJump := TRUE;")
    add("    END_IF;")
    add("END_IF;")  # 结束外层的“没有转移且下一步非零”
    add("")
    if sc.alarms and not has_alarm:
        raise SpecError(
            f"{st.station}: 工站使用了报警，但 af-driver-registry.yaml 缺少 {ALARM_DRIVER} ({ALARM_BLOCK})",
            code="missing_alarm_driver",
            file="af-driver-registry.yaml",
            station=st.station,
        )
    add("// ===== 4. 报警与请求编号 =====")
    if has_alarm:
        if task_var := st.task_var:
            task_expr = _scl(task_var, sc)
        else:
            task_expr = "0"
        request_expr = _scl(st.request_var, sc) if st.request_var else "0"
        add("#stat_Alarm(i_bRaise := #tmp_bAlmRaise, i_iStation := #tmp_iAlmStation,")
        add("    i_iComponent := #tmp_iAlmComponent, i_iProblem := #tmp_iAlmProblem, i_iExtra := #tmp_iAlmExtra,")
        add(f"    i_diTaskNo := {task_expr}, i_diReqId := {request_expr}, i_bReset := #tmp_h_Reset);")
    if req is not None:
        cmd_pins = [pin for pin, ps in req.driver.pins_in.items() if ps.kind == "cmd"]
        add(f"#stat_{REQ_DEVICE}(" + ", ".join(f"{pin} := #stat_cmd{REQ_DEVICE}.{pin}" for pin in cmd_pins) + ");")
        oneshot = sorted({pin for action in req.driver.actions.values() for pin in action.oneshot})
        body += [f"#stat_cmd{REQ_DEVICE}.{pin} := FALSE;" for pin in oneshot]
    add("")
    add("// ===== 5. 输出 =====")
    add("#o_iStep := #stat_iStep;")
    add(f"IF (#stat_iStep = {st.fault_step}) THEN")
    add("    #tmp_iState := 2;")
    add(f"ELSIF (#stat_iStep = {st.initial_step}) THEN")
    add("    #tmp_iState := 0;")
    add("ELSE")
    add("    #tmp_iState := 1;")
    add("END_IF;")
    add("#o_iState := #tmp_iState;")
    if st.tool is not None:
        allowed = sorted(s.step for s in st.steps if s.tool_on)
        if not allowed:
            raise SpecError(f"{st.station}: 配了 tool，但没有任何步骤标记 tool_on", code="unused_tool", station=st.station)
        condition = " OR ".join(f"(#stat_iStep = {n})" for n in allowed)
        if st.tool.allow:
            condition = f"({condition}) AND ({_scl(st.tool.allow, sc)})"
        add(f"#o_s_{st.tool.signal} := ({condition}) AND (#tmp_iState = 1);")
    for name, port in st.ports.items():
        if port.direction == "out":
            add(f"#o_port_{name} := #stat_port_{name};")
    for name, status in host_outputs:
        add(f"#o_x_{name} := {_scl(status.value, sc)};")
    if has_alarm:
        # 高 8 位是工位，中间 4 位是执行元件，低 4 位是问题。按位拼装，避免 16 位整数乘法溢出。
        add("tmp_wStation := INT_TO_WORD(#stat_Alarm.o_First.Station);")
        add("tmp_wComponent := INT_TO_WORD(#stat_Alarm.o_First.Component);")
        add("#o_wBlockCode := (SHL(IN := #tmp_wStation, N := 8) OR SHL(IN := #tmp_wComponent, N := 4)) OR INT_TO_WORD(#stat_Alarm.o_First.Problem);")
    else:
        add("#o_wBlockCode := 16#0000;")
    text = _logic_block(f'FUNCTION_BLOCK "FB_{st.station}_Auto"', [
        ("VAR_INPUT", inputs), ("VAR_OUTPUT", outputs), ("VAR", statics), ("VAR_TEMP", temps),
    ], body, "END_FUNCTION_BLOCK")
    return text, sc


# ---------------------------------------------------------------- block shells

def _logic_block(header: str, sections: list[tuple[str, list[str]]], body: list[str], tail: str) -> str:
    out = [header, "{ S7_Optimized_Access := 'TRUE' }", "VERSION : 1.0"]
    for keyword, lines in sections:
        if not lines:
            continue
        out.append(f"   {keyword}")
        out += [f"      {line}" for line in lines]
        out.append("   END_VAR")
    out.append("   BEGIN")
    out += [f"      {line}" if line else "" for line in body]
    out.append(f"   {tail}")
    return "\n".join(out) + "\n"


def _struct(name: str, fields: list[str]) -> list[str]:
    return [f"{name} : Struct", *[f"    {line}" for line in fields], "END_STRUCT;"]


def _global_db(name: str, members: list[str], optimized: bool = True) -> str:
    access = "'TRUE'" if optimized else "'FALSE'"
    return "\n".join([
        f'DATA_BLOCK "{name}"', "{ S7_Optimized_Access := " + access + " }", "VERSION : 0.1",
        "   NON_RETAIN", "   STRUCT", *[f"      {line}" for line in members], "   END_STRUCT;",
        "   BEGIN", "", "   END_DATA_BLOCK", "",
    ])


def _instance_db(name: str, fb: str) -> str:
    return "\n".join([
        f'DATA_BLOCK "{name}"', "{ S7_Optimized_Access := 'TRUE' }", f'"{fb}"', "BEGIN", "END_DATA_BLOCK", "",
    ])


def _global_ref(ref: str, iodb: str, direction: str) -> str:
    if ref.startswith("@"):
        block, _, member = ref[1:].partition(".")
        return f'"{block}".{member}'
    return f'"{iodb}".{direction}.{ref}'


# ---------------------------------------------------------------- L1 and data blocks

def _main_fb(ws: Workspace, plans: dict[str, dict[str, DevUse]]) -> str:
    body: list[str] = ["// ===== IO 映射。地址只出现在各 FC_STxx_IO 里 ====="]
    body += [f'"FC_{sid}_IO"();' for sid in plans]
    body.append("")
    for sid, devices in plans.items():
        iodb, data = f"DB_{sid}_IO", f"DB_{sid}_Data"
        args = [f'i_h_{name} := "{HOST_DB}".Cmd.{name}' for name in HOST_EDGE]
        args += [f'i_h_{name} := "{HOST_DB}".Task.{name}' for name in HOST_LEVEL]
        args += [f'i_p_{name} := "{HOST_DB}".Par.{name}' for name in ws.cell.params]
        args += [f'i_s_{name} := "{iodb}".In.{name}' for name, sg in ws.cell.signals.items() if sg.dir == "I"]
        for name, port in ws.stations[sid].ports.items():
            if port.direction == "in":
                source = next(link.source for link in ws.cell.links.values() if link.target == f"{sid}.{name}")
                source_sid, source_port = source.split(".")
                args.append(f'i_port_{name} := "DB_AF_Links".{source_sid}_{source_port}')
        after: list[str] = []
        before: list[str] = []
        for device in devices.values():
            if device.name == REQ_DEVICE:
                continue
            for number, binds in enumerate(device.io, 1):
                index = f"[{number}]" if device.is_array else ""
                for pin, ref in binds.items():
                    incoming = pin in device.driver.pins_in
                    formal = f"{'i' if incoming else 'o'}_{device.name}_{pin}{index}"
                    target = _global_ref(ref, iodb, "In" if incoming else "Out")
                    if not incoming:
                        after.append(f'{target} := "{data}".{formal};')
                    elif device.is_array:
                        # 调用时不能在参数表里给数组元素赋值，先写进实例数据块再调用
                        before.append(f'"{data}".{formal} := {target};')
                    else:
                        args.append(f"{formal} := {target}")
        owned = _device_output_signals(devices)
        after += [f'"{iodb}".Out.{name} := "{data}".o_s_{name};'
                  for name, sg in ws.cell.signals.items() if sg.dir == "Q" and name not in owned
                  and sid == (sg.owner_station or next(iter(plans)))]
        after += [f'"DB_AF_Links".{sid}_{name} := "{data}".o_port_{name};'
                  for name, port in ws.stations[sid].ports.items() if port.direction == "out"]
        default_host_owner = ws.cell.host.owner_station or next(iter(plans))
        after += [
            f'"{HOST_DB}".Sts.{name} := "{data}".o_x_{name};'
            for name, status in ws.cell.host.status.items()
            if sid == (status.owner_station or default_host_owner)
        ]
        after += [
            f'"{DIAG_DB}".{sid}.iCurrentStep := "{data}".o_iStep;',
            f'"{DIAG_DB}".{sid}.iState := "{data}".o_iState;',
            f'"{DIAG_DB}".{sid}.bFault := ("{data}".o_iState = 2);',
            f'"{DIAG_DB}".{sid}.wBlockCode := "{data}".o_wBlockCode;',
        ]
        body += before
        body += [f'"{data}"(', *[f"    {arg}," for arg in args[:-1]], f"    {args[-1]});"] + after + [""]
    first = ws.cell.host.step_station or next(iter(plans))
    fault_op = " AND " if ws.cell.host.fault_rule == "all" else " OR "
    body.append("// ===== 汇总 =====")
    body.append("#o_bFault := " + fault_op.join(f'("DB_{sid}_Data".o_iState = 2)' for sid in plans) + ";")
    body.append(f'#o_iStep := "DB_{first}_Data".o_iStep;')
    return _logic_block('FUNCTION_BLOCK "FB_AF_Main"', [
        ("VAR_OUTPUT", [_decl("o_bFault", "Bool", "单元有故障"), _decl("o_iStep", "Int", "当前步骤")]),
    ], body, "END_FUNCTION_BLOCK")


def _io_fc(sid: str) -> str:
    # 函数块必须写返回类型
    return "\n".join([
        f'FUNCTION "FC_{sid}_IO" : Void', "{ S7_Optimized_Access := 'TRUE' }", "VERSION : 0.1",
        "   BEGIN",
        "      // IO 还没有绑定。绑定时由 IO 表在这里生成 %I、%Q 与映像数据块之间的读写。",
        "   END_FUNCTION", "",
    ])


def _robot_dbs(plans: dict[str, dict[str, DevUse]]) -> dict[str, list[str]]:
    """Telegram data blocks referenced with ``@DB.Member``: one DB per root, fields typed by the pin."""
    roots: dict[str, dict[str, str]] = {}
    for devices in plans.values():
        for device in devices.values():
            for binds in device.io:
                for pin, ref in binds.items():
                    if ref.startswith("@"):
                        root, _, member = ref[1:].partition(".")
                        typ = device.driver.pins_in[pin].type if pin in device.driver.pins_in else device.driver.pins_out[pin].type
                        roots.setdefault(root, {})[member] = f'"{typ}"'
    return {root: [f"{member} : {typ};" for member, typ in sorted(members.items())] for root, members in roots.items()}


# ---------------------------------------------------------------- entry

@dataclass
class CompileResult:
    files: dict[str, str]
    blocks: list[str]
    alarms: list[dict[str, Any]]


def _library_order(sources: dict[str, str]) -> list[str]:
    """Blocks in dependency order: a block that calls another comes after it."""
    names = sorted(sources)
    order: list[str] = []
    pending = list(names)
    while pending:
        ready = [name for name in pending if all(other == name or other not in sources[name] for other in names)]
        if not ready:
            raise SpecError("驱动库里有互相调用的块，排不出先后顺序")
        order += ready
        pending = [name for name in pending if name not in ready]
        names = [name for name in names if name not in ready]
    return order


def compile_workspace(ws: Workspace) -> CompileResult:
    plans = ws.plans if getattr(ws, "plans", None) else {sid: plan_devices(ws, st) for sid, st in sorted(ws.stations.items())}
    for sid, st in sorted(ws.stations.items()):
        devices = plans[sid]
        for name in st.vars:
            check_identifier(name, f"{sid} 变量 {name}", station=sid)
        overlap = set(st.vars) & (set(devices) | RESERVED)
        if overlap:
            raise SpecError(f"{sid}: 变量名与设备名或保留名冲突: {sorted(overlap)}", code="name_conflict", station=sid)
        bad = {name: typ for name, typ in st.vars.items() if typ not in SCL_TYPES}
        if bad:
            raise SpecError(f"{sid}: 变量类型不支持: {bad}", code="unsupported_type", station=sid)
        if st.tool is not None:
            signal = ws.cell.signals.get(st.tool.signal)
            if signal is None or signal.dir != "Q":
                raise SpecError(f"{sid}: tool.signal {st.tool.signal} 必须是已定义的输出信号", code="dangling_ref", station=sid)
            if st.tool.signal in _device_output_signals(devices):
                raise SpecError(f"{sid}: tool.signal {st.tool.signal} 已经由驱动块驱动，不能再当扳机信号", code="multi_writer", station=sid)
        for name in (st.task_var, st.request_var):
            if name is not None and name not in st.vars:
                raise SpecError(f"{sid}: {name} 必须是本工站定义的变量", code="dangling_ref", station=sid)

    alarm = ws.registry.drivers.get(ALARM_DRIVER)
    if alarm is not None and alarm.block != ALARM_BLOCK:
        raise SpecError(
            f"af-driver-registry.yaml 中 {ALARM_DRIVER} 的块名必须是 {ALARM_BLOCK}",
            code="invalid_alarm_driver",
            file="af-driver-registry.yaml",
        )
    used: dict[str, Any] = {}
    for devices in plans.values():
        for dev in devices.values():
            used[dev.driver.block] = dev.driver
    if alarm is not None:
        used[alarm.block] = alarm

    files: dict[str, str] = {"generated/scl/00_UDT.scl": (ws.drivers_dir / UDT_FILE).read_text(encoding="utf-8")}
    sources = {block: (ws.drivers_dir / driver.source).read_text(encoding="utf-8") for block, driver in sorted(used.items())}
    blocks = list(UDT_BLOCKS)
    for number, block in enumerate(_library_order(sources)):
        # 文件名带依赖序号，合并成一个博途源文件时顺序不依赖字母序
        files[f"generated/scl/01_lib_{number:02d}_{block}.scl"] = sources[block]
        blocks.append(block)

    alarms: list[dict[str, Any]] = []
    for sid, st in sorted(ws.stations.items()):
        text, sc = _station_fb(ws, st, plans[sid])
        files[f"generated/scl/10_FB_{sid}_Auto.scl"] = text
        files[f"generated/scl/11_DB_{sid}_Data.scl"] = _instance_db(f"DB_{sid}_Data", f"FB_{sid}_Auto")
        files[f"generated/scl/20_FC_{sid}_IO.scl"] = _io_fc(sid)
        names = ws.cell.stations
        in_fields = [_decl(n, sg.type, sg.label or f"{names.get(sg.station, sg.station)} {sg.component}")
                     for n, sg in ws.cell.signals.items() if sg.dir == "I"]
        out_fields = [_decl(n, sg.type, sg.label or f"{names.get(sg.station, sg.station)} {sg.component}")
                      for n, sg in ws.cell.signals.items() if sg.dir == "Q"]
        io_members: list[str] = []
        if in_fields:
            io_members += _struct("In", in_fields)
        if out_fields:
            io_members += _struct("Out", out_fields)
        if not io_members:
            io_members = [_decl("bReserved", "Bool", "占位（无物理信号）")]
        files[f"generated/scl/21_DB_{sid}_IO.scl"] = _global_db(f"DB_{sid}_IO", io_members, optimized=False)
        blocks += [f"FB_{sid}_Auto", f"DB_{sid}_Data", f"FC_{sid}_IO", f"DB_{sid}_IO"]
        alarms += [dict(item, station_id=sid) for item in sc.alarms]

    files["generated/scl/30_FB_AF_Main.scl"] = _main_fb(ws, plans) + _instance_db("FB_AF_Main_DB", "FB_AF_Main")
    blocks += ["FB_AF_Main", "FB_AF_Main_DB"]
    host_members = [
        *_struct("Cmd", [_decl(n, "Bool", HOST_LABEL[n]) for n in HOST_EDGE]),
        *_struct("Task", [_decl(n, t) for n, t in HOST_LEVEL.items()]),
    ]
    if ws.cell.params:
        host_members += _struct("Par", [_decl(n, p.type, p.label or n, p.default) for n, p in ws.cell.params.items()])
    if ws.cell.host.status:
        host_members += _struct("Sts", [_decl(n, s.type, s.label or n) for n, s in ws.cell.host.status.items()])
    files["generated/scl/40_DB_Host.scl"] = _global_db(HOST_DB, host_members, optimized=False)
    blocks.append(HOST_DB)
    port_lines = [_decl(f"{sid}_{name}", port.type, port.label or name)
                  for sid, station in sorted(ws.stations.items())
                  for name, port in station.ports.items() if port.direction == "out"]
    if port_lines:
        files["generated/scl/40_DB_AF_Links.scl"] = _global_db("DB_AF_Links", port_lines)
        blocks.append("DB_AF_Links")
    for root, members in sorted(_robot_dbs(plans).items()):
        files[f"generated/scl/41_DB_{root.removeprefix('DB_')}.scl"] = _global_db(root, members)
        blocks.append(root)
    files["generated/scl/42_DB_AF_OPC_Diag.scl"] = _global_db(DIAG_DB, [
        line
        for sid in plans
        for line in _struct(sid, [
            _decl("iCurrentStep", "Int", "当前步骤"), _decl("iState", "Int", "0 空闲，1 运行，2 故障"),
            _decl("bFault", "Bool", "有故障"), _decl("wBlockCode", "Word", "首出故障的编码"),
        ])
    ])
    blocks.append(DIAG_DB)
    return CompileResult(files, blocks, alarms)
