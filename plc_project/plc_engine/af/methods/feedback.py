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


def _flatten_and(node):
    if node[:2] == ("bin", "AND"):
        return _flatten_and(node[2]) + _flatten_and(node[3])
    return [node]


def _extract_signed_ref(node):
    if node[0] == "ref":
        return node, False
    if node[:2] == ("un", "NOT") and node[2][0] == "ref":
        return node[2], True
    return None


def targets(ws: Workspace) -> list[dict]:
    """Resolve physical inputs by driver and AST, including indexed dock, dual sensor, and actuator pairs."""
    out = []
    seen: set[tuple[str, int, tuple[str, ...]]] = set()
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
                        key = (sid, step.step, tuple(pair))
                        if key not in seen:
                            seen.add(key)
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
                branches = _flatten_and(tree)
                sensor_sigs: list[tuple[str, str, bool]] = []
                seen_sensors: set[str] = set()
                actuator_refs: dict[tuple[str, int | None], dict[str, str]] = {}
                for branch in branches:
                    signed = _extract_signed_ref(branch)
                    if not signed:
                        continue
                    source, negated = signed
                    dev_name, idx_node, member = source[1], source[2], source[3]
                    if dev_name not in devices:
                        continue
                    device = devices[dev_name]
                    if (
                        device.spec.driver == "digital_sensor"
                        and member == "Active"
                        and idx_node is None
                        and dev_name not in seen_sensors
                    ):
                        raw_sig = device.io[0].get("i_bRaw")
                        if raw_sig:
                            seen_sensors.add(dev_name)
                            sensor_sigs.append((dev_name, raw_sig, negated))
                    elif (
                        device.spec.driver == "actuator_2pos"
                        and member in {"AtA", "AtB"}
                        and (idx_node is None or idx_node[0] == "lit")
                    ):
                        idx_num = int(idx_node[1]) if (idx_node is not None and idx_node[1].isdigit()) else None
                        io_idx = (idx_num - 1) if idx_num is not None else 0
                        if 0 <= io_idx < len(device.io):
                            pins = device.io[io_idx]
                            sig_a = pins.get("i_bAtA")
                            sig_b = pins.get("i_bAtB")
                            if sig_a and sig_b and sig_a != sig_b:
                                actuator_refs.setdefault((dev_name, idx_num), {})[member] = (
                                    sig_a if member == "AtA" else sig_b
                                )

                if len(sensor_sigs) >= 2:
                    # Prefer complementary pairs (e.g. PartPresent + PartEmpty) if >2 sensors exist
                    chosen = sensor_sigs[:2]
                    if len(sensor_sigs) > 2:
                        pos = [item for item in sensor_sigs if not item[2]]
                        neg = [item for item in sensor_sigs if item[2]]
                        if pos and neg:
                            chosen = [pos[0], neg[0]]
                    pair = [item[1] for item in chosen]
                    key = (sid, step.step, tuple(pair))
                    if len(set(pair)) == 2 and key not in seen:
                        seen.add(key)
                        out.append({**base, "inputs": pair, "rule": "both", "mismatch_ms": None})

                for (dev_name, idx_num), members in actuator_refs.items():
                    if {"AtA", "AtB"} <= members.keys():
                        pair = [members["AtA"], members["AtB"]]
                        key = (sid, step.step, tuple(pair))
                        if len(set(pair)) == 2 and key not in seen:
                            seen.add(key)
                            out.append(
                                {
                                    **base,
                                    **({"instance": idx_num} if idx_num is not None else {}),
                                    "inputs": pair,
                                    "rule": "both",
                                    "mismatch_ms": None,
                                }
                            )
    return out
