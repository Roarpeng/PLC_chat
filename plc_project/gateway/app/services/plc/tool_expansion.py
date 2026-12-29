"""Read-only capacity review for Dock/ToolId, multi-instance station types, and array devices."""
from __future__ import annotations

import re
from typing import Any

from plc_engine.af.station.spec import Workspace

_POSITION = r"(?:工具(?:休息|存放|停放|放置|存储)?|休息|存放|停放)?(?:工位|位|站|实例)"
_COUNT = r"第?[一二三四五六七八九十两\d]+"
_EXPAND = r"(?:新增|增加|加装|扩[展建容充]?|再加|添加|增设|多加|加|增至|增到|改成|改为|变成|变为)(?:到|至|为|成)?"
_REQUEST = re.compile(
    rf"{_EXPAND}(?:{_COUNT}(?:个|台|号|组)?)?{_POSITION}(?!的?传感器|的?气缸|的?等待)"
    rf"|{_POSITION}(?:从?{_COUNT}个?)?{_EXPAND}{_COUNT}(?:个|台|组)?(?=$|[，。；,;\n？?！!])"
    rf"|{_EXPAND}(?:{_COUNT}把)?(?:新)?工具(?!位|站|工位|存放|休息)(?=$|[，。；,;\n？?！!])"
    r"|工位实例(?:扩容|扩展)|数组设备(?:扩容|扩展)"
)


def summarize_capacity(ws: Workspace) -> dict[str, Any]:
    """Summarize multi-instance station types and array devices for structured capacity UI."""
    type_groups: dict[str, list[dict[str, Any]]] = {}
    for sid, st in sorted(ws.stations.items()):
        type_id = ws.station_types.get(sid)
        if type_id:
            type_groups.setdefault(type_id, []).append({
                "station": sid,
                "name": st.name,
                "number": st.number,
                "reserved": bool(st.reserved),
                "devices": sorted(st.devices.keys()),
            })

    station_types_summary = [
        {
            "station_type": tid,
            "type_name": ws.station_type_names.get(tid) or tid,
            "instance_count": len(items),
            "active_count": sum(1 for x in items if not x["reserved"]),
            "reserved_count": sum(1 for x in items if x["reserved"]),
            "instances": items,
        }
        for tid, items in sorted(type_groups.items())
    ]

    array_devices: list[dict[str, Any]] = []
    for sid, st in sorted(ws.stations.items()):
        for dname, dev in sorted(st.devices.items()):
            if dev.count is not None and dev.count >= 1:
                array_devices.append({
                    "station": sid,
                    "station_name": st.name,
                    "device": dname,
                    "driver": dev.driver,
                    "label": dev.label or dname,
                    "count": dev.count,
                })

    max_num = max(
        [max(ws.cell.stations.keys(), default=0), *[s.number for s in ws.stations.values()]],
        default=0,
    )
    next_number = max_num + 1
    next_station_id = f"ST{next_number:02d}"

    hints: list[dict[str, Any]] = []
    for grp in station_types_summary:
        active_inst = next((x for x in grp["instances"] if not x["reserved"]), None)
        if active_inst:
            hints.append({
                "kind": "reserve_position",
                "station_type": grp["station_type"],
                "template_station": active_inst["station"],
                "next_station": next_station_id,
                "next_number": next_number,
                "label": f"为「{grp['type_name']}」({grp['station_type']}) 预留新位置 {next_station_id}",
                "operation": {
                    "kind": "reserve_position",
                    "station": active_inst["station"],
                    "location": f"{grp['type_name']} {grp['instance_count'] + 1}",
                },
            })
    for arr in array_devices:
        hints.append({
            "kind": "expand_array_device",
            "station": arr["station"],
            "device": arr["device"],
            "current_count": arr["count"],
            "next_count": arr["count"] + 1,
            "label": f"{arr['station']}.{arr['device']} ({arr['label']}) 当前 {arr['count']} 路，扩容需同步补充 IO 列表与编号上限校验",
        })

    return {
        "station_types": station_types_summary,
        "array_devices": array_devices,
        "total_type_instances": sum(g["instance_count"] for g in station_types_summary),
        "reserved_instances": sum(g["reserved_count"] for g in station_types_summary),
        "next_available_number": next_number,
        "next_available_station": next_station_id,
        "expansion_hints": hints,
    }


