"""Everything around the Sequence block: CMs, CallEquipment, CallUnit, the Global interfaces and the OBs.

块的划分和调用顺序照 Automation Framework 的程序结构：Central Functions、Global、Unit、EM、CM。
不引用任何西门子官方库，模式状态管理、报警、驱动都是本项目自己的块。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from xml.sax.saxutils import escape

from . import expr, graph
from .scope import (
    ALARM_BLOCK,
    ALARM_DRIVER,
    ALLOCATION_DB,
    ALLOCATION_TYPE,
    CENTRAL_DB,
    CENTRAL_FB,
    CENTRAL_INIT_FC,
    CENTRAL_OBS,
    DATA_DB,
    DIAG_DB,
    EM_INTERFACE_TYPE,
    HMI_DB,
    HOST_DB,
    HOST_EDGE,
    HOST_LABEL,
    HOST_LEVEL,
    IO_DB,
    IO_FC,
    MANAGER_BLOCK,
    MODE_MAINTENANCE,
    MODE_MANUAL,
    MODE_PRODUCTION,
    RELATIONS_DB,
    SAFETY_IN_DB,
    SAFETY_OUT_DB,
    SIGNAL_PREFIX,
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
    UNIT_COMMANDS_TYPE,
    UNIT_STATUS_TYPE,
    UNITS_DB,
    Names,
    OutsideScope,
    Scope,
    array_type,
    call,
    decl,
    em_ob_numbers,
    global_db,
    indent,
    is_literal,
    logic_block,
    scl,
    scl_type,
    station_outputs,
    struct,
    udt,
    unit_ob_numbers,
)
from .sequence import abort_step
from .spec import (
    DevUse,
    DriverSpec,
    SpecError,
    Station,
    Workspace,
    check_identifier,
)

HMI_STATUS = "status"


@dataclass
class Em:
    """One station seen as an EM: what the frame needs to know to wrap its Sequence."""

    ws: Workspace
    st: Station
    devices: dict[str, DevUse]
    names: Names
    sc: Scope

    def __post_init__(self) -> None:
        self.out = OutsideScope(self.sc)
        alarm = self.ws.registry.drivers.get(ALARM_DRIVER)
        self.has_alarm = alarm is not None and alarm.block == ALARM_BLOCK
        self.has_fault = graph.has_fault_step(self.st)
        self.abort_to = abort_step(self.st)
        self.outputs = station_outputs(self.ws, self.st, self.devices)
        self.tool = self.st.tool.signal if self.st.tool is not None else None
        taken = set(self.devices) & ({HMI_STATUS} | {f"{SIGNAL_PREFIX}{name}" for name in self.ws.cell.signals})
        if taken:
            raise SpecError(
                f"{self.st.station}: 设备名 {sorted(taken)} 和 ControlNodes 里自动生成的成员重名，请换一个名字",
                code="name_conflict", station=self.st.station,
            )

    @property
    def inputs(self) -> list[str]:
        """Input signals the step language reads directly, in the order of cell.yaml."""
        return [name for name in self.ws.cell.signals if name in self.sc.inputs_read]

    @property
    def uses_hold(self) -> bool:
        return any(item["reaction"] == "hold" for item in self.sc.alarms)

    def is_actuator(self, device: DevUse) -> bool:
        """A driver that drives outputs is called after the Sequence, so a command acts in the same scan."""
        return any(ps.kind == "io" for ps in device.driver.pins_out.values())

    def seq(self, member: str) -> str:
        return f'"{self.names.sequence_db}".{member}'

    def node(self, device: DevUse, index: int | None = None) -> str:
        return f'"{self.names.control_nodes}".{device.name}{f"[{index}]" if index is not None else ""}'

    def report(self, member: str) -> str:
        return f'"{self.names.ems_db}".{self.names.em_member}.{member}'

    def unit(self, member: str) -> str:
        return f'"{UNITS_DB}".{self.names.unit}.{member}'


@dataclass(frozen=True)
class UnitGroup:
    """One AF V3.0 Unit aggregating 1..N Equipment Modules (EM0..EM99)."""

    unit: str
    index: int
    names: Names
    ems: list[Em]


def group_units(ems: list[Em]) -> list[UnitGroup]:
    """Group EMs into AF V3.0 Units ordered by unit index and EM index."""
    buckets: dict[tuple[int, str], list[Em]] = {}
    for em in ems:
        buckets.setdefault((em.names.index, em.names.unit), []).append(em)
    groups: list[UnitGroup] = []
    for (index, unit_name), members in sorted(buckets.items()):
        ordered = sorted(members, key=lambda item: (item.names.em_index, item.st.station))
        groups.append(UnitGroup(unit=unit_name, index=index, names=ordered[0].names, ems=ordered))
    return groups


# ---------------------------------------------------------------- data types

def driver_type(driver: DriverSpec) -> str:
    return "AF_type" + driver.block.removeprefix("FB_AF_").removeprefix("FB_")


def signal_type(direction: str, typ: str) -> str:
    return f"AF_type{'Input' if direction == 'I' else 'Output'}{typ}"


def _cmd_pins(driver: DriverSpec) -> list[tuple[str, str]]:
    return [(pin, ps.type) for pin, ps in driver.pins_in.items() if ps.kind == "cmd"]


def _status_fields(key: str, driver: DriverSpec) -> list[tuple[str, str, str]]:
    """``(name, type, pin)`` of every status a device of this driver exposes to the step language."""
    fields = []
    for alias, pin in driver.status.items():
        check_identifier(alias, f"af-driver-registry.yaml 驱动 {key} 的状态", file="af-driver-registry.yaml")
        if "." in pin or pin not in driver.pins_out:
            raise SpecError(
                f"af-driver-registry.yaml 驱动 {key} 的状态 {alias} 指向 {pin}，设备的状态必须直接对应一个输出引脚",
                code="invalid_status", file="af-driver-registry.yaml",
            )
        fields.append((alias, driver.pins_out[pin].type, pin))
    return fields


def _driver_udt(key: str, driver: DriverSpec) -> str:
    members: list[str] = []
    commands = _cmd_pins(driver)
    if commands:
        members += struct("commands", [decl(pin, scl_type(typ)) for pin, typ in commands])
    status = _status_fields(key, driver)
    if status:
        members += struct("status", [decl(alias, scl_type(typ)) for alias, typ, _ in status])
    if not members:
        members = [decl("reserved", "Bool", "这个驱动没有命令也没有状态")]
    return udt(driver_type(driver), members)


def types_file(ws: Workspace, ems: list[Em]) -> tuple[str, list[str]]:
    """All PLC data types of the frame in one source, and their names in declaration order."""
    blocks: list[tuple[str, str]] = [
        (UNIT_STATUS_TYPE, udt(UNIT_STATUS_TYPE, [
            decl("unitMode", "Int", "模式：1 生产，2 维护，3 手动"),
            decl("unitState", "Int", "状态，PackML 编号"),
            decl("prevState", "Int", "上一个状态，PackML 编号"),
            decl("transitionCount", "DInt", "状态切换累计次数"),
            decl("hostStart", "Bool", "上位机启动任务的上升沿"),
            decl("hostCancel", "Bool", "上位机取消任务的上升沿"),
            decl("hostReset", "Bool", "上位机故障复位的上升沿"),
        ])),
        (UNIT_COMMANDS_TYPE, udt(UNIT_COMMANDS_TYPE, [
            decl("modeRequest", "Int", "请求的模式：1 生产，2 维护，3 手动，0 不切换"),
            decl("cmdReset", "Bool", "复位"), decl("cmdStart", "Bool", "启动"), decl("cmdStop", "Bool", "停止"),
            decl("cmdHold", "Bool", "保持"), decl("cmdUnhold", "Bool", "解除保持"),
            decl("cmdSuspend", "Bool", "挂起"), decl("cmdUnsuspend", "Bool", "解除挂起"),
            decl("cmdAbort", "Bool", "中止"), decl("cmdClear", "Bool", "清除"),
        ])),
        (EM_INTERFACE_TYPE, udt(EM_INTERFACE_TYPE, [
            decl("isLinked", "Bool", "EM 当前已接入 Unit 协同"),
            decl("cmdAbort", "Bool", "EM 要求 Unit 中止"), decl("cmdStop", "Bool", "EM 要求 Unit 停止"),
            decl("cmdHold", "Bool", "EM 要求 Unit 保持"), decl("cmdSuspend", "Bool", "EM 要求 Unit 挂起"),
            decl("cmdClear", "Bool", "EM 已经离开故障步骤，要求 Unit 清除"),
            decl("atInitial", "Bool", "步序在初始步骤"), decl("atAbortStep", "Bool", "步序在中止的落点"),
            decl("alarmActive", "Bool", "有首出故障"),
            decl("stepNo", "Int", "当前步骤"), decl("stepState", "Int", "0 空闲，1 运行，2 故障"),
            decl("jobNo", "Int", "当前 Job"), decl("activeJobNo", "Int", "当前激活的 Job 编号"),
            decl("blockCode", "Word", "首出故障的编码"),
        ])),
    ]
    if ws.cell.allocations or any(em.st.shared for em in ems):
        blocks.append((ALLOCATION_TYPE, udt(ALLOCATION_TYPE, [
            decl("allocatedUnit", "Int", "当前占用此共享 EM 的 Unit 编号，0 表示空闲"),
            decl("requestUnit", "Int", "请求占用的 Unit 编号"),
            decl("lockMask", "DWord", "锁定此共享 EM 的 Unit 位掩码"),
            decl("busy", "Bool", "共享 EM 正在执行分配任务"),
        ])))
    signals: set[tuple[str, str]] = set()
    drivers: dict[str, tuple[str, DriverSpec]] = {}
    keys = {id(driver): key for key, driver in ws.registry.drivers.items()}
    for em in ems:
        signals |= {("I", ws.cell.signals[name].type) for name in em.inputs}
        signals |= {("Q", ws.cell.signals[name].type) for name in em.outputs}
        for device in em.devices.values():
            name = driver_type(device.driver)
            known = drivers.get(name)
            if known is not None and known[1].block != device.driver.block:
                raise SpecError(
                    f"驱动块 {known[1].block} 和 {device.driver.block} 生成的数据类型同名 {name}",
                    code="name_conflict", file="af-driver-registry.yaml",
                )
            drivers[name] = (keys.get(id(device.driver), device.spec.driver), device.driver)
    for direction, typ in sorted(signals):
        member = "status" if direction == "I" else "commands"
        name = signal_type(direction, typ)
        blocks.append((name, udt(name, struct(member, [decl("signal", scl_type(typ))]))))
    for name, (key, driver) in sorted(drivers.items()):
        blocks.append((name, _driver_udt(key, driver)))
    return "\n".join(text for _, text in blocks), [name for name, _ in blocks]


# ---------------------------------------------------------------- EM data blocks

def _label(ws: Workspace, name: str) -> str:
    signal = ws.cell.signals[name]
    return signal.label or f"{ws.cell.stations.get(signal.station, signal.station)} {signal.component}"


def _device_comment(device: DevUse) -> str:
    base = "请求编号" if device.spec.driver == "req_id" and not device.spec.label else (device.spec.label or device.name)
    ids = [x for x in device.device_ids if x]
    locs = list(dict.fromkeys(x for x in device.locations if x))
    if not ids and not locs:
        return base
    meta = ", ".join(ids)
    if locs:
        loc_text = ", ".join(locs)
        meta = f"{meta} @ {loc_text}" if meta else f"@ {loc_text}"
    return f"{base} [{meta}]"


def control_nodes_db(em: Em) -> str:
    ws = em.ws
    members = [
        decl(device.name, array_type(driver_type(device.driver), device), _device_comment(device))
        for device in em.devices.values()
    ]
    members += [decl(f"{SIGNAL_PREFIX}{name}", scl_type(signal_type("I", ws.cell.signals[name].type)), _label(ws, name))
                for name in em.inputs]
    members += [decl(f"{SIGNAL_PREFIX}{name}", scl_type(signal_type("Q", ws.cell.signals[name].type)), _label(ws, name))
                for name in em.outputs]
    if not members:
        members = [decl("bReserved", "Bool", "占位（这个 EM 没有 CM）")]
    return global_db(em.names.control_nodes, members)


def _literal(value: Any, typ: str) -> str:
    """A parameter value as a data block start value."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        text = str(value)
    else:
        node = expr.parse(str(value))
        text = node[1] if node[0] == "lit" else f"-{node[2][1]}"
    if typ == "Real" and text.lstrip("-").isdigit():
        text += ".0"
    return text


