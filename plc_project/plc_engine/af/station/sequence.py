"""The Sequence block of an EM: the station's steps, compiled to one SCL step engine.

步序引擎的写法和以前一样，一个 CASE 加两个定时器。变化只有三处：
设备的命令和状态改成读写 ControlNodes；整段引擎放在 Unit 给的许可里面；报警不再自己调报警块，
而是带着反应类别交给 CallEquipment。
"""
from __future__ import annotations

from . import graph
from .scope import (
    ALARM_BLOCK,
    ALARM_DRIVER,
    HOST_EDGE,
    HOST_LABEL,
    HOST_LEVEL,
    REACTION_CODE,
    RET_DEPTH,
    Names,
    Scope,
    decl,
    indent,
    logic_block,
    scl,
)
from .spec import (
    AlarmRef,
    DevUse,
    Handler,
    SpecError,
    Statement,
    Station,
    Step,
    Workspace,
    alarm_reaction,
)


def _jump(target: int) -> list[str]:
    return [f"#stat_iStep := {target};", "#tmp_bJump := TRUE;"]


def _push(entry: int, ret: int) -> list[str]:
    return [
        f"IF (#stat_iRetSp < {RET_DEPTH}) THEN",
        "    #stat_iRetSp := #stat_iRetSp + 1;",
        f"    #stat_iRet[#stat_iRetSp] := {ret};",
        "END_IF;",
    ] + _jump(entry)


def _pop() -> list[str]:
    return [
        "IF (#stat_iRetSp > 0) THEN",
        "    #stat_iStep := #stat_iRet[#stat_iRetSp];",
        "    #stat_iRetSp := #stat_iRetSp - 1;",
        "    #tmp_bJump := TRUE;",
        "END_IF;",
    ]


def _action(s: Statement, sc: Scope) -> list[str]:
    device_name, _, action_name = s.call.partition(".")
    device = sc.devices.get(device_name)
    if device is None or not action_name:
        raise SpecError(f"{sc.st.station}: 没有设备 {device_name}")
    action = device.driver.actions.get(action_name)
    if action is None:
        raise SpecError(f"{sc.st.station}: 设备 {device_name} 没有动作 {action_name}")
    if len(s.args) != len(action.params):
        raise SpecError(
            f"{sc.st.station}: {s.call} 需要 {len(action.params)} 个参数，给了 {len(s.args)} 个"
        )
    bound = {name: scl(arg, sc) for name, arg in zip(action.params, s.args)}
    index = None
    if s.index is not None:
        if not device.is_array:
            raise SpecError(f"{sc.st.station}: {device_name} 不是数组设备，不能带 index")
        index = scl(s.index, sc)
    elif device.is_array:
        raise SpecError(f"{sc.st.station}: {device_name} 是数组设备，调用 {action_name} 时必须给 index")
    target = sc.command(device_name, index)
    out = []
    for pin, value in action.cmd.items():
        if isinstance(value, str) and value.startswith("{") and value.endswith("}") and value[1:-1] in bound:
            text = bound[value[1:-1]]
        else:
            if isinstance(value, str) and "{" in value:
                raise SpecError(f"{sc.st.station}: {s.call} 的占位符只能单独占一个值")
            text = scl(value, sc)
        out.append(f"{target}.{pin} := {text};")
    return out


def _stmts(stmts: tuple[Statement, ...], sc: Scope) -> list[str]:
    out: list[str] = []
    for s in stmts:
        if s.call is not None:
            out += _action(s, sc)
        elif s.set is not None:
            out.append(f"{scl(s.set, sc, write=True)} := {scl(s.value, sc)};")
        elif s.if_ is not None:
            out.append(f"IF {scl(s.if_, sc)} THEN")
            out += indent(_stmts(s.do, sc), 1)
            out.append("END_IF;")
        else:
            raise SpecError(f"{sc.st.station}: 语句必须是 set、call 或 if")
    return out


