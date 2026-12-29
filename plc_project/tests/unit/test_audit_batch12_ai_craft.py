"""Regression tests for audit batch 1+2 (AI safety gates, No-Codegen, Craft compiler, Proposal engine, Intake & Workflow)."""
from __future__ import annotations

import copy
import hashlib
import hmac
import io
import json
import urllib.request
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.config import get_settings
from gateway.app.main import app
from gateway.app.services.plc import (
    blueprint_intake,
    blueprint_nl,
    blueprint_projects as bp,
    blueprint_synthesizer,
    craft_draft,
    flow_template_service,
    llm_explain,
    nl_intent_planner,
    patch_dsl,
    proposal_engine,
    semantic_diff,
    station_workspace as svc,
    workflow,
)
from gateway.app.services.plc.craft import compiler as craft_compiler
from gateway.app.services.plc.craft import parser as craft_parser
from plc_engine.af.station.spec import SpecError, Workspace
from tests.unit.test_af_station_types import _files as _process_files


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def _minimal_cell_files(*, extra_step: dict | None = None, stop_step: int | None = None) -> dict[str, str]:
    steps = [
        {"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]},
        {
            "step": 10,
            "name": "等待触发",
            "wait": "Sen.Active",
            "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": "传感器", "problem": "超时"}},
            "when": [{"if": "Cyl.Error", "alarm": {"component": "传感器", "problem": "故障"}}],
            "next": 0,
        },
        {"step": 999, "name": "故障复位", "no_guard": True, "when": [{"if": "NOT Alarm.Active", "goto": 0}]},
    ]
    if extra_step:
        steps[1]["next"] = extra_step["step"]
        steps.insert(2, extra_step)
    if stop_step is not None:
        steps.insert(-1, {"step": stop_step, "name": "受控停机", "no_guard": True, "when": [{"if": "Host.Reset", "goto": 0}]})
    st_doc: dict = {
        "schema": "station/1",
        "station": "ST01",
        "number": 1,
        "name": "主工位",
        "unit": "Unit1",
        "devices": {
            "Sen": {"driver": "digital_sensor", "label": "传感器", "io": {"i_bRaw": "ST01_Sen"}, "component": "传感器"},
            "Cyl": {
                "driver": "actuator_2pos",
                "label": "气缸",
                "io": {"i_bAtA": "ST01_AtA", "i_bAtB": "ST01_AtB"},
                "params": {"i_bSingleFeedback": False, "i_tTimeout": "T#5s"},
                "component": "传感器",
            },
        },
        "steps": steps,
    }
    if stop_step is not None:
        st_doc["stop_step"] = stop_step
    cell_doc = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "AuditCell",
        "title": "审计单元",
        "stations": {1: "主工位"},
        "components": {"传感器": {"station": 1, "number": 1}},
        "problems": {"超时": 1, "故障": 2},
        "signals": {
            "ST01_Sen": {"dir": "I", "station": 1, "component": "传感器", "label": "在位"},
            "ST01_AtA": {"dir": "I", "station": 1, "component": "传感器", "label": "伸出"},
            "ST01_AtB": {"dir": "I", "station": 1, "component": "传感器", "label": "缩回"},
        },
        "safety_inputs": {"EStopOk": "Bool"},
        "safety_outputs": {"PlcSafeReady": "Bool"},
        "host": {"status": {"Step": {"type": "Int", "value": "Step"}}, "step_station": "ST01"},
        "links": {},
        "handshakes": {},
    }
    return {
        "af-driver-registry.yaml": blueprint_synthesizer.default_registry_text(),
        "cell.yaml": yaml.safe_dump(cell_doc, allow_unicode=True, sort_keys=False),
        "stations/ST01.yaml": yaml.safe_dump(st_doc, allow_unicode=True, sort_keys=False),
    }


