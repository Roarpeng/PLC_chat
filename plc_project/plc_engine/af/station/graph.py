"""Step graph checks: every jump lands somewhere, every step is reachable, no loop without an exit.

只检查结构，不判断工艺是否合理。通过检查不代表逻辑正确，只代表不会跳到不存在的地方。
"""
from __future__ import annotations

from collections import defaultdict

from .spec import AlarmRef, SpecError, Station, alarm_reaction


def has_fault_step(st: Station) -> bool:
    """只有真的会报警的工站才写故障步骤。没有故障步骤时，中止的落点是初始步骤。"""
    return any(step.step == st.fault_step for step in st.steps)


def alarm_target(st: Station, alarm: AlarmRef, explicit_target: bool, own_step: int | None = None) -> int | None:
    """Step an alarm sends the sequence to when the handler names no target: fault, stop, or stay (hold)."""
    reaction = alarm_reaction(alarm, explicit_target)
    if reaction == "abort":
        return st.fault_step
    if reaction == "stop":
        return st.stop_step
    return own_step


def _successors(st: Station) -> dict[int, set[int]]:
    """Every step a step can hand control to, calls included. Assumes ``check_graph`` passed."""
    edges: dict[int, set[int]] = defaultdict(set)
    for step in st.steps:
        if step.call:
            edges[step.step].add(st.sequences[step.call])
            if step.next is not None:
                edges[step.step].add(step.next)
            continue
        if step.return_:
            continue
        if step.next is not None:
            edges[step.step].add(step.next)
        for handler in step.when:
            explicit = handler.goto is not None or handler.call is not None
            if handler.call:
                edges[step.step].add(st.sequences[handler.call])
                ret = handler.return_ if handler.return_ is not None else step.next
                if ret is not None:
                    edges[step.step].add(ret)
            if handler.goto is not None:
                edges[step.step].add(handler.goto)
            elif handler.alarm is not None:
                target = alarm_target(st, handler.alarm, explicit)
                if target is not None:
                    edges[step.step].add(target)
        if step.on_timeout is not None:
            timeout = step.on_timeout
            target = timeout.goto if timeout.goto is not None else alarm_target(st, timeout.alarm, False)
            if target is not None:
                edges[step.step].add(target)
    return edges


def path_steps(st: Station, entry: int) -> list[int]:
    """Steps on the way from ``entry`` back to the initial step, the initial step itself excluded."""
    edges = _successors(st)
    known = {step.step for step in st.steps}
    seen: set[int] = set()
    todo = [entry]
    while todo:
        node = todo.pop()
        if node in seen or node == st.initial_step or node not in known:
            continue
        seen.add(node)
        todo.extend(edges.get(node, ()))
    return sorted(seen)


def job_steps(st: Station) -> dict[str, list[int]]:
    """Which steps belong to which sequence. Steps of the main flow belong to none of them."""
    steps = {step.step: step for step in st.steps}

    def walk(entry: int, skip: set[int]) -> set[int]:
        seen: set[int] = set()
        todo = [entry]
        while todo:
            node = todo.pop()
            if node in seen or node in skip or node not in steps:
                continue
            seen.add(node)
            step = steps[node]
            if step.return_:
                continue
            # 调用别的序列时不跟进去，只跟到返回后的步骤
            if step.next is not None:
                todo.append(step.next)
            for handler in step.when:
                if handler.goto is not None:
                    todo.append(handler.goto)
                if handler.call is not None:
                    ret = handler.return_ if handler.return_ is not None else step.next
                    if ret is not None:
                        todo.append(ret)
            if step.on_timeout is not None and step.on_timeout.goto is not None:
                todo.append(step.on_timeout.goto)
        return seen

    owned = walk(st.initial_step, set()) | {st.fault_step}
    for guard in st.guards:
        if guard.goto is not None:
            owned |= walk(guard.goto, set())
        if guard.return_ is not None:
            owned |= walk(guard.return_, set())
    result: dict[str, list[int]] = {}
    for name, entry in st.sequences.items():
        members = walk(entry, owned)
        result[name] = sorted(members)
        owned |= members
    return result


