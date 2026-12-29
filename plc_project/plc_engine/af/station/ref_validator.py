"""Cross-file reference, driver, IO polarity, and handshake semantic validation."""
from __future__ import annotations

import re
from collections import deque
from typing import TYPE_CHECKING

from . import expr
from .schema_models import (
    _DEVICE_ID_RE,
    _INT_TYPES,
    _IO_ADDRESS_RE,
    _IO_DATA_TYPES,
    _PHYSICAL_INPUT_DRIVERS,
    RESERVED,
    SCL_TYPES,
    AlarmRef,
    DevUse,
    DriverSpec,
    Handler,
    HandshakeSpec,
    PortSpec,
    SpecError,
    Statement,
    Station,
    _all_station_port_writes,
    _infer_expr_type,
    _infer_value_type,
    _port_polarities,
    _statement_port_events,
    _type_compatible,
    check_identifier,
    find_io_overlaps,
    parse_io_address,
    plan_devices,
)

if TYPE_CHECKING:
    from .spec import Workspace


def validate_workspace(ws: Workspace) -> None:
    from . import graph

    for sid, st in sorted(ws.stations.items()):
        check_identifier(sid, f"{ws.station_files[sid]} 工站 {sid}", file=ws.station_files[sid], station=sid)
    check_cell(ws)
    from .scope import station_names

    station_names(ws)
    ws.plans = {sid: plan_devices(ws, st, file=ws.station_files[sid]) for sid, st in sorted(ws.stations.items())}
    check_device_ids(ws)
    check_multi_writers(ws)
    check_process_stations(ws)
    for sid, st in sorted(ws.stations.items()):
        graph.check_graph(st, file=ws.station_files[sid])
    check_stations_semantics(ws)
    check_handshakes_behavior(ws)
    check_continuous_and_motion(ws)
    from .coordination import validate
    ws.coordination=validate(ws,ws.cell.coordination)


def check_device_ids(ws: Workspace) -> None:
    """Verify global uniqueness and format of every declared physical device_id."""
    seen: dict[str, tuple[str, str]] = {}
    for sid, devices in sorted(ws.plans.items()):
        sfile = ws.station_files[sid]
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


def check_process_stations(ws: Workspace) -> None:
    """调度节点只做协调：它通过端口请求物理工位，不能自己拥有物理执行机构或底层现场 IO 设备。

    和机器人控制器之间的报文（UDT）不算物理现场设备：机器人作业等纯粹顶层协调通信可保留。
    """
    for sid, st in sorted(ws.stations.items()):
        if st.role != "process":
            continue
        if st.tool is not None:
            raise SpecError(
                f"{sid}: 调度工站不能配置物理扳机输出 tool（{st.tool.signal}）。调度节点只通过端口请求物理工位。",
                code="process_owns_device",
                file=ws.station_files[sid],
                station=sid,
            )
        for name, dev in ws.plans[sid].items():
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
                file=ws.station_files[sid],
                station=sid,
            )


def check_registry(ws: Workspace) -> dict[str, DriverSpec]:
    by_block: dict[str, DriverSpec] = {}
    for key, driver in ws.registry.drivers.items():
        where = f"af-driver-registry.yaml 驱动 {key}"
        check_identifier(key, where, file="af-driver-registry.yaml")
        check_identifier(driver.block, where, file="af-driver-registry.yaml")
        if driver.archetype not in ws.registry.archetypes:
            raise SpecError(f"{where}: 范式 {driver.archetype} 不在列表里", code="invalid_archetype", file="af-driver-registry.yaml")
        if not ws.driver_source_path(driver.source, "siemens").is_file():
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


