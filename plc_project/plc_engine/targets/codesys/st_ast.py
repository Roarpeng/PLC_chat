"""Typed IEC 61131-3 Structured Text (ST) AST nodes and deterministic renderer."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plc_engine.af.station import expr
from plc_engine.af.station.scope import (
    ALARM_DEVICE,
    ALARM_DRIVER,
    ALARM_MEMBERS,
    HOST_DB,
    HOST_EDGE,
    HOST_LEVEL,
    RELATIONS_DB,
    SIGNAL_PREFIX,
    UNITS_DB,
    Scope,
    relation_member,
    signal_owner,
)


class StStmt:
    """Base marker for typed IEC 61131-3 ST statement AST nodes."""


@dataclass(frozen=True)
class StBlank(StStmt):
    pass


@dataclass(frozen=True)
class StComment(StStmt):
    text: str


@dataclass(frozen=True)
class StRaw(StStmt):
    line: str


@dataclass(frozen=True)
class StAssign(StStmt):
    lhs: str
    rhs: str
    comment: str = ""


@dataclass(frozen=True)
class StCall(StStmt):
    callee: str
    args: tuple[tuple[str, str, str], ...] = ()  # (pin, ":=" | "=>", operand)


@dataclass(frozen=True)
class StIf(StStmt):
    cond: str
    body: tuple[StStmt, ...] = ()
    elsifs: tuple[tuple[str, tuple[StStmt, ...]], ...] = ()
    else_body: tuple[StStmt, ...] = ()


@dataclass(frozen=True)
class StCaseBranch:
    label: str
    body: tuple[StStmt, ...] = ()


@dataclass(frozen=True)
class StCase(StStmt):
    selector: str
    branches: tuple[StCaseBranch, ...] = ()
    else_body: tuple[StStmt, ...] = ()


_IEC_TYPE_MAP = {
    "bool": "BOOL",
    "byte": "BYTE",
    "word": "WORD",
    "dword": "DWORD",
    "lword": "LWORD",
    "sint": "SINT",
    "usint": "USINT",
    "int": "INT",
    "uint": "UINT",
    "dint": "DINT",
    "udint": "UDINT",
    "lint": "LINT",
    "ulint": "ULINT",
    "real": "REAL",
    "lreal": "LREAL",
    "time": "TIME",
    "ltime": "TIME",
    "dtl": "DT",
    "dt": "DT",
    "string": "STRING",
    "wstring": "WSTRING",
    "ton_time": "TON",
    "tof_time": "TOF",
    "tp_time": "TP",
    "ctu_int": "CTU",
    "ctd_int": "CTD",
    "ctud_int": "CTUD",
    "r_trig": "R_TRIG",
    "f_trig": "F_TRIG",
}


def st_type(raw_type: str) -> str:
    t = raw_type.strip().strip('"')
    low = t.lower()
    if low in _IEC_TYPE_MAP:
        return _IEC_TYPE_MAP[low]
    return t


def iec_wstring(text: str) -> str:
    caption = text.replace("，", ",")
    escaped = caption.replace("$", "$$").replace('"', '$"')
    return f'WSTRING#"{escaped}"'


def render_stmts(stmts: list[StStmt] | tuple[StStmt, ...], level: int = 0) -> list[str]:
    pad = "    " * level
    out: list[str] = []
    for stmt in stmts:
        if isinstance(stmt, StBlank):
            out.append("")
        elif isinstance(stmt, StComment):
            out.append(f"{pad}// {stmt.text}" if stmt.text else f"{pad}//")
        elif isinstance(stmt, StRaw):
            out.append(f"{pad}{stmt.line}" if stmt.line else "")
        elif isinstance(stmt, StAssign):
            cmt = f"  // {stmt.comment}" if stmt.comment else ""
            out.append(f"{pad}{stmt.lhs} := {stmt.rhs};{cmt}")
        elif isinstance(stmt, StCall):
            if not stmt.args:
                out.append(f"{pad}{stmt.callee}();")
            elif len(stmt.args) <= 2 and all(len(a[2]) < 24 for a in stmt.args):
                joined = ", ".join(f"{pin} {op} {val}" for pin, op, val in stmt.args)
                out.append(f"{pad}{stmt.callee}({joined});")
            else:
                out.append(f"{pad}{stmt.callee}(")
                for idx, (pin, op, val) in enumerate(stmt.args):
                    tail = ");" if idx == len(stmt.args) - 1 else ","
                    out.append(f"{pad}    {pin} {op} {val}{tail}")
        elif isinstance(stmt, StIf):
            out.append(f"{pad}IF {stmt.cond} THEN")
            out.extend(render_stmts(stmt.body, level + 1))
            for e_cond, e_body in stmt.elsifs:
                out.append(f"{pad}ELSIF {e_cond} THEN")
                out.extend(render_stmts(e_body, level + 1))
            if stmt.else_body:
                out.append(f"{pad}ELSE")
                out.extend(render_stmts(stmt.else_body, level + 1))
            out.append(f"{pad}END_IF;")
        elif isinstance(stmt, StCase):
            out.append(f"{pad}CASE {stmt.selector} OF")
            for br in stmt.branches:
                out.append(f"{pad}{br.label}:")
                out.extend(render_stmts(br.body, level + 1))
            if stmt.else_body:
                out.append(f"{pad}ELSE")
                out.extend(render_stmts(stmt.else_body, level + 1))
            out.append(f"{pad}END_CASE;")
    return out


class StScopeResolver(Scope):
    """Pure IEC 61131-3 ST reference resolver inside a Sequence FB (zero # or quoted refs)."""

    def host_edge(self, member: str) -> str:
        return f"tmp_h_{member}"

    def host_level(self, member: str) -> str:
        return f"i_h_{member}"

    def param(self, member: str) -> str:
        return f"i_p_{member}"

    def port(self, member: str, outgoing: bool) -> str:
        return f"stat_port_{member}" if outgoing else f"i_port_{member}"

    def step(self) -> str:
        return "stat_iStep"

    def step_state(self) -> str:
        return "tmp_iState"

    def variable(self, name: str) -> str:
        return f"stat_v_{name}"

    def signal(self, name: str) -> str:
        member = "status" if self.ws.cell.signals[name].dir == "I" else "commands"
        return f"{self.names.control_nodes}.{SIGNAL_PREFIX}{name}.{member}.signal"

    def command(self, device: str, index: str | None) -> str:
        suffix = f"[{index}]" if index is not None else ""
        return f"{self.names.control_nodes}.{device}{suffix}.commands"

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
            return f"{self.names.em_alarms}.{ALARM_MEMBERS[member]}"
        device = self.devices.get(name)
        if device is not None:
            if index is not None and not device.is_array:
                raise self.fail(f"{name} 不是数组设备，不能带下标", "invalid_ref")
            if index is None and device.is_array:
                raise self.fail(f"{name} 是数组设备，引用时必须带下标", "invalid_ref")
            if member not in device.driver.status:
                raise self.fail(f"驱动 {device.spec.driver} 没有状态 {member}", "dangling_ref")
            suffix = f"[{index}]" if index is not None else ""
            return f"{self.names.control_nodes}.{name}{suffix}.status.{member}"
        if index is None and member is None:
            if name in self.st.vars:
                return self.variable(name)
            raise self.fail(f"变量 {name} 没有定义", "dangling_ref")
        suffix = f"[{index}]" if index is not None else ""
        raise self.fail(f"无法识别的引用 {name}{suffix}{f'.{member}' if member else ''}", "dangling_ref")


class StOutsideResolver(StScopeResolver):
    """Pure IEC 61131-3 ST reference resolver from CallEquipment FB."""

    writable = False

    def __init__(self, inner: StScopeResolver) -> None:
        super().__init__(inner.ws, inner.st, inner.devices, inner.names)
        self.alarms = inner.alarms
        self.inputs_read = inner.inputs_read

    def host_edge(self, member: str) -> str:
        return f"{UNITS_DB}.{self.names.unit}.host{member}"

    def host_level(self, member: str) -> str:
        return f"{HOST_DB}.Task.{member}"

    def param(self, member: str) -> str:
        return f"{HOST_DB}.Par.{member}"

    def port(self, member: str, outgoing: bool) -> str:
        if outgoing:
            return f"{self.names.sequence_db}.o_port_{member}"
        return f"{RELATIONS_DB}.{relation_member(self.ws, self.st.station, member)}"

    def step(self) -> str:
        return f"{self.names.sequence_db}.o_iStep"

    def step_state(self) -> str:
        return f"{self.names.sequence_db}.o_iState"

    def variable(self, name: str) -> str:
        return f"{self.names.sequence_db}.stat_v_{name}"


def expr_to_st(value: Any, resolver: StScopeResolver, *, write: bool = False) -> str:
    """Compile an expression literal or expr.py AST node directly to IEC 61131-3 ST."""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        return str(value)
    node = value if isinstance(value, tuple) else expr.parse(str(value))
    if write and node[0] != "ref":
        raise ValueError(f"赋值左边必须是变量或输出信号：{value}")
    return expr.to_scl(node, resolver, write)
