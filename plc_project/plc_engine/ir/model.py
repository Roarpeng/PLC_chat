"""Vendor-neutral Automation Framework Intermediate Representation (AF-IR v1).

Zero FastAPI, zero LLM, zero vendor-specific syntax (no S7_Optimized_Access, no OB numbers,
no %IX/%QX dialect). Carries complete typed expressions, step state machines, guards,
alarms, and device actions so both Siemens and CODESYS backends compile directly from IR.
"""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any

from plc_engine.af.station import expr


@dataclass(frozen=True)
class IrAlarm:
    component: str
    problem: str
    station: str = ""
    extra: str = ""
    reaction: str | None = None
    device: str = ""


@dataclass(frozen=True)
class IrStatement:
    kind: str  # "set" | "call" | "if"
    set_target: str | None = None
    set_target_expr: tuple | None = None
    value: Any = None
    value_expr: tuple | None = None
    call_device: str | None = None
    call_action: str | None = None
    index_expr: tuple | None = None
    args: tuple[Any, ...] = ()
    args_exprs: tuple[tuple, ...] = ()
    if_cond: str | None = None
    if_expr: tuple | None = None
    body: tuple[IrStatement, ...] = ()


@dataclass(frozen=True)
class IrHandler:
    cond: str
    cond_expr: tuple
    do_stmts: tuple[IrStatement, ...] = ()
    goto: int | None = None
    call: str | None = None
    return_step: int | None = None
    alarm: IrAlarm | None = None


@dataclass(frozen=True)
class IrTimeout:
    alarm: IrAlarm
    goto: int | None = None


@dataclass(frozen=True)
class IrDevice:
    name: str
    driver: str
    label: str
    is_array: bool
    count: int | None
    io_bindings: tuple[tuple[str, str], ...]
    params: tuple[tuple[str, Any], ...] = ()
    device_ids: tuple[str, ...] = ()
    locations: tuple[str, ...] = ()
    component: str = ""
    instance_io_bindings: tuple[tuple[tuple[str, str], ...], ...] = ()


@dataclass(frozen=True)
class IrStep:
    step: int
    name: str
    next_step: int | None
    timeout_ms: int | None
    stable_ms: int
    has_wait: bool
    has_do: bool
    no_guard: bool
    requirement: str = ""
    wait: str = ""
    wait_expr: tuple | None = None
    stable: str = ""
    stable_expr: tuple | None = None
    after: str = ""
    after_expr: tuple | None = None
    do_stmts: tuple[IrStatement, ...] = ()
    then_stmts: tuple[IrStatement, ...] = ()
    on_timeout: IrTimeout | None = None
    call_seq: str | None = None
    is_return: bool = False
    tool_on: bool = False
    handlers: tuple[IrHandler, ...] = ()


@dataclass(frozen=True)
class IrStation:
    station_id: str
    number: int
    name: str
    role: str
    stop_step: int | None
    reserved: bool
    devices: tuple[IrDevice, ...]
    steps: tuple[IrStep, ...]
    guard_count: int
    ports: tuple[tuple[str, str], ...]
    unit_group: str = ""
    unit_index: int = 1
    em_index: int = 1
    fault_step: int | None = None
    initial_step: int = 0
    unlinked_allowed: bool = False
    shared: bool = False
    vars: tuple[tuple[str, str, str], ...] = ()
    sequences: tuple[tuple[str, int], ...] = ()
    guards: tuple[IrHandler, ...] = ()
    tool_signal: str = ""
    tool_allow: str = ""
    tool_allow_expr: tuple | None = None
    task_var: str = ""
    request_var: str = ""
    port_specs: tuple[tuple[str, str, str, str], ...] = ()
    reset_step: int | None = None
    start_step: int | None = None
    hold_step: int | None = None
    suspend_step: int | None = None
    complete_step: int | None = None


@dataclass(frozen=True)
class IrSignal:
    name: str
    direction: str
    sig_type: str
    address: str
    station: int | str
    component: str
    label: str
    owner_station: str = ""


@dataclass(frozen=True)
class IrPidLoop:
    loop_id: str
    station: str
    pv_signal: str
    cv_signal: str
    sp_default: float
    kp: float
    ti_s: float
    td_s: float
    out_min: float
    out_max: float
    sample_ms: int
    task: str
    label: str = ""


@dataclass(frozen=True)
class IrMotionAxis:
    name: str
    station: str
    axis_id: int
    mode: str
    master_axis: str
    gear_ratio: float
    max_velocity: float
    max_accel: float
    units: str
    task: str
    label: str = ""


