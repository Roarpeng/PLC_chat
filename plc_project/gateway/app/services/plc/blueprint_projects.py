"""Project-owned AF blueprints, conversations, immutable proposals, and delivery jobs."""
from __future__ import annotations

import difflib
import hashlib
import inspect
import json
import os
import re
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import yaml

from gateway.app.services.plc import blueprint_nl, project_store, station_review, station_workspace
from plc_engine.af.methods import feedback, library, service
from plc_engine.af.station import replay as replay_mod
from plc_engine.af.station.replay import replay_cell, replay_scenario
from plc_engine.af.station.spec import SpecError, Workspace

_registry_lock = threading.RLock()
_lock = _registry_lock
_project_locks: dict[str, threading.RLock] = {}
_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="af-blueprint-native")
_native_futures: dict[str, Any] = {}
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_KUKA = Path(__file__).resolve().parents[5] / "af-workspace"
_EXT_REF_RE = re.compile(r"\b(?:IO|Host|Param|Port)\.[A-Za-z_]\w*")


def _project_lock(project_id: str) -> threading.RLock:
    with _registry_lock:
        return _project_locks.setdefault(project_id, threading.RLock())


def _root(project_id: str) -> Path:
    if not _ID.fullmatch(project_id):
        raise SpecError("项目身份无效")
    root = project_store.projects_root() / project_id / "af_blueprint"
    if not (root / "meta.json").is_file():
        raise SpecError("项目不存在或没有蓝图工作区")
    return root


def _read(path: Path, default: Any = None) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def _write(path: Path, payload: Any) -> None:
    project_store._atomic_write(path, json.dumps(payload, ensure_ascii=False, indent=2))


def _touch_project_store(project_id: str) -> None:
    existing = project_store.get_project(project_id)
    if existing:
        existing["updated_at"] = time.time()
        project_store.put_project(existing)


def _files(root: Path) -> dict[str, str]:
    head = _read(root / "head.json", {}).get("spec_hash", "")
    if head:
        record = _read(root / "versions" / f"{head}.json")
        if record is None:
            raise SpecError("项目版本快照缺失")
        return record["files"]
    return _read(root / "current.json", {})


def _preview(files: dict[str, str]) -> dict[str, Any] | None:
    return station_workspace.preview(files) if files else None


def _version(root: Path, files: dict[str, str], label: str, parent: str = "") -> str:
    preview = _preview(files)
    spec_hash = preview["spec_hash"] if preview else ""
    if spec_hash:
        path = root / "versions" / f"{spec_hash}.json"
        if not path.is_file():
            previous = _read(root / "versions" / f"{parent}.json", {}) if parent else {}
            pins = previous.get("method_lock")
            declared = yaml.safe_load(files["cell.yaml"]).get("method_lock")
            if declared is not None:
                if declared != pins and declared != library.lock(root):
                    raise SpecError("预览后可用方法发生变化，请重新核对版本")
                pins = declared
            if pins is None:
                pins = library.lock(root)
            library.resolve(root, pins)
            _write(path, {
                "method_lock": pins,
                "source_sha256": preview["source_sha256"],
                "spec_hash": spec_hash,
                "parent": parent,
                "label": label[:160],
                "created_at": station_workspace._now(),
                "files": files,
            })
    return spec_hash


def extract_diagnostics(exc: Exception) -> list[dict[str, Any]]:
    """Return structured diagnostics from SpecError or infer location tokens from its message."""
    attached = getattr(exc, "diagnostics", None)
    if isinstance(attached, list) and attached:
        return [dict(item) if isinstance(item, dict) else {"message": str(item)} for item in attached]
    msg = str(exc)
    diag: dict[str, Any] = {"message": msg}
    st_m = re.search(r"\b(ST\d{1,4})\b", msg)
    if st_m:
        diag["station"] = st_m.group(1)
    step_m = re.search(r"步骤\s*(\d+)", msg)
    if step_m:
        diag["step"] = int(step_m.group(1))
    port_m = re.search(r"\b(?:ST\d{1,4}|Port)\.([A-Za-z_]\w*)", msg)
    if port_m:
        diag["port"] = port_m.group(1)
    rel_m = re.search(r"关系\s*([A-Za-z0-9_]+)", msg)
    if rel_m:
        diag["link_id"] = rel_m.group(1)
    return [diag]


