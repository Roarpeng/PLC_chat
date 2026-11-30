"""Offline acceptance oracle for one interrupted tool task. All events are symbolic.

Future simulator/PLC adapters should emit these events at their acknowledged boundaries.
Tests below exercise the oracle with good and deliberately corrupted traces.
"""

from dataclasses import dataclass, replace

import pytest


@dataclass(frozen=True)
class Event:
    kind: str
    value: str = ""
    task: str = "JOB-B-07"
    tool: str = "B"


def check_service_trace(events: list[Event], valid_points: set[str]) -> None:
    if not events or events[0].kind != "working":
        raise ValueError("missing active task")
    task, tool = events[0].task, events[0].tool
    pending: set[str] = set()
    active = ""
    completed = 0
    paused = False
    host_point = ""
    terminal = ""
    for event in events[1:]:
        kind, value = event.kind, event.value
        if terminal:
            raise ValueError("event after terminal state")
        if (event.task, event.tool) != (task, tool):
            raise ValueError("task or tool changed")
        if kind == "request" and value in {"battery", "attachment"}:
            pending.add(value)
        elif kind == "pause_ack" and pending and not paused:
            paused = True
        elif kind == "service_start":
            if not paused or active or value not in pending:
                raise ValueError("service without pause or pending request")
            if value == "attachment" and "battery" in pending:
                raise ValueError("battery has priority")
            active = value
        elif kind == "service_verified" and active and value == active:
            pending.remove(active)
            active = ""
            completed += 1
        elif kind == "pc_resume_point" and value in valid_points:
            host_point = value
        elif kind == "resume":
            if pending or active or not paused or not completed:
                raise ValueError("unfinished maintenance")
            if not host_point or value != host_point:
                raise ValueError("missing or mismatched PC resume point")
            terminal = "resumed"
        elif kind == "fault":
            terminal = "fault"
        else:
            raise ValueError(f"unexpected event: {kind} {value}")
    if not terminal:
        raise ValueError("incomplete trace")


POINTS = {"P20", "P30"}


def service_episode(*requests: str) -> list[Event]:
    events = [Event("working"), *(Event("request", item) for item in requests), Event("pause_ack")]
    # Expected acknowledgements are specified independently of request arrival order.
    for item in ("battery", "attachment"):
        if item in requests:
            events.extend([Event("service_start", item), Event("service_verified", item)])
    return events + [Event("pc_resume_point", "P30"), Event("resume", "P30")]


@pytest.mark.parametrize("requests", [
    ("battery",), ("attachment",), ("attachment", "battery"), ("battery", "attachment"),
    ("battery", "battery", "attachment"),
])
def test_valid_maintenance(requests):
    check_service_trace(service_episode(*requests), POINTS)


@pytest.mark.parametrize(("index", "replacement", "reason"), [
    (3, Event("service_start", "battery"), "without pause"),
    (4, Event("service_start", "attachment"), "priority"),
    (5, Event("resume", "P30"), "unfinished maintenance"),
    (5, Event("service_verified", "attachment"), "unexpected event"),
    (6, Event("service_start", "attachment", tool="C"), "tool changed"),
    (8, Event("pc_resume_point", "P30", task="JOB-B-06"), "task or tool changed"),
    (8, Event("pc_resume_point", "unknown"), "unexpected event"),
    (9, Event("resume", "P20"), "mismatched PC"),
])
def test_rejects_corrupted_trace(index, replacement, reason):
    events = service_episode("attachment", "battery")
    events[index] = replacement
    with pytest.raises(ValueError, match=reason):
        check_service_trace(events, POINTS)


def test_resume_requires_host_even_when_both_services_are_done():
    events = service_episode("attachment", "battery")
    del events[-2]
    with pytest.raises(ValueError, match="missing or mismatched PC"):
        check_service_trace(events, POINTS)


def test_fault_ends_the_episode_without_automatic_resume():
    events = service_episode("battery")[:4] + [Event("fault")]
    check_service_trace(events, POINTS)
    with pytest.raises(ValueError, match="after terminal state"):
        check_service_trace(events + [replace(events[0], kind="resume", value="P30")], POINTS)
