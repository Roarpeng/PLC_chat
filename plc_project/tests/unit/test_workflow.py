"""Independent routing, feedback and IO cases. No generated customer files or model credentials."""

import copy
import json

import pytest

from gateway.app.services.plc import blueprint_intake as intake
from gateway.app.services.plc import blueprint_projects as projects
from gateway.app.services.plc import blueprint_synthesizer as synth
from gateway.app.services.plc import workflow
from plc_engine.af.station.replay import replay_cell
from plc_engine.af.station.spec import SpecError, Workspace


def fixture(count=3):
    facts = {"io_entries": []}
    stations = []
    for idx in range(count):
        area = chr(75 + idx)
        tags = []
        for j, (name, direction) in enumerate(
            [("ExtPos", "I"), ("RetPos", "I"), ("ExtEvt", "Q"), ("RetEvt", "Q")]
        ):
            symbol = f"{area}Station_{name}"
            tags.append(symbol)
            facts["io_entries"].append(
                {
                    "name": symbol,
                    "logical_address": f"%{direction}{idx + 21}.{j}",
                    "source_file": "new.csv",
                    "id": symbol,
                    "dir": direction,
                    "data_type": "Bool",
                    "comment": area + "位",
                }
            )
        stations.append(
            {
                "name": area + "位",
                "id": f"Bay{idx + 5}",
                "number": idx + 5,
                "key": 12 + idx,
                "io": {"Latch": tags},
            }
        )
    group = {
        "id": "Buffer",
        "name": "缓存位",
        "instances": stations,
        "devices": [{"id": "Latch", "label": "锁止缸", "driver": "actuator_2pos"}],
    }
    seq = [
        {"group": "Buffer", "devices": ["Latch"], "label": action, "action": action}
        for action in ["extend", "retract"]
    ]
    return {
        "structure": "process",
        "safety": {"fault_reaction": "stop"},
        "stations": [group],
        "workflow": {"selector": "JobNo", "groups": [group], "operations": seq},
    }, facts


def preview(spec, facts):
    return intake._build_preview_analysis(
        spec, "按作业号选择缓存位", facts, "缓存设备", synth.default_registry_text()
    )


def generate(spec, facts):
    plan = preview(spec, facts)["plan"]
    return synth.synthesize_blueprint(
        "缓存设备", "按作业号选择缓存位", facts=facts, plan_override=plan, use_llm=False
    )


@pytest.mark.parametrize("count", [1, 3, 5])
def test_routing_is_by_key_not_index_or_station_name(count):
    spec, facts = fixture(count)
    facts["io_entries"].reverse()
    first = generate(spec, facts)
    assert not first["fallback_used"] and not first["repair_rounds"]
    assert first["files"] == generate(spec, facts)["files"]
    assert len(first["auto_bound_io"]) == count * 4
    ws = Workspace.from_files(first["files"])
    for idx in range(count):
        sid = f"Bay{idx + 5}"
        trace = replay_cell(
            ws,
            [
                {
                    "host": {"Start": i == 0, "JobNo": idx + 12, "TaskNo": 6},
                    "status": {sid: {"Latch.AtA": i < 10, "Latch.AtB": i >= 10}},
                }
                for i in range(35)
            ],
        )
        assert trace["trace"][-1]["host"]["status"]["Finished"]
        assert not trace["handshake_violations"]
        for scan in trace["trace"]:
            for name, state in scan["stations"].items():
                if name.startswith("Bay") and name != sid:
                    assert state["step"] == 0
        assert [
            a["call"] for s in trace["trace"] for a in s["stations"][sid]["actions"] if "call" in a
        ] == ["Latch.A", "Latch.B"]
    invalid_scans = [{"host": {"JobNo": 999, "Start": i == 0}} for i in range(9)]
    # The offline interpreter cannot simulate the Unit stop sequence.
    with pytest.raises(ValueError, match="数据非法.*stop"):
        replay_cell(ws, invalid_scans)
    spec["safety"]["fault_reaction"] = "abort"
    abort_ws = Workspace.from_files(generate(spec, facts)["files"])
    invalid = replay_cell(abort_ws, invalid_scans)
    assert any(scan["stations"]["ST00"]["step"] == 999 for scan in invalid["trace"])
    assert all(not scan["host"]["status"]["Finished"] for scan in invalid["trace"])
    assert all(
        st["step"] == 0
        for scan in invalid["trace"]
        for k, st in scan["stations"].items()
        if k.startswith("Bay")
    )


