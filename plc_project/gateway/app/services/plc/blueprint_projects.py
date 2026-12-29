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

from gateway.app.services.plc import (
    blueprint_nl,
    project_store,
    station_workspace,
)
from gateway.app.services.plc.file_lock import CrossProcessLock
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


def _project_lock(project_id: str) -> CrossProcessLock:
    safe_id = (
        project_id
        if _ID.fullmatch(project_id or "")
        else hashlib.sha256((project_id or "").encode("utf-8")).hexdigest()[:32]
    )
    lock_path = project_store._base_dir() / ".locks" / f"project_{safe_id}.lock"
    return CrossProcessLock(lock_path)


def _root(project_id: str) -> Path:
    if not _ID.fullmatch(project_id):
        raise SpecError("项目身份无效", code="missing_project")
    root = project_store.projects_root() / project_id / "af_blueprint"
    if not (root / "meta.json").is_file():
        raise SpecError("项目不存在或没有蓝图工作区", code="missing_project")
    return root


def _read(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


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


def _canvas_blocks_map(project_id: str) -> dict[str, Any]:
    proj = project_store.get_project(project_id)
    blocks = ((proj or {}).get("canvas") or {}).get("blocks")
    return blocks if isinstance(blocks, dict) else {}


def _build_object_states(
    files: dict[str, str],
    source: str,
    imported_objects: list[str],
    preview_data: dict[str, Any] | None = None,
    blocks_meta: dict[str, Any] | None = None,
    converted_objects: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    states: list[dict[str, Any]] = []
    restored_names: set[str] = set()
    converted_map = converted_objects or {}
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
        converted_sid = converted_map.get(obj)
        is_converted = bool(converted_sid and converted_sid in restored_names)
        entry: dict[str, Any] = {
            "id": obj,
            "name": obj,
            "kind": kind,
            "restored": is_converted,
            "editable": is_converted,
            "convertible": kind.upper() in {"FB", "FC", "OB", "XML", "BLOCK"},
            "reason": (
                f"已物化为可编辑 AF 工站骨架 {converted_sid}"
                if is_converted
                else "导入的 TIA 对象尚未还原为可执行 AF 规格，待人工确认"
            ),
        }
        if converted_sid:
            entry["station"] = converted_sid
        if meta.get("source_file"):
            entry["source_file"] = str(meta["source_file"])
        if meta.get("language"):
            entry["language"] = str(meta["language"])
        if meta.get("interface_summary") is not None:
            entry["interface_summary"] = meta["interface_summary"]
        elif meta.get("interface") is not None:
            entry["interface_summary"] = meta["interface"]
        if meta.get("network_summary") is not None:
            entry["network_summary"] = meta["network_summary"]
        elif meta.get("networks") is not None or meta.get("network_count") is not None:
            nets = meta.get("networks") or []
            entry["network_summary"] = {
                "count": int(meta.get("network_count") or len(nets)),
                "titles": [str(n.get("title") or "") for n in nets if isinstance(n, dict) and n.get("title")],
            }
        states.append(entry)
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


def list_trashed_projects() -> list[dict[str, Any]]:
    """List deleted projects sitting in `trash/projects/` so the UI can restore them."""
    trash_projects = project_store.trash_root() / "projects"
    if not trash_projects.is_dir():
        return []
    by_pid: dict[str, tuple[str, dict[str, Any]]] = {}
    for entry in sorted(trash_projects.iterdir(), key=lambda p: p.name, reverse=True):
        if not entry.is_dir():
            continue
        m = project_store._TRASH_NAME_RE.fullmatch(entry.name)
        if not m:
            continue
        pid = m.group(1)
        if not _ID.fullmatch(pid) or pid in by_pid:
            continue
        if project_store.get_project(pid) is not None:
            continue
        proj_meta = _read(entry / "meta.json", {}) or {}
        bp_meta = _read(entry / "af_blueprint" / "meta.json", {}) or {}
        if not proj_meta and not bp_meta:
            continue
        bp_head = _read(entry / "af_blueprint" / "head.json", {}) or {}
        stamp = entry.name.split("-", 1)[0]
        by_pid[pid] = (
            entry.name,
            {
                **proj_meta,
                **bp_meta,
                "id": pid,
                "project_id": pid,
                "name": bp_meta.get("name") or proj_meta.get("name") or pid,
                "spec_hash": bp_head.get("spec_hash", ""),
                "deleted_at": stamp,
                "trash_entry": entry.name,
            },
        )
    return [payload for _, payload in sorted(by_pid.values(), key=lambda item: item[0], reverse=True)]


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


def _xml_local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _extract_tia_block_details(blk: Any) -> dict[str, Any]:
    """Extract language, interface sections/members, and network titles from TIA XML block element."""
    language = ""
    interface: dict[str, list[dict[str, str]]] = {}
    networks: list[dict[str, str]] = []
    for child in blk.iter():
        lname = _xml_local_tag(child.tag)
        if lname == "ProgrammingLanguage" and not language and (child.text or "").strip():
            language = child.text.strip()
        elif lname == "Section":
            sec_name = str(child.attrib.get("Name") or "Static")
            members = interface.setdefault(sec_name, [])
            for sub in child:
                if _xml_local_tag(sub.tag) == "Member":
                    mname = str(sub.attrib.get("Name") or "").strip()
                    mtype = str(sub.attrib.get("Datatype") or "Bool").strip()
                    if mname:
                        members.append({"name": mname, "data_type": mtype})
        elif lname == "SW.Blocks.CompileUnit":
            net_lang = ""
            net_title = ""
            for sub in child.iter():
                sname = _xml_local_tag(sub.tag)
                if sname == "ProgrammingLanguage" and not net_lang and (sub.text or "").strip():
                    net_lang = sub.text.strip()
                elif sname == "MultilingualText" and sub.attrib.get("CompositionName") == "Title":
                    for t_el in sub.iter():
                        if _xml_local_tag(t_el.tag) == "Text" and (t_el.text or "").strip():
                            net_title = t_el.text.strip()
                            break
            networks.append({"title": net_title or f"Network {len(networks) + 1}", "language": net_lang or language})
    return {
        "language": language,
        "interface": interface,
        "interface_summary": {
            "sections": {k: len(v) for k, v in interface.items()},
            "inputs": interface.get("Input", []),
            "outputs": interface.get("Output", []),
            "inouts": interface.get("InOut", []),
        },
        "networks": networks,
        "network_count": len(networks),
        "network_summary": {
            "count": len(networks),
            "titles": [n["title"] for n in networks if n.get("title")],
        },
    }


def _extract_tia_xml_tags(root_el: Any, filename: str) -> dict[str, dict[str, Any]]:
    """Extract `<SW.Tags.PlcTag>` items from TIA Openness tag-table XML."""
    parsed: dict[str, dict[str, Any]] = {}
    for el in root_el.iter():
        if not el.tag.endswith(".PlcTag"):
            continue
        tname = ""
        dtype = "Bool"
        addr = ""
        comment = ""
        for sub in el.iter():
            sname = _xml_local_tag(sub.tag)
            if sname == "Name" and not tname and (sub.text or "").strip():
                tname = sub.text.strip()
            elif sname == "DataTypeName" and (sub.text or "").strip():
                dtype = sub.text.strip()
            elif sname == "LogicalAddress" and (sub.text or "").strip():
                addr = sub.text.strip()
            elif sname == "Text" and not comment and (sub.text or "").strip():
                comment = sub.text.strip()
        if tname and addr:
            parsed[tname] = {
                "name": tname,
                "address": addr,
                "data_type": dtype,
                "comment": comment,
                "source_file": filename,
            }
    return parsed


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
        extra_meta: dict[str, Any] = {}
        handled_as_tag_table = False
        try:
            import defusedxml.ElementTree as _ET

            root = _ET.fromstring(content)
            xml_tags = _extract_tia_xml_tags(root, filename)
            if xml_tags:
                tags.update(xml_tags)
                if any(el.tag.endswith(".PlcTagTable") for el in root.iter()):
                    handled_as_tag_table = True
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
                    extra_meta = _extract_tia_block_details(blk)
                    break
        except Exception:  # noqa: BLE001
            m = re.search(r"<Name>([^<]+)</Name>", content)
            if m:
                parsed_name = m.group(1).strip()
        if not handled_as_tag_table or extra_meta:
            existing_blk = blocks.get(parsed_name) if isinstance(blocks.get(parsed_name), dict) else {}
            blocks[parsed_name] = {
                "name": parsed_name,
                "block_type": block_type,
                "source_file": filename,
                **extra_meta,
                **existing_blk,
            }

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
        if (_KUKA / "bindings").is_dir():
            names += [f"bindings/{path.name}" for path in sorted((_KUKA / "bindings").glob("*.yaml"))]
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
    if not _ID.fullmatch(project_id):
        return {"restored": False, "project": None}
    with _project_lock(project_id):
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
            files,
            str(meta.get("source") or "blank"),
            meta.get("imported_objects") or [],
            preview,
            _canvas_blocks_map(project_id),
            meta.get("converted_objects"),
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
        "scl": (preview.get("scl") or preview.get("st") or {}) if preview else {},
        "af_manifest": (preview.get("manifest") or {}).get("af") if preview else None,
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
    records = [
        item
        for path in (root / "versions").glob("*.json")
        if isinstance((item := _read(path)), dict) and "created_at" in item
    ]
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
    available = library.lock(root)
    methods = library.resolve(root, refs if refs is not None else available)
    unlocked_new: list[dict[str, Any]] = []
    if refs is not None:
        pinned_keys = {(r.get("scope"), r.get("id"), r.get("version")) for r in refs}
        unlocked_refs = [
            entry for entry in available
            if (entry.get("scope"), entry.get("id"), entry.get("version")) not in pinned_keys
        ]
        if unlocked_refs:
            unlocked_new = library.resolve(root, unlocked_refs)

    ws = Workspace.from_files(snapshot["files"])
    from .capabilities import describe
    from .method_cases import applicable, pending
    from .quality import sampling_report

    project_task_res = (
        service.project_task_events(ws)
        if hasattr(service, "project_task_events")
        else {"events": [], "evaluation": {"accepted": [], "blocked": [], "pending": False}, "traces": []}
    )
    project_traces = list(project_task_res.get("traces") or [])

    checks = feedback.targets(ws)
    for item in methods:
        kind = item["definition"]["check"]
        if kind == "resource_recovery/1":
            item["resources"] = item["definition"]["cases"]
            continue
        if kind == "instance_identity/1":
            item["instances"] = service.instance_rows(ws)
            continue
        if kind == "task_resume/1":
            item["traces"] = [
                {**case, **service.evaluate(service.Trace.model_validate(case).events)}
                for case in item["definition"]["cases"]
            ]
            item["project_traces"] = project_traces
            item["project_task_events"] = project_task_res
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
        "available": available,
        "pinned": refs,
        "unlocked_new": unlocked_new,
        "methods": methods,
        "project_traces": project_traces,
        "project_task_events": project_task_res,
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


def _replay_summary(row: dict | None) -> dict | None:
    """Only whole-cell traces of a saved version can be selected as evidence."""
    if not isinstance(row, dict) or row.get("station") or row.get("proposal_id"):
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
    with _project_lock(project_id):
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
            use_packml = (
                True
                if getattr(replay_mod, "workspace_uses_packml", lambda *_: False)(ws, station)
                else None
            )
            result = (
                replay_scenario(ws, station, scans, packml=use_packml)
                if station
                else replay_cell(ws, scans, packml=use_packml)
            )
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
        packml_checker = getattr(replay_mod, "workspace_uses_packml", lambda *_: False)
        base_packml = True if packml_checker(base_ws, station) else None
        cand_packml = True if packml_checker(cand_ws, station) else None
        base_res = (
            replay_scenario(base_ws, station, scans, packml=base_packml)
            if station
            else replay_cell(base_ws, scans, packml=base_packml)
        )
        cand_res = (
            replay_scenario(cand_ws, station, scans, packml=cand_packml)
            if station
            else replay_cell(cand_ws, scans, packml=cand_packml)
        )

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
    with _project_lock(record["project_id"]):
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
        copied = create_project(name, source="yaml", files=snapshot["files"])
        if (root / "hardware_profile.json").is_file():
            save_hardware_profile(copied["project_id"], _read(root / "hardware_profile.json"))
        bdir = _bindings_dir(root)
        if bdir.is_dir():
            copied_root = _root(copied["project_id"])
            (_bindings_dir(copied_root)).mkdir(parents=True, exist_ok=True)
            for item in bdir.iterdir():
                if item.is_file():
                    (_bindings_dir(copied_root) / item.name).write_text(
                        item.read_text(encoding="utf-8"),
                        encoding="utf-8",
                    )
        return copied


def release_scope(project_id: str, spec_hash: str, *, preview=None, table=None) -> dict:
    from .runtime_debug import map_for_files

    root = _root(project_id)
    ver = version(project_id, spec_hash)
    files = ver["files"]
    preview = preview or _preview(files)
    ws = Workspace.from_files(files)
    profile = ws.effective_profile()
    blockers = _release_blockers(preview)
    if not profile.get("cpu_type_id") or profile.get("tia_version") != "V19":
        blockers.append("请先在逻辑蓝图中核对 V19 离线工程 CPU 型号与固件版本")
    if ver.get("source_sha256") and ver["source_sha256"] != preview["source_sha256"]:
        blockers.append("源码已变化，请重新核对驱动和生成器")
    if ver.get("method_lock") is not None:
        from .method_cases import blockers as method_blockers
        blockers.extend(method_blockers(ws,library.resolve(root, ver["method_lock"])))
    hw_fit = check_project_hardware_fit(project_id, ws)
    for finding in hw_fit["findings"]:
        if finding.get("severity") == "error":
            blockers.append(f"硬件适配门禁阻塞 [{finding['code']}]: {finding['message']}")
    review = {
        "project_id": project_id,
        "spec_hash": spec_hash,
        "head": _read(root / "head.json", {}).get("spec_hash"),
        "source": preview["source_sha256"],
        "target": profile,
        "generator": preview.get("generator", "legacy"),
        "map_digest": _map_digest(table if table is not None else map_for_files(files)),
        "drivers": {k: v for k, v in preview["manifest"]["files"].items() if "/02_lib_" in k},
        "methods": ver.get("method_lock"),
        "hardware_fit": hw_fit,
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
            "target_profile": ws_obj.effective_profile(),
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
    with _project_lock(project_id):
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
    with _project_lock(project_id):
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
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    if digest.hexdigest() != receipt.get("archive_sha256"):
        raise SpecError("归档文件校验失败")
    return path


def _canvas_tag_io_entries(project_id: str) -> list[dict[str, Any]]:
    """Convert %I/%Q physical tags from `canvas.tags` into Step 3 `io_entries`."""
    from gateway.app.services.plc import blueprint_docs

    proj = project_store.get_project(project_id)
    tags = ((proj or {}).get("canvas") or {}).get("tags")
    if not isinstance(tags, dict) or not tags:
        return []
    entries: list[dict[str, Any]] = []
    for idx, (key, raw) in enumerate(sorted(tags.items()), 1):
        if isinstance(raw, str):
            raw_addr = raw.strip()
            tname = str(key).strip()
            dtype = ""
            comment = ""
            station_hint = ""
            source_file = "tia_xml_tags"
        elif isinstance(raw, dict):
            raw_addr = str(raw.get("logical_address") or raw.get("address") or raw.get("addr") or "").strip()
            tname = str(raw.get("name") or raw.get("tag_name") or key).strip()
            dtype = str(raw.get("data_type") or raw.get("type") or raw.get("DataTypeName") or "").strip()
            comment = str(raw.get("comment") or raw.get("label") or "").strip()
            station_hint = str(raw.get("station_hint") or raw.get("station") or "").strip()
            source_file = str(raw.get("source_file") or "tia_xml_tags").strip() or "tia_xml_tags"
        else:
            continue
        if not raw_addr or not tname:
            continue
        upper_addr = raw_addr.upper().replace(" ", "")
        if upper_addr in {"%I*", "%Q*"}:
            norm_addr, direction, width = upper_addr, upper_addr[1], "*"
        else:
            normed = blueprint_docs._normalize_io_address(raw_addr)
            if normed is None:
                continue
            norm_addr, direction, width = normed
        canon_dtype = blueprint_docs._canon_type(dtype) or blueprint_docs._infer_type_from_addr(width)
        entries.append({
            "id": f"tia_tag_{idx}_{tname}",
            "name": tname,
            "logical_address": norm_addr,
            "dir": direction,
            "data_type": canon_dtype,
            "comment": comment,
            "station_hint": station_hint,
            "source_file": source_file,
            "source_row": idx,
        })
    return entries


def _project_facts(project_id: str) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_docs

    facts = dict(blueprint_docs.get_facts(project_id))
    tag_entries = _canvas_tag_io_entries(project_id)
    if tag_entries:
        existing_entries = list(facts.get("io_entries") or [])
        seen = {
            (str(e.get("logical_address") or "").upper(), str(e.get("name") or "").casefold())
            for e in existing_entries
        }
        for item in tag_entries:
            key = (str(item["logical_address"]).upper(), str(item["name"]).casefold())
            if key not in seen:
                existing_entries.append(item)
                seen.add(key)
        facts["io_entries"] = existing_entries
    return facts


def get_io_bindings(project_id: str, *, use_llm: bool = False) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = _project_facts(project_id)
        if not files:
            return {
                "summary": {"total": 0, "bound": 0, "pending": 0, "suggested_high": 0, "conflicts": 0},
                "rows": [],
                "available_entries": facts.get("io_entries") or [],
                "host_comm": facts.get("host_comm") or [],
                "db_blocks": facts.get("db_blocks") or [],
                "collisions": facts.get("collisions") or [],
                "host_status": {},
                "host_cmds": {},
                "params": {},
                "external_dbs": {},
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
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    """IO 表解析后自动绑定，不需要人再点推荐和采纳。

    只绑拿得准的：规则里的高置信匹配（符号名一致）和 AI 语义推荐。仍然一对一、方向和数据类型兼容，
    已经绑过的不动；剩下的留给人在第 ③ 步处理。
    """
    from gateway.app.services.plc import blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = _project_facts(project_id)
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
        new_hash, preview = _commit_project_files(
            project_id,
            root,
            updated,
            label,
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )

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
    *,
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> tuple[str, dict[str, Any]]:
    current = _read(root / "head.json", {}).get("spec_hash", "")
    old_files = _files(root)
    preview = _preview(updated_files)
    if preview is None:
        raise SpecError("更新后的项目规格预检失败")
    safety_ticket: dict[str, Any] | None = None
    if old_files and "cell.yaml" in old_files:
        from gateway.app.services.plc import proposal_engine, semantic_diff

        graph_diff = proposal_engine._compute_graph_diff(old_files, updated_files, preview)
        risk_assessment = semantic_diff.classify_graph_diff(old_files, updated_files, graph_diff)
        if risk_assessment.get("requires_second_confirmation"):
            if not confirm_safety:
                reasons = risk_assessment.get("reasons") or []
                raise SpecError(
                    "该变更属于 SAFETY_CRITICAL 安全关键变更，需人工显式二次确认（confirm_safety=true）后方可提交。",
                    code="safety_confirmation_required",
                    diagnostics=[
                        {
                            "code": "safety_confirmation_required",
                            "message": str(r.get("message") or "安全关键变更需二次确认"),
                        }
                        for r in reasons
                    ]
                    or [{"code": "safety_confirmation_required", "message": "安全关键变更需二次确认"}],
                )
            safety_ticket = semantic_diff.build_safety_audit_ticket(
                project_id,
                "direct_commit",
                current,
                preview["spec_hash"],
                risk_assessment,
                confirmed_by=confirmed_by,
                reason=safety_ack_reason,
            )
    new_hash = _version(root, updated_files, label, current)
    _write(root / "current.json", updated_files)
    _write(root / "head.json", {"spec_hash": new_hash})
    if safety_ticket is not None:
        audit_path = root / "audit" / "safety_confirmations.jsonl"
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(safety_ticket, ensure_ascii=False) + "\n")
    meta = _read(root / "meta.json", {})
    meta["object_states"] = _build_object_states(
        updated_files,
        str(meta.get("source") or "blank"),
        meta.get("imported_objects") or [],
        preview,
        _canvas_blocks_map(project_id),
        meta.get("converted_objects"),
    )
    _write(root / "meta.json", meta)
    _touch_project_store(project_id)
    return new_hash, preview


def convert_imported_object_to_station(
    project_id: str,
    block_name: str,
    *,
    station_name: str = "",
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    """Materialize an imported TIA block into an editable AF station skeleton."""
    from gateway.app.services.plc import blueprint_synthesizer
    from plc_engine.af.station.spec import RESERVED, SCL_TYPES, check_identifier

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        blocks = _canvas_blocks_map(project_id)
        imported = list(meta.get("imported_objects") or [])
        if block_name not in blocks and block_name not in imported:
            raise SpecError(f"导入对象 {block_name} 不存在", code="not_found")
        blk_meta = blocks.get(block_name) if isinstance(blocks.get(block_name), dict) else {}

        converted = dict(meta.get("converted_objects") or {})
        files = dict(_files(root))
        if block_name in converted and files:
            existing_sid = converted[block_name]
            try:
                ws_chk = Workspace.from_files(files)
                if existing_sid in ws_chk.stations:
                    return {
                        "project": read_project(project_id),
                        "station": existing_sid,
                        "block_name": block_name,
                        "spec_hash": _read(root / "head.json", {}).get("spec_hash", ""),
                        "already_converted": True,
                    }
            except SpecError:
                pass

        if not files:
            files = {
                "af-driver-registry.yaml": blueprint_synthesizer.default_registry_text(),
                "cell.yaml": yaml.safe_dump(
                    {
                        "schema": "cell/1",
                        "af_version": "3.0",
                        "name": f"AF_{uuid.uuid4().hex[:8]}",
                        "title": str(meta.get("name") or block_name),
                        "profile": {"tia_version": "V19"},
                        "stations": {},
                        "components": {},
                        "problems": {},
                        "signals": {},
                        "host": {"status": {}, "fault_rule": "any"},
                        "links": {},
                        "handshakes": {},
                    },
                    allow_unicode=True,
                    sort_keys=False,
                ),
            }

        cell = yaml.safe_load(files["cell.yaml"])
        stations_tbl = cell.setdefault("stations", {})
        num = max([int(k) for k in stations_tbl if isinstance(k, int) or str(k).isdigit()] or [0]) + 1
        sid = f"ST{num:02d}"
        while f"stations/{sid}.yaml" in files:
            num += 1
            sid = f"ST{num:02d}"
        clean_st_name = (station_name or block_name).strip()[:60] or sid
        stations_tbl[num] = clean_st_name

        # Map simple Input/Output interface members to optional AF ports when valid
        ports: dict[str, dict[str, str]] = {}
        iface = blk_meta.get("interface") if isinstance(blk_meta.get("interface"), dict) else {}
        for sec, direction in (("Input", "in"), ("Output", "out")):
            for member in iface.get(sec) or []:
                if not isinstance(member, dict):
                    continue
                pname = str(member.get("name") or "").strip()
                ptype = str(member.get("data_type") or "Bool").strip()
                if not pname or ptype not in SCL_TYPES or pname in RESERVED:
                    continue
                try:
                    check_identifier(pname, f"{sid} 端口 {pname}", station=sid)
                except SpecError:
                    continue
                if pname not in ports:
                    ports[pname] = {"direction": direction, "type": ptype, "label": pname}

        networks = [n for n in (blk_meta.get("networks") or []) if isinstance(n, dict)]
        steps: list[dict[str, Any]] = [
            {"step": 0, "name": "待命", "when": [{"if": "Host.Start", "goto": 10}]},
        ]
        if networks:
            for idx, net in enumerate(networks[:20]):
                sno = (idx + 1) * 10
                nxt = (idx + 2) * 10 if idx + 1 < min(len(networks), 20) else 0
                net_title = str(net.get("title") or f"{block_name} 网络 {idx + 1}")[:60]
                steps.append({
                    "step": sno,
                    "name": net_title,
                    "requirement": f"TIA 导入块 {block_name}: {net_title}",
                    "next": nxt,
                })
        else:
            steps.append({
                "step": 10,
                "name": f"执行 {clean_st_name}",
                "requirement": f"从 TIA 块 {block_name} 转换的可编辑工站骨架",
                "next": 0,
            })
        steps.append({
            "step": 999,
            "name": "故障等待复位",
            "no_guard": True,
            "when": [{"if": "Host.Reset AND NOT Alarm.Active", "goto": 0}],
        })

        station_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": sid,
            "number": num,
            "name": clean_st_name,
            "initial_step": 0,
            "fault_step": 999,
            **({"ports": ports} if ports else {}),
            "steps": steps,
        }
        updated_files = {
            **files,
            "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
            f"stations/{sid}.yaml": yaml.safe_dump(station_doc, allow_unicode=True, sort_keys=False),
        }

        meta_pre = _read(root / "meta.json", {})
        converted[block_name] = sid
        meta_pre["converted_objects"] = converted
        _write(root / "meta.json", meta_pre)

        new_hash, preview = _commit_project_files(
            project_id,
            root,
            updated_files,
            f"转换导入块 {block_name} 为工站 {sid}",
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )
        meta_after = _read(root / "meta.json", {})
        remaining_unrestored = [
            obj["name"]
            for obj in (meta_after.get("object_states") or [])
            if not obj.get("restored") and obj.get("kind") != "interface"
        ]
        meta_after["pending_relations"] = (
            [f"未还原的 TIA 对象: {', '.join(remaining_unrestored)}"] if remaining_unrestored else []
        )
        _write(root / "meta.json", meta_after)
        return {
            "project": read_project(project_id),
            "station": sid,
            "block_name": block_name,
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
        }


def apply_io_bindings_to_project(
    project_id: str,
    bindings: list[dict[str, Any]],
    *,
    allow_manual: bool = False,
    label: str = "应用实体 IO 绑定",
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = _project_facts(project_id)
        updated = blueprint_io_binder.apply_io_bindings(files, bindings, facts, allow_manual=allow_manual)
        new_hash, preview = _commit_project_files(
            project_id,
            root,
            updated,
            label,
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )
        ws = Workspace.from_files(updated)
        view = blueprint_io_binder.build_io_binding_view(ws, facts, use_llm=False)
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "scl": preview.get("scl") or preview.get("st") or {},
            "io_binding": (preview.get("manifest") or {}).get("io_binding"),
            "binding_view": _annotate_auto_bindings(view, _read(root / "meta.json", {})),
        }


def apply_host_comm_to_project(
    project_id: str,
    items: list[dict[str, Any]],
    *,
    label: str = "同步上位机通信表",
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        updated = blueprint_io_binder.apply_host_comm_to_cell(files, items)
        new_hash, preview = _commit_project_files(
            project_id,
            root,
            updated,
            label,
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "scl": preview.get("scl") or preview.get("st") or {},
            "project": preview["project"],
        }


def bind_db_blocks_to_project(
    project_id: str,
    db_blocks: list[dict[str, Any]] | None = None,
    *,
    label: str = "绑定外部数据块",
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_io_binder

    with _project_lock(project_id):
        root = _root(project_id)
        files = _files(root)
        facts = _project_facts(project_id)
        blocks = list(db_blocks) if db_blocks else list(facts.get("db_blocks") or [])
        updated = blueprint_io_binder.bind_db_blocks_to_cell(files, blocks)
        new_hash, preview = _commit_project_files(
            project_id,
            root,
            updated,
            label,
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )
        cell_doc = yaml.safe_load(updated.get("cell.yaml", "")) or {}
        return {
            "spec_hash": new_hash,
            "external_dbs": cell_doc.get("external_dbs") or {},
            "manifest": preview["manifest"],
            "scl": preview.get("scl") or preview.get("st") or {},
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
    use_llm: bool = True,
    require_llm: bool = True,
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
            use_llm=use_llm,
            require_llm=require_llm,
        )


def reset_intake(project_id: str) -> dict[str, Any]:
    from gateway.app.services.plc import blueprint_intake

    with _project_lock(project_id):
        root = _root(project_id)
        return {
            "session": blueprint_intake.reset_intake_session(project_id, root),
            "llm_status": blueprint_nl.llm_status(),
        }


def acknowledge_assumptions(
    project_id: str,
    ids: list[str] | None = None,
    *,
    status: str = "confirmed",
    updates: dict[str, Any] | None = None,
    items: list[dict[str, Any]] | None = None,
    value: Any = None,
) -> dict[str, Any]:
    if status not in {"confirmed", "rejected"}:
        raise SpecError("假设确认状态必须是 confirmed 或 rejected")
    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        assumptions = list(meta.get("assumptions") or [])
        item_map: dict[str, dict[str, Any]] = {}
        for entry in items or []:
            if isinstance(entry, dict) and entry.get("id") is not None:
                item_map[str(entry["id"])] = entry
        for k, v in (updates or {}).items():
            sid = str(k)
            if isinstance(v, dict) and ("status" in v or "value" in v):
                item_map[sid] = {"id": sid, **v}
            else:
                item_map[sid] = {"id": sid, "status": status, "value": v}

        target_ids = {str(i) for i in (ids or []) if str(i).strip()} | set(item_map.keys())
        acked_ids: list[str] = []
        rejected_ids: list[str] = []
        updated_values: dict[str, Any] = {}
        for item in assumptions:
            if not isinstance(item, dict):
                continue
            aid = str(item.get("id") or "")
            if target_ids and aid not in target_ids:
                continue
            override = item_map.get(aid) or {}
            item_status = str(override.get("status") or status)
            if item_status not in {"confirmed", "rejected"}:
                raise SpecError("假设确认状态必须是 confirmed 或 rejected")
            item["status"] = item_status
            item["confirmed"] = item_status == "confirmed"
            if "value" in override and override["value"] is not None:
                item["value"] = override["value"]
                updated_values[aid] = override["value"]
            elif value is not None and len(target_ids) == 1 and aid in target_ids:
                item["value"] = value
                updated_values[aid] = value
            if aid:
                (acked_ids if item["confirmed"] else rejected_ids).append(aid)

        meta["assumptions"] = assumptions
        _write(root / "meta.json", meta)
        audit_path = root / "audit" / "assumptions_ack.jsonl"
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with audit_path.open("a", encoding="utf-8") as fh:
            fh.write(
                json.dumps(
                    {
                        "project_id": project_id,
                        "status": status,
                        "acked_ids": acked_ids,
                        "rejected_ids": rejected_ids,
                        "updated_values": updated_values,
                        "requested_ids": sorted(target_ids),
                        "acknowledged_at": station_workspace._now(),
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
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


def _sync_host_comm_after_compile(files: dict[str, str], facts: dict[str, Any]) -> dict[str, str]:
    """Sync non-conflicting host_comm entries from parsed docs into compiled workspace files."""
    from gateway.app.services.plc import blueprint_io_binder

    host_items = [
        item
        for item in (facts or {}).get("host_comm", [])
        if isinstance(item, dict)
        and str(item.get("direction") or "").lower() in {"param", "status", "cmd"}
        and str(item.get("field_name") or "").strip()
    ]
    if not host_items:
        return files
    try:
        return blueprint_io_binder.apply_host_comm_to_cell(files, host_items)
    except Exception:  # noqa: BLE001
        return files


def _remember_session_turns(root: Path, spec_hash: str, intake_session: dict[str, Any], prompt: str = "") -> None:
    from .blueprint_evidence import remember

    turns = (
        intake_session.get("source_turns")
        or intake_session.get("turns")
        or intake_session.get("messages")
        or ([{"role": "user", "content": prompt}] if prompt else [])
    )
    if not turns and intake_session.get("combined_prompt"):
        turns = [{"role": "user", "content": str(intake_session["combined_prompt"])}]
    remember(root, spec_hash, turns)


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
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    """Stage 2: Synthesize, self-heal, optionally auto-bind IO, verify AF V3.0, and commit blueprint."""
    from gateway.app.services.plc import (
        blueprint_intake,
        blueprint_synthesizer,
        craft_draft,
        flow_template_service,
    )

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        facts = _project_facts(project_id)
        intake_session = blueprint_intake.get_intake_session(project_id, root)
        spec_obj = intake_session.get("spec") or {}
        has_craft_override = bool(spec_obj.get("craft_draft_override"))

        if has_craft_override and plan_override is None:
            draft = intake_session.get("craft_draft") or {}
            registry_text = blueprint_synthesizer.default_registry_text()
            try:
                files = craft_draft.compile_draft_to_workspace_files(
                    str(meta.get("name") or project_id),
                    draft,
                    registry_text,
                )
            except ValueError as exc:
                raise SpecError(str(exc), code="draft_incomplete") from exc
            files = _sync_host_comm_after_compile(files, facts)
            effective_assumptions = assumptions if assumptions is not None else (intake_session.get("assumptions") or [])
            new_hash, preview = _commit_project_files(
                project_id,
                root,
                files,
                label,
                confirm_safety=confirm_safety,
                safety_ack_reason=safety_ack_reason,
                confirmed_by=confirmed_by,
            )
            _remember_session_turns(root, new_hash, intake_session, prompt)
            if effective_assumptions:
                meta_curr = _read(root / "meta.json", {})
                meta_curr["assumptions"] = effective_assumptions
                _write(root / "meta.json", meta_curr)
            auto_bound: list[dict[str, Any]] = []
            auto_binding: dict[str, Any] | None = None
            if auto_bind_io and facts.get("io_entries"):
                auto_binding = auto_bind_io_to_project(
                    project_id,
                    use_llm=use_llm,
                    label="自动 IO 绑定",
                    confirm_safety=confirm_safety,
                    safety_ack_reason=safety_ack_reason,
                    confirmed_by=confirmed_by,
                )
                if auto_binding["applied"]:
                    auto_bound = [dict(item) for item in auto_binding["applied"]]
                    new_hash = auto_binding["spec_hash"]
                    preview = _preview(_files(root)) or preview
            meta_after = _read(root / "meta.json", {})
            return {
                "spec_hash": new_hash,
                "manifest": preview["manifest"],
                "scl": preview.get("scl") or preview.get("st") or {},
                "project": preview["project"],
                "files": _files(root),
                "object_states": meta_after.get("object_states") or {},
                "io_binding": preview["manifest"].get("io_binding") or {},
                "binding_view": auto_binding["binding_view"] if auto_binding else None,
                "analysis": None,
                "assumptions": meta_after.get("assumptions") or [],
                "repair_rounds": 0,
                "repair_log": [],
                "fallback_used": None,
                "auto_bound_io": auto_bound,
                "auto_binding": auto_binding,
                "applied_flow_templates": [],
                "compiled_summary": {
                    "af_version": "3.0",
                    "stations": [s["station"] for s in preview["project"].get("stations") or []],
                    "ob_plan": (preview.get("manifest") or {}).get("obs", []),
                    "lint_violations": 0,
                    "source": "craft_draft",
                },
                "intake_warnings": list(intake_session.get("warnings") or []),
            }

        if require_llm and blueprint_nl.llm_settings() is None and plan_override is None:
            raise SpecError("生成工艺蓝图前请先配置 LLM（DEEPSEEK_API_KEY 或 PLC_LLM_*）。")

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
        if spec_obj.get("workflow") and not allow_partial_intake:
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
                spec_obj.get("coordination")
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
        res["files"] = _sync_host_comm_after_compile(res["files"], facts)
        new_hash, preview = _commit_project_files(
            project_id,
            root,
            res["files"],
            label,
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )
        _remember_session_turns(root, new_hash, intake_session, prompt)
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
            auto_binding = auto_bind_io_to_project(
                project_id,
                use_llm=use_llm,
                label="AI 自动 IO 绑定",
                confirm_safety=confirm_safety,
                safety_ack_reason=safety_ack_reason,
                confirmed_by=confirmed_by,
            )
            if auto_binding["applied"]:
                auto_bound += [dict(item) for item in auto_binding["applied"]]
                new_hash = auto_binding["spec_hash"]
                preview = _preview(_files(root)) or preview
        meta_after = _read(root / "meta.json", {})
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "scl": preview.get("scl") or preview.get("st") or {},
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


def commit_craft_draft(
    project_id: str,
    label: str = "白板确定生成蓝图",
    *,
    auto_bind_io: bool = True,
    use_llm: bool = False,
    assumptions: list[dict[str, Any]] | None = None,
    confirm_safety: bool = False,
    safety_ack_reason: str = "",
    confirmed_by: str = "",
) -> dict[str, Any]:
    """Deterministically compile the saved CraftSpec whiteboard straight into AF V3.0 blueprint."""
    from gateway.app.services.plc import blueprint_intake, blueprint_synthesizer, craft_draft

    with _project_lock(project_id):
        root = _root(project_id)
        meta = _read(root / "meta.json", {})
        facts = _project_facts(project_id)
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
        files = _sync_host_comm_after_compile(files, facts)
        effective_assumptions = assumptions if assumptions is not None else (session.get("assumptions") or [])
        new_hash, preview = _commit_project_files(
            project_id,
            root,
            files,
            label,
            confirm_safety=confirm_safety,
            safety_ack_reason=safety_ack_reason,
            confirmed_by=confirmed_by,
        )
        _remember_session_turns(root, new_hash, session)
        if effective_assumptions:
            meta_curr = _read(root / "meta.json", {})
            meta_curr["assumptions"] = effective_assumptions
            _write(root / "meta.json", meta_curr)
        auto_binding: dict[str, Any] | None = None
        if auto_bind_io and facts.get("io_entries"):
            auto_binding = auto_bind_io_to_project(
                project_id,
                use_llm=use_llm,
                label="白板自动 IO 绑定",
                confirm_safety=confirm_safety,
                safety_ack_reason=safety_ack_reason,
                confirmed_by=confirmed_by,
            )
            if auto_binding["applied"]:
                new_hash = auto_binding["spec_hash"]
                files = _files(root)
                preview = _preview(files) or preview
        meta_after = _read(root / "meta.json", {})
        return {
            "spec_hash": new_hash,
            "manifest": preview["manifest"],
            "project": preview["project"],
            "files": files,
            "auto_binding": auto_binding,
            "assumptions": meta_after.get("assumptions") or [],
            "object_states": meta_after.get("object_states") or [],
            "io_binding": preview["manifest"].get("io_binding") or {},
        }

# Backward-compatible facade re-exports for split modules
from gateway.app.services.plc.blueprint_bindings import (  # noqa: F401
    _bindings_dir,
    _deleted_bindings_path,
    _enforce_hardware_fit_or_raise,
    _project_files_with_bindings,
    check_project_hardware_fit,
    default_hardware_profile,
    delete_binding,
    get_hardware_profile,
    list_bindings,
    save_binding,
    save_hardware_profile,
)
from gateway.app.services.plc.export_orchestrator import (  # noqa: F401
    build_binding_zip,
    build_codesys_zip,
    codesys_cli_status,
    compile_codesys_l2,
    export_codesys_l1,
    export_for_binding,
)
from gateway.app.services.plc.proposal_engine import (  # noqa: F401
    _candidate,
    _compute_conflict_details,
    _compute_graph_diff,
    _parsed_cell_and_stations,
    _station_path,
    _three_way_import_merge,
    apply,
    discard_proposal,
    port_check,
    proposal,
    proposals,
    propose,
    rebase,
)
