"""Versioned tool-cell requirements and deterministic, task-correlated execution."""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any


QUESTIONS = {
    "battery_on_tool": "电池是否在工具上，换电时是否携当前工具到站？",
    "service_order": "双请求到允许暂停点后，先换电还是先换附件？",
    "dispatch": "上位机逐把派工还是整单下发？",
    "resume_owner": "更换完成后的恢复点由谁指定？",
}
FIELD_QUESTIONS = [
    "请提供暂停允许及暂停完成反馈、工具身份与锁紧反馈对应的接口。",
    "请提供换电及附件更换的动作顺序、完成反馈和超时处置。",
    "请提供上位机任务及恢复点报文、机器人有效恢复点清单。",
    "请确认取消、断线重启、临界低电以及末单工具停放策略。",
]


@dataclass
class ToolCell:
    version: int = 1
    schema: str = "tool-cell-1"
    resources: dict[str, str] = field(default_factory=lambda: {
        "robot": "KUKA", "dock_A": "工具休息位 A", "dock_B": "工具休息位 B",
        "dock_C": "工具休息位 C", "work": "作业位", "battery": "换电位",
        "attachment": "附件位", "host": "上位机",
    })
    decisions: dict[str, Any] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict) -> "ToolCell":
        if data.get("schema", "tool-cell-1") != "tool-cell-1":
            raise ValueError("unsupported tool-cell schema")
        cell = cls(
            version=int(data.get("version", 1)), resources=dict(data.get("resources", {})),
            decisions=copy.deepcopy(data.get("decisions", {})),
            evidence=copy.deepcopy(data.get("evidence", [])),
        )
        cell.validate()
        return cell

    def validate(self) -> None:
        allowed = {
            "battery_on_tool": [True, False],
            "service_order": [["battery", "attachment"], ["attachment", "battery"]],
            "dispatch": ["per_tool", "batch"], "resume_owner": ["host", "controller"],
        }
        expected_roles = {"robot", "dock_A", "dock_B", "dock_C", "work", "battery", "attachment", "host"}
        if self.version < 1 or set(self.resources) != expected_roles or any(not isinstance(v, str) or not v for v in self.resources.values()):
            raise ValueError("invalid tool-cell resources or version")
        for key, value in self.decisions.items():
            if key not in allowed or not any(type(value) is type(item) and value == item for item in allowed[key]):
                raise ValueError(f"invalid decision: {key}")

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    def questions(self) -> list[str]:
        return [q for key, q in QUESTIONS.items() if key not in self.decisions]

    def execution_questions(self) -> list[str]:
        missing = self.questions()
        required = {"battery_on_tool": True, "dispatch": "per_tool", "resume_owner": "host"}
        missing += [f"当前执行配置需要 {key}={value}" for key, value in required.items()
                    if key in self.decisions and self.decisions[key] != value]
        return missing


def recognizes(text: str) -> bool:
    text = text.lower()
    return "kuka" in text and "工具" in text and "电池" in text and "附件" in text


def interview(cell: ToolCell, text: str, changes: dict | None = None, expected: str | None = None) -> ToolCell:
    """Apply only explicit supported facts, retaining the exact user wording."""
    if expected is not None and expected != cell.digest():
        raise ValueError("草案版本已变化，请重新审查")
    candidate = copy.deepcopy(cell)
    facts = dict(changes or {})
    if changes is None:
        if re.search(r"电池在工具上|电池随工具", text):
            facts["battery_on_tool"] = True
        if re.search(r"先换电(?:[，,、再 ]|然后)*换附件", text):
            facts["service_order"] = ["battery", "attachment"]
        if re.search(r"先换附件(?:[，,、再 ]|然后)*换电", text):
            facts["service_order"] = ["attachment", "battery"]
        if "逐把" in text:
            facts["dispatch"] = "per_tool"
        if re.search(r"恢复点.{0,6}(?:由上位机|上位机指定)", text):
            facts["resume_owner"] = "host"
        if "电池在作业对象" in text:
            facts["battery_on_tool"] = False
        if "整单下发" in text:
            facts["dispatch"] = "batch"
        if re.search(r"恢复点.{0,6}(?:由PLC|由控制器)", text, re.IGNORECASE):
            facts["resume_owner"] = "controller"
    delta = {key: {"before": cell.decisions.get(key), "after": value}
             for key, value in facts.items() if cell.decisions.get(key) != value}
    candidate.decisions.update(facts)
    candidate.validate()
    if delta:
        candidate.version += 1
        candidate.evidence.append({"version": candidate.version, "source": "user", "text": text, "changes": delta})
    return candidate