def test_changed_order_changes_executable_steps_and_fingerprint():
    spec, facts = fixture()
    base = Workspace.from_files(generate(spec, facts)["files"])
    spec["workflow"]["operations"].reverse()
    other = Workspace.from_files(generate(spec, facts)["files"])
    assert other.spec_hash() != base.spec_hash()
    assert other.stations["Bay5"].steps[1].do[0].call == "Latch.B"
    assert base.stations["Bay5"].steps[1].do[0].call == "Latch.A"


def test_requirement_is_attached_to_each_expanded_step_and_must_exist_in_input():
    spec, facts = fixture()
    first = spec["workflow"]["operations"][0]
    first["source_quote"] = "按作业号"
    ws = Workspace.from_files(generate(spec, facts)["files"])
    for station in ("Bay5", "Bay6", "Bay7"):
        assert ws.stations[station].steps[1].requirement == "按作业号"
    first["source_quote"] = "不存在的原句"
    with pytest.raises(SpecError, match="原句"):
        generate(spec, facts)


@pytest.mark.parametrize(
    "problem",
    [
        "wrong_direction",
        "wrong_area",
        "wrong_motion",
        "duplicate",
        "missing",
        "key",
        "unreferenced",
        "lost_action",
        "unsourced",
    ],
)
def test_conflicts_block_before_generation(problem):
    spec, facts = fixture()
    group = spec["stations"][0]
    if problem == "wrong_direction":
        facts["io_entries"][2]["dir"] = "I"
    if problem == "wrong_area":
        facts["io_entries"][0]["comment"] = "M位"
    if problem == "wrong_motion":
        pins = group["instances"][0]["io"]["Latch"]
        pins[2:] = reversed(pins[2:])
    if problem == "duplicate":
        facts["io_entries"].append(copy.copy(facts["io_entries"][0]))
    if problem == "missing":
        group["instances"][0]["io"]["Latch"].pop()
    if problem == "key":
        group["instances"][0]["key"] = 13
    if problem == "unreferenced":
        group["devices"].append({"id": "Temperature", "label": "温度", "driver": "analog_in"})
    if problem == "lost_action":
        spec["workflow"]["operations"][0]["devices"] = ["Missing"]
    if problem == "unsourced":
        group["instances"][0]["io"]["Latch"][1] = "Imaginary"
    with pytest.raises(SpecError):
        preview(spec, facts)


def test_does_not_convert_failed_routed_plan_to_a_default_line(monkeypatch):
    spec, facts = fixture()
    plan = preview(spec, facts)["plan"]
    monkeypatch.setattr(
        synth, "_verify_blueprint_files", lambda *_: (_ for _ in ()).throw(ValueError("bad route"))
    )
    with pytest.raises(SpecError, match="未替换"):
        synth.synthesize_blueprint(
            "缓存设备", "按作业号选择缓存位", facts=facts, plan_override=plan, use_llm=False
        )


def test_ready_is_checked_even_when_model_says_yes(tmp_path, monkeypatch):
    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    monkeypatch.setattr(intake, "llm_settings", lambda: {"model": "mock"})
    spec, _ = fixture()
    for inst in spec["stations"][0]["instances"]:
        inst["io"] = {}

    def model(*args, **kw):
        return json.dumps({"spec_patch": spec, "ready_to_generate": True}), {}

    monkeypatch.setattr(intake, "chat_completion_raw", model)
    pid = projects.create_project("未决工艺")["project_id"]
    res = projects.intake_turn(pid, "按作业号选位，要求双路在位检测，均为一才算在位")
    assert not res["session"]["ready_to_generate"]
    assert not res["preview_analysis"]
    with pytest.raises(SpecError):
        projects.generate_blueprint(pid, "", use_llm=False)
    assert not projects.read_project(pid)["spec_hash"]


