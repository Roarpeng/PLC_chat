"""AF workspace editor, deterministic preview, and native V19 build jobs."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from gateway.app.config import get_settings
from gateway.app.services.plc import blueprint_docs, blueprint_evidence, method_cases, resource_review,coordination
from gateway.app.services.plc import blueprint_nl
from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import flow_template_service
from gateway.app.services.plc import semantic_diff
from gateway.app.services.plc import station_workspace as svc
from plc_engine.af.methods.library import Case
from plc_engine.af.station.spec import SpecError

router = APIRouter(prefix="/api/v1/plc/af-workspace", tags=["af-workspace"])


class FilesIn(BaseModel):
    files: dict[str, str] = Field(default_factory=dict)


class SaveIn(FilesIn):
    expected_hash: str
    label: str = "保存工艺修改"
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


class NativeIn(BaseModel):
    expected_hash: str
    expected_source: str = ""
    confirmation: str = ""


class ProposalIn(FilesIn):
    station: str
    step: int
    prompt: str = Field(default="", max_length=4000)
    changes: dict[str, Any] | None = None


class ApplyProposalIn(BaseModel):
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


class ReplayIn(FilesIn):
    station: str
    scans: list[dict[str, Any]] = Field(max_length=2000)


def _response(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": data}


def _blueprint_error(exc: Exception, status_code: int = 422) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"message": str(exc), "diagnostics": bp.extract_diagnostics(exc)},
    )


@router.get("")
def get_workspace() -> dict[str, Any]:
    return _response(svc.read_workspace())


@router.post("/preview")
def preview(body: FilesIn) -> dict[str, Any]:
    try:
        return _response(svc.preview(body.files))
    except (SpecError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/save")
def save(body: SaveIn) -> dict[str, Any]:
    import json

    try:
        old_files = svc.read_workspace().get("files") or {}
        safety_risk: dict[str, Any] | None = None
        if old_files and "cell.yaml" in old_files:
            preview_res = svc.preview(body.files)
            graph_diff = bp._compute_graph_diff(old_files, body.files, preview_res)
            risk = semantic_diff.classify_graph_diff(old_files, body.files, graph_diff)
            if risk.get("requires_second_confirmation"):
                if not body.confirm_safety:
                    raise SpecError(
                        "该变更属于 SAFETY_CRITICAL 安全关键变更，需人工显式二次确认（confirm_safety=true）后方可保存。",
                        code="safety_confirmation_required",
                    )
                safety_risk = risk
        res = svc.save(body.files, body.expected_hash, body.label)
        if safety_risk is not None:
            ticket = semantic_diff.build_safety_audit_ticket(
                "af-workspace",
                "direct_save",
                body.expected_hash,
                str(res.get("spec_hash") or ""),
                safety_risk,
                confirmed_by=body.confirmed_by,
                reason=body.safety_ack_reason,
            )
            audit_path = svc.ROOT / "audit" / "safety_confirmations.jsonl"
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(ticket, ensure_ascii=False) + "\n")
            res = {**res, "safety_audit_ticket": ticket}
        return _response(res)
    except (SpecError, ValueError) as exc:
        status = 409 if "其他修改" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.post("/native")
def native(body: NativeIn) -> dict[str, Any]:
    try:
        current = svc.read_workspace()
        preview_info = svc.preview(current["files"])
        blockers = bp._release_blockers(preview_info)
        if blockers:
            raise SpecError("、".join(blockers), code="release_blocked")
        if body.expected_source and body.expected_source != preview_info.get("source_sha256"):
            raise SpecError("驱动或生成源码在审查后发生变化，请重新核对版本。", code="source_mismatch")
        return _response(svc.start_native(body.expected_hash))
    except (SpecError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/native/{job_id}")
def native_status(job_id: str) -> dict[str, Any]:
    try:
        return _response(svc.native_status(job_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/propose")
def propose(body: ProposalIn) -> dict[str, Any]:
    try:
        return _response(svc.propose(body.files, body.station, body.step, body.prompt, body.changes))
    except (SpecError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/replay")
def replay(body: ReplayIn) -> dict[str, Any]:
    try:
        return _response(svc.replay(body.files, body.station, body.scans))
    except (SpecError, ValueError, TypeError, KeyError, ZeroDivisionError) as exc:
        raise HTTPException(status_code=422, detail=f"回放输入错误：{exc}") from exc


@router.get("/versions")
def versions() -> dict[str, Any]:
    return _response({"versions": svc.versions()})


@router.get("/versions/{spec_hash}")
def version(spec_hash: str) -> dict[str, Any]:
    try:
        return _response(svc.load_version(spec_hash))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/jobs")
def jobs() -> dict[str, Any]:
    return _response({"jobs": svc.jobs()})


@router.get("/native/{job_id}/archive")
def archive(job_id: str) -> FileResponse:
    try:
        path = svc.archive_path(job_id)
    except SpecError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source: str = "blank"
    files: dict[str, str] | None = None
    canvas: dict[str, Any] | None = None
    xml_files: dict[str, str] | None = None


class ProjectPatchIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class TiaImportIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    xml_files: dict[str, str] | None = None
    canvas: dict[str, Any] | None = None
    af_files: dict[str, str] | None = None


class ConversationIn(BaseModel):
    title: str = "新对话"
    scope: str | dict[str, Any] = "project"


class ConversationPatchIn(BaseModel):
    title: str | None = None
    scope: str | dict[str, Any] | None = None
    status: str | None = None


class BlueprintProposalIn(BaseModel):
    conversation_id: str
    base_hash: str
    operation: dict[str, Any]


class PortCheckIn(BaseModel):
    source: str
    target: str | None = None
    role: str | None = None
    relation: str | None = None


class BlueprintReplayIn(BaseModel):
    scans: list[dict[str, Any]] = Field(max_length=2000)
    station: str = ""
    conversation_id: str = ""
    proposal_id: str = ""
    scenario_name: str = ""


class ReplayCompareIn(BaseModel):
    scenario_name: str = Field(default="",max_length=240)
    scans: list[dict[str, Any]] = Field(max_length=2000)
    station: str = ""
    conversation_id: str = ""
    proposal_id: str = ""
    base_hash: str = ""
    candidate_hash: str = ""


class ViewIn(BaseModel):
    view: dict[str, Any]


class FlowTemplateMatchIn(BaseModel):
    name: str = Field(default="", max_length=200)
    prompt: str = Field(default="", max_length=2000)


class FlowTemplatePreviewIn(BaseModel):
    template_id: str = "auto"
    name: str = ""
    prompt: str = ""
    mode: str = "pair"
    profile: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)


class CustomFlowTemplateIn(BaseModel):
    id: str = ""
    name: str = Field(min_length=1, max_length=120)
    short_badge: str = Field(default="CUSTOM v1", max_length=32)
    category: str = Field(default="自定义工位模板", max_length=60)
    description: str = Field(default="", max_length=500)
    base_template_id: str = "std.pick_place_station"
    keywords: list[str] | str = Field(default_factory=list)
    default_profile: dict[str, Any] = Field(default_factory=dict)
    default_params: dict[str, Any] = Field(default_factory=dict)
    default_hooks: dict[str, Any] = Field(default_factory=dict)


class SaveStationAsTemplateIn(BaseModel):
    name: str = Field(default="", max_length=120)
    short_badge: str = Field(default="CUSTOM v1", max_length=32)
    description: str = Field(default="", max_length=500)
    keywords: list[str] | str = Field(default_factory=list)


@router.get("/flow-templates")
def get_flow_templates(include_subflows: bool = False) -> dict[str, Any]:
    return _response({"templates": flow_template_service.list_flow_templates(include_subflows=include_subflows)})


@router.get("/flow-templates/custom")
def get_custom_flow_templates() -> dict[str, Any]:
    return _response({"templates": flow_template_service.list_custom_templates()})


@router.post("/flow-templates/custom")
def create_custom_flow_template(body: CustomFlowTemplateIn) -> dict[str, Any]:
    try:
        return _response({"template": flow_template_service.create_custom_template(body.model_dump())})
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.put("/flow-templates/custom/{template_id}")
def update_custom_flow_template(template_id: str, body: CustomFlowTemplateIn) -> dict[str, Any]:
    try:
        return _response({"template": flow_template_service.update_custom_template(template_id, body.model_dump())})
    except SpecError as exc:
        status = 404 if exc.code == "dangling_ref" else 422
        raise _blueprint_error(exc, status) from exc


@router.delete("/flow-templates/custom/{template_id}")
def delete_custom_flow_template(template_id: str) -> dict[str, Any]:
    try:
        return _response(flow_template_service.delete_custom_template(template_id))
    except SpecError as exc:
        status = 404 if exc.code == "dangling_ref" else 422
        raise _blueprint_error(exc, status) from exc


@router.post("/projects/{project_id}/stations/{station_id}/save-as-template")
def save_station_as_flow_template(
    project_id: str,
    station_id: str,
    body: SaveStationAsTemplateIn,
) -> dict[str, Any]:
    try:
        rec = bp.read_project(project_id)
        tpl = flow_template_service.save_station_as_custom_template(
            rec.get("files") or {},
            station_id,
            body.model_dump(),
        )
        return _response({"template": tpl})
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/flow-templates/match")
def match_flow_templates(body: FlowTemplateMatchIn, include_subflows: bool = False) -> dict[str, Any]:
    return _response(flow_template_service.match_flow_templates(body.name, body.prompt, include_subflows=include_subflows))


@router.post("/flow-templates/preview")
def preview_flow_template(body: FlowTemplatePreviewIn) -> dict[str, Any]:
    try:
        return _response(flow_template_service.preview_flow_template(body.model_dump()))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.get("/llm/status")
def blueprint_llm_status() -> dict[str, Any]:
    return _response(blueprint_nl.llm_status())


@router.get("/projects")
def list_blueprint_projects() -> dict[str, Any]:
    return _response({"projects": bp.list_projects()})


@router.get("/projects/importable")
def importable_blueprint_projects() -> dict[str, Any]:
    return _response({"projects": bp.importable_projects()})


@router.get("/projects/trash")
def list_trashed_blueprint_projects() -> dict[str, Any]:
    return _response({"projects": bp.list_trashed_projects()})


class ConvertStationIn(BaseModel):
    station_name: str = Field(default="", max_length=60)
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


@router.post("/projects/{project_id}/imported-objects/{block_name}/convert-station")
def convert_imported_object_to_station(
    project_id: str,
    block_name: str,
    body: ConvertStationIn | None = None,
) -> dict[str, Any]:
    try:
        return _response(
            bp.convert_imported_object_to_station(
                project_id,
                block_name,
                station_name=body.station_name if body else "",
                confirm_safety=bool(body.confirm_safety) if body else False,
                safety_ack_reason=body.safety_ack_reason if body else "",
                confirmed_by=body.confirmed_by if body else "",
            )
        )
    except SpecError as exc:
        code = getattr(exc, "code", "")
        if not code and exc.diagnostics:
            code = str(exc.diagnostics[0].get("code") or "")
        raise _blueprint_error(exc, 404 if code in {"not_found", "missing_project"} else 422) from exc


@router.post("/projects")
def create_blueprint_project(body: ProjectIn) -> dict[str, Any]:
    try:
        return _response(
            bp.create_project(body.name, body.source, body.files, canvas=body.canvas, xml_files=body.xml_files)
        )
    except (SpecError, ValueError) as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/import-tia")
def import_tia_blueprint_project(body: TiaImportIn) -> dict[str, Any]:
    try:
        return _response(bp.import_tia_project(body.name, body.xml_files, body.canvas, body.af_files))
    except (SpecError, ValueError) as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/attach")
def attach_blueprint_project(project_id: str) -> dict[str, Any]:
    try:
        return _response(bp.attach_project(project_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}")
def get_blueprint_project(project_id: str) -> dict[str, Any]:
    try:
        return _response(bp.read_project(project_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/projects/{project_id}")
def rename_blueprint_project(project_id: str, body: ProjectPatchIn) -> dict[str, Any]:
    try:
        return _response(bp.rename_project(project_id, body.name))
    except SpecError as exc:
        status = 404 if "不存在" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.delete("/projects/{project_id}")
def delete_blueprint_project(project_id: str) -> dict[str, Any]:
    try:
        return _response(bp.delete_project(project_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        # 文件被占用删不掉：说清楚原因，不留下删了一半的状态
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/projects/{project_id}/restore")
def restore_blueprint_project(project_id: str) -> dict[str, Any]:
    """把误删的项目从回收站挪回来；项目还在、或回收站里没有时 restored 为 False。"""
    return _response(bp.restore_project(project_id))


@router.post("/projects/{project_id}/preview")
def blueprint_preview(project_id: str, body: FilesIn) -> dict[str, Any]:
    try:
        bp.read_project(project_id)
        return _response(svc.preview(body.files))
    except (SpecError, ValueError) as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/port-check")
def check_blueprint_port(project_id: str, body: PortCheckIn) -> dict[str, Any]:
    try:
        return _response(bp.port_check(project_id, body.source, body.target, body.role, body.relation))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.put("/projects/{project_id}/view")
def save_blueprint_view(project_id: str, body: ViewIn) -> dict[str, Any]:
    try:
        return _response(bp.save_view(project_id, body.view))
    except SpecError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/projects/{project_id}/versions")
def blueprint_versions(project_id: str) -> dict[str, Any]:
    try:
        return _response({"versions": bp.versions(project_id)})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/versions/{spec_hash}")
def blueprint_version(project_id: str, spec_hash: str) -> dict[str, Any]:
    try:
        return _response(bp.version(project_id, spec_hash))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/conversations")
def blueprint_conversations(project_id: str) -> dict[str, Any]:
    try:
        return _response({"conversations": bp.conversations(project_id)})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/projects/{project_id}/conversations")
def create_blueprint_conversation(project_id: str, body: ConversationIn) -> dict[str, Any]:
    try:
        return _response(bp.create_conversation(project_id, body.title, body.scope))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/conversations/{conversation_id}")
def get_blueprint_conversation(project_id: str, conversation_id: str) -> dict[str, Any]:
    try:
        return _response(bp.conversation(project_id, conversation_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/projects/{project_id}/conversations/{conversation_id}")
def patch_blueprint_conversation(
    project_id: str,
    conversation_id: str,
    body: ConversationPatchIn,
) -> dict[str, Any]:
    try:
        return _response(
            bp.update_conversation(
                project_id,
                conversation_id,
                title=body.title,
                scope=body.scope,
                status=body.status,
            )
        )
    except SpecError as exc:
        status = 404 if "不属于" in str(exc) or "不存在" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.delete("/projects/{project_id}/conversations/{conversation_id}")
def delete_blueprint_conversation(project_id: str, conversation_id: str) -> dict[str, Any]:
    try:
        return _response(bp.delete_conversation(project_id, conversation_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/conversations/{conversation_id}/proposals")
def list_conversation_proposals(project_id: str, conversation_id: str) -> dict[str, Any]:
    try:
        return _response({"proposals": bp.proposals(project_id, conversation_id)})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/projects/{project_id}/proposals")
def create_blueprint_proposal(project_id: str, body: BlueprintProposalIn) -> dict[str, Any]:
    try:
        return _response(bp.propose(project_id, body.conversation_id, body.base_hash, body.operation))
    except (SpecError, ValueError, TypeError, KeyError) as exc:
        status = 409 if "过期" in str(exc) else 422
        raise _blueprint_error(exc, status) from exc


@router.get("/projects/{project_id}/proposals/{conversation_id}/{proposal_id}")
def get_blueprint_proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    try:
        record = bp.proposal(project_id, conversation_id, proposal_id)
        return _response({**record, "preview": svc.preview(record["files"])})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/projects/{project_id}/proposals/{conversation_id}/{proposal_id}/apply")
def apply_blueprint_proposal(
    project_id: str,
    conversation_id: str,
    proposal_id: str,
    body: ApplyProposalIn | None = None,
) -> dict[str, Any]:
    try:
        result = bp.apply(
            project_id,
            conversation_id,
            proposal_id,
            confirm_safety=bool(body.confirm_safety) if body else False,
            safety_ack_reason=body.safety_ack_reason if body else "",
            confirmed_by=body.confirmed_by if body else "",
        )
        if result["state"] == "conflict":
            raise HTTPException(status_code=409, detail=result)
        return _response(result)
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/proposals/{conversation_id}/{proposal_id}/rebase")
def rebase_blueprint_proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    try:
        return _response(bp.rebase(project_id, conversation_id, proposal_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/proposals/{conversation_id}/{proposal_id}/discard")
def discard_blueprint_proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    try:
        return _response(bp.discard_proposal(project_id, conversation_id, proposal_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/trials")
def observe_trial(project_id:str,body:blueprint_evidence.Trial) -> dict:
    try:
        return _response(blueprint_evidence.trial(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/methods/decision")
def decision(project_id: str, body: blueprint_evidence.Decision) -> dict:
    try:
        return _response(blueprint_evidence.review(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.get("/projects/{project_id}/evidence")
def evidence(project_id: str, spec_hash: str) -> dict:
    try:
        return _response(blueprint_evidence.evidence(project_id, spec_hash))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


class TargetProbeIn(BaseModel):
    capture: dict[str, Any] = Field(default_factory=dict)
    spec_hash: str
    kind: str
    station: str = ""
    step: int = 0
    station_pair: list[str] | None = None
    samples: list[dict[str, Any]] = Field(default_factory=list, max_length=64)


@router.get("/projects/{project_id}/targets/probe/status")
def target_probe_status(project_id: str, spec_hash: str = "") -> dict[str, Any]:
    from plc_engine.targets import iron, projection

    try:
        status = iron.iron_status()
        files = bp.version(project_id, spec_hash)["files"] if spec_hash else (bp.read_project(project_id).get("files") or {})
        targets: list[dict[str, Any]] = []
        if files and files.get("cell.yaml"):
            model = projection.project(files)
            targets = iron.list_probe_targets(model)
        return _response({
            **status,
            "iron_available": status["available"],
            "iron": status,
            "probe_targets": targets,
            "targets": targets,
        })
    except (ValueError, TypeError, KeyError, SpecError) as exc:
        code = getattr(exc, "code", "")
        if not code and isinstance(exc, SpecError) and exc.diagnostics:
            code = str(exc.diagnostics[0].get("code") or "")
        raise _blueprint_error(exc, 404 if code == "missing_project" else 422) from exc


@router.post("/projects/{project_id}/targets/probe")
def run_target(project_id: str, body: TargetProbeIn) -> dict:
    from plc_engine.targets import projection, iron, traces

    try:
        model = projection.project(bp.version(project_id, body.spec_hash)["files"])
        if body.kind == "predicate":
            samples = body.samples or [
                {"a": a, "b": b, "dt_ms": 100}
                for a, b in [(None, True), (True, False), (False, True)]
                + [(True, True)] * 4
                + [(False, False)] * 4
            ]
            result = iron.predicate(model, body.station, body.step, samples)
        elif body.kind == "handshake":
            starts = (
                [s["start"] for s in body.samples] if body.samples else ([True] * 14 + [False]) * 2
            )
            pair = tuple(body.station_pair) if body.station_pair and len(body.station_pair) == 2 else None
            result = iron.handshake(model, starts, station_pair=pair)
            result["protocol_checks"] = traces.scenarios(model)
        else:
            raise SpecError("未支持此离线试验")
        result.update(spec_hash=body.spec_hash, project_id=project_id)
        job = bp.job(project_id, str(body.capture.get("job_id", ""))) if body.capture else {}
        result["comparison"] = traces.compare_capture(result, body.capture, job)
        return _response(result)
    except (ValueError, TypeError, KeyError, SpecError) as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/copy")
def copy_blueprint(project_id: str, body: NativeIn) -> dict:
    try:
        return _response(bp.copy_project(project_id, body.expected_hash))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.get("/projects/{project_id}/release")
def release_details(project_id: str, spec_hash: str) -> dict:
    try:
        return _response(bp.release_scope(project_id, spec_hash))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/coordination/understand")
def understand_coordination(project_id:str,body:coordination.Understand)->dict:
    try:return _response(coordination.understand(project_id,body))
    except SpecError as exc:raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/resources/modes")
def inspect_mode(project_id: str, body: resource_review.mode_analysis.Inspect) -> dict:
    try:
        return _response(resource_review.mode_analysis.inspect(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.get("/projects/{project_id}/resources")
def resource_options(project_id: str, spec_hash: str) -> dict:
    try:
        return _response(resource_review.options(project_id, spec_hash))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/resources/analyze")
def resource_analysis(project_id: str, body: resource_review.Review) -> dict:
    try:
        return _response(resource_review.analyze(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/resources/save")
def save_resource_analysis(project_id: str, body: resource_review.Review) -> dict:
    try:
        return _response(resource_review.save(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/resources/drafts")
def resource_draft(project_id: str, body: resource_review.SaveMethod) -> dict:
    try:
        return _response(resource_review.save(project_id, body, method=True))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/methods/drafts")
def draft_method(project_id: str, body: method_cases.Draft) -> dict:
    try:
        return _response(method_cases.prepare(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.post("/projects/{project_id}/methods/approve")
def approve_method(project_id: str, body: method_cases.Approval) -> dict:
    try:
        return _response(method_cases.approve(project_id, body))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


class MethodReviewIn(BaseModel):
    spec_hash: str
    samples: list[Case] = Field(default_factory=list, max_length=128)


@router.post("/projects/{project_id}/methods/review")
def review_methods(project_id: str, body: MethodReviewIn) -> dict[str, Any]:
    try:
        return _response(bp.method_review(project_id, body.spec_hash, body.samples))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.delete("/projects/{project_id}/methods/{method_id}")
def archive_project_method(project_id: str, method_id: str, version: int | None = None) -> dict[str, Any]:
    try:
        return _response(method_cases.archive_method(project_id, method_id, version=version))
    except SpecError as exc:
        code = getattr(exc, "code", "")
        if not code and exc.diagnostics:
            code = str(exc.diagnostics[0].get("code") or "")
        raise _blueprint_error(exc, 404 if code in {"not_found", "missing_project"} else 422) from exc


@router.post("/projects/{project_id}/replay")
def replay_blueprint(project_id: str, body: BlueprintReplayIn) -> dict[str, Any]:
    try:
        return _response(
            bp.replay(
                project_id,
                body.scans,
                body.station,
                body.conversation_id,
                body.proposal_id,
                body.scenario_name,
            )
        )
    except (SpecError, ValueError, TypeError, KeyError) as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/replay/compare")
def replay_compare_blueprint(project_id: str, body: ReplayCompareIn) -> dict[str, Any]:
    try:
        return _response(
            bp.replay_compare(
                project_id,
                body.scans,
                body.station,
                body.conversation_id,
                body.proposal_id,
                body.base_hash,
                body.candidate_hash,
                body.scenario_name,
            )
        )
    except (SpecError, ValueError, TypeError, KeyError) as exc:
        raise _blueprint_error(exc, 422) from exc


@router.get("/projects/{project_id}/analysis/replays")
def analysis_history(project_id: str, spec_hash: str) -> dict:
    try:
        return _response(bp.analysis_history(project_id, spec_hash))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.get("/projects/{project_id}/analysis/replays/{replay_id}")
def analysis_trace(project_id: str, spec_hash: str, replay_id: str) -> dict:
    try:
        return _response(bp.analysis_trace(project_id, spec_hash, replay_id))
    except SpecError as exc:
        raise _blueprint_error(exc) from exc


@router.get("/projects/{project_id}/replays")
def list_blueprint_replays(project_id: str) -> dict[str, Any]:
    try:
        return _response({"replays": bp.replays(project_id)})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/jobs")
def blueprint_jobs(project_id: str) -> dict[str, Any]:
    try:
        return _response({"jobs": bp.jobs(project_id)})
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/projects/{project_id}/native")
def start_blueprint_native(project_id: str, body: NativeIn) -> dict[str, Any]:
    try:
        return _response(bp.start_native(project_id, body.expected_hash, body.expected_source, confirmation=body.confirmation))
    except SpecError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/projects/{project_id}/native/{job_id}")
def blueprint_native_status(project_id: str, job_id: str) -> dict[str, Any]:
    try:
        return _response(bp.job(project_id, job_id))
    except SpecError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/projects/{project_id}/native/{job_id}/archive")
def blueprint_archive(project_id: str, job_id: str) -> FileResponse:
    try:
        path = bp.archive(project_id, job_id)
    except SpecError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return FileResponse(path, filename=path.name, media_type="application/octet-stream")


class IoBindingsApplyIn(BaseModel):
    bindings: list[dict[str, Any]] = Field(default_factory=list)
    allow_manual: bool = False
    label: str = "应用实体 IO 绑定"
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


class HostCommApplyIn(BaseModel):
    items: list[dict[str, Any]] = Field(default_factory=list)
    label: str = "同步上位机通信表"
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


@router.get("/projects/{project_id}/documents")
def list_blueprint_documents(project_id: str) -> dict[str, Any]:
    try:
        return _response(blueprint_docs.list_documents(project_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 404) from exc


@router.post("/projects/{project_id}/documents/upload")
def upload_blueprint_document(
    project_id: str,
    file: UploadFile = File(...),  # noqa: B008
    doc_kind: str = Form("auto"),
) -> dict[str, Any]:
    try:
        max_mb = max(1, int(get_settings().plc_upload_max_mb))
        max_bytes = max_mb * 1024 * 1024
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = file.file.read(min(1024 * 1024, max_bytes - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"上传文件超过大小上限（{max_mb} MB）",
                )
            chunks.append(chunk)
        data = b"".join(chunks)
        result = blueprint_docs.upload_document(project_id, file.filename or "upload", data, doc_kind=doc_kind)
        # IO 表解析完就自动绑定，不用人再去点推荐和采纳。绑定出问题不影响已经上传的资料，把原因带回页面。
        if (result.get("parsed") or {}).get("io_entries"):
            try:
                result["auto_binding"] = bp.auto_bind_io_to_project(project_id)
            except SpecError as exc:
                result["auto_binding"] = {"applied": [], "error": str(exc)}
        return _response(result)
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.delete("/projects/{project_id}/documents/{doc_id}")
def delete_blueprint_document(project_id: str, doc_id: str) -> dict[str, Any]:
    try:
        return _response(blueprint_docs.delete_document(project_id, doc_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 404) from exc


@router.get("/projects/{project_id}/io-bindings")
def get_blueprint_io_bindings(project_id: str, use_llm: bool = False) -> dict[str, Any]:
    try:
        return _response(bp.get_io_bindings(project_id, use_llm=use_llm))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/io-bindings/apply")
def apply_blueprint_io_bindings(project_id: str, body: IoBindingsApplyIn) -> dict[str, Any]:
    try:
        return _response(
            bp.apply_io_bindings_to_project(
                project_id,
                body.bindings,
                allow_manual=body.allow_manual,
                label=body.label,
                confirm_safety=body.confirm_safety,
                safety_ack_reason=body.safety_ack_reason,
                confirmed_by=body.confirmed_by,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


class IoBindingsAutoIn(BaseModel):
    use_llm: bool = True
    label: str = "自动 IO 绑定"


@router.post("/projects/{project_id}/io-bindings/auto")
def auto_bind_blueprint_io_bindings(project_id: str, body: IoBindingsAutoIn | None = None) -> dict[str, Any]:
    try:
        options = body or IoBindingsAutoIn()
        return _response(bp.auto_bind_io_to_project(project_id, use_llm=options.use_llm, label=options.label))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/host-comm/apply")
def apply_blueprint_host_comm(project_id: str, body: HostCommApplyIn) -> dict[str, Any]:
    try:
        return _response(
            bp.apply_host_comm_to_project(
                project_id,
                body.items,
                label=body.label,
                confirm_safety=body.confirm_safety,
                safety_ack_reason=body.safety_ack_reason,
                confirmed_by=body.confirmed_by,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


class DbBlocksBindIn(BaseModel):
    db_blocks: list[dict[str, Any]] = Field(default_factory=list)
    items: list[dict[str, Any]] = Field(default_factory=list)
    label: str = "绑定外部数据块"
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


@router.post("/projects/{project_id}/db-blocks/bind")
def bind_blueprint_db_blocks(project_id: str, body: DbBlocksBindIn | None = None) -> dict[str, Any]:
    try:
        payload = body or DbBlocksBindIn()
        blocks = payload.db_blocks or payload.items
        return _response(
            bp.bind_db_blocks_to_project(
                project_id,
                blocks,
                label=payload.label,
                confirm_safety=payload.confirm_safety,
                safety_ack_reason=payload.safety_ack_reason,
                confirmed_by=payload.confirmed_by,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


class BlueprintAnalyzeIn(BaseModel):
    prompt: str
    answers: dict[str, Any] = Field(default_factory=dict)
    use_llm: bool = True
    require_llm: bool = False


class BlueprintGenerateIn(BaseModel):
    prompt: str = ""
    answers: dict[str, Any] = Field(default_factory=dict)
    plan: dict[str, Any] | None = None
    auto_bind_io: bool = True
    auto_apply_flow_templates: bool = True
    use_llm: bool = True
    require_llm: bool = False
    allow_partial_intake: bool = False
    assumptions: list[dict[str, Any]] | None = None
    label: str = "自然语言生成蓝图"
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


class IntakeDraftPatchIn(BaseModel):
    stations: list[dict[str, Any]] | None = None
    flows: list[dict[str, Any]] | None = None
    interlocks: list[dict[str, Any]] | None = None
    safety: dict[str, Any] | None = None
    parse_flow_text: str | None = Field(default=None, max_length=6000)


class SuggestNodesIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=1000)
    prev_label: str = Field(default="", max_length=80)
    next_label: str = Field(default="", max_length=80)


class IntakeTurnIn(BaseModel):
    message: str = Field(default="", max_length=6000)
    selected_options: dict[str, str] = Field(default_factory=dict)
    use_llm: bool = True
    require_llm: bool = True


class AssumptionUpdateItem(BaseModel):
    id: str
    status: Literal["confirmed", "rejected"] = "confirmed"
    value: Any = None


class AssumptionsAckIn(BaseModel):
    ids: list[str] = Field(default_factory=list)
    status: Literal["confirmed", "rejected"] = "confirmed"
    updates: dict[str, Any] = Field(default_factory=dict)
    items: list[AssumptionUpdateItem] = Field(default_factory=list)
    value: Any = None


class CommitCraftDraftIn(BaseModel):
    label: str = "白板确定生成蓝图"
    auto_bind_io: bool = True
    use_llm: bool = False
    assumptions: list[dict[str, Any]] | None = None
    confirm_safety: bool = False
    safety_ack_reason: str = Field(default="", max_length=500)
    confirmed_by: str = Field(default="", max_length=120)


@router.get("/projects/{project_id}/blueprint/intake")
def get_blueprint_intake(project_id: str) -> dict[str, Any]:
    try:
        return _response(bp.get_intake(project_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 404) from exc


@router.post("/projects/{project_id}/blueprint/intake/turn")
def turn_blueprint_intake(project_id: str, body: IntakeTurnIn) -> dict[str, Any]:
    try:
        return _response(
            bp.intake_turn(
                project_id,
                body.message,
                selected_options=body.selected_options,
                use_llm=body.use_llm,
                require_llm=body.require_llm,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.delete("/projects/{project_id}/blueprint/intake")
def delete_blueprint_intake(project_id: str) -> dict[str, Any]:
    try:
        return _response(bp.reset_intake(project_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 404) from exc


@router.patch("/projects/{project_id}/blueprint/intake/draft")
def patch_blueprint_intake_draft(project_id: str, body: IntakeDraftPatchIn) -> dict[str, Any]:
    try:
        patch = {k: v for k, v in body.model_dump().items() if v is not None}
        return _response(bp.update_intake_draft(project_id, patch))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/blueprint/intake/suggest-nodes")
def suggest_blueprint_intake_nodes(project_id: str, body: SuggestNodesIn) -> dict[str, Any]:
    try:
        return _response(
            bp.suggest_intake_nodes(
                project_id,
                body.instruction,
                prev_label=body.prev_label,
                next_label=body.next_label,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/blueprint/intake/commit-draft")
def commit_blueprint_intake_draft(
    project_id: str,
    body: CommitCraftDraftIn | None = None,
) -> dict[str, Any]:
    try:
        opts = body or CommitCraftDraftIn()
        return _response(
            bp.commit_craft_draft(
                project_id,
                label=opts.label,
                auto_bind_io=opts.auto_bind_io,
                use_llm=opts.use_llm,
                assumptions=opts.assumptions,
                confirm_safety=opts.confirm_safety,
                safety_ack_reason=opts.safety_ack_reason,
                confirmed_by=opts.confirmed_by,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/export/codesys")
def export_blueprint_codesys(project_id: str) -> dict[str, Any]:
    try:
        return _response(bp.export_codesys_l1(project_id))
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.get("/projects/{project_id}/export/codesys/download")
def download_blueprint_codesys(project_id: str):
    from fastapi.responses import Response

    try:
        filename, payload = bp.build_codesys_zip(project_id)
        return Response(
            content=payload,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/assumptions/ack")
def ack_blueprint_assumptions(project_id: str, body: AssumptionsAckIn) -> dict[str, Any]:
    try:
        return _response(
            bp.acknowledge_assumptions(
                project_id,
                body.ids,
                status=body.status,
                updates=body.updates,
                items=[item.model_dump() for item in body.items],
                value=body.value,
            )
        )
    except SpecError as exc:
        code = getattr(exc, "code", "")
        if not code and exc.diagnostics:
            code = str(exc.diagnostics[0].get("code") or "")
        raise _blueprint_error(exc, 404 if code == "missing_project" else 422) from exc


@router.post("/projects/{project_id}/blueprint/analyze")
def analyze_blueprint_craft(project_id: str, body: BlueprintAnalyzeIn) -> dict[str, Any]:
    try:
        return _response(
            bp.analyze_blueprint(
                project_id,
                body.prompt,
                answers=body.answers,
                use_llm=body.use_llm,
                require_llm=body.require_llm,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc


@router.post("/projects/{project_id}/blueprint/generate")
def generate_blueprint_craft(project_id: str, body: BlueprintGenerateIn) -> dict[str, Any]:
    try:
        return _response(
            bp.generate_blueprint(
                project_id,
                body.prompt,
                answers=body.answers,
                plan_override=body.plan,
                auto_bind_io=body.auto_bind_io,
                auto_apply_flow_templates=body.auto_apply_flow_templates,
                use_llm=body.use_llm,
                require_llm=body.require_llm,
                allow_partial_intake=body.allow_partial_intake,
                assumptions=body.assumptions,
                label=body.label,
                confirm_safety=body.confirm_safety,
                safety_ack_reason=body.safety_ack_reason,
                confirmed_by=body.confirmed_by,
            )
        )
    except SpecError as exc:
        raise _blueprint_error(exc, 422) from exc
