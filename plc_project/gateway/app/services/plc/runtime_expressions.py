"""监控映射里表达式树的求值（纯函数，不依赖 OPC UA）。

生成器把每个条件、每个动作的值都下发成 JSON 形式的 AST，叶子是变量键。这里用网关手里的实时值
求值，于是蓝图上可以直接显示“这个条件成立吗”“哪一步卡住了、卡在哪个变量上”。

* 步序里的 AND / OR / NOT / 比较与 SCL 语义一致；整数的 ``/`` 是整除。
* 变量没有数据（没订阅、质量坏、没连上）时整棵子树的结果是 None，界面显示为未知，不当成假。
* 时间字面量（T#500ms）与 OPC UA 读回的 Time（timedelta）统一成毫秒再比较。
"""

from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any

_TIME = re.compile(
    r"T#(?:(?P<d>\d+)(?:D|d))?(?:(?P<h>\d+)(?:H|h))?(?:(?P<m>\d+)(?:M|m)(?!S|s))?(?:(?P<s>\d+)(?:S|s))?(?:(?P<ms>\d+)(?:MS|ms))?$"
)


def parse_time_ms(text: str) -> int | None:
    """SCL 时间字面量 → 毫秒；不是时间字面量返回 None。"""
    match = _TIME.match(text.strip())
    if not match or not any(match.groupdict().values()):
        return None
    parts = {key: int(value or 0) for key, value in match.groupdict().items()}
    return ((parts["d"] * 24 + parts["h"]) * 60 + parts["m"]) * 60000 + parts["s"] * 1000 + parts["ms"]


def to_milliseconds(value: Any) -> float | int | None:
    if isinstance(value, dt.timedelta):
        return value / dt.timedelta(milliseconds=1)
    return None


def literal(text: str) -> Any:
    upper = str(text).strip().upper()
    if upper == "TRUE":
        return True
    if upper == "FALSE":
        return False
    millis = parse_time_ms(text)
    if millis is not None:
        return millis
    try:
        return int(text)
    except ValueError:
        return float(text)


def _number(value: Any) -> Any:
    converted = to_milliseconds(value)
    return value if converted is None else converted


def _truth(value: Any) -> bool:
    return bool(value)


MAX_AST_DEPTH = 64

_INVERT_CMP = {
    "=": "<>",
    "<>": "=",
    "<": ">=",
    "<=": ">",
    ">": "<=",
    ">=": "<",
}


def _compare(op: str, left: Any, right: Any) -> bool | None:
    left, right = _number(left), _number(right)
    if isinstance(left, bool) or isinstance(right, bool):
        if not (isinstance(left, bool) and isinstance(right, bool)):
            return None
        if op == "=":
            return left == right
        if op == "<>":
            return left != right
        return None
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        pass
    elif type(left) is not type(right) and not (isinstance(left, str) and isinstance(right, str)):
        # 类型对不上（例如字符串对数字）：无从比较，按未知处理。
        return None
    if op == "=":
        return left == right
    if op == "<>":
        return left != right
    if op == "<":
        return left < right
    if op == "<=":
        return left <= right
    if op == ">":
        return left > right
    if op == ">=":
        return left >= right
    raise ValueError(f"unknown comparison {op}")


def _arith(op: str, left: Any, right: Any) -> Any:
    left, right = _number(left), _number(right)
    if not isinstance(left, (int, float)) or not isinstance(right, (int, float)) or isinstance(left, bool) or isinstance(right, bool):
        return None
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if op == "/":
        if not right:
            return None
        if isinstance(left, int) and isinstance(right, int):
            q = abs(left) // abs(right)
            return -q if (left < 0) ^ (right < 0) else q
        return left / right
    raise ValueError(f"unknown operator {op}")


def evaluate(node: Any, values: dict[str, Any], _depth: int = 0) -> Any:
    """求值；操作数缺失时返回 None（未知）。"""
    if _depth > MAX_AST_DEPTH:
        raise ValueError(f"expression AST exceeds maximum depth ({MAX_AST_DEPTH})")
    kind = node[0]
    if kind == "lit":
        return literal(node[1])
    if kind == "var":
        return values.get(node[1])
    if kind == "un":
        inner = evaluate(node[2], values, _depth + 1)
        if inner is None:
            return None
        if node[1] == "NOT":
            return not _truth(inner)
        if not isinstance(inner, (int, float)) or isinstance(inner, bool):
            return None
        return -inner
    if kind == "pick":
        index = evaluate(node[1], values, _depth + 1)
        if index is None or isinstance(index, bool):
            return None
        try:
            key = str(int(index))
        except (TypeError, ValueError, OverflowError):
            return None
        chosen = node[2].get(key)
        return evaluate(chosen, values, _depth + 1) if chosen is not None else None
    if kind == "bin":
        op = node[1]
        # AND / OR 对“未知”宽容：FALSE AND 未知 仍是 FALSE，TRUE OR 未知 仍是 TRUE。
        if op in ("AND", "OR"):
            left = evaluate(node[2], values, _depth + 1)
            right = evaluate(node[3], values, _depth + 1)
            if op == "AND":
                if left is not None and not _truth(left):
                    return False
                if right is not None and not _truth(right):
                    return False
                return True if left is not None and right is not None else None
            if left is not None and _truth(left):
                return True
            if right is not None and _truth(right):
                return True
            return False if left is not None and right is not None else None
        left = evaluate(node[2], values, _depth + 1)
        right = evaluate(node[3], values, _depth + 1)
        if left is None or right is None:
            return None
        if op in ("=", "<>", "<", "<=", ">", ">="):
            return _compare(op, left, right)
        return _arith(op, left, right)
    raise ValueError(f"unknown node {node[0]}")


