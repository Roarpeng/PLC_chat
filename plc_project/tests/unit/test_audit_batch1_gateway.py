"""Audit Batch 1 gateway security, locking, export gates, and lifespan tests."""
from __future__ import annotations

import ast
import io
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import openpyxl
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from starlette.websockets import WebSocketDisconnect

from gateway.app import config, main
from gateway.app.services.plc import (
    blueprint_docs,
    blueprint_projects as bp,
    export_orchestrator,
    openness_session,
    station_workspace,
)
from plc_engine.af.station.spec import SpecError
from plc_engine.targets.codesys import l2_bridge
from tests.unit.test_af_station_types import _files


@pytest.fixture(autouse=True)
def _isolated_work_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    config.get_settings.cache_clear()
    yield
    config.get_settings.cache_clear()


# ---------------------------------------------------------------- 1. Config, Auth, CORS, Host, Lifespan


def test_non_dev_rejects_default_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValidationError):
        config.Settings(ENV="production")

    with pytest.raises(ValidationError):
        config.Settings(ENV="production", JWT_SECRET="strong-prod-secret-value-1234567890")

    prod = config.Settings(
        ENV="production",
        JWT_SECRET="strong-prod-secret-value-1234567890",
        DEV_API_KEY="ros_ak_prod_real_secret_key",
    )
    assert prod.is_dev is False


def test_api_key_auth_http_and_websocket_when_require_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ENV", "dev")
    monkeypatch.setenv("REQUIRE_AUTH", "true")
    monkeypatch.setenv("AUTH_API_KEYS_ENABLED", "true")
    monkeypatch.setenv("DEV_API_KEY", "test-secret-api-key")
    config.get_settings.cache_clear()

    app = main.create_app()
    with TestClient(app) as client:
        # /health is exempt
        assert client.get("/health").status_code == 200

        # Missing or invalid API key -> 401
        assert client.get("/api/v1/plc/af-runtime/session").status_code == 401
        assert (
            client.get("/api/v1/plc/af-runtime/session", headers={"X-API-Key": "wrong"}).status_code
            == 401
        )

        # Valid X-API-Key or Bearer token -> 200
        assert (
            client.get(
                "/api/v1/plc/af-runtime/session",
                headers={"X-API-Key": "test-secret-api-key"},
            ).status_code
            == 200
        )
        assert (
            client.get(
                "/api/v1/plc/af-runtime/session",
                headers={"Authorization": "Bearer test-secret-api-key"},
            ).status_code
            == 200
        )

        # WebSocket auth via query param or header
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/v1/plc/af-runtime/ws"):
                pass

        with client.websocket_connect("/api/v1/plc/af-runtime/ws?api_key=test-secret-api-key") as ws:
            msg = ws.receive_json()
            assert "connected" in msg


def test_cors_never_combines_wildcard_with_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ORIGINS", "")
    config.get_settings.cache_clear()
    app = main.create_app()
    cors_mw = next(mw for mw in app.user_middleware if mw.cls.__name__ == "CORSMiddleware")
    assert cors_mw.kwargs["allow_origins"] == ["http://127.0.0.1:5173", "http://localhost:5173"]
    assert cors_mw.kwargs["allow_credentials"] is True

    monkeypatch.setenv("CORS_ORIGINS", "*")
    config.get_settings.cache_clear()
    app_star = main.create_app()
    cors_star = next(mw for mw in app_star.user_middleware if mw.cls.__name__ == "CORSMiddleware")
    assert cors_star.kwargs["allow_credentials"] is False


def test_main_run_defaults_to_loopback_and_lifespan_closes_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    import uvicorn

    monkeypatch.delenv("GATEWAY_HOST", raising=False)
    captured: dict[str, object] = {}
    monkeypatch.setattr(uvicorn, "run", lambda *args, **kwargs: captured.update(kwargs))
    main.run()
    assert captured["host"] == "127.0.0.1"

    monkeypatch.setenv("GATEWAY_HOST", "127.0.0.2")
    main.run()
    assert captured["host"] == "127.0.0.2"

    # Lifespan shutdown closes OPC UA session & stops Openness process
    from gateway.app.services.plc import runtime_debug

    events: list[str] = []

    async def fake_disconnect():
        events.append("opcua_closed")
        return {"ok": True}

    monkeypatch.setattr(runtime_debug, "disconnect", fake_disconnect)
    monkeypatch.setattr(openness_session, "stop_session", lambda: events.append("openness_stopped"))

    app = main.create_app()
    with TestClient(app):
        pass
    assert events == ["opcua_closed", "openness_stopped"]


