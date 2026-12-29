"""Read-only analysis of declared exclusive zones on immutable cell replay evidence.

A held step is evidence for a logical claim, never for a physical collision.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..station.spec import SpecError
from .service import Event, evaluate


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Claim(Strict):
    station: str
    request: list[int] = Field(min_length=1, max_length=64)
    hold: list[int] = Field(min_length=1, max_length=64)
    release: dict[str, bool] = Field(min_length=1, max_length=16)


class Resource(Strict):
    name: str = Field(min_length=1, max_length=64)
    members: list[Claim] = Field(min_length=2, max_length=24)


class Scenario(Strict):
    resources: list[Resource] = Field(min_length=1, max_length=8)
    # Optional counterfactual: suppress only release, never change the replay.
    delay_station: str = ""
    delay_resource: str = ""
    delay_until: int = Field(default=0, ge=0, le=2000)


class Checkpoint(Strict):
    station: str
    pause: int = Field(ge=1, le=2000)
    inspect: int = Field(ge=1, le=2000)
    owner: Literal["host", "controller"]
    point: int
    event: Literal[
        "normal",
        "cancel",
        "late",
        "repeat",
        "wrong_task",
        "wrong_request",
        "wrong_instance",
        "wrong_point",
    ] = "normal"


class ResourceCase(Strict):
    label: str
    scenario: Scenario
    fingerprint: str
    checkpoint: Checkpoint | None = None
    replay_id: str
    evidence_hash: str


def catalog(ws):
    out = {}
    for sid, st in ws.stations.items():
        if st.reserved:
            continue
        contacts = {}
        for name, plan in ws.plans[sid].items():
            if name not in st.devices:
                continue
            for i, pins in enumerate(plan.io):
                ref = f"{name}[{i + 1}]" if plan.is_array else name
                wiring = []
                for k, v in pins.items():
                    if v in ws.cell.signals and ws.cell.signals[v].dir == "I":
                        wiring.append({
                            "key": v,
                            "pin": k,
                            "address": ws.cell.signals[v].address,
                            "source": ws.cell.signals[v].source_file,
                            "row": ws.cell.signals[v].source_row,
                        })
                    elif k in plan.driver.pins_in and str(v).startswith("@"):
                        wiring.append({
                            "key": v,
                            "pin": k,
                            "address": v,
                            "source": "telegram",
                            "row": None,
                        })
                for alias, pin in plan.driver.status.items():
                    field = plan.driver.pins_out.get(pin)
                    if not field or field.type != "Bool":
                        continue
                    contacts[f"{ref}.{alias}"] = {
                        "device": plan.device_ids[i],
                        "location": plan.locations[i],
                        "label": st.devices[name].label or ref,
                        "driver": plan.spec.driver,
                        "inputs": wiring,
                    }
        for name, port in st.ports.items():
            if port.direction == "in" and port.type == "Bool":
                contacts["Port." + name] = {
                    "device": "",
                    "label": port.label or name,
                    "location": st.name,
                    "inputs": [],
                    "driver": "port",
                    "provider": next(
                        (l.source for l in ws.cell.links.values() if l.target == sid + "." + name),
                        None,
                    ),
                }
        steps = [
            {
                "number": s.step,
                "label": s.name,
                "wait": s.wait,
                "actions": [x.call for x in s.do if x.call],
            }
            for s in st.steps
            if s.step not in {st.initial_step, st.stop_step, st.fault_step}
        ]
        if steps and contacts:
            out[sid] = {
                "label": st.name or sid,
                "steps": steps,
                "contacts": contacts,
                "clients": list(ws.cell.allocations.get(sid, [])),
            }
    return out


def digest(data) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def signature(ws, scenario, devices=None):
    devices = devices if devices is not None else catalog(ws)
    names = set()
    definitions = {}
    for zone in scenario.resources:
        if zone.name in names:
            raise SpecError("资源名称重复")
        names.add(zone.name)
        ids = set()
        for m in zone.members:
            sid = m.station
            if sid not in devices or sid in ids:
                raise SpecError(f"{zone.name} 需要不同的有效设备实例")
            ids.add(sid)
            steps = set(m.request + m.hold)
            if len(steps) != len(m.request) + len(m.hold) or not steps <= {
                s["number"] for s in devices[sid]["steps"]
            }:
                raise SpecError(f"{sid} 申请和占用步骤需存在，不能重复或重叠")
            if not m.release.keys() <= devices[sid]["contacts"].keys():
                raise SpecError(f"{sid} 释放反馈未在当前实例中声明")
            definitions[sid] = ws.stations[sid].model_dump(mode="json", by_alias=True)
    if scenario.delay_until:
        if not any(
            z.name == scenario.delay_resource
            and any(m.station == scenario.delay_station for m in z.members)
            for z in scenario.resources
        ):
            raise SpecError("延迟演练的设备或资源不存在")
    elif scenario.delay_station or scenario.delay_resource:
        raise SpecError("请指定延迟截止扫描")
    return digest(
        [
            definitions,
            scenario.model_dump(),
            ws.cell.model_dump(mode="json", exclude={"method_lock","coordination"} if not ws.cell.coordination else {"method_lock"}),
            ws.registry.model_dump(mode="json"),
        ]
    )


def cycles(edges):
    """Strongly connected participants, without labelling downstream waiters as members."""

    def returns(start):
        todo = list(edges[start])
        seen = set()
        while todo:
            sid = todo.pop()
            if sid == start:
                return True
            if sid in seen:
                continue
            seen.add(sid)
            todo.extend(edges.get(sid, ()))
        return False

    return sorted(sid for sid in edges if returns(sid))


def analyze(ws, scenario: Scenario, frames: list[dict]):
    devices = catalog(ws)
    fingerprint = signature(ws, scenario, devices)
    if not frames or scenario.delay_until > len(frames):
        raise SpecError("扫描范围无效")
    held = {z.name: {} for z in scenario.resources}
    events = []
    history = []
    last = {}
    time = 0
    uncertain = set()
    for i, frame in enumerate(frames, 1):
        if frame["scan"] != i or type(frame.get("dt_ms")) is not int or frame["dt_ms"] <= 0:
            raise SpecError("记录存在采样缺口或缺少时间信息，请重新导入原始扫描")
        time += frame["dt_ms"]
        graph = defaultdict(set)
        states = {}
        for zone in scenario.resources:
            owners = held[zone.name]
            waiting = []
            released = []
            missing = []
            for m in zone.members:
                sid = m.station
                state = frame["stations"].get(sid)
                step = state.get("step") if state else None
                if step is None:
                    uncertain.add((zone.name, sid))
                    missing.append(sid)
                    continue
                if step in m.hold and sid not in owners:
                    owners[sid] = {
                        "station": sid,
                        "from": i,
                        "since_ms": time - frame["dt_ms"],
                        "entry": step,
                    }
                if (zone.name, sid) in uncertain:
                    missing.append(sid)
                if sid in owners:
                    readings = state.get("observations") or {}
                    inputs = [
                        {
                            "key": k,
                            "expected": expected,
                            "observed": bool(readings[k])
                            if type(readings.get(k)) in (int, bool) and readings[k] in (0, 1)
                            else None,
                        }
                        for k, expected in m.release.items()
                    ]
                    delayed = (
                        zone.name == scenario.delay_resource
                        and sid == scenario.delay_station
                        and i <= scenario.delay_until
                        and step not in m.hold
                    )
                    if any(r["observed"] is None for r in inputs):
                        missing.append(sid)
                    owners[sid] = {
                        **owners[sid],
                        "step": step,
                        "inside": step in m.hold,
                        "inputs": inputs,
                        "delayed": delayed,
                    }
                    if (
                        sid not in missing
                        and step not in m.hold
                        and not delayed
                        and all(r["observed"] == r["expected"] for r in inputs)
                    ):
                        released.append(sid)
                        del owners[sid]
                if step in m.request:
                    waiting.append(sid)
            for sid in waiting:
                for owner in owners:
                    if owner != sid and owner not in missing:
                        graph[sid].add(owner)
            blocked = [sid for sid in waiting if any(owner != sid for owner in owners)]
            kind = (
                "unknown"
                if missing
                else "conflict"
                if len(owners) > 1
                else "waiting"
                if blocked
                else "held"
                if owners
                else "competing"
                if len(waiting) > 1
                else "request"
                if waiting
                else "free"
            )
            states[zone.name] = {
                "kind": kind,
                "owners": list(owners.values()),
                "requests": waiting,
                "blocked": blocked,
                "missing": sorted(set(missing)),
                "released": released,
            }
        cycle = cycles(graph)
        history.append({"scan": i, "time_ms": time, "resources": states, "cycle": cycle})
        for name, state in states.items():
            marker = [state["kind"], state["owners"], state["requests"], state["missing"], cycle]
            if last.get(name) != marker or state["released"]:
                events.append(
                    {"scan": i, "time_ms": time, "resource": name, **state, "cycle": cycle}
                )
                last[name] = marker
    return {
        "fingerprint": fingerprint,
        "events": events,
        "history": history,
        "hypothetical": bool(scenario.delay_until),
    }


def recover(ws, scenario: Scenario, frames, report, checkpoint: Checkpoint):
    """Check evidence for an engineer's recovery review. This never changes the replay."""
    c = checkpoint
    if not c.pause <= c.inspect <= len(frames):
        raise SpecError("中断和复核扫描顺序无效")
    members = {m.station for z in scenario.resources for m in z.members}
    sid = c.station
    if sid not in members:
        raise SpecError("断点必须属于参与资源的实例")
    origin = frames[c.pause - 1]
    step = origin["stations"].get(sid, {}).get("step")
    if not any(
        step in m.request + m.hold
        for z in scenario.resources
        for m in z.members
        if m.station == sid
    ):
        raise SpecError("中断帧必须位于该实例的申请或占用步骤")
    task = origin["host"]["cmd"].get("TaskNo")
    has_task_no = (
        "TaskNo" in origin["host"]["cmd"]
        or any(
            isinstance(row.get("host", {}).get("cmd", {}).get("TaskNo"), int)
            for row in frames
        )
        or any(st.task_var for st in ws.stations.values())
    )
    reasons = []
    if has_task_no and (type(task) is not int or task <= 0):
        reasons.append("缺少可核对的任务号")
    if c.point != step:
        reasons.append("恢复点与中断记录不一致")
    links = origin.get("links", {})
    matches = [
        (key, h)
        for key, h in ws.cell.handshakes.items()
        if ws.cell.links[h.request].target.split(".")[0] == sid and links.get(h.request) is True
    ]
    evidence = {
        "task": task,
        "point": step,
        "station": sid,
        "owner": c.owner,
        "ack_scan": None,
        "reset_scan": None,
        "request": None,
    }
    if ws.cell.handshakes:
        if len(matches) != 1:
            reasons.append("中断时没有唯一活动的请求与回执对")
        else:
            key, h = matches[0]
            start = c.pause
            while start > 1 and frames[start - 2].get("links", {}).get(h.request) is True:
                start -= 1
            evidence["request"] = f"{key}@{start}"
            if start == 1 or any(
                frames[start - 2]["links"].get(k) is not False for k in (h.request, h.ack)
            ):
                reasons.append("缺少请求与回执已同时复位的起始证据")
            for row in frames[start - 1 : c.inspect]:
                n = row["scan"]
                req = row["links"].get(h.request)
                ack = row["links"].get(h.ack)
                if type(req) is not bool or type(ack) is not bool:
                    reasons.append("请求或回执缺测")
                    break
                if has_task_no and (
                    type(row["host"]["cmd"].get("TaskNo")) is not int
                    or row["host"]["cmd"].get("TaskNo") != task
                ):
                    reasons.append("任务已变化或任务号缺测")
                    break
                if row["host"]["cmd"].get("Cancel") or row["host"]["status"].get("Finished"):
                    reasons.append("任务已取消或已结束")
                if any(
                    row["host"]["cmd"].get(field) != origin["host"]["cmd"].get(field)
                    for field in ("ToolNo", "JobNo")
                    if field in origin["host"]["cmd"]
                ):
                    reasons.append("任务参数已变化，原断点需重新确认")
                if row.get("handshakes", {}).get(key, {}).get("violations"):
                    reasons.append("握手协议有违规记录")
                if evidence["reset_scan"] and (req or ack):
                    reasons.append("存在新一轮请求，旧断点已失效")
                if ack and req and not evidence["ack_scan"]:
                    evidence["ack_scan"] = n
                if not req and not evidence["ack_scan"]:
                    reasons.append("匹配回执前请求已撤销")
                if not req and not ack and not evidence["reset_scan"]:
                    evidence["reset_scan"] = n
            if not evidence["ack_scan"]:
                reasons.append("未观察到匹配回执")
            if not evidence["reset_scan"]:
                reasons.append("请求与回执尚未复位")
    if not has_task_no:
        claim_steps = {
            s
            for z in scenario.resources
            for m in z.members
            if m.station == sid
            for s in (m.request + m.hold)
        }
        initial_step = ws.stations[sid].initial_step
        returned_scan = None
        for row in frames[c.pause - 1 : c.inspect]:
            if row["host"]["cmd"].get("Cancel") or row["host"]["status"].get("Finished"):
                reasons.append("任务已取消或已结束")
            if any(
                row["host"]["cmd"].get(field) != origin["host"]["cmd"].get(field)
                for field in ("ToolNo", "JobNo")
                if field in origin["host"]["cmd"]
            ):
                reasons.append("任务参数已变化，原断点需重新确认")
            cur_step = row["stations"].get(sid, {}).get("step")
            if returned_scan is None:
                if cur_step == initial_step or (
                    cur_step is not None and cur_step not in claim_steps and cur_step != step
                ):
                    returned_scan = row["scan"]
            elif cur_step in claim_steps:
                reasons.append("存在新一轮占用，旧断点已失效")
                break
        if returned_scan is None:
            reasons.append("工站尚未完成周期并退出占用步骤")
        evidence["step_completed_scan"] = returned_scan
    statuses = report["history"][c.pause - 1 : c.inspect]
    # A quiet endpoint is not proof of a completed transfer: the selected participant
    # must have held and released each resource involved at its declared breakpoint.
    for zone in scenario.resources:
        if not any(m.station == sid and step in m.request + m.hold for m in zone.members):
            continue
        states = [s["resources"][zone.name] for s in statuses]
        if not any(any(o["station"] == sid for o in r["owners"]) for r in states):
            reasons.append(f"{zone.name} 未观察到中断实例进入占用步")
        if not any(sid in r["released"] for r in states):
            reasons.append(f"{zone.name} 缺少中断实例释放的证据")
    for row in statuses:
        if row["cycle"]:
            reasons.append("期间存在相互等待，需复核")
        for item in row["resources"].values():
            if item["kind"] == "conflict":
                reasons.append("期间存在逻辑占用冲突，需复核")
            if item["kind"] == "unknown":
                reasons.append("期间释放证据不完整")
    for name, item in statuses[-1]["resources"].items():
        if item["kind"] != "free":
            reasons.append(f"{name} 尚未确认空闲")
    for row in frames[c.pause - 1 : c.inspect]:
        if any(s.get("alarm") or s.get("state") == "fault" for s in row["stations"].values()):
            reasons.append("存在故障记录，需另验复位")
        if any((s.get("capture") or {}).get("first_issue") for s in row["stations"].values()):
            reasons.append("采集记录存在异常")
    if evidence["ack_scan"] and evidence["ack_scan"] < c.pause:
        reasons.append("回执早于中断，缺少新的确认")
    events = []
    req_token = evidence["request"] or (f"step@{c.pause}" if not ws.cell.handshakes else None)
    task_token = str(task) if task is not None else (f"cycle@{c.pause}" if not has_task_no else None)
    if req_token and task_token is not None:
        base = {"task": task_token, "instance": sid, "request": req_token}
        events = [Event(**base, kind="pause", point=str(step))]
        if c.event in ("late", "cancel"):
            events.append(Event(**base, kind="cancel"))
        if evidence["ack_scan"] and c.event != "cancel":
            ack = dict(base)
            if c.event == "wrong_task":
                ack["task"] = "other-" + str(task)
            if c.event == "wrong_request":
                ack["request"] = "old-" + evidence["request"]
            if c.event == "wrong_instance":
                ack["instance"] = next(st for st in sorted(members) if st != sid)
            events.append(Event(**ack, kind="ack"))
        if c.event != "cancel":
            events.append(
                Event(
                    **base,
                    kind="resume",
                    point="other" if c.event == "wrong_point" else str(c.point),
                )
            )
            if c.event == "repeat":
                events.append(events[-1])
        outcome = evaluate(events)
        reasons.extend(item["reason"] for item in outcome["blocked"])
        if c.event == "cancel":
            reasons.append("该请求已取消，断点作废")
        evidence["events"] = [e.model_dump() for e in events]
        evidence["event_check"] = outcome
    if c.event != "normal":
        reasons.append("反例演练不进入恢复复核")
    if scenario.delay_until:
        reasons.append("假设轨迹不能作为恢复依据")
    return {
        **evidence,
        "reasons": list(dict.fromkeys(reasons)),
        "eligible": not reasons,
        "event": c.event,
    }
