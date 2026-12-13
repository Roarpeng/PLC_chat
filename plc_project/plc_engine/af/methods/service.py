"""Offline checks for task-correlated handover and instance ownership."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..station.spec import Workspace


class Event(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_min_length=1)
    kind: Literal["pause", "ack", "cancel", "resume"]
    task: str
    request: str
    instance: str
    point: str | None = None


class Trace(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    label: str
    events: list[Event] = Field(min_length=1, max_length=128)


class InstanceCheck(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    label: str
    field: Literal["device_id", "location", "signals"]


def evaluate(events: list[Event]) -> dict:
    active = None
    consumed = set()
    acknowledged = False
    accepted = []
    blocked = []
    for index, event in enumerate(events, 1):
        key = (event.task, event.request, event.instance)
        reason = ""
        if event.kind == "pause":
            if key in consumed:
                reason = "已结束的请求不能重新开启"
            elif active is not None:
                reason = "前一请求尚未结束"
            elif not event.point:
                reason = "未明确恢复点"
            else:
                active = event
                acknowledged = False
        elif key in consumed:
            reason = "请求已取消或已完成"
        elif not active:
            reason = "没有待处理请求"
        elif key != (active.task, active.request, active.instance):
            reason = "任务、请求或实例不匹配"
        elif event.kind == "cancel":
            consumed.add(key)
            active = None
        elif event.kind == "ack":
            if acknowledged:
                reason = "重复回执"
            else:
                acknowledged = True
        elif not acknowledged:
            reason = "尚未收到匹配的回执"
        elif event.point != active.point:
            reason = "恢复点与中断记录不一致"
        else:
            accepted.append(index)
            consumed.add(key)
            active = None
        if reason:
            blocked.append({"index": index, "reason": reason})
    return {"accepted": accepted, "blocked": blocked, "pending": active is not None}


def instance_rows(ws: Workspace) -> list[dict]:
    rows = []
    for sid, devices in ws.plans.items():
        for name, device in devices.items():
            if name == "Req":
                continue
            for idx, pins in enumerate(device.io):
                key = f"{name}[{idx + 1}]" if device.is_array else name
                signals = [v for v in pins.values() if v in ws.cell.signals]
                rows.append(
                    {
                        "station": sid,
                        "name": ws.stations[sid].name,
                        "device": key,
                        "device_id": device.device_ids[idx],
                        "location": device.locations[idx],
                        "signals": signals,
                        "type": ws.station_types.get(sid, ""),
                    }
                )
    return rows
