"""Promote a reviewed counterexample into an immutable, project-local method."""

from __future__ import annotations

import uuid

from pydantic import BaseModel, ConfigDict, Field

from plc_engine.af.methods import feedback, library
from plc_engine.af.station.spec import SpecError, Workspace

from . import blueprint_projects as bp


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    spec_hash: str
    title: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=500)
    author: str = Field(min_length=1, max_length=80)
    station: str
    step: int
    instance: int | None = None
    samples: list[library.Case] = Field(min_length=1, max_length=12)


class Approval(BaseModel):
    spec_hash: str
    draft_id: str = Field(pattern="^[0-9a-f]{32}$")
    digest: str
    confirm: bool


def binding(target):
    return library.Binding(**{k: target.get(k) for k in library.Binding.model_fields})


def applicable(checks, item):
    saved = item["definition"].get("binding")
    return checks if not saved else [t for t in checks if binding(t).model_dump() == saved]


def blockers(ws, methods):
    bound = [m for m in methods if m["definition"].get("binding")]
    from plc_engine.af.methods.resources import ResourceCase, signature

    problems = []
    for item in methods:
        definition = item["definition"]
        if definition["check"] != "resource_recovery/1":
            continue
        for raw in definition["cases"]:
            case = ResourceCase.model_validate(raw)
            try:
                matches = signature(ws, case.scenario) == case.fingerprint
            except SpecError:
                matches = False
            if not matches:
                problems.append(
                    f"资源方法 {definition['title']} 的设备、接口或步骤已有变化，请重新复核"
                )
    if not bound:
        return problems
    checks = feedback.targets(ws)
    return problems + [
        f"工程方法 {item['definition']['title']} 的步骤、接线或判据已变化，请重新审查"
        for item in bound
        if not applicable(checks, item)
    ]


def pending(root, spec_hash):
    rows = []
    for path in (root / "method-drafts").glob("*.json"):
        record = bp._read(path)
        if not record or record.get("definition", {}).get("source") != spec_hash:
            continue
        rule = library.Method.model_validate(record["definition"])
        if rule.digest() != record.get("digest") or rule.approval != "draft":
            continue
        if (root / "methods" / f"{rule.id}.v{rule.version}.json").exists():
            continue
        rows.append(record)
    return sorted(rows, key=lambda row: row.get("created_at", ""), reverse=True)


def prepare(pid, body: Draft):
    with bp._project_lock(pid):
        root = bp._root(pid)
        if bp._read(root / "head.json")["spec_hash"] != body.spec_hash:
            raise SpecError("版本已变化")
        ws = Workspace.from_files(bp.version(pid, body.spec_hash)["files"])
        target = next(
            (
                t
                for t in feedback.targets(ws)
                if t["station"] == body.station
                and t["step"] == body.step
                and t.get("instance") == body.instance
            ),
            None,
        )
        if not target:
            raise SpecError("当前步骤没有可核对的双路判据")
        case = feedback.compare(body.samples, target["stable_ms"], target["mismatch_ms"])
        if case["divergence_ms"] is None:
            raise SpecError("该组输入不能区分两种规则，请增加能产生分歧的区间")
        key = "case_" + bp._map_digest([body.station, body.step, body.instance])[:20]
        latest = max(
            [x["version"] for x in library.lock(root) if x["scope"] == "project" and x["id"] == key]
            or [0]
        )
        draft = library.Method(
            id=key,
            version=latest + 1,
            title=body.title,
            author=body.author,
            source=body.spec_hash,
            scope=f"{target['name']} · 第 {body.step} 步",
            question="反馈条件改变后，原有判据是否仍然适用？",
            check="dual_feedback/1",
            diagnosis=body.reason,
            approval="draft",
            cases=body.samples,
            binding=binding(target),
        )
        record = {
            "draft_id": uuid.uuid4().hex,
            "digest": draft.digest(),
            "definition": draft.model_dump(),
            "outcome": case,
            "created_at": bp.station_workspace._now(),
        }
        bp._write(root / "method-drafts" / (record["draft_id"] + ".json"), record)
        return record


def approve(pid, body: Approval):
    with bp._project_lock(pid):
        root = bp._root(pid)
        path = root / "method-drafts" / (body.draft_id + ".json")
        saved = bp._read(path)
        if not saved or body.confirm is not True:
            raise SpecError("需要明确确认项目方法草案")
        rule = library.Method.model_validate(saved["definition"])
        if (
            body.digest != rule.digest()
            or rule.source != body.spec_hash
            or bp._read(root / "head.json")["spec_hash"] != body.spec_hash
        ):
            raise SpecError("方法或项目版本已变化，请重新生成草案")
        if rule.check == "resource_recovery/1":
            from .resource_review import Review, analyze

            for case in rule.cases:
                current = analyze(
                    pid,
                    Review(
                        spec_hash=body.spec_hash,
                        replay_id=case.replay_id,
                        scenario=case.scenario,
                        checkpoint=case.checkpoint,
                        expected_digest=saved["outcome"]["digest"],
                    ),
                )
                if (
                    current["evidence_hash"] != case.evidence_hash
                    or current["fingerprint"] != case.fingerprint
                ):
                    raise SpecError("原始证据或设备能力已变化，请重新分析")
        dest = root / "methods" / f"{rule.id}.v{rule.version}.json"
        if dest.exists() or not dest.resolve().is_relative_to(root.resolve()):
            raise SpecError("该版本已存在或目录无效")
        approved = rule.model_copy(update={"approval": "approved"})
        bp._write(dest, approved.model_dump())
        return {"available": library.lock(root), "id": rule.id, "version": rule.version}