def _strongly_connected(nodes: list[int], edges: dict[int, set[int]]) -> list[list[int]]:
    """Iterative Tarjan; recursion would risk the interpreter limit on long sequences."""
    index: dict[int, int] = {}
    low: dict[int, int] = {}
    on_stack: set[int] = set()
    stack: list[int] = []
    groups: list[list[int]] = []
    counter = 0
    for root in nodes:
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work: list[tuple[int, iter]] = [(root, iter(sorted(edges.get(root, ()))))]
        while work:
            node, neighbours = work[-1]
            descended = False
            for nxt in neighbours:
                if nxt not in index:
                    index[nxt] = low[nxt] = counter
                    counter += 1
                    stack.append(nxt)
                    on_stack.add(nxt)
                    work.append((nxt, iter(sorted(edges.get(nxt, ())))))
                    descended = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                group = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    group.append(member)
                    if member == node:
                        break
                groups.append(group)
    return groups


def check_graph(st: Station, file: str = "") -> None:
    where = st.station
    station_file = file or f"stations/{where}.yaml"

    def fail(message: str, *, code: str, step_no: int | None = None) -> None:
        raise SpecError(
            message,
            code=code,
            file=station_file,
            station=where,
            step=step_no,
        )

    steps: dict[int, object] = {}
    for step in st.steps:
        if step.step in steps:
            fail(f"{where}: 步骤号 {step.step} 重复", code="duplicate_step", step_no=step.step)
        steps[step.step] = step

    def need(target: int | None, what: str, *, step_no: int | None = None) -> int:
        if target is None:
            fail(f"{where}: {what} 没有给目标步骤", code="dangling_step", step_no=step_no)
        if target not in steps:
            fail(f"{where}: {what} 指向不存在的步骤 {target}", code="dangling_step", step_no=step_no)
        return target

    need(st.initial_step, "initial_step")
    for name, entry in st.sequences.items():
        need(entry, f"序列 {name}")

    # 每条没有写去向的报警按它的反应决定落点：abort 去故障步骤，stop 去停止步骤，hold 停在原地
    reactions: list[tuple[str, int | None]] = []
    for guard in st.guards:
        if guard.alarm is not None:
            reactions.append((alarm_reaction(guard.alarm, guard.goto is not None or guard.call is not None), None))
    for s in st.steps:
        for handler in s.when:
            if handler.alarm is not None:
                explicit = handler.goto is not None or handler.call is not None
                reactions.append((alarm_reaction(handler.alarm, explicit), s.step))
        if s.on_timeout is not None:
            reactions.append((alarm_reaction(s.on_timeout.alarm, s.on_timeout.goto is not None), s.step))
    # 只有真的会中止的工站才需要故障步骤
    if any(reaction == "abort" for reaction, _ in reactions):
        need(st.fault_step, "fault_step")
    if st.stop_step is not None:
        need(st.stop_step, "stop_step")
    for reaction, step_no in reactions:
        if reaction == "stop" and st.stop_step is None:
            fail(
                f"{where}: 有报警的 reaction 是 stop，工站必须用 stop_step 给出停止路径的入口",
                code="missing_stop_step", step_no=step_no,
            )

    edges: dict[int, set[int]] = defaultdict(set)
    calls: set[str] = set()
    guard_calls: set[str] = set()
    guard_targets: set[int] = set()
    for index, guard in enumerate(st.guards, 1):
        if guard.call is not None:
            if guard.call not in st.sequences:
                fail(f"{where}: 常驻监视第 {index} 条调用的序列 {guard.call} 没有定义", code="dangling_sequence")
            if guard.return_ is None:
                fail(
                    f"{where}: 常驻监视调用 {guard.call} 时，序列必须已定义，并且要有 return",
                    code="guard_call_missing_return",
                )
            need(guard.return_, f"常驻监视第 {index} 条调用 {guard.call} 后的返回步骤")
            guard_calls.add(guard.call)
            guard_targets.add(st.sequences[guard.call])
            guard_targets.add(guard.return_)
        if guard.goto is not None:
            guard_targets.add(need(guard.goto, f"常驻监视第 {index} 条的 goto"))
        elif guard.call is None and guard.alarm is not None:
            target = alarm_target(st, guard.alarm, False)
            if target is not None:
                guard_targets.add(target)

    for step in st.steps:
        label = f"步骤 {step.step}"
        if step.return_ and step.call:
            fail(f"{where}: {label} 不能同时是调用和返回", code="invalid_step", step_no=step.step)
        if step.call:
            if step.call not in st.sequences:
                fail(f"{where}: {label} 调用的序列 {step.call} 没有定义", code="dangling_sequence", step_no=step.step)
            if step.when or step.wait is not None:
                fail(f"{where}: {label} 是调用步骤，不能带 when 或 wait", code="invalid_step", step_no=step.step)
            need(step.next, f"{label} 的返回步骤", step_no=step.step)
            edges[step.step].add(st.sequences[step.call])
            edges[step.step].add(step.next)  # 序列返回后控制流回到这里
            calls.add(step.call)
            continue
        if step.return_:
            continue
        if step.next is not None:
            edges[step.step].add(need(step.next, f"{label} 的 next", step_no=step.step))
        for handler in step.when:
            if handler.call:
                if handler.call not in st.sequences:
                    fail(f"{where}: {label} 调用的序列 {handler.call} 没有定义", code="dangling_sequence", step_no=step.step)
                ret = handler.return_ if handler.return_ is not None else step.next
                need(ret, f"{label} 调用 {handler.call} 后的返回步骤", step_no=step.step)
                edges[step.step].add(st.sequences[handler.call])
                edges[step.step].add(ret)
                calls.add(handler.call)
            if handler.goto is not None:
                edges[step.step].add(need(handler.goto, f"{label} 的 on 处理器", step_no=step.step))
            elif handler.call is None and handler.alarm is not None:
                target = alarm_target(st, handler.alarm, False)
                if target is not None:
                    edges[step.step].add(target)
        if step.on_timeout is not None:
            timeout = step.on_timeout
            goto = timeout.goto if timeout.goto is not None else alarm_target(st, timeout.alarm, False)
            # hold 的超时报警停在原地，没有去向
            if goto is not None:
                edges[step.step].add(need(goto, f"{label} 的 on_timeout", step_no=step.step))

    # Unit 的 Abort、Stop 及 PackML 状态钩子会把步序带到对应步骤，所以即使没有报警指向也算走得到
    forced = [
        n
        for n in (
            st.fault_step,
            st.stop_step,
            st.reset_step,
            st.start_step,
            st.hold_step,
            st.suspend_step,
            st.complete_step,
        )
        if n is not None and n in steps
    ]
    reached: set[int] = set()
    frontier = [st.initial_step, *sorted(guard_targets), *forced]
    while frontier:
        node = frontier.pop()
        if node in reached:
            continue
        reached.add(node)
        frontier.extend(edges.get(node, ()))
    unreachable = sorted(set(steps) - reached)
    if unreachable:
        fail(f"{where}: 步骤 {unreachable} 从初始步骤走不到", code="unreachable_step", step_no=unreachable[0])

    # 每个返回步骤都必须在某个被调用的序列里，否则返回时栈是空的。
    returns_reachable: set[int] = set()
    for name in calls | guard_calls:
        seen: set[int] = set()
        todo = [st.sequences[name]]
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            if steps[node].return_:
                returns_reachable.add(node)
                continue
            todo.extend(edges.get(node, ()))
    for step in st.steps:
        if step.return_ and step.step not in returns_reachable:
            fail(f"{where}: 返回步骤 {step.step} 不在任何被调用的序列里", code="orphan_return", step_no=step.step)

    for group in _strongly_connected(sorted(steps), edges):
        members = set(group)
        looping = len(group) > 1 or group[0] in edges.get(group[0], ())
        # 回到空闲步骤的循环是状态机的常态，比如 空闲、作业、空闲
        idle_cycle = st.initial_step in members
        if looping and not idle_cycle and all(nxt in members for node in group for nxt in edges.get(node, ())):
            fail(f"{where}: 步骤 {sorted(group)} 构成一个没有出口的循环", code="loop_without_exit", step_no=sorted(group)[0])

    # hold 只在 Execute 里有意义。故障恢复路径和停止路径上的步骤不在 Execute 里执行，Unit 不会接受那里发出的 Hold
    off_production: set[int] = set()
    if st.fault_step in steps:
        off_production |= set(path_steps(st, st.fault_step))
    if st.stop_step is not None:
        off_production |= set(path_steps(st, st.stop_step))
    for reaction, step_no in reactions:
        if reaction != "hold":
            continue
        if step_no is None:
            exposed = sorted(n for n in off_production if not steps[n].no_guard)
            if exposed:
                fail(
                    f"{where}: 常驻监视里有 reaction 为 hold 的报警，但故障恢复或停止路径上的步骤 {exposed} 没有标 no_guard。hold 只能在生产步骤里用",
                    code="hold_outside_production", step_no=exposed[0],
                )
        elif step_no in off_production:
            fail(
                f"{where}: 步骤 {step_no} 在故障恢复或停止路径上，这里的报警不能用 hold",
                code="hold_outside_production", step_no=step_no,
            )
