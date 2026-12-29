"""Unified read-only execution projection backed by AfProjectIR."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import yaml


@dataclass(frozen=True)
class Unit:
    id: str
    name: str
    path: str
    order: int | None
    group: str
    body: str

    def data(self) -> dict:
        return json.loads(self.body)


@dataclass(frozen=True)
class Execution:
    files: tuple[tuple[str, str], ...]
    units: tuple[Unit, ...]
    links: tuple[tuple[str, str], ...]
    protocols: tuple[tuple[str, str, str], ...]
    signals: tuple[tuple[str, str, str], ...]
    ir: Any = None


def project(files: Mapping[str, str]) -> Execution:
    """Build a read-only Execution view, unified with AfProjectIR when registry is available."""
    if not files.get("cell.yaml"):
        raise ValueError("缺少 cell.yaml")
    cell = yaml.safe_load(files["cell.yaml"])
    if not isinstance(cell, dict):
        raise TypeError("cell.yaml 必须为工程对象")

    if files.get("af-driver-registry.yaml"):
        from plc_engine.af.station.spec import Workspace
        from plc_engine.ir import extract_af_ir

        ws = Workspace.from_files(dict(files))
        ir = extract_af_ir(ws)
        units: dict[str, Unit] = {}
        for sid, st in sorted(ws.stations.items()):
            data = st.model_dump(mode="json", by_alias=True)
            data.pop("instances", None)
            data.pop("unit", None)
            data.pop("em_index", None)
            st_plans = ws.plans.get(sid, {})
            devices = dict(data.get("devices") or {})
            for dname, dev_doc in list(devices.items()):
                planned = st_plans.get(dname)
                if planned is not None and isinstance(dev_doc, dict):
                    merged_dev = dict(dev_doc)
                    merged_dev["io"] = list(planned.io) if planned.is_array else (dict(planned.io[0]) if planned.io else {})
                    if any(planned.device_ids):
                        merged_dev["device_id"] = list(planned.device_ids) if planned.is_array else planned.device_ids[0]
                    if any(planned.locations):
                        merged_dev["location"] = list(planned.locations) if planned.is_array else planned.locations[0]
                    if planned.component:
                        merged_dev["component"] = planned.component
                    devices[dname] = merged_dev
            data["devices"] = devices
            units[sid] = Unit(
                sid,
                st.name or sid,
                ws.station_files[sid],
                st.em_index,
                st.unit or sid,
                json.dumps(data, sort_keys=True, ensure_ascii=False),
            )
        links = {key: (lk.source, lk.target) for key, lk in ws.cell.links.items()}
        protocols = [
            (key, links[hs.request][0], links[hs.ack][0])
            for key, hs in ws.cell.handshakes.items()
        ]
        signals = tuple(
            (k, sig.dir, sig.type) for k, sig in ws.cell.signals.items()
        )
        return Execution(
            tuple(sorted(files.items())),
            tuple(units[k] for k in sorted(units)),
            tuple(links.values()),
            tuple(protocols),
            signals,
            ir=ir,
        )

    ir = None

    units = {}
    for path, txt in sorted(files.items()):
        if not (path.startswith("stations/") and path.endswith(".yaml")):
            continue
        base = yaml.safe_load(txt)
        if not isinstance(base, dict) or not {"station", "number", "steps"} <= base.keys():
            raise ValueError(f"{path} 缺少工站、编号或步序")
        for pos, inst in enumerate(base.get("instances") or [{}]):
            sid = inst.get("id", base["station"])
            if sid in units:
                raise ValueError(f"{path} 重复工站 {sid}")
            data = {k: v for k, v in base.items() if k not in ("instances", "unit", "em_index")}
            data.update(station=sid, number=inst.get("number", base["number"]))
            data["reserved"] = inst.get("reserved", base.get("reserved", False))
            devices = {}
            for name, dev in base.get("devices", {}).items():
                merged = {**dev, **inst.get("devices", {}).get(name, {})}
                own = inst.get("io", {}).get(name)
                base_io = dev.get("io", {})
                if isinstance(base_io, list):
                    merged["io"] = (
                        own
                        if isinstance(own, list)
                        else [{**val, **(own or {})} for val in base_io]
                    )
                elif isinstance(own, dict):
                    merged["io"] = {**base_io, **own}
                if not merged.get("location") and inst.get("location"):
                    merged["location"] = inst["location"]
                devices[name] = merged
            data["devices"] = devices
            order = inst.get("em_index")
            if order is None and base.get("em_index") is not None:
                order = base["em_index"] + pos
            units[sid] = Unit(
                sid,
                inst.get("name") or base.get("name") or sid,
                path,
                order,
                base.get("unit") or sid,
                json.dumps(data, sort_keys=True, ensure_ascii=False),
            )
    if not units:
        raise ValueError("没有可执行工站")
    links = {}
    inputs = set()
    for key, link in cell.get("links", {}).items():
        for role, direction in (("source", "out"), ("target", "in")):
            sid, _, port = link[role].partition(".")
            if (
                sid not in units
                or units[sid].data().get("ports", {}).get(port, {}).get("direction") != direction
            ):
                raise ValueError(f"{key} 的 {role} 端口无效：{link[role]}")
        if link["target"] in inputs:
            raise ValueError(f"多写入方 {link['target']}")
        inputs.add(link["target"])
        links[key] = (link["source"], link["target"])
    protocols = []
    for key, hs in cell.get("handshakes", {}).items():
        if hs["request"] not in links or hs["ack"] not in links:
            raise ValueError(f"握手 {key} 缺少请求或回执")
        protocols.append((key, links[hs["request"]][0], links[hs["ack"]][0]))
    signals = tuple(
        (k, s["dir"], s.get("type", "Bool")) for k, s in cell.get("signals", {}).items()
    )
    return Execution(
        tuple(sorted(files.items())),
        tuple(units[k] for k in sorted(units)),
        tuple(links.values()),
        tuple(protocols),
        signals,
        ir=ir,
    )


def ordered(model: Execution) -> list[Unit]:
    """Explicit intra-group order takes priority. Assign free slots for implicit members."""
    result = []
    for group in dict.fromkeys(u.group for u in model.units):
        members = [u for u in model.units if u.group == group]
        assigned = {u.order: u for u in members if u.order is not None}
        if len(assigned) != sum(u.order is not None for u in members):
            raise ValueError(f"{group} 重复的执行次序")
        index = 1
        for u in members:
            if u.order is not None:
                continue
            while index in assigned:
                index += 1
            assigned[index] = u
        result.extend(assigned[k] for k in sorted(assigned))
    return result
