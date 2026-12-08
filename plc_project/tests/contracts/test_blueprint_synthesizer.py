"""P3 contracts: Two-stage NL-to-Blueprint synthesis, AF V3.0 validation, auto IO binding, and self-heal loop."""
from __future__ import annotations

import io
import json
from pathlib import Path

import openpyxl
import pytest
import yaml
from fastapi.testclient import TestClient

from gateway.app.main import app
from gateway.app.services.plc import blueprint_synthesizer
from plc_engine.af.station.build import compile_workspace
from plc_engine.af.station.spec import Workspace


@pytest.fixture(autouse=True)
def isolated_projects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))


def _make_xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    wb = openpyxl.Workbook()
    first = True
    for title, rows in sheets.items():
        ws = wb.active if first else wb.create_sheet(title=title)
        ws.title = title
        first = False
        for row in rows:
            ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _create_blank_project(client: TestClient, name: str = "SynthCell") -> str:
    resp = client.post(
        "/api/v1/plc/af-workspace/projects",
        json={"name": name, "source": "blank"},
    )
    assert resp.status_code == 200
    return resp.json()["data"]["project_id"]


def test_stage1_analyze_and_answers_update_plan() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "Stage1Analyze")

    prompt = "上料工位有夹紧气缸、视觉拍照、传送带和光电传感器"
    res1 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/analyze",
        json={"prompt": prompt, "use_llm": False},
    )
    assert res1.status_code == 200
    data1 = res1.json()["data"]
    assert data1["af_version"] == "3.0"
    assert len(data1["stations"]) == 1
    drivers = {d["driver"] for d in data1["stations"][0]["devices"]}
    assert drivers == {"actuator_2pos", "process_device", "motor_dol", "digital_sensor"}
    clar_ids = {c["id"] for c in data1["clarifications"]}
    assert "safety_reaction" in clar_ids
    assert "cylinder_feedback" in clar_ids

    res2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/analyze",
        json={
            "prompt": prompt,
            "answers": {"safety_reaction": "stop", "cylinder_feedback": "single"},
            "use_llm": False,
        },
    )
    assert res2.status_code == 200
    data2 = res2.json()["data"]
    assert data2["safety"]["reaction"] == "stop"
    assert data2["safety"]["stop_step"] == 900
    assert data2["stations"][0]["stop_step"] == 900
    cyl_params = next(
        d["params"] for d in data2["plan"]["stations"][0]["devices"] if d["driver"] == "actuator_2pos"
    )
    assert cyl_params.get("i_bSingleFeedback") is True
    assert all(c["id"] not in {"safety_reaction", "cylinder_feedback"} for c in data2["clarifications"])


def test_single_station_four_device_synthesis_af_v3_lint_zero() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "SingleStation4Dev")

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={
            "prompt": "ST01 主工位包括上料气缸、视觉拍照、传送带和光电传感器",
            "use_llm": False,
            "auto_bind_io": False,
        },
    )
    assert res.status_code == 200
    data = res.json()["data"]
    manifest = data["manifest"]
    assert manifest["af"]["violations"] == []
    assert manifest["af"]["ob_rule"] == "[uu][ee][t]"

    ob_nums = {int(ob["number"]) for ob in manifest["obs"]}
    # Central OBs (1, 100) + Unit1/EM0 [uu][ee][t] OBs (11002, 11003, 11006, 11007)
    assert {1, 100, 11002, 11003, 11006, 11007}.issubset(ob_nums)

    block_names = set(manifest["blocks"])
    assert {
        "FB_AF_Actuator2Pos",
        "FB_AF_ProcessDevice",
        "FB_AF_Motor",
        "FB_AF_DigitalSensor",
    }.issubset(block_names)


