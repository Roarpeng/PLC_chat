"""Instantiate a spare position. Never infer a dispatch route, tool identity or field address."""

import re

import yaml

from plc_engine.af.station.spec import SpecError, Workspace


def reserve_position(files: dict[str, str], station: str, location: str) -> dict[str, str]:
    ws = Workspace.from_files(files)
    selected = ws.stations.get(station)
    if not selected or not selected.devices or not location or len(location) > 60:
        raise SpecError("请选择已有设备实例并填写新位置名称")
    path = ws.station_files[station]
    base = yaml.safe_load(files[path])
    if not base.get("instances") or any(
        not d.io or not isinstance(d.io, dict) for d in selected.devices.values()
    ):
        raise SpecError("仅可增设独立接线的模板实例。数组、通信设备或独立站需要单独确认接口")
    if any(st.name == location for st in ws.stations.values()):
        raise SpecError("位置名称已存在")
    cell = yaml.safe_load(files["cell.yaml"])
    number = max(max(cell["stations"]), max(s.number for s in ws.stations.values())) + 1
    sid = f"ST{number:02}"
    if sid in ws.stations:
        raise SpecError("新位置的站号与现有工站冲突")
    inst = {
        "id": sid,
        "number": number,
        "name": location,
        "location": location,
        "io": {},
        "devices": {},
        "reserved": True,
    }
    cell["stations"][number] = location
    mapping = {}
    for index, (name, dev) in enumerate(selected.devices.items(), 1):
        tag = re.sub(r"^[A-Za-z0-9]+-", "", str(dev.device_id)) or f"D{index:02}"
        inst["devices"][name] = {
            "device_id": sid + "-" + tag,
            "location": location,
            "component": dev.component,
        }
        pins = inst["io"][name] = {}
        for pin, key in dev.io.items():
            if key not in cell["signals"]:
                raise SpecError(f"{name}.{pin} 无法分离接线")
            if key not in mapping:
                old = cell["signals"][key]
                new = sid + "_" + key.removeprefix(station + "_")
                if new in cell["signals"]:
                    raise SpecError(f"信号 {new} 已存在")
                mapping[key] = new
                cell["signals"][new] = {
                    **{k: old[k] for k in ("dir", "type", "component") if k in old},
                    "station": number,
                    "owner_station": sid,
                    "manual_only": True,
                    "label": location + " " + (dev.label or name) + " " + pin,
                }
            pins[pin] = mapping[key]
    base["instances"].append(inst)
    result = {
        **files,
        **{
            k: yaml.safe_dump(v, allow_unicode=True, sort_keys=False)
            for k, v in ((path, base), ("cell.yaml", cell))
        },
    }
    Workspace.from_files(result)
    return result