def test_robot_must_have_matching_ack_and_measurements():
    spec, facts = fixture()
    robot = {
        "id": "Arm",
        "name": "装卸设备",
        "instances": [{"id": "West", "number": 70, "name": "机器人"}],
        "devices": [{"id": "Picker", "label": "搬运", "driver": "robot_job"}],
    }
    spec["workflow"]["groups"].append(robot)
    spec["workflow"]["operations"].append(
        {"group": "Arm", "devices": ["Picker"], "label": "取件", "action": "pick"}
    )
    with pytest.raises(SpecError, match="确认"):
        preview(spec, facts)
    with pytest.raises(SpecError, match="采集"):
        workflow.check_coverage(spec, "同步采集温度、流量")


def test_missing_station_affiliation_cannot_bind_a_lookalike_valve():
    spec, facts = fixture()
    facts["io_entries"][2].update(name="Pusher_ExtEvt", comment="推料电磁阀")
    spec["stations"][0]["instances"][0]["io"]["Latch"][2] = "Pusher_ExtEvt"
    with pytest.raises(SpecError, match="无法从点表确认"):
        preview(spec, facts)


def test_interview_contract_uses_late_rows_and_rejects_stale_regeneration(tmp_path, monkeypatch):
    from gateway.app.services.plc import blueprint_docs

    monkeypatch.setenv("PLC_WORK_DIR", str(tmp_path))
    monkeypatch.setattr(intake, "llm_settings", lambda: {"model": "mock"})
    spec, facts = fixture()
    facts["io_entries"][:0] = [
        {
            "id": f"item_{i}",
            "name": f"Item_{i}",
            "logical_address": f"%I{100 + i}.0",
            "dir": "I",
            "data_type": "Bool",
            "comment": "",
        }
        for i in range(120)
    ]
    monkeypatch.setattr(blueprint_docs, "get_facts", lambda pid: facts)

    def model(messages, *args, **kw):
        assert len(json.loads(messages[1]["content"])["parsed_io_sample"]) == 132
        return json.dumps({"spec_patch": spec, "ready_to_generate": True}), {}

    monkeypatch.setattr(intake, "chat_completion_raw", model)
    pid = projects.create_project("上料缓存")["project_id"]
    response = projects.intake_turn(pid, "按作业号选择仓位")
    assert response["status"] == "ready"
    assert len(response["preview_analysis"]["matched_io_preview"]) == 12
    plan = response["preview_analysis"]["plan"]
    with pytest.raises(SpecError, match="预览"):
        projects.generate_blueprint(pid, "", plan_override={**plan, "routes": []}, use_llm=False)
    result = projects.generate_blueprint(pid, "", use_llm=False)
    assert result["fallback_used"] is None and len(result["auto_bound_io"]) == 12
    assert len(projects.versions(pid)) == 1
    facts["io_entries"][-1]["logical_address"] = "%Q115.6"
    with pytest.raises(SpecError, match="点表"):
        projects.generate_blueprint(pid, "", use_llm=False)
    assert projects.read_project(pid)["spec_hash"] == result["spec_hash"]