def test_multi_em_safety_stop_and_incremental_add_device() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "MultiEmStop")

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={
            "prompt": "上料站配有上料气缸；加工站配有拧紧机，安全门断开触发受控停止",
            "answers": {"layout_mode": "multi_em", "safety_reaction": "stop"},
            "use_llm": False,
            "auto_bind_io": False,
        },
    )
    assert res.status_code == 200
    data = res.json()["data"]
    manifest = data["manifest"]
    assert manifest["af"]["violations"] == []
    assert data["compiled_summary"]["stations"] == ["ST01", "ST02"]

    ob_nums = {int(ob["number"]) for ob in manifest["obs"]}
    # Unit1 EM0 (11006, 11007) and EM1 (11016, 11017)
    assert {11002, 11003, 11006, 11007, 11016, 11017}.issubset(ob_nums)

    scl_paths = set(data["scl"].keys())
    assert any("DataFromSafety" in p for p in scl_paths)
    assert any("DataFromStandard" in p for p in scl_paths)

    # Incremental add_device via NL propose + apply
    conv = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/conversations",
        json={"title": "AddDevice", "scope": "station:ST01"},
    )
    assert conv.status_code == 200
    cid = conv.json()["data"]["id"]
    prop = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={
            "conversation_id": cid,
            "base_hash": data["spec_hash"],
            "operation": {"kind": "nl", "prompt": "给 ST01 增加光电传感器", "station": "ST01"},
        },
    )
    assert prop.status_code == 200, prop.text
    prop_data = prop.json()["data"]
    assert prop_data["state"] == "draft"

    applied = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{prop_data['proposal_id']}/apply",
    )
    assert applied.status_code == 200, applied.text
    state_after = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    st01_yaml = yaml.safe_load(state_after["files"]["stations/ST01.yaml"])
    drivers = {dev["driver"] for dev in st01_yaml["devices"].values()}
    assert "digital_sensor" in drivers


def test_document_aware_synthesis_and_auto_io_binding() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "DocAwareCell")

    io_xlsx = _make_xlsx({
        "IO分配表": [
            ["信号名", "方向", "数据类型", "地址", "注释"],
            ["FeedCyl_AtA", "I", "Bool", "%I0.0", "上料气缸伸出到位"],
            ["FeedCyl_AtB", "I", "Bool", "%I0.1", "上料气缸缩回到位"],
            ["FeedCyl_CmdA", "Q", "Bool", "%Q0.0", "上料气缸伸出电磁阀"],
            ["FeedCyl_CmdB", "Q", "Bool", "%Q0.1", "上料气缸缩回电磁阀"],
            ["Photo_PartIn", "I", "Bool", "%I0.2", "光电传感器检测输入"],
        ],
    })
    host_xlsx = _make_xlsx({
        "上位机通讯表": [
            ["方向", "字段名", "数据类型", "偏移", "说明"],
            ["Param", "RecipeBatch", "Int", "0", "配方批次号"],
            ["Status", "OkPartCount", "DInt", "4", "合格品计数"],
        ],
    })
    up1 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("io_list.xlsx", io_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"doc_kind": "io_excel"},
    )
    assert up1.status_code == 200
    up2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/documents/upload",
        files={"file": ("host_comm.xlsx", host_xlsx, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"doc_kind": "host_comm"},
    )
    assert up2.status_code == 200

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={
            "prompt": "ST01 上料气缸配合光电传感器检测来料",
            "auto_bind_io": True,
            "use_llm": False,
        },
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert data["manifest"]["af"]["violations"] == []
    assert len(data["auto_bound_io"]) >= 3
    # 生成时按符号名自动绑上的点位带依据，绑定页据此标出「符号名匹配」
    assert all(item.get("method") == "rule" and item.get("reason") for item in data["auto_bound_io"])
    bound_rows = [
        row
        for row in client.get(f"/api/v1/plc/af-workspace/projects/{pid}/io-bindings").json()["data"]["rows"]
        if row["status"] == "bound"
    ]
    assert bound_rows and all(row["auto_binding"] and row["auto_binding"]["method"] == "rule" for row in bound_rows)

    io_mapping_scl = "\n".join(
        text for path, text in data["scl"].items() if "IoMapping" in path
    )
    assert "%I0.0" in io_mapping_scl or "%Q0.0" in io_mapping_scl

    # Inspect generated PLC_IO.xml and DB_Host in manifest + SCL
    assert "generated/tags/PLC_IO.xml" in data["manifest"]["files"]
    host_scl = "\n".join(text for path, text in data["scl"].items() if "DB_Host" in path)
    assert "RecipeBatch" in host_scl
    assert "OkPartCount" in host_scl


