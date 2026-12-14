"""Version-bound, offline-only shared resource and checkpoint reviews."""

from __future__ import annotations

import uuid

from pydantic import Field

from plc_engine.af.methods import library
from plc_engine.af.methods import resources as engine
from plc_engine.af.station.spec import SpecError, Workspace

from . import blueprint_projects as bp
from . import method_cases, mode_analysis


class Review(engine.Strict):
    spec_hash: str
    replay_id: str = Field(pattern="^[0-9a-f]{32}$")
    scenario: engine.Scenario
    checkpoint: engine.Checkpoint | None = None
    expected_digest: str = ""


class SaveMethod(Review):
    author: str = Field(min_length=1, max_length=80)
    title: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=500)


def _load(pid, spec):
    root = bp._root(pid)
    ver = bp.version(pid, spec)
    if bp._read(root / "head.json")["spec_hash"] != spec:
        raise SpecError("版本已变化，请重新核对资源和断点")
    return root, ver, Workspace.from_files(ver["files"])


def records(root, spec):
    return sorted(
        [
            item
            for path in (root / "resource-reviews").glob("*.json")
            if (item := bp._read(path)).get("spec_hash") == spec
        ],
        key=lambda r: r["created_at"],
        reverse=True,
    )


def options(pid, spec):
    root, ver, ws = _load(pid, spec)
    methods = library.resolve(root, ver.get("method_lock") or [])
    locked = [
        {"ref": item["ref"], "title": item["definition"]["title"], "case": c}
        for item in methods
        if item["definition"]["check"] == "resource_recovery/1"
        for c in item["definition"]["cases"]
    ]
    drafts = [
        r
        for r in method_cases.pending(root, spec)
        if r["definition"]["check"] == "resource_recovery/1"
    ]
    return {
        "devices": engine.catalog(ws),
        "commands": list(mode_analysis.commands(ws).values()) if ws.coordination else [],
        "replays": bp.analysis_history(pid, spec),
        "saved": records(root, spec),
        "locked": locked,
        "drafts": drafts,
    }


def analyze(pid, body: Review):
    _root, _ver, ws = _load(pid, body.spec_hash)
    trace = bp.analysis_trace(pid, body.spec_hash, body.replay_id)
    frames = trace["trace"]
    report = engine.analyze(ws, body.scenario, frames)
    if body.checkpoint:
        report["recovery"] = engine.recover(ws, body.scenario, frames, report, body.checkpoint)
    report["evidence_hash"] = engine.digest(frames)
    report["digest"] = engine.digest(
        [
            pid,
            body.spec_hash,
            body.replay_id,
            report["evidence_hash"],
            report["fingerprint"],
            body.checkpoint.model_dump() if body.checkpoint else None,
            report.get("recovery"),
            report["events"],
        ]
    )
    if body.expected_digest and report["digest"] != body.expected_digest:
        raise SpecError("证据或分析范围已变化，请重新分析")
    return report


def save(pid, body: Review, *, method=False):
    with bp._project_lock(pid):
        if not body.expected_digest:
            raise SpecError("请先分析并核对结果")
        report = analyze(pid, body)
        root = bp._root(pid)
        config = body.model_dump(include={"spec_hash", "replay_id", "scenario", "checkpoint"})
        summary = {k: report[k] for k in ("fingerprint", "evidence_hash", "digest", "hypothetical")}
        summary.update(
            {
                k: next((e["scan"] for e in report["events"] if e["kind"] == k), None)
                for k in ("conflict", "waiting", "unknown", "competing")
            }
        )
        summary["recovery"] = report.get("recovery")
        if not method:
            record = {
                **config,
                **summary,
                "project_id": pid,
                "created_at": bp.station_workspace._now(),
                "id": report["digest"],
            }
            dest = root / "resource-reviews" / (record["id"] + ".json")
            if dest.exists():
                return bp._read(dest)
            bp._write(dest, record)
            return record
        if not isinstance(body, SaveMethod):
            raise SpecError("缺少方法说明")
        case = engine.ResourceCase(
            scenario=body.scenario,
            checkpoint=body.checkpoint,
            label=body.title,
            replay_id=body.replay_id,
            fingerprint=report["fingerprint"],
            evidence_hash=report["evidence_hash"],
        )
        names = sorted(r.name for r in body.scenario.resources)
        key = "zone_" + engine.digest(names)[:20]
        latest = max(
            [r["version"] for r in library.lock(root) if r["scope"] == "project" and r["id"] == key]
            or [0]
        )
        draft = library.Method(
            id=key,
            version=latest + 1,
            title=body.title,
            author=body.author,
            source=body.spec_hash,
            scope="、".join(names),
            question="占用方是否已释放，恢复依据是否仍有效？",
            check="resource_recovery/1",
            diagnosis=body.reason,
            approval="draft",
            cases=[case],
        )
        record = {
            "draft_id": uuid.uuid4().hex,
            "digest": draft.digest(),
            "definition": draft.model_dump(),
            "outcome": summary,
            "created_at": bp.station_workspace._now(),
        }
        bp._write(root / "method-drafts" / (record["draft_id"] + ".json"), record)
        return record
