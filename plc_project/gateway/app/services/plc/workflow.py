"""Typed operations for task-routed cells. The model supplies intent, never code."""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from plc_engine.af.station.spec import SpecError, check_identifier

from .blueprint_io_binder import _type_compatible


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Member(Strict):
    id: str
    name: str
    number: int = Field(gt=0)
    key: int | None = Field(default=None, gt=0, le=32767)
    io: dict[str, list[str | None]] = Field(default_factory=dict)


class Part(Strict):
    id: str
    label: str
    driver: str
    params: dict[str, bool | int | float | str] = Field(default_factory=dict)
    thresholds: dict[str, float] | None = None


class Group(Strict):
    id: str
    name: str
    instances: list[Member] = Field(min_length=1)
    devices: list[Part] = Field(min_length=1)


class Operation(Strict):
    group: str
    action: Literal[
        "all_on",
        "all_off",
        "identify",
        "extend",
        "retract",
        "pick",
        "place",
        "lock_ack",
        "release_ack",
        "run",
        "home",
        "invoke",
    ]
    command: str | None = None
    arguments: dict[str, int | float | bool | str] = Field(default_factory=dict)
    requires: dict[str, bool] = Field(default_factory=dict)
    feedback: dict[str, bool] = Field(default_factory=dict)
    devices: list[str] = Field(min_length=1)
    label: str = Field(min_length=1, max_length=80)
    source_quote: str = Field(default="", max_length=240)
    timeout_ms: int | None = Field(default=None, gt=0, le=2147480000)


class Workflow(Strict):
    selector: Literal["ToolNo", "JobNo", "none"]
    groups: list[Group] = Field(min_length=1)
    operations: list[Operation] = Field(min_length=1, max_length=100)


INSTRUCTIONS = """
涉及主机按编号选择实例、跨站互锁、组合反馈、机器人交接或作业同步检测时，必须用下列通用 workflow 承载实际行为。
structure 必须为 process。直接将 workflow 放进 spec_patch，用 workflow.groups 完整替代 stations，不重复写 stations、calls。
每轮输出完整 workflow，按最新澄清覆盖。只编排用户指定的动作，不附加回等待点、回原点等额外动作。已确认的条件和明确留空的接口不再追问。未确认的方向、判定条件、动作所有者、角色歧义必须问。
workflow 对象仅含：
selector: 按上位机工具号选位用 ToolNo，按作业号用 JobNo，无选择用 none。
groups: 设备类型数组。每项仅有 id (英文短标识)、name (中文类型名)、devices、instances。
devices 每项只写 id (英文短标识), label (中文用途), driver。每个独立传感器都是一个设备，双路检测必须拆两台 digital_sensor。ID识别独立用 tool_id_pins。
instances 每个实例仅有 id (ST加数字)，name，number (全局唯一正整数)，key (任务选择值，选一组时各实例不同；固定共享工位为 null)，io。
io 为 {设备id: [点表原符号名或null,...]}，每个实例单独填写。无明确来源、留空和预留为null，不能按相似用途猜测，不能填备用点。按用户明确的分组和输出覆盖规则，按工位名称和注释区分同类器件。
顺序严格如下：digital_sensor [检测输入]；actuator_2pos [伸出或夹紧到位,缩回或松开到位,伸出或夹紧输出,缩回或松开输出]；
valve_1sol [工作到位,原位到位,工作输出]；process_device [就绪,完成,合格,不合格,触发启动]；tool_id_pins [编码1,编码2,夹紧确认]；analog_in [原始输入]；robot_job 只用通讯接口，不写io（或留空 {}）。未提供点表时可直接省略该设备的 io 字段，不要猜长度写 [null]。地址指定时查表换成对应符号名。
operations 是顺序动作数组，每项使用 group (引用类型id)、action、devices (本组设备id字符串数组)、label (中文动作名)、source_quote (用户原句中逐字一致的连续片段，不能拼接或改写，不能确定就留空)。同组共用步序，禁止逐实例重复展开。声明在 groups 中的每台设备必须至少出现在一条 operations 中；不再使用的冗余设备或占位组请从 groups 中移除。
其他单元件动作可用 invoke，必须按 driver_capabilities 的声明填写 command、arguments（具名数字、布尔常量或 Host.JobNo / Host.ToolNo / Host.TaskNo）、requires（动作前布尔条件映射）、feedback（完成布尔反馈映射）、timeout_ms。各映射均为全部满足。没有明确命令参数、反馈极性或超时时先追问。机器人和双控执行件沿用已有服务，不使用 invoke。
动作可任意编排、重复。每个动作代表一次完整服务，按工艺拆分：
all_on / all_off 等待所列数字传感器全1/全0，不一致则等。identify [识别器] 等待编号与所选任务相符。
extend / retract [双控执行件] 伸出/缩回并等双到位。pick / place [机器人] 发取/放请求并等待机器人到达交接位。
lock_ack / release_ack [机器人, 双控执行件(actuator_2pos) 或 单控电磁阀(valve_1sol), 可选在位传感器] 在机器人等待时夹紧/松开，核实反馈、回执并等待机器人离开。只用于PLC负责快换。取放请求与对应回执之间可插入其它工位的条件检查。
run [机器人,零或多台模拟量] 在作业中同步采集所有列出的原始值并上传，结束时锁存，home [机器人] 回等待点。
不支持的动作不能删掉、改成定时完成或假装完成，请放入 blocking_gaps。向工程师显示的文案只使用设备中文名。
"""


