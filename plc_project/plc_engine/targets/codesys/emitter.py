"""Native AfProjectIR -> ST AST CODESYS V3.5 AF emitter (zero Siemens SCL dependency)."""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plc_engine.af.station import graph
from plc_engine.af.station.scope import (
    ALARM_BLOCK,
    ALARM_DRIVER,
    ALLOCATION_DB,
    ALLOCATION_TYPE,
    CENTRAL_DB,
    CENTRAL_FB,
    CENTRAL_INIT_FC,
    DATA_DB,
    DIAG_DB,
    EM_INTERFACE_TYPE,
    HMI_DB,
    HOST_DB,
    HOST_EDGE,
    HOST_LABEL,
    HOST_LEVEL,
    IO_DB,
    MANAGER_BLOCK,
    MODE_MAINTENANCE,
    MODE_MANUAL,
    MODE_PRODUCTION,
    REACTION_CODE,
    RELATIONS_DB,
    RET_DEPTH,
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
    station_names,
    station_outputs,
)
from plc_engine.af.station.sequence import abort_step, job_numbers
from plc_engine.af.station.source_map import _cell_meta, _station_meta
from plc_engine.af.station.spec import (
    AlarmRef,
    DevUse,
    DriverSpec,
    SpecError,
    Station,
    Workspace,
    check_identifier,
)
from plc_engine.ir.model import (
    AfProjectIR,
    IrAlarm,
    IrHandler,
    IrStatement,
    IrStation,
)

from .st_ast import (
    StAssign,
    StBlank,
    StCall,
    StCase,
    StCaseBranch,
    StComment,
    StIf,
    StOutsideResolver,
    StRaw,
    StScopeResolver,
    StStmt,
    expr_to_st,
    iec_wstring,
    render_stmts,
    st_type,
)
from .transpile import (
    StructuredDut,
    StructuredGvl,
    StructuredPou,
    VarDecl,
    _build_helper_pous,
    _build_io_layer,
    _build_runtime_programs,
    _extract_struct_fields,
    _parse_var_decl,
    _split_code_comment,
    normalize_st_line,
    normalize_type,
)

REACTION_LABEL = {"none": "步序处理", "abort": "中止", "stop": "停止", "hold": "保持"}
_ST_POU_START_RE = re.compile(
    r"^(FUNCTION_BLOCK|PROGRAM|FUNCTION)\s+([A-Za-z_]\w*)(?:\s*:\s*([A-Za-z_]\w*))?\s*$",
    re.IGNORECASE,
)
_ST_POU_END_RE = re.compile(r"^END_(FUNCTION_BLOCK|PROGRAM|FUNCTION)\s*$", re.IGNORECASE)
_ST_VAR_SEC_RE = re.compile(
    r"^(VAR_INPUT|VAR_OUTPUT|VAR_IN_OUT|VAR_TEMP|VAR)\s*$",
    re.IGNORECASE,
)
_ST_TYPE_START_RE = re.compile(r"^TYPE\s+([A-Za-z_]\w*)\s*:\s*$", re.IGNORECASE)
_ST_TYPE_END_RE = re.compile(r"^END_TYPE\s*$", re.IGNORECASE)


@dataclass
class _EmContext:
    ws: Workspace
    st: Station
    ir_st: IrStation
    devices: dict[str, DevUse]
    names: Names
    sc: StScopeResolver
    out: StOutsideResolver
    has_alarm: bool
    has_fault: bool
    abort_to: int
    outputs: list[str]
    tool: str | None

    @property
    def inputs(self) -> list[str]:
        return [name for name in self.ws.cell.signals if name in self.sc.inputs_read]

    @property
    def uses_hold(self) -> bool:
        return any(item["reaction"] == "hold" for item in self.sc.alarms)

    def is_actuator(self, device: DevUse) -> bool:
        return any(ps.kind == "io" for ps in device.driver.pins_out.values())

    def seq(self, member: str) -> str:
        return f"{self.names.sequence_db}.{member}"

    def node(self, device: DevUse, index: int | None = None) -> str:
        suffix = f"[{index}]" if index is not None else ""
        return f"{self.names.control_nodes}.{device.name}{suffix}"

    def report(self, member: str) -> str:
        return f"{self.names.ems_db}.{self.names.em_member}.{member}"

    def unit(self, member: str) -> str:
        return f"{UNITS_DB}.{self.names.unit}.{member}"


@dataclass(frozen=True)
class _UnitGroup:
    unit: str
    index: int
    names: Names
    ems: list[_EmContext]


def _csv(header: list[str], rows: list[list[Any]]) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return "\ufeff" + buffer.getvalue()


def _driver_type(driver: DriverSpec) -> str:
    return "AF_type" + driver.block.removeprefix("FB_AF_").removeprefix("FB_")


def _signal_type(direction: str, typ: str) -> str:
    return f"AF_type{'Input' if direction == 'I' else 'Output'}{typ}"


def _cmd_pins(driver: DriverSpec) -> list[tuple[str, str]]:
    return [(pin, ps.type) for pin, ps in driver.pins_in.items() if ps.kind == "cmd"]


def _status_fields(key: str, driver: DriverSpec) -> list[tuple[str, str, str]]:
    fields = []
    for alias, pin in driver.status.items():
        check_identifier(alias, f"af-driver-registry.yaml 驱动 {key} 的状态", file="af-driver-registry.yaml")
        if "." in pin or pin not in driver.pins_out:
            raise SpecError(
                f"af-driver-registry.yaml 驱动 {key} 的状态 {alias} 指向 {pin}，设备的状态必须直接对应一个输出引脚",
                code="invalid_status",
                file="af-driver-registry.yaml",
            )
        fields.append((alias, driver.pins_out[pin].type, pin))
    return fields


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


def _sig_label(ws: Workspace, name: str) -> str:
    signal = ws.cell.signals[name]
    return signal.label or f"{ws.cell.stations.get(signal.station, signal.station)} {signal.component}"


def _array_st_type(typ: str, device: DevUse) -> str:
    return f"ARRAY[1..{device.count}] OF {typ}" if device.is_array else typ


def _parse_st_udt_file(text: str, folder: str) -> list[StructuredDut]:
    duts: list[StructuredDut] = []
    lines = text.splitlines()
    cur_name = ""
    struct_lines: list[str] = []
    in_struct = False
    for raw in lines:
        s = _split_code_comment(raw)[0].strip()
        if not cur_name:
            m = _ST_TYPE_START_RE.match(s)
            if m:
                cur_name = m.group(1)
            continue
        if s.upper() == "STRUCT":
            in_struct = True
            struct_lines = []
            continue
        if s.upper().startswith("END_STRUCT"):
            in_struct = False
            continue
        if _ST_TYPE_END_RE.match(s):
            fields = _extract_struct_fields(struct_lines, cur_name, folder, duts)
            duts.append(StructuredDut(name=cur_name, folder=folder, fields=fields))
            cur_name = ""
            struct_lines = []
            continue
        if in_struct:
            struct_lines.append(raw)
    return duts


def _parse_st_pou_file(text: str, folder: str) -> list[StructuredPou]:
    pous: list[StructuredPou] = []
    lines = text.splitlines()
    kind = ""
    name = ""
    ret = ""
    sections: list[tuple[str, list[VarDecl]]] = []
    cur_sec = ""
    cur_vars: list[VarDecl] = []
    body: list[str] = []
    seen_var = False
    for raw in lines:
        s = _split_code_comment(raw)[0].strip()
        if not name:
            m = _ST_POU_START_RE.match(s)
            if m:
                kind = m.group(1).upper()
                name = m.group(2)
                ret = normalize_type(m.group(3)) if m.group(3) else ""
                sections = []
                body = []
                cur_sec = ""
                cur_vars = []
                seen_var = False
            continue
        if _ST_POU_END_RE.match(s):
            while body and not body[-1].strip():
                body.pop()
            pou_type = "functionBlock" if kind == "FUNCTION_BLOCK" else ("program" if kind == "PROGRAM" else "function")
            pous.append(StructuredPou(name=name, pou_type=pou_type, folder=folder, return_type=ret, sections=sections, body=body))
            name = ""
            continue
        if not body and not cur_sec:
            sec_m = _ST_VAR_SEC_RE.match(s)
            if sec_m:
                cur_sec = sec_m.group(1).upper()
                cur_vars = []
                seen_var = True
                continue
        if cur_sec:
            if s.upper() == "END_VAR":
                sections.append((cur_sec, cur_vars))
                cur_sec = ""
                cur_vars = []
                continue
            decl = _parse_var_decl(raw)
            if decl is not None:
                cur_vars.append(decl)
            continue
        if seen_var or s:
            body.append(raw)
    return pous


def _resolve_alarm_device(ref: IrAlarm, sc: StScopeResolver) -> tuple[str, str, str, str]:
    ws = sc.ws
    dev: DevUse | None = None
    idx: int | None = None
    if ref.device.strip():
        raw = ref.device.strip()
        if "[" in raw and raw.endswith("]"):
            base, _, idx_str = raw[:-1].partition("[")
            dev = sc.devices.get(base.strip())
            if idx_str.strip().isdigit():
                idx = int(idx_str.strip())
        else:
            dev = sc.devices.get(raw)
    if dev is None:
        for candidate in sc.devices.values():
            if candidate.name != "Req" and candidate.component == ref.component:
                dev = candidate
                break
    if dev is None:
        comp_spec = ws.cell.components.get(ref.component)
        target_st = (
            sc.st.number
            if comp_spec and comp_spec.station == "self"
            else (comp_spec.station if comp_spec and isinstance(comp_spec.station, int) else None)
        )
        for candidate in sc.devices.values():
            if candidate.name == "Req":
                continue
            for binds in candidate.io:
                for sig_name in binds.values():
                    sig = ws.cell.signals.get(sig_name)
                    if sig is not None and sig.component == ref.component and (target_st is None or sig.station == target_st):
                        dev = candidate
                        break
                if dev is not None:
                    break
            if dev is not None:
                break
    fallback_loc = ""
    comp_spec = ws.cell.components.get(ref.component)
    if comp_spec is not None:
        if comp_spec.station == "self":
            fallback_loc = ws.cell.stations.get(sc.st.number, sc.st.name or sc.st.station)
        elif isinstance(comp_spec.station, int):
            fallback_loc = ws.cell.stations.get(comp_spec.station, "")
    if dev is None:
        return "", "", "", fallback_loc
    if idx is not None and 1 <= idx <= len(dev.device_ids):
        dev_id = dev.device_ids[idx - 1]
        loc = dev.locations[idx - 1] if idx - 1 < len(dev.locations) else ""
    else:
        ids = [x for x in dev.device_ids if x]
        locs = list(dict.fromkeys(x for x in dev.locations if x))
        dev_id = ", ".join(ids)
        loc = ", ".join(locs)
    return dev.name, dev_id, dev.spec.driver, (loc or fallback_loc)


def _alarm_reaction_from_ir(alarm: IrAlarm, explicit_target: bool) -> str:
    if explicit_target:
        return "none"
    return alarm.reaction or "abort"


def _alarm_goto(st: Station, alarm: IrAlarm, own_step: int | None, where: str) -> int | None:
    if _alarm_reaction_from_ir(alarm, False) == "stop" and st.stop_step is None:
        raise SpecError(
            f"{st.station}: {where} 的报警 reaction 是 stop，工站必须用 stop_step 给出停止路径的入口",
            code="missing_stop_step",
            station=st.station,
        )
    ref_obj = AlarmRef(
        component=alarm.component,
        problem=alarm.problem,
        station=alarm.station,
        extra=alarm.extra or None,
        reaction=alarm.reaction,  # type: ignore[arg-type]
        device=alarm.device,
    )
    return graph.alarm_target(st, ref_obj, False, own_step)


def _jump_stmts(target: int) -> list[StStmt]:
    return [StAssign("stat_iStep", str(target)), StAssign("tmp_bJump", "TRUE")]


def _push_stmts(entry: int, ret: int) -> list[StStmt]:
    return [
        StIf(
            f"(stat_iRetSp < {RET_DEPTH})",
            (
                StAssign("stat_iRetSp", "stat_iRetSp + 1"),
                StAssign("stat_iRet[stat_iRetSp]", str(ret)),
            ),
        ),
        *_jump_stmts(entry),
    ]


def _pop_stmts() -> list[StStmt]:
    return [
        StIf(
            "(stat_iRetSp > 0)",
            (
                StAssign("stat_iStep", "stat_iRet[stat_iRetSp]"),
                StAssign("stat_iRetSp", "stat_iRetSp - 1"),
                StAssign("tmp_bJump", "TRUE"),
            ),
        )
    ]


def _action_stmts(stmt: IrStatement, sc: StScopeResolver) -> list[StStmt]:
    device_name = stmt.call_device or ""
    action_name = stmt.call_action or ""
    device = sc.devices.get(device_name)
    if device is None or not action_name:
        raise SpecError(f"{sc.st.station}: 没有设备 {device_name}")
    action = device.driver.actions.get(action_name)
    if action is None:
        raise SpecError(f"{sc.st.station}: 设备 {device_name} 没有动作 {action_name}")
    if len(stmt.args) != len(action.params):
        raise SpecError(
            f"{sc.st.station}: {device_name}.{action_name} 需要 {len(action.params)} 个参数，给了 {len(stmt.args)} 个"
        )
    bound = {name: expr_to_st(arg_expr, sc) for name, arg_expr in zip(action.params, stmt.args_exprs)}
    index = None
    if stmt.index_expr is not None:
        if not device.is_array:
            raise SpecError(f"{sc.st.station}: {device_name} 不是数组设备，不能带 index")
        index = expr_to_st(stmt.index_expr, sc)
    elif device.is_array:
        raise SpecError(f"{sc.st.station}: {device_name} 是数组设备，调用 {action_name} 时必须给 index")
    target = sc.command(device_name, index)
    out: list[StStmt] = []
    for pin, value in action.cmd.items():
        if isinstance(value, str) and value.startswith("{") and value.endswith("}") and value[1:-1] in bound:
            text = bound[value[1:-1]]
        else:
            if isinstance(value, str) and "{" in value:
                raise SpecError(f"{sc.st.station}: {device_name}.{action_name} 的占位符只能单独占一个值")
            text = expr_to_st(value, sc)
        out.append(StAssign(f"{target}.{pin}", text))
    return out


