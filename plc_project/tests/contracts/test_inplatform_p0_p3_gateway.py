"""Contract tests for In-Platform P0-P3 Gateway fixes across Steps 1-4 and Home."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import (
    blueprint_evidence,
    blueprint_intake,
    blueprint_io_binder,
    blueprint_projects as bp,
    capabilities,
    patch_dsl,
    quality,
    station_review,
    tool_expansion,
)
from plc_engine.af.methods import library
from plc_engine.af.station.spec import Workspace
from tests.unit.test_af_station_types import _files as _type_files


@pytest.fixture(autouse=True)
def isolated_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path / "work"))
    monkeypatch.setattr(blueprint_io_binder, "_llm_suggest_unmatched", lambda *a, **kw: {})


def _base_url() -> str:
    return "/api/v1/plc/af-workspace/projects"


# ---------------------------------------------------------------- 1. Trash list & TIA XML integration


def test_trash_list_and_restore_api() -> None:
    client = TestClient(app)
    base = _base_url()
    created = client.post(base, json={"name": "误删工程", "source": "blank"}).json()["data"]
    pid = created["project_id"]
    client.post(f"{base}/{pid}/conversations", json={"title": "对话1"})

    assert client.delete(f"{base}/{pid}").status_code == 200
    trash_res = client.get(f"{base}/trash")
    assert trash_res.status_code == 200, trash_res.text
    trashed = trash_res.json()["data"]["projects"]
    assert any(item["project_id"] == pid and item["name"] == "误删工程" and item.get("deleted_at") for item in trashed)

    restored = client.post(f"{base}/{pid}/restore")
    assert restored.status_code == 200
    assert restored.json()["data"]["restored"] is True
    assert client.get(f"{base}/trash").json()["data"]["projects"] == []
    assert client.get(f"{base}/{pid}").json()["data"]["name"] == "误删工程"


def test_tia_xml_tags_block_summaries_and_convert_station() -> None:
    client = TestClient(app)
    base = _base_url()

    fb_xml = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Blocks.FB ID="0">
    <AttributeList>
      <Name>FB_Conveyor</Name>
      <ProgrammingLanguage>SCL</ProgrammingLanguage>
      <Interface>
        <Sections xmlns="http://www.siemens.com/automation/Openness/SW/Interface/v5">
          <Section Name="Input"><Member Name="RunCmd" Datatype="Bool" /></Section>
          <Section Name="Output"><Member Name="Running" Datatype="Bool" /></Section>
        </Sections>
      </Interface>
    </AttributeList>
    <ObjectList>
      <SW.Blocks.CompileUnit ID="1" CompositionName="CompileUnits">
        <AttributeList><ProgrammingLanguage>LAD</ProgrammingLanguage></AttributeList>
        <ObjectList>
          <MultilingualText CompositionName="Title">
            <ObjectList><MultilingualTextItem><AttributeList><Text>Start Motor</Text></AttributeList></MultilingualTextItem></ObjectList>
          </MultilingualText>
        </ObjectList>
      </SW.Blocks.CompileUnit>
    </ObjectList>
  </SW.Blocks.FB>
</Document>"""

    tag_xml = """<?xml version="1.0" encoding="utf-8"?>
<Document>
  <SW.Tags.PlcTagTable ID="0">
    <AttributeList><Name>Default tag table</Name></AttributeList>
    <ObjectList>
      <SW.Tags.PlcTag ID="1">
        <AttributeList>
          <DataTypeName>Bool</DataTypeName>
          <LogicalAddress>%I0.3</LogicalAddress>
          <Name>DI_Conv_Ready</Name>
        </AttributeList>
      </SW.Tags.PlcTag>
    </ObjectList>
  </SW.Tags.PlcTagTable>
</Document>"""

    res = client.post(
        f"{base}/import-tia",
        json={
            "name": "TIA XML 导入工程",
            "xml_files": {"FB_Conveyor.xml": fb_xml, "Tags.xml": tag_xml},
            "canvas": {"tags": {"DQ_Conv_Run": {"address": "%Q0.3", "data_type": "Bool", "comment": "启动输送"}}},
        },
    )
    assert res.status_code == 200, res.text
    proj = res.json()["data"]
    pid = proj["project_id"]

    states = {item["id"]: item for item in proj["object_states"]}
    fb_state = states["FB_Conveyor"]
    assert fb_state["restored"] is False
    assert fb_state["convertible"] is True
    assert fb_state["language"] == "SCL"
    assert fb_state["network_summary"]["count"] == 1
    assert fb_state["network_summary"]["titles"] == ["Start Motor"]
    assert fb_state["interface_summary"]["inputs"] == [{"name": "RunCmd", "data_type": "Bool"}]

    conv_res = client.post(
        f"{base}/{pid}/imported-objects/FB_Conveyor/convert-station",
        json={"station_name": "输送线工位"},
    )
    assert conv_res.status_code == 200, conv_res.text
    conv_data = conv_res.json()["data"]
    assert conv_data["station"] == "ST01"
    assert conv_data["spec_hash"]
    Workspace.from_files(conv_data["project"]["files"])
    states_after = {item["id"]: item for item in conv_data["project"]["object_states"]}
    assert states_after["FB_Conveyor"]["restored"] is True
    assert states_after["FB_Conveyor"]["editable"] is True
    assert states_after["ST01"]["restored"] is True

    io_view = client.get(f"{base}/{pid}/io-bindings").json()["data"]
    tag_addrs = {e["name"]: e["logical_address"] for e in io_view["available_entries"]}
    assert tag_addrs["DI_Conv_Ready"] == "%I0.3"
    assert tag_addrs["DQ_Conv_Run"] == "%Q0.3"