def test_self_heal_loop_llm_success_and_deterministic_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        blueprint_synthesizer,
        "llm_settings",
        lambda: {"base_url": "http://mock-llm", "api_key": "mock", "model": "mock-model"},
    )

    broken_files = {
        "cell.yaml": yaml.safe_dump(
            {
                "schema": "cell/1",
                "af_version": "3.0",
                "name": "BrokenCell",
                "stations": {1: "上料工位"},
                "components": {"气缸执行器": {"station": 1, "number": 1}},
                "problems": {"动作超时": 1},
                "signals": {},
            },
            allow_unicode=True,
        ),
        "stations/ST01.yaml": yaml.safe_dump(
            {
                "schema": "station/1",
                "station": "ST01",
                "number": 1,
                "name": "上料工位",
                "steps": [
                    {"step": 0, "name": "空闲", "next": 9999},  # dangling step triggers graph error
                ],
            },
            allow_unicode=True,
        ),
    }

    valid_bundle = blueprint_synthesizer.synthesize_blueprint(
        "HealedCell",
        "ST01 配有上料气缸",
        use_llm=False,
    )["files"]

    # Case A: first LLM repair returns valid files -> repair_rounds == 1, fallback_used is None
    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "cell.yaml": valid_bundle["cell.yaml"],
                "stations/ST01.yaml": valid_bundle["stations/ST01.yaml"],
            }),
            {},
        ),
    )
    res_ok = blueprint_synthesizer.synthesize_blueprint(
        "HealedCell",
        "ST01 配有上料气缸",
        use_llm=True,
        candidate_files_override=broken_files,
        max_repair_rounds=3,
    )
    assert res_ok["repair_rounds"] == 1
    assert res_ok["fallback_used"] is None
    assert res_ok["compiled_summary"]["lint_violations"] == 0

    # Case B: LLM repair keeps returning invalid files -> falls back to deterministic_verified
    monkeypatch.setattr(
        blueprint_synthesizer,
        "chat_completion_raw",
        lambda *args, **kwargs: (
            json.dumps({
                "cell.yaml": broken_files["cell.yaml"],
                "stations/ST01.yaml": broken_files["stations/ST01.yaml"],
            }),
            {},
        ),
    )
    res_fb = blueprint_synthesizer.synthesize_blueprint(
        "FallbackCell",
        "ST01 配有上料气缸",
        use_llm=True,
        candidate_files_override=broken_files,
        max_repair_rounds=2,
    )
    assert res_fb["repair_rounds"] == 2
    assert res_fb["fallback_used"] == "deterministic_verified"
    assert res_fb["compiled_summary"]["lint_violations"] == 0


# ------------------------------------------------- 调度节点 + 物理工位（工位类型与实例）

PROCESS_PROMPT = (
    "调度节点负责协调所有工位。工具休息工位1、工具休息工位2、工具休息工位3 各有保护气缸（双电控）和工具在位传感器；"
    "换电位有换电完成反馈传感器。"
)
LINE_PROMPT = "上料站配有上料气缸；加工站配有拧紧机，安全门断开触发受控停止"


def _registry() -> str:
    return blueprint_synthesizer.default_registry_text()


def _shape(plan: dict) -> list[tuple]:
    return [
        (st["id"], st["name"], [inst["id"] for inst in st["instances"]], [dev["driver"] for dev in st["devices"]])
        for st in plan["stations"]
    ]


