"""openControl unified PLC engineering CLI (Typer + Rich + AutoBridgeClient)."""
from __future__ import annotations

import json
import mimetypes
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from agents.plc.bridge import (
    AutoBridgeClient,
    BridgeError,
    exit_code_for_error,
    is_safety_critical_error,
)

_AF_PREFIX = "/api/v1/plc/af-workspace"
_LLM_PREFIX = "/api/v1/plc/llm"


@dataclass
class CliState:
    json_mode: bool = False
    mode: str = "auto"
    gateway_url: str = ""
    api_key: str = ""

    def make_client(self) -> AutoBridgeClient:
        return AutoBridgeClient(
            mode=self.mode or "auto",  # type: ignore[arg-type]
            gateway_url=self.gateway_url,
            api_key=self.api_key,
        )


app = typer.Typer(
    name="opencontrol-cli",
    help="openControl vendor-neutral PLC engineering CLI (AF Blueprint, TIA V19, CODESYS V3.5, LLM & MCP).",
    no_args_is_help=True,
)
project_app = typer.Typer(help="Manage AF blueprint projects and TIA imports.", no_args_is_help=True)
spec_app = typer.Typer(help="Author CraftSpec drafts, AF specs, templates, and positions.", no_args_is_help=True)
io_app = typer.Typer(help="Manage engineering docs, IO bindings, host-comm, DBs, and hardware.", no_args_is_help=True)
verify_app = typer.Typer(help="Run preflight, replay, coordination, evidence, and method audits.", no_args_is_help=True)
export_app = typer.Typer(help="Run release preflight, export bundles, and inspect artifacts.", no_args_is_help=True)
llm_app = typer.Typer(help="Configure multi-provider LLM profiles and secrets.", no_args_is_help=True)
mcp_app = typer.Typer(help="Run or inspect the openControl MCP server.", no_args_is_help=True)

app.add_typer(project_app, name="project")
app.add_typer(spec_app, name="spec")
app.add_typer(io_app, name="io")
app.add_typer(verify_app, name="verify")
app.add_typer(export_app, name="export")
app.add_typer(llm_app, name="llm")
app.add_typer(mcp_app, name="mcp")


def _get_state(ctx: typer.Context) -> CliState:
    obj = ctx.obj
    if isinstance(obj, CliState):
        return obj
    return CliState(json_mode=os.getenv("OPENCONTROL_OUTPUT", "").strip().lower() == "json")


def load_json_payload(raw: str | None, *, default: Any = None) -> Any:
    """Parse inline JSON, @path/to/file.json (with utf-8-sig BOM tolerance), or '-' stdin."""
    if raw is None or raw == "":
        return default
    text = raw.strip()
    if text == "-":
        content = sys.stdin.read().lstrip("\ufeff")
    elif text.startswith("@"):
        path = Path(text[1:])
        if not path.is_file():
            raise BridgeError(
                f"Payload file not found: {path}",
                status_code=0,
                code="FILE_NOT_FOUND",
                hint="Check the path passed after '@'.",
            )
        try:
            content = path.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise BridgeError(
                f"Failed to read payload file {path}: {exc}",
                status_code=0,
                code="FILE_READ_ERROR",
            ) from exc
    else:
        content = text.lstrip("\ufeff")

    if not content.strip():
        if default is not None:
            return default
        raise BridgeError("Empty JSON payload", status_code=0, code="INVALID_JSON")

    try:
        return json.loads(content)
    except json.JSONDecodeError as exc:
        raise BridgeError(
            f"Invalid JSON payload: {exc}",
            status_code=0,
            code="INVALID_JSON",
            detail=str(exc),
        ) from exc


def _emit_json(payload: dict[str, Any], *, err: bool = False) -> None:
    typer.echo(json.dumps(payload, ensure_ascii=False), err=err)


def _render_rich(command: str, data: Any) -> None:
    console = Console()
    if isinstance(data, dict) and "projects" in data and isinstance(data["projects"], list):
        table = Table(title=f"{command} ({len(data['projects'])})")
        table.add_column("project_id")
        table.add_column("name")
        table.add_column("source")
        table.add_column("spec_hash")
        for item in data["projects"]:
            if isinstance(item, dict):
                table.add_row(
                    str(item.get("project_id") or item.get("id") or ""),
                    str(item.get("name") or ""),
                    str(item.get("source") or ""),
                    str(item.get("spec_hash") or "")[:12],
                )
        console.print(table)
        return
    if isinstance(data, dict) and "providers" in data and isinstance(data["providers"], list):
        table = Table(title="LLM Providers")
        table.add_column("id")
        table.add_column("name")
        table.add_column("protocol")
        table.add_column("model")
        table.add_column("active")
        table.add_column("masked_key")
        for item in data["providers"]:
            if isinstance(item, dict):
                table.add_row(
                    str(item.get("id") or ""),
                    str(item.get("name") or ""),
                    str(item.get("protocol") or ""),
                    str(item.get("model") or ""),
                    "yes" if item.get("is_active") else "no",
                    str(item.get("masked_key") or item.get("secret_mode") or ""),
                )
        console.print(table)
        return
    console.print(Panel.fit(json.dumps(data, ensure_ascii=False, indent=2), title=command))


def _render_error_rich(command: str, err: BridgeError) -> None:
    console = Console(stderr=True)
    lines = [f"[bold red]{err.code or 'ERROR'}[/bold red]: {err.message}"]
    if err.status_code:
        lines.append(f"status_code: {err.status_code}")
    if err.hint:
        lines.append(f"hint: {err.hint}")
    if err.diagnostics:
        lines.append(f"diagnostics: {json.dumps(err.diagnostics, ensure_ascii=False)}")
    console.print(Panel.fit("\n".join(lines), title=f"{command} failed", border_style="red"))


def _execute(ctx: typer.Context, command: str, fn: Callable[[AutoBridgeClient], Any]) -> None:
    state = _get_state(ctx)
    try:
        with state.make_client() as client:
            result = fn(client)
    except BridgeError as err:
        if state.json_mode:
            _emit_json({"ok": False, "command": command, "error": err.to_dict()}, err=True)
        else:
            _render_error_rich(command, err)
        raise typer.Exit(code=exit_code_for_error(err)) from None
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        err = BridgeError(str(exc), status_code=0, code="INTERNAL_ERROR")
        if state.json_mode:
            _emit_json({"ok": False, "command": command, "error": err.to_dict()}, err=True)
        else:
            _render_error_rich(command, err)
        raise typer.Exit(code=4) from None

    if state.json_mode:
        _emit_json({"ok": True, "command": command, "data": result})
    else:
        _render_rich(command, result)


def _execute_local(ctx: typer.Context, command: str, fn: Callable[[], Any]) -> None:
    state = _get_state(ctx)
    try:
        result = fn()
    except BridgeError as err:
        if state.json_mode:
            _emit_json({"ok": False, "command": command, "error": err.to_dict()}, err=True)
        else:
            _render_error_rich(command, err)
        raise typer.Exit(code=exit_code_for_error(err)) from None
    except typer.Exit:
        raise
    except Exception as exc:  # noqa: BLE001
        err = BridgeError(str(exc), status_code=0, code="INTERNAL_ERROR")
        if state.json_mode:
            _emit_json({"ok": False, "command": command, "error": err.to_dict()}, err=True)
        else:
            _render_error_rich(command, err)
        raise typer.Exit(code=4) from None

    if state.json_mode:
        _emit_json({"ok": True, "command": command, "data": result})
    else:
        _render_rich(command, result)