# ---------------------------------------------------------------- 2. Unified Step 1 commit & assumptions


def test_unified_generate_blueprint_craft_override_and_commit_draft() -> None:
    client = TestClient(app)
    base = _base_url()
    # Deterministic HTTP intake turn when require_llm=False
    turn_proj = client.post(base, json={"name": "离线访谈HTTP", "source": "blank"}).json()["data"]
    turn_res = client.post(
        f"{base}/{turn_proj['project_id']}/blueprint/intake/turn",
        json={"message": "压装工位检测在位后保护气缸压装并复位", "require_llm": False, "use_llm": False},
    )
    assert turn_res.status_code == 200, turn_res.text
    tdata = turn_res.json()["data"]
    assert tdata["status"] == "ok" and tdata["engine"] == "deterministic"
    assert tdata["craft_draft"]["stations"]

    proj = client.post(base, json={"name": "白板与访谈统一", "source": "blank"}).json()["data"]
    pid = proj["project_id"]

    # Simulate an interview session that had workflow + stale preview_analysis, followed by live whiteboard edit
    root = bp._root(pid)
    bp.update_intake_draft(
        pid,
        {
            "stations": [{"id": "s1", "name": "压装工位", "count": 1, "role": "station", "devices": ["保护气缸"]}],
            "parse_flow_text": "请求压装 -> 检测在位 -> 保护气缸伸出 -> 伸出到位 -> 保护气缸缩回",
            "safety": {"fault_reaction": "stop", "recovery_mode": "review_reset", "debounce_ms": 200},
        },
    )
    sess = blueprint_intake.get_intake_session(pid, root)
    sess["spec"]["workflow"] = {"selector": "none", "groups": [], "operations": []}
    sess["assumptions"] = [{"id": "a1", "domain": "safety", "field": "debounce", "label": "消抖", "value": 200, "confirmed": False}]
    sess["source_turns"] = [{"role": "user", "content": "压装工位检测在位后保护气缸伸出并缩回"}]
    blueprint_intake._write_json(blueprint_intake._session_path(root), sess)

    # Add host_comm doc facts
    csv_bytes = "DB,方向,字段名,数据类型,偏移,默认值,说明\nDB_Host,param,PressForce,Real,0.0,12.5,压装力\n".encode("utf-8")
    assert client.post(
        f"{base}/{pid}/documents/upload",
        files={"file": ("host.csv", csv_bytes, "text/csv")},
    ).status_code == 200

    # Calling /blueprint/generate must compile live CraftDraft without 422 "工序预览已变化"
    gen = client.post(
        f"{base}/{pid}/blueprint/generate",
        json={"prompt": "压装工位", "use_llm": False, "confirm_safety": True},
    )
    assert gen.status_code == 200, gen.text
    gdata = gen.json()["data"]
    assert gdata["spec_hash"]
    assert gdata["compiled_summary"]["source"] == "craft_draft"
    assert gdata["project"]["params"]["PressForce"]["default"] == "12.5"
    assert gdata["assumptions"][0]["id"] == "a1"
    ev = blueprint_evidence.evidence(pid, gdata["spec_hash"])
    assert ev["requirements"]

    # commit-draft also syncs host_comm, assumptions, evidence, and accepts safety flags
    committed = client.post(
        f"{base}/{pid}/blueprint/intake/commit-draft",
        json={"confirm_safety": True, "safety_ack_reason": "确认白板提交", "confirmed_by": "engineer"},
    )
    assert committed.status_code == 200, committed.text
    cdata = committed.json()["data"]
    assert cdata["project"]["params"]["PressForce"]["default"] == "12.5"
    assert cdata["assumptions"][0]["id"] == "a1"