def _leaves(node: Any, out: list[str], _depth: int = 0) -> None:
    if _depth > MAX_AST_DEPTH:
        raise ValueError(f"expression AST exceeds maximum depth ({MAX_AST_DEPTH})")
    kind = node[0]
    if kind == "var":
        if node[1] not in out:
            out.append(node[1])
    elif kind == "un":
        _leaves(node[2], out, _depth + 1)
    elif kind == "pick":
        _leaves(node[1], out, _depth + 1)
        for leaf in node[2].values():
            _leaves(leaf, out, _depth + 1)
    elif kind == "bin":
        _leaves(node[2], out, _depth + 1)
        _leaves(node[3], out, _depth + 1)


def leaves(node: Any) -> list[str]:
    """表达式用到的全部变量键，按出现顺序。"""
    out: list[str] = []
    _leaves(node, out)
    return out


def blocking(node: Any, values: dict[str, Any], *, wanted: bool = True, _depth: int = 0) -> list[str]:
    """条件未达成时，让它不成立的叶子变量（按德摩根律穿透 NOT）。"""
    if _depth > MAX_AST_DEPTH:
        raise ValueError(f"expression AST exceeds maximum depth ({MAX_AST_DEPTH})")
    kind = node[0]
    if kind == "un" and node[1] == "NOT":
        return blocking(node[2], values, wanted=not wanted, _depth=_depth + 1)
    if kind == "bin" and node[1] in ("AND", "OR"):
        op = node[1]
        conjunctive = (op == "AND" and wanted) or (op == "OR" and not wanted)
        out: list[str] = []
        if conjunctive:
            for side in (node[2], node[3]):
                value = evaluate(side, values)
                if value is None or _truth(value) != wanted:
                    out += blocking(side, values, wanted=wanted, _depth=_depth + 1)
            return list(dict.fromkeys(out)) or leaves(node)
        for side in (node[2], node[3]):
            out += blocking(side, values, wanted=wanted, _depth=_depth + 1)
        return list(dict.fromkeys(out))
    if kind == "pick":
        out = leaves(node[1])
        index = evaluate(node[1], values)
        if index is not None and not isinstance(index, bool):
            try:
                chosen = node[2].get(str(int(index)))
            except (TypeError, ValueError, OverflowError):
                chosen = None
            if chosen is not None:
                return list(dict.fromkeys(out + blocking(chosen, values, wanted=wanted, _depth=_depth + 1)))
        return leaves(node)
    return leaves(node)


def expected_hints(node: Any, values: dict[str, Any], *, wanted: bool = True, _depth: int = 0) -> dict[str, str]:
    """估算每个阻塞变量被期待的简单状态提示（如 TRUE / FALSE / 目标比较值）。"""
    if _depth > MAX_AST_DEPTH:
        raise ValueError(f"expression AST exceeds maximum depth ({MAX_AST_DEPTH})")
    out: dict[str, str] = {}
    kind = node[0]
    if kind == "var":
        out[node[1]] = "TRUE" if wanted else "FALSE"
        return out
    if kind == "un" and node[1] == "NOT":
        return expected_hints(node[2], values, wanted=not wanted, _depth=_depth + 1)
    if kind == "pick":
        index = evaluate(node[1], values)
        if index is not None and not isinstance(index, bool):
            try:
                chosen = node[2].get(str(int(index)))
            except (TypeError, ValueError, OverflowError):
                chosen = None
            if chosen is not None:
                return expected_hints(chosen, values, wanted=wanted, _depth=_depth + 1)
        return out
    if kind == "bin":
        op = node[1]
        if op in ("AND", "OR"):
            conjunctive = (op == "AND" and wanted) or (op == "OR" and not wanted)
            for side in (node[2], node[3]):
                val = evaluate(side, values)
                if not conjunctive or val is None or _truth(val) != wanted:
                    out.update(expected_hints(side, values, wanted=wanted, _depth=_depth + 1))
            return out
        if op in _INVERT_CMP:
            left, right = node[2], node[3]
            eff_op = op if wanted else _INVERT_CMP[op]
            if left[0] == "var" and right[0] == "lit":
                out[left[1]] = f"{eff_op} {right[1]}"
            elif right[0] == "var" and left[0] == "lit":
                flip_dir = {"<": ">", "<=": ">=", ">": "<", ">=": "<=", "=": "=", "<>": "<>"}[eff_op]
                out[right[1]] = f"{flip_dir} {left[1]}"
    return out


def json_value(value: Any) -> Any:
    """OPC UA 读回的值 → 可 JSON 序列化的值。"""
    if isinstance(value, dt.timedelta):
        millis = to_milliseconds(value)
        return round(millis, 3) if isinstance(millis, float) else millis
    if isinstance(value, dt.datetime):
        return value.isoformat()
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            return None
        return round(value, 6)
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    if isinstance(value, (list, tuple)):
        return [json_value(item) for item in value]
    return str(value)