def _ir_stmts_to_ast(stmts: tuple[IrStatement, ...], sc: StScopeResolver) -> list[StStmt]:
    out: list[StStmt] = []
    for s in stmts:
        if s.kind == "call":
            out.extend(_action_stmts(s, sc))
        elif s.kind == "set":
            lhs = expr_to_st(s.set_target_expr, sc, write=True)
            rhs = expr_to_st(s.value_expr if s.value_expr is not None else s.value, sc)
            out.append(StAssign(lhs, rhs))
        elif s.kind == "if":
            cond = expr_to_st(s.if_expr, sc)
            out.append(StIf(cond, tuple(_ir_stmts_to_ast(s.body, sc))))
        else:
            raise SpecError(f"{sc.st.station}: 语句必须是 set、call 或 if")
    return out


def _alarm_stmts(ref: IrAlarm, sc: StScopeResolver, where: str, explicit_target: bool, step_no: int | None = None) -> list[StStmt]:
    component = sc.ws.cell.components.get(ref.component)
    problem = sc.ws.cell.problems.get(ref.problem)
    if component is None or problem is None:
        raise SpecError(f"{sc.st.station}: {where} 的报警 {ref.component}/{ref.problem} 没有在 cell.yaml 里定义")
    if ref.station == "":
        if component.station == "dock":
            raise SpecError(
                f"{sc.st.station}: {where}: 执行元件 {ref.component} 属于工具休息工位，报警时必须用 station 给出工位"
            )
        station = str(sc.st.number) if component.station == "self" else str(component.station)
    else:
        station = expr_to_st(ref.station, sc)
    reaction = _alarm_reaction_from_ir(ref, explicit_target)
    dev_key, dev_id, driver, phys_loc = _resolve_alarm_device(ref, sc)
    station_name = sc.st.name or sc.ws.cell.stations.get(sc.st.number, sc.st.station)
    sc.alarms.append({
        "where": where,
        "step": step_no,
        "station_id": sc.st.station,
        "station_name": station_name,
        "component": ref.component,
        "component_no": component.number,
        "problem": ref.problem,
        "problem_no": problem,
        "station": station if ref.station == "" else str(ref.station),
        "extra": str(ref.extra) if ref.extra != "" else "0",
        "reaction": reaction,
        "device": dev_key,
        "device_id": dev_id,
        "driver": driver,
        "physical_location": phys_loc,
    })
    return [
        StAssign("tmp_bAlmRaise", "TRUE"),
        StAssign("tmp_iAlmStation", station),
        StAssign("tmp_iAlmComponent", str(component.number)),
        StAssign("tmp_iAlmProblem", str(problem)),
        StAssign("tmp_iAlmExtra", expr_to_st(ref.extra, sc) if ref.extra != "" else "0"),
        StAssign("tmp_iAlmReaction", str(REACTION_CODE[reaction])),
    ]


def _handlers_ast(handlers: tuple[IrHandler, ...], sc: StScopeResolver, step_no: int | None, next_step: int | None, where: str) -> StIf:
    first_cond = ""
    first_body: tuple[StStmt, ...] = ()
    elsifs: list[tuple[str, tuple[StStmt, ...]]] = []
    for number, h in enumerate(handlers):
        if not (h.do_stmts or h.alarm is not None or h.goto is not None or h.call is not None):
            raise SpecError(f"{sc.st.station}: {where} 的第 {number + 1} 个 on 处理器没有动作")
        cond = f"({expr_to_st(h.cond_expr, sc)})"
        body = _ir_stmts_to_ast(h.do_stmts, sc)
        explicit = h.goto is not None or h.call is not None
        if h.alarm is not None:
            body.extend(_alarm_stmts(h.alarm, sc, where, explicit, step_no))
        if h.call is not None:
            entry = sc.st.sequences.get(h.call)
            ret = h.return_step if h.return_step is not None else next_step
            if entry is None or ret is None:
                raise SpecError(
                    f"{sc.st.station}: {where} 调用 {h.call} 时，序列必须已定义，并且要有 return 或所在步骤的 next"
                )
            body.extend(_push_stmts(entry, ret))
        elif h.goto is not None:
            body.extend(_jump_stmts(h.goto))
        elif h.alarm is not None:
            target = _alarm_goto(sc.st, h.alarm, None, where)
            if target is not None:
                body.extend(_jump_stmts(target))
            else:
                body.append(StAssign("tmp_bJump", "TRUE"))
        if number == 0:
            first_cond = cond
            first_body = tuple(body)
        else:
            elsifs.append((cond, tuple(body)))
    return StIf(first_cond, first_body, tuple(elsifs))


def _ranges(numbers: list[int]) -> str:
    parts: list[str] = []
    start = previous = numbers[0]
    for number in numbers[1:] + [None]:
        if number is not None and number == previous + 1:
            previous = number
            continue
        parts.append(str(start) if start == previous else f"{start}..{previous}")
        if number is not None:
            start = previous = number
    return ", ".join(parts)


def _emit_sequence_pou(ws: Workspace, st: Station, ir_st: IrStation, devices: dict[str, DevUse], names: Names) -> tuple[StructuredPou, StScopeResolver]:
    sc = StScopeResolver(ws, st, devices, names)
    alarm_driver = ws.registry.drivers.get(ALARM_DRIVER)
    has_alarm = alarm_driver is not None and alarm_driver.block == ALARM_BLOCK
    abort_to = abort_step(st)

    in_vars: list[VarDecl] = [
        VarDecl("i_bEnable", "BOOL", comment="Unit 允许步序运行"),
        VarDecl("i_bAbort", "BOOL", comment=f"Unit 中止：步序去步骤 {abort_to}"),
    ]
    if st.stop_step is not None:
        in_vars.append(VarDecl("i_bStop", "BOOL", comment=f"Unit 停止：步序去步骤 {st.stop_step}"))
    if ws.coordination:
        from plc_engine.af.station.resource_scl import ports as coord_ports
        in_vars.extend(VarDecl(pin, "BOOL", comment="资源协调") for pin in coord_ports(ws, st.station))
    in_vars.extend(VarDecl(f"i_h_{name}", "BOOL", comment=f"{HOST_LABEL[name]}，上升沿") for name in HOST_EDGE)
    in_vars.extend(VarDecl(f"i_h_{name}", st_type(typ), comment=f"上位机：任务{name}") for name, typ in HOST_LEVEL.items())
    in_vars.extend(VarDecl(f"i_p_{name}", st_type(ps.type), comment=ps.label or name) for name, ps in ws.cell.params.items())
    in_vars.extend(
        VarDecl(f"i_port_{name}", st_type(port.type), comment=port.label or name)
        for name, port in st.ports.items()
        if port.direction == "in"
    )

    out_vars: list[VarDecl] = [
        VarDecl(f"o_port_{name}", st_type(port.type), comment=port.label or name)
        for name, port in st.ports.items()
        if port.direction == "out"
    ]
    out_vars.extend([
        VarDecl("o_iStep", "INT", comment="当前步骤"),
        VarDecl("o_iState", "INT", comment="0 空闲，1 运行，2 故障"),
        VarDecl("o_iJob", "INT", comment="当前 Job：1 主流程，2 起是各个序列"),
        VarDecl("o_bAlmRaise", "BOOL", comment="本扫描周期要产生一条报警"),
        VarDecl("o_iAlmStation", "INT", comment="报警工位"),
        VarDecl("o_iAlmComponent", "INT", comment="报警执行元件"),
        VarDecl("o_iAlmProblem", "INT", comment="报警问题"),
        VarDecl("o_iAlmExtra", "INT", comment="报警附加码"),
        VarDecl("o_iAlmReaction", "INT", comment="Unit 的反应：0 步序自己处理，1 中止，2 停止，3 保持"),
        VarDecl("o_diAlmTaskNo", "DINT", comment="报警关联的任务号"),
        VarDecl("o_diAlmReqId", "DINT", comment="报警关联的请求编号"),
    ])

    stat_vars: list[VarDecl] = [
        VarDecl("stat_iStep", "INT", str(st.initial_step), "当前步骤"),
        VarDecl("stat_iPrevStep", "INT", "-1", "上一扫描周期的步骤"),
        VarDecl("stat_tonStep", "TON", comment="步骤内已经过的时间"),
        VarDecl("stat_tonWait", "TON", comment="等待条件的稳定时间"),
        VarDecl("stat_iRet", f"ARRAY[1..{RET_DEPTH}] OF INT", comment="调用返回栈"),
        VarDecl("stat_iRetSp", "INT", comment="返回栈指针"),
    ]
    stat_vars.extend(VarDecl(f"stat_v_{name}", st_type(typ), comment=f"变量 {name}") for name, typ in st.vars.items())
    stat_vars.extend(
        VarDecl(f"stat_port_{name}", st_type(port.type), comment=port.label or name)
        for name, port in st.ports.items()
        if port.direction == "out"
    )

    temp_vars: list[VarDecl] = [
        VarDecl("tmp_h_Start", "BOOL", comment="上位机启动的上升沿"),
        VarDecl("tmp_h_Cancel", "BOOL", comment="取消的上升沿"),
        VarDecl("tmp_h_Reset", "BOOL", comment="复位的上升沿"),
        VarDecl("tmp_bEnter", "BOOL", comment="本扫描周期刚进入当前步骤"),
        VarDecl("tmp_bJump", "BOOL", comment="本扫描周期已经转移"),
        VarDecl("tmp_bWaitCond", "BOOL", comment="当前步骤的等待条件"),
        VarDecl("tmp_tWaitPt", "TIME", comment="等待条件的稳定时间"),
        VarDecl("tmp_iNext", "INT", comment="等待满足后去的步骤"),
        VarDecl("tmp_bHasNext", "BOOL", comment="当前步骤有后继或返回"),
        VarDecl("tmp_bReturn", "BOOL", comment="等待满足后返回调用方"),
        VarDecl("tmp_bHasTimeout", "BOOL", comment="当前步骤有超时"),
        VarDecl("tmp_tTimeout", "TIME", comment="当前步骤的超时时间"),
        VarDecl("tmp_iOnTimeout", "INT", comment="超时后去的步骤"),
        VarDecl("tmp_bAlmRaise", "BOOL", comment="本扫描周期要产生的报警"),
        VarDecl("tmp_iAlmStation", "INT", comment="报警工位"),
        VarDecl("tmp_iAlmComponent", "INT", comment="报警执行元件"),
        VarDecl("tmp_iAlmProblem", "INT", comment="报警问题"),
        VarDecl("tmp_iAlmExtra", "INT", comment="报警附加码"),
        VarDecl("tmp_iAlmReaction", "INT", comment="报警要 Unit 做的反应"),
        VarDecl("tmp_iState", "INT", comment="单元状态"),
    ]

    stmts: list[StStmt] = [StComment("===== 1. 上位机命令：上升沿由 Unit 取好 =====")]
    for name in HOST_EDGE:
        stmts.append(StAssign(f"tmp_h_{name}", f"i_h_{name}"))
    stmts.extend([StBlank(), StComment("===== 2. Unit 的命令 =====")])
    stmts.append(StIf("i_bAbort", (StAssign("stat_iStep", str(abort_to)),)))
    if st.stop_step is not None:
        stmts.append(StIf("i_bStop", (StAssign("stat_iStep", str(st.stop_step)),)))
    if ws.coordination:
        stmts.append(
            StIf(
                "i_bResourceLocked",
                (
                    StAssign("stat_iStep", str(abort_to)),
                    StAssign("tmp_h_Reset", "FALSE"),
                    StAssign("tmp_h_Start", "FALSE"),
                ),
            )
        )
    landing = sorted({st.initial_step, abort_to} | ({st.stop_step} if st.stop_step is not None else set()))
    stmts.append(StIf(" OR ".join(f"(stat_iStep = {n})" for n in landing), (StAssign("stat_iRetSp", "0"),)))

    stmts.extend([
        StBlank(),
        StComment("===== 3. 步序引擎 ====="),
        StAssign("tmp_bAlmRaise", "FALSE"),
        StAssign("tmp_iAlmReaction", "0"),
    ])

    engine: list[StStmt] = [
        StAssign("tmp_bEnter", "(stat_iStep <> stat_iPrevStep)"),
        StAssign("stat_iPrevStep", "stat_iStep"),
        StAssign("tmp_bJump", "FALSE"),
        StAssign("tmp_bWaitCond", "FALSE"),
        StAssign("tmp_tWaitPt", "T#0ms"),
        StAssign("tmp_iNext", "0"),
        StAssign("tmp_bHasNext", "FALSE"),
        StAssign("tmp_bReturn", "FALSE"),
        StAssign("tmp_bHasTimeout", "FALSE"),
        StAssign("tmp_tTimeout", "T#24h"),
    ]

    guarded = sorted({s.step for s in ir_st.steps if s.no_guard} | {st.fault_step})
    if ir_st.guards:
        engine.append(
            StIf(
                " AND ".join(f"(stat_iStep <> {n})" for n in guarded),
                (_handlers_ast(ir_st.guards, sc, None, None, "常驻监视"),),
            )
        )

    step_branches: list[StCaseBranch] = []
    for s in sorted(ir_st.steps, key=lambda item: item.step):
        label = f"步骤 {s.step} {s.name}".rstrip()
        sbody: list[StStmt] = []
        if s.name:
            sbody.append(StComment(s.name))
        if s.call_seq is not None:
            entry = st.sequences.get(s.call_seq)
            if entry is None or s.next_step is None:
                raise SpecError(f"{st.station}: {label} 是调用步骤，序列必须已定义，并且要用 next 给出返回步骤")
            enter_list = _ir_stmts_to_ast(s.do_stmts, sc) + _push_stmts(entry, s.next_step)
        else:
            enter_list = _ir_stmts_to_ast(s.do_stmts, sc)
        if enter_list:
            sbody.append(StIf("tmp_bEnter", tuple(enter_list)))
        if s.handlers:
            sbody.append(StIf("NOT tmp_bJump", (_handlers_ast(s.handlers, sc, s.step, s.next_step, label),)))
        if "SampleValid" in st.vars:
            from plc_engine.af.station.capture import windows

            window = windows(ws, st).get(s.step)
            if window and not window.legacy:
                dest = expr_to_st("SampleValid", sc, write=True)
                if window.unbound:
                    sbody.append(StAssign(dest, "FALSE", "待绑定采集通道"))
                else:
                    for ref in window.faults:
                        sbody.append(StIf(expr_to_st(ref, sc), (StAssign(dest, "FALSE"),)))
        if s.call_seq is None:
            if s.after and s.wait:
                raise SpecError(f"{st.station}: {label} 的 after 和 wait 不能同时写")
            if (s.timeout_ms is None) != (s.on_timeout is None):
                raise SpecError(f"{st.station}: {label} 的 timeout_ms 和 on_timeout 必须成对出现")
            if s.after:
                cond_st = "TRUE"
                stable_st = expr_to_st(s.after_expr, sc)
            else:
                cond_st = expr_to_st(s.wait_expr, sc) if s.wait_expr is not None else "TRUE"
                stable_st = expr_to_st(s.stable_expr, sc) if s.stable_expr is not None else f"T#{s.stable_ms}ms"
            if ws.coordination:
                from plc_engine.af.station.resource_scl import grant

                permit = grant(ws, st.station, s.step)
                if permit:
                    cond_st = f"({cond_st}) AND {permit.lstrip('#')}"
            sbody.append(StAssign("tmp_bWaitCond", cond_st))
            sbody.append(StAssign("tmp_tWaitPt", stable_st))
            if s.next_step is not None or s.is_return:
                sbody.append(StAssign("tmp_bHasNext", "TRUE"))
            if s.is_return:
                sbody.append(StAssign("tmp_bReturn", "TRUE"))
            if s.next_step is not None:
                sbody.append(StAssign("tmp_iNext", str(s.next_step)))
            if s.timeout_ms is not None and s.on_timeout is not None:
                goto = (
                    s.on_timeout.goto
                    if s.on_timeout.goto is not None
                    else _alarm_goto(st, s.on_timeout.alarm, s.step, label)
                )
                sbody.extend([
                    StAssign("tmp_bHasTimeout", "TRUE"),
                    StAssign("tmp_tTimeout", f"T#{s.timeout_ms}ms"),
                    StAssign("tmp_iOnTimeout", str(goto)),
                ])
        step_branches.append(StCaseBranch(str(s.step), tuple(sbody)))

    engine.append(StIf("NOT tmp_bJump", (StCase("stat_iStep", tuple(step_branches)),)))
    engine.extend([
        StBlank(),
        StComment("定时器：进入步骤的那个扫描周期复位"),
        StCall("stat_tonStep", (("IN", ":=", "(NOT tmp_bEnter) AND (NOT tmp_bJump)"), ("PT", ":=", "T#24h"))),
        StCall("stat_tonWait", (("IN", ":=", "tmp_bWaitCond AND (NOT tmp_bEnter) AND (NOT tmp_bJump)"), ("PT", ":=", "tmp_tWaitPt"))),
    ])

    then_branches: list[StCaseBranch] = []
    for s in sorted((x for x in ir_st.steps if x.then_stmts), key=lambda item: item.step):
        then_branches.append(StCaseBranch(str(s.step), tuple(_ir_stmts_to_ast(s.then_stmts, sc))))

    wait_done_body: list[StStmt] = []
    if then_branches:
        wait_done_body.append(StCase("stat_iStep", tuple(then_branches)))
    wait_done_body.append(
        StIf(
            "tmp_bReturn",
            tuple(_pop_stmts()),
            else_body=(StAssign("stat_iStep", "tmp_iNext"), StAssign("tmp_bJump", "TRUE")),
        )
    )

    timed_branches: list[StCaseBranch] = []
    for s in sorted((x for x in ir_st.steps if x.on_timeout is not None), key=lambda item: item.step):
        assert s.on_timeout is not None
        alm_list = _alarm_stmts(
            s.on_timeout.alarm,
            sc,
            f"步骤 {s.step} {s.name}".rstrip(),
            s.on_timeout.goto is not None,
            s.step,
        )
        timed_branches.append(StCaseBranch(str(s.step), tuple(alm_list)))

    timeout_body: list[StStmt] = []
    if timed_branches:
        timeout_body.append(StCase("stat_iStep", tuple(timed_branches)))
    timeout_body.extend([StAssign("stat_iStep", "tmp_iOnTimeout"), StAssign("tmp_bJump", "TRUE")])

    engine.append(
        StIf(
            "(NOT tmp_bJump) AND tmp_bHasNext",
            (
                StIf(
                    "tmp_bWaitCond AND stat_tonWait.Q",
                    tuple(wait_done_body),
                    elsifs=(("tmp_bHasTimeout AND (stat_tonStep.ET >= tmp_tTimeout)", tuple(timeout_body)),),
                ),
            ),
        )
    )

    stmts.append(
        StIf(
            "i_bEnable",
            tuple(engine),
            else_body=(
                StComment("Unit 不允许步序运行：步骤保持，定时器清零"),
                StCall("stat_tonStep", (("IN", ":=", "FALSE"), ("PT", ":=", "T#24h"))),
                StCall("stat_tonWait", (("IN", ":=", "FALSE"), ("PT", ":=", "T#0ms"))),
            ),
        )
    )

    if sc.alarms and not has_alarm:
        raise SpecError(
            f"{st.station}: 工站使用了报警，但 af-driver-registry.yaml 缺少 {ALARM_DRIVER} ({ALARM_BLOCK})",
            code="missing_alarm_driver",
            file="af-driver-registry.yaml",
            station=st.station,
        )

    stmts.extend([
        StBlank(),
        StComment("===== 4. 报警请求 ====="),
        StAssign("o_bAlmRaise", "tmp_bAlmRaise"),
    ])
    if sc.alarms:
        stmts.append(
            StIf(
                "tmp_bAlmRaise",
                tuple(StAssign(f"o_iAlm{f}", f"tmp_iAlm{f}") for f in ("Station", "Component", "Problem", "Extra", "Reaction")),
            )
        )
    stmts.append(StAssign("o_diAlmTaskNo", expr_to_st(st.task_var, sc) if st.task_var else "0"))
    stmts.append(StAssign("o_diAlmReqId", expr_to_st(st.request_var, sc) if st.request_var else "0"))

    stmts.extend([
        StBlank(),
        StComment("===== 5. 输出 ====="),
        StAssign("o_iStep", "stat_iStep"),
        StIf(
            f"(stat_iStep = {st.fault_step})",
            (StAssign("tmp_iState", "2"),),
            elsifs=((f"(stat_iStep = {st.initial_step})", (StAssign("tmp_iState", "0"),)),),
            else_body=(StAssign("tmp_iState", "1"),),
        ),
        StAssign("o_iState", "tmp_iState"),
    ])

    members = graph.job_steps(st)
    jobs = [(number, members[name]) for name, number in job_numbers(st).items() if members[name]]
    if jobs:
        stmts.append(
            StCase(
                "stat_iStep",
                tuple(StCaseBranch(_ranges(steps), (StAssign("o_iJob", str(number)),)) for number, steps in jobs),
                else_body=(StAssign("o_iJob", "1"),),
            )
        )
    else:
        stmts.append(StAssign("o_iJob", "1"))

    if st.tool is not None:
        allowed = sorted(s.step for s in ir_st.steps if s.tool_on)
        if not allowed:
            raise SpecError(f"{st.station}: 配了 tool，但没有任何步骤标记 tool_on", code="unused_tool", station=st.station)
        condition = " OR ".join(f"(stat_iStep = {n})" for n in allowed)
        if st.tool.allow:
            condition = f"({condition}) AND ({expr_to_st(ir_st.tool_allow_expr, sc)})"
        stmts.append(StAssign(sc.signal(st.tool.signal), f"({condition}) AND (tmp_iState = 1)"))

    for name, port in st.ports.items():
        if port.direction == "out":
            stmts.append(StAssign(f"o_port_{name}", f"stat_port_{name}"))

    pou = StructuredPou(
        name=names.sequence,
        pou_type="functionBlock",
        folder=names.em_folder,
        sections=[
            ("VAR_INPUT", in_vars),
            ("VAR_OUTPUT", out_vars),
            ("VAR", stat_vars),
            ("VAR_TEMP", temp_vars),
        ],
        body=render_stmts(stmts),
    )
    return pou, sc