def test_assumptions_ack_confirmed_rejected_and_value_update() -> None:
    client = TestClient(app)
    base = _base_url()
    proj = client.post(base, json={"name": "假设状态测试", "source": "blank"}).json()["data"]
    pid = proj["project_id"]
    root = bp._root(pid)
    meta = bp._read(root / "meta.json", {})
    meta["assumptions"] = [
        {"id": "a1", "label": "超时", "value": 3000, "confirmed": False},
        {"id": "a2", "label": "消抖", "value": 200, "confirmed": False},
    ]
    bp._write(root / "meta.json", meta)

    # Legacy { ids: [] } compatibility
    ack1 = client.post(f"{base}/{pid}/assumptions/ack", json={"ids": ["a1"]})
    assert ack1.status_code == 200
    by_id = {a["id"]: a for a in ack1.json()["data"]["assumptions"]}
    assert by_id["a1"]["confirmed"] is True and by_id["a1"]["status"] == "confirmed"
    assert by_id["a2"]["confirmed"] is False

    # Rejected + updated value
    ack2 = client.post(
        f"{base}/{pid}/assumptions/ack",
        json={"ids": ["a2"], "status": "rejected", "updates": {"a2": 500}},
    )
    assert ack2.status_code == 200
    by_id2 = {a["id"]: a for a in ack2.json()["data"]["assumptions"]}
    assert by_id2["a2"]["confirmed"] is False
    assert by_id2["a2"]["status"] == "rejected"
    assert by_id2["a2"]["value"] == 500


# ---------------------------------------------------------------- 3. Patch DSL, Proposal Engine, Reserved Positions & station_review


def test_patch_dsl_import_files_hooks_and_batch_clarify() -> None:
    # import_files allows %I/%Q in cell.yaml signals[*].address
    valid_import = {
        "kind": "import_files",
        "files": {
            "cell.yaml": yaml.safe_dump({"signals": {"SigA": {"dir": "I", "address": "%I0.0"}}}),
            "stations/ST01.yaml": "schema: station/1\nstation: ST01\n",
        },
    }
    patch_dsl.assert_no_plc_code(valid_import)

    # Still blocks SCL/ST/XML and %M and %I outside signals[*].address
    with pytest.raises(ValueError, match="No-Codegen"):
        patch_dsl.assert_no_plc_code({
            "kind": "import_files",
            "files": {"cell.yaml": "title: bad\nsignals:\n  S:\n    address: '%M0.0'\n"},
        })
    with pytest.raises(ValueError, match="No-Codegen"):
        patch_dsl.assert_no_plc_code({
            "kind": "import_files",
            "files": {"cell.yaml": "title: 'FUNCTION_BLOCK Evil'\nsignals:\n  S:\n    address: '%I0.0'\n"},
        })

    # TuneFlowNodePatchOp accepts hooks
    validated = patch_dsl.validate_patch_operation({
        "kind": "tune_flow_node",
        "station": "ST01",
        "node_id": "fn_1",
        "hooks": {"on_pick": {"stable_ms": 150}},
    })
    assert validated["hooks"] == {"on_pick": {"stable_ms": 150}}