def require(ok: bool, msg: str) -> None:
    if not ok:
        raise SpecError(msg, code="workflow_incomplete")


def parse(raw: Any) -> Workflow:
    try:
        return Workflow.model_validate(raw)
    except ValidationError as exc:
        e = exc.errors()[0]
        raise SpecError(
            f"工序定义不完整 {'/'.join(map(str, e['loc']))}：{e['msg']}", code="workflow_schema"
        ) from exc


def _area(text: str):
    """An explicit physical-area token is stronger than a coincidental valve number."""
    m = re.search(
        r"(?<![A-Za-z0-9])([A-Za-z]|\d+)\s*(?:号?(?:工位|位)|station\b|station_)",
        text,
        re.IGNORECASE,
    )
    return m[1].casefold() if m else None


def _check_role(member, dev, pin, entry, *, shared, prompt):
    tag = entry["name"]
    comment = str(entry.get("comment") or "")
    area = _area(member.name)
    evidence = (_area(tag), _area(comment), _area(str(entry.get("station_hint") or "")))
    for other in evidence:
        require(not area or not other or area == other, f"{member.name} 与 {tag} 的工位归属不一致")
    if shared and area and not any(evidence):
        require(
            tag in prompt or entry["logical_address"] in prompt,
            f"{tag} 无法从点表确认属于{member.name}，请明确对应关系或留空",
        )
    if dev["driver"] != "actuator_2pos":
        return
    text = tag + " " + comment
    forward = re.search(r"Ext(?:Pos|Evt|end)|伸出|夹紧到位|锁紧电磁阀", text, re.IGNORECASE)
    reverse = re.search(r"Ret(?:Pos|Evt|ract)|缩回|松开", text, re.IGNORECASE)
    require(
        not (reverse if pin["pin"].endswith("A") else forward),
        f"{member.name} 的 {dev['label']} {pin['desc']} 与 {tag} 动作方向冲突",
    )


def _resolve_tags(member, parts, pool, used, *, shared, prompt):
    """Each instance has a separate pin contract. Unknown pins stay manual-only."""
    require(set(member.io) <= {d["id"] for d in parts}, f"{member.name} 引用了未声明的元件")
    targets = {}
    for dev in parts:
        pins = dev["signals"]
        requested = member.io.get(dev["id"], [None] * len(pins))
        if len(requested) != len(pins) and all(not tag for tag in requested):
            # Pure null/empty placeholder list (e.g. Robot:[null] or pre-IO-table placeholders): normalize to exact pin count.
            requested = [None] * len(pins)
        require(
            len(requested) == len(pins),
            f"{member.name} 的 {dev['label']} 需要 {len(pins)} 个引脚，缺少的用 null 预留",
        )
        names = {}
        for pin, tag in zip(pins, requested):
            if not tag:
                continue
            candidates = [
                e
                for e in pool
                if tag.casefold() in (e["name"].casefold(), e["logical_address"].casefold())
            ]
            require(len(candidates) == 1, f"{member.name} 的 {tag} 无法在上传点表中唯一定位")
            entry = candidates[0]
            _check_role(member, dev, pin, entry, shared=shared, prompt=prompt)
            addr = entry["logical_address"]
            require(
                addr not in used and sum(x["logical_address"] == addr for x in pool) == 1,
                f"{member.name} 的 {tag} 地址 {addr} 重复",
            )
            require(
                entry["dir"] == pin["dir"] and _type_compatible(pin["type"], entry["data_type"]),
                f"{member.name} 的 {tag} 与 {pin['desc']} 方向或类型不一致",
            )
            used.add(addr)
            names[pin["pin"]] = entry["name"]
        targets[dev["id"]] = names
    return targets


