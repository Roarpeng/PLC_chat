"""Deterministic scan interpreter for the same parsed station steps used by SCL emission.

The caller supplies device status snapshots. This validates step decisions and
command order offline; it does not claim to execute the emitted SCL or a PLC.

只推演步序（EM 的 Sequence），不推演 Unit 的模式与状态。Unit 在中止过程中让步序停一两个扫描周期，
这里不体现；reaction 为 stop、hold 的报警要靠 Unit 才能走完，遇到时直接报不支持。
"""
from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import expr, graph
from .capture import Observation, windows
from .spec import AlarmRef, Handler, Statement, Station, Workspace, alarm_reaction


def _time_ms(value: str) -> int:
    match = re.fullmatch(r"T#(\d+)(ms|s|m|h)", value, re.IGNORECASE)
    if not match:
        raise ValueError(f"invalid time literal: {value}")
    return int(match.group(1)) * {"ms": 1, "s": 1000, "m": 60000, "h": 3600000}[match.group(2).lower()]


@dataclass
class Scan:
    step: int
    name: str
    state: str
    actions: list[dict[str, Any]] = field(default_factory=list)
    alarm: str = ""
    tool_on: bool = False
    condition: dict[str, Any] | None = None
    ports: dict[str, Any] = field(default_factory=dict)
    capture: dict[str, Any] | None = None


def _host_label(ws: Workspace) -> str:
    return next(
        (label for label in ws.cell.stations.values() if "上位机" in label or "host" in label.lower()),
        "上位机接口",
    )


def _providers(ws: Workspace, station_id: str, expression: str) -> list[dict[str, Any]]:
    """Trace every reference in ``expression`` back to its source station/port, interface, device, or host."""
    st = ws.stations[station_id]
    host_lbl = _host_label(ws)
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()

    def add(item: dict[str, Any]) -> None:
        key = (str(item["reference"]), str(item["endpoint"]))
        if key not in seen:
            seen.add(key)
            result.append(item)

    node = expr.parse(expression)
    for name, index_node, member in expr.iter_refs(node):
        if name == "IO" and member:
            signal = ws.cell.signals.get(member)
            if signal:
                if signal.owner_station:
                    source = signal.owner_station
                    kind = "station"
                else:
                    source = ws.cell.stations.get(signal.station, "外部接口")
                    kind = "external_interface"
                add({
                    "reference": f"IO.{member}",
                    "kind": kind,
                    "source": source,
                    "station_no": signal.station,
                    "endpoint": f"IO.{member}",
                })
        elif name == "Port" and member:
            target = f"{station_id}.{member}"
            link = next((lnk for lnk in ws.cell.links.values() if lnk.target == target), None)
            if link:
                add({
                    "reference": f"Port.{member}",
                    "kind": "port",
                    "source": link.source.split(".")[0],
                    "endpoint": link.source,
                    "link_id": link.id,
                })
            elif member in st.ports:
                add({
                    "reference": f"Port.{member}",
                    "kind": "port",
                    "source": station_id,
                    "endpoint": f"{station_id}.{member}",
                })
        elif name == "Host" and member:
            add({
                "reference": f"Host.{member}",
                "kind": "host",
                "source": host_lbl,
                "endpoint": f"Host.{member}",
            })
        elif name == "Param" and member:
            add({
                "reference": f"Param.{member}",
                "kind": "param",
                "source": host_lbl,
                "endpoint": f"Param.{member}",
            })
        elif name in st.devices and member:
            dev = st.devices[name]
            ref_name = f"{name}[...].{member}" if index_node is not None else f"{name}.{member}"
            add({
                "reference": ref_name,
                "kind": "device",
                "source": dev.label or name,
                "endpoint": ref_name,
            })
    return result