@pytest.mark.parametrize(("prompt", "expected"), [
    (
        "调度节点负责协调所有工位。工具休息工位1、工具休息工位2、工具休息工位3 各有保护气缸（双电控）和工具在位传感器。",
        [("T01", "工具休息工位", ["ST01", "ST02", "ST03"], ["actuator_2pos", "digital_sensor"])],
    ),
    (
        "process 节点统一调度。有三个工具休息工位，每个都有保护气缸和两个在位传感器；换电位有一个换电完成反馈传感器；作业位配有工业机器人。",
        [
            ("T01", "工具休息工位", ["ST01", "ST02", "ST03"], ["actuator_2pos", "digital_sensor"]),
            ("T02", "换电位", ["ST04"], ["digital_sensor"]),
            ("T03", "作业位", ["ST05"], ["robot_job"]),
        ],
    ),
    (
        "ST00 单元调度：按任务依次请求各工位。ST01 上料工位：上料气缸、光电传感器。ST02 加工工位：拧紧机、夹紧气缸。上料工位2：上料气缸、光电传感器。",
        [
            ("T01", "上料工位", ["ST01", "ST03"], ["actuator_2pos", "digital_sensor"]),
            ("T02", "加工工位", ["ST02"], ["process_device", "actuator_2pos"]),
        ],
    ),
    # 「一个装配单元：…」说的是整个单元，不是工位；数量可以写在工位名前面（数字和量词之间有空格）
    (
        "一个装配单元：单元调度负责协调整个单元自动运行，先让每个工位夹紧，全部夹紧后再统一松开。"
        "共有 4 个装配工位，每个装配工位都装有夹紧气缸（双电控）和工件在位检测光电。",
        [("T01", "装配工位", ["ST01", "ST02", "ST03", "ST04"], ["actuator_2pos", "digital_sensor"])],
    ),
    # 数量夹在动词后面、紧挨着量词，都认
    (
        "单元调度协调两个工具位，每个工具位装有夹紧气缸；共有3个上料站，各配有上料气缸",
        [
            ("T01", "工具位", ["ST01", "ST02"], ["actuator_2pos"]),
            ("T02", "上料站", ["ST03", "ST04", "ST05"], ["actuator_2pos"]),
        ],
    ),
    # 带数量的「…单元」是工位，不是容器
    (
        "调度节点协调 2 个加工单元，每个加工单元有压装气缸",
        [("T01", "加工单元", ["ST01", "ST02"], ["actuator_2pos"])],
    ),
    # 编号后面的名字以量词字开头（组装、条码）：编号不是数量，名字不能被切掉
    (
        "调度节点协调所有工位。ST01 组装站配有夹紧气缸；ST02 条码扫描站配有工业相机",
        [("T01", "组装站", ["ST01"], ["actuator_2pos"]), ("T02", "条码扫描站", ["ST02"], ["process_device"])],
    ),
])
def test_process_prompt_names_the_node_the_workstation_types_and_their_instances(prompt: str, expected: list[tuple]) -> None:
    plan = blueprint_synthesizer._deterministic_craft_plan(prompt, registry_text=_registry())
    assert plan["structure"] == "process"
    assert _shape(plan) == expected
    assert plan["process"]["number"] == 0


def test_default_call_order_runs_every_instance_forward_then_back() -> None:
    plan = blueprint_synthesizer._deterministic_craft_plan(PROCESS_PROMPT, registry_text=_registry())
    forward = [(call["station"], call["service"]) for call in plan["calls"] if call["service"] != "Cyl_Retract"]
    returns = [call["station"] for call in plan["calls"] if call["service"] == "Cyl_Retract"]
    # 每个实例先做正向服务（依次是 1、2、3、换电位），回位服务倒着来
    assert [station for station, _service in forward] == ["ST01", "ST01", "ST02", "ST02", "ST03", "ST03", "ST04"]
    assert returns == ["ST03", "ST02", "ST01"]


def test_line_prompt_offers_the_process_structure_as_a_choice() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "StructureChoice")

    first = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/analyze",
        json={"prompt": LINE_PROMPT, "use_llm": False},
    ).json()["data"]
    assert first["structure"] == "line" and first["process"] is None
    choice = next(item for item in first["clarifications"] if item["id"] == "structure_mode")
    assert [option["id"] for option in choice["options"]] == ["process", "line"]

    picked = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/analyze",
        json={"prompt": LINE_PROMPT, "use_llm": False, "answers": {"structure_mode": "process"}},
    ).json()["data"]
    assert picked["structure"] == "process"
    assert _shape(picked["plan"]) == [
        ("T01", "上料站", ["ST01"], ["actuator_2pos"]),
        ("T02", "加工站", ["ST02"], ["process_device"]),
    ]
    assert all(item["id"] != "structure_mode" for item in picked["clarifications"])

    # 反过来：描述里提到了调度节点，但人选了直接握手，就按流水线生成
    forced_line = blueprint_synthesizer._deterministic_craft_plan(
        PROCESS_PROMPT, answers={"structure_mode": "line"}, registry_text=_registry(),
    )
    assert forced_line["structure"] == "line"
    assert forced_line.get("process") is None and all(not st.get("instances") for st in forced_line["stations"])