# ---------------------------------------------------------------- 2. L2 Bridge RCE & Escape


def test_codesys_exe_allowlist_and_script_escaping(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CODESYS_CLI_EXE", raising=False)
    monkeypatch.delenv("OPENCONTROL_CODESYS_EXE", raising=False)
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "pf_empty"))
    monkeypatch.setenv("ProgramFiles(x86)", str(tmp_path / "pf86_empty"))

    evil_exe = tmp_path / "evil.exe"
    evil_exe.write_text("x", encoding="utf-8")
    with pytest.raises(SpecError) as exc_info:
        l2_bridge.validate_codesys_exe(str(evil_exe))
    assert exc_info.value.diagnostics[0]["code"] == "unapproved_codesys_exe"

    # Gateway service & router both reject unapproved codesys_exe
    proj = bp.create_project("L2白名单测试", source="yaml", files=_files())
    with pytest.raises(SpecError) as exc_orch:
        export_orchestrator.compile_codesys_l2(proj["project_id"], codesys_exe=str(evil_exe))
    assert exc_orch.value.diagnostics[0]["code"] == "unapproved_codesys_exe"

    client = TestClient(main.app)
    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{proj['project_id']}/codesys/l2-compile",
        json={"codesys_exe": str(evil_exe)},
    )
    assert res.status_code == 422

    # Allowlisted via CODESYS_CLI_EXE works
    monkeypatch.setenv("CODESYS_CLI_EXE", str(evil_exe))
    assert l2_bridge.validate_codesys_exe(str(evil_exe)) == evil_exe
    probe = l2_bridge.detect_codesys_cli()
    assert probe["available"] is True and probe["executable"] == str(evil_exe)

    # render_codesys_script escapes triple quotes / newlines safely
    injected_device = 'Ctrl"""\nimport os; os.system("calc")\n# '
    rendered = l2_bridge.render_codesys_script(
        tmp_path / "project.xml",
        tmp_path / "out.project",
        tmp_path / "out.projectarchive",
        tmp_path / "receipt.json",
        device_name=injected_device,
    )
    tree = ast.parse(rendered)
    ns: dict[str, object] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if node.targets[0].id == "DEVICE_NAME":
                ns["DEVICE_NAME"] = ast.literal_eval(node.value)
    assert ns["DEVICE_NAME"] == injected_device


# ---------------------------------------------------------------- 3. Export Blockers, Binding Fit & 404


def test_export_orchestrator_checks_release_blockers_and_binding_fit(tmp_path: Path) -> None:
    files = _files()
    # Mark step 10 as placeholder to trigger release blocker
    import yaml

    st_key = next(k for k in files if k.startswith("stations/"))
    st_doc = yaml.safe_load(files[st_key])
    st_doc["steps"][1]["placeholder"] = True
    files[st_key] = yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False)

    proj = bp.create_project("发布门禁测试", source="yaml", files=files)
    pid = proj["project_id"]
    bp.save_hardware_profile(
        pid,
        {
            "controller_model_id": "codesys_v35_generic",
            "profile_name": "CODESYS",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "HARDWIRED_SAFETY_RELAY",
                    "physical_address": "%IX0.0",
                }
            ],
        },
    )
    with pytest.raises(SpecError) as exc_blk:
        export_orchestrator.export_codesys_l1(pid)
    assert exc_blk.value.diagnostics[0]["code"] == "release_blocked"

    # Clean project + binding passes ws.with_binding(binding) into check_hardware_fit
    clean_proj = bp.create_project("绑定匹配测试", source="yaml", files=_files())
    cpid = clean_proj["project_id"]
    bp.save_binding(
        cpid,
        "cds_1",
        {
            "target": "codesys",
            "display_name": "CODESYS Binding",
            "controller_model_id": "codesys_v35_generic",
            "safety_channels": [
                {
                    "logical_signal": "Safety.EStopOk",
                    "channel_type": "HARDWIRED_SAFETY_RELAY",
                    "physical_address": "%IX0.0",
                }
            ],
        },
    )
    exported = export_orchestrator.export_for_binding(cpid, "cds_1")
    assert exported["hardware_fit"]["passed"] is True

    # Missing project / missing binding map cleanly to HTTP 404
    client = TestClient(main.app)
    assert client.get("/api/v1/plc/af-workspace/projects/prj-missing000000/bindings").status_code == 404
    assert client.delete(f"/api/v1/plc/af-workspace/projects/{cpid}/bindings/no_such_binding").status_code == 404


