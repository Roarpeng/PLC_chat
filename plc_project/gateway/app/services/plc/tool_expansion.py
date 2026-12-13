"""Read-only capacity review for the tool cell's indexed Dock and ToolId contract."""
from __future__ import annotations

import re
from typing import Any

from plc_engine.af.station.spec import Workspace

_POSITION = r"工具(?:休息|存放|停放|放置|存储)?(?:工位|位|站)"
_COUNT = r"第?[一二三四五六七八九十两\d]+"
_EXPAND = r"(?:新增|增加|加装|扩[展建容充]?|再加|添加|增设|多加|加|增至|增到|改成|改为|变成|变为)(?:到|至|为|成)?"
_REQUEST = re.compile(
    rf"{_EXPAND}(?:{_COUNT}(?:个|台|号)?)?{_POSITION}(?!的?传感器|的?气缸)"
    rf"|{_POSITION}(?:从?{_COUNT}个?)?{_EXPAND}{_COUNT}(?:个|台)?(?=$|[，。；,;\n？?！!])"
    rf"|{_EXPAND}(?:{_COUNT}把)?(?:新)?工具(?!位|站|工位|存放|休息)(?=$|[，。；,;\n？?！!])"
)


def review_expansion(ws: Workspace, prompt: str, base_hash: str, choice: str = "") -> dict[str, Any] | None:
    """Never infer a valid new address, station assignment or tool code."""
    if not _REQUEST.search(re.sub(r"[ \t　]", "", prompt)):
        return None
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
                       "scope": choice},
        }
    return None
