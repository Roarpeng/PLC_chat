"""Project hardware profile, fit gate enforcement, and 1xN binding storage."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.hardware import check_hardware_fit
from plc_engine.ir import extract_af_ir


def _bp():
    from gateway.app.services.plc import blueprint_projects as bp

    return bp


def default_hardware_profile() -> dict[str, Any]:
    """Return honest default Hardware Profile with UNBOUND safety channel."""
    return {
        "controller_model_id": "siemens_s7_1511",
        "profile_name": "默认西门子 S7-1511",
        "safety_channels": [
            {
                "logical_signal": "Safety.EStopOk",
                "channel_type": "HARDWIRED_SAFETY_RELAY",
                "physical_address": "",
                "safety_module": "",
            }
        ],
    }


def get_hardware_profile(project_id: str) -> dict[str, Any]:
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        return _bp()._read(root / "hardware_profile.json", default_hardware_profile())


def save_hardware_profile(project_id: str, profile: dict[str, Any]) -> dict[str, Any]:
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        _bp()._write(root / "hardware_profile.json", profile)
        return profile


def check_project_hardware_fit(
    project_id: str,
    ws: Workspace,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    prof = profile if profile is not None else _bp().get_hardware_profile(project_id)
    return check_hardware_fit(extract_af_ir(ws), prof)


def _enforce_hardware_fit_or_raise(
    project_id: str,
    ws: Workspace,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    fit = _bp().check_project_hardware_fit(project_id, ws, profile=profile)
    hw_errors = [f for f in fit["findings"] if f.get("severity") == "error"]
    if hw_errors:
        raise SpecError(
            "硬件适配门禁未通过，禁止导出交付包："
            + "; ".join(f"{f['code']}: {f['message']}" for f in hw_errors),
            code="hardware_fit_blocked",
            diagnostics=[{"code": str(f["code"]), "message": str(f["message"])} for f in hw_errors],
        )
    return fit


def _bindings_dir(root: Path) -> Path:
    return root / "bindings"


def _deleted_bindings_path(root: Path) -> Path:
    return _bp()._bindings_dir(root) / "_deleted.json"


def _project_files_with_bindings(root: Path) -> dict[str, str]:
    from plc_engine.hardware.bindings import BINDING_FILE_RE

    files = dict(_bp()._files(root))
    deleted = set(_bp()._read(_bp()._deleted_bindings_path(root), []) or [])
    for bid in list(deleted):
        files.pop(f"bindings/{bid}.yaml", None)
    bdir = _bp()._bindings_dir(root)
    if bdir.is_dir():
        for path in sorted(bdir.glob("*.yaml")):
            rel = f"bindings/{path.name}"
            if BINDING_FILE_RE.fullmatch(rel):
                files[rel] = path.read_text(encoding="utf-8")
    return files


def list_bindings(project_id: str) -> list[dict[str, Any]]:
    """List all parsed hardware bindings associated with a project."""
    import yaml
    from pydantic import ValidationError

    from plc_engine.hardware.bindings import BINDING_FILE_RE, load_binding_yaml

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        files = _bp()._project_files_with_bindings(root)
    bindings: list[dict[str, Any]] = []
    for rel, text in sorted(files.items()):
        match = BINDING_FILE_RE.fullmatch(rel)
        if not match:
            continue
        try:
            spec = load_binding_yaml(text, binding_id=match.group(1))
        except (yaml.YAMLError, ValidationError, TypeError, ValueError) as exc:
            raise SpecError(f"{rel}: 硬件绑定格式无效: {exc}", code="invalid_binding", file=rel) from exc
        bindings.append(spec.model_dump(by_alias=True))
    return bindings


def _merge_binding_payload(
    existing: dict[str, Any] | None,
    raw: dict[str, Any],
    incoming_keys: set[str],
) -> dict[str, Any]:
    """Merge partial binding updates with existing binding YAML without wiping omitted fields."""
    if not existing:
        return raw
    merged = dict(raw)
    if not merged.get("display_name") and existing.get("display_name"):
        merged["display_name"] = existing["display_name"]

    same_target = (not merged.get("target")) or merged.get("target") == existing.get("target")
    if not merged.get("controller_model_id") and same_target and existing.get("controller_model_id"):
        merged["controller_model_id"] = existing["controller_model_id"]

    existing_profile = existing.get("profile") if isinstance(existing.get("profile"), dict) else {}
    incoming_profile = merged.get("profile") if isinstance(merged.get("profile"), dict) else {}
    if existing_profile or incoming_profile:
        merged["profile"] = {**existing_profile, **incoming_profile}

    existing_opcua = existing.get("opcua") if isinstance(existing.get("opcua"), dict) else {}
    incoming_opcua = merged.get("opcua") if isinstance(merged.get("opcua"), dict) else {}
    if not incoming_opcua and existing_opcua:
        merged["opcua"] = dict(existing_opcua)
    elif existing_opcua and incoming_opcua:
        # Preserve non-empty existing opcua settings when partial update only sends endpoint or subset
        combined_opcua = dict(existing_opcua)
        for k, v in incoming_opcua.items():
            if v not in (None, "") or k in incoming_keys:
                combined_opcua[k] = v
        merged["opcua"] = combined_opcua

    existing_tasks = existing.get("tasks") if isinstance(existing.get("tasks"), list) else []
    incoming_tasks = merged.get("tasks") if isinstance(merged.get("tasks"), list) else []
    if not incoming_tasks and existing_tasks:
        merged["tasks"] = [dict(t) if isinstance(t, dict) else t for t in existing_tasks]

    existing_io = existing.get("io_bindings") if isinstance(existing.get("io_bindings"), dict) else {}
    incoming_io = merged.get("io_bindings") if isinstance(merged.get("io_bindings"), dict) else {}
    if not incoming_io and existing_io:
        merged["io_bindings"] = dict(existing_io)
    elif existing_io and incoming_io:
        merged["io_bindings"] = {**existing_io, **incoming_io}

    existing_safety = existing.get("safety_channels") if isinstance(existing.get("safety_channels"), list) else []
    incoming_safety = merged.get("safety_channels") if isinstance(merged.get("safety_channels"), list) else []
    if not incoming_safety and existing_safety:
        merged["safety_channels"] = [dict(ch) if isinstance(ch, dict) else ch for ch in existing_safety]
    elif existing_safety and incoming_safety:
        # Merge by logical_signal so updating one channel keeps custom logical_signals and F_DI/F_DO/PROFISAFE channels
        by_sig: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for ch in existing_safety:
            if isinstance(ch, dict):
                sig = str(ch.get("logical_signal") or "").strip() or f"ch_{len(order)}"
                by_sig[sig] = dict(ch)
                order.append(sig)
        for ch in incoming_safety:
            if isinstance(ch, dict):
                sig = str(ch.get("logical_signal") or "").strip() or f"ch_{len(order)}"
                if sig in by_sig:
                    prev_ch = by_sig[sig]
                    by_sig[sig] = {
                        **prev_ch,
                        **{k: v for k, v in ch.items() if v not in (None, "") or k in {"physical_address", "safety_module"}},
                    }
                else:
                    by_sig[sig] = dict(ch)
                    order.append(sig)
        merged["safety_channels"] = [by_sig[sig] for sig in order]

    return merged


def save_binding(project_id: str, binding_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Create or update a hardware binding orthogonally to logical spec_hash."""
    from pydantic import ValidationError

    from plc_engine.hardware.bindings import (
        BINDING_ID_RE,
        HardwareBindingSpec,
        binding_to_hardware_profile,
        dump_binding_yaml,
        load_binding_yaml,
    )
    from plc_engine.hardware.catalog import get_controller

    if not BINDING_ID_RE.fullmatch((binding_id or "").strip()):
        raise SpecError(f"非法的 binding_id: {binding_id!r}", code="invalid_binding")

    raw = dict(payload or {})
    incoming_keys = set(raw.keys())
    raw["binding_id"] = binding_id.strip()
    if not raw.get("display_name") and raw.get("label"):
        raw["display_name"] = str(raw.pop("label"))
    if not raw.get("controller_model_id") and raw.get("cpu_model"):
        raw["controller_model_id"] = str(raw.pop("cpu_model"))
    if not raw.get("io_bindings") and isinstance(raw.get("io_map"), dict):
        raw["io_bindings"] = raw.pop("io_map")
    profile = dict(raw.get("profile") or {})
    for key in ("tia_version", "cpu_type_id"):
        if raw.get(key) and key not in profile:
            profile[key] = str(raw.pop(key))
    if profile:
        raw["profile"] = profile
    raw.pop("notes", None)

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        bdir = _bp()._bindings_dir(root)
        files = _bp()._project_files_with_bindings(root)

        existing_dict: dict[str, Any] | None = None
        existing_yaml = files.get(f"bindings/{raw['binding_id']}.yaml")
        if existing_yaml:
            try:
                existing_dict = load_binding_yaml(existing_yaml, binding_id=raw["binding_id"]).model_dump(by_alias=True)
            except Exception:  # noqa: BLE001
                existing_dict = None
        merged_raw = _merge_binding_payload(existing_dict, raw, incoming_keys)

        try:
            spec = HardwareBindingSpec.model_validate(merged_raw)
        except (ValidationError, ValueError) as exc:
            raise SpecError(f"硬件绑定配置无效: {exc}", code="invalid_binding") from exc

        ctrl = get_controller(spec.controller_model_id)
        if ctrl is None:
            raise SpecError(f"未知控制器型号: {spec.controller_model_id}", code="invalid_binding")
        if ctrl["target_family"] != spec.target:
            raise SpecError(
                f"控制器 {spec.controller_model_id} 属于 {ctrl['target_family']}，与目标 {spec.target} 不匹配",
                code="invalid_binding",
            )

        yaml_text = dump_binding_yaml(spec)
        # Prevent Windows case-insensitive binding_id collisions
        existing_ids = {
            rel[len("bindings/") : -len(".yaml")]
            for rel in files
            if rel.startswith("bindings/") and rel.endswith(".yaml")
        }
        if bdir.is_dir():
            for existing_path in bdir.glob("*.yaml"):
                existing_ids.add(existing_path.stem)
        for existing_id in sorted(existing_ids):
            if existing_id.casefold() == spec.binding_id.casefold() and existing_id != spec.binding_id:
                raise SpecError(
                    f"binding_id '{spec.binding_id}' 与已有绑定 '{existing_id}' 仅大小写不同，Windows 文件系统不区分大小写",
                    code="binding_id_collision",
                )

        # Validate workspace + binding BEFORE atomic write
        fit = None
        if files and files.get("cell.yaml"):
            ws = Workspace.from_files(files)
            bound_ws = ws.with_binding(spec)
            fit = check_hardware_fit(extract_af_ir(bound_ws), binding_to_hardware_profile(spec))

        bdir.mkdir(parents=True, exist_ok=True)
        _bp().project_store._atomic_write(bdir / f"{spec.binding_id}.yaml", yaml_text)
        deleted_path = _bp()._deleted_bindings_path(root)
        deleted = list(_bp()._read(deleted_path, []) or [])
        if spec.binding_id in deleted:
            _bp()._write(deleted_path, [b for b in deleted if b != spec.binding_id])

    return {"binding": spec.model_dump(by_alias=True), "fit": fit}


