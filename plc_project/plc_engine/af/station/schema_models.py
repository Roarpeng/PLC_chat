"""Station workspace specification: YAML files -> typed model with reference checks.

工作区是一个目录：``af-driver-registry.yaml``、``cell.yaml``、``stations/*.yaml``。
本模块回答“内容是否合法、引用是否都对得上、类型与站间握手契约是否成立”，不生成任何代码。
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import expr

if TYPE_CHECKING:
    from .spec import Workspace

NAME_RE = re.compile(r"^[A-Za-z_]\w*$")
_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]+$")
_PHYSICAL_INPUT_DRIVERS = frozenset({"digital_sensor", "analog_in", "tool_id_pins", "battery_mon"})
SCL_TYPES = {"Bool", "Int", "DInt", "Real", "Time"}
# 这些名字进了 SCL 源文件就是标识符。和保留字重名只有博途才报错，一轮原生编译要一分钟，所以在这里先拦住。
SCL_RESERVED = frozenset(["AT", "ON", "OFF", "AND", "OR", "NOT", "XOR", "MOD", "DIV", "TO", "DOWNTO", "DO", "FOR", "WHILE", "REPEAT", "UNTIL", "IF", "THEN", "ELSE", "ELSIF", "END_IF", "CASE", "OF", "GOTO", "BEGIN", "END", "CONST", "RETAIN", "NON_RETAIN", "STRUCT", "END_STRUCT", "TYPE", "END_TYPE", "ARRAY", "VOID", "POINTER", "ANY", "VARIANT", "REF", "NIL", "BOOL", "BYTE", "WORD", "DWORD", "LWORD", "SINT", "INT", "DINT", "LINT", "USINT", "UINT", "UDINT", "ULINT", "REAL", "LREAL", "TIME", "LTIME", "DATE", "DTL", "TOD", "LTOD", "DT", "LDT", "STRING", "WSTRING", "CHAR", "WCHAR", "TIMER", "COUNTER", "IEC_TIMER", "IEC_COUNTER", "TRUE", "FALSE", "EN", "ENO", "VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP", "VAR_GLOBAL", "VAR_DB", "STATICTEMP", "FUNCTION", "FUNCTION_BLOCK", "ORGANIZATION_BLOCK", "DATA_BLOCK", "END_FUNCTION", "END_FUNCTION_BLOCK", "END_ORGANIZATION_BLOCK", "END_DATA_BLOCK", "RETURN", "EXIT", "CONTINUE", "REGION", "END_REGION"])
RESERVED = frozenset({"Host", "Param", "IO", "Step", "StepState", "Alarm", "Req"})

_HOST_TYPES: dict[str, str] = {
    "Start": "Bool",
    "Cancel": "Bool",
    "Reset": "Bool",
    "TaskNo": "DInt",
    "ToolNo": "Int",
    "JobNo": "Int",
}
_ALARM_TYPES: dict[str, str] = {
    "Active": "Bool",
    "Station": "Int",
    "Component": "Int",
    "Problem": "Int",
    "Extra": "Int",
    "Count": "DInt",
}
_NUM_TYPES = frozenset({"Int", "DInt", "Real", "IntLit"})
_INT_TYPES = frozenset({"Int", "DInt", "IntLit"})
_STATION_YAML_RE = re.compile(r"^stations/[^/]+\.yaml$")
_IO_ADDRESS_RE = re.compile(r"^%([IQ])([BWD]?)(\d+(?:\.\d+)?)$")
_IO_DATA_TYPES = frozenset({"Bool", "Byte", "Word", "DWord", "Int", "DInt", "UInt", "UDInt", "SInt", "USInt", "Real", "LReal", "Time"})

_IO_BIT_RE = re.compile(r"^%([IQ])(\d+)\.(\d+)$")
_IO_IEC_BIT_RE = re.compile(r"^%([IQ])X(\d+)\.(\d+)$")
_IO_WIDTH_RE = re.compile(r"^%([IQ])([BWD])(\d+)$")
_IO_WILDCARD_RE = re.compile(r"^%([IQ])\*$")
_IO_WIDTH_BITS = {"B": 8, "W": 16, "D": 32}
_IO_TARGET_ALIASES = {
    "any": "any",
    "siemens": "siemens",
    "tia": "siemens",
    "tia_v19": "siemens",
    "codesys": "codesys",
    "codesys_v3": "codesys",
    "codesys_v35": "codesys",
    "codesys_v3.5": "codesys",
    "inovance": "inovance",
    "inoproshop": "inovance",
    "am600": "inovance",
    "ac800": "inovance",
    "twincat": "twincat3",
    "twincat3": "twincat3",
    "tc3": "twincat3",
    "beckhoff": "twincat3",
}


def parse_io_address(address: str, *, target_family: str = "any") -> dict[str, Any]:
    """Parse and canonicalize a physical IO address (%I/%Q) with exact bit-span calculation."""
    raw = (address or "").strip().upper()
    if not raw:
        raise SpecError("物理地址不能为空", code="invalid_io_address")
    tf = _IO_TARGET_ALIASES.get((target_family or "any").strip().lower(), (target_family or "any").strip().lower())

    m_wild = _IO_WILDCARD_RE.fullmatch(raw)
    if m_wild:
        if tf not in ("twincat3", "any"):
            raise SpecError(
                f"地址 {address!r} 使用了 TwinCAT 符号通配符 (%I*/%Q*)，目标 {target_family!r} 不支持",
                code="invalid_io_address",
            )
        area = m_wild.group(1)
        return {
            "area": area,
            "width": "*",
            "byte": None,
            "bit": None,
            "start_bit": None,
            "end_bit": None,
            "canonical": f"%{area}*",
            "iec_canonical": f"%{area}*",
            "is_wildcard": True,
        }

    m_bit = _IO_BIT_RE.fullmatch(raw)
    if m_bit:
        area = m_bit.group(1)
        byte = int(m_bit.group(2))
        bit = int(m_bit.group(3))
        if bit > 7:
            raise SpecError(
                f"物理地址 {address!r} 位偏移 {bit} 超出 0..7 范围",
                code="invalid_io_address",
            )
        start_bit = byte * 8 + bit
        return {
            "area": area,
            "width": "X",
            "byte": byte,
            "bit": bit,
            "start_bit": start_bit,
            "end_bit": start_bit + 1,
            "canonical": f"%{area}{byte}.{bit}",
            "iec_canonical": f"%{area}X{byte}.{bit}",
            "is_wildcard": False,
        }

    m_iec_bit = _IO_IEC_BIT_RE.fullmatch(raw)
    if m_iec_bit:
        if tf == "siemens":
            raise SpecError(
                f"西门子目标不支持 IEC 位前缀地址 {address!r}（请使用 %I0.0/%Q0.0 格式）",
                code="invalid_io_address",
            )
        area = m_iec_bit.group(1)
        byte = int(m_iec_bit.group(2))
        bit = int(m_iec_bit.group(3))
        if bit > 7:
            raise SpecError(
                f"物理地址 {address!r} 位偏移 {bit} 超出 0..7 范围",
                code="invalid_io_address",
            )
        start_bit = byte * 8 + bit
        return {
            "area": area,
            "width": "X",
            "byte": byte,
            "bit": bit,
            "start_bit": start_bit,
            "end_bit": start_bit + 1,
            "canonical": f"%{area}{byte}.{bit}",
            "iec_canonical": f"%{area}X{byte}.{bit}",
            "is_wildcard": False,
        }

    m_width = _IO_WIDTH_RE.fullmatch(raw)
    if m_width:
        area = m_width.group(1)
        width = m_width.group(2)
        byte = int(m_width.group(3))
        bits = _IO_WIDTH_BITS[width]
        start_bit = byte * 8
        canon = f"%{area}{width}{byte}"
        return {
            "area": area,
            "width": width,
            "byte": byte,
            "bit": None,
            "start_bit": start_bit,
            "end_bit": start_bit + bits,
            "canonical": canon,
            "iec_canonical": canon,
            "is_wildcard": False,
        }

    raise SpecError(
        f"物理地址 {address!r} 格式不合法（位地址如 %I0.0/%IX0.0，字节/字/双字如 %IB0/%IW0/%ID0）",
        code="invalid_io_address",
    )


def find_io_overlaps(
    entries: Iterable[tuple[str, str, str]],
    *,
    target_family: str = "any",
) -> list[dict[str, Any]]:
    """Detect exact duplicates and partial/full byte-bit overlaps across ``(name, direction, address)`` entries."""
    by_area: dict[str, list[tuple[int, int, str, str, str]]] = {"I": [], "Q": []}
    for name, _direction, address in entries:
        addr_text = (address or "").strip()
        if not addr_text:
            continue
        parsed = parse_io_address(addr_text, target_family=target_family)
        if parsed["is_wildcard"]:
            continue
        area = str(parsed["area"])
        by_area.setdefault(area, []).append(
            (int(parsed["start_bit"]), int(parsed["end_bit"]), str(name), addr_text, str(parsed["canonical"]))
        )

    overlaps: list[dict[str, Any]] = []
    for area, spans in sorted(by_area.items()):
        spans.sort(key=lambda item: (item[0], item[1], item[2]))
        active: list[tuple[int, int, str, str, str]] = []
        for cur in spans:
            cur_start, cur_end, cur_name, cur_raw, cur_canon = cur
            still_active: list[tuple[int, int, str, str, str]] = []
            for prev in active:
                prev_start, prev_end, prev_name, prev_raw, prev_canon = prev
                if prev_end > cur_start:
                    still_active.append(prev)
                    overlaps.append(
                        {
                            "area": area,
                            "first_name": prev_name,
                            "second_name": cur_name,
                            "first_address": prev_raw,
                            "second_address": cur_raw,
                            "first_canonical": prev_canon,
                            "second_canonical": cur_canon,
                            "overlap_start_bit": max(prev_start, cur_start),
                            "overlap_end_bit": min(prev_end, cur_end),
                            "exact_duplicate": prev_start == cur_start and prev_end == cur_end,
                            "message": (
                                f"物理地址重复绑定：{prev_name} ({prev_raw}) 与 {cur_name} ({cur_raw})"
                                if prev_start == cur_start and prev_end == cur_end
                                else f"物理地址字节/位区间重叠：{prev_name} ({prev_raw}) 与 {cur_name} ({cur_raw})"
                            ),
                        }
                    )
            still_active.append(cur)
            active = still_active
    return overlaps


class SpecError(ValueError):
    """Workspace content is malformed or inconsistent; stores structured diagnostics."""

    def __init__(
        self,
        message: str,
        *,
        diagnostics: list[dict[str, Any]] | None = None,
        code: str = "spec_error",
        file: str = "",
        station: str = "",
        step: int | None = None,
        port: str = "",
        link_id: str = "",
    ) -> None:
        super().__init__(message)
        if diagnostics is not None:
            self.diagnostics: list[dict[str, Any]] = [
                {
                    "code": d.get("code", code),
                    "message": d.get("message", message),
                    "file": d.get("file", file),
                    "station": d.get("station", station),
                    "step": d.get("step", step),
                    "port": d.get("port", port),
                    "link_id": d.get("link_id", link_id),
                }
                for d in diagnostics
            ]
        else:
            self.diagnostics = [{
                "code": code,
                "message": message,
                "file": file,
                "station": station,
                "step": step,
                "port": port,
                "link_id": link_id,
            }]


def check_identifier(
    name: str,
    where: str,
    *,
    file: str = "",
    station: str = "",
    step: int | None = None,
    port: str = "",
    link_id: str = "",
) -> None:
    if not NAME_RE.match(name):
        raise SpecError(
            f"{where}: 名称 {name} 只能用字母、数字、下划线，并且不以数字开头",
            code="invalid_identifier",
            file=file,
            station=station,
            step=step,
            port=port,
            link_id=link_id,
        )
    if name.upper() in SCL_RESERVED:
        raise SpecError(
            f"{where}: 名称 {name} 和 SCL 的保留字重名，博途会拒绝，请换一个名字",
            code="reserved_identifier",
            file=file,
            station=station,
            step=step,
            port=port,
            link_id=link_id,
        )


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


# ---------------------------------------------------------------- registry

class PinSpec(Strict):
    type: str
    kind: Literal["cmd", "io", "param", "status"]
    optional: bool = False
    init: str | None = None


class ActionSpec(Strict):
    cmd: dict[str, bool | int | float | str] = {}
    params: tuple[str, ...] = ()
    oneshot: tuple[str, ...] = ()


class DriverSpec(Strict):
    archetype: str
    block: str
    source: str
    sources: dict[str, str] = {}
    home_action: str | None = None
    pins_in: dict[str, PinSpec]
    pins_out: dict[str, PinSpec]
    actions: dict[str, ActionSpec] = {}
    status: dict[str, str] = {}


class RegistrySpec(Strict):
    version: int
    archetypes: tuple[str, ...]
    drivers: dict[str, DriverSpec]


# ---------------------------------------------------------------- cell

class ComponentSpec(Strict):
    # int：执行元件固定在这个工位号。
    # self：装在报警所在的工站。同型工位的多个实例共用一张元件表，工位号跟着实例走，不用在每条报警里手写。
    # dock：由报警的 station 给出工位，可以是表达式（如 "DockNo"）。
    station: int | Literal["self", "dock"]
    # 字段名用 number 而不是 no：YAML 会把裸写的 no 解析成布尔值
    number: int


class SignalSpec(Strict):
    dir: Literal["I", "Q"]
    # An intentionally unresolved interface must survive later automatic binding passes.
    manual_only: bool = False
    type: str = "Bool"
    station: int
    component: str
    label: str = ""
    owner_station: str | None = None
    address: str = ""
    tag_name: str = ""
    source_file: str = ""
    source_row: int | None = None
    # 点表里这个点位的数据类型，为空表示与逻辑信号同类型
    data_type: str = ""


class ParamSpec(Strict):
    type: str
    default: str
    label: str = ""


class StatusSpec(Strict):
    type: str
    value: str
    label: str = ""
    owner_station: str | None = None


class HostCmdSpec(Strict):
    type: str = "Bool"
    comment: str = ""
    offset: str = ""
    init: Any = None


class HostSpec(Strict):
    status: dict[str, StatusSpec] = {}
    cmds: dict[str, HostCmdSpec] = Field(default_factory=dict)
    owner_station: str | None = None
    step_station: str | None = None
    fault_rule: Literal["any", "all"] = "any"

    def model_dump(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        out = super().model_dump(*args, **kwargs)
        if not self.cmds:
            out.pop("cmds", None)
        return out


class PortSpec(Strict):
    id: str = ""
    direction: Literal["in", "out"]
    type: str = "Bool"
    label: str = ""
    category: Literal["command", "feedback", "data", "interlock"] | None = None
    optional: bool = False


class LinkSpec(Strict):
    id: str = ""
    source: str
    target: str
    relation: str
    role: Literal["request", "ack", "data", "interlock"] = "data"


class HandshakeSpec(Strict):
    relation: str
    request: str
    ack: str
    request_hold: Literal["until_ack"] = "until_ack"
    request_reset: Literal["after_ack"] = "after_ack"
    ack_reset: Literal["after_request_low"] = "after_request_low"
    next_accept: Literal["after_ack_low"] = "after_ack_low"


class PidLoopSpec(Strict):
    station: str
    pv_signal: str
    cv_signal: str
    sp_default: float = 0.0
    kp: float = 1.0
    ti_s: float = 10.0
    td_s: float = 0.0
    out_min: float = 0.0
    out_max: float = 100.0
    sample_ms: int = 10
    task: str = "Task_Fast"
    label: str = ""


class MotionAxisSpec(Strict):
    station: str
    axis_id: int
    mode: Literal["positioning", "velocity", "gear_slave", "cam_slave"] = "positioning"
    master_axis: str = ""
    gear_ratio: float = 1.0
    max_velocity: float = 1000.0
    max_accel: float = 5000.0
    units: str = "mm"
    task: str = "Task_Fast"
    label: str = ""


class MotionGroupSpec(Strict):
    station: str
    axes: tuple[str, ...]
    interpolation: Literal["linear", "circular", "gear_sync", "cam_sync"] = "linear"
    task: str = "Task_Fast"
    label: str = ""


class TaskSpec(Strict):
    name: str
    type: Literal["cyclic", "event", "freewheeling"] = "cyclic"
    interval: str = "T#10ms"
    priority: int = 10
    pou_instance: str = ""
    role: Literal["main", "fast", "pid", "motion"] = "main"


class CellSpec(Strict):
    method_lock: list[dict[str, str | int]] | None = None
    schema_: Literal["cell/1"] = Field(alias="schema")
    af_version: str
    name: str
    title: str = ""
    profile: dict[str, str] = {}
    regions: dict[str, str] = {}
    stations: dict[int, str]
    components: dict[str, ComponentSpec]
    problems: dict[str, int]
    params: dict[str, ParamSpec] = {}
    signals: dict[str, SignalSpec]
    host: HostSpec = HostSpec()
    links: dict[str, LinkSpec] = {}
    handshakes: dict[str, HandshakeSpec] = {}
    safety_inputs: dict[str, str] = {}
    safety_outputs: dict[str, str] = {}
    allocations: dict[str, list[str]] = {}
    coordination: dict[str, Any] | None = None
    pid_loops: dict[str, PidLoopSpec] = Field(default_factory=dict)
    motion_axes: dict[str, MotionAxisSpec] = Field(default_factory=dict)
    motion_groups: dict[str, MotionGroupSpec] = Field(default_factory=dict)
    tasks: tuple[TaskSpec, ...] = ()
    external_dbs: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _populate_link_ids(self) -> CellSpec:
        for link_key, link in self.links.items():
            if not link.id:
                object.__setattr__(link, "id", link_key)
        return self


# ---------------------------------------------------------------- station

class DeviceSpec(Strict):
    driver: str
    label: str = ""
    count: int | None = None
    io: dict[str, str] | list[dict[str, str]] = {}
    params: dict[str, bool | int | float | str] = {}
    device_id: str | tuple[str, ...] = ""
    location: str | tuple[str, ...] = ""
    component: str = ""


class DeviceInstanceOverrideSpec(Strict):
    device_id: str | tuple[str, ...] = ""
    location: str | tuple[str, ...] = ""
    label: str = ""
    component: str = ""


class Statement(Strict):
    set: str | None = None
    value: bool | int | float | str | None = None
    call: str | None = None
    index: str | int | None = None
    args: tuple[bool | int | float | str, ...] = ()
    if_: str | None = Field(None, alias="if")
    do: tuple[Statement, ...] = ()


class AlarmRef(Strict):
    component: str
    problem: str
    # 执行元件属于工具休息工位时必须给出 station，可以是表达式，如 "DockNo"
    station: str | int = ""
    extra: str | int | None = None
    # Unit 对这条报警的反应，不写就是 abort。带 goto 或 call 的报警由步序自己处理，不能再写 reaction
    reaction: Literal["abort", "stop", "hold"] | None = None
    # 可选：显式指明报警触发的设备名（如 "Cyl" 或 "Dock[DockNo]"），便于定位具体驱动实例和物理位置
    device: str = ""


def alarm_reaction(alarm: AlarmRef, explicit_target: bool) -> str:
    """Reaction of the Unit to an alarm: ``none`` when the step language itself says where to go."""
    if explicit_target:
        return "none"
    return alarm.reaction or "abort"


class Handler(Strict):
    if_: str = Field(alias="if")
    do: tuple[Statement, ...] = ()
    alarm: AlarmRef | None = None
    goto: int | None = None
    call: str | None = None
    return_: int | None = Field(None, alias="return")


class OnTimeout(Strict):
    alarm: AlarmRef
    goto: int | None = None


class ToolSpec(Strict):
    signal: str
    allow: str = ""


class FlowNodeInstanceSpec(Strict):
    id: str
    template: str
    version: int = 1
    label: str = ""
    role: Literal["hand", "station", "standalone"] = "standalone"
    peer_station: str = ""
    peer_node_id: str = ""
    sequence: str = ""
    custom_template_id: str = ""
    step_range: tuple[int, int] = (0, 0)
    locked_steps: tuple[int, ...] = ()
    profile: dict[str, bool | int | float | str] = {}
    params: dict[str, bool | int | float | str] = {}
    hooks: dict[str, dict[str, Any]] = {}
    detached: bool = False


class Step(Strict):
    step: int
    name: str = ""
    requirement: str = ""
    placeholder: bool = False
    do: tuple[Statement, ...] = ()
    then: tuple[Statement, ...] = ()
    wait: str | None = None
    stable: str | None = None
    stable_ms: int = 0
    after: str | None = None
    next: int | None = None
    # 字段名用 when 而不是 on：YAML 会把裸写的 on 解析成布尔值
    when: tuple[Handler, ...] = ()
    call: str | None = None
    return_: bool = Field(False, alias="return")
    timeout_ms: int | None = None
    on_timeout: OnTimeout | None = None
    tool_on: bool = False
    no_guard: bool = False


class StationInstanceSpec(Strict):
    reserved: bool = False
    id: str
    # 实例的工位号：要在 cell.yaml 的工位表里，报警和信号都按它归属
    number: int
    name: str = ""
    em_index: int | None = None
    location: str = ""
    # 这个实例自己的接线，按设备名给出；没写的引脚沿用工位类型里的接线
    io: dict[str, dict[str, str] | list[dict[str, str]]] = {}
    # 按设备名覆盖本实例的唯一设备 ID、物理位置、标签或元件关联
    devices: dict[str, DeviceInstanceOverrideSpec] = {}


class Station(Strict):
    reserved: bool = False
    schema_: Literal["station/1"] = Field(alias="schema")
    station: str
    number: int
    name: str = ""
    region: str = ""
    unit: str = ""
    em_index: int | None = None
    shared: bool = False
    unlinked_allowed: bool = True
    # process：调度节点。只通过端口请求物理工位、等它们的回执，不拥有要在步骤里编排的设备
    role: Literal["station", "process"] = "station"
    # 工位类型的实例：步骤、常驻监视、端口只有一份，每个实例展开成一台设备，各有自己的工位号、名字和接线
    instances: tuple[StationInstanceSpec, ...] = ()
    devices: dict[str, DeviceSpec] = {}
    vars: dict[str, str] = {}
    ports: dict[str, PortSpec] = {}
    guards: tuple[Handler, ...] = ()
    steps: tuple[Step, ...]
    sequences: dict[str, int] = {}
    initial_step: int = 0
    fault_step: int = 999
    # 停止路径的入口：reaction 为 stop 的报警和 Unit 的 Stop 命令都从这里走回初始步骤
    stop_step: int | None = None
    reset_step: int | None = None
    start_step: int | None = None
    hold_step: int | None = None
    suspend_step: int | None = None
    complete_step: int | None = None
    tool: ToolSpec | None = None
    flow_nodes: tuple[FlowNodeInstanceSpec, ...] = ()
    task_var: str | None = None
    request_var: str | None = None

    @model_validator(mode="after")
    def _populate_port_ids(self) -> Station:
        for port_name, port in self.ports.items():
            if not port.id:
                object.__setattr__(port, "id", f"{self.station}.{port_name}")
        return self


def _instance_doc(data: dict[str, Any], station: Station, index: int, inst: StationInstanceSpec) -> dict[str, Any]:
    """One instance of a station type as raw station data: shared steps, guards and ports; own id, number, name and wiring."""
    devices_out: dict[str, Any] = {}
    devices_doc = data.get("devices") or {}
    for name, spec in devices_doc.items():
        spec_doc = dict(spec) if isinstance(spec, dict) else {}
        base_io = spec_doc.get("io", {})
        own = inst.io.get(name)
        if isinstance(base_io, list):
            # 数组设备：实例给出列表就整个替换，给出映射就并进每一个元素
            if isinstance(own, list):
                io: Any = own
            elif isinstance(own, dict):
                io = [{**elem, **own} for elem in base_io]
            else:
                io = base_io
        else:
            io = {**base_io, **own} if isinstance(own, dict) else base_io
        spec_doc["io"] = io
        override = inst.devices.get(name)
        if override is not None:
            if override.device_id:
                spec_doc["device_id"] = list(override.device_id) if isinstance(override.device_id, tuple) else override.device_id
            if override.location:
                spec_doc["location"] = list(override.location) if isinstance(override.location, tuple) else override.location
            if override.label:
                spec_doc["label"] = override.label
            if override.component:
                spec_doc["component"] = override.component
        if not spec_doc.get("location") and inst.location:
            spec_doc["location"] = inst.location
        devices_out[name] = spec_doc
    em_index = inst.em_index
    if em_index is None and station.em_index is not None:
        em_index = station.em_index + index
    return {
        **data,
        "station": inst.id,
        "reserved": inst.reserved,
        "number": inst.number,
        "name": inst.name or station.name or inst.id,
        "em_index": em_index,
        "role": station.role,
        "instances": [],
        "devices": devices_out,
    }


def _station_models(data: dict[str, Any], path: Path, rel: str) -> list[tuple[Station, str | None, str]]:
    """Parse one station file into station models, each paired with its station type id and name (``None``/``""`` for a plain station).

    A station type with ``instances`` is not a station itself: it yields one model per instance, so everything
    downstream (checks, AF layout, SCL, replay) sees ordinary stations that happen to share one step sequence.
    """
    parsed = _model(Station, data, path, rel)
    if not parsed.instances:
        return [(parsed, None, "")]
    if parsed.role == "process":
        raise SpecError(
            f"{rel}: 调度工站 {parsed.station} 不能声明 instances（调度节点只有一个）",
            code="invalid_instances",
            file=rel,
            station=parsed.station,
        )
    seen: set[str] = set()
    out: list[tuple[Station, str | None, str]] = []
    for index, inst in enumerate(parsed.instances):
        if inst.id == parsed.station:
            raise SpecError(
                f"{rel}: 工位类型 {parsed.station} 的实例不能与类型同名",
                code="invalid_instances",
                file=rel,
                station=parsed.station,
            )
        if inst.id in seen:
            raise SpecError(
                f"{rel}: 工位类型 {parsed.station} 的实例 {inst.id} 重复",
                code="invalid_instances",
                file=rel,
                station=parsed.station,
            )
        seen.add(inst.id)
        unknown = sorted(set(inst.io) - set(data.get("devices") or {}))
        if unknown:
            raise SpecError(
                f"{rel}: 工位类型 {parsed.station} 的实例 {inst.id} 给不存在的设备 {unknown} 写了接线",
                code="invalid_instances",
                file=rel,
                station=parsed.station,
            )
        unknown_devs = sorted(set(inst.devices) - set(data.get("devices") or {}))
        if unknown_devs:
            raise SpecError(
                f"{rel}: 工位类型 {parsed.station} 的实例 {inst.id} 给不存在的设备 {unknown_devs} 写了实例元数据",
                code="invalid_instances",
                file=rel,
                station=parsed.station,
            )
        out.append((_model(Station, _instance_doc(data, parsed, index, inst), path, rel), parsed.station, parsed.name or parsed.station))
    return out


# ---------------------------------------------------------------- loading

def _check_keys(node: Any, where: str, path: Path) -> None:
    """YAML 1.1 reads bare on, off, yes, no as booleans, which silently turns them into non-string keys."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, bool) or not isinstance(key, (str, int)):
                raise SpecError(
                    f"{path.name}: {where} 里有一个键 {key!r}。YAML 会把裸写的 on、off、yes、no 当成布尔值，请换一个名字或加引号",
                    code="yaml_boolean_key",
                    file=path.as_posix(),
                )
            _check_keys(value, f"{where}.{key}" if where else str(key), path)
    elif isinstance(node, list):
        for number, item in enumerate(node):
            _check_keys(item, f"{where}[{number}]", path)