def check_cell(ws: Workspace) -> None:
    cell, where = ws.cell, "cell.yaml"
    check_identifier(cell.name, where, file="cell.yaml")
    for name, param in cell.params.items():
        check_identifier(name, f"{where} 参数 {name}", file="cell.yaml")
        if param.type not in SCL_TYPES:
            raise SpecError(f"{where}: 参数 {name} 的类型 {param.type} 不支持", code="unsupported_type", file="cell.yaml")
    seen: set[tuple[int, int]] = set()
    for name, component in cell.components.items():
        # ws 的工位号在报警时才知道，这里不查；dock 的合法性在报警引用处查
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
    target_family = (
        ws.active_binding.target
        if getattr(ws, "active_binding", None) is not None
        else (cell.profile.get("target_family") or "any")
    )
    io_entries: list[tuple[str, str, str]] = []
    seen_tags: dict[str, str] = {}
    for name, signal in cell.signals.items():
        check_identifier(name, f"{where} 信号 {name}", file="cell.yaml")
        if signal.type not in SCL_TYPES:
            raise SpecError(f"{where}: 信号 {name} 的类型 {signal.type} 不支持", code="unsupported_type", file="cell.yaml")
        if signal.station not in cell.stations or signal.component not in cell.components:
            raise SpecError(f"{where}: 信号 {name} 的工位或执行元件没有定义", code="dangling_ref", file="cell.yaml")
        addr = signal.address.strip()
        if addr:
            try:
                parsed_addr = parse_io_address(addr, target_family=target_family)
            except SpecError as exc:
                raise SpecError(
                    f"{where}: 信号 {name} 的物理地址 {signal.address!r} 不合法: {exc}",
                    code="invalid_io_address",
                    file="cell.yaml",
                ) from None
            if parsed_addr["area"] != signal.dir:
                raise SpecError(
                    f"{where}: 信号 {name} 方向为 {signal.dir}，不能绑定地址 {signal.address}",
                    code="io_direction_mismatch",
                    file="cell.yaml",
                )
            io_entries.append((name, signal.dir, addr))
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
            if len(ws.stations) > 1 and not signal.owner_station:
                raise SpecError(f"{where}: 多工站输出 {name} 必须指定 owner_station", code="missing_owner", file="cell.yaml")
            if signal.owner_station and signal.owner_station not in ws.stations:
                raise SpecError(f"{where}: 输出 {name} 的写入工站不存在", code="dangling_ref", file="cell.yaml", station=signal.owner_station)
    overlaps = find_io_overlaps(io_entries, target_family=target_family)
    if overlaps:
        first_ov = overlaps[0]
        raise SpecError(
            f"{where}: {first_ov['message']}",
            code="duplicate_io_address" if first_ov["exact_duplicate"] else "io_address_overlap",
            file="cell.yaml",
        )
    for s_field, s_type in {**cell.safety_inputs, **cell.safety_outputs}.items():
        check_identifier(s_field, f"{where} 安全接口 {s_field}", file="cell.yaml")
        if s_type not in SCL_TYPES:
            raise SpecError(f"{where}: 安全接口 {s_field} 的类型 {s_type} 不支持", code="unsupported_type", file="cell.yaml")
    for em_sid, clients in cell.allocations.items():
        if em_sid not in ws.stations:
            raise SpecError(f"{where}: 共享分配工站 {em_sid} 不存在", code="dangling_ref", file="cell.yaml")
        for client_sid in clients:
            if client_sid not in ws.stations:
                raise SpecError(f"{where}: 共享分配请求方 {client_sid} 不存在", code="dangling_ref", file="cell.yaml")
    for field, cmd_spec in cell.host.cmds.items():
        check_identifier(field, f"{where} 上位机命令 {field}", file="cell.yaml")
        if cmd_spec.type not in SCL_TYPES:
            raise SpecError(f"{where}: 上位机命令 {field} 的类型 {cmd_spec.type} 不支持", code="unsupported_type", file="cell.yaml")
    for field, status in cell.host.status.items():
        check_identifier(field, f"{where} 上位机状态 {field}", file="cell.yaml")
        if status.type not in SCL_TYPES:
            raise SpecError(f"{where}: 上位机状态 {field} 的类型 {status.type} 不支持", code="unsupported_type", file="cell.yaml")
        if status.owner_station and status.owner_station not in ws.stations:
            raise SpecError(f"{where}: 上位机状态 {field} 的归属工站 {status.owner_station} 不存在", code="dangling_ref", file="cell.yaml", station=status.owner_station)
    seen_unit_em: set[tuple[str, int]] = set()
    for station in ws.stations.values():
        sfile = ws.station_files[station.station]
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
    if len(ws.stations) > 1:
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
        if owner and owner not in ws.stations:
            raise SpecError(f"cell.yaml: 汇总工站 {owner} 不存在", code="dangling_ref", file="cell.yaml", station=owner)
    linked_inputs: set[str] = set()
    for link_id, link in cell.links.items():
        check_identifier(link_id, f"cell.yaml 关系 {link_id}", file="cell.yaml", link_id=link_id)
        endpoints: list[PortSpec] = []
        for endpoint, direction in ((link.source, "out"), (link.target, "in")):
            parts = endpoint.split(".")
            if len(parts) != 2 or parts[0] not in ws.stations:
                raise SpecError(
                    f"关系 {link_id}: 端点 {endpoint} 不存在",
                    code="dangling_ref",
                    file="cell.yaml",
                    station=parts[0] if parts else "",
                    port=parts[1] if len(parts) == 2 else endpoint,
                    link_id=link_id,
                )
            port = ws.stations[parts[0]].ports.get(parts[1])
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
    for station in ws.stations.values():
        sfile = ws.station_files[station.station]
        for name, port in station.ports.items():
            if station.reserved and f"{station.station}.{name}" in linked_inputs:
                raise SpecError(f"{station.station} 是预留位置，接入调度前需先确认启用")
            if (
                not station.reserved
                and not station.unlinked_allowed
                and not port.optional
                and port.direction == "in"
                and f"{station.station}.{name}" not in linked_inputs
            ):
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
            if ws.stations[sid].ports[port_name].type != "Bool":
                raise SpecError(
                    f"握手 {handshake_id}: 请求与回执端口必须为 Bool",
                    code="port_type_mismatch",
                    file=ws.station_files[sid],
                    station=sid,
                    port=port_name,
                    link_id=link.id or "",
                )