@dataclass
class Run:
    phase: str = "idle"
    task: str = ""
    tool: str = ""
    program: str = ""
    pending: list[str] = field(default_factory=list)
    active: str = ""
    point: str = ""
    seen: list[str] = field(default_factory=list)
    served: list[str] = field(default_factory=list)
    fault: str = ""
    trace: list[dict] = field(default_factory=list)


def advance(cell: ToolCell, current: Run, event: dict, points: list[str]) -> Run:
    """One atomic transition. Events identify their task, tool and request sequence."""
    if cell.execution_questions():
        raise ValueError("工艺决定尚未完备")
    state = copy.deepcopy(current)
    kind = event.get("kind")
    task, tool = event.get("task"), event.get("tool")
    value = event.get("value", "")
    if kind == "job":
        if not task or tool not in ("A", "B", "C") or not event.get("program"):
            raise ValueError("任务需要有效任务号、工具和作业号")
        if state.phase != "idle":
            if (task, tool, event["program"]) == (state.task, state.tool, state.program):
                return state
            raise ValueError("当前任务尚未结束")
        if task in state.served:
            raise ValueError("任务已完成")
        state.task, state.tool, state.program = task, tool, event["program"]
        state.phase = "taking"
    else:
        if not state.task or (task, tool) != (state.task, state.tool):
            raise ValueError("任务或工具不匹配")
        if state.phase == "fault":
            raise ValueError("故障状态需要现场对账")
        if kind in ("fault", "disconnect", "cancel"):
            state.phase, state.fault = "fault", str(value or kind)
        elif kind == "request":
            request_id = event.get("request_id")
            if value not in ("battery", "attachment") or not request_id:
                raise ValueError("服务请求需要类型及请求编号")
            if request_id in state.seen:
                return state
            if state.phase not in ("working", "pausing", "service", "await_resume", "returning", "await_robot_resume"):
                raise ValueError("当前状态不接受服务请求")
            state.seen.append(request_id)
            if value not in state.pending:
                state.pending.append(value)
            if state.phase in ("working", "await_resume", "returning", "await_robot_resume"):
                state.phase, state.point = "pausing", ""
        elif kind == "tool_verified" and state.phase == "taking":
            state.phase = "to_work"
        elif kind == "work_ready" and state.phase == "to_work":
            state.phase = "working"
        elif kind == "pause_ack" and state.phase == "pausing":
            state.phase = "service"
        elif kind == "service_start" and state.phase == "service" and not state.active:
            next_service = next((s for s in cell.decisions["service_order"] if s in state.pending), None)
            if value != next_service or not next_service:
                raise ValueError("服务优先级或待办不匹配")
            state.active = value
        elif kind == "service_verified" and state.phase == "service" and state.active:
            if value != state.active:
                raise ValueError("服务确认不匹配")
            state.pending.remove(value)
            state.active = ""
            if not state.pending:
                state.phase = "await_resume"
        elif kind == "pc_resume_point" and state.phase == "await_resume":
            if value not in points:
                raise ValueError("上位机恢复点无效")
            state.point, state.phase = value, "returning"
        elif kind == "returned" and state.phase == "returning" and value == state.point:
            state.phase = "await_robot_resume"
        elif kind == "resumed" and state.phase == "await_robot_resume" and value == state.point:
            state.phase = "working"
        elif kind == "done" and state.phase == "working" and not state.pending:
            state.phase = "completed"
        elif kind == "host_ack" and state.phase == "completed":
            state.served.append(state.task)
            state.phase = "idle"
            state.pending, state.seen, state.point = [], [], ""
        else:
            raise ValueError(f"当前状态 {state.phase} 不接受 {kind}")
    state.trace.append({"kind": kind, "value": value, "task": state.task, "tool": state.tool,
                        "phase": state.phase, "pending": list(state.pending),
                        "active": state.active, "point": state.point})
    return state


def replay(cell: ToolCell, events: list[dict], points: list[str]) -> Run:
    run = Run()
    for event in events:
        run = advance(cell, run, event, points)
    return run


def scenario(cell: ToolCell | None = None) -> list[dict]:
    """Symbolic acknowledgements for J07, provided as an editable test scenario."""
    pairs = [
        ("job", ""), ("tool_verified", ""), ("work_ready", ""),
        ("request", "attachment"), ("request", "battery"), ("pause_ack", ""),
        ("pc_resume_point", "P30"), ("returned", "P30"), ("resumed", "P30"),
        ("done", ""), ("host_ack", ""),
    ]
    order = cell.decisions.get("service_order", ["battery", "attachment"]) if cell else ["battery", "attachment"]
    service_events = [(kind, service) for service in order for kind in ("service_start", "service_verified")]
    pairs[6:6] = service_events
    return [{"kind": kind, "value": value, "task": "J07", "tool": "B", "program": "W1",
             "request_id": f"J07-{value}-1"} for kind, value in pairs]