def plan_for(raw, base, prompt, facts, answers, registry):
    from . import blueprint_synthesizer as synth

    wf = parse(raw)
    catalog = synth.load_driver_catalog(registry)["drivers"]
    process = base["process"]
    ids = {process["id"].lower()}
    numbers = set()
    groups = {}
    aliases = set()
    keys = set()
    for group in wf.groups:
        check_identifier(group.id, "类型")
        for part in group.devices:
            check_identifier(part.id, "元件")
        require(group.id not in groups, f"重复类型 {group.id}")
        devs = synth._normalize_devices(
            [d.model_dump() for d in group.devices], catalog, group.id, set(), set()
        )
        require(
            [d.id for d in group.devices] == [d["id"] for d in devs],
            f"{group.name} 元件未完整映射，请检查驱动和重复名称",
        )
        members = []
        dynamic = any(m.key is not None for m in group.instances)
        if dynamic:
            values = {m.key for m in group.instances}
            require(
                wf.selector != "none"
                and None not in values
                and len(values) == len(group.instances),
                f"{group.name} 需为每台实例提供唯一选择值",
            )
            require(not keys or values == keys, "各选位组的任务键集合必须一致")
            keys = values
        else:
            require(len(group.instances) == 1, f"{group.name} 多实例缺少任务选位条件")
        for member in group.instances:
            check_identifier(member.id, "工位")
            require(
                member.id.lower() not in ids and member.number not in numbers,
                f"工位编号冲突 {member.id}",
            )
            ids.add(member.id.lower())
            numbers.add(member.number)
            pins = _resolve_tags(
                member,
                devs,
                (facts or {}).get("io_entries", []),
                aliases,
                shared=len(group.instances) > 1,
                prompt=prompt,
            )
            members.append(
                {
                    "id": member.id,
                    "name": member.name,
                    "number": member.number,
                    "key": member.key,
                    "pins": pins,
                }
            )
        groups[group.id] = {
            "id": f"T{len(groups) + 1:02d}",
            "name": group.name,
            "number": members[0]["number"],
            "unit": base["unit"],
            "instances": members,
            "devices": devs,
            "services": [],
            "fault_step": 999,
        }
    require(bool(keys) == (wf.selector != "none"), "按任务选择工位时必须明确各实例对应的编号")
    used = set()
    pending = {}
    for i, op in enumerate(wf.operations, 1):
        require(
            not op.source_quote or op.source_quote in prompt,
            f"{op.label} 的原句未在需求中找到，请核实来源",
        )
        require(op.group in groups, f"{op.label} 所在工位类型未定义")
        g = groups[op.group]
        by_id = {d["id"]: d["driver"] for d in g["devices"]}
        require(
            all(name in by_id for name in op.devices) and len(set(op.devices)) == len(op.devices),
            f"{op.label} 的元件引用重复或不存在",
        )
        drives = [by_id[k] for k in op.devices]
        if op.action == "invoke":
            from .capabilities import validate

            require(len(op.devices) == 1, f"{op.label} 仅支持单台元件调用")
            validate(op, drives[0], catalog[drives[0]]["capabilities"])
        else:
            require(
                not (op.command or op.arguments or op.requires or op.feedback),
                "仅 invoke 可指定驱动动作条件",
            )
            check_types(op, drives)
        used.update((op.group, k) for k in op.devices)
        actor = (op.group, op.devices[0])
        if drives[0] == "robot_job":
            if op.action in ("lock_ack", "release_ack"):
                require(pending.pop(actor, None) == op.action, f"{op.label} 缺少对应的交接请求")
            else:
                require(actor not in pending, f"{op.label} 上一条机器人交接没有完成")
                if op.action in ("pick", "place"):
                    pending[actor] = "lock_ack" if op.action == "pick" else "release_ack"
        g["services"].append(
            {
                "key": f"Op{i}",
                "device": op.devices[0],
                "name": op.action,
                "title": op.label,
                "phase": "workflow",
                "operation": op.model_dump(),
                "timeout_ms": op.timeout_ms or 150000,
            }
        )
    require(not pending, "机器人取放请求缺少夹紧或松开确认")
    for key, g in groups.items():
        for d in g["devices"]:
            if d["driver"] == "analog_in" and any(
                k in (d.get("params") or {}) for k in ("i_rHiHi", "i_rHi", "i_rLo", "i_rLoLo")
            ):
                used.add((key, d["id"]))
    missing = [
        d["label"] for key, g in groups.items() for d in g["devices"] if (key, d["id"]) not in used
    ]
    require(not missing, "没有参与任何动作或条件的元件：" + "、".join(missing))
    routes = []
    for value in sorted(keys) or [None]:
        calls = []
        for i, op in enumerate(wf.operations, 1):
            g = groups[op.group]
            inst = next(m for m in g["instances"] if m["key"] in (None, value))
            svc = next(s for s in g["services"] if s["key"] == f"Op{i}")
            calls.append(synth._call_entry(inst, svc))
        routes.append({"key": value, "calls": calls})
    plan = dict(
        base,
        structure="process",
        stations=list(groups.values()),
        routes=routes,
        selector=wf.selector,
        calls=[call for route in routes for call in route["calls"]],
        handshakes=[],
        allocations={},
    )
    result = synth._process_plan_tail(plan, prompt, facts, answers)
    result["clarifications"] = []
    result["matched_io_preview"] = []
    result["project_summary"] = (
        f"按任务执行 {len(routes)} 条可选路径，每次执行其中一条，共 {len(wf.operations)} 项操作。"
    )
    return result