def _params(em: Em, device: DevUse) -> tuple[list[str], dict[str, str]]:
    """Config members of a device, and the SCL operand each parameter pin gets when the driver is called."""
    fields: list[str] = []
    operands: dict[str, str] = {}
    for pin, ps in device.driver.pins_in.items():
        if ps.kind != "param":
            continue
        if pin in device.spec.params:
            value: Any = device.spec.params[pin]
        elif ps.init is not None:
            value = ps.init
        else:
            raise SpecError(f"{em.st.station}: 设备 {device.name} 必须给出参数 {pin}", code="device_io_error", station=em.st.station)
        if is_literal(value):
            fields.append(decl(pin, scl_type(ps.type), "", _literal(value, ps.type)))
            operands[pin] = f'"{em.names.em_config}".{device.name}.{pin}'
        else:
            # 随运行变化的参数不是配置，直接接到表达式上
            operands[pin] = scl(value, em.out)
    return fields, operands


def em_config_db(em: Em) -> str:
    members: list[str] = [
        decl("isLinked", "Bool", "EM 是否接入所属 Unit 协同", "TRUE"),
        decl("allowMaintenance", "Bool", "允许维护模式下执行步序", "TRUE"),
    ]
    for device in em.devices.values():
        fields, _ = _params(em, device)
        if fields:
            members += struct(device.name, fields)
    return global_db(em.names.em_config, members)


def _manual_outputs(em: Em) -> list[str]:
    """Station outputs an operator may drive in manual mode. The tool trigger is not one of them."""
    return [name for name in em.outputs if name != em.tool]


def hmi_interface_db(em: Em) -> str:
    ws = em.ws
    members: list[str] = []
    for device in em.devices.values():
        commands = _cmd_pins(device.driver)
        if commands:
            prefix = f"Array[1..{device.count}] of " if device.is_array else ""
            members += struct(device.name, [decl(pin, scl_type(typ)) for pin, typ in commands], prefix)
    for name in _manual_outputs(em):
        members += struct(f"{SIGNAL_PREFIX}{name}", [decl("signal", scl_type(ws.cell.signals[name].type))])
    members += struct(HMI_STATUS, [
        decl("stepNo", "Int", "当前步骤"), decl("stepName", "WString", "当前步骤的名称"),
        decl("stepState", "Int", "0 空闲，1 运行，2 故障"), decl("jobNo", "Int", "当前 Job"),
        decl("alarmActive", "Bool", "有首出故障"),
    ])
    return global_db(em.names.hmi, members)


def _wstring(text: str) -> str:
    # Some V19 project cultures reject U+FF0C in external-source step captions.
    # Normalize this punctuation only in the HMI literal, never in the specification.
    caption = text.replace("，", ",")
    return "WSTRING#'" + caption.replace("$", "$$").replace("'", "$'") + "'"