def test_process_node_with_a_workstation_type_of_three_instances() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "ProcessCell")

    res = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={"prompt": PROCESS_PROMPT, "use_llm": False, "auto_bind_io": False},
    )
    assert res.status_code == 200, res.text
    data = res.json()["data"]
    assert data["analysis"]["structure"] == "process"
    assert data["manifest"]["af"]["violations"] == []
    assert data["compiled_summary"]["stations"] == ["ST00", "ST01", "ST02", "ST03", "ST04"]
    ob_numbers = {int(ob["number"]) for ob in data["manifest"]["obs"]}
    # 调度节点是 EM0；三个实例和换电位各是一台设备（EM1–EM4）
    assert {11006, 11007, 11016, 11017, 11026, 11027, 11036, 11037, 11046, 11047}.issubset(ob_numbers)

    stations = {item["station"]: item for item in data["project"]["stations"]}
    assert stations["ST00"]["role"] == "process" and not stations["ST00"].get("devices")
    assert [step["name"] for step in stations["ST00"]["steps"][:3]] == [
        "空闲", "请求工具休息工位1 保护气缸伸出", "等待工具休息工位1 回执撤销",
    ]
    # 名字以数字结尾时，后面补一个空格：「工具休息工位1 当前步」读起来才不断句
    saved = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    host = yaml.safe_load(saved["files"]["cell.yaml"])["host"]["status"]
    assert [host[key]["label"] for key in ("Step", "ST01_Step", "ST02_Step")] == [
        "调度节点当前步", "工具休息工位1 当前步", "工具休息工位2 当前步",
    ]
    # 一份步序、一个共用驱动、一个文件；三个实例只是工位号、名字和接线不同
    assert stations["ST01"]["file"] == stations["ST02"]["file"] == stations["ST03"]["file"] == "stations/T01.yaml"
    assert stations["ST02"]["station_type"] == "T01"
    assert [item["station"] for item in stations["ST02"]["instances"]] == ["ST01", "ST02", "ST03"]
    assert [step["step"] for step in stations["ST01"]["steps"]] == [step["step"] for step in stations["ST03"]["steps"]]
    # 同一个共用驱动；接线各是各的
    for key in ("driver", "label"):
        assert stations["ST01"]["devices"]["Cyl"][key] == stations["ST03"]["devices"]["Cyl"][key]
    assert stations["ST01"]["devices"]["Cyl"]["io"]["i_bAtA"] == "ST01_Cyl_AtA"
    assert stations["ST03"]["devices"]["Cyl"]["io"]["i_bAtA"] == "ST03_Cyl_AtA"
    signals = data["project"]["signals"]
    assert [signals[f"ST0{number}_Cyl_AtA"]["station"] for number in (1, 2, 3)] == [1, 2, 3]

    # 同一份步序里的报警，三个实例各报自己的工位号；调度节点只报“工位无响应”
    files = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]["files"]
    compiled = compile_workspace(Workspace.from_files(files))
    raised = sorted(
        (alarm["station"], alarm["component"], alarm["problem"])
        for alarm in compiled["alarms"] if alarm["where"] == "步骤 10 保护气缸伸出"
    )
    assert raised == [("1", "工具休息工位保护气缸", "动作超时"), ("2", "工具休息工位保护气缸", "动作超时"), ("3", "工具休息工位保护气缸", "动作超时")]
    assert all(alarm["station"] == "0" for alarm in compiled["alarms"] if alarm["component"] == "工位响应")
    host = next(text for name, text in compiled["files"].items() if "DB_Host" in name and name.endswith(".scl"))
    assert "ST01_Step : Int;" in host and "ST03_Step : Int;" in host and "ST04_Step : Int;" in host


