"""Greenfield 通道独立 APIRouter（T05）。

前缀 ``/api/v1/plc/canvas/greenfield``；与既有 ``plc.router`` 完全隔离，
不注册进 smartRoute 七 tab、不产生 canvas ops、不建 PCEC 事务、
不触碰 §2.3 存量重构链与回写链。所有响应统一 ``ApiResponse`` 信封。
"""
from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from gateway.app.schemas.common import ApiResponse, ErrorBody
from gateway.app.services.plc import greenfield_chat, tia_delivery
from gateway.app.services.plc import greenfield_service as svc
from plc_engine.af.greenfield_ports import GreenfieldError

router = APIRouter(prefix="/api/v1/plc/canvas/greenfield", tags=["greenfield"])


def _rid() -> str:
    return uuid.uuid4().hex[:12]


def _ok(data: Any) -> ApiResponse[dict[str, Any]]:
    return ApiResponse(ok=True, data=data, request_id=_rid())


def _error_status(code: str) -> int:
    """§3.8 错误码映射：门禁/不可变 409，连线/投影 422，LLM 网关错 502，其余 400。

    Phase 2 追加（§9.2 / P2-5 / P2-6）：``GF_PCEC_*`` 基线/账本 fail-closed → 409；
    ``GF_TIA_STATIC_GATE_FAILED`` / ``GF_TIA_OB_*`` 校验类 → 422；其余 ``GF_TIA_*``
    参数类 → 400。
    """
    if code.startswith(("GF_GATE", "GF_SPEC_IMMUTABLE", "GF_PCEC_")):
        return 409
    if code.startswith(("GF_EDGE", "GF_VIEW", "GF_TIA_OB")) or code == "GF_TIA_STATIC_GATE_FAILED":
        return 422
    if code == "LLM_CALL_FAILED":
        return 502
    return 400


def _fail(exc: GreenfieldError) -> JSONResponse:
    """统一 ApiResponse 信封 + 正确 HTTP 语义状态码。"""
    body = ApiResponse(
        ok=False,
        data=None,
        error=ErrorBody(**exc.to_dict()),
        request_id=_rid(),
    )
    return JSONResponse(status_code=_error_status(exc.code), content=body.model_dump())


class SessionIn(BaseModel):
    session_id: str | None = None


class UploadIn(SessionIn):
    items: list[dict[str, Any]] = Field(default_factory=list)


class DraftIn(SessionIn):
    prompt: str = ""
    project_name: str = "AssemblyCell"


class LinkIn(SessionIn):
    op: str = "add_edge"
    edge: dict[str, Any] | None = None
    edge_id: str | None = None
    src_id: str = ""
    dst_id: str = ""
    field_path: str = ""
    value: Any = None


class ConfirmIn(SessionIn):
    explicit: bool = False
    frozen_by: str = "user"


class DraftImportIn(SessionIn):
    payload: dict[str, Any] = Field(default_factory=dict)


class HardwarePatchIn(SessionIn):
    op: str = "mount_cm"
    cm_id: str = ""
    hw_node_id: str = ""
    var_key: str = ""
    target_id: str = ""
    role: str = "auto"
    node: dict[str, Any] | None = None


class ChatIn(SessionIn):
    message: str = ""


class DeliverTiaIn(SessionIn):
    """POST /deliver-tia：mode=auto 尝试 Openness 自动导入编译（不可用优雅降级）；
    mode=package 只出 SCL+XML 补充包。§9 P2-4..P2-8。"""

    mode: str = "auto"


def _session(session_id: str | None):
    return svc.session_for(session_id)


@router.get("/state")
def get_state(session_id: str | None = None) -> ApiResponse[dict[str, Any]]:
    return _ok(svc.state_payload(_session(session_id)))


@router.get("/whitelist")
def get_whitelist() -> ApiResponse[dict[str, Any]]:
    return _ok(svc.whitelist_payload())


