"""Resolve immutable review references without using the project name as identity."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..station.spec import SpecError
from .service import InstanceCheck, Trace
from .resources import ResourceCase


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    label: str
    a: bool | None
    b: bool | None
    duration_ms: int = Field(gt=0, le=86400000)


class Binding(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    station: str
    step: int
    instance: int | None = None
    inputs: list[str]
    rule: Literal["either", "both"]
    stable_ms: int
    mismatch_ms: int | None = None


class Method(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)
    id: str = Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")
    version: int = Field(ge=1)
    title: str
    author: str
    source: str
    scope: str
    question: str
    check: Literal["dual_feedback/1", "instance_identity/1", "task_resume/1", "resource_recovery/1"]
    diagnosis: str
    approval: Literal["approved", "draft"]
    binding: Binding | None = None
    cases: list[Case | InstanceCheck | Trace | ResourceCase] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def validate_examples(self):
        model = {
            "dual_feedback/1": Case,
            "instance_identity/1": InstanceCheck,
            "task_resume/1": Trace,
            "resource_recovery/1": ResourceCase,
        }[self.check]
        if not all(isinstance(case, model) for case in self.cases):
            raise ValueError("案例与方法类型不一致")
        return self

    def digest(self) -> str:
        # Preserve the exact digest of pre-binding method files (including null observations).
        data = json.dumps(
            self.model_dump(exclude={"binding"} if self.binding is None else set()),
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(data.encode()).hexdigest()


CATALOG = Path(__file__).parent / "catalog"


def _entries(project: Path, scope: str):
    folder = CATALOG if scope == "shared" else project / "methods"
    if scope == "project" and not folder.resolve().is_relative_to(project.resolve()):
        raise SpecError("工程方法目录不属于当前项目", code="method_scope")
    for file in sorted(folder.glob("*.json")):
        if not file.resolve().is_relative_to(folder.resolve()):
            raise SpecError("工程方法引用越界", code="method_scope")
        try:
            entry = Method.model_validate_json(file.read_bytes())
        except (ValidationError, OSError) as exc:
            raise SpecError(f"无法读取工程方法 {file.name}", code="method_invalid") from exc
        if entry.approval == "approved":
            yield entry


def lock(project: Path) -> list[dict]:
    refs = []
    for scope in ("shared", "project"):
        latest = {}
        seen = set()
        for rule in _entries(project, scope):
            if (rule.id, rule.version) in seen:
                raise SpecError(
                    f"重复的工程方法 {rule.id} v{rule.version}", code="method_duplicate"
                )
            seen.add((rule.id, rule.version))
            if rule.id not in latest or rule.version > latest[rule.id].version:
                latest[rule.id] = rule
        if scope == "shared" and "dual_feedback" not in latest:
            raise SpecError("缺少内置工程方法 dual_feedback", code="method_missing")
        refs.extend(
            {"id": rule.id, "version": rule.version, "scope": scope, "sha256": rule.digest()}
            for rule in latest.values()
        )
    return refs


def resolve(project: Path, refs: list[dict]) -> list[dict]:
    """Resolve by exact version AND content. No substitution when an old file is missing."""
    catalog = {}
    for scope in ("shared", "project"):
        for rule in _entries(project, scope):
            key = (scope, rule.id, rule.version)
            if key in catalog:
                raise SpecError(
                    f"重复的工程方法 {rule.id} v{rule.version}", code="method_duplicate"
                )
            catalog[key] = rule
    resolved = []
    for ref in refs:
        key = (ref["scope"], ref["id"], ref["version"])
        rule = catalog.get(key)
        if rule is None or rule.digest() != ref["sha256"]:
            reason = "缺少" if rule is None else "内容已变化"
            raise SpecError(
                f"工程方法 {key[1]} v{key[2]} {reason}，请恢复原版本。", code="method_unavailable"
            )
        resolved.append({"ref": ref, "definition": rule.model_dump()})
    return resolved