def step_to_string_fc(em: Em) -> str:
    name = em.names.step_to_string
    body = ["CASE #i_iStep OF"]
    for step in sorted(em.st.steps, key=lambda item: item.step):
        body.append(f"    {step.step}:")
        body.append(f"        #{name} := {_wstring(step.name or f'步骤 {step.step}')};")
    body += ["    ELSE", f"        #{name} := {_wstring('')};", "END_CASE;"]
    return logic_block(f'FUNCTION "{name}" : WString', [
        ("VAR_INPUT", [decl("i_iStep", "Int", "步骤号")]),
    ], body, "END_FUNCTION", version="0.1")


def collect_alarms_fc(em: Em) -> str:
    inputs = [
        decl("i_bRaise", "Bool", "步序本扫描周期要产生一条报警"),
        decl("i_iStation", "Int", "工位"), decl("i_iComponent", "Int", "执行元件"),
        decl("i_iProblem", "Int", "问题"), decl("i_iExtra", "Int", "附加码"),
        decl("i_iReaction", "Int", "Unit 的反应：0 步序自己处理，1 中止，2 停止，3 保持"),
        decl("i_diTaskNo", "DInt", "关联任务号"), decl("i_diReqId", "DInt", "关联请求编号"),
        decl("i_bReset", "Bool", "上位机复位的上升沿"),
    ]
    outputs = [
        decl("o_bAbort", "Bool", "要求 Unit 中止"), decl("o_bStop", "Bool", "要求 Unit 停止"),
        decl("o_bHold", "Bool", "要求 Unit 保持"),
    ]
    if em.has_alarm:
        body = [
            "// 登记报警。第一条触发的报警锁存为首出故障，后面的只进历史",
            *call(f'"{em.names.em_alarms}"', [
                "i_bRaise := #i_bRaise", "i_iStation := #i_iStation", "i_iComponent := #i_iComponent",
                "i_iProblem := #i_iProblem", "i_iExtra := #i_iExtra", "i_diTaskNo := #i_diTaskNo",
                "i_diReqId := #i_diReqId", "i_bReset := #i_bReset",
            ]),
            "// 按反应类别汇总成对 Unit 的命令",
            "#o_bAbort := #i_bRaise AND (#i_iReaction = 1);",
            "#o_bStop := #i_bRaise AND (#i_iReaction = 2);",
            "#o_bHold := #i_bRaise AND (#i_iReaction = 3);",
        ]
    else:
        body = [
            "// 注册表里没有报警驱动，这个 EM 不产生报警",
            "#o_bAbort := FALSE;", "#o_bStop := FALSE;", "#o_bHold := FALSE;",
        ]
    return logic_block(f'FUNCTION "{em.names.collect_alarms}" : Void', [
        ("VAR_INPUT", inputs), ("VAR_OUTPUT", outputs),
    ], body, "END_FUNCTION", version="0.1")


# ---------------------------------------------------------------- CallEquipment

def _io_operand(ref: str, direction: str) -> str:
    if ref.startswith("@"):
        block, _, member = ref[1:].partition(".")
        return f'"{block}".{member}'
    return f'"{IO_DB}".{direction}.{ref}'


def _unbound(ps: Any, em: Em) -> str:
    """Value for an input pin that the device left unbound: the registry default, else a zero."""
    if ps.init is not None:
        return scl(ps.init, em.out)
    return {"Bool": "FALSE", "Int": "0", "DInt": "0", "Real": "0.0"}.get(ps.type, "0")


def _oneshot(device: DevUse) -> list[str]:
    return sorted({pin for action in device.driver.actions.values() for pin in action.oneshot})


def _device_call(em: Em, device: DevUse) -> list[str]:
    """The CM call: commands from ControlNodes, parameters from Config, IO as actual parameters, status back."""
    key = device.spec.driver
    _, operands = _params(em, device)
    status = _status_fields(key, device.driver)
    first: dict[str, str] = {}
    for alias, _, pin in status:
        first.setdefault(pin, alias)
    lines: list[str] = []
    for number, binds in enumerate(device.io, 1):
        index = number if device.is_array else None
        node = em.node(device, index)
        args: list[str] = []
        for pin, ps in device.driver.pins_in.items():
            if ps.kind == "cmd":
                value = f"{node}.commands.{pin}"
            elif ps.kind == "param":
                value = operands[pin]
            else:
                value = _io_operand(binds[pin], "In") if pin in binds else _unbound(ps, em)
            args.append(f"{pin} := {value}")
        for pin, ps in device.driver.pins_out.items():
            if ps.kind == "io":
                if pin in binds:
                    args.append(f"{pin} => {_io_operand(binds[pin], 'Out')}")
            elif pin in first:
                args.append(f"{pin} => {node}.status.{first[pin]}")
        lines += call(f"#inst{device.name}{f'[{index}]' if index is not None else ''}", args)
        # 同一个引脚起了两个状态名时，第二个名字从第一个抄
        lines += [f"{node}.status.{alias} := {node}.status.{first[pin]};" for alias, _, pin in status if first[pin] != alias]
        lines += [f"{node}.commands.{pin} := FALSE;" for pin in _oneshot(device)]
    return lines


def _manual(em: Em) -> tuple[list[str], list[str]]:
    """Manual mode: the commands of every CM come from the HMI interface instead of the Sequence.

    Returns the statements for manual mode and the ones for every other mode. Outside manual mode the
    HMI interface follows the current commands, so switching to manual does not move anything.
    """
    hmi = f'"{em.names.hmi}"'
    manual: list[str] = []
    follow: list[str] = []
    for device in em.devices.values():
        commands = _cmd_pins(device.driver)
        oneshot = _oneshot(device)
        for number in range(1, (device.count or 1) + 1):
            index = number if device.is_array else None
            source = f"{hmi}.{device.name}{f'[{index}]' if index is not None else ''}"
            target = f"{em.node(device, index)}.commands"
            manual += [f"{target}.{pin} := {source}.{pin};" for pin, _ in commands]
            # 一次性命令用过就清掉，不然 HMI 上按一下会一直发
            manual += [f"{source}.{pin} := FALSE;" for pin in oneshot]
            follow += [f"{source}.{pin} := {'FALSE' if pin in oneshot else f'{target}.{pin}'};" for pin, _ in commands]
    for name in _manual_outputs(em):
        manual.append(f"{em.out.signal(name)} := {hmi}.{SIGNAL_PREFIX}{name}.signal;")
        follow.append(f"{hmi}.{SIGNAL_PREFIX}{name}.signal := {em.out.signal(name)};")
    return manual, follow


def _state_is(*states: int) -> str:
    return " OR ".join(f"(#tmp_iState = {state})" for state in states)