@router.post("/upload")
def upload(body: UploadIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok({"receipt": svc.upload(_session(body.session_id), body.items)})
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/receipt/confirm")
def receipt_confirm(body: SessionIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok({"contract": svc.confirm_receipt_action(_session(body.session_id))})
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/draft")
def create_draft(body: DraftIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok(svc.draft_from_prompt(_session(body.session_id), body.prompt, body.project_name))
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/links")
def apply_link(body: LinkIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        payload = body.model_dump(exclude={"session_id"})
        return _ok(svc.apply_link_patch(_session(body.session_id), payload))
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/validate")
def validate(body: SessionIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok(svc.revalidate(_session(body.session_id)))
    except GreenfieldError as exc:
        return _fail(exc)


@router.get("/views")
def views(session_id: str | None = None) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok(svc.get_views(_session(session_id)))
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/engineering-summary")
def engineering_summary(body: SessionIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    return _ok(svc.engineering_summary(_session(body.session_id)))


@router.post("/confirm")
def confirm(body: ConfirmIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok(
            svc.confirm_and_freeze(
                _session(body.session_id),
                explicit=body.explicit,
                frozen_by=body.frozen_by,
            )
        )
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/begin-edit")
def begin_edit(body: SessionIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok(svc.begin_edit(_session(body.session_id)))
    except GreenfieldError as exc:
        return _fail(exc)


@router.get("/export/mermaid")
def export_mermaid(session_id: str | None = None) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok({"markdown": svc.export_first_mermaid(_session(session_id))})
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/draft/export")
def export_draft(body: SessionIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    return _ok({"payload": _session(body.session_id).export_draft()})


@router.post("/draft/import")
def import_draft(body: DraftImportIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    session = _session(body.session_id)
    try:
        session.import_draft(body.payload)
        return _ok(svc.state_payload(session))
    except GreenfieldError as exc:
        return _fail(exc)


@router.get("/specs/{version}")
def get_spec(version: int, session_id: str | None = None) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok({"spec": svc.load_frozen_spec(session_id or "", version).to_dict()})
    except GreenfieldError as exc:
        return _fail(exc)
    except (OSError, KeyError, ValueError) as exc:
        return ApiResponse(
            ok=False,
            error=ErrorBody(code="GF_SPEC_NOT_FOUND", message=str(exc)),
            request_id=_rid(),
        )


@router.post("/hardware")
def update_hardware(body: HardwarePatchIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        payload = body.model_dump(exclude={"session_id"})
        return _ok(svc.update_hardware(_session(body.session_id), payload))
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/chat")
def chat_message(body: ChatIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    """chat ↔ 画布 双向联动的对话入口（问答 / LLM 增量修改 / 首版生成）。"""
    try:
        session = _session(body.session_id)
        with session.mutation_lock:
            result = greenfield_chat.chat_turn(session, body.message)
        return _ok(result)
    except GreenfieldError as exc:
        return _fail(exc)


class ToolCellPatchIn(SessionIn):
    expected_hash: str
    changes: dict[str, Any]
    reason: str


class ToolCellReplayIn(SessionIn):
    expected_hash: str
    events: list[dict[str, Any]] = Field(max_length=1000)
    valid_points: list[str] = Field(default_factory=list, max_length=1000)


@router.post("/tool-cell/decisions")
def update_tool_cell(body: ToolCellPatchIn):
    from gateway.app.services.plc import tool_cell_service
    try:
        session = _session(body.session_id)
        with session.mutation_lock:
            if not session.ir or not session.ir.tool_cell:
                raise GreenfieldError("请先建立工具单元草案", code="GF_TOOL_CELL_MISSING")
            if not body.reason.strip():
                raise GreenfieldError("请说明决定依据", code="GF_TOOL_CELL_INVALID")
            tool_cell_service.update(session, body.reason, body.changes, body.expected_hash)
            return _ok(svc.state_payload(session))
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/tool-cell/replay")
def replay_tool_cell(body: ToolCellReplayIn):
    from plc_engine.af.tool_cell import ToolCell, replay
    from dataclasses import asdict
    try:
        session = _session(body.session_id)
        with session.mutation_lock:
            if not session.ir or not session.ir.tool_cell:
                raise ValueError("请先建立工具单元草案")
            cell = ToolCell.from_dict(session.ir.tool_cell)
            if cell.digest() != body.expected_hash:
                raise ValueError("草案已改变，请重新回放")
            result = replay(cell, body.events, body.valid_points)
            return _ok({"spec_hash": cell.digest(), "run": asdict(result), "mode": "symbolic"})
    except ValueError as exc:
        return _fail(GreenfieldError(str(exc), code="GF_TOOL_CELL_INVALID"))


@router.get("/tool-cell/review")
def review_tool_cell(session_id: str):
    from plc_engine.af.tool_cell import ToolCell, scenario
    from plc_engine.af.tool_cell_emit import emit
    from difflib import unified_diff
    try:
        session = _session(session_id)
        with session.mutation_lock:
            if not session.ir or not session.ir.tool_cell:
                raise ValueError("请先建立工具单元草案")
            cell = ToolCell.from_dict(session.ir.tool_cell)
            output = emit(cell)
            previous = next((m["payload"]["cell"] for m in reversed(session.messages)
                             if m.get("kind") == "tool_cell"
                             and m.get("payload", {}).get("hash") != cell.digest()
                             and m.get("payload", {}).get("cell")), None)
            base = {}
            if previous:
                previous_cell = ToolCell.from_dict(previous)
                if not previous_cell.execution_questions():
                    base = emit(previous_cell)["artifacts"]
            output["diffs"] = {
                name: "\n".join(unified_diff(base.get(name, "").splitlines(), content.splitlines(),
                                             fromfile=f"before/{name}", tofile=f"after/{name}"))
                for name, content in output["artifacts"].items() if base.get(name) != content
            }
            return _ok({**output, "scenario": scenario(cell)})
    except ValueError as exc:
        return _fail(GreenfieldError(str(exc), code="GF_TOOL_CELL_INVALID"))


@router.post("/generate")
def generate_project(body: SessionIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok({"delivery": svc.generate_project_package(_session(body.session_id))})
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/load-reference")
def load_reference(body: DraftIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    try:
        return _ok(svc.load_reference_fixture(_session(body.session_id), body.prompt))
    except GreenfieldError as exc:
        return _fail(exc)


@router.post("/deliver-tia")
def deliver_tia(body: DeliverTiaIn = Body(...)) -> ApiResponse[dict[str, Any]]:
    """Phase 2 最后一公里：XML 补充包 + 静态门禁 + PCEC 账本 +（auto）Openness 自动导入编译。

    Openness 不可用 / TIA 被占用 → ``status="tia_unavailable"`` + 人工导入指引
    （HTTP 200，ZIP 交付不受影响）；静态门禁或 PCEC 基线 fail-closed → 4xx。
    """
    try:
        result = tia_delivery.deliver_tia(_session(body.session_id), mode=body.mode)
        return _ok({k: v for k, v in result.items() if k != "zip_bytes"})
    except GreenfieldError as exc:
        return _fail(exc)


@router.get("/download-package")
def download_package(session_id: str | None = None) -> Response:
    try:
        filename, zip_bytes = svc.get_project_package_zip(_session(session_id))
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except GreenfieldError as exc:
        return _fail(exc)
