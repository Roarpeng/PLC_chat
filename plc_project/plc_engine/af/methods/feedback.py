"""Counterfactual review of two sensor predicates. Never writes a PLC signal."""

from __future__ import annotations

from ..station import expr
from ..station.replay import _time_ms
from ..station.spec import Workspace
from .library import Case


def compare(samples: list[Case], stable_ms: int, mismatch_ms: int | None) -> dict:
    """Durations are contiguous intervals. A missing channel breaks all timing evidence."""
    elapsed = 0
    started = {"either": None, "both": None, "mismatch": None}
    first = dict(started)
    divergence = None
    rows = []
    for sample in samples:
        end = elapsed + sample.duration_ms
        known = sample.a is not None and sample.b is not None
        conditions = {
            "either": not sample.a or not sample.b,
            "both": not sample.a and not sample.b,
            "mismatch": sample.a != sample.b,
        }
        results = {}
        for name, condition in conditions.items():
            threshold = mismatch_ms if name == "mismatch" else stable_ms
            if not known or threshold is None:
                started[name] = None
                results[name] = None
                continue
            if not condition:
                started[name] = None
                results[name] = False
                continue
            if started[name] is None:
                started[name] = elapsed
            at = started[name] + threshold
            results[name] = at <= end
            if at <= end and first[name] is None:
                first[name] = at
        if known and divergence is None and results["either"]:
            onset = max(elapsed, started["either"] + stable_ms)
            if started["both"] is None or started["both"] + stable_ms > onset:
                divergence = onset
        rows.append({**sample.model_dump(), "end_ms": end, **results})
        elapsed = end
    return {"first_ms": first, "divergence_ms": divergence, "intervals": rows}


def _negative(node):
    if node[:2] == ("un", "NOT") and node[2][0] == "ref":
        return node[2]
    return None


def targets(ws: Workspace) -> list[dict]:
    """Resolve physical inputs by driver and AST, including indexed dock instances."""
    out = []
    for sid, station in ws.stations.items():
        devices = ws.plans[sid]
        for step in station.steps:
            if not step.wait or step.stable:
                continue
            tree = expr.parse(step.wait)
            ref = _negative(tree)
            base = {
                "station": sid,
                "name": station.name,
                "step": step.step,
                "caption": step.name,
                "expression": step.wait,
                "stable_ms": step.stable_ms,
            }
            if ref and ref[1] in devices and ref[3] == "ToolPresent":
                device = devices[ref[1]]
                if device.spec.driver != "dock":
                    continue
                delay = device.spec.params.get(
                    "i_tMismatchTime", device.driver.pins_in["i_tMismatchTime"].init
                )
                try:
                    mismatch = _time_ms(str(delay))
                except ValueError:
                    mismatch = None
                for idx, pins in enumerate(device.io, 1):
                    if ref[2] and ref[2][0] == "lit" and ref[2][1] != str(idx):
                        continue
                    pair = [pins.get(pin) for pin in ("i_bToolPosA", "i_bToolPosB")]
                    if all(pair):
                        out.append(
                            {
                                **base,
                                "instance": idx,
                                "inputs": pair,
                                "rule": "either",
                                "mismatch_ms": mismatch,
                            }
                        )
            elif tree[:2] == ("bin", "AND"):
                pair = []
                for branch in tree[2:]:
                    source = _negative(branch)
                    if not source or source[1] not in devices or source[3] != "Active" or source[2]:
                        break
                    device = devices[source[1]]
                    if device.spec.driver != "digital_sensor":
                        break
                    pair.append(device.io[0]["i_bRaw"])
                if len(set(pair)) == 2:
                    out.append({**base, "inputs": pair, "rule": "both", "mismatch_ms": None})
    return out
