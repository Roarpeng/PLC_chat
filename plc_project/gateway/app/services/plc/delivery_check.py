"""Offline dispatch review. No bridge, network scans or controller operations."""

from __future__ import annotations

import hashlib
import ipaddress
import secrets
import threading
import time
from pathlib import Path

from plc_engine.af.station.spec import SpecError, Workspace

from . import blueprint_projects as bp
from .quality import sampling_report

_tickets: dict[str, tuple[float, str]] = {}
_lock = threading.Lock()
_MAX_TICKETS = 1024


def _normalize_drift_for_digest(live_drift: Any) -> dict[str, Any] | None:
    if not isinstance(live_drift, dict):
        return None
    return {
        "status": str(live_drift.get("status") or ""),
        "reachable": bool(live_drift.get("reachable", False)),
        "drifted": bool(live_drift.get("drifted", False)),
        "requires_force_confirm": bool(live_drift.get("requires_force_confirm", False)),
        "identity_match": bool(live_drift.get("identity_match", False)),
        "expected_identity": str(live_drift.get("expected_identity") or ""),
        "live_identity": str(live_drift.get("live_identity") or ""),
        "changed_blocks": list(live_drift.get("changed_blocks") or []),
        "extra_live_blocks": list(live_drift.get("extra_live_blocks") or []),
        "missing_live_blocks": list(live_drift.get("missing_live_blocks") or []),
    }


def project_digest(project: Path) -> str:
    """Tie the editable TIA project directory to its offline build, including supporting files."""
    if not project.is_file() or project.suffix.lower() != ".ap19":
        raise SpecError("找不到构建对应的博途工程")
    directory = project.parent.resolve()
    manifest = {}
    for f in sorted(directory.rglob("*")):
        if not f.resolve().is_relative_to(directory) or f.is_symlink():
            raise SpecError("工程目录包含外部引用")
        if f.is_file():
            with f.open("rb") as stream:
                manifest[f.relative_to(directory).as_posix()] = hashlib.file_digest(
                    stream, "sha256"
                ).hexdigest()
    return bp._map_digest(manifest)


def check_address(value: str) -> str:
    try:
        addr = ipaddress.IPv4Address(value)
    except ValueError as exc:
        raise SpecError("请填写目标 PLC 的 IPv4 地址") from exc
    if addr.is_loopback or addr.is_unspecified or addr.is_multicast or addr.is_reserved:
        raise SpecError("请核对实际设备的单播地址")
    return str(addr)


