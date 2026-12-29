"""Contract tests for openControl MCP Server (4 resources, 13 tools, and FastAPI /mcp mount)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agents.plc.mcp_server import create_mcp_server
from gateway.app.main import app, create_app
from gateway.app.services.plc import llm_providers


@pytest.fixture(autouse=True)
def isolated_mcp_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("OPENCONTROL_CONFIG_DIR", str(tmp_path / "opencontrol_cfg"))
    monkeypatch.setenv("OPENCONTROL_SECRET_BACKEND", "file")
    monkeypatch.setenv("RESEARCHOS_DISABLE_LLM", "1")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("PLC_LLM_BASE_URL", raising=False)
    monkeypatch.delenv("PLC_LLM_API_KEY", raising=False)
    monkeypatch.delenv("PLC_LLM_MODEL", raising=False)


def _tool_payload(call_result: Any) -> dict[str, Any]:
    if getattr(call_result, "structured_content", None) is not None:
        return dict(call_result.structured_content)
    text = call_result.content[0].text
    return json.loads(text)


def _resource_json(contents: Any) -> dict[str, Any]:
    items = list(contents)
    assert items
    return json.loads(items[0].content)


def _parse_mcp_http_response(resp: Any) -> dict[str, Any]:
    ctype = (resp.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        return resp.json()
    for line in resp.text.splitlines():
        if line.startswith("data: "):
            raw = line[6:].strip()
            if raw:
                return json.loads(raw)
    raise AssertionError(f"Could not parse MCP HTTP response (status={resp.status_code}): {resp.text!r}")


@pytest.mark.asyncio
async def test_mcp_registration_counts_and_names() -> None:
    mcp = create_mcp_server(mode="direct")
    resources = await mcp.list_resources()
    templates = await mcp.list_resource_templates()
    tools = await mcp.list_tools()

    static_uris = {str(r.uri) for r in resources}
    template_uris = {str(t.uri_template) for t in templates}
    assert static_uris == {"opencontrol://catalog", "opencontrol://llm/status"}
    assert template_uris == {
        "opencontrol://projects/{project_id}/spec",
        "opencontrol://projects/{project_id}/evidence",
    }
    assert len(resources) + len(templates) == 4

    tool_names = {t.name for t in tools}
    assert len(tools) == 13
    assert tool_names == {
        "oc_project_manage",
        "oc_project_import",
        "oc_catalog_lookup",
        "oc_craft_draft",
        "oc_spec_read",
        "oc_spec_patch",
        "oc_template_manage",
        "oc_io_and_db_bind",
        "oc_hardware_binding",
        "oc_simulate_replay",
        "oc_engineering_audit",
        "oc_export_artifact",
        "oc_llm_status",
    }


@pytest.mark.asyncio
async def test_oc_catalog_lookup_and_catalog_resource() -> None:
    mcp = create_mcp_server(mode="direct")

    devices = _tool_payload(await mcp.call_tool("oc_catalog_lookup", {"action": "devices"}))
    assert devices["ok"] is True
    assert devices["data"]["count"] >= 5

    flows = _tool_payload(await mcp.call_tool("oc_catalog_lookup", {"action": "flow_templates"}))
    assert flows["ok"] is True
    assert any(t["id"] == "std.tool_rest_station" for t in flows["data"]["templates"])

    craft = _tool_payload(await mcp.call_tool("oc_catalog_lookup", {"action": "craft_schema"}))
    assert craft["ok"] is True
    assert craft["data"]["schema"] == "opencontrol-craft-draft/2"

    hw = _tool_payload(await mcp.call_tool("oc_catalog_lookup", {"action": "hardware_catalog"}))
    assert hw["ok"] is True
    assert hw["data"]["controllers"]

    catalog_doc = _resource_json(await mcp.read_resource("opencontrol://catalog"))
    assert catalog_doc["devices"]
    assert catalog_doc["flow_templates"]
    assert catalog_doc["controllers"]


@pytest.mark.asyncio
async def test_oc_llm_status_and_resource_never_leaks_secrets() -> None:
    secret_val = "sk-plaintext-secret-do-not-leak-9876"
    created = llm_providers.create_provider({
        "name": "DeepSeek 测试",
        "preset_id": "deepseek",
        "protocol": "openai_compatible",
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "secret_mode": "keychain",
        "api_key": secret_val,
        "is_active": True,
        "role_bindings": ["default", "fast"],
    })
    llm_providers.activate_provider(created["id"], roles=["default", "fast"])

    mcp = create_mcp_server(mode="direct")
    tool_res = _tool_payload(await mcp.call_tool("oc_llm_status", {"role": "fast"}))
    assert tool_res["ok"] is True
    serialized_tool = json.dumps(tool_res, ensure_ascii=False)
    assert secret_val not in serialized_tool
    assert tool_res["data"]["role_check"]["resolved"] is True
    assert tool_res["data"]["role_check"]["provider"]["has_secret"] is True
    assert "9876" in tool_res["data"]["role_check"]["provider"]["masked_key"]
    assert "****" in tool_res["data"]["role_check"]["provider"]["masked_key"]

    res_doc = _resource_json(await mcp.read_resource("opencontrol://llm/status"))
    serialized_res = json.dumps(res_doc, ensure_ascii=False)
    assert secret_val not in serialized_res
    assert any(p["id"] == created["id"] and p["has_secret"] for p in res_doc["providers"])


@pytest.mark.asyncio
async def test_mcp_project_spec_replay_audit_and_export_roundtrip() -> None:
    mcp = create_mcp_server(mode="direct")

    created = _tool_payload(
        await mcp.call_tool(
            "oc_project_manage",
            {"action": "create", "name": "MCP测试工程", "source": "kuka"},
        )
    )
    assert created["ok"] is True
    pid = created["data"]["project_id"]

    listed = _tool_payload(await mcp.call_tool("oc_project_manage", {"action": "list"}))
    assert any(item["project_id"] == pid for item in listed["data"]["projects"])

    spec = _tool_payload(await mcp.call_tool("oc_spec_read", {"action": "get_spec", "project_id": pid}))
    assert spec["ok"] is True
    assert spec["data"]["spec_hash"]

    stations = _tool_payload(await mcp.call_tool("oc_spec_read", {"action": "get_stations", "project_id": pid}))
    assert stations["ok"] is True
    assert stations["data"]["stations"]

    spec_res = _resource_json(await mcp.read_resource(f"opencontrol://projects/{pid}/spec"))
    assert spec_res["project_id"] == pid
    assert spec_res["spec_hash"]

    ev_res = _resource_json(await mcp.read_resource(f"opencontrol://projects/{pid}/evidence"))
    assert ev_res["project_id"] == pid

    replay = _tool_payload(
        await mcp.call_tool(
            "oc_simulate_replay",
            {
                "action": "replay",
                "project_id": pid,
                "scans": [{"inputs": {}}, {"inputs": {}}],
            },
        )
    )
    assert replay["ok"] is True
    assert replay["data"]["trace"]

    audit = _tool_payload(
        await mcp.call_tool(
            "oc_engineering_audit",
            {"action": "preflight", "project_id": pid},
        )
    )
    assert audit["ok"] is True
    assert "release" in audit["data"] and "evidence" in audit["data"]

    blocked_tia = _tool_payload(
        await mcp.call_tool(
            "oc_export_artifact",
            {
                "action": "tia_package",
                "project_id": pid,
                "confirm_safety_critical": False,
            },
        )
    )
    assert blocked_tia["ok"] is False
    assert blocked_tia["error"]["code"] == "SAFETY_CRITICAL"

    deleted = _tool_payload(await mcp.call_tool("oc_project_manage", {"action": "delete", "project_id": pid}))
    assert deleted["ok"] is True
    trash = _tool_payload(await mcp.call_tool("oc_project_manage", {"action": "list_trash"}))
    assert any(item["project_id"] == pid for item in trash["data"]["projects"])
    restored = _tool_payload(await mcp.call_tool("oc_project_manage", {"action": "restore", "project_id": pid}))
    assert restored["ok"] is True
    assert restored["data"]["restored"] is True


def test_fastapi_mcp_mount_and_initialize_handshake() -> None:
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    with TestClient(create_app()) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/plc/llm/presets").status_code == 200

        init_resp = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-mcp-client", "version": "0.1.0"},
                },
            },
        )
        assert init_resp.status_code == 200, init_resp.text
        init_body = _parse_mcp_http_response(init_resp)
        assert init_body["result"]["serverInfo"]["name"] == "openControl"

        session_id = init_resp.headers.get("mcp-session-id")
        assert session_id

        session_headers = {**headers, "Mcp-Session-Id": session_id}
        notif_resp = client.post(
            "/mcp",
            headers=session_headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert notif_resp.status_code in {200, 202, 204}, notif_resp.text

        tools_resp = client.post(
            "/mcp",
            headers=session_headers,
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )
        assert tools_resp.status_code == 200, tools_resp.text
        tools_body = _parse_mcp_http_response(tools_resp)
        assert len(tools_body["result"]["tools"]) == 13

    # Verify repeated lifespan cycles on the module-level `app` do not raise RuntimeError
    with TestClient(app) as client_a:
        assert client_a.get("/health").status_code == 200
    with TestClient(app) as client_b:
        resp_b = client_b.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 10,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "pytest-mcp-restart", "version": "0.1.0"},
                },
            },
        )
        assert resp_b.status_code == 200, resp_b.text