def _resolve_alarm_device(ref: AlarmRef, sc: Scope) -> tuple[str, str, str, str]:
    """Resolve the physical device key, unique device_id, driver, and physical_location for an alarm."""
    ws = sc.ws
    dev: DevUse | None = None
    idx: int | None = None
    if ref.device.strip():
        raw = ref.device.strip()
        if "[" in raw and raw.endswith("]"):
            base, _, idx_str = raw[:-1].partition("[")
            dev = sc.devices.get(base.strip())
            if idx_str.strip().isdigit():
                idx = int(idx_str.strip())
        else:
            dev = sc.devices.get(raw)
    if dev is None:
        for candidate in sc.devices.values():
            if candidate.name != "Req" and candidate.component == ref.component:
                dev = candidate
                break
    if dev is None:
        comp_spec = ws.cell.components.get(ref.component)
        target_st = sc.st.number if comp_spec and comp_spec.station == "self" else (comp_spec.station if comp_spec and isinstance(comp_spec.station, int) else None)
        for candidate in sc.devices.values():
            if candidate.name == "Req":
                continue
            for binds in candidate.io:
                for sig_name in binds.values():
                    sig = ws.cell.signals.get(sig_name)
                    if sig is not None and sig.component == ref.component and (target_st is None or sig.station == target_st):
                        dev = candidate
                        break
                if dev is not None:
                    break
            if dev is not None:
                break
    fallback_loc = ""
    comp_spec = ws.cell.components.get(ref.component)
    if comp_spec is not None:
        if comp_spec.station == "self":
            fallback_loc = ws.cell.stations.get(sc.st.number, sc.st.name or sc.st.station)
        elif isinstance(comp_spec.station, int):
            fallback_loc = ws.cell.stations.get(comp_spec.station, "")
    if dev is None:
        return "", "", "", fallback_loc
    if idx is not None and 1 <= idx <= len(dev.device_ids):
        dev_id = dev.device_ids[idx - 1]
        loc = dev.locations[idx - 1] if idx - 1 < len(dev.locations) else ""
    else:
        ids = [x for x in dev.device_ids if x]
        locs = list(dict.fromkeys(x for x in dev.locations if x))
        dev_id = ", ".join(ids)
        loc = ", ".join(locs)
    return dev.name, dev_id, dev.spec.driver, (loc or fallback_loc)


def _alarm(ref: AlarmRef, sc: Scope, where: str, explicit_target: bool, step_no: int | None = None) -> list[str]:
    component = sc.ws.cell.components.get(ref.component)
    problem = sc.ws.cell.problems.get(ref.problem)
    if component is None or problem is None:
        raise SpecError(f"{sc.st.station}: {where} 的报警 {ref.component}/{ref.problem} 没有在 cell.yaml 里定义")
    if ref.station == "":
        if component.station == "dock":
            raise SpecError(
                f"{sc.st.station}: {where}: 执行元件 {ref.component} 属于工具休息工位，报警时必须用 station 给出工位"
            )
        if component.station == "self":
            # 执行元件装在报警所在的工站：同型工位的多个实例各自报自己的工位号
            station = str(sc.st.number)
        else:
            station = str(component.station)
    else:
        station = scl(ref.station, sc)
    reaction = alarm_reaction(ref, explicit_target)
    dev_key, dev_id, driver, phys_loc = _resolve_alarm_device(ref, sc)
    station_name = sc.st.name or sc.ws.cell.stations.get(sc.st.number, sc.st.station)
    sc.alarms.append({
        "where": where,
        "step": step_no,
        "station_id": sc.st.station,
        "station_name": station_name,
        "component": ref.component, "component_no": component.number,
        "problem": ref.problem, "problem_no": problem,
        "station": station if ref.station == "" else str(ref.station),
        "extra": str(ref.extra) if ref.extra is not None else "0",
        "reaction": reaction,
        "device": dev_key,
        "device_id": dev_id,
        "driver": driver,
        "physical_location": phys_loc,
    })
    return [
        "#tmp_bAlmRaise := TRUE;",
        f"#tmp_iAlmStation := {station};",
        f"#tmp_iAlmComponent := {component.number};",
        f"#tmp_iAlmProblem := {problem};",
        f"#tmp_iAlmExtra := {scl(ref.extra, sc) if ref.extra is not None else '0'};",
        f"#tmp_iAlmReaction := {REACTION_CODE[reaction]};",
    ]


