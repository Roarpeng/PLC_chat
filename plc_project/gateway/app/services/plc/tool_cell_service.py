"""Tool-cell interview and offline review through existing Greenfield sessions."""
from dataclasses import asdict
import json
import os

from plc_engine.af.greenfield_ir import GFProject, GFUnit, GFEm, GFStep, GreenfieldIR
from plc_engine.af.greenfield_ports import GreenfieldStage, GreenfieldError
from plc_engine.af.greenfield_validator import validate_ir
from plc_engine.af.greenfield_views import project_views
from plc_engine.af.tool_cell import ToolCell, interview, FIELD_QUESTIONS


def interpret_decisions(cell, text):
    """Ask the configured model for a bounded patch with literal user evidence."""
    from gateway.app.services.plc.greenfield_chat import llm_settings, chat_completion_raw
    if os.environ.get("RESEARCHOS_DISABLE_LLM") == "1":
        return {}, ""
    settings = llm_settings()
    if settings is None:
        return {}, ""
    contract = {
        "battery_on_tool": [True, False], "service_order": [
            ["battery", "attachment"], ["attachment", "battery"]],
        "dispatch": ["per_tool", "batch"], "resume_owner": ["host", "controller"],
    }
    raw, _ = chat_completion_raw([
        {"role": "system", "content": (
            "把用户明确要求的工具单元工艺决定转换为受控增量。只返回 JSON 对象 "
            "{changes:{字段:{value:新值,quote:用户原话连续片段}},reply:简短回复}。"
            "只记录本轮明确确定或更改的决定，提问、假设和未指定的内容返回空 changes。"
            "每条 quote 必须逐字来自本轮用户输入。禁止输出代码、工具调用或其他字段。"
            "问答只依据 current 中已有的决定回答，缺少的工艺资料明确说明尚未提供。"
        )},
        {"role": "user", "content": json.dumps(
            {"allowed": contract, "current": cell.decisions, "message": text}, ensure_ascii=False)},
    ], settings, timeout_s=60, max_tokens=768, json_mode=True)
    parsed = json.loads(raw)
    if not isinstance(parsed, dict) or "changes" not in parsed or set(parsed) - {"changes", "reply"}:
        raise ValueError("模型决定输出字段不合法")
    if not isinstance(parsed.get("reply", ""), str):
        raise ValueError("模型回复必须是文本")
    changes = parsed.get("changes")
    if not isinstance(changes, dict):
        raise ValueError("模型决定输出必须包含 changes 对象")
    facts = {}
    for key, item in changes.items():
        if not isinstance(item, dict) or set(item) != {"quote", "value"} or not isinstance(item.get("quote"), str) or not item["quote"].strip():
            raise ValueError("模型决定缺少原文证据")
        if item["quote"] not in text:
            raise ValueError("模型决定的证据不在本轮原文中")
        facts[key] = item.get("value")
    interview(cell, text, facts)
    return facts, parsed.get("reply", "")


def update(session, text, changes=None, expected=None):
    session.assert_gate("chat")
    before = ToolCell.from_dict(session.ir.tool_cell) if session.ir and session.ir.tool_cell else ToolCell()
    answer = ""
    try:
        cell = interview(before, text, changes, expected)
        if changes is None and session.ir is not None and cell.decisions == before.decisions:
            proposed, answer = interpret_decisions(before, text)
            cell = interview(before, text, proposed, expected)
    except ValueError as exc:
        raise GreenfieldError(str(exc), code="GF_TOOL_CELL_CONFLICT") from exc
    except RuntimeError as exc:
        raise GreenfieldError(str(exc), code="LLM_CALL_FAILED") from exc
    if session.ir is None:
        cell.evidence.insert(0, {"version": 1, "source": "user", "text": text,
                                 "changes": {}, "profile": "kuka-three-docks"})
        session.ir = GreenfieldIR(project=GFProject(name="KukaToolCell", business_label="KUKA 多工具作业单元"))
        session.ir.units = [GFUnit(id="U1", name="KukaToolCell", business_label="KUKA 作业单元")]
        for i, (key, label) in enumerate(cell.resources.items(), 1):
            em_id = f"U1EM{i}"
            session.ir.ems.append(GFEm(id=em_id, unit_id="U1", em_idx=i, name=key, business_label=label))
        for i, name in enumerate(("受理单工具任务", "取工具并确认身份", "进入作业位", "执行并监测",
                                  "等待允许暂停", "服务仲裁", "换电并确认", "换附件并确认",
                                  "等待上位机恢复点", "返回并确认恢复", "作业完成及上位机应答"), 1):
            session.ir.steps.append(GFStep(id=f"U1EM1_S{i*10}", em_id="U1EM1", step_id=i*10,
                                          name=name, transition_condition="FALSE",
                                          next_step_id=(i+1)*10 if i < 11 else 0))
        session.transition_stage(GreenfieldStage.LINKABLE)
    session.ir.tool_cell = asdict(cell)
    session.views = project_views(session.ir)
    session.report = validate_ir(session.ir)
    questions = cell.execution_questions()
    message = (
        f"已建立 KUKA 工艺草案 v{cell.version}，包含机器人、三个工具泊位、作业位、换电位、附件位和上位机。"
        f"本轮更新 {len(cell.evidence[-1]['changes']) if cell.evidence and cell.digest() != before.digest() else 0} 项决定。"
        + ("\n待决定\n" + "\n".join(f"- {q}" for q in questions) if questions else
           "\n调度决定已齐备，可以回放 J07 双请求场景。")
        + "\n现场绑定待确认\n" + "\n".join(f"- {q}" for q in FIELD_QUESTIONS)
    )
    if answer:
        message = answer + "\n\n" + message
    return session.add_message("assistant", "tool_cell", message, {
        "cell": asdict(cell), "hash": cell.digest(),
        "changes": cell.evidence[-1]["changes"] if cell.evidence and cell.digest() != before.digest() else {},
    })