def _build_object_states(
    files: dict[str, str],
    source: str,
    imported_objects: list[str],
    preview_data: dict[str, Any] | None = None,
    blocks_meta: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    states: list[dict[str, Any]] = []
    restored_names: set[str] = set()
    if preview_data:
        proj = preview_data.get("project") or {}
        for st in proj.get("stations") or []:
            sid = st["station"]
            restored_names.add(sid)
            states.append({
                "id": sid,
                "name": sid,
                "kind": "station",
                "restored": True,
                "editable": True,
                "reason": "已还原为可执行 AF 工站规格",
            })
        if source == "kuka":
            for sig_name, sig in (proj.get("signals") or {}).items():
                if "占位" in str(sig.get("label", "")) or sig_name == "BattSt_SwapDone":
                    states.append({
                        "id": f"IO.{sig_name}",
                        "name": sig_name,
                        "kind": "interface",
                        "restored": False,
                        "editable": False,
                        "reason": "换电位完成反馈的现场 IO 待绑定",
                    })
    blocks = blocks_meta or {}
    for obj in imported_objects:
        if obj in restored_names:
            continue
        meta = blocks.get(obj) if isinstance(blocks.get(obj), dict) else {}
        kind = str(meta.get("block_type") or meta.get("af_role") or "block")
        states.append({
            "id": obj,
            "name": obj,
            "kind": kind,
            "restored": False,
            "editable": False,
            "reason": "导入的 TIA 对象尚未还原为可执行 AF 规格，待人工确认",
        })
    return states


def list_projects() -> list[dict[str, Any]]:
    result = []
    for item in project_store.list_projects():
        pid = str(item.get("id") or "")
        if not _ID.fullmatch(pid):
            continue
        root = project_store.projects_root() / pid / "af_blueprint"
        meta = _read(root / "meta.json")
        if meta:
            result.append({**item, **meta, "spec_hash": _read(root / "head.json", {}).get("spec_hash", "")})
    return result


def importable_projects() -> list[dict[str, Any]]:
    """Existing TIA/XML projects retain their identity when attached to the blueprint view."""
    attached = {item["project_id"] for item in list_projects()}
    return [
        item for item in project_store.list_projects()
        if _ID.fullmatch(str(item.get("id") or "")) and item["id"] not in attached
    ]


def attach_project(project_id: str) -> dict[str, Any]:
    if not _ID.fullmatch(project_id):
        raise SpecError("项目身份无效")
    with _project_lock(project_id):
        existing = project_store.get_project(project_id)
        if existing is None:
            raise SpecError("导入项目不存在")
        root = project_store.projects_root() / project_id / "af_blueprint"
        if (root / "meta.json").is_file():
            return read_project(project_id)
        canvas = existing.get("canvas") or {}
        blocks = canvas.get("blocks") or {}
        objects = sorted(blocks) if isinstance(blocks, dict) else []
        af_files = canvas.get("af_files") if isinstance(canvas.get("af_files"), dict) else {}
        preview_data = None
        restored_files: dict[str, str] = {}
        spec_hash = ""
        pending_relations = ["导入的 TIA 对象尚未还原为 AF 执行规格；请导入经核对的工站 YAML 后再编辑或构建"]
        if af_files:
            try:
                preview_data = _preview(af_files)
                restored_files = af_files
                spec_hash = _version(root, restored_files, "从 TIA 工程还原可执行规格")
                pending_relations = [
                    f"未还原的 TIA 对象: {', '.join(o for o in objects if o not in {s['station'] for s in preview_data['project']['stations']})}"
                ] if any(o not in {s["station"] for s in preview_data["project"]["stations"]} for o in objects) else []
            except (SpecError, ValueError):
                preview_data = None
                restored_files = {}
        object_states = _build_object_states(restored_files, "tia", objects, preview_data, blocks if isinstance(blocks, dict) else None)
        meta = {
            "project_id": project_id,
            "name": existing.get("project_name") or "导入工程",
            "source": "tia",
            "imported_objects": objects,
            "object_states": object_states,
            "pending_relations": pending_relations,
        }
        _write(root / "current.json", restored_files)
        _write(root / "head.json", {"spec_hash": spec_hash})
        _write(root / "meta.json", meta)
        return read_project(project_id)


def import_tia_project(
    name: str,
    xml_files: dict[str, str] | None = None,
    canvas: dict[str, Any] | None = None,
    af_files: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Import TIA XML / canvas objects into an isolated project, restoring valid AF specs if provided."""
    clean_name = name.strip()[:120]
    if not clean_name:
        raise SpecError("请输入项目名称")

    blocks: dict[str, Any] = {}
    tags: dict[str, Any] = {}
    if isinstance(canvas, dict):
        if isinstance(canvas.get("blocks"), dict):
            blocks.update(canvas["blocks"])
        if isinstance(canvas.get("tags"), dict):
            tags.update(canvas["tags"])

    for filename, content in (xml_files or {}).items():
        if not isinstance(content, str) or not content.strip():
            continue
        parsed_name = Path(filename).stem
        block_type = "XML"
        try:
            import defusedxml.ElementTree as _ET

            root = _ET.fromstring(content)
            for tag_suffix, btype in (
                (".OB", "OB"),
                (".FB", "FB"),
                (".FC", "FC"),
                (".GlobalDB", "DB"),
                (".InstanceDB", "DB"),
            ):
                blk = next((el for el in root.iter() if el.tag.endswith(tag_suffix)), None)
                if blk is not None:
                    name_el = blk.find("./AttributeList/Name")
                    if name_el is not None and (name_el.text or "").strip():
                        parsed_name = name_el.text.strip()
                    block_type = btype
                    break
        except Exception:  # noqa: BLE001
            m = re.search(r"<Name>([^<]+)</Name>", content)
            if m:
                parsed_name = m.group(1).strip()
        blocks.setdefault(parsed_name, {"name": parsed_name, "block_type": block_type, "source_file": filename})

    pid = project_store.new_project_id()
    project_store.put_project({
        "id": pid,
        "project_name": clean_name,
        "canvas": {
            "project_name": clean_name,
            "blocks": blocks,
            "hmi_widgets": (canvas or {}).get("hmi_widgets", {}) if isinstance(canvas, dict) else {},
            "tags": tags,
            **({"af_files": af_files} if af_files else {}),
        },
    })
    return attach_project(pid)


def create_project(
    name: str,
    source: str = "blank",
    files: dict[str, str] | None = None,
    canvas: dict[str, Any] | None = None,
    xml_files: dict[str, str] | None = None,
) -> dict[str, Any]:
    clean_name = name.strip()[:120]
    if not clean_name:
        raise SpecError("请输入项目名称")
    if source == "tia":
        return import_tia_project(clean_name, xml_files=xml_files, canvas=canvas, af_files=files)
    if source not in {"blank", "kuka", "yaml"}:
        raise SpecError("导入来源不支持；请提供工站 YAML、TIA 工程或选择 KUKA 示例")
    if source == "yaml" and not files:
        raise SpecError("导入时请提供完整工站 YAML")
    if source == "kuka":
        names = ["af-driver-registry.yaml", "cell.yaml"]
        names += [f"stations/{path.name}" for path in sorted((_KUKA / "stations").glob("*.yaml"))]
        files = {key: (_KUKA / key).read_text(encoding="utf-8") for key in names}
    files = files or {}
    preview = _preview(files)
    pid = project_store.new_project_id()
    project_store.put_project({
        "id": pid,
        "project_name": clean_name,
        "canvas": {"project_name": clean_name, "blocks": {}, "hmi_widgets": {}, "tags": {}},
    })
    root = project_store.projects_root() / pid / "af_blueprint"
    imported_objects = [item["station"] for item in preview["project"]["stations"]] if preview else []
    object_states = _build_object_states(files, source, imported_objects, preview)
    meta = {
        "project_id": pid,
        "name": clean_name,
        "source": source,
        "imported_objects": imported_objects,
        "object_states": object_states,
        "pending_relations": ["换电位完成反馈的现场 IO 待绑定"] if source == "kuka" else [],
    }
    _write(root / "current.json", files)
    spec_hash = _version(root, files, "导入可执行工站规格" if files else "空白项目")
    _write(root / "head.json", {"spec_hash": spec_hash})
    _write(root / "meta.json", meta)
    return read_project(pid)


def rename_project(project_id: str, name: str) -> dict[str, Any]:
    clean_name = name.strip()[:120]
    if not clean_name:
        raise SpecError("请输入项目名称")
    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        meta["name"] = clean_name
        _write(root / "meta.json", meta)
        existing = project_store.get_project(project_id)
        if existing:
            existing["project_name"] = clean_name
            if isinstance(existing.get("canvas"), dict):
                existing["canvas"]["project_name"] = clean_name
            existing["updated_at"] = time.time()
            project_store.put_project(existing)
        return read_project(project_id)


def delete_project(project_id: str) -> dict[str, Any]:
    with _project_lock(project_id):
        _root(project_id)
        cascaded = project_store.delete_project(project_id)
        return {"deleted": project_id, "conversations_removed": cascaded or 0}


def restore_project(project_id: str) -> dict[str, Any]:
    """把误删的项目从回收站挪回来；项目还在、或回收站里没有时 restored 为 False。"""
    restored = project_store.restore_project(project_id)
    return {"restored": restored, "project": read_project(project_id) if restored else None}


def _release_blockers(preview: dict | None) -> list[str]:
    if not preview:
        return []
    from plc_engine.af.station.coordination import unresolved
    return [
        f"{zone['name']} · {member['name']} 的释放反馈 {signal['key']} 缺少输入接线或来源，请先核对。"
        for zone in (preview["project"].get("coordination") or {}).get("controls", [])
        for member in zone["members"] for signal in member["contacts"] if unresolved(signal)
    ] + [
        f"{station['name']}（{station['station']}）第 {step['step']} 步仍为占位节拍，请确认实际完成条件或工艺延时。"
        for station in preview["project"]["stations"] for step in station["steps"]
        if step.get("placeholder")
    ] + [f"{name} 是预留位置，请确认启用并接入调度后再构建。" for name in preview.get("reserved", [])]


def read_project(project_id: str) -> dict[str, Any]:
    root = _root(project_id)
    meta = _read(root / "meta.json", {})
    files = _files(root)
    preview = _preview(files)
    if "object_states" not in meta:
        meta["object_states"] = _build_object_states(
            files, str(meta.get("source") or "blank"), meta.get("imported_objects") or [], preview
        )
    return {
        **meta,
        "files": files,
        "spec_hash": preview["spec_hash"] if preview else "",
        "project": (
            preview["project"]
            if preview
            else {
                "title": meta["name"],
                "stations": [],
                "signals": {},
                "profile": {},
                "nodes": [],
                "relations": [],
                "regions": [],
                "subflows": {},
                "guards": {},
                "references": {},
            }
        ),
        "source_sha256": preview["source_sha256"] if preview else "",
        "scl": preview["scl"] if preview else {},
        "af_manifest": preview["manifest"]["af"] if preview else None,
        "release_blockers": _release_blockers(preview),
        "view": _read(root / "view.json", {}),
        "llm_status": blueprint_nl.llm_status(),
        "assumptions": meta.get("assumptions") or [],
    }


def save_view(project_id: str, view: dict[str, Any]) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        if len(json.dumps(view, ensure_ascii=False).encode()) > 256_000:
            raise SpecError("视图配置过大")
        _write(root / "view.json", view)
        return view


def versions(project_id: str) -> list[dict[str, Any]]:
    root = _root(project_id)
    records = [_read(path) for path in (root / "versions").glob("*.json")]
    return [
        {key: value for key, value in item.items() if key != "files"}
        for item in sorted(records, key=lambda item: item["created_at"], reverse=True)
    ]


def version(project_id: str, spec_hash: str) -> dict[str, Any]:
    root = _root(project_id)
    if not re.fullmatch(r"[0-9a-f]{64}", spec_hash):
        raise SpecError("版本不存在")
    record = _read(root / "versions" / f"{spec_hash}.json")
    if record is None:
        raise SpecError("版本不属于该项目")
    return record


def method_review(
    project_id: str, spec_hash: str, samples: list[library.Case] | None = None
) -> dict:
    """Inspect a specific immutable version. Older unpinned versions are never modified."""
    root = _root(project_id)
    snapshot = version(project_id, spec_hash)
    refs = snapshot.get("method_lock")
    methods = library.resolve(root, refs if refs is not None else library.lock(root))
    ws = Workspace.from_files(snapshot["files"])
    from .method_cases import applicable, pending
    from .capabilities import describe
    from .quality import sampling_report

    checks = feedback.targets(ws)
    for item in methods:
        kind = item["definition"]["check"]
        if kind=="resource_recovery/1":
            item["resources"]=item["definition"]["cases"]
            continue
        if kind == "instance_identity/1":
            item["instances"] = service.instance_rows(ws)
            continue
        if kind == "task_resume/1":
            item["traces"] = [
                {**case, **service.evaluate(service.Trace.model_validate(case).events)}
                for case in item["definition"]["cases"]
            ]
            continue
        cases = [library.Case.model_validate(case) for case in item["definition"]["cases"]]
        selected = applicable(checks, item)
        item["targets"] = [
            {
                **target,
                "cases": [
                    {
                        **case.model_dump(),
                        **feedback.compare([case], target["stable_ms"], target["mismatch_ms"]),
                    }
                    for case in cases
                ],
                "experiment": feedback.compare(samples, target["stable_ms"], target["mismatch_ms"])
                if samples
                else None,
            }
            for target in selected
        ]
        if item["definition"].get("binding") and selected:
            target = selected[0]
            item["saved_experiment"] = feedback.compare(
                cases, target["stable_ms"], target["mismatch_ms"]
            )
    return {
        "project_id": project_id,
        "spec_hash": spec_hash,
        "locked": refs is not None,
        "methods": methods,
        "capabilities": describe(ws),
        "sampling": sampling_report(ws),
        "drafts": pending(root, spec_hash),
    }


def create_conversation(
    project_id: str,
    title: str,
    scope: str | dict[str, Any] = "project",
) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        cid = project_store.new_conversation_id()
        payload = {
            "id": cid,
            "project_id": project_id,
            "title": title.strip()[:120] or "新对话",
            "messages": [],
        }
        project_store.put_conversation(payload)
        _write(root / "conversations" / f"{cid}.json", {"scope": scope, "status": "open", "drafts": []})
        _touch_project_store(project_id)
        return conversation(project_id, cid)


def conversation(project_id: str, conversation_id: str) -> dict[str, Any]:
    root = _root(project_id)
    payload = project_store.get_conversation(conversation_id)
    if not payload or payload.get("project_id") != project_id:
        raise SpecError("对话不属于该项目")
    sidecar = _read(root / "conversations" / f"{conversation_id}.json", {})
    sidecar.setdefault("scope", "project")
    sidecar.setdefault("status", "open")
    sidecar.setdefault("drafts", [])
    current_hash = _read(root / "head.json", {}).get("spec_hash", "")
    pending_draft_id: str | None = None
    pending_draft_stale = False
    for pid in reversed(sidecar.get("drafts") or []):
        if not isinstance(pid, str) or not _ID.fullmatch(pid):
            continue
        draft = _read(root / "proposals" / f"{pid}.json")
        if draft and draft.get("state") == "draft":
            pending_draft_id = pid
            pending_draft_stale = bool(draft.get("base_hash", "") != current_hash)
            break
    if isinstance(sidecar.get("candidates"), list):
        sidecar["candidates"] = [
            c for c in sidecar["candidates"]
            if isinstance(c, dict) and str(c.get("station") or "").strip()
        ]
    sanitized_messages: list[dict[str, Any]] = []
    for msg in payload.get("messages") or []:
        if isinstance(msg, dict) and isinstance(msg.get("candidates"), list):
            msg = {
                **msg,
                "candidates": [
                    c for c in msg["candidates"]
                    if isinstance(c, dict) and str(c.get("station") or "").strip()
                ],
            }
        sanitized_messages.append(msg)
    return {
        **payload,
        "messages": sanitized_messages,
        **sidecar,
        "pending_draft_id": pending_draft_id,
        "pending_draft_stale": pending_draft_stale,
    }


def conversations(project_id: str) -> list[dict[str, Any]]:
    _root(project_id)
    return [conversation(project_id, item["id"]) for item in project_store.list_conversations(project_id)]


def update_conversation(
    project_id: str,
    conversation_id: str,
    *,
    title: str | None = None,
    scope: str | dict[str, Any] | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        current = conversation(project_id, conversation_id)
        if status is not None and status not in {"open", "closed"}:
            raise SpecError("对话状态必须是 open 或 closed")
        if title is not None:
            clean_title = title.strip()[:120]
            if not clean_title:
                raise SpecError("对话标题不能为空")
            project_store.put_conversation({
                "id": conversation_id,
                "project_id": project_id,
                "title": clean_title,
                "messages": current["messages"],
                "created_at": current.get("created_at") or time.time(),
                "updated_at": time.time(),
            })
        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        sidecar = _read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        if scope is not None:
            sidecar["scope"] = scope
        if status is not None:
            sidecar["status"] = status
        _write(sidecar_path, sidecar)
        return conversation(project_id, conversation_id)


def delete_conversation(project_id: str, conversation_id: str) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        conversation(project_id, conversation_id)
        project_store.delete_conversation(conversation_id)
        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        if sidecar_path.is_file():
            sidecar_path.unlink()
        return {"deleted": conversation_id, "project_id": project_id}


def _append_message(
    project_id: str,
    conversation_id: str,
    role: str,
    text: str,
    proposal_id: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    payload = conversation(project_id, conversation_id)
    msg: dict[str, Any] = {
        "id": uuid.uuid4().hex,
        "role": role,
        "text": text,
        "proposal_id": proposal_id,
        "ts": station_workspace._now(),
    }
    if extra:
        msg.update(extra)
    messages = payload["messages"] + [msg]
    project_store.put_conversation({
        "id": payload["id"],
        "project_id": payload["project_id"],
        "title": payload["title"],
        "created_at": payload.get("created_at") or time.time(),
        "messages": messages,
        "updated_at": time.time(),
    })


def _diff(old: dict[str, str], new: dict[str, str]) -> str:
    return "".join(
        line
        for name in sorted(set(old) | set(new))
        for line in difflib.unified_diff(
            old.get(name, "").splitlines(True),
            new.get(name, "").splitlines(True),
            fromfile=f"a/{name}",
            tofile=f"b/{name}",
        )
    )


def _parsed_cell_and_stations(files: dict[str, str]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Station docs keyed by the station ids the engine knows.

    工位类型（带 instances 的文件）不是工站：它的每个实例都记一份，步序的变化算在每个实例名下。
    """
    cell = yaml.safe_load(files["cell.yaml"]) if "cell.yaml" in files else {}
    stations: dict[str, dict[str, Any]] = {}
    for name, content in files.items():
        if name.startswith("stations/") and name.endswith(".yaml"):
            data = yaml.safe_load(content)
            if isinstance(data, dict) and data.get("station"):
                instances = [item for item in (data.get("instances") or []) if isinstance(item, dict) and item.get("id")]
                if instances:
                    for item in instances:
                        stations[str(item["id"])] = {**data, "instance":item}
                else:
                    stations[str(data["station"])] = data
    return cell if isinstance(cell, dict) else {}, stations


def _station_path(files: dict[str, str], station_id: str) -> str:
    """A station's YAML file. Instances of a station type all live in their type's file."""
    for name, content in files.items():
        if not (name.startswith("stations/") and name.endswith(".yaml")):
            continue
        try:
            doc = yaml.safe_load(content)
        except yaml.YAMLError:
            continue
        if not isinstance(doc, dict):
            continue
        if doc.get("station") == station_id or any(
            isinstance(item, dict) and item.get("id") == station_id for item in (doc.get("instances") or [])
        ):
            return name
    raise SpecError(f"工站 {station_id} 不存在")


def _compute_graph_diff(
    old_files: dict[str, str],
    new_files: dict[str, str],
    preview_result: dict[str, Any],
) -> dict[str, Any]:
    old_cell, old_stations = _parsed_cell_and_stations(old_files)
    new_cell, new_stations = _parsed_cell_and_stations(new_files)

    added_stations = sorted(set(new_stations) - set(old_stations))
    removed_stations = sorted(set(old_stations) - set(new_stations))
    added_steps: list[dict[str, Any]] = []
    removed_steps: list[dict[str, Any]] = []
    modified_steps: list[dict[str, Any]] = []
    touched_stations: set[str] = set(added_stations) | set(removed_stations)
    # The common abort changes every EM, including non-participants.
    if old_cell.get("coordination") != new_cell.get("coordination"):
        touched_stations.update(old_stations)
        touched_stations.update(new_stations)

    for sid in sorted(set(old_stations) & set(new_stations)):
        old_steps = {s["step"]: s for s in (old_stations[sid].get("steps") or []) if isinstance(s, dict)}
        new_steps = {s["step"]: s for s in (new_stations[sid].get("steps") or []) if isinstance(s, dict)}
        for sno in sorted(set(new_steps) - set(old_steps)):
            touched_stations.add(sid)
            added_steps.append({"station": sid, "step": sno, "name": new_steps[sno].get("name", "")})
        for sno in sorted(set(old_steps) - set(new_steps)):
            touched_stations.add(sid)
            removed_steps.append({"station": sid, "step": sno, "name": old_steps[sno].get("name", "")})
        for sno in sorted(set(old_steps) & set(new_steps)):
            o_s, n_s = old_steps[sno], new_steps[sno]
            for field in sorted(set(o_s) | set(n_s)):
                if o_s.get(field) != n_s.get(field):
                    touched_stations.add(sid)
                    modified_steps.append({
                        "station": sid,
                        "step": sno,
                        "field": field,
                        "before": o_s.get(field),
                        "after": n_s.get(field),
                    })
        # 设备的增删改也算：工位类型的设备写在共用文件里，这份文件的每个实例都被触及
        if any(
            (old_stations[sid].get(part) or {}) != (new_stations[sid].get(part) or {})
            for part in ("ports", "devices", "instance")
        ) or (old_stations[sid].get("guards") or []) != (new_stations[sid].get("guards") or []):
            touched_stations.add(sid)

    old_links = old_cell.get("links") or {}
    new_links = new_cell.get("links") or {}
    added_links: list[dict[str, Any]] = []
    removed_links: list[dict[str, Any]] = []
    modified_links: list[dict[str, Any]] = []

    for lid in sorted(set(new_links) - set(old_links)):
        lk = new_links[lid]
        added_links.append({"id": lid, **lk})
        for ep in (lk.get("source", ""), lk.get("target", "")):
            touched_stations.add(ep.split(".")[0])
    for lid in sorted(set(old_links) - set(new_links)):
        lk = old_links[lid]
        removed_links.append({"id": lid, **lk})
        for ep in (lk.get("source", ""), lk.get("target", "")):
            touched_stations.add(ep.split(".")[0])
    for lid in sorted(set(old_links) & set(new_links)):
        if old_links[lid] != new_links[lid]:
            modified_links.append({"id": lid, "before": old_links[lid], "after": new_links[lid]})
            for lk in (old_links[lid], new_links[lid]):
                for ep in (lk.get("source", ""), lk.get("target", "")):
                    touched_stations.add(ep.split(".")[0])

    touched_stations = {s for s in touched_stations if s in new_stations or s in old_stations}
    diff_text = _diff(old_files, new_files)
    touched_refs: set[str] = set()
    for line in diff_text.splitlines():
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            touched_refs.update(_EXT_REF_RE.findall(line))

    return {
        "added_stations": added_stations,
        "removed_stations": removed_stations,
        "added_steps": added_steps,
        "removed_steps": removed_steps,
        "modified_steps": modified_steps,
        "added_links": added_links,
        "removed_links": removed_links,
        "modified_links": modified_links,
        "touched_stations": sorted(touched_stations),
        "touched_external_refs": sorted(touched_refs),
        "validation": {"ok": True, "diagnostics": []},
        "spec_hash": preview_result.get("spec_hash", ""),
    }


def port_check(
    project_id: str,
    source: str,
    target: str | None = None,
    role: str | None = None,
    relation: str | None = None,
) -> dict[str, Any]:
    root = _root(project_id)
    files = _files(root)
    if not files:
        raise SpecError("项目尚无可执行工站规格")
    with tempfile.TemporaryDirectory(prefix="af-port-check-") as scratch:
        ws = Workspace(station_workspace._snapshot(files, Path(scratch)))
        return station_review.port_check(ws, source, target, role, relation)


def _candidate(project_id: str, files: dict[str, str], operation: dict[str, Any]) -> dict[str, Any]:
    kind = operation.get("kind", "step")
    if kind == "import_files":
        return operation["files"]
    if kind == "restore":
        return version(project_id, operation["spec_hash"])["files"]
    if kind=="coordinate":
        from .coordination import bind
        return bind(files,operation.get("policy"),str(operation.get("source") or ""))
    if kind == "capture_quality":
        from .quality import upgrade_sampling
        return upgrade_sampling(files)
    if kind == "pin_methods":
        pins = library.lock(_root(project_id))
        if pins != operation.get("expected"):
            raise SpecError("可用方法已变化，请刷新后重新核对")
        cell = yaml.safe_load(files["cell.yaml"])
        cell["method_lock"] = pins
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "simple_transfer":
        if files:
            raise SpecError("仅空项目可以使用双站起步流程")
        from .blueprint_synthesizer import default_registry_text
        from .blueprint_docs import get_facts

        facts = get_facts(project_id)
        if facts.get("io_entries") or facts.get("host_comm"):
            raise SpecError("已有接口资料，请用工艺分析核对")
        return blueprint_nl.simple_transfer(
            _read(_root(project_id) / "meta.json")["name"],
            operation["prompt"],
            default_registry_text(),
        )
    if kind == "create_stations":
        from gateway.app.services.plc import blueprint_docs, blueprint_synthesizer

        registry = blueprint_synthesizer.default_registry_text()
        meta = _read(_root(project_id) / "meta.json")
        facts = blueprint_docs.get_facts(project_id)
        return blueprint_nl.build_multi_station_craft(
            meta["name"], operation.get("prompt", ""), registry, operation, facts=facts
        )
    if kind == "add_device":
        from gateway.app.services.plc import blueprint_synthesizer

        return blueprint_synthesizer.add_device_to_workspace(
            files,
            station_id=str(operation["station"]),
            prompt=str(operation.get("prompt") or ""),
            driver_override=str(operation.get("driver") or ""),
            label_override=str(operation.get("label") or ""),
            device_id=str(operation.get("device_id") or ""),
            location=str(operation.get("location") or ""),
        )
    if kind == "monitor_endpoint":
        endpoint = str(operation.get("endpoint", "")).strip()
        from urllib.parse import urlsplit

        if endpoint and (
            not re.fullmatch(r"opc\.tcp://[\w.\-\[\]:]+(?:/[\w./-]*)?", endpoint)
            or not urlsplit(endpoint).hostname
            or not urlsplit(endpoint).port
        ):
            raise SpecError("请填写不含凭证的 OPC UA 地址和端口")
        cell = yaml.safe_load(files["cell.yaml"])
        profile = cell.setdefault("profile", {})
        cpu = str(operation.get("cpu", "")).strip()
        if cpu:
            if not re.fullmatch(r"OrderNumber:[A-Za-z0-9 ._-]+/V[0-9.]+", cpu):
                raise SpecError("CPU 型号需包括完整订货号和固件版本")
            profile["cpu_type_id"] = cpu
            profile.setdefault("tia_version","V19")
        if "delivery_address" in operation:
            from .delivery_check import check_address
            dest=str(operation["delivery_address"]).strip()
            if dest: profile["delivery_address"]=check_address(dest)
            else: profile.pop("delivery_address",None)
        if endpoint:
            profile["monitor_endpoint"] = endpoint
        elif "endpoint" in operation:
            profile.pop("monitor_endpoint", None)
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "reserve_position":
        from .blueprint_positions import reserve_position

        return reserve_position(files,str(operation.get("station","")),str(operation.get("location","")).strip())
    if kind == "instantiate_flow_node":
        from gateway.app.services.plc import flow_template_service

        meta = _read(_root(project_id) / "meta.json", {})
        return flow_template_service.instantiate_flow_node(
            files,
            str(meta.get("name") or project_id),
            operation,
        )
    if kind == "tune_flow_node":
        from gateway.app.services.plc import flow_template_service

        return flow_template_service.tune_flow_node(files, operation)
    if kind == "detach_flow_node":
        from gateway.app.services.plc import flow_template_service

        return flow_template_service.detach_flow_node(files, operation)
    if kind == "update_device":
        from gateway.app.services.plc import blueprint_synthesizer

        return blueprint_synthesizer.update_device_metadata(
            files,
            station_id=str(operation["station"]),
            device_name=str(operation["device"]),
            device_id=operation.get("device_id"),
            location=operation.get("location"),
            label=operation.get("label"),
        )
    if kind == "step":
        from gateway.app.services.plc import flow_template_service

        path = _station_path(files, operation["station"])
        flow_template_service.assert_step_mutation_allowed(
            yaml.safe_load(files[path]),
            int(operation["step"]),
            kind="step",
            changes=operation.get("changes"),
        )
        result = station_workspace.propose(
            files,
            operation["station"],
            int(operation["step"]),
            operation.get("prompt", ""),
            operation.get("changes"),
        )
        if result["kind"] != "proposal":
            raise SpecError(result["message"])
        return result["files"]
    if kind == "edit_step":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        path = _station_path(files, station_id)
        changes = operation.get("changes") or {}
        flow_template_service.assert_step_mutation_allowed(
            yaml.safe_load(files[path]),
            int(operation["step"]),
            kind="edit_step",
            changes=changes,
        )
        updated_files = dict(files)
        if "guards" in operation:
            data = yaml.safe_load(updated_files[path])
            data["guards"] = operation["guards"]
            updated_files[path] = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
        if changes:
            with tempfile.TemporaryDirectory(prefix="af-edit-step-") as scratch:
                ws = Workspace(station_workspace._snapshot(updated_files, Path(scratch)))
                res = station_review.patch_step_extended(
                    ws, updated_files, station_id, int(operation["step"]), changes
                )
                return res["files"]
        return updated_files
    if kind == "insert_step":
        station_id = operation["station"]
        path = _station_path(files, station_id)
        data = yaml.safe_load(files[path])
        new_step = operation.get("new_step")
        if not isinstance(new_step, dict) or type(new_step.get("step")) is not int:
            raise SpecError("新增步骤需要有效步号")
        if any(step["step"] == new_step["step"] for step in data["steps"]):
            raise SpecError(f"{station_id}: 步号 {new_step['step']} 已存在")
        after_step = operation.get("after_step")
        if after_step is not None:
            prior = next((step for step in data["steps"] if step["step"] == int(after_step)), None)
            if prior is None or prior.get("next") is None:
                raise SpecError(f"{path}: 插入位置需要明确的顺序出口")
        # 按文本插入并接上顺序出口，工站文件里的注释原样保留
        return {
            **files,
            path: station_review.insert_step_text(
                files[path], int(after_step) if after_step is not None else None, new_step
            ),
        }
    if kind == "delete_step":
        from gateway.app.services.plc import flow_template_service

        station_id = operation["station"]
        step_no = int(operation["step"])
        path = _station_path(files, station_id)
        data = yaml.safe_load(files[path])
        flow_template_service.assert_step_mutation_allowed(data, step_no, kind="delete_step")
        initial_step = data.get("initial_step", 0)
        fault_step = data.get("fault_step", 999)
        if step_no == initial_step or step_no == fault_step:
            raise SpecError(f"{station_id}: 步骤 {step_no} 是初始或故障步骤，不能删除")
        if step_no in (data.get("sequences") or {}).values():
            raise SpecError(f"{station_id}: 步骤 {step_no} 是子流程入口，不能删除")
        target = next((s for s in data["steps"] if s["step"] == step_no), None)
        if target is None:
            raise SpecError(f"{station_id}: 步骤 {step_no} 不存在")
        bridge = bool(operation.get("bridge_next", True)) and target.get("next") is not None
        return {
            **files,
            path: station_review.delete_step_text(
                files[path], step_no, bridge_next=target.get("next"), bridge=bridge
            ),
        }
    if kind == "set_step_exits":
        station_id = operation["station"]
        path = _station_path(files, station_id)
        edits = operation.get("edits")
        if not isinstance(edits, list) or not edits:
            raise SpecError("批量改顺序出口至少需要一项")
        return station_review.patch_step_exits(files, station_id, edits)
    if kind == "reorder_steps":
        station_id = operation["station"]
        order = operation.get("order") or []
        path = _station_path(files, station_id)
        data = yaml.safe_load(files[path])
        by_no = {s["step"]: s for s in data["steps"]}
        if set(order) != set(by_no):
            raise SpecError(f"{station_id}: 重排步骤列表必须包含全部现有步号")
        data["steps"] = [by_no[sno] for sno in order]
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "link":
        cell = yaml.safe_load(files["cell.yaml"])
        link_id = str(operation["id"])
        cell.setdefault("links", {})[link_id] = {
            "source": operation["source"],
            "target": operation["target"],
            "relation": operation.get("relation") or "工件交接",
            "role": operation.get("role") or "data",
        }
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "unlink":
        cell = yaml.safe_load(files["cell.yaml"])
        link_id = str(operation["id"])
        links = cell.get("links") or {}
        if link_id not in links:
            raise SpecError(f"关系 {link_id} 不存在")
        links.pop(link_id)
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "update_link":
        cell = yaml.safe_load(files["cell.yaml"])
        link_id = str(operation["id"])
        links = cell.get("links") or {}
        if link_id not in links:
            raise SpecError(f"关系 {link_id} 不存在")
        for key in ("source", "target", "relation", "role"):
            if key in operation and operation[key] is not None:
                links[link_id][key] = operation[key]
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "upsert_port":
        station_id = operation["station"]
        path = _station_path(files, station_id)
        data = yaml.safe_load(files[path])
        port_name = str(operation["name"])
        data.setdefault("ports", {})[port_name] = {
            "direction": operation["direction"],
            "type": operation.get("type") or "Bool",
            "label": operation.get("label") or "",
        }
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "delete_port":
        station_id = operation["station"]
        path = _station_path(files, station_id)
        data = yaml.safe_load(files[path])
        port_name = str(operation["name"])
        ports = data.get("ports") or {}
        if port_name not in ports:
            raise SpecError(f"{station_id}: 端口 {port_name} 不存在")
        ports.pop(port_name)
        return {**files, path: yaml.safe_dump(data, allow_unicode=True, sort_keys=False)}
    if kind == "upsert_handshake":
        cell = yaml.safe_load(files["cell.yaml"])
        hs_id = str(operation["id"])
        cell.setdefault("handshakes", {})[hs_id] = {
            "relation": operation["relation"],
            "request": operation["request"],
            "ack": operation["ack"],
            "request_hold": operation.get("request_hold") or "until_ack",
            "request_reset": operation.get("request_reset") or "after_ack",
            "ack_reset": operation.get("ack_reset") or "after_request_low",
            "next_accept": operation.get("next_accept") or "after_ack_low",
        }
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "delete_handshake":
        cell = yaml.safe_load(files["cell.yaml"])
        hs_id = str(operation["id"])
        handshakes = cell.get("handshakes") or {}
        if hs_id not in handshakes:
            raise SpecError(f"握手 {hs_id} 不存在")
        handshakes.pop(hs_id)
        return {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
    if kind == "bind_io":
        cell = yaml.safe_load(files["cell.yaml"])
        sig_name = str(operation["signal"])
        signals = cell.setdefault("signals", {})
        if sig_name in signals:
            for key in ("dir", "type", "station", "component", "label", "owner_station", "address", "tag_name", "source_file", "source_row"):
                if key in operation and operation[key] is not None:
                    signals[sig_name][key] = operation[key]
        else:
            signals[sig_name] = {
                "dir": operation.get("dir") or "I",
                "type": operation.get("type") or "Bool",
                "station": int(operation["station"]),
                "component": str(operation["component"]),
                "label": operation.get("label") or "",
                **({"owner_station": operation["owner_station"]} if operation.get("owner_station") else {}),
                **({"address": operation["address"]} if operation.get("address") else {}),
                **({"tag_name": operation["tag_name"]} if operation.get("tag_name") else {}),
                **({"source_file": operation["source_file"]} if operation.get("source_file") else {}),
                **({"source_row": operation["source_row"]} if operation.get("source_row") is not None else {}),
            }
        updated = {**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)}
        dev_bind = operation.get("device_bind")
        if isinstance(dev_bind, dict) and dev_bind.get("station") and dev_bind.get("device") and dev_bind.get("pin"):
            bind_station = str(dev_bind["station"])
            device = str(dev_bind["device"])
            pin = str(dev_bind["pin"])
            st_path = _station_path(updated, bind_station)
            st_data = yaml.safe_load(updated[st_path])
            if device not in (st_data.get("devices") or {}):
                raise SpecError(f"设备 {bind_station}.{device} 不存在")
            inst_doc = next(
                (item for item in (st_data.get("instances") or []) if isinstance(item, dict) and item.get("id") == bind_station),
                None,
            )
            if inst_doc is not None:
                # 实例工站的接线写在该实例自己的 io 里，同类型的其它实例不受影响；没写过的引脚沿用类型里的接线
                base = (st_data["devices"][device] or {}).get("io", {})
                own = [dict(item) for item in base] if isinstance(base, list) else dict(base)
                io: Any = inst_doc.setdefault("io", {}).setdefault(device, own)
            else:
                io = st_data["devices"][device].setdefault("io", {})
            if isinstance(io, list):
                io[int(dev_bind.get("index", 0))][pin] = sig_name
            else:
                io[pin] = sig_name
            updated[st_path] = yaml.safe_dump(st_data, allow_unicode=True, sort_keys=False)
        return updated
    if kind == "batch":
        ops = operation.get("operations")
        if not isinstance(ops, list) or not ops:
            raise SpecError("批量操作必须包含至少一项子操作")
        working = dict(files)
        for sub_op in ops:
            working = _candidate(project_id, working, sub_op)
        return working
    raise SpecError(f"不支持的提案操作：{kind}")


def propose(
    project_id: str,
    conversation_id: str,
    base_hash: str,
    operation: dict[str, Any],
) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        conv = conversation(project_id, conversation_id)
        current = _read(root / "head.json", {}).get("spec_hash", "")
        if base_hash != current:
            raise SpecError(f"草稿基准已过期：当前版本 {current}")
        files = _files(root)
        meta = _read(root / "meta.json", {})
        sidecar_path = root / "conversations" / f"{conversation_id}.json"

        op_kind = str(operation.get("kind") or "")
        if op_kind == "review_scope" or (op_kind == "nl" and files and "工具" in str(operation.get("prompt"))):
            from .tool_expansion import review_expansion

            previous = conv.get("capacity_review") or {}
            text = str(operation.get("prompt") or "").strip()
            choice = ""
            if op_kind == "review_scope":
                if (previous.get("review") or {}).get("base_hash") != current:
                    raise SpecError("项目版本已更新，请重新核对扩展需求。")
                choice = str(operation.get("choice") or "")
                if choice not in {"position", "tool"}:
                    raise SpecError("请选择扩展范围。")
                text = previous["understood_summary"]
            review = review_expansion(Workspace.from_files(files), text, current, choice)
            if review:
                detail = _read(sidecar_path, {})
                detail.pop("pending_plan", None)
                detail.pop("pending_intent", None)
                detail["capacity_review"] = review
                _write(sidecar_path, detail)
                answer = {"position": "只增加存放位置", "tool": "同时新增工具"}.get(choice, text)
                _append_message(project_id, conversation_id, "user", answer)
                _append_message(project_id, conversation_id, "assistant", review["questions"][0], extra=review)
                return review
            if op_kind == "review_scope":
                raise SpecError("找不到原核对条件，请重新提交需求。")

        if op_kind == "close_review":
            detail = _read(sidecar_path, {})
            detail.pop("capacity_review", None)
            _write(sidecar_path, detail)
            return {"kind": "cancelled", "message": "核对记录已保留在当前对话中，工程未改动。"}

        if op_kind == "cancel_plan":
            detail = _read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
            detail.pop("pending_plan", None)
            detail.pop("pending_intent", None)
            _write(sidecar_path, detail)
            _append_message(project_id, conversation_id, "assistant", "已取消待确认的修改计划，请补充或重新描述需求。")
            return {"kind": "cancelled", "message": "已取消待确认的修改计划。"}

        if op_kind == "confirm_plan":
            pending_plan = conv.get("pending_plan")
            if not isinstance(pending_plan, dict) or not pending_plan.get("operations"):
                raise SpecError("当前对话没有待确认的变更计划或计划已失效")
            plan_id = str(operation.get("plan_id") or "")
            if plan_id and plan_id != str(pending_plan.get("plan_id") or ""):
                raise SpecError("待确认计划编号不匹配，请重新发起修改")
            detail = _read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
            detail.pop("pending_plan", None)
            detail.pop("pending_intent", None)
            _write(sidecar_path, detail)
            ops = list(pending_plan["operations"])
            resolved = {
                "status": "resolved",
                "operation": (
                    ops[0]
                    if len(ops) == 1
                    else {"kind": "batch", "operations": ops, "prompt": str(pending_plan.get("prompt") or "")}
                ),
                "llm_status": blueprint_nl.llm_status(),
            }
        else:
            ws_obj: Workspace | None = None
            if files:
                with tempfile.TemporaryDirectory(prefix="af-propose-ws-") as scratch:
                    ws_obj = Workspace(station_workspace._snapshot(files, Path(scratch)))

            resolved = blueprint_nl.resolve_nl_intent(
                ws_obj,
                files,
                meta.get("name", ""),
                operation,
                scope=conv.get("scope", "project"),
                history=list(conv.get("messages") or [])[-8:],
                pending_intent=conv.get("pending_intent"),
            )

        if resolved["status"] == "llm_required":
            return {
                "kind": "llm_required",
                "message": resolved["message"],
                "llm_status": resolved.get("llm_status"),
            }

        if resolved["status"] == "confirm_plan":
            prompt_text = str(operation.get("prompt") or operation.get("kind") or "请求")
            plan_id = uuid.uuid4().hex[:12]
            plan_record = {
                "plan_id": plan_id,
                "base_hash": base_hash,
                "prompt": prompt_text,
                "understood_summary": resolved["understood_summary"],
                "operations": resolved["operations"],
                "impact_level": resolved.get("impact_level", "high"),
                "impact_reasons": resolved.get("impact_reasons", []),
                "affected_stations": resolved.get("affected_stations", []),
                "message": resolved["message"],
            }
            detail = _read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
            detail["pending_plan"] = plan_record
            detail.pop("pending_intent", None)
            _write(sidecar_path, detail)
            _append_message(project_id, conversation_id, "user", prompt_text)
            _append_message(
                project_id,
                conversation_id,
                "assistant",
                f"【待确认执行计划】{resolved['understood_summary']}（{resolved['message']}）",
                extra={"kind": "confirm_plan", **plan_record, "llm_status": resolved.get("llm_status")},
            )
            return {"kind": "confirm_plan", **plan_record, "llm_status": resolved.get("llm_status")}

        if resolved["status"] == "clarify":
            prompt_text = str(operation.get("prompt") or operation.get("kind") or "请求")
            if resolved.get("pending_intent") is not None:
                detail = _read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
                detail["pending_intent"] = resolved["pending_intent"]
                _write(sidecar_path, detail)
            clarify_payload = {
                "kind": "clarify",
                "message": resolved["message"],
                "understood_summary": resolved.get("understood_summary", ""),
                "questions": resolved.get("questions", []),
                "ambiguities": resolved.get("ambiguities", []),
                "missing_slots": resolved.get("missing_slots", []),
                "unmapped_clauses": resolved.get("unmapped_clauses", []),
                "candidates": resolved.get("candidates", []),
                "unresolved": resolved.get("unresolved", []),
                "llm_status": resolved.get("llm_status"),
            }
            _append_message(project_id, conversation_id, "user", prompt_text)
            _append_message(
                project_id,
                conversation_id,
                "assistant",
                resolved["message"],
                extra={
                    "kind": "clarify",
                    "understood_summary": clarify_payload["understood_summary"],
                    "questions": clarify_payload["questions"],
                    "unmapped_clauses": clarify_payload["unmapped_clauses"],
                    "candidates": clarify_payload["candidates"],
                    "unresolved": clarify_payload["unresolved"],
                    "llm_status": clarify_payload["llm_status"],
                },
            )
            return clarify_payload

        # 已进入确定提案阶段：清空挂起的澄清/待确认状态
        detail_clear = _read(sidecar_path, {"scope": conv.get("scope", "project"), "status": "open", "drafts": []})
        if "pending_plan" in detail_clear or "pending_intent" in detail_clear:
            detail_clear.pop("pending_plan", None)
            detail_clear.pop("pending_intent", None)
            _write(sidecar_path, detail_clear)

        effective_op = resolved["operation"]
        candidate = _candidate(project_id, files, effective_op)
        preview = _preview(candidate)
        if preview is None:
            raise SpecError("候选规格为空")
        graph_diff = _compute_graph_diff(files, candidate, preview)
        proposal_id = uuid.uuid4().hex
        record = {
            "proposal_id": proposal_id,
            "project_id": project_id,
            "conversation_id": conversation_id,
            "base_hash": base_hash,
            "candidate_hash": preview["spec_hash"],
            "operation": effective_op,
            "files": candidate,
            "diff": _diff(files, candidate),
            "graph_diff": graph_diff,
            "partial": resolved["status"] == "partial",
            "unresolved": resolved.get("unresolved", []),
            "llm_status": resolved.get("llm_status"),
            "created_at": station_workspace._now(),
            "state": "draft",
        }
        _write(root / "proposals" / f"{proposal_id}.json", record)
        sidecar = root / "conversations" / f"{conversation_id}.json"
        detail = _read(sidecar, {"scope": "project", "status": "open", "drafts": []})
        detail.setdefault("drafts", []).append(proposal_id)
        _write(sidecar, detail)
        _append_message(
            project_id,
            conversation_id,
            "user",
            str(operation.get("prompt", effective_op.get("kind", "step"))),
        )
        _append_message(
            project_id,
            conversation_id,
            "assistant",
            "部分确定变更已生成草案，尚有未决项待确认" if record["partial"] else "候选变更已生成，等待审查应用",
            proposal_id,
            extra={
                "kind": "proposal",
                "graph_diff": graph_diff,
                **({"unresolved": record["unresolved"]} if record["unresolved"] else {}),
            },
        )
        return {**record, "preview": preview}


def proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    root = _root(project_id)
    if not _ID.fullmatch(proposal_id):
        raise SpecError("提案不存在")
    record = _read(root / "proposals" / f"{proposal_id}.json")
    if not record or record.get("conversation_id") != conversation_id or record.get("project_id") != project_id:
        raise SpecError("提案不属于该项目或对话")
    return record


def proposals(project_id: str, conversation_id: str) -> list[dict[str, Any]]:
    root = _root(project_id)
    conversation(project_id, conversation_id)
    items: list[dict[str, Any]] = []
    for path in (root / "proposals").glob("*.json"):
        rec = _read(path)
        if rec and rec.get("conversation_id") == conversation_id and rec.get("project_id") == project_id:
            items.append({k: v for k, v in rec.items() if k != "files"})
    items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return items


def discard_proposal(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        record = proposal(project_id, conversation_id, proposal_id)
        if record["state"] == "applied":
            raise SpecError("已应用的提案不能关闭或丢弃")
        record["state"] = "discarded"
        record["discarded_at"] = station_workspace._now()
        _write(root / "proposals" / f"{proposal_id}.json", record)
        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        sidecar = _read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        sidecar["drafts"] = [pid for pid in (sidecar.get("drafts") or []) if pid != proposal_id]
        _write(sidecar_path, sidecar)
        return {"proposal_id": proposal_id, "state": "discarded"}


def _compute_conflict_details(
    base_files: dict[str, str],
    current_files: dict[str, str],
    proposal_files: dict[str, str],
) -> list[dict[str, Any]]:
    """Identify field/step/link-level overlaps and differences between current and proposal."""
    b_cell, b_st = _parsed_cell_and_stations(base_files)
    c_cell, c_st = _parsed_cell_and_stations(current_files)
    p_cell, p_st = _parsed_cell_and_stations(proposal_files)
    details: list[dict[str, Any]] = []

    for sid in sorted(set(b_st) | set(c_st) | set(p_st)):
        bs = {s["step"]: s for s in ((b_st.get(sid) or {}).get("steps") or [])}
        cs = {s["step"]: s for s in ((c_st.get(sid) or {}).get("steps") or [])}
        ps = {s["step"]: s for s in ((p_st.get(sid) or {}).get("steps") or [])}
        for sno in sorted(set(bs) | set(cs) | set(ps)):
            b_step, c_step, p_step = bs.get(sno) or {}, cs.get(sno) or {}, ps.get(sno) or {}
            for field in sorted(set(b_step) | set(c_step) | set(p_step)):
                bv, cv, pv = b_step.get(field), c_step.get(field), p_step.get(field)
                if cv != bv and pv != bv:
                    details.append({
                        "kind": "step",
                        "station": sid,
                        "step": sno,
                        "field": field,
                        "collision": cv != pv,
                        "base_value": bv,
                        "current_value": cv,
                        "proposal_value": pv,
                    })

    bl, cl, pl = b_cell.get("links") or {}, c_cell.get("links") or {}, p_cell.get("links") or {}
    for lid in sorted(set(bl) | set(cl) | set(pl)):
        bv, cv, pv = bl.get(lid), cl.get(lid), pl.get(lid)
        if cv != bv and pv != bv:
            details.append({
                "kind": "link",
                "link_id": lid,
                "collision": cv != pv,
                "base_value": bv,
                "current_value": cv,
                "proposal_value": pv,
            })
    return details


def apply(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        record = proposal(project_id, conversation_id, proposal_id)
        current = _read(root / "head.json", {}).get("spec_hash", "")
        if record["state"] == "applied":
            return {"state": "applied", "spec_hash": record["candidate_hash"], "idempotent": True}
        if record["state"] in {"discarded", "superseded"}:
            raise SpecError("该提案已关闭或已被重算版本替代，请使用最新草案")
        if current != record["base_hash"]:
            before = version(project_id, record["base_hash"])["files"] if record["base_hash"] else {}
            current_files = _files(root)
            return {
                "state": "conflict",
                "base_hash": record["base_hash"],
                "current_hash": current,
                "current_diff": _diff(before, current_files),
                "proposal_diff": record.get("diff") or _diff(before, record["files"]),
                "conflict_details": _compute_conflict_details(before, current_files, record["files"]),
                "proposal_id": proposal_id,
            }
        preview = _preview(record["files"])
        if preview is None or preview["spec_hash"] != record["candidate_hash"]:
            raise SpecError("提案内容与预检指纹不一致")
        _version(root, record["files"], str(record["operation"].get("prompt") or "蓝图变更"), current)
        _write(root / "current.json", record["files"])
        _write(root / "head.json", {"spec_hash": record["candidate_hash"]})
        if record["operation"].get("kind")=="simple_transfer":
            from .blueprint_evidence import remember
            remember(root,record["candidate_hash"],[{"role":"user","content":record["operation"]["prompt"]}])
        meta = _read(root / "meta.json", {})
        meta["object_states"] = _build_object_states(
            record["files"], str(meta.get("source") or "blank"), meta.get("imported_objects") or [], preview
        )
        _write(root / "meta.json", meta)
        _touch_project_store(project_id)
        record["state"] = "applied"
        record["applied_at"] = station_workspace._now()
        _write(root / "proposals" / f"{proposal_id}.json", record)
        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        sidecar = _read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        sidecar["drafts"] = [pid for pid in (sidecar.get("drafts") or []) if pid != proposal_id]
        _write(sidecar_path, sidecar)
        _append_message(
            project_id,
            conversation_id,
            "assistant",
            f"已应用到版本 {record['candidate_hash'][:12]}",
            proposal_id,
        )
        return {"state": "applied", "spec_hash": record["candidate_hash"], "idempotent": False}


def _three_way_import_merge(
    base_files: dict[str, str],
    current_files: dict[str, str],
    proposal_files: dict[str, str],
) -> dict[str, str]:
    merged = dict(current_files)
    for fname in sorted(set(base_files) | set(current_files) | set(proposal_files)):
        b = base_files.get(fname)
        c = current_files.get(fname)
        p = proposal_files.get(fname)
        if p == b:
            continue
        if c == b:
            if p is None:
                merged.pop(fname, None)
            else:
                merged[fname] = p
        elif c != p and p is not None:
            merged[fname] = p
    return merged


def rebase(project_id: str, conversation_id: str, proposal_id: str) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        old = proposal(project_id, conversation_id, proposal_id)
        if old["state"] == "applied":
            raise SpecError("已应用的提案不能重算")
        if old["state"] in {"discarded", "superseded"}:
            raise SpecError("该提案已关闭或已被替代")
        base_hash = old["base_hash"]
        base_files = version(project_id, base_hash)["files"] if base_hash else {}
        current = read_project(project_id)
        current_hash = current["spec_hash"]
        current_files = current["files"]

        collisions = _compute_conflict_details(base_files, current_files, old["files"])
        op = old["operation"]
        if op.get("kind") == "import_files":
            candidate = _three_way_import_merge(base_files, current_files, op["files"])
            rebased_op = {**op, "files": candidate}
        else:
            rebased_op = op
            candidate = _candidate(project_id, current_files, rebased_op)

        preview = _preview(candidate)
        if preview is None:
            raise SpecError("重算后的候选规格为空")

        new_diff = _diff(current_files, candidate)
        graph_diff = _compute_graph_diff(current_files, candidate, preview)
        new_proposal_id = uuid.uuid4().hex
        rebased_from = {
            "proposal_id": proposal_id,
            "base_hash": base_hash,
            "current_hash": current_hash,
            "previous_diff": old.get("diff", ""),
            "new_diff": new_diff,
            "collisions": collisions,
        }
        new_record = {
            "proposal_id": new_proposal_id,
            "project_id": project_id,
            "conversation_id": conversation_id,
            "base_hash": current_hash,
            "candidate_hash": preview["spec_hash"],
            "operation": rebased_op,
            "files": candidate,
            "diff": new_diff,
            "graph_diff": graph_diff,
            "rebased_from": rebased_from,
            "created_at": station_workspace._now(),
            "state": "draft",
        }
        _write(root / "proposals" / f"{new_proposal_id}.json", new_record)
        old["state"] = "superseded"
        old["superseded_by"] = new_proposal_id
        _write(root / "proposals" / f"{proposal_id}.json", old)

        sidecar_path = root / "conversations" / f"{conversation_id}.json"
        detail = _read(sidecar_path, {"scope": "project", "status": "open", "drafts": []})
        detail["drafts"] = [pid for pid in (detail.get("drafts") or []) if pid != proposal_id] + [new_proposal_id]
        _write(sidecar_path, detail)
        _append_message(
            project_id,
            conversation_id,
            "assistant",
            f"已基于最新版本 {current_hash[:12]} 重算草案，请核对差异后确认应用",
            new_proposal_id,
            extra={"kind": "proposal", "graph_diff": graph_diff, "rebased_from": rebased_from},
        )
        return {**new_record, "preview": preview}


def _persist_replay(root: Path, record: dict[str, Any]) -> dict[str, Any]:
    replay_id = uuid.uuid4().hex
    saved = {
        "replay_id": replay_id,
        "created_at": station_workspace._now(),
        **record,
    }
    _write(root / "replays" / f"{replay_id}.json", saved)
    summary = _replay_summary(saved)
    if summary:
        _write(root / "replay-index" / f"{replay_id}.json", summary)
    return saved


def _replay_summary(row: dict) -> dict | None:
    """Only whole-cell traces of a saved version can be selected as evidence."""
    if row.get("station") or row.get("proposal_id"):
        return None
    result = row.get("base") if row.get("kind") == "compare" else row
    if not result or result.get("schema") != "af-cell-replay/1" or not result.get("trace"):
        return None
    trace = result["trace"]
    last = trace[-1]["stations"]
    return {
        "replay_id": row["replay_id"],
        "spec_hash": result["spec_hash"],
        "created_at": row["created_at"],
        "name": row.get("scenario_name") or "",
        "hash": row.get("scenario_sha256", ""),
        "length": len(trace),
        "sampled": any("observations" in state for state in last.values()),
        "end": {sid: s["step"] for sid, s in last.items() if s.get("state") != "idle"},
    }


def analysis_history(project_id: str, spec_hash: str) -> list[dict]:
    version(project_id, spec_hash)
    root = _root(project_id)
    summaries = []
    for path in (root / "replays").glob("*.json"):
        if not re.fullmatch("[0-9a-f]{32}", path.stem):
            continue
        summary = _read(root / "replay-index" / path.name)
        if summary is None:
            summary = _replay_summary(_read(path))
        if summary and summary["spec_hash"] == spec_hash:
            summaries.append(summary)
    return sorted(summaries, key=lambda s: s["created_at"], reverse=True)


def analysis_trace(project_id: str, spec_hash: str, replay_id: str) -> dict:
    version(project_id, spec_hash)
    if not re.fullmatch("[0-9a-f]{32}", replay_id):
        raise SpecError("回放编号无效")
    row = _read(_root(project_id) / "replays" / (replay_id + ".json"), {})
    summary = _replay_summary(row)
    if (
        not summary
        or row.get("project_id") != project_id
        or summary["spec_hash"] != spec_hash
        or summary["replay_id"] != replay_id
    ):
        raise SpecError("没有此版本的完整工站回放")
    result = row["base"] if row.get("kind") == "compare" else row
    return {**result, "project_id": project_id, "summary": summary}


def replay(
    project_id: str,
    scans: list[dict[str, Any]],
    station: str = "",
    conversation_id: str = "",
    proposal_id: str = "",
    scenario_name: str = "",
) -> dict[str, Any]:
    root = _root(project_id)
    prop = proposal(project_id, conversation_id, proposal_id) if proposal_id else None
    replay_version = prop.get("base_hash") if prop else _read(root / "head.json", {}).get("spec_hash", "")
    saved = version(project_id, replay_version) if replay_version else {}
    pins = saved.get("method_lock")
    if pins is not None:
        library.resolve(root, pins)
    files = prop["files"] if prop else saved.get("files")
    if not files:
        raise SpecError("项目尚无可执行工站规格")
    with tempfile.TemporaryDirectory(prefix="af-cell-replay-") as scratch:
        ws = Workspace(station_workspace._snapshot(files, Path(scratch)))
        result = replay_scenario(ws, station, scans) if station else replay_cell(ws, scans)
    payload = {
        **result,
        "kind": "single",
        "method_lock": pins,
        "project_id": project_id,
        "proposal_id": proposal_id,
        "scenario_name": scenario_name or ("单站回放" if station else "整机协同回放"),
        "scenario_sha256": hashlib.sha256(json.dumps(scans, sort_keys=True).encode()).hexdigest(),
    }
    return _persist_replay(root, payload)


def _fallback_compare_replays(base_res: dict[str, Any], cand_res: dict[str, Any], station: str = "") -> dict[str, Any]:
    base_trace = base_res.get("trace") or []
    cand_trace = cand_res.get("trace") or []
    divergent_scans: list[int] = []
    first_divergence: dict[str, Any] | None = None

    for idx, (b_scan, c_scan) in enumerate(zip(base_trace, cand_trace), 1):
        if station:
            diffs = []
            for key in ("step", "state", "alarm", "actions", "ports"):
                if b_scan.get(key) != c_scan.get(key):
                    diffs.append({"field": key, "base": b_scan.get(key), "candidate": c_scan.get(key)})
            if diffs:
                divergent_scans.append(idx)
                if first_divergence is None:
                    first_divergence = {
                        "scan": idx,
                        "station": station,
                        "base_step": b_scan.get("step"),
                        "candidate_step": c_scan.get("step"),
                        "base_state": b_scan.get("state"),
                        "candidate_state": c_scan.get("state"),
                        "condition": c_scan.get("condition") or b_scan.get("condition"),
                        "differences": diffs,
                    }
        else:
            b_stations = b_scan.get("stations") or {}
            c_stations = c_scan.get("stations") or {}
            station_diffs: list[dict[str, Any]] = []
            for sid in sorted(set(b_stations) | set(c_stations)):
                bs, cs = b_stations.get(sid) or {}, c_stations.get(sid) or {}
                if bs.get("step") != cs.get("step") or bs.get("alarm") != cs.get("alarm") or bs.get("ports") != cs.get("ports"):
                    station_diffs.append({
                        "station": sid,
                        "base_step": bs.get("step"),
                        "candidate_step": cs.get("step"),
                        "base_alarm": bs.get("alarm"),
                        "candidate_alarm": cs.get("alarm"),
                        "condition": cs.get("condition") or bs.get("condition"),
                    })
            if station_diffs or b_scan.get("links") != c_scan.get("links"):
                divergent_scans.append(idx)
                if first_divergence is None:
                    head = station_diffs[0] if station_diffs else {}
                    first_divergence = {
                        "scan": idx,
                        "station": head.get("station", ""),
                        "base_step": head.get("base_step"),
                        "candidate_step": head.get("candidate_step"),
                        "differences": station_diffs,
                        "links_differ": b_scan.get("links") != c_scan.get("links"),
                    }

    if len(base_trace) != len(cand_trace) and first_divergence is None:
        first_divergence = {"scan": min(len(base_trace), len(cand_trace)) + 1, "length_mismatch": True}

    summary = (
        f"第 {first_divergence['scan']} 个扫描周期首次出现行为差异"
        if first_divergence
        else "基础版本与候选版本回放轨迹完全一致"
    )
    return {
        "divergent": bool(first_divergence),
        "divergent_scan_count": len(divergent_scans),
        "divergent_scans": divergent_scans[:100],
        "first_divergence": first_divergence,
        "summary": summary,
    }


def replay_compare(
    project_id: str,
    scans: list[dict[str, Any]],
    station: str = "",
    conversation_id: str = "",
    proposal_id: str = "",
    base_hash: str = "",
    candidate_hash: str = "",
    scenario_name: str = "",
) -> dict[str, Any]:
    root = _root(project_id)
    prop = proposal(project_id, conversation_id, proposal_id) if proposal_id else None
    if base_hash:
        base_files = version(project_id, base_hash)["files"]
    elif prop and prop.get("base_hash"):
        base_files = version(project_id, prop["base_hash"])["files"]
    else:
        base_files = _files(root)

    if prop:
        cand_files = prop["files"]
    elif candidate_hash:
        cand_files = version(project_id, candidate_hash)["files"]
    else:
        cand_files = _files(root)

    if not base_files or not cand_files:
        raise SpecError("项目尚无可执行工站规格")

    pins_by_side = {}
    for side, snapshot in (("base", base_files), ("candidate", cand_files)):
        digest = Workspace.from_files(snapshot).spec_hash()
        if side == "candidate" and prop:
            digest = prop["base_hash"]
        pins = version(project_id, digest).get("method_lock") if digest else None
        if pins is not None:
            library.resolve(root, pins)
        pins_by_side[side] = pins

    with tempfile.TemporaryDirectory(prefix="af-cmp-base-") as bdir, tempfile.TemporaryDirectory(prefix="af-cmp-cand-") as cdir:
        base_ws = Workspace(station_workspace._snapshot(base_files, Path(bdir)))
        cand_ws = Workspace(station_workspace._snapshot(cand_files, Path(cdir)))
        base_res = replay_scenario(base_ws, station, scans) if station else replay_cell(base_ws, scans)
        cand_res = replay_scenario(cand_ws, station, scans) if station else replay_cell(cand_ws, scans)

    cmp_fn = getattr(replay_mod, "compare_replays", None)
    if callable(cmp_fn):
        try:
            sig = inspect.signature(cmp_fn)
            raw_cmp = (
                cmp_fn(base_res, cand_res)
                if len(sig.parameters) == 2
                else cmp_fn(base_res, cand_res, station=station)
            )
            diffs = raw_cmp.get("diffs") or []
            first_scan = int(raw_cmp.get("first_diff_scan") or 0)
            first_item = diffs[0] if diffs else None
            first_div = None
            if first_scan > 0 and first_item:
                b_trace = base_res.get("trace") or []
                c_trace = cand_res.get("trace") or []
                idx = first_scan - 1
                b_entry = b_trace[idx] if idx < len(b_trace) else {}
                c_entry = c_trace[idx] if idx < len(c_trace) else {}
                sid = first_item.get("station") or station
                b_st = (b_entry.get("stations") or {}).get(sid, b_entry) if "stations" in b_entry else b_entry
                c_st = (c_entry.get("stations") or {}).get(sid, c_entry) if "stations" in c_entry else c_entry
                first_div = {
                    "scan": first_scan,
                    "station": sid,
                    "field": first_item.get("field"),
                    "base_step": b_st.get("step"),
                    "candidate_step": c_st.get("step"),
                    "base_value": first_item.get("base"),
                    "candidate_value": first_item.get("candidate"),
                }
            comparison = {
                **raw_cmp,
                "divergent": bool(diffs) or first_scan > 0,
                "first_divergence": first_div,
            }
        except Exception:  # noqa: BLE001
            comparison = _fallback_compare_replays(base_res, cand_res, station)
    else:
        comparison = _fallback_compare_replays(base_res, cand_res, station)

    scenario_sha = hashlib.sha256(json.dumps(scans, sort_keys=True).encode()).hexdigest()
    saved = _persist_replay(
        root,
        {
            "kind": "compare",
            "scenario_name": scenario_name,
            "method_locks": pins_by_side,
            "project_id": project_id,
            "station": station,
            "proposal_id": proposal_id,
            "base_spec_hash": base_res.get("spec_hash", ""),
            "candidate_spec_hash": cand_res.get("spec_hash", ""),
            "scenario_sha256": scenario_sha,
            "comparison": comparison,
            "base": base_res,
            "candidate": cand_res,
        },
    )
    return {
        "replay_id": saved["replay_id"],
        "project_id": project_id,
        "proposal_id": proposal_id,
        "scenario_sha256": scenario_sha,
        "base": base_res,
        "candidate": cand_res,
        "comparison": comparison,
    }


def replays(project_id: str) -> list[dict[str, Any]]:
    root = _root(project_id)
    records = [_read(path) for path in (root / "replays").glob("*.json")]
    records = [rec for rec in records if isinstance(rec, dict)]
    records.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return records


def _native_output(project_id: str, job_id: str) -> Path:
    """原生构建的输出目录（规格快照、博途工程、归档、回执）。

    不放在任务目录 af_blueprint/jobs/<任务号> 下：TIA 限制“工程目录 + 工程名”不超过 143 个字符，而任务目录
    在本机就有 127 个字符，拼上工程名就超限，Projects.Create 直接拒绝创建。这里放在项目目录下更短的
    native/<任务号前 16 位>，删除项目时随项目目录一起清掉；job.json 仍留在任务目录。
    """
    return project_store.projects_root() / project_id / "native" / job_id[:16]


def _native(root: Path, files: dict[str, str], record: dict[str, Any]) -> None:
    from tools.build_station_v19 import build as native_build

    try:
        output = _native_output(record["project_id"], record["job_id"])
        workspace = station_workspace._snapshot(files, output)
        receipt = native_build(workspace, output, f"AF_{record['job_id'][:12]}")
        if receipt.get("ok") and (
            receipt.get("spec_hash") != record["spec_hash"] or
            receipt.get("source_sha256") != record["source_sha256"]
        ):
            raise SpecError("原生回执与送审规格或源码不一致，不能交付该归档。", code="receipt_mismatch")
        if receipt.get("ok") and receipt.get("project"):
            from .delivery_check import project_digest
            path=Path(receipt["project"]).resolve()
            if path.is_relative_to(output.resolve()) and path.is_file():
                record["project_digest"]=project_digest(path)
        record.update(
            receipt=receipt,
            state="done" if receipt.get("ok") else "failed",
            error=receipt.get("error", ""),
        )
    except Exception as exc:  # noqa: BLE001
        record.update(state="failed", error=f"{type(exc).__name__}: {exc}")
    record["finished_at"] = station_workspace._now()
    for _ in range(10):
        try:
            _write(root / "jobs" / record["job_id"] / "job.json", record)
            break
        except PermissionError:
            time.sleep(0.02)


def _map_digest(table: dict) -> str:
    return hashlib.sha256(json.dumps(table, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def saved_monitor_map(project_id: str, job_id: str) -> dict:
    record = job(project_id, job_id)
    table = _read(_root(project_id) / "jobs" / job_id / "monitor_map.json")
    if not table or record.get("state") != "done" or _map_digest(table) != record.get("monitor_map_sha256"):
        raise SpecError("此构建没有可核验的监控映射。", code="monitor_map_unavailable")
    return table


def copy_project(project_id: str, spec_hash: str) -> dict:
    with _project_lock(project_id):
        root = _root(project_id)
        snapshot = version(project_id, spec_hash)
        pins = snapshot.get("method_lock")
        if (pins is not None and pins != library.lock(root)) or any(
            p["scope"] == "project" for p in pins or []
        ):
            raise SpecError("此快照使用私有方法或历史依赖，无法按当前公共库直接复制")
        base_name = _read(root / "meta.json")["name"][:104] + " · 验证副本"
        names = {p["name"] for p in list_projects()}
        name = base_name
        suffix = 2
        while name in names:
            name = f"{base_name} {suffix}"
            suffix += 1
        if (
            snapshot.get("source_sha256")
            and _preview(snapshot["files"])["source_sha256"] != snapshot["source_sha256"]
        ):
            raise SpecError("当前驱动或生成器与快照不同，无法创建等价副本")
        return create_project(name, source="yaml", files=snapshot["files"])


def release_scope(project_id: str, spec_hash: str, *, preview=None, table=None) -> dict:
    from .runtime_debug import map_for_files

    root = _root(project_id)
    ver = version(project_id, spec_hash)
    files = ver["files"]
    preview = preview or _preview(files)
    ws = Workspace.from_files(files)
    blockers = _release_blockers(preview)
    if not ws.cell.profile.get("cpu_type_id") or ws.cell.profile.get("tia_version")!="V19":
        blockers.append("请先在逻辑蓝图中核对 V19 离线工程 CPU 型号与固件版本")
    if ver.get("source_sha256") and ver["source_sha256"] != preview["source_sha256"]:
        blockers.append("源码已变化，请重新核对驱动和生成器")
    if ver.get("method_lock") is not None:
        from .method_cases import blockers as method_blockers
        blockers.extend(method_blockers(ws,library.resolve(root, ver["method_lock"])))
    review = {
        "project_id": project_id,
        "spec_hash": spec_hash,
        "head": _read(root / "head.json", {}).get("spec_hash"),
        "source": preview["source_sha256"],
        "target": ws.cell.profile,
        "generator": preview.get("generator", "legacy"),
        "map_digest": _map_digest(table if table is not None else map_for_files(files)),
        "drivers": {k: v for k, v in preview["manifest"]["files"].items() if "/02_lib_" in k},
        "methods": ver.get("method_lock"),
        **({"coordination": preview["manifest"]["coordination"]} if ws.coordination else {}),
        "unbound": sorted(k for k, v in ws.cell.signals.items() if not v.address.strip()),
        "blockers": blockers,
    }
    return {**review, "fingerprint": _map_digest(review)}


def start_native(
    project_id: str, spec_hash: str, expected_source: str = "", *, confirmation: str = ""
) -> dict[str, Any]:
    from .runtime_debug import map_for_files

    with _project_lock(project_id):
        root = _root(project_id)
        ver = version(project_id, spec_hash)
        files = ver["files"]
        if not files:
            raise SpecError("项目尚无可执行工站规格")
        if any(item["state"] == "running" for item in jobs(project_id)):
            raise SpecError("该项目已有原生构建正在运行")
        preview_info = _preview(files)
        blockers = _release_blockers(preview_info)
        if blockers:
            raise SpecError("、".join(blockers), code="placeholder_step")
        if not preview_info or preview_info["spec_hash"] != spec_hash:
            raise SpecError("工程快照与指定版本不一致", code="snapshot_mismatch")
        for source in (expected_source, ver.get("source_sha256")):
            if source and source != preview_info["source_sha256"]:
                raise SpecError(
                    "驱动或生成源码在审查后发生变化，请重新核对版本。", code="source_mismatch"
                )
        ws_obj = Workspace.from_files(files)
        if ver.get("method_lock") is not None:
            library.resolve(root, ver["method_lock"])
        unbound_signals = sorted(
            name for name, sg in ws_obj.cell.signals.items() if not sg.address.strip()
        )
        io_status = "pending" if unbound_signals else "bound"
        current_head = _read(root / "head.json", {}).get("spec_hash", "")
        job_id = uuid.uuid4().hex
        table = map_for_files(files)
        scope = release_scope(project_id, spec_hash, preview=preview_info, table=table)
        if confirmation != scope["fingerprint"]:
            raise SpecError(
                "确认已失效，请重新核对目标、版本、依赖和待绑 IO", code="release_changed"
            )
        if scope["blockers"]:
            raise SpecError("、".join(scope["blockers"]))
        table["build"] = {
            "project_id": project_id,
            "job_id": job_id,
            "spec_hash": spec_hash,
            "source_sha256": preview_info["source_sha256"],
        }
        record = {
            "job_id": job_id,
            "project_id": project_id,
            "spec_hash": spec_hash,
            "version_label": ver.get("label", ""),
            "method_lock": ver.get("method_lock"),
            "target_profile": ws_obj.cell.profile,
            "driver_hashes": {
                path: digest
                for path, digest in preview_info["manifest"]["files"].items()
                if "/02_lib_" in path
            },
            "monitor_map_sha256": _map_digest(table),
            "review": scope,
            "source_sha256": (preview_info or {}).get("source_sha256", ""),
            "io_binding": {
                "status": io_status,
                "unbound_signals": unbound_signals,
                "unbound_count": len(unbound_signals),
            },
            "is_historical": bool(current_head and spec_hash != current_head),
            "state": "running",
            "created_at": station_workspace._now(),
            "owner_pid": os.getpid(),
        }
        _write(root / "jobs" / job_id / "monitor_map.json", table)
        _write(root / "jobs" / job_id / "job.json", record)
        _native_futures[job_id] = _pool.submit(_native, root, files, dict(record))
        return record


def _annotate_job(root: Path, record: dict[str, Any], current_head: str) -> dict[str, Any]:
    annotated = dict(record)
    spec_hash = str(annotated.get("spec_hash") or "")
    annotated["is_historical"] = bool(current_head and spec_hash != current_head)
    if not annotated.get("version_label") and re.fullmatch(r"[0-9a-f]{64}", spec_hash):
        ver = _read(root / "versions" / f"{spec_hash}.json")
        if ver:
            annotated["version_label"] = ver.get("label", "")
    receipt = annotated.get("receipt") or {}
    if not annotated.get("source_sha256") and receipt.get("source_sha256"):
        annotated["source_sha256"] = receipt["source_sha256"]
    if not annotated.get("io_binding"):
        annotated["io_binding"] = {"status": receipt.get("io_binding", "pending")}
    return annotated


def job(project_id: str, job_id: str) -> dict[str, Any]:
    root = _root(project_id)
    if not _ID.fullmatch(job_id):
        raise SpecError("构建任务不存在")
    job_file = root / "jobs" / job_id / "job.json"
    record = _read(job_file)
    if not record or record.get("project_id") != project_id:
        raise SpecError("构建任务不属于该项目")
    if record["state"] == "running":
        fut = _native_futures.get(job_id)
        if fut is not None and fut.done():
            exc = fut.exception()
            if exc is not None:
                record.update(state="failed", error=f"{type(exc).__name__}: {exc}")
                _write(job_file, record)
            else:
                record = _read(job_file, record)
        elif record.get("owner_pid") != os.getpid():
            record.update(state="failed", error="网关重启中断了任务，请重新构建")
            _write(job_file, record)
    current_head = _read(root / "head.json", {}).get("spec_hash", "")
    return _annotate_job(root, record, current_head)


def jobs(project_id: str) -> list[dict[str, Any]]:
    root = _root(project_id)
    return sorted(
        (job(project_id, path.parent.name) for path in (root / "jobs").glob("*/job.json")),
        key=lambda item: item["created_at"],
        reverse=True,
    )


def archive(project_id: str, job_id: str) -> Path:
    record = job(project_id, job_id)
    receipt = record.get("receipt") or {}
    if record["state"] != "done" or not receipt.get("ok"):
        raise SpecError("该任务尚无通过验收的归档")
    path = Path(receipt.get("archive", "")).resolve()
    # 归档在 native/<任务号前 16 位> 下；早期记录放在任务目录里，仍然认。
    owned = (_native_output(project_id, job_id).resolve(), (_root(project_id) / "jobs" / job_id).resolve())
    if not any(path.is_relative_to(folder) for folder in owned) or not path.is_file():
        raise SpecError("归档不属于该任务")
    if hashlib.sha256(path.read_bytes()).hexdigest() != receipt.get("archive_sha256"):
        raise SpecError("归档文件校验失败")
    return path


def get_io_bindings(project_id: str, *, use_llm: bool = False) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_docs, blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = blueprint_docs.get_facts(project_id)
        if not files:
            return {
                "summary": {"total": 0, "bound": 0, "pending": 0, "suggested_high": 0, "conflicts": 0},
                "rows": [],
                "available_entries": facts.get("io_entries") or [],
                "host_comm": facts.get("host_comm") or [],
                "db_blocks": facts.get("db_blocks") or [],
                "collisions": facts.get("collisions") or [],
            }
        ws = Workspace.from_files(files)
        view = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=use_llm)
        return _annotate_auto_bindings(view, _read(_root(project_id) / "meta.json", {}))


def _annotate_auto_bindings(view: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
    """给自动绑定的信号标上依据（规则匹配还是 AI 语义）；地址后来被人工改掉的不算。"""
    items = (meta.get("io_auto_binding") or {}).get("items") or {}
    for row in view.get("rows") or []:
        item = items.get(row["signal"])
        matched = bool(item) and bool(row["address"]) and row["address"] == str(item.get("address") or "").upper()
        row["auto_binding"] = dict(item) if matched else None
    return view


def auto_bind_io_to_project(
    project_id: str,
    *,
    use_llm: bool = True,
    label: str = "自动 IO 绑定",
) -> dict[str, Any]:
    """IO 表解析后自动绑定，不需要人再点推荐和采纳。

    只绑拿得准的：规则里的高置信匹配（符号名一致）和 AI 语义推荐。仍然一对一、方向和数据类型兼容，
    已经绑过的不动；剩下的留给人在第 ③ 步处理。
    """
    from gateway.app.services.plc import blueprint_docs, blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = blueprint_docs.get_facts(project_id)
        current = _read(root / "head.json", {}).get("spec_hash", "")
        meta = _read(root / "meta.json", {})
        if not files:
            return {"applied": [], "skipped": "no_spec", "spec_hash": current, "binding_view": None}
        ws = Workspace.from_files(files)
        view = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=use_llm)
        picks = [
            (row, row["suggestion"])
            for row in view["rows"]
            if row["status"] == "suggested"
            and not row["suggestion"].get("requires_review")
            and (row["suggestion"]["confidence"] == "high" or row["suggestion"].get("source") == "llm")
        ]
        if not picks:
            return {
                "applied": [],
                "skipped": "no_match",
                "spec_hash": current,
                "binding_view": _annotate_auto_bindings(view, meta),
            }
        bindings = [
            {"signal": row["signal"], "address": suggestion["address"], "tag_name": suggestion["tag_name"]}
            for row, suggestion in picks
        ]
        updated = blueprint_io_binder.apply_io_bindings(files, bindings, facts)
        new_hash, preview = _commit_project_files(project_id, root, updated, label)

        items = {
            row["signal"]: {
                "address": suggestion["address"].upper(),
                "method": "ai" if suggestion.get("source") == "llm" else "rule",
                "score": suggestion["score"],
                "reason": suggestion["reason"],
            }
            for row, suggestion in picks
        }
        _record_auto_binding(root, items, updated)
        view = blueprint_io_binder.build_io_binding_view(Workspace.from_files(updated), facts, use_llm=False)
        return {
            "applied": [
                {**items[row["signal"]], "signal": row["signal"], "tag_name": suggestion["tag_name"]}
                for row, suggestion in picks
            ],
            "skipped": "",
            "spec_hash": new_hash,
            "io_binding": preview["manifest"].get("io_binding"),
            "binding_view": _annotate_auto_bindings(view, _read(root / "meta.json", {})),
        }


def _record_auto_binding(root: Path, items: dict[str, Any], files: dict[str, str]) -> None:
    """记下自动绑定的依据（规则匹配还是 AI 语义），绑定页据此标注。

    只保留现在仍然生效的条目：地址后来被人工改掉或信号已不在的，不再算自动绑定。
    """
    signals = (yaml.safe_load(files["cell.yaml"]) or {}).get("signals") or {}
    live = {name: str(sig.get("address") or "").strip().upper() for name, sig in signals.items()}
    kept = {
        name: item
        for name, item in ((_read(root / "meta.json", {}).get("io_auto_binding") or {}).get("items") or {}).items()
        if live.get(name) and live[name] == str(item.get("address") or "").upper()
    }
    kept.update(items)
    meta = _read(root / "meta.json", {})
    meta["io_auto_binding"] = {
        "spec_hash": _read(root / "head.json", {}).get("spec_hash", ""),
        "at": station_workspace._now(),
        "items": kept,
    }
    _write(root / "meta.json", meta)


def _commit_project_files(
    project_id: str,
    root: Path,
    updated_files: dict[str, str],
    label: str,
) -> tuple[str, dict[str, Any]]:
    current = _read(root / "head.json", {}).get("spec_hash", "")
    preview = _preview(updated_files)
    if preview is None:
        raise SpecError("更新后的项目规格预检失败")
    new_hash = _version(root, updated_files, label, current)
    _write(root / "current.json", updated_files)
    _write(root / "head.json", {"spec_hash": new_hash})
    meta = _read(root / "meta.json", {})
    meta["object_states"] = _build_object_states(
        updated_files, str(meta.get("source") or "blank"), meta.get("imported_objects") or [], preview
    )
    _write(root / "meta.json", meta)
    _touch_project_store(project_id)
    return new_hash, preview


def apply_io_bindings_to_project(
    project_id: str,
    bindings: list[dict[str, Any]],
    *,
    allow_manual: bool = False,
    label: str = "应用实体 IO 绑定",
) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_docs, blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = blueprint_docs.get_facts(project_id)
        updated = blueprint_io_binder.apply_io_bindings(files, bindings, facts, allow_manual=allow_manual)
        new_hash, preview = _commit_project_files(project_id, root, updated, label)
        ws = Workspace.from_files(updated)
        view = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=False)
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "scl": preview["scl"],
            "io_binding": preview["manifest"]["io_binding"],
            "binding_view": _annotate_auto_bindings(view, _read(root / "meta.json", {})),
        }


def apply_host_comm_to_project(
    project_id: str,
    items: list[dict[str, Any]],
    *,
    label: str = "同步上位机通信表",
) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        updated = blueprint_io_binder.apply_host_comm_to_cell(files, items)
        new_hash, preview = _commit_project_files(project_id, root, updated, label)
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "scl": preview["scl"],
            "project": preview["project"],
        }


def get_intake(project_id: str) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_intake

    with _project_lock(project_id):
        root = _root(project_id)
        return {
            "session": blueprint_intake.get_intake_session(project_id, root),
            "llm_status": blueprint_nl.llm_status(),
        }


def intake_turn(
    project_id: str,
    message: str,
    *,
    selected_options: dict[str, str] | None = None,
) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_docs, blueprint_intake

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        facts = blueprint_docs.get_facts(project_id)
        return blueprint_intake.run_intake_turn(
            project_id,
            root,
            message,
            selected_options=selected_options,
            facts=facts,
            project_name=str(meta.get("name") or project_id),
        )


def reset_intake(project_id: str) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_intake

    with _project_lock(project_id):
        root = _root(project_id)
        return {
            "session": blueprint_intake.reset_intake_session(project_id, root),
            "llm_status": blueprint_nl.llm_status(),
        }


def acknowledge_assumptions(project_id: str, ids: list[str] | None = None) -> dict[str, Any]:
    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        assumptions = list(meta.get("assumptions") or [])
        target_ids = {str(i) for i in (ids or []) if str(i).strip()}
        for item in assumptions:
            if isinstance(item, dict) and (not target_ids or str(item.get("id")) in target_ids):
                item["confirmed"] = True
        meta["assumptions"] = assumptions
        _write(root / "meta.json", meta)
        return {"assumptions": assumptions}


def analyze_blueprint(
    project_id: str,
    prompt: str,
    *,
    answers: dict[str, Any] | None = None,
    use_llm: bool = True,
    require_llm: bool = False,
) -> dict[str, Any]:
    """Stage 1: Analyze NL craft prompt + uploaded project documents into preview & clarifications."""
    from gateway.app.services.plc import blueprint_docs, blueprint_synthesizer

    if require_llm and blueprint_nl.llm_settings() is None:
        return {
            "status": "llm_required",
            "message": "分析工艺需求需要接入 LLM，请先配置 DEEPSEEK_API_KEY 或 PLC_LLM_* 环境变量。",
            "llm_status": blueprint_nl.llm_status(),
        }

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        facts = blueprint_docs.get_facts(project_id)
        return blueprint_synthesizer.analyze_craft_requirements(
            prompt,
            facts=facts,
            answers=answers,
            use_llm=use_llm,
            project_name=str(meta.get("name") or project_id),
        )


def generate_blueprint(
    project_id: str,
    prompt: str,
    *,
    answers: dict[str, Any] | None = None,
    plan_override: dict[str, Any] | None = None,
    auto_bind_io: bool = True,
    auto_apply_flow_templates: bool = True,
    use_llm: bool = True,
    require_llm: bool = False,
    allow_partial_intake: bool = False,
    assumptions: list[dict[str, Any]] | None = None,
    label: str = "自然语言生成蓝图",
) -> dict[str, Any]:
    """Stage 2: Synthesize, self-heal, optionally auto-bind IO, verify AF V3.0, and commit blueprint."""
    from gateway.app.services.plc import blueprint_docs, blueprint_intake, blueprint_synthesizer, flow_template_service

    if require_llm and blueprint_nl.llm_settings() is None and plan_override is None:
        raise SpecError("生成工艺蓝图前请先配置 LLM（DEEPSEEK_API_KEY 或 PLC_LLM_*）。")

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        facts = blueprint_docs.get_facts(project_id)
        intake_session = blueprint_intake.get_intake_session(project_id, root)
        saved_plan = (intake_session.get("preview_analysis") or {}).get("plan")
        intake_warnings = list(intake_session.get("warnings") or [])
        if intake_session.get("turn_count") and not intake_session.get("ready_to_generate") and not allow_partial_intake:
            raise SpecError("工艺仍有未决条件，请先完成访谈或勾选带着待确认项生成蓝图。")
        if allow_partial_intake and not intake_session.get("ready_to_generate"):
            intake_warnings.append("本蓝图由草稿直接生成，存在待人工复核的工艺假设。")
            if not (prompt or "").strip():
                draft = intake_session.get("craft_draft") or {}
                draft_lines = []
                for st in draft.get("stations") or []:
                    draft_lines.append(f"{st.get('name')} ×{st.get('count', 1)}")
                for fl in draft.get("flows") or []:
                    labels = [str(s.get("label") or "") for s in (fl.get("steps") or []) if s.get("label")]
                    if labels:
                        draft_lines.append(f"{fl.get('title', '流程')}: {' -> '.join(labels)}")
                prompt = "\n".join(draft_lines) or str(intake_session.get("combined_prompt") or "")
        if (intake_session.get("spec") or {}).get("workflow") and not allow_partial_intake:
            if not saved_plan or not saved_plan.get("routes") or (plan_override and plan_override != saved_plan):
                raise SpecError("工序预览已变化，请刷新后重新核对。")
            refreshed = blueprint_intake._build_preview_analysis(
                intake_session["spec"], intake_session["combined_prompt"], facts, meta["name"],
                blueprint_synthesizer.default_registry_text(),
            )
            if refreshed != intake_session.get("preview_analysis"):
                raise SpecError("点表或工序在预览后有变化，请重新分析。")
        effective_plan = plan_override or saved_plan
        current_cell = yaml.safe_load(_files(root).get("cell.yaml", "")) or {}
        if current_cell.get("coordination") and not (effective_plan or {}).get("coordination"):
            raise SpecError("当前项目有互锁规则，重新生成前请在工艺中核对并保留这些规则")
        from .coordination import requested
        if (
            not allow_partial_intake
            and (
                (intake_session.get("spec") or {}).get("coordination")
                or requested(prompt or intake_session.get("combined_prompt", ""))
                or (effective_plan or {}).get("coordination")
            )
        ):
            if not plan_override or not plan_override.get("coordination") or plan_override != saved_plan:
                raise SpecError("请先核对资源预览并提交完整的已确认规划")
            if not intake_session["spec"].get("workflow"):
                current = blueprint_intake._build_preview_analysis(
                    intake_session["spec"], intake_session["combined_prompt"], facts, meta["name"],
                    blueprint_synthesizer.default_registry_text(),
                )
                if current != intake_session.get("preview_analysis"):
                    raise SpecError("资源、步骤或释放反馈已变化，请重新分析。")
        effective_assumptions = assumptions if assumptions is not None else (intake_session.get("assumptions") or [])
        res = blueprint_synthesizer.synthesize_blueprint(
            str(meta.get("name") or project_id),
            prompt or str(intake_session.get("combined_prompt") or ""),
            facts=facts,
            answers=answers,
            plan_override=effective_plan,
            auto_bind_io=auto_bind_io,
            use_llm=use_llm,
        )
        applied_flow_templates: list[dict[str, Any]] = []
        if auto_apply_flow_templates:
            res_files, applied_flow_templates = flow_template_service.auto_apply_recommended_flow_templates(
                res["files"],
                str(meta.get("name") or project_id),
                prompt or str(intake_session.get("combined_prompt") or ""),
            )
            if applied_flow_templates:
                res["files"] = res_files
        new_hash, preview = _commit_project_files(project_id, root, res["files"], label)
        from .blueprint_evidence import remember
        remember(root,new_hash,intake_session.get("source_turns") or intake_session.get("messages") or [{"role":"user","content":prompt or ""}])
        if effective_assumptions:
            meta_curr = _read(root / "meta.json", {})
            meta_curr["assumptions"] = effective_assumptions
            _write(root / "meta.json", meta_curr)
        auto_bound: list[dict[str, Any]] = [dict(item) for item in res["auto_bound_io"]]
        if auto_bound:
            # 生成时按符号名绑过的那一轮同样记下依据，绑定页才标得出「符号名匹配」
            _record_auto_binding(
                root,
                {
                    item["signal"]: {
                        "address": str(item["address"]).upper(),
                        "method": item.get("method") or "rule",
                        "score": item.get("score"),
                        "reason": item.get("reason") or "",
                    }
                    for item in auto_bound
                },
                res["files"],
            )
        auto_binding: dict[str, Any] | None = None
        if auto_bind_io:
            # 生成时已经按规则绑过一轮；剩下的再让 AI 语义补一轮，同样只绑拿得准的
            auto_binding = auto_bind_io_to_project(project_id, use_llm=use_llm, label="AI 自动 IO 绑定")
            if auto_binding["applied"]:
                auto_bound += [dict(item) for item in auto_binding["applied"]]
                new_hash = auto_binding["spec_hash"]
                preview = _preview(_files(root)) or preview
        meta_after = _read(root / "meta.json", {})
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "scl": preview["scl"],
            "project": preview["project"],
            "object_states": meta_after.get("object_states") or {},
            "io_binding": preview["manifest"].get("io_binding") or {},
            "binding_view": auto_binding["binding_view"] if auto_binding else None,
            "analysis": res["analysis"],
            "assumptions": meta_after.get("assumptions") or [],
            "repair_rounds": res["repair_rounds"],
            "repair_log": res["repair_log"],
            "fallback_used": res["fallback_used"],
            "auto_bound_io": auto_bound,
            "auto_binding": auto_binding,
            "applied_flow_templates": applied_flow_templates,
            "compiled_summary": res["compiled_summary"],
            "intake_warnings": intake_warnings,
        }


def update_intake_draft(project_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """Direct zero-LLM update to the project's CraftSpec whiteboard."""
    from gateway.app.services.plc import blueprint_intake

    with _project_lock(project_id):
        root = _root(project_id)
        session = blueprint_intake.update_craft_draft(project_id, root, patch)
        return {"session": session, "craft_draft": session["craft_draft"]}


def suggest_intake_nodes(
    project_id: str,
    instruction: str,
    *,
    prev_label: str = "",
    next_label: str = "",
) -> dict[str, Any]:
    """Generate preview-only structured flow nodes for a specific gap (never mutates draft)."""
    from gateway.app.services.plc import craft_draft
    from gateway.app.services.plc.llm_explain import chat_completion_raw, llm_settings

    _root(project_id)  # Ensure project exists
    return craft_draft.suggest_nodes_from_text(
        instruction,
        prev_label=prev_label,
        next_label=next_label,
        settings=llm_settings(),
        chat_fn=chat_completion_raw,
    )


def commit_craft_draft(project_id: str, label: str = "白板确定生成蓝图") -> dict[str, Any]:
    """Deterministically compile the saved CraftSpec whiteboard straight into AF V3.0 blueprint."""
    from gateway.app.services.plc import blueprint_intake, blueprint_synthesizer, craft_draft

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        session = blueprint_intake.get_intake_session(project_id, root)
        draft = session.get("craft_draft") or {}
        registry_text = blueprint_synthesizer.default_registry_text()
        try:
            files = craft_draft.compile_draft_to_workspace_files(
                str(meta.get("name") or project_id),
                draft,
                registry_text,
            )
        except ValueError as exc:
            raise SpecError(str(exc), code="draft_incomplete") from exc
        new_hash, preview = _commit_project_files(project_id, root, files, label)
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "project": preview["project"],
            "files": files,
        }


def export_codesys_l1(project_id: str) -> dict[str, Any]:
    """Compile the saved blueprint into a standard CODESYS V3.5 L1 delivery summary."""
    from plc_engine.af.station.spec import Workspace
    from plc_engine.targets import codesys

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        if not files or not files.get("cell.yaml"):
            raise SpecError("请先生成或导入蓝图后再导出 CODESYS V3.5 工程。")
        ws = Workspace.from_files(files)
        bundle = codesys.compile_workspace(ws)
        return {
            "manifest": bundle["manifest"],
            "lint_report": bundle["lint_report"],
            "alarm_count": len(bundle["alarms"]),
            "file_count": len(bundle["files"]),
            "files": sorted(bundle["files"].keys()),
        }


def build_codesys_zip(project_id: str) -> tuple[str, bytes]:
    """Pack the deterministic CODESYS V3.5 L1 bundle as an in-memory ZIP archive."""
    import io
    import zipfile

    from plc_engine.af.station.spec import Workspace
    from plc_engine.targets import codesys

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        files = _files(root)
        if not files or not files.get("cell.yaml"):
            raise SpecError("请先生成或导入蓝图后再导出 CODESYS V3.5 工程。")
        ws = Workspace.from_files(files)
        bundle = codesys.compile_workspace(ws)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_path, content in sorted(bundle["files"].items()):
                zf.writestr(rel_path, content.encode("utf-8"))
        safe_name = re.sub(r"[^A-Za-z0-9_-]+", "_", str(meta.get("name") or project_id)).strip("_") or project_id
        return f"openControl_CODESYS_V35_L1_{safe_name}.zip", buf.getvalue()