def inspect(project_id: str, job_id: str, target: str, options: dict) -> dict:
    if target not in ("device", "plcsim"):
        raise SpecError("交付目标无效")
    job = bp.job(project_id, job_id)
    spec = job["spec_hash"]
    ver = bp.version(project_id, spec)
    root = bp._root(project_id)
    files = ver["files"]
    scope = bp.release_scope(project_id, spec)
    ws = Workspace.from_files(files)
    receipt = job.get("receipt") or {}
    blockers = list(scope["blockers"])
    messages = []
    if job["state"] != "done" or not receipt.get("ok"):
        blockers.append("构建尚未成功")
    for stage in ("compile", "compile_after_reopen"):
        r = receipt.get(stage) or {}
        if r.get("errorCount") != 0 or r.get("state") not in ("Success", "Warning"):
            blockers.append("缺少成功的编译与重开回执")
        if r.get("warningCount"):
            messages.append(
                f"{'重开复编' if stage == 'compile_after_reopen' else '首编'}有 {r['warningCount']} 条警告"
            )
            if target == "device" and stage == "compile_after_reopen":
                blockers.append("重开复编警告仍未消除")
    if (
        job.get("job_id") != job_id
        or job.get("project_id") != project_id
        or scope["head"] != spec
        or job.get("is_historical")
        or receipt.get("spec_hash") != spec
        or ws.spec_hash() != spec
    ):
        blockers.append("所选构建与当前项目版本不一致")
    if (
        job.get("review") != scope
        or job.get("source_sha256") != scope["source"]
        or receipt.get("source_sha256") != scope["source"]
        or job.get("method_lock") != scope["methods"]
        or job.get("target_profile") != scope["target"]
    ):
        blockers.append("构建范围或依赖与核对结果不一致，请重新离线构建")
    try:
        bp.archive(project_id, job_id)
        table = bp.saved_monitor_map(project_id, job_id)
        identity = table.get("build") or {}
        if (
            identity
            != {
                "project_id": project_id,
                "spec_hash": spec,
                "job_id": job_id,
                "source_sha256": scope["source"],
            }
            or bp._map_digest({k: v for k, v in table.items() if k != "build"})
            != scope["map_digest"]
        ):
            blockers.append("构建监控映射与当前版本不一致")
        if target == "device" and not table.get("identity"):
            blockers.append("缺少只读运行标识和预期监控目标")
    except (SpecError, OSError) as exc:
        blockers.append(str(exc))
    current_digest = None
    project_path = Path(receipt.get("project") or "").resolve()
    native_dir = bp._native_output(project_id, job_id).resolve()
    if (
        not project_path.is_relative_to(native_dir)
        or not project_path.is_file()
        or project_path.suffix.lower() != ".ap19"
        or project_path.parent == native_dir
    ):
        blockers.append("博途工程路径不属于该构建")
    elif not job.get("project_digest"):
        blockers.append("旧构建缺少工程文件指纹，请重新离线构建")
    else:
        try:
            current_digest = project_digest(project_path)
        except (OSError, SpecError):
            blockers.append("工程文件不可核对")
        if current_digest != job["project_digest"]:
            blockers.append("构建后工程文件已改变")
    meta = bp._read(root / "meta.json", {})
    assumptions = meta.get("assumptions") or []
    if any(not a.get("confirmed") for a in assumptions):
        blockers.append("仍有未确认工艺假设")
    if meta.get("pending_relations"):
        blockers.append("仍有未确认的关系")
    if target == "device":
        if ws.coordination:
            blockers.append("资源协调与复位仅完成离线验证，尚未验收实际区域和恢复接口")
        address = options.get("target_address", "")
        try:
            check_address(address)
        except SpecError as exc:
            blockers.append(str(exc))
        if not address or address != ws.effective_profile().get("delivery_address"):
            blockers.append("目标地址与已保存的现场交付地址不符")
        if options.get("simulation_address") is not None:
            blockers.append("真机目标不能携带仿真地址")
        if scope["unbound"]:
            blockers.append(f"仍有 {len(scope['unbound'])} 个未绑定信号")
        if not scope["methods"]:
            blockers.append("工程方法版本未锁定")
        if any(q["legacy"] for q in sampling_report(ws)):
            blockers.append("旧采集逻辑尚未区分完成与数据有效")
        live_drift = options.get("live_drift")
        if isinstance(live_drift, dict) and live_drift.get("drifted") and not options.get("acknowledge_drift"):
            if live_drift.get("status") == "unreachable":
                blockers.append("无法连接真机核对程序漂移，请确认强行覆盖（acknowledge_drift=true）或恢复 OPC UA 连通后重试")
            else:
                blockers.append("真机程序存在现场漂移（DIAG_DB.sBuildIdentity 或块哈希与基线不一致），请确认覆盖（acknowledge_drift=true）")
    else:
        if not options.get("instance_name"):
            blockers.append("缺少已选择的仿真实例")
        if options.get("target_address"):
            blockers.append("仿真目标不能携带真机地址")
        if scope["unbound"]:
            messages.append("仿真需单独提供未绑定信号，不构成现场验收")
    normalized_options = dict(options)
    if "live_drift" in normalized_options:
        norm_drift = _normalize_drift_for_digest(normalized_options["live_drift"])
        if norm_drift is not None:
            normalized_options["live_drift"] = norm_drift
    if target == "device":
        normalized_options.setdefault("acknowledge_drift", False)
        normalized_options.setdefault("drift_endpoint", "")
    evidence = {
        "project_id": project_id,
        "job_id": job_id,
        "spec_hash": spec,
        "source": scope["source"],
        "review": scope["fingerprint"],
        "archive": receipt.get("archive_sha256"),
        "project_digest": current_digest,
        "target": target,
        "options": normalized_options,
        "unbound": scope["unbound"],
        "blockers": list(dict.fromkeys(blockers)),
        "notices": messages,
        "assumptions": assumptions,
        "project_path": str(project_path),
    }
    return {**evidence, "digest": bp._map_digest(evidence)}


def prepare(project_id, job_id, target, options):
    with bp._project_lock(project_id):
        report = inspect(project_id, job_id, target, options)
        if not report["blockers"]:
            token = secrets.token_urlsafe(32)
            with _lock:
                now = time.monotonic()
                for key in list(_tickets):
                    if _tickets[key][0] <= now:
                        del _tickets[key]
                while len(_tickets) >= _MAX_TICKETS:
                    oldest_key = min(_tickets, key=lambda k: _tickets[k][0])
                    del _tickets[oldest_key]
                _tickets[token] = (now + 300, report["digest"])
            report.update(ticket=token, expires_in=300)
        return report


def consume(project_id, job_id, target, options, token):
    with _lock:
        pending = _tickets.pop(token, None)
    if not pending or pending[0] <= time.monotonic():
        raise SpecError("未完成交付核对或确认已失效")
    report = inspect(project_id, job_id, target, options)
    if report["blockers"] or report["digest"] != pending[1] or pending[0] <= time.monotonic():
        raise SpecError("交付范围已变化，请重新核对")
    return report
