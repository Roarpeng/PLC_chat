"""Browser-facing adapter for the deterministic AF station compiler.

Only the repository's AF workspace is writable. Preview and native jobs use
private snapshots so an editor never compiles a mixture of revisions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gateway.app.services.plc.station_review import overview, parse_request, patch_step
from plc_engine.af.station.build import build, compile_workspace
from plc_engine.af.station.spec import SpecError, Workspace

ROOT = Path(__file__).resolve().parents[5] / "af-workspace"
DEFAULT_ROOT = ROOT
MAX_FILE_BYTES = 512_000
MAX_FILES = 256
_STATION_FILE = re.compile(r"^stations/[A-Za-z0-9_-]+\.yaml$")
_lock = threading.RLock()
_native_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="af-native")
_native_jobs: dict[str, Future[dict[str, Any]]] = {}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_record(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{uuid.uuid4().hex}.tmp")
    with _lock:
        try:
            temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def _version(files: dict[str, str], spec_hash: str, parent: str = "", label: str = "当前工程") -> None:
    path = ROOT / ".studio" / "versions" / f"{spec_hash}.json"
    if not path.exists():
        _write_record(path, {"spec_hash": spec_hash, "parent": parent, "label": label[:160],
                             "created_at": _now(), "files": files})


def versions() -> list[dict[str, Any]]:
    with _lock:
        current = read_workspace()
        _version(current["files"], current["spec_hash"])
        records = [json.loads(path.read_text(encoding="utf-8"))
                   for path in (ROOT / ".studio" / "versions").glob("*.json")]
        return [{key: value for key, value in item.items() if key != "files"}
                for item in sorted(records, key=lambda item: item["created_at"], reverse=True)]


def load_version(spec_hash: str) -> dict[str, Any]:
    if not re.fullmatch(r"[0-9a-f]{64}", spec_hash):
        raise SpecError("版本不存在")
    path = ROOT / ".studio" / "versions" / f"{spec_hash}.json"
    if not path.is_file():
        raise SpecError("版本不存在")
    return json.loads(path.read_text(encoding="utf-8"))


def _allowed(name: str) -> bool:
    return (
        name in {"cell.yaml", "af-driver-registry.yaml"}
        or bool(_STATION_FILE.fullmatch(name))
        or bool(re.fullmatch(r"bindings/[A-Za-z0-9][A-Za-z0-9_-]{0,63}\.yaml", name))
    )


def _validate_files(files: dict[str, str]) -> None:
    if not isinstance(files, dict) or not {"cell.yaml", "af-driver-registry.yaml"} <= files.keys():
        raise SpecError("请提供 cell.yaml、af-driver-registry.yaml 和工站 YAML")
    if len(files) > MAX_FILES:
        raise SpecError(f"工作区文件数不能超过 {MAX_FILES} 个")
    if not any(_STATION_FILE.fullmatch(name) for name in files):
        raise SpecError("至少需要一个 stations/*.yaml 文件")
    for name, content in files.items():
        if not _allowed(name) or not isinstance(content, str):
            raise SpecError(f"不允许的工作区文件：{name}")
        if len(content.encode("utf-8")) > MAX_FILE_BYTES:
            raise SpecError(f"{name} 超过 {MAX_FILE_BYTES} 字节上限")


def read_workspace() -> dict[str, Any]:
    with _lock:
        ws = Workspace(ROOT)
        names = ["af-driver-registry.yaml", "cell.yaml"]
        names += [f"stations/{path.name}" for path in sorted((ROOT / "stations").glob("*.yaml"))]
        return {"files": {name: (ROOT / name).read_text(encoding="utf-8") for name in names},
                "spec_hash": ws.spec_hash(), "project": overview(ws)}


def _snapshot(files: dict[str, str], directory: Path) -> Path:
    _validate_files(files)
    workspace = directory / "workspace"
    for name, content in files.items():
        target = workspace / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8", newline="\n")
    return workspace


def preview(files: dict[str, str]) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="af-preview-") as scratch:
        ws = Workspace(_snapshot(files, Path(scratch)))
        from plc_engine.targets import compile_af
        target, compiled = compile_af(ws)
        if target == "codesys":
            bundle_blob = json.dumps(compiled["manifest"]["files"], sort_keys=True).encode("utf-8")
            return {
                "spec_hash": ws.spec_hash(),
                "manifest": compiled["manifest"],
                "generator": target,
                "delivery_level": "L1",
                "reserved": [s.name or s.station for s in ws.stations.values() if s.reserved],
                "source_sha256": hashlib.sha256(bundle_blob).hexdigest(),
                "project": overview(ws),
                "alarms": compiled["alarms"],
                "signals_csv": compiled["files"]["generated/codesys/signals.csv"],
                "source_map": compiled["source_map"],
                "lint_report": compiled["lint_report"],
                "tc6_xml": compiled["files"]["generated/codesys/project.xml"],
                "st": {name: content for name, content in compiled["files"].items() if name.endswith(".st")},
            }
        from tools.build_station_v19 import native_source_bytes

        source_hash = hashlib.sha256(native_source_bytes(compiled["files"])).hexdigest()
        return {"spec_hash": ws.spec_hash(), "manifest": compiled["manifest"], "generator": target,
                "reserved": [s.name or s.station for s in ws.stations.values() if s.reserved],
                "source_sha256": source_hash,
                "project": overview(ws),
                "alarms": compiled["alarms"],
                "signals_csv": compiled["files"]["generated/signals.csv"],
                "source_map": json.loads(compiled["files"]["generated/source-map.json"]),
                "scl": {name: content for name, content in compiled["files"].items()
                        if name.endswith(".scl")}}


def save(files: dict[str, str], expected_hash: str, label: str = "保存工艺修改") -> dict[str, Any]:
    """Validate the entire snapshot before replacing the editable YAML files."""
    with _lock, tempfile.TemporaryDirectory(prefix="af-save-") as scratch:
        current = Workspace(ROOT).spec_hash()
        if current != expected_hash:
            raise SpecError("工作区已被其他修改更新，请重新载入后再保存")
        scratch_root = Path(scratch)
        staged = _snapshot(files, scratch_root)
        candidate_hash = Workspace(staged).spec_hash()
        compile_workspace(Workspace(staged))
        old = read_workspace()["files"]
        _version(old, current)
        generated = ROOT / "generated"
        if generated.is_dir():
            shutil.copytree(generated, scratch_root / "generated-backup")
        try:
            for name, content in files.items():
                (ROOT / name).parent.mkdir(parents=True, exist_ok=True)
                (ROOT / name).write_text(content, encoding="utf-8", newline="\n")
            for name in set(old) - set(files):
                (ROOT / name).unlink()
            manifest = build(ROOT)
            _version(files, candidate_hash, current, label)
        except Exception:
            for name, content in old.items():
                target = ROOT / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
            for name in set(files) - set(old):
                (ROOT / name).unlink(missing_ok=True)
            if generated.exists():
                shutil.rmtree(generated)
            if (scratch_root / "generated-backup").is_dir():
                shutil.copytree(scratch_root / "generated-backup", generated)
            raise
        return {"spec_hash": manifest["spec_hash"], "manifest": manifest}


def propose(files: dict[str, str], station: str, step: int, prompt: str,
            changes: dict[str, Any] | None = None) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="af-proposal-") as scratch:
        ws = Workspace(_snapshot(files, Path(scratch)))
        edits = changes if changes else parse_request(prompt)
        if not edits:
            return {"kind": "clarify", "message": "请明确一个修改，例如“完成反馈连续保持 500 毫秒”，或打开步骤参数编辑名称、等待条件和后继步骤。"}
        proposal = patch_step(ws, files, station, step, edits)
        result = preview(proposal["files"])
        return {"kind": "proposal", "base_hash": ws.spec_hash(), "prompt": prompt,
                **proposal, "preview": result}


def replay(files: dict[str, str], station: str, scans: list[dict[str, Any]]) -> dict[str, Any]:
    from plc_engine.af.station.replay import replay_scenario

    if len(scans) > 2000:
        raise SpecError("回放扫描序列最多 2000 项")
    with tempfile.TemporaryDirectory(prefix="af-replay-") as scratch:
        ws = Workspace(_snapshot(files, Path(scratch)))
        compile_workspace(ws)
        if station not in ws.stations:
            raise SpecError("工站不存在")
        return replay_scenario(ws, station, scans)


def _native_build(files: dict[str, str], job_id: str) -> dict[str, Any]:
    from tools.build_station_v19 import build as native_build

    output = ROOT / ".studio" / "jobs" / job_id
    output.mkdir(parents=True, exist_ok=True)
    workspace = _snapshot(files, output)
    receipt = native_build(workspace, output, f"AF_{job_id[:12]}")
    return {"receipt": receipt, "output": str(output)}


def _run_native(files: dict[str, str], record: dict[str, Any]) -> dict[str, Any]:
    try:
        result = _native_build(files, record["job_id"])
        receipt = result["receipt"]
        record.update(result, state="done" if receipt.get("ok") else "failed")
        if not receipt.get("ok"):
            record["error"] = receipt.get("error") or "原生构建未通过"
    except Exception as exc:  # noqa: BLE001 - persist failed jobs for refresh recovery
        record.update(state="failed", error=f"{type(exc).__name__}: {exc}")
    record["finished_at"] = _now()
    with _lock:
        _write_record(ROOT / ".studio" / "jobs" / record["job_id"] / "job.json", record)
    return record


def jobs() -> list[dict[str, Any]]:
    with _lock:
        _import_release()
        records = [native_status(path.parent.name)
                   for path in (ROOT / ".studio" / "jobs").glob("*/job.json")]
        return sorted(records, key=lambda item: item.get("created_at", ""), reverse=True)


def _import_release() -> None:
    """Make the already verified repository archive downloadable with its original receipt."""
    if ROOT != DEFAULT_ROOT:
        return
    destination = ROOT / ".studio" / "jobs" / "validated-20261127"
    receipt_path = DEFAULT_ROOT.parent / "plc_project/evidence/kuka-tool-cell-v3-api-native-receipt.json"
    archive = receipt_path.parent / "KUKA_ToolCell_AF_v3_unbound_20261127.zap19"
    if (destination / "job.json").exists() or not receipt_path.is_file() or not archive.is_file():
        return
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    if not receipt.get("ok") or hashlib.sha256(archive.read_bytes()).hexdigest() != receipt.get("archive_sha256"):
        return
    destination.mkdir(parents=True, exist_ok=True)
    copied = destination / "validated.zap19"
    shutil.copy2(archive, copied)
    receipt["archive"] = str(copied)
    _write_record(destination / "job.json", {
        "job_id": destination.name, "spec_hash": receipt["spec_hash"], "state": "done",
        "created_at": "2026-11-27T00:00:00+00:00", "receipt": receipt,
    })


def start_native(expected_hash: str) -> dict[str, str]:
    with _lock:
        current = read_workspace()
        if current["spec_hash"] != expected_hash:
            raise SpecError("原生构建前请先保存当前版本")
        if any(not job.done() for job in _native_jobs.values()):
            raise SpecError("已有原生构建正在运行，请等待其完成")
        job_id = uuid.uuid4().hex
        record = {"job_id": job_id, "spec_hash": expected_hash, "state": "running",
                  "created_at": _now(), "owner_pid": os.getpid()}
        _write_record(ROOT / ".studio" / "jobs" / job_id / "job.json", record)
        _native_jobs[job_id] = _native_pool.submit(_run_native, current["files"], record)
        return {"job_id": job_id, "spec_hash": expected_hash}


def native_status(job_id: str) -> dict[str, Any]:
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,64}", job_id):
        raise SpecError("找不到该原生构建任务")
    path = ROOT / ".studio" / "jobs" / job_id / "job.json"
    with _lock:
        job = _native_jobs.get(job_id)
        if path.is_file():
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["state"] == "running" and record.get("owner_pid") != os.getpid():
                record.update(state="failed", error="网关重启中断了任务，请重新构建")
                _write_record(path, record)
            return record
    if job is None:
        raise SpecError("找不到该原生构建任务")
    if not job.done():
        return {"job_id": job_id, "state": "running"}
    try:
        result = job.result()
    except Exception as exc:  # noqa: BLE001 - background job failures become API results
        return {"job_id": job_id, "state": "failed", "error": f"{type(exc).__name__}: {exc}"}
    receipt = result.get("receipt") or {}
    if not receipt.get("ok"):
        return {"job_id": job_id, "state": "failed",
                "error": str(receipt.get("error") or "原生构建未通过"), **result}
    return {"job_id": job_id, "state": "done", **result}


def archive_path(job_id: str) -> Path:
    job = native_status(job_id)
    receipt = job.get("receipt") or {}
    if job["state"] != "done" or not receipt.get("ok"):
        raise SpecError("该版本尚无通过验收的工程归档")
    path = Path(receipt.get("archive", "")).resolve()
    expected_root = (ROOT / ".studio" / "jobs" / job_id).resolve()
    if not path.is_relative_to(expected_root) or not path.is_file():
        raise SpecError("归档文件不存在，请重新构建")
    with path.open("rb") as fh:
        digest = hashlib.file_digest(fh, "sha256").hexdigest()
    if digest != receipt.get("archive_sha256"):
        raise SpecError("归档校验失败，请重新构建")
    return path
