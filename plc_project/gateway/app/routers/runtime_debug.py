"""调试闭环接口：仿真器、下载、OPC UA 监控与蓝图状态。

前缀与蓝图工作台一致地挂在 /api/v1/plc 下。下载只能由人触发：请求体必须带 confirm=true。
监控全部只读——这里没有任何写 PLC 变量的入口。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field

from gateway.app.services.plc import runtime_debug as runtime
from plc_engine.af.station.spec import SpecError

router = APIRouter(prefix="/api/v1/plc/af-runtime", tags=["af-runtime"])


def _response(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _failure(result: dict[str, Any]) -> dict[str, Any]:
    return {"ok": False, "error": result}


class PlcSimStartIn(BaseModel):
    name: str = "af_plcsim"
    article: str = ""
    # 单适配器的本机绑定：TIA 只在 PLCSIM 虚拟网卡上搜得到实例，且不需要管理员。
    network_mode: str = "TCPIPSingleAdapter"
    adapter: str = ""


class PlcSimOperateIn(BaseModel):
    action: str = Field(pattern="^(run|stop|memoryReset|powerOff|unregister|ipSuite)$")
    ip: str = ""
    mask: str = ""
    gateway: str = ""


class PlcSimReadIn(BaseModel):
    tag: str = Field(min_length=1, max_length=200)
    data_type: str = ""


class DownloadIn(BaseModel):
    ticket: str = ""
    instance_name: str = ""
    job_id: str
    target: str = Field(default="plcsim", pattern="^(plcsim|device)$")
    confirm: bool = False
    acknowledge_drift: bool = False
    drift_endpoint: str = ""
    pc_interface: str = ""
    target_interface: str = ""
    target_address: str = ""
    simulation_address: dict[str, str] | None = None
    enable_opc_ua: bool | None = None


class DriftCheckIn(BaseModel):
    job_id: str = ""
    endpoint: str = ""
    binding_id: str = ""
    live_block_hashes: dict[str, str] | None = None


class ConnectIn(BaseModel):
    job_id: str = ""
    binding_id: str = ""
    endpoint: str = ""
    namespace: int | None = None
    address_style: str = ""
    application_name: str = "Application"
    device_prefix: str = ""
    username: str = ""
    password: str = ""
    interval_ms: int = Field(default=1000, ge=500, le=10000)


# ---------------------------------------------------------------- 桥接与仿真器


@router.get("/bridge")
async def bridge() -> dict[str, Any]:
    return _response(await asyncio.to_thread(runtime.bridge_status))


@router.get("/plcsim")
async def plc_sim_status() -> dict[str, Any]:
    return _response(await asyncio.to_thread(runtime.plc_sim_status))


@router.post("/plcsim/start")
async def plc_sim_start(body: PlcSimStartIn) -> dict[str, Any]:
    result = await asyncio.to_thread(
        runtime.plc_sim_start,
        name=body.name,
        article=body.article,
        network_mode=body.network_mode,
        adapter=body.adapter,
    )
    return _response(result) if result.get("ok") else _failure(result)


@router.post("/plcsim/operate")
async def plc_sim_operate(body: PlcSimOperateIn) -> dict[str, Any]:
    result = await asyncio.to_thread(
        runtime.plc_sim_operate, body.action, ip=body.ip, mask=body.mask, gateway=body.gateway
    )
    return _response(result) if result.get("ok") else _failure(result)


@router.post("/plcsim/read")
async def plc_sim_read(body: PlcSimReadIn) -> dict[str, Any]:
    result = await asyncio.to_thread(runtime.plc_sim_read, body.tag, body.data_type)
    return _response(result) if result.get("ok") else _failure(result)


# ---------------------------------------------------------------- 下载


def _job_project(project_id: str, job_id: str) -> tuple[str, str]:
    try:
        return runtime._job_project(project_id, job_id)
    except (SpecError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/map")
async def project_map(project_id: str, job_id: str = "") -> dict[str, Any]:
    try:
        return _response(await asyncio.to_thread(runtime.monitor_map, project_id, job_id))
    except (SpecError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/projects/{project_id}/online/config")
async def project_online_config(project_id: str, job_id: str) -> dict[str, Any]:
    # 工程在服务层打开、用完即关（不把 .ap19 锁留在会话里）。
    project_path, plc_name = _job_project(project_id, job_id)
    return _response(await asyncio.to_thread(runtime.online_config, project_path, plc_name))


@router.get("/projects/{project_id}/online/scan")
async def project_online_scan(project_id: str, job_id: str) -> dict[str, Any]:
    project_path, plc_name = _job_project(project_id, job_id)
    return _response(await asyncio.to_thread(runtime.online_scan, project_path, plc_name))


def _options(body: DownloadIn) -> dict:
    return {
        k: v
        for k, v in body.model_dump(exclude={"job_id", "target", "ticket", "confirm", "acknowledge_drift", "drift_endpoint"}).items()
        if v is not None and v != ""
    }


@router.post("/projects/{project_id}/drift-check")
async def project_drift_check(project_id: str, body: DriftCheckIn) -> dict[str, Any]:
    try:
        if body.endpoint.strip():
            runtime.validate_opcua_endpoint(body.endpoint)
        return _response(
            await runtime.check_pre_download_drift(
                project_id,
                body.job_id,
                endpoint=body.endpoint,
                binding_id=body.binding_id,
                live_block_hashes=body.live_block_hashes,
            )
        )
    except (SpecError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/projects/{project_id}/delivery-check")
async def delivery_check(project_id: str, body: DownloadIn) -> dict:
    try:
        return _response(
            await runtime.prepare_delivery_check(
                project_id,
                body.job_id,
                body.target,
                _options(body),
                acknowledge_drift=body.acknowledge_drift,
                drift_endpoint=body.drift_endpoint,
            )
        )
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/projects/{project_id}/download")
async def project_download(project_id: str, body: DownloadIn) -> dict[str, Any]:
    try:
        result = await runtime.download(
            project_id,
            body.job_id,
            target=body.target,
            confirm=body.confirm,
            ticket=body.ticket,
            acknowledge_drift=body.acknowledge_drift,
            drift_endpoint=body.drift_endpoint,
            **_options(body),
        )
    except (SpecError, ValueError, OSError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if not result.get("ok") and result.get("code") == "confirm_required":
        raise HTTPException(
            status_code=409, detail={"code": result["code"], "message": result["message"]}
        )
    return {"ok": bool(result.get("ok")), "data": result}


# ---------------------------------------------------------------- OPC UA 监控（只读）


@router.post("/projects/{project_id}/connect")
async def project_connect(project_id: str, body: ConnectIn) -> dict[str, Any]:
    endpoint = body.endpoint.strip() or await asyncio.to_thread(runtime.default_endpoint)
    if not endpoint:
        raise HTTPException(
            status_code=422, detail="endpoint required（仿真实例未启动时无法推断 PLC 地址）"
        )
    try:
        endpoint = runtime.validate_opcua_endpoint(endpoint)
        result = await runtime.connect(
            project_id,
            endpoint,
            namespace=body.namespace,
            username=body.username,
            password=body.password,
            interval_ms=body.interval_ms,
            job_id=body.job_id,
            binding_id=body.binding_id,
            address_style=body.address_style,
            application_name=body.application_name,
            device_prefix=body.device_prefix,
        )
    except (SpecError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"ok": bool(result.get("ok")), "data": result}


@router.get("/session")
async def session_status() -> dict[str, Any]:
    return _response(runtime.status())


@router.post("/disconnect")
async def session_disconnect() -> dict[str, Any]:
    return _response(await runtime.disconnect())


@router.get("/snapshot")
async def snapshot() -> dict[str, Any]:
    return runtime.snapshot()


@router.get("/values")
async def values(nodes: str = "", node: list[str] | None = None) -> dict[str, Any]:
    wanted = [item.strip() for item in ([*node] if node else []) if item.strip()]
    wanted += [item.strip() for item in nodes.split("|") if item.strip()]
    if not wanted:
        raise HTTPException(status_code=422, detail="nodes required")
    if len(wanted) > 500:
        raise HTTPException(status_code=422, detail="too many nodes requested (max 500)")
    try:
        return _response(await runtime.read_values(wanted))
    except ConnectionError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@router.websocket("/ws")
async def stream(socket: WebSocket) -> None:
    """每秒推一次快照；连接断开即结束。"""
    await socket.accept()
    try:
        while True:
            snap = await asyncio.to_thread(runtime.snapshot)
            await socket.send_json(snap)
            await asyncio.sleep(1.0)
    except WebSocketDisconnect:
        return
    except Exception as exc:  # noqa: BLE001 - 客户端断开时 send 会抛，统一结束
        await socket.close(code=1011, reason=str(exc)[:120])