def _load_yaml_text(text: str, path: Path, rel_file: str = "") -> dict[str, Any]:
    file_label = rel_file or path.name
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SpecError(f"{path.name} 不是合法的 YAML: {exc}", code="yaml_syntax", file=file_label) from None
    if not isinstance(data, dict):
        raise SpecError(f"{path.name} 的顶层必须是一个映射", code="yaml_structure", file=file_label)
    _check_keys(data, "", Path(file_label))
    return data


def _load_yaml(path: Path, rel_file: str = "") -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SpecError(f"读不到文件 {path}: {exc}", code="file_read_error", file=rel_file or path.name) from None
    return _load_yaml_text(text, path, rel_file or path.name)


def _model(model: type[BaseModel], data: dict[str, Any], path: Path, rel_file: str = "") -> Any:
    file_label = rel_file or path.name
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or '<根>'}: {err['msg']}" for err in exc.errors()
        )
        raise SpecError(f"{path.name}: {detail}", code="schema_validation", file=file_label) from None


@dataclass(frozen=True)
class DevUse:
    """A device declaration resolved against its driver: ``io`` holds one binding map per instance."""

    name: str
    spec: DeviceSpec
    driver: DriverSpec
    count: int | None
    io: tuple[dict[str, str], ...]
    device_ids: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    component: str = ""

    @property
    def is_array(self) -> bool:
        return self.count is not None


