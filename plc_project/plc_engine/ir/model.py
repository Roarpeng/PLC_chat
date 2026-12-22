"""Vendor-neutral Automation Framework Intermediate Representation (AF-IR v1).

Zero FastAPI, zero LLM, zero vendor-specific syntax (no S7_Optimized_Access, no OB numbers,
no %IX/%QX dialect). Both Siemens TIA and CODESYS V3.5 targets can inspect and hash the
exact same logical AF-IR produced from a validated Workspace.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class IrDevice:
    name: str
    driver: str
    label: str
    is_array: bool
    count: int | None
    io_bindings: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class IrStep:
    step: int
    name: str
    next_step: int | None
    timeout_ms: int | None
    stable_ms: int
    has_wait: bool
    has_do: bool
    no_guard: bool
    requirement: str = ""


@dataclass(frozen=True)
class IrStation:
    station_id: str
    number: int
    name: str
    role: str
    stop_step: int | None
    reserved: bool
    devices: tuple[IrDevice, ...]
    steps: tuple[IrStep, ...]
    guard_count: int
    ports: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class IrSignal:
    name: str
    direction: str
    sig_type: str
    address: str
    station: int | str
    component: str
    label: str


@dataclass(frozen=True)
class AfProjectIR:
    schema: str
    cell_name: str
    af_version: str
    stations: tuple[IrStation, ...]
    signals: tuple[IrSignal, ...]
    links: tuple[tuple[str, str, str], ...]
    handshakes: tuple[str, ...]
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def ir_hash(self) -> str:
        blob = json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def extract_af_ir(ws: Any) -> AfProjectIR:
    """Build a deterministic vendor-neutral AfProjectIR from a validated AF Workspace."""
    stations: list[IrStation] = []
    for sid in sorted(ws.stations):
        st = ws.stations[sid]
        devices: list[IrDevice] = []
        for dev_name in sorted(st.devices):
            dev = st.devices[dev_name]
            if isinstance(dev.io, dict):
                io_pairs = tuple(sorted((k, str(v)) for k, v in dev.io.items()))
            elif isinstance(dev.io, list) and dev.io:
                io_pairs = tuple(sorted((k, str(v)) for k, v in dev.io[0].items()))
            else:
                io_pairs = ()
            devices.append(
                IrDevice(
                    name=dev_name,
                    driver=dev.driver,
                    label=dev.label or dev_name,
                    is_array=dev.count is not None,
                    count=dev.count,
                    io_bindings=io_pairs,
                )
            )
        steps = tuple(
            IrStep(
                step=s.step,
                name=s.name,
                next_step=s.next,
                timeout_ms=s.timeout_ms,
                stable_ms=s.stable_ms or 0,
                has_wait=bool(s.wait),
                has_do=bool(s.do),
                no_guard=bool(s.no_guard),
                requirement=s.requirement or "",
            )
            for s in st.steps
        )
        ports = tuple(sorted((k, v.direction) for k, v in (st.ports or {}).items()))
        stations.append(
            IrStation(
                station_id=st.station,
                number=st.number,
                name=st.name or st.station,
                role=st.role or "station",
                stop_step=st.stop_step,
                reserved=bool(st.reserved),
                devices=tuple(devices),
                steps=steps,
                guard_count=len(st.guards or ()),
                ports=ports,
            )
        )

    signals = tuple(
        IrSignal(
            name=name,
            direction=sig.dir,
            sig_type=sig.type or "Bool",
            address=sig.address or "",
            station=sig.station,
            component=sig.component or "",
            label=sig.label or "",
        )
        for name, sig in sorted(ws.cell.signals.items())
    )
    links = tuple(
        sorted((k, lk.source, lk.target) for k, lk in (ws.cell.links or {}).items())
    )
    handshakes = tuple(sorted((ws.cell.handshakes or {}).keys()))
    return AfProjectIR(
        schema="opencontrol-af-ir/1",
        cell_name=ws.cell.name,
        af_version=ws.cell.af_version,
        stations=tuple(stations),
        signals=signals,
        links=links,
        handshakes=handshakes,
    )