def _apply(client: TestClient, pid: str, cid: str, base_hash: str, operation: dict) -> tuple[int, dict, dict | None]:
    proposal = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/proposals",
        json={"conversation_id": cid, "base_hash": base_hash, "operation": operation},
    )
    if proposal.status_code != 200:
        return proposal.status_code, proposal.json(), None
    record = proposal.json()["data"]
    applied = client.post(f"/api/v1/plc/af-workspace/projects/{pid}/proposals/{cid}/{record['proposal_id']}/apply")
    assert applied.status_code == 200, applied.text
    return proposal.status_code, record, applied.json()["data"]


def test_editing_an_instance_edits_the_shared_sequence_and_the_process_node_stays_clean() -> None:
    client = TestClient(app)
    pid = _create_blank_project(client, "InstanceEditing")
    generated = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/blueprint/generate",
        json={"prompt": PROCESS_PROMPT, "use_llm": False, "auto_bind_io": False},
    ).json()["data"]
    conversation = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/conversations",
        json={"title": "实例编辑", "scope": "station:ST02"},
    ).json()["data"]["id"]

    # 在实例 2 上改一步：改动落在共用的那份步序上，三个实例都算被触及
    status, record, _applied = _apply(client, pid, conversation, generated["spec_hash"], {
        "kind": "edit_step", "station": "ST02", "step": 10, "changes": {"timeout_ms": 8000},
    })
    assert status == 200, record
    assert set(record["graph_diff"]["touched_stations"]) == {"ST01", "ST02", "ST03"}
    assert {(item["station"], item["step"]) for item in record["graph_diff"]["modified_steps"]} == {
        ("ST01", 10), ("ST02", 10), ("ST03", 10),
    }
    state = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    assert len([name for name in state["files"] if name.startswith("stations/")]) == 3  # 调度节点 + 两个类型
    for sid in ("ST01", "ST02", "ST03"):
        station = next(item for item in state["project"]["stations"] if item["station"] == sid)
        assert next(step for step in station["steps"] if step["step"] == 10)["timeout_ms"] == 8000

    # 给实例添加设备：设备加在类型上，每个实例各接一套自己的信号
    conversation2 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/conversations",
        json={"title": "加设备", "scope": "station:ST02"},
    ).json()["data"]["id"]
    status, record, _applied = _apply(client, pid, conversation2, state["spec_hash"], {
        "kind": "add_device", "station": "ST02", "driver": "digital_sensor", "label": "到位光电",
    })
    assert status == 200, record
    # 设备加在共用的类型上：改动预览里三个实例都算被触及，不只是点开的那个
    assert set(record["graph_diff"]["touched_stations"]) == {"ST01", "ST02", "ST03"}
    state = client.get(f"/api/v1/plc/af-workspace/projects/{pid}").json()["data"]
    station_type = yaml.safe_load(state["files"]["stations/T01.yaml"])
    added = next(name for name, dev in station_type["devices"].items() if dev["label"] == "到位光电")
    assert station_type["devices"][added]["driver"] == "digital_sensor"
    assert [sorted(item["io"]) for item in station_type["instances"]] == [["Cyl", "Sensor", added]] * 3
    cell = yaml.safe_load(state["files"]["cell.yaml"])
    assert [cell["signals"][f"ST0{number}_{added}_In"]["station"] for number in (1, 2, 3)] == [1, 2, 3]

    # 调度节点不能直接拥有执行机构
    conversation3 = client.post(
        f"/api/v1/plc/af-workspace/projects/{pid}/conversations",
        json={"title": "调度加气缸", "scope": "station:ST00"},
    ).json()["data"]["id"]
    status, body, _applied = _apply(client, pid, conversation3, state["spec_hash"], {
        "kind": "add_device", "station": "ST00", "driver": "actuator_2pos", "label": "顶升气缸",
    })
    assert status >= 400
    assert "调度工站 ST00 不能直接拥有执行机构" in json.dumps(body, ensure_ascii=False)


