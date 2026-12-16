"""Station workspace specification: YAML files -> typed model with reference checks.

工作区是一个目录：``af-driver-registry.yaml``、``cell.yaml``、``stations/*.yaml``。
本模块回答“内容是否合法、引用是否都对得上、类型与站间握手契约是否成立”，不生成任何代码。
"""
from __future__ import annotations

import hashlib
import re
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import expr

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


class HostSpec(Strict):
    status: dict[str, StatusSpec] = {}
    owner_station: str | None = None
    step_station: str | None = None
    fault_rule: Literal["any", "all"] = "any"


class PortSpec(Strict):
    id: str = ""
    direction: Literal["in", "out"]
    type: str = "Bool"
    label: str = ""
    category: Literal["command", "feedback", "data", "interlock"] | None = None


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
    coordination: dict[str,Any] | None = None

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
            if member not in _HOST_TYPES:
                fail(f"{sid}: 上位机没有 {member} 这个字段", code="dangling_ref")
            if write:
                fail(f"{sid}: Host.{member} 只能读", code="illegal_write")
            return _HOST_TYPES[member]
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


class Workspace:
    def __init__(self, root: Path | None = None, *, _files: dict[str, str] | None = None) -> None:
        self.drivers_dir = Path(__file__).resolve().parent / "drivers"
        self._memory_files: dict[str, str] | None = dict(_files) if _files is not None else None
        self.root = Path(root) if root is not None else Path(".")
        if self._memory_files is not None:
            if "af-driver-registry.yaml" not in self._memory_files:
                raise SpecError("工作区缺少 af-driver-registry.yaml", code="missing_file", file="af-driver-registry.yaml")
            if "cell.yaml" not in self._memory_files:
                raise SpecError("工作区缺少 cell.yaml", code="missing_file", file="cell.yaml")
            registry_data = _load_yaml_text(self._memory_files["af-driver-registry.yaml"], Path("af-driver-registry.yaml"), "af-driver-registry.yaml")
            self.registry: RegistrySpec = _model(RegistrySpec, registry_data, Path("af-driver-registry.yaml"), "af-driver-registry.yaml")
            self.by_block = self._check_registry()
            cell_data = _load_yaml_text(self._memory_files["cell.yaml"], Path("cell.yaml"), "cell.yaml")
            self.cell: CellSpec = _model(CellSpec, cell_data, Path("cell.yaml"), "cell.yaml")
            station_keys = sorted(k for k in self._memory_files if _STATION_YAML_RE.fullmatch(k))
            if not station_keys:
                raise SpecError("stations 目录下没有工站文件", code="missing_file", file="stations/")
            self.stations: dict[str, Station] = {}
            self.station_files: dict[str, str] = {}
            # 实例工站 → 它的工位类型。同类型的实例共用一份步序文件，改一处全部生效
            self.station_types: dict[str, str] = {}
            self.station_type_names: dict[str, str] = {}
            for key in station_keys:
                doc = _load_yaml_text(self._memory_files[key], Path(key), key)
                for station, type_id, type_name in _station_models(doc, Path(key), key):
                    self._register_station(station, type_id, type_name, key)
        else:
            registry_path = self.root / "af-driver-registry.yaml"
            self.registry = _model(RegistrySpec, _load_yaml(registry_path, "af-driver-registry.yaml"), registry_path, "af-driver-registry.yaml")
            self.by_block = self._check_registry()
            cell_path = self.root / "cell.yaml"
            self.cell = _model(CellSpec, _load_yaml(cell_path, "cell.yaml"), cell_path, "cell.yaml")
            self.stations = {}
            self.station_files = {}
            self.station_types = {}
            self.station_type_names = {}
            station_dir = self.root / "stations"
            if not station_dir.is_dir():
                raise SpecError("工作区缺少 stations 目录", code="missing_file", file="stations/")
            for path in sorted(station_dir.glob("*.yaml")):
                rel = f"stations/{path.name}"
                doc = _load_yaml(path, rel)
                for station, type_id, type_name in _station_models(doc, path, rel):
                    self._register_station(station, type_id, type_name, rel)
            if not self.stations:
                raise SpecError("stations 目录下没有工站文件", code="missing_file", file="stations/")
        self.plans: dict[str, dict[str, DevUse]] = {}
        self._validate()

    def _register_station(self, station: Station, type_id: str | None, type_name: str, file: str) -> None:
        if station.station in self.stations or (type_id is None and station.station in self.station_types):
            raise SpecError(
                f"{Path(file).name}: 工站 {station.station} 重复",
                code="duplicate_station",
                file=file,
                station=station.station,
            )
        self.stations[station.station] = station
        self.station_files[station.station] = file
        if type_id is not None:
            self.station_types[station.station] = type_id
            self.station_type_names[type_id] = type_name

    @classmethod
    def from_files(cls, files: dict[str, str]) -> Workspace:
        """Load and fully validate a workspace directly from an in-memory ``{rel_path: yaml_text}`` map."""
        return cls(None, _files=files)

    def read_text(self, rel_path: str) -> str:
        if self._memory_files is not None:
            return self._memory_files[rel_path]
        return (self.root / rel_path).read_text(encoding="utf-8-sig")

    def read_bytes(self, rel_path: str) -> bytes:
        if self._memory_files is not None:
            return self._memory_files[rel_path].encode("utf-8")
        return (self.root / rel_path).read_bytes()

    def station_rel_paths(self) -> list[str]:
        if self._memory_files is not None:
            return sorted(k for k in self._memory_files if _STATION_YAML_RE.fullmatch(k))
        return [f"stations/{path.name}" for path in sorted((self.root / "stations").glob("*.yaml"))]

    def classify_nodes(self) -> dict[str, Any]:
        """Classify executable stations vs external interfaces, devices, locations, and host."""
        exec_numbers: dict[int, list[str]] = {}
        executable_stations: dict[str, dict[str, Any]] = {}
        for sid, st in sorted(self.stations.items()):
            exec_numbers.setdefault(st.number, []).append(sid)
            executable_stations[sid] = {
                "station": sid,
                "number": st.number,
                "name": st.name or self.cell.stations.get(st.number, sid),
                "region": st.region,
                "executable": True,
                "node_type": "station",
                "file": self.station_files[sid],
                "ports": {
                    pname: {
                        "id": port.id or f"{sid}.{pname}",
                        "direction": port.direction,
                        "type": port.type,
                        "label": port.label,
                        "category": port.category,
                    }
                    for pname, port in st.ports.items()
                },
            }

        interfaces: dict[str, dict[str, Any]] = {}
        for num, label in sorted(self.cell.stations.items()):
            if num in exec_numbers:
                continue
            sigs = [name for name, sg in self.cell.signals.items() if sg.station == num]
            comps = [name for name, comp in self.cell.components.items() if comp.station == num]
            lower = label.lower()
            if "上位机" in label or "host" in lower:
                node_type = "host"
            elif "休息" in label or "作业位" in label or "附件位" in label:
                node_type = "location"
            elif sigs:
                node_type = "external_interface"
            elif comps:
                node_type = "device"
            else:
                node_type = "location"
            interfaces[str(num)] = {
                "number": num,
                "label": label,
                "executable": False,
                "node_type": node_type,
                "signals": sigs,
                "components": comps,
            }
        return {"executable_stations": executable_stations, "interfaces": interfaces}

    def _validate(self) -> None:
        from . import graph

        for sid, st in sorted(self.stations.items()):
            check_identifier(sid, f"{self.station_files[sid]} 工站 {sid}", file=self.station_files[sid], station=sid)
        self._check_cell()
        self.plans = {sid: plan_devices(self, st, file=self.station_files[sid]) for sid, st in sorted(self.stations.items())}
        self._check_device_ids()
        self._check_multi_writers()
        self._check_process_stations()
        for sid, st in sorted(self.stations.items()):
            graph.check_graph(st, file=self.station_files[sid])
        self._check_stations_semantics()
        self._check_handshakes_behavior()
        from .coordination import validate
        self.coordination=validate(self,self.cell.coordination)

    def _check_device_ids(self) -> None:
        """Verify global uniqueness and format of every declared physical device_id."""
        seen: dict[str, tuple[str, str]] = {}
        for sid, devices in sorted(self.plans.items()):
            sfile = self.station_files[sid]
            for dev in devices.values():
                if dev.name == "Req":
                    continue
                for idx, raw_id in enumerate(dev.device_ids, 1):
                    dev_id = raw_id.strip()
                    if not dev_id:
                        continue
                    if not _DEVICE_ID_RE.fullmatch(dev_id):
                        raise SpecError(
                            f"{sid}.{dev.name}: 设备编号 {dev_id!r} 格式不合法（仅允许字母、数字及 _ . : -）",
                            code="invalid_device_id",
                            file=sfile,
                            station=sid,
                        )
                    key = dev_id.lower()
                    if key in seen:
                        prev_sid, prev_dev = seen[key]
                        raise SpecError(
                            f"{sid}.{dev.name}: 设备编号 {dev_id!r} 重复（已被 {prev_sid}.{prev_dev} 占用）",
                            code="duplicate_device_id",
                            file=sfile,
                            station=sid,
                        )
                    seen[key] = (sid, f"{dev.name}[{idx}]" if dev.is_array else dev.name)

    def _check_process_stations(self) -> None:
        """调度节点只做协调：它通过端口请求物理工位，不能自己拥有物理执行机构或底层现场 IO 设备。

        和机器人控制器之间的报文（UDT）不算物理现场设备：机器人作业等纯粹顶层协调通信可保留。
        """
        for sid, st in sorted(self.stations.items()):
            if st.role != "process":
                continue
            if st.tool is not None:
                raise SpecError(
                    f"{sid}: 调度工站不能配置物理扳机输出 tool（{st.tool.signal}）。调度节点只通过端口请求物理工位。",
                    code="process_owns_device",
                    file=self.station_files[sid],
                    station=sid,
                )
            for name, dev in self.plans[sid].items():
                if name == "Req":
                    continue
                has_phys_out = any(ps.kind == "io" and ps.type in SCL_TYPES for ps in dev.driver.pins_out.values())
                is_phys_in = dev.spec.driver in _PHYSICAL_INPUT_DRIVERS
                binds_phys_io = any(not ref.startswith("@") for binds in dev.io for ref in binds.values())
                if not (has_phys_out or is_phys_in or binds_phys_io):
                    continue
                raise SpecError(
                    f"{sid}: 调度工站不能拥有执行机构 {name}（{dev.spec.driver}）。"
                    "调度节点只通过端口请求物理工位、等它们的回执；气缸、电磁阀、电机、伺服及传感器设备放到对应物理工位的步序里",
                    code="process_owns_device",
                    file=self.station_files[sid],
                    station=sid,
                )

    def _check_registry(self) -> dict[str, DriverSpec]:
        by_block: dict[str, DriverSpec] = {}
        for key, driver in self.registry.drivers.items():
            where = f"af-driver-registry.yaml 驱动 {key}"
            check_identifier(key, where, file="af-driver-registry.yaml")
            check_identifier(driver.block, where, file="af-driver-registry.yaml")
            if driver.archetype not in self.registry.archetypes:
                raise SpecError(f"{where}: 范式 {driver.archetype} 不在列表里", code="invalid_archetype", file="af-driver-registry.yaml")
            if not (self.drivers_dir / driver.source).is_file():
                raise SpecError(f"{where}: 找不到驱动源文件 {driver.source}", code="missing_driver_source", file="af-driver-registry.yaml")
            cmd_pins = {pin for pin, ps in driver.pins_in.items() if ps.kind == "cmd"}
            for name, action in driver.actions.items():
                check_identifier(name, f"{where} 的动作", file="af-driver-registry.yaml")
                if not action.cmd:
                    raise SpecError(f"{where}: 动作 {name} 名称非法或没有命令", code="invalid_action", file="af-driver-registry.yaml")
                if set(action.cmd) - cmd_pins or set(action.oneshot) - set(action.cmd):
                    raise SpecError(f"{where}: 动作 {name} 引用了不是命令引脚的引脚", code="invalid_action_pin", file="af-driver-registry.yaml")
                for value in action.cmd.values():
                    for holder in re.findall(r"\{(\w+)\}", str(value)):
                        if holder not in action.params:
                            raise SpecError(f"{where}: 动作 {name} 的占位符 {{{holder}}} 没有对应的参数", code="missing_action_param", file="af-driver-registry.yaml")
            for alias, pin in driver.status.items():
                if pin.partition(".")[0] not in driver.pins_out:
                    raise SpecError(f"{where}: 状态 {alias} 指向不存在的输出引脚 {pin}", code="dangling_status_pin", file="af-driver-registry.yaml")
            if driver.home_action is not None and driver.home_action not in driver.actions:
                raise SpecError(f"{where}: home_action {driver.home_action} 不是已定义的动作", code="dangling_home_action", file="af-driver-registry.yaml")
            if driver.block in by_block:
                raise SpecError(f"{where}: 块 {driver.block} 被重复定义", code="duplicate_block", file="af-driver-registry.yaml")
            by_block[driver.block] = driver
        return by_block

    def _check_cell(self) -> None:
        cell, where = self.cell, "cell.yaml"
        check_identifier(cell.name, where, file="cell.yaml")
        for name, param in cell.params.items():
            check_identifier(name, f"{where} 参数 {name}", file="cell.yaml")
            if param.type not in SCL_TYPES:
                raise SpecError(f"{where}: 参数 {name} 的类型 {param.type} 不支持", code="unsupported_type", file="cell.yaml")
        seen: set[tuple[int, int]] = set()
        for name, component in cell.components.items():
            # self 的工位号在报警时才知道，这里不查；dock 的合法性在报警引用处查
            fixed = component.station if isinstance(component.station, int) else None
            if (fixed is not None and fixed not in cell.stations) or component.number < 1:
                raise SpecError(f"{where}: 执行元件 {name} 的工位或元件号不合法", code="invalid_component", file="cell.yaml")
            if fixed is not None:
                key = (fixed, component.number)
                if key in seen:
                    raise SpecError(f"{where}: 工位 {key[0]} 里元件号 {key[1]} 重复", code="duplicate_component", file="cell.yaml")
                seen.add(key)
        numbers = [n for n in cell.problems.values()]
        if any(n < 1 for n in numbers) or len(set(numbers)) != len(numbers):
            raise SpecError(f"{where}: 问题号必须是互不相同的正整数", code="invalid_problem", file="cell.yaml")
        seen_addrs: dict[str, str] = {}
        seen_tags: dict[str, str] = {}
        for name, signal in cell.signals.items():
            check_identifier(name, f"{where} 信号 {name}", file="cell.yaml")
            if signal.type not in SCL_TYPES:
                raise SpecError(f"{where}: 信号 {name} 的类型 {signal.type} 不支持", code="unsupported_type", file="cell.yaml")
            if signal.station not in cell.stations or signal.component not in cell.components:
                raise SpecError(f"{where}: 信号 {name} 的工位或执行元件没有定义", code="dangling_ref", file="cell.yaml")
            addr = signal.address.strip().upper()
            if addr:
                m_addr = _IO_ADDRESS_RE.match(addr)
                if not m_addr:
                    raise SpecError(
                        f"{where}: 信号 {name} 的物理地址 {signal.address!r} 格式不合法（应为 %I/%Q 地址）",
                        code="invalid_io_address",
                        file="cell.yaml",
                    )
                if m_addr.group(1) != signal.dir:
                    raise SpecError(
                        f"{where}: 信号 {name} 方向为 {signal.dir}，不能绑定地址 {signal.address}",
                        code="io_direction_mismatch",
                        file="cell.yaml",
                    )
                if addr in seen_addrs:
                    raise SpecError(
                        f"{where}: 物理地址 {addr} 重复绑定（{seen_addrs[addr]} 与 {name}）",
                        code="duplicate_io_address",
                        file="cell.yaml",
                    )
                seen_addrs[addr] = name
            tag_name = signal.tag_name.strip()
            if tag_name:
                if any(ch in tag_name for ch in ('"', "\n", "\r", ";")):
                    raise SpecError(f"{where}: 信号 {name} 的符号名 {tag_name!r} 含有非法字符", code="invalid_identifier", file="cell.yaml")
                if tag_name in seen_tags:
                    raise SpecError(f"{where}: 符号名 {tag_name} 重复（{seen_tags[tag_name]} 与 {name}）", code="duplicate_io_tag", file="cell.yaml")
                seen_tags[tag_name] = name
            io_type = signal.data_type.strip()
            if io_type and (not addr or io_type not in _IO_DATA_TYPES):
                raise SpecError(
                    f"{where}: 信号 {name} 的点位数据类型 {signal.data_type!r} 不合法（需先有地址，类型为 Bool/Int/Word/Real 等）",
                    code="invalid_io_data_type",
                    file="cell.yaml",
                )
            if signal.dir == "Q":
                if len(self.stations) > 1 and not signal.owner_station:
                    raise SpecError(f"{where}: 多工站输出 {name} 必须指定 owner_station", code="missing_owner", file="cell.yaml")
                if signal.owner_station and signal.owner_station not in self.stations:
                    raise SpecError(f"{where}: 输出 {name} 的写入工站不存在", code="dangling_ref", file="cell.yaml", station=signal.owner_station)
        for s_field, s_type in {**cell.safety_inputs, **cell.safety_outputs}.items():
            check_identifier(s_field, f"{where} 安全接口 {s_field}", file="cell.yaml")
            if s_type not in SCL_TYPES:
                raise SpecError(f"{where}: 安全接口 {s_field} 的类型 {s_type} 不支持", code="unsupported_type", file="cell.yaml")
        for em_sid, clients in cell.allocations.items():
            if em_sid not in self.stations:
                raise SpecError(f"{where}: 共享分配工站 {em_sid} 不存在", code="dangling_ref", file="cell.yaml")
            for client_sid in clients:
                if client_sid not in self.stations:
                    raise SpecError(f"{where}: 共享分配请求方 {client_sid} 不存在", code="dangling_ref", file="cell.yaml")
        for field, status in cell.host.status.items():
            check_identifier(field, f"{where} 上位机状态 {field}", file="cell.yaml")
            if status.type not in SCL_TYPES:
                raise SpecError(f"{where}: 上位机状态 {field} 的类型 {status.type} 不支持", code="unsupported_type", file="cell.yaml")
            if status.owner_station and status.owner_station not in self.stations:
                raise SpecError(f"{where}: 上位机状态 {field} 的归属工站 {status.owner_station} 不存在", code="dangling_ref", file="cell.yaml", station=status.owner_station)
        seen_unit_em: set[tuple[str, int]] = set()
        for station in self.stations.values():
            sfile = self.station_files[station.station]
            if station.number not in cell.stations:
                raise SpecError(f"{station.station}: number {station.number} 不在 cell.yaml 的工位表里", code="dangling_station_number", file=sfile, station=station.station)
            if station.unit.strip():
                check_identifier(station.unit.strip(), f"{station.station} 所属单元 {station.unit}", file=sfile, station=station.station)
            if station.em_index is not None:
                if not (0 <= station.em_index <= 99):
                    raise SpecError(f"{station.station}: em_index 必须在 0 到 99 之间", code="invalid_em_index", file=sfile, station=station.station)
                unit_key = station.unit.strip() or station.station
                if (unit_key, station.em_index) in seen_unit_em:
                    raise SpecError(f"{station.station}: 单元 {unit_key} 中 EM 序号 {station.em_index} 重复", code="duplicate_em_index", file=sfile, station=station.station)
                seen_unit_em.add((unit_key, station.em_index))
            step_nums = {s.step for s in station.steps}
            for hook_name in ("reset_step", "start_step", "hold_step", "suspend_step", "complete_step"):
                hook_val = getattr(station, hook_name)
                if hook_val is not None and hook_val not in step_nums:
                    raise SpecError(f"{station.station}: {hook_name}={hook_val} 不是已定义的步骤", code="dangling_ref", file=sfile, station=station.station, step=hook_val)
            seen_port_ids: set[str] = set()
            for port_name, port in station.ports.items():
                check_identifier(port_name, f"{station.station} 端口 {port_name}", file=sfile, station=station.station, port=port_name)
                if port.type not in SCL_TYPES:
                    raise SpecError(f"{station.station}.{port_name}: 不支持的端口类型 {port.type}", code="unsupported_type", file=sfile, station=station.station, port=port_name)
                eff_id = port.id or f"{station.station}.{port_name}"
                if eff_id in seen_port_ids:
                    raise SpecError(f"{station.station}.{port_name}: 端口 id {eff_id} 重复", code="duplicate_port_id", file=sfile, station=station.station, port=port_name)
                seen_port_ids.add(eff_id)
        if len(self.stations) > 1:
            missing_owner_fields = [
                field for field, status in cell.host.status.items()
                if not status.owner_station and not cell.host.owner_station
            ]
            if missing_owner_fields:
                raise SpecError(
                    "cell.yaml: 多工站上位机状态必须指定 host.owner_station",
                    code="missing_host_owner",
                    file="cell.yaml",
                )
        for owner in (cell.host.owner_station, cell.host.step_station):
            if owner and owner not in self.stations:
                raise SpecError(f"cell.yaml: 汇总工站 {owner} 不存在", code="dangling_ref", file="cell.yaml", station=owner)
        linked_inputs: set[str] = set()
        for link_id, link in cell.links.items():
            check_identifier(link_id, f"cell.yaml 关系 {link_id}", file="cell.yaml", link_id=link_id)
            endpoints: list[PortSpec] = []
            for endpoint, direction in ((link.source, "out"), (link.target, "in")):
                parts = endpoint.split(".")
                if len(parts) != 2 or parts[0] not in self.stations:
                    raise SpecError(
                        f"关系 {link_id}: 端点 {endpoint} 不存在",
                        code="dangling_ref",
                        file="cell.yaml",
                        station=parts[0] if parts else "",
                        port=parts[1] if len(parts) == 2 else endpoint,
                        link_id=link_id,
                    )
                port = self.stations[parts[0]].ports.get(parts[1])
                if port is None:
                    raise SpecError(
                        f"关系 {link_id}: 端点 {endpoint} 不存在",
                        code="dangling_ref",
                        file="cell.yaml",
                        station=parts[0],
                        port=parts[1],
                        link_id=link_id,
                    )
                if port.direction != direction:
                    raise SpecError(
                        f"关系 {link_id}: {endpoint} 必须是 {direction} 端口",
                        code="invalid_port_direction",
                        file="cell.yaml",
                        station=parts[0],
                        port=parts[1],
                        link_id=link_id,
                    )
                endpoints.append(port)
            src_sid, src_port = link.source.split(".")
            tgt_sid, tgt_port = link.target.split(".")
            if endpoints[0].type != endpoints[1].type:
                raise SpecError(
                    f"关系 {link_id}: {link.source} 与 {link.target} 类型不一致",
                    code="port_type_mismatch",
                    file="cell.yaml",
                    station=tgt_sid,
                    port=tgt_port,
                    link_id=link_id,
                )
            if src_sid == tgt_sid:
                raise SpecError(
                    f"关系 {link_id}: 站间关系不能连接同一工站",
                    code="self_link",
                    file="cell.yaml",
                    station=src_sid,
                    port=src_port,
                    link_id=link_id,
                )
            if link.target in linked_inputs:
                raise SpecError(
                    f"关系 {link_id}: {link.target} 已有写入方",
                    code="multi_writer",
                    file="cell.yaml",
                    station=tgt_sid,
                    port=tgt_port,
                    link_id=link_id,
                )
            linked_inputs.add(link.target)
        for station in self.stations.values():
            sfile = self.station_files[station.station]
            for name, port in station.ports.items():
                if station.reserved and f"{station.station}.{name}" in linked_inputs:
                    raise SpecError(f"{station.station} 是预留位置，接入调度前需先确认启用")
                if not station.reserved and port.direction == "in" and f"{station.station}.{name}" not in linked_inputs:
                    raise SpecError(
                        f"{station.station}.{name}: 输入端口没有提供者",
                        code="unlinked_port",
                        file=sfile,
                        station=station.station,
                        port=name,
                    )
        for handshake_id, handshake in cell.handshakes.items():
            check_identifier(handshake_id, f"cell.yaml 握手 {handshake_id}", file="cell.yaml", link_id=handshake_id)
            request = cell.links.get(handshake.request)
            ack = cell.links.get(handshake.ack)
            if not request or not ack or request.role != "request" or ack.role != "ack":
                raise SpecError(
                    f"握手 {handshake_id}: 请求与回执关系必须分别定义",
                    code="handshake_invalid",
                    file="cell.yaml",
                    link_id=handshake.request if not request else handshake.ack,
                )
            if request.source.split(".")[0] != ack.target.split(".")[0] or request.target.split(".")[0] != ack.source.split(".")[0]:
                raise SpecError(
                    f"握手 {handshake_id}: 请求与回执工站方向不匹配",
                    code="handshake_invalid",
                    file="cell.yaml",
                    link_id=handshake.request,
                )
            for link in (request, ack):
                sid, port_name = link.source.split(".")
                if self.stations[sid].ports[port_name].type != "Bool":
                    raise SpecError(
                        f"握手 {handshake_id}: 请求与回执端口必须为 Bool",
                        code="port_type_mismatch",
                        file=self.station_files[sid],
                        station=sid,
                        port=port_name,
                        link_id=link.id or "",
                    )

    def _check_multi_writers(self) -> None:
        """Detect @DB.Member and Q-signal multi-writer conflicts across stations/devices."""
        db_writers: dict[str, tuple[str, str, str]] = {}
        db_types: dict[str, tuple[str, str]] = {}
        q_writers: dict[str, tuple[str, str]] = {}
        for sid, devices in sorted(self.plans.items()):
            sfile = self.station_files[sid]
            for dev in devices.values():
                if dev.name == "Req":
                    continue
                for binds in dev.io:
                    for pin, ref in binds.items():
                        is_out = pin in dev.driver.pins_out
                        pin_spec = dev.driver.pins_out[pin] if is_out else dev.driver.pins_in[pin]
                        if ref.startswith("@"):
                            key = ref[1:]
                            prev_type = db_types.get(key)
                            if prev_type is not None and prev_type[0] != pin_spec.type:
                                raise SpecError(
                                    f"{sid}: {ref} 类型冲突（{prev_type[1]} 为 {prev_type[0]}，{dev.name}.{pin} 为 {pin_spec.type}）",
                                    code="type_mismatch",
                                    file=sfile,
                                    station=sid,
                                    port=ref,
                                )
                            db_types[key] = (pin_spec.type, f"{sid}.{dev.name}.{pin}")
                            if is_out:
                                prev = db_writers.get(key)
                                if prev is not None:
                                    raise SpecError(
                                        f"{sid}: {ref} 存在多写入冲突（已被 {prev[0]}.{prev[1]} 写入，不能再由 {sid}.{dev.name}.{pin} 写入）",
                                        code="multi_writer",
                                        file=sfile,
                                        station=sid,
                                        port=ref,
                                    )
                                db_writers[key] = (sid, f"{dev.name}.{pin}", sfile)
                        elif is_out and pin_spec.type in SCL_TYPES:
                            sig = self.cell.signals.get(ref)
                            if sig is not None and sig.dir == "Q":
                                owner = sig.owner_station or next(iter(sorted(self.stations)))
                                if sid != owner:
                                    raise SpecError(
                                        f"{sid}: 驱动输出 {ref} 的写入方是 {owner}",
                                        code="illegal_write",
                                        file=sfile,
                                        station=sid,
                                    )
                                prev_q = q_writers.get(ref)
                                if prev_q is not None:
                                    raise SpecError(
                                        f"{sid}: 输出信号 {ref} 存在多写入冲突（已被 {prev_q[0]}.{prev_q[1]} 驱动）",
                                        code="multi_writer",
                                        file=sfile,
                                        station=sid,
                                    )
                                q_writers[ref] = (sid, f"{dev.name}.{pin}")

    def _check_statements_semantics(
        self,
        stmts: tuple[Statement, ...],
        st: Station,
        devices: dict[str, DevUse],
        *,
        file: str,
        step_no: int | None,
    ) -> None:
        sid = st.station
        for s in stmts:
            if s.call is not None:
                device_name, _, action_name = s.call.partition(".")
                device = devices.get(device_name)
                if device is None or not action_name:
                    raise SpecError(f"{sid}: 没有设备 {device_name}", code="dangling_ref", file=file, station=sid, step=step_no)
                action = device.driver.actions.get(action_name)
                if action is None:
                    raise SpecError(f"{sid}: 设备 {device_name} 没有动作 {action_name}", code="dangling_ref", file=file, station=sid, step=step_no)
                if len(s.args) != len(action.params):
                    raise SpecError(
                        f"{sid}: {s.call} 需要 {len(action.params)} 个参数，给了 {len(s.args)} 个",
                        code="invalid_call_args",
                        file=file,
                        station=sid,
                        step=step_no,
                    )
                if s.index is not None:
                    if not device.is_array:
                        raise SpecError(f"{sid}: {device_name} 不是数组设备，不能带 index", code="invalid_ref", file=file, station=sid, step=step_no)
                    idx_t = _infer_value_type(s.index, self, st, devices, file=file, step_no=step_no)
                    if idx_t not in _INT_TYPES:
                        raise SpecError(f"{sid}: {s.call} 的 index 必须是整数，实际为 {idx_t}", code="type_mismatch", file=file, station=sid, step=step_no)
                elif device.is_array:
                    raise SpecError(f"{sid}: {device_name} 是数组设备，调用 {action_name} 时必须给 index", code="invalid_ref", file=file, station=sid, step=step_no)
                arg_types = {pname: _infer_value_type(arg, self, st, devices, file=file, step_no=step_no) for pname, arg in zip(action.params, s.args)}
                for pin, raw_val in action.cmd.items():
                    if isinstance(raw_val, str) and raw_val.startswith("{") and raw_val.endswith("}") and raw_val[1:-1] in arg_types:
                        expected_t = device.driver.pins_in[pin].type
                        actual_t = arg_types[raw_val[1:-1]]
                        if not _type_compatible(expected_t, actual_t):
                            raise SpecError(
                                f"{sid}: {s.call} 参数 {raw_val[1:-1]} 类型为 {actual_t}，引脚 {pin} 需要 {expected_t}",
                                code="type_mismatch",
                                file=file,
                                station=sid,
                                step=step_no,
                            )
                    elif isinstance(raw_val, str) and "{" in raw_val:
                        raise SpecError(f"{sid}: {s.call} 的占位符只能单独占一个值", code="invalid_action", file=file, station=sid, step=step_no)
            elif s.set is not None:
                try:
                    lhs_node = expr.parse(str(s.set))
                except expr.ExprError as exc:
                    raise SpecError(f"{sid}: {exc}", code="expr_syntax", file=file, station=sid, step=step_no) from None
                if lhs_node[0] != "ref":
                    raise SpecError(f"{sid}: 赋值左边必须是变量或输出信号：{s.set}", code="illegal_write", file=file, station=sid, step=step_no)
                lhs_t = _infer_expr_type(lhs_node, self, st, devices, file=file, step_no=step_no, write=True)
                if s.value is None:
                    raise SpecError(f"{sid}: 赋值 {s.set} 缺少 value", code="invalid_statement", file=file, station=sid, step=step_no)
                rhs_t = _infer_value_type(s.value, self, st, devices, file=file, step_no=step_no)
                if not _type_compatible(lhs_t, rhs_t):
                    port_name = lhs_node[3] if lhs_node[1] == "Port" and lhs_node[3] else ""
                    raise SpecError(
                        f"{sid}: 赋值类型不匹配，{s.set} 为 {lhs_t}，不能写入 {rhs_t}",
                        code="type_mismatch",
                        file=file,
                        station=sid,
                        step=step_no,
                        port=port_name,
                    )
            elif s.if_ is not None:
                cond_t = _infer_value_type(s.if_, self, st, devices, file=file, step_no=step_no)
                if cond_t != "Bool":
                    raise SpecError(f"{sid}: if 条件必须是 Bool，实际为 {cond_t}", code="type_mismatch", file=file, station=sid, step=step_no)
                self._check_statements_semantics(s.do, st, devices, file=file, step_no=step_no)
            else:
                raise SpecError(f"{sid}: 语句必须是 set、call 或 if", code="invalid_statement", file=file, station=sid, step=step_no)

    def _check_alarm_ref(self, ref: AlarmRef, st: Station, devices: dict[str, DevUse], *, file: str, step_no: int | None, where: str) -> None:
        sid = st.station
        component = self.cell.components.get(ref.component)
        problem = self.cell.problems.get(ref.problem)
        if component is None or problem is None:
            raise SpecError(
                f"{sid}: {where} 的报警 {ref.component}/{ref.problem} 没有在 cell.yaml 里定义",
                code="dangling_ref",
                file=file,
                station=sid,
                step=step_no,
            )
        if ref.device.strip():
            dev_base = ref.device.split("[", 1)[0].strip()
            if dev_base not in devices:
                raise SpecError(
                    f"{sid}: {where} 的报警引用了不存在的设备 {ref.device!r}",
                    code="dangling_ref",
                    file=file,
                    station=sid,
                    step=step_no,
                )
        if ref.station == "":
            if component.station == "dock":
                raise SpecError(
                    f"{sid}: {where}: 执行元件 {ref.component} 属于工具休息工位，报警时必须用 station 给出工位",
                    code="missing_alarm_station",
                    file=file,
                    station=sid,
                    step=step_no,
                )
        else:
            st_t = _infer_value_type(ref.station, self, st, devices, file=file, step_no=step_no)
            if st_t not in _INT_TYPES:
                raise SpecError(f"{sid}: {where} 报警 station 必须是整数，实际为 {st_t}", code="type_mismatch", file=file, station=sid, step=step_no)
        if ref.extra is not None:
            ex_t = _infer_value_type(ref.extra, self, st, devices, file=file, step_no=step_no)
            if ex_t not in _INT_TYPES:
                raise SpecError(f"{sid}: {where} 报警 extra 必须是整数，实际为 {ex_t}", code="type_mismatch", file=file, station=sid, step=step_no)

    def _check_handlers_semantics(
        self,
        handlers: tuple[Handler, ...],
        st: Station,
        devices: dict[str, DevUse],
        *,
        file: str,
        step_no: int | None,
        where: str,
    ) -> None:
        sid = st.station
        for number, h in enumerate(handlers):
            if not (h.do or h.alarm is not None or h.goto is not None or h.call is not None):
                raise SpecError(f"{sid}: {where} 的第 {number + 1} 个 on 处理器没有动作", code="empty_handler", file=file, station=sid, step=step_no)
            cond_t = _infer_value_type(h.if_, self, st, devices, file=file, step_no=step_no)
            if cond_t != "Bool":
                raise SpecError(f"{sid}: {where} 的条件必须是 Bool，实际为 {cond_t}", code="type_mismatch", file=file, station=sid, step=step_no)
            self._check_statements_semantics(h.do, st, devices, file=file, step_no=step_no)
            if h.alarm is not None:
                self._check_alarm_ref(h.alarm, st, devices, file=file, step_no=step_no, where=where)
                if h.alarm.reaction is not None and (h.goto is not None or h.call is not None):
                    raise SpecError(
                        f"{sid}: {where} 的报警已经用 goto 或 call 指定了去向，由步序自己处理，不能再写 reaction",
                        code="reaction_with_target", file=file, station=sid, step=step_no,
                    )

    def _check_stations_semantics(self) -> None:
        for sid, st in sorted(self.stations.items()):
            sfile = self.station_files[sid]
            devices = self.plans[sid]
            for name in st.vars:
                check_identifier(name, f"{sid} 变量 {name}", file=sfile, station=sid)
            overlap = set(st.vars) & (set(devices) | RESERVED)
            if overlap:
                raise SpecError(f"{sid}: 变量名与设备名或保留名冲突: {sorted(overlap)}", code="name_conflict", file=sfile, station=sid)
            bad = {name: typ for name, typ in st.vars.items() if typ not in SCL_TYPES}
            if bad:
                raise SpecError(f"{sid}: 变量类型不支持: {bad}", code="unsupported_type", file=sfile, station=sid)
            for dev in devices.values():
                if dev.name == "Req":
                    continue
                for pin, ps in dev.driver.pins_in.items():
                    if ps.kind == "param":
                        if pin in dev.spec.params:
                            pt = _infer_value_type(dev.spec.params[pin], self, st, devices, file=sfile, step_no=None)
                            if not _type_compatible(ps.type, pt):
                                raise SpecError(
                                    f"{sid}: 设备 {dev.name} 参数 {pin} 类型为 {pt}，需要 {ps.type}",
                                    code="type_mismatch",
                                    file=sfile,
                                    station=sid,
                                )
                        elif ps.init is None:
                            raise SpecError(f"{sid}: 设备 {dev.name} 必须给出参数 {pin}", code="missing_param", file=sfile, station=sid)
            if st.tool is not None:
                signal = self.cell.signals.get(st.tool.signal)
                if signal is None or signal.dir != "Q":
                    raise SpecError(f"{sid}: tool.signal {st.tool.signal} 必须是已定义的输出信号", code="dangling_ref", file=sfile, station=sid)
                dev_outs = {
                    binds[pin]
                    for dev in devices.values() if dev.name != "Req"
                    for pin, ps in dev.driver.pins_out.items() if ps.kind == "io"
                    for binds in dev.io if pin in binds
                }
                if st.tool.signal in dev_outs:
                    raise SpecError(f"{sid}: tool.signal {st.tool.signal} 已经由驱动块驱动，不能再当扳机信号", code="multi_writer", file=sfile, station=sid)
                if not any(s.tool_on for s in st.steps):
                    raise SpecError(f"{sid}: 配了 tool，但没有任何步骤标记 tool_on", code="unused_tool", file=sfile, station=sid)
                if st.tool.allow:
                    allow_t = _infer_value_type(st.tool.allow, self, st, devices, file=sfile, step_no=None)
                    if allow_t != "Bool":
                        raise SpecError(f"{sid}: tool.allow 必须是 Bool，实际为 {allow_t}", code="type_mismatch", file=sfile, station=sid)
            for name in (st.task_var, st.request_var):
                if name is not None and name not in st.vars:
                    raise SpecError(f"{sid}: {name} 必须是本工站定义的变量", code="dangling_ref", file=sfile, station=sid)
            self._check_handlers_semantics(st.guards, st, devices, file=sfile, step_no=None, where="常驻监视")
            for step in st.steps:
                label = f"步骤 {step.step} {step.name}".rstrip()
                self._check_statements_semantics(step.do, st, devices, file=sfile, step_no=step.step)
                self._check_handlers_semantics(step.when, st, devices, file=sfile, step_no=step.step, where=label)
                if step.call is None:
                    if step.after is not None and step.wait is not None:
                        raise SpecError(f"{sid}: {label} 的 after 和 wait 不能同时写", code="invalid_step", file=sfile, station=sid, step=step.step)
                    if (step.timeout_ms is None) != (step.on_timeout is None):
                        raise SpecError(f"{sid}: {label} 的 timeout_ms 和 on_timeout 必须成对出现", code="invalid_step", file=sfile, station=sid, step=step.step)
                    if step.wait is not None:
                        wt = _infer_value_type(step.wait, self, st, devices, file=sfile, step_no=step.step)
                        if wt != "Bool":
                            raise SpecError(f"{sid}: {label} 的 wait 条件必须是 Bool，实际为 {wt}", code="type_mismatch", file=sfile, station=sid, step=step.step)
                    if step.after is not None:
                        at = _infer_value_type(step.after, self, st, devices, file=sfile, step_no=step.step)
                        if at != "Time":
                            raise SpecError(f"{sid}: {label} 的 after 必须是 Time，实际为 {at}", code="type_mismatch", file=sfile, station=sid, step=step.step)
                    if step.stable is not None:
                        stb_t = _infer_value_type(step.stable, self, st, devices, file=sfile, step_no=step.step)
                        if stb_t != "Time":
                            raise SpecError(f"{sid}: {label} 的 stable 必须是 Time，实际为 {stb_t}", code="type_mismatch", file=sfile, station=sid, step=step.step)
                    if step.on_timeout is not None:
                        self._check_alarm_ref(step.on_timeout.alarm, st, devices, file=sfile, step_no=step.step, where=label)
                        if step.on_timeout.alarm.reaction is not None and step.on_timeout.goto is not None:
                            raise SpecError(
                                f"{sid}: {label} 的超时报警已经用 goto 指定了去向，由步序自己处理，不能再写 reaction",
                                code="reaction_with_target", file=sfile, station=sid, step=step.step,
                            )
                self._check_statements_semantics(step.then, st, devices, file=sfile, step_no=step.step)

        # Validate host.status expressions against their effective owner station
        default_owner = self.cell.host.owner_station or next(iter(sorted(self.stations)))
        for field, status in self.cell.host.status.items():
            owner = status.owner_station or default_owner
            st = self.stations[owner]
            val_t = _infer_value_type(status.value, self, st, self.plans[owner], file="cell.yaml", step_no=None)
            if not _type_compatible(status.type, val_t):
                raise SpecError(
                    f"cell.yaml: 上位机状态 {field} 声明为 {status.type}，表达式 {status.value} 类型为 {val_t}",
                    code="type_mismatch",
                    file="cell.yaml",
                    station=owner,
                )

    def _check_handshakes_behavior(self) -> None:
        """Verify 4-phase handshake invariants statically across do, then, when, and guards."""
        for hs_id, hs in self.cell.handshakes.items():
            req_link = self.cell.links[hs.request]
            ack_link = self.cell.links[hs.ack]
            for link in (req_link, ack_link):
                sid, port_name = link.source.split(".")
                writes = _all_station_port_writes(self.stations[sid], port_name)
                if writes != {True, False}:
                    raise SpecError(
                        f"握手 {hs_id}: {link.source} 必须有置位与复位动作",
                        code="handshake_violation",
                        file=self.station_files[sid],
                        station=sid,
                        port=port_name,
                        link_id=link.id or "",
                    )
            init_sid, req_port = req_link.source.split(".")
            resp_sid, req_in_port = req_link.target.split(".")
            resp_ack_sid, ack_port = ack_link.source.split(".")
            init_ack_sid, ack_in_port = ack_link.target.split(".")
            assert init_sid == init_ack_sid and resp_sid == resp_ack_sid

            self._verify_initiator_handshake(
                hs_id, hs, self.stations[init_sid], req_port, ack_in_port, req_link.id or hs.request,
            )
            self._verify_responder_handshake(
                hs_id, hs, self.stations[resp_sid], req_in_port, ack_port, ack_link.id or hs.ack,
            )

    def _verify_initiator_handshake(
        self,
        hs_id: str,
        hs: HandshakeSpec,
        st: Station,
        req_port: str,
        ack_in_port: str,
        link_id: str,
    ) -> None:
        sfile = self.station_files[st.station]
        steps = {s.step: s for s in st.steps}

        def fail(msg: str, step_no: int | None) -> None:
            raise SpecError(
                f"握手 {hs_id} ({st.station}): {msg}",
                code="handshake_violation",
                file=sfile,
                station=st.station,
                step=step_no,
                port=req_port,
                link_id=link_id,
            )

        # Check guards first
        for g in st.guards:
            pol = _port_polarities(expr.parse(g.if_))
            for kind, val in _statement_port_events(g.do, req_port):
                if kind == "write" and val is False and g.alarm is None and pol.get(ack_in_port) != "high":
                    fail(f"常驻监视在未确认 Port.{ack_in_port} 时复位了 Port.{req_port}（违反 request_hold={hs.request_hold}）", None)
                if kind == "write" and val is True and pol.get(ack_in_port) != "low":
                    fail(f"常驻监视在未确认 NOT Port.{ack_in_port} 时置位了 Port.{req_port}（违反 next_accept={hs.next_accept}）", None)

        def apply_stmts(phase: str, stmts: tuple[Statement, ...], step_no: int) -> str:
            target = f"Port.{req_port}"
            for s in stmts:
                if s.set == target:
                    val: bool | None = None
                    if isinstance(s.value, bool):
                        val = s.value
                    elif isinstance(s.value, str) and s.value.strip().upper() in {"TRUE", "FALSE"}:
                        val = s.value.strip().upper() == "TRUE"
                    if val is True:
                        if phase == "req_reset":
                            fail(f"步骤 {step_no} 在未等待 NOT Port.{ack_in_port} 的情况下再次置位 Port.{req_port}（违反 next_accept={hs.next_accept}）", step_no)
                        if phase in {"req_high", "ack_seen"}:
                            fail(f"步骤 {step_no} 在上次请求未复位前重复置位 Port.{req_port}（违反 request_reset={hs.request_reset}）", step_no)
                        phase = "req_high"
                    elif val is False:
                        if phase == "req_high":
                            fail(f"步骤 {step_no} 在未等待 Port.{ack_in_port} 前复位了 Port.{req_port}（违反 request_hold={hs.request_hold}）", step_no)
                        if phase == "ack_seen":
                            phase = "req_reset"
                elif s.if_ is not None:
                    pol = _port_polarities(expr.parse(s.if_))
                    sub_phase = phase
                    if pol.get(ack_in_port) == "high" and sub_phase == "req_high":
                        sub_phase = "ack_seen"
                    elif pol.get(ack_in_port) == "low" and sub_phase == "req_reset":
                        sub_phase = "idle"
                    phase = apply_stmts(sub_phase, s.do, step_no)
            return phase

        def apply_cond(phase: str, cond: str | None) -> str:
            if not cond:
                return phase
            pol = _port_polarities(expr.parse(cond)).get(ack_in_port)
            if pol == "high" and phase == "req_high":
                return "ack_seen"
            if pol == "low" and phase == "req_reset":
                return "idle"
            return phase

        visited: set[tuple[int, str, tuple[int, ...]]] = set()
        queue: deque[tuple[int, str, tuple[int, ...]]] = deque([(st.initial_step, "idle", ())])
        while queue:
            step_no, phase, stack = queue.popleft()
            state = (step_no, phase, stack)
            if state in visited:
                continue
            visited.add(state)
            step = steps[step_no]
            after_do = apply_stmts(phase, step.do, step_no)

            if step.call is not None:
                if len(stack) < 4:
                    queue.append((st.sequences[step.call], after_do, (*stack, step.next)))
                continue

            for h in step.when:
                if h.alarm is not None and h.goto is None and h.call is None:
                    continue
                h_phase = apply_cond(after_do, h.if_)
                h_phase = apply_stmts(h_phase, h.do, step_no)
                if h.call is not None:
                    ret = h.return_ if h.return_ is not None else step.next
                    if ret is not None and len(stack) < 4:
                        queue.append((st.sequences[h.call], h_phase, (*stack, ret)))
                elif h.goto is not None:
                    if h.goto == st.initial_step and h_phase in {"req_high", "ack_seen"}:
                        fail(f"步骤 {step_no} 返回初始步时 Port.{req_port} 仍未复位（违反 request_reset={hs.request_reset}）", step_no)
                    queue.append((h.goto, h_phase, stack))

            if step.next is not None or step.return_:
                w_phase = apply_cond(after_do, step.wait)
                t_phase = apply_stmts(w_phase, step.then, step_no)
                if step.return_:
                    if stack:
                        queue.append((stack[-1], t_phase, stack[:-1]))
                else:
                    if step.next == st.initial_step and t_phase in {"req_high", "ack_seen"}:
                        fail(f"步骤 {step_no} 返回初始步时 Port.{req_port} 仍未复位（违反 request_reset={hs.request_reset}）", step_no)
                    queue.append((step.next, t_phase, stack))

    def _verify_responder_handshake(
        self,
        hs_id: str,
        hs: HandshakeSpec,
        st: Station,
        req_in_port: str,
        ack_port: str,
        link_id: str,
    ) -> None:
        sfile = self.station_files[st.station]
        steps = {s.step: s for s in st.steps}

        def fail(msg: str, step_no: int | None) -> None:
            raise SpecError(
                f"握手 {hs_id} ({st.station}): {msg}",
                code="handshake_violation",
                file=sfile,
                station=st.station,
                step=step_no,
                port=ack_port,
                link_id=link_id,
            )

        for g in st.guards:
            pol = _port_polarities(expr.parse(g.if_))
            for kind, val in _statement_port_events(g.do, ack_port):
                if kind == "write" and val is False and g.alarm is None and pol.get(req_in_port) != "low":
                    fail(f"常驻监视在未确认 NOT Port.{req_in_port} 时复位了 Port.{ack_port}（违反 ack_reset={hs.ack_reset}）", None)
                if kind == "write" and val is True and pol.get(req_in_port) != "high":
                    fail(f"常驻监视在未收到 Port.{req_in_port} 时置位了 Port.{ack_port}", None)

        def apply_stmts(phase: str, stmts: tuple[Statement, ...], step_no: int) -> str:
            target = f"Port.{ack_port}"
            for s in stmts:
                if s.set == target:
                    val: bool | None = None
                    if isinstance(s.value, bool):
                        val = s.value
                    elif isinstance(s.value, str) and s.value.strip().upper() in {"TRUE", "FALSE"}:
                        val = s.value.strip().upper() == "TRUE"
                    if val is True:
                        if phase == "idle":
                            fail(f"步骤 {step_no} 在未收到 Port.{req_in_port} 时置位了 Port.{ack_port}", step_no)
                        if phase in {"ack_high", "req_low_seen"}:
                            fail(f"步骤 {step_no} 在未复位回执前重复置位 Port.{ack_port}", step_no)
                        phase = "ack_high"
                    elif val is False:
                        if phase == "ack_high":
                            fail(f"步骤 {step_no} 在未等待 NOT Port.{req_in_port} 时复位了 Port.{ack_port}（违反 ack_reset={hs.ack_reset}）", step_no)
                        if phase == "req_low_seen":
                            phase = "idle"
                elif s.if_ is not None:
                    pol = _port_polarities(expr.parse(s.if_))
                    sub_phase = phase
                    if pol.get(req_in_port) == "high" and sub_phase == "idle":
                        sub_phase = "req_seen"
                    elif pol.get(req_in_port) == "low" and sub_phase == "ack_high":
                        sub_phase = "req_low_seen"
                    phase = apply_stmts(sub_phase, s.do, step_no)
            return phase

        def apply_cond(phase: str, cond: str | None) -> str:
            if not cond:
                return phase
            pol = _port_polarities(expr.parse(cond)).get(req_in_port)
            if pol == "high" and phase == "idle":
                return "req_seen"
            if pol == "low" and phase == "ack_high":
                return "req_low_seen"
            return phase

        visited: set[tuple[int, str, tuple[int, ...]]] = set()
        queue: deque[tuple[int, str, tuple[int, ...]]] = deque([(st.initial_step, "idle", ())])
        while queue:
            step_no, phase, stack = queue.popleft()
            state = (step_no, phase, stack)
            if state in visited:
                continue
            visited.add(state)
            step = steps[step_no]
            after_do = apply_stmts(phase, step.do, step_no)

            if step.call is not None:
                if len(stack) < 4:
                    queue.append((st.sequences[step.call], after_do, (*stack, step.next)))
                continue

            for h in step.when:
                if h.alarm is not None and h.goto is None and h.call is None:
                    continue
                h_phase = apply_cond(after_do, h.if_)
                h_phase = apply_stmts(h_phase, h.do, step_no)
                if h.call is not None:
                    ret = h.return_ if h.return_ is not None else step.next
                    if ret is not None and len(stack) < 4:
                        queue.append((st.sequences[h.call], h_phase, (*stack, ret)))
                elif h.goto is not None:
                    if h.goto == st.initial_step and h_phase in {"ack_high", "req_low_seen"}:
                        fail(f"步骤 {step_no} 返回初始步时 Port.{ack_port} 仍未复位（违反 ack_reset={hs.ack_reset}）", step_no)
                    queue.append((h.goto, h_phase, stack))

            if step.next is not None or step.return_:
                w_phase = apply_cond(after_do, step.wait)
                t_phase = apply_stmts(w_phase, step.then, step_no)
                if step.return_:
                    if stack:
                        queue.append((stack[-1], t_phase, stack[:-1]))
                else:
                    if step.next == st.initial_step and t_phase in {"ack_high", "req_low_seen"}:
                        fail(f"步骤 {step_no} 返回初始步时 Port.{ack_port} 仍未复位（违反 ack_reset={hs.ack_reset}）", step_no)
                    queue.append((step.next, t_phase, stack))

    def spec_hash(self) -> str:
        """SHA-256 over the workspace YAML files, in a fixed order: same content, same hash."""
        digest = hashlib.sha256()
        rel_paths = ["af-driver-registry.yaml", "cell.yaml", *self.station_rel_paths()]
        for rel in rel_paths:
            digest.update(Path(rel).name.encode("utf-8"))
            digest.update(self.read_bytes(rel))
        return digest.hexdigest()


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
