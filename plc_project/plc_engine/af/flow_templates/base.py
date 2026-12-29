"""Extensible Flow-Node Template registry and base contracts for AF V3.0."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol


@dataclass(frozen=True)
class CapabilityOption:
    key: str
    label: str
    kind: Literal["enum", "bool"]
    default: bool | str
    options: tuple[dict[str, str], ...] = ()
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
            "options": [dict(opt) for opt in self.options],
            "hint": self.hint,
        }


@dataclass(frozen=True)
class ParamField:
    key: str
    label: str
    type: Literal["int", "bool", "str"]
    default: int | bool | str
    unit: str = ""
    min: int | None = None
    max: int | None = None
    step: int | None = None
    hint: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "default": self.default,
            "unit": self.unit,
            "min": self.min,
            "max": self.max,
            "step": self.step,
            "hint": self.hint,
        }


@dataclass(frozen=True)
class HookSlotSpec:
    key: str
    label: str
    step_no: int
    description: str
    fields: tuple[dict[str, Any], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "step_no": self.step_no,
            "description": self.description,
            "fields": [dict(f) for f in self.fields],
        }


@dataclass(frozen=True)
class NameMatchRule:
    keywords: tuple[str, ...]
    weight: float = 1.0
    regex: str = ""
    profile_hints: dict[str, tuple[str, ...]] = field(default_factory=dict)
    anti_keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class FlowTemplateMatch:
    template_id: str
    template_name: str
    short_badge: str
    version: int
    confidence: float
    matched_keywords: tuple[str, ...]
    suggested_mode: str
    inferred_profile: dict[str, Any]
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "template_id": self.template_id,
            "template_name": self.template_name,
            "short_badge": self.short_badge,
            "version": self.version,
            "confidence": round(self.confidence, 3),
            "matched_keywords": list(self.matched_keywords),
            "suggested_mode": self.suggested_mode,
            "inferred_profile": dict(self.inferred_profile),
            "reason": self.reason,
        }


class FlowTemplateSpec(Protocol):
    id: str
    version: int
    name: str
    short_badge: str
    category: str
    description: str
    roles: tuple[str, ...]
    capabilities: tuple[CapabilityOption, ...]
    params: tuple[ParamField, ...]
    hooks: tuple[HookSlotSpec, ...]
    match_rules: NameMatchRule
    catalog_visible: bool
    is_custom: bool

    def default_profile(self) -> dict[str, Any]: ...
    def default_params(self) -> dict[str, Any]: ...
    def default_hooks(self) -> dict[str, dict[str, Any]]: ...
    def to_schema_dict(self) -> dict[str, Any]: ...
    def infer_profile(self, text: str) -> dict[str, Any]: ...
    def preview(self, *, name: str = "", mode: str = "pair", profile: dict[str, Any] | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def instantiate(
        self,
        files: dict[str, str],
        project_name: str,
        *,
        name: str = "",
        mode: str = "pair",
        station_id: str = "",
        hand_station: str = "",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
    ) -> dict[str, str]: ...
    def rebuild_station(
        self,
        files: dict[str, str],
        *,
        station_id: str,
        node_id: str,
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        hooks: dict[str, dict[str, Any]] | None = None,
        label: str | None = None,
        sync_peer: bool = True,
    ) -> dict[str, str]: ...


class FlowTemplateRegistry:
    """Extensible registry of standard reusable PLC process flow templates."""

    def __init__(self) -> None:
        self._templates: dict[str, FlowTemplateSpec] = {}

    def register(self, template: FlowTemplateSpec) -> FlowTemplateSpec:
        self._templates[template.id] = template
        return template

    def unregister(self, template_id: str) -> bool:
        return self._templates.pop(template_id, None) is not None

    def get(self, template_id: str) -> FlowTemplateSpec | None:
        return self._templates.get(template_id)

    def list_templates(self, *, include_subflows: bool = False) -> list[FlowTemplateSpec]:
        items = list(self._templates.values())
        if include_subflows:
            return items
        return [tpl for tpl in items if getattr(tpl, "catalog_visible", True)]

    def match_by_name(
        self,
        name: str,
        prompt: str = "",
        *,
        include_subflows: bool = False,
    ) -> list[FlowTemplateMatch]:
        text = f"{name or ''} {prompt or ''}".strip()
        if not text:
            return []
        low = text.lower()
        matches: list[FlowTemplateMatch] = []
        for tpl in self._templates.values():
            if not include_subflows and not getattr(tpl, "catalog_visible", True):
                continue
            rule = tpl.match_rules
            matched: list[str] = []
            score = 0.0
            for kw in rule.keywords:
                if kw.lower() in low:
                    matched.append(kw)
                    score += 0.38 if len(kw) >= 2 else 0.2
            if rule.regex:
                rx = re.search(rule.regex, text, re.IGNORECASE)
                if rx:
                    token = rx.group(0)
                    if token not in matched:
                        matched.append(token)
                    score += 0.45
            if not matched:
                continue
            anti_hits = sum(1 for ak in (getattr(rule, "anti_keywords", ()) or ()) if ak and ak.lower() in low)
            score = min(0.99, score * rule.weight)
            if anti_hits > 0:
                score = max(0.0, score - anti_hits * 0.30)
            if score <= 0.0:
                continue
            inferred = tpl.infer_profile(text)
            hint_desc = []
            if inferred.get("end_effector") == "vacuum":
                hint_desc.append("真空吸盘+破真空")
            if inferred.get("has_fixture") is True:
                hint_desc.append("带定位治具")
            if inferred.get("has_dock") is True:
                hint_desc.append("防尘盖/锁紧(Dock)")
            if inferred.get("has_tool_id") is True:
                hint_desc.append("ToolID识别")
            if inferred.get("exclusive_slot") is True:
                hint_desc.append("专属工具位")
            if inferred.get("controller") == "robot_job":
                hint_desc.append("机器人Job")
            if inferred.get("part_sensor") == "dual":
                hint_desc.append("有/无双传感")
            if inferred.get("force_guard") is True:
                hint_desc.append("接触力保护")
            reason = f"命中关键词「{'、'.join(matched[:4])}」"
            if hint_desc:
                reason += f"，自动识别能力：{' / '.join(hint_desc)}"
            roles = tuple(getattr(tpl, "roles", ("pair",)) or ("pair",))
            suggested_mode = "pair" if "pair" in roles else "station_only"
            matches.append(
                FlowTemplateMatch(
                    template_id=tpl.id,
                    template_name=tpl.name,
                    short_badge=tpl.short_badge,
                    version=tpl.version,
                    confidence=score,
                    matched_keywords=tuple(matched),
                    suggested_mode=suggested_mode,
                    inferred_profile=inferred,
                    reason=reason,
                )
            )
        matches.sort(
            key=lambda item: (
                1 if getattr(self._templates.get(item.template_id), "is_custom", False) else 0,
                item.confidence,
            ),
            reverse=True,
        )
        return matches


registry = FlowTemplateRegistry()


def preserve_user_step_splices(
    orig_steps: list[dict[str, Any]],
    regenerated_steps: list[dict[str, Any]],
    preserved_steps: list[dict[str, Any]],
) -> None:
    """Keep user-inserted out-of-range steps spliced into regenerated transitions."""
    preserved_nos = {int(s["step"]) for s in preserved_steps if isinstance(s, dict) and "step" in s}
    if not preserved_nos:
        return
    orig_by_no = {int(s["step"]): s for s in orig_steps if isinstance(s, dict) and "step" in s}
    for step_doc in regenerated_steps:
        if not isinstance(step_doc, dict) or "step" not in step_doc:
            continue
        orig = orig_by_no.get(int(step_doc["step"]))
        if not isinstance(orig, dict):
            continue
        orig_next = orig.get("next")
        if orig_next is not None and int(orig_next) in preserved_nos and step_doc.get("next") is not None:
            step_doc["next"] = int(orig_next)
        orig_when = orig.get("when") or []
        new_when = step_doc.get("when") or []
        for idx_w, branch in enumerate(new_when):
            if isinstance(branch, dict) and idx_w < len(orig_when) and isinstance(orig_when[idx_w], dict):
                og = orig_when[idx_w].get("goto")
                if og is not None and int(og) in preserved_nos and branch.get("goto") is not None:
                    branch["goto"] = int(og)
