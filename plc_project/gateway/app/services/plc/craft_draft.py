"""Backward-compatible facade for the modularized CraftSpec whiteboard package."""
from __future__ import annotations

import copy
from typing import Any

from .craft import (
    DEFAULT_INTERLOCKS,
    STANDARD_NODES,
    apply_craft_draft_patch as _apply_patch,
    compile_draft_to_workspace_files,
    compute_flow_hints,
    flows_from_workflow,
    normalize_step,
    parse_arrow_flows,
    stations_from_spec,
    suggest_nodes_from_text,
)

__all__ = [
    "STANDARD_NODES",
    "apply_craft_draft_patch",
    "build_craft_draft",
    "compile_draft_to_workspace_files",
    "compute_flow_hints",
    "normalize_step",
    "parse_arrow_flows",
    "suggest_nodes_from_text",
]


def build_craft_draft(
    spec: dict[str, Any],
    combined_prompt: str,
    assumptions: list[dict[str, Any]] | None = None,
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """Assemble the live editable CraftSpec whiteboard state."""
    override = spec.get("craft_draft_override") if isinstance(spec.get("craft_draft_override"), dict) else {}

    stations = copy.deepcopy(override["stations"]) if isinstance(override.get("stations"), list) else stations_from_spec(spec)
    if isinstance(override.get("flows"), list):
        flows = [
            {
                "id": str(fl.get("id") or f"flow_{f_idx}"),
                "title": str(fl.get("title") or f"流程 {f_idx}"),
                "steps": [
                    normalize_step(st, f"f{f_idx}_s{s_idx}")
                    for s_idx, st in enumerate(fl.get("steps") or [], 1)
                    if isinstance(st, dict) and str(st.get("label") or "").strip()
                ],
            }
            for f_idx, fl in enumerate(override["flows"], 1)
            if isinstance(fl, dict)
        ]
    else:
        parsed_flows = parse_arrow_flows(combined_prompt)
        flows = parsed_flows if parsed_flows else flows_from_workflow(spec)

    if isinstance(override.get("interlocks"), list):
        interlocks = copy.deepcopy(override["interlocks"])
    else:
        interlocks = [dict(item) for item in DEFAULT_INTERLOCKS]
        safety = spec.get("safety") or {}
        if safety.get("fault_reaction"):
            for item in interlocks:
                if item["id"] == "il_power_resume":
                    item["status"] = "confirmed"

    safety_spec = spec.get("safety") or {}
    fault_reaction_confirmed = bool(safety_spec.get("fault_reaction"))
    if isinstance(override.get("safety"), dict):
        safety_summary = copy.deepcopy(override["safety"])
        safety_summary.setdefault("fault_reaction_confirmed", fault_reaction_confirmed)
    else:
        safety_summary = {
            "fault_reaction": safety_spec.get("fault_reaction") or "stop",
            "fault_reaction_confirmed": fault_reaction_confirmed,
            "recovery_mode": "review_reset",
            "estop_readonly": True,
            "debounce_ms": 200,
            "default_timeout_ms": 5000,
        }

    return {
        "schema": "opencontrol-craft-draft/2",
        "stations": stations,
        "flows": flows,
        "hints": compute_flow_hints(flows),
        "standard_nodes": list(STANDARD_NODES),
        "interlocks": interlocks,
        "safety": safety_summary,
        "assumptions_count": len(assumptions or []),
        "warnings": list(warnings or []),
    }


def apply_craft_draft_patch(spec: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    return _apply_patch(spec, patch, parse_arrow_flows)
