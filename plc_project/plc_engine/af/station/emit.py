"""Deterministic emission of a station workspace as an Automation Framework project.

一个工站是一个 Unit，工站的步序是这个 Unit 的 EM1，设备是 EM 里的 CM。驱动库原样拷贝；
其余的块和 OB 全部由 YAML 生成。同一份 YAML 编译两次，输出逐字节相同。
本模块不碰博途，也不调用任何模型。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import frame, monitor_map
from .scope import (
    ALARM_BLOCK,
    ALARM_DRIVER,
    ALLOCATION_DB,
    CENTRAL_DB,
    CENTRAL_FB,
    CENTRAL_INIT_FC,
    DATA_DB,
    DIAG_DB,
    HMI_DB,
    HOST_DB,
    IO_DB,
    IO_FC,
    MANAGER_BLOCK,
    MANAGER_FILE,
    RELATIONS_DB,
    SIGNAL_PREFIX,
    UDT_BLOCKS,
    UDT_FILE,
    UNITS_DB,
    device_output_signals,
    global_db,
    instance_db,
    station_names,
)
from .sequence import job_numbers, sequence_fb
from .spec import RESERVED, SCL_TYPES, DevUse, SpecError, Workspace, check_identifier, plan_devices

__all__ = ["UDT_BLOCKS", "CompileResult", "compile_workspace"]

SCL_DIR = "generated/scl"
OB_DIR = "generated/ob"
TAGS_DIR = "generated/tags"


@dataclass
class CompileResult:
    files: dict[str, str]
    blocks: list[str]
    alarms: list[dict[str, Any]]
    types: list[str] = field(default_factory=list)
    obs: list[dict[str, Any]] = field(default_factory=list)
    units: list[dict[str, Any]] = field(default_factory=list)
    drivers: list[str] = field(default_factory=list)
    block_groups: dict[str, str] = field(default_factory=dict)
    tag_table_file: str | None = None
    #: 蓝图元素 ↔ 运行时变量对应表（调试监控用）。不进 files：存量链的输出保持逐字节不变。
    monitor_map: dict[str, Any] = field(default_factory=dict)


def _library_order(sources: dict[str, str]) -> list[str]:
    """Blocks in dependency order: a block that calls another comes after it."""
    names = sorted(sources)
    order: list[str] = []
    pending = list(names)
    while pending:
        ready = [name for name in pending if all(other == name or other not in sources[name] for other in names)]
        if not ready:
            raise SpecError("驱动库里有互相调用的块，排不出先后顺序")
        order += ready
        pending = [name for name in pending if name not in ready]
        names = [name for name in names if name not in ready]
    return order


def _check_station(ws: Workspace, sid: str, devices: dict[str, DevUse]) -> None:
    st = ws.stations[sid]
    for name in st.vars:
        check_identifier(name, f"{sid} 变量 {name}", station=sid)
    overlap = set(st.vars) & (set(devices) | RESERVED)
    if overlap:
        raise SpecError(f"{sid}: 变量名与设备名或保留名冲突: {sorted(overlap)}", code="name_conflict", station=sid)
    bad = {name: typ for name, typ in st.vars.items() if typ not in SCL_TYPES}
    if bad:
        raise SpecError(f"{sid}: 变量类型不支持: {bad}", code="unsupported_type", station=sid)
    if st.tool is not None:
        signal = ws.cell.signals.get(st.tool.signal)
        if signal is None or signal.dir != "Q":
            raise SpecError(f"{sid}: tool.signal {st.tool.signal} 必须是已定义的输出信号", code="dangling_ref", station=sid)
        if signal.type != "Bool":
            raise SpecError(f"{sid}: tool.signal {st.tool.signal} 必须是 Bool 信号", code="unsupported_type", station=sid)
        if st.tool.signal in device_output_signals(devices):
            raise SpecError(f"{sid}: tool.signal {st.tool.signal} 已经由驱动块驱动，不能再当扳机信号", code="multi_writer", station=sid)
    for name in (st.task_var, st.request_var):
        if name is not None and name not in st.vars:
            raise SpecError(f"{sid}: {name} 必须是本工站定义的变量", code="dangling_ref", station=sid)


def compile_workspace(ws: Workspace) -> CompileResult:
    plans = ws.plans if getattr(ws, "plans", None) else {sid: plan_devices(ws, st) for sid, st in sorted(ws.stations.items())}
    for sid in sorted(ws.stations):
        _check_station(ws, sid, plans[sid])

    alarm = ws.registry.drivers.get(ALARM_DRIVER)
    if alarm is not None and alarm.block != ALARM_BLOCK:
        raise SpecError(
            f"af-driver-registry.yaml 中 {ALARM_DRIVER} 的块名必须是 {ALARM_BLOCK}",
            code="invalid_alarm_driver",
            file="af-driver-registry.yaml",
        )
    used: dict[str, Any] = {}
    for devices in plans.values():
        for dev in devices.values():
            used[dev.driver.block] = dev.driver
    if alarm is not None:
        used[alarm.block] = alarm

    # 每个文件里有哪些块。文件按名字排序就是依赖顺序，合并成一个博途源文件时先定义后引用
    contents: dict[str, tuple[str, list[str]]] = {}

    def put(name: str, text: str, *blocks: str) -> None:
        contents[f"{SCL_DIR}/{name}.scl"] = (text, list(blocks))

    # 步序先生成：ControlNodes 里要哪些输入信号、报警表有哪些条目，都是步序用到了才有
    names = station_names(ws)
    ems: list[frame.Em] = []
    sequences: dict[str, str] = {}
    for sid, st in sorted(ws.stations.items()):
        text, sc = sequence_fb(ws, st, plans[sid], names[sid])
        sequences[sid] = text
        ems.append(frame.Em(ws, st, plans[sid], names[sid], sc))
    # 设备调用和上报里的表达式也会引用输入信号，CallEquipment 要赶在 ControlNodes 之前生成
    equipment = {em.st.station: frame.call_equipment_fb(em) for em in ems}

    put("00_UDT", ws.driver_source_path(UDT_FILE, "siemens").read_text(encoding="utf-8"), *UDT_BLOCKS)
    types_text, types = frame.types_file(ws, ems)
    put("01_AF_Types", types_text, *types)

    sources = {block: ws.driver_source_path(driver.source, "siemens").read_text(encoding="utf-8") for block, driver in sorted(used.items())}
    if MANAGER_BLOCK in sources:
        raise SpecError(f"驱动块不能叫 {MANAGER_BLOCK}，这是模式状态管理块的名字", code="name_conflict", file="af-driver-registry.yaml")
    sources[MANAGER_BLOCK] = ws.driver_source_path(MANAGER_FILE, "siemens").read_text(encoding="utf-8")
    for number, block in enumerate(_library_order(sources)):
        # 文件名带依赖序号，顺序不依赖字母序
        put(f"02_lib_{number:02d}_{block}", sources[block], block)

    unit_groups = frame.group_units(ems)
    put(f"10_Global_{DATA_DB}", frame.data_db(unit_groups), DATA_DB)
    put(f"10_Global_{UNITS_DB}", frame.units_db(unit_groups), UNITS_DB)
    put(f"10_Global_{HMI_DB}", frame.hmi_control_db(unit_groups), HMI_DB)
    put(f"10_Global_{HOST_DB}", frame.host_db(ws), HOST_DB)
    relations = frame.relations_db(ws)
    if relations is not None:
        put(f"10_Global_{RELATIONS_DB}", relations, RELATIONS_DB)
    if ws.coordination:
        from . import resource_scl
        put(f"10_Global_{resource_scl.DB}",resource_scl.db(ws),resource_scl.DB)
    allocation = frame.allocation_db(ws, ems)
    if allocation is not None:
        put(f"10_Global_{ALLOCATION_DB}", allocation, ALLOCATION_DB)
    for s_name, s_text in sorted(frame.safety_dbs(ws).items()):
        put(f"10_Global_{s_name}", s_text, s_name)
    put(f"10_Global_{IO_DB}", frame.io_image_db(ws), IO_DB)
    put(f"10_Global_{IO_FC}", frame.io_mapping_fc(ws), IO_FC)
    for root, members in sorted(frame.telegram_dbs(ems).items()):
        put(f"10_Global_{root}", global_db(root, members), root)
    profile = ws.effective_profile()
    endpoint = profile.get("monitor_endpoint", "")
    put(f"10_Global_{DIAG_DB}", frame.diag_db(ems, bool(endpoint)), DIAG_DB)

    alarms: list[dict[str, Any]] = []
    units: list[dict[str, Any]] = []
    for ug in unit_groups:
        un = ug.names
        unit_init_file = f"{SCL_DIR}/20_{un.unit}_Init.scl"
        call_unit_file = f"{SCL_DIR}/21_{un.unit}_CallUnit.scl"
        put(f"20_{un.unit}_Config", frame.unit_config_db(ug), un.unit_config)
        put(f"20_{un.unit}_Alarms", frame.unit_alarms_db(ug), un.unit_alarms)
        put(f"20_{un.unit}_Ems", frame.ems_db(ug), un.ems_db)
        put(f"20_{un.unit}_Init", frame.unit_init_fc(ug), un.unit_init)
        put(f"21_{un.unit}_CallUnit", frame.call_unit_fb(ug) + instance_db(un.call_unit_db, un.call_unit), un.call_unit, un.call_unit_db)
        for em in ug.ems:
            n, sid = em.names, em.st.station
            put(f"30_{n.em}_ControlNodes", frame.control_nodes_db(em), n.control_nodes)
            put(f"30_{n.em}_Config", frame.em_config_db(em), n.em_config)
            put(f"30_{n.em}_HmiInterface", frame.hmi_interface_db(em), n.hmi)
            if em.has_alarm:
                put(f"31_{n.em}_Alarms", instance_db(n.em_alarms, ALARM_BLOCK), n.em_alarms)
            put(f"32_{n.em}_CollectAlarms", frame.collect_alarms_fc(em), n.collect_alarms)
            put(f"32_{n.em}_StepToString", frame.step_to_string_fc(em), n.step_to_string)
            put(f"32_{n.em}_Init", frame.em_init_fc(em), n.em_init)
            put(f"33_{n.em}_Sequence", sequences[sid] + instance_db(n.sequence_db, n.sequence), n.sequence, n.sequence_db)
            put(f"34_{n.em}_CallEquipment", equipment[sid] + instance_db(n.call_equipment_db, n.call_equipment),
                n.call_equipment, n.call_equipment_db)
            alarms += [dict(item, station_id=sid) for item in em.sc.alarms]
            units.append({
                "station": sid, "role": em.st.role, "station_number": em.st.number,
                "station_name": em.st.name or sid, "station_type": ws.station_types.get(sid, ""),
                "index": n.index, "unit_index": n.index, "unit_id": n.effective_unit_id,
                "em_index": n.em_index, "em_member": n.em_member, "shared": em.st.shared,
                "unit": n.unit, "em": n.em,
                "sequence": n.sequence, "sequence_file": f"{SCL_DIR}/33_{n.em}_Sequence.scl",
                "call_equipment": n.call_equipment, "call_equipment_file": f"{SCL_DIR}/34_{n.em}_CallEquipment.scl",
                "call_unit": n.call_unit, "call_unit_file": call_unit_file,
                "unit_init": n.unit_init, "unit_init_file": unit_init_file,
                "em_init": n.em_init, "em_init_file": f"{SCL_DIR}/32_{n.em}_Init.scl",
                "control_nodes": n.control_nodes, "has_alarms": em.has_alarm,
                "jobs": {"Main": 1, **job_numbers(em.st)},
                "cms": [device.name for device in em.devices.values()]
                       + [f"{SIGNAL_PREFIX}{name}" for name in (*em.inputs, *em.outputs)],
                "devices": [
                    {
                        "device": device.name,
                        "driver": device.spec.driver,
                        "block": device.driver.block,
                        "label": device.spec.label or device.name,
                        "component": device.component,
                        "instances": [
                            {
                                "index": idx if device.is_array else None,
                                "device_id": device.device_ids[pos] if pos < len(device.device_ids) else "",
                                "location": device.locations[pos] if pos < len(device.locations) else "",
                            }
                            for pos, idx in enumerate(range(1, (device.count or 1) + 1))
                        ],
                    }
                    for device in em.devices.values()
                    if device.name != "Req"
                ],
            })

    put(f"89_{CENTRAL_INIT_FC}", frame.central_init_fc(unit_groups,ws), CENTRAL_INIT_FC)
    marker = "0" * 64 if endpoint else ""
    put("90_CentralFunctions", frame.central_functions_fb(ws, ems, marker) + instance_db(CENTRAL_DB, CENTRAL_FB), CENTRAL_FB, CENTRAL_DB)

    files = {name: text for name, (text, _) in contents.items()}
    blocks = [block for name in sorted(contents) for block in contents[name][1]]
    duplicated = sorted({block for block in blocks if blocks.count(block) > 1})
    if duplicated:
        raise SpecError(f"生成的块重名: {duplicated}。请改工站、设备或数据块的名字", code="name_conflict")

    tia_version = profile.get("tia_version", "V19")
    obs = frame.ob_plan(unit_groups)
    for ob in obs:
        ob["file"] = f"{OB_DIR}/{ob['name']}.xml"
        files[ob["file"]] = frame.ob_xml(ob, tia_version)
    tag_xml = frame.tag_table_xml(ws, tia_version)
    tag_table_file: str | None = None
    if tag_xml is not None:
        tag_table_file = f"{TAGS_DIR}/PLC_IO.xml"
        files[tag_table_file] = tag_xml
    table = monitor_map.build(ws, ems)
    if ws.coordination:resource_scl.monitor(ws,table)
    if endpoint:
        import hashlib
        import json
        # Hash the canonical, unmarked program to avoid a self-referential digest.
        digest = hashlib.sha256(json.dumps([ws.spec_hash(),files,table],sort_keys=True).encode()).hexdigest()
        central = f"{SCL_DIR}/90_CentralFunctions.scl"
        files[central] = files[central].replace(f"'{marker}'", f"'{digest}'", 1)
        key, beat = f'"{DIAG_DB}".sBuildIdentity', f'"{DIAG_DB}".diHeartbeat'
        table["identity"] = {"key": key, "heartbeat": beat, "expected": digest, "endpoint": endpoint}
        for path, typ in ((key, "String"), (beat, "DInt")):
            db, _, member = path.partition(".")
            table["variables"][path] = {
                "node": path,
                "db": db.strip('"'),
                "path": member,
                "type": typ,
                "kind": "identity",
                "label": "运行核验",
                "station": "",
            }
    block_groups = frame.block_group_map(unit_groups, blocks, [*UDT_BLOCKS, *types], obs, sorted(used))
    return CompileResult(files, blocks, alarms, [*UDT_BLOCKS, *types], obs, units, sorted(used), block_groups, tag_table_file,
                         table)
