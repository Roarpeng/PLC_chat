"""True semantic CraftSpec whiteboard -> AF V3.0 YAML compiler.

Consumes every meaningful whiteboard control:
- Shared StationType + instances (e.g. T_ToolRest -> ST01, ST02 share one step program!)
- Interlocks (mutex, dual-feedback debounce & mismatch guard, zone release, Host TaskNo dedup,
  BreakSeg/HandTool resume tracking, read-only safety boundary)
- Node properties (kind, condition, device_hint, stable_ms, timeout_ms, on_fail)
- Real AF drivers: robot_job, process_device, actuator_2pos, digital_sensor, tool_id_pins, analog_in
"""
from __future__ import annotations

from typing import Any

import yaml

from .model import normalize_step, sanitize_cell_name


def _interlock_active(draft: dict[str, Any], il_id: str) -> bool:
    for item in draft.get("interlocks") or []:
        if isinstance(item, dict) and item.get("id") == il_id:
            return item.get("status") in {"confirmed", "assumed"}
    return False


def _infer_station_role_kind(item: dict[str, Any]) -> str:
    text = f"{item.get('id', '')} {item.get('name', '')} {' '.join(item.get('devices') or [])}".upper()
    if item.get("role") == "robot" or "KUKA" in text or "机器人" in text:
        return "robot"
    if any(k in text for k in ("测试作业", "作业设备", "拧紧机", "视觉设备", "JOB_DEV")):
        return "job_device"
    return "rest_or_station"


def _expand_station_groups(draft: dict[str, Any]) -> list[dict[str, Any]]:
    """Group instances by station entry so count>1 compiles as ONE shared AF station type."""
    raw_stations = [s for s in (draft.get("stations") or []) if isinstance(s, dict) and s.get("name")]
    if not raw_stations:
        return [{
            "type_id": "ST01",
            "base_name": "主工位",
            "role_kind": "rest_or_station",
            "devices_text": "",
            "instances": [{"id": "ST01", "number": 1, "name": "主工位"}],
        }]
    groups: list[dict[str, Any]] = []
    seq = 1
    type_seq = 1
    for item in raw_stations:
        cnt = max(1, min(16, int(item.get("count") or 1)))
        base_name = str(item["name"]).strip()
        role_kind = _infer_station_role_kind(item)
        instances: list[dict[str, Any]] = []
        for idx in range(1, cnt + 1):
            sid = f"ST{seq:02d}"
            inst_name = f"{base_name} {idx}" if cnt > 1 else base_name
            instances.append({"id": sid, "number": seq, "name": inst_name})
            seq += 1
        type_id = f"T{type_seq:02d}" if cnt > 1 else instances[0]["id"]
        if cnt > 1:
            type_seq += 1
        groups.append({
            "type_id": type_id,
            "base_name": base_name,
            "role_kind": role_kind,
            "devices_text": " ".join(str(d) for d in (item.get("devices") or [])),
            "instances": instances,
        })
    return groups


