"""Read-only execution projections and explicit binding/target routing."""

from __future__ import annotations

import json
import os
from typing import Any


def compile_af(
    ws: Any,
    *,
    binding_id: str | None = None,
    target: str | None = None,
    binding: Any | None = None,
) -> tuple[str, dict[str, Any]]:
    """Compile workspace via explicit binding/target routing (legacy PLC_AF_TARGET fallback)."""
    from plc_engine.af.station.spec import SpecError
    from plc_engine.hardware.bindings import normalize_target

    resolved_binding = binding or (ws.get_binding(binding_id) if binding_id else None)
    bound_ws = ws

    if resolved_binding is not None:
        resolved_target: str = normalize_target(resolved_binding.target)
        if target is not None:
            try:
                explicit_target = normalize_target(target)
            except ValueError as exc:
                raise SpecError(f"未支持的工程目标 {target}") from exc
            if explicit_target != resolved_target:
                raise SpecError(
                    f"绑定 '{resolved_binding.binding_id}' 的目标是 {resolved_target}，与显式目标 {explicit_target} 冲突",
                    code="binding_target_conflict",
                )
        bound_ws = ws.with_binding(resolved_binding)
    elif target is not None:
        raw_target = target.strip().lower()
        if raw_target == "legacy":
            resolved_target = "legacy"
        else:
            try:
                resolved_target = normalize_target(raw_target)
            except ValueError as exc:
                raise SpecError(f"未支持的工程目标 {target}") from exc
    else:
        raw_env = os.getenv("PLC_AF_TARGET", "siemens").strip()
        if raw_env == "legacy":
            resolved_target = "legacy"
        else:
            try:
                resolved_target = normalize_target(raw_env)
            except ValueError as exc:
                raise SpecError(f"未支持的工程目标 {raw_env}") from exc

    if resolved_target == "legacy":
        from plc_engine.af.station.build import compile_workspace as af_compile

        return "legacy", af_compile(bound_ws)

    if resolved_target == "codesys":
        from . import codesys

        return "codesys", codesys.compile_workspace(bound_ws, binding=resolved_binding)

    if resolved_target == "inovance":
        from . import inovance

        return "inovance", inovance.compile_workspace(bound_ws, binding=resolved_binding)

    if resolved_target == "twincat3":
        from . import twincat3

        return "twincat3", twincat3.compile_workspace(bound_ws, binding=resolved_binding)

    if resolved_target != "siemens":
        raise SpecError(f"未支持的工程目标 {resolved_target}")

    from plc_engine.af.station.build import compile_workspace as af_compile

    bundle = af_compile(bound_ws)
    if resolved_binding is not None:
        bundle["manifest"]["binding_id"] = resolved_binding.binding_id
        bundle["manifest"]["target"] = "siemens"
        bundle["files"]["generated/manifest.json"] = (
            json.dumps(bundle["manifest"], ensure_ascii=False, indent=2) + "\n"
        )
    return "siemens", bundle


def compile_for_binding(ws: Any, binding_id: str) -> tuple[str, dict[str, Any]]:
    """Compile workspace deterministically for a named binding under bindings/<binding_id>.yaml."""
    return compile_af(ws, binding_id=binding_id)


def compile_all_bindings(ws: Any) -> dict[str, dict[str, Any]]:
    """Compile workspace independently for every configured binding in bindings/*.yaml."""
    results: dict[str, dict[str, Any]] = {}
    for bid in sorted(ws.bindings):
        target_name, bundle = compile_for_binding(ws, bid)
        results[bid] = {"target": target_name, "bundle": bundle}
    return results


def compile_workspace(
    ws: Any,
    *,
    binding_id: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    return compile_af(ws, binding_id=binding_id, target=target)[1]
