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


def _has_station_step_pairs(text: str, ws: Workspace | None = None) -> bool:
    """Return True when the text explicitly names at least 2 distinct stations paired with steps."""
    raw = text or ""
    if ws is not None:
        matched_sids: set[str] = set()
        for sid, st in ws.stations.items():
            if st.role == "process":
                continue
            if re.search(rf"(?<![A-Za-z0-9_]){re.escape(sid)}(?![A-Za-z0-9_])", raw, re.IGNORECASE) or (
                st.name and st.name in raw
            ):
                matched_sids.add(sid)
        has_steps = bool(re.search(r"(?:步|步骤|step)\s*\d+|\d+\s*[-→>]+\s*\d+", raw, re.IGNORECASE))
        if len(matched_sids) >= 2 and has_steps:
            return True
    pair_hits = re.findall(
        r"\b(?:ST\d{1,4}|Bay\d+)\b[^；;\n]{0,30}?(?:步|步骤|step)\s*\d+",
        raw,
        re.IGNORECASE,
    )
    return len(pair_hits) >= 2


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
    if not requested(text) and not _has_station_step_pairs(text):
        raise SpecError("需求中未找到互斥或资源约束，请明确适用区域")
    if not isinstance(policy, dict):
        raise SpecError("资源规则必须是结构化对象")
    quote = policy.get("source") or text
    if not isinstance(quote, str) or quote not in text:
        raise SpecError("资源约束原句未在工艺要求中找到")
    return {**plan, "coordination": policy, "coordination_source": quote}


class Understand(BaseModel):
    spec_hash: str
    prompt: str = Field(default="", max_length=4000)
    resources: list[dict] | None = None
    timeout_ms: int = 2000
    priority: str = "listed"
    recovery: str = "review_reset"
    restart: str | None = None
    require_llm: bool = False