def test_proposal_engine_new_ops_reserved_positions_and_station_review() -> None:
    client = TestClient(app)
    base = _base_url()

    # 1. Reserved position: reserve -> activate -> delete (P0-8)
    proj = client.post(base, json={"name": "多实例与新操作", "source": "yaml", "files": _type_files()}).json()["data"]
    pid = proj["project_id"]
    head = proj["spec_hash"]
    cid = client.post(f"{base}/{pid}/conversations", json={"title": "操作测试"}).json()["data"]["id"]

    res_p = client.post(
        f"{base}/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": head, "operation": {"kind": "reserve_position", "station": "ST02", "location": "备用位3"}},
    ).json()["data"]
    head = client.post(f"{base}/{pid}/proposals/{cid}/{res_p['proposal_id']}/apply").json()["data"]["spec_hash"]
    proj_res = client.get(f"{base}/{pid}").json()["data"]
    assert any(s["station"] == "ST03" and s["reserved"] is True for s in proj_res["project"]["stations"])

    act_p = client.post(
        f"{base}/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": head, "operation": {"kind": "activate_position", "station": "ST03"}},
    ).json()["data"]
    head = client.post(f"{base}/{pid}/proposals/{cid}/{act_p['proposal_id']}/apply").json()["data"]["spec_hash"]
    proj_act = client.get(f"{base}/{pid}").json()["data"]
    assert any(s["station"] == "ST03" and s["reserved"] is False for s in proj_act["project"]["stations"])

    del_p = client.post(
        f"{base}/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": head, "operation": {"kind": "delete_position", "station": "ST03"}},
    ).json()["data"]
    head = client.post(
        f"{base}/{pid}/proposals/{cid}/{del_p['proposal_id']}/apply",
        json={"confirm_safety": True, "confirmed_by": "qa", "safety_ack_reason": "删除预留站"},
    ).json()["data"]["spec_hash"]
    proj_del = client.get(f"{base}/{pid}").json()["data"]
    assert not any(s["station"] == "ST03" for s in proj_del["project"]["stations"])
    assert not any(k.startswith("ST03_") for k in proj_del["project"]["signals"])

    # 2. upsert_var, delete_var, upsert_guard, delete_guard, set_station_meta, cpu clear, batch+clarify
    batch_p = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": head,
            "operation": {
                "kind": "batch",
                "operations": [
                    {"kind": "clarify", "message": "忽略澄清"},
                    {"kind": "upsert_var", "station": "ST01", "name": "RetryCnt", "type": "Int"},
                    {"kind": "upsert_guard", "station": "ST01", "guard": {"if": "RetryCnt > 5", "alarm": {"component": "夹具", "problem": "动作超时"}}},
                    {"kind": "set_station_meta", "station": "ST01", "name": "工位1号", "cpu_type_id": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5"},
                    {"kind": "edit_step", "station": "ST01", "step": 10, "changes": {"requirement": "夹紧工件"}},
                ],
            },
        },
    )
    assert batch_p.status_code == 200, batch_p.text
    bp_data = batch_p.json()["data"]
    head = client.post(
        f"{base}/{pid}/proposals/{cid}/{bp_data['proposal_id']}/apply",
        json={"confirm_safety": True, "confirmed_by": "qa", "safety_ack_reason": "测试安全确认"},
    ).json()["data"]["spec_hash"]
    after_batch = client.get(f"{base}/{pid}").json()["data"]
    st01 = next(s for s in after_batch["project"]["stations"] if s["station"] == "ST01")
    assert st01["vars"]["RetryCnt"] == "Int"
    assert len(st01["guards"]) == 1
    assert st01["name"] == "工位1号"
    assert after_batch["project"]["profile"]["cpu_type_id"] == "OrderNumber:6ES7 511-1AK01-0AB0/V2.5"
    assert next(s for s in st01["steps"] if s["step"] == 10)["requirement"] == "夹紧工件"

    # Clear cpu_type_id via monitor_endpoint with cpu="" + delete_guard + delete_var
    clr_p = client.post(
        f"{base}/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": head,
            "operation": {
                "kind": "batch",
                "operations": [
                    {"kind": "monitor_endpoint", "cpu": ""},
                    {"kind": "delete_guard", "station": "ST01", "if": "RetryCnt > 5"},
                    {"kind": "delete_var", "station": "ST01", "name": "RetryCnt"},
                ],
            },
        },
    ).json()["data"]
    head = client.post(
        f"{base}/{pid}/proposals/{cid}/{clr_p['proposal_id']}/apply",
        json={"confirm_safety": True, "confirmed_by": "qa", "safety_ack_reason": "测试安全确认"},
    ).json()["data"]["spec_hash"]
    after_clr = client.get(f"{base}/{pid}").json()["data"]
    assert "cpu_type_id" not in after_clr["project"]["profile"]
    st01_clr = next(s for s in after_clr["project"]["stations"] if s["station"] == "ST01")
    assert "RetryCnt" not in st01_clr["vars"]
    assert st01_clr["guards"] == []

    # 3. add_device + delete_device (in-use rejected vs unused deleted)
    add_d = client.post(
        f"{base}/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": head, "operation": {"kind": "add_device", "station": "ST01", "driver": "digital_sensor", "label": "备用检测", "device_id": "ExtraSen"}},
    ).json()["data"]
    head = client.post(f"{base}/{pid}/proposals/{cid}/{add_d['proposal_id']}/apply").json()["data"]["spec_hash"]
    del_d = client.post(
        f"{base}/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": head, "operation": {"kind": "delete_device", "station": "ST01", "device": "ExtraSen"}},
    )
    assert del_d.status_code == 200, del_d.text
    head = client.post(
        f"{base}/{pid}/proposals/{cid}/{del_d.json()['data']['proposal_id']}/apply",
        json={"confirm_safety": True, "confirmed_by": "qa", "safety_ack_reason": "测试安全确认"},
    ).json()["data"]["spec_hash"]
    st01_d = next(s for s in client.get(f"{base}/{pid}").json()["data"]["project"]["stations"] if s["station"] == "ST01")
    assert "ExtraSen" not in st01_d["devices"]

    # Trying to delete in-use Cyl fails with 422
    in_use = client.post(
        f"{base}/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": head, "operation": {"kind": "delete_device", "station": "ST01", "device": "Cyl"}},
    )
    assert in_use.status_code == 422


