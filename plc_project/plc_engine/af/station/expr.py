"""Step expression language: a small strict subset that maps one-to-one onto SCL.

优先级从低到高：OR、AND、比较、加减、乘除、NOT、括号与引用。
引用形式：``Var``、``Host.X``、``Param.X``、``IO.X``、``Dev.Status``、``Dev[i].Status``。
本模块只负责语法；名字是否存在由调用方传入的解析器判断。
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Protocol

_CMP = {"=", "==", "<>", "!=", "<", "<=", ">", ">="}
_OP = {"&&": "AND", "||": "OR", "==": "=", "!=": "<>"}
_TOKEN = re.compile(
    r"\s*(?:(?P<time>[Tt]#\d+(?:\.\d+)?(?:ms|us|ns|d|h|m|s)(?:_?\d+(?:\.\d+)?(?:ms|us|ns|d|h|m|s))*(?![A-Za-z0-9_]))|(?P<num>\d+(?:\.\d+)?)|(?P<id>[A-Za-z_]\w*)"
    r"|(?P<op><>|<=|>=|==|!=|&&|\|\||[-+*/()<>=!,.\[\]]))"
)


class ExprError(ValueError):
    """The expression text is not valid step language."""


class Resolver(Protocol):
    def ref(self, name: str, index: str | None, member: str | None, write: bool) -> str: ...


class _Parser:
    def __init__(self, text: str) -> None:
        text = text.strip()
        self.text = text
        self.toks: list[tuple[str, str]] = []
        pos = 0
        while pos < len(text):
            match = _TOKEN.match(text, pos)
            if not match:
                raise ExprError(f"表达式里有无法识别的字符（位置 {pos}）：{text}")
            pos = match.end()
            if match.lastgroup:
                # 取命名分组本身；group(0) 会把前面的空白一起带进来
                self.toks.append((match.lastgroup, match.group(match.lastgroup)))
        self.toks.append(("eof", ""))
        self.i = 0

    def _peek(self) -> tuple[str, str]:
        return self.toks[self.i]

    def _take(self) -> tuple[str, str]:
        tok = self.toks[self.i]
        self.i += 1
        return tok

    def _is_op(self, *ops: str) -> bool:
        kind, value = self._peek()
        return kind == "op" and value in ops

    def _is_word(self, *words: str) -> bool:
        kind, value = self._peek()
        return kind == "id" and value.upper() in words

    def _expect_op(self, op: str) -> None:
        if not self._is_op(op):
            raise ExprError(f"表达式缺少 {op!r}：{self.text}")
        self.i += 1

    def parse(self) -> tuple:
        node = self._or()
        if self._peek()[0] != "eof":
            raise ExprError(f"表达式后面多出内容 {self._peek()[1]!r}：{self.text}")
        return node

    def _binary(self, sub, ops: tuple[str, ...], words: tuple[str, ...], word_op: str) -> tuple:
        node = sub()
        while True:
            if self._is_op(*ops):
                value = self._take()[1]
                op = _OP.get(value, value)
            elif self._is_word(*words):
                self.i += 1
                op = word_op
            else:
                return node
            node = ("bin", op, node, sub())

    def _or(self) -> tuple:
        return self._binary(self._and, ("||",), ("OR",), "OR")

    def _and(self) -> tuple:
        return self._binary(self._cmp, ("&&",), ("AND",), "AND")

    def _cmp(self) -> tuple:
        node = self._add()
        if self._is_op(*_CMP):
            value = self._take()[1]
            node = ("bin", _OP.get(value, value), node, self._add())
        return node

    def _add(self) -> tuple:
        return self._binary(self._mul, ("+", "-"), (), "+")

    def _mul(self) -> tuple:
        return self._binary(self._unary, ("*", "/"), (), "*")

    def _unary(self) -> tuple:
        if self._is_op("!") or self._is_word("NOT"):
            self.i += 1
            return ("un", "NOT", self._unary())
        if self._is_op("-"):
            self.i += 1
            return ("un", "-", self._unary())
        return self._primary()

    def _primary(self) -> tuple:
        kind, value = self._peek()
        if kind == "op" and value == "(":
            self.i += 1
            node = self._or()
            self._expect_op(")")
            return node
        if kind in ("num", "time"):
            self.i += 1
            return ("lit", value)
        if kind == "id":
            upper = value.upper()
            if upper in ("AND", "OR", "NOT"):
                raise ExprError(f"关键字 {value} 不能作为变量名：{self.text}")
            self.i += 1
            if upper in ("TRUE", "FALSE"):
                return ("lit", upper)
            index = None
            if self._is_op("["):
                self.i += 1
                index = self._or()
                self._expect_op("]")
            member = None
            if self._is_op("."):
                self.i += 1
                next_kind, next_value = self._take()
                if next_kind != "id":
                    raise ExprError(f"点号后面应该是名称：{self.text}")
                member = next_value
            return ("ref", value, index, member)
        raise ExprError(f"表达式缺少操作数：{self.text}")


@lru_cache(maxsize=4096)
def parse(text: str) -> tuple:
    """Parse expression text into a hashable AST tuple; results are cached."""
    return _Parser(text).parse()


def iter_refs(node: tuple):
    """Yield every ``(name, index_node, member)`` reference tuple in AST order."""
    kind = node[0]
    if kind == "ref":
        if node[2] is not None:
            yield from iter_refs(node[2])
        yield (node[1], node[2], node[3])
    elif kind == "un":
        yield from iter_refs(node[2])
    elif kind == "bin":
        yield from iter_refs(node[2])
        yield from iter_refs(node[3])


def to_scl(node: tuple, resolver: Resolver, write: bool = False) -> str:
    """Compile an AST to an SCL operand; ``write=True`` allows output references left of ``:=``."""
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "ref":
        index = to_scl(node[2], resolver) if node[2] is not None else None
        return resolver.ref(node[1], index, node[3], write)
    if kind == "un":
        inner = to_scl(node[2], resolver, write)
        return f"NOT ({inner})" if node[1] == "NOT" else f"-({inner})"
    _, op, left, right = node
    return f"({to_scl(left, resolver, write)} {op} {to_scl(right, resolver, write)})"