def call_equipment_fb(em: Em) -> str:
    ws, st, names = em.ws, em.st, em.names
    step = em.seq("o_iStep")

    # 设备调用和上报里的表达式会引用输入信号，先把它们生成出来，后面才知道要刷新哪些信号 CM
    sensors = [device for device in em.devices.values() if not em.is_actuator(device)]
    actuators = [device for device in em.devices.values() if em.is_actuator(device)]
    sensor_calls = [line for device in sensors for line in _device_call(em, device)]
    actuator_calls = [line for device in actuators for line in _device_call(em, device)]
    default_host_owner = ws.cell.host.owner_station or next(iter(sorted(ws.stations)))
    host_status = [
        f'"{HOST_DB}".Sts.{name} := {scl(status.value, em.out)};'
        for name, status in ws.cell.host.status.items()
        if (status.owner_station or default_host_owner) == st.station
    ]

    statics = [
        decl(f"inst{device.name}", array_type(device.driver.block, device), _device_comment(device))
        for device in em.devices.values()
    ]
    temps = [
        decl("tmp_iMode", "Int", "Unit 的模式"), decl("tmp_iState", "Int", "Unit 的状态"),
        decl("tmp_bEnable", "Bool", "步序可以运行"), decl("tmp_bAbort", "Bool", "把步序带到中止的落点"),
    ]
    if st.stop_step is not None:
        temps.append(decl("tmp_bStop", "Bool", "把步序带到停止步骤"))
    temps += [
        decl("tmp_bAlmAbort", "Bool", "报警要求中止"), decl("tmp_bAlmStop", "Bool", "报警要求停止"),
        decl("tmp_bAlmHold", "Bool", "报警要求保持"),
    ]
    if em.has_alarm:
        temps += [decl("tmp_wStation", "Word", "首出故障的工位码"), decl("tmp_wComponent", "Word", "首出故障的元件码")]

    body: list[str] = []
    add = body.append
    add("// ===== 1. Unit 的模式与状态 =====")
    add(f"#tmp_iMode := {em.unit('unitMode')};")
    add(f"#tmp_iState := {em.unit('unitState')};")
    add("")
    add("// ===== 2. 传感器类 CM =====")
    body += sensor_calls
    body += [f'{em.out.signal(name)} := "{IO_DB}".In.{name};' for name in em.inputs]
    add("")
    add("// ===== 3. 步序许可 =====")
    # 生产步骤只在 Execute 里走。故障恢复在 Aborted 和 Clearing 里走，停止路径在 Stopping 里走，走到初始步骤为止
    recovering = ([STATE_ABORTED, STATE_CLEARING] if em.has_fault else []) + ([STATE_STOPPING] if st.stop_step is not None else [])
    hook_states: list[int] = []
    if st.reset_step is not None:
        hook_states.append(STATE_RESETTING)
    if st.start_step is not None:
        hook_states.append(STATE_STARTING)
    if st.hold_step is not None:
        hook_states += [STATE_HOLDING, STATE_HELD, STATE_UNHOLDING]
    if st.suspend_step is not None:
        hook_states += [STATE_SUSPENDING, STATE_SUSPENDED, STATE_UNSUSPENDING]
    if st.complete_step is not None:
        hook_states += [STATE_COMPLETING, STATE_COMPLETE]
    allowed = f"(#tmp_iState = {STATE_EXECUTE})"
    if recovering or hook_states:
        extra_states = tuple(dict.fromkeys([*recovering, *hook_states]))
        allowed = f"({allowed} OR (({_state_is(*extra_states)}) AND ({step} <> {st.initial_step})))"
    add(f"#tmp_bEnable := (#tmp_iMode = {MODE_PRODUCTION}) AND {allowed};")
    add(f'IF (NOT #tmp_bEnable) AND "{names.em_config}".allowMaintenance AND (#tmp_iMode = {MODE_MAINTENANCE}) AND {allowed} THEN')
    add("    #tmp_bEnable := TRUE;")
    add("END_IF;")
    if st.unlinked_allowed:
        add(f'IF NOT "{names.em_config}".isLinked THEN')
        add("    #tmp_bEnable := FALSE;")
        add("END_IF;")
    add(f"#tmp_bAbort := (#tmp_iState = {STATE_ABORTING}) AND ({step} <> {em.abort_to});")
    if st.stop_step is not None:
        path = sorted({st.initial_step, *graph.path_steps(st, st.stop_step)})
        add(f"#tmp_bStop := (#tmp_iState = {STATE_STOPPING}) AND " + " AND ".join(f"({step} <> {n})" for n in path) + ";")
    add("")
    add("// ===== 4. 步序 =====")
    args = ["i_bEnable := #tmp_bEnable", "i_bAbort := #tmp_bAbort"]
    if st.stop_step is not None:
        args.append("i_bStop := #tmp_bStop")
    args += [f"i_h_{name} := {em.out.host_edge(name)}" for name in HOST_EDGE]
    args += [f"i_h_{name} := {em.out.host_level(name)}" for name in HOST_LEVEL]
    args += [f"i_p_{name} := {em.out.param(name)}" for name in ws.cell.params]
    args += [f"i_port_{name} := {em.out.port(name, False)}" for name, port in st.ports.items() if port.direction == "in"]
    if ws.coordination:
        from .resource_scl import ports
        args += [f"{pin} := {value}" for pin,value in ports(ws,st.station).items()]
    body += call(f'"{names.sequence_db}"', args)
    add("")
    add("// ===== 5. 手动模式：CM 的命令改由 HMI 给 =====")
    manual, follow = _manual(em)
    if manual:
        add(f"IF (#tmp_iMode = {MODE_MANUAL}) THEN")
        body += indent(manual, 1)
        add("ELSE")
        add("    // 其它模式下 HMI 接口跟随当前命令，切到手动的那一刻设备不动")
        body += indent(follow, 1)
        add("END_IF;")
    add("")
    add("// ===== 6. 执行器类 CM =====")
    body += actuator_calls
    for name in em.outputs:
        value = em.out.signal(name)
        if name == em.tool:
            # 扳机只在生产模式的 Execute 里接通
            value += f" AND (#tmp_iMode = {MODE_PRODUCTION}) AND (#tmp_iState = {STATE_EXECUTE})"
        add(f'"{IO_DB}".Out.{name} := {value};')
    add("")
    add("// ===== 7. 报警 =====")
    body += call(f'"{names.collect_alarms}"', [
        f"i_bRaise := {em.seq('o_bAlmRaise')}", f"i_iStation := {em.seq('o_iAlmStation')}",
        f"i_iComponent := {em.seq('o_iAlmComponent')}", f"i_iProblem := {em.seq('o_iAlmProblem')}",
        f"i_iExtra := {em.seq('o_iAlmExtra')}", f"i_iReaction := {em.seq('o_iAlmReaction')}",
        f"i_diTaskNo := {em.seq('o_diAlmTaskNo')}", f"i_diReqId := {em.seq('o_diAlmReqId')}",
        f"i_bReset := {em.unit('hostReset')}",
        "o_bAbort => #tmp_bAlmAbort", "o_bStop => #tmp_bAlmStop", "o_bHold => #tmp_bAlmHold",
    ])
    add("")
    add("// ===== 8. 上报 =====")
    add(f'{em.report("isLinked")} := "{names.em_config}".isLinked;')
    if em.has_fault:
        # 步序已经在故障步骤而 Unit 还没中止：补发中止，报警脉冲万一没被 Unit 收到也不会漏
        add(f"{em.report('cmdAbort')} := #tmp_bAlmAbort OR (({step} = {st.fault_step}) AND (#tmp_iState <> {STATE_ABORTING}) AND (#tmp_iState <> {STATE_ABORTED}));")
    else:
        add(f"{em.report('cmdAbort')} := #tmp_bAlmAbort;")
    add(f"{em.report('cmdStop')} := #tmp_bAlmStop;")
    add(f"{em.report('cmdHold')} := #tmp_bAlmHold;")
    add(f"{em.report('cmdSuspend')} := FALSE;")
    if em.has_fault:
        add(f"{em.report('cmdClear')} := (#tmp_iState = {STATE_ABORTED}) AND ({step} <> {st.fault_step});")
    else:
        add(f"{em.report('cmdClear')} := FALSE;")
    add(f"{em.report('atInitial')} := ({step} = {st.initial_step});")
    add(f"{em.report('atAbortStep')} := ({step} = {em.abort_to});")
    add(f"{em.report('alarmActive')} := " + (f'"{names.em_alarms}".o_bActive;' if em.has_alarm else "FALSE;"))
    if ws.coordination:
        from .resource_scl import report_release
        body+=report_release(em)
    add(f"{em.report('stepNo')} := {step};")
    add(f"{em.report('stepState')} := {em.seq('o_iState')};")
    add(f"{em.report('jobNo')} := {em.seq('o_iJob')};")
    add(f"{em.report('activeJobNo')} := {em.seq('o_iJob')};")
    if em.has_alarm:
        # 高 8 位是工位，中间 4 位是执行元件，低 4 位是问题。按位拼装，避免 16 位整数乘法溢出。
        first = f'"{names.em_alarms}".o_First'
        add(f"#tmp_wStation := INT_TO_WORD({first}.Station);")
        add(f"#tmp_wComponent := INT_TO_WORD({first}.Component);")
        add(f"{em.report('blockCode')} := (SHL(IN := #tmp_wStation, N := 8) OR SHL(IN := #tmp_wComponent, N := 4)) OR INT_TO_WORD({first}.Problem);")
    else:
        add(f"{em.report('blockCode')} := 16#0000;")
    body += [f'"{RELATIONS_DB}".{st.station}_{name} := {em.seq(f"o_port_{name}")};'
             for name, port in st.ports.items() if port.direction == "out"]
    body += host_status
    hmi = f'"{names.hmi}".{HMI_STATUS}'
    add(f"{hmi}.stepNo := {step};")
    add(f'{hmi}.stepName := "{names.step_to_string}"(i_iStep := {step});')
    add(f"{hmi}.stepState := {em.seq('o_iState')};")
    add(f"{hmi}.jobNo := {em.seq('o_iJob')};")
    add(f"{hmi}.alarmActive := {em.report('alarmActive')};")
    return logic_block(f'FUNCTION_BLOCK "{names.call_equipment}"', [
        ("VAR", statics), ("VAR_TEMP", temps),
    ], body, "END_FUNCTION_BLOCK")