def _literal_st(value: Any, typ: str) -> str:
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (int, float)):
        text = str(value)
    else:
        from plc_engine.af.station import expr as expr_mod

        node = expr_mod.parse(str(value))
        text = node[1] if node[0] == "lit" else f"-{node[2][1]}"
    if typ == "Real" and text.lstrip("-").isdigit():
        text += ".0"
    return text


def _is_literal(value: Any) -> bool:
    from plc_engine.af.station import expr as expr_mod

    if isinstance(value, (bool, int, float)):
        return True
    try:
        node = expr_mod.parse(str(value))
    except expr_mod.ExprError:
        return False
    return node[0] == "lit" or (node[0] == "un" and node[1] == "-" and node[2][0] == "lit")


def _params_st(em: _EmContext, device: DevUse) -> tuple[list[VarDecl], dict[str, str]]:
    fields: list[VarDecl] = []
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
        if _is_literal(value):
            fields.append(VarDecl(pin, st_type(ps.type), initial=_literal_st(value, ps.type)))
            operands[pin] = f"{em.names.em_config}.{device.name}.{pin}"
        else:
            operands[pin] = expr_to_st(value, em.out)
    return fields, operands


def _io_operand_st(ref: str, direction: str) -> str:
    if ref.startswith("@"):
        block, _, member = ref[1:].partition(".")
        return f"{block}.{member}"
    return f"{IO_DB}.{direction}.{ref}"


def _unbound_st(ps: Any, em: _EmContext) -> str:
    if ps.init is not None:
        return expr_to_st(ps.init, em.out)
    return {"Bool": "FALSE", "Int": "0", "DInt": "0", "Real": "0.0"}.get(ps.type, "0")


def _oneshot_pins(device: DevUse) -> list[str]:
    return sorted({pin for action in device.driver.actions.values() for pin in action.oneshot})


def _device_call_stmts(em: _EmContext, device: DevUse) -> list[StStmt]:
    key = device.spec.driver
    _, operands = _params_st(em, device)
    status = _status_fields(key, device.driver)
    first: dict[str, str] = {}
    for alias, _, pin in status:
        first.setdefault(pin, alias)
    out: list[StStmt] = []
    for number, binds in enumerate(device.io, 1):
        index = number if device.is_array else None
        node = em.node(device, index)
        args: list[tuple[str, str, str]] = []
        for pin, ps in device.driver.pins_in.items():
            if ps.kind == "cmd":
                value = f"{node}.commands.{pin}"
            elif ps.kind == "param":
                value = operands[pin]
            else:
                value = _io_operand_st(binds[pin], "In") if pin in binds else _unbound_st(ps, em)
            args.append((pin, ":=", value))
        for pin, ps in device.driver.pins_out.items():
            if ps.kind == "io":
                if pin in binds:
                    args.append((pin, "=>", _io_operand_st(binds[pin], "Out")))
            elif pin in first:
                args.append((pin, "=>", f"{node}.status.{first[pin]}"))
        callee = f"inst{device.name}{f'[{index}]' if index is not None else ''}"
        out.append(StCall(callee, tuple(args)))
        for alias, _, pin in status:
            if first[pin] != alias:
                out.append(StAssign(f"{node}.status.{alias}", f"{node}.status.{first[pin]}"))
        for pin in _oneshot_pins(device):
            out.append(StAssign(f"{node}.commands.{pin}", "FALSE"))
    return out


def _manual_outputs(em: _EmContext) -> list[str]:
    return [name for name in em.outputs if name != em.tool]


def _manual_stmts(em: _EmContext) -> tuple[list[StStmt], list[StStmt]]:
    hmi = em.names.hmi
    manual: list[StStmt] = []
    follow: list[StStmt] = []
    for device in em.devices.values():
        commands = _cmd_pins(device.driver)
        oneshot = _oneshot_pins(device)
        for number in range(1, (device.count or 1) + 1):
            index = number if device.is_array else None
            source = f"{hmi}.{device.name}{f'[{index}]' if index is not None else ''}"
            target = f"{em.node(device, index)}.commands"
            for pin, _ in commands:
                manual.append(StAssign(f"{target}.{pin}", f"{source}.{pin}"))
                follow.append(StAssign(f"{source}.{pin}", "FALSE" if pin in oneshot else f"{target}.{pin}"))
            for pin in oneshot:
                manual.append(StAssign(f"{source}.{pin}", "FALSE"))
    for name in _manual_outputs(em):
        manual.append(StAssign(em.out.signal(name), f"{hmi}.{SIGNAL_PREFIX}{name}.signal"))
        follow.append(StAssign(f"{hmi}.{SIGNAL_PREFIX}{name}.signal", em.out.signal(name)))
    return manual, follow


