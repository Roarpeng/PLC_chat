"""Contract tests for AutoBridgeClient, BridgeError, openControl CLI, and tia_cli shim."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from typer.testing import CliRunner

from agents.plc import cli, tia_cli
from agents.plc.bridge import AutoBridgeClient, BridgeError, exit_code_for_error
from gateway.app.services.plc import blueprint_io_binder
from gateway.app.services.plc import blueprint_projects as bp
from plc_engine.af.methods import library
from tests.unit.test_af_station_types import _files as _type_files

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_cli_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setenv("OPENCONTROL_MODE", "direct")
    monkeypatch.delenv("OPENCONTROL_OUTPUT", raising=False)
    monkeypatch.delenv("OPENCONTROL_API_KEY", raising=False)
    monkeypatch.setattr(blueprint_io_binder, "_llm_suggest_unmatched", lambda *a, **kw: {})


def _err_text(result: Any) -> str:
    try:
        if result.stderr:
            return str(result.stderr)
    except ValueError:
        pass
    return str(result.output)


def _invoke_json(*args: str, stdin_text: str | None = None) -> tuple[int, dict[str, Any]]:
    result = runner.invoke(cli.app, ["--json", *args], input=stdin_text)
    if result.exit_code == 0:
        return result.exit_code, json.loads(result.stdout)
    raw_err = _err_text(result).strip()
    return result.exit_code, json.loads(raw_err)


# ---------------------------------------------------------------- 1. tia_cli shim & BridgeError


def test_tia_cli_shim_reexports_app_and_main() -> None:
    assert tia_cli.app is cli.app
    assert tia_cli.main is cli.main


def test_bridge_error_to_dict_and_exit_codes() -> None:
    err_safety = BridgeError(
        "Safety critical confirmation required",
        status_code=409,
        code="SAFETY_CRITICAL",
        diagnostics=[{"code": "SAFETY_CRITICAL", "message": "confirm"}],
        detail={"risk_level": "SAFETY_CRITICAL"},
        hint="Pass --confirm-safety-critical",
    )
    d = err_safety.to_dict()
    assert d == {
        "message": "Safety critical confirmation required",
        "status_code": 409,
        "code": "SAFETY_CRITICAL",
        "diagnostics": [{"code": "SAFETY_CRITICAL", "message": "confirm"}],
        "detail": {"risk_level": "SAFETY_CRITICAL"},
        "hint": "Pass --confirm-safety-critical",
    }
    assert exit_code_for_error(err_safety) == 3
    assert exit_code_for_error(BridgeError("bad spec", status_code=422, code="validation_error")) == 2
    assert exit_code_for_error(BridgeError("unreachable", status_code=503, code="TRANSPORT_UNREACHABLE")) == 4
    assert exit_code_for_error(BridgeError("denied", status_code=403, code="forbidden")) == 4


# ---------------------------------------------------------------- 2. AutoBridgeClient modes & unwrapping


def test_auto_bridge_client_auto_selects_http_when_health_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPENCONTROL_MODE", raising=False)
    seen_headers: list[dict[str, str]] = []

    class FakeResponse:
        def __init__(self, status_code: int, payload: Any, headers: dict[str, str] | None = None) -> None:
            self.status_code = status_code
            self._payload = payload
            self.headers = headers or {"content-type": "application/json"}
            self.content = (payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8"))

        def json(self) -> Any:
            return self._payload

    class FakeHttpClient:
        def __init__(self, *, timeout: float) -> None:
            self.timeout = timeout

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def close(self) -> None:
            return None

        def get(self, url: str, headers: dict[str, str] | None = None) -> FakeResponse:
            seen_headers.append(dict(headers or {}))
            assert url == "http://127.0.0.1:8999/health"
            return FakeResponse(200, {"ok": True})

        def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
            seen_headers.append(dict(kwargs.get("headers") or {}))
            if url.endswith("/download"):
                return FakeResponse(200, b"PK\x03\x04zipbytes", {"content-type": "application/zip"})
            return FakeResponse(200, {"ok": True, "data": {"projects": [{"id": "p1"}]}})

    monkeypatch.setattr(httpx, "Client", FakeHttpClient)

    with AutoBridgeClient(
        mode="auto",
        gateway_url="http://127.0.0.1:8999/",
        api_key="secret-key-123",
    ) as client:
        assert client.active_mode == "http"
        data = client.request("GET", "/api/v1/plc/af-workspace/projects")
        assert data == {"projects": [{"id": "p1"}]}
        status, headers, raw = client.request_raw("GET", "/api/v1/plc/af-workspace/projects/p1/export/download")
        assert status == 200
        assert headers["content-type"] == "application/zip"
        assert raw == b"PK\x03\x04zipbytes"

    assert all(h.get("x-api-key") == "secret-key-123" for h in seen_headers)


def test_auto_bridge_client_auto_falls_back_to_direct_on_probe_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENCONTROL_MODE", raising=False)

    class FailingProbeClient:
        def __init__(self, *, timeout: float) -> None:
            self.timeout = timeout

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def get(self, url: str, headers: dict[str, str] | None = None) -> Any:
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "Client", FailingProbeClient)

    with AutoBridgeClient(mode="auto", gateway_url="http://127.0.0.1:8999") as client:
        assert client.active_mode == "direct"
        res = client.request("GET", "/api/v1/plc/af-workspace/projects")
        assert res == {"projects": []}


def test_auto_bridge_client_http_mode_never_falls_back(monkeypatch: pytest.MonkeyPatch) -> None:
    class DownClient:
        def __init__(self, *, timeout: float) -> None:
            self.timeout = timeout

        def close(self) -> None:
            return None

        def request(self, method: str, url: str, **kwargs: Any) -> Any:
            raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx, "Client", DownClient)

    with AutoBridgeClient(mode="http", gateway_url="http://127.0.0.1:8999") as client:
        assert client.active_mode == "http"
        with pytest.raises(BridgeError) as exc_info:
            client.request("GET", "/api/v1/plc/af-workspace/projects")
        assert exc_info.value.status_code == 503
        assert exc_info.value.code == "TRANSPORT_UNREACHABLE"


def test_auto_bridge_client_error_wrapping_and_safety_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    mini = FastAPI()

    @mini.get("/safety-403")
    def safety_403() -> None:
        raise HTTPException(
            status_code=403,
            detail={"code": "SAFETY_CRITICAL", "message": "需要安全确认", "diagnostics": [{"code": "SAFETY_CRITICAL"}]},
        )

    @mini.get("/envelope-fail")
    def envelope_fail() -> JSONResponse:
        return JSONResponse(status_code=200, content={"ok": False, "error": {"code": "PLCSIM_OFFLINE", "message": "offline"}})

    monkeypatch.setattr("gateway.app.main.create_app", lambda: mini)
    with AutoBridgeClient(mode="direct", api_key="k1") as client:
        with pytest.raises(BridgeError) as e1:
            client.request("GET", "/safety-403")
        assert e1.value.status_code == 403
        assert e1.value.code == "SAFETY_CRITICAL"
        assert exit_code_for_error(e1.value) == 3

        with pytest.raises(BridgeError) as e2:
            client.request("GET", "/envelope-fail")
        assert e2.value.code == "PLCSIM_OFFLINE"


# ---------------------------------------------------------------- 3. @file.json (UTF-8 BOM), stdin, OPENCONTROL_OUTPUT


def test_cli_json_bom_file_stdin_and_env_json_no_ansi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload_file = tmp_path / "create_bom.json"
    # Write with UTF-8 BOM (\xef\xbb\xbf) and a long name to ensure no Rich 80-col wrapping
    long_name = "CLI_BOM_Project_" + ("X" * 110)
    payload_file.write_text(
        json.dumps({"name": long_name[:120], "source": "kuka"}),
        encoding="utf-8-sig",
    )
    assert payload_file.read_bytes().startswith(b"\xef\xbb\xbf")

    monkeypatch.setenv("OPENCONTROL_OUTPUT", "json")
    res = runner.invoke(cli.app, ["project", "create", "--payload", f"@{payload_file}"])
    assert res.exit_code == 0, _err_text(res)
    assert "\x1b[" not in res.stdout
    parsed = json.loads(res.stdout)
    assert parsed["ok"] is True
    assert parsed["command"] == "project create"
    pid = parsed["data"]["project_id"]

    # Stdin '-' payload for spec patch
    patch_payload = json.dumps({
        "kind": "step",
        "station": "ST60",
        "step": 53,
        "changes": {"stable_ms": 500},
    })
    res_patch = runner.invoke(
        cli.app,
        ["spec", "patch", pid, "--operation", "-"],
        input=patch_payload,
    )
    assert res_patch.exit_code == 0, _err_text(res_patch)
    patch_out = json.loads(res_patch.stdout)
    assert patch_out["ok"] is True
    assert patch_out["data"]["spec_hash"]


# ---------------------------------------------------------------- 4. Project, Spec, IO, Verify, Export roundtrips & Exit codes 0/2/3/4


def test_cli_project_spec_io_verify_export_roundtrips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. project create / list / get / delete / trash / restore / import-tia
    code, created = _invoke_json("project", "create", "CLI产线", "--source", "kuka")
    assert code == 0
    pid = created["data"]["project_id"]

    code, listed = _invoke_json("project", "list")
    assert code == 0 and any(p["project_id"] == pid for p in listed["data"]["projects"])

    code, fetched = _invoke_json("project", "get", pid)
    assert code == 0 and fetched["data"]["project_id"] == pid

    code, deleted = _invoke_json("project", "delete", pid)
    assert code == 0 and deleted["data"]["deleted"] == pid

    code, trashed = _invoke_json("project", "trash")
    assert code == 0 and any(p["project_id"] == pid for p in trashed["data"]["projects"])

    code, restored = _invoke_json("project", "restore", pid)
    assert code == 0 and restored["data"]["restored"] is True

    # import-tia
    fb_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<Document><SW.Blocks.FB><AttributeList><Name>FB_Cli</Name></AttributeList></SW.Blocks.FB></Document>"
    )
    xml_json = tmp_path / "tia.json"
    xml_json.write_text(json.dumps({"name": "CLI_TIA", "xml_files": {"FB_Cli.xml": fb_xml}}), encoding="utf-8")
    code, tia_proj = _invoke_json("project", "import-tia", "--payload", f"@{xml_json}")
    assert code == 0 and "FB_Cli" in tia_proj["data"]["imported_objects"]

    # 2. spec craft -> generate -> schema -> get -> templates -> positions -> reserve -> activate -> delete (safety exit 3 -> confirm exit 0)
    code, craft_proj = _invoke_json("project", "create", "白板CLI工程", "--source", "blank")
    assert code == 0
    cpid = craft_proj["data"]["project_id"]

    code, turn_res = _invoke_json("spec", "craft", cpid, "--message", "压装工位检测在位后保护气缸压装并复位")
    assert code == 0 and turn_res["data"]["status"] == "ok"

    draft_patch = tmp_path / "draft_patch.json"
    draft_patch.write_text(
        json.dumps({
            "stations": [{"id": "s1", "name": "压装工位", "count": 1, "role": "station", "devices": ["保护气缸"]}],
            "parse_flow_text": "请求压装 -> 检测在位 -> 保护气缸伸出 -> 伸出到位 -> 保护气缸缩回",
            "safety": {"fault_reaction": "stop", "recovery_mode": "review_reset", "debounce_ms": 200},
        }),
        encoding="utf-8",
    )
    code, _ = _invoke_json("spec", "craft", cpid, "--patch-draft", f"@{draft_patch}")
    assert code == 0

    code, gen_res = _invoke_json("spec", "generate", cpid, "--prompt", "压装工位", "--confirm-safety-critical")
    assert code == 0 and gen_res["data"]["spec_hash"]

    code, schema_res = _invoke_json("spec", "schema")
    assert code == 0 and "standard_nodes" in schema_res["data"] and "allowed_patch_kinds" in schema_res["data"]

    code, spec_got = _invoke_json("spec", "get", cpid)
    assert code == 0 and spec_got["data"]["spec_hash"] == gen_res["data"]["spec_hash"]

    code, tpls = _invoke_json("spec", "templates")
    assert code == 0 and len(tpls["data"]["templates"]) >= 1

    code, saved_tpl = _invoke_json("spec", "save-template", cpid, "ST01", "--name", "CLI压装模板")
    assert code == 0
    custom_tid = saved_tpl["data"]["template"]["id"]
    code, del_tpl = _invoke_json("spec", "delete-template", custom_tid)
    assert code == 0 and del_tpl["data"]["deleted"] == custom_tid

    # Multi-instance positions & SAFETY_CRITICAL exit code 3 vs 0
    type_proj_file = tmp_path / "type_files.json"
    type_proj_file.write_text(json.dumps({"name": "多实例CLI", "source": "yaml", "files": _type_files()}), encoding="utf-8")
    code, tproj = _invoke_json("project", "create", "--payload", f"@{type_proj_file}")
    assert code == 0
    tpid = tproj["data"]["project_id"]

    code, _ = _invoke_json("spec", "apply-template", tpid, "--template-id", "std.general_work_station", "--name", "复检工位")
    assert code == 0

    code, pos_res = _invoke_json("spec", "positions", tpid)
    assert code == 0 and any(p["station"] == "ST02" for p in pos_res["data"]["positions"])

    code, _ = _invoke_json("spec", "reserve-position", tpid, "ST02", "备用工位3")
    assert code == 0
    code, pos_after_res = _invoke_json("spec", "positions", tpid)
    assert code == 0
    reserved_sid = next(p["station"] for p in pos_after_res["data"]["positions"] if p["reserved"])

    code, _ = _invoke_json("spec", "activate-position", tpid, reserved_sid)
    assert code == 0

    # Delete position triggers SAFETY_CRITICAL without --confirm-safety-critical -> exit 3
    code, err_safety = _invoke_json("spec", "delete-position", tpid, reserved_sid)
    assert code == 3
    assert err_safety["ok"] is False

    # With --confirm-safety-critical -> exit 0
    code, ok_del = _invoke_json("spec", "delete-position", tpid, reserved_sid, "--confirm-safety-critical")
    assert code == 0 and ok_del["data"]["spec_hash"]

    # 3. io commands: import-files, files, list, proposals, bind, unbind, host-comm, db-parse, db-bind, s7f-put, hardware-catalog, hardware-bindings
    io_csv = tmp_path / "io_table.csv"
    io_csv.write_text(
        "Name,Logical Address,Data Type,Comment\n"
        "EE_Trigger,%Q0.5,Bool,夹爪触发\n",
        encoding="utf-8",
    )
    code, imp_res = _invoke_json("io", "import-files", pid, str(io_csv))
    assert code == 0 and imp_res["data"]["document"]["filename"] == "io_table.csv"

    code, files_res = _invoke_json("io", "files", pid)
    assert code == 0 and len(files_res["data"]["documents"]) >= 1

    code, io_list_res = _invoke_json("io", "list", pid)
    assert code == 0 and "rows" in io_list_res["data"]

    code, props_res = _invoke_json("io", "proposals", pid)
    assert code == 0 and "summary" in props_res["data"]

    code, bind_res = _invoke_json("io", "bind", pid, "--signal", "EE_Trigger", "--address", "%Q5.0")
    assert code == 0 and bind_res["data"]["spec_hash"]

    code, unbind_res = _invoke_json("io", "unbind", pid, "EE_Trigger")
    assert code == 0 and unbind_res["data"]["spec_hash"]

    hc_file = tmp_path / "host_comm.json"
    hc_file.write_text(json.dumps([{"field_name": "CliCmd", "direction": "cmd", "data_type": "Bool", "offset": "0.0"}]), encoding="utf-8")
    code, hc_res = _invoke_json("io", "host-comm", pid, "--items", f"@{hc_file}")
    assert code == 0 and "CliCmd" in hc_res["data"]["project"]["host"]["cmds"]

    db_file = tmp_path / "DB_Vision.scl"
    db_file.write_text(
        'DATA_BLOCK "DB_Vision"\n{ S7_Optimized_Access := \'FALSE\' }\nVERSION : 0.1\n   STRUCT\n      ResultOk : Bool;\n   END_STRUCT;\nBEGIN\nEND_DATA_BLOCK\n',
        encoding="utf-8",
    )
    code, dbp_local = _invoke_json("io", "db-parse", str(db_file))
    assert code == 0 and dbp_local["data"]["db_blocks"][0]["name"] == "DB_Vision"

    code, dbp_proj = _invoke_json("io", "db-parse", pid, str(db_file))
    assert code == 0 and dbp_proj["data"]["parsed"]["db_blocks"][0]["name"] == "DB_Vision"

    code, dbb_res = _invoke_json("io", "db-bind", pid)
    assert code == 0 and "DB_Vision" in dbb_res["data"]["external_dbs"]

    s7f_file = tmp_path / "s7f.json"
    s7f_file.write_text(
        json.dumps({
            "target": "siemens",
            "display_name": "S7-1515F Line",
            "controller_model_id": "siemens_s7_1515f",
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "F_DI", "physical_address": "%I100.0"}
            ],
        }),
        encoding="utf-8",
    )
    code, s7f_res = _invoke_json("io", "s7f-put", pid, "--binding-id", "siemens-f", "--payload", f"@{s7f_file}")
    assert code == 0 and s7f_res["data"]["binding"]["binding_id"] == "siemens-f"

    code, cat_res = _invoke_json("io", "hardware-catalog")
    assert code == 0 and any(c["model_id"] == "siemens_s7_1515f" for c in cat_res["data"]["controllers"])

    code, hb_res = _invoke_json("io", "hardware-bindings", pid)
    assert code == 0 and any(b["binding_id"] == "siemens-f" for b in hb_res["data"]["bindings"])

    # 4. verify: preflight, replay, coordination, evidence, methods-draft/approve/review/decide, capabilities
    code, pre_res = _invoke_json("verify", "preflight", pid)
    assert code == 0 and "blockers" in pre_res["data"]

    scans_file = tmp_path / "scans.json"
    scans_file.write_text(json.dumps([{"host": {"Start": True}}, {"host": {}}]), encoding="utf-8")
    code, rep_res = _invoke_json("verify", "replay", tpid, "--scans", f"@{scans_file}")
    assert code == 0 and "trace" in rep_res["data"]

    code, coord_res = _invoke_json("verify", "coordination", tpid, "--prompt", "ST01 步 10 申请 步 10 占用；ST02 步 10 申请 步 10 占用")
    assert code == 0 and "questions" in coord_res["data"]

    code, ev_res = _invoke_json("verify", "evidence", tpid)
    assert code == 0 and "requirements" in ev_res["data"]

    # methods-draft -> approve -> review -> decide
    monkeypatch.setattr(library, "CATALOG", library.CATALOG)
    khash = bp.read_project(pid)["spec_hash"]
    md_file = tmp_path / "mdraft.json"
    md_file.write_text(
        json.dumps({
            "spec_hash": khash,
            "title": "CLI Method Case",
            "reason": "verify dual feedback",
            "author": "cli-qa",
            "station": "ST60",
            "step": 205,
            "instance": 1,
            "samples": [{"label": "mismatch", "a": False, "b": True, "duration_ms": 500}],
        }),
        encoding="utf-8",
    )
    code, md_res = _invoke_json("verify", "methods-draft", pid, "--payload", f"@{md_file}")
    assert code == 0 and md_res["data"]["draft_id"]

    code, ma_res = _invoke_json(
        "verify",
        "methods-approve",
        pid,
        "--draft-id",
        md_res["data"]["draft_id"],
        "--digest",
        md_res["data"]["digest"],
    )
    assert code == 0 and ma_res["data"]["id"]

    code, mr_res = _invoke_json("verify", "methods-review", pid)
    assert code == 0 and "methods" in mr_res["data"]

    dec_file = tmp_path / "decision.json"
    dec_file.write_text(
        json.dumps({
            "owner": "controller",
            "reason": "cli decision check",
            "events": [
                {"kind": "pause", "task": "1", "request": "r1", "instance": "ST60", "point": "53"},
                {"kind": "ack", "task": "1", "request": "r1", "instance": "ST60"},
                {"kind": "resume", "task": "1", "request": "r1", "instance": "ST60", "point": "53"},
            ],
            "save": False,
        }),
        encoding="utf-8",
    )
    code, mdec_res = _invoke_json("verify", "methods-decide", pid, "--payload", f"@{dec_file}")
    assert code == 0 and "accepted" in mdec_res["data"]

    code, cap_res = _invoke_json("verify", "capabilities", pid)
    assert code == 0 and "capabilities" in cap_res["data"] and "probe_status" in cap_res["data"]

    # 5. export: preflight, bundle (JSON + ZIP download), artifacts
    # Bind codesys target for clean export roundtrip
    cs_file = tmp_path / "cs.json"
    cs_file.write_text(
        json.dumps({
            "target": "codesys",
            "display_name": "CODESYS Line",
            "controller_model_id": "codesys_v35_generic",
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "HARDWIRED_SAFETY_RELAY", "physical_address": "%IX0.0"}
            ],
        }),
        encoding="utf-8",
    )
    code, _ = _invoke_json("io", "s7f-put", tpid, "--binding-id", "cs-1", "--payload", f"@{cs_file}")
    assert code == 0

    code, exp_pre = _invoke_json("export", "preflight", tpid)
    assert code == 0 and "fingerprint" in exp_pre["data"]

    code, exp_json = _invoke_json("export", "bundle", tpid, "--binding-id", "cs-1")
    assert code == 0 and exp_json["data"]["binding_id"] == "cs-1"

    zip_out = tmp_path / "bundle.zip"
    code, _exp_zip = _invoke_json("export", "bundle", tpid, "--binding-id", "cs-1", "--output", str(zip_out))
    assert code == 0 and zip_out.is_file()
    with zipfile.ZipFile(zip_out) as zf:
        assert zf.namelist()

    code, art_res = _invoke_json("export", "artifacts", tpid)
    assert code == 0 and "codesys_cli" in art_res["data"]


def test_cli_semantic_exit_codes_2_3_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Exit 2: validation / invalid JSON / missing project
    code, bad_json = _invoke_json("project", "create", "--payload", "{not-json")
    assert code == 2 and bad_json["ok"] is False

    code, missing = _invoke_json("project", "get", "nonexistent-project-id")
    assert code == 2 and missing["ok"] is False

    # Exit 3: SAFETY_CRITICAL gate on export without --confirm-safety-critical
    with monkeypatch.context() as mp:
        mp.setattr(
            AutoBridgeClient,
            "request",
            lambda self, method, path, **kw: (_ for _ in ()).throw(
                BridgeError(
                    "SAFETY_CRITICAL export gate",
                    status_code=403,
                    code="SAFETY_CRITICAL",
                )
            )
            if "/export" in path and not (kw.get("params") or {}).get("confirm_safety_critical")
            else {"binding_id": "cs-1", "confirmed": True},
        )
        code, err3 = _invoke_json("export", "bundle", "p1", "--binding-id", "cs-1")
        assert code == 3 and err3["error"]["code"] == "SAFETY_CRITICAL"

        code, ok0 = _invoke_json("export", "bundle", "p1", "--binding-id", "cs-1", "--confirm-safety-critical")
        assert code == 0 and ok0["data"]["confirmed"] is True

    # Exit 4: Transport unreachable in http mode
    monkeypatch.setenv("OPENCONTROL_MODE", "http")

    class DownHttp:
        def __init__(self, *, timeout: float) -> None:
            pass

        def close(self) -> None:
            pass

        def request(self, *args: Any, **kwargs: Any) -> Any:
            raise httpx.ConnectError("down")

    monkeypatch.setattr(httpx, "Client", DownHttp)
    code, err4 = _invoke_json("project", "list")
    assert code == 4 and err4["error"]["code"] == "TRANSPORT_UNREACHABLE"


# ---------------------------------------------------------------- 5. MCP & LLM CLI commands


def test_cli_mcp_info_and_llm_status_and_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENCONTROL_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("OPENCONTROL_SECRET_BACKEND", "file")

    code, info = _invoke_json("mcp", "info")
    assert code == 0
    assert info["data"]["stdio"]["command"] == "opencontrol-mcp"
    assert info["data"]["streamable_http"]["url"].endswith("/mcp")

    code, llm_st = _invoke_json("llm", "status")
    assert code == 0 and "configured" in llm_st["data"]

    # Exercise real /api/v1/plc/llm/* endpoints via direct mode
    code, presets = _invoke_json("llm", "presets")
    assert code == 0 and len(presets["data"]["presets"]) == 9

    code, empty_list = _invoke_json("llm", "list")
    assert code == 0 and empty_list["data"]["providers"] == []

    code, added_ollama = _invoke_json(
        "llm",
        "add",
        "--name",
        "LocalOllama",
        "--preset-id",
        "ollama",
    )
    assert code == 0
    ollama_id = added_ollama["data"]["provider"]["id"]
    assert added_ollama["data"]["provider"]["protocol"] == "ollama"
    assert added_ollama["data"]["provider"]["secret_mode"] == "none"

    secret_raw = "sk-opencontrol-cli-secret-9876"
    code, added_ds = _invoke_json(
        "llm",
        "add",
        "--name",
        "DeepSeekCLI",
        "--preset-id",
        "deepseek",
        "--api-key",
        secret_raw,
        "--no-activate",
    )
    assert code == 0
    ds_id = added_ds["data"]["provider"]["id"]
    assert added_ds["data"]["provider"]["masked_key"] == "sk-****9876"
    assert secret_raw not in json.dumps(added_ds)

    code, listed = _invoke_json("llm", "list")
    assert code == 0 and len(listed["data"]["providers"]) == 2
    assert secret_raw not in json.dumps(listed)

    code, updated = _invoke_json("llm", "update", ds_id, "--model", "deepseek-reasoner")
    assert code == 0 and updated["data"]["provider"]["model"] == "deepseek-reasoner"

    code, activated = _invoke_json("llm", "activate", ds_id, "--roles", "default,reasoning")
    assert code == 0 and activated["data"]["active_provider_id"] == ds_id
    assert activated["data"]["role_bindings"]["reasoning"] == ds_id

    # Mock outbound httpx.Client for discover-models and test
    def fake_transport_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models": [{"name": "qwen2.5:14b"}]})
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"status":"ok"}'}}]},
        )

    # Mock outbound DNS + HTTP for discover-models and test
    with monkeypatch.context() as mp:
        mp.setattr(
            "gateway.app.services.plc.llm_providers.socket.getaddrinfo",
            lambda host, port, *a, **kw: [(2, 1, 6, "", ("104.18.0.1", port))],
        )
        mp.setattr(
            "gateway.app.services.plc.llm_providers._httpx_client",
            lambda timeout_s, transport=None: httpx.Client(
                timeout=timeout_s,
                follow_redirects=False,
                transport=httpx.MockTransport(fake_transport_handler),
            ),
        )
        mp.setattr(
            "gateway.app.services.plc.llm_explain._httpx_post_json",
            lambda url, headers, payload, *, timeout_s, transport=None: {"choices": [{"message": {"content": '{"pong": true}'}}]},
        )
        code, disc = _invoke_json("llm", "discover-models", "--provider-id", ollama_id)
        assert code == 0 and "qwen2.5:14b" in disc["data"]["models"]

        code, tested = _invoke_json("llm", "test", "--provider-id", ds_id)
        assert code == 0 and tested["data"]["ok"] is True and tested["data"]["json_mode_ok"] is True

    code, status_after = _invoke_json("llm", "status")
    assert code == 0 and secret_raw not in json.dumps(status_after)

    code, deleted = _invoke_json("llm", "delete", ds_id)
    assert code == 0 and deleted["data"]["deleted"] == ds_id

    # Verify mcp stdio delegates to agents.plc.mcp_server.run_stdio cleanly
    called = SimpleNamespace(ran=False)
    fake_mod = SimpleNamespace(run_stdio=lambda: setattr(called, "ran", True))
    monkeypatch.setitem(__import__("sys").modules, "agents.plc.mcp_server", fake_mod)
    res_stdio = runner.invoke(cli.app, ["mcp", "stdio"])
    assert res_stdio.exit_code == 0 and called.ran is True
