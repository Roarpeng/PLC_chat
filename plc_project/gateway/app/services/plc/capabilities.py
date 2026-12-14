"""Read executable capabilities from the registry used by the selected workspace."""

from __future__ import annotations

import math

from plc_engine.af.station.spec import SpecError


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
    for key, typ in action["params"].items():
        v = op.arguments[key]
        integer = {"Int": (-32768, 32767), "DInt": (-2147483648, 2147483647), "UInt": (0, 65535)}
        if typ == "Bool":
            ok = type(v) is bool
        elif typ in integer:
            ok = type(v) is int and integer[typ][0] <= v <= integer[typ][1]
        elif typ in ("Real", "LReal"):
            ok = type(v) in (int, float) and math.isfinite(v) and abs(v) < 3.4e38
        else:
            ok = False
        if not ok:
            raise SpecError(f"{op.label} 参数 {key} 需要 {typ or '明确的驱动参数类型'}")
    for key in set(op.feedback) | set(op.requires):
        if cap["feedback"].get(key) != "Bool":
            raise SpecError(f"{op.label} 的条件 {key} 必须引用该驱动声明的布尔反馈")
    if not set(op.feedback) - {"Error", "Timeout", "Fault", "Impossible", "Overload"}:
        raise SpecError("仅凭无报警不能判定动作完成")
    return [op.arguments[k] for k in action["params"]]


def describe(ws):
    result = []
    for sid, station in ws.stations.items():
        for name, spec in station.devices.items():
            device = ws.plans[sid][name]
            cap = declarations(device.driver.model_dump())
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