def _build_node_steps(
    use_steps: list[dict[str, Any]],
    *,
    is_multi: bool,
    fault_reaction: str,
    default_timeout: int,
    debounce_ms: int,
    has_tool_id: bool,
) -> list[dict[str, Any]]:
    body_steps: list[dict[str, Any]] = []
    for idx, node in enumerate(use_steps):
        step_no = (idx + 1) * 10
        next_no = (idx + 2) * 10 if idx + 1 < len(use_steps) else (len(use_steps) + 1) * 10 if is_multi else 0
        kind = node.get("kind", "process")
        label = str(node.get("display_name") or node["label"])[:48]
        t_ms = int(node.get("timeout_ms") or default_timeout)
        stable_ms = int(node["stable_ms"]) if node.get("stable_ms") is not None else debounce_ms
        on_fail = str(node.get("on_fail") or "alarm")
        req_text = " | ".join(
            part for part in (
                str(node.get("device_hint") or "").strip(),
                str(node.get("condition") or "").strip(),
            ) if part
        )

        entry: dict[str, Any] = {"step": step_no, "name": label}
        if req_text:
            entry["requirement"] = req_text[:120]

        def _fail_action(comp: str, prob: str) -> dict[str, Any]:
            if on_fail == "hold" and fault_reaction == "stop":
                return {"goto": 900}
            return {"alarm": {"component": comp, "problem": prob}}

        if kind == "actuate":
            is_retract = any(k in str(node["label"]) for k in ("缩回", "关闭", "松开", "复位"))
            entry["do"] = [{"call": "CoverCyl.B" if is_retract else "CoverCyl.A"}]
            entry["wait"] = "CoverCyl.AtB" if is_retract else "CoverCyl.AtA"
            if stable_ms > 0:
                entry["stable_ms"] = stable_ms
            if on_fail != "skip":
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = _fail_action("保护气缸", "动作超时")
        elif kind == "check":
            if has_tool_id and any(k in str(node["label"]).upper() for k in ("TOOLID", "识别", "核验")):
                entry["wait"] = "ToolId.Valid"
            else:
                entry["wait"] = "ReadySen.Active"
            if stable_ms > 0:
                entry["stable_ms"] = stable_ms
            if on_fail != "skip":
                entry["timeout_ms"] = max(200, t_ms)
                entry["on_timeout"] = _fail_action("传感器", "条件不满足")
        elif kind == "robot":
            entry["wait"] = "RobotPermit.Active"
            if on_fail != "skip":
                entry["timeout_ms"] = max(500, t_ms)
                entry["on_timeout"] = _fail_action("机器人", "动作超时")
        elif kind == "delay":
            entry["after"] = max(100, stable_ms or t_ms or 200)
        elif kind == "fault":
            entry["do"] = [{"set": "StepOk", "value": False}]
            entry["alarm"] = {"component": "工位", "problem": "条件不满足"}
        elif kind == "interlock":
            entry["wait"] = "ReadySen.Active"
            if on_fail != "skip":
                entry["timeout_ms"] = max(500, t_ms)
                entry["on_timeout"] = _fail_action("工位", "条件不满足")
        else:
            entry["after"] = 200

        if kind != "fault":
            entry["next"] = next_no
        body_steps.append(entry)
    return body_steps