def _type_compatible(expected: str, actual: str, *, allow_widen_dint: bool = False) -> bool:
    if actual == expected:
        return True
    if expected == "Bool":
        return actual == "Bool"
    if expected == "Time":
        return actual == "Time"
    if expected == "Int":
        return actual == "IntLit" or (allow_widen_dint and actual == "DInt")
    if expected == "DInt":
        return actual in {"Int", "IntLit"}
    if expected == "Real":
        return actual in _NUM_TYPES
    return False


def _infer_expr_type(
    node: tuple,
    ws: Workspace,
    st: Station,
    devices: dict[str, DevUse],
    *,
    file: str,
    step_no: int | None,
    write: bool = False,
) -> str:
    sid = st.station

    def fail(msg: str, *, code: str, port: str = "") -> None:
        raise SpecError(msg, code=code, file=file, station=sid, step=step_no, port=port)

    kind = node[0]
    if kind == "lit":
        lit = node[1]
        if lit in {"TRUE", "FALSE"}:
            return "Bool"
        if lit.upper().startswith("T#"):
            return "Time"
        return "Real" if "." in lit else "IntLit"
    if kind == "ref":
        name, index_node, member = node[1], node[2], node[3]
        if index_node is not None:
            idx_t = _infer_expr_type(index_node, ws, st, devices, file=file, step_no=step_no, write=False)
            if idx_t not in _INT_TYPES:
                fail(f"{sid}: 下标必须是整数类型，实际为 {idx_t}", code="type_mismatch")
        if name == "Host":
            if member in _HOST_TYPES:
                if write:
                    fail(f"{sid}: Host.{member} 只能读", code="illegal_write")
                return _HOST_TYPES[member]
            cmd_spec = ws.cell.host.cmds.get(member or "")
            if cmd_spec is not None:
                if write:
                    fail(f"{sid}: Host.{member} 只能读", code="illegal_write")
                return cmd_spec.type
            fail(f"{sid}: 上位机没有 {member} 这个字段", code="dangling_ref")
        if name == "Param":
            param = ws.cell.params.get(member or "")
            if param is None:
                fail(f"{sid}: 参数 {member} 没有在 cell.yaml 里定义", code="dangling_ref")
            if write:
                fail(f"{sid}: Param.{member} 只能读", code="illegal_write")
            return param.type
        if name == "IO":
            signal = ws.cell.signals.get(member or "")
            if signal is None:
                fail(f"{sid}: 信号 {member} 没有在 cell.yaml 里定义", code="dangling_ref")
            if write:
                if signal.dir != "Q":
                    fail(f"{sid}: 信号 {member} 是输入，不能写", code="illegal_write")
                owner = signal.owner_station or next(iter(sorted(ws.stations)))
                if sid != owner:
                    fail(f"{sid}: 输出 IO.{member} 的写入方是 {owner}", code="illegal_write")
            return signal.type
        if name == "Port":
            port = st.ports.get(member or "") if index_node is None else None
            if port is None:
                fail(f"{sid}: 端口 Port.{member} 没有定义", code="dangling_ref", port=member or "")
            if write and port.direction != "out":
                fail(f"{sid}: 输入端口 Port.{member} 不能写", code="illegal_write", port=member or "")
            return port.type
        if name in {"Step", "StepState"} and index_node is None and member is None:
            if write:
                fail(f"{sid}: {name} 只能读", code="illegal_write")
            return "Int"
        if name == "Alarm":
            if member not in _ALARM_TYPES:
                fail(f"{sid}: Alarm.{member} 不存在", code="dangling_ref")
            if write:
                fail(f"{sid}: Alarm.{member} 只能读", code="illegal_write")
            return _ALARM_TYPES[member]
        device = devices.get(name)
        if device is not None:
            if index_node is not None and not device.is_array:
                fail(f"{sid}: {name} 不是数组设备，不能带下标", code="invalid_ref")
            if index_node is None and device.is_array:
                fail(f"{sid}: {name} 是数组设备，引用时必须带下标", code="invalid_ref")
            if write:
                fail(f"{sid}: 设备状态 {name}.{member} 只能读", code="illegal_write")
            pin = device.driver.status.get(member or "")
            if pin is None:
                fail(f"{sid}: 驱动 {device.spec.driver} 没有状态 {member}", code="dangling_ref")
            pin_root = pin.partition(".")[0]
            pin_spec = device.driver.pins_out.get(pin_root)
            return pin_spec.type if pin_spec is not None else "Bool"
        if index_node is None and member is None:
            if name in st.vars:
                return st.vars[name]
            fail(f"{sid}: 变量 {name} 没有定义", code="dangling_ref")
        suffix = "[...]" if index_node is not None else ""
        fail(f"{sid}: 无法识别的引用 {name}{suffix}{f'.{member}' if member else ''}", code="dangling_ref")
    if kind == "un":
        op, inner = node[1], node[2]
        inner_t = _infer_expr_type(inner, ws, st, devices, file=file, step_no=step_no)
        if op == "NOT":
            if inner_t != "Bool":
                fail(f"{sid}: NOT 操作数必须是 Bool，实际为 {inner_t}", code="type_mismatch")
            return "Bool"
        if inner_t not in _NUM_TYPES and inner_t != "Time":
            fail(f"{sid}: 一元负号操作数必须是数值或 Time，实际为 {inner_t}", code="type_mismatch")
        return inner_t
    _, op, left, right = node
    lt = _infer_expr_type(left, ws, st, devices, file=file, step_no=step_no)
    rt = _infer_expr_type(right, ws, st, devices, file=file, step_no=step_no)
    if op in {"AND", "OR"}:
        if lt != "Bool" or rt != "Bool":
            fail(f"{sid}: {op} 两侧必须是 Bool，实际为 {lt} 和 {rt}", code="type_mismatch")
        return "Bool"
    if op in {"=", "<>"}:
        if lt == "Bool" or rt == "Bool":
            if lt != rt:
                fail(f"{sid}: Bool 不能与 {rt if lt == 'Bool' else lt} 比较", code="type_mismatch")
            return "Bool"
        if lt == "Time" or rt == "Time":
            if lt != rt:
                fail(f"{sid}: Time 不能与 {rt if lt == 'Time' else lt} 比较", code="type_mismatch")
            return "Bool"
        if lt in _NUM_TYPES and rt in _NUM_TYPES:
            return "Bool"
        fail(f"{sid}: 不支持的比较类型 {lt} {op} {rt}", code="type_mismatch")
    if op in {"<", "<=", ">", ">="}:
        if lt == "Time" and rt == "Time":
            return "Bool"
        if lt in _NUM_TYPES and rt in _NUM_TYPES:
            return "Bool"
        fail(f"{sid}: 大小比较 {op} 需要同为 Time 或数值，实际为 {lt} 和 {rt}", code="type_mismatch")
    if op in {"+", "-", "*", "/"}:
        if lt == "Time" and rt == "Time" and op in {"+", "-"}:
            return "Time"
        if lt == "Time" and rt in _NUM_TYPES and op in {"*", "/"}:
            return "Time"
        if lt in _NUM_TYPES and rt in _NUM_TYPES:
            for candidate in ("Real", "DInt", "Int"):
                if lt == candidate or rt == candidate:
                    return candidate
            return "IntLit"
        fail(f"{sid}: 算术运算 {op} 不支持 {lt} 和 {rt}", code="type_mismatch")
    return "Bool"  # unreachable


