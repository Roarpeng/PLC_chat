"""AF workspace editor, deterministic preview, and native V19 build jobs."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from gateway.app.services.plc import blueprint_projects as bp
from gateway.app.services.plc import station_workspace as svc
from plc_engine.af.station.spec import SpecError

router = APIRouter(prefix="/api/v1/plc/af-workspace", tags=["af-workspace"])


class FilesIn(BaseModel):
    files: dict[str, str] = Field(default_factory=dict)


class SaveIn(FilesIn):
    expected_hash: str
    label: str = "保存工艺修改"


class NativeIn(BaseModel):
    expected_hash: str


class ProposalIn(FilesIn):
    station: str
    step: int
    prompt: str = Field(default="", max_length=4000)
    changes: dict[str, Any] | None = None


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
    try:
        return _response(svc.save(body.files, body.expected_hash, body.label))
    except (SpecError, ValueError) as exc:
        status = 409 if "其他修改" in str(exc) else 422
        raise HTTPException(status_code=status, detail=str(exc)) from exc


@router.post("/native")
def native(body: NativeIn) -> dict[str, Any]:
    try:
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
    scans: list[dict[str, Any]] = Field(max_length=2000)
    station: str = ""
    conversation_id: str = ""
    proposal_id: str = ""
    base_hash: str = ""
    candidate_hash: str = ""


class ViewIn(BaseModel):
    view: dict[str, Any]


@router.get("/projects")
def list_blueprint_projects() -> dict[str, Any]:
    return _response({"projects": bp.list_projects()})


@router.get("/projects/importable")
def importable_blueprint_projects() -> dict[str, Any]:
    return _response({"projects": bp.importable_projects()})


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
def apply_blueprint_proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    try:
        result = bp.apply(project_id, conversation_id, proposal_id)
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
            )
        )
    except (SpecError, ValueError, TypeError, KeyError) as exc:
        raise _blueprint_error(exc, 422) from exc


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
        return _response(bp.start_native(project_id, body.expected_hash))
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
