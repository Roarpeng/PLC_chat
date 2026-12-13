"""Station types with instances, the process role, and components bound to the station that raises the alarm.

调度节点 + 物理工位：一份步序的工位类型展开成多个实例，每个实例是一台设备；调度节点只经端口协调。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
import yaml

from plc_engine.af.station.build import compile_workspace
from plc_engine.af.station.replay import replay_cell
from plc_engine.af.station.spec import SpecError, Workspace

REGISTRY = Path(__file__).resolve().parents[3] / "af-workspace" / "af-driver-registry.yaml"
INSTANCES = (("ST01", 1, "工具位 1"), ("ST02", 2, "工具位 2"))


def _type_steps() -> list[dict]:
    return [
        {"step": 0, "name": "空闲", "when": [{"if": "Port.Extend_Req", "goto": 10}, {"if": "Port.Retract_Req", "goto": 12}]},
        {
            "step": 10, "name": "保护气缸伸出", "do": [{"call": "Cyl.A"}], "wait": "Cyl.AtA", "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": "保护气缸", "problem": "动作超时"}}, "next": 11,
        },
        {
            "step": 11, "name": "伸出完成回执", "do": [{"set": "Port.Extend_Done", "value": True}], "wait": "NOT Port.Extend_Req",
            "then": [{"set": "Port.Extend_Done", "value": False}], "next": 0,
        },
        {
            "step": 12, "name": "保护气缸缩回", "do": [{"call": "Cyl.B"}], "wait": "Cyl.AtB", "timeout_ms": 5000,
            "on_timeout": {"alarm": {"component": "保护气缸", "problem": "动作超时"}}, "next": 13,
        },
        {
            "step": 13, "name": "缩回完成回执", "do": [{"set": "Port.Retract_Done", "value": True}], "wait": "NOT Port.Retract_Req",
            "then": [{"set": "Port.Retract_Done", "value": False}], "next": 0,
        },
        {"step": 999, "name": "故障停机与复位", "no_guard": True, "when": [{"if": "NOT Alarm.Active", "goto": 0}]},
    ]


def _process_steps() -> list[dict]:
    """The process node requests both services of every instance, in order."""
    calls = [(inst_id, number, service) for inst_id, number, _name in INSTANCES for service in ("Extend", "Retract")]
    steps: list[dict] = [{"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]}]
    for index, (inst_id, number, service) in enumerate(calls):
        base = 10 + 2 * index
        last = index == len(calls) - 1
        steps.append({
            "step": base, "name": f"请求 {inst_id} {service}", "do": [{"set": f"Port.{inst_id}_{service}_Req", "value": True}],
            "wait": f"Port.{inst_id}_{service}_Done", "timeout_ms": 7000,
            "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": number}},
            "then": [{"set": f"Port.{inst_id}_{service}_Req", "value": False}], "next": base + 1,
        })
        steps.append({
            "step": base + 1, "name": f"等待 {inst_id} 回执撤销", "wait": f"NOT Port.{inst_id}_{service}_Done",
            "next": 0 if last else base + 2,
        })
    steps.append({
        "step": 999, "name": "故障停机与复位", "no_guard": True,
        "do": [{"set": f"Port.{inst_id}_{service}_Req", "value": False} for inst_id, _n, service in calls],
        "when": [{"if": "NOT Alarm.Active", "goto": 0}],
    })
    return steps


def _files() -> dict[str, str]:
    signals: dict[str, dict] = {}
    for inst_id, number, _name in INSTANCES:
        for suffix, direction in (("AtA", "I"), ("AtB", "I"), ("CmdA", "Q"), ("CmdB", "Q")):
            entry: dict = {"dir": direction, "station": number, "component": "保护气缸", "label": f"{inst_id} {suffix}"}
            if direction == "Q":
                entry["owner_station"] = inst_id
            signals[f"{inst_id}_Cyl_{suffix}"] = entry
    links: dict[str, dict] = {}
    handshakes: dict[str, dict] = {}
    process_ports: dict[str, dict] = {}
    for inst_id, _number, _name in INSTANCES:
        for service in ("Extend", "Retract"):
            links[f"{inst_id}_{service}"] = {
                "source": f"ST00.{inst_id}_{service}_Req", "target": f"{inst_id}.{service}_Req",
                "relation": f"{inst_id}服务", "role": "request",
            }
            links[f"{inst_id}_{service}_Ack"] = {
                "source": f"{inst_id}.{service}_Done", "target": f"ST00.{inst_id}_{service}_Done",
                "relation": f"{inst_id}服务", "role": "ack",
            }
            handshakes[f"{inst_id}_{service}"] = {"relation": f"{inst_id}服务", "request": f"{inst_id}_{service}", "ack": f"{inst_id}_{service}_Ack"}
            process_ports[f"{inst_id}_{service}_Req"] = {"direction": "out", "type": "Bool"}
            process_ports[f"{inst_id}_{service}_Done"] = {"direction": "in", "type": "Bool"}
    cell = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": "TypeCell",
        "title": "工位类型测试单元",
        "stations": {0: "单元调度", 1: "工具位 1", 2: "工具位 2"},
        "components": {"工位响应": {"station": 0, "number": 1}, "保护气缸": {"station": "self", "number": 1}},
        "problems": {"动作超时": 1},
        "signals": signals,
        "host": {
            "status": {
                "Step": {"type": "Int", "value": "Step", "label": "调度节点当前步"},
                **{f"{inst_id}_Step": {"type": "Int", "value": "Step", "label": f"{name}当前步", "owner_station": inst_id} for inst_id, _n, name in INSTANCES},
            },
            "step_station": "ST00",
            "fault_rule": "any",
            "owner_station": "ST00",
        },
        "links": links,
        "handshakes": handshakes,
    }
    process = {
        "schema": "station/1", "station": "ST00", "number": 0, "name": "单元调度", "unit": "Unit1", "em_index": 0,
        "role": "process", "ports": process_ports, "steps": _process_steps(),
    }
    station_type = {
        "schema": "station/1", "station": "T01", "number": 1, "name": "工具位", "unit": "Unit1",
        "instances": [
            {
                "id": inst_id, "number": number, "name": name,
                "io": {"Cyl": {
                    "i_bAtA": f"{inst_id}_Cyl_AtA", "i_bAtB": f"{inst_id}_Cyl_AtB",
                    "o_qA": f"{inst_id}_Cyl_CmdA", "o_qB": f"{inst_id}_Cyl_CmdB",
                }},
            }
            for inst_id, number, name in INSTANCES
        ],
        "devices": {"Cyl": {"driver": "actuator_2pos", "label": "保护气缸"}},
        "ports": {
            "Extend_Req": {"direction": "in", "type": "Bool"}, "Extend_Done": {"direction": "out", "type": "Bool"},
            "Retract_Req": {"direction": "in", "type": "Bool"}, "Retract_Done": {"direction": "out", "type": "Bool"},
        },
        "steps": _type_steps(),
    }
    return {
        "af-driver-registry.yaml": REGISTRY.read_text(encoding="utf-8"),
        "cell.yaml": yaml.safe_dump(cell, allow_unicode=True, sort_keys=False),
        "stations/ST00.yaml": yaml.safe_dump(process, allow_unicode=True, sort_keys=False),
        "stations/T01.yaml": yaml.safe_dump(station_type, allow_unicode=True, sort_keys=False),
    }


def _dump(files: dict[str, str], name: str, doc: dict) -> dict[str, str]:
    return {**files, name: yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)}


def _code(files: dict[str, str]) -> str:
    with pytest.raises(SpecError) as info:
        Workspace.from_files(files)
    return str(info.value.diagnostics[0]["code"])


def test_station_type_expands_into_instances_that_share_one_file() -> None:
    ws = Workspace.from_files(_files())
    # 类型本身不是工站；每个实例是一台设备，各有工位号、名字和接线
    assert sorted(ws.stations) == ["ST00", "ST01", "ST02"]
    assert ws.station_types == {"ST01": "T01", "ST02": "T01"}
    assert ws.station_files == {
        "ST00": "stations/ST00.yaml", "ST01": "stations/T01.yaml", "ST02": "stations/T01.yaml",
    }
    first, second = ws.stations["ST01"], ws.stations["ST02"]
    assert (first.name, first.number, second.name, second.number) == ("工具位 1", 1, "工具位 2", 2)
    assert first.devices["Cyl"].io["i_bAtA"] == "ST01_Cyl_AtA"
    assert second.devices["Cyl"].io["i_bAtA"] == "ST02_Cyl_AtA"
    # 步骤和端口只有一份
    assert [step.step for step in first.steps] == [step.step for step in second.steps]
    assert first.ports["Extend_Req"].id == "ST01.Extend_Req"
    assert second.ports["Extend_Req"].id == "ST02.Extend_Req"
    assert first.instances == () and second.instances == ()
    assert ws.stations["ST00"].role == "process"


def test_only_first_instance_receives_the_initial_request() -> None:
    ws = Workspace.from_files(_files())
    result = replay_cell(ws, [{"host": {"Start": n == 0}, "dt_ms": 100} for n in range(4)])
    assert [
        tuple(scan["stations"][sid]["step"] for sid in ("ST00", "ST01", "ST02"))
        for scan in result["trace"]
    ] == [(10, 0, 0), (10, 10, 0), (10, 10, 0), (10, 10, 0)]


def test_instances_get_their_own_em_and_the_process_node_is_em0() -> None:
    files = _files()
    first = compile_workspace(Workspace.from_files(files))
    assert first == compile_workspace(Workspace.from_files(files))
    assert first["manifest"]["af"]["violations"] == []
    ob_numbers = {int(ob["number"]) for ob in first["manifest"]["obs"]}
    assert {11006, 11007, 11016, 11017, 11026, 11027}.issubset(ob_numbers)
    assert "generated/scl/33_U1Em0_ST00_Sequence.scl" in first["files"]
    assert "generated/scl/33_U1Em1_ST01_Sequence.scl" in first["files"]
    assert "generated/scl/33_U1Em2_ST02_Sequence.scl" in first["files"]
    # 每个实例的设备接自己的信号，站间信号只经 Relations
    equipment = first["files"]["generated/scl/34_U1Em2_ST02_CallEquipment.scl"]
    assert 'i_bAtA := "IoImage".In.ST02_Cyl_AtA,' in equipment
    assert 'o_qA => "IoImage".Out.ST02_Cyl_CmdA,' in equipment
    assert 'i_port_Extend_Req := "Relations".ST00_ST02_Extend_Req' in equipment
    assert "ST01_Cyl_AtA" not in equipment
    # 同一份步序生成两台设备的 Sequence，各自引用自己的 ControlNodes
    sequence = first["files"]["generated/scl/33_U1Em2_ST02_Sequence.scl"]
    assert '"U1Em2_ST02_ControlNodes".Cyl.status.AtA' in sequence
    # 源映射里每个实例都指到共用的那份文件
    source_map = json.loads(first["files"]["generated/source-map.json"])
    located = {
        (item["scl_file"].split("_")[2], item["yaml_file"])
        for item in source_map["entries"]
        if item.get("step") == 10 and item.get("field") == "wait" and item["yaml_file"] == "stations/T01.yaml"
    }
    assert located == {("ST01", "stations/T01.yaml"), ("ST02", "stations/T01.yaml")}


def test_component_bound_to_the_raising_station_reports_each_instance_number() -> None:
    compiled = compile_workspace(Workspace.from_files(_files()))
    raised = {
        (alarm["station"], alarm["component"], alarm["problem"])
        for alarm in compiled["alarms"]
        if alarm["component"] == "保护气缸" and alarm["where"] == "步骤 10 保护气缸伸出"
    }
    # 步骤只写了一次，两个实例各报自己的工位号
    assert raised == {("1", "保护气缸", "动作超时"), ("2", "保护气缸", "动作超时")}
    alarms_csv = compiled["files"]["generated/alarms.csv"]
    assert ",1,保护气缸,1,动作超时,1,步骤 10 保护气缸伸出" in alarms_csv
    assert ",2,保护气缸,1,动作超时,1,步骤 10 保护气缸伸出" in alarms_csv
    # 调度节点自己的报警报单元级（0）
    assert all(alarm["station"] == "0" for alarm in compiled["alarms"] if alarm["component"] == "工位响应")


def test_host_reports_the_step_of_the_process_node_and_of_every_instance() -> None:
    compiled = compile_workspace(Workspace.from_files(_files()))
    host = next(text for name, text in compiled["files"].items() if "DB_Host" in name and name.endswith(".scl"))
    assert "ST01_Step : Int;" in host and "ST02_Step : Int;" in host
    process = compiled["files"]["generated/scl/34_U1Em0_ST00_CallEquipment.scl"]
    assert '"DB_Host".Sts.Step := "U1Em0_ST00_Sequence_DB".o_iStep;' in process
    instance = compiled["files"]["generated/scl/34_U1Em2_ST02_CallEquipment.scl"]
    assert '"DB_Host".Sts.ST02_Step := "U1Em2_ST02_Sequence_DB".o_iStep;' in instance


def test_process_node_may_not_own_actuators() -> None:
    files = _files()
    process = yaml.safe_load(files["stations/ST00.yaml"])
    # 只绑输入，免得先撞上“输出信号的写入方”检查；门禁看的是驱动本身带不带物理输出
    process["devices"] = {"Lift": {"driver": "actuator_2pos", "label": "顶升气缸", "io": {"i_bAtA": "ST01_Cyl_AtA", "i_bAtB": "ST01_Cyl_AtB"}}}
    with pytest.raises(SpecError) as info:
        Workspace.from_files(_dump(files, "stations/ST00.yaml", process))
    assert info.value.diagnostics[0]["code"] == "process_owns_device"
    assert "调度工站不能拥有执行机构 Lift" in str(info.value)

    # 自包含的驱动（机器人作业、监控）没有物理输出，调度节点可以拥有
    process["devices"] = {"Robot": {"driver": "robot_job", "label": "机器人", "io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"}}}
    ws = Workspace.from_files(_dump(files, "stations/ST00.yaml", process))
    assert ws.stations["ST00"].devices["Robot"].driver == "robot_job"

    # 门禁只针对标了 role: process 的工站；普通工站照常拥有气缸
    process["devices"] = {"Lift": {"driver": "actuator_2pos", "label": "顶升气缸", "io": {"i_bAtA": "ST01_Cyl_AtA", "i_bAtB": "ST01_Cyl_AtB"}}}
    process.pop("role")
    Workspace.from_files(_dump(files, "stations/ST00.yaml", process))


def test_instance_declarations_are_checked() -> None:
    files = _files()
    station_type = yaml.safe_load(files["stations/T01.yaml"])

    same_as_type = copy.deepcopy(station_type)
    same_as_type["instances"][1]["id"] = "T01"
    assert _code(_dump(files, "stations/T01.yaml", same_as_type)) == "invalid_instances"

    duplicated = copy.deepcopy(station_type)
    duplicated["instances"][1]["id"] = "ST01"
    assert _code(_dump(files, "stations/T01.yaml", duplicated)) == "invalid_instances"

    unknown_device = copy.deepcopy(station_type)
    unknown_device["instances"][0]["io"]["Nope"] = {"i_bRaw": "ST01_Cyl_AtA"}
    assert _code(_dump(files, "stations/T01.yaml", unknown_device)) == "invalid_instances"

    # 实例的工位号要在 cell.yaml 的工位表里
    missing_number = copy.deepcopy(station_type)
    missing_number["instances"][1]["number"] = 7
    assert _code(_dump(files, "stations/T01.yaml", missing_number)) == "dangling_station_number"

    # 调度节点只有一个，不能声明实例
    process = yaml.safe_load(files["stations/ST00.yaml"])
    process["instances"] = [{"id": "ST09", "number": 1}]
    assert _code(_dump(files, "stations/ST00.yaml", process)) == "invalid_instances"


def test_another_station_may_not_reuse_an_instance_id() -> None:
    files = _files()
    clash = {"schema": "station/1", "station": "ST02", "number": 2, "name": "重名工站", "steps": [{"step": 0, "name": "空闲"}]}
    assert _code(_dump(files, "stations/ST02.yaml", clash)) == "duplicate_station"


def test_per_instance_device_id_and_location_flow_to_outputs_and_monitor_map() -> None:
    from plc_engine.af.station.emit import compile_workspace as emit_compile

    files = _files()
    station_type = yaml.safe_load(files["stations/T01.yaml"])
    station_type["instances"][0]["location"] = "A区1号夹具位"
    station_type["instances"][0]["devices"] = {"Cyl": {"device_id": "ST01-YV01", "location": "A区1号夹具位-左"}}
    station_type["instances"][1]["location"] = "B区2号夹具位"
    station_type["instances"][1]["devices"] = {"Cyl": {"device_id": "ST02-YV01", "location": "B区2号夹具位-右"}}
    ws = Workspace.from_files(_dump(files, "stations/T01.yaml", station_type))
    built = compile_workspace(ws)
    emitted = emit_compile(ws)

    cells = json.loads(built["files"]["generated/cells.json"])
    by_id = {d["device_id"]: d for d in cells["devices"]}
    assert by_id["ST01-YV01"]["station"] == "ST01"
    assert by_id["ST01-YV01"]["location"] == "A区1号夹具位-左"
    assert by_id["ST02-YV01"]["location"] == "B区2号夹具位-右"

    alarms = json.loads(built["files"]["generated/alarms.json"])
    assert any(a.get("device_id") == "ST01-YV01" and a.get("physical_location") == "A区1号夹具位-左" for a in alarms)
    assert any(a.get("device_id") == "ST02-YV01" and a.get("physical_location") == "B区2号夹具位-右" for a in alarms)

    mmap = emitted.monitor_map
    assert mmap["deviceIndex"]["ST01-YV01"]["station"] == "ST01"
    assert mmap["deviceIndex"]["ST01-YV01"]["location"] == "A区1号夹具位-左"
    assert mmap["deviceIndex"]["ST02-YV01"]["driver"] == "actuator_2pos"
    call_eq_st01 = next(v for k, v in built["files"].items() if k.endswith("_ST01_CallEquipment.scl"))
    assert "[ST01-YV01 @ A区1号夹具位-左]" in call_eq_st01


def test_device_id_uniqueness_format_and_process_boundaries() -> None:
    files = _files()
    station_type = yaml.safe_load(files["stations/T01.yaml"])
    bad_id = copy.deepcopy(station_type)
    bad_id["instances"][0]["devices"] = {"Cyl": {"device_id": "bad id with spaces"}}
    assert _code(_dump(files, "stations/T01.yaml", bad_id)) == "invalid_device_id"

    dup_id = copy.deepcopy(station_type)
    dup_id["instances"][0]["devices"] = {"Cyl": {"device_id": "SHARED-YV01"}}
    dup_id["instances"][1]["devices"] = {"Cyl": {"device_id": "shared-yv01"}}
    assert _code(_dump(files, "stations/T01.yaml", dup_id)) == "duplicate_device_id"

    cell = yaml.safe_load(files["cell.yaml"])
    cell["signals"]["ST00_Sens"] = {"dir": "I", "station": 0, "component": "工位响应", "label": "违规物理输入"}
    files_with_s0 = _dump(files, "cell.yaml", cell)
    process = yaml.safe_load(files_with_s0["stations/ST00.yaml"])
    sensor_proc = copy.deepcopy(process)
    sensor_proc["devices"] = {"Sensor": {"driver": "digital_sensor", "label": "传感器", "io": {"i_bRaw": "ST00_Sens"}}}
    assert _code(_dump(files_with_s0, "stations/ST00.yaml", sensor_proc)) == "process_owns_device"

    tool_proc = copy.deepcopy(process)
    tool_proc["tool"] = {"signal": "ST01_Cyl_CmdA"}
    assert _code(_dump(files, "stations/ST00.yaml", tool_proc)) == "process_owns_device"


def test_lint_catches_af17_and_af18() -> None:
    from plc_engine.af.station import lint
    from plc_engine.af.station.emit import compile_workspace as emit_compile

    files = _files()
    res = emit_compile(Workspace.from_files(files))
    scl = {k: v for k, v in res.files.items() if k.endswith(".scl") or k.endswith(".xml")}
    units_dup = copy.deepcopy(res.units)
    # AF-17: 注入一条调度工站写物理输出和实例化底层气缸块的违规代码
    bad_scl = dict(scl)
    proc_unit = next(u for u in units_dup if u.get("role") == "process")
    eq_file = proc_unit["call_equipment_file"]
    bad_scl[eq_file] = bad_scl[eq_file].replace(
        "END_FUNCTION_BLOCK",
        '"IoImage".Out.Fake := TRUE;\n#instBad := "FB_AF_Actuator2Pos"(\nEND_FUNCTION_BLOCK',
    )
    units_dup[1]["devices"] = [{"device": "Cyl", "instances": [{"device_id": "DUP-01"}]}]
    units_dup[2]["devices"] = [{"device": "Cyl", "instances": [{"device_id": "dup-01"}]}]
    findings = lint.lint(bad_scl, res.blocks, units_dup, res.obs, drivers=["actuator_2pos"])
    rules = {f["rule"] for f in findings}
    assert "AF-17" in rules
    assert "AF-18" in rules
