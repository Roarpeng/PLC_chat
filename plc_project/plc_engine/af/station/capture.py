"""Sampling windows in the generated AF service protocol, including saved v1 workspaces."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .spec import Station


@dataclass(frozen=True)
class SamplingWindow:
    step: int
    channels: dict[str, str]
    faults: tuple[str, ...]
    unbound: tuple[str, ...]
    legacy: bool


def windows(ws, station: Station) -> dict[int, SamplingWindow]:
    """Use signal assignments, not device names, addresses or an assumed station number."""
    result = {}
    if not {"Sampling", "SampleReady"} <= station.vars.keys():
        return result
    for step in station.steps:
        if not any(item.set == "Sampling" and item.value is True for item in step.do):
            continue
        channels = {
            item.set: item.value[3:]
            for item in step.do
            if item.set
            and isinstance(item.value, str)
            and item.value.startswith("IO.")
            and item.value[3:] in ws.cell.signals
        }
        if not channels:
            continue
        faults = []
        for name, dev in ws.plans[station.station].items():
            for idx, pins in enumerate(dev.io, 1):
                if (
                    set(channels.values()).intersection(pins.values())
                    and "Error" in dev.driver.status
                ):
                    faults.append(name + (f"[{idx}]" if dev.is_array else "") + ".Error")
        result[step.step] = SamplingWindow(
            step.step,
            channels,
            tuple(faults),
            tuple(sig for sig in channels.values() if not ws.cell.signals[sig].address.strip()),
            not {"SampleValid", "SampleComplete"} <= station.vars.keys()
            or not any(s.set == "SampleReady" and s.value == "SampleValid" for s in step.then),
        )
    return result


@dataclass
class Observation:
    window: SamplingWindow
    first_issue: dict[str, int] = field(default_factory=dict)
    count: int = 0
    complete: bool = False
    interrupted: bool = False

    def measure(self, status: dict, variables: dict, scan: int) -> None:
        self.count += 1
        for name, signal in self.window.channels.items():
            value = status.get("IO." + signal)
            if type(value) not in (float, int) or not math.isfinite(value):
                self.first_issue.setdefault(signal, scan)
                variables[name] = None
        for key in self.window.faults:
            if key in status and status[key] not in (False, 0):
                self.first_issue.setdefault(key, scan)

    @property
    def valid(self) -> bool:
        return self.count > 0 and not self.first_issue and not self.interrupted

    def report(self) -> dict:
        return {
            "step": self.window.step,
            "channels": list(self.window.channels.values()),
            "unbound": list(self.window.unbound),
            "count": self.count,
            "complete": self.complete,
            "valid": self.valid and self.complete,
            "ready": self.valid and self.complete,
            "interrupted": self.interrupted,
            "first_issue": dict(self.first_issue),
            "source": "replay",
        }