# ---------------------------------------------------------------- Unit (1..N EMs per Unit)

def _or_expr(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else " OR ".join(f"({p})" for p in parts)


def _and_expr(parts: list[str]) -> str:
    return parts[0] if len(parts) == 1 else " AND ".join(f"({p})" for p in parts)


def unit_config_db(ug: UnitGroup) -> str:
    def flag(value: bool) -> str:
        return "TRUE" if value else "FALSE"

    stop_enabled = any(em.st.stop_step is not None for em in ug.ems)
    hold_enabled = any(em.uses_hold for em in ug.ems)
    clear_on_reset = all(not em.has_fault for em in ug.ems)
    return global_db(ug.names.unit_config, [
        decl("autoRun", "Bool", "没有报警时自动进入 Execute", "TRUE"),
        decl("stopEnabled", "Bool", "步序有停止路径，任何步骤都能响应 HMI 的停止", flag(stop_enabled)),
        decl("holdEnabled", "Bool", "接受 HMI 的保持命令", flag(hold_enabled)),
        decl("clearOnHostReset", "Bool", "上位机复位直接当作清除命令。步序自己有故障步骤时由步序决定", flag(clear_on_reset)),
        decl("enabledModes", "Word", "允许切换的 PackML 模式位掩码（生产/维护/手动）", "16#000E"),
    ])


def unit_alarms_db(ug: UnitGroup) -> str:
    return global_db(ug.names.unit_alarms, [
        decl("active", "Bool", "有 EM 报了首出故障"),
        decl("abortRequest", "Bool", "有 EM 要求中止"),
        decl("stopRequest", "Bool", "有 EM 要求停止"),
        decl("holdRequest", "Bool", "有 EM 要求保持"),
        decl("suspendRequest", "Bool", "有 EM 要求挂起"),
        decl("blockCode", "Word", "首出故障的编码"),
    ])


def call_unit_fb(ug: UnitGroup) -> str:
    names = ug.names
    ems = ug.ems
    hmi = f'"{HMI_DB}".{names.unit}'
    config = f'"{names.unit_config}"'
    alarms = f'"{names.unit_alarms}"'
    statics = [
        decl("instManager", f'"{MANAGER_BLOCK}"', "模式与状态管理"),
        *[decl(f"stat_bHost{name}", "Bool", f"上一扫描周期的 {name}") for name in HOST_EDGE],
        decl("stat_bRunInhibit", "Bool", "停止之后不自动运行，等复位或启动"),
    ]
    temps = [
        *[decl(f"tmp_bHost{name}", "Bool", f"{HOST_LABEL[name]}，上升沿") for name in HOST_EDGE],
        decl("tmp_bAuto", "Bool", "自动运行"),
        decl("tmp_bAllAtInitial", "Bool", "全部已接入 EM 位于初始步"),
        decl("tmp_bAllAtAbort", "Bool", "全部已接入 EM 位于中止落点"),
        decl("tmp_bReset", "Bool", "复位"), decl("tmp_bStart", "Bool", "启动"), decl("tmp_bStop", "Bool", "停止"),
        decl("tmp_bHold", "Bool", "保持"), decl("tmp_bUnhold", "Bool", "解除保持"),
        decl("tmp_bSuspend", "Bool", "挂起"), decl("tmp_bUnsuspend", "Bool", "解除挂起"),
        decl("tmp_bAbort", "Bool", "中止"), decl("tmp_bClear", "Bool", "清除"),
    ]
    body: list[str] = []
    add = body.append
    add("// ===== 1. 上位机命令：取上升沿 =====")
    for name in HOST_EDGE:
        add(f'#tmp_bHost{name} := "{HOST_DB}".Cmd.{name} AND NOT #stat_bHost{name};')
        add(f'#stat_bHost{name} := "{HOST_DB}".Cmd.{name};')
    add("")
    add("// ===== 2. 收集 EM 的报警与命令 =====")
    if len(ems) == 1:
        em = ems[0]
        add(f"{alarms}.active := {em.report('alarmActive')};")
        add(f"{alarms}.abortRequest := {em.report('cmdAbort')};")
        add(f"{alarms}.stopRequest := {em.report('cmdStop')};")
        add(f"{alarms}.holdRequest := {em.report('cmdHold')};")
        add(f"{alarms}.suspendRequest := {em.report('cmdSuspend')};")
        add(f"{alarms}.blockCode := {em.report('blockCode')};")
    else:
        add(f"{alarms}.active := " + _or_expr([f"{em.report('isLinked')} AND {em.report('alarmActive')}" for em in ems]) + ";")
        add(f"{alarms}.abortRequest := " + _or_expr([f"{em.report('isLinked')} AND {em.report('cmdAbort')}" for em in ems]) + ";")
        add(f"{alarms}.stopRequest := " + _or_expr([f"{em.report('isLinked')} AND {em.report('cmdStop')}" for em in ems]) + ";")
        add(f"{alarms}.holdRequest := " + _or_expr([f"{em.report('isLinked')} AND {em.report('cmdHold')}" for em in ems]) + ";")
        add(f"{alarms}.suspendRequest := " + _or_expr([f"{em.report('isLinked')} AND {em.report('cmdSuspend')}" for em in ems]) + ";")
        add(f"{alarms}.blockCode := 16#0000;")
        for em in ems:
            add(f"IF {em.report('isLinked')} AND ({em.report('blockCode')} <> 16#0000) AND ({alarms}.blockCode = 16#0000) THEN")
            add(f"    {alarms}.blockCode := {em.report('blockCode')};")
            add("END_IF;")
    add("")
    add("// ===== 3. 合并 HMI、上位机和 EM 的命令 =====")
    at_initial = _and_expr([f"(NOT {em.report('isLinked')}) OR {em.report('atInitial')}" for em in ems])
    at_abort = _and_expr([f"(NOT {em.report('isLinked')}) OR {em.report('atAbortStep')}" for em in ems])
    em_clear = _or_expr([f"{em.report('isLinked')} AND {em.report('cmdClear')}" for em in ems])
    add(f"#tmp_bAllAtInitial := {at_initial};")
    add(f"#tmp_bAllAtAbort := {at_abort};")
    add(f"#tmp_bAbort := {hmi}.cmdAbort OR {alarms}.abortRequest;")
    add("// 步序没有停止路径时，HMI 的停止只在初始步骤接受")
    add(f"#tmp_bStop := ({hmi}.cmdStop AND ({config}.stopEnabled OR #tmp_bAllAtInitial)) OR {alarms}.stopRequest;")
    add(f"#tmp_bHold := ({hmi}.cmdHold AND {config}.holdEnabled) OR {alarms}.holdRequest;")
    add(f"#tmp_bUnhold := {hmi}.cmdUnhold OR #tmp_bHostReset;")
    add(f"#tmp_bSuspend := {hmi}.cmdSuspend OR {alarms}.suspendRequest;")
    add(f"#tmp_bUnsuspend := {hmi}.cmdUnsuspend;")
    add(f"#tmp_bClear := {hmi}.cmdClear OR ({em_clear}) OR (#tmp_bHostReset AND {config}.clearOnHostReset);")
    add("// 停止之后不再自动运行，停稳以后由上位机复位、HMI 复位或 HMI 启动放行")
    add("IF #tmp_bStop THEN")
    add("    #stat_bRunInhibit := TRUE;")
    add("END_IF;")
    add(f"IF (#instManager.o_iState = {STATE_STOPPED}) AND (#tmp_bHostReset OR {hmi}.cmdReset OR {hmi}.cmdStart) THEN")
    add("    #stat_bRunInhibit := FALSE;")
    add("END_IF;")
    add(f"#tmp_bAuto := {config}.autoRun AND (NOT #stat_bRunInhibit) AND ((#instManager.o_iMode = {MODE_PRODUCTION}) OR (#instManager.o_iMode = {MODE_MAINTENANCE}));")
    add(f"#tmp_bReset := {hmi}.cmdReset OR #tmp_bAuto;")
    add(f"#tmp_bStart := {hmi}.cmdStart OR #tmp_bAuto;")
    add("")
    add("// ===== 4. 模式与状态管理 =====")
    body += call("#instManager", [
        f"i_iModeRequest := {hmi}.modeRequest",
        f"i_wEnabledModes := {config}.enabledModes",
        "i_bCmdReset := #tmp_bReset", "i_bCmdStart := #tmp_bStart", "i_bCmdStop := #tmp_bStop",
        "i_bCmdHold := #tmp_bHold", "i_bCmdUnhold := #tmp_bUnhold",
        "i_bCmdSuspend := #tmp_bSuspend", "i_bCmdUnsuspend := #tmp_bUnsuspend",
        "i_bCmdAbort := #tmp_bAbort", "i_bCmdClear := #tmp_bClear",
        "i_bScClearing := #tmp_bAllAtInitial",
        "i_bScStopping := #tmp_bAllAtInitial",
        "i_bScAborting := #tmp_bAllAtAbort",
        "i_bScResetting := TRUE", "i_bScStarting := TRUE", "i_bScHolding := TRUE", "i_bScUnholding := TRUE",
        "i_bScSuspending := TRUE", "i_bScUnsuspending := TRUE", "i_bScExecute := FALSE", "i_bScCompleting := TRUE",
    ])
    add("")
    add("// ===== 5. 写回 Units，清掉用过的 HMI 命令 =====")
    unit_ref = f'"{UNITS_DB}".{names.unit}'
    add(f"{unit_ref}.unitMode := #instManager.o_iMode;")
    add(f"{unit_ref}.unitState := #instManager.o_iState;")
    add(f"{unit_ref}.prevState := #instManager.o_iPrevState;")
    add(f"{unit_ref}.transitionCount := #instManager.o_diTransitionCount;")
    for name in HOST_EDGE:
        add(f"{unit_ref}.host{name} := #tmp_bHost{name};")
    add(f"{hmi}.modeRequest := 0;")
    for command in ("cmdReset", "cmdStart", "cmdStop", "cmdHold", "cmdUnhold", "cmdSuspend", "cmdUnsuspend", "cmdAbort", "cmdClear"):
        add(f"{hmi}.{command} := FALSE;")
    return logic_block(f'FUNCTION_BLOCK "{names.call_unit}"', [
        ("VAR", statics), ("VAR_TEMP", temps),
    ], body, "END_FUNCTION_BLOCK")


def unit_init_fc(ug: UnitGroup) -> str:
    names = ug.names
    stop_enabled = "TRUE" if any(em.st.stop_step is not None for em in ug.ems) else "FALSE"
    hold_enabled = "TRUE" if any(em.uses_hold for em in ug.ems) else "FALSE"
    clear_on_reset = "TRUE" if all(not em.has_fault for em in ug.ems) else "FALSE"
    body = [
        f'"{names.unit_config}".autoRun := TRUE;',
        f'"{names.unit_config}".stopEnabled := {stop_enabled};',
        f'"{names.unit_config}".holdEnabled := {hold_enabled};',
        f'"{names.unit_config}".clearOnHostReset := {clear_on_reset};',
        f'"{names.unit_config}".enabledModes := 16#000E;',
        f'"{names.unit_alarms}".active := FALSE;',
        f'"{names.unit_alarms}".abortRequest := FALSE;',
        f'"{names.unit_alarms}".stopRequest := FALSE;',
        f'"{names.unit_alarms}".holdRequest := FALSE;',
        f'"{names.unit_alarms}".suspendRequest := FALSE;',
        f'"{names.unit_alarms}".blockCode := 16#0000;',
    ]
    return logic_block(f'FUNCTION "{names.unit_init}" : Void', [], body, "END_FUNCTION", version="0.1")


def em_init_fc(em: Em) -> str:
    names = em.names
    body = [
        f'"{names.em_config}".isLinked := TRUE;',
        f'"{names.em_config}".allowMaintenance := TRUE;',
        f'"{names.hmi}".{HMI_STATUS}.stepNo := {em.st.initial_step};',
        f'"{names.hmi}".{HMI_STATUS}.alarmActive := FALSE;',
    ]
    return logic_block(f'FUNCTION "{names.em_init}" : Void', [], body, "END_FUNCTION", version="0.1")


# ---------------------------------------------------------------- Global and Central Functions

def data_db(unit_groups: list[UnitGroup]) -> str:
    return global_db(DATA_DB, [
        decl("unitCount", "Int", "Unit 个数", str(len(unit_groups))),
        decl("startupDone", "Bool", "CentralFunctions 启动初始化已完成", "FALSE"),
    ])


def units_db(unit_groups: list[UnitGroup]) -> str:
    return global_db(UNITS_DB, [
        decl(ug.names.unit, f'"{UNIT_STATUS_TYPE}"', " / ".join(em.st.name or em.st.station for em in ug.ems))
        for ug in unit_groups
    ])


def ems_db(ug: UnitGroup) -> str:
    return global_db(ug.names.ems_db, [
        decl(em.names.em_member, f'"{EM_INTERFACE_TYPE}"', em.st.name or em.st.station)
        for em in ug.ems
    ])


def hmi_control_db(unit_groups: list[UnitGroup]) -> str:
    return global_db(HMI_DB, [
        decl(ug.names.unit, f'"{UNIT_COMMANDS_TYPE}"', " / ".join(em.st.name or em.st.station for em in ug.ems))
        for ug in unit_groups
    ])


def host_db(ws: Workspace) -> str:
    members = [
        *struct("Cmd", [decl(n, "Bool", HOST_LABEL[n]) for n in HOST_EDGE]),
        *struct("Task", [decl(n, t) for n, t in HOST_LEVEL.items()]),
    ]
    if ws.cell.params:
        members += struct("Par", [decl(n, p.type, p.label or n, p.default) for n, p in ws.cell.params.items()])
    if ws.cell.host.status:
        members += struct("Sts", [decl(n, s.type, s.label or n) for n, s in ws.cell.host.status.items()])
    return global_db(HOST_DB, members, optimized=False)


def relations_db(ws: Workspace) -> str | None:
    lines = [decl(f"{sid}_{name}", port.type, port.label or name)
             for sid, station in sorted(ws.stations.items())
             for name, port in station.ports.items() if port.direction == "out"]
    lines.extend(decl(f"Reserved_{sid}_{name}", port.type, "预留位置，尚未接入调度")
                 for sid, station in sorted(ws.stations.items()) if station.reserved
                 for name, port in station.ports.items() if port.direction == "in")
    return global_db(RELATIONS_DB, lines) if lines else None


def io_image_db(ws: Workspace) -> str:
    members: list[str] = []
    for direction, member in (("I", "In"), ("Q", "Out")):
        fields = [decl(name, signal.type, _label(ws, name)) for name, signal in ws.cell.signals.items() if signal.dir == direction]
        if fields:
            members += struct(member, fields)
    if not members:
        members = [decl("bReserved", "Bool", "占位（无物理信号）")]
    return global_db(IO_DB, members, optimized=False)


def io_mapping_fc(ws: Workspace) -> str:
    body: list[str] = []
    bound_count = 0
    for name, signal in ws.cell.signals.items():
        addr = signal.address.strip().upper()
        comment = _label(ws, name)
        if addr:
            bound_count += 1
            tag = signal.tag_name.strip() or name
            if signal.dir == "I":
                body.append(f'"{IO_DB}".In.{name} := "{tag}"; // {addr} {comment}')
            else:
                body.append(f'"{tag}" := "{IO_DB}".Out.{name}; // {addr} {comment}')
        else:
            body.append(f"// [待绑定] {name} ({signal.dir} {signal.type}) {comment}")
    if not body:
        body.append("// 当前工程没有声明 IO 信号。")
    elif bound_count == 0:
        body.insert(0, "// IO 还没有绑定。绑定后将在这里生成 %I、%Q 符号与映像数据块之间的读写。")
    return logic_block(f'FUNCTION "{IO_FC}" : Void', [], body, "END_FUNCTION", version="0.1")


def allocation_db(ws: Workspace, ems: list[Em]) -> str | None:
    shared_ems = sorted({em.st.station for em in ems if em.st.shared} | set(ws.cell.allocations))
    if not shared_ems:
        return None
    members = [
        decl(sid, f'"{ALLOCATION_TYPE}"', f"共享 EM {sid} 占用与锁定仲裁")
        for sid in shared_ems
    ]
    return global_db(ALLOCATION_DB, members)


def safety_dbs(ws: Workspace) -> dict[str, str]:
    out: dict[str, str] = {}
    if ws.cell.safety_inputs:
        out[SAFETY_IN_DB] = global_db(
            SAFETY_IN_DB,
            [decl(name, scl_type(typ), "安全程序输入（标准程序只读）") for name, typ in sorted(ws.cell.safety_inputs.items())],
        )
    if ws.cell.safety_outputs:
        out[SAFETY_OUT_DB] = global_db(
            SAFETY_OUT_DB,
            [decl(name, scl_type(typ), "标准程序写给安全程序的许可/请求") for name, typ in sorted(ws.cell.safety_outputs.items())],
        )
    return out


def central_init_fc(unit_groups: list[UnitGroup], ws=None) -> str:
    body = [
        f'"{DATA_DB}".unitCount := {len(unit_groups)};',
        f'"{DATA_DB}".startupDone := TRUE;',
    ]
    if ws and ws.coordination and ws.coordination.restart:
        from .resource_scl import startup
        body.extend(startup(ws))
    return logic_block(f'FUNCTION "{CENTRAL_INIT_FC}" : Void', [], body, "END_FUNCTION", version="0.1")


def tag_table_xml(ws: Workspace, tia_version: str) -> str | None:
    """SimaticML PLC Tag Table XML for all bound IO signals (deterministic, en-US comments)."""
    bound = [
        (name, signal)
        for name, signal in ws.cell.signals.items()
        if signal.address.strip()
    ]
    if not bound:
        return None
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        "<Document>",
        f'  <Engineering version="{escape(tia_version)}" />',
        '  <SW.Tags.PlcTagTable ID="0" CompositionName="TagTables">',
        "    <AttributeList>",
        "      <Name>PLC_IO</Name>",
        "    </AttributeList>",
        "    <ObjectList>",
    ]
    next_id = 10
    for name, signal in bound:
        tag = signal.tag_name.strip() or name
        addr = signal.address.strip().upper()
        comment = _label(ws, name)
        lines += [
            f'      <SW.Tags.PlcTag ID="{next_id}" CompositionName="Tags">',
            "        <AttributeList>",
            f"          <DataTypeName>{escape(signal.data_type.strip() or scl_type(signal.type))}</DataTypeName>",
            f"          <LogicalAddress>{escape(addr)}</LogicalAddress>",
            f"          <Name>{escape(tag)}</Name>",
            "        </AttributeList>",
        ]
        if comment:
            lines += [
                "        <ObjectList>",
                _text_item(next_id + 1, "Comment", comment),
                "        </ObjectList>",
            ]
            next_id += 3
        else:
            next_id += 1
        lines.append("      </SW.Tags.PlcTag>")
    lines += [
        "    </ObjectList>",
        "  </SW.Tags.PlcTagTable>",
        "</Document>",
        "",
    ]
    return "\n".join(lines)


