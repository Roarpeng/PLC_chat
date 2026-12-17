"""Read executable capabilities from the registry used by the selected workspace."""

from __future__ import annotations

import math
from typing import Any

from plc_engine.af.station.spec import SpecError

_HOST_REF_TYPES: dict[str, tuple[str, str]] = {
    "JobNo": ("Host.JobNo", "Int"),
    "Host.JobNo": ("Host.JobNo", "Int"),
    "ToolNo": ("Host.ToolNo", "Int"),
    "Host.ToolNo": ("Host.ToolNo", "Int"),
    "TaskNo": ("Host.TaskNo", "DInt"),
    "Host.TaskNo": ("Host.TaskNo", "DInt"),
}


def declarations(spec):
    pins = spec.get("pins_in") or {}
    result = {}
    for name, action in (spec.get("actions") or {}).items():
        params = {}
        for param in action.get("params", []):
            types = {
                pins.get(pin, {}).get("type", "")
                for pin, val in action.get("cmd", {}).items()
                if val == "{" + param + "}"
            }
            params[param] = next(iter(types)) if len(types) == 1 else ""
        result[name] = {
            "params": params,
            "outputs": list(action.get("cmd", {})),
            "pulses": list(action.get("oneshot", [])),
        }
    return {
        "commands": result,
        "feedback": {
            alias: (spec.get("pins_out") or {}).get(pin, {}).get("type", "结构成员")
            for alias, pin in (spec.get("status") or {}).items()
        },
    }


def validate(op, driver, cap):
    if len(op.devices) != 1 or not op.command or not op.timeout_ms or not op.feedback:
        raise SpecError(f"{op.label} 需要单台元件、动作名、明确的完成反馈与超时")
    if driver in ("robot_job", "actuator_2pos"):
        raise SpecError("机器人交接和双向执行件必须使用已有的握手或双到位服务")
    action = cap["commands"].get(op.command)
    if not action:
        raise SpecError(f"{driver} 未声明动作 {op.command}")
    if set(action["params"]) != set(op.arguments):
        raise SpecError(f"{op.label} 参数必须为 {list(action['params'])}")
    resolved: dict[str, Any] = {}
    for key, typ in action["params"].items():
        v = op.arguments[key]
        integer = {"Int": (-32768, 32767), "DInt": (-2147483648, 2147483647), "UInt": (0, 65535)}
        if isinstance(v, str):
            ref = _HOST_REF_TYPES.get(v.strip())
            ok = ref is not None and (ref[1] == typ or (ref[1] == "Int" and typ in ("Int", "DInt")))
            if ok and ref is not None:
                resolved[key] = ref[0]
        elif typ == "Bool":
            ok = type(v) is bool
            if ok:
                resolved[key] = v
        elif typ in integer:
            ok = type(v) is int and integer[typ][0] <= v <= integer[typ][1]
            if ok:
                resolved[key] = v
        elif typ in ("Real", "LReal"):
            ok = type(v) in (int, float) and math.isfinite(v) and abs(v) < 3.4e38
            if ok:
                resolved[key] = v
        else:
            ok = False
        if not ok:
            raise SpecError(f"{op.label} 参数 {key} 需要 {typ or '明确的驱动参数类型'}")
    for key in set(op.feedback) | set(op.requires):
        if cap["feedback"].get(key) != "Bool":
            raise SpecError(f"{op.label} 的条件 {key} 必须引用该驱动声明的布尔反馈")
    if not set(op.feedback) - {"Error", "Timeout", "Fault", "Impossible", "Overload"}:
        raise SpecError("仅凭无报警不能判定动作完成")
    return [resolved[k] for k in action["params"]]


def describe(ws):
    from .station_review import _scan_references

    references = _scan_references(ws)
    result = []
    for sid, station in ws.stations.items():
        for name, spec in station.devices.items():
            device = ws.plans[sid][name]
            cap = declarations(device.driver.model_dump())
            uses = []
            for key, entry in references.items():
                if entry["kind"] != "Device" or entry["provider"] != sid + "." + name:
                    continue
                member = key.split(".")[-1]
                for use in entry["uses"]:
                    steps = [s for s in station.steps if s.step == use["step"]]
                    uses.append(
                        {
                            "ref": member,
                            "kind": "command" if member in cap["commands"] else "feedback",
                            "field": use["field"],
                            "step": use["step"],
                            "label": steps[0].name if steps else "常驻监视",
                            "wait": steps[0].wait if steps else None,
                            "timeout_ms": steps[0].timeout_ms if steps else None,
                        }
                    )
            for i, pins in enumerate(device.io):
                result.append(
                    {
                        "station": sid,
                        "name": station.name,
                        "device": name,
                        "driver": spec.driver,
                        "label": spec.label or name,
                        "id": device.device_ids[i],
                        "location": device.locations[i],
                        "reserved": station.reserved,
                        "uses": uses,
                        "array": device.is_array,
                        **cap,
                        "io": [
                            {
                                "pin": key,
                                "signal": v,
                                "address": ws.cell.signals[v].address
                                if v in ws.cell.signals
                                else None,
                                "kind": ws.cell.signals[v].dir
                                if v in ws.cell.signals
                                else "interface",
                            }
                            for key, v in pins.items()
                        ],
                    }
                )
    return result
