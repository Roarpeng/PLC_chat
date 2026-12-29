"""Instantiate a spare position. Never infer a dispatch route, tool identity or field address."""

import re
from typing import Any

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


def activate_position(files: dict[str, str], station: str) -> dict[str, str]:
    """Activate a previously reserved spare position (`reserved: False`) and unmark manual-only signals."""
    ws = Workspace.from_files(files)
    selected = ws.stations.get(station)
    if not selected:
        raise SpecError(f"工站 {station} 不存在", code="dangling_ref", station=station)
    if not selected.reserved:
        raise SpecError(f"工站 {station} 当前已是启用状态", code="invalid_request", station=station)

    path = ws.station_files[station]
    base = yaml.safe_load(files[path])
    instances = base.get("instances") or []
    inst = next((item for item in instances if isinstance(item, dict) and item.get("id") == station), None)
    if inst is not None:
        inst["reserved"] = False
    else:
        base["reserved"] = False

    cell = yaml.safe_load(files["cell.yaml"])
    signals = cell.get("signals") or {}
    for sig in signals.values():
        if isinstance(sig, dict) and (sig.get("owner_station") == station or sig.get("station") == selected.number):
            sig.pop("manual_only", None)

    result = {
        **files,
        path: yaml.safe_dump(base, allow_unicode=True, sort_keys=False),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
    }
    Workspace.from_files(result)
    return result


def _referenced_signals_in_station(st_doc: dict[str, Any], inst_io: Any = None) -> set[str]:
    refs: set[str] = set()
    sources: list[Any] = []
    if inst_io is not None:
        sources.append(inst_io)
    else:
        for dev in (st_doc.get("devices") or {}).values():
            if isinstance(dev, dict) and "io" in dev:
                sources.append(dev["io"])
    for io_block in sources:
        items = io_block if isinstance(io_block, list) else ([io_block] if isinstance(io_block, dict) else [])
        for mapping in items:
            if isinstance(mapping, dict):
                for val in mapping.values():
                    if isinstance(val, str) and not val.startswith("@"):
                        refs.add(val)
    return refs


def delete_position(files: dict[str, str], station: str) -> dict[str, str]:
    """Remove a spare/extra station instance and its unshared owned signals from cell.yaml."""
    ws = Workspace.from_files(files)
    selected = ws.stations.get(station)
    if not selected:
        raise SpecError(f"工站 {station} 不存在", code="dangling_ref", station=station)

    path = ws.station_files[station]
    base = yaml.safe_load(files[path])
    instances = list(base.get("instances") or [])
    if not instances:
        raise SpecError("仅可删除工位类型下的预留或额外实例", code="invalid_request", station=station)
    if len(instances) <= 1:
        raise SpecError("工位类型至少需要保留一个实例，无法删除最后一个实例", code="invalid_request", station=station)

    target_idx = next((idx for idx, item in enumerate(instances) if isinstance(item, dict) and item.get("id") == station), None)
    if target_idx is None:
        raise SpecError(f"未找到实例 {station}", code="dangling_ref", station=station)
    removed_inst = instances.pop(target_idx)
    base["instances"] = instances

    cell = yaml.safe_load(files["cell.yaml"])
    # Collect signals still referenced by all remaining stations/instances
    still_used: set[str] = set()
    for rel, content in files.items():
        if not (rel.startswith("stations/") and rel.endswith(".yaml")):
            continue
        doc = base if rel == path else yaml.safe_load(content)
        if not isinstance(doc, dict):
            continue
        if doc.get("instances"):
            for rem in doc["instances"]:
                if isinstance(rem, dict):
                    still_used |= _referenced_signals_in_station(doc, rem.get("io"))
            still_used |= _referenced_signals_in_station(doc)
        else:
            still_used |= _referenced_signals_in_station(doc)

    # Also keep any signal referenced by step expressions or tool triggers across remaining stations
    text_blob = "\n".join(
        yaml.safe_dump(base, allow_unicode=True) if rel == path else content
        for rel, content in files.items()
        if rel.startswith("stations/")
    )
    removed_sigs = _referenced_signals_in_station(base, removed_inst.get("io"))
    signals = cell.get("signals") or {}
    for sig_name, sig_doc in list(signals.items()):
        if not isinstance(sig_doc, dict):
            continue
        owned_by_removed = (
            sig_name in removed_sigs
            or sig_doc.get("owner_station") == station
            or sig_doc.get("station") == selected.number
        )
        if owned_by_removed and sig_name not in still_used and f"IO.{sig_name}" not in text_blob:
            signals.pop(sig_name, None)

    # Remove station number from cell.stations if no remaining station/instance uses it
    remaining_numbers = {
        int(rem["number"])
        for rel, content in files.items()
        if rel.startswith("stations/") and rel.endswith(".yaml")
        for doc in [base if rel == path else yaml.safe_load(content)]
        if isinstance(doc, dict)
        for rem in (doc.get("instances") or ([doc] if "number" in doc else []))
        if isinstance(rem, dict) and rem.get("number") is not None
    }
    if selected.number not in remaining_numbers:
        (cell.get("stations") or {}).pop(selected.number, None)

    result = {
        **files,
        path: yaml.safe_dump(base, allow_unicode=True, sort_keys=False),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
    }
    Workspace.from_files(result)
    return result
