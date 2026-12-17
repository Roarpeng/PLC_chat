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
from .station_templates import (
    STANDARD_GENERAL_WORK_STATION_TEMPLATE,
    STANDARD_PICK_PLACE_STATION_TEMPLATE,
    CustomStationTemplate,
    register_station_templates,
)
from .tool_rest import (
    STANDARD_TOOL_REST_STATION_TEMPLATE,
    TOOL_REST_COMPONENTS,
    TOOL_REST_PROBLEMS,
    format_tool_rest_error_id,
)

register_pick_place_templates()
register_station_templates()


def list_templates(*, include_subflows: bool = False) -> list[dict[str, Any]]:
    return [tpl.to_schema_dict() for tpl in registry.list_templates(include_subflows=include_subflows)]


def get_template(template_id: str) -> FlowTemplateSpec | None:
    return registry.get(template_id)


def unregister_template(template_id: str) -> bool:
    return registry.unregister(template_id)


def match_templates_by_name(
    name: str,
    prompt: str = "",
    *,
    include_subflows: bool = False,
) -> list[dict[str, Any]]:
    return [m.to_dict() for m in registry.match_by_name(name, prompt, include_subflows=include_subflows)]


__all__ = [
    "CapabilityOption",
    "CustomStationTemplate",
    "FlowTemplateMatch",
    "FlowTemplateRegistry",
    "FlowTemplateSpec",
    "HookSlotSpec",
    "NameMatchRule",
    "ParamField",
    "STANDARD_GENERAL_WORK_STATION_TEMPLATE",
    "STANDARD_PICK_PLACE_STATION_TEMPLATE",
    "STANDARD_PICK_TEMPLATE",
    "STANDARD_PLACE_TEMPLATE",
    "STANDARD_TOOL_REST_STATION_TEMPLATE",
    "TOOL_REST_COMPONENTS",
    "TOOL_REST_PROBLEMS",
    "format_tool_rest_error_id",
    "get_template",
    "list_templates",
    "match_templates_by_name",
    "registry",
    "unregister_template",
]