class StationReplay:
    def __init__(self, ws: Workspace, station_id: str, *, managed: bool = False) -> None:
        if ws.coordination and not managed:
            from .spec import SpecError
            raise SpecError("存在跨设备资源互锁，请使用全单元回放，单站无法判定许可")
        self.ws = ws
        self.station: Station = ws.stations[station_id]
        self.steps = {step.step: step for step in self.station.steps}
        self.step = self.station.initial_step
        self.previous_step = -1
        self.vars: dict[str, Any] = {
            name: False if kind == "Bool" else 0
            for name, kind in self.station.vars.items()
        }
        self.stack: list[int] = []
        self.status: dict[str, Any] = {}
        self.ports: dict[str, Any] = {
            name: False if port.type == "Bool" else 0
            for name, port in self.station.ports.items()
        }
        self.host: dict[str, Any] = {}
        self.previous_host: dict[str, bool] = {}
        self.params = {name: value.default for name, value in ws.cell.params.items()}
        self.elapsed_ms = 0
        self.wait_elapsed_ms = 0
        self.request_id = 0
        self.trace: list[Scan] = []
        self.denied:set[tuple[str,int]]=set()
        self.inhibited=False
        self.windows = windows(ws, self.station)
        self.capture: Observation | None = None
        self.provided_ports: set[str] = set()
        # 和生成的步序一致：到了这几个步骤，之前没返回的调用全部作废
        self._landing = {self.station.initial_step}
        if graph.has_fault_step(self.station):
            self._landing.add(self.station.fault_step)
        if self.station.stop_step is not None:
            self._landing.add(self.station.stop_step)

    def _ref(self, name: str, index: tuple | None, member: str | None) -> Any:
        if name == "Step":
            return self.step
        if name == "StepState":
            return 2 if self.step == self.station.fault_step else 0 if self.step == self.station.initial_step else 1
        if name == "Host":
            return self.host.get(member or "")
        if name == "Param":
            return self._value(self.params[member or ""])
        if name == "IO":
            return self.status.get(f"IO.{member}")
        if name == "Port":
            if self.station.ports[member].direction == "in" and member not in self.provided_ports:
                return None
            return self.ports[member or ""]
        if name in self.vars and member is None:
            return self.vars[name]
        suffix = f"[{self._eval(index)}]" if index is not None else ""
        key = f"{name}{suffix}.{member}" if member else name + suffix
        if key == "Req.Id":
            return self.request_id
        return self.status.get(key)

    def _eval(self, node: tuple) -> Any:
        kind = node[0]
        if kind == "lit":
            value = node[1]
            if value in {"TRUE", "FALSE"}:
                return value == "TRUE"
            if value.upper().startswith("T#"):
                return _time_ms(value)
            return float(value) if "." in value else int(value)
        if kind == "ref":
            return self._ref(node[1], node[2], node[3])
        if kind == "un":
            value = self._eval(node[2])
            if value is None:
                return None
            return not value if node[1] == "NOT" else -value
        _, op, left, right = node
        a, b = self._eval(left), self._eval(right)
        if op == "AND" and any(x is not None and not x for x in (a, b)):
            return False
        if op == "OR" and any(x is not None and bool(x) for x in (a, b)):
            return True
        if a is None or b is None or (op == "/" and b == 0):
            return None
        return {
            "OR": lambda: bool(a or b),
            "AND": lambda: bool(a and b),
            "=": lambda: a == b,
            "<>": lambda: a != b,
            "<": lambda: a < b,
            "<=": lambda: a <= b,
            ">": lambda: a > b,
            ">=": lambda: a >= b,
            "+": lambda: a + b,
            "-": lambda: a - b,
            "*": lambda: a * b,
            "/": lambda: a / b,
        }[op]()

    def _value(self, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        return self._eval(expr.parse(value))

    def _missing_refs(
        self,
        expression: str,
        provided_host: set[str],
        provided_ports: set[str],
    ) -> list[str]:
        node = expr.parse(expression)
        missing: list[str] = []
        seen: set[str] = set()

        def add(ref: str) -> None:
            if ref not in seen:
                seen.add(ref)
                missing.append(ref)

        for name, index_node, member in expr.iter_refs(node):
            if name == "IO" and member:
                key = f"IO.{member}"
                if self.status.get(key) is None:
                    add(key)
            elif name == "Port" and member:
                port = self.station.ports.get(member)
                if (
                    port is not None
                    and port.direction == "in"
                    and (member not in provided_ports or self.ports.get(member) is None)
                ):
                    add(f"Port.{member}")
            elif name == "Host" and member:
                if member not in provided_host or self.host.get(member) is None:
                    add(f"Host.{member}")
            elif name == "Param" and member:
                if member not in self.params or self.params[member] is None:
                    add(f"Param.{member}")
            elif name in self.vars and member is None and self.vars[name] is None:
                add(name)
            elif (
                name in {"Alarm", "Req"} and member and self._ref(name, index_node, member) is None
            ):
                add(f"{name}.{member}")
            elif name in self.station.devices and member:
                if index_node is not None:
                    try:
                        idx = self._eval(index_node)
                        key = f"{name}[{idx}].{member}"
                    except Exception:  # noqa: BLE001
                        key = f"{name}[?].{member}"
                else:
                    key = f"{name}.{member}"
                if self.status.get(key) is None:
                    add(key)
        return missing

    def _inspect_condition(
        self,
        expression: str,
        provided_host: set[str],
        provided_ports: set[str],
        *,
        expected: bool = True,
    ) -> dict[str, Any]:
        missing = self._missing_refs(expression, provided_host, provided_ports)
        providers = _providers(self.ws, self.station.station, expression)
        value = self._value(expression)
        observed = None if value is None else bool(value)
        return {
            "expression": expression,
            "expected": expected,
            "observed": observed,
            "missing": missing,
            "providers": providers,
        }

    def _statements(self, statements: tuple[Statement, ...], actions: list[dict[str, Any]]) -> None:
        for statement in statements:
            if statement.set is not None:
                if statement.set.startswith("Port."):
                    port_name = statement.set[5:]
                    port = self.station.ports.get(port_name)
                    if port is None or port.direction != "out":
                        raise ValueError(f"unknown output port: {statement.set}")
                    self.ports[port_name] = self._value(statement.value)
                else:
                    if statement.set not in self.vars:
                        raise ValueError(f"unknown replay variable: {statement.set}")
                    self.vars[statement.set] = self._value(statement.value)
            elif statement.call is not None:
                call = {
                    "call": statement.call,
                    "args": [self._value(value) for value in statement.args],
                }
                if statement.index is not None:
                    call["index"] = self._value(statement.index)
                if None in call["args"] or ("index" in call and call["index"] is None):
                    raise ValueError(
                        f"{self.station.station} 第 {self.step} 步 {statement.call} 缺少参数或实例编号"
                    )
                actions.append(call)
                if statement.call == "Req.New":
                    self.request_id += 1
            elif statement.if_ is not None and self._value(statement.if_):
                self._statements(statement.do, actions)

    def _jump(self, target: int) -> None:
        self.step = target
        self.elapsed_ms = 0
        self.wait_elapsed_ms = 0

    def _alarm_jump(self, alarm: AlarmRef) -> None:
        """Where an alarm without goto or call takes the steps. Only the abort reaction can be replayed."""
        reaction = alarm_reaction(alarm, False)
        if reaction != "abort":
            raise ValueError(
                f"{self.station.station}: 报警 {alarm.component}/{alarm.problem} 的 reaction 是 {reaction}，"
                "回放只推演步序，不推演 Unit 的停止和保持"
            )
        self._jump(self.station.fault_step)

    def _handlers(
        self,
        handlers: tuple[Handler, ...],
        actions: list[dict[str, Any]],
        return_step: int | None = None,
    ) -> str:
        undecided = False
        for handler in handlers:
            value = self._value(handler.if_)
            if value is None:
                undecided = True
                continue
            if not value or (undecided and handler.if_.strip().upper() == "TRUE"):
                continue
            self._statements(handler.do, actions)
            alarm = (
                f"{handler.alarm.component}/{handler.alarm.problem}"
                if handler.alarm is not None
                else ""
            )
            if handler.call is not None:
                ret = handler.return_ if handler.return_ is not None else return_step
                if ret is None:
                    raise ValueError(
                        f"{self.station.station}: handler call {handler.call} missing return step"
                    )
                if len(self.stack) >= 4:
                    raise ValueError("return stack overflow")
                self.stack.append(ret)
                self._jump(self.station.sequences[handler.call])
            elif handler.goto is not None:
                self._jump(handler.goto)
            elif handler.alarm is not None:
                self._alarm_jump(handler.alarm)
            return alarm
        return ""

    def scan(
        self,
        *,
        host: dict[str, Any] | None = None,
        status: dict[str, Any] | None = None,
        ports: dict[str, Any] | None = None,
        dt_ms: int = 100,
    ) -> Scan:
        if dt_ms <= 0:
            raise ValueError("dt_ms must be positive")
        self.status = dict(status or {})
        provided_ports: set[str] = set()
        self.provided_ports = provided_ports
        for name, value in (ports or {}).items():
            if name not in self.station.ports or self.station.ports[name].direction != "in":
                raise ValueError(f"unknown input port: {name}")
            self.ports[name] = value
            provided_ports.add(name)
        levels = dict(host or {})
        provided_host = set(levels)
        self.host = {**levels}
        for edge in ("Start", "Cancel", "Reset"):
            high = bool(levels.get(edge, False))
            if levels.get(edge) is not None:
                self.host[edge] = high and not self.previous_host.get(edge, False)
            # An omitted pulse is not held into the next scan. The contact itself remains unknown.
            self.previous_host[edge] = high

        if self.inhibited:
            self.step=self.station.fault_step
            self.host["Reset"]=self.host["Start"]=False
        if self.step in self._landing:
            self.stack.clear()
        current = self.steps[self.step]
        entered = self.step != self.previous_step
        self.previous_step = self.step
        if entered:
            self.elapsed_ms = 0
            self.wait_elapsed_ms = 0
        else:
            self.elapsed_ms += dt_ms

        guarded = not current.no_guard and self.step != self.station.fault_step
        wait_info = (
            self._inspect_condition(current.wait, provided_host, provided_ports)
            if current.wait is not None
            else None
        )
        when_details = [
            {"if": h.if_, **self._inspect_condition(h.if_, provided_host, provided_ports)}
            for h in current.when
        ]
        guard_details = (
            [
                {"if": g.if_, **self._inspect_condition(g.if_, provided_host, provided_ports)}
                for g in self.station.guards
            ]
            if guarded and self.station.guards
            else []
        )
        after_missing = (
            self._missing_refs(current.after, provided_host, provided_ports)
            if current.after is not None
            else []
        )
        after_providers = (
            _providers(self.ws, self.station.station, current.after)
            if current.after is not None
            else []
        )
        stable_target = (
            self._value(current.after)
            if current.after is not None
            else (self._value(current.stable) if current.stable is not None else current.stable_ms)
        )

        actions: list[dict[str, Any]] = []
        window = self.windows.get(current.step)
        if entered and window:
            self.capture = Observation(window)
            self.vars["SampleReady"] = False
        if (
            entered
            and not window
            and any(s.set == "SampleReady" and s.value is False for s in current.do)
        ):
            self.capture = None
        alarm = ""
        if guarded:
            alarm = self._handlers(self.station.guards, actions)
        if self.step == current.step:
            if entered:
                self._statements(current.do, actions)
                if current.call is not None:
                    if current.next is None or len(self.stack) >= 4:
                        raise ValueError("invalid sequence call")
                    self.stack.append(current.next)
                    self._jump(self.station.sequences[current.call])
            if self.step == current.step and current.when:
                alarm = self._handlers(current.when, actions, current.next) or alarm
            if window and self.capture and self.step == current.step:
                self.capture.measure(self.status, self.vars, len(self.trace) + 1)
                if "SampleValid" in self.vars:
                    self.vars["SampleValid"] = self.capture.valid
            if (
                self.step == current.step
                and current.call is None
                and (current.next is not None or current.return_)
            ):
                # Missing feedback is unknown. Negating a default False would otherwise
                # advance the step even though its diagnostic still says "unknown".
                ready = not after_missing and stable_target is not None
                if current.wait is not None:
                    ready = ready and bool(self._value(current.wait))
                if (self.station.station,current.step) in self.denied:
                    ready=False
                self.wait_elapsed_ms = self.wait_elapsed_ms + dt_ms if ready and not entered else 0
                if ready and not entered and self.wait_elapsed_ms >= stable_target:
                    self._statements(current.then, actions)
                    if window and self.capture:
                        self.capture.complete = True
                        self.vars["SampleReady"] = self.capture.valid
                    if current.return_:
                        if not self.stack:
                            raise ValueError("return stack underflow")
                        self._jump(self.stack.pop())
                    else:
                        self._jump(current.next)
                elif current.timeout_ms is not None and self.elapsed_ms >= current.timeout_ms:
                    if current.on_timeout is not None:
                        alarm = f"{current.on_timeout.alarm.component}/{current.on_timeout.alarm.problem}"
                        if current.on_timeout.goto is not None:
                            self._jump(current.on_timeout.goto)
                        else:
                            self._alarm_jump(current.on_timeout.alarm)

        if window and self.capture and self.step != current.step and not self.capture.complete:
            self.capture.interrupted = True
            self.vars["Sampling"] = self.vars["SampleReady"] = False
            if "SampleValid" in self.vars:
                self.vars["SampleValid"] = False
        condition: dict[str, Any] | None = None
        if wait_info is not None:
            condition = {**wait_info, "step": current.step}
            if when_details:
                condition["when"] = when_details
            if guard_details:
                condition["guards"] = guard_details
            if current.timeout_ms is not None:
                condition["timeout_ms"] = current.timeout_ms
                condition["elapsed_ms"] = self.elapsed_ms
            if stable_target is not None and stable_target > 0:
                condition["stable_ms"] = stable_target
                condition["wait_elapsed_ms"] = self.wait_elapsed_ms
        elif current.after is not None:
            condition = {
                "kind": "after",
                "step": current.step,
                "expression": current.after,
                "expected": True,
                "observed": None
                if after_missing or stable_target is None
                else (self.wait_elapsed_ms >= stable_target and not entered),
                "missing": after_missing,
                "providers": after_providers,
                "target_ms": stable_target,
                "wait_elapsed_ms": self.wait_elapsed_ms,
                "elapsed_ms": self.elapsed_ms,
            }
            if when_details:
                condition["when"] = when_details
            if guard_details:
                condition["guards"] = guard_details
            if current.timeout_ms is not None:
                condition["timeout_ms"] = current.timeout_ms
        elif self.step == current.step and (when_details or guard_details):
            items = when_details if when_details else guard_details
            all_missing = list(dict.fromkeys(m for item in items for m in item["missing"]))
            all_providers: list[dict[str, Any]] = []
            seen_prov: set[tuple[str, str]] = set()
            for item in items:
                for p in item["providers"]:
                    k = (str(p["reference"]), str(p["endpoint"]))
                    if k not in seen_prov:
                        seen_prov.add(k)
                        all_providers.append(p)
            any_true = any(item["observed"] is True for item in items)
            any_unknown = any(item["observed"] is None for item in items)
            condition = {
                "kind": "when" if when_details else "guards",
                "step": current.step,
                "expression": " OR ".join(item["if"] for item in items),
                "expected": True,
                "observed": None if (any_unknown and not any_true) else any_true,
                "missing": all_missing,
                "providers": all_providers,
            }
            if when_details:
                condition["when"] = when_details
            if guard_details:
                condition["guards"] = guard_details
            if current.timeout_ms is not None:
                condition["timeout_ms"] = current.timeout_ms
                condition["elapsed_ms"] = self.elapsed_ms

        tool = self.station.tool
        step_state = (
            2
            if self.step == self.station.fault_step
            else 0
            if self.step == self.station.initial_step
            else 1
        )
        tool_on = bool(
            tool
            and step_state == 1
            and self.steps[self.step].tool_on
            and (not tool.allow or self._value(tool.allow))
        )
        result = Scan(
            self.step,
            self.steps[self.step].name,
            "fault" if step_state == 2 else "idle" if step_state == 0 else "running",
            actions,
            alarm,
            tool_on,
            condition,
            {
                name: self.ports[name]
                for name, port in self.station.ports.items()
                if port.direction == "out"
            },
            self.capture.report() if self.capture else None,
        )
        self.trace.append(result)
        return result


def replay_scenario(ws: Workspace, station_id: str, scans: list[dict[str, Any]]) -> dict[str, Any]:
    """Run a JSON scan sequence and return the complete decision trace."""
    runner = StationReplay(ws, station_id)
    for number, item in enumerate(scans, 1):
        if not isinstance(item, dict) or not isinstance(item.get("host", {}), dict) or not isinstance(item.get("status", {}), dict):
            raise TypeError(f"scan {number} needs host and status objects")
        runner.scan(
            host=item.get("host"),
            status=item.get("status"),
            ports=item.get("ports"),
            dt_ms=int(item.get("dt_ms", 100)),
        )
    return {
        "schema": "af-replay/1",
        "spec_hash": ws.spec_hash(),
        "station": station_id,
        "final_step": runner.step,
        "vars": runner.vars,
        "trace": [asdict(scan) for scan in runner.trace],
    }


def replay_cell(ws: Workspace, scans: list[dict[str, Any]]) -> dict[str, Any]:
    """Route outputs after each call in the actual Unit / EM execution order."""
    from .coordination import Coordinator
    from .spec import SpecError

    def boot():
        coordination = Coordinator(ws) if ws.coordination else None
        from .scope import station_names

        names = station_names(ws)
        runners = {
            sid: StationReplay(ws, sid, managed=True)
            for sid in sorted(names, key=lambda k: (names[k].index, names[k].em_index))
        }
        status_keys = {
            sid: set(runner.station.devices) | {"IO", "Alarm", "Req"}
            for sid, runner in runners.items()
        }
        bus = {
            (sid, name): False if port.type == "Bool" else 0
            for sid, station in ws.stations.items()
            for name, port in station.ports.items()
            if port.direction == "out"
        }
        hs_tracker: dict[str, dict[str, Any]] = {
            hs_id: {"state": "idle", "req": False, "ack": False, "transactions": 0}
            for hs_id in ws.cell.handshakes
        }
        return coordination, runners, status_keys, bus, hs_tracker

    coordination, runners, status_keys, bus, hs_tracker = boot()
    all_violations: list[dict[str, Any]] = []
    default_host_owner = ws.cell.host.owner_station or min(runners)
    step_station = ws.cell.host.step_station or min(runners)
    trace: list[dict[str, Any]] = []

    for number, item in enumerate(scans, 1):
        if not isinstance(item, dict):
            raise TypeError(f"scan {number} must be an object")
        states: dict[str, Any] = {}
        statuses = item.get("status", {})
        host_cmd = dict(item.get("host") or {})
        dt_ms = int(item.get("dt_ms", 100))
        control = None
        cycle = item.get("power_cycle", False)
        if type(cycle) is not bool or (cycle and not coordination):
            raise SpecError("掉电事件需要已声明的资源复核规则及布尔标记")
        previous = trace[-1] if trace else {}
        if cycle:
            coordination, runners, status_keys, bus, hs_tracker = boot()
            coordination.cold_start()
        if coordination:
            denied, control = coordination.tick(
                {} if cycle else previous.get("stations", {}),
                host_cmd,
                dt_ms,
                item.get("resource_review") or {},
            )
            if cycle:
                control["blackout"] = {
                    "last_scan": previous.get("scan"),
                    "task": previous.get("host", {}).get("cmd", {}).get("TaskNo"),
                    "steps": {
                        sid: state["step"] for sid, state in previous.get("stations", {}).items()
                    },
                    "claims": [
                        {key: z[key] for key in ("name", "owner", "ticket", "waiting")}
                        for z in previous.get("coordination", {}).get("zones", [])
                        if z["owner"] or z["waiting"]
                    ],
                }
            for runner in runners.values():
                runner.denied = denied
                runner.inhibited=control["locked"]
        scan_violations: dict[str, list[dict[str, Any]]] = {hs_id: [] for hs_id in ws.cell.handshakes}

        for sid, runner in runners.items():
            inputs: dict[str, Any] = {}
            for link in ws.cell.links.values():
                target_sid, target_port = link.target.split(".")
                if target_sid == sid:
                    source_sid, source_port = link.source.split(".")
                    inputs[target_port] = bus[source_sid, source_port]
            if isinstance(statuses, dict):
                if sid in statuses and isinstance(statuses[sid], dict):
                    station_status = statuses[sid]
                elif len(runners) == 1:
                    station_status = statuses
                else:
                    station_status = {
                        k: v
                        for k, v in statuses.items()
                        if k not in runners and not isinstance(v, dict)
                    }
            else:
                station_status = {}
            evaluated_step = runner.step
            local_before = dict(runner.vars)
            result = runner.scan(host=host_cmd, status=station_status, ports=inputs, dt_ms=dt_ms)
            # Inputs read by this EM, not the end-of-scan bus (another EM may write later).
            # Missing variables must remain absent. Never fill in a missing contact with False.
            observations = {
                **{
                    key: value
                    for key, value in station_status.items()
                    if isinstance(value, (int, float, bool))
                    and key.partition("[")[0].partition(".")[0] in status_keys[sid]
                },
                **local_before,
                **{
                    f"Host.{key}": runner.host[key] for key in host_cmd if host_cmd[key] is not None
                },
                **{f"Port.{key}": value for key, value in inputs.items()},
                **{f"Port.{key}": value for key, value in result.ports.items()},
                "Step": evaluated_step,
            }
            states[sid] = {
                **asdict(result),
                "observations": observations,
                "evaluated_step": evaluated_step,
            }
            for name, value in result.ports.items():
                bus[sid, name] = value

            # Track handshake transitions immediately after this station updates its outputs
            for hs_id, hs in ws.cell.handshakes.items():
                req_link = ws.cell.links[hs.request]
                ack_link = ws.cell.links[hs.ack]
                req_sid, req_port = req_link.source.split(".")
                ack_sid, ack_port = ack_link.source.split(".")
                tr = hs_tracker[hs_id]
                if sid == req_sid:
                    new_req = bool(bus[req_sid, req_port])
                    old_req = tr["req"]
                    if not old_req and new_req:
                        if tr["ack"] or tr["state"] != "idle":
                            v = {
                                "scan": number,
                                "handshake": hs_id,
                                "station": sid,
                                "code": "double_trigger_or_ack_high",
                                "message": f"第 {number} 扫描 {sid} 在 ack 未复位时再次置位 {req_link.source}",
                            }
                            scan_violations[hs_id].append(v)
                            all_violations.append(v)
                        tr["state"] = "req_high"
                    elif old_req and not new_req:
                        if tr["state"] == "req_high":
                            v = {
                                "scan": number,
                                "handshake": hs_id,
                                "station": sid,
                                "code": "request_dropped_before_ack",
                                "message": f"第 {number} 扫描 {sid} 在未收到 ack 前复位 {req_link.source}",
                            }
                            scan_violations[hs_id].append(v)
                            all_violations.append(v)
                        tr["state"] = "req_low"
                    tr["req"] = new_req
                if sid == ack_sid:
                    new_ack = bool(bus[ack_sid, ack_port])
                    old_ack = tr["ack"]
                    if not old_ack and new_ack:
                        if not tr["req"]:
                            v = {
                                "scan": number,
                                "handshake": hs_id,
                                "station": sid,
                                "code": "ack_without_request",
                                "message": f"第 {number} 扫描 {sid} 在没有 request 时置位 {ack_link.source}",
                            }
                            scan_violations[hs_id].append(v)
                            all_violations.append(v)
                        tr["state"] = "ack_high"
                    elif old_ack and not new_ack:
                        if tr["req"]:
                            v = {
                                "scan": number,
                                "handshake": hs_id,
                                "station": sid,
                                "code": "ack_dropped_before_request_low",
                                "message": f"第 {number} 扫描 {sid} 在 request 未复位时复位 {ack_link.source}",
                            }
                            scan_violations[hs_id].append(v)
                            all_violations.append(v)
                        if tr["state"] == "req_low":
                            tr["transactions"] += 1
                        tr["state"] = "idle"
                    tr["ack"] = new_ack

        host_sts: dict[str, Any] = {}
        for field_name, st_spec in ws.cell.host.status.items():
            owner = st_spec.owner_station or default_host_owner
            host_sts[field_name] = runners[owner]._value(st_spec.value)

        opc_diag = {
            sid: {
                "iCurrentStep": states[sid]["step"],
                "iState": 2 if states[sid]["state"] == "fault" else 0 if states[sid]["state"] == "idle" else 1,
                "bFault": states[sid]["state"] == "fault",
                "wBlockCode": states[sid]["alarm"] or "",
            }
            for sid in runners
        }
        fault_fn = all if ws.cell.host.fault_rule == "all" else any
        main_summary = {
            "o_bFault": fault_fn(diag["bFault"] for diag in opc_diag.values()),
            "o_iStep": opc_diag[step_station]["iCurrentStep"],
            "opc_diag": opc_diag,
        }
        handshakes_snap = {
            hs_id: {
                "state": hs_tracker[hs_id]["state"],
                "request": hs_tracker[hs_id]["req"],
                "ack": hs_tracker[hs_id]["ack"],
                "transactions": hs_tracker[hs_id]["transactions"],
                "violations": scan_violations[hs_id],
            }
            for hs_id in ws.cell.handshakes
        }
        trace.append({
            "scan": number,
            "dt_ms": dt_ms,
            **({"coordination":control} if control else {}),
            "stations": states,
            "links": {key: bus[tuple(link.source.split("."))] for key, link in ws.cell.links.items()},
            "host": {"cmd": host_cmd, "status": host_sts},
            "main": main_summary,
            "handshakes": handshakes_snap,
        })

    return {
        "schema": "af-cell-replay/1",
        "spec_hash": ws.spec_hash(),
        "trace": trace,
        "handshake_violations": all_violations,
        "final": {
            sid: {
                "step": runner.step,
                "state": "fault" if runner.step == runner.station.fault_step else "idle" if runner.step == runner.station.initial_step else "running",
                "vars": runner.vars,
                "ports": dict(runner.ports),
            }
            for sid, runner in runners.items()
        },
    }


def compare_replays(base_result: dict[str, Any], candidate_result: dict[str, Any]) -> dict[str, Any]:
    """Compare two replay results (single-station or multi-station cell) and report the first and all diffs."""
    t1 = base_result.get("trace", [])
    t2 = candidate_result.get("trace", [])
    diffs: list[dict[str, Any]] = []
    divergent_scans: list[int] = []
    first_divergence: dict[str, Any] | None = None
    is_cell = base_result.get("schema") == "af-cell-replay/1" or candidate_result.get("schema") == "af-cell-replay/1"

    def _diff_station(scan_no: int, sid: str, s1: dict[str, Any], s2: dict[str, Any]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for field_name in ("step", "state", "actions", "alarm", "tool_on", "ports"):
            if s1.get(field_name) != s2.get(field_name):
                entry = {
                    "scan": scan_no,
                    "station": sid,
                    "field": field_name,
                    "base": s1.get(field_name),
                    "candidate": s2.get(field_name),
                }
                diffs.append(entry)
                found.append(entry)
        return found

    for idx in range(max(len(t1), len(t2))):
        scan_no = idx + 1
        if idx >= len(t1) or idx >= len(t2):
            sid = "" if is_cell else (candidate_result.get("station") or base_result.get("station") or "")
            diffs.append({
                "scan": scan_no,
                "station": sid,
                "field": "trace_length",
                "base": len(t1) if idx >= len(t1) else t1[idx],
                "candidate": len(t2) if idx >= len(t2) else t2[idx],
            })
            divergent_scans.append(scan_no)
            if first_divergence is None:
                first_divergence = {"scan": scan_no, "station": sid, "length_mismatch": True}
            break
        r1, r2 = t1[idx], t2[idx]
        if is_cell:
            st1 = r1.get("stations", {})
            st2 = r2.get("stations", {})
            scan_diffs: list[dict[str, Any]] = []
            for sid in sorted(set(st1) | set(st2)):
                if sid not in st1 or sid not in st2:
                    entry = {
                        "scan": scan_no,
                        "station": sid,
                        "field": "station_presence",
                        "base": sid in st1,
                        "candidate": sid in st2,
                    }
                    diffs.append(entry)
                    scan_diffs.append(entry)
                else:
                    scan_diffs.extend(_diff_station(scan_no, sid, st1[sid], st2[sid]))
            for field_name in ("links", "main", "handshakes"):
                if r1.get(field_name) != r2.get(field_name):
                    entry = {
                        "scan": scan_no,
                        "station": "",
                        "field": field_name,
                        "base": r1.get(field_name),
                        "candidate": r2.get(field_name),
                    }
                    diffs.append(entry)
                    scan_diffs.append(entry)
            if scan_diffs:
                divergent_scans.append(scan_no)
                if first_divergence is None:
                    first_sid = scan_diffs[0]["station"]
                    bs = st1.get(first_sid, {}) if first_sid else {}
                    cs = st2.get(first_sid, {}) if first_sid else {}
                    first_divergence = {
                        "scan": scan_no,
                        "station": first_sid,
                        "base_step": bs.get("step"),
                        "candidate_step": cs.get("step"),
                        "differences": scan_diffs,
                        "links_differ": r1.get("links") != r2.get("links"),
                    }
        else:
            sid = str(candidate_result.get("station") or base_result.get("station") or "")
            scan_diffs = _diff_station(scan_no, sid, r1, r2)
            if scan_diffs:
                divergent_scans.append(scan_no)
                if first_divergence is None:
                    first_divergence = {
                        "scan": scan_no,
                        "station": sid,
                        "base_step": r1.get("step"),
                        "candidate_step": r2.get("step"),
                        "base_state": r1.get("state"),
                        "candidate_state": r2.get("state"),
                        "condition": r2.get("condition") or r1.get("condition"),
                        "differences": scan_diffs,
                    }

    if not diffs:
        return {
            "first_diff_scan": 0,
            "station": "",
            "summary": "两次回放结果完全一致",
            "diffs": [],
            "divergent": False,
            "divergent_scan_count": 0,
            "divergent_scans": [],
            "first_divergence": None,
        }
    first = diffs[0]
    scope = first["station"] or "单元"
    summary = f"第 {first['scan']} 扫描周期在 {scope} 首次出现差异：{first['field']}（{first['base']} -> {first['candidate']}）"
    return {
        "first_diff_scan": first["scan"],
        "station": first["station"],
        "summary": summary,
        "diffs": diffs,
        "divergent": True,
        "divergent_scan_count": len(divergent_scans),
        "divergent_scans": divergent_scans[:100],
        "first_divergence": first_divergence,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay a station's parsed YAML steps offline")
    parser.add_argument("workspace", type=Path)
    parser.add_argument("station")
    parser.add_argument("scenario", type=Path, help="JSON array of {host,status,dt_ms} scans")
    options = parser.parse_args(argv)
    scans = json.loads(options.scenario.read_text(encoding="utf-8"))
    if not isinstance(scans, list):
        parser.error("scenario must be a JSON array")
    print(json.dumps(replay_scenario(Workspace(options.workspace), options.station, scans),
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