@dataclass(frozen=True)
class IrMotionGroup:
    name: str
    station: str
    axes: tuple[str, ...]
    interpolation: str
    task: str
    label: str = ""


@dataclass(frozen=True)
class IrTask:
    name: str
    task_type: str
    interval: str
    priority: int
    pou_instance: str
    role: str


@dataclass(frozen=True)
class AfProjectIR:
    schema: str
    cell_name: str
    af_version: str
    stations: tuple[IrStation, ...]
    signals: tuple[IrSignal, ...]
    links: tuple[tuple[str, str, str], ...]
    handshakes: tuple[str, ...]
    params: tuple[tuple[str, str, str, str], ...] = ()
    components: tuple[tuple[str, str, int], ...] = ()
    problems: tuple[tuple[str, int], ...] = ()
    host_status: tuple[tuple[str, str, str, str, str], ...] = ()
    pid_loops: tuple[IrPidLoop, ...] = ()
    motion_axes: tuple[IrMotionAxis, ...] = ()
    motion_groups: tuple[IrMotionGroup, ...] = ()
    tasks: tuple[IrTask, ...] = ()
    handshake_specs: tuple[tuple[str, str, str, str, str, str, str, str], ...] = ()
    safety_inputs: tuple[tuple[str, str], ...] = ()
    safety_outputs: tuple[tuple[str, str], ...] = ()
    allocations: tuple[tuple[str, tuple[str, ...]], ...] = ()
    coordination: dict[str, Any] | None = None
    source_files: tuple[tuple[str, str], ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def ir_hash(self) -> str:
        """Hardware-orthogonal SHA-256 over the logical IR (ignores physical IO addresses & source_files)."""
        payload = asdict(self)
        payload.pop("source_files", None)
        payload.pop("metadata", None)
        for empty_key in (
            "pid_loops",
            "motion_axes",
            "motion_groups",
            "tasks",
            "handshake_specs",
            "safety_inputs",
            "safety_outputs",
            "allocations",
            "coordination",
        ):
            if not payload.get(empty_key):
                payload.pop(empty_key, None)
        for sig in payload.get("signals", ()):
            sig["address"] = ""
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _parse_expr_opt(raw: Any) -> tuple | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool):
        return ("lit", "TRUE" if raw else "FALSE")
    if isinstance(raw, (int, float)):
        return ("lit", str(raw))
    return expr.parse(str(raw))


def _lower_alarm(alarm: Any) -> IrAlarm | None:
    if alarm is None:
        return None
    return IrAlarm(
        component=str(alarm.component),
        problem=str(alarm.problem),
        station=str(alarm.station) if alarm.station != "" else "",
        extra=str(alarm.extra) if alarm.extra is not None else "",
        reaction=alarm.reaction,
        device=str(getattr(alarm, "device", "") or ""),
    )


def _lower_stmts(stmts: tuple[Any, ...]) -> tuple[IrStatement, ...]:
    out: list[IrStatement] = []
    for s in stmts:
        if s.call is not None:
            dev, _, act = s.call.partition(".")
            out.append(
                IrStatement(
                    kind="call",
                    call_device=dev,
                    call_action=act,
                    index_expr=_parse_expr_opt(s.index),
                    args=tuple(s.args),
                    args_exprs=tuple(_parse_expr_opt(a) or ("lit", str(a)) for a in s.args),
                )
            )
        elif s.set is not None:
            out.append(
                IrStatement(
                    kind="set",
                    set_target=str(s.set),
                    set_target_expr=expr.parse(str(s.set)),
                    value=s.value,
                    value_expr=_parse_expr_opt(s.value),
                )
            )
        elif s.if_ is not None:
            out.append(
                IrStatement(
                    kind="if",
                    if_cond=str(s.if_),
                    if_expr=expr.parse(str(s.if_)),
                    body=_lower_stmts(s.do),
                )
            )
    return tuple(out)


def _lower_handlers(handlers: tuple[Any, ...]) -> tuple[IrHandler, ...]:
    return tuple(
        IrHandler(
            cond=str(h.if_),
            cond_expr=expr.parse(str(h.if_)),
            do_stmts=_lower_stmts(h.do),
            goto=h.goto,
            call=h.call,
            return_step=h.return_,
            alarm=_lower_alarm(h.alarm),
        )
        for h in handlers
    )