def _emit_call_equipment_pou(em: _EmContext) -> StructuredPou:
    ws, st, names = em.ws, em.st, em.names
    step = em.seq("o_iStep")

    sensors = [device for device in em.devices.values() if not em.is_actuator(device)]
    actuators = [device for device in em.devices.values() if em.is_actuator(device)]
    sensor_calls = [stmt for device in sensors for stmt in _device_call_stmts(em, device)]
    actuator_calls = [stmt for device in actuators for stmt in _device_call_stmts(em, device)]

    default_host_owner = ws.cell.host.owner_station or next(iter(sorted(ws.stations)))
    host_status = [
        StAssign(f"{HOST_DB}.Sts.{name}", expr_to_st(status.value, em.out))
        for name, status in ws.cell.host.status.items()
        if (status.owner_station or default_host_owner) == st.station
    ]

    statics = [
        VarDecl(f"inst{device.name}", _array_st_type(device.driver.block, device), comment=_device_comment(device))
        for device in em.devices.values()
    ]
    temps = [
        VarDecl("tmp_iMode", "INT", comment="Unit 的模式"),
        VarDecl("tmp_iState", "INT", comment="Unit 的状态"),
        VarDecl("tmp_bEnable", "BOOL", comment="步序可以运行"),
        VarDecl("tmp_bAbort", "BOOL", comment="把步序带到中止的落点"),
    ]
    if st.stop_step is not None:
        temps.append(VarDecl("tmp_bStop", "BOOL", comment="把步序带到停止步骤"))
    temps.extend([
        VarDecl("tmp_bAlmAbort", "BOOL", comment="报警要求中止"),
        VarDecl("tmp_bAlmStop", "BOOL", comment="报警要求停止"),
        VarDecl("tmp_bAlmHold", "BOOL", comment="报警要求保持"),
    ])
    if em.has_alarm:
        temps.extend([
            VarDecl("tmp_wStation", "WORD", comment="首出故障的工位码"),
            VarDecl("tmp_wComponent", "WORD", comment="首出故障的元件码"),
        ])

    stmts: list[StStmt] = [
        StComment("===== 1. Unit 的模式与状态 ====="),
        StAssign("tmp_iMode", em.unit("unitMode")),
        StAssign("tmp_iState", em.unit("unitState")),
        StBlank(),
        StComment("===== 2. 传感器类 CM ====="),
        *sensor_calls,
        *[StAssign(em.out.signal(name), f"{IO_DB}.In.{name}") for name in em.inputs],
        StBlank(),
        StComment("===== 3. 步序许可 ====="),
    ]

    recovering = ([STATE_ABORTED, STATE_CLEARING] if em.has_fault else []) + (
        [STATE_STOPPING] if st.stop_step is not None else []
    )
    hook_states: list[int] = []
    if st.reset_step is not None:
        hook_states.append(STATE_RESETTING)
    if st.start_step is not None:
        hook_states.append(STATE_STARTING)
    if st.hold_step is not None:
        hook_states.extend([STATE_HOLDING, STATE_HELD, STATE_UNHOLDING])
    if st.suspend_step is not None:
        hook_states.extend([STATE_SUSPENDING, STATE_SUSPENDED, STATE_UNSUSPENDING])
    if st.complete_step is not None:
        hook_states.extend([STATE_COMPLETING, STATE_COMPLETE])
    allowed = f"(tmp_iState = {STATE_EXECUTE})"
    if recovering or hook_states:
        extra_states = tuple(dict.fromkeys([*recovering, *hook_states]))
        state_cond = " OR ".join(f"(tmp_iState = {state})" for state in extra_states)
        allowed = f"({allowed} OR (({state_cond}) AND ({step} <> {st.initial_step})))"

    stmts.append(StAssign("tmp_bEnable", f"(tmp_iMode = {MODE_PRODUCTION}) AND {allowed}"))
    stmts.append(
        StIf(
            f"(NOT tmp_bEnable) AND {names.em_config}.allowMaintenance AND (tmp_iMode = {MODE_MAINTENANCE}) AND {allowed}",
            (StAssign("tmp_bEnable", "TRUE"),),
        )
    )
    if st.unlinked_allowed:
        stmts.append(StIf(f"NOT {names.em_config}.isLinked", (StAssign("tmp_bEnable", "FALSE"),)))
    stmts.append(StAssign("tmp_bAbort", f"(tmp_iState = {STATE_ABORTING}) AND ({step} <> {em.abort_to})"))
    if st.stop_step is not None:
        path = sorted({st.initial_step, *graph.path_steps(st, st.stop_step)})
        stmts.append(
            StAssign(
                "tmp_bStop",
                f"(tmp_iState = {STATE_STOPPING}) AND " + " AND ".join(f"({step} <> {n})" for n in path),
            )
        )

    seq_args: list[tuple[str, str, str]] = [
        ("i_bEnable", ":=", "tmp_bEnable"),
        ("i_bAbort", ":=", "tmp_bAbort"),
    ]
    if st.stop_step is not None:
        seq_args.append(("i_bStop", ":=", "tmp_bStop"))
    seq_args.extend((f"i_h_{name}", ":=", em.out.host_edge(name)) for name in HOST_EDGE)
    seq_args.extend((f"i_h_{name}", ":=", em.out.host_level(name)) for name in HOST_LEVEL)
    seq_args.extend((f"i_p_{name}", ":=", em.out.param(name)) for name in ws.cell.params)
    seq_args.extend(
        (f"i_port_{name}", ":=", em.out.port(name, False))
        for name, port in st.ports.items()
        if port.direction == "in"
    )
    if ws.coordination:
        from plc_engine.af.station.resource_scl import ports as coord_ports

        seq_args.extend((pin, ":=", normalize_st_line(value)) for pin, value in coord_ports(ws, st.station).items())

    stmts.extend([
        StBlank(),
        StComment("===== 4. 步序 ====="),
        StCall(names.sequence_db, tuple(seq_args)),
        StBlank(),
        StComment("===== 5. 手动模式：CM 的命令改由 HMI 给 ====="),
    ])

    manual, follow = _manual_stmts(em)
    if manual:
        stmts.append(
            StIf(
                f"(tmp_iMode = {MODE_MANUAL})",
                tuple(manual),
                else_body=(StComment("其它模式下 HMI 接口跟随当前命令，切到手动的那一刻设备不动"), *follow),
            )
        )

    stmts.extend([StBlank(), StComment("===== 6. 执行器类 CM ====="), *actuator_calls])
    for name in em.outputs:
        value = em.out.signal(name)
        if name == em.tool:
            value += f" AND (tmp_iMode = {MODE_PRODUCTION}) AND (tmp_iState = {STATE_EXECUTE})"
        stmts.append(StAssign(f"{IO_DB}.Out.{name}", value))

    stmts.extend([
        StBlank(),
        StComment("===== 7. 报警 ====="),
        StCall(
            names.collect_alarms,
            (
                ("i_bRaise", ":=", em.seq("o_bAlmRaise")),
                ("i_iStation", ":=", em.seq("o_iAlmStation")),
                ("i_iComponent", ":=", em.seq("o_iAlmComponent")),
                ("i_iProblem", ":=", em.seq("o_iAlmProblem")),
                ("i_iExtra", ":=", em.seq("o_iAlmExtra")),
                ("i_iReaction", ":=", em.seq("o_iAlmReaction")),
                ("i_diTaskNo", ":=", em.seq("o_diAlmTaskNo")),
                ("i_diReqId", ":=", em.seq("o_diAlmReqId")),
                ("i_bReset", ":=", em.unit("hostReset")),
                ("o_bAbort", "=>", "tmp_bAlmAbort"),
                ("o_bStop", "=>", "tmp_bAlmStop"),
                ("o_bHold", "=>", "tmp_bAlmHold"),
            ),
        ),
        StBlank(),
        StComment("===== 8. 上报 ====="),
        StAssign(em.report("isLinked"), f"{names.em_config}.isLinked"),
    ])

    if em.has_fault:
        stmts.append(
            StAssign(
                em.report("cmdAbort"),
                f"tmp_bAlmAbort OR (({step} = {st.fault_step}) AND (tmp_iState <> {STATE_ABORTING}) AND (tmp_iState <> {STATE_ABORTED}))",
            )
        )
    else:
        stmts.append(StAssign(em.report("cmdAbort"), "tmp_bAlmAbort"))
    stmts.extend([
        StAssign(em.report("cmdStop"), "tmp_bAlmStop"),
        StAssign(em.report("cmdHold"), "tmp_bAlmHold"),
        StAssign(em.report("cmdSuspend"), "FALSE"),
        StAssign(
            em.report("cmdClear"),
            f"(tmp_iState = {STATE_ABORTED}) AND ({step} <> {st.fault_step})" if em.has_fault else "FALSE",
        ),
        StAssign(em.report("atInitial"), f"({step} = {st.initial_step})"),
        StAssign(em.report("atAbortStep"), f"({step} = {em.abort_to})"),
        StAssign(em.report("alarmActive"), f"{names.em_alarms}.o_bActive" if em.has_alarm else "FALSE"),
    ])
    if ws.coordination:
        from plc_engine.af.station.resource_scl import report_release

        for line in report_release(em):  # type: ignore[arg-type]
            stmts.append(StRaw(normalize_st_line(line)))

    stmts.extend([
        StAssign(em.report("stepNo"), step),
        StAssign(em.report("stepState"), em.seq("o_iState")),
        StAssign(em.report("jobNo"), em.seq("o_iJob")),
        StAssign(em.report("activeJobNo"), em.seq("o_iJob")),
    ])
    if em.has_alarm:
        first = f"{names.em_alarms}.o_First"
        stmts.extend([
            StAssign("tmp_wStation", f"INT_TO_WORD({first}.Station)"),
            StAssign("tmp_wComponent", f"INT_TO_WORD({first}.Component)"),
            StAssign(
                em.report("blockCode"),
                f"(SHL(IN := tmp_wStation, N := 8) OR SHL(IN := tmp_wComponent, N := 4)) OR INT_TO_WORD({first}.Problem)",
            ),
        ])
    else:
        stmts.append(StAssign(em.report("blockCode"), "16#0000"))

    for name, port in st.ports.items():
        if port.direction == "out":
            stmts.append(StAssign(f"{RELATIONS_DB}.{st.station}_{name}", em.seq(f"o_port_{name}")))
    stmts.extend(host_status)
    hmi_sts = f"{names.hmi}.status"
    stmts.extend([
        StAssign(f"{hmi_sts}.stepNo", step),
        StAssign(f"{hmi_sts}.stepName", f"{names.step_to_string}(i_iStep := {step})"),
        StAssign(f"{hmi_sts}.stepState", em.seq("o_iState")),
        StAssign(f"{hmi_sts}.jobNo", em.seq("o_iJob")),
        StAssign(f"{hmi_sts}.alarmActive", em.report("alarmActive")),
    ])

    return StructuredPou(
        name=names.call_equipment,
        pou_type="functionBlock",
        folder=names.em_folder,
        sections=[("VAR", statics), ("VAR_TEMP", temps)],
        body=render_stmts(stmts),
    )


def _emit_step_to_string_pou(em: _EmContext) -> StructuredPou:
    branches = tuple(
        StCaseBranch(
            str(step.step),
            (StAssign(em.names.step_to_string, iec_wstring(step.name or f"步骤 {step.step}")),),
        )
        for step in sorted(em.st.steps, key=lambda item: item.step)
    )
    stmts: list[StStmt] = [
        StCase("i_iStep", branches, else_body=(StAssign(em.names.step_to_string, iec_wstring("")),))
    ]
    return StructuredPou(
        name=em.names.step_to_string,
        pou_type="function",
        folder=em.names.em_folder,
        return_type="WSTRING",
        sections=[("VAR_INPUT", [VarDecl("i_iStep", "INT", comment="步骤号")])],
        body=render_stmts(stmts),
    )


def _emit_collect_alarms_pou(em: _EmContext) -> StructuredPou:
    inputs = [
        VarDecl("i_bRaise", "BOOL", comment="步序本扫描周期要产生一条报警"),
        VarDecl("i_iStation", "INT", comment="工位"),
        VarDecl("i_iComponent", "INT", comment="执行元件"),
        VarDecl("i_iProblem", "INT", comment="问题"),
        VarDecl("i_iExtra", "INT", comment="附加码"),
        VarDecl("i_iReaction", "INT", comment="Unit 的反应：0 步序自己处理，1 中止，2 停止，3 保持"),
        VarDecl("i_diTaskNo", "DINT", comment="关联任务号"),
        VarDecl("i_diReqId", "DINT", comment="关联请求编号"),
        VarDecl("i_bReset", "BOOL", comment="上位机复位的上升沿"),
    ]
    outputs = [
        VarDecl("o_bAbort", "BOOL", comment="要求 Unit 中止"),
        VarDecl("o_bStop", "BOOL", comment="要求 Unit 停止"),
        VarDecl("o_bHold", "BOOL", comment="要求 Unit 保持"),
    ]
    if em.has_alarm:
        stmts: list[StStmt] = [
            StComment("登记报警。第一条触发的报警锁存为首出故障，后面的只进历史"),
            StCall(
                em.names.em_alarms,
                (
                    ("i_bRaise", ":=", "i_bRaise"),
                    ("i_iStation", ":=", "i_iStation"),
                    ("i_iComponent", ":=", "i_iComponent"),
                    ("i_iProblem", ":=", "i_iProblem"),
                    ("i_iExtra", ":=", "i_iExtra"),
                    ("i_diTaskNo", ":=", "i_diTaskNo"),
                    ("i_diReqId", ":=", "i_diReqId"),
                    ("i_bReset", ":=", "i_bReset"),
                ),
            ),
            StComment("按反应类别汇总成对 Unit 的命令"),
            StAssign("o_bAbort", "i_bRaise AND (i_iReaction = 1)"),
            StAssign("o_bStop", "i_bRaise AND (i_iReaction = 2)"),
            StAssign("o_bHold", "i_bRaise AND (i_iReaction = 3)"),
        ]
    else:
        stmts = [
            StComment("注册表里没有报警驱动，这个 EM 不产生报警"),
            StAssign("o_bAbort", "FALSE"),
            StAssign("o_bStop", "FALSE"),
            StAssign("o_bHold", "FALSE"),
        ]
    return StructuredPou(
        name=em.names.collect_alarms,
        pou_type="program",
        folder=em.names.em_folder,
        sections=[("VAR_INPUT", inputs), ("VAR_OUTPUT", outputs)],
        body=render_stmts(stmts),
    )