def check_coverage(spec, text):
    """Check independently of the assistant's own 'ready' flag."""
    raw = spec.get("workflow")
    if not raw:
        if re.search(
            r"按.{0,8}(?:号|编号).{0,6}选|选中.{0,4}工位|同步采集|夹紧.{0,8}回执|两路.{0,8}均", text
        ):
            raise SpecError("请明确选位方式和有序动作，当前只识别了设备清单。")
        return
    wf = parse(raw)
    actions = [s.action for s in wf.operations]
    by_driver = [d.driver for g in wf.groups for d in g.devices]
    if re.search(r"按.{0,8}(?:号|编号).{0,6}选|选中.{0,4}工位", text):
        require(wf.selector != "none", "缺少按编号选择实例的规则")
    # Only require dual-sensor joint judgment when the prompt explicitly assigns
    # dual/two sensors to tool presence/removal (not clamp or dust-cover feedback),
    # and has not later overridden presence checking to a single sensor.
    single_presence_override = bool(
        re.search(
            r"(?:1\s*路|单路|仅|只(?:要求|判断|看)).{0,10}在位(?:光电|传感|信号)",
            text,
        )
    )
    dual_presence_requested = bool(
        re.search(
            r"(?:双路|两路|两只|两个)(?:独立)?(?:在位|工具在位|取走)(?:检测|光电|传感器|信号)?",
            text,
        )
    )
    if dual_presence_requested and not single_presence_override:
        for token, kind in [("在位", "all_on"), ("取走", "all_off")]:
            if token in text:
                require(
                    any(op.action == kind and len(op.devices) >= 2 for op in wf.operations),
                    f"{token}条件缺少两路独立信号的联合判断",
                )
    if re.search(r"(?:ID|编号)识别|识别针|核对.{0,4}ID", text, re.IGNORECASE):
        require("identify" in actions, "缺少编号识别与比对")
    if re.search(r"机器人|机械臂|机器臂", text):
        require("robot_job" in by_driver, "工序中缺少机器人执行元件")
    if "robot_job" in by_driver:
        for pattern, needed in [
            (r"取放|取出|取工具", "pick"),
            (r"取放|放回|归还", "place"),
            (r"执行作业|作业过程|作业时", "run"),
        ]:
            if re.search(pattern, text):
                require(needed in actions, f"缺少机器人动作 {needed}")
    if re.search("同步采集|作业时采集|原始数据", text):
        require(
            any(s.action == "run" and len(s.devices) > 1 for s in wf.operations),
            "缺少与作业同步的采集通道",
        )
        channels = [d.label for g in wf.groups for d in g.devices if d.driver == "analog_in"]
        for quantity in ("电流", "电压", "深度", "压力", "温度", "扭矩", "位移", "速度", "流量"):
            if quantity in text and not re.search(rf"(?:取消|不采集|不检测|去掉){quantity}", text):
                require(any(quantity in label for label in channels), f"未找到{quantity}采集通道")
    if "home" in actions:
        require(
            bool(re.search(r"回等待|回原|归位|回零|复归", text)),
            "未提出归位要求，请核对额外的归位动作",
        )
    if "pick" in actions and "place" in actions and "run" in actions:
        picked = False
        saw_run_while_picked = False
        for act in actions:
            if act == "pick":
                picked = True
            elif act == "run":
                require(picked, "核对取出、作业与放回顺序")
                saw_run_while_picked = True
            elif act == "place":
                require(picked, "核对取出、作业与放回顺序")
                picked = False
        require(saw_run_while_picked and not picked, "核对取出、作业与放回顺序")


