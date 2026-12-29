"""Passive AF V3.0 SCL block, UDT, DB, and Init FC builders."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from . import expr
from .scope import (
    ALLOCATION_DB,
    ALLOCATION_TYPE,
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
    IO_FC,
    RELATIONS_DB,
    SAFETY_IN_DB,
    SAFETY_OUT_DB,
    SIGNAL_PREFIX,
    UNIT_COMMANDS_TYPE,
    UNIT_STATUS_TYPE,
    UNITS_DB,
    array_type,
    decl,
    global_db,
    is_literal,
    logic_block,
    scl,
    scl_type,
    struct,
    udt,
)
from .spec import DevUse, DriverSpec, SpecError, Workspace, check_identifier

if TYPE_CHECKING:
    from .frame import Em, UnitGroup

HMI_STATUS = "status"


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


def _host_cmd_init(init_val: Any) -> str:
    if init_val is None or init_val == "":
        return ""
    if isinstance(init_val, bool):
        return "TRUE" if init_val else "FALSE"
    return str(init_val)


def host_db(ws: Workspace) -> str:
    cmd_fields = [decl(n, "Bool", HOST_LABEL[n]) for n in HOST_EDGE]
    for name, cmd_spec in ws.cell.host.cmds.items():
        if name in HOST_EDGE:
            continue
        comment = cmd_spec.comment or name
        if cmd_spec.offset:
            comment = f"{comment} (offset {cmd_spec.offset})"
        cmd_fields.append(decl(name, scl_type(cmd_spec.type), comment, _host_cmd_init(cmd_spec.init)))
    members = [
        *struct("Cmd", cmd_fields),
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
    linked_targets = {link.target for link in ws.cell.links.values()}
    lines.extend(decl(f"Unlinked_{sid}_{name}", port.type, "未接入调度的可选输入")
                 for sid, station in sorted(ws.stations.items()) if not station.reserved
                 for name, port in station.ports.items()
                 if port.direction == "in" and f"{sid}.{name}" not in linked_targets)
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


def _ext_db_type(raw_type: str) -> str:
    typ = raw_type.strip()
    if not typ:
        return "Bool"
    if typ.startswith('"') or " " in typ or "[" in typ:
        return typ
    return scl_type(typ)


def _iter_external_db_fields(db_spec: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    """Extract (name, scl_type, comment, init) from a cell.external_dbs entry."""
    raw = db_spec.get("fields")
    if raw is None:
        raw = db_spec.get("members")
    out: list[tuple[str, str, str, str]] = []
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, list):
        items = [
            (str(item.get("name") or ""), item)
            for item in raw
            if isinstance(item, dict) and item.get("name")
        ]
    else:
        meta_keys = {"name", "title", "comment", "description", "optimized", "db_number", "source_file", "schema", "block_type", "udt"}
        items = [(k, v) for k, v in db_spec.items() if k not in meta_keys]
    for fname, fspec in items:
        if not fname:
            continue
        if isinstance(fspec, str):
            out.append((str(fname), _ext_db_type(fspec), "", ""))
        elif isinstance(fspec, dict):
            ftype = _ext_db_type(str(fspec.get("type") or "Bool"))
            fcomment = str(fspec.get("comment") or fspec.get("label") or "")
            finit = _host_cmd_init(fspec.get("init") if "init" in fspec else fspec.get("default"))
            out.append((str(fname), ftype, fcomment, finit))
    return out


def telegram_dbs(ems: list[Em]) -> dict[str, list[str]]:
    """Telegram data blocks referenced with ``@DB.Member`` and declared ``cell.external_dbs``."""
    roots: dict[str, dict[str, str]] = {}
    for em in ems:
        for device in em.devices.values():
            for binds in device.io:
                for pin, ref in binds.items():
                    if ref.startswith("@"):
                        root, _, member = ref[1:].partition(".")
                        typ = device.driver.pins_in[pin].type if pin in device.driver.pins_in else device.driver.pins_out[pin].type
                        roots.setdefault(root, {})[member] = f"{member} : \"{typ}\";"
    if ems:
        for db_name, db_spec in sorted((ems[0].ws.cell.external_dbs or {}).items()):
            if not isinstance(db_spec, dict):
                continue
            bucket = roots.setdefault(db_name, {})
            for fname, ftype, fcomment, finit in _iter_external_db_fields(db_spec):
                if fname not in bucket:
                    bucket[fname] = decl(fname, ftype, fcomment, finit)
            if not bucket:
                bucket["bReserved"] = decl("bReserved", "Bool", "占位")
    return {root: [line for _, line in sorted(members.items())] for root, members in roots.items()}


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