def _resolve_spec_hash(client: AutoBridgeClient, project_id: str, spec_hash: str | None) -> str:
    if spec_hash and spec_hash.strip():
        return spec_hash.strip()
    proj = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}")
    resolved = str(proj.get("spec_hash") or "").strip()
    if not resolved:
        raise BridgeError(
            f"Project {project_id} does not have a compiled spec_hash yet.",
            status_code=422,
            code="NO_SPEC",
            hint="Generate or import a blueprint first before running this command.",
        )
    return resolved


def _propose_and_apply(
    client: AutoBridgeClient,
    project_id: str,
    operation: dict[str, Any],
    *,
    base_hash: str = "",
    conversation_id: str = "",
    apply: bool = True,
    confirm_safety: bool = False,
    safety_reason: str = "",
    confirmed_by: str = "",
    title: str = "CLI Spec Patch",
) -> dict[str, Any]:
    cid = conversation_id.strip()
    if not cid:
        conv = client.request(
            "POST",
            f"{_AF_PREFIX}/projects/{project_id}/conversations",
            json_body={"title": title},
        )
        cid = str(conv["id"])

    resolved_base = base_hash.strip()
    if not resolved_base:
        proj = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}")
        resolved_base = str(proj.get("spec_hash") or "")

    proposal = client.request(
        "POST",
        f"{_AF_PREFIX}/projects/{project_id}/proposals",
        json_body={"conversation_id": cid, "base_hash": resolved_base, "operation": operation},
    )
    if not apply or not proposal.get("proposal_id"):
        return {"conversation_id": cid, "proposal": proposal}

    applied = client.request(
        "POST",
        f"{_AF_PREFIX}/projects/{project_id}/proposals/{cid}/{proposal['proposal_id']}/apply",
        json_body={
            "confirm_safety": confirm_safety,
            "safety_ack_reason": safety_reason,
            "confirmed_by": confirmed_by,
        },
    )
    return {
        "conversation_id": cid,
        "proposal_id": proposal["proposal_id"],
        "spec_hash": applied.get("spec_hash"),
        "applied": applied,
        "proposal": proposal,
    }


def _read_bytes_file(path_str: str) -> tuple[Path, bytes]:
    path = Path(path_str)
    if not path.is_file():
        raise BridgeError(
            f"File not found: {path}",
            status_code=0,
            code="FILE_NOT_FOUND",
            hint="Verify the file path and try again.",
        )
    try:
        return path, path.read_bytes()
    except OSError as exc:
        raise BridgeError(f"Cannot read file {path}: {exc}", status_code=0, code="FILE_READ_ERROR") from exc


@app.callback()
def main_callback(
    ctx: typer.Context,
    json_output: bool = typer.Option(False, "--json", "-j", help="Emit deterministic JSON output."),
    mode: str = typer.Option("", "--mode", help="Bridge mode: auto, http, or direct."),
    gateway_url: str = typer.Option("", "--gateway-url", help="Gateway base URL."),
    api_key: str = typer.Option("", "--api-key", help="Gateway API key (x-api-key)."),
) -> None:
    env_json = os.getenv("OPENCONTROL_OUTPUT", "").strip().lower() == "json"
    resolved_mode = (mode or os.getenv("OPENCONTROL_MODE", "") or "auto").strip().lower()
    ctx.obj = CliState(
        json_mode=bool(json_output or env_json),
        mode=resolved_mode,
        gateway_url=gateway_url,
        api_key=api_key,
    )


# ---------------------------------------------------------------- project


@project_app.command("list")
def project_list(ctx: typer.Context) -> None:
    """List all AF blueprint projects."""
    _execute(ctx, "project list", lambda c: c.request("GET", f"{_AF_PREFIX}/projects"))