def _alarm_goto(st: Station, alarm: AlarmRef, own_step: int | None, where: str) -> int | None:
    """Step an alarm without goto or call sends the sequence to. ``own_step`` is what a hold alarm stays on."""
    if alarm_reaction(alarm, False) == "stop" and st.stop_step is None:
        raise SpecError(
            f"{st.station}: {where} 的报警 reaction 是 stop，工站必须用 stop_step 给出停止路径的入口",
            code="missing_stop_step", station=st.station,
        )
    return graph.alarm_target(st, alarm, False, own_step)


def _handlers(handlers: tuple[Handler, ...], sc: Scope, step: Step | None, where: str) -> list[str]:
    out: list[str] = []
    for number, h in enumerate(handlers):
        if not (h.do or h.alarm is not None or h.goto is not None or h.call is not None):
            raise SpecError(f"{sc.st.station}: {where} 的第 {number + 1} 个 on 处理器没有动作")
        out.append(f"{'IF' if number == 0 else 'ELSIF'} ({scl(h.if_, sc)}) THEN")
        body = _stmts(h.do, sc)
        explicit = h.goto is not None or h.call is not None
        if h.alarm is not None:
            body += _alarm(h.alarm, sc, where, explicit, step.step if step is not None else None)
        if h.call is not None:
            entry = sc.st.sequences.get(h.call)
            ret = h.return_ if h.return_ is not None else (step.next if step is not None else None)
            if entry is None or ret is None:
                raise SpecError(
                    f"{sc.st.station}: {where} 调用 {h.call} 时，序列必须已定义，并且要有 return 或所在步骤的 next"
                )
            body += _push(entry, ret)
        elif h.goto is not None:
            body += _jump(h.goto)
        elif h.alarm is not None:
            target = _alarm_goto(sc.st, h.alarm, None, where)
            if target is not None:
                body += _jump(target)
            else:
                # hold：步骤不变。置转移标志让本周期不再往下走，定时器也跟着清零
                body.append("#tmp_bJump := TRUE;")
        out += indent(body, 1)
    out.append("END_IF;")
    return out