def test_station_review_loc9_not_hardcoded_host() -> None:
    files = _type_files()
    cell = yaml.safe_load(files["cell.yaml"])
    cell["stations"][9] = "九号外部检测位"
    ws = Workspace.from_files({**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True)})
    ov = station_review.overview(ws)
    node9 = next(n for n in ov["nodes"] if n.get("number") == 9)
    assert node9["kind"] == "location"
    assert "requirement" in station_review.EDITABLE
    assert "requirement" in station_review.ALL_STEP_FIELDS
    assert "requirement" in station_review.FIELD_LABELS


# ---------------------------------------------------------------- 4. Step 3 IO Binder, DB_Host, db_blocks, Bindings


def test_io_binder_p0_3_unbind_twincat_p0_5_and_db_blocks_bind() -> None:
    client = TestClient(app)
    base = _base_url()
    proj = client.post(base, json={"name": "Step3综合", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]

    # P0-3: allow_manual=True defaults item.manual to True unless explicitly False
    manual_ok = client.post(
        f"{base}/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": "EE_Trigger", "address": "%Q5.0"}], "allow_manual": True},
    )
    assert manual_ok.status_code == 200, manual_ok.text
    # Explicit manual=False still enforces uploaded document source
    manual_false = client.post(
        f"{base}/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": "EE_Trigger", "address": "%Q5.1", "manual": False}], "allow_manual": True},
    )
    assert manual_false.status_code == 422

    # Unbind with explicit tag_name="" clears tag_name and source_file
    unbound = client.post(
        f"{base}/{pid}/io-bindings/apply",
        json={"bindings": [{"signal": "EE_Trigger", "address": "", "tag_name": ""}], "allow_manual": True},
    )
    assert unbound.status_code == 200
    cell_after_unbind = yaml.safe_load(bp.read_project(pid)["files"]["cell.yaml"])
    assert cell_after_unbind["signals"]["EE_Trigger"]["address"] == ""
    assert "tag_name" not in cell_after_unbind["signals"]["EE_Trigger"]
    assert "source_file" not in cell_after_unbind["signals"]["EE_Trigger"]

    # TwinCAT %I*/%Q* symbolic wildcard addresses have 0 conflicts
    tc_ok = client.post(
        f"{base}/{pid}/io-bindings/apply",
        json={
            "bindings": [
                {"signal": "EE_Trigger", "address": "%Q*"},
                {"signal": "Dock1_ProtExt", "address": "%Q*"},
                {"signal": "Dock1_ToolPosA", "address": "%I*"},
                {"signal": "Dock1_ToolPosB", "address": "%I*"},
            ],
            "allow_manual": True,
        },
    )
    assert tc_ok.status_code == 200, tc_ok.text
    view_tc = tc_ok.json()["data"]["binding_view"]
    assert view_tc["summary"]["conflicts"] == 0
    rows_tc = {r["signal"]: r for r in view_tc["rows"]}
    assert rows_tc["EE_Trigger"]["status"] == "bound"
    assert rows_tc["Dock1_ProtExt"]["status"] == "bound"

    # P0-5: cmd -> host.cmds, preserve non-constant status expr, Byte/Word/DWord/String/Array
    hc_res = client.post(
        f"{base}/{pid}/host-comm/apply",
        json={
            "items": [
                {"field_name": "HomingCmd", "direction": "cmd", "data_type": "Bool", "offset": "0.0", "label": "回零命令"},
                {"field_name": "WordParam", "direction": "param", "data_type": "Word", "default": "10", "label": "字参数"},
                {"field_name": "DWordCode", "direction": "status", "data_type": "DWord", "value": "Batt.SwapCount", "label": "双字状态"},
                {"field_name": "RecipeStr", "direction": "param", "data_type": "String[16]", "default": "'A'", "label": "配方名"},
                {"field_name": "FlagsArr", "direction": "status", "data_type": "Array[0..3] of Bool", "label": "标志数组"},
            ]
        },
    )
    assert hc_res.status_code == 200, hc_res.text
    hc_data = hc_res.json()["data"]
    assert "HomingCmd : Bool;" in hc_data["scl"]["generated/scl/10_Global_DB_Host.scl"]
    assert hc_data["project"]["host"]["cmds"]["HomingCmd"]["type"] == "Bool"
    assert hc_data["project"]["params"]["WordParam"]["type"] == "Int"

    # Re-apply DWordCode without value -> preserves Batt.SwapCount non-constant expression
    hc_res2 = client.post(
        f"{base}/{pid}/host-comm/apply",
        json={"items": [{"field_name": "DWordCode", "direction": "status", "data_type": "DWord", "label": "双字状态改"}]},
    )
    assert hc_res2.status_code == 200
    assert hc_res2.json()["data"]["project"]["host"]["status"]["DWordCode"]["value"] == "Batt.SwapCount"

    # db-blocks/bind -> cell.yaml external_dbs & get_io_bindings surfaces all declarations
    dbb = client.post(
        f"{base}/{pid}/db-blocks/bind",
        json={
            "db_blocks": [
                {
                    "name": "DB_Vision",
                    "db_number": 201,
                    "members": [{"name": "ResultOk", "data_type": "Bool", "comment": "视觉合格"}],
                }
            ]
        },
    )
    assert dbb.status_code == 200, dbb.text
    assert "DB_Vision" in dbb.json()["data"]["external_dbs"]

    get_io = client.get(f"{base}/{pid}/io-bindings").json()["data"]
    assert "HomingCmd" in get_io["host_cmds"]
    assert "DWordCode" in get_io["host_status"]
    assert "WordParam" in get_io["params"]
    assert "DB_Vision" in get_io["external_dbs"]