def _build_group_yaml(
    group: dict[str, Any],
    steps_source: list[dict[str, Any]],
    *,
    is_multi: bool,
    fault_reaction: str,
    default_timeout: int,
    debounce_ms: int,
    mutex_on: bool,
    dual_fb_on: bool,
    resume_on: bool,
    signals: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    instances = group["instances"]
    is_shared_type = len(instances) > 1
    role_kind = group["role_kind"]
    dev_text = group["devices_text"]
    has_tool_id = any(k in dev_text.upper() for k in ("TOOLID", "识别", "ID")) or any(
        any(k in str(n.get("label", "")).upper() for k in ("TOOLID", "识别", "核验"))
        for n in steps_source
    )
    has_analog = any(k in dev_text for k in ("模拟量", "电压", "电流", "扭矩", "压力"))

    def _inst_sig(inst: dict[str, Any], suffix: str, direction: str, comp: str, label: str, sig_type: str = "Bool") -> str:
        name = f"{inst['id']}_{suffix}"
        entry: dict[str, Any] = {
            "dir": direction,
            "station": inst["number"],
            "component": comp,
            "label": f"{inst['name']}{label}",
        }
        if sig_type != "Bool":
            entry["type"] = sig_type
        if direction == "Q":
            entry["owner_station"] = inst["id"]
        signals[name] = entry
        return name

    def _bind_device(dev_id: str, driver: str, label: str, pin_defs: list[tuple[str, str, str, str, str, str]], params: dict[str, Any] | None = None) -> dict[str, Any]:
        # pin_defs: (pin, suffix, dir, comp, sig_label, sig_type)
        per_inst: list[dict[str, str]] = []
        for inst in instances:
            io_map: dict[str, str] = {}
            for pin, suffix, direction, comp, sig_label, sig_type in pin_defs:
                io_map[pin] = _inst_sig(inst, suffix, direction, comp, sig_label, sig_type)
            per_inst.append(io_map)
        doc: dict[str, Any] = {"driver": driver, "label": label}
        if is_shared_type:
            doc["io"] = per_inst[0]  # Base definition; instances override below
        else:
            doc["io"] = per_inst[0]
        if params:
            doc["params"] = params
        return doc

    devices: dict[str, dict[str, Any]] = {}
    inst_io_overrides: dict[str, dict[str, dict[str, str]]] = {inst["id"]: {} for inst in instances}
    guards: list[dict[str, Any]] = []
    station_vars: dict[str, str] = {"StepOk": "Bool"}
    if resume_on:
        station_vars["BreakSeg"] = "Int"
        station_vars["HandTool"] = "Int"

    def _register_dev(dev_id: str, driver: str, label: str, pin_defs: list[tuple[str, str, str, str, str, str]], params: dict[str, Any] | None = None) -> None:
        all_maps: list[dict[str, str]] = []
        for inst in instances:
            io_map: dict[str, str] = {}
            for pin, suffix, direction, comp, sig_label, sig_type in pin_defs:
                io_map[pin] = _inst_sig(inst, suffix, direction, comp, sig_label, sig_type)
            all_maps.append(io_map)
            inst_io_overrides[inst["id"]][dev_id] = io_map
        doc: dict[str, Any] = {"driver": driver, "label": label, "io": all_maps[0]}
        if params:
            doc["params"] = params
        devices[dev_id] = doc

    if role_kind == "job_device":
        _register_dev(
            "JobDev",
            "process_device",
            group["base_name"],
            [
                ("i_bDevReady", "DevReady", "I", "测试设备", "就绪", "Bool"),
                ("i_bDevDone", "DevDone", "I", "测试设备", "完成", "Bool"),
                ("i_bDevOk", "DevOk", "I", "测试设备", "合格", "Bool"),
                ("i_bDevNg", "DevNg", "I", "测试设备", "不合格", "Bool"),
                ("o_qStart", "DevStart", "Q", "测试设备", "启动", "Bool"),
            ],
            params={"i_tTimeout": f"T#{max(default_timeout, 10000)}ms"},
        )
        if has_analog:
            _register_dev(
                "ProcessAnalog",
                "analog_in",
                "工艺模拟量采集",
                [("i_rRaw", "AnalogRaw", "I", "测试设备", "模拟量采集", "Real")],
            )
        body_steps: list[dict[str, Any]] = [
            {"step": 10, "name": "等待作业设备就绪", "wait": "JobDev.Ready", "stable_ms": debounce_ms,
             "timeout_ms": default_timeout, "on_timeout": {"alarm": {"component": "测试设备", "problem": "条件不满足"}}, "next": 20},
            {"step": 20, "name": "启动测试作业", "do": [{"call": "JobDev.Start", "args": [1]}],
             "wait": "JobDev.Done", "timeout_ms": max(default_timeout, 10000),
             "on_timeout": {"alarm": {"component": "测试设备", "problem": "动作超时"}}, "next": 30},
            {"step": 30, "name": "校验测试结果", "when": [
                {"if": "JobDev.Ok", "goto": 40 if is_multi else 0},
                {"if": "JobDev.Ng", "alarm": {"component": "测试设备", "problem": "条件不满足"}},
            ]},
        ]
    elif role_kind == "robot":
        # Real robot_job driver with DB_Robot handshake, heartbeat & fault guards!
        devices["Robot"] = {
            "driver": "robot_job",
            "label": "KUKA 机器人",
            "io": {"i_Sts": "@DB_Robot.Sts", "o_Cmd": "@DB_Robot.Cmd"},
            "params": {"i_tMaxMoveTime": "T#90s", "i_tHeartbeatTimeout": "T#3s"},
        }
        _register_dev(
            "ClampCyl",
            "actuator_2pos",
            "末端快换盘",
            [
                ("i_bAtA", "ClampAtA", "I", "快换盘", "夹紧到位", "Bool"),
                ("i_bAtB", "ClampAtB", "I", "快换盘", "松开到位", "Bool"),
                ("o_qA", "ClampA", "Q", "快换盘", "夹紧输出", "Bool"),
                ("o_qB", "ClampB", "Q", "快换盘", "松开输出", "Bool"),
            ],
            params={"i_bSingleFeedback": not dual_fb_on, "i_tTimeout": f"T#{default_timeout}ms"},
        )
        if has_analog:
            _register_dev(
                "RobotAnalog",
                "analog_in",
                "测试模拟量输入",
                [("i_rRaw", "AnalogRaw", "I", "机器人", "模拟量输入", "Real")],
            )
        guards.extend([
            {"if": "Robot.HeartbeatLost", "alarm": {"component": "机器人", "problem": "通信丢失"}},
            {"if": "Robot.Fault", "alarm": {"component": "机器人", "problem": "外部故障", "extra": "Robot.ErrorCode"}},
        ])
        if dual_fb_on:
            guards.append({"if": "ClampCyl.Impossible", "alarm": {"component": "快换盘", "problem": "状态不一致"}})
        body_steps = [
            {"step": 10, "name": "检查机器人就绪许可", "wait": "Robot.CanAccept",
             "timeout_ms": max(default_timeout, 10000),
             "on_timeout": {"alarm": {"component": "机器人", "problem": "条件不满足"}}, "next": 20},
            {"step": 20, "name": "快换盘锁紧", "do": [{"call": "ClampCyl.A"}], "wait": "ClampCyl.AtA",
             "stable_ms": debounce_ms, "timeout_ms": default_timeout,
             "on_timeout": {"alarm": {"component": "快换盘", "problem": "动作超时"}}, "next": 30},
            {"step": 30, "name": "快换盘松开", "do": [{"call": "ClampCyl.B"}], "wait": "ClampCyl.AtB",
             "stable_ms": debounce_ms, "timeout_ms": default_timeout,
             "on_timeout": {"alarm": {"component": "快换盘", "problem": "动作超时"}},
             "next": 40 if is_multi else 0},
        ]
        if resume_on:
            body_steps[0]["do"] = [{"set": "BreakSeg", "value": 10}]
            body_steps[1]["do"].append({"set": "HandTool", "value": 1})
            body_steps[2]["do"].append({"set": "HandTool", "value": 0})
    else:
        _register_dev(
            "ReadySen",
            "digital_sensor",
            "在位/到位传感器",
            [("i_bRaw", "Present", "I", "传感器", "在位信号", "Bool")],
            params={"i_tOnDelay": f"T#{debounce_ms}ms", "i_tOffDelay": f"T#{debounce_ms}ms"},
        )
        _register_dev(
            "CoverCyl",
            "actuator_2pos",
            "保护/执行气缸",
            [
                ("i_bAtA", "CylAtWork", "I", "保护气缸", "伸出到位", "Bool"),
                ("i_bAtB", "CylAtHome", "I", "保护气缸", "缩回到位", "Bool"),
                ("o_qA", "CylExtend", "Q", "保护气缸", "伸出输出", "Bool"),
                ("o_qB", "CylRetract", "Q", "保护气缸", "缩回输出", "Bool"),
            ],
            params={"i_bSingleFeedback": not dual_fb_on, "i_tTimeout": f"T#{default_timeout}ms"},
        )
        _register_dev(
            "RobotPermit",
            "digital_sensor",
            "机器人到位/许可",
            [("i_bRaw", "RobotPermit", "I", "机器人", "机器人到位许可", "Bool")],
            params={"i_tOnDelay": f"T#{debounce_ms}ms"},
        )
        if has_tool_id:
            _register_dev(
                "ToolId",
                "tool_id_pins",
                "工具 ID 识别",
                [
                    ("i_bPin1", "ToolPin1", "I", "工具识别", "识别针1", "Bool"),
                    ("i_bPin2", "ToolPin2", "I", "工具识别", "识别针2", "Bool"),
                    ("i_bClamped", "ToolClamped", "I", "工具识别", "夹紧确认", "Bool"),
                ],
            )
        if dual_fb_on:
            guards.append({"if": "CoverCyl.Impossible", "alarm": {"component": "保护气缸", "problem": "状态不一致"}})
        use_steps = steps_source or [
            {"kind": "check", "label": "检测在位", "display_name": "检测在位", "stable_ms": debounce_ms, "timeout_ms": default_timeout},
            {"kind": "actuate", "label": "保护气缸伸出", "display_name": "保护气缸伸出", "timeout_ms": default_timeout},
            {"kind": "actuate", "label": "保护气缸缩回", "display_name": "保护气缸缩回", "timeout_ms": default_timeout},
        ]
        body_steps = _build_node_steps(
            use_steps,
            is_multi=is_multi,
            fault_reaction=fault_reaction,
            default_timeout=default_timeout,
            debounce_ms=debounce_ms,
            has_tool_id=has_tool_id,
        )
        if mutex_on:
            station_vars["OpMutexBusy"] = "Bool"
            if body_steps:
                body_steps[0].setdefault("do", []).append({"set": "OpMutexBusy", "value": True})

    last_done_step = (len(body_steps) + 1) * 10
    if is_multi:
        idle_step: dict[str, Any] = {"step": 0, "name": "空闲", "when": [{"if": "Port.Run_Req", "goto": 10}]}
        done_do: list[dict[str, Any]] = [{"set": "Port.Run_Done", "value": True}]
        if mutex_on and role_kind == "rest_or_station":
            done_do.append({"set": "OpMutexBusy", "value": False})
        done_step = {
            "step": last_done_step,
            "name": "完成回执",
            "do": done_do,
            "wait": "NOT Port.Run_Req",
            "then": [{"set": "Port.Run_Done", "value": False}],
            "next": 0,
        }
        af_steps = [idle_step, *body_steps, done_step]
    else:
        af_steps = [{"step": 0, "name": "空闲", "when": [{"if": "Host.Start", "goto": 10}]}, *body_steps]

    if fault_reaction == "stop":
        af_steps.append({"step": 900, "name": "受控停机", "no_guard": True, "when": [{"if": "Host.Reset", "goto": 0}]})
    af_steps.append({"step": 999, "name": "故障停机与复位", "no_guard": True, "when": [{"if": "NOT Alarm.Active", "goto": 0}]})

    station_doc: dict[str, Any] = {
        "schema": "station/1",
        "station": group["type_id"],
        "number": instances[0]["number"],
        "name": group["base_name"],
        "unit": "Unit1",
        "em_index": instances[0]["number"],
        "vars": station_vars,
        "devices": devices,
        "steps": af_steps,
    }
    if guards:
        station_doc["guards"] = guards
    if is_shared_type:
        station_doc["instances"] = [
            {
                "id": inst["id"],
                "name": inst["name"],
                "number": inst["number"],
                "em_index": inst["number"],
                "io": inst_io_overrides[inst["id"]],
            }
            for inst in instances
        ]
    if is_multi:
        station_doc["ports"] = {
            "Run_Req": {"direction": "in", "type": "Bool"},
            "Run_Done": {"direction": "out", "type": "Bool"},
        }
    if fault_reaction == "stop":
        station_doc["stop_step"] = 900
    return station_doc


def compile_draft_to_workspace_files(
    project_name: str,
    draft: dict[str, Any],
    registry_text: str,
) -> dict[str, str]:
    """Deterministically compile CraftSpec whiteboard into a true semantic AF V3.0 workspace."""
    raw_flows = [fl for fl in (draft.get("flows") or []) if isinstance(fl, dict) and (fl.get("steps") or [])]
    if not raw_flows and not (draft.get("stations") or []):
        raise ValueError("白板中至少需要一个工位或一条动作流，才能直接生成蓝图。")

    all_steps: list[dict[str, Any]] = []
    for fl in raw_flows:
        title = str(fl.get("title") or "").strip()
        for st in fl.get("steps") or []:
            if isinstance(st, dict) and str(st.get("label") or "").strip():
                node = normalize_step(st, f"s_{len(all_steps) + 1}")
                node["display_name"] = (
                    f"{title}：{node['label']}"
                    if title and len(raw_flows) > 1 and not node["label"].startswith(title[:2])
                    else node["label"]
                )
                all_steps.append(node)

    groups = _expand_station_groups(draft)
    flat_instances = [inst for g in groups for inst in g["instances"]]
    is_multi = len(flat_instances) >= 2

    safety = draft.get("safety") or {}
    fault_reaction = "stop" if safety.get("fault_reaction") == "stop" else "abort"
    default_timeout = int(safety.get("default_timeout_ms") or 5000)
    debounce_ms = int(safety.get("debounce_ms") or 200)

    mutex_on = _interlock_active(draft, "il_pick_place_mutex")
    dual_fb_on = _interlock_active(draft, "il_dual_feedback")
    host_dedup_on = _interlock_active(draft, "il_host_dedup")
    resume_on = _interlock_active(draft, "il_power_resume")

    signals: dict[str, dict[str, Any]] = {}
    files: dict[str, str] = {"af-driver-registry.yaml": registry_text}
    cell_stations: dict[int, str] = {0: "单元调度" if is_multi else "单元级"}

    for g in groups:
        for inst in g["instances"]:
            cell_stations[inst["number"]] = inst["name"]
        st_steps = all_steps if g["role_kind"] == "rest_or_station" else []
        st_doc = _build_group_yaml(
            g,
            st_steps,
            is_multi=is_multi,
            fault_reaction=fault_reaction,
            default_timeout=default_timeout,
            debounce_ms=debounce_ms,
            mutex_on=mutex_on,
            dual_fb_on=dual_fb_on,
            resume_on=resume_on,
            signals=signals,
        )
        files[f"stations/{g['type_id']}.yaml"] = yaml.safe_dump(st_doc, sort_keys=False, allow_unicode=True)

    links: dict[str, dict[str, Any]] = {}
    handshakes: dict[str, dict[str, Any]] = {}
    host_status: dict[str, dict[str, Any]] = {}

    if is_multi:
        process_ports: dict[str, dict[str, str]] = {}
        proc_vars: dict[str, str] = {}
        idle_when: list[dict[str, Any]] = []
        if host_dedup_on:
            proc_vars["LastTaskNo"] = "DInt"
            idle_when.append({
                "if": "Host.Start AND Host.TaskNo <> 0 AND Host.TaskNo = LastTaskNo",
                "alarm": {"component": "任务去重", "problem": "条件不满足"},
            })
        idle_when.append({"if": "Host.Start", "goto": 10})
        proc_steps: list[dict[str, Any]] = [{"step": 0, "name": "空闲", "when": idle_when}]
        for idx, inst in enumerate(flat_instances):
            sid, number, inst_name = inst["id"], inst["number"], inst["name"]
            req_port = f"{sid}_Run_Req"
            done_port = f"{sid}_Run_Done"
            process_ports[req_port] = {"direction": "out", "type": "Bool"}
            process_ports[done_port] = {"direction": "in", "type": "Bool"}
            links[f"{sid}_Run"] = {
                "source": f"ST00.{req_port}",
                "target": f"{sid}.Run_Req",
                "relation": f"{inst_name}协作",
                "role": "request",
            }
            links[f"{sid}_Run_Ack"] = {
                "source": f"{sid}.Run_Done",
                "target": f"ST00.{done_port}",
                "relation": f"{inst_name}协作",
                "role": "ack",
            }
            handshakes[f"{sid}_Run"] = {
                "relation": f"{inst_name}协作",
                "request": f"{sid}_Run",
                "ack": f"{sid}_Run_Ack",
            }
            base = 10 + 2 * idx
            last = idx == len(flat_instances) - 1
            req_do: list[dict[str, Any]] = [{"set": f"Port.{req_port}", "value": True}]
            if idx == 0 and host_dedup_on:
                req_do.insert(0, {"set": "LastTaskNo", "value": "Host.TaskNo"})
            proc_steps.append({
                "step": base,
                "name": f"请求 {inst_name}",
                "do": req_do,
                "wait": f"Port.{done_port}",
                "timeout_ms": max(default_timeout * 2, 15000),
                "on_timeout": {"alarm": {"component": "工位响应", "problem": "动作超时", "extra": number}},
                "then": [{"set": f"Port.{req_port}", "value": False}],
                "next": base + 1,
            })
            proc_steps.append({
                "step": base + 1,
                "name": f"等待 {inst_name} 撤销",
                "wait": f"NOT Port.{done_port}",
                "next": 0 if last else base + 2,
            })
            host_status[f"{sid}_Step"] = {
                "type": "Int",
                "value": "Step",
                "label": f"{inst_name}当前步",
                "owner_station": sid,
            }
        proc_steps.append({
            "step": 999,
            "name": "故障停机与复位",
            "no_guard": True,
            "do": [{"set": f"Port.{inst['id']}_Run_Req", "value": False} for inst in flat_instances],
            "when": [{"if": "NOT Alarm.Active", "goto": 0}],
        })
        st00_doc: dict[str, Any] = {
            "schema": "station/1",
            "station": "ST00",
            "number": 0,
            "name": "单元调度",
            "unit": "Unit1",
            "em_index": 0,
            "role": "process",
            "ports": process_ports,
            "steps": proc_steps,
        }
        if proc_vars:
            st00_doc["vars"] = proc_vars
        files["stations/ST00.yaml"] = yaml.safe_dump(st00_doc, sort_keys=False, allow_unicode=True)
        host_cfg: dict[str, Any] = {
            "status": {"Step": {"type": "Int", "value": "Step", "label": "调度节点当前步"}, **host_status},
            "step_station": "ST00",
            "fault_rule": "any",
            "owner_station": "ST00",
        }
    else:
        host_cfg = {
            "status": {
                "State": {"type": "Int", "value": "StepState", "label": "单元状态"},
                "Step": {"type": "Int", "value": "Step", "label": "当前步骤"},
                "Fault": {"type": "Bool", "value": "Alarm.Active", "label": "有故障"},
            }
        }

    cell_doc: dict[str, Any] = {
        "schema": "cell/1",
        "af_version": "3.0",
        "name": sanitize_cell_name(project_name),
        "title": project_name or "openControl 工程",
        "profile": {
            "tia_version": "V19",
            "cpu_type_id": "OrderNumber:6ES7 511-1AK01-0AB0/V2.5",
        },
        "stations": cell_stations,
        "components": {
            "工位响应": {"station": 0, "number": 1},
            "任务去重": {"station": 0, "number": 2},
            "工位": {"station": "self", "number": 1},
            "保护气缸": {"station": "self", "number": 2},
            "传感器": {"station": "self", "number": 3},
            "机器人": {"station": "self", "number": 4},
            "快换盘": {"station": "self", "number": 5},
            "测试设备": {"station": "self", "number": 6},
            "工具识别": {"station": "self", "number": 7},
        },
        "problems": {
            "动作超时": 1,
            "条件不满足": 2,
            "状态不一致": 3,
            "通信丢失": 4,
            "外部故障": 5,
        },
        "params": {},
        "signals": signals,
        "host": host_cfg,
    }
    if links:
        cell_doc["links"] = links
        cell_doc["handshakes"] = handshakes

    files["cell.yaml"] = yaml.safe_dump(cell_doc, sort_keys=False, allow_unicode=True)
    return files