def _emit_call_unit_pou(ug: _UnitGroup) -> StructuredPou:
    names = ug.names
    ems = ug.ems
    hmi = f"{HMI_DB}.{names.unit}"
    config = names.unit_config
    alarms = names.unit_alarms

    statics = [
        VarDecl("instManager", MANAGER_BLOCK, comment="模式与状态管理"),
        *[VarDecl(f"stat_bHost{name}", "BOOL", comment=f"上一扫描周期的 {name}") for name in HOST_EDGE],
        VarDecl("stat_bRunInhibit", "BOOL", comment="停止之后不自动运行，等复位或启动"),
    ]
    temps = [
        *[VarDecl(f"tmp_bHost{name}", "BOOL", comment=f"{HOST_LABEL[name]}，上升沿") for name in HOST_EDGE],
        VarDecl("tmp_bAuto", "BOOL", comment="自动运行"),
        VarDecl("tmp_bAllAtInitial", "BOOL", comment="全部已接入 EM 位于初始步"),
        VarDecl("tmp_bAllAtAbort", "BOOL", comment="全部已接入 EM 位于中止落点"),
        VarDecl("tmp_bReset", "BOOL", comment="复位"),
        VarDecl("tmp_bStart", "BOOL", comment="启动"),
        VarDecl("tmp_bStop", "BOOL", comment="停止"),
        VarDecl("tmp_bHold", "BOOL", comment="保持"),
        VarDecl("tmp_bUnhold", "BOOL", comment="解除保持"),
        VarDecl("tmp_bSuspend", "BOOL", comment="挂起"),
        VarDecl("tmp_bUnsuspend", "BOOL", comment="解除挂起"),
        VarDecl("tmp_bAbort", "BOOL", comment="中止"),
        VarDecl("tmp_bClear", "BOOL", comment="清除"),
    ]

    def or_expr(parts: list[str]) -> str:
        return parts[0] if len(parts) == 1 else " OR ".join(f"({p})" for p in parts)

    def and_expr(parts: list[str]) -> str:
        return parts[0] if len(parts) == 1 else " AND ".join(f"({p})" for p in parts)

    stmts: list[StStmt] = [StComment("===== 1. 上位机命令：取上升沿 =====")]
    for name in HOST_EDGE:
        stmts.append(StAssign(f"tmp_bHost{name}", f"{HOST_DB}.Cmd.{name} AND NOT stat_bHost{name}"))
        stmts.append(StAssign(f"stat_bHost{name}", f"{HOST_DB}.Cmd.{name}"))
    stmts.extend([StBlank(), StComment("===== 2. 收集 EM 的报警与命令 =====")])

    if len(ems) == 1:
        em = ems[0]
        stmts.extend([
            StAssign(f"{alarms}.active", em.report("alarmActive")),
            StAssign(f"{alarms}.abortRequest", em.report("cmdAbort")),
            StAssign(f"{alarms}.stopRequest", em.report("cmdStop")),
            StAssign(f"{alarms}.holdRequest", em.report("cmdHold")),
            StAssign(f"{alarms}.suspendRequest", em.report("cmdSuspend")),
            StAssign(f"{alarms}.blockCode", em.report("blockCode")),
        ])
    else:
        stmts.extend([
            StAssign(f"{alarms}.active", or_expr([f"{em.report('isLinked')} AND {em.report('alarmActive')}" for em in ems])),
            StAssign(f"{alarms}.abortRequest", or_expr([f"{em.report('isLinked')} AND {em.report('cmdAbort')}" for em in ems])),
            StAssign(f"{alarms}.stopRequest", or_expr([f"{em.report('isLinked')} AND {em.report('cmdStop')}" for em in ems])),
            StAssign(f"{alarms}.holdRequest", or_expr([f"{em.report('isLinked')} AND {em.report('cmdHold')}" for em in ems])),
            StAssign(f"{alarms}.suspendRequest", or_expr([f"{em.report('isLinked')} AND {em.report('cmdSuspend')}" for em in ems])),
            StAssign(f"{alarms}.blockCode", "16#0000"),
        ])
        for em in ems:
            stmts.append(
                StIf(
                    f"{em.report('isLinked')} AND ({em.report('blockCode')} <> 16#0000) AND ({alarms}.blockCode = 16#0000)",
                    (StAssign(f"{alarms}.blockCode", em.report("blockCode")),),
                )
            )

    at_initial = and_expr([f"(NOT {em.report('isLinked')}) OR {em.report('atInitial')}" for em in ems])
    at_abort = and_expr([f"(NOT {em.report('isLinked')}) OR {em.report('atAbortStep')}" for em in ems])
    em_clear = or_expr([f"{em.report('isLinked')} AND {em.report('cmdClear')}" for em in ems])

    stmts.extend([
        StBlank(),
        StComment("===== 3. 合并 HMI、上位机和 EM 的命令 ====="),
        StAssign("tmp_bAllAtInitial", at_initial),
        StAssign("tmp_bAllAtAbort", at_abort),
        StAssign("tmp_bAbort", f"{hmi}.cmdAbort OR {alarms}.abortRequest"),
        StComment("步序没有停止路径时，HMI 的停止只在初始步骤接受"),
        StAssign("tmp_bStop", f"({hmi}.cmdStop AND ({config}.stopEnabled OR tmp_bAllAtInitial)) OR {alarms}.stopRequest"),
        StAssign("tmp_bHold", f"({hmi}.cmdHold AND {config}.holdEnabled) OR {alarms}.holdRequest"),
        StAssign("tmp_bUnhold", f"{hmi}.cmdUnhold OR tmp_bHostReset"),
        StAssign("tmp_bSuspend", f"{hmi}.cmdSuspend OR {alarms}.suspendRequest"),
        StAssign("tmp_bUnsuspend", f"{hmi}.cmdUnsuspend"),
        StAssign("tmp_bClear", f"{hmi}.cmdClear OR ({em_clear}) OR (tmp_bHostReset AND {config}.clearOnHostReset)"),
        StComment("停止之后不再自动运行，停稳以后由上位机复位、HMI 复位或 HMI 启动放行"),
        StIf("tmp_bStop", (StAssign("stat_bRunInhibit", "TRUE"),)),
        StIf(
            f"(instManager.o_iState = {STATE_STOPPED}) AND (tmp_bHostReset OR {hmi}.cmdReset OR {hmi}.cmdStart)",
            (StAssign("stat_bRunInhibit", "FALSE"),),
        ),
        StAssign(
            "tmp_bAuto",
            f"{config}.autoRun AND (NOT stat_bRunInhibit) AND ((instManager.o_iMode = {MODE_PRODUCTION}) OR (instManager.o_iMode = {MODE_MAINTENANCE}))",
        ),
        StAssign("tmp_bReset", f"{hmi}.cmdReset OR tmp_bAuto"),
        StAssign("tmp_bStart", f"{hmi}.cmdStart OR tmp_bAuto"),
        StBlank(),
        StComment("===== 4. 模式与状态管理 ====="),
        StCall(
            "instManager",
            (
                ("i_iModeRequest", ":=", f"{hmi}.modeRequest"),
                ("i_wEnabledModes", ":=", f"{config}.enabledModes"),
                ("i_bCmdReset", ":=", "tmp_bReset"),
                ("i_bCmdStart", ":=", "tmp_bStart"),
                ("i_bCmdStop", ":=", "tmp_bStop"),
                ("i_bCmdHold", ":=", "tmp_bHold"),
                ("i_bCmdUnhold", ":=", "tmp_bUnhold"),
                ("i_bCmdSuspend", ":=", "tmp_bSuspend"),
                ("i_bCmdUnsuspend", ":=", "tmp_bUnsuspend"),
                ("i_bCmdAbort", ":=", "tmp_bAbort"),
                ("i_bCmdClear", ":=", "tmp_bClear"),
                ("i_bScClearing", ":=", "tmp_bAllAtInitial"),
                ("i_bScStopping", ":=", "tmp_bAllAtInitial"),
                ("i_bScAborting", ":=", "tmp_bAllAtAbort"),
                ("i_bScResetting", ":=", "TRUE"),
                ("i_bScStarting", ":=", "TRUE"),
                ("i_bScHolding", ":=", "TRUE"),
                ("i_bScUnholding", ":=", "TRUE"),
                ("i_bScSuspending", ":=", "TRUE"),
                ("i_bScUnsuspending", ":=", "TRUE"),
                ("i_bScExecute", ":=", "FALSE"),
                ("i_bScCompleting", ":=", "TRUE"),
            ),
        ),
        StBlank(),
        StComment("===== 5. 写回 Units，清掉用过的 HMI 命令 ====="),
    ])

    unit_ref = f"{UNITS_DB}.{names.unit}"
    stmts.extend([
        StAssign(f"{unit_ref}.unitMode", "instManager.o_iMode"),
        StAssign(f"{unit_ref}.unitState", "instManager.o_iState"),
        StAssign(f"{unit_ref}.prevState", "instManager.o_iPrevState"),
        StAssign(f"{unit_ref}.transitionCount", "instManager.o_diTransitionCount"),
        *[StAssign(f"{unit_ref}.host{name}", f"tmp_bHost{name}") for name in HOST_EDGE],
        StAssign(f"{hmi}.modeRequest", "0"),
        *[
            StAssign(f"{hmi}.{cmd}", "FALSE")
            for cmd in ("cmdReset", "cmdStart", "cmdStop", "cmdHold", "cmdUnhold", "cmdSuspend", "cmdUnsuspend", "cmdAbort", "cmdClear")
        ],
    ])
    return StructuredPou(
        name=names.call_unit,
        pou_type="functionBlock",
        folder=names.unit_folder,
        sections=[("VAR", statics), ("VAR_TEMP", temps)],
        body=render_stmts(stmts),
    )


def _emit_central_pou(ws: Workspace, ems: list[_EmContext], identity: str = "") -> StructuredPou:
    stmts: list[StStmt] = [
        StComment("I/O image read/write scheduled at scan boundaries in PRG_AF_Main (PRG_IoRead / PRG_IoWrite)."),
        StBlank(),
        StComment("===== 诊断：各 Unit 的步骤、状态和首出故障码 ====="),
    ]
    if identity:
        beat = f"{DIAG_DB}.diHeartbeat"
        stmts.extend([
            StAssign(f"{DIAG_DB}.sBuildIdentity", f"'{identity}'"),
            StIf(
                f"{beat} >= 2147483647",
                (StAssign(beat, "0"),),
                else_body=(StAssign(beat, f"{beat} + 1"),),
            ),
        ])
    for em in ems:
        diag = f"{DIAG_DB}.{em.st.station}"
        stmts.extend([
            StAssign(f"{diag}.iCurrentStep", em.report("stepNo")),
            StAssign(f"{diag}.iState", em.report("stepState")),
            StAssign(f"{diag}.bFault", f"({em.report('stepState')} = 2)"),
            StAssign(f"{diag}.wBlockCode", em.report("blockCode")),
            StAssign(f"{diag}.iUnitMode", em.unit("unitMode")),
            StAssign(f"{diag}.iUnitState", em.unit("unitState")),
        ])

    stat_vars: list[VarDecl] = []
    if ws.coordination:
        from plc_engine.af.station.resource_scl import D, central

        raw_statics, operations = central(ws, ems)  # type: ignore[arg-type]
        for line in raw_statics:
            decl = _parse_var_decl(line)
            if decl is not None:
                stat_vars.append(decl)
        for line in operations:
            stmts.append(StRaw(normalize_st_line(line)))
    else:
        D = ""

    by_sid = {em.st.station: em for em in ems}
    first = by_sid[ws.cell.host.step_station or ems[0].st.station]
    fault_op = " AND " if ws.cell.host.fault_rule == "all" else " OR "
    fault_expr = (normalize_st_line(D).strip() + "bLocked OR " if ws.coordination else "") + fault_op.join(
        f"({em.report('stepState')} = 2)" for em in ems
    )
    stmts.extend([
        StBlank(),
        StComment("===== 汇总 ====="),
        StAssign("o_bFault", fault_expr),
        StAssign("o_iStep", first.report("stepNo")),
    ])

    return StructuredPou(
        name=CENTRAL_FB,
        pou_type="functionBlock",
        folder="01_CentralFunctions",
        sections=[
            ("VAR_OUTPUT", [VarDecl("o_bFault", "BOOL", comment="单元有故障"), VarDecl("o_iStep", "INT", comment="当前步骤")]),
            *([("VAR", stat_vars)] if stat_vars else []),
        ],
        body=render_stmts(stmts),
    )


def _emit_native_source_map(
    ws: Workspace,
    st_files: dict[str, str],
    spec_hash: str,
) -> dict[str, Any]:
    """Build source-map.json directly from emitted CODESYS .st files and YAML metadata."""
    station_files: dict[str, str] = {}
    station_meta: dict[str, dict[str, Any]] = {}
    for rel in ws.station_rel_paths():
        text = ws.read_text(rel)
        meta: dict[str, Any] | None = None
        for sid, station_rel in ws.station_files.items():
            if station_rel != rel or sid not in ws.stations:
                continue
            if meta is None:
                meta = _station_meta(text)
            station_files[sid] = rel
            station_meta[sid] = meta
    cell_meta = _cell_meta(ws.read_text("cell.yaml"))
    step_re = re.compile(r"^\s*(\d+):\s*$")

    entries: list[dict[str, Any]] = []
    for st_path, content in sorted(st_files.items()):
        if not st_path.endswith(".st") or "/pou/" not in st_path:
            continue
        stem = Path(st_path).stem
        sid = next(
            (candidate for candidate in sorted(ws.stations, key=len, reverse=True) if f"_{candidate}_" in stem),
            None,
        )
        if sid and stem.endswith("_Sequence"):
            smeta = station_meta.get(sid, {})
            steps_loc: dict[int, dict[str, int]] = smeta.get("steps", {})
            yfile = station_files.get(sid, "cell.yaml")
            lines = content.splitlines()
            in_main_case = False
            for line_no, raw in enumerate(lines, 1):
                s = raw.strip()
                if s == "CASE stat_iStep OF":
                    in_main_case = True
                    continue
                if in_main_case and s == "END_CASE;":
                    in_main_case = False
                    continue
                if in_main_case:
                    m = step_re.match(raw)
                    if m:
                        sno = int(m.group(1))
                        loc = steps_loc.get(sno, {})
                        entries.append({
                            "st_file": st_path,
                            "st_line": line_no,
                            "yaml_file": yfile,
                            "yaml_line": loc.get("step", 1),
                            "step": sno,
                            "field": "step",
                            "station": sid,
                        })
        elif sid and stem.endswith("_CallEquipment"):
            yfile = station_files.get(sid, "cell.yaml")
            entries.append({
                "st_file": st_path,
                "st_line": 1,
                "yaml_file": yfile,
                "yaml_line": station_meta.get(sid, {}).get("devices_line", 1),
                "field": "device",
                "station": sid,
            })
        elif stem in {"PRG_IoRead", "PRG_IoWrite"}:
            entries.append({
                "st_file": st_path,
                "st_line": 1,
                "yaml_file": "cell.yaml",
                "yaml_line": next(iter(cell_meta.get("signals", {}).values()), 1),
                "field": "signals",
            })

    return {
        "schema": "opencontrol-source-map/1",
        "target": "codesys_v3.5",
        "delivery_level": "L1",
        "spec_hash": spec_hash,
        "entries": entries,
    }


