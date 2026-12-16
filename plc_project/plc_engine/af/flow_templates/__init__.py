"""Extensible library of AF V3.0 Standard Flow-Node Templates."""
from __future__ import annotations

from typing import Any

from .base import (
    CapabilityOption,
    FlowTemplateMatch,
    FlowTemplateRegistry,
    FlowTemplateSpec,
    HookSlotSpec,
    NameMatchRule,
    ParamField,
    registry,
)
from .pick_place import (
    STANDARD_PICK_TEMPLATE,
    STANDARD_PLACE_TEMPLATE,
    register_pick_place_templates,
)

register_pick_place_templates()


def list_templates() -> list[dict[str, Any]]:
    return [tpl.to_schema_dict() for tpl in registry.list_templates()]


def get_template(template_id: str) -> FlowTemplateSpec | None:
    return registry.get(template_id)


def match_templates_by_name(name: str, prompt: str = "") -> list[dict[str, Any]]:
    return [m.to_dict() for m in registry.match_by_name(name, prompt)]


__all__ = [
    "CapabilityOption",
    "FlowTemplateMatch",
    "FlowTemplateRegistry",
    "FlowTemplateSpec",
    "HookSlotSpec",
    "NameMatchRule",
    "ParamField",
    "STANDARD_PICK_TEMPLATE",
    "STANDARD_PLACE_TEMPLATE",
    "get_template",
    "list_templates",
    "match_templates_by_name",
    "registry",
]