def telegram_dbs(ems: list[Em]) -> dict[str, list[str]]:
    """Telegram data blocks referenced with ``@DB.Member``: one DB per root, fields typed by the pin."""
    roots: dict[str, dict[str, str]] = {}
    for em in ems:
        for device in em.devices.values():
            for binds in device.io:
                for pin, ref in binds.items():
                    if ref.startswith("@"):
                        root, _, member = ref[1:].partition(".")
                        typ = device.driver.pins_in[pin].type if pin in device.driver.pins_in else device.driver.pins_out[pin].type
                        roots.setdefault(root, {})[member] = f'"{typ}"'
    return {root: [f"{member} : {typ};" for member, typ in sorted(members.items())] for root, members in roots.items()}


def diag_db(ems: list[Em], identified: bool = False) -> str:
    fields = [decl("sBuildIdentity","String[64]","运行程序指纹"), decl("diHeartbeat","DInt","运行周期计数")] if identified else []
    return global_db(DIAG_DB, fields + [
        line
        for em in ems
        for line in struct(em.st.station, [
            decl("iCurrentStep", "Int", "当前步骤"), decl("iState", "Int", "0 空闲，1 运行，2 故障"),
            decl("bFault", "Bool", "有故障"), decl("wBlockCode", "Word", "首出故障的编码"),
            decl("iUnitMode", "Int", "Unit 的模式：1 生产，3 手动"), decl("iUnitState", "Int", "Unit 的状态，PackML 编号"),
        ])
    ])


