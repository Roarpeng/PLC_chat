"""Station workspace specification: YAML files -> typed model with reference checks.

工作区是一个目录：``af-driver-registry.yaml``、``cell.yaml``、``stations/*.yaml``。
本模块只回答“内容是否合法、引用是否都对得上”，不生成任何代码。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

NAME_RE = re.compile(r"^[A-Za-z_]\w*$")
SCL_TYPES = {"Bool", "Int", "DInt", "Real", "Time"}
# 这些名字进了 SCL 源文件就是标识符。和保留字重名只有博途才报错，一轮原生编译要一分钟，所以在这里先拦住。
SCL_RESERVED = frozenset(["AT", "ON", "OFF", "AND", "OR", "NOT", "XOR", "MOD", "DIV", "TO", "DOWNTO", "DO", "FOR", "WHILE", "REPEAT", "UNTIL", "IF", "THEN", "ELSE", "ELSIF", "END_IF", "CASE", "OF", "GOTO", "BEGIN", "END", "CONST", "RETAIN", "NON_RETAIN", "STRUCT", "END_STRUCT", "TYPE", "END_TYPE", "ARRAY", "VOID", "POINTER", "ANY", "VARIANT", "REF", "NIL", "BOOL", "BYTE", "WORD", "DWORD", "LWORD", "SINT", "INT", "DINT", "LINT", "USINT", "UINT", "UDINT", "ULINT", "REAL", "LREAL", "TIME", "LTIME", "DATE", "DTL", "TOD", "LTOD", "DT", "LDT", "STRING", "WSTRING", "CHAR", "WCHAR", "TIMER", "COUNTER", "IEC_TIMER", "IEC_COUNTER", "TRUE", "FALSE", "EN", "ENO", "VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP", "VAR_GLOBAL", "VAR_DB", "STATICTEMP", "FUNCTION", "FUNCTION_BLOCK", "ORGANIZATION_BLOCK", "DATA_BLOCK", "END_FUNCTION", "END_FUNCTION_BLOCK", "END_ORGANIZATION_BLOCK", "END_DATA_BLOCK", "RETURN", "EXIT", "CONTINUE", "REGION", "END_REGION"])
RESERVED = frozenset({"Host", "Param", "IO", "Step", "StepState", "Alarm", "Req"})


class SpecError(ValueError):
    """Workspace content is malformed or inconsistent; the message names the file and the reason."""


def check_identifier(name: str, where: str) -> None:
    if not NAME_RE.match(name):
        raise SpecError(f"{where}: 名称 {name} 只能用字母、数字、下划线，并且不以数字开头")
    if name.upper() in SCL_RESERVED:
        raise SpecError(f"{where}: 名称 {name} 和 SCL 的保留字重名，博途会拒绝，请换一个名字")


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
    station: int | Literal["dock"]
    # 字段名用 number 而不是 no：YAML 会把裸写的 no 解析成布尔值
    number: int


class SignalSpec(Strict):
    dir: Literal["I", "Q"]
    type: str = "Bool"
    station: int
    component: str
    label: str = ""


class ParamSpec(Strict):
    type: str
    default: str
    label: str = ""


class StatusSpec(Strict):
    type: str
    value: str
    label: str = ""


class HostSpec(Strict):
    status: dict[str, StatusSpec]


class CellSpec(Strict):
    schema_: Literal["cell/1"] = Field(alias="schema")
    af_version: str
    name: str
    title: str = ""
    profile: dict[str, str] = {}
    stations: dict[int, str]
    components: dict[str, ComponentSpec]
    problems: dict[str, int]
    params: dict[str, ParamSpec] = {}
    signals: dict[str, SignalSpec]
    host: HostSpec


# ---------------------------------------------------------------- station

class DeviceSpec(Strict):
    driver: str
    label: str = ""
    count: int | None = None
    io: dict[str, str] | list[dict[str, str]] = {}
    params: dict[str, bool | int | float | str] = {}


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


class Step(Strict):
    step: int
    name: str = ""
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


class Station(Strict):
    schema_: Literal["station/1"] = Field(alias="schema")
    station: str
    number: int
    name: str = ""
    devices: dict[str, DeviceSpec] = {}
    vars: dict[str, str] = {}
    guards: tuple[Handler, ...] = ()
    steps: tuple[Step, ...]
    sequences: dict[str, int] = {}
    initial_step: int = 0
    fault_step: int = 999
    tool: ToolSpec | None = None
    task_var: str | None = None
    request_var: str | None = None


# ---------------------------------------------------------------- loading

def _check_keys(node: Any, where: str, path: Path) -> None:
    """YAML 1.1 reads bare on, off, yes, no as booleans, which silently turns them into non-string keys."""
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, bool) or not isinstance(key, (str, int)):
                raise SpecError(
                    f"{path.name}: {where} 里有一个键 {key!r}。YAML 会把裸写的 on、off、yes、no 当成布尔值，请换一个名字或加引号"
                )
            _check_keys(value, f"{where}.{key}" if where else str(key), path)
    elif isinstance(node, list):
        for number, item in enumerate(node):
            _check_keys(item, f"{where}[{number}]", path)


def _load_yaml(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise SpecError(f"读不到文件 {path}: {exc}") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SpecError(f"{path.name} 不是合法的 YAML: {exc}") from None
    if not isinstance(data, dict):
        raise SpecError(f"{path.name} 的顶层必须是一个映射")
    _check_keys(data, "", path)
    return data


def _model(model: type[BaseModel], data: dict[str, Any], path: Path) -> Any:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or '<根>'}: {err['msg']}" for err in exc.errors()
        )
        raise SpecError(f"{path.name}: {detail}") from None


@dataclass(frozen=True)
class DevUse:
    """A device declaration resolved against its driver: ``io`` holds one binding map per instance."""

    name: str
    spec: DeviceSpec
    driver: DriverSpec
    count: int | None
    io: tuple[dict[str, str], ...]

    @property
    def is_array(self) -> bool:
        return self.count is not None


class Workspace:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.drivers_dir = Path(__file__).resolve().parent / "drivers"
        registry_path = self.root / "af-driver-registry.yaml"
        self.registry: RegistrySpec = _model(RegistrySpec, _load_yaml(registry_path), registry_path)
        self.by_block = self._check_registry()
        cell_path = self.root / "cell.yaml"
        self.cell: CellSpec = _model(CellSpec, _load_yaml(cell_path), cell_path)
        self.stations: dict[str, Station] = {}
        station_dir = self.root / "stations"
        if not station_dir.is_dir():
            raise SpecError("工作区缺少 stations 目录")
        for path in sorted(station_dir.glob("*.yaml")):
            station = _model(Station, _load_yaml(path), path)
            if station.station in self.stations:
                raise SpecError(f"{path.name}: 工站 {station.station} 重复")
            self.stations[station.station] = station
        if not self.stations:
            raise SpecError("stations 目录下没有工站文件")
        self._check_cell()

    def _check_registry(self) -> dict[str, DriverSpec]:
        by_block: dict[str, DriverSpec] = {}
        for key, driver in self.registry.drivers.items():
            where = f"af-driver-registry.yaml 驱动 {key}"
            check_identifier(key, where)
            check_identifier(driver.block, where)
            if driver.archetype not in self.registry.archetypes:
                raise SpecError(f"{where}: 范式 {driver.archetype} 不在列表里")
            if not (self.drivers_dir / driver.source).is_file():
                raise SpecError(f"{where}: 找不到驱动源文件 {driver.source}")
            cmd_pins = {pin for pin, ps in driver.pins_in.items() if ps.kind == "cmd"}
            for name, action in driver.actions.items():
                check_identifier(name, f"{where} 的动作")
                if not action.cmd:
                    raise SpecError(f"{where}: 动作 {name} 名称非法或没有命令")
                if set(action.cmd) - cmd_pins or set(action.oneshot) - set(action.cmd):
                    raise SpecError(f"{where}: 动作 {name} 引用了不是命令引脚的引脚")
                for value in action.cmd.values():
                    for holder in re.findall(r"\{(\w+)\}", str(value)):
                        if holder not in action.params:
                            raise SpecError(f"{where}: 动作 {name} 的占位符 {{{holder}}} 没有对应的参数")
            for alias, pin in driver.status.items():
                if pin.partition(".")[0] not in driver.pins_out:
                    raise SpecError(f"{where}: 状态 {alias} 指向不存在的输出引脚 {pin}")
            if driver.home_action is not None and driver.home_action not in driver.actions:
                raise SpecError(f"{where}: home_action {driver.home_action} 不是已定义的动作")
            if driver.block in by_block:
                raise SpecError(f"{where}: 块 {driver.block} 被重复定义")
            by_block[driver.block] = driver
        return by_block

    def _check_cell(self) -> None:
        cell, where = self.cell, "cell.yaml"
        check_identifier(cell.name, where)
        for name, param in cell.params.items():
            check_identifier(name, f"{where} 参数 {name}")
            if param.type not in SCL_TYPES:
                raise SpecError(f"{where}: 参数 {name} 的类型 {param.type} 不支持")
        seen: set[tuple[int, int]] = set()
        for name, component in cell.components.items():
            if (component.station != "dock" and component.station not in cell.stations) or component.number < 1:
                raise SpecError(f"{where}: 执行元件 {name} 的工位或元件号不合法")
            if component.station != "dock":
                key = (int(component.station), component.number)
                if key in seen:
                    raise SpecError(f"{where}: 工位 {key[0]} 里元件号 {key[1]} 重复")
                seen.add(key)
        numbers = [n for n in cell.problems.values()]
        if any(n < 1 for n in numbers) or len(set(numbers)) != len(numbers):
            raise SpecError(f"{where}: 问题号必须是互不相同的正整数")
        for name, signal in cell.signals.items():
            check_identifier(name, f"{where} 信号 {name}")
            if signal.type not in SCL_TYPES:
                raise SpecError(f"{where}: 信号 {name} 的类型 {signal.type} 不支持")
            if signal.station not in cell.stations or signal.component not in cell.components:
                raise SpecError(f"{where}: 信号 {name} 的工位或执行元件没有定义")
        for field, status in cell.host.status.items():
            check_identifier(field, f"{where} 上位机状态 {field}")
            if status.type not in SCL_TYPES:
                raise SpecError(f"{where}: 上位机状态 {field} 的类型 {status.type} 不支持")
        for station in self.stations.values():
            if station.number not in cell.stations:
                raise SpecError(f"{station.station}: number {station.number} 不在 cell.yaml 的工位表里")

    def spec_hash(self) -> str:
        """SHA-256 over the workspace YAML files, in a fixed order: same content, same hash."""
        digest = hashlib.sha256()
        paths = [self.root / "af-driver-registry.yaml", self.root / "cell.yaml"]
        paths += sorted((self.root / "stations").glob("*.yaml"))
        for path in paths:
            digest.update(path.name.encode("utf-8"))
            digest.update(path.read_bytes())
        return digest.hexdigest()


def plan_devices(ws: Workspace, st: Station) -> dict[str, DevUse]:
    """Resolve every device of a station against the registry and the cell's signals."""
    out: dict[str, DevUse] = {}
    for name, spec in st.devices.items():
        where = f"{st.station}.yaml 设备 {name}"
        check_identifier(name, where)
        if name in RESERVED:
            raise SpecError(f"{where}: 名称非法或使用了保留名")
        driver = ws.registry.drivers.get(spec.driver)
        if driver is None:
            raise SpecError(f"{where}: 注册表里没有驱动 {spec.driver}")
        if spec.count is not None:
            if spec.count < 1 or not isinstance(spec.io, list) or len(spec.io) != spec.count:
                raise SpecError(f"{where}: count={spec.count} 时 io 必须是 {spec.count} 个实例的列表")
            if len({frozenset(binds) for binds in spec.io}) != 1:
                raise SpecError(f"{where}: 数组设备的每个实例必须绑定相同的引脚")
            io = tuple(spec.io)
        else:
            if isinstance(spec.io, list):
                raise SpecError(f"{where}: 只有带 count 的数组设备才能用 io 列表")
            io = (spec.io,)
        pins = {**driver.pins_in, **driver.pins_out}
        for number, binds in enumerate(io, 1):
            instance = f"{where} 实例 {number}" if spec.count else where
            for pin, ref in binds.items():
                ps = pins.get(pin)
                if ps is None or ps.kind != "io":
                    raise SpecError(f"{instance}: {pin} 不是可以绑定的 IO 引脚")
                if ps.type in SCL_TYPES:
                    signal = ws.cell.signals.get(ref)
                    if signal is None:
                        raise SpecError(f"{instance}: 信号 {ref} 没有在 cell.yaml 里定义")
                    if signal.type != ps.type:
                        raise SpecError(f"{instance}: 信号 {ref} 是 {signal.type}，引脚 {pin} 要 {ps.type}")
                elif not ref.startswith("@"):
                    raise SpecError(f"{instance}: 引脚 {pin} 是 {ps.type}，要用 @数据块.成员 的形式绑定")
        for pin, ps in pins.items():
            if ps.kind == "io" and not ps.optional and all(pin not in binds for binds in io):
                raise SpecError(f"{where}: 引脚 {pin} 必须绑定")
        for pin in spec.params:
            if pin not in driver.pins_in or driver.pins_in[pin].kind != "param":
                raise SpecError(f"{where}: {pin} 不是参数引脚")
        out[name] = DevUse(name, spec, driver, spec.count, io)
    if "req_id" in ws.registry.drivers:
        out["Req"] = DevUse("Req", DeviceSpec(driver="req_id"), ws.registry.drivers["req_id"], None, ({},))
    return out
