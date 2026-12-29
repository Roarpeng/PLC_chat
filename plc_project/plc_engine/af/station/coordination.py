"""Typed coordination policy. Replay and AF use the same validated steps and priority order."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, ValidationError

from ..methods.resources import Resource, Scenario, Strict, catalog, signature
from . import expr, graph
from .spec import SpecError


class Policy(Strict):
    resources: list[Resource] = Field(min_length=1, max_length=8)
    timeout_ms: int = Field(ge=1, le=86400000)
    priority: Literal["listed"]
    recovery: Literal["review_reset"]
    restart: Literal["review_idle"] | None = None
    source: str = Field(min_length=1, max_length=4000)


def descendants(policy, index, member):
    """Properly contained claims, outer zones always precede inner zones."""
    for zone_id, zone in enumerate(policy.resources, 1):
        if zone_id <= index:
            continue
        for ordinal, child in enumerate(zone.members, 1):
            if child.station == member.station and child.request[0] in member.hold:
                yield zone_id, ordinal


def _flatten_and(node: tuple) -> list[tuple]:
    if node[:2] == ("bin", "AND"):
        return _flatten_and(node[2]) + _flatten_and(node[3])
    return [node]


def _contains_host_reset(node: tuple) -> bool:
    if node == ("ref", "Host", None, "Reset"):
        return True
    if node[:2] == ("bin", "OR"):
        return _contains_host_reset(node[2]) or _contains_host_reset(node[3])
    return False


def _is_valid_fault_reset_cond(if_expr: str) -> bool:
    try:
        tree = expr.parse(if_expr)
    except expr.ExprError:
        return False
    factors = _flatten_and(tree)
    has_not_alarm = ("un", "NOT", ("ref", "Alarm", None, "Active")) in factors
    has_host_reset = any(_contains_host_reset(f) for f in factors)
    return has_not_alarm and has_host_reset


def _is_benign_reset_stmt(stmt: Any) -> bool:
    if stmt.call is not None or stmt.if_ is not None or stmt.set is None:
        return False
    if stmt.set in {"Port.ErrorID", "PendingTimeoutErrID"}:
        return stmt.value in (0, 0.0, "0")
    if stmt.set == "OpMutexBusy":
        return stmt.value in (False, "FALSE", 0)
    return False


def validate(ws, raw):
    if raw is None:
        return None
    try:
        policy = Policy.model_validate(raw)
    except ValidationError as exc:
        err = exc.errors()[0]
        raise SpecError(
            "共享资源规则不完整或包含未支持字段 · " + ".".join(map(str, err["loc"]))
        ) from exc
    devices = catalog(ws)
    signature(ws, Scenario(resources=policy.resources), devices)
    ids = [s.number for s in ws.stations.values()]
    if len(ids) != len(set(ids)) or any(not 0 <= n <= 32766 for n in ids):
        raise SpecError("资源协调要求每个执行工站具有唯一且有效的位置编号")
    for station in ws.stations.values():
        if station.reserved:
            continue
        if not graph.has_fault_step(station):
            raise SpecError(f"{station.station} 缺少故障处理步，无法执行全单元中止复核")
        fault = next(s for s in station.steps if s.step == station.fault_step)
        if fault.next is not None or fault.return_ or fault.call or fault.on_timeout or not fault.when:
            raise SpecError(f"{station.station} 缺少从故障步显式复位到待命的路径")
        reset_h = fault.when[0]
        extra_branches = fault.when[1:]
        if (
            reset_h.goto != station.initial_step
            or reset_h.call
            or reset_h.return_ is not None
            or reset_h.alarm is not None
            or not _is_valid_fault_reset_cond(reset_h.if_)
            or not all(_is_benign_reset_stmt(stmt) for stmt in reset_h.do)
            or any(
                h.goto is not None
                or h.call is not None
                or h.return_ is not None
                or h.alarm is not None
                or not h.do
                for h in extra_branches
            )
        ):
            raise SpecError(f"{station.station} 缺少从故障步显式复位到待命的路径")
    covered = set()
    for index, r in enumerate(policy.resources):
        for m in r.members:
            st = ws.stations[m.station]
            if st.role == "process":
                raise SpecError("调度节点不能作为物理占用方")
            if len(m.request) != 1:
                raise SpecError(f"{m.station} 每段占用须从唯一申请步进入")
            key = (m.station, m.request[0])
            if key in covered:
                raise SpecError(f"{m.station} 同一步不能同时申请多个资源，请按同一互斥区建模")
            covered.add(key)
            entry = next(s for s in st.steps if s.step == m.request[0])
            if (
                entry.next != m.hold[0]
                or entry.call
                or entry.return_
                or entry.when
                or entry.do
                or entry.tool_on
            ):
                raise SpecError(
                    f"{m.station} 第 {entry.step} 步应为无进入动作的申请步，并直接转到第 {m.hold[0]} 步"
                )
            if entry.timeout_ms and entry.timeout_ms <= policy.timeout_ms:
                raise SpecError(
                    f"{m.station} 资源等待超时应小于申请步骤原超时 {entry.timeout_ms} ms"
                )
            path = dict(zip(m.hold, [entry.step, *m.hold[:-1]], strict=True))
            steps = {s.step: s for s in st.steps}
            for dest, origin in path.items():
                prev = steps[origin]
                if prev.next != dest or prev.call or prev.return_ or prev.when or prev.placeholder:
                    raise SpecError(
                        f"{m.station} 占用路径须按实际连续步骤排列，核对 {origin} → {dest}"
                    )
            if len(m.hold) > 1 and (steps[m.hold[-1]].call or steps[m.hold[-1]].return_):
                raise SpecError(f"{m.station} 占用路径不能以子程序调用或返回结束")
            for s in st.steps:
                if (
                    (s.next in path and path[s.next] != s.step)
                    or any(h.goto in m.hold or h.return_ in m.hold for h in s.when)
                    or s.on_timeout
                    and s.on_timeout.goto in m.hold
                ):
                    raise SpecError(f"{m.station} 存在绕过许可进入占用步的路径")
            if any(h.goto in m.hold or h.return_ in m.hold for h in st.guards) or set(
                st.sequences.values()
            ).intersection(m.hold):
                raise SpecError(f"{m.station} 占用步不能另有跳转入口")
            for other in policy.resources[:index]:
                for outer in other.members:
                    if outer.station != m.station:
                        continue
                    claim = set(m.request + m.hold)
                    if claim.intersection(outer.request + outer.hold) and not claim.issubset(
                        outer.hold
                    ):
                        raise SpecError(
                            f"{m.station} 的 {other.name} 与 {r.name} 交叉或倒序，请按外层到内层声明且完全包含"
                        )
    return policy


def unresolved(contact):
    if contact["driver"] == "port":
        return not contact.get("provider")
    return not contact["inputs"] or any(not pin["address"].strip() for pin in contact["inputs"])


def describe(ws):
    p = ws.coordination
    if not p:
        return None
    devices = catalog(ws)
    return {
        **p.model_dump(exclude_none=True),
        "controls": [
            {
                "index": i,
                "name": zone.name,
                "members": [
                    {
                        "number": ws.stations[m.station].number,
                        "station": m.station,
                        "name": devices[m.station]["label"],
                        "request": m.request[0],
                        "hold": m.hold[0],
                        **({"path": m.hold} if len(m.hold) > 1 else {}),
                        **(
                            {"children": [p.resources[k - 1].name for k, _ in descendants(p, i, m)]}
                            if any(descendants(p, i, m))
                            else {}
                        ),
                        "contacts": [
                            {"key": key, "expected": value, **devices[m.station]["contacts"][key]}
                            for key, value in m.release.items()
                        ],
                    }
                    for m in zone.members
                ],
            }
            for i, zone in enumerate(p.resources, 1)
        ],
    }


def _value(data, key):
    v = data.get(key)
    return bool(v) if type(v) in (int, bool) and v in (0, 1) else None


class Coordinator:
    """Evaluate before the EM calls, using the preceding scan's sampled states."""

    def __init__(self, ws):
        self.ws = ws
        self.devices = catalog(ws)
        self.zones = [
            {
                "owner": None,
                "task": None,
                "sequence": 0,
                "entered": False,
                "elapsed": {},
                "pending_ms": 0,
                "pending": False,
            }
            for _ in ws.coordination.resources
        ]
        self.trip = None
        self.proof = set()
        self.epoch = 0
        self.prev_reset = False
        self.prev_confirm = False

    def cold_start(self):
        if not self.ws.coordination.restart:
            raise SpecError("工程未声明掉电复核策略，不能推定掉电后恢复行为")
        # Non-retentive start. Never import the old task or grants as authority.
        self.epoch = 1
        self.trip = {
            "reason": "restart",
            "zone": 0,
            "task": 0,
            "station": "*",
            "step": -1,
            "epoch": 1,
        }
        self.prev_reset = self.prev_confirm = True
        self.proof = {
            (i, m.station)
            for i, r in enumerate(self.ws.coordination.resources, 1)
            for m in r.members
        }

    def tick(self, previous, host, dt, decision):
        if not isinstance(decision, dict) or dt <= 0:
            raise SpecError("资源回放需要有效的复核数据和正数扫描周期")
        reset = host.get("Reset") is True and not self.prev_reset
        confirm = decision.get("confirm") is True and not self.prev_confirm
        self.prev_reset = host.get("Reset") is True
        self.prev_confirm = decision.get("confirm") is True
        task = host.get("TaskNo", 0)
        task_at_trip = task
        valid = type(task) is int and 0 < task <= 2147483647
        denied = set()
        problems = []
        report = []
        participants = set()
        for i, (rule, z) in enumerate(
            zip(self.ws.coordination.resources, self.zones, strict=True), 1
        ):
            requests = []
            inside = []
            contacts = {}
            for m in rule.members:
                sid = m.station
                denied.add((sid, m.request[0]))
                state = previous.get(sid, {})
                step = state.get("step")
                if step in m.request:
                    requests.append(sid)
                if step in m.hold:
                    inside.append(sid)
                contacts[sid] = all(
                    not unresolved(self.devices[sid]["contacts"][k])
                    and _value(state.get("observations", {}), k) is want
                    for k, want in m.release.items()
                )
            owner = z["owner"]
            participants.update((i, sid) for sid in inside)
            if owner:
                participants.add((i, owner))
            original_task = z["task"]
            pending = False
            if owner:
                z["entered"] |= owner in inside
                if task != z["task"] or not valid:
                    if not problems:
                        task_at_trip = original_task
                    problems.append((i, "task_changed", owner))
                if host.get("Cancel"):
                    problems.append((i, "cancel", owner))
                if owner not in requests + inside:
                    claim = next(m for m in rule.members if m.station == owner)
                    nested = any(
                        self.zones[k - 1]["owner"] == owner
                        for k, _ in descendants(self.ws.coordination, i, claim)
                    )
                    if contacts[owner] and not nested:
                        z.update(owner=None, task=None, entered=False, pending_ms=0)
                    else:
                        pending = True
                        z["pending_ms"] = z["pending_ms"] + dt if z["pending"] else 0
                        if z["pending_ms"] >= self.ws.coordination.timeout_ms:
                            problems.append((i, "release_timeout", owner))
            z["pending"] = pending
            if not pending:
                z["pending_ms"] = 0
            wrong = [s for s in inside if s != owner]
            if wrong:
                problems.append((i, "conflict", wrong[0]))
            if requests and (not valid or host.get("Cancel")):
                problems.append(
                    (i, "cancel" if host.get("Cancel") else "invalid_task", requests[0])
                )

            if not z["owner"] and requests and not self.trip and not problems:
                z.update(owner=requests[0], task=task, sequence=z["sequence"] + 1)
            waiting = []
            for m in rule.members:
                sid = m.station
                wait = sid in requests and sid != z["owner"]
                if wait:
                    z["elapsed"][sid] = z["elapsed"][sid] + dt if sid in z["elapsed"] else 0
                else:
                    z["elapsed"].pop(sid, None)
                if wait:
                    waiting.append(sid)
                    if z["elapsed"][sid] >= self.ws.coordination.timeout_ms:
                        problems.append((i, "wait_timeout", sid))
                if sid == z["owner"] and not z["entered"]:
                    denied.discard((sid, m.request[0]))
                if sid in requests and z["entered"] and sid == z["owner"]:
                    problems.append((i, "reentry", sid))
            report.append(
                {
                    "name": rule.name,
                    "owner": z["owner"],
                    "ticket": z["sequence"],
                    "waiting": waiting,
                    "requests": requests,
                    "inside": inside,
                    "released": owner if owner and not z["owner"] else None,
                    "release_ok": contacts,
                    "pending": pending,
                    "pending_ms": z["pending_ms"],
                    "wait_ms": dict(z["elapsed"]),
                }
            )
        affected = any(z["owner"] for z in self.zones) or any(r["requests"] for r in report)
        if affected:
            for sid, s in previous.items():
                if s["step"] in (
                    self.ws.stations[sid].stop_step,
                    self.ws.stations[sid].fault_step,
                ) or s.get("alarm"):
                    problems.append((0, "fault", sid))
        was_locked = self.trip is not None
        if problems and not self.trip:
            index, reason, station = problems[0]
            self.epoch += 1
            self.trip = {
                "epoch": self.epoch,
                "station": station,
                "step": previous[station]["step"],
                "task": task_at_trip,
                "reason": reason,
                "zone": index,
            }
        if self.trip:
            self.proof.update(participants)
        missing = [
            (i, sid) for i, sid in sorted(self.proof) if not report[i - 1]["release_ok"][sid]
        ]
        refusal = None
        if self.trip and was_locked and (confirm or reset):
            checkpoint = self.trip
            if not (confirm and reset):
                refusal = "复核与复位必须在同一扫描出现新上升沿"
            elif (
                (not valid and checkpoint["reason"] not in ("invalid_task", "restart"))
                or (
                    checkpoint["reason"] == "restart"
                    and (type(host.get("TaskNo")) is not int or not previous)
                )
                or task != checkpoint["task"]
                or any(
                    type(decision.get(k)) != type(checkpoint[k]) or decision[k] != checkpoint[k]
                    for k in ("epoch", "station", "step", "task")
                )
            ):
                refusal = "任务、实例、步号或复核轮次不一致"
            elif (
                missing
                or any(z["owner"] for z in self.zones)
                or any(r["requests"] or r["inside"] for r in report)
            ):
                refusal = "资源尚未释放或缺少退出反馈"
            elif any(
                s["step"] != self.ws.stations[sid].fault_step
                or s.get("alarm")
                or _value(s.get("observations", {}), "Alarm.Active") is not False
                for sid, s in previous.items()
            ):
                refusal = "故障状态未清除或缺少复位证据"
            elif any(
                any(
                    s["ports"].get(p)
                    for p, port in self.ws.stations[sid].ports.items()
                    if port.direction == "out" and port.type == "Bool"
                )
                for sid, s in previous.items()
            ):
                refusal = "握手输出尚未复位"
            elif host.get("Cancel") or host.get("Start"):
                refusal = "取消或启动信号仍有效"
            else:
                self.trip = None
                self.proof.clear()
        return denied, {
            "zones": report,
            "locked": self.trip is not None,
            "checkpoint": self.trip,
            **(
                {"pending_exit": [{"zone": i, "station": sid} for i, sid in missing]}
                if self.trip and self.trip["reason"] == "restart"
                else {}
            ),
            "refusal": refusal,
            "reviewed": was_locked and not self.trip,
        }