def check_types(op, drivers):
    kind = op.action
    if kind == "invoke":
        valid = len(drivers) == 1
    elif kind in ("all_on", "all_off"):
        valid = set(drivers) == {"digital_sensor"}
    elif kind in ("lock_ack", "release_ack"):
        valid = (
            len(drivers) >= 2
            and drivers[0] == "robot_job"
            and drivers[1] in ("actuator_2pos", "valve_1sol")
            and set(drivers[2:]) <= {"digital_sensor"}
        )
    elif kind == "run":
        valid = drivers[0] == "robot_job" and set(drivers[1:]) <= {"analog_in"}
    elif kind in ("extend", "retract"):
        valid = drivers == ["actuator_2pos"]
    elif kind == "identify":
        valid = drivers == ["tool_id_pins"]
    else:
        valid = drivers == ["robot_job"]
    require(valid, f"{op.label} 与执行元件类型不一致，请核对 {op.devices}")


def assign(key, value):
    return {"set": key, "value": value}


def invoke(actor, method, *args):
    return {"call": actor + "." + method, "args": list(args)}


def when(expr, **kw):
    return {"if": expr, **kw}


def alarm(component, reaction, problem="动作超时"):
    return {"component": component, "problem": problem, "reaction": reaction}


def station_logic(group, devices, instances, reaction, selector, status, registry=None):
    """Expand each service locally. Requests and acknowledgements are the only inter-EM writes."""
    if registry is None:
        from . import blueprint_synthesizer as synth

        registry = synth.load_driver_catalog(synth.default_registry_text())["drivers"]
    idle = {"step": 0, "name": "等待请求", "when": []}
    steps = [idle]
    by_name = {dev["id"]: dev for dev in devices}
    variables = {}
    guards = []
    drop = []
    for dev in devices:
        if dev["driver"] in ("robot_job", "actuator_2pos", "valve_1sol"):
            bad = "Fault" if dev["driver"] == "robot_job" else "Error"
            name = dev["id"]
            guards.append(
                when(
                    f"{name}.{bad} OR {name}.Timeout",
                    alarm=alarm(dev["component"], reaction, "外部故障"),
                )
            )
        elif dev["driver"] == "analog_in":
            p = dev.get("params") or {}
            cond_parts = []
            if "i_rHiHi" in p:
                cond_parts.append(f"{dev['id']}.HiHi")
            if "i_rLoLo" in p:
                cond_parts.append(f"{dev['id']}.LoLo")
            if not cond_parts:
                if "i_rHi" in p:
                    cond_parts.append(f"{dev['id']}.Hi")
                if "i_rLo" in p:
                    cond_parts.append(f"{dev['id']}.Lo")
            if cond_parts:
                guards.append(
                    when(
                        " OR ".join(cond_parts),
                        alarm=alarm(dev["component"], reaction, "数据非法"),
                    )
                )
    for svc in group["services"]:
        op = Operation.model_validate(svc["operation"])
        kind, (actor, *others) = op.action, op.devices
        key = svc["key"]
        req, ack = f"Port.{key}_Req", f"Port.{key}_Done"
        idle["when"].append(when(req, goto=len(steps) * 2 + 8))

        def step(
            label,
            condition,
            commands=None,
            *,
            monitor=None,
            finish=None,
            timed=True,
            device=actor,
            timeout=op.timeout_ms,
        ):
            number = len(steps) * 2 + 8
            row = {"step": number, "name": label, "wait": condition, "next": number + 2}
            if op.source_quote:
                row["requirement"] = op.source_quote
            if timed:
                row.update(
                    timeout_ms=timeout
                    or (120000 if by_name[device]["driver"] == "robot_job" else 5000),
                    on_timeout={"alarm": alarm(by_name[device]["component"], reaction)},
                )
            if commands:
                row["do"] = commands
            if finish:
                row["then"] = finish
            if monitor:
                row["when"] = monitor
            steps.append(row)

        if kind == "invoke":

            def predicate(items):
                return " AND ".join(
                    ("" if value else "NOT ") + actor + "." + key for key, value in items.items()
                )

            require(len(op.devices) == 1, f"{op.label} 仅支持单台元件调用")
            require(actor in by_name, f"{op.label} 引用了未定义元件 {actor}")
            if op.requires:
                step("核对" + op.label + "前提", predicate(op.requires))
            from .capabilities import validate

            driver = by_name[actor]["driver"]
            require(driver in registry, f"{op.label} 使用了未知驱动 {driver}")
            args = validate(op, driver, registry[driver]["capabilities"])
            step(op.label, predicate(op.feedback), [invoke(actor, op.command, *args)])
        elif kind in ("all_on", "all_off"):
            prefix = "NOT " if kind == "all_off" else ""
            step(
                op.label,
                " AND ".join(prefix + d + ".Active" for d in op.devices),
                timed=op.timeout_ms is not None,
            )
        elif kind == "identify":
            require(selector != "none", "识别器必须有任务选择值")
            step(
                op.label,
                f"{actor}.Valid AND {actor}.ToolNo = Host.{selector}",
                timed=op.timeout_ms is not None,
            )
        elif kind in ("extend", "retract"):
            forward, reverse = ("A", "B") if kind == "extend" else ("B", "A")
            step(
                op.label,
                f"{actor}.At{forward} AND NOT {actor}.At{reverse}",
                [invoke(actor, forward)],
            )
        elif kind in ("pick", "place", "home"):
            step("等待机器人就绪", actor + ".CanAccept")
            method = {"pick": "Pick", "place": "Place", "home": "ToWait"}[kind]
            require(kind == "home" or selector != "none", "取放需要任务指定的目标位置")
            args = [] if kind == "home" else ["Host." + selector]
            step(op.label, actor + ".Busy", [invoke(actor, method, *args)])
            phase = {"pick": "WaitClamp", "place": "WaitRelease", "home": "Done"}[kind]
            step("等待" + op.label + "到位", actor + "." + phase)
        elif kind in ("lock_ack", "release_ack"):
            cyl, *sensors = others
            locking = kind == "lock_ack"
            phase = actor + (".WaitClamp" if locking else ".WaitRelease")
            occupied = "".join(" AND " + s + ".Active" for s in sensors)
            clear = "".join(" AND NOT " + s + ".Active" for s in sensors)
            if by_name[cyl]["driver"] == "valve_1sol":
                cmd, ok_st, bad_st = ("Work", "AtWork", "AtHome") if locking else ("Home", "AtHome", "AtWork")
            else:
                cmd, other = ("A", "B") if locking else ("B", "A")
                ok_st, bad_st = f"At{cmd}", f"At{other}"
            step("确认交接条件", phase + occupied)
            step(
                op.label,
                f"{phase} AND {cyl}.{ok_st} AND NOT {cyl}.{bad_st}" + (occupied if locking else ""),
                [invoke(cyl, cmd)],
                finish=[invoke(actor, "Clamped" if locking else "Released")],
                device=cyl,
            )
            step("确认交接完成", actor + ".Done" + (occupied if locking else clear))
        elif kind == "run":
            if others:
                require(len(instances) == 1, "原始数据采集需要独立的采集工位。")
            inst = instances[0]
            sid = inst["id"]
            samples = []
            reset = []
            finish = []
            if others:
                for dev in others:
                    var = "Raw_" + dev
                    signal = inst["io"][dev]["i_rRaw"]
                    samples.append(assign(var, "IO." + signal))
                    variables[var] = "Real"
                variables.update(
                    Sampling="Bool",
                    SampleReady="Bool",
                    SampleTask="DInt",
                    SampleComplete="Bool",
                    SampleValid="Bool",
                )
                for name, ty in variables.items():
                    status[sid + "_" + name] = {
                        "type": ty,
                        "value": name,
                        "label": name,
                        "owner_station": sid,
                    }
                reset = [
                    assign(name, False) for name in ("SampleReady", "SampleValid", "SampleComplete")
                ]
                finish = [
                    assign("Sampling", False),
                    assign("SampleComplete", True),
                    assign("SampleReady", "SampleValid"),
                ]
            step("等待作业许可", actor + ".CanAccept", reset)
            step(op.label, actor + ".Running", [invoke(actor, "RunJob", "Host.JobNo", 1)])
            step(
                "作业中同步采集" if samples else "等待作业完成",
                actor + ".Done",
                [
                    assign("Sampling", True),
                    assign("SampleReady", False),
                    assign("SampleComplete", False),
                    assign("SampleValid", True),
                    assign("SampleTask", "Host.TaskNo"),
                    *samples,
                ]
                if samples
                else [],
                monitor=[when(actor + ".Running", do=samples)] if samples else [],
                finish=finish,
            )
        steps.append(
            {
                "step": len(steps) * 2 + 8,
                "name": op.label + "回执",
                "do": [assign(ack, True)],
                "wait": "NOT " + req,
                "then": [assign(ack, False)],
                "next": 0,
            }
        )
        drop.append(assign(ack, False))
    if "Sampling" in variables:
        drop.extend(
            assign(name, False)
            for name in ("Sampling", "SampleReady", "SampleValid", "SampleComplete")
        )
    return {"steps": steps + stop_steps(drop, reaction), "vars": variables, "guards": guards}