def _infer_value_type(
    value: Any,
    ws: Workspace,
    st: Station,
    devices: dict[str, DevUse],
    *,
    file: str,
    step_no: int | None,
) -> str:
    if isinstance(value, bool):
        return "Bool"
    if isinstance(value, int):
        return "IntLit"
    if isinstance(value, float):
        return "Real"
    try:
        node = expr.parse(str(value))
    except expr.ExprError as exc:
        raise SpecError(f"{st.station}: {exc}", code="expr_syntax", file=file, station=st.station, step=step_no) from None
    return _infer_expr_type(node, ws, st, devices, file=file, step_no=step_no)


def _port_polarities(node: tuple) -> dict[str, str]:
    """Return guaranteed ``Port.<name>`` polarities (``"high"``/``"low"``) required for ``node`` to hold."""
    kind = node[0]
    if kind == "ref":
        if node[1] == "Port" and node[2] is None and node[3]:
            return {node[3]: "high"}
        return {}
    if kind == "un":
        if node[1] == "NOT":
            inner = node[2]
            if inner[0] == "ref" and inner[1] == "Port" and inner[2] is None and inner[3]:
                return {inner[3]: "low"}
            if inner[0] == "bin" and inner[1] == "OR":
                return _port_polarities(("bin", "AND", ("un", "NOT", inner[2]), ("un", "NOT", inner[3])))
        return {}
    if kind == "bin":
        _, op, left, right = node
        if op == "AND":
            out = dict(_port_polarities(left))
            for k, v in _port_polarities(right).items():
                if k in out and out[k] != v:
                    out.pop(k)
                else:
                    out[k] = v
            return out
        if op == "OR":
            lp = _port_polarities(left)
            rp = _port_polarities(right)
            return {k: v for k, v in lp.items() if rp.get(k) == v}
        if op in {"=", "<>"}:
            if left[0] == "ref" and left[1] == "Port" and left[2] is None and left[3] and right[0] == "lit" and right[1] in {"TRUE", "FALSE"}:
                want = right[1] == "TRUE"
                if op == "<>":
                    want = not want
                return {left[3]: "high" if want else "low"}
            if right[0] == "ref" and right[1] == "Port" and right[2] is None and right[3] and left[0] == "lit" and left[1] in {"TRUE", "FALSE"}:
                want = left[1] == "TRUE"
                if op == "<>":
                    want = not want
                return {right[3]: "high" if want else "low"}
    return {}