def test_process_plan_from_the_model_is_checked_before_it_is_used(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        blueprint_synthesizer,
        "llm_settings",
        lambda: {"base_url": "http://mock-llm", "api_key": "mock", "model": "mock-model"},
    )
    llm_plan = {
        "project_summary": "调度节点协调两个工具位和一个换电位",
        "structure": "process",
        "process": {"name": "单元调度"},
        "stations": [
            {
                "id": "T01", "name": "工具位",
                "instances": [{"id": "ST01", "number": 1, "name": "工具位 1"}, {"id": "ST02", "number": 2, "name": "工具位 2"}],
                "devices": [
                    {"id": "ProtCyl", "driver": "actuator_2pos", "label": "保护气缸"},
                    {"id": "Sensor", "driver": "digital_sensor", "label": "在位传感器"},
                ],
                "services": [
                    {"name": "Extend", "device": "ProtCyl", "label": "打开工具位"},
                    {"name": "Retract", "device": "ProtCyl", "label": "关闭工具位"},
                    {"name": "Nope", "device": "ProtCyl"},
                ],
            },
            {"id": "ST03", "name": "换电位", "devices": [{"id": "SwapDone", "driver": "digital_sensor", "label": "换电完成"}]},
        ],
        "calls": [
            {"station": "ST01", "service": "ProtCyl_Extend"},
            {"type": "T01", "service": "ProtCyl_Retract", "each": True},
            {"station": "ST99", "service": "ProtCyl_Extend"},
            {"station": "ST02", "service": "ProtCyl_Fly"},
        ],
        "safety": {"inputs": {"EStopOk": "Bool"}, "outputs": {"PlcSafeReady": "Bool"}},
    }
    monkeypatch.setattr(
        blueprint_synthesizer, "chat_completion_raw", lambda *args, **kwargs: (json.dumps(llm_plan), {}),
    )
    res = blueprint_synthesizer.synthesize_blueprint(
        "LlmProcessCell", "调度节点协调两个工具位和一个换电位", use_llm=True, auto_bind_io=False,
    )
    assert res["analysis"]["source"] == "llm"
    assert res["fallback_used"] is None
    plan = res["analysis"]["plan"]
    assert [(st["id"], [inst["id"] for inst in st["instances"]]) for st in plan["stations"]] == [("T01", ["ST01", "ST02"]), ("T02", ["ST03"])]
    # 模型给的名称被采用，不存在的服务被丢掉，没列出的设备按模板补上服务
    assert [service["title"] for service in plan["stations"][0]["services"]] == ["打开工具位", "关闭工具位", "在位传感器等待检测"]
    # 不存在的实例和服务被丢掉，each 展开成每个实例各一次
    assert [(call["station"], call["service"]) for call in plan["calls"]] == [
        ("ST01", "ProtCyl_Extend"), ("ST01", "ProtCyl_Retract"), ("ST02", "ProtCyl_Retract"),
    ]
    assert res["compiled_summary"]["stations"] == ["ST00", "ST01", "ST02", "ST03"]
    assert res["compiled_summary"]["lint_violations"] == 0
    process_steps = yaml.safe_load(res["files"]["stations/ST00.yaml"])["steps"]
    assert [step["name"] for step in process_steps[1:4]] == [
        "请求工具位 1 打开工具位", "等待工具位 1 回执撤销", "请求工具位 1 关闭工具位",
    ]

    # 模型的规划对不上规格（没有工位）：退回确定性规划，照样能编译
    monkeypatch.setattr(
        blueprint_synthesizer, "chat_completion_raw", lambda *args, **kwargs: (json.dumps({"structure": "process", "stations": []}), {}),
    )
    fallback = blueprint_synthesizer.synthesize_blueprint(
        "LlmFallbackCell", PROCESS_PROMPT, use_llm=True, auto_bind_io=False,
    )
    assert fallback["compiled_summary"]["stations"] == ["ST00", "ST01", "ST02", "ST03", "ST04"]
    assert fallback["compiled_summary"]["lint_violations"] == 0