def test_semantic_diff_covers_safety_inputs_alarms_hooks_params_and_hmac() -> None:
    base = _minimal_cell_files(stop_step=900)
    base_cell = yaml.safe_load(base["cell.yaml"])
    base_st = yaml.safe_load(base["stations/ST01.yaml"])

    def classify_mut(mut_fn) -> dict:
        nf = dict(base)
        nc = copy.deepcopy(base_cell)
        ns = copy.deepcopy(base_st)
        mut_fn(nc, ns)
        nf["cell.yaml"] = yaml.safe_dump(nc, allow_unicode=True, sort_keys=False)
        nf["stations/ST01.yaml"] = yaml.safe_dump(ns, allow_unicode=True, sort_keys=False)
        gd = proposal_engine._compute_graph_diff(base, nf, {"spec_hash": "cand"})
        return gd

    # 1. safety_inputs & safety_outputs changes -> SAFETY_CRITICAL
    assert classify_mut(lambda c, s: c["safety_inputs"].pop("EStopOk"))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mut(lambda c, s: c["safety_outputs"].__setitem__("ExtraSafe", "Bool"))["risk_level"] == "SAFETY_CRITICAL"

    # 2. handshakes change -> never TIMING_ONLY
    nf_hs = dict(base)
    c_hs = copy.deepcopy(base_cell)
    c_hs["handshakes"] = {"H1": {"relation": "r", "request": "L1", "ack": "L2"}}
    nf_hs["cell.yaml"] = yaml.safe_dump(c_hs, allow_unicode=True, sort_keys=False)
    gd_hs = semantic_diff.classify_graph_diff(
        base, nf_hs, {"modified_steps": [{"station": "ST01", "step": 10, "field": "stable_ms", "before": 0, "after": 100}]}
    )
    assert gd_hs["risk_level"] != semantic_diff.RISK_TIMING_ONLY

    # 3. Deleting on_timeout, deleting default-abort alarm in when, adding goto to on_timeout
    assert classify_mut(lambda c, s: s["steps"][1].pop("on_timeout"))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mut(lambda c, s: s["steps"][1].__setitem__("when", []))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mut(lambda c, s: s["steps"][1]["on_timeout"].__setitem__("goto", 0))["risk_level"] == "SAFETY_CRITICAL"

    # 4. Editing body of stop_step / fault_step / PackML hook steps
    assert classify_mut(lambda c, s: s["steps"][2].__setitem__("do", [{"set": "Step", "value": 0}]))["risk_level"] == "SAFETY_CRITICAL"
    assert classify_mut(lambda c, s: s["steps"][3].__setitem__("do", [{"set": "Step", "value": 0}]))["risk_level"] == "SAFETY_CRITICAL"

    base_pack = _minimal_cell_files(
        extra_step={"step": 20, "name": "ResetHook", "next": 0},
        stop_step=900,
    )
    st_pack = yaml.safe_load(base_pack["stations/ST01.yaml"])
    st_pack["reset_step"] = 20
    base_pack["stations/ST01.yaml"] = yaml.safe_dump(st_pack, allow_unicode=True, sort_keys=False)
    mod_pack = dict(base_pack)
    st_pack2 = copy.deepcopy(st_pack)
    st_pack2["steps"][2]["do"] = [{"call": "Cyl.B"}]
    mod_pack["stations/ST01.yaml"] = yaml.safe_dump(st_pack2, allow_unicode=True, sort_keys=False)
    assert proposal_engine._compute_graph_diff(base_pack, mod_pack, {"spec_hash": "x"})["risk_level"] == "SAFETY_CRITICAL"

    # 5. Safety-relevant device params
    assert classify_mut(
        lambda c, s: s["devices"]["Cyl"]["params"].__setitem__("i_bSingleFeedback", True)
    )["risk_level"] == "SAFETY_CRITICAL"

    # 6. HMAC-SHA256 signed ticket
    risk = {"reasons": [{"rule": "test", "message": "test"}]}
    ticket = semantic_diff.build_safety_audit_ticket(
        "prj-1", "prop-1", "base", "cand", risk, confirmed_by="eng", reason="ack"
    )
    assert ticket["signature_alg"] == "HMAC-SHA256"
    core = {k: v for k, v in ticket.items() if k not in {"digest", "signature_alg"}}
    expected = hmac.new(
        get_settings().jwt_secret.encode("utf-8"),
        json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    assert ticket["digest"] == expected


def test_direct_commit_and_router_safety_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    files = _minimal_cell_files(stop_step=900)
    proj = bp.create_project("直接提交安全门", source="yaml", files=files)
    pid = proj["project_id"]

    # Mutate safety_inputs on existing project via _commit_project_files -> blocked without confirm_safety
    bad_files = dict(files)
    cell = yaml.safe_load(bad_files["cell.yaml"])
    cell["safety_inputs"] = {}
    bad_files["cell.yaml"] = yaml.safe_dump(cell, allow_unicode=True, sort_keys=False)

    with pytest.raises(SpecError, match="SAFETY_CRITICAL"):
        bp._commit_project_files(pid, bp._root(pid), bad_files, "移除安全输入")

    new_hash, _ = bp._commit_project_files(
        pid,
        bp._root(pid),
        bad_files,
        "移除安全输入",
        confirm_safety=True,
        safety_ack_reason="测试确认",
        confirmed_by="qa",
    )
    assert new_hash
    audit_file = bp._root(pid) / "audit" / "safety_confirmations.jsonl"
    assert audit_file.is_file()
    assert json.loads(audit_file.read_text(encoding="utf-8").splitlines()[-1])["confirmed_by"] == "qa"

    # Router /save safety gate on isolated workspace root
    ws_root = tmp_path / "legacy_ws"
    ws_root.mkdir()
    for rel, content in files.items():
        p = ws_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    monkeypatch.setattr(svc, "ROOT", ws_root)
    client = TestClient(app)
    cur_hash = svc.read_workspace()["spec_hash"]

    blocked = client.post(
        "/api/v1/plc/af-workspace/save",
        json={"files": bad_files, "expected_hash": cur_hash, "label": "unsafe"},
    )
    assert blocked.status_code == 422
    assert "SAFETY_CRITICAL" in blocked.json()["detail"]

    ok = client.post(
        "/api/v1/plc/af-workspace/save",
        json={
            "files": bad_files,
            "expected_hash": cur_hash,
            "label": "confirmed",
            "confirm_safety": True,
            "safety_ack_reason": "qa ack",
            "confirmed_by": "qa",
        },
    )
    assert ok.status_code == 200
    assert ok.json()["data"]["safety_audit_ticket"]["confirmed_by"] == "qa"
    assert (ws_root / "audit" / "safety_confirmations.jsonl").is_file()


def test_router_upload_cap_native_blockers_bp_resilience_and_codesys_target(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = TestClient(app)
    proj = bp.create_project("韧性与门禁", source="yaml", files=_minimal_cell_files())
    pid = proj["project_id"]

    # 1. _root raises SpecError(code="missing_project")
    with pytest.raises(SpecError) as exc_info:
        bp._root("missing-id")
    assert exc_info.value.diagnostics[0]["code"] == "missing_project"

    # 2. _read handles JSONDecodeError gracefully
    (bp._root(pid) / "versions" / "corrupt.json").write_text("{bad json", encoding="utf-8")
    assert isinstance(bp.versions(pid), list)
    assert isinstance(bp.list_projects(), list)

    # 3. acknowledge_assumptions writes audit log
    meta = bp._read(bp._root(pid) / "meta.json", {})
    meta["assumptions"] = [{"id": "a1", "label": "test", "confirmed": False}]
    bp._write(bp._root(pid) / "meta.json", meta)
    bp.acknowledge_assumptions(pid, ["a1"])
    ack_log = bp._root(pid) / "audit" / "assumptions_ack.jsonl"
    assert ack_log.is_file()
    assert json.loads(ack_log.read_text(encoding="utf-8").splitlines()[-1])["acked_ids"] == ["a1"]

    # 4. Upload size cap
    get_settings.cache_clear()
    monkeypatch.setenv("PLC_UPLOAD_MAX_MB", "1")
    get_settings.cache_clear()
    too_big = b"x" * (1024 * 1024 + 10)
    up_resp = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("big.csv", io.BytesIO(too_big), "text/csv")},
    )
    assert up_resp.status_code == 413
    monkeypatch.delenv("PLC_UPLOAD_MAX_MB", raising=False)
    get_settings.cache_clear()

    # 5. Legacy /af-workspace/native blocks release blockers
    ws_root = tmp_path / "legacy_blocked_ws"
    ws_root.mkdir()
    ph_files = _minimal_cell_files(extra_step={"step": 20, "name": "占位", "placeholder": True, "after": "T#500ms", "next": 0})
    for rel, content in ph_files.items():
        p = ws_root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    monkeypatch.setattr(svc, "ROOT", ws_root)
    h = svc.read_workspace()["spec_hash"]
    nat = client.post("/api/v1/plc/af-workspace/native", json={"expected_hash": h})
    assert nat.status_code == 409
    assert "占位" in nat.json()["detail"]

    # 6. PLC_AF_TARGET=codesys does not KeyError on 'scl'
    monkeypatch.setenv("PLC_AF_TARGET", "codesys")
    loaded = bp.read_project(pid)
    assert isinstance(loaded["scl"], dict) and loaded["scl"]


