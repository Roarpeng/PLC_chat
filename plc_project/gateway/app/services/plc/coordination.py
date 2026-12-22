"""Natural language and engineer proposals share the same typed resource contract."""

from __future__ import annotations

import json
import re

import yaml
from pydantic import BaseModel, Field

from plc_engine.af.methods.resources import catalog
from plc_engine.af.station.coordination import describe
from plc_engine.af.station.spec import SpecError, Workspace

INSTRUCTIONS = """
对明确要求共享互斥区域、资源占用或防干涉的工艺，必须在 spec_patch 顶层给出 coordination。
结构为 {"resources":[{"name":"区域名","members":[{"station":"实例ID","request":["申请步名"],"hold":["占用步名"],"release":{"元件.布尔状态":false}}]}],"timeout_ms":整数,"priority":"listed","recovery":"review_reset"}。
每区至少两个不同实例。按用户声明的优先顺序列出。每个成员只有一个无进入动作的申请步，hold 是按执行顺序列出的一个或多个连续占用步，从申请步的下一步开始。嵌套时 resources 从外向内列出，内层的申请与占用必须全部包含在同一设备的外层 hold 中。每一步只用整数步号或唯一完整步名。释放要求退出占用步且列出的反馈全部符合。只取用户明确说明的反馈极性、顺序、时限。
用户明确要求掉电或重新上电后锁定、复核全部释放反馈并显式复位回待命时，在 coordination 内增加 restart 字段，值为 review_idle。未要求掉电策略则省略该字段。手动干涉仅支持离线推演。执行范围是自动步序，异常全单元中止，人工复核任务与断点后显式复位，只回待命，不自动续作。不能把互斥当作安全功能。条件缺失、需要自动重发动作、或不支持的恢复策略，必须放入 blocking_gaps，不能猜测。没有此类要求则省略 coordination。禁止生成代码或自定义表达式。
"""


def requested(text):
    return bool(
        re.search(
            r"共享(?:区|空间|资源|机构|工装)|独占(?:区|资源)|互斥|资源(?:占用|争用|仲裁|锁)|防干涉|干涉区|异常恢复策略|共用.{0,12}(?:区域|空间|工装|夹具)|掉电|断电恢复|重新上电|exclusive zone|shared resource",
            text or "",
            re.IGNORECASE,
        )
    )


def bind(files, raw, source):
    if not isinstance(raw, dict) or not raw.get("resources"):
        raise SpecError("请明确共享区域的参与实例、申请步、占用步和释放条件")
    policy = json.loads(json.dumps(raw, ensure_ascii=False))
    policy["source"] = source.strip()
    if re.search("掉电|断电恢复|重新上电", source) and not policy.get("restart"):
        raise SpecError("请核对掉电策略，重新启动必须锁定、复核全部退出反馈并显式复位回待命")
    if policy.get("restart") and not re.search(
        "掉电|断电恢复|重新上电|cold start|power cycle", source, re.IGNORECASE
    ):
        raise SpecError("请在工艺依据中明确掉电后复核策略")
    if len(policy["source"]) > 4000:
        raise SpecError("请将资源原句控制在 4000 字内")
    ws = Workspace.from_files(files)
    try:
        for zone in policy["resources"]:
            for m in zone["members"]:
                matches = [s for s in ws.stations.values() if m["station"] in {s.station, s.name}]
                if len(matches) != 1:
                    raise SpecError(f"无法唯一定位资源参与方 {m['station']}")
                st = matches[0]
                m["station"] = st.station
                for key in ("request", "hold"):
                    nums = []
                    for value in m[key]:
                        if type(value) is int:
                            nums.append(value)
                            continue
                        positions = [s.step for s in st.steps if s.name == value]
                        if not positions:
                            raise SpecError(f"{st.station} 的步骤 {value} 缺失，请核对步骤名称或步号")
                        nums.extend(positions)
                    m[key] = list(dict.fromkeys(nums))
    except (KeyError, TypeError, AttributeError) as exc:
        raise SpecError("资源规则缺少设备、申请或占用步骤，请补充后重试") from exc
    cell = yaml.safe_load(files["cell.yaml"])
    cell["coordination"] = policy
    result = {**files, "cell.yaml": yaml.safe_dump(cell, sort_keys=False, allow_unicode=True)}
    Workspace.from_files(result)
    return result


def from_plan(plan, files):
    if not plan.get("coordination"):
        return files
    return bind(files, plan["coordination"], plan.get("coordination_source", ""))


def attach(plan, raw, text):
    policy = raw.get("coordination") if isinstance(raw, dict) else None
    if not policy:
        if requested(text):
            raise SpecError(
                "共享区域规则未完整识别。请补充参与方优先级、申请和占用步骤、释放反馈、超时及中止后的复位策略"
            )
        return plan
    if not requested(text):
        raise SpecError("需求中未找到互斥或资源约束，请明确适用区域")
    if not isinstance(policy, dict):
        raise SpecError("资源规则必须是结构化对象")
    quote = policy.get("source") or text
    if not isinstance(quote, str) or quote not in text:
        raise SpecError("资源约束原句未在工艺要求中找到")
    return {**plan, "coordination": policy, "coordination_source": quote}


class Understand(BaseModel):
    spec_hash: str
    prompt: str = Field(min_length=1, max_length=4000)


def understand(pid, body):
    from . import blueprint_nl
    from . import blueprint_projects as bp

    files = bp.version(pid, body.spec_hash)["files"]
    if bp._read(bp._root(pid) / "head.json")["spec_hash"] != body.spec_hash:
        raise SpecError("当前版本已变化，请刷新")
    settings = blueprint_nl.llm_settings()
    if not settings:
        raise SpecError("模型未配置，可在资源与恢复页选择设备与步骤后提交蓝图草案")
    ws = Workspace.from_files(files)
    devices = {
        sid: {
            "name": dev["label"],
            "steps": {s["number"]: s["label"] for s in dev["steps"]},
            "feedback": list(dev["contacts"]),
        }
        for sid, dev in catalog(ws).items()
        if ws.stations[sid].role != "process"
    }
    try:
        answer, _ = blueprint_nl.chat_completion_raw(
            [
                {
                    "role": "system",
                    "content": INSTRUCTIONS
                    + "现有项目只输出 JSON 对象 coordination 和 blocking_gaps 两个顶层字段，不要包在 spec_patch 中。实例和步号从提供的目录中选择，按整数步号输出。blocking_gaps 为问题字符串数组，未决时只返回问题。",
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {"description": body.prompt, "devices": devices}, ensure_ascii=False
                    ),
                },
            ],
            settings,
            timeout_s=75,
            max_tokens=2500,
            json_mode=True,
        )
        result = json.loads(answer)
        if not isinstance(result, dict):
            raise TypeError
    except Exception as exc:
        raise SpecError("模型未返回有效的资源规则，本次未修改工程") from exc
    if result.get("blocking_gaps"):
        return {
            "questions": [
                str(q.get("question") if isinstance(q, dict) else q)
                for q in result["blocking_gaps"]
            ][:8]
        }
    policy = result.get("coordination")
    if not requested(body.prompt):
        raise SpecError("请明确互斥区或共享资源和参与设备，未生成任何规则")
    files = bind(files, policy, body.prompt)
    parsed = Workspace.from_files(files)
    return {
        "questions": [],
        "spec_hash": body.spec_hash,
        "policy": parsed.coordination.model_dump(exclude_none=True),
        "summary": describe(parsed),
    }
