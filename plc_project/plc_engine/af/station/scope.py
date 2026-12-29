"""Names, text helpers and reference resolution shared by the AF emitter modules.

生成的工程按 Automation Framework 的结构组织：一个工站是一个 Unit，工站的步序是这个 Unit 的 EM1，
设备是 EM 里的 CM。本模块定义块的命名，以及步序语言里的引用落到哪个块的哪个成员上。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import expr
from .numbering import (
    MAX_V3_UNIT_INDEX,
    SYSTEM_OBS_V3,
    get_v3_em_ob_numbers,
    get_v3_unit_ob_numbers,
)
from .spec import NAME_RE, SCL_TYPES, DevUse, SpecError, Station, Workspace, check_identifier

HOST_EDGE = ("Start", "Cancel", "Reset")
HOST_LABEL = {"Start": "上位机：启动任务", "Cancel": "上位机：取消任务", "Reset": "上位机：故障复位"}
HOST_LEVEL = {"TaskNo": "DInt", "ToolNo": "Int", "JobNo": "Int"}
ALARM_DEVICE = "Alarm"
ALARM_DRIVER = "alarm_manager"
ALARM_BLOCK = "FB_AF_Alarm"
ALARM_MEMBERS = {
    "Active": "o_bActive",
    "Station": "o_First.Station",
    "Component": "o_First.Component",
    "Problem": "o_First.Problem",
    "Extra": "o_First.Extra",
    "Count": "o_diCount",
}
REQ_DEVICE = "Req"
REQ_DRIVER = "req_id"
RET_DEPTH = 4
UDT_FILE = "UDT_AF.scl"
UDT_BLOCKS = ("UDT_RobotCmd", "UDT_RobotSts", "UDT_AF_Alarm")

MANAGER_FILE = "AF_UnitModeStateManager.scl"
MANAGER_BLOCK = "AF_UnitModeStateManager"
HOST_DB = "DB_Host"
DIAG_DB = "DB_AF_OPC_Diag"
DATA_DB = "Data"
UNITS_DB = "Units"
HMI_DB = "HmiControlInterface"
RELATIONS_DB = "Relations"
ALLOCATION_DB = "Allocation"
ALLOCATION_TYPE = "AF_typeAllocation"
SAFETY_IN_DB = "DataFromSafety"
SAFETY_OUT_DB = "DataFromStandard"
IO_DB = "IoImage"
IO_FC = "IoMapping"
CENTRAL_FB = "CentralFunctions"
CENTRAL_DB = "CentralFunctions_DB"
CENTRAL_INIT_FC = "CentralFunctions_Init"
UNIT_STATUS_TYPE = "AF_typeUnitStatus"
UNIT_COMMANDS_TYPE = "AF_typeUnitCommands"
EM_INTERFACE_TYPE = "AF_typeEmInterface"
SIGNAL_PREFIX = "Sig_"

# Unit 对报警的反应，写进报警请求。0 表示步序自己处理了去向，Unit 不用动
REACTION_CODE = {"none": 0, "abort": 1, "stop": 2, "hold": 3}

# PackML 的模式和状态编号
MODE_PRODUCTION = 1
MODE_MAINTENANCE = 2
MODE_MANUAL = 3
STATE_CLEARING = 1
STATE_STOPPED = 2
STATE_STARTING = 3
STATE_IDLE = 4
STATE_SUSPENDED = 5
STATE_EXECUTE = 6
STATE_STOPPING = 7
STATE_ABORTING = 8
STATE_ABORTED = 9
STATE_HOLDING = 10
STATE_HELD = 11
STATE_UNHOLDING = 12
STATE_SUSPENDING = 13
STATE_UNSUSPENDING = 14
STATE_RESETTING = 15
STATE_COMPLETING = 16
STATE_COMPLETE = 17


@dataclass(frozen=True)
class Names:
    """Block names of one station: its Unit, its EM slot, and everything that belongs to them."""

    sid: str
    index: int
    unit_id: str = ""
    em_index: int = 1

    @property
    def effective_unit_id(self) -> str:
        return self.unit_id or self.sid

    @property
    def unit(self) -> str:
        return f"U{self.index}_{self.effective_unit_id}"

    @property
    def em(self) -> str:
        return f"U{self.index}Em{self.em_index}_{self.sid}"

    @property
    def em_member(self) -> str:
        return f"Em{self.em_index}"

    @property
    def unit_init(self) -> str:
        return f"{self.unit}_Init"

    @property
    def em_init(self) -> str:
        return f"{self.em}_Init"

    @property
    def group_unit(self) -> str:
        return f"02_Units/{self.unit}"

    @property
    def unit_folder(self) -> str:
        return self.group_unit

    @property
    def group_em(self) -> str:
        return f"02_Units/{self.unit}/{self.em}"

    @property
    def em_folder(self) -> str:
        return self.group_em

    @property
    def unit_config(self) -> str:
        return f"{self.unit}_Config"

    @property
    def unit_alarms(self) -> str:
        return f"{self.unit}_Alarms"

    @property
    def call_unit(self) -> str:
        return f"{self.unit}_CallUnit"

    @property
    def call_unit_db(self) -> str:
        return f"{self.unit}_CallUnit_DB"

    @property
    def ems_db(self) -> str:
        return f"Unit{self.index}Ems"

    @property
    def control_nodes(self) -> str:
        return f"{self.em}_ControlNodes"

    @property
    def em_config(self) -> str:
        return f"{self.em}_Config"

    @property
    def hmi(self) -> str:
        return f"{self.em}_HmiInterface"

    @property
    def em_alarms(self) -> str:
        return f"{self.em}_Alarms"

    @property
    def step_to_string(self) -> str:
        return f"{self.em}_StepToString"

    @property
    def collect_alarms(self) -> str:
        return f"{self.em}_CollectAlarms"

    @property
    def sequence(self) -> str:
        return f"{self.em}_Sequence"

    @property
    def sequence_db(self) -> str:
        return f"{self.em}_Sequence_DB"

    @property
    def call_equipment(self) -> str:
        return f"{self.em}_CallEquipment"

    @property
    def call_equipment_db(self) -> str:
        return f"{self.em}_CallEquipment_DB"


# ---------------------------------------------------------------- OB numbers (AF V3.0 [uu][ee][t])

CENTRAL_OBS = SYSTEM_OBS_V3["CentralFunctions"]
MAX_UNIT_INDEX = MAX_V3_UNIT_INDEX


def unit_ob_numbers(unit: int) -> tuple[int, int]:
    """Startup and Main OB of a Unit in AF V3.0: ``[uu]002`` and ``[uu]003`` (``uu = unit + 10``)."""
    obs = get_v3_unit_ob_numbers(unit)
    return obs.startup, obs.main


def em_ob_numbers(unit: int, em: int) -> tuple[int, int]:
    """Startup and Main OB of an Equipment Module in AF V3.0: ``[uu][ee]6`` and ``[uu][ee]7``."""
    obs = get_v3_em_ob_numbers(unit, em)
    return obs.startup, obs.main


def station_names(ws: Workspace) -> dict[str, Names]:
    """Assign AF V3.0 Unit & EM indices and validate OB ceiling (<= 32767)."""
    ordered = sorted(ws.stations)
    has_explicit_unit = any(ws.stations[sid].unit.strip() for sid in ordered)
    out: dict[str, Names] = {}

    if has_explicit_unit:
        groups: dict[str, list[str]] = {}
        for sid in ordered:
            ukey = ws.stations[sid].unit.strip() or sid
            groups.setdefault(ukey, []).append(sid)
        if len(groups) > MAX_UNIT_INDEX:
            raise SpecError(
                f"AF V3.0 最多支持 {MAX_UNIT_INDEX} 个独立 Unit（OB 上限 32767），当前有 {len(groups)} 个",
                code="too_many_stations",
            )
        ordered_groups = sorted(groups.items(), key=lambda item: item[1][0])
        for unit_idx, (ukey, sids) in enumerate(ordered_groups, 1):
            check_identifier(ukey, f"Unit 名称 {ukey}")
            used_em = {
                ws.stations[s].em_index
                for s in sids
                if ws.stations[s].em_index is not None
            }
            next_em = 1
            for sid in sids:
                explicit_em = ws.stations[sid].em_index
                if explicit_em is not None:
                    em_idx = explicit_em
                else:
                    while next_em in used_em:
                        next_em += 1
                    em_idx = next_em
                    used_em.add(em_idx)
                    next_em += 1
                try:
                    get_v3_unit_ob_numbers(unit_idx)
                    get_v3_em_ob_numbers(unit_idx, em_idx)
                except ValueError as exc:
                    raise SpecError(str(exc), code="too_many_stations", station=sid) from None
                out[sid] = Names(sid, unit_idx, unit_id=ukey, em_index=em_idx)
        return out

    if len(ordered) <= MAX_UNIT_INDEX:
        for unit_idx, sid in enumerate(ordered, 1):
            em_idx = ws.stations[sid].em_index if ws.stations[sid].em_index is not None else 1
            try:
                get_v3_unit_ob_numbers(unit_idx)
                get_v3_em_ob_numbers(unit_idx, em_idx)
            except ValueError as exc:
                raise SpecError(str(exc), code="too_many_stations", station=sid) from None
            out[sid] = Names(sid, unit_idx, unit_id=sid, em_index=em_idx)
        return out

    # More than MAX_UNIT_INDEX stations: auto-group by region when every station has a region
    regions = [ws.stations[sid].region.strip() for sid in ordered]
    if all(regions):
        reg_order: list[str] = [r for r in ws.cell.regions if r in regions]
        for r in regions:
            if r not in reg_order:
                reg_order.append(r)
        if len(reg_order) > MAX_UNIT_INDEX:
            raise SpecError(
                f"AF V3.0 最多支持 {MAX_UNIT_INDEX} 个独立 Unit（OB 上限 32767），当前区域数有 {len(reg_order)} 个",
                code="too_many_stations",
            )
        for unit_idx, reg in enumerate(reg_order, 1):
            sids = [sid for sid in ordered if ws.stations[sid].region.strip() == reg]
            unit_id = reg if NAME_RE.match(reg) else f"R{unit_idx}"
            for em_idx, sid in enumerate(sids, 1):
                try:
                    get_v3_unit_ob_numbers(unit_idx)
                    get_v3_em_ob_numbers(unit_idx, em_idx)
                except ValueError as exc:
                    raise SpecError(str(exc), code="too_many_stations", station=sid) from None
                out[sid] = Names(sid, unit_idx, unit_id=unit_id, em_index=em_idx)
        return out

    raise SpecError(
        f"AF V3.0 最多支持 {MAX_UNIT_INDEX} 个独立 Unit（[uu][ee][t]，OB 最大 32767），现在有 {len(ordered)} 个工站。"
        "可通过 region 或 station.unit 将多个工站作为同一 Unit 下的多个 EM",
        code="too_many_stations",
    )


# ---------------------------------------------------------------- text helpers

def indent(lines: list[str], level: int) -> list[str]:
    pad = "    " * level
    return [pad + line if line else line for line in lines]


def decl(name: str, typ: str, comment: str = "", init: str = "") -> str:
    left = f"{name} : {typ}{f' := {init}' if init else ''};"
    return f"{left:<50}// {comment}" if comment else left


def scl_type(typ: str) -> str:
    """Basic types and the Struct keyword stay bare; user-defined types must be quoted in SCL."""
    return typ if typ in SCL_TYPES or typ == "Struct" else f'"{typ}"'


def array_type(typ: str, device: DevUse) -> str:
    return f"Array[1..{device.count}] of {scl_type(typ)}" if device.is_array else scl_type(typ)


def struct(name: str, fields: list[str], prefix: str = "") -> list[str]:
    return [f"{name} : {prefix}Struct", *[f"    {line}" for line in fields], "END_STRUCT;"]


def logic_block(header: str, sections: list[tuple[str, list[str]]], body: list[str], tail: str, version: str = "1.0") -> str:
    out = [header, "{ S7_Optimized_Access := 'TRUE' }", f"VERSION : {version}"]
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


def global_db(name: str, members: list[str], optimized: bool = True) -> str:
    access = "'TRUE'" if optimized else "'FALSE'"
    return "\n".join([
        f'DATA_BLOCK "{name}"', "{ S7_Optimized_Access := " + access + " }", "VERSION : 0.1",
        "   NON_RETAIN", "   STRUCT", *[f"      {line}" for line in members], "   END_STRUCT;",
        "   BEGIN", "", "   END_DATA_BLOCK", "",
    ])


def instance_db(name: str, fb: str) -> str:
    return "\n".join([
        f'DATA_BLOCK "{name}"', "{ S7_Optimized_Access := 'TRUE' }", f'"{fb}"', "BEGIN", "END_DATA_BLOCK", "",
    ])


def udt(name: str, members: list[str]) -> str:
    return "\n".join([
        f'TYPE "{name}"', "VERSION : 0.1", "   STRUCT", *[f"      {line}" for line in members], "   END_STRUCT;",
        "", "END_TYPE", "",
    ])


def call(head: str, args: list[str]) -> list[str]:
    """A block call with one argument per line, the way the driver calls have always been written."""
    if not args:
        return [f"{head}();"]
    return [f"{head}(", *[f"    {arg}," for arg in args[:-1]], f"    {args[-1]});"]


def device_output_signals(devices: dict[str, DevUse]) -> set[str]:
    """Signals driven by a driver block. They must not also get a signal CM, which would overwrite them."""
    return {
        binds[pin]
        for device in devices.values()
        for pin, ps in device.driver.pins_out.items() if ps.kind == "io"
        for binds in device.io if pin in binds
    }


def signal_owner(ws: Workspace, name: str) -> str:
    return ws.cell.signals[name].owner_station or next(iter(sorted(ws.stations)))


def station_outputs(ws: Workspace, st: Station, devices: dict[str, DevUse]) -> list[str]:
    """Output signals this station writes itself, as opposed to through a driver block."""
    owned = device_output_signals(devices)
    return [
        name for name, signal in ws.cell.signals.items()
        if signal.dir == "Q" and name not in owned and signal_owner(ws, name) == st.station
    ]


def relation_member(ws: Workspace, sid: str, port: str) -> str:
    """Member of the Relations block an input port reads: the output port linked to it."""
    if ws.stations[sid].reserved:
        return f"Reserved_{sid}_{port}"
    source = next((link.source for link in ws.cell.links.values() if link.target == f"{sid}.{port}"), None)
    if source is None:
        return f"Unlinked_{sid}_{port}"
    source_sid, source_port = source.split(".")
    return f"{source_sid}_{source_port}"


# ---------------------------------------------------------------- references

class Scope:
    """Resolves the references of the step language as seen from inside the Sequence block.

    步序只碰三样东西：自己的接口和静态变量、本 EM 的 ControlNodes、本 EM 的报警块。
    驱动实例和 IO 都不在这里出现。
    """

    def __init__(self, ws: Workspace, st: Station, devices: dict[str, DevUse], names: Names) -> None:
        self.ws = ws
        self.st = st
        self.devices = devices
        self.names = names
        self.alarms: list[dict[str, Any]] = []
        # 被直接引用过的输入信号。每个都要有一个信号 CM，由 CallEquipment 从 IO 映像刷新
        self.inputs_read: set[str] = set()
        self._driven = device_output_signals(devices)

    @property
    def file(self) -> str:
        return getattr(self.ws, "station_files", {}).get(self.st.station, f"stations/{self.st.station}.yaml")

    def fail(self, message: str, code: str, port: str = "") -> SpecError:
        return SpecError(f"{self.st.station}: {message}", code=code, file=self.file, station=self.st.station, port=port)

    # 下面几个落点在 Sequence 里和在 CallEquipment 里不一样，OutsideScope 会改写

    def host_edge(self, member: str) -> str:
        return f"#tmp_h_{member}"

    def host_level(self, member: str) -> str:
        return f"#i_h_{member}"

    def param(self, member: str) -> str:
        return f"#i_p_{member}"

    def port(self, member: str, outgoing: bool) -> str:
        return f"#stat_port_{member}" if outgoing else f"#i_port_{member}"

    def step(self) -> str:
        return "#stat_iStep"

    def step_state(self) -> str:
        return "#tmp_iState"

    def variable(self, name: str) -> str:
        return f"#stat_v_{name}"

    writable = True

    def signal(self, name: str) -> str:
        member = "status" if self.ws.cell.signals[name].dir == "I" else "commands"
        return f'"{self.names.control_nodes}".{SIGNAL_PREFIX}{name}.{member}.signal'

    def command(self, device: str, index: str | None) -> str:
        return f'"{self.names.control_nodes}".{device}{f"[{index}]" if index is not None else ""}.commands'

    def ref(self, name: str, index: str | None, member: str | None, write: bool) -> str:
        if write and not self.writable:
            raise self.fail(f"这里只能读，不能给 {name} 赋值", "illegal_write")
        if name == "Host":
            if member in HOST_EDGE or member in HOST_LEVEL:
                if write:
                    raise self.fail(f"Host.{member} 只能读", "illegal_write")
                return self.host_edge(member) if member in HOST_EDGE else self.host_level(member)
            raise self.fail(f"上位机没有 {member} 这个字段", "dangling_ref")
        if name == "Param":
            if member not in self.ws.cell.params:
                raise self.fail(f"参数 {member} 没有在 cell.yaml 里定义", "dangling_ref")
            return self.param(member)
        if name == "IO":
            signal = self.ws.cell.signals.get(member or "")
            if signal is None:
                raise self.fail(f"信号 {member} 没有在 cell.yaml 里定义", "dangling_ref")
            if write and signal.dir != "Q":
                raise self.fail(f"信号 {member} 是输入，不能写", "illegal_write")
            if signal.dir == "Q":
                owner = signal_owner(self.ws, member)
                if self.st.station != owner:
                    raise self.fail(f"输出 IO.{member} 的写入方是 {owner}", "illegal_write")
                if member in self._driven:
                    raise self.fail(f"输出 IO.{member} 由驱动块驱动，步序里不能直接读写，请用设备的状态", "illegal_ref")
            else:
                self.inputs_read.add(member)
            return self.signal(member)
        if name == "Port":
            port = self.st.ports.get(member or "") if index is None else None
            if port is None:
                raise self.fail(f"端口 Port.{member} 没有定义", "dangling_ref", port=member or "")
            if write and port.direction != "out":
                raise self.fail(f"输入端口 Port.{member} 不能写", "illegal_write", port=member or "")
            return self.port(member, port.direction == "out")
        if name == "Step" and index is None and member is None:
            return self.step()
        if name == "StepState" and index is None and member is None:
            return self.step_state()
        if name == ALARM_DEVICE:
            if ALARM_DRIVER not in self.ws.registry.drivers:
                raise self.fail(f"使用了 Alarm.{member}，但注册表缺少 {ALARM_DRIVER} 驱动", "missing_alarm_driver")
            if member not in ALARM_MEMBERS:
                raise self.fail(f"Alarm.{member} 不存在", "dangling_ref")
            return f'"{self.names.em_alarms}".{ALARM_MEMBERS[member]}'
        device = self.devices.get(name)
        if device is not None:
            if index is not None and not device.is_array:
                raise self.fail(f"{name} 不是数组设备，不能带下标", "invalid_ref")
            if index is None and device.is_array:
                raise self.fail(f"{name} 是数组设备，引用时必须带下标", "invalid_ref")
            if member not in device.driver.status:
                raise self.fail(f"驱动 {device.spec.driver} 没有状态 {member}", "dangling_ref")
            suffix = f"[{index}]" if index is not None else ""
            return f'"{self.names.control_nodes}".{name}{suffix}.status.{member}'
        if index is None and member is None:
            if name in self.st.vars:
                return self.variable(name)
            raise self.fail(f"变量 {name} 没有定义", "dangling_ref")
        suffix = f"[{index}]" if index is not None else ""
        raise self.fail(f"无法识别的引用 {name}{suffix}{f'.{member}' if member else ''}", "dangling_ref")


class OutsideScope(Scope):
    """The same references seen from CallEquipment: device parameters and the status reported to the host.

    步序的变量、当前步骤、端口在这里要经过 Sequence 的实例数据块读，而且全部只读。
    报警和输入信号的引用记在步序那个 Scope 上，这样两边看到的是同一份。
    """

    writable = False

    def __init__(self, inner: Scope) -> None:
        super().__init__(inner.ws, inner.st, inner.devices, inner.names)
        self.alarms = inner.alarms
        self.inputs_read = inner.inputs_read

    def host_edge(self, member: str) -> str:
        return f'"{UNITS_DB}".{self.names.unit}.host{member}'

    def host_level(self, member: str) -> str:
        return f'"{HOST_DB}".Task.{member}'

    def param(self, member: str) -> str:
        return f'"{HOST_DB}".Par.{member}'

    def port(self, member: str, outgoing: bool) -> str:
        if outgoing:
            return f'"{self.names.sequence_db}".o_port_{member}'
        return f'"{RELATIONS_DB}".{relation_member(self.ws, self.st.station, member)}'

    def step(self) -> str:
        return f'"{self.names.sequence_db}".o_iStep'

    def step_state(self) -> str:
        return f'"{self.names.sequence_db}".o_iState'

    def variable(self, name: str) -> str:
        return f'"{self.names.sequence_db}".stat_v_{name}'


def scl(value: Any, sc: Scope, write: bool = False) -> str:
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


def is_literal(value: Any) -> bool:
    """Whether a device parameter is a plain value, which goes into Config, or an expression, which is wired inline."""
    if isinstance(value, (bool, int, float)):
        return True
    try:
        node = expr.parse(str(value))
    except expr.ExprError:
        return False
    return node[0] == "lit" or (node[0] == "un" and node[1] == "-" and node[2][0] == "lit")
