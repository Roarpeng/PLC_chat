"""openControl MCP Server (mcp 2.x MCPServer: stdio & FastAPI Streamable HTTP).

Exposes 4 read-only MCP Resources and 13 cohesive MCP Tools routed through
``agents.plc.bridge.AutoBridgeClient`` (HTTP when gateway is live, direct ASGI
fallback when offline), while enforcing No-Codegen and LLM secret-masking rules.
"""
from __future__ import annotations

import base64
import json
import threading
from types import SimpleNamespace
from typing import Any, Literal

import anyio
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from agents.plc.bridge import AutoBridgeClient, BridgeError

_API_PREFIX = "/api/v1/plc/af-workspace"
_LLM_PREFIX = "/api/v1/plc/llm"
_SECRET_KEYS = frozenset({"api_key", "secret", "password", "token", "access_token", "refresh_token"})


def _redact_secrets(value: Any) -> Any:
    """Recursively strip/mask any accidental plaintext secret fields."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            if str(key).lower() in _SECRET_KEYS:
                if item:
                    cleaned[key] = "****"
                continue
            cleaned[key] = _redact_secrets(item)
        return cleaned
    if isinstance(value, list):
        return [_redact_secrets(item) for item in value]
    return value


def _require_str(value: str | None, field_name: str, action: str) -> str:
    text = (value or "").strip()
    if not text:
        raise ToolError(f"Action {action!r} requires non-empty parameter {field_name!r}.")
    return text


def _ok(action: str, data: Any, **extra: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": True, "action": action, "data": data}
    payload.update(extra)
    return payload


def _bridge_err(action: str, exc: BridgeError) -> dict[str, Any]:
    return {"ok": False, "action": action, "error": exc.to_dict()}


def _default_transport_security() -> TransportSecuritySettings:
    """Localhost + ASGI test-client safe DNS rebinding protection."""
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "127.0.0.1",
            "127.0.0.1:*",
            "localhost",
            "localhost:*",
            "[::1]",
            "[::1]:*",
            "testserver",
            "testserver:*",
            "testclient",
            "testclient:*",
        ],
        allowed_origins=[
            "http://127.0.0.1",
            "http://127.0.0.1:*",
            "http://localhost",
            "http://localhost:*",
            "http://[::1]",
            "http://[::1]:*",
            "http://testserver",
            "http://testserver:*",
            "http://testclient",
            "http://testclient:*",
        ],
    )


def create_mcp_server(
    *,
    bridge_client: AutoBridgeClient | None = None,
    mode: Literal["auto", "http", "direct"] = "auto",
    gateway_url: str = "",
    api_key: str = "",
) -> MCPServer[Any]:
    """Build and configure the openControl MCPServer with 4 resources and 13 tools."""
    mcp = MCPServer(
        name="openControl",
        title="openControl PLC Engineering Platform",
        description=(
            "Vendor-neutral Automation Framework (AF) PLC engineering MCP server "
            "for Siemens TIA V19 and standard CODESYS V3.5."
        ),
        instructions=(
            "Use oc_* tools to inspect catalogs, draft/edit AF station blueprints, "
            "bind IO/DB/hardware targets, replay scans, run engineering audits, "
            "and export deterministic artifacts. Never author raw SCL/ST/XML directly."
        ),
        version="0.1.0",
        log_level=None,
    )

    bridge_lock = threading.Lock()
    bridge_holder: dict[str, AutoBridgeClient | None] = {"client": bridge_client}

    def _get_bridge() -> AutoBridgeClient:
        with bridge_lock:
            client = bridge_holder["client"]
            if client is None:
                client = AutoBridgeClient(
                    mode=mode,
                    gateway_url=gateway_url,
                    api_key=api_key,
                )
                bridge_holder["client"] = client
            return client

    async def _req(
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        files: Any = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        def _do() -> dict[str, Any]:
            return _get_bridge().request(
                method,
                path,
                params=params,
                json_body=json_body,
                files=files,
                data=data,
            )

        return await anyio.to_thread.run_sync(_do)

    async def _get_or_create_conversation(project_id: str, title: str = "MCP 协同会话") -> str:
        convs = await _req("GET", f"{_API_PREFIX}/projects/{project_id}/conversations")
        items = convs.get("conversations") or []
        for item in items:
            if isinstance(item, dict) and item.get("status", "open") == "open" and item.get("id"):
                return str(item["id"])
        created = await _req(
            "POST",
            f"{_API_PREFIX}/projects/{project_id}/conversations",
            json_body={"title": title, "scope": "project"},
        )
        return str(created["id"])

    async def _resolve_spec_hash(project_id: str, spec_hash: str | None) -> str:
        if spec_hash and spec_hash.strip():
            return spec_hash.strip()
        proj = await _req("GET", f"{_API_PREFIX}/projects/{project_id}")
        resolved = str(proj.get("spec_hash") or "").strip()
        if not resolved:
            raise ToolError(f"Project {project_id!r} has no compiled spec_hash yet.")
        return resolved

    async def _propose_and_apply(
        project_id: str,
        operation: dict[str, Any],
        *,
        conversation_id: str | None = None,
        base_hash: str | None = None,
        auto_apply: bool = True,
        confirm_safety: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        cid = (conversation_id or "").strip() or await _get_or_create_conversation(project_id)
        head = (base_hash or "").strip() or (
            str((await _req("GET", f"{_API_PREFIX}/projects/{project_id}")).get("spec_hash") or "")
        )
        prop = await _req(
            "POST",
            f"{_API_PREFIX}/projects/{project_id}/proposals",
            json_body={"conversation_id": cid, "base_hash": head, "operation": operation},
        )
        if not auto_apply or prop.get("kind") != "proposal" or not prop.get("proposal_id"):
            return {"conversation_id": cid, "proposal": prop, "applied": None}
        applied = await _req(
            "POST",
            f"{_API_PREFIX}/projects/{project_id}/proposals/{cid}/{prop['proposal_id']}/apply",
            json_body={
                "confirm_safety": confirm_safety,
                "safety_ack_reason": safety_ack_reason,
                "confirmed_by": confirmed_by,
            },
        )
        return {"conversation_id": cid, "proposal": prop, "applied": applied}

    def _device_catalog_rows(query: str = "") -> list[dict[str, Any]]:
        from gateway.app.services.plc import synthesizer_catalog

        q = query.strip().lower()
        rows: list[dict[str, Any]] = []
        for pat in synthesizer_catalog._DEVICE_PATTERNS:
            entry = {
                "driver": pat["driver"],
                "default_id": pat.get("default_id", ""),
                "default_label": pat.get("default_label", ""),
                "component": pat.get("component", ""),
                "keywords": list(pat.get("keywords") or ()),
                "signals": list(pat.get("signals") or ()),
                "services": list(pat.get("services") or ()),
            }
            if q:
                haystack = " ".join([
                    str(entry["driver"]),
                    str(entry["default_label"]),
                    str(entry["component"]),
                    " ".join(str(k) for k in entry["keywords"]),
                ]).lower()
                if q not in haystack:
                    continue
            rows.append(entry)
        return rows

    def _craft_schema_payload() -> dict[str, Any]:
        from gateway.app.services.plc.craft.model import (
            DEFAULT_INTERLOCKS,
            STANDARD_NODES,
            VALID_KINDS,
            VALID_ON_FAIL,
        )

        return {
            "schema": "opencontrol-craft-draft/2",
            "valid_kinds": sorted(VALID_KINDS),
            "valid_on_fail": sorted(VALID_ON_FAIL),
            "standard_nodes": list(STANDARD_NODES),
            "default_interlocks": list(DEFAULT_INTERLOCKS),
        }

    # ------------------------------------------------------------------ 4 Read-Only Resources

    @mcp.resource(
        "opencontrol://catalog",
        name="catalog",
        title="openControl Device, Flow Template & Hardware Catalog",
        description="Read-only catalog of AF driver devices, station/flow templates, custom templates, and controllers.",
        mime_type="application/json",
    )
    async def resource_catalog() -> str:
        flow_res = await _req("GET", f"{_API_PREFIX}/flow-templates", params={"include_subflows": True})
        custom_res = await _req("GET", f"{_API_PREFIX}/flow-templates/custom")
        hw_res = await _req("GET", f"{_API_PREFIX}/hardware/catalog")
        payload = {
            "devices": _device_catalog_rows(),
            "flow_templates": flow_res.get("templates") or [],
            "custom_flow_templates": custom_res.get("templates") or [],
            "controllers": hw_res.get("controllers") or [],
            "craft_schema": _craft_schema_payload(),
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @mcp.resource(
        "opencontrol://llm/status",
        name="llm_status",
        title="openControl LLM Status (Masked)",
        description="Read-only active LLM status, presets, and masked provider profiles (secrets never exposed).",
        mime_type="application/json",
    )
    async def resource_llm_status() -> str:
        nl_status = await _req("GET", f"{_API_PREFIX}/llm/status")
        presets_data: dict[str, Any] = {}
        providers_data: dict[str, Any] = {}
        try:
            presets_data = await _req("GET", f"{_LLM_PREFIX}/presets")
        except BridgeError:
            presets_data = {"presets": []}
        try:
            providers_data = await _req("GET", f"{_LLM_PREFIX}/providers")
        except BridgeError:
            providers_data = {"providers": []}
        payload = _redact_secrets({
            "status": nl_status,
            "presets": presets_data.get("presets") or [],
            "providers": providers_data.get("providers") or [],
            "active_provider_id": providers_data.get("active_provider_id", ""),
            "role_bindings": providers_data.get("role_bindings") or {},
        })
        return json.dumps(payload, ensure_ascii=False, indent=2)

    @mcp.resource(
        "opencontrol://projects/{project_id}/spec",
        name="project_spec",
        title="Project AF Station Spec Snapshot",
        description="Read-only snapshot of an openControl project's compiled AF stations, signals, links, and spec_hash.",
        mime_type="application/json",
    )
    async def resource_project_spec(project_id: str) -> str:
        proj = await _req("GET", f"{_API_PREFIX}/projects/{project_id}")
        snapshot = {
            "project_id": proj.get("project_id", project_id),
            "name": proj.get("name", ""),
            "source": proj.get("source", ""),
            "spec_hash": proj.get("spec_hash", ""),
            "source_sha256": proj.get("source_sha256", ""),
            "release_blockers": proj.get("release_blockers") or [],
            "assumptions": proj.get("assumptions") or [],
            "project": proj.get("project") or {},
            "af_manifest": proj.get("af_manifest"),
        }
        return json.dumps(snapshot, ensure_ascii=False, indent=2)

    @mcp.resource(
        "opencontrol://projects/{project_id}/evidence",
        name="project_evidence",
        title="Project Engineering Audit Evidence Summary",
        description="Read-only audit evidence, trial warnings, replay summaries, and pending verification items.",
        mime_type="application/json",
    )
    async def resource_project_evidence(project_id: str) -> str:
        proj = await _req("GET", f"{_API_PREFIX}/projects/{project_id}")
        spec_hash = str(proj.get("spec_hash") or "").strip()
        if not spec_hash:
            payload = {
                "project_id": project_id,
                "spec_hash": "",
                "pending": ["项目尚无已编译蓝图规格"],
                "trials": [],
                "replays": [],
                "builds": [],
                "decisions": [],
            }
        else:
            payload = await _req(
                "GET",
                f"{_API_PREFIX}/projects/{project_id}/evidence",
                params={"spec_hash": spec_hash},
            )
        return json.dumps(payload, ensure_ascii=False, indent=2)

    # ------------------------------------------------------------------ 13 Cohesive Tools

    @mcp.tool(
        name="oc_project_manage",
        description=(
            "Manage openControl projects: list, create (blank/kuka/yaml/tia), get, delete, "
            "restore from trash, or list_trash."
        ),
    )
    async def oc_project_manage(
        action: Literal["list", "create", "get", "delete", "restore", "list_trash"],
        project_id: str | None = None,
        name: str | None = None,
        source: Literal["blank", "kuka", "yaml", "tia"] = "blank",
        files: dict[str, str] | None = None,
        canvas: dict[str, Any] | None = None,
        xml_files: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        try:
            if action == "list":
                return _ok(action, await _req("GET", f"{_API_PREFIX}/projects"))
            if action == "list_trash":
                return _ok(action, await _req("GET", f"{_API_PREFIX}/projects/trash"))
            if action == "create":
                clean_name = _require_str(name, "name", action)
                body: dict[str, Any] = {"name": clean_name, "source": source}
                if files is not None:
                    body["files"] = files
                if canvas is not None:
                    body["canvas"] = canvas
                if xml_files is not None:
                    body["xml_files"] = xml_files
                return _ok(action, await _req("POST", f"{_API_PREFIX}/projects", json_body=body))
            pid = _require_str(project_id, "project_id", action)
            if action == "get":
                return _ok(action, await _req("GET", f"{_API_PREFIX}/projects/{pid}"))
            if action == "delete":
                return _ok(action, await _req("DELETE", f"{_API_PREFIX}/projects/{pid}"))
            if action == "restore":
                return _ok(action, await _req("POST", f"{_API_PREFIX}/projects/{pid}/restore"))
            raise ToolError(f"Unsupported oc_project_manage action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_project_import",
        description=(
            "Import TIA Portal XML / canvas / AF files into an openControl project (`import_tia`), "
            "or convert an imported TIA block into an editable AF station (`convert_imported_object`)."
        ),
    )
    async def oc_project_import(
        action: Literal["import_tia", "convert_imported_object"],
        project_id: str | None = None,
        name: str | None = None,
        xml_files: dict[str, str] | None = None,
        canvas: dict[str, Any] | None = None,
        af_files: dict[str, str] | None = None,
        block_name: str | None = None,
        station_name: str = "",
        confirm_safety: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        try:
            if action == "import_tia":
                clean_name = _require_str(name, "name", action)
                body: dict[str, Any] = {"name": clean_name}
                if xml_files is not None:
                    body["xml_files"] = xml_files
                if canvas is not None:
                    body["canvas"] = canvas
                if af_files is not None:
                    body["af_files"] = af_files
                return _ok(action, await _req("POST", f"{_API_PREFIX}/projects/import-tia", json_body=body))
            if action == "convert_imported_object":
                pid = _require_str(project_id, "project_id", action)
                blk = _require_str(block_name, "block_name", action)
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/imported-objects/{blk}/convert-station",
                        json_body={
                            "station_name": station_name,
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    ),
                )
            raise ToolError(f"Unsupported oc_project_import action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_catalog_lookup",
        description=(
            "Inspect read-only catalogs: AF driver `devices`, standard/custom `flow_templates`, "
            "`craft_schema` whiteboard model, and supported PLC `hardware_catalog` controllers."
        ),
    )
    async def oc_catalog_lookup(
        action: Literal["devices", "flow_templates", "craft_schema", "hardware_catalog"],
        include_subflows: bool = False,
        include_custom: bool = True,
        query: str = "",
    ) -> dict[str, Any]:
        try:
            if action == "devices":
                devices = _device_catalog_rows(query=query)
                return _ok(action, {"devices": devices, "count": len(devices)})
            if action == "flow_templates":
                res = await _req(
                    "GET",
                    f"{_API_PREFIX}/flow-templates",
                    params={"include_subflows": include_subflows},
                )
                data: dict[str, Any] = {"templates": res.get("templates") or []}
                if include_custom:
                    custom = await _req("GET", f"{_API_PREFIX}/flow-templates/custom")
                    data["custom_templates"] = custom.get("templates") or []
                if query.strip():
                    matched = await _req(
                        "POST",
                        f"{_API_PREFIX}/flow-templates/match",
                        params={"include_subflows": include_subflows},
                        json_body={"name": query, "prompt": query},
                    )
                    data["matched"] = matched
                return _ok(action, data)
            if action == "craft_schema":
                flow_res = await _req("GET", f"{_API_PREFIX}/flow-templates")
                return _ok(
                    action,
                    {
                        **_craft_schema_payload(),
                        "flow_templates": flow_res.get("templates") or [],
                    },
                )
            if action == "hardware_catalog":
                return _ok(action, await _req("GET", f"{_API_PREFIX}/hardware/catalog"))
            raise ToolError(f"Unsupported oc_catalog_lookup action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_craft_draft",
        description=(
            "Drive Step 1 craft intake and whiteboard synthesis: `intake_turn` (conversational/deterministic), "
            "`patch_draft` (direct CraftSpec whiteboard update), or `generate_from_draft` (compile to AF V3.0)."
        ),
    )
    async def oc_craft_draft(
        action: Literal["intake_turn", "patch_draft", "generate_from_draft"],
        project_id: str,
        message: str = "",
        selected_options: dict[str, str] | None = None,
        use_llm: bool = True,
        require_llm: bool = False,
        patch: dict[str, Any] | None = None,
        prompt: str = "",
        answers: dict[str, Any] | None = None,
        plan: dict[str, Any] | None = None,
        auto_bind_io: bool = True,
        auto_apply_flow_templates: bool = True,
        allow_partial_intake: bool = False,
        assumptions: list[dict[str, Any]] | None = None,
        label: str = "MCP 生成蓝图",
        commit_whiteboard: bool = False,
        confirm_safety: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "intake_turn":
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/blueprint/intake/turn",
                        json_body={
                            "message": message,
                            "selected_options": selected_options or {},
                            "use_llm": use_llm,
                            "require_llm": require_llm,
                        },
                    ),
                )
            if action == "patch_draft":
                if not isinstance(patch, dict) or not patch:
                    raise ToolError("Action 'patch_draft' requires a non-empty 'patch' dict.")
                return _ok(
                    action,
                    await _req(
                        "PATCH",
                        f"{_API_PREFIX}/projects/{pid}/blueprint/intake/draft",
                        json_body=patch,
                    ),
                )
            if action == "generate_from_draft":
                if commit_whiteboard:
                    return _ok(
                        action,
                        await _req(
                            "POST",
                            f"{_API_PREFIX}/projects/{pid}/blueprint/intake/commit-draft",
                            json_body={
                                "label": label,
                                "auto_bind_io": auto_bind_io,
                                "use_llm": use_llm,
                                "assumptions": assumptions,
                                "confirm_safety": confirm_safety,
                                "safety_ack_reason": safety_ack_reason,
                                "confirmed_by": confirmed_by,
                            },
                        ),
                    )
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/blueprint/generate",
                        json_body={
                            "prompt": prompt,
                            "answers": answers or {},
                            "plan": plan,
                            "auto_bind_io": auto_bind_io,
                            "auto_apply_flow_templates": auto_apply_flow_templates,
                            "use_llm": use_llm,
                            "require_llm": require_llm,
                            "allow_partial_intake": allow_partial_intake,
                            "assumptions": assumptions,
                            "label": label,
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    ),
                )
            raise ToolError(f"Unsupported oc_craft_draft action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_spec_read",
        description=(
            "Read project blueprint specs without mutation: `get_spec` (full project/spec snapshot), "
            "`get_io_bindings` (Step 3 IO/Host/DB binding view), or `get_stations` (stations, nodes & relations)."
        ),
    )
    async def oc_spec_read(
        action: Literal["get_spec", "get_io_bindings", "get_stations"],
        project_id: str,
        use_llm: bool = False,
        include_files: bool = False,
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "get_io_bindings":
                return _ok(
                    action,
                    await _req(
                        "GET",
                        f"{_API_PREFIX}/projects/{pid}/io-bindings",
                        params={"use_llm": use_llm},
                    ),
                )
            proj = await _req("GET", f"{_API_PREFIX}/projects/{pid}")
            if action == "get_spec":
                if not include_files and isinstance(proj, dict) and "files" in proj:
                    proj = {
                        **{k: v for k, v in proj.items() if k not in {"files", "scl"}},
                        "file_keys": sorted((proj.get("files") or {}).keys()),
                        "scl_keys": sorted((proj.get("scl") or {}).keys()),
                    }
                return _ok(action, proj)
            if action == "get_stations":
                project_view = proj.get("project") or {}
                return _ok(
                    action,
                    {
                        "project_id": proj.get("project_id", pid),
                        "spec_hash": proj.get("spec_hash", ""),
                        "stations": project_view.get("stations") or [],
                        "nodes": project_view.get("nodes") or [],
                        "relations": project_view.get("relations") or [],
                        "signals": project_view.get("signals") or {},
                    },
                )
            raise ToolError(f"Unsupported oc_spec_read action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_spec_patch",
        description=(
            "Apply structured Patch DSL changes or NL plans safely via immutable proposals: "
            "`patch_spec` (create/apply whitelist proposal), `nl_plan` (analyze NL requirements), "
            "or `nl_apply` (stage/apply NL proposal or pending plan)."
        ),
    )
    async def oc_spec_patch(
        action: Literal["patch_spec", "nl_plan", "nl_apply"],
        project_id: str,
        operation: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        base_hash: str | None = None,
        proposal_id: str | None = None,
        auto_apply: bool = True,
        prompt: str = "",
        answers: dict[str, Any] | None = None,
        use_llm: bool = True,
        require_llm: bool = False,
        confirm_safety: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "nl_plan":
                clean_prompt = _require_str(prompt, "prompt", action)
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/blueprint/analyze",
                        json_body={
                            "prompt": clean_prompt,
                            "answers": answers or {},
                            "use_llm": use_llm,
                            "require_llm": require_llm,
                        },
                    ),
                )
            if action == "patch_spec":
                if proposal_id and not operation:
                    cid = _require_str(conversation_id, "conversation_id", action)
                    applied = await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/proposals/{cid}/{proposal_id}/apply",
                        json_body={
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    )
                    return _ok(action, {"conversation_id": cid, "proposal_id": proposal_id, "applied": applied})
                if not isinstance(operation, dict) or not operation:
                    raise ToolError("Action 'patch_spec' requires either 'operation' or ('conversation_id' + 'proposal_id').")
                res = await _propose_and_apply(
                    pid,
                    operation,
                    conversation_id=conversation_id,
                    base_hash=base_hash,
                    auto_apply=auto_apply,
                    confirm_safety=confirm_safety,
                    safety_ack_reason=safety_ack_reason,
                    confirmed_by=confirmed_by,
                )
                return _ok(action, res)
            if action == "nl_apply":
                if proposal_id:
                    cid = _require_str(conversation_id, "conversation_id", action)
                    applied = await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/proposals/{cid}/{proposal_id}/apply",
                        json_body={
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    )
                    return _ok(action, {"conversation_id": cid, "proposal_id": proposal_id, "applied": applied})
                op = operation if isinstance(operation, dict) and operation else None
                if op is None:
                    clean_prompt = _require_str(prompt, "prompt", action)
                    proj = await _req("GET", f"{_API_PREFIX}/projects/{pid}")
                    if not proj.get("spec_hash"):
                        gen = await _req(
                            "POST",
                            f"{_API_PREFIX}/projects/{pid}/blueprint/generate",
                            json_body={
                                "prompt": clean_prompt,
                                "answers": answers or {},
                                "use_llm": use_llm,
                                "require_llm": require_llm,
                                "confirm_safety": confirm_safety,
                                "safety_ack_reason": safety_ack_reason,
                                "confirmed_by": confirmed_by,
                            },
                        )
                        return _ok(action, gen)
                    op = {"kind": "nl", "prompt": clean_prompt}
                res = await _propose_and_apply(
                    pid,
                    op,
                    conversation_id=conversation_id,
                    base_hash=base_hash,
                    auto_apply=auto_apply,
                    confirm_safety=confirm_safety,
                    safety_ack_reason=safety_ack_reason,
                    confirmed_by=confirmed_by,
                )
                return _ok(action, res)
            raise ToolError(f"Unsupported oc_spec_patch action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_template_manage",
        description=(
            "Manage flow templates & station positions: `save_custom`, `instantiate_flow`, `delete_custom`, "
            "`reserve_position`, `activate_position`, `delete_position`."
        ),
    )
    async def oc_template_manage(
        action: Literal[
            "save_custom",
            "instantiate_flow",
            "delete_custom",
            "reserve_position",
            "activate_position",
            "delete_position",
        ],
        project_id: str | None = None,
        station_id: str | None = None,
        template_id: str | None = None,
        name: str = "",
        short_badge: str = "CUSTOM v1",
        description: str = "",
        keywords: list[str] | None = None,
        template_payload: dict[str, Any] | None = None,
        location: str = "",
        mode: str = "pair",
        hand_station: str = "",
        profile: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        base_hash: str | None = None,
        confirm_safety: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        try:
            if action == "save_custom":
                if project_id and station_id:
                    return _ok(
                        action,
                        await _req(
                            "POST",
                            f"{_API_PREFIX}/projects/{project_id}/stations/{station_id}/save-as-template",
                            json_body={
                                "name": name,
                                "short_badge": short_badge,
                                "description": description,
                                "keywords": keywords or [],
                            },
                        ),
                    )
                payload = dict(template_payload or {})
                if name and "name" not in payload:
                    payload["name"] = name
                if short_badge and "short_badge" not in payload:
                    payload["short_badge"] = short_badge
                if description and "description" not in payload:
                    payload["description"] = description
                if keywords is not None and "keywords" not in payload:
                    payload["keywords"] = keywords
                if not str(payload.get("name") or "").strip():
                    raise ToolError("Action 'save_custom' requires either (project_id + station_id) or template name.")
                return _ok(action, await _req("POST", f"{_API_PREFIX}/flow-templates/custom", json_body=payload))

            if action == "delete_custom":
                tid = _require_str(template_id, "template_id", action)
                return _ok(action, await _req("DELETE", f"{_API_PREFIX}/flow-templates/custom/{tid}"))

            pid = _require_str(project_id, "project_id", action)
            if action == "instantiate_flow":
                tid = _require_str(template_id, "template_id", action)
                op: dict[str, Any] = {
                    "kind": "instantiate_flow_node",
                    "template_id": tid,
                    "mode": mode,
                    "station": station_id or "",
                    "hand_station": hand_station,
                    "name": name,
                    "profile": profile or {},
                    "params": params or {},
                }
            elif action == "reserve_position":
                sid = _require_str(station_id, "station_id", action)
                op = {"kind": "reserve_position", "station": sid, "location": location}
            elif action == "activate_position":
                sid = _require_str(station_id, "station_id", action)
                op = {"kind": "activate_position", "station": sid}
            elif action == "delete_position":
                sid = _require_str(station_id, "station_id", action)
                op = {"kind": "delete_position", "station": sid}
            else:
                raise ToolError(f"Unsupported oc_template_manage action: {action!r}")

            return _ok(
                action,
                await _propose_and_apply(
                    pid,
                    op,
                    conversation_id=conversation_id,
                    base_hash=base_hash,
                    auto_apply=True,
                    confirm_safety=confirm_safety,
                    safety_ack_reason=safety_ack_reason,
                    confirmed_by=confirmed_by,
                ),
            )
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_io_and_db_bind",
        description=(
            "Manage Step 3 IO, Host-Comm, DB blocks, and S7-F bindings: `import_files`, `proposals`, "
            "`bind`, `unbind`, `host_comm`, `db_parse`, `db_bind`, `s7f_put`."
        ),
    )
    async def oc_io_and_db_bind(
        action: Literal["import_files", "proposals", "bind", "unbind", "host_comm", "db_parse", "db_bind", "s7f_put"],
        project_id: str,
        files: dict[str, str] | None = None,
        filename: str = "",
        content: str = "",
        content_base64: str = "",
        doc_kind: str = "auto",
        use_llm: bool = False,
        auto_apply: bool = False,
        bindings: list[dict[str, Any]] | None = None,
        signals: list[str] | None = None,
        allow_manual: bool = True,
        items: list[dict[str, Any]] | None = None,
        db_blocks: list[dict[str, Any]] | None = None,
        binding_id: str = "s7-f",
        binding_payload: dict[str, Any] | None = None,
        label: str = "MCP Step3 绑定变更",
        confirm_safety: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)

        def _decode_upload_bytes() -> bytes:
            if content_base64:
                return base64.b64decode(content_base64)
            return content.encode("utf-8")

        try:
            if action == "import_files":
                if files:
                    res = await _propose_and_apply(
                        pid,
                        {"kind": "import_files", "files": files},
                        auto_apply=True,
                        confirm_safety=confirm_safety,
                        safety_ack_reason=safety_ack_reason,
                        confirmed_by=confirmed_by,
                    )
                    return _ok(action, res)
                fname = _require_str(filename, "filename", action)
                raw = _decode_upload_bytes()
                uploaded = await _req(
                    "POST",
                    f"{_API_PREFIX}/projects/{pid}/documents/upload",
                    files={"file": (fname, raw, "application/octet-stream")},
                    data={"doc_kind": doc_kind},
                )
                return _ok(action, uploaded)

            if action == "proposals":
                view = await _req(
                    "GET",
                    f"{_API_PREFIX}/projects/{pid}/io-bindings",
                    params={"use_llm": use_llm},
                )
                if auto_apply:
                    auto_res = await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/io-bindings/auto",
                        json_body={"use_llm": use_llm, "label": label},
                    )
                    return _ok(action, {"view": view, "auto_binding": auto_res})
                return _ok(action, view)

            if action == "bind":
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/io-bindings/apply",
                        json_body={
                            "bindings": bindings or [],
                            "allow_manual": allow_manual,
                            "label": label,
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    ),
                )

            if action == "unbind":
                unbind_rows: list[dict[str, Any]] = []
                for item in bindings or []:
                    if isinstance(item, dict) and item.get("signal"):
                        unbind_rows.append({"signal": item["signal"], "address": "", "tag_name": ""})
                for sig in signals or []:
                    if str(sig).strip():
                        unbind_rows.append({"signal": str(sig).strip(), "address": "", "tag_name": ""})
                if not unbind_rows:
                    raise ToolError("Action 'unbind' requires 'bindings' or 'signals'.")
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/io-bindings/apply",
                        json_body={
                            "bindings": unbind_rows,
                            "allow_manual": True,
                            "label": label,
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    ),
                )

            if action == "host_comm":
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/host-comm/apply",
                        json_body={
                            "items": items or [],
                            "label": label,
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    ),
                )

            if action == "db_parse":
                if filename or content or content_base64:
                    fname = filename.strip() or "imported.db"
                    raw = _decode_upload_bytes()
                    return _ok(
                        action,
                        await _req(
                            "POST",
                            f"{_API_PREFIX}/projects/{pid}/documents/upload",
                            files={"file": (fname, raw, "application/octet-stream")},
                            data={"doc_kind": "db_scl"},
                        ),
                    )
                docs = await _req("GET", f"{_API_PREFIX}/projects/{pid}/documents")
                return _ok(
                    action,
                    {
                        "db_blocks": (docs.get("facts") or {}).get("db_blocks") or [],
                        "facts_summary": docs.get("facts_summary") or {},
                    },
                )

            if action == "db_bind":
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/db-blocks/bind",
                        json_body={
                            "db_blocks": db_blocks or [],
                            "label": label,
                            "confirm_safety": confirm_safety,
                            "safety_ack_reason": safety_ack_reason,
                            "confirmed_by": confirmed_by,
                        },
                    ),
                )

            if action == "s7f_put":
                bid = _require_str(binding_id, "binding_id", action)
                payload = dict(binding_payload or {})
                if not payload:
                    raise ToolError("Action 's7f_put' requires 'binding_payload'.")
                return _ok(
                    action,
                    await _req(
                        "PUT",
                        f"{_API_PREFIX}/projects/{pid}/bindings/{bid}",
                        json_body=payload,
                    ),
                )

            raise ToolError(f"Unsupported oc_io_and_db_bind action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_hardware_binding",
        description=(
            "Manage 1xN hardware bindings and offline target probes: `list_bindings`, "
            "`update_binding`, or `probe_targets`."
        ),
    )
    async def oc_hardware_binding(
        action: Literal["list_bindings", "update_binding", "probe_targets"],
        project_id: str,
        binding_id: str | None = None,
        binding_payload: dict[str, Any] | None = None,
        spec_hash: str = "",
        kind: str = "",
        station: str = "",
        step: int = 0,
        station_pair: list[str] | None = None,
        samples: list[dict[str, Any]] | None = None,
        capture: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "list_bindings":
                return _ok(action, await _req("GET", f"{_API_PREFIX}/projects/{pid}/bindings"))
            if action == "update_binding":
                bid = _require_str(binding_id, "binding_id", action)
                if not isinstance(binding_payload, dict) or not binding_payload:
                    raise ToolError("Action 'update_binding' requires non-empty 'binding_payload'.")
                return _ok(
                    action,
                    await _req(
                        "PUT",
                        f"{_API_PREFIX}/projects/{pid}/bindings/{bid}",
                        json_body=binding_payload,
                    ),
                )
            if action == "probe_targets":
                if kind.strip():
                    resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                    return _ok(
                        action,
                        await _req(
                            "POST",
                            f"{_API_PREFIX}/projects/{pid}/targets/probe",
                            json_body={
                                "spec_hash": resolved_hash,
                                "kind": kind.strip(),
                                "station": station,
                                "step": step,
                                "station_pair": station_pair,
                                "samples": samples or [],
                                "capture": capture or {},
                            },
                        ),
                    )
                params = {"spec_hash": spec_hash} if spec_hash.strip() else None
                return _ok(
                    action,
                    await _req("GET", f"{_API_PREFIX}/projects/{pid}/targets/probe/status", params=params),
                )
            raise ToolError(f"Unsupported oc_hardware_binding action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_simulate_replay",
        description=(
            "Run deterministic AF scan-cycle simulation replay or inspect saved replay cases: "
            "`replay` (whole-cell or compare), `station_replay` (single station), or `set_case` (record/list cases)."
        ),
    )
    async def oc_simulate_replay(
        action: Literal["replay", "set_case", "station_replay"],
        project_id: str,
        scans: list[dict[str, Any]] | None = None,
        station: str = "",
        conversation_id: str = "",
        proposal_id: str = "",
        scenario_name: str = "",
        compare: bool = False,
        base_hash: str = "",
        candidate_hash: str = "",
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "set_case" and scans is None:
                return _ok(action, await _req("GET", f"{_API_PREFIX}/projects/{pid}/replays"))
            if scans is None:
                raise ToolError(f"Action {action!r} requires 'scans' (list of scan-cycle dicts).")
            if action == "station_replay" and not station.strip():
                raise ToolError("Action 'station_replay' requires 'station'.")
            if compare:
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/replay/compare",
                        json_body={
                            "scans": scans,
                            "station": station,
                            "conversation_id": conversation_id,
                            "proposal_id": proposal_id,
                            "base_hash": base_hash,
                            "candidate_hash": candidate_hash,
                            "scenario_name": scenario_name,
                        },
                    ),
                )
            return _ok(
                action,
                await _req(
                    "POST",
                    f"{_API_PREFIX}/projects/{pid}/replay",
                    json_body={
                        "scans": scans,
                        "station": station,
                        "conversation_id": conversation_id,
                        "proposal_id": proposal_id,
                        "scenario_name": scenario_name or ("单站回放" if station else "整机协同回放"),
                    },
                ),
            )
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_engineering_audit",
        description=(
            "Step 4 engineering audit & method verification: `preflight`, `coordination_understand`, "
            "`methods_draft`, `methods_approve`, `methods_review`, `methods_decide`, `capabilities_validate`."
        ),
    )
    async def oc_engineering_audit(
        action: Literal[
            "preflight",
            "coordination_understand",
            "methods_draft",
            "methods_approve",
            "methods_review",
            "methods_decide",
            "capabilities_validate",
        ],
        project_id: str,
        spec_hash: str = "",
        prompt: str = "",
        draft_payload: dict[str, Any] | None = None,
        approval_payload: dict[str, Any] | None = None,
        samples: list[dict[str, Any]] | None = None,
        decision_payload: dict[str, Any] | None = None,
        operation: dict[str, Any] | None = None,
        driver: str = "",
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "preflight":
                resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                rel = await _req(
                    "GET",
                    f"{_API_PREFIX}/projects/{pid}/release",
                    params={"spec_hash": resolved_hash},
                )
                ev = await _req(
                    "GET",
                    f"{_API_PREFIX}/projects/{pid}/evidence",
                    params={"spec_hash": resolved_hash},
                )
                return _ok(action, {"spec_hash": resolved_hash, "release": rel, "evidence": ev})

            if action == "coordination_understand":
                resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                clean_prompt = _require_str(prompt, "prompt", action)
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/coordination/understand",
                        json_body={"spec_hash": resolved_hash, "prompt": clean_prompt},
                    ),
                )

            if action == "methods_draft":
                if not isinstance(draft_payload, dict) or not draft_payload:
                    raise ToolError("Action 'methods_draft' requires 'draft_payload'.")
                return _ok(
                    action,
                    await _req("POST", f"{_API_PREFIX}/projects/{pid}/methods/drafts", json_body=draft_payload),
                )

            if action == "methods_approve":
                if not isinstance(approval_payload, dict) or not approval_payload:
                    raise ToolError("Action 'methods_approve' requires 'approval_payload'.")
                return _ok(
                    action,
                    await _req("POST", f"{_API_PREFIX}/projects/{pid}/methods/approve", json_body=approval_payload),
                )

            if action == "methods_review":
                resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                return _ok(
                    action,
                    await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/methods/review",
                        json_body={"spec_hash": resolved_hash, "samples": samples or []},
                    ),
                )

            if action == "methods_decide":
                if not isinstance(decision_payload, dict) or not decision_payload:
                    raise ToolError("Action 'methods_decide' requires 'decision_payload'.")
                payload = dict(decision_payload)
                if not str(payload.get("spec_hash") or "").strip():
                    payload["spec_hash"] = await _resolve_spec_hash(pid, spec_hash)
                return _ok(
                    action,
                    await _req("POST", f"{_API_PREFIX}/projects/{pid}/methods/decision", json_body=payload),
                )

            if action == "capabilities_validate":
                if operation is None:
                    resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                    rev = await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/methods/review",
                        json_body={"spec_hash": resolved_hash, "samples": []},
                    )
                    return _ok(action, {"spec_hash": resolved_hash, "capabilities": rev.get("capabilities") or []})

                proj = await _req("GET", f"{_API_PREFIX}/projects/{pid}")
                files = proj.get("files") or {}
                if not files or not files.get("cell.yaml"):
                    raise ToolError(f"Project {pid!r} has no compiled AF files for capability validation.")

                def _validate() -> list[Any]:
                    from gateway.app.services.plc import capabilities as cap_svc
                    from plc_engine.af.station.spec import SpecError, Workspace

                    ws = Workspace.from_files(files)
                    op_ns = SimpleNamespace(
                        devices=list(operation.get("devices") or []),
                        command=str(operation.get("command") or ""),
                        timeout_ms=int(operation.get("timeout_ms") or 0),
                        feedback=dict(operation.get("feedback") or {}),
                        requires=dict(operation.get("requires") or {}),
                        label=str(operation.get("label") or "MCP 操作校验"),
                        arguments=dict(operation.get("arguments") or {}),
                    )
                    resolved_driver = driver.strip()
                    cap_decl: dict[str, Any] | None = None
                    if not resolved_driver and op_ns.devices:
                        target_dev = op_ns.devices[0]
                        for sid, st in ws.stations.items():
                            if target_dev in st.devices:
                                resolved_driver = st.devices[target_dev].driver
                                cap_decl = cap_svc.declarations(ws.plans[sid][target_dev].driver.model_dump())
                                break
                    if cap_decl is None:
                        if not resolved_driver:
                            raise ToolError("Could not infer driver from operation.devices; please pass 'driver'.")
                        for sid, st in ws.stations.items():
                            for dname, dspec in st.devices.items():
                                if dspec.driver == resolved_driver:
                                    cap_decl = cap_svc.declarations(ws.plans[sid][dname].driver.model_dump())
                                    break
                            if cap_decl is not None:
                                break
                    if cap_decl is None:
                        raise ToolError(f"Driver {resolved_driver!r} is not instantiated in project {pid!r}.")
                    try:
                        return cap_svc.validate(op_ns, resolved_driver, cap_decl, ws=ws)
                    except SpecError as exc:
                        raise BridgeError(
                            str(exc),
                            status_code=422,
                            code=getattr(exc, "code", "") or "capability_invalid",
                        ) from exc

                resolved_args = await anyio.to_thread.run_sync(_validate)
                return _ok(action, {"valid": True, "driver": driver, "resolved_arguments": resolved_args})

            raise ToolError(f"Unsupported oc_engineering_audit action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_export_artifact",
        description=(
            "Export engineering artifacts and check release gates: `preflight`, `bundle` (CODESYS L1 or "
            "binding-scoped target), `tia_package` (native TIA V19 build, requires `confirm_safety_critical=true`), "
            "or `artifacts` (list/poll build jobs)."
        ),
    )
    async def oc_export_artifact(
        action: Literal["preflight", "bundle", "tia_package", "artifacts"],
        project_id: str,
        binding_id: str | None = None,
        spec_hash: str = "",
        expected_source: str = "",
        confirmation: str = "",
        job_id: str = "",
        confirm_safety_critical: bool = False,
        safety_ack_reason: str = "",
        confirmed_by: str = "",
    ) -> dict[str, Any]:
        pid = _require_str(project_id, "project_id", action)
        try:
            if action == "preflight":
                resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                rel = await _req(
                    "GET",
                    f"{_API_PREFIX}/projects/{pid}/release",
                    params={"spec_hash": resolved_hash},
                )
                return _ok(action, rel)

            if action == "bundle":
                if binding_id and binding_id.strip():
                    res = await _req(
                        "POST",
                        f"{_API_PREFIX}/projects/{pid}/export",
                        params={"binding_id": binding_id.strip()},
                    )
                else:
                    res = await _req("POST", f"{_API_PREFIX}/projects/{pid}/export/codesys")
                return _ok(
                    action,
                    res,
                    confirm_safety_critical=confirm_safety_critical,
                    safety_ack_reason=safety_ack_reason,
                    confirmed_by=confirmed_by,
                )

            if action == "tia_package":
                resolved_hash = await _resolve_spec_hash(pid, spec_hash)
                rel = await _req(
                    "GET",
                    f"{_API_PREFIX}/projects/{pid}/release",
                    params={"spec_hash": resolved_hash},
                )
                if not confirm_safety_critical:
                    return {
                        "ok": False,
                        "action": action,
                        "confirm_safety_critical": False,
                        "error": {
                            "code": "SAFETY_CRITICAL",
                            "status_code": 409,
                            "message": (
                                "Native TIA package build requires explicit confirm_safety_critical=true "
                                "after reviewing release scope and blockers."
                            ),
                            "release": rel,
                        },
                    }
                effective_conf = confirmation.strip() or str(rel.get("fingerprint") or "")
                effective_src = expected_source.strip() or str(rel.get("source") or "")
                res = await _req(
                    "POST",
                    f"{_API_PREFIX}/projects/{pid}/native",
                    json_body={
                        "expected_hash": resolved_hash,
                        "expected_source": effective_src,
                        "confirmation": effective_conf,
                    },
                )
                return _ok(
                    action,
                    res,
                    confirm_safety_critical=confirm_safety_critical,
                    safety_ack_reason=safety_ack_reason,
                    confirmed_by=confirmed_by,
                )

            if action == "artifacts":
                if job_id.strip():
                    return _ok(action, await _req("GET", f"{_API_PREFIX}/projects/{pid}/native/{job_id.strip()}"))
                return _ok(action, await _req("GET", f"{_API_PREFIX}/projects/{pid}/jobs"))

            raise ToolError(f"Unsupported oc_export_artifact action: {action!r}")
        except BridgeError as exc:
            return _bridge_err(action, exc)

    @mcp.tool(
        name="oc_llm_status",
        description=(
            "Read-only LLM configuration status, preset catalog, masked provider summaries, "
            "and optional role resolution check (`default`, `fast`, `reasoning`). Never exposes or mutates secrets."
        ),
    )
    async def oc_llm_status(
        role: Literal["default", "fast", "reasoning"] | None = None,
        include_presets: bool = True,
        include_providers: bool = True,
    ) -> dict[str, Any]:
        try:
            nl_status = await _req("GET", f"{_API_PREFIX}/llm/status")
            result: dict[str, Any] = {"status": _redact_secrets(nl_status)}
            if include_presets:
                try:
                    presets_res = await _req("GET", f"{_LLM_PREFIX}/presets")
                    result["presets"] = presets_res.get("presets") or []
                except BridgeError:
                    result["presets"] = []
            providers: list[dict[str, Any]] = []
            active_provider_id = ""
            role_bindings_map: dict[str, Any] = {}
            if include_providers or role is not None:
                try:
                    prov_res = await _req("GET", f"{_LLM_PREFIX}/providers")
                    providers = _redact_secrets(prov_res.get("providers") or [])
                    active_provider_id = str(prov_res.get("active_provider_id") or "")
                    if isinstance(prov_res.get("role_bindings"), dict):
                        role_bindings_map = dict(prov_res["role_bindings"])
                except BridgeError:
                    providers = []
            if include_providers:
                result["providers"] = providers
                result["active_provider_id"] = active_provider_id
                result["role_bindings"] = role_bindings_map
            if role is not None:
                bound_pid = str(role_bindings_map.get(role) or "")
                matched = next(
                    (p for p in providers if isinstance(p, dict) and p.get("id") == bound_pid),
                    None,
                ) if bound_pid else None
                if matched is None:
                    matched = next(
                        (
                            p
                            for p in providers
                            if isinstance(p, dict) and role in (p.get("role_bindings") or [])
                        ),
                        None,
                    )
                if matched is None:
                    matched = next(
                        (p for p in providers if isinstance(p, dict) and p.get("is_active")),
                        None,
                    )
                result["role_check"] = {
                    "role": role,
                    "resolved": matched is not None or bool(nl_status.get("configured")),
                    "provider": matched,
                }
            return _ok("status", result)
        except BridgeError as exc:
            return _bridge_err("status", exc)

    return mcp


def build_streamable_http_app(
    server: MCPServer[Any] | None = None,
    *,
    streamable_http_path: str = "/mcp",
    json_response: bool = False,
    stateless_http: bool = False,
    transport_security: TransportSecuritySettings | None = None,
) -> Starlette:
    """Create the ASGI Starlette app for FastAPI Streamable HTTP mounting."""
    mcp_server = server or create_mcp_server(mode="direct")
    return mcp_server.streamable_http_app(
        streamable_http_path=streamable_http_path,
        json_response=json_response,
        stateless_http=stateless_http,
        transport_security=transport_security or _default_transport_security(),
    )


def run_stdio(
    *,
    mode: Literal["auto", "http", "direct"] = "auto",
    gateway_url: str = "",
    api_key: str = "",
) -> None:
    """Run the openControl MCP server over stdio."""
    server = create_mcp_server(mode=mode, gateway_url=gateway_url, api_key=api_key)
    server.run(transport="stdio")


def main() -> None:
    """Console script entrypoint: opencontrol-mcp."""
    run_stdio()


if __name__ == "__main__":
    main()