def test_pure_null_io_placeholders_and_valve_1sol_lock_ack_compile_cleanly():
    from plc_engine.af.station.emit import compile_workspace

    groups = [
        {
            "id": "tool_dock",
            "name": "工具休息工位",
            "devices": [
                {"id": "ToolPresent", "label": "工具在位检测", "driver": "digital_sensor"},
                {"id": "ToolId", "label": "工具ID识别", "driver": "tool_id_pins"},
            ],
            "instances": [
                {"id": "ST01", "name": "工具休息工位1", "number": 1, "key": 1, "io": {"ToolPresent": [None], "ToolId": [None, None, None]}},
                {"id": "ST02", "name": "工具休息工位2", "number": 2, "key": 2, "io": {"ToolPresent": [None], "ToolId": [None, None, None]}},
            ],
        },
        {
            "id": "robot",
            "name": "机器人",
            "devices": [
                {"id": "Robot", "label": "KUKA机器人", "driver": "robot_job"},
                {"id": "ClampValve", "label": "快换夹紧/松开阀", "driver": "valve_1sol"},
            ],
            "instances": [
                {"id": "ST03", "name": "机器人单元", "number": 3, "key": None, "io": {"Robot": [None], "ClampValve": [None, None]}},
            ],
        },
        {
            "id": "job_device",
            "name": "作业设备",
            "devices": [{"id": "JobDevice", "label": "工具侧作业设备", "driver": "process_device"}],
            "instances": [{"id": "ST04", "name": "作业设备单元", "number": 4, "key": None, "io": {"JobDevice": [None]}}],
        },
    ]
    ops = [
        {"group": "tool_dock", "action": "all_on", "devices": ["ToolPresent"], "label": "等待工具在位"},
        {"group": "tool_dock", "action": "identify", "devices": ["ToolId"], "label": "识别工具编号"},
        {"group": "robot", "action": "pick", "devices": ["Robot"], "label": "取工具"},
        {"group": "robot", "action": "lock_ack", "devices": ["Robot", "ClampValve"], "label": "夹紧工具并回执"},
        {
            "group": "job_device",
            "action": "invoke",
            "devices": ["JobDevice"],
            "command": "Start",
            "arguments": {"job": 1},
            "requires": {"Ready": True},
            "feedback": {"Done": True},
            "timeout_ms": 10000,
            "label": "启动作业设备",
        },
        {"group": "robot", "action": "run", "devices": ["Robot"], "label": "执行作业"},
        {"group": "robot", "action": "place", "devices": ["Robot"], "label": "放回工具"},
        {"group": "robot", "action": "release_ack", "devices": ["Robot", "ClampValve"], "label": "松开工具并回执"},
    ]
    spec = {
        "structure": "process",
        "safety": {"fault_reaction": "abort"},
        "stations": groups,
        "workflow": {"selector": "JobNo", "groups": groups, "operations": ops},
    }
    res = synth.synthesize_blueprint(
        "ToolCell",
        "按作业号取工具并作业",
        facts={"io_entries": []},
        plan_override=preview(spec, {"io_entries": []})["plan"],
        use_llm=False,
    )
    ws = Workspace.from_files(res["files"])
    comp = compile_workspace(ws)
    assert len(comp.blocks) > 0


def test_invoke_accepts_host_job_ref_and_rejects_arbitrary_strings() -> None:
    from plc_engine.af.station.emit import compile_workspace

    groups = [
        {
            "id": "job_device",
            "name": "作业设备",
            "devices": [{"id": "JobDevice", "label": "工具侧作业设备", "driver": "process_device"}],
            "instances": [{"id": "ST01", "name": "作业设备单元", "number": 1, "key": None, "io": {"JobDevice": [None]}}],
        }
    ]
    for job_arg in ("JobNo", "Host.JobNo"):
        spec = {
            "structure": "process",
            "safety": {"fault_reaction": "abort"},
            "stations": groups,
            "workflow": {
                "selector": "none",
                "groups": groups,
                "operations": [
                    {
                        "group": "job_device",
                        "action": "invoke",
                        "devices": ["JobDevice"],
                        "command": "Start",
                        "arguments": {"job": job_arg},
                        "requires": {"Ready": True},
                        "feedback": {"Done": True},
                        "timeout_ms": 10000,
                        "label": "启动作业设备",
                    }
                ],
            },
        }
        res = synth.synthesize_blueprint(
            "HostJobRef",
            "启动作业设备执行上位机下发作业号",
            facts={"io_entries": []},
            plan_override=preview(spec, {"io_entries": []})["plan"],
            use_llm=False,
        )
        assert "Host.JobNo" in res["files"]["stations/T01.yaml"]
        assert "ActiveJobNo" in res["files"]["stations/ST00.yaml"]
        ws = Workspace.from_files(res["files"])
        comp = compile_workspace(ws)
        assert len(comp.blocks) > 0

    bad_spec = {
        "structure": "process",
        "safety": {"fault_reaction": "abort"},
        "stations": groups,
        "workflow": {
            "selector": "none",
            "groups": groups,
            "operations": [
                {
                    "group": "job_device",
                    "action": "invoke",
                    "devices": ["JobDevice"],
                    "command": "Start",
                    "arguments": {"job": "not_a_host_var"},
                    "requires": {"Ready": True},
                    "feedback": {"Done": True},
                    "timeout_ms": 10000,
                    "label": "启动作业设备",
                }
            ],
        },
    }
    with pytest.raises(SpecError):
        preview(bad_spec, {"io_entries": []})

