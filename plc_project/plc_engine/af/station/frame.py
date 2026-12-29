"""AF V3.0 frame orchestration: Em/UnitGroup contexts and active FB/FC emitters.

UDT/GVL/Init 块拆分在 ``frame_blocks.py``，OB/Tag XML 拆分在 ``frame_xml.py``，本模块保留核心协调逻辑与统一重导出。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import graph
from .frame_blocks import (
    _and_expr,
    _cmd_pins,
    _device_comment,
    _driver_udt,
    _label,
    _literal,
    _manual_outputs,
    _or_expr,
    _params,
    _status_fields,
    allocation_db,
    central_init_fc,
    control_nodes_db,
    data_db,
    diag_db,
    driver_type,
    em_config_db,
    em_init_fc,
    ems_db,
    hmi_control_db,
    hmi_interface_db,
    host_db,
    io_image_db,
    io_mapping_fc,
    relations_db,
    safety_dbs,
    signal_type,
    telegram_dbs,
    types_file,
    unit_alarms_db,
    unit_config_db,
    unit_init_fc,
    units_db,
)
from .frame_xml import (
    _call_network,
    _text_item,
    block_group_map,
    ob_plan,
    ob_xml,
    tag_table_xml,
)
from .scope import (
    ALARM_BLOCK,
    ALARM_DRIVER,
    CENTRAL_FB,
    DIAG_DB,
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
    SIGNAL_PREFIX,
    STATE_ABORTED,
    STATE_ABORTING,
    STATE_CLEARING,
    STATE_COMPLETE,
    STATE_COMPLETING,
    STATE_EXECUTE,
    STATE_HELD,
    STATE_HOLDING,
    STATE_RESETTING,
    STATE_STARTING,
    STATE_STOPPED,
    STATE_STOPPING,
    STATE_SUSPENDED,
    STATE_SUSPENDING,
    STATE_UNHOLDING,
    STATE_UNSUSPENDING,
    UNITS_DB,
    Names,
    OutsideScope,
    Scope,
    array_type,
    call,
    decl,
    indent,
    logic_block,
    scl,
    station_outputs,
)
from .sequence import abort_step
from .spec import (
    DevUse,
    SpecError,
    Station,
    Workspace,
)

__all__ = ["HMI_STATUS", "Em", "UnitGroup", "_and_expr", "_call_network", "_cmd_pins", "_device_call", "_device_comment", "_driver_udt", "_io_operand", "_label", "_literal", "_manual", "_manual_outputs", "_oneshot", "_or_expr", "_params", "_state_is", "_status_fields", "_text_item", "_unbound", "_wstring", "allocation_db", "block_group_map", "call_equipment_fb", "call_unit_fb", "central_functions_fb", "central_init_fc", "collect_alarms_fc", "control_nodes_db", "data_db", "diag_db", "driver_type", "em_config_db", "em_init_fc", "ems_db", "group_units", "hmi_control_db", "hmi_interface_db", "host_db", "io_image_db", "io_mapping_fc", "ob_plan", "ob_xml", "relations_db", "safety_dbs", "signal_type", "step_to_string_fc", "tag_table_xml", "telegram_dbs", "types_file", "unit_alarms_db", "unit_config_db", "unit_init_fc", "units_db"]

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


@dataclass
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