def central_functions_fb(ws: Workspace, ems: list[Em], identity: str = "") -> str:
    body = ["// ===== IO 映射。地址只出现在 IoMapping 里 =====", f'"{IO_FC}"();', "",
            "// ===== 诊断：各 Unit 的步骤、状态和首出故障码 ====="]
    if identity:
        beat = f'"{DIAG_DB}".diHeartbeat'
        body += [f""""{DIAG_DB}".sBuildIdentity := '{identity}';""",
                 f"IF {beat} >= 2147483647 THEN", f"    {beat} := 0;", "ELSE",
                 f"    {beat} := {beat} + 1;", "END_IF;"]
    for em in ems:
        diag = f'"{DIAG_DB}".{em.st.station}'
        body += [
            f"{diag}.iCurrentStep := {em.report('stepNo')};",
            f"{diag}.iState := {em.report('stepState')};",
            f"{diag}.bFault := ({em.report('stepState')} = 2);",
            f"{diag}.wBlockCode := {em.report('blockCode')};",
            f"{diag}.iUnitMode := {em.unit('unitMode')};",
            f"{diag}.iUnitState := {em.unit('unitState')};",
        ]
    resource_vars=[]
    if ws.coordination:
        from .resource_scl import D, central
        resource_vars,operations=central(ws,ems)
        body+=operations
    by_sid = {em.st.station: em for em in ems}
    first = by_sid[ws.cell.host.step_station or ems[0].st.station]
    fault_op = " AND " if ws.cell.host.fault_rule == "all" else " OR "
    body += [
        "",
        "// ===== 汇总 =====",
        "#o_bFault := " + (D+"bLocked OR " if ws.coordination else "") + fault_op.join(f"({em.report('stepState')} = 2)" for em in ems) + ";",
        f"#o_iStep := {first.report('stepNo')};",
    ]
    return logic_block(f'FUNCTION_BLOCK "{CENTRAL_FB}"', [
        ("VAR_OUTPUT", [decl("o_bFault", "Bool", "单元有故障"), decl("o_iStep", "Int", "当前步骤")]),
        ("VAR", resource_vars),
    ], body, "END_FUNCTION_BLOCK")