def test_hardware_bindings_p0_4_merge_preserves_existing_fields() -> None:
    client = TestClient(app)
    base = _base_url()
    proj = client.post(base, json={"name": "绑定合并P0_4", "source": "kuka"}).json()["data"]
    pid = proj["project_id"]

    full_put = client.put(
        f"{base}/{pid}/bindings/siemens-f",
        json={
            "target": "siemens",
            "display_name": "F-CPU 产线",
            "controller_model_id": "siemens_s7_1515f",
            "profile": {"tia_version": "V19", "custom_flag": "yes"},
            "tasks": [{"name": "MainTask", "type": "cyclic", "interval": "T#10ms", "priority": 10}],
            "opcua": {"endpoint": "opc.tcp://127.0.0.1:4840", "address_style": "siemens_s7", "namespace": 3},
            "io_bindings": {"EE_Trigger": {"address": "%Q0.0"}},
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "F_DI", "physical_address": "%I100.0"},
                {"logical_signal": "Safety.DoorGuard", "channel_type": "PROFISAFE", "physical_address": "%I100.1"},
            ],
        },
    )
    assert full_put.status_code == 200, full_put.text

    # Partial update updating only 1 safety channel & omitting tasks/profile/opcua
    partial_put = client.put(
        f"{base}/{pid}/bindings/siemens-f",
        json={
            "target": "siemens",
            "controller_model_id": "siemens_s7_1515f",
            "safety_channels": [
                {"logical_signal": "Safety.EStopOk", "channel_type": "F_DI", "physical_address": "%I101.0"}
            ],
        },
    )
    assert partial_put.status_code == 200, partial_put.text

    bindings = client.get(f"{base}/{pid}/bindings").json()["data"]["bindings"]
    saved = next(b for b in bindings if b["binding_id"] == "siemens-f")
    assert saved["tasks"][0]["name"] == "MainTask"
    assert saved["profile"]["custom_flag"] == "yes"
    assert saved["opcua"]["endpoint"] == "opc.tcp://127.0.0.1:4840"
    assert saved["io_bindings"]["EE_Trigger"]["address"] == "%Q0.0"
    by_sig = {ch["logical_signal"]: ch for ch in saved["safety_channels"]}
    assert by_sig["Safety.EStopOk"]["physical_address"] == "%I101.0"
    assert by_sig["Safety.DoorGuard"]["channel_type"] == "PROFISAFE"
    assert by_sig["Safety.DoorGuard"]["physical_address"] == "%I100.1"