def extract_af_ir(ws: Any) -> AfProjectIR:
    """Build a deterministic vendor-neutral compiler AfProjectIR from a validated AF Workspace."""
    from plc_engine.af.station.scope import station_names

    names_map = station_names(ws)
    stations: list[IrStation] = []
    for sid in sorted(ws.stations):
        st = ws.stations[sid]
        sn = names_map[sid]
        st_plans = (ws.plans or {}).get(sid, {}) if hasattr(ws, "plans") else {}
        devices: list[IrDevice] = []
        for dev_name in sorted(st.devices):
            dev = st.devices[dev_name]
            planned = st_plans.get(dev_name)
            if planned is not None:
                all_io = tuple(tuple(sorted((str(k), str(v)) for k, v in binds.items())) for binds in planned.io)
                io_pairs = all_io[0] if all_io else ()
                dev_ids = tuple(planned.device_ids)
                locs = tuple(planned.locations)
                comp = str(planned.component or dev.component or "")
            else:
                if isinstance(dev.io, dict):
                    io_pairs = tuple(sorted((k, str(v)) for k, v in dev.io.items()))
                    all_io = (io_pairs,)
                elif isinstance(dev.io, list) and dev.io:
                    all_io = tuple(tuple(sorted((str(k), str(v)) for k, v in binds.items())) for binds in dev.io)
                    io_pairs = all_io[0]
                else:
                    io_pairs = ()
                    all_io = ()
                dev_ids = tuple(dev.device_id) if isinstance(dev.device_id, tuple) else ((dev.device_id,) if dev.device_id else ())
                locs = tuple(dev.location) if isinstance(dev.location, tuple) else ((dev.location,) if dev.location else ())
                comp = str(dev.component or "")
            devices.append(
                IrDevice(
                    name=dev_name,
                    driver=dev.driver,
                    label=dev.label or dev_name,
                    is_array=dev.count is not None,
                    count=dev.count,
                    io_bindings=io_pairs,
                    params=tuple(sorted((str(k), v) for k, v in (dev.params or {}).items())),
                    device_ids=dev_ids,
                    locations=locs,
                    component=comp,
                    instance_io_bindings=all_io,
                )
            )
        steps = tuple(
            IrStep(
                step=s.step,
                name=s.name,
                next_step=s.next,
                timeout_ms=s.timeout_ms,
                stable_ms=s.stable_ms or 0,
                has_wait=bool(s.wait),
                has_do=bool(s.do),
                no_guard=bool(s.no_guard),
                requirement=s.requirement or "",
                wait=s.wait or "",
                wait_expr=_parse_expr_opt(s.wait),
                stable=s.stable or "",
                stable_expr=_parse_expr_opt(s.stable),
                after=s.after or "",
                after_expr=_parse_expr_opt(s.after),
                do_stmts=_lower_stmts(s.do),
                then_stmts=_lower_stmts(s.then),
                on_timeout=(
                    IrTimeout(alarm=_lower_alarm(s.on_timeout.alarm), goto=s.on_timeout.goto)  # type: ignore[arg-type]
                    if s.on_timeout is not None
                    else None
                ),
                call_seq=s.call,
                is_return=bool(s.return_),
                tool_on=bool(s.tool_on),
                handlers=_lower_handlers(s.when),
            )
            for s in st.steps
        )
        ports = tuple(sorted((k, v.direction) for k, v in (st.ports or {}).items()))
        port_specs = tuple(
            sorted(
                (k, v.direction, v.type, v.label or "")
                for k, v in (st.ports or {}).items()
            )
        )
        stations.append(
            IrStation(
                station_id=st.station,
                number=st.number,
                name=st.name or st.station,
                role=st.role or "station",
                stop_step=st.stop_step,
                reserved=bool(st.reserved),
                devices=tuple(devices),
                steps=steps,
                guard_count=len(st.guards or ()),
                ports=ports,
                unit_group=sn.unit,
                unit_index=sn.index,
                em_index=sn.em_index,
                fault_step=st.fault_step,
                initial_step=st.initial_step,
                unlinked_allowed=bool(st.unlinked_allowed),
                shared=bool(st.shared),
                vars=tuple(sorted((k, str(v), "") for k, v in (st.vars or {}).items())),
                sequences=tuple(sorted((k, int(v)) for k, v in (st.sequences or {}).items())),
                guards=_lower_handlers(st.guards),
                tool_signal=st.tool.signal if st.tool is not None else "",
                tool_allow=st.tool.allow if st.tool is not None else "",
                tool_allow_expr=_parse_expr_opt(st.tool.allow) if st.tool is not None and st.tool.allow else None,
                task_var=str(st.task_var or ""),
                request_var=str(st.request_var or ""),
                port_specs=port_specs,
                reset_step=st.reset_step,
                start_step=st.start_step,
                hold_step=st.hold_step,
                suspend_step=st.suspend_step,
                complete_step=st.complete_step,
            )
        )

    signals = tuple(
        IrSignal(
            name=name,
            direction=sig.dir,
            sig_type=sig.type or "Bool",
            address=sig.address or "",
            station=sig.station,
            component=sig.component or "",
            label=sig.label or "",
            owner_station=str(sig.owner_station or ""),
        )
        for name, sig in sorted(ws.cell.signals.items())
    )
    links = tuple(
        sorted((k, lk.source, lk.target) for k, lk in (ws.cell.links or {}).items())
    )
    handshakes = tuple(sorted((ws.cell.handshakes or {}).keys()))
    handshake_specs = tuple(
        sorted(
            (
                hs_id,
                hs.relation,
                hs.request,
                hs.ack,
                hs.request_hold,
                hs.request_reset,
                hs.ack_reset,
                hs.next_accept,
            )
            for hs_id, hs in (ws.cell.handshakes or {}).items()
        )
    )
    safety_inputs = tuple(sorted((str(k), str(v)) for k, v in (ws.cell.safety_inputs or {}).items()))
    safety_outputs = tuple(sorted((str(k), str(v)) for k, v in (ws.cell.safety_outputs or {}).items()))
    allocations = tuple(sorted((str(k), tuple(str(x) for x in v)) for k, v in (ws.cell.allocations or {}).items()))
    coordination = copy.deepcopy(ws.cell.coordination) if ws.cell.coordination is not None else None
    params = tuple(
        sorted((k, p.type, p.default, p.label or "") for k, p in (ws.cell.params or {}).items())
    )
    components = tuple(
        sorted((k, str(c.station), int(c.number)) for k, c in (ws.cell.components or {}).items())
    )
    problems = tuple(sorted((k, int(v)) for k, v in (ws.cell.problems or {}).items()))
    host_status = tuple(
        sorted(
            (k, s.type, s.value, s.label or "", str(s.owner_station or ""))
            for k, s in (ws.cell.host.status or {}).items()
        )
    )
    src_rels = ["af-driver-registry.yaml", "cell.yaml", *ws.station_rel_paths(), *ws.binding_rel_paths()]
    source_files = tuple((rel, ws.read_text(rel)) for rel in src_rels)
    pid_loops = tuple(
        IrPidLoop(
            loop_id=lid,
            station=loop.station,
            pv_signal=loop.pv_signal,
            cv_signal=loop.cv_signal,
            sp_default=float(loop.sp_default),
            kp=float(loop.kp),
            ti_s=float(loop.ti_s),
            td_s=float(loop.td_s),
            out_min=float(loop.out_min),
            out_max=float(loop.out_max),
            sample_ms=int(loop.sample_ms),
            task=loop.task,
            label=loop.label,
        )
        for lid, loop in sorted((ws.cell.pid_loops or {}).items())
    )
    motion_axes = tuple(
        IrMotionAxis(
            name=ax_name,
            station=ax.station,
            axis_id=int(ax.axis_id),
            mode=ax.mode,
            master_axis=ax.master_axis,
            gear_ratio=float(ax.gear_ratio),
            max_velocity=float(ax.max_velocity),
            max_accel=float(ax.max_accel),
            units=ax.units,
            task=ax.task,
            label=ax.label,
        )
        for ax_name, ax in sorted((ws.cell.motion_axes or {}).items())
    )
    motion_groups = tuple(
        IrMotionGroup(
            name=g_name,
            station=grp.station,
            axes=tuple(grp.axes),
            interpolation=grp.interpolation,
            task=grp.task,
            label=grp.label,
        )
        for g_name, grp in sorted((ws.cell.motion_groups or {}).items())
    )
    ir_tasks = tuple(
        IrTask(
            name=t.name,
            task_type=t.type,
            interval=t.interval,
            priority=int(t.priority),
            pou_instance=t.pou_instance,
            role=t.role,
        )
        for t in (ws.cell.tasks or ())
    )
    return AfProjectIR(
        schema="opencontrol-af-ir/1",
        cell_name=ws.cell.name,
        af_version=ws.cell.af_version,
        stations=tuple(stations),
        signals=signals,
        links=links,
        handshakes=handshakes,
        handshake_specs=handshake_specs,
        safety_inputs=safety_inputs,
        safety_outputs=safety_outputs,
        allocations=allocations,
        coordination=coordination,
        params=params,
        components=components,
        problems=problems,
        host_status=host_status,
        pid_loops=pid_loops,
        motion_axes=motion_axes,
        motion_groups=motion_groups,
        tasks=ir_tasks,
        source_files=source_files,
    )
