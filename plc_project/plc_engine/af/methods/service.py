"""Offline checks for task-correlated handover and instance ownership."""

from __future__ import annotations

from typing import Any, Literal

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


def project_task_events(ws: Workspace) -> dict[str, Any]:
    """Construct project-specific pause/ack/resume events from ws.stations and evaluate them."""
    hs_by_station: dict[str, str] = {}
    for hs_id, hs in (ws.cell.handshakes or {}).items():
        req_link = ws.cell.links.get(hs.request)
        if req_link is not None:
            for endpoint in (req_link.source, req_link.target):
                sid = endpoint.split(".", 1)[0]
                hs_by_station.setdefault(sid, hs_id)

    all_events: list[Event] = []
    traces: list[dict[str, Any]] = []
    for sid, st in sorted(ws.stations.items()):
        if st.reserved:
            continue
        task_name = st.task_var or f"Task_{st.number}"
        req_name = f"{hs_by_station[sid]}@1" if sid in hs_by_station else (f"{st.request_var}@1" if st.request_var else f"{sid}_Cycle@1")
        work_step = next(
            (s.step for s in st.steps if s.step not in {st.initial_step, st.fault_step}),
            st.initial_step,
        )
        point = str(work_step)
        st_events = [
            Event(kind="pause", task=task_name, request=req_name, instance=sid, point=point),
            Event(kind="ack", task=task_name, request=req_name, instance=sid),
            Event(kind="resume", task=task_name, request=req_name, instance=sid, point=point),
        ]
        all_events.extend(st_events)
        st_eval = evaluate(st_events)
        traces.append(
            {
                "label": f"{st.name or sid} ({sid}) 任务断点恢复",
                "station": sid,
                "events": [e.model_dump() for e in st_events],
                **st_eval,
            }
        )
    evaluation = evaluate(all_events)
    return {
        "events": [e.model_dump() for e in all_events],
        "evaluation": evaluation,
        "traces": traces,
        "accepted": evaluation["accepted"],
        "blocked": evaluation["blocked"],
        "pending": evaluation["pending"],
    }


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