# ---------------------------------------------------------------- 5. Step 4 review services


def test_step4_capabilities_tool_expansion_methods_coordination_quality_evidence_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from shutil import copytree

    monkeypatch.setattr(library, "CATALOG", copytree(library.CATALOG, tmp_path / "catalog"))
    client = TestClient(app)
    base = _base_url()

    # 1. capabilities.validate accepts ws.cell.params & ws.cell.host.cmds
    files = _type_files()
    cell = yaml.safe_load(files["cell.yaml"])
    cell["params"] = {"ProgramIndex": {"type": "Int", "default": "1", "label": "程序号"}}
    cell["host"] = {"status": {}, "cmds": {"CustomJob": {"type": "DInt", "comment": "自定义任务"}}}
    ws_cap = Workspace.from_files({**files, "cell.yaml": yaml.safe_dump(cell, allow_unicode=True)})
    op_param = type("Op", (), {"devices": ["Dev"], "command": "Start", "timeout_ms": 1000, "feedback": {"Done": True}, "requires": {}, "label": "测试", "arguments": {"job": "Param.ProgramIndex"}})()
    op_cmd = type("Op", (), {"devices": ["Dev"], "command": "Start", "timeout_ms": 1000, "feedback": {"Done": True}, "requires": {}, "label": "测试", "arguments": {"job": "Host.CustomJob"}})()
    cap_decl = {"commands": {"Start": {"params": {"job": "DInt"}}}, "feedback": {"Done": "Bool"}}
    assert capabilities.validate(op_param, "process_device", cap_decl, ws=ws_cap) == ["Param.ProgramIndex"]
    assert capabilities.validate(op_cmd, "process_device", cap_decl, ws=ws_cap) == ["Host.CustomJob"]

    # 2. tool_expansion generalized for multi-instance station type T01
    exp = tool_expansion.review_expansion(ws_cap, "再加一个工位实例", "h" * 64)
    assert exp is not None
    assert exp["review"]["capacity_summary"]["total_type_instances"] == 2
    assert exp["review"]["expansion_hints"]

    # 3. quality.sampling_report includes analog_in and battery_mon rows
    kuka_proj = client.post(base, json={"name": "KUKA Step4", "source": "kuka"}).json()["data"]
    kpid = kuka_proj["project_id"]
    kh = kuka_proj["spec_hash"]
    kws = Workspace.from_files(kuka_proj["files"])
    qrows = quality.sampling_report(kws)
    assert any(r.get("kind") == "battery_mon" and r["device"] == "Batt" for r in qrows)

    # 4. method_review unlocked_new, project_task_events, and DELETE /methods/{id} (P0-9)
    priv_dir = bp._root(kpid) / "methods"
    priv_dir.mkdir(parents=True, exist_ok=True)
    dual_v1 = json.loads((library.CATALOG / "dual_feedback.v1.json").read_text(encoding="utf-8"))
    (priv_dir / "custom_case.v1.json").write_text(
        json.dumps({**dual_v1, "id": "custom_case", "title": "自定义双路", "approval": "approved"}),
        encoding="utf-8",
    )
    mrev = client.post(f"{base}/{kpid}/methods/review", json={"spec_hash": kh, "samples": []}).json()["data"]
    assert any(u["ref"]["id"] == "custom_case" for u in mrev["unlocked_new"])
    assert mrev["project_traces"] and mrev["project_traces"][0]["station"] == "ST60"

    del_m = client.delete(f"{base}/{kpid}/methods/custom_case")
    assert del_m.status_code == 200, del_m.text
    assert del_m.json()["data"]["archived"] == "custom_case"
    assert (bp._root(kpid) / "methods_archive" / "custom_case.v1.json").is_file()
    mrev2 = client.post(f"{base}/{kpid}/methods/review", json={"spec_hash": kh, "samples": []}).json()["data"]
    assert not any(u["ref"]["id"] == "custom_case" for u in mrev2["unlocked_new"])

    # 5. coordination.understand deterministic offline path with station/step pairs (no rigid keyword)
    from tests.contracts.test_coordination import make as make_coord_files

    _, coord_files = make_coord_files()
    coord_cell = yaml.safe_load(coord_files["cell.yaml"])
    coord_cell.pop("coordination", None)
    coord_files = {**coord_files, "cell.yaml": yaml.safe_dump(coord_cell, allow_unicode=True)}
    coord_proj = client.post(base, json={"name": "离线协同", "source": "yaml", "files": coord_files}).json()["data"]
    cpid = coord_proj["project_id"]
    ch = coord_proj["spec_hash"]
    coord_res = client.post(
        f"{base}/{cpid}/coordination/understand",
        json={
            "spec_hash": ch,
            "prompt": "Bay6 步 10 申请 步 12 占用 Latch.Done=true；Bay5 步 10 申请 步 12 占用 Latch.Done=true",
        },
    )
    assert coord_res.status_code == 200, coord_res.text
    assert coord_res.json()["data"]["policy"]["resources"][0]["members"][0]["station"] == "Bay6"

    # 6. blueprint_evidence: keyword matching, dynamic pending, critical_omission warnings, & station_capability_warning
    type_proj = client.post(base, json={"name": "证据核对", "source": "yaml", "files": _type_files()}).json()["data"]
    tpid = type_proj["project_id"]
    th = type_proj["spec_hash"]
    tcid = client.post(f"{base}/{tpid}/conversations", json={"title": "需求标注"}).json()["data"]["id"]
    req_prop = client.post(
        f"{base}/{tpid}/proposals",
        json={
            "conversation_id": tcid,
            "base_hash": th,
            "operation": {"kind": "edit_step", "station": "ST01", "step": 10, "changes": {"requirement": "保护气缸 | 夹紧确认"}},
        },
    ).json()["data"]
    th = client.post(f"{base}/{tpid}/proposals/{tcid}/{req_prop['proposal_id']}/apply").json()["data"]["spec_hash"]

    dec_res = client.post(
        f"{base}/{tpid}/methods/decision",
        json={
            "spec_hash": th,
            "owner": "controller",
            "reason": "无暂停步序警告测试",
            "events": [
                {"kind": "pause", "task": "1", "request": "r1", "instance": "ST01", "point": "10"},
                {"kind": "ack", "task": "1", "request": "r1", "instance": "ST01"},
                {"kind": "resume", "task": "1", "request": "r1", "instance": "ST01", "point": "10"},
            ],
            "save": True,
        },
    )
    assert dec_res.status_code == 200, dec_res.text
    assert dec_res.json()["data"]["station_capability_warning"]

    blueprint_evidence.remember(
        bp._root(tpid),
        th,
        [{"role": "user", "content": "ST01 夹紧确认以及保护气缸动作"}],
    )
    client.post(
        f"{base}/{tpid}/trials",
        json={
            "spec_hash": th,
            "phase": "pilot",
            "observer": "qa",
            "exercise": "换电遗漏检查",
            "duration_seconds": 30,
            "help_count": 0,
            "clarification_count": 0,
            "finding": "缺少复核提示",
            "category": "evidence",
            "critical_omission": True,
        },
    )
    ev_data = client.get(f"{base}/{tpid}/evidence", params={"spec_hash": th}).json()["data"]
    assert ev_data["has_critical_omission"] is True
    assert ev_data["trial_warnings"]
    assert any("严重遗漏" in p for p in ev_data["pending"])
    assert any(m["match_basis"] for row in ev_data["requirements"] for m in row["matches"])

    # 7. GET /targets/probe/status
    probe_st = client.get(f"{base}/{kpid}/targets/probe/status")
    assert probe_st.status_code == 200, probe_st.text
    pdata = probe_st.json()["data"]
    assert "available" in pdata and "probe_targets" in pdata
    probe_files = dict(_type_files())
    t01_doc = yaml.safe_load(probe_files["stations/T01.yaml"])
    t01_doc["steps"][1]["wait"] = "Cyl.AtA AND NOT Cyl.AtB"
    probe_files["stations/T01.yaml"] = yaml.safe_dump(t01_doc, allow_unicode=True, sort_keys=False)
    probe_proj = client.post(base, json={"name": "探针测试", "source": "yaml", "files": probe_files}).json()["data"]
    probe_st2 = client.get(f"{base}/{probe_proj['project_id']}/targets/probe/status")
    assert probe_st2.status_code == 200, probe_st2.text
    pdata2 = probe_st2.json()["data"]
    assert any(t["kind"] == "predicate" and t["station"] == "ST01" for t in pdata2["probe_targets"])
