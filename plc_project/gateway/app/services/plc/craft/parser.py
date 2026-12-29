"""Zero-LLM arrow-flow parser, outcome folding, and gap-scoped local NL node suggester."""
from __future__ import annotations

import json
import re
import uuid
from typing import Any

from .model import normalize_step

_ARROW_SPLIT_RE = re.compile(r"\s*(?:-{1,4}>|→|=>)\s*")
_COMMA_SPLIT_RE = re.compile(r"\s*[，,；;]\s*")

_OUTCOME_TOKENS: dict[str, tuple[str, str]] = {
    "有工具": ("在位=1", "空位禁取"),
    "无工具": ("在位=0", "满位禁放"),
    "已到位": ("到位=1", "动作超时"),
    "未到位": ("到位=0", "动作超时"),
    "ok": ("结果=OK", "检测NG"),
    "ng": ("结果=NG", "检测NG"),
    "满足": ("条件满足", "条件不满足"),
    "不满足": ("条件不满足", "条件不满足"),
}


def fold_outcome_tokens(steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge standalone outcome tokens ('有工具', '无工具', 'OK', 'NG') into previous check node."""
    folded: list[dict[str, Any]] = []
    for step in steps:
        token_key = step["label"].strip().lower()
        outcome = _OUTCOME_TOKENS.get(step["label"].strip()) or _OUTCOME_TOKENS.get(token_key)
        if outcome and folded and folded[-1]["kind"] == "check":
            cond, fail_reason = outcome
            prev = folded[-1]
            if not prev.get("condition"):
                prev["condition"] = f"{cond}（否则:{fail_reason}）"
            continue
        folded.append(step)
    return folded


def parse_arrow_flows(text: str) -> list[dict[str, Any]]:
    """Deterministically parse arrow-chained process descriptions into structured nodes (0ms)."""
    if not text or not text.strip():
        return []
    flows: list[dict[str, Any]] = []
    for idx, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("[工位运行逻辑完整重写"):
            line = re.sub(r"^\[工位运行逻辑完整重写[^\]]*\]\s*", "", line).strip()
            if not line:
                continue
        elif line.startswith("["):
            continue
        if not re.search(r"-{1,4}>|→|=>", line):
            continue
        title = f"流程 {len(flows) + 1}"
        body = line
        if "：" in line or ":" in line:
            sep = "：" if "：" in line else ":"
            head, _, tail = line.partition(sep)
            if head.strip() and len(head.strip()) <= 20 and not re.search(r"-{1,4}>|→|=>", head):
                title = head.strip()
                body = tail.strip()
        raw_parts: list[str] = []
        for chunk in _ARROW_SPLIT_RE.split(body):
            chunk = chunk.strip()
            if not chunk:
                continue
            if len(chunk) > 10 and re.search(r"[，,]", chunk):
                raw_parts.extend(p.strip() for p in _COMMA_SPLIT_RE.split(chunk) if p.strip())
            else:
                raw_parts.append(chunk)
        if len(raw_parts) < 2:
            continue
        first = raw_parts[0]
        if title.startswith("流程 ") and first.startswith(("请求", "当", "取", "放")) and len(first) <= 10:
            title = first
            raw_parts = raw_parts[1:]
        steps: list[dict[str, Any]] = []
        for s_idx, part in enumerate(raw_parts, 1):
            clean_part = part.replace("移动人移动", "机器人移动").replace("快还盘", "快换盘")
            step_payload: dict[str, Any] = {"label": clean_part}
            st_ms, to_ms = extract_ms(clean_part)
            if st_ms is not None:
                step_payload["stable_ms"] = st_ms
            if to_ms is not None:
                step_payload["timeout_ms"] = to_ms
            if st_ms is None and any(k in clean_part for k in ("延时", "保持", "保压", "停留")):
                m_dur = re.search(r"(\d+(?:\.\d+)?)\s*(ms|毫秒|s|秒)", clean_part, re.IGNORECASE)
                if m_dur:
                    val = float(m_dur.group(1))
                    unit = m_dur.group(2).lower()
                    ms = max(100, round(val * (1 if unit in ("ms", "毫秒") else 1000)))
                    step_payload["stable_ms"] = ms
                    step_payload["timeout_ms"] = ms
            steps.append(normalize_step(step_payload, f"f{idx}_s{s_idx}"))
        steps = fold_outcome_tokens(steps)
        flows.append({"id": f"flow_{len(flows) + 1}", "title": title, "steps": steps})
    return flows


def extract_ms(text: str) -> tuple[int | None, int | None]:
    """Parse optional debounce/stable and timeout durations in ms from natural text."""
    stable_ms = None
    timeout_ms = None
    m_st = re.search(r"(?:防抖|稳定|保持)\s*(\d+(?:\.\d+)?)\s*(ms|毫秒|s|秒)", text, re.IGNORECASE)
    if m_st:
        val = float(m_st.group(1))
        stable_ms = round(val * (1000 if m_st.group(2).lower() in ("s", "秒") else 1))
    m_to = re.search(r"(?:超时|时限)\s*(\d+(?:\.\d+)?)\s*(ms|毫秒|s|秒)", text, re.IGNORECASE)
    if m_to:
        val = float(m_to.group(1))
        timeout_ms = round(val * (1000 if m_to.group(2).lower() in ("s", "秒") else 1))
    return stable_ms, timeout_ms


def suggest_nodes_from_text(
    instruction: str,
    *,
    prev_label: str = "",
    next_label: str = "",
    settings: dict[str, Any] | None = None,
    chat_fn: Any = None,
) -> dict[str, Any]:
    """Generate 1–3 structured preview nodes for a single flow gap (never mutates draft)."""
    from gateway.app.services.plc import patch_dsl
    from plc_engine.af.station.spec import SpecError

    text = (instruction or "").strip()
    if not text:
        return {"nodes": [], "source": "empty", "notice": "请输入想插入的动作或检测描述。"}
    try:
        patch_dsl.assert_no_plc_code(text, field_path="suggest_nodes.instruction")
    except ValueError as exc:
        raise SpecError(str(exc), code="codegen_guard_rejected") from exc

    if re.search(r"-{1,4}>|→|=>", text):
        parsed = parse_arrow_flows(f"片段：{text}")
        nodes = parsed[0]["steps"] if parsed else []
        if nodes:
            return {"nodes": nodes[:6], "source": "local_arrow", "notice": "已本地秒拆箭头节点，请核对后确认插入。"}

    stable_ms, timeout_ms = extract_ms(text)

    if settings and chat_fn is not None:
        sys_prompt = (
            "你是工控动作流节点生成器。仅根据前后节点与用户一句话，生成 1 到 3 个结构化流程节点。\n"
            "严禁输出任何 PLC 代码！仅返回严格 JSON：\n"
            '{"nodes": [{"kind": "check|actuate|robot|interlock|delay|fault|process", '
            '"label": "简短中文名", "device_hint": "器件名", "condition": "期望条件或动作", '
            '"stable_ms": 200, "timeout_ms": 5000, "on_fail": "alarm|hold|retry|skip"}]}'
        )
        user_payload = json.dumps(
            {"prev_step": prev_label, "next_step": next_label, "instruction": text},
            ensure_ascii=False,
        )
        try:
            raw, _usage = chat_fn(
                [{"role": "system", "content": sys_prompt}, {"role": "user", "content": user_payload}],
                settings,
                timeout_s=12.0,
                max_tokens=450,
                json_mode=True,
            )
            patch_dsl.assert_no_plc_code(raw or "", field_path="suggest_nodes.llm_raw")
            parsed_json = json.loads(raw or "{}")
            patch_dsl.assert_no_plc_code(parsed_json, field_path="suggest_nodes.llm_json")
        except ValueError as exc:
            raise SpecError(str(exc), code="codegen_guard_rejected") from exc
        except Exception:  # noqa: BLE001
            parsed_json = {}
        raw_nodes = parsed_json.get("nodes") if isinstance(parsed_json, dict) else None
        if isinstance(raw_nodes, list) and raw_nodes:
            nodes = [
                normalize_step(item, f"ai_{uuid.uuid4().hex[:6]}_{idx}")
                for idx, item in enumerate(raw_nodes[:3], 1)
                if isinstance(item, dict) and str(item.get("label") or "").strip()
            ]
            if nodes:
                for n in nodes:
                    if stable_ms is not None and n["stable_ms"] is None:
                        n["stable_ms"] = stable_ms
                    if timeout_ms is not None:
                        n["timeout_ms"] = timeout_ms
                return {"nodes": nodes, "source": "llm", "notice": "已按上下文生成候选节点，请核对后确认插入。"}

    chunks = [c.strip() for c in _COMMA_SPLIT_RE.split(text) if c.strip()][:3]
    nodes = [
        normalize_step(
            {
                "id": f"loc_{uuid.uuid4().hex[:6]}_{i}",
                "label": chunk[:32],
                "condition": chunk[:48],
                "stable_ms": stable_ms,
                "timeout_ms": timeout_ms,
                "on_fail": "hold" if any(k in chunk for k in ("暂停", "人工")) else "alarm",
            },
            f"loc_{i}",
        )
        for i, chunk in enumerate(chunks, 1)
    ]
    return {
        "nodes": nodes,
        "source": "local_rule",
        "notice": "已按本地规则生成预览节点（未等待慢模型），可点击确认插入后微调。",
    }