def delete_binding(project_id: str, binding_id: str) -> dict[str, Any]:
    """Delete a hardware binding from a project without mutating blueprint spec_hash."""
    from plc_engine.hardware.bindings import BINDING_ID_RE

    if not BINDING_ID_RE.fullmatch((binding_id or "").strip()):
        raise SpecError(f"非法的 binding_id: {binding_id!r}", code="invalid_binding")
    bid = binding_id.strip()
    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        bdir = _bp()._bindings_dir(root)
        target_path = bdir / f"{bid}.yaml"
        disk_exact = bdir.is_dir() and any(p.name == f"{bid}.yaml" for p in bdir.glob("*.yaml"))
        existed = disk_exact or f"bindings/{bid}.yaml" in _bp()._files(root)
        if disk_exact and target_path.is_file():
            target_path.unlink()
        if f"bindings/{bid}.yaml" in _bp()._files(root):
            bdir.mkdir(parents=True, exist_ok=True)
            deleted_path = _bp()._deleted_bindings_path(root)
            deleted = sorted({*(_bp()._read(deleted_path, []) or []), bid})
            _bp()._write(deleted_path, deleted)
        if not existed:
            raise SpecError(f"找不到硬件绑定 '{bid}'", code="missing_binding")
        return {"deleted": bid}