def stop_steps(drop, reaction):
    return [
        {
            "step": n,
            "name": "停机等待复位" if n == 900 else "故障等待复位",
            "no_guard": True,
            "do": drop,
            "when": [when("Host.Reset AND NOT Alarm.Active", goto=0)],
        }
        for n in ([900, 999] if reaction == "stop" else [999])
    ]


def schedule(plan, component):
    from .blueprint_synthesizer import _build_process_steps

    reaction = plan["safety"]["reaction"]
    selector = plan["selector"]
    keys = {"TaskNo": "DInt"}
    if selector != "none":
        keys[selector] = "Int"
    uses_job = any(
        svc["name"] == "run"
        or (
            svc["name"] == "invoke"
            and any(
                v in ("JobNo", "Host.JobNo")
                for v in ((svc.get("operation") or {}).get("arguments") or {}).values()
            )
        )
        for group in plan["stations"]
        for svc in group["services"]
    )
    if uses_job:
        keys["JobNo"] = "Int"
    uses_tool = any(
        svc["name"] == "invoke"
        and any(
            v in ("ToolNo", "Host.ToolNo")
            for v in ((svc.get("operation") or {}).get("arguments") or {}).values()
        )
        for group in plan["stations"]
        for svc in group["services"]
    )
    if uses_tool:
        keys["ToolNo"] = "Int"
    snapshot = [assign("Active" + k, "Host." + k) for k in keys]
    idle = {
        "step": 0,
        "name": "等待上位机任务",
        "when": [when("Host.Start", goto=10, do=snapshot + [assign("Finished", False)])],
    }
    choose = {"step": 10, "name": "按任务选择执行路径", "when": []}
    steps = [idle, choose]
    drop = {}
    for route in plan["routes"]:
        calls = route["calls"]
        # Translate the same verified four-phase protocol used by ordinary calls.
        seq = _build_process_steps(calls)[1:-1]
        delta = len(steps) * 2 + 20
        test = "TRUE" if selector == "none" else f"Active{selector} = {route['key']}"
        if uses_job:
            test += " AND ActiveJobNo > 0"
        choose["when"].append(when(test, goto=seq[0]["step"] + delta))
        for row in seq:
            row["step"] += delta
            require(row["step"] < 890, "路径过长，请分拆工序")
            row["next"] = row["next"] + delta if row["next"] else 890
            if "on_timeout" in row:
                row["on_timeout"]["alarm"]["reaction"] = reaction
                for op in row["do"]:
                    drop[op["set"]] = assign(op["set"], False)
            steps.append(row)
    choose["when"].append(when("TRUE", alarm=alarm(component, reaction, "数据非法")))
    steps.append({"step": 890, "name": "报告任务完成", "do": [assign("Finished", True)], "next": 0})
    steps.extend(stop_steps([*drop.values(), assign("Finished", False)], reaction))
    changes = " OR ".join(f"Host.{k} <> Active{k}" for k in keys)
    guards = [
        when(
            f"Step >= 10 AND Step < 890 AND ({changes})",
            alarm=alarm(component, reaction, "数据非法"),
        )
    ]
    return {
        "steps": steps,
        "vars": {"Active" + k: v for k, v in keys.items()} | {"Finished": "Bool"},
        "guards": guards,
    }
