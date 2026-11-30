"""Step graph checks: every jump lands somewhere, every step is reachable, no loop without an exit.

只检查结构，不判断工艺是否合理。通过检查不代表逻辑正确，只代表不会跳到不存在的地方。
"""
from __future__ import annotations

from collections import defaultdict

from .spec import SpecError, Station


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

    # 只有真的会报警的工站才需要故障步骤
    raises_alarm = any(h.alarm is not None for h in st.guards) or any(
        s.on_timeout is not None or any(h.alarm is not None for h in s.when) for s in st.steps
    )
    if raises_alarm:
        need(st.fault_step, "fault_step")

    edges: dict[int, set[int]] = defaultdict(set)
    calls: dict[int, str] = {}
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
            guard_targets.add(st.fault_step)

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
            calls[step.step] = step.call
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
                calls[step.step] = handler.call
            if handler.goto is not None:
                edges[step.step].add(need(handler.goto, f"{label} 的 on 处理器", step_no=step.step))
            elif handler.call is None and handler.alarm is not None:
                edges[step.step].add(st.fault_step)
        if step.on_timeout is not None:
            goto = step.on_timeout.goto if step.on_timeout.goto is not None else st.fault_step
            edges[step.step].add(need(goto, f"{label} 的 on_timeout", step_no=step.step))

    reached: set[int] = set()
    frontier = [st.initial_step, *sorted(guard_targets)]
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
    for name in set(calls.values()) | guard_calls:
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
