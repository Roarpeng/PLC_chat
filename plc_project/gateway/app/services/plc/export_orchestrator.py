"""Binding-scoped and legacy L1 bundle export orchestrator."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from plc_engine.af.station.spec import SpecError, Workspace


def _bp():
    from gateway.app.services.plc import blueprint_projects as bp

    return bp


def _enforce_export_gates(
    project_id: str,
    root: Path,
    ws: Workspace,
    *,
    binding: Any = None,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Enforce release blockers, method-lock checks, and binding-aware hardware fit."""
    from gateway.app.services.plc.station_review import overview

    preview_like = {
        "project": overview(ws),
        "reserved": [s.name or s.station for s in ws.stations.values() if s.reserved],
    }
    blockers = list(_bp()._release_blockers(preview_like))
    head = _bp()._read(root / "head.json", {}).get("spec_hash", "")
    if head:
        ver = _bp()._read(root / "versions" / f"{head}.json", {})
        if isinstance(ver, dict) and ver.get("method_lock") is not None:
            from gateway.app.services.plc import method_cases
            from plc_engine.af.methods import library

            blockers.extend(method_cases.blockers(ws, library.resolve(root, ver["method_lock"])))
    if blockers:
        raise SpecError(
            "导出被发布门禁阻塞：" + "；".join(blockers),
            code="release_blocked",
            diagnostics=[{"code": "release_blocked", "message": b} for b in blockers],
        )

    check_ws = ws.with_binding(binding) if binding is not None else ws
    return _bp()._enforce_hardware_fit_or_raise(project_id, check_ws, profile=profile)


def export_for_binding(project_id: str, binding_id: str) -> dict[str, Any]:
    """Compile and validate a project export for a specific binding_id (concurrency safe)."""
    from plc_engine.hardware.bindings import binding_to_hardware_profile
    from plc_engine.targets import compile_for_binding

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        files = _bp()._project_files_with_bindings(root)
    if not files or not files.get("cell.yaml"):
        raise SpecError("请先生成或导入蓝图后再导出工程。")
    ws = Workspace.from_files(files)
    binding = ws.get_binding(binding_id)
    profile = binding_to_hardware_profile(binding)
    hw_fit = _enforce_export_gates(project_id, root, ws, binding=binding, profile=profile)
    target_name, bundle = compile_for_binding(ws, binding_id)
    return {
        "binding_id": binding_id,
        "target": target_name,
        "spec_hash": ws.spec_hash(),
        "manifest": bundle["manifest"],
        "lint_report": bundle.get("lint_report"),
        "hardware_fit": hw_fit,
        "alarm_count": len(bundle.get("alarms") or []),
        "file_count": len(bundle["files"]),
        "files": sorted(bundle["files"].keys()),
    }


def build_binding_zip(project_id: str, binding_id: str) -> tuple[str, bytes]:
    """Pack a deterministic ZIP export for a specific binding_id (concurrency safe)."""
    import io
    import zipfile

    from plc_engine.hardware.bindings import binding_to_hardware_profile
    from plc_engine.targets import compile_for_binding

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        meta = _bp()._read(root / "meta.json", {})
        files = _bp()._project_files_with_bindings(root)
    if not files or not files.get("cell.yaml"):
        raise SpecError("请先生成或导入蓝图后再导出工程。")
    ws = Workspace.from_files(files)
    binding = ws.get_binding(binding_id)
    profile = binding_to_hardware_profile(binding)
    _enforce_export_gates(project_id, root, ws, binding=binding, profile=profile)
    target_name, bundle = compile_for_binding(ws, binding_id)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel_path, content in sorted(bundle["files"].items()):
            zf.writestr(rel_path, content.encode("utf-8"))
    safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(meta.get("name") or project_id)).strip("_") or project_id
    return f"openControl_{target_name}_{binding_id}_{safe_name}.zip", buf.getvalue()


def export_codesys_l1(project_id: str, binding_id: str | None = None) -> dict[str, Any]:
    """Compile the saved blueprint into a standard CODESYS V3.5 L1 delivery summary."""
    from plc_engine.af.station.spec import Workspace
    from plc_engine.targets import codesys

    if binding_id:
        return _bp().export_for_binding(project_id, binding_id)

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        files = _bp()._project_files_with_bindings(root)
        if not files or not files.get("cell.yaml"):
            raise SpecError("请先生成或导入蓝图后再导出 CODESYS V3.5 工程。")
        ws = Workspace.from_files(files)
        hw_fit = _enforce_export_gates(project_id, root, ws)
        bundle = codesys.compile_workspace(ws)
        return {
            "manifest": bundle["manifest"],
            "lint_report": bundle["lint_report"],
            "hardware_fit": hw_fit,
            "alarm_count": len(bundle["alarms"]),
            "file_count": len(bundle["files"]),
            "files": sorted(bundle["files"].keys()),
        }


def build_codesys_zip(project_id: str, binding_id: str | None = None) -> tuple[str, bytes]:
    """Pack the deterministic CODESYS V3.5 L1 bundle as an in-memory ZIP archive."""
    import io
    import zipfile

    from plc_engine.af.station.spec import Workspace
    from plc_engine.targets import codesys

    if binding_id:
        return _bp().build_binding_zip(project_id, binding_id)

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        meta = _bp()._read(root / "meta.json", {})
        files = _bp()._project_files_with_bindings(root)
        if not files or not files.get("cell.yaml"):
            raise SpecError("请先生成或导入蓝图后再导出 CODESYS V3.5 工程。")
        ws = Workspace.from_files(files)
        _enforce_export_gates(project_id, root, ws)
        bundle = codesys.compile_workspace(ws)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path, content in sorted(bundle["files"].items()):
                zf.writestr(rel_path, content.encode("utf-8"))
        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(meta.get("name") or project_id)).strip("_") or project_id
        return f"openControl_CODESYS_V35_L1_{safe_name}.zip", buf.getvalue()


def codesys_cli_status(explicit_exe: str | None = None) -> dict[str, Any]:
    """Report local CODESYS V3.5 CLI installation status without fabricating availability."""
    from plc_engine.targets.codesys.l2_bridge import detect_codesys_cli

    return detect_codesys_cli(explicit_exe)


def compile_codesys_l2(
    project_id: str,
    *,
    binding_id: str | None = None,
    codesys_exe: str | None = None,
    profile: str = "",
) -> dict[str, Any]:
    """Compile a saved blueprint via codesys_script_cli to .projectarchive (L2) or honest L1."""
    from plc_engine.hardware.bindings import binding_to_hardware_profile
    from plc_engine.targets.codesys.l2_bridge import run_codesys_l2_compile, validate_codesys_exe

    if codesys_exe and codesys_exe.strip():
        validate_codesys_exe(codesys_exe)

    with _bp()._project_lock(project_id):
        root = _bp()._root(project_id)
        files = _bp()._project_files_with_bindings(root)
    if not files or not files.get("cell.yaml"):
        raise SpecError("请先生成或导入蓝图后再编译 CODESYS L2 归档。")
    ws = Workspace.from_files(files)
    resolved_binding = ws.get_binding(binding_id) if binding_id else None
    hw_profile = binding_to_hardware_profile(resolved_binding) if resolved_binding is not None else None
    _enforce_export_gates(project_id, root, ws, binding=resolved_binding, profile=hw_profile)
    out_dir = root / "codesys_l2" / (binding_id or "default")
    return run_codesys_l2_compile(
        ws,
        out_dir,
        binding=resolved_binding,
        codesys_exe=codesys_exe,
        profile=profile,
    )
