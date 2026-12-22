"""Modular FastAPI sub-router for openControl Hardware Profile & Fit Gate endpoints."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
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


def _ok(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _profile_path(project_id: str):
    return bp._root(project_id) / "hardware_profile.json"


@router.get("/hardware/catalog")
def get_hardware_catalog() -> dict[str, Any]:
    return _ok({"controllers": list_controllers()})


@router.get("/projects/{project_id}/hardware/profile")
def get_project_hardware_profile(project_id: str) -> dict[str, Any]:
    try:
        path = _profile_path(project_id)
        profile = bp._read(path, {
            "controller_model_id": "siemens_s7_1511",
            "profile_name": "默认西门子 S7-1511",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "HARDWIRED_SAFETY_RELAY",
                    "physical_address": "%I0.0",
                    "safety_module": "Pilz PNOZ s3 只读反馈",
                }
            ],
        })
        return _ok({"profile": profile})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/projects/{project_id}/hardware/profile")
def save_project_hardware_profile(project_id: str, body: HardwareProfileIn) -> dict[str, Any]:
    try:
        root = bp._root(project_id)
        profile = body.model_dump()
        bp._write(root / "hardware_profile.json", profile)
        files = bp._files(root)
        fit = None
        if files and files.get("cell.yaml"):
            ir = extract_af_ir(Workspace.from_files(files))
            fit = check_hardware_fit(ir, profile)
        return _ok({"profile": profile, "fit": fit})
    except SpecError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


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
    except SpecError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