def check_multi_writers(ws: Workspace) -> None:
    """Detect @DB.Member and Q-signal multi-writer conflicts across stations/devices."""
    db_writers: dict[str, tuple[str, str, str]] = {}
    db_types: dict[str, tuple[str, str]] = {}
    q_writers: dict[str, tuple[str, str]] = {}
    for sid, devices in sorted(ws.plans.items()):
        sfile = ws.station_files[sid]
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
                            if key == "DataFromSafety" or key.startswith("DataFromSafety."):
                                raise SpecError(
                                    f"{sid}: 驱动输出 {dev.name}.{pin} 禁止写入安全输入数据块 {ref}",
                                    code="illegal_write",
                                    file=sfile,
                                    station=sid,
                                    port=ref,
                                )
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
                        sig = ws.cell.signals.get(ref)
                        if sig is not None and sig.dir == "Q":
                            owner = sig.owner_station or next(iter(sorted(ws.stations)))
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


def check_statements_semantics(ws: Workspace,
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
                idx_t = _infer_value_type(s.index, ws, st, devices, file=file, step_no=step_no)
                if idx_t not in _INT_TYPES:
                    raise SpecError(f"{sid}: {s.call} 的 index 必须是整数，实际为 {idx_t}", code="type_mismatch", file=file, station=sid, step=step_no)
            elif device.is_array:
                raise SpecError(f"{sid}: {device_name} 是数组设备，调用 {action_name} 时必须给 index", code="invalid_ref", file=file, station=sid, step=step_no)
            arg_types = {pname: _infer_value_type(arg, ws, st, devices, file=file, step_no=step_no) for pname, arg in zip(action.params, s.args)}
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
            lhs_t = _infer_expr_type(lhs_node, ws, st, devices, file=file, step_no=step_no, write=True)
            if lhs_node[1] == "IO" and lhs_node[3]:
                driver_outs = {
                    binds[pin]
                    for dev in devices.values()
                    if dev.name != "Req"
                    for pin, ps in dev.driver.pins_out.items()
                    if ps.kind == "io"
                    for binds in dev.io
                    if pin in binds
                }
                if lhs_node[3] in driver_outs:
                    raise SpecError(
                        f"{sid}: 输出信号 IO.{lhs_node[3]} 已由驱动块控制，步序不能再用 set 直接写入",
                        code="multi_writer",
                        file=file,
                        station=sid,
                        step=step_no,
                    )
                if st.tool is not None and lhs_node[3] == st.tool.signal:
                    raise SpecError(
                        f"{sid}: 输出信号 IO.{lhs_node[3]} 已作为 tool.signal 扳机信号控制，步序不能再用 set 直接写入",
                        code="multi_writer",
                        file=file,
                        station=sid,
                        step=step_no,
                    )
            if s.value is None:
                raise SpecError(f"{sid}: 赋值 {s.set} 缺少 value", code="invalid_statement", file=file, station=sid, step=step_no)
            rhs_t = _infer_value_type(s.value, ws, st, devices, file=file, step_no=step_no)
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
            cond_t = _infer_value_type(s.if_, ws, st, devices, file=file, step_no=step_no)
            if cond_t != "Bool":
                raise SpecError(f"{sid}: if 条件必须是 Bool，实际为 {cond_t}", code="type_mismatch", file=file, station=sid, step=step_no)
            check_statements_semantics(ws, s.do, st, devices, file=file, step_no=step_no)
        else:
            raise SpecError(f"{sid}: 语句必须是 set、call 或 if", code="invalid_statement", file=file, station=sid, step=step_no)


def check_alarm_ref(ws: Workspace, ref: AlarmRef, st: Station, devices: dict[str, DevUse], *, file: str, step_no: int | None, where: str) -> None:
    sid = st.station
    component = ws.cell.components.get(ref.component)
    problem = ws.cell.problems.get(ref.problem)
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
        st_t = _infer_value_type(ref.station, ws, st, devices, file=file, step_no=step_no)
        if st_t not in _INT_TYPES:
            raise SpecError(f"{sid}: {where} 报警 station 必须是整数，实际为 {st_t}", code="type_mismatch", file=file, station=sid, step=step_no)
    if ref.extra is not None:
        ex_t = _infer_value_type(ref.extra, ws, st, devices, file=file, step_no=step_no)
        if ex_t not in _INT_TYPES:
            raise SpecError(f"{sid}: {where} 报警 extra 必须是整数，实际为 {ex_t}", code="type_mismatch", file=file, station=sid, step=step_no)


def check_handlers_semantics(ws: Workspace,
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
        cond_t = _infer_value_type(h.if_, ws, st, devices, file=file, step_no=step_no)
        if cond_t != "Bool":
            raise SpecError(f"{sid}: {where} 的条件必须是 Bool，实际为 {cond_t}", code="type_mismatch", file=file, station=sid, step=step_no)
        check_statements_semantics(ws, h.do, st, devices, file=file, step_no=step_no)
        if h.alarm is not None:
            check_alarm_ref(ws, h.alarm, st, devices, file=file, step_no=step_no, where=where)
            if h.alarm.reaction is not None and (h.goto is not None or h.call is not None):
                raise SpecError(
                    f"{sid}: {where} 的报警已经用 goto 或 call 指定了去向，由步序自己处理，不能再写 reaction",
                    code="reaction_with_target", file=file, station=sid, step=step_no,
                )


def check_stations_semantics(ws: Workspace) -> None:
    for sid, st in sorted(ws.stations.items()):
        sfile = ws.station_files[sid]
        devices = ws.plans[sid]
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
                        pt = _infer_value_type(dev.spec.params[pin], ws, st, devices, file=sfile, step_no=None)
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
            signal = ws.cell.signals.get(st.tool.signal)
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
                allow_t = _infer_value_type(st.tool.allow, ws, st, devices, file=sfile, step_no=None)
                if allow_t != "Bool":
                    raise SpecError(f"{sid}: tool.allow 必须是 Bool，实际为 {allow_t}", code="type_mismatch", file=sfile, station=sid)
        for name in (st.task_var, st.request_var):
            if name is not None and name not in st.vars:
                raise SpecError(f"{sid}: {name} 必须是本工站定义的变量", code="dangling_ref", file=sfile, station=sid)
        check_handlers_semantics(ws, st.guards, st, devices, file=sfile, step_no=None, where="常驻监视")
        for step in st.steps:
            label = f"步骤 {step.step} {step.name}".rstrip()
            if step.timeout_ms is not None and step.timeout_ms <= 0:
                raise SpecError(
                    f"{sid}: {label} 的 timeout_ms 必须大于 0（当前为 {step.timeout_ms}）",
                    code="invalid_step",
                    file=sfile,
                    station=sid,
                    step=step.step,
                )
            if step.stable_ms < 0:
                raise SpecError(
                    f"{sid}: {label} 的 stable_ms 不能为负数（当前为 {step.stable_ms}）",
                    code="invalid_step",
                    file=sfile,
                    station=sid,
                    step=step.step,
                )
            check_statements_semantics(ws, step.do, st, devices, file=sfile, step_no=step.step)
            check_handlers_semantics(ws, step.when, st, devices, file=sfile, step_no=step.step, where=label)
            if step.call is None:
                if step.after is not None and step.wait is not None:
                    raise SpecError(f"{sid}: {label} 的 after 和 wait 不能同时写", code="invalid_step", file=sfile, station=sid, step=step.step)
                if (step.timeout_ms is None) != (step.on_timeout is None):
                    raise SpecError(f"{sid}: {label} 的 timeout_ms 和 on_timeout 必须成对出现", code="invalid_step", file=sfile, station=sid, step=step.step)
                if step.wait is not None:
                    wt = _infer_value_type(step.wait, ws, st, devices, file=sfile, step_no=step.step)
                    if wt != "Bool":
                        raise SpecError(f"{sid}: {label} 的 wait 条件必须是 Bool，实际为 {wt}", code="type_mismatch", file=sfile, station=sid, step=step.step)
                if step.after is not None:
                    at = _infer_value_type(step.after, ws, st, devices, file=sfile, step_no=step.step)
                    if at != "Time":
                        raise SpecError(f"{sid}: {label} 的 after 必须是 Time，实际为 {at}", code="type_mismatch", file=sfile, station=sid, step=step.step)
                if step.stable is not None:
                    stb_t = _infer_value_type(step.stable, ws, st, devices, file=sfile, step_no=step.step)
                    if stb_t != "Time":
                        raise SpecError(f"{sid}: {label} 的 stable 必须是 Time，实际为 {stb_t}", code="type_mismatch", file=sfile, station=sid, step=step.step)
                if step.on_timeout is not None:
                    check_alarm_ref(ws, step.on_timeout.alarm, st, devices, file=sfile, step_no=step.step, where=label)
                    if step.on_timeout.alarm.reaction is not None and step.on_timeout.goto is not None:
                        raise SpecError(
                            f"{sid}: {label} 的超时报警已经用 goto 指定了去向，由步序自己处理，不能再写 reaction",
                            code="reaction_with_target", file=sfile, station=sid, step=step.step,
                        )
            check_statements_semantics(ws, step.then, st, devices, file=sfile, step_no=step.step)

    # Validate host.status expressions against their effective owner station
    default_owner = ws.cell.host.owner_station or next(iter(sorted(ws.stations)))
    for field, status in ws.cell.host.status.items():
        owner = status.owner_station or default_owner
        st = ws.stations[owner]
        val_t = _infer_value_type(status.value, ws, st, ws.plans[owner], file="cell.yaml", step_no=None)
        if not _type_compatible(status.type, val_t):
            raise SpecError(
                f"cell.yaml: 上位机状态 {field} 声明为 {status.type}，表达式 {status.value} 类型为 {val_t}",
                code="type_mismatch",
                file="cell.yaml",
                station=owner,
            )


def check_handshakes_behavior(ws: Workspace) -> None:
    """Verify 4-phase handshake invariants statically across do, then, when, and guards."""
    for hs_id, hs in ws.cell.handshakes.items():
        req_link = ws.cell.links[hs.request]
        ack_link = ws.cell.links[hs.ack]
        for link in (req_link, ack_link):
            sid, port_name = link.source.split(".")
            writes = _all_station_port_writes(ws.stations[sid], port_name)
            if writes != {True, False}:
                raise SpecError(
                    f"握手 {hs_id}: {link.source} 必须有置位与复位动作",
                    code="handshake_violation",
                    file=ws.station_files[sid],
                    station=sid,
                    port=port_name,
                    link_id=link.id or "",
                )
        init_sid, req_port = req_link.source.split(".")
        resp_sid, req_in_port = req_link.target.split(".")
        resp_ack_sid, ack_port = ack_link.source.split(".")
        init_ack_sid, ack_in_port = ack_link.target.split(".")
        assert init_sid == init_ack_sid and resp_sid == resp_ack_sid

        verify_initiator_handshake(ws, 
            hs_id, hs, ws.stations[init_sid], req_port, ack_in_port, req_link.id or hs.request,
        )
        verify_responder_handshake(ws, 
            hs_id, hs, ws.stations[resp_sid], req_in_port, ack_port, ack_link.id or hs.ack,
        )


def verify_initiator_handshake(ws: Workspace,
    hs_id: str,
    hs: HandshakeSpec,
    st: Station,
    req_port: str,
    ack_in_port: str,
    link_id: str,
) -> None:
    sfile = ws.station_files[st.station]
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

        if step.on_timeout is not None and step.on_timeout.goto is not None:
            timeout_goto = step.on_timeout.goto
            if timeout_goto == st.initial_step and after_do in {"req_high", "ack_seen"}:
                fail(f"步骤 {step_no} 超时返回初始步时 Port.{req_port} 仍未复位（违反 request_reset={hs.request_reset}）", step_no)
            queue.append((timeout_goto, after_do, stack))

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


def verify_responder_handshake(ws: Workspace,
    hs_id: str,
    hs: HandshakeSpec,
    st: Station,
    req_in_port: str,
    ack_port: str,
    link_id: str,
) -> None:
    sfile = ws.station_files[st.station]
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

        if step.on_timeout is not None and step.on_timeout.goto is not None:
            timeout_goto = step.on_timeout.goto
            if timeout_goto == st.initial_step and after_do in {"ack_high", "req_low_seen"}:
                fail(f"步骤 {step_no} 超时返回初始步时 Port.{ack_port} 仍未复位（违反 ack_reset={hs.ack_reset}）", step_no)
            queue.append((timeout_goto, after_do, stack))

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


def check_continuous_and_motion(ws: Workspace) -> None:
    """Validate first-class PID continuous loops, PLCopen multi-axis motion, and multi-period tasks."""
    duration_re = re.compile(r"^T#\d+(?:us|ms|s)$", re.IGNORECASE)
    signals = ws.cell.signals

    seen_tasks: set[str] = set()
    for t in ws.cell.tasks:
        check_identifier(t.name, f"cell.yaml 任务 {t.name}", file="cell.yaml")
        if t.name in seen_tasks:
            raise SpecError(f"cell.yaml: 任务名称重复 {t.name}", code="duplicate_task", file="cell.yaml")
        seen_tasks.add(t.name)
        if t.type == "cyclic" and not duration_re.fullmatch((t.interval or "").strip()):
            raise SpecError(
                f"cell.yaml: 周期任务 {t.name} 间隔非法: {t.interval!r}",
                code="invalid_task_interval",
                file="cell.yaml",
            )

    for loop_id, loop in sorted(ws.cell.pid_loops.items()):
        check_identifier(loop_id, f"cell.yaml PID 回路 {loop_id}", file="cell.yaml")
        if loop.station not in ws.stations:
            raise SpecError(
                f"PID 回路 {loop_id}: 引用了不存在的工站 {loop.station}",
                code="dangling_ref",
                file="cell.yaml",
            )
        pv = signals.get(loop.pv_signal)
        if pv is None or pv.dir != "I" or pv.type != "Real":
            raise SpecError(
                f"PID 回路 {loop_id}: pv_signal {loop.pv_signal!r} 必须是 Real 型输入信号 (dir=I)",
                code="pid_signal_invalid",
                file="cell.yaml",
                station=loop.station,
            )
        cv = signals.get(loop.cv_signal)
        if cv is None or cv.dir != "Q" or cv.type != "Real":
            raise SpecError(
                f"PID 回路 {loop_id}: cv_signal {loop.cv_signal!r} 必须是 Real 型输出信号 (dir=Q)",
                code="pid_signal_invalid",
                file="cell.yaml",
                station=loop.station,
            )
        if loop.out_min >= loop.out_max:
            raise SpecError(
                f"PID 回路 {loop_id}: out_min ({loop.out_min}) 必须小于 out_max ({loop.out_max})",
                code="pid_bounds_invalid",
                file="cell.yaml",
                station=loop.station,
            )
        if loop.sample_ms <= 0:
            raise SpecError(
                f"PID 回路 {loop_id}: sample_ms 必须大于 0",
                code="pid_sample_invalid",
                file="cell.yaml",
                station=loop.station,
            )
        if (seen_tasks and loop.task not in seen_tasks) or (not seen_tasks and loop.task != "Task_Fast"):
            raise SpecError(
                f"PID 回路 {loop_id}: 引用了不存在的任务 {loop.task!r}",
                code="dangling_ref",
                file="cell.yaml",
                station=loop.station,
            )

    seen_axis_ids: dict[int, str] = {}
    for axis_name, axis in sorted(ws.cell.motion_axes.items()):
        check_identifier(axis_name, f"cell.yaml 运动轴 {axis_name}", file="cell.yaml")
        if axis.station not in ws.stations:
            raise SpecError(
                f"运动轴 {axis_name}: 引用了不存在的工站 {axis.station}",
                code="dangling_ref",
                file="cell.yaml",
            )
        if axis.axis_id <= 0:
            raise SpecError(
                f"运动轴 {axis_name}: axis_id 必须为正整数",
                code="motion_axis_invalid",
                file="cell.yaml",
                station=axis.station,
            )
        if axis.axis_id in seen_axis_ids:
            raise SpecError(
                f"运动轴 {axis_name}: axis_id={axis.axis_id} 与 {seen_axis_ids[axis.axis_id]} 重复",
                code="duplicate_axis_id",
                file="cell.yaml",
                station=axis.station,
            )
        seen_axis_ids[axis.axis_id] = axis_name
        if axis.max_velocity <= 0 or axis.max_accel <= 0:
            raise SpecError(
                f"运动轴 {axis_name}: max_velocity 与 max_accel 必须大于 0",
                code="motion_axis_invalid",
                file="cell.yaml",
                station=axis.station,
            )
        if axis.mode in {"gear_slave", "cam_slave"} and (
            not axis.master_axis or axis.master_axis not in ws.cell.motion_axes or axis.master_axis == axis_name
        ):
            raise SpecError(
                f"运动轴 {axis_name}: 从轴模式 ({axis.mode}) 必须指定有效且非自身的主轴 master_axis={axis.master_axis!r}",
                code="motion_master_invalid",
                file="cell.yaml",
                station=axis.station,
            )
        if (seen_tasks and axis.task not in seen_tasks) or (not seen_tasks and axis.task != "Task_Fast"):
            raise SpecError(
                f"运动轴 {axis_name}: 引用了不存在的任务 {axis.task!r}",
                code="dangling_ref",
                file="cell.yaml",
                station=axis.station,
            )

    for axis_name, axis in sorted(ws.cell.motion_axes.items()):
        if axis.mode not in {"gear_slave", "cam_slave"}:
            continue
        visited_axes: list[str] = [axis_name]
        seen_chain = {axis_name}
        cur = axis.master_axis
        while cur and cur in ws.cell.motion_axes:
            if cur in seen_chain:
                raise SpecError(
                    f"运动轴 {axis_name}: 主从轴存在循环依赖 ({' -> '.join([*visited_axes, cur])})",
                    code="motion_master_cycle",
                    file="cell.yaml",
                    station=axis.station,
                )
            visited_axes.append(cur)
            seen_chain.add(cur)
            cur_ax = ws.cell.motion_axes[cur]
            cur = cur_ax.master_axis if cur_ax.mode in {"gear_slave", "cam_slave"} else ""

    for grp_name, grp in sorted(ws.cell.motion_groups.items()):
        check_identifier(grp_name, f"cell.yaml 轴组 {grp_name}", file="cell.yaml")
        if grp.station not in ws.stations:
            raise SpecError(
                f"轴组 {grp_name}: 引用了不存在的工站 {grp.station}",
                code="dangling_ref",
                file="cell.yaml",
            )
        if (seen_tasks and grp.task not in seen_tasks) or (not seen_tasks and grp.task != "Task_Fast"):
            raise SpecError(
                f"轴组 {grp_name}: 引用了不存在的任务 {grp.task!r}",
                code="dangling_ref",
                file="cell.yaml",
                station=grp.station,
            )
        if len(grp.axes) < 2:
            raise SpecError(
                f"轴组 {grp_name}: 至少需要包含 2 根运动轴",
                code="motion_group_invalid",
                file="cell.yaml",
                station=grp.station,
            )
        for ax in grp.axes:
            if ax not in ws.cell.motion_axes:
                raise SpecError(
                    f"轴组 {grp_name}: 引用了未声明的运动轴 {ax}",
                    code="dangling_ref",
                    file="cell.yaml",
                    station=grp.station,
                )
