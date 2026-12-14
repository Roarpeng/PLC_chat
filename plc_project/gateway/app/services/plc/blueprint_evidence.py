"""Project-local records. The engineering decision is never a command to the controller."""

import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from plc_engine.af.methods import library, service
from plc_engine.af.station.spec import SpecError, Workspace

from . import blueprint_projects as bp


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    spec_hash: str
    owner: Literal["host", "controller"]
    reason: str = Field(min_length=1, max_length=500)
    events: list[service.Event] = Field(min_length=1, max_length=128)
    save: bool = False


def review(pid, body: Decision):
    with bp._project_lock(pid):
        root = bp._root(pid)
        ver = bp.version(pid, body.spec_hash)
        ws = Workspace.from_files(ver["files"])
        refs = ver.get("method_lock")
        methods = library.resolve(root, refs if refs is not None else library.lock(root))
        rule = next((m for m in methods if m["definition"]["check"] == "task_resume/1"), None)
        if not rule:
            raise SpecError("该版本没有续作核对方法")
        for i, event in enumerate(body.events, 1):
            station = ws.stations.get(event.instance)
            if station is None or station.reserved:
                raise SpecError(f"事件 {i} 必须引用当前版本已启用的工站实例")
            if event.kind in ("pause", "resume") and event.point not in {
                str(s.step) for s in station.steps
            }:
                raise SpecError(f"事件 {i} 的恢复点必须填写 {station.name} 的实际步号")
        result = {
            **body.model_dump(exclude={"save"}),
            "project_id": pid,
            "method": rule["ref"],
            "locked": refs is not None,
            **service.evaluate(body.events),
        }
        if body.save:
            if bp._read(root / "head.json")["spec_hash"] != body.spec_hash:
                raise SpecError("版本已变化，不能保存原版判断")
            result.update(id=uuid.uuid4().hex, created_at=bp.station_workspace._now())
            bp._write(root / "decisions" / (result["id"] + ".json"), result)
        return result