def _deterministic_understand(ws: Workspace, devices: dict, body: Understand) -> dict:
    """Build or clarify a shared-zone policy deterministically when LLM is unconfigured."""
    text = (body.prompt or "").strip()
    if body.resources:
        policy: dict = {
            "resources": body.resources,
            "timeout_ms": int(body.timeout_ms or 2000),
            "priority": body.priority or "listed",
            "recovery": body.recovery or "review_reset",
        }
        if body.restart:
            policy["restart"] = body.restart
        return {"policy": policy, "questions": []}

    if not text:
        raise SpecError("请提供资源互斥描述或工站步骤配置")

    # Find mentioned stations in prompt appearance order
    station_hits: list[tuple[int, str]] = []
    for sid in devices:
        st = ws.stations[sid]
        pos = -1
        m_id = re.search(rf"(?<![A-Za-z0-9_]){re.escape(sid)}(?![A-Za-z0-9_])", text, re.IGNORECASE)
        if m_id:
            pos = m_id.start()
        elif st.name and st.name in text:
            pos = text.find(st.name)
        if pos >= 0:
            station_hits.append((pos, sid))
    station_hits.sort(key=lambda item: item[0])
    ordered_sids = [sid for _, sid in station_hits]

    if len(ordered_sids) < 2:
        return {
            "policy": None,
            "questions": [
                "请明确至少两个参与共享区互斥的工站（例如 ST01 与 ST02），并说明各自的申请步、占用步与释放反馈。"
            ],
        }

    # Split prompt into per-station slices based on station hit positions
    members: list[dict] = []
    missing_questions: list[str] = []
    for idx, sid in enumerate(ordered_sids):
        start = station_hits[idx][0]
        end = station_hits[idx + 1][0] if idx + 1 < len(station_hits) else len(text)
        clause = text[start:end]
        st = ws.stations[sid]
        contacts = list(devices[sid]["feedback"])

        req_steps: list[int] = []
        hold_steps: list[int] = []
        m_req = re.search(r"申请(?:步|步骤)?[:：\s]*(\d+)", clause)
        m_hold = re.search(r"(?:占用|保持|执行)(?:步|步骤)?[:：\s]*(\d+(?:\s*[,，、\s]+\s*\d+)*)", clause)
        if m_req:
            req_steps = [int(m_req.group(1))]
        if m_hold:
            hold_steps = [int(x) for x in re.findall(r"\d+", m_hold.group(1))]
        if not req_steps and not hold_steps:
            step_nums = [int(x) for x in re.findall(r"(?:步|步骤|step)\s*(\d+)", clause, re.IGNORECASE)]
            if len(step_nums) >= 2:
                req_steps = [step_nums[0]]
                hold_steps = step_nums[1:]
        if not req_steps:
            # Match step names from this station
            for sno, sname in devices[sid]["steps"].items():
                if sname and sname in clause:
                    if not req_steps:
                        req_steps = [int(sno)]
                    else:
                        hold_steps.append(int(sno))

        # Parse release contacts in clause or full text
        release: dict[str, bool] = {}
        search_scope = clause + "\n" + text
        for ckey in contacts:
            m_rel = re.search(
                rf"(NOT\s+)?{re.escape(ckey)}(?:\s*=\s*(true|false|1|0))?",
                clause,
                re.IGNORECASE,
            )
            if not m_rel:
                m_rel = re.search(
                    rf"(NOT\s+)?{re.escape(ckey)}(?:\s*=\s*(true|false|1|0))?",
                    search_scope,
                    re.IGNORECASE,
                )
            if m_rel:
                neg = bool(m_rel.group(1))
                val_raw = (m_rel.group(2) or "").lower()
                if val_raw in {"false", "0"}:
                    want = False
                elif val_raw in {"true", "1"}:
                    want = True
                else:
                    want = not neg
                release[ckey] = want

        if not release and len(contacts) == 1:
            # Single known contact with explicit release polarity phrase
            if re.search(r"(?:释放|完成|复位|离开|为\s*0|FALSE)", clause, re.IGNORECASE):
                release[contacts[0]] = not bool(re.search(r"(?:为\s*0|FALSE|复位|断开)", clause, re.IGNORECASE))

        if not req_steps or not hold_steps:
            missing_questions.append(f"请明确 {st.name}（{sid}）的申请步号与连续占用步号。")
        if not release:
            avail = ", ".join(contacts[:6]) if contacts else "（无可用布尔反馈）"
            missing_questions.append(f"请明确 {st.name}（{sid}）的释放反馈信号及期望状态（可选：{avail}）。")

        members.append({
            "station": sid,
            "request": req_steps,
            "hold": hold_steps,
            "release": release,
        })

    if missing_questions:
        return {"policy": None, "questions": missing_questions[:8]}

    m_zone = re.search(r"(?:共享区|干涉区|资源区|资源)[：:\s]*[“\"]?([\u4e00-\u9fffA-Za-z0-9_]{2,24})[”\"]?", text)
    zone_name = m_zone.group(1) if m_zone else "共享区域"
    m_to = re.search(r"(\d+(?:\.\d+)?)\s*(ms|毫秒|s|秒)", text, re.IGNORECASE)
    timeout_ms = int(body.timeout_ms or 2000)
    if m_to:
        val = float(m_to.group(1))
        timeout_ms = round(val * (1000 if m_to.group(2).lower() in {"s", "秒"} else 1))
    policy = {
        "resources": [{"name": zone_name, "members": members}],
        "timeout_ms": timeout_ms,
        "priority": body.priority or "listed",
        "recovery": body.recovery or "review_reset",
    }
    if body.restart or re.search(r"掉电|断电恢复|重新上电", text):
        policy["restart"] = body.restart or "review_idle"
    return {"policy": policy, "questions": []}


def understand(pid, body):
    from . import blueprint_nl
    from . import blueprint_projects as bp

    files = bp.version(pid, body.spec_hash)["files"]
    if bp._read(bp._root(pid) / "head.json")["spec_hash"] != body.spec_hash:
        raise SpecError("当前版本已变化，请刷新")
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
    settings = blueprint_nl.llm_settings()
    if not settings:
        if body.require_llm:
            raise SpecError("模型未配置，可在资源与恢复页选择设备与步骤后提交蓝图草案")
        det = _deterministic_understand(ws, devices, body)
        if det["questions"]:
            return {"questions": det["questions"]}
        policy = det["policy"]
        source_text = body.prompt or "共享区域规则"
        files = bind(files, policy, source_text)
        parsed = Workspace.from_files(files)
        return {
            "questions": [],
            "spec_hash": body.spec_hash,
            "policy": parsed.coordination.model_dump(exclude_none=True),
            "summary": describe(parsed),
            "source": "deterministic",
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
    if not requested(body.prompt) and not _has_station_step_pairs(body.prompt, ws):
        raise SpecError("请明确互斥区或共享资源和参与设备，未生成任何规则")
    files = bind(files, policy, body.prompt)
    parsed = Workspace.from_files(files)
    return {
        "questions": [],
        "spec_hash": body.spec_hash,
        "policy": parsed.coordination.model_dump(exclude_none=True),
        "summary": describe(parsed),
    }