def review_expansion(ws: Workspace, prompt: str, base_hash: str, choice: str = "") -> dict[str, Any] | None:
    """Never infer a valid new address, station assignment or tool code."""
    if not _REQUEST.search(re.sub(r"[ \t　]", "", prompt)):
        return None
    capacity_summary = summarize_capacity(ws)
    for sid, station in sorted(ws.stations.items()):
        dock = station.devices.get("Dock")
        reader = station.devices.get("ToolId")
        if not dock or not reader or not dock.count:
            continue
        if ws.registry.drivers[reader.driver].block != "FB_AF_ToolId" or dock.driver != "dock":
            continue
        index = dock.count + 1
        occupant = ws.cell.stations.get(index)
        limit = next(((step.step, int(match[1])) for step in station.steps for rule in step.when
                      if rule.alarm and (match := re.search(r"\bToolNo\s*>\s*(\d+)\b", rule.if_))), None)
        issues = [
            {"title": "位置编号", "detail": (
                f"站号 {index} 已用于「{occupant}」。新位置要单独分配站号，并核对报警归属。"
                if occupant else f"现有 {dock.count} 个位置。新增位置需确认站号、信号和报警归属。"
            )},
            {"title": "任务选位", "detail": (
                f"第 {limit[0]} 步拒绝大于 {limit[1]} 的工具号。需核对工具与位置的对应关系。"
                if limit else "未能确认工具号上限，请核对任务校验和选位逻辑。"
            )},
            {"title": "工具识别", "detail": (
                "仅增加位置时保留原识别码，仍需提供选位规则。"
                if choice == "position" else "当前驱动用两根识别针，编码 0 保留，只能区分三把工具。"
            )},
        ]
        question = {
            "position": "请明确新位置的用途、选位规则和独立站号。",
            "tool": "第四把工具需要新的识别方案。请先确认识别接口、编码表和任务范围。",
        }.get(choice, "只增加存放位置，还是也要识别新工具？")
        return {
            "kind": "clarify", "message": "已核对当前版本，工程未改动。",
            "questions": [question], "understood_summary": prompt,
            "review": {"rule": "tool-capacity/1", "base_hash": base_hash, "station": sid,
                       "step": limit[0] if limit else None, "findings": issues,
                       "scope": choice,
                       "capacity_summary": capacity_summary,
                       "expansion_hints": capacity_summary["expansion_hints"]},
        }

    # Generalized path for multi-instance station types (e.g. T01) and array devices
    if capacity_summary["station_types"] or capacity_summary["array_devices"]:
        findings: list[dict[str, str]] = []
        primary_station = ""
        for grp in capacity_summary["station_types"]:
            if not primary_station and grp["instances"]:
                primary_station = grp["instances"][0]["station"]
            findings.append({
                "title": f"工位类型 {grp['station_type']}（{grp['type_name']}）",
                "detail": (
                    f"当前共有 {grp['instance_count']} 个实例（启用 {grp['active_count']}、预留 {grp['reserved_count']}）。"
                    f"新增位置可分配站号 {capacity_summary['next_available_number']}（{capacity_summary['next_available_station']}），"
                    "共用同一步序模板并独立隔离每路物理 IO 与报警归属。"
                ),
            })
        for arr in capacity_summary["array_devices"]:
            if not primary_station:
                primary_station = arr["station"]
            findings.append({
                "title": f"数组设备 {arr['station']}.{arr['device']}",
                "detail": f"当前容量 count={arr['count']}（驱动 {arr['driver']}）。扩展至 {arr['count'] + 1} 需同步扩充 io 列表、设备编号及选位边界检查。",
            })
        question = {
            "position": f"确认是否为工位类型新增预留实例 {capacity_summary['next_available_station']}（站号 {capacity_summary['next_available_number']}），并明确新位置的物理 IO 与选位条件？",
            "tool": "确认是否同步扩充识别/选位规则及数组容量上限？",
        }.get(choice, f"已识别 {len(capacity_summary['station_types'])} 类复用工位、{len(capacity_summary['array_devices'])} 个数组设备，确认仅扩充位置实例还是同步扩展调度/识别规则？")
        return {
            "kind": "clarify",
            "message": "已核对当前版本容量结构，工程未改动。",
            "questions": [question],
            "understood_summary": prompt,
            "review": {
                "rule": "capacity-expansion/2",
                "base_hash": base_hash,
                "station": primary_station or sorted(ws.stations)[0],
                "step": None,
                "findings": findings,
                "scope": choice,
                "capacity_summary": capacity_summary,
                "expansion_hints": capacity_summary["expansion_hints"],
            },
        }
    return None