@project_app.command("create")
def project_create(
    ctx: typer.Context,
    name_arg: str | None = typer.Argument(None, help="Project name."),
    name: str | None = typer.Option(None, "--name", "-n", help="Project name."),
    source: str = typer.Option("blank", "--source", "-s", help="Source: blank, kuka, yaml, or tia."),
    files: str | None = typer.Option(None, "--files", help="YAML files JSON dict, @file.json, or '-'."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Full JSON payload, @file.json, or '-'."),
) -> None:
    """Create a new AF blueprint project."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        resolved_name = body.get("name") or name or name_arg
        if not resolved_name:
            raise BridgeError("Project name is required.", code="VALIDATION_ERROR")
        req_body: dict[str, Any] = {
            "name": resolved_name,
            "source": body.get("source") or source,
        }
        if files:
            req_body["files"] = load_json_payload(files)
        elif body.get("files") is not None:
            req_body["files"] = body["files"]
        for extra in ("canvas", "xml_files"):
            if body.get(extra) is not None:
                req_body[extra] = body[extra]
        return client.request("POST", f"{_AF_PREFIX}/projects", json_body=req_body)

    _execute(ctx, "project create", run)


@project_app.command("get")
def project_get(ctx: typer.Context, project_id: str = typer.Argument(..., help="Project ID.")) -> None:
    """Get project details, current files, and spec_hash."""
    _execute(ctx, "project get", lambda c: c.request("GET", f"{_AF_PREFIX}/projects/{project_id}"))


@project_app.command("delete")
def project_delete(ctx: typer.Context, project_id: str = typer.Argument(..., help="Project ID.")) -> None:
    """Move a project to trash."""
    _execute(ctx, "project delete", lambda c: c.request("DELETE", f"{_AF_PREFIX}/projects/{project_id}"))


@project_app.command("restore")
def project_restore(ctx: typer.Context, project_id: str = typer.Argument(..., help="Project ID.")) -> None:
    """Restore a deleted project from trash."""
    _execute(ctx, "project restore", lambda c: c.request("POST", f"{_AF_PREFIX}/projects/{project_id}/restore"))


@project_app.command("trash")
def project_trash(ctx: typer.Context) -> None:
    """List deleted projects in trash."""
    _execute(ctx, "project trash", lambda c: c.request("GET", f"{_AF_PREFIX}/projects/trash"))


@project_app.command("import-tia")
def project_import_tia(
    ctx: typer.Context,
    name_arg: str | None = typer.Argument(None, help="Project name."),
    name: str | None = typer.Option(None, "--name", "-n", help="Project name."),
    xml_files: str | None = typer.Option(None, "--xml-files", help="JSON dict of {filename: xml} or @file.json."),
    xml_dir: str | None = typer.Option(None, "--xml-dir", help="Directory containing *.xml files."),
    canvas: str | None = typer.Option(None, "--canvas", help="Canvas JSON dict or @file.json."),
    af_files: str | None = typer.Option(None, "--af-files", help="AF YAML files dict or @file.json."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Full JSON payload, @file.json, or '-'."),
) -> None:
    """Import a TIA Openness XML / canvas / AF project."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        resolved_name = body.get("name") or name or name_arg
        if not resolved_name:
            raise BridgeError("Project name is required.", code="VALIDATION_ERROR")
        xml_map: dict[str, str] = dict(body.get("xml_files") or {})
        if xml_files:
            loaded_xml = load_json_payload(xml_files)
            if not isinstance(loaded_xml, dict):
                raise BridgeError("--xml-files must be a JSON object.", code="VALIDATION_ERROR")
            xml_map.update({str(k): str(v) for k, v in loaded_xml.items()})
        if xml_dir:
            dpath = Path(xml_dir)
            if not dpath.is_dir():
                raise BridgeError(f"XML directory not found: {dpath}", code="FILE_NOT_FOUND")
            for xfile in sorted(dpath.glob("*.xml")):
                xml_map[xfile.name] = xfile.read_text(encoding="utf-8-sig")
        req_body: dict[str, Any] = {"name": resolved_name}
        if xml_map:
            req_body["xml_files"] = xml_map
        if canvas:
            req_body["canvas"] = load_json_payload(canvas)
        elif body.get("canvas") is not None:
            req_body["canvas"] = body["canvas"]
        if af_files:
            req_body["af_files"] = load_json_payload(af_files)
        elif body.get("af_files") is not None:
            req_body["af_files"] = body["af_files"]
        return client.request("POST", f"{_AF_PREFIX}/projects/import-tia", json_body=req_body)

    _execute(ctx, "project import-tia", run)


# ---------------------------------------------------------------- spec


@spec_app.command("craft")
def spec_craft(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    message: str | None = typer.Option(None, "--message", "-m", help="Intake turn message."),
    patch_draft: str | None = typer.Option(None, "--patch-draft", help="CraftDraft patch JSON or @file.json."),
    commit: bool = typer.Option(False, "--commit", help="Commit saved CraftDraft into AF blueprint."),
    use_llm: bool = typer.Option(False, "--use-llm/--no-llm", help="Use LLM during intake turn."),
    require_llm: bool = typer.Option(False, "--require-llm/--no-require-llm", help="Require live LLM."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Inspect, run intake turns, patch CraftDraft whiteboard, or commit draft to blueprint."""
    def run(client: AutoBridgeClient) -> Any:
        if patch_draft:
            draft_body = load_json_payload(patch_draft)
            return client.request("PATCH", f"{_AF_PREFIX}/projects/{project_id}/blueprint/intake/draft", json_body=draft_body)
        if commit:
            commit_body = load_json_payload(payload, default={}) if payload else {}
            if confirm_safety_critical:
                commit_body["confirm_safety"] = True
            return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/blueprint/intake/commit-draft", json_body=commit_body)
        if message is not None or payload is not None:
            turn_body = load_json_payload(payload, default={}) if payload else {}
            if not isinstance(turn_body, dict):
                raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
            if message is not None:
                turn_body["message"] = message
            turn_body.setdefault("use_llm", use_llm)
            turn_body.setdefault("require_llm", require_llm)
            return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/blueprint/intake/turn", json_body=turn_body)
        return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/blueprint/intake")

    _execute(ctx, "spec craft", run)


@spec_app.command("generate")
def spec_generate(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    prompt: str = typer.Option("", "--prompt", help="Natural-language craft prompt."),
    use_llm: bool = typer.Option(False, "--use-llm/--no-llm", help="Use configured LLM."),
    require_llm: bool = typer.Option(False, "--require-llm/--no-require-llm", help="Require configured LLM."),
    allow_partial: bool = typer.Option(False, "--allow-partial", help="Allow partial intake generation."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
    safety_reason: str = typer.Option("", "--safety-reason", help="Audit reason for safety confirmation."),
    confirmed_by: str = typer.Option("", "--confirmed-by", help="Engineer confirming safety change."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Synthesize and commit an AF V3.0 blueprint from prompt or CraftDraft."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if prompt:
            body["prompt"] = prompt
        body.setdefault("use_llm", use_llm)
        body.setdefault("require_llm", require_llm)
        if allow_partial:
            body["allow_partial_intake"] = True
        if confirm_safety_critical:
            body["confirm_safety"] = True
        if safety_reason:
            body["safety_ack_reason"] = safety_reason
        if confirmed_by:
            body["confirmed_by"] = confirmed_by
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/blueprint/generate", json_body=body)

    _execute(ctx, "spec generate", run)


@spec_app.command("schema")
def spec_schema(ctx: typer.Context) -> None:
    """Show CraftSpec, patch DSL, device drivers, flow templates, and hardware schema."""
    def run(client: AutoBridgeClient) -> Any:
        from gateway.app.services.plc import craft_draft, patch_dsl, synthesizer_catalog

        templates = client.request("GET", f"{_AF_PREFIX}/flow-templates", params={"include_subflows": True})
        hardware = client.request("GET", f"{_AF_PREFIX}/hardware/catalog")
        return {
            "craft_schema": "opencontrol-craft-draft/2",
            "standard_nodes": list(craft_draft.STANDARD_NODES),
            "default_interlocks": list(craft_draft.DEFAULT_INTERLOCKS),
            "allowed_patch_kinds": sorted(patch_dsl.ALLOWED_PATCH_KINDS),
            "allowed_proposal_kinds": sorted(patch_dsl.ALLOWED_PROPOSAL_KINDS),
            "device_drivers": [
                {
                    "driver": p["driver"],
                    "default_id": p["default_id"],
                    "default_label": p["default_label"],
                    "keywords": list(p.get("keywords") or ()),
                }
                for p in synthesizer_catalog._DEVICE_PATTERNS
            ],
            "flow_templates": templates.get("templates", []),
            "controllers": hardware.get("controllers", []),
        }

    _execute(ctx, "spec schema", run)


@spec_app.command("get")
def spec_get(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    version: str | None = typer.Option(None, "--version", "-v", help="Optional immutable spec_hash."),
) -> None:
    """Read current project spec or a specific immutable version."""
    def run(client: AutoBridgeClient) -> Any:
        if version:
            return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/versions/{version}")
        return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}")

    _execute(ctx, "spec get", run)


@spec_app.command("patch")
def spec_patch(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    operation: str | None = typer.Option(None, "--operation", "-o", help="Patch operation JSON, @file.json, or '-'."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Proposal/operation JSON, @file.json, or '-'."),
    base_hash: str = typer.Option("", "--base-hash", help="Expected base spec_hash."),
    conversation_id: str = typer.Option("", "--conversation-id", help="Conversation ID."),
    apply: bool = typer.Option(True, "--apply/--no-apply", help="Apply proposal immediately."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL patch."),
    safety_reason: str = typer.Option("", "--safety-reason", help="Audit reason for safety confirmation."),
    confirmed_by: str = typer.Option("", "--confirmed-by", help="Engineer confirming safety change."),
) -> None:
    """Create and optionally apply a deterministic spec patch proposal."""
    def run(client: AutoBridgeClient) -> Any:
        raw = load_json_payload(operation or payload)
        if not isinstance(raw, dict):
            raise BridgeError("Patch payload must be a JSON object.", code="INVALID_JSON")
        if "operation" in raw and isinstance(raw["operation"], dict):
            op = raw["operation"]
            bh = str(raw.get("base_hash") or base_hash)
            cid = str(raw.get("conversation_id") or conversation_id)
        else:
            op = raw
            bh = base_hash
            cid = conversation_id
        return _propose_and_apply(
            client,
            project_id,
            op,
            base_hash=bh,
            conversation_id=cid,
            apply=apply,
            confirm_safety=confirm_safety_critical,
            safety_reason=safety_reason,
            confirmed_by=confirmed_by,
        )

    _execute(ctx, "spec patch", run)


@spec_app.command("templates")
def spec_templates(
    ctx: typer.Context,
    include_subflows: bool = typer.Option(False, "--include-subflows", help="Include subflow templates."),
    custom_only: bool = typer.Option(False, "--custom-only", help="List custom templates only."),
) -> None:
    """List standard and custom flow-node templates."""
    def run(client: AutoBridgeClient) -> Any:
        if custom_only:
            return client.request("GET", f"{_AF_PREFIX}/flow-templates/custom")
        return client.request("GET", f"{_AF_PREFIX}/flow-templates", params={"include_subflows": include_subflows})

    _execute(ctx, "spec templates", run)


@spec_app.command("save-template")
def spec_save_template(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    station_id: str = typer.Argument(..., help="Station ID (e.g. ST01)."),
    name: str = typer.Option("", "--name", "-n", help="Custom template name."),
    badge: str = typer.Option("CUSTOM v1", "--badge", help="Short badge."),
    description: str = typer.Option("", "--description", help="Template description."),
    keywords: str = typer.Option("", "--keywords", help="Comma-separated keywords."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Save an existing station as a reusable custom flow template."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if name:
            body["name"] = name
        if badge:
            body.setdefault("short_badge", badge)
        if description:
            body["description"] = description
        if keywords:
            body["keywords"] = [k.strip() for k in keywords.split(",") if k.strip()]
        return client.request(
            "POST",
            f"{_AF_PREFIX}/projects/{project_id}/stations/{station_id}/save-as-template",
            json_body=body,
        )

    _execute(ctx, "spec save-template", run)


@spec_app.command("delete-template")
def spec_delete_template(
    ctx: typer.Context,
    template_id: str = typer.Argument(..., help="Custom template ID."),
) -> None:
    """Delete a custom flow template."""
    _execute(
        ctx,
        "spec delete-template",
        lambda c: c.request("DELETE", f"{_AF_PREFIX}/flow-templates/custom/{template_id}"),
    )


@spec_app.command("apply-template")
def spec_apply_template(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    template_id: str = typer.Option("auto", "--template-id", "-t", help="Template ID or 'auto'."),
    station: str = typer.Option("", "--station", "-s", help="Target station ID."),
    name: str = typer.Option("", "--name", "-n", help="Station/node label."),
    mode: str = typer.Option("", "--mode", help="Instantiation mode (pair/station_only/attach_existing)."),
    wire_to_scheduler: bool | None = typer.Option(None, "--wire-to-scheduler/--no-wire-to-scheduler", help="Wire station to scheduler."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Operation JSON, @file.json, or '-'."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Instantiate a flow template on a project via proposal+apply."""
    def run(client: AutoBridgeClient) -> Any:
        op = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(op, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        op["kind"] = "instantiate_flow_node"
        if template_id:
            op.setdefault("template_id", template_id)
        if station:
            op["station"] = station
        if name:
            op["name"] = name
        if mode:
            op["mode"] = mode
        if wire_to_scheduler is not None:
            op["wire_to_scheduler"] = wire_to_scheduler
        return _propose_and_apply(
            client,
            project_id,
            op,
            confirm_safety=confirm_safety_critical,
            title="CLI Apply Template",
        )

    _execute(ctx, "spec apply-template", run)


@spec_app.command("positions")
def spec_positions(ctx: typer.Context, project_id: str = typer.Argument(..., help="Project ID.")) -> None:
    """List station/spare positions and their reserved status."""
    def run(client: AutoBridgeClient) -> Any:
        proj = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}")
        stations = (proj.get("project") or {}).get("stations") or []
        return {
            "project_id": project_id,
            "spec_hash": proj.get("spec_hash", ""),
            "positions": [
                {
                    "station": s.get("station"),
                    "number": s.get("number"),
                    "name": s.get("name"),
                    "location": s.get("location"),
                    "reserved": bool(s.get("reserved")),
                    "role": s.get("role"),
                }
                for s in stations
            ],
        }

    _execute(ctx, "spec positions", run)


@spec_app.command("reserve-position")
def spec_reserve_position(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    station: str = typer.Argument(..., help="Template instance station ID to clone from."),
    location: str = typer.Argument(..., help="New spare position location name."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Reserve a spare station position."""
    _execute(
        ctx,
        "spec reserve-position",
        lambda c: _propose_and_apply(
            c,
            project_id,
            {"kind": "reserve_position", "station": station, "location": location},
            confirm_safety=confirm_safety_critical,
            title="CLI Reserve Position",
        ),
    )


@spec_app.command("activate-position")
def spec_activate_position(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    station: str = typer.Argument(..., help="Reserved station ID to activate."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Activate a reserved spare station position."""
    _execute(
        ctx,
        "spec activate-position",
        lambda c: _propose_and_apply(
            c,
            project_id,
            {"kind": "activate_position", "station": station},
            confirm_safety=confirm_safety_critical,
            title="CLI Activate Position",
        ),
    )


@spec_app.command("delete-position")
def spec_delete_position(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    station: str = typer.Argument(..., help="Extra/reserved station ID to delete."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
    safety_reason: str = typer.Option("", "--safety-reason", help="Audit reason for safety confirmation."),
    confirmed_by: str = typer.Option("", "--confirmed-by", help="Engineer confirming safety change."),
) -> None:
    """Delete a spare/extra station position."""
    _execute(
        ctx,
        "spec delete-position",
        lambda c: _propose_and_apply(
            c,
            project_id,
            {"kind": "delete_position", "station": station},
            confirm_safety=confirm_safety_critical,
            safety_reason=safety_reason,
            confirmed_by=confirmed_by,
            title="CLI Delete Position",
        ),
    )


# ---------------------------------------------------------------- io


@io_app.command("list")
def io_list(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    use_llm: bool = typer.Option(False, "--use-llm", help="Include LLM suggestions."),
) -> None:
    """List IO signals, binding state, host comm, and external DBs."""
    _execute(
        ctx,
        "io list",
        lambda c: c.request("GET", f"{_AF_PREFIX}/projects/{project_id}/io-bindings", params={"use_llm": use_llm}),
    )


@io_app.command("files")
def io_files(ctx: typer.Context, project_id: str = typer.Argument(..., help="Project ID.")) -> None:
    """List uploaded engineering documents and parsed facts."""
    _execute(ctx, "io files", lambda c: c.request("GET", f"{_AF_PREFIX}/projects/{project_id}/documents"))


@io_app.command("import-files")
def io_import_files(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    file_path: str = typer.Argument(..., help="Path to .xlsx/.xlsm/.csv/.pdf/.scl/.db/.txt file."),
    doc_kind: str = typer.Option("auto", "--doc-kind", help="Document kind: auto, io_excel, tia_pdf, host_comm, db_scl."),
) -> None:
    """Upload and parse an engineering document into project facts."""
    def run(client: AutoBridgeClient) -> Any:
        path, raw = _read_bytes_file(file_path)
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return client.request(
            "POST",
            f"{_AF_PREFIX}/projects/{project_id}/documents/upload",
            files={"file": (path.name, raw, mime)},
            data={"doc_kind": doc_kind},
        )

    _execute(ctx, "io import-files", run)


@io_app.command("proposals")
def io_proposals(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    auto: bool = typer.Option(False, "--auto", help="Apply high-confidence auto IO bindings."),
    use_llm: bool = typer.Option(False, "--use-llm", help="Enable LLM matching."),
) -> None:
    """Inspect IO binding proposals or auto-apply high-confidence matches."""
    def run(client: AutoBridgeClient) -> Any:
        if auto:
            return client.request(
                "POST",
                f"{_AF_PREFIX}/projects/{project_id}/io-bindings/auto",
                json_body={"use_llm": use_llm},
            )
        return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/io-bindings", params={"use_llm": use_llm})

    _execute(ctx, "io proposals", run)


@io_app.command("bind")
def io_bind(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    signal: str | None = typer.Option(None, "--signal", "-s", help="Logical signal name."),
    address: str | None = typer.Option(None, "--address", "-a", help="Physical IO address (e.g. %I0.0)."),
    tag_name: str = typer.Option("", "--tag-name", "-t", help="Optional PLC tag name."),
    bindings: str | None = typer.Option(None, "--bindings", "-b", help="Bindings JSON list/object, @file.json, or '-'."),
    allow_manual: bool = typer.Option(True, "--allow-manual/--no-allow-manual", help="Allow manual IO addresses."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Bind one or more logical signals to physical IO addresses."""
    def run(client: AutoBridgeClient) -> Any:
        if bindings:
            loaded = load_json_payload(bindings)
            if isinstance(loaded, dict) and "bindings" in loaded:
                body = dict(loaded)
            elif isinstance(loaded, list):
                body = {"bindings": loaded}
            else:
                raise BridgeError("--bindings must be a JSON list or {bindings: [...]}.", code="VALIDATION_ERROR")
        elif signal and address is not None:
            item: dict[str, Any] = {"signal": signal, "address": address}
            if tag_name:
                item["tag_name"] = tag_name
            body = {"bindings": [item]}
        else:
            raise BridgeError("Provide --signal and --address, or --bindings.", code="VALIDATION_ERROR")
        body.setdefault("allow_manual", allow_manual)
        if confirm_safety_critical:
            body["confirm_safety"] = True
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/io-bindings/apply", json_body=body)

    _execute(ctx, "io bind", run)


@io_app.command("unbind")
def io_unbind(
    ctx: typer.Context,
    project_id: Annotated[str, typer.Argument(help="Project ID.")],
    signals: Annotated[list[str], typer.Argument(help="Signal names to unbind.")],
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Unbind physical addresses and tag names from logical signals."""
    def run(client: AutoBridgeClient) -> Any:
        body = {
            "bindings": [{"signal": sig, "address": "", "tag_name": ""} for sig in signals],
            "allow_manual": True,
            "confirm_safety": confirm_safety_critical,
        }
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/io-bindings/apply", json_body=body)

    _execute(ctx, "io unbind", run)


@io_app.command("host-comm")
def io_host_comm(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    items: str = typer.Option(..., "--items", "-i", help="Host comm items JSON, @file.json, or '-'."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Apply DB_Host communication table items (cmd/status/param)."""
    def run(client: AutoBridgeClient) -> Any:
        loaded = load_json_payload(items)
        if isinstance(loaded, dict) and "items" in loaded:
            body = dict(loaded)
        elif isinstance(loaded, list):
            body = {"items": loaded}
        else:
            raise BridgeError("--items must be a JSON list or {items: [...]}.", code="VALIDATION_ERROR")
        if confirm_safety_critical:
            body["confirm_safety"] = True
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/host-comm/apply", json_body=body)

    _execute(ctx, "io host-comm", run)


@io_app.command("db-parse")
def io_db_parse(
    ctx: typer.Context,
    project_id_or_file: str = typer.Argument(..., help="Project ID (with file_path) or standalone DB SCL file path."),
    file_path: str | None = typer.Argument(None, help="DB SCL/TXT/DB file path when project_id is provided."),
) -> None:
    """Parse a DB SCL file (into a project if project_id is provided, or locally)."""
    if file_path is not None:
        def run(client: AutoBridgeClient) -> Any:
            path, raw = _read_bytes_file(file_path)
            mime = mimetypes.guess_type(path.name)[0] or "text/plain"
            return client.request(
                "POST",
                f"{_AF_PREFIX}/projects/{project_id_or_file}/documents/upload",
                files={"file": (path.name, raw, mime)},
                data={"doc_kind": "db_scl"},
            )

        _execute(ctx, "io db-parse", run)
        return

    def run_local() -> Any:
        from gateway.app.services.plc import blueprint_docs
        from plc_engine.af.station.spec import SpecError

        path, raw = _read_bytes_file(project_id_or_file)
        try:
            return blueprint_docs.parse_db_scl_bytes(raw, path.name)
        except SpecError as exc:
            raise BridgeError(
                str(exc),
                status_code=422,
                code=getattr(exc, "code", "") or "db_parse_error",
                diagnostics=list(getattr(exc, "diagnostics", None) or []),
            ) from exc

    _execute_local(ctx, "io db-parse", run_local)


@io_app.command("db-bind")
def io_db_bind(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    db_blocks: str | None = typer.Option(None, "--db-blocks", "-d", help="DB blocks JSON, @file.json, or '-'."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL changes."),
) -> None:
    """Bind external DB blocks into project cell.yaml."""
    def run(client: AutoBridgeClient) -> Any:
        body: dict[str, Any] = {}
        if db_blocks:
            loaded = load_json_payload(db_blocks)
            if isinstance(loaded, dict):
                body = dict(loaded)
            elif isinstance(loaded, list):
                body = {"db_blocks": loaded}
            else:
                raise BridgeError("--db-blocks must be a JSON list or object.", code="VALIDATION_ERROR")
        if confirm_safety_critical:
            body["confirm_safety"] = True
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/db-blocks/bind", json_body=body)

    _execute(ctx, "io db-bind", run)


@io_app.command("s7f-put")
def io_s7f_put(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    payload: str = typer.Option(..., "--payload", "-p", help="Hardware binding JSON, @file.json, or '-'."),
    binding_id: str = typer.Option("siemens-f", "--binding-id", "-b", help="Target binding ID."),
) -> None:
    """Create or merge-update a hardware binding (including S7-1515F safety channels)."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload)
        if not isinstance(body, dict):
            raise BridgeError("Binding payload must be a JSON object.", code="VALIDATION_ERROR")
        return client.request("PUT", f"{_AF_PREFIX}/projects/{project_id}/bindings/{binding_id}", json_body=body)

    _execute(ctx, "io s7f-put", run)


@io_app.command("hardware-catalog")
def io_hardware_catalog(ctx: typer.Context) -> None:
    """List built-in PLC controller hardware catalog."""
    _execute(ctx, "io hardware-catalog", lambda c: c.request("GET", f"{_AF_PREFIX}/hardware/catalog"))


@io_app.command("hardware-bindings")
def io_hardware_bindings(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    binding_id: str | None = typer.Option(None, "--binding-id", "-b", help="Binding ID for delete."),
    delete: bool = typer.Option(False, "--delete", help="Delete the specified binding_id."),
) -> None:
    """List or delete project 1xN hardware bindings."""
    def run(client: AutoBridgeClient) -> Any:
        if delete:
            if not binding_id:
                raise BridgeError("--binding-id is required with --delete.", code="VALIDATION_ERROR")
            return client.request("DELETE", f"{_AF_PREFIX}/projects/{project_id}/bindings/{binding_id}")
        return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/bindings")

    _execute(ctx, "io hardware-bindings", run)


# ---------------------------------------------------------------- verify


@verify_app.command("preflight")
def verify_preflight(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash (defaults to head)."),
) -> None:
    """Run release scope, blockers, and hardware fit preflight check."""
    def run(client: AutoBridgeClient) -> Any:
        resolved = _resolve_spec_hash(client, project_id, spec_hash)
        return client.request(
            "GET",
            f"{_AF_PREFIX}/projects/{project_id}/release",
            params={"spec_hash": resolved},
        )

    _execute(ctx, "verify preflight", run)


@verify_app.command("replay")
def verify_replay(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    scans: str = typer.Option(..., "--scans", "-s", help="Scans JSON array/object, @file.json, or '-'."),
    station: str = typer.Option("", "--station", help="Optional single station ID."),
    scenario_name: str = typer.Option("", "--scenario-name", help="Optional scenario label."),
    conversation_id: str = typer.Option("", "--conversation-id", help="Optional proposal conversation ID."),
    proposal_id: str = typer.Option("", "--proposal-id", help="Optional proposal ID."),
) -> None:
    """Run deterministic AF cell or station scan replay."""
    def run(client: AutoBridgeClient) -> Any:
        loaded = load_json_payload(scans)
        if isinstance(loaded, dict):
            body = dict(loaded)
        elif isinstance(loaded, list):
            body = {"scans": loaded}
        else:
            raise BridgeError("--scans must be a JSON list or {scans: [...]}.", code="VALIDATION_ERROR")
        if station:
            body["station"] = station
        if scenario_name:
            body["scenario_name"] = scenario_name
        if conversation_id:
            body["conversation_id"] = conversation_id
        if proposal_id:
            body["proposal_id"] = proposal_id
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/replay", json_body=body)

    _execute(ctx, "verify replay", run)


@verify_app.command("coordination")
def verify_coordination(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    prompt: str = typer.Option("", "--prompt", help="Shared-zone / mutual exclusion prompt."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash (defaults to head)."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Analyze shared-zone coordination policy."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        body["spec_hash"] = str(body.get("spec_hash") or _resolve_spec_hash(client, project_id, spec_hash))
        if prompt:
            body["prompt"] = prompt
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/coordination/understand", json_body=body)

    _execute(ctx, "verify coordination", run)


@verify_app.command("evidence")
def verify_evidence(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash (defaults to head)."),
) -> None:
    """Get requirement traceability, trials, and engineering evidence report."""
    def run(client: AutoBridgeClient) -> Any:
        resolved = _resolve_spec_hash(client, project_id, spec_hash)
        return client.request(
            "GET",
            f"{_AF_PREFIX}/projects/{project_id}/evidence",
            params={"spec_hash": resolved},
        )

    _execute(ctx, "verify evidence", run)


@verify_app.command("methods-draft")
def verify_methods_draft(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    payload: str = typer.Option(..., "--payload", "-p", help="Method draft JSON, @file.json, or '-'."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash."),
) -> None:
    """Draft a project-local engineering method case."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload)
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if not body.get("spec_hash"):
            body["spec_hash"] = _resolve_spec_hash(client, project_id, spec_hash)
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/methods/drafts", json_body=body)

    _execute(ctx, "verify methods-draft", run)


@verify_app.command("methods-approve")
def verify_methods_approve(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    draft_id: str = typer.Option("", "--draft-id", help="Draft ID (32-hex)."),
    digest: str = typer.Option("", "--digest", help="Draft digest."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash."),
    confirm: bool = typer.Option(True, "--confirm/--no-confirm", help="Confirm approval."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Approval JSON, @file.json, or '-'."),
) -> None:
    """Approve a drafted engineering method."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if draft_id:
            body["draft_id"] = draft_id
        if digest:
            body["digest"] = digest
        if not body.get("spec_hash"):
            body["spec_hash"] = _resolve_spec_hash(client, project_id, spec_hash)
        body.setdefault("confirm", confirm)
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/methods/approve", json_body=body)

    _execute(ctx, "verify methods-approve", run)


@verify_app.command("methods-review")
def verify_methods_review(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash."),
    samples: str | None = typer.Option(None, "--samples", help="Optional Case samples JSON or @file.json."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Review JSON, @file.json, or '-'."),
) -> None:
    """Review locked/unlocked methods, capabilities, and sampling reports."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if not body.get("spec_hash"):
            body["spec_hash"] = _resolve_spec_hash(client, project_id, spec_hash)
        if samples:
            body["samples"] = load_json_payload(samples)
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/methods/review", json_body=body)

    _execute(ctx, "verify methods-review", run)


@verify_app.command("methods-decide")
def verify_methods_decide(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    payload: str = typer.Option(..., "--payload", "-p", help="Decision JSON, @file.json, or '-'."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash."),
) -> None:
    """Evaluate and optionally record a task pause/resume engineering decision."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload)
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if not body.get("spec_hash"):
            body["spec_hash"] = _resolve_spec_hash(client, project_id, spec_hash)
        return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/methods/decision", json_body=body)

    _execute(ctx, "verify methods-decide", run)


@verify_app.command("capabilities")
def verify_capabilities(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Optional spec_hash."),
    probe: bool = typer.Option(False, "--probe", help="Run a target probe instead of status lookup."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="Probe JSON, @file.json, or '-'."),
) -> None:
    """Inspect device capabilities and target probe status, or run an offline probe."""
    def run(client: AutoBridgeClient) -> Any:
        if probe or payload:
            body = load_json_payload(payload, default={}) if payload else {}
            if not isinstance(body, dict):
                raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
            if not body.get("spec_hash"):
                body["spec_hash"] = _resolve_spec_hash(client, project_id, spec_hash)
            return client.request("POST", f"{_AF_PREFIX}/projects/{project_id}/targets/probe", json_body=body)
        params = {"spec_hash": spec_hash} if spec_hash else None
        probe_status = client.request(
            "GET",
            f"{_AF_PREFIX}/projects/{project_id}/targets/probe/status",
            params=params,
        )
        proj = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}")
        resolved_hash = spec_hash or str(proj.get("spec_hash") or "")
        review_data: dict[str, Any] = {}
        if resolved_hash:
            review_data = client.request(
                "POST",
                f"{_AF_PREFIX}/projects/{project_id}/methods/review",
                json_body={"spec_hash": resolved_hash},
            )
        return {
            "project_id": project_id,
            "spec_hash": resolved_hash,
            "capabilities": review_data.get("capabilities", []),
            "sampling": review_data.get("sampling", []),
            "probe_status": probe_status,
        }

    _execute(ctx, "verify capabilities", run)


# ---------------------------------------------------------------- export


def _enforce_safety_flag_on_preflight(data: dict[str, Any], confirm_safety_critical: bool) -> None:
    if confirm_safety_critical:
        return
    if str(data.get("risk_level") or "").upper() == "SAFETY_CRITICAL" or data.get("requires_second_confirmation"):
        raise BridgeError(
            "Release gate requires SAFETY_CRITICAL confirmation (--confirm-safety-critical).",
            status_code=409,
            code="SAFETY_CRITICAL",
            detail=data,
            hint="Re-run with --confirm-safety-critical after reviewing the release scope.",
        )


@export_app.command("preflight")
def export_preflight(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash (defaults to head)."),
    binding_id: str | None = typer.Option(None, "--binding-id", "-b", help="Optional 1xN binding ID."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Acknowledge SAFETY_CRITICAL release gate."),
) -> None:
    """Run export preflight checks (release scope + optional binding hardware fit)."""
    def run(client: AutoBridgeClient) -> Any:
        resolved = _resolve_spec_hash(client, project_id, spec_hash)
        params: dict[str, Any] = {"spec_hash": resolved}
        if confirm_safety_critical:
            params["confirm_safety_critical"] = "true"
        if binding_id:
            params["binding_id"] = binding_id
        release = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/release", params=params)
        _enforce_safety_flag_on_preflight(release, confirm_safety_critical)
        return release

    _execute(ctx, "export preflight", run)


@export_app.command("bundle")
def export_bundle(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    binding_id: str | None = typer.Option(None, "--binding-id", "-b", help="Optional 1xN binding ID."),
    output: str | None = typer.Option(None, "--output", "-o", help="Write ZIP bundle to file path."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL export."),
) -> None:
    """Export L1 CODESYS or binding-scoped bundle (JSON manifest or ZIP archive)."""
    def run(client: AutoBridgeClient) -> Any:
        params: dict[str, Any] = {}
        if binding_id:
            params["binding_id"] = binding_id
        if confirm_safety_critical:
            params["confirm_safety_critical"] = "true"

        try:
            if output:
                path = f"{_AF_PREFIX}/projects/{project_id}/export/download" if binding_id else f"{_AF_PREFIX}/projects/{project_id}/export/codesys/download"
                status, headers, content = client.request_raw("GET", path, params=params or None)
                out_path = Path(output)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(content)
                return {
                    "status_code": status,
                    "output": str(out_path),
                    "bytes": len(content),
                    "content_disposition": headers.get("content-disposition", ""),
                }
            path = f"{_AF_PREFIX}/projects/{project_id}/export" if binding_id else f"{_AF_PREFIX}/projects/{project_id}/export/codesys"
            return client.request("POST", path, params=params or None)
        except BridgeError as err:
            if is_safety_critical_error(err) and not confirm_safety_critical:
                raise
            raise

    _execute(ctx, "export bundle", run)


@export_app.command("tia-package")
def export_tia_package(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    job_id: str | None = typer.Option(None, "--job-id", help="Existing native build job ID."),
    spec_hash: str | None = typer.Option(None, "--spec-hash", help="Target spec_hash."),
    expected_source: str = typer.Option("", "--expected-source", help="Expected source_sha256."),
    confirmation: str = typer.Option("", "--confirmation", help="Release fingerprint confirmation."),
    output: str | None = typer.Option(None, "--output", "-o", help="Download archive ZIP for --job-id to path."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Confirm SAFETY_CRITICAL build."),
) -> None:
    """Start a TIA V19 native package build, check job status, or download archive."""
    def run(client: AutoBridgeClient) -> Any:
        params = {"confirm_safety_critical": "true"} if confirm_safety_critical else None
        if job_id and output:
            status, headers, content = client.request_raw(
                "GET",
                f"{_AF_PREFIX}/projects/{project_id}/native/{job_id}/archive",
                params=params,
            )
            out_path = Path(output)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(content)
            return {
                "status_code": status,
                "job_id": job_id,
                "output": str(out_path),
                "bytes": len(content),
                "content_disposition": headers.get("content-disposition", ""),
            }
        if job_id:
            return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/native/{job_id}", params=params)

        resolved_hash = _resolve_spec_hash(client, project_id, spec_hash)
        resolved_source = expected_source
        resolved_conf = confirmation
        if not resolved_source:
            proj = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}")
            resolved_source = str(proj.get("source_sha256") or "")
        if not resolved_conf:
            rel = client.request(
                "GET",
                f"{_AF_PREFIX}/projects/{project_id}/release",
                params={"spec_hash": resolved_hash, **(params or {})},
            )
            _enforce_safety_flag_on_preflight(rel, confirm_safety_critical)
            resolved_conf = str(rel.get("fingerprint") or "")
        return client.request(
            "POST",
            f"{_AF_PREFIX}/projects/{project_id}/native",
            params=params,
            json_body={
                "expected_hash": resolved_hash,
                "expected_source": resolved_source,
                "confirmation": resolved_conf,
            },
        )

    _execute(ctx, "export tia-package", run)


@export_app.command("artifacts")
def export_artifacts(
    ctx: typer.Context,
    project_id: str = typer.Argument(..., help="Project ID."),
    job_id: str | None = typer.Option(None, "--job-id", help="Optional specific job ID."),
    confirm_safety_critical: bool = typer.Option(False, "--confirm-safety-critical", help="Acknowledge SAFETY_CRITICAL gate."),
) -> None:
    """List build jobs, bindings, and CODESYS CLI export capability for a project."""
    def run(client: AutoBridgeClient) -> Any:
        params = {"confirm_safety_critical": "true"} if confirm_safety_critical else None
        if job_id:
            return client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/native/{job_id}", params=params)
        jobs_data = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/jobs", params=params)
        bindings_data = client.request("GET", f"{_AF_PREFIX}/projects/{project_id}/bindings")
        codesys_cli = client.request("GET", f"{_AF_PREFIX}/hardware/codesys-cli")
        return {
            "project_id": project_id,
            "jobs": jobs_data.get("jobs", []),
            "bindings": bindings_data.get("bindings", []),
            "codesys_cli": codesys_cli,
        }

    _execute(ctx, "export artifacts", run)


# ---------------------------------------------------------------- llm


@llm_app.command("presets")
def llm_presets(ctx: typer.Context) -> None:
    """List built-in LLM provider presets."""
    _execute(ctx, "llm presets", lambda c: c.request("GET", f"{_LLM_PREFIX}/presets"))


@llm_app.command("list")
def llm_list(ctx: typer.Context) -> None:
    """List saved LLM provider profiles (secrets masked)."""
    _execute(ctx, "llm list", lambda c: c.request("GET", f"{_LLM_PREFIX}/providers"))


@llm_app.command("add")
def llm_add(
    ctx: typer.Context,
    name: str = typer.Option("", "--name", "-n", help="Provider display name."),
    preset_id: str = typer.Option("", "--preset-id", help="Preset ID (e.g. deepseek, ollama, openai)."),
    protocol: str = typer.Option("", "--protocol", help="openai_compatible, anthropic, gemini, or ollama."),
    base_url: str = typer.Option("", "--base-url", help="Provider API base URL."),
    model: str = typer.Option("", "--model", help="Default model ID."),
    secret_mode: str = typer.Option("", "--secret-mode", help="keychain, env_var, or none."),
    api_key: str = typer.Option("", "--api-key", help="API key (stored in OS vault, never in project dir)."),
    api_key_env: str = typer.Option("", "--api-key-env", help="Env var name when secret_mode=env_var."),
    allow_lan: bool = typer.Option(False, "--allow-lan", help="Allow private/RFC1918 LAN IP URLs."),
    activate: bool = typer.Option(True, "--activate/--no-activate", help="Activate immediately."),
    role_bindings: str = typer.Option("", "--role-bindings", help="Comma-separated roles (default,fast,reasoning)."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Add a new LLM provider profile."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if name:
            body["name"] = name
        if preset_id:
            body["preset_id"] = preset_id
        if protocol:
            body["protocol"] = protocol
        if base_url:
            body["base_url"] = base_url
        if model:
            body["model"] = model
        if secret_mode:
            body["secret_mode"] = secret_mode
        if api_key:
            body["api_key"] = api_key
        if api_key_env:
            body["api_key_env"] = api_key_env
        if allow_lan:
            body["allow_lan"] = True
        body.setdefault("is_active", activate)
        if role_bindings:
            body["role_bindings"] = [r.strip() for r in role_bindings.split(",") if r.strip()]

        pid = str(body.get("preset_id") or "").strip()
        if pid and any(k not in body for k in ("protocol", "base_url", "model", "secret_mode")):
            presets_resp = client.request("GET", f"{_LLM_PREFIX}/presets")
            presets = presets_resp.get("presets", []) if isinstance(presets_resp, dict) else []
            matched = next((p for p in presets if isinstance(p, dict) and p.get("id") == pid), None)
            if matched:
                body.setdefault("name", matched.get("name", pid))
                body.setdefault("protocol", matched.get("protocol", "openai_compatible"))
                body.setdefault("base_url", matched.get("base_url", ""))
                body.setdefault("model", matched.get("default_model", ""))
                body.setdefault("secret_mode", matched.get("secret_mode", "keychain"))
        body.setdefault("secret_mode", "keychain")
        return client.request("POST", f"{_LLM_PREFIX}/providers", json_body=body)

    _execute(ctx, "llm add", run)


@llm_app.command("update")
def llm_update(
    ctx: typer.Context,
    provider_id: str = typer.Argument(..., help="Provider ID."),
    name: str = typer.Option("", "--name", "-n", help="Provider display name."),
    base_url: str = typer.Option("", "--base-url", help="Provider API base URL."),
    model: str = typer.Option("", "--model", help="Model ID."),
    secret_mode: str = typer.Option("", "--secret-mode", help="keychain, env_var, or none."),
    api_key: str = typer.Option("", "--api-key", help="New API key."),
    api_key_env: str = typer.Option("", "--api-key-env", help="Env var name."),
    allow_lan: bool | None = typer.Option(None, "--allow-lan/--no-allow-lan", help="Allow LAN IP URLs."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Update an existing LLM provider profile."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if name:
            body["name"] = name
        if base_url:
            body["base_url"] = base_url
        if model:
            body["model"] = model
        if secret_mode:
            body["secret_mode"] = secret_mode
        if api_key:
            body["api_key"] = api_key
        if api_key_env:
            body["api_key_env"] = api_key_env
        if allow_lan is not None:
            body["allow_lan"] = allow_lan
        return client.request("PUT", f"{_LLM_PREFIX}/providers/{provider_id}", json_body=body)

    _execute(ctx, "llm update", run)


@llm_app.command("activate")
def llm_activate(
    ctx: typer.Context,
    provider_id: str = typer.Argument(..., help="Provider ID."),
    roles: str = typer.Option("", "--roles", help="Comma-separated roles (default,fast,reasoning)."),
) -> None:
    """Activate an LLM provider profile and optionally assign roles."""
    def run(client: AutoBridgeClient) -> Any:
        body: dict[str, Any] = {}
        if roles:
            body["role_bindings"] = [r.strip() for r in roles.split(",") if r.strip()]
        return client.request("POST", f"{_LLM_PREFIX}/providers/{provider_id}/activate", json_body=body)

    _execute(ctx, "llm activate", run)


@llm_app.command("delete")
def llm_delete(
    ctx: typer.Context,
    provider_id: str = typer.Argument(..., help="Provider ID."),
) -> None:
    """Delete an LLM provider profile and its stored secret."""
    _execute(ctx, "llm delete", lambda c: c.request("DELETE", f"{_LLM_PREFIX}/providers/{provider_id}"))


@llm_app.command("discover-models")
def llm_discover_models(
    ctx: typer.Context,
    provider_id: str = typer.Option("", "--provider-id", help="Saved provider ID."),
    protocol: str = typer.Option("", "--protocol", help="Protocol type."),
    base_url: str = typer.Option("", "--base-url", help="Base URL."),
    api_key: str = typer.Option("", "--api-key", help="Optional API key."),
    allow_lan: bool = typer.Option(False, "--allow-lan", help="Allow LAN IP URLs."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Discover available models from a provider endpoint."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if provider_id:
            body["provider_id"] = provider_id
        if protocol:
            body["protocol"] = protocol
        if base_url:
            body["base_url"] = base_url
        if api_key:
            body["api_key"] = api_key
        if allow_lan:
            body["allow_lan"] = True
        return client.request("POST", f"{_LLM_PREFIX}/providers/discover-models", json_body=body)

    _execute(ctx, "llm discover-models", run)


@llm_app.command("test")
def llm_test(
    ctx: typer.Context,
    provider_id: str = typer.Option("", "--provider-id", help="Saved provider ID."),
    protocol: str = typer.Option("", "--protocol", help="Protocol type."),
    base_url: str = typer.Option("", "--base-url", help="Base URL."),
    model: str = typer.Option("", "--model", help="Model ID."),
    api_key: str = typer.Option("", "--api-key", help="Optional API key."),
    allow_lan: bool = typer.Option(False, "--allow-lan", help="Allow LAN IP URLs."),
    payload: str | None = typer.Option(None, "--payload", "-p", help="JSON payload, @file.json, or '-'."),
) -> None:
    """Test LLM provider connectivity and JSON-mode response."""
    def run(client: AutoBridgeClient) -> Any:
        body = load_json_payload(payload, default={}) if payload else {}
        if not isinstance(body, dict):
            raise BridgeError("Payload must be a JSON object.", code="INVALID_JSON")
        if provider_id:
            body["provider_id"] = provider_id
        if protocol:
            body["protocol"] = protocol
        if base_url:
            body["base_url"] = base_url
        if model:
            body["model"] = model
        if api_key:
            body["api_key"] = api_key
        if allow_lan:
            body["allow_lan"] = True
        return client.request("POST", f"{_LLM_PREFIX}/providers/test", json_body=body)

    _execute(ctx, "llm test", run)


@llm_app.command("status")
def llm_status(ctx: typer.Context) -> None:
    """Show active LLM status without exposing secrets."""
    _execute(ctx, "llm status", lambda c: c.request("GET", f"{_AF_PREFIX}/llm/status"))


# ---------------------------------------------------------------- mcp


@mcp_app.command("stdio")
def mcp_stdio(ctx: typer.Context) -> None:
    """Start the openControl MCP server on stdio transport."""
    state = _get_state(ctx)
    try:
        from agents.plc.mcp_server import run_stdio
    except ImportError as exc:
        err = BridgeError(
            f"MCP server module unavailable: {exc}",
            status_code=0,
            code="MCP_UNAVAILABLE",
            hint="Ensure agents.plc.mcp_server and mcp>=2.0.0 are installed.",
        )
        if state.json_mode:
            _emit_json({"ok": False, "command": "mcp stdio", "error": err.to_dict()}, err=True)
        else:
            _render_error_rich("mcp stdio", err)
        raise typer.Exit(code=4) from None
    run_stdio()


@mcp_app.command("info")
def mcp_info(ctx: typer.Context) -> None:
    """Print MCP client configuration snippets for stdio and Streamable HTTP."""
    def run() -> dict[str, Any]:
        state = _get_state(ctx)
        gw = (state.gateway_url or os.getenv("OPENCONTROL_GATEWAY_URL", "") or "http://127.0.0.1:8000").rstrip("/")
        return {
            "stdio": {
                "command": "opencontrol-mcp",
                "args": [],
                "env": {"OPENCONTROL_MODE": "auto", "OPENCONTROL_GATEWAY_URL": gw},
            },
            "stdio_cli_fallback": {
                "command": "opencontrol-cli",
                "args": ["mcp", "stdio"],
            },
            "streamable_http": {
                "url": f"{gw}/mcp",
                "transport": "streamable-http",
            },
        }

    _execute_local(ctx, "mcp info", run)


def main() -> None:
    """Console entrypoint for opencontrol-cli / plc-cli."""
    app()


if __name__ == "__main__":
    main()