def test_no_codegen_guard_patch_dsl_nl_and_llm_explain(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Expanded regex catches FUNCTION, ORGANIZATION_BLOCK, END_STRUCT, TC6 XML, raw %I/%Q/%M
    for bad in (
        "FUNCTION Foo : Void END_FUNCTION",
        "ORGANIZATION_BLOCK Main END_ORGANIZATION_BLOCK",
        "END_STRUCT;",
        "<project><pou><ST>x</ST></pou></project>",
        "Read %I0.0 directly",
        "Write %Q1.2",
        "Flag %M10.0",
    ):
        assert patch_dsl._PLC_CODE_FORBIDDEN_RE.search(bad), f"Should block: {bad}"

    # 2. bind_io address allowed while still blocking PLC code in other fields
    patch_dsl.validate_proposal_payload({"kind": "bind_io", "signal": "S1", "address": "%I0.0"})
    with pytest.raises(SpecError, match="No-Codegen"):
        patch_dsl.validate_proposal_payload({"kind": "bind_io", "signal": "S1", "address": "%I0.0", "prompt": "FUNCTION Evil"})

    # 3. batch recursion depth <= 5, TypeError on wait, invalid do/then statements
    op = {"kind": "step", "station": "ST01", "step": 10, "changes": {"stable_ms": 200}}
    for _ in range(5):
        op = {"kind": "batch", "operations": [op]}
    patch_dsl.validate_proposal_payload(op)
    too_deep = {"kind": "batch", "operations": [op]}
    with pytest.raises(SpecError, match="嵌套深度"):
        patch_dsl.validate_proposal_payload(too_deep)

    with pytest.raises(SpecError, match="Patch DSL"):
        patch_dsl.validate_proposal_payload({"kind": "step", "station": "ST01", "step": 10, "changes": {"wait": 123}})
    with pytest.raises(SpecError, match="Patch DSL"):
        patch_dsl.validate_proposal_payload({"kind": "edit_step", "station": "ST01", "step": 10, "changes": {"do": [{"evil": 1}]}})

    # 4. _try_llm_repair rejects dropping safety_inputs/guards/stop_step/fault_step
    monkeypatch.setattr(blueprint_synthesizer, "llm_settings", lambda: {"model": "m", "api_key": "k", "base_url": "https://api.deepseek.com/v1"})
    orig_files = _minimal_cell_files(stop_step=900)
    orig_st = yaml.safe_load(orig_files["stations/ST01.yaml"])
    orig_st["guards"] = [{"if": "FALSE", "goto": 999}]
    orig_files["stations/ST01.yaml"] = yaml.safe_dump(orig_st, allow_unicode=True, sort_keys=False)

    drop_stop = yaml.safe_load(orig_files["stations/ST01.yaml"])
    drop_stop.pop("stop_step")
    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *a, **k: (json.dumps({"cell.yaml": orig_files["cell.yaml"], "stations/ST01.yaml": yaml.safe_dump(drop_stop)}), {}),
    )
    assert blueprint_synthesizer._try_llm_repair(orig_files, "err") is None

    # 5. _summarize_step_actions avoids := and _parse_duration_ms respects word boundaries
    class DummyStmt:
        def model_dump(self, exclude_none=True):
            return {"set": "Port.Ready", "value": True}

    class DummyStep:
        do = [DummyStmt()]

    summary = blueprint_nl._summarize_step_actions(DummyStep())
    assert ":=" not in summary
    assert blueprint_nl._parse_duration_ms("10 steps") is None
    assert blueprint_nl._parse_duration_ms("500 ms") == 500

    # 6. suggest_nodes_from_text & update_craft_draft enforce assert_no_plc_code
    with pytest.raises(SpecError, match="No-Codegen"):
        craft_parser.suggest_nodes_from_text(
            "正常描述",
            settings={"model": "m", "api_key": "k", "base_url": "https://api.deepseek.com/v1"},
            chat_fn=lambda *a, **k: ('{"nodes": [{"label": "FUNCTION_BLOCK Evil"}]}', {}),
        )
    proj = bp.create_project("白板拦截")
    with pytest.raises(SpecError, match="No-Codegen"):
        bp.update_intake_draft(proj["project_id"], {"stations": [{"name": "FUNCTION_BLOCK Evil"}]})

    # 7. llm_explain hardening: RESEARCHOS_DISABLE_LLM, user:pass@, redirect handler, 4MB cap, content: None, deep_explain_block output
    assert llm_explain.llm_settings() is None
    with pytest.raises(RuntimeError, match="凭证"):
        llm_explain._validated_base_url("https://user:pass@api.example.com/v1")
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: {"model": "m", "api_key": "k", "base_url": "https://user:secret@api.example.com/v1"})
    assert "secret" not in blueprint_nl.llm_status()["base_url"]

    handler = llm_explain._NoRedirectHandler()
    with pytest.raises(RuntimeError, match="重定向"):
        handler.redirect_request(urllib.request.Request("https://example.com"), None, 302, "Found", {}, "https://evil.local")

    class HugeResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            return b"a" * (4 * 1024 * 1024 + 1)

    monkeypatch.setattr(llm_explain._NO_REDIRECT_OPENER, "open", lambda *a, **k: HugeResp())
    with pytest.raises(RuntimeError, match="超过上限"):
        llm_explain.chat_completion_raw([{"role": "user", "content": "hi"}], {"base_url": "https://example.com", "api_key": "k", "model": "m"})

    class NullContentResp:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self, n=-1):
            return json.dumps({"choices": [{"message": {"content": None}}]}).encode("utf-8")

    monkeypatch.setattr(llm_explain._NO_REDIRECT_OPENER, "open", lambda *a, **k: NullContentResp())
    txt, _ = llm_explain.chat_completion_raw([{"role": "user", "content": "hi"}], {"base_url": "https://example.com", "api_key": "k", "model": "m"})
    assert txt == ""

    monkeypatch.setattr(llm_explain, "llm_settings", lambda: {"base_url": "https://example.com", "api_key": "k", "model": "m"})
    monkeypatch.setattr(llm_explain, "chat_completion_raw", lambda *a, **k: ("FUNCTION_BLOCK Evil END_FUNCTION_BLOCK", {}))
    with pytest.raises(ValueError, match="No-Codegen"):
        llm_explain.deep_explain_block({"name": "B1"}, {})