# ---------------------------------------------------------------- organization blocks (AF V3.0 [uu][ee][t])

def ob_plan(unit_groups: list[UnitGroup]) -> list[dict[str, Any]]:
    """Every OB of the project with its AF V3.0 ``[uu][ee][t]`` number and target folder."""
    central = CENTRAL_OBS
    plan: list[dict[str, Any]] = [
        {"name": "Main", "number": central["Main"], "type": "ProgramCycle", "calls": CENTRAL_DB, "call_type": "FB", "owner": "CentralFunctions", "group": "01_CentralFunctions"},
        {"name": "Startup", "number": central["Startup"], "type": "Startup", "calls": CENTRAL_INIT_FC, "call_type": "FC", "owner": "CentralFunctions", "group": "01_CentralFunctions"},
    ]
    for ug in unit_groups:
        unit_startup, unit_main = unit_ob_numbers(ug.index)
        plan += [
            {"name": f"{ug.names.unit}_Startup", "number": unit_startup, "type": "Startup", "calls": ug.names.unit_init, "call_type": "FC", "owner": ug.names.unit, "group": ug.names.group_unit},
            {"name": f"{ug.names.unit}_Main", "number": unit_main, "type": "ProgramCycle", "calls": ug.names.call_unit_db, "call_type": "FB", "owner": ug.names.unit, "group": ug.names.group_unit},
        ]
        for em in ug.ems:
            em_startup, em_main = em_ob_numbers(ug.index, em.names.em_index)
            plan += [
                {"name": f"{em.names.em}_Startup", "number": em_startup, "type": "Startup", "calls": em.names.em_init, "call_type": "FC", "owner": em.names.em, "group": em.names.group_em},
                {"name": f"{em.names.em}_Main", "number": em_main, "type": "ProgramCycle", "calls": em.names.call_equipment_db, "call_type": "FB", "owner": em.names.em, "group": em.names.group_em},
            ]
    return plan


def block_group_map(
    unit_groups: list[UnitGroup],
    blocks: list[str],
    types: list[str],
    obs: list[dict[str, Any]],
    drivers: list[str],
) -> dict[str, str]:
    """Map every non-UDT program block and OB to its AF V3.0 project tree folder."""
    type_set = set(types)
    lib_blocks = {MANAGER_BLOCK, *drivers}
    groups: dict[str, str] = {}

    for block in blocks:
        if block in type_set:
            continue
        if block in lib_blocks:
            groups[block] = "99_Library"
        elif block in {CENTRAL_FB, CENTRAL_DB, CENTRAL_INIT_FC}:
            groups[block] = "01_CentralFunctions"
        else:
            groups[block] = "00_Global"

    for ug in unit_groups:
        un = ug.names
        for b in (un.unit_config, un.unit_alarms, un.ems_db, un.unit_init, un.call_unit, un.call_unit_db):
            if b in groups:
                groups[b] = un.group_unit
        for em in ug.ems:
            en = em.names
            for b in (
                en.control_nodes, en.em_config, en.hmi, en.em_alarms,
                en.collect_alarms, en.step_to_string, en.em_init,
                en.sequence, en.sequence_db, en.call_equipment, en.call_equipment_db,
            ):
                if b in groups:
                    groups[b] = en.group_em

    for ob in obs:
        groups[ob["name"]] = ob.get("group", "01_CentralFunctions")
    return groups


def _text_item(id_base: int, composition: str, text: str) -> str:
    # 新建工程只带 en-US 一种语言，其它语言项导入时会出问题
    return (
        f'      <MultilingualText ID="{id_base}" CompositionName="{composition}">\n'
        "        <ObjectList>\n"
        f'          <MultilingualTextItem ID="{id_base + 1}" CompositionName="Items">\n'
        "            <AttributeList>\n"
        "              <Culture>en-US</Culture>\n"
        f"              <Text>{escape(text)}</Text>\n"
        "            </AttributeList>\n"
        "          </MultilingualTextItem>\n"
        "        </ObjectList>\n"
        "      </MultilingualText>"
    )


def _call_network(target: str, block_type: str = "FB") -> str:
    if block_type == "FC":
        call_info = f'      <CallInfo Name="{escape(target)}" BlockType="FC" />\n'
    else:
        block = target.removesuffix("_DB")
        call_info = (
            f'      <CallInfo Name="{escape(block)}" BlockType="FB">\n'
            '        <Instance Scope="GlobalVariable" UId="22">\n'
            f'          <Component Name="{escape(target)}" />\n'
            "        </Instance>\n"
            "      </CallInfo>\n"
        )
    return (
        '<NetworkSource><FlgNet xmlns="http://www.siemens.com/automation/Openness/SW/NetworkSource/FlgNet/v5">\n'
        "  <Parts>\n"
        '    <Call UId="21">\n'
        f"{call_info}"
        "    </Call>\n"
        "  </Parts>\n"
        "  <Wires>\n"
        '    <Wire UId="23">\n'
        "      <Powerrail />\n"
        '      <NameCon UId="21" Name="en" />\n'
        "    </Wire>\n"
        "  </Wires>\n"
        "</FlgNet></NetworkSource>"
    )


def ob_xml(ob: dict[str, Any], tia_version: str) -> str:
    """A SimaticML document for one OB. No timestamp, so the same input gives the same bytes."""
    network = _call_network(ob["calls"], ob.get("call_type", "FB")) if ob["calls"] else "<NetworkSource />"
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        "<Document>\n"
        f'  <Engineering version="{escape(tia_version)}" />\n'
        '  <SW.Blocks.OB ID="0">\n'
        "    <AttributeList>\n"
        "      <AutoNumber>false</AutoNumber>\n"
        "      <HeaderAuthor />\n"
        "      <HeaderFamily />\n"
        "      <HeaderName />\n"
        "      <HeaderVersion>0.1</HeaderVersion>\n"
        '      <Interface><Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">\n'
        '  <Section Name="Temp" />\n'
        '  <Section Name="Constant" />\n'
        "</Sections></Interface>\n"
        "      <IsIECCheckEnabled>false</IsIECCheckEnabled>\n"
        "      <MemoryLayout>Optimized</MemoryLayout>\n"
        f"      <Name>{escape(ob['name'])}</Name>\n"
        "      <Namespace />\n"
        f"      <Number>{int(ob['number'])}</Number>\n"
        "      <ProgrammingLanguage>LAD</ProgrammingLanguage>\n"
        f"      <SecondaryType>{escape(ob['type'])}</SecondaryType>\n"
        "      <SetENOAutomatically>false</SetENOAutomatically>\n"
        "    </AttributeList>\n"
        "    <ObjectList>\n"
        f"{_text_item(1, 'Comment', '')}\n"
        '      <SW.Blocks.CompileUnit ID="5" CompositionName="CompileUnits">\n'
        "        <AttributeList>\n"
        f"          {network}\n"
        "          <ProgrammingLanguage>LAD</ProgrammingLanguage>\n"
        "        </AttributeList>\n"
        "        <ObjectList>\n"
        f"{_text_item(6, 'Comment', '')}\n"
        "        </ObjectList>\n"
        "      </SW.Blocks.CompileUnit>\n"
        f"{_text_item(10, 'Title', ob['owner'])}\n"
        "    </ObjectList>\n"
        "  </SW.Blocks.OB>\n"
        "</Document>\n"
    )