def emit_codesys_from_ir(
    ws: Workspace,
    ir: AfProjectIR,
    *,
    binding: Any | None = None,
) -> dict[str, Any]:
    """Compile a validated Workspace + AfProjectIR directly into CODESYS V3.5 ST/TC6 structures."""
    for station in ws.stations.values():
        graph.check_graph(station)

    ir_by_sid = {s.station_id: s for s in ir.stations}
    names_map = station_names(ws)
    plans = ws.plans or {
        sid: ws.plans[sid]
        for sid in sorted(ws.stations)
    }

    em_contexts: list[_EmContext] = []
    seq_pous: list[StructuredPou] = []
    for sid in sorted(ws.stations):
        st = ws.stations[sid]
        ir_st = ir_by_sid[sid]
        seq_pou, sc = _emit_sequence_pou(ws, st, ir_st, plans[sid], names_map[sid])
        seq_pous.append(seq_pou)
        alarm = ws.registry.drivers.get(ALARM_DRIVER)
        em_contexts.append(
            _EmContext(
                ws=ws,
                st=st,
                ir_st=ir_st,
                devices=plans[sid],
                names=names_map[sid],
                sc=sc,
                out=StOutsideResolver(sc),
                has_alarm=alarm is not None and alarm.block == ALARM_BLOCK,
                has_fault=graph.has_fault_step(st),
                abort_to=abort_step(st),
                outputs=station_outputs(ws, st, plans[sid]),
                tool=st.tool.signal if st.tool is not None else None,
            )
        )

    equip_pous = [_emit_call_equipment_pou(em) for em in em_contexts]

    # Group units deterministically by (unit_index, unit_name) and (em_index, station)
    buckets: dict[tuple[int, str], list[_EmContext]] = {}
    for em in em_contexts:
        buckets.setdefault((em.names.index, em.names.unit), []).append(em)
    unit_groups = [
        _UnitGroup(
            unit=unit_name,
            index=index,
            names=min(members, key=lambda item: (item.names.em_index, item.st.station)).names,
            ems=sorted(members, key=lambda item: (item.names.em_index, item.st.station)),
        )
        for (index, unit_name), members in sorted(buckets.items())
    ]

    duts: list[StructuredDut] = []
    gvls: list[StructuredGvl] = []
    pous: list[StructuredPou] = [*seq_pous, *equip_pous]
    instance_vars: list[VarDecl] = []

    # 1. 00_UDT from native drivers/codesys/UDT_AF.st
    udt_path = ws.driver_source_path("UDT_AF", "codesys")
    duts.extend(_parse_st_udt_file(udt_path.read_text(encoding="utf-8"), "00_UDT"))

    # 2. 01_AF_Types DUTs (with hoisted sub-structs for driver commands/status & signal wrappers)
    duts.extend([
        StructuredDut(
            UNIT_STATUS_TYPE,
            "01_AF_Types",
            [
                VarDecl("unitMode", "INT", comment="模式：1 生产，2 维护，3 手动"),
                VarDecl("unitState", "INT", comment="状态，PackML 编号"),
                VarDecl("prevState", "INT", comment="上一个状态，PackML 编号"),
                VarDecl("transitionCount", "DINT", comment="状态切换累计次数"),
                VarDecl("hostStart", "BOOL", comment="上位机启动任务的上升沿"),
                VarDecl("hostCancel", "BOOL", comment="上位机取消任务的上升沿"),
                VarDecl("hostReset", "BOOL", comment="上位机故障复位的上升沿"),
            ],
        ),
        StructuredDut(
            UNIT_COMMANDS_TYPE,
            "01_AF_Types",
            [
                VarDecl("modeRequest", "INT", comment="请求的模式：1 生产，2 维护，3 手动，0 不切换"),
                VarDecl("cmdReset", "BOOL", comment="复位"),
                VarDecl("cmdStart", "BOOL", comment="启动"),
                VarDecl("cmdStop", "BOOL", comment="停止"),
                VarDecl("cmdHold", "BOOL", comment="保持"),
                VarDecl("cmdUnhold", "BOOL", comment="解除保持"),
                VarDecl("cmdSuspend", "BOOL", comment="挂起"),
                VarDecl("cmdUnsuspend", "BOOL", comment="解除挂起"),
                VarDecl("cmdAbort", "BOOL", comment="中止"),
                VarDecl("cmdClear", "BOOL", comment="清除"),
            ],
        ),
        StructuredDut(
            EM_INTERFACE_TYPE,
            "01_AF_Types",
            [
                VarDecl("isLinked", "BOOL", comment="EM 当前已接入 Unit 协同"),
                VarDecl("cmdAbort", "BOOL", comment="EM 要求 Unit 中止"),
                VarDecl("cmdStop", "BOOL", comment="EM 要求 Unit 停止"),
                VarDecl("cmdHold", "BOOL", comment="EM 要求 Unit 保持"),
                VarDecl("cmdSuspend", "BOOL", comment="EM 要求 Unit 挂起"),
                VarDecl("cmdClear", "BOOL", comment="EM 已经离开故障步骤，要求 Unit 清除"),
                VarDecl("atInitial", "BOOL", comment="步序在初始步骤"),
                VarDecl("atAbortStep", "BOOL", comment="步序在中止的落点"),
                VarDecl("alarmActive", "BOOL", comment="有首出故障"),
                VarDecl("stepNo", "INT", comment="当前步骤"),
                VarDecl("stepState", "INT", comment="0 空闲，1 运行，2 故障"),
                VarDecl("jobNo", "INT", comment="当前 Job"),
                VarDecl("activeJobNo", "INT", comment="当前激活的 Job 编号"),
                VarDecl("blockCode", "WORD", comment="首出故障的编码"),
            ],
        ),
    ])
    if ws.cell.allocations or any(em.st.shared for em in em_contexts):
        duts.append(
            StructuredDut(
                ALLOCATION_TYPE,
                "01_AF_Types",
                [
                    VarDecl("allocatedUnit", "INT", comment="当前占用此共享 EM 的 Unit 编号，0 表示空闲"),
                    VarDecl("requestUnit", "INT", comment="请求占用的 Unit 编号"),
                    VarDecl("lockMask", "DWORD", comment="锁定此共享 EM 的 Unit 位掩码"),
                    VarDecl("busy", "BOOL", comment="共享 EM 正在执行分配任务"),
                ],
            )
        )

    sig_types: set[tuple[str, str]] = set()
    used_drivers: dict[str, tuple[str, DriverSpec]] = {}
    keys_by_id = {id(drv): key for key, drv in ws.registry.drivers.items()}
    for em in em_contexts:
        sig_types |= {("I", ws.cell.signals[name].type) for name in em.inputs}
        sig_types |= {("Q", ws.cell.signals[name].type) for name in em.outputs}
        for device in em.devices.values():
            tname = _driver_type(device.driver)
            used_drivers[tname] = (keys_by_id.get(id(device.driver), device.spec.driver), device.driver)

    for direction, typ in sorted(sig_types):
        member = "status" if direction == "I" else "commands"
        sname = _signal_type(direction, typ)
        sub_name = f"ST_{sname}_{member}"
        duts.append(StructuredDut(sub_name, "01_AF_Types", [VarDecl("signal", st_type(typ))]))
        duts.append(StructuredDut(sname, "01_AF_Types", [VarDecl(member, sub_name)]))

    for tname, (key, drv) in sorted(used_drivers.items()):
        top_fields: list[VarDecl] = []
        cmds = _cmd_pins(drv)
        if cmds:
            sub_cmd = f"ST_{tname}_commands"
            duts.append(StructuredDut(sub_cmd, "01_AF_Types", [VarDecl(pin, st_type(t)) for pin, t in cmds]))
            top_fields.append(VarDecl("commands", sub_cmd))
        sts = _status_fields(key, drv)
        if sts:
            sub_sts = f"ST_{tname}_status"
            duts.append(StructuredDut(sub_sts, "01_AF_Types", [VarDecl(alias, st_type(t)) for alias, t, _ in sts]))
            top_fields.append(VarDecl("status", sub_sts))
        if not top_fields:
            top_fields.append(VarDecl("reserved", "BOOL", comment="这个驱动没有命令也没有状态"))
        duts.append(StructuredDut(tname, "01_AF_Types", top_fields))

    # 3. 99_Library POUs from native drivers/codesys/*.st + system helpers
    used_blocks: dict[str, DriverSpec] = {
        dev.driver.block: dev.driver
        for em in em_contexts
        for dev in em.devices.values()
    }
    alarm_drv = ws.registry.drivers.get(ALARM_DRIVER)
    if alarm_drv is not None:
        used_blocks[alarm_drv.block] = alarm_drv
    for block_name in sorted(used_blocks):
        drv_path = ws.driver_source_path(used_blocks[block_name].source, "codesys")
        pous.extend(_parse_st_pou_file(drv_path.read_text(encoding="utf-8"), "99_Library"))
    if MANAGER_BLOCK in ws.by_block or any(em.st.role != "process" for em in em_contexts):
        mgr_path = ws.driver_source_path(MANAGER_BLOCK, "codesys")
        pous.extend(_parse_st_pou_file(mgr_path.read_text(encoding="utf-8"), "99_Library"))
    loaded_pous = {p.name for p in pous}
    if ws.cell.pid_loops and "FB_AF_PidLoop" not in loaded_pous:
        pid_path = ws.drivers_dir / "codesys" / "FB_AF_PidLoop.st"
        pous.extend(_parse_st_pou_file(pid_path.read_text(encoding="utf-8"), "99_Library"))
    if ws.cell.motion_axes and "FB_AF_MotionMultiAxis" not in loaded_pous:
        mot_path = ws.drivers_dir / "codesys" / "FB_AF_MotionMultiAxis.st"
        pous.extend(_parse_st_pou_file(mot_path.read_text(encoding="utf-8"), "99_Library"))
    pous.extend(_build_helper_pous())

    # 4. 00_Global GVLs & IO PRGs
    gvl_io, prg_io_read, prg_io_write = _build_io_layer(ws.cell.signals)
    gvls.append(gvl_io)
    pous.extend([prg_io_read, prg_io_write])

    io_fields: list[VarDecl] = []
    for direction, member in (("I", "In"), ("Q", "Out")):
        sub_fields = [
            VarDecl(name, st_type(sig.type), comment=_sig_label(ws, name))
            for name, sig in ws.cell.signals.items()
            if sig.dir == direction
        ]
        if sub_fields:
            sub_dut = f"ST_{IO_DB}_{member}"
            duts.append(StructuredDut(sub_dut, "00_Global", sub_fields))
            io_fields.append(VarDecl(member, sub_dut))
    if not io_fields:
        io_fields.append(VarDecl("bReserved", "BOOL", comment="占位（无物理信号）"))
    gvls.append(StructuredGvl(IO_DB, "00_Global", qualified_only=True, variables=io_fields))

    gvls.append(
        StructuredGvl(
            DATA_DB,
            "00_Global",
            qualified_only=True,
            variables=[
                VarDecl("unitCount", "INT", str(len(unit_groups)), "Unit 个数"),
                VarDecl("startupDone", "BOOL", "FALSE", "CentralFunctions 启动初始化已完成"),
            ],
        )
    )
    gvls.append(
        StructuredGvl(
            UNITS_DB,
            "00_Global",
            qualified_only=True,
            variables=[
                VarDecl(ug.names.unit, UNIT_STATUS_TYPE, comment=" / ".join(em.st.name or em.st.station for em in ug.ems))
                for ug in unit_groups
            ],
        )
    )
    gvls.append(
        StructuredGvl(
            HMI_DB,
            "00_Global",
            qualified_only=True,
            variables=[
                VarDecl(ug.names.unit, UNIT_COMMANDS_TYPE, comment=" / ".join(em.st.name or em.st.station for em in ug.ems))
                for ug in unit_groups
            ],
        )
    )

    host_vars: list[VarDecl] = []
    duts.append(
        StructuredDut(
            f"ST_{HOST_DB}_Cmd",
            "00_Global",
            [VarDecl(n, "BOOL", comment=HOST_LABEL[n]) for n in HOST_EDGE],
        )
    )
    host_vars.append(VarDecl("Cmd", f"ST_{HOST_DB}_Cmd"))
    duts.append(
        StructuredDut(
            f"ST_{HOST_DB}_Task",
            "00_Global",
            [VarDecl(n, st_type(t)) for n, t in HOST_LEVEL.items()],
        )
    )
    host_vars.append(VarDecl("Task", f"ST_{HOST_DB}_Task"))
    if ws.cell.params:
        duts.append(
            StructuredDut(
                f"ST_{HOST_DB}_Par",
                "00_Global",
                [VarDecl(n, st_type(p.type), initial=p.default, comment=p.label or n) for n, p in ws.cell.params.items()],
            )
        )
        host_vars.append(VarDecl("Par", f"ST_{HOST_DB}_Par"))
    if ws.cell.host.status:
        duts.append(
            StructuredDut(
                f"ST_{HOST_DB}_Sts",
                "00_Global",
                [VarDecl(n, st_type(s.type), comment=s.label or n) for n, s in ws.cell.host.status.items()],
            )
        )
        host_vars.append(VarDecl("Sts", f"ST_{HOST_DB}_Sts"))
    gvls.append(StructuredGvl(HOST_DB, "00_Global", qualified_only=True, variables=host_vars))

    rel_vars = [
        VarDecl(f"{sid}_{name}", st_type(port.type), comment=port.label or name)
        for sid, station in sorted(ws.stations.items())
        for name, port in station.ports.items()
        if port.direction == "out"
    ]
    rel_vars.extend(
        VarDecl(f"Reserved_{sid}_{name}", st_type(port.type), comment="预留位置，尚未接入调度")
        for sid, station in sorted(ws.stations.items())
        if station.reserved
        for name, port in station.ports.items()
        if port.direction == "in"
    )
    if rel_vars:
        gvls.append(StructuredGvl(RELATIONS_DB, "00_Global", qualified_only=True, variables=rel_vars))

    if ws.coordination:
        from plc_engine.af.station import resource_scl

        gvls.append(
            StructuredGvl(
                resource_scl.DB,
                "00_Global",
                qualified_only=True,
                variables=[VarDecl(k, st_type(t)) for k, t in resource_scl.fields(ws).items()],
            )
        )

    shared_ems = sorted({em.st.station for em in em_contexts if em.st.shared} | set(ws.cell.allocations))
    if shared_ems:
        gvls.append(
            StructuredGvl(
                ALLOCATION_DB,
                "00_Global",
                qualified_only=True,
                variables=[VarDecl(sid, ALLOCATION_TYPE, comment=f"共享 EM {sid} 占用与锁定仲裁") for sid in shared_ems],
            )
        )
    if ws.cell.safety_inputs:
        gvls.append(
            StructuredGvl(
                SAFETY_IN_DB,
                "00_Global",
                qualified_only=True,
                variables=[VarDecl(n, st_type(t), comment="安全程序输入（标准程序只读）") for n, t in sorted(ws.cell.safety_inputs.items())],
            )
        )
    if ws.cell.safety_outputs:
        gvls.append(
            StructuredGvl(
                SAFETY_OUT_DB,
                "00_Global",
                qualified_only=True,
                variables=[VarDecl(n, st_type(t), comment="标准程序写给安全程序的许可/请求") for n, t in sorted(ws.cell.safety_outputs.items())],
            )
        )

    telegrams: dict[str, list[VarDecl]] = {}
    for em in em_contexts:
        for dev in em.devices.values():
            pins = {**dev.driver.pins_in, **dev.driver.pins_out}
            for binds in dev.io:
                for pin, ref in binds.items():
                    if ref.startswith("@"):
                        root_db, _, member = ref[1:].partition(".")
                        telegrams.setdefault(root_db, [])
                        if all(v.name != member for v in telegrams[root_db]):
                            telegrams[root_db].append(VarDecl(member, st_type(pins[pin].type)))
    for root_db, vars_list in sorted(telegrams.items()):
        gvls.append(StructuredGvl(root_db, "00_Global", qualified_only=True, variables=vars_list))

    endpoint = ws.effective_profile().get("monitor_endpoint", "")
    diag_vars: list[VarDecl] = []
    if endpoint:
        diag_vars.extend([
            VarDecl("sBuildIdentity", "STRING", comment="本次生成的身份摘要（写进代码，监控比对）"),
            VarDecl("diHeartbeat", "DINT", comment="扫描心跳"),
        ])
    for em in em_contexts:
        sub_diag = f"ST_{DIAG_DB}_{em.st.station}"
        duts.append(
            StructuredDut(
                sub_diag,
                "00_Global",
                [
                    VarDecl("iCurrentStep", "INT", comment="当前步骤"),
                    VarDecl("iState", "INT", comment="0 空闲，1 运行，2 故障"),
                    VarDecl("bFault", "BOOL", comment="有故障"),
                    VarDecl("wBlockCode", "WORD", comment="首出故障编码"),
                    VarDecl("iUnitMode", "INT", comment="Unit 当前模式"),
                    VarDecl("iUnitState", "INT", comment="Unit 当前状态"),
                ],
            )
        )
        diag_vars.append(VarDecl(em.st.station, sub_diag, comment=em.st.name or em.st.station))
    gvls.append(StructuredGvl(DIAG_DB, "00_Global", qualified_only=True, variables=diag_vars))

    # 5. Unit & EM GVLs / POUs / Instance vars
    units_manifest: list[dict[str, Any]] = []
    all_alarms_raw: list[dict[str, Any]] = []

    for ug in unit_groups:
        un = ug.names
        stop_en = "TRUE" if any(em.st.stop_step is not None for em in ug.ems) else "FALSE"
        hold_en = "TRUE" if any(em.uses_hold for em in ug.ems) else "FALSE"
        clr_reset = "TRUE" if all(not em.has_fault for em in ug.ems) else "FALSE"
        gvls.append(
            StructuredGvl(
                un.unit_config,
                un.unit_folder,
                qualified_only=True,
                variables=[
                    VarDecl("autoRun", "BOOL", "TRUE", "没有报警时自动进入 Execute"),
                    VarDecl("stopEnabled", "BOOL", stop_en, "步序有停止路径"),
                    VarDecl("holdEnabled", "BOOL", hold_en, "接受 HMI 的保持命令"),
                    VarDecl("clearOnHostReset", "BOOL", clr_reset, "上位机复位直接当作清除命令"),
                    VarDecl("enabledModes", "WORD", "16#000E", "允许切换的 PackML 模式位掩码"),
                ],
            )
        )
        gvls.append(
            StructuredGvl(
                un.unit_alarms,
                un.unit_folder,
                qualified_only=True,
                variables=[
                    VarDecl("active", "BOOL", comment="有 EM 报了首出故障"),
                    VarDecl("abortRequest", "BOOL", comment="有 EM 要求中止"),
                    VarDecl("stopRequest", "BOOL", comment="有 EM 要求停止"),
                    VarDecl("holdRequest", "BOOL", comment="有 EM 要求保持"),
                    VarDecl("suspendRequest", "BOOL", comment="有 EM 要求挂起"),
                    VarDecl("blockCode", "WORD", comment="首出故障的编码"),
                ],
            )
        )
        gvls.append(
            StructuredGvl(
                un.ems_db,
                un.unit_folder,
                qualified_only=True,
                variables=[
                    VarDecl(em.names.em_member, EM_INTERFACE_TYPE, comment=em.st.name or em.st.station)
                    for em in ug.ems
                ],
            )
        )
        pous.append(
            StructuredPou(
                name=un.unit_init,
                pou_type="program",
                folder=un.unit_folder,
                body=render_stmts([
                    StAssign(f"{un.unit_config}.autoRun", "TRUE"),
                    StAssign(f"{un.unit_config}.stopEnabled", stop_en),
                    StAssign(f"{un.unit_config}.holdEnabled", hold_en),
                    StAssign(f"{un.unit_config}.clearOnHostReset", clr_reset),
                    StAssign(f"{un.unit_config}.enabledModes", "16#000E"),
                    StAssign(f"{un.unit_alarms}.active", "FALSE"),
                    StAssign(f"{un.unit_alarms}.abortRequest", "FALSE"),
                    StAssign(f"{un.unit_alarms}.stopRequest", "FALSE"),
                    StAssign(f"{un.unit_alarms}.holdRequest", "FALSE"),
                    StAssign(f"{un.unit_alarms}.suspendRequest", "FALSE"),
                    StAssign(f"{un.unit_alarms}.blockCode", "16#0000"),
                ]),
            )
        )
        pous.append(_emit_call_unit_pou(ug))
        instance_vars.append(VarDecl(un.call_unit_db, un.call_unit, comment=f"AF instance ({un.unit_folder})"))

        for em in ug.ems:
            n = em.names
            sid = em.st.station
            cn_vars = [
                VarDecl(device.name, _array_st_type(_driver_type(device.driver), device), comment=_device_comment(device))
                for device in em.devices.values()
            ]
            cn_vars.extend(
                VarDecl(f"{SIGNAL_PREFIX}{name}", _signal_type("I", ws.cell.signals[name].type), comment=_sig_label(ws, name))
                for name in em.inputs
            )
            cn_vars.extend(
                VarDecl(f"{SIGNAL_PREFIX}{name}", _signal_type("Q", ws.cell.signals[name].type), comment=_sig_label(ws, name))
                for name in em.outputs
            )
            if not cn_vars:
                cn_vars.append(VarDecl("bReserved", "BOOL", comment="占位（这个 EM 没有 CM）"))
            gvls.append(StructuredGvl(n.control_nodes, n.em_folder, qualified_only=True, variables=cn_vars))

            cfg_vars = [
                VarDecl("isLinked", "BOOL", "TRUE", "EM 是否接入所属 Unit 协同"),
                VarDecl("allowMaintenance", "BOOL", "TRUE", "允许维护模式下执行步序"),
            ]
            for device in em.devices.values():
                pfields, _ = _params_st(em, device)
                if pfields:
                    sub_cfg = f"ST_{n.em_config}_{device.name}"
                    duts.append(StructuredDut(sub_cfg, n.em_folder, pfields))
                    cfg_vars.append(VarDecl(device.name, sub_cfg))
            gvls.append(StructuredGvl(n.em_config, n.em_folder, qualified_only=True, variables=cfg_vars))

            hmi_vars: list[VarDecl] = []
            for device in em.devices.values():
                cmds = _cmd_pins(device.driver)
                if cmds:
                    sub_hmi = f"ST_{n.hmi}_{device.name}"
                    duts.append(StructuredDut(sub_hmi, n.em_folder, [VarDecl(pin, st_type(t)) for pin, t in cmds]))
                    hmi_vars.append(VarDecl(device.name, _array_st_type(sub_hmi, device)))
            for name in _manual_outputs(em):
                sub_sig = f"ST_{n.hmi}_{SIGNAL_PREFIX}{name}"
                duts.append(StructuredDut(sub_sig, n.em_folder, [VarDecl("signal", st_type(ws.cell.signals[name].type))]))
                hmi_vars.append(VarDecl(f"{SIGNAL_PREFIX}{name}", sub_sig))
            sub_sts = f"ST_{n.hmi}_status"
            duts.append(
                StructuredDut(
                    sub_sts,
                    n.em_folder,
                    [
                        VarDecl("stepNo", "INT", comment="当前步骤"),
                        VarDecl("stepName", "WSTRING", comment="当前步骤的名称"),
                        VarDecl("stepState", "INT", comment="0 空闲，1 运行，2 故障"),
                        VarDecl("jobNo", "INT", comment="当前 Job"),
                        VarDecl("alarmActive", "BOOL", comment="有首出故障"),
                    ],
                )
            )
            hmi_vars.append(VarDecl("status", sub_sts))
            gvls.append(StructuredGvl(n.hmi, n.em_folder, qualified_only=True, variables=hmi_vars))

            if em.has_alarm:
                instance_vars.append(VarDecl(n.em_alarms, ALARM_BLOCK, comment=f"AF instance ({n.em_folder})"))
            pous.append(_emit_collect_alarms_pou(em))
            pous.append(_emit_step_to_string_pou(em))
            pous.append(
                StructuredPou(
                    name=n.em_init,
                    pou_type="program",
                    folder=n.em_folder,
                    body=render_stmts([
                        StAssign(f"{n.em_config}.isLinked", "TRUE"),
                        StAssign(f"{n.em_config}.allowMaintenance", "TRUE"),
                        StAssign(f"{n.hmi}.status.stepNo", str(em.st.initial_step)),
                        StAssign(f"{n.hmi}.status.alarmActive", "FALSE"),
                    ]),
                )
            )
            instance_vars.append(VarDecl(n.sequence_db, n.sequence, comment=f"AF instance ({n.em_folder})"))
            instance_vars.append(VarDecl(n.call_equipment_db, n.call_equipment, comment=f"AF instance ({n.em_folder})"))

            all_alarms_raw.extend(dict(item, station_id=sid) for item in em.sc.alarms)
            units_manifest.append({
                "station": sid,
                "role": em.st.role,
                "station_number": em.st.number,
                "station_name": em.st.name or sid,
                "station_type": ws.station_types.get(sid, ""),
                "index": n.index,
                "unit_index": n.index,
                "unit_id": n.effective_unit_id,
                "em_index": n.em_index,
                "em_member": n.em_member,
                "shared": em.st.shared,
                "unit": n.unit,
                "em": n.em,
                "sequence": n.sequence,
                "call_equipment": n.call_equipment,
                "call_unit": n.call_unit,
                "unit_init": n.unit_init,
                "em_init": n.em_init,
                "control_nodes": n.control_nodes,
                "has_alarms": em.has_alarm,
                "jobs": {"Main": 1, **job_numbers(em.st)},
            })

    # 5b. Continuous PID & Multi-Axis PLCopen Motion GVLs/DUTs (00_Global / 01_AF_Types)
    if ws.cell.pid_loops:
        duts.append(
            StructuredDut(
                "ST_AF_PidChannel",
                "01_AF_Types",
                [
                    VarDecl("bEnable", "BOOL", "TRUE", "回路使能"),
                    VarDecl("bManual", "BOOL", "FALSE", "手动切换"),
                    VarDecl("rSetpoint", "REAL", "0.0", "设定值"),
                    VarDecl("rManualOut", "REAL", "0.0", "手动输出"),
                    VarDecl("rKp", "REAL", "1.0", "比例增益"),
                    VarDecl("rTi", "REAL", "10.0", "积分时间 (s)"),
                    VarDecl("rTd", "REAL", "0.0", "微分时间 (s)"),
                    VarDecl("rOutMin", "REAL", "0.0", "输出下限"),
                    VarDecl("rOutMax", "REAL", "100.0", "输出上限"),
                    VarDecl("rSampleTimeS", "REAL", "0.01", "采样周期 (s)"),
                    VarDecl("rOutput", "REAL", "0.0", "控制输出"),
                    VarDecl("rError", "REAL", "0.0", "当前偏差"),
                    VarDecl("bSaturated", "BOOL", "FALSE", "输出限幅饱和"),
                    VarDecl("bFault", "BOOL", "FALSE", "参数配置异常"),
                ],
            )
        )
        gvls.append(
            StructuredGvl(
                "GVL_AF_PID",
                "00_Global",
                qualified_only=True,
                variables=[
                    VarDecl(loop_id, "ST_AF_PidChannel", comment=loop.label or loop_id)
                    for loop_id, loop in sorted(ws.cell.pid_loops.items())
                ],
            )
        )
        for loop_id in sorted(ws.cell.pid_loops):
            instance_vars.append(VarDecl(f"instPID_{loop_id}", "FB_AF_PidLoop", comment="AF PID Loop"))

    if ws.cell.motion_axes:
        duts.append(
            StructuredDut(
                "ST_AF_MotionAxisChannel",
                "01_AF_Types",
                [
                    VarDecl("bPower", "BOOL", "FALSE", "伺服上电"),
                    VarDecl("bHome", "BOOL", "FALSE", "回零命令"),
                    VarDecl("bMoveAbs", "BOOL", "FALSE", "绝对定位"),
                    VarDecl("bSyncEnable", "BOOL", "FALSE", "主从同步使能"),
                    VarDecl("bStop", "BOOL", "FALSE", "停止"),
                    VarDecl("bReset", "BOOL", "FALSE", "故障复位"),
                    VarDecl("rTargetPos", "REAL", "0.0", "目标位置"),
                    VarDecl("rVelocity", "REAL", "100.0", "目标速度"),
                    VarDecl("rGearRatio", "REAL", "1.0", "齿轮比"),
                    VarDecl("iMode", "INT", "0", "0=位置,1=速度,2=齿轮从轴,3=凸轮从轴"),
                    VarDecl("bPowered", "BOOL", "FALSE", "伺服已上电"),
                    VarDecl("bHomed", "BOOL", "FALSE", "已回零"),
                    VarDecl("bInPosition", "BOOL", "FALSE", "到位完成"),
                    VarDecl("bInSync", "BOOL", "FALSE", "同步啮合完成"),
                    VarDecl("bBusy", "BOOL", "FALSE", "执行中"),
                    VarDecl("bError", "BOOL", "FALSE", "轴故障"),
                    VarDecl("rActPos", "REAL", "0.0", "当前位置"),
                ],
            )
        )
        motion_gvl_vars = [
            VarDecl(ax_name, "ST_AF_MotionAxisChannel", comment=ax.label or ax_name)
            for ax_name, ax in sorted(ws.cell.motion_axes.items())
        ]
        for grp_name, grp in sorted(ws.cell.motion_groups.items()):
            motion_gvl_vars.append(VarDecl(f"{grp_name}_SyncOk", "BOOL", "FALSE", grp.label or grp_name))
        gvls.append(StructuredGvl("GVL_AF_Motion", "00_Global", qualified_only=True, variables=motion_gvl_vars))
        for ax_name in sorted(ws.cell.motion_axes):
            instance_vars.append(VarDecl(f"instAxis_{ax_name}", "FB_AF_MotionMultiAxis", comment="AF Motion Axis"))

    # 6. CentralFunctions + Init + Startup + Main (+ Fast PID/Motion task PRGs)
    pous.append(_emit_central_pou(ws, em_contexts, "0" * 64 if endpoint else ""))
    instance_vars.append(VarDecl(CENTRAL_DB, CENTRAL_FB, comment="AF instance (01_CentralFunctions)"))

    cinit_stmts: list[StStmt] = [
        StAssign(f"{DATA_DB}.unitCount", str(len(unit_groups))),
        StAssign(f"{DATA_DB}.startupDone", "TRUE"),
    ]
    if ws.coordination and ws.coordination.restart:
        from plc_engine.af.station.resource_scl import startup as coord_startup

        for line in coord_startup(ws):
            cinit_stmts.append(StRaw(normalize_st_line(line)))
    pous.append(
        StructuredPou(
            name=CENTRAL_INIT_FC,
            pou_type="program",
            folder="01_CentralFunctions",
            body=render_stmts(cinit_stmts),
        )
    )

    gvls.append(
        StructuredGvl(
            name="GVL_AF_Instances",
            folder="00_Global",
            qualified_only=False,
            variables=sorted(instance_vars, key=lambda v: v.name),
        )
    )

    block_groups: dict[str, str] = {}
    for d in duts:
        block_groups[d.name] = d.folder
    for g in gvls:
        block_groups[g.name] = g.folder
    for p in pous:
        block_groups[p.name] = p.folder

    startup_prg, main_prg = _build_runtime_programs(
        block_groups, units_manifest, {v.name for v in instance_vars}
    )
    pous.extend([startup_prg, main_prg])
    block_groups[startup_prg.name] = startup_prg.folder
    block_groups[main_prg.name] = main_prg.folder

    # Merge binding.tasks and cell.tasks, auto-enabling Task_Fast when PID/Motion exists
    configured_tasks: list[dict[str, Any]] = []
    seen_task_names: set[str] = set()
    if binding is not None and getattr(binding, "tasks", None):
        for t in binding.tasks:
            td = t.model_dump() if hasattr(t, "model_dump") else dict(t)
            configured_tasks.append(td)
            seen_task_names.add(str(td.get("name") or ""))
    for ct in getattr(ws.cell, "tasks", ()) or ():
        if ct.name not in seen_task_names:
            default_pou = ct.pou_instance or (
                "PRG_AF_Fast" if ct.role in {"fast", "pid", "motion"} else "PRG_AF_Main"
            )
            td = {
                "name": ct.name,
                "type": ct.type,
                "interval": ct.interval,
                "priority": ct.priority,
                "pou_instance": default_pou,
                **({"startup_pou": "PRG_AF_Startup"} if default_pou == "PRG_AF_Main" else {}),
            }
            configured_tasks.append(td)
            seen_task_names.add(ct.name)

    has_fast_logic = bool(ws.cell.pid_loops or ws.cell.motion_axes)
    if has_fast_logic and not configured_tasks:
        configured_tasks = [
            {
                "name": "Task_Fast",
                "type": "cyclic",
                "interval": "T#2ms",
                "priority": 2,
                "pou_instance": "PRG_AF_Fast",
            },
            {
                "name": "Task_Main",
                "type": "cyclic",
                "interval": "T#10ms",
                "priority": 10,
                "pou_instance": "PRG_AF_Main",
                "startup_pou": "PRG_AF_Startup",
            },
        ]
        seen_task_names.update({"Task_Fast", "Task_Main"})
    elif has_fast_logic and "Task_Fast" not in seen_task_names and all(
        str(t.get("pou_instance") or "") != "PRG_AF_Fast" for t in configured_tasks
    ):
        configured_tasks.insert(
            0,
            {
                "name": "Task_Fast",
                "type": "cyclic",
                "interval": "T#2ms",
                "priority": 2,
                "pou_instance": "PRG_AF_Fast",
            },
        )

    for td in configured_tasks:
        pou_inst = str(td.get("pou_instance") or "")
        if pou_inst and pou_inst not in block_groups:
            fast_stmts: list[StStmt] = [
                StComment(f"High-priority cyclic entry ({td.get('interval', 'T#2ms')})."),
            ]
            for loop_id, loop in sorted(ws.cell.pid_loops.items()):
                fast_stmts.append(StComment(f"PID Loop: {loop_id} ({loop.pv_signal} -> {loop.cv_signal})"))
                fast_stmts.append(
                    StRaw(
                        f"instPID_{loop_id}("
                        f"i_bEnable := GVL_AF_PID.{loop_id}.bEnable, "
                        f"i_bManual := GVL_AF_PID.{loop_id}.bManual, "
                        f"i_rSetpoint := {loop.sp_default:.4f}, "
                        f"i_rProcessValue := {IO_DB}.In.{loop.pv_signal}, "
                        f"i_rManualOut := GVL_AF_PID.{loop_id}.rManualOut, "
                        f"i_rKp := {loop.kp:.4f}, "
                        f"i_rTi := {loop.ti_s:.4f}, "
                        f"i_rTd := {loop.td_s:.4f}, "
                        f"i_rOutMin := {loop.out_min:.4f}, "
                        f"i_rOutMax := {loop.out_max:.4f}, "
                        f"i_rSampleTimeS := {loop.sample_ms / 1000.0:.4f}, "
                        f"o_rOutput => GVL_AF_PID.{loop_id}.rOutput, "
                        f"o_rError => GVL_AF_PID.{loop_id}.rError, "
                        f"o_bSaturated => GVL_AF_PID.{loop_id}.bSaturated, "
                        f"o_bFault => GVL_AF_PID.{loop_id}.bFault);"
                    )
                )
                fast_stmts.append(StAssign(f"{IO_DB}.Out.{loop.cv_signal}", f"GVL_AF_PID.{loop_id}.rOutput"))

            # Execute master / standalone axes before gear/cam slave axes
            mode_num = {"positioning": 0, "velocity": 1, "gear_slave": 2, "cam_slave": 3}
            ordered_axes = sorted(
                ws.cell.motion_axes.items(),
                key=lambda kv: (1 if kv[1].mode in {"gear_slave", "cam_slave"} else 0, kv[1].axis_id, kv[0]),
            )
            for ax_name, ax in ordered_axes:
                master_pos_expr = (
                    f"GVL_AF_Motion.{ax.master_axis}.rActPos"
                    if ax.mode in {"gear_slave", "cam_slave"} and ax.master_axis
                    else "0.0"
                )
                fast_stmts.append(StComment(f"Motion Axis #{ax.axis_id}: {ax_name} (mode={ax.mode})"))
                fast_stmts.append(
                    StRaw(
                        f"instAxis_{ax_name}("
                        f"i_bPower := GVL_AF_Motion.{ax_name}.bPower, "
                        f"i_bHome := GVL_AF_Motion.{ax_name}.bHome, "
                        f"i_bMoveAbs := GVL_AF_Motion.{ax_name}.bMoveAbs, "
                        f"i_bSyncEnable := GVL_AF_Motion.{ax_name}.bSyncEnable, "
                        f"i_bStop := GVL_AF_Motion.{ax_name}.bStop, "
                        f"i_bReset := GVL_AF_Motion.{ax_name}.bReset, "
                        f"i_rTargetPos := GVL_AF_Motion.{ax_name}.rTargetPos, "
                        f"i_rVelocity := GVL_AF_Motion.{ax_name}.rVelocity, "
                        f"i_rMasterPos := {master_pos_expr}, "
                        f"i_rGearRatio := {ax.gear_ratio:.4f}, "
                        f"i_iMode := {mode_num.get(ax.mode, 0)}, "
                        f"o_bPowered => GVL_AF_Motion.{ax_name}.bPowered, "
                        f"o_bHomed => GVL_AF_Motion.{ax_name}.bHomed, "
                        f"o_bInPosition => GVL_AF_Motion.{ax_name}.bInPosition, "
                        f"o_bInSync => GVL_AF_Motion.{ax_name}.bInSync, "
                        f"o_bBusy => GVL_AF_Motion.{ax_name}.bBusy, "
                        f"o_bError => GVL_AF_Motion.{ax_name}.bError, "
                        f"o_rActPos => GVL_AF_Motion.{ax_name}.rActPos);"
                    )
                )
            for grp_name, grp in sorted(ws.cell.motion_groups.items()):
                terms = [f"GVL_AF_Motion.{ax_n}.bPowered" for ax_n in grp.axes]
                for ax_n in grp.axes:
                    if ws.cell.motion_axes[ax_n].mode in {"gear_slave", "cam_slave"}:
                        terms.append(f"GVL_AF_Motion.{ax_n}.bInSync")
                fast_stmts.append(StAssign(f"GVL_AF_Motion.{grp_name}_SyncOk", " AND ".join(terms)))

            if not (ws.cell.pid_loops or ws.cell.motion_axes):
                fast_stmts.append(
                    StComment("Reads latched IoImage.In / safety feedback without perturbing Task_Main scan state.")
                )
            fast_prg = StructuredPou(
                name=pou_inst,
                pou_type="program",
                folder="01_CentralFunctions",
                body=render_stmts(fast_stmts),
            )
            pous.append(fast_prg)
            block_groups[fast_prg.name] = fast_prg.folder

    # 7. Alarms & Signals tables matching Siemens schema
    alarms: list[dict[str, Any]] = []
    seen_alm: set[tuple[Any, ...]] = set()
    for item in all_alarms_raw:
        key = tuple(item[name] for name in ("where", "component", "problem", "station"))
        if key not in seen_alm:
            seen_alm.add(key)
            alarms.append(dict(item, id=f"A{len(alarms) + 1:02d}"))

    has_device_meta = any(
        any(dev.device_ids) or any(dev.locations)
        for em in em_contexts
        for dev in em.devices.values()
        if dev.name != "Req"
    ) or any(st.role == "process" for st in ws.stations.values())
    alarms_for_file = (
        alarms
        if has_device_meta
        else [
            {
                k: a[k]
                for k in ("where", "component", "component_no", "problem", "problem_no", "station", "reaction", "station_id", "id")
                if k in a
            }
            for a in alarms
        ]
    )
    alarms_csv = _csv(
        ["报警", "工位", "执行元件", "元件号", "问题", "问题号", "触发位置", "Unit 反应"],
        [
            [
                a["id"],
                a["station"],
                a["component"],
                a["component_no"],
                a["problem"],
                a["problem_no"],
                a["where"],
                REACTION_LABEL[a["reaction"]],
            ]
            for a in alarms
        ],
    )
    alarms_json = json.dumps(alarms_for_file, ensure_ascii=False, indent=2) + "\n"
    names = ws.cell.stations
    signals_csv = _csv(
        ["信号", "方向", "类型", "工位", "执行元件", "说明", "地址"],
        [
            [name, sg.dir, sg.type, names.get(sg.station, sg.station), sg.component, sg.label, sg.address]
            for name, sg in ws.cell.signals.items()
        ],
    )

    return {
        "duts": duts,
        "gvls": gvls,
        "pous": pous,
        "block_groups": block_groups,
        "units": units_manifest,
        "alarms": alarms,
        "alarms_csv": alarms_csv,
        "alarms_json": alarms_json,
        "signals_csv": signals_csv,
        "tasks": configured_tasks,
        "build_source_map": lambda st_files: _emit_native_source_map(ws, st_files, ws.spec_hash()),
    }