def test_craft_compiler_fixes_and_parser_rewrite() -> None:
    reg = blueprint_synthesizer.default_registry_text()

    # 1. Parser parses rewrite header instead of skipping
    parsed = craft_parser.parse_arrow_flows("[工位运行逻辑完整重写，请以此覆盖] 检测在位 -> 保护气缸伸出")
    assert len(parsed) == 1
    assert parsed[0]["steps"][0]["label"] == "检测在位"

    # 2. Robot-only whiteboard compiles its flows instead of dropping them + multi-instance robot uses per-instance DBs
    robot_draft = {
        "stations": [{"id": "rob", "name": "机器人", "count": 2, "role": "robot", "devices": ["KUKA机器人"]}],
        "flows": [{"id": "f1", "title": "机器人流程", "steps": [
            {"kind": "check", "label": "检测无工具", "condition": "在位=0（否则:满位禁放）", "on_fail": "hold"},
            {"kind": "delay", "label": "稳态保持", "stable_ms": 300},
            {"kind": "fault", "label": "异常报警"},
        ]}],
        "interlocks": [
            {"id": "il_pick_place_mutex", "label": "互斥", "status": "confirmed"},
            {"id": "il_safety_readonly", "label": "安全只读", "status": "confirmed"},
        ],
        "safety": {"fault_reaction": "stop", "estop_readonly": True},
    }
    rob_files = craft_compiler.compile_draft_to_workspace_files("RobotOnly", robot_draft, reg)
    ws_rob = Workspace.from_files(rob_files)
    t01 = yaml.safe_load(rob_files["stations/T01.yaml"])
    assert t01["instances"][0]["io"]["Robot"]["i_Sts"] == "@DB_Robot1.Sts"
    assert t01["instances"][1]["io"]["Robot"]["i_Sts"] == "@DB_Robot2.Sts"
    step10 = next(s for s in t01["steps"] if s["step"] == 10)
    assert step10["wait"] == "NOT ReadySen.Active"
    assert step10["on_timeout"]["alarm"]["component"] == "传感器"
    assert step10["on_timeout"]["goto"] == 900
    step20 = next(s for s in t01["steps"] if s["step"] == 20)
    assert step20["after"] == "T#300ms"
    step30 = next(s for s in t01["steps"] if s["step"] == 30)
    assert "alarm" not in step30 and step30["when"]
    assert ws_rob.cell.safety_inputs == {"EStopOk": "Bool", "SafetyDoorClosed": "Bool"}
    assert ws_rob.cell.safety_outputs == {"PlcSafeReady": "Bool"}

    # 3. Single-station OpMutexBusy guard + reset, and multi-station non-duplication
    single_draft = {
        "stations": [{"id": "ST01", "name": "上料位", "count": 1, "role": "station", "devices": ["气缸"]}],
        "flows": [{"id": "f1", "title": "上料", "steps": [{"kind": "check", "label": "检测在位", "condition": "在位=1（否则:空位禁取）"}]}],
        "interlocks": [{"id": "il_pick_place_mutex", "label": "互斥", "status": "confirmed"}],
        "safety": {"fault_reaction": "stop"},
    }
    single_files = craft_compiler.compile_draft_to_workspace_files("SingleMutex", single_draft, reg)
    Workspace.from_files(single_files)
    st01 = yaml.safe_load(single_files["stations/ST01.yaml"])
    assert "AND NOT OpMutexBusy" in st01["steps"][0]["when"][0]["if"]
    assert {"set": "OpMutexBusy", "value": False} in st01["steps"][1]["then"]
    assert {"set": "OpMutexBusy", "value": False} in next(s for s in st01["steps"] if s["step"] == 900)["do"]

    multi_draft = {
        "stations": [
            {"id": "ST01", "name": "上料工位", "count": 1, "role": "station"},
            {"id": "ST02", "name": "下料工位", "count": 1, "role": "station"},
        ],
        "flows": [{"id": "f1", "title": "主流程", "steps": [{"kind": "delay", "label": "延时等待", "stable_ms": 200}]}],
    }
    multi_files = craft_compiler.compile_draft_to_workspace_files("MultiNoDup", multi_draft, reg)
    s1 = yaml.safe_load(multi_files["stations/ST01.yaml"])
    s2 = yaml.safe_load(multi_files["stations/ST02.yaml"])
    assert any(s["name"] == "延时等待" for s in s1["steps"])
    assert not any(s["name"] == "延时等待" for s in s2["steps"])