def _step_block(s: Step, sc: Scope) -> list[str]:
    st = sc.st
    label = f"步骤 {s.step} {s.name}".rstrip()
    out = [f"{s.step}:"]
    if s.name:
        out.append(f"    // {s.name}")
    if s.call is not None:
        entry = st.sequences.get(s.call)
        if entry is None or s.next is None:
            raise SpecError(f"{st.station}: {label} 是调用步骤，序列必须已定义，并且要用 next 给出返回步骤")
        enter = _stmts(s.do, sc) + _push(entry, s.next)
    else:
        enter = _stmts(s.do, sc)
    if enter:
        out += ["    IF #tmp_bEnter THEN", *indent(enter, 2), "    END_IF;"]
    if s.when:
        out += [
            "    IF NOT #tmp_bJump THEN",
            *indent(_handlers(s.when, sc, s, label), 2),
            "    END_IF;",
        ]
    # The host may see a finished cycle even if one measurement is invalid.
    # Latch any quality loss for the entire acquisition window, including the last scan.
    if "SampleValid" in st.vars:
        from .capture import windows

        window = windows(sc.ws, st).get(s.step)
        if window and not window.legacy:
            dest = scl("SampleValid", sc, write=True)
            if window.unbound:
                out.append(f"    {dest} := FALSE; // 待绑定采集通道")
            else:
                for ref in window.faults:
                    out.append(f"    IF {scl(ref,sc)} THEN {dest} := FALSE; END_IF;")
    if s.call is None:
        if s.after is not None and s.wait is not None:
            raise SpecError(f"{st.station}: {label} 的 after 和 wait 不能同时写")
        if (s.timeout_ms is None) != (s.on_timeout is None):
            raise SpecError(f"{st.station}: {label} 的 timeout_ms 和 on_timeout 必须成对出现")
        if s.after is not None:
            condition, stable = "TRUE", scl(s.after, sc)
        else:
            condition = scl(s.wait, sc) if s.wait is not None else "TRUE"
            if s.stable is not None:
                stable = scl(s.stable, sc)
            else:
                stable = f"T#{s.stable_ms}ms"
        if sc.ws.coordination:
            from .resource_scl import grant
            permit=grant(sc.ws,st.station,s.step)
            if permit:condition=f"({condition}) AND {permit}"
        out.append(f"    #tmp_bWaitCond := {condition};")
        out.append(f"    #tmp_tWaitPt := {stable};")
        if s.next is not None or s.return_:
            out.append("    #tmp_bHasNext := TRUE;")
        if s.return_:
            out.append("    #tmp_bReturn := TRUE;")
        if s.next is not None:
            out.append(f"    #tmp_iNext := {s.next};")
        if s.timeout_ms is not None and s.on_timeout is not None:
            timeout = s.on_timeout
            # hold 的超时报警没有去向，留在本步骤
            goto = timeout.goto if timeout.goto is not None else _alarm_goto(st, timeout.alarm, s.step, label)
            out += [
                "    #tmp_bHasTimeout := TRUE;",
                f"    #tmp_tTimeout := T#{s.timeout_ms}ms;",
                f"    #tmp_iOnTimeout := {goto};",
            ]
    return out


def _ranges(numbers: list[int]) -> str:
    """Step numbers as a CASE label: consecutive runs become ``a..b``."""
    parts: list[str] = []
    start = previous = numbers[0]
    for number in numbers[1:] + [None]:
        if number is not None and number == previous + 1:
            previous = number
            continue
        parts.append(str(start) if start == previous else f"{start}..{previous}")
        if number is not None:
            start = previous = number
    return ", ".join(parts)


def abort_step(st: Station) -> int:
    """Where an Abort lands: the fault step, or the initial step for a station that has none."""
    return st.fault_step if graph.has_fault_step(st) else st.initial_step


def job_numbers(st: Station) -> dict[str, int]:
    """Job 1 is the main flow; every sequence gets the next number in the order it is declared."""
    return {name: number for number, name in enumerate(st.sequences, 2)}