def _collect_port_writes(stmts: tuple[Statement, ...], port_name: str) -> set[bool]:
    writes: set[bool] = set()
    target = f"Port.{port_name}"
    for s in stmts:
        if s.set == target and isinstance(s.value, bool):
            writes.add(s.value)
        elif s.set == target and isinstance(s.value, str) and s.value.strip().upper() in {"TRUE", "FALSE"}:
            writes.add(s.value.strip().upper() == "TRUE")
        if s.do:
            writes |= _collect_port_writes(s.do, port_name)
    return writes


def _all_station_port_writes(st: Station, port_name: str) -> set[bool]:
    writes: set[bool] = set()
    for g in st.guards:
        writes |= _collect_port_writes(g.do, port_name)
    for step in st.steps:
        writes |= _collect_port_writes(step.do, port_name)
        writes |= _collect_port_writes(step.then, port_name)
        for h in step.when:
            writes |= _collect_port_writes(h.do, port_name)
    return writes


def _statement_port_events(stmts: tuple[Statement, ...], port_name: str) -> list[tuple[str, bool | str]]:
    """Yield ordered events ``("check", "high"|"low")`` or ``("write", True|False)`` for ``port_name``."""
    events: list[tuple[str, bool | str]] = []
    target = f"Port.{port_name}"
    for s in stmts:
        if s.set == target:
            if isinstance(s.value, bool):
                events.append(("write", s.value))
            elif isinstance(s.value, str) and s.value.strip().upper() in {"TRUE", "FALSE"}:
                events.append(("write", s.value.strip().upper() == "TRUE"))
        elif s.if_ is not None:
            pol = _port_polarities(expr.parse(s.if_))
            if port_name in pol:
                events.append(("check", pol[port_name]))
            events.extend(_statement_port_events(s.do, port_name))
    return events



