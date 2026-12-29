"""Modular FastAPI sub-router for openControl Hardware Profile, Fit Gate & 1xN Bindings."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from gateway.app.services.plc import blueprint_projects as bp
from plc_engine.af.station.spec import SpecError, Workspace
from plc_engine.hardware import check_hardware_fit, list_controllers
from plc_engine.ir import extract_af_ir

router = APIRouter(prefix="/api/v1/plc/af-workspace", tags=["opencontrol-hardware"])


class SafetyChannelIn(BaseModel):
    logical_signal: str = "Safety.EStopOk"
    channel_type: str = "HARDWIRED_SAFETY_RELAY"
    physical_address: str = ""
    safety_module: str = ""


class HardwareProfileIn(BaseModel):
    controller_model_id: str = "siemens_s7_1511"
    profile_name: str = ""
    safety_channels: list[SafetyChannelIn] = Field(default_factory=list)


class HardwareBindingIn(BaseModel):
    target: str
    display_name: str = ""
    label: str = ""
    controller_model_id: str = ""
    cpu_model: str = ""
    tia_version: str = ""
    cpu_type_id: str = ""
    profile: dict[str, str] = Field(default_factory=dict)
    tasks: list[dict[str, Any]] = Field(default_factory=list)
    io_bindings: dict[str, Any] = Field(default_factory=dict)
    io_map: dict[str, Any] = Field(default_factory=dict)
    safety_channels: list[SafetyChannelIn] = Field(default_factory=list)
    opcua: dict[str, Any] = Field(default_factory=dict)
    notes: str = ""


def _ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _spec_error_codes(exc: SpecError) -> set[str]:
    codes: set[str] = set()
    direct = getattr(exc, "code", "")
    if direct:
        codes.add(str(direct))
    for diag in getattr(exc, "diagnostics", None) or []:
        if isinstance(diag, dict) and diag.get("code"):
            codes.add(str(diag["code"]))
    return codes


def _raise_http(exc: Exception) -> None:
    if isinstance(exc, FileNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, SpecError):
        codes = _spec_error_codes(exc)
        msg = str(exc)
        is_missing = bool(codes & {"missing_project", "missing_binding"}) or (
            "项目不存在" in msg or "找不到硬件绑定" in msg
        )
        status = 404 if is_missing else 422
        raise HTTPException(status_code=status, detail=msg) from exc
    raise exc


@router.get("/hardware/catalog")
def get_hardware_catalog() -> dict[str, Any]:
    return _ok({"controllers": list_controllers()})


@router.get("/projects/{project_id}/hardware/profile")
def get_project_hardware_profile(project_id: str) -> dict[str, Any]:
    try:
        profile = bp.get_hardware_profile(project_id)
        return _ok({"profile": profile})
    except (SpecError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/projects/{project_id}/hardware/profile")
def save_project_hardware_profile(project_id: str, body: HardwareProfileIn) -> dict[str, Any]:
    try:
        root = bp._root(project_id)
        profile = bp.save_hardware_profile(project_id, body.model_dump())
        files = bp._files(root)
        fit = None
        if files and files.get("cell.yaml"):
            fit = bp.check_project_hardware_fit(project_id, Workspace.from_files(files), profile)
        return _ok({"profile": profile, "fit": fit})
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


@router.post("/projects/{project_id}/hardware/fit-check")
def run_project_hardware_fit_check(project_id: str, body: HardwareProfileIn) -> dict[str, Any]:
    try:
        root = bp._root(project_id)
        files = bp._files(root)
        if not files or not files.get("cell.yaml"):
            raise SpecError("请先生成或导入蓝图后再执行硬件匹配检查。")
        ir = extract_af_ir(Workspace.from_files(files))
        fit = check_hardware_fit(ir, body.model_dump())
        return _ok({"fit": fit, "ir_hash": ir.ir_hash()})
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


@router.get("/projects/{project_id}/bindings")
def list_project_bindings(project_id: str) -> dict[str, Any]:
    try:
        return _ok({"bindings": bp.list_bindings(project_id)})
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


@router.put("/projects/{project_id}/bindings/{binding_id}")
def put_project_binding(project_id: str, binding_id: str, body: HardwareBindingIn) -> dict[str, Any]:
    try:
        return _ok(bp.save_binding(project_id, binding_id, body.model_dump()))
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


@router.delete("/projects/{project_id}/bindings/{binding_id}")
def delete_project_binding(project_id: str, binding_id: str) -> dict[str, Any]:
    try:
        return _ok(bp.delete_binding(project_id, binding_id))
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


@router.post("/projects/{project_id}/export")
def export_project_for_binding(
    project_id: str,
    binding_id: str = Query(..., min_length=1),
) -> dict[str, Any]:
    try:
        return _ok(bp.export_for_binding(project_id, binding_id))
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


@router.get("/projects/{project_id}/export/download")
def download_project_for_binding(
    project_id: str,
    binding_id: str = Query(..., min_length=1),
) -> Response:
    try:
        filename, payload = bp.build_binding_zip(project_id, binding_id)
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)


class CodesysL2CompileIn(BaseModel):
    binding_id: str | None = None
    codesys_exe: str | None = None
    profile: str = ""


@router.get("/hardware/codesys-cli")
def get_codesys_cli_status() -> dict[str, Any]:
    return _ok(bp.codesys_cli_status())


@router.post("/projects/{project_id}/codesys/l2-compile")
def compile_project_codesys_l2(project_id: str, body: CodesysL2CompileIn | None = None) -> dict[str, Any]:
    try:
        from plc_engine.targets.codesys.l2_bridge import validate_codesys_exe

        req = body or CodesysL2CompileIn()
        if req.codesys_exe and req.codesys_exe.strip():
            validate_codesys_exe(req.codesys_exe)
        return _ok(
            bp.compile_codesys_l2(
                project_id,
                binding_id=req.binding_id,
                codesys_exe=req.codesys_exe,
                profile=req.profile,
            )
        )
    except (SpecError, FileNotFoundError) as exc:
        _raise_http(exc)