# ---------------------------------------------------------------- 4. Openness Lock & Startup Race


def test_openness_operation_lock_and_startup_wait(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    lock = openness_session.openness_operation_lock()
    assert isinstance(lock, type(threading.RLock()))

    fake_exe = tmp_path / "TiaOpenness.Server.exe"
    fake_exe.write_text("exe", encoding="utf-8")
    monkeypatch.setattr(openness_session, "_find_server_exe", lambda: fake_exe)
    monkeypatch.setattr(openness_session, "_session_proc", None)
    monkeypatch.setattr(openness_session.time, "sleep", lambda _s: None)

    checks = {"n": 0}

    def fake_health():
        checks["n"] += 1
        # Healthy after 3 poll ticks
        return {"ok": checks["n"] >= 4}

    class _FakeProc:
        def __init__(self):
            self.terminated = False

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

    proc = _FakeProc()
    monkeypatch.setattr(openness_session, "health", fake_health)
    monkeypatch.setattr(openness_session.subprocess, "Popen", lambda *a, **kw: proc)

    results: list[bool] = []
    t1 = threading.Thread(target=lambda: results.append(openness_session.ensure_session_running(required=True)))
    t2 = threading.Thread(target=lambda: results.append(openness_session.ensure_session_running(required=True)))
    t1.start()
    t2.start()
    t1.join(timeout=5)
    t2.join(timeout=5)
    assert results == [True, True]

    openness_session.stop_session()
    assert proc.terminated is True


# ---------------------------------------------------------------- 5. Station Workspace & Tabular ZIP Limits


def test_station_workspace_limits_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    too_many = {f"stations/S{i}.yaml": "x" for i in range(255)}
    too_many["cell.yaml"] = "a"
    too_many["af-driver-registry.yaml"] = "b"
    with pytest.raises(SpecError, match="256"):
        station_workspace._validate_files(too_many)

    target = tmp_path / "rec.json"
    monkeypatch.setattr(Path, "replace", lambda self, dst: (_ for _ in ()).throw(OSError("boom")))
    with pytest.raises(OSError):
        station_workspace._write_record(target, {"a": 1})
    assert list(tmp_path.glob("*.tmp")) == []


def test_read_tabular_sheets_rejects_zip_bomb_and_excess_dimensions() -> None:
    # > 500 ZIP entries
    buf_entries = io.BytesIO()
    with zipfile.ZipFile(buf_entries, "w") as zf:
        for i in range(501):
            zf.writestr(f"e{i}.xml", b"x")
    with pytest.raises(SpecError) as exc_entries:
        blueprint_docs._read_tabular_sheets(buf_entries.getvalue(), "many.xlsx")
    assert exc_entries.value.diagnostics[0]["code"] == "doc_too_large"

    # > 40 sheets
    wb = openpyxl.Workbook()
    wb.active.title = "S0"
    for i in range(1, 41):
        wb.create_sheet(f"S{i}")
    buf_sheets = io.BytesIO()
    wb.save(buf_sheets)
    with pytest.raises(SpecError) as exc_sheets:
        blueprint_docs._read_tabular_sheets(buf_sheets.getvalue(), "sheets.xlsx")
    assert exc_sheets.value.diagnostics[0]["code"] == "doc_too_large"
