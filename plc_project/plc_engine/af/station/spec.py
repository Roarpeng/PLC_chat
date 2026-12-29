"""Station workspace specification: YAML files -> typed model with reference checks.

工作区是一个目录：``af-driver-registry.yaml``、``cell.yaml``、``stations/*.yaml``。
模型定义在 ``schema_models.py``，跨文件语义校验在 ``ref_validator.py``，本模块对外统一重导出。
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import yaml

from . import ref_validator
from .schema_models import (
    _ALARM_TYPES,
    _DEVICE_ID_RE,
    _HOST_TYPES,
    _INT_TYPES,
    _IO_ADDRESS_RE,
    _IO_DATA_TYPES,
    _NUM_TYPES,
    _PHYSICAL_INPUT_DRIVERS,
    _STATION_YAML_RE,
    NAME_RE,
    RESERVED,
    SCL_RESERVED,
    SCL_TYPES,
    ActionSpec,
    AlarmRef,
    CellSpec,
    ComponentSpec,
    DeviceInstanceOverrideSpec,
    DeviceSpec,
    DevUse,
    DriverSpec,
    FlowNodeInstanceSpec,
    Handler,
    HandshakeSpec,
    HostCmdSpec,
    HostSpec,
    LinkSpec,
    MotionAxisSpec,
    MotionGroupSpec,
    OnTimeout,
    ParamSpec,
    PidLoopSpec,
    PinSpec,
    PortSpec,
    RegistrySpec,
    SignalSpec,
    SpecError,
    Statement,
    Station,
    StationInstanceSpec,
    StatusSpec,
    Step,
    Strict,
    TaskSpec,
    ToolSpec,
    _all_station_port_writes,
    _check_keys,
    _collect_port_writes,
    _infer_expr_type,
    _infer_value_type,
    _instance_doc,
    _load_yaml,
    _load_yaml_text,
    _model,
    _port_polarities,
    _resolve_device_meta,
    _statement_port_events,
    _station_models,
    _type_compatible,
    alarm_reaction,
    check_identifier,
    find_io_overlaps,
    parse_io_address,
    plan_devices,
)

__all__ = ["NAME_RE", "RESERVED", "SCL_RESERVED", "SCL_TYPES", "_ALARM_TYPES", "_DEVICE_ID_RE", "_HOST_TYPES", "_INT_TYPES", "_IO_ADDRESS_RE", "_IO_DATA_TYPES", "_NUM_TYPES", "_PHYSICAL_INPUT_DRIVERS", "_STATION_YAML_RE", "ActionSpec", "AlarmRef", "CellSpec", "ComponentSpec", "DevUse", "DeviceInstanceOverrideSpec", "DeviceSpec", "DriverSpec", "FlowNodeInstanceSpec", "Handler", "HandshakeSpec", "HostCmdSpec", "HostSpec", "LinkSpec", "MotionAxisSpec", "MotionGroupSpec", "OnTimeout", "ParamSpec", "PidLoopSpec", "PinSpec", "PortSpec", "RegistrySpec", "SignalSpec", "SpecError", "Statement", "Station", "StationInstanceSpec", "StatusSpec", "Step", "Strict", "TaskSpec", "ToolSpec", "Workspace", "_all_station_port_writes", "_check_keys", "_collect_port_writes", "_infer_expr_type", "_infer_value_type", "_instance_doc", "_load_yaml", "_load_yaml_text", "_model", "_port_polarities", "_resolve_device_meta", "_statement_port_events", "_station_models", "_type_compatible", "alarm_reaction", "check_identifier", "find_io_overlaps", "parse_io_address", "plan_devices"]


class Workspace:

    def __init__(self, root: Path | None = None, *, _files: dict[str, str] | None = None, _active_binding: Any | None = None) -> None:
        self.drivers_dir = Path(__file__).resolve().parent / "drivers"
        self._memory_files: dict[str, str] | None = dict(_files) if _files is not None else None
        self.root = Path(root) if root is not None else Path(".")
        self._logical_spec_hash: str | None = None
        self.bindings: dict[str, Any] = {}
        self.active_binding: Any | None = _active_binding
        self._binding_tasks: tuple[Any, ...] = tuple(getattr(_active_binding, "tasks", ()) or ())
        if self._memory_files is not None:
            if "af-driver-registry.yaml" not in self._memory_files:
                raise SpecError("工作区缺少 af-driver-registry.yaml", code="missing_file", file="af-driver-registry.yaml")
            if "cell.yaml" not in self._memory_files:
                raise SpecError("工作区缺少 cell.yaml", code="missing_file", file="cell.yaml")
            registry_data = _load_yaml_text(self._memory_files["af-driver-registry.yaml"], Path("af-driver-registry.yaml"), "af-driver-registry.yaml")
            self.registry: RegistrySpec = _model(RegistrySpec, registry_data, Path("af-driver-registry.yaml"), "af-driver-registry.yaml")
            self.by_block = self._check_registry()
            cell_data = _load_yaml_text(self._memory_files["cell.yaml"], Path("cell.yaml"), "cell.yaml")
            self.cell: CellSpec = _model(CellSpec, cell_data, Path("cell.yaml"), "cell.yaml")
            station_keys = sorted(k for k in self._memory_files if _STATION_YAML_RE.fullmatch(k))
            if not station_keys:
                raise SpecError("stations 目录下没有工站文件", code="missing_file", file="stations/")
            self.stations: dict[str, Station] = {}
            self.station_files: dict[str, str] = {}
            # 实例工站 → 它的工位类型。同类型的实例共用一份步序文件，改一处全部生效
            self.station_types: dict[str, str] = {}
            self.station_type_names: dict[str, str] = {}
            for key in station_keys:
                doc = _load_yaml_text(self._memory_files[key], Path(key), key)
                for station, type_id, type_name in _station_models(doc, Path(key), key):
                    self._register_station(station, type_id, type_name, key)
            self._load_bindings_from_memory()
        else:
            registry_path = self.root / "af-driver-registry.yaml"
            self.registry = _model(RegistrySpec, _load_yaml(registry_path, "af-driver-registry.yaml"), registry_path, "af-driver-registry.yaml")
            self.by_block = self._check_registry()
            cell_path = self.root / "cell.yaml"
            self.cell = _model(CellSpec, _load_yaml(cell_path, "cell.yaml"), cell_path, "cell.yaml")
            self.stations = {}
            self.station_files = {}
            self.station_types = {}
            self.station_type_names = {}
            station_dir = self.root / "stations"
            if not station_dir.is_dir():
                raise SpecError("工作区缺少 stations 目录", code="missing_file", file="stations/")
            for path in sorted(station_dir.glob("*.yaml")):
                rel = f"stations/{path.name}"
                doc = _load_yaml(path, rel)
                for station, type_id, type_name in _station_models(doc, path, rel):
                    self._register_station(station, type_id, type_name, rel)
            if not self.stations:
                raise SpecError("stations 目录下没有工站文件", code="missing_file", file="stations/")
            self._load_bindings_from_disk()
        self.plans: dict[str, dict[str, DevUse]] = {}
        self._validate()

    def _load_bindings_from_memory(self) -> None:
        from plc_engine.hardware.bindings import BINDING_FILE_RE, load_binding_yaml

        assert self._memory_files is not None
        for key in sorted(self._memory_files):
            m = BINDING_FILE_RE.fullmatch(key)
            if not m:
                continue
            try:
                b = load_binding_yaml(self._memory_files[key], binding_id=m.group(1))
            except ValueError as exc:
                raise SpecError(f"{key}: 硬件绑定格式错误: {exc}", code="invalid_binding", file=key) from exc
            self.bindings[b.binding_id] = b

    def _load_bindings_from_disk(self) -> None:
        from plc_engine.hardware.bindings import load_binding_yaml

        bindings_dir = self.root / "bindings"
        if not bindings_dir.is_dir():
            return
        for path in sorted(bindings_dir.glob("*.yaml")):
            rel = f"bindings/{path.name}"
            try:
                b = load_binding_yaml(path.read_text(encoding="utf-8-sig"), binding_id=path.stem)
            except ValueError as exc:
                raise SpecError(f"{rel}: 硬件绑定格式错误: {exc}", code="invalid_binding", file=rel) from exc
            self.bindings[b.binding_id] = b

    def driver_source_path(self, source_or_block: str, target: str = "siemens") -> Path:
        stem = Path(source_or_block).stem
        if target == "codesys":
            return self.drivers_dir / "codesys" / f"{stem}.st"
        siemens_path = self.drivers_dir / "siemens" / f"{stem}.scl"
        if siemens_path.is_file():
            return siemens_path
        return self.drivers_dir / source_or_block

    def binding_rel_paths(self) -> list[str]:
        if self._memory_files is not None:
            from plc_engine.hardware.bindings import BINDING_FILE_RE

            return sorted(k for k in self._memory_files if BINDING_FILE_RE.fullmatch(k))
        bindings_dir = self.root / "bindings"
        if not bindings_dir.is_dir():
            return []
        return [f"bindings/{path.name}" for path in sorted(bindings_dir.glob("*.yaml"))]

    def get_binding(self, binding_id: str):
        if binding_id not in self.bindings:
            raise SpecError(f"找不到硬件绑定 '{binding_id}'", code="missing_binding")
        return self.bindings[binding_id]

    def effective_profile(self, binding_id: str | None = None) -> dict[str, str]:
        prof = dict(self.cell.profile)
        binding = None
        if binding_id is not None:
            binding = self.get_binding(binding_id)
        elif self.active_binding is not None:
            binding = self.active_binding
        elif not prof.get("cpu_type_id") and self.bindings:
            binding = next((b for b in self.bindings.values() if b.target == "siemens"), None)
        if binding is not None:
            prof.update(binding.profile)
        return prof

    def with_binding(self, binding) -> Workspace:
        from plc_engine.hardware.bindings import dump_binding_yaml

        resolved = self.get_binding(binding) if isinstance(binding, str) else binding
        rel_paths = ["af-driver-registry.yaml", "cell.yaml", *self.station_rel_paths(), *self.binding_rel_paths()]
        files = {rel: self.read_text(rel) for rel in rel_paths}
        files[f"bindings/{resolved.binding_id}.yaml"] = dump_binding_yaml(resolved)
        cell_doc = yaml.safe_load(files["cell.yaml"])
        if not isinstance(cell_doc, dict):
            raise SpecError("cell.yaml 格式错误", code="invalid_cell", file="cell.yaml")
        merged_profile = dict(cell_doc.get("profile") or {})
        merged_profile.update(resolved.profile)
        if merged_profile:
            cell_doc["profile"] = merged_profile
        signals = dict(cell_doc.get("signals") or {})
        unknown_sigs = sorted(sig_name for sig_name in resolved.io_bindings if sig_name not in signals or not isinstance(signals[sig_name], dict))
        if unknown_sigs:
            raise SpecError(
                f"硬件绑定 {resolved.binding_id} 引用了不存在的信号: {unknown_sigs}",
                code="dangling_ref",
                file=f"bindings/{resolved.binding_id}.yaml",
            )
        for sig_name, bind_data in resolved.io_bindings.items():
            sig_copy = dict(signals[sig_name])
            if bind_data.get("address") is not None:
                sig_copy["address"] = bind_data["address"]
            if bind_data.get("tag_name") is not None:
                sig_copy["tag_name"] = bind_data["tag_name"]
            signals[sig_name] = sig_copy
        cell_doc["signals"] = signals
        files["cell.yaml"] = yaml.safe_dump(cell_doc, allow_unicode=True, sort_keys=False)
        bound_ws = Workspace(None, _files=files, _active_binding=resolved)
        bound_ws._logical_spec_hash = self.spec_hash()
        bound_ws.active_binding = resolved
        bound_ws._binding_tasks = tuple(getattr(resolved, "tasks", ()) or ())
        return bound_ws

    def _register_station(self, station: Station, type_id: str | None, type_name: str, file: str) -> None:
        if station.station in self.stations or (type_id is None and station.station in self.station_types):
            raise SpecError(
                f"{Path(file).name}: 工站 {station.station} 重复",
                code="duplicate_station",
                file=file,
                station=station.station,
            )
        self.stations[station.station] = station
        self.station_files[station.station] = file
        if type_id is not None:
            self.station_types[station.station] = type_id
            self.station_type_names[type_id] = type_name

    @classmethod
    def from_files(cls, files: dict[str, str]) -> Workspace:
        """Load and fully validate a workspace directly from an in-memory ``{rel_path: yaml_text}`` map."""
        return cls(None, _files=files)

    def read_text(self, rel_path: str) -> str:
        if self._memory_files is not None:
            return self._memory_files[rel_path]
        return (self.root / rel_path).read_text(encoding="utf-8-sig")

    def read_bytes(self, rel_path: str) -> bytes:
        if self._memory_files is not None:
            return self._memory_files[rel_path].encode("utf-8")
        return (self.root / rel_path).read_bytes()

    def station_rel_paths(self) -> list[str]:
        if self._memory_files is not None:
            return sorted(k for k in self._memory_files if _STATION_YAML_RE.fullmatch(k))
        return [f"stations/{path.name}" for path in sorted((self.root / "stations").glob("*.yaml"))]

    def classify_nodes(self) -> dict[str, Any]:
        """Classify executable stations vs external interfaces, devices, locations, and host."""
        exec_numbers: dict[int, list[str]] = {}
        executable_stations: dict[str, dict[str, Any]] = {}
        for sid, st in sorted(self.stations.items()):
            exec_numbers.setdefault(st.number, []).append(sid)
            executable_stations[sid] = {
                "station": sid,
                "number": st.number,
                "name": st.name or self.cell.stations.get(st.number, sid),
                "region": st.region,
                "executable": True,
                "node_type": "station",
                "file": self.station_files[sid],
                "ports": {
                    pname: {
                        "id": port.id or f"{sid}.{pname}",
                        "direction": port.direction,
                        "type": port.type,
                        "label": port.label,
                        "category": port.category,
                    }
                    for pname, port in st.ports.items()
                },
            }

        interfaces: dict[str, dict[str, Any]] = {}
        for num, label in sorted(self.cell.stations.items()):
            if num in exec_numbers:
                continue
            sigs = [name for name, sg in self.cell.signals.items() if sg.station == num]
            comps = [name for name, comp in self.cell.components.items() if comp.station == num]
            lower = label.lower()
            if "上位机" in label or "host" in lower:
                node_type = "host"
            elif "休息" in label or "作业位" in label or "附件位" in label:
                node_type = "location"
            elif sigs:
                node_type = "external_interface"
            elif comps:
                node_type = "device"
            else:
                node_type = "location"
            interfaces[str(num)] = {
                "number": num,
                "label": label,
                "executable": False,
                "node_type": node_type,
                "signals": sigs,
                "components": comps,
            }
        return {"executable_stations": executable_stations, "interfaces": interfaces}

    def spec_hash(self) -> str:
        """SHA-256 over the pure logical workspace YAML files (orthogonal to bindings/*.yaml)."""
        if self._logical_spec_hash is not None:
            return self._logical_spec_hash
        digest = hashlib.sha256()
        rel_paths = ["af-driver-registry.yaml", "cell.yaml", *self.station_rel_paths()]
        for rel in rel_paths:
            digest.update(Path(rel).name.encode("utf-8"))
            digest.update(self.read_bytes(rel))
        return digest.hexdigest()

    def _validate(self) -> None:
        ref_validator.validate_workspace(self)

    def _check_registry(self) -> dict[str, DriverSpec]:
        return ref_validator.check_registry(self)

    def _check_cell(self) -> None:
        ref_validator.check_cell(self)