def test_proposal_engine_locks_merge_conflict_and_workflow_fixes(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Three-way import merge conflict detection
    base = {"cell.yaml": "v0", "stations/ST01.yaml": "s0"}
    curr = {"cell.yaml": "v1_curr", "stations/ST01.yaml": "s0"}
    prop = {"cell.yaml": "v1_prop", "stations/ST01.yaml": "s0"}
    with pytest.raises(SpecError, match="两方冲突"):
        proposal_engine._three_way_import_merge(base, curr, prop)

    # 2. bind_io out-of-range index
    kuka = bp.create_project("索引越界", source="kuka")
    pid = kuka["project_id"]
    chat = bp.create_conversation(pid, "bind")
    with pytest.raises(SpecError, match="超出范围"):
        bp.propose(
            pid,
            chat["id"],
            kuka["spec_hash"],
            {
                "kind": "bind_io",
                "signal": "Dock1_ToolPosA",
                "station": 1,
                "component": "工具在位传感器1",
                "device_bind": {"station": "ST60", "device": "Dock", "pin": "i_bToolPosA", "index": 99},
            },
        )

    # 3. confirm_plan enforces pending_plan.base_hash == current
    c2 = bp.create_conversation(pid, "plan")
    bp._write(
        bp._root(pid) / "conversations" / f"{c2['id']}.json",
        {
            "scope": "project",
            "status": "open",
            "drafts": [],
            "pending_plan": {"plan_id": "p1", "base_hash": "stale_hash", "operations": [{"kind": "step", "station": "ST60", "step": 53, "changes": {"stable_ms": 400}}]},
        },
    )
    with pytest.raises(SpecError, match="基准版本已过期"):
        bp.propose(pid, c2["id"], kuka["spec_hash"], {"kind": "confirm_plan", "plan_id": "p1"})

    # 4. insert_step / set_step_exits / reorder_steps enforce flow_template_service lock
    tpl_proj = bp.create_project("模板锁", source="yaml", files=_process_files())
    tpid = tpl_proj["project_id"]
    tchat = bp.create_conversation(tpid, "tpl")
    inst_prop = bp.propose(
        tpid,
        tchat["id"],
        tpl_proj["spec_hash"],
        {"kind": "instantiate_flow_node", "template_id": "std.tool_rest_station", "mode": "station_only", "name": "休息位"},
    )
    t_head = bp.apply(tpid, tchat["id"], inst_prop["proposal_id"])["spec_hash"]
    t_files = bp.read_project(tpid)["files"]
    locked_st = next(
        yaml.safe_load(txt)
        for p, txt in t_files.items()
        if p.startswith("stations/") and (yaml.safe_load(txt) or {}).get("flow_nodes")
    )
    locked_sno = locked_st["flow_nodes"][0]["locked_steps"][0]
    with pytest.raises(SpecError, match="安全骨架"):
        bp.propose(
            tpid,
            tchat["id"],
            t_head,
            {"kind": "insert_step", "station": locked_st["station"], "after_step": locked_sno, "new_step": {"step": 888, "name": "插入"}},
        )
    with pytest.raises(SpecError, match="安全骨架"):
        bp.propose(
            tpid,
            tchat["id"],
            t_head,
            {"kind": "set_step_exits", "station": locked_st["station"], "edits": [{"step": locked_sno, "next": 0}]},
        )

    # 5. workflow.py registry=None guard & check_coverage repeated sequences
    group = {
        "services": [
            {
                "key": "Op1",
                "operation": {
                    "group": "G1",
                    "action": "invoke",
                    "devices": ["JobDev"],
                    "command": "Start",
                    "arguments": {"job": 1},
                    "requires": {"Ready": True},
                    "feedback": {"Done": True},
                    "timeout_ms": 5000,
                    "label": "启动",
                },
            }
        ]
    }
    res = workflow.station_logic(group, [{"id": "JobDev", "driver": "process_device", "component": "设备"}], [{"id": "ST01"}], "abort", "none", {})
    assert any(s["name"] == "启动" for s in res["steps"])

    bad_wf = {
        "workflow": {
            "selector": "none",
            "groups": [{"id": "R", "name": "机器人", "instances": [{"id": "ST01", "name": "R", "number": 1}], "devices": [{"id": "Rob", "label": "机器人", "driver": "robot_job"}]}],
            "operations": [
                {"group": "R", "action": "pick", "devices": ["Rob"], "label": "取"},
                {"group": "R", "action": "run", "devices": ["Rob"], "label": "干活"},
                {"group": "R", "action": "place", "devices": ["Rob"], "label": "放"},
                {"group": "R", "action": "run", "devices": ["Rob"], "label": "放后偷跑"},
            ],
        }
    }
    with pytest.raises(SpecError, match="取出、作业与放回顺序"):
        workflow.check_coverage(bad_wf, "取工具作业后放回")

    good_wf = copy.deepcopy(bad_wf)
    good_wf["workflow"]["operations"] = [
        {"group": "R", "action": "pick", "devices": ["Rob"], "label": "取1"},
        {"group": "R", "action": "place", "devices": ["Rob"], "label": "放1"},
        {"group": "R", "action": "pick", "devices": ["Rob"], "label": "取2"},
        {"group": "R", "action": "run", "devices": ["Rob"], "label": "干活"},
        {"group": "R", "action": "place", "devices": ["Rob"], "label": "放2"},
    ]
    workflow.check_coverage(good_wf, "取放后再次取出作业并放回")


def test_intake_ready_false_redescribe_and_synthesizer_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    dummy = {"model": "m", "api_key": "k", "base_url": "https://api.deepseek.com/v1"}
    monkeypatch.setattr(blueprint_intake, "llm_settings", lambda: dummy)
    monkeypatch.setattr(blueprint_nl, "llm_settings", lambda: dummy)

    # 1. ready_to_generate=False from LLM is respected even when blocking_gaps=[]
    monkeypatch.setattr(
        blueprint_intake,
        "chat_completion_raw",
        lambda *a, **k: (
            json.dumps({
                "assistant_reply": "还差一些细节。",
                "spec_patch": {
                    "structure": "line",
                    "stations": [{"id": "ST01", "name": "上料", "devices": [{"id": "C", "driver": "actuator_2pos", "label": "气缸"}]}],
                    "safety": {"fault_reaction": "stop"},
                },
                "blocking_gaps": [],
                "assumptions": [],
                "ready_to_generate": False,
            }),
            {},
        ),
    )
    proj = bp.create_project("RespectReadyFalse")
    pid = proj["project_id"]
    turn = bp.intake_turn(pid, "单站上料")
    assert turn["status"] == "refining"
    assert turn["session"]["ready_to_generate"] is False

    # 2. Clicking redescribe breaks conflict loop immediately without extra LLM call
    redesc = bp.intake_turn(pid, "", selected_options={"workflow": "redescribe"})
    assert redesc["session"]["interview_mode"] == "redescribe"
    assert redesc["session"]["blocking_gaps"][0]["id"] == "gap_redescribe_logic"

    # 3. _normalize_base_plan deduplicates station IDs, regenerates handshakes, guards int()
    raw_plan = {
        "structure": "line",
        "stations": [
            {"id": "ST01", "number": "bad_int", "em_index": "bad", "name": "站A", "devices": [{"id": "C1", "driver": "actuator_2pos", "label": "气缸A"}]},
            {"id": "ST01", "number": 2, "name": "站B", "shared": True, "devices": [{"id": "C2", "driver": "actuator_2pos", "label": "气缸B"}]},
        ],
    }
    norm = blueprint_synthesizer._normalize_base_plan(
        raw_plan, "单站上料", None, None, "TestCell", blueprint_synthesizer.default_registry_text()
    )
    assert len({s["id"] for s in norm["stations"]}) == 2
    assert len(norm["handshakes"]) == 1
    assert norm["handshakes"][0]["to"] == norm["stations"][1]["id"]
    assert norm["allocations"]

    # 4. nl_intent_planner rejects invalid link endpoints
    ws = Workspace.from_files(_process_files())
    _, gaps, _, _, _, _ = nl_intent_planner._validate_and_classify_operations(
        ws, [{"kind": "link", "id": "L1", "source": "ST99.NoPort", "target": "ST01.Extend_Req"}]
    )
    assert any("起点" in g for g in gaps)

    # 5. add_device_to_workspace handles multi-instance robot_job with per-instance DBs
    files_multi = blueprint_synthesizer.synthesize_blueprint(
        "MultiType", "调度节点协调两个工具位，各带保护气缸", use_llm=False, auto_bind_io=False
    )["files"]
    updated_rob = blueprint_synthesizer.add_device_to_workspace(
        files_multi, station_id="ST01", prompt="增加 KUKA 机器人", driver_override="robot_job", label_override="机器人"
    )
    t01_doc = yaml.safe_load(updated_rob["stations/T01.yaml"])
    assert "@DB_Robot1." in t01_doc["instances"][0]["io"]["Robot"]["i_Sts"]
    assert "@DB_Robot2." in t01_doc["instances"][1]["io"]["Robot"]["i_Sts"]