def plan_devices(ws: Workspace, st: Station, *, file: str = "") -> dict[str, DevUse]:
    """Resolve every device of a station against the registry and the cell's signals."""
    sfile = file or getattr(ws, "station_files", {}).get(st.station, f"stations/{st.station}.yaml")
    out: dict[str, DevUse] = {}
    for name, spec in st.devices.items():
        where = f"{st.station}.yaml 设备 {name}"
        check_identifier(name, where, file=sfile, station=st.station)
        if name in RESERVED:
            raise SpecError(f"{where}: 名称非法或使用了保留名", code="reserved_identifier", file=sfile, station=st.station)
        driver = ws.registry.drivers.get(spec.driver)
        if driver is None:
            raise SpecError(f"{where}: 注册表里没有驱动 {spec.driver}", code="dangling_ref", file=sfile, station=st.station)
        if spec.count is not None:
            if spec.count < 1 or not isinstance(spec.io, list) or len(spec.io) != spec.count:
                raise SpecError(f"{where}: count={spec.count} 时 io 必须是 {spec.count} 个实例的列表", code="device_io_error", file=sfile, station=st.station)
            if len({frozenset(binds) for binds in spec.io}) != 1:
                raise SpecError(f"{where}: 数组设备的每个实例必须绑定相同的引脚", code="device_io_error", file=sfile, station=st.station)
            io = tuple(spec.io)
        else:
            if isinstance(spec.io, list):
                raise SpecError(f"{where}: 只有带 count 的数组设备才能用 io 列表", code="device_io_error", file=sfile, station=st.station)
            io = (spec.io,)
        pins = {**driver.pins_in, **driver.pins_out}
        for number, binds in enumerate(io, 1):
            instance = f"{where} 实例 {number}" if spec.count else where
            for pin, ref in binds.items():
                ps = pins.get(pin)
                if ps is None or ps.kind != "io":
                    raise SpecError(f"{instance}: {pin} 不是可以绑定的 IO 引脚", code="device_io_error", file=sfile, station=st.station)
                if ps.type in SCL_TYPES:
                    signal = ws.cell.signals.get(ref)
                    if signal is None:
                        raise SpecError(f"{instance}: 信号 {ref} 没有在 cell.yaml 里定义", code="dangling_ref", file=sfile, station=st.station)
                    if signal.type != ps.type:
                        raise SpecError(f"{instance}: 信号 {ref} 是 {signal.type}，引脚 {pin} 要 {ps.type}", code="type_mismatch", file=sfile, station=st.station)
                elif not ref.startswith("@"):
                    raise SpecError(f"{instance}: 引脚 {pin} 是 {ps.type}，要用 @数据块.成员 的形式绑定", code="device_io_error", file=sfile, station=st.station)
        for pin, ps in pins.items():
            if ps.kind == "io" and not ps.optional and all(pin not in binds for binds in io):
                raise SpecError(f"{where}: 引脚 {pin} 必须绑定", code="device_io_error", file=sfile, station=st.station)
        for pin in spec.params:
            if pin not in driver.pins_in or driver.pins_in[pin].kind != "param":
                raise SpecError(f"{where}: {pin} 不是参数引脚", code="device_io_error", file=sfile, station=st.station)
        device_ids = _resolve_device_meta(spec.device_id, spec.count, "device_id", where, sfile, st.station)
        locations = _resolve_device_meta(spec.location, spec.count, "location", where, sfile, st.station)
        comp = spec.component.strip()
        if comp and comp not in ws.cell.components:
            raise SpecError(f"{where}: 关联的执行元件 {comp!r} 没有在 cell.yaml 里定义", code="dangling_ref", file=sfile, station=st.station)
        out[name] = DevUse(name, spec, driver, spec.count, io, device_ids=device_ids, locations=locations, component=comp)
    if "req_id" in ws.registry.drivers:
        out["Req"] = DevUse("Req", DeviceSpec(driver="req_id"), ws.registry.drivers["req_id"], None, ({},), device_ids=("",), locations=("",))
    return out


def _resolve_device_meta(
    raw: str | tuple[str, ...],
    count: int | None,
    field_name: str,
    where: str,
    sfile: str,
    sid: str,
) -> tuple[str, ...]:
    if count is None:
        if isinstance(raw, tuple):
            raise SpecError(f"{where}: 只有数组设备才能使用列表形式的 {field_name}", code="device_metadata_error", file=sfile, station=sid)
        return (str(raw).strip(),)
    if isinstance(raw, tuple):
        if len(raw) != count:
            raise SpecError(
                f"{where}: count={count} 时 {field_name} 列表长度必须等于 {count}（当前 {len(raw)}）",
                code="device_metadata_error",
                file=sfile,
                station=sid,
            )
        return tuple(str(item).strip() for item in raw)
    text = str(raw).strip()
    if not text:
        return ("",) * count
    if field_name == "device_id":
        return tuple(f"{text}-{i}" for i in range(1, count + 1))
    return (text,) * count