class Trial(BaseModel):
    """Record a human observation without claiming an automated acceptance."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    spec_hash: str
    phase: Literal["baseline", "method", "pilot", "handover"]
    observer: str = Field(min_length=1, max_length=80)
    exercise: str = Field(min_length=1, max_length=500)
    duration_seconds: int = Field(ge=1, le=86400, strict=True)
    help_count: int = Field(ge=0, le=1000, strict=True)
    clarification_count: int = Field(ge=0, le=1000, strict=True)
    finding: str = Field(min_length=1, max_length=1000)
    category: Literal["none", "template", "question", "evidence", "tool"]
    critical_omission: bool = Field(strict=True)


def trial(pid, body: Trial):
    with bp._project_lock(pid):
        root = bp._root(pid)
        bp.version(pid, body.spec_hash)
        if bp._read(root / "head.json")["spec_hash"] != body.spec_hash:
            raise SpecError("版本已变化，请重新核对交接目标")
        row = {
            **body.model_dump(),
            "project_id": pid,
            "id": uuid.uuid4().hex,
            "created_at": bp.station_workspace._now(),
            "status": "需重测" if body.critical_omission else "已记录，待复核",
        }
        bp._write(root / "trials" / (row["id"] + ".json"), row)
        return row


def _step_objects(ws):
    from .station_review import _scan_references

    refs = {}
    for key, source in _scan_references(ws).items():
        for use in source["uses"]:
            if use["step"] is None:
                continue
            sid = use["station"]
            row = {"ref": key, "provider": source["provider"], "kind": source["kind"], "pins": []}
            if source["kind"] == "Device":
                name = source["provider"].partition(".")[2]
                dev = ws.plans.get(sid, {}).get(name)
                if dev:
                    # Never claim which indexed device ran without a recorded index.
                    row["pins"] = [
                        {
                            "id": dev.device_ids[i],
                            "location": dev.locations[i],
                            "signals": [
                                {"key": v, "address": ws.cell.signals[v].address}
                                for v in pins.values()
                                if v in ws.cell.signals
                            ],
                        }
                        for i, pins in enumerate(dev.io)
                    ]
            refs.setdefault((sid, use["step"]), {})[key] = row
    return refs


def evidence(pid, spec):
    root = bp._root(pid)
    ver = bp.version(pid, spec)
    ws = Workspace.from_files(ver["files"])
    decisions = sorted(
        (
            x
            for x in (bp._read(p) for p in (root / "decisions").glob("*.json"))
            if x.get("spec_hash") == spec
        ),
        key=lambda x: x["created_at"],
        reverse=True,
    )
    versions = []
    origin = None
    current = ver
    while current and current["spec_hash"] not in versions:
        versions.append(current["spec_hash"])
        origin = bp._read(root / "sources" / (current["spec_hash"] + ".json"))
        if origin or not current.get("parent"):
            break
        current = bp.version(pid, current["parent"])
    if not origin and spec == bp._read(root / "head.json", {}).get("spec_hash"):
        from .blueprint_intake import get_intake_session

        session = get_intake_session(pid, root)
        origin = {
            "turns": session.get("source_turns")
            or [m for m in session.get("messages", []) if m.get("role") == "user"]
        }
    objects = _step_objects(ws)
    refs = [
        {
            "station": s.station,
            "name": s.name,
            "step": t.step,
            "caption": t.name,
            "quote": t.requirement,
            "objects": list(objects.get((s.station, t.step), {}).values()),
        }
        for s in ws.stations.values()
        for t in s.steps
        if t.requirement
    ]
    rows = []
    for turn in (origin or {}).get("turns", []):
        for sentence in re.split(r"[。！？；\n]+", turn["content"]):
            if not sentence.strip():
                continue
            rows.append(
                {
                    "text": sentence,
                    "choices": turn.get("selected_options", {}),
                    "questions": turn.get("questions", {}),
                    "matches": [
                        r for r in refs if r["quote"] in sentence or sentence in r["quote"]
                    ],
                }
            )
    from .resource_review import records as resource_records
    pins = ver.get("method_lock")
    available = library.lock(root)
    builds = [
        {
            "job_id": j["job_id"],
            "state": j["state"],
            "source": j.get("source_sha256"),
            "map_digest": j.get("monitor_map_sha256"),
            "receipt": {
                k: (j.get("receipt") or {}).get(k)
                for k in ("ok", "archive_sha256", "compile", "compile_after_reopen")
            },
        }
        for j in bp.jobs(pid)
        if j["spec_hash"] == spec
    ]
    trials = sorted(
        [
            item
            for path in (root / "trials").glob("*.json")
            if (item := bp._read(path)).get("spec_hash") == spec
        ],
        key=lambda x: x["created_at"],
        reverse=True,
    )
    replay_index = []
    for path in (root / "replays").glob("*.json"):
        row = bp._read(path)
        if row.get("base_spec_hash", row.get("spec_hash")) != spec:
            continue
        replay_index.append(
            {
                k: row.get(k)
                for k in (
                    "replay_id",
                    "created_at",
                    "scenario_sha256",
                    "candidate_spec_hash",
                    "scenario_name",
                )
            }
        )
    replay_index.sort(key=lambda x: x["created_at"], reverse=True)
    changes = []
    if pins:
        old_methods = library.resolve(root, pins)
        for entry in library.resolve(root, available):
            ref = entry["ref"]
            old = next(
                (
                    m
                    for m in old_methods
                    if m["ref"]["scope"] == ref["scope"] and m["ref"]["id"] == ref["id"]
                ),
                None,
            )
            if old and old["ref"] != ref:
                before, after = old["definition"], entry["definition"]
                changes.append(
                    {
                        "id": ref["id"],
                        "fields": {
                            k: [before.get(k), v] for k, v in after.items() if before.get(k) != v
                        },
                    }
                )
    return {
        "project_id": pid,
        "trials": trials,
        "resource_reviews":resource_records(root,spec),
        "replays": replay_index,
        "changes": changes,
        "spec_hash": spec,
        "source": ver.get("source_sha256"),
        "parent": ver.get("parent"),
        "methods": pins,
        "available": available,
        "decisions": decisions,
        "requirements": rows,
        "quotes": refs,
        "origin": (origin or {}).get("spec_hash"),
        "builds": builds,
        "unbound": [k for k, s in ws.cell.signals.items() if not s.address],
        "pending": ["独立交接", "PLC 现场验证", "西门子与第二目标的运行轨迹对照"],
    }


def remember(root, spec_hash, turns):
    path = root / "sources" / (spec_hash + ".json")
    if not path.exists():
        bp._write(
            path, {"spec_hash": spec_hash, "turns": [t for t in turns if t.get("role") == "user"]}
        )