def sequence_fb(ws: Workspace, st: Station, devices: dict[str, DevUse], names: Names) -> tuple[str, Scope]:
    sc = Scope(ws, st, devices, names)
    alarm_driver = ws.registry.drivers.get(ALARM_DRIVER)
    has_alarm = alarm_driver is not None and alarm_driver.block == ALARM_BLOCK
    abort_to = abort_step(st)

    inputs = [
        decl("i_bEnable", "Bool", "Unit 允许步序运行"),
        decl("i_bAbort", "Bool", f"Unit 中止：步序去步骤 {abort_to}"),
    ]
    if st.stop_step is not None:
        inputs.append(decl("i_bStop", "Bool", f"Unit 停止：步序去步骤 {st.stop_step}"))
    if ws.coordination:
        from .resource_scl import ports
        inputs += [decl(pin,"Bool","资源协调") for pin in ports(ws,st.station)]
    inputs += [decl(f"i_h_{name}", "Bool", f"{HOST_LABEL[name]}，上升沿") for name in HOST_EDGE]
    inputs += [decl(f"i_h_{name}", typ, f"上位机：任务{name}") for name, typ in HOST_LEVEL.items()]
    inputs += [decl(f"i_p_{name}", ps.type, ps.label or name) for name, ps in ws.cell.params.items()]
    inputs += [decl(f"i_port_{name}", port.type, port.label or name)
               for name, port in st.ports.items() if port.direction == "in"]
    outputs = [decl(f"o_port_{name}", port.type, port.label or name)
               for name, port in st.ports.items() if port.direction == "out"]
    outputs += [
        decl("o_iStep", "Int", "当前步骤"),
        decl("o_iState", "Int", "0 空闲，1 运行，2 故障"),
        decl("o_iJob", "Int", "当前 Job：1 主流程，2 起是各个序列"),
        decl("o_bAlmRaise", "Bool", "本扫描周期要产生一条报警"),
        decl("o_iAlmStation", "Int", "报警工位"),
        decl("o_iAlmComponent", "Int", "报警执行元件"),
        decl("o_iAlmProblem", "Int", "报警问题"),
        decl("o_iAlmExtra", "Int", "报警附加码"),
        decl("o_iAlmReaction", "Int", "Unit 的反应：0 步序自己处理，1 中止，2 停止，3 保持"),
        decl("o_diAlmTaskNo", "DInt", "报警关联的任务号"),
        decl("o_diAlmReqId", "DInt", "报警关联的请求编号"),
    ]

    statics = [
        decl("stat_iStep", "Int", "当前步骤", str(st.initial_step)),
        decl("stat_iPrevStep", "Int", "上一扫描周期的步骤", "-1"),
        decl("stat_tonStep", "TON_TIME", "步骤内已经过的时间"),
        decl("stat_tonWait", "TON_TIME", "等待条件的稳定时间"),
        decl("stat_iRet", f"Array[1..{RET_DEPTH}] of Int", "调用返回栈"),
        decl("stat_iRetSp", "Int", "返回栈指针"),
    ]
    statics += [decl(f"stat_v_{name}", typ, f"变量 {name}") for name, typ in st.vars.items()]
    statics += [decl(f"stat_port_{name}", port.type, port.label or name)
                for name, port in st.ports.items() if port.direction == "out"]

    temps = [
        decl("tmp_h_Start", "Bool", "上位机启动的上升沿"), decl("tmp_h_Cancel", "Bool", "取消的上升沿"),
        decl("tmp_h_Reset", "Bool", "复位的上升沿"),
        decl("tmp_bEnter", "Bool", "本扫描周期刚进入当前步骤"), decl("tmp_bJump", "Bool", "本扫描周期已经转移"),
        decl("tmp_bWaitCond", "Bool", "当前步骤的等待条件"), decl("tmp_tWaitPt", "Time", "等待条件的稳定时间"),
        decl("tmp_iNext", "Int", "等待满足后去的步骤"), decl("tmp_bHasNext", "Bool", "当前步骤有后继或返回"),
        decl("tmp_bReturn", "Bool", "等待满足后返回调用方"), decl("tmp_bHasTimeout", "Bool", "当前步骤有超时"),
        decl("tmp_tTimeout", "Time", "当前步骤的超时时间"), decl("tmp_iOnTimeout", "Int", "超时后去的步骤"),
        decl("tmp_bAlmRaise", "Bool", "本扫描周期要产生的报警"), decl("tmp_iAlmStation", "Int", "报警工位"),
        decl("tmp_iAlmComponent", "Int", "报警执行元件"), decl("tmp_iAlmProblem", "Int", "报警问题"),
        decl("tmp_iAlmExtra", "Int", "报警附加码"), decl("tmp_iAlmReaction", "Int", "报警要 Unit 做的反应"),
        decl("tmp_iState", "Int", "单元状态"),
    ]

    body: list[str] = []
    add = body.append
    add("// ===== 1. 上位机命令：上升沿由 Unit 取好 =====")
    for name in HOST_EDGE:
        add(f"#tmp_h_{name} := #i_h_{name};")
    add("")
    add("// ===== 2. Unit 的命令 =====")
    add("IF #i_bAbort THEN")
    add(f"    #stat_iStep := {abort_to};")
    add("END_IF;")
    if st.stop_step is not None:
        add("IF #i_bStop THEN")
        add(f"    #stat_iStep := {st.stop_step};")
        add("END_IF;")
    # 报警把步序从序列中间带走时，返回栈里留着没用掉的返回地址。到了这几个步骤，之前的调用都已经作废
    if ws.coordination:
        body.extend(["IF #i_bResourceLocked THEN",f"    #stat_iStep := {abort_to};",
                     "    #tmp_h_Reset := FALSE;", "    #tmp_h_Start := FALSE;", "END_IF;"])
    landing = sorted({st.initial_step, abort_to} | ({st.stop_step} if st.stop_step is not None else set()))
    add(f"IF {' OR '.join(f'(#stat_iStep = {n})' for n in landing)} THEN")
    add("    #stat_iRetSp := 0;")
    add("END_IF;")
    add("")
    add("// ===== 3. 步序引擎 =====")
    add("#tmp_bAlmRaise := FALSE;")
    add("#tmp_iAlmReaction := 0;")
    engine: list[str] = [
        "#tmp_bEnter := (#stat_iStep <> #stat_iPrevStep);",
        "#stat_iPrevStep := #stat_iStep;",
        "#tmp_bJump := FALSE;", "#tmp_bWaitCond := FALSE;", "#tmp_tWaitPt := T#0ms;",
        "#tmp_iNext := 0;", "#tmp_bHasNext := FALSE;", "#tmp_bReturn := FALSE;",
        "#tmp_bHasTimeout := FALSE;", "#tmp_tTimeout := T#24h;",
    ]
    guarded = sorted({s.step for s in st.steps if s.no_guard} | {st.fault_step})
    if st.guards:
        engine.append(f"IF {' AND '.join(f'(#stat_iStep <> {n})' for n in guarded)} THEN")
        engine += indent(_handlers(st.guards, sc, None, "常驻监视"), 1)
        engine.append("END_IF;")
    engine.append("IF NOT #tmp_bJump THEN")
    engine.append("    CASE #stat_iStep OF")
    for s in sorted(st.steps, key=lambda item: item.step):
        engine += indent(_step_block(s, sc), 1)
    engine.append("    END_CASE;")
    engine.append("END_IF;")
    engine.append("")
    engine.append("// 定时器：进入步骤的那个扫描周期复位")
    engine.append("#stat_tonStep(IN := (NOT #tmp_bEnter) AND (NOT #tmp_bJump), PT := T#24h);")
    engine.append("#stat_tonWait(IN := #tmp_bWaitCond AND (NOT #tmp_bEnter) AND (NOT #tmp_bJump), PT := #tmp_tWaitPt);")
    engine.append("IF (NOT #tmp_bJump) AND #tmp_bHasNext THEN")
    engine.append("    IF #tmp_bWaitCond AND #stat_tonWait.Q THEN")
    then_steps = [s for s in st.steps if s.then]
    if then_steps:
        engine.append("        CASE #stat_iStep OF")
        for s in sorted(then_steps, key=lambda item: item.step):
            engine.append(f"        {s.step}:")
            engine += indent(_stmts(s.then, sc), 3)
        engine.append("        END_CASE;")
    engine.append("        IF #tmp_bReturn THEN")
    engine += indent(_pop(), 3)
    engine.append("        ELSE")
    engine.append("            #stat_iStep := #tmp_iNext;")
    engine.append("            #tmp_bJump := TRUE;")
    engine.append("        END_IF;")
    engine.append("    ELSIF #tmp_bHasTimeout AND (#stat_tonStep.ET >= #tmp_tTimeout) THEN")
    timed = sorted((s for s in st.steps if s.on_timeout is not None), key=lambda item: item.step)
    if timed:
        engine.append("        CASE #stat_iStep OF")
        for s in timed:
            engine.append(f"        {s.step}:")
            engine += indent(
                _alarm(s.on_timeout.alarm, sc, f"步骤 {s.step} {s.name}".rstrip(), s.on_timeout.goto is not None, s.step), 3,
            )
        engine.append("        END_CASE;")
    engine.append("        #stat_iStep := #tmp_iOnTimeout;")
    engine.append("        #tmp_bJump := TRUE;")
    engine.append("    END_IF;")
    engine.append("END_IF;")  # 结束外层的“没有转移且下一步非零”
    add("IF #i_bEnable THEN")
    body += indent(engine, 1)
    add("ELSE")
    add("    // Unit 不允许步序运行：步骤保持，定时器清零")
    add("    #stat_tonStep(IN := FALSE, PT := T#24h);")
    add("    #stat_tonWait(IN := FALSE, PT := T#0ms);")
    add("END_IF;")
    add("")
    if sc.alarms and not has_alarm:
        raise SpecError(
            f"{st.station}: 工站使用了报警，但 af-driver-registry.yaml 缺少 {ALARM_DRIVER} ({ALARM_BLOCK})",
            code="missing_alarm_driver",
            file="af-driver-registry.yaml",
            station=st.station,
        )
    add("// ===== 4. 报警请求 =====")
    add("#o_bAlmRaise := #tmp_bAlmRaise;")
    if sc.alarms:
        add("IF #tmp_bAlmRaise THEN")
        for field in ("Station", "Component", "Problem", "Extra", "Reaction"):
            add(f"    #o_iAlm{field} := #tmp_iAlm{field};")
        add("END_IF;")
    add(f"#o_diAlmTaskNo := {scl(st.task_var, sc) if st.task_var else '0'};")
    add(f"#o_diAlmReqId := {scl(st.request_var, sc) if st.request_var else '0'};")
    add("")
    add("// ===== 5. 输出 =====")
    add("#o_iStep := #stat_iStep;")
    add(f"IF (#stat_iStep = {st.fault_step}) THEN")
    add("    #tmp_iState := 2;")
    add(f"ELSIF (#stat_iStep = {st.initial_step}) THEN")
    add("    #tmp_iState := 0;")
    add("ELSE")
    add("    #tmp_iState := 1;")
    add("END_IF;")
    add("#o_iState := #tmp_iState;")
    members = graph.job_steps(st)
    jobs = [(number, members[name]) for name, number in job_numbers(st).items() if members[name]]
    if jobs:
        add("CASE #stat_iStep OF")
        for number, steps in jobs:
            add(f"    {_ranges(steps)}:")
            add(f"        #o_iJob := {number};")
        add("    ELSE")
        add("        #o_iJob := 1;")
        add("END_CASE;")
    else:
        add("#o_iJob := 1;")
    if st.tool is not None:
        allowed = sorted(s.step for s in st.steps if s.tool_on)
        if not allowed:
            raise SpecError(f"{st.station}: 配了 tool，但没有任何步骤标记 tool_on", code="unused_tool", station=st.station)
        condition = " OR ".join(f"(#stat_iStep = {n})" for n in allowed)
        if st.tool.allow:
            condition = f"({condition}) AND ({scl(st.tool.allow, sc)})"
        add(f"{sc.signal(st.tool.signal)} := ({condition}) AND (#tmp_iState = 1);")
    for name, port in st.ports.items():
        if port.direction == "out":
            add(f"#o_port_{name} := #stat_port_{name};")
    text = logic_block(f'FUNCTION_BLOCK "{names.sequence}"', [
        ("VAR_INPUT", inputs), ("VAR_OUTPUT", outputs), ("VAR", statics), ("VAR_TEMP", temps),
    ], body, "END_FUNCTION_BLOCK")
    return text, sc
