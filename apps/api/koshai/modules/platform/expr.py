"""The workflow expression language and parameter templates.

Conditions (``trigger.where``, ``step.when``, ``branch``) are written in a deliberately
tiny language:

    event.payload.total_minor > 5000000 and event.payload.source_type == "bill"
    steps.check.output.result == true or event.payload.entry_type in ["adjustment", "accrual"]
    not (event.payload.amount_minor <= 100000)

* Values: integers, decimals, quoted strings, ``true`` / ``false`` / ``null``, lists of literals,
  and *paths* rooted at ``event`` or ``steps``.
* Operators: ``== != < <= > >=``, ``in`` / ``not in``, ``and`` / ``or`` / ``not``, parentheses.

Nothing else exists. There are no function calls, no attribute access (a path is a chain of
dictionary lookups on JSON data — never ``getattr``), no arithmetic, no assignment. The
source is tokenised and parsed here into a small AST of tuples and walked by
:func:`evaluate`; Python's ``eval`` / ``compile`` / ``ast`` are never involved. Size, depth
and node-count limits make hostile input cheap to reject.

Every failure — at parse or at evaluation time — is an :class:`ExprError`. Nothing else is
ever raised for any input.

Templates (``"Bill of {{ event.payload.total_minor | inr }} posted"``) substitute paths only.
The filter allow-list is ``inr`` (paise → ``₹1,23,456.00``), ``upper`` and ``lower``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from koshai.core.money import MAX_MINOR, format_inr

MAX_SOURCE_CHARS = 2000
MAX_TOKENS = 400
MAX_DEPTH = 16
MAX_NODES = 200
MAX_LIST_ITEMS = 50
MAX_STRING_CHARS = 200
MAX_PATH_SEGMENTS = 8
MAX_TEMPLATE_CHARS = 4000
MAX_TEMPLATE_SLOTS = 20
MAX_RENDERED_CHARS = 8000

ROOTS = ("event", "steps")
FILTERS = ("inr", "upper", "lower")
_KEYWORDS = frozenset({"and", "or", "not", "in", "true", "false", "null"})
_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_]*\Z")


class ExprError(ValueError):
    """The one error this module raises: the expression or template is not acceptable."""


# ---------------------------------------------------------------------------------------
# AST. Nodes are plain tuples: cheap, immutable, trivially serialisable.
#   ("lit", value) | ("list", (values...)) | ("path", ("event", "payload", "x"))
#   ("not", node) | ("and", left, right) | ("or", left, right)
#   ("cmp", op, left, right)      op in == != < <= > >= in not_in
# ---------------------------------------------------------------------------------------
Node = tuple[Any, ...]


@dataclass(frozen=True, slots=True)
class _Token:
    kind: str  # "num" | "str" | "ident" | "op" | "end"
    value: Any
    pos: int


_TOKEN = re.compile(
    r"""
    (?P<ws>[ \t\r\n]+)
  | (?P<num>-?\d[\d_]*(?:\.\d+)?)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>==|!=|<=|>=|<|>|\(|\)|\[|\]|,|\.)
  | (?P<dq>"(?:[^"\\\n]|\\["\\])*")
  | (?P<sq>'(?:[^'\\\n]|\\['\\])*')
    """,
    re.VERBOSE,
)


def _tokenise(source: str) -> list[_Token]:
    if not isinstance(source, str):
        raise ExprError("an expression must be text")
    if len(source) > MAX_SOURCE_CHARS:
        raise ExprError(f"expression is longer than {MAX_SOURCE_CHARS} characters")
    tokens: list[_Token] = []
    pos = 0
    while pos < len(source):
        match = _TOKEN.match(source, pos)
        if match is None:
            raise ExprError(f"unexpected character {source[pos]!r} at position {pos}")
        kind = match.lastgroup or ""
        text = match.group(0)
        if kind == "num":
            tokens.append(_Token("num", _number(text, pos), pos))
        elif kind == "ident":
            if text.startswith("_") or "__" in text:
                raise ExprError(f"names may not start with or contain double underscores ({text!r})")
            tokens.append(_Token("ident", text, pos))
        elif kind == "op":
            tokens.append(_Token("op", text, pos))
        elif kind in ("dq", "sq"):
            body = text[1:-1].replace("\\" + text[0], text[0]).replace("\\\\", "\\")
            if len(body) > MAX_STRING_CHARS:
                raise ExprError(f"string literal is longer than {MAX_STRING_CHARS} characters")
            tokens.append(_Token("str", body, pos))
        pos = match.end()
        if len(tokens) > MAX_TOKENS:
            raise ExprError("expression has too many terms")
    tokens.append(_Token("end", None, len(source)))
    return tokens


def _number(text: str, pos: int) -> int | Decimal:
    cleaned = text.replace("_", "")
    try:
        value: int | Decimal = Decimal(cleaned) if "." in cleaned else int(cleaned)
    except (InvalidOperation, ValueError) as exc:  # pragma: no cover - the token regex prevents this
        raise ExprError(f"bad number at position {pos}") from exc
    if abs(value) > MAX_MINOR:
        raise ExprError("number is out of range")
    return value


class _Parser:
    def __init__(self, tokens: list[_Token]) -> None:
        self._tokens = tokens
        self._i = 0
        self._nodes = 0

    # -- helpers -----------------------------------------------------------------------
    @property
    def _tok(self) -> _Token:
        return self._tokens[self._i]

    def _advance(self) -> _Token:
        token = self._tokens[self._i]
        self._i += 1
        return token

    def _is(self, kind: str, value: Any = None) -> bool:
        token = self._tok
        return token.kind == kind and (value is None or token.value == value)

    def _expect(self, kind: str, value: Any = None) -> _Token:
        if not self._is(kind, value):
            raise ExprError(f"expected {value or kind} at position {self._tok.pos}")
        return self._advance()

    def _node(self, *parts: Any) -> Node:
        self._nodes += 1
        if self._nodes > MAX_NODES:
            raise ExprError("expression is too large")
        return tuple(parts)

    @staticmethod
    def _deeper(depth: int) -> int:
        if depth >= MAX_DEPTH:
            raise ExprError(f"expression is nested deeper than {MAX_DEPTH} levels")
        return depth + 1

    # -- grammar -----------------------------------------------------------------------
    def parse(self) -> Node:
        node = self._or(0)
        if not self._is("end"):
            raise ExprError(f"unexpected {self._tok.value!r} at position {self._tok.pos}")
        return node

    def _or(self, depth: int) -> Node:
        depth = self._deeper(depth)
        node = self._and(depth)
        while self._is("ident", "or"):
            self._advance()
            node = self._node("or", node, self._and(depth))
        return node

    def _and(self, depth: int) -> Node:
        node = self._not(depth)
        while self._is("ident", "and"):
            self._advance()
            node = self._node("and", node, self._not(depth))
        return node

    def _not(self, depth: int) -> Node:
        if self._is("ident", "not"):
            self._advance()
            return self._node("not", self._not(self._deeper(depth)))
        return self._comparison(depth)

    def _comparison(self, depth: int) -> Node:
        left = self._operand(depth)
        token = self._tok
        if token.kind == "op" and token.value in ("==", "!=", "<", "<=", ">", ">="):
            self._advance()
            return self._node("cmp", token.value, left, self._operand(depth))
        if self._is("ident", "in"):
            self._advance()
            return self._node("cmp", "in", left, self._operand(depth))
        if self._is("ident", "not"):
            self._advance()
            self._expect("ident", "in")
            return self._node("cmp", "not_in", left, self._operand(depth))
        return left

    def _operand(self, depth: int) -> Node:
        token = self._tok
        if token.kind in ("num", "str"):
            self._advance()
            return self._node("lit", token.value)
        if token.kind == "op" and token.value == "(":
            self._advance()
            node = self._or(depth)
            self._expect("op", ")")
            return node
        if token.kind == "op" and token.value == "[":
            return self._list()
        if token.kind == "ident":
            if token.value in ("true", "false", "null"):
                self._advance()
                return self._node("lit", {"true": True, "false": False, "null": None}[token.value])
            if token.value in _KEYWORDS:
                raise ExprError(f"unexpected {token.value!r} at position {token.pos}")
            return self._path()
        raise ExprError(f"unexpected {'end of expression' if token.kind == 'end' else repr(token.value)} "
                        f"at position {token.pos}")

    def _list(self) -> Node:
        self._expect("op", "[")
        items: list[Any] = []
        while not self._is("op", "]"):
            token = self._advance()
            if token.kind in ("num", "str"):
                items.append(token.value)
            elif token.kind == "ident" and token.value in ("true", "false", "null"):
                items.append({"true": True, "false": False, "null": None}[token.value])
            else:
                raise ExprError(f"lists may only contain literals (position {token.pos})")
            if len(items) > MAX_LIST_ITEMS:
                raise ExprError(f"lists are limited to {MAX_LIST_ITEMS} items")
            if not self._is("op", "]"):
                self._expect("op", ",")
        self._expect("op", "]")
        return self._node("list", tuple(items))

    def _path(self) -> Node:
        first = self._advance()
        if first.value not in ROOTS:
            raise ExprError(f"unknown name {first.value!r}: values come from 'event' or 'steps'")
        segments = [first.value]
        while self._is("op", "."):
            self._advance()
            token = self._tok
            if token.kind != "ident" or token.value in _KEYWORDS:
                raise ExprError(f"expected a field name at position {token.pos}")
            self._advance()
            segments.append(token.value)
            if len(segments) > MAX_PATH_SEGMENTS:
                raise ExprError(f"paths are limited to {MAX_PATH_SEGMENTS} segments")
        if self._is("op", "("):
            raise ExprError("function calls are not part of this language")
        return self._node("path", tuple(segments))


def parse(source: str) -> Node:
    """Parse an expression into its AST, or raise :class:`ExprError`."""
    try:
        tokens = _tokenise(source)
        if len(tokens) == 1:
            raise ExprError("the expression is empty")
        return _Parser(tokens).parse()
    except ExprError:
        raise
    except RecursionError as exc:  # pragma: no cover - depth limits make this unreachable
        raise ExprError("expression is nested too deeply") from exc


# ---------------------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------------------


def lookup(context: Mapping[str, Any], segments: tuple[str, ...]) -> Any:
    """Walk dictionaries only. A missing key (or a non-dictionary on the way) yields ``None``."""
    node: Any = context
    for segment in segments:
        if not isinstance(node, Mapping):
            return None
        node = node.get(segment)
    return node


def _comparable(value: Any) -> tuple[str, Any] | None:
    """Normalise to (kind, value) for ordering; ``None`` when the value has no ordering."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | Decimal):
        return ("n", Decimal(value))
    if isinstance(value, str):
        return ("s", value)
    return None


def _equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    a, b = _comparable(left), _comparable(right)
    if a is not None and b is not None:
        return a == b
    return left is None and right is None


def _evaluate(node: Node, context: Mapping[str, Any]) -> Any:
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "list":
        return list(node[1])
    if kind == "path":
        value = lookup(context, node[1])
        return value if not isinstance(value, float) else None  # floats never carry meaning here
    if kind == "not":
        return _evaluate(node[1], context) is not True
    if kind == "and":
        return _evaluate(node[1], context) is True and _evaluate(node[2], context) is True
    if kind == "or":
        return _evaluate(node[1], context) is True or _evaluate(node[2], context) is True
    if kind == "cmp":
        op = node[1]
        left, right = _evaluate(node[2], context), _evaluate(node[3], context)
        if op == "==":
            return _equal(left, right)
        if op == "!=":
            return not _equal(left, right)
        if op in ("in", "not_in"):
            if isinstance(right, list | tuple):
                found = any(_equal(left, item) for item in right[:1000])
            elif isinstance(right, str) and isinstance(left, str):
                found = left in right
            else:
                found = False
            return found if op == "in" else not found
        a, b = _comparable(left), _comparable(right)
        if a is None or b is None or a[0] != b[0]:
            return False  # null, booleans and mixed types have no ordering: the comparison is simply false
        return {"<": a[1] < b[1], "<=": a[1] <= b[1], ">": a[1] > b[1], ">=": a[1] >= b[1]}[op]
    raise ExprError("malformed expression")  # pragma: no cover - only reachable with a hand-built AST


def evaluate(node: Node, context: Mapping[str, Any]) -> Any:
    try:
        return _evaluate(node, context)
    except ExprError:
        raise
    except Exception as exc:  # defensive: evaluation must never leak another exception type
        raise ExprError("the expression could not be evaluated") from exc


def truthy(source: str, context: Mapping[str, Any]) -> bool:
    """Parse and evaluate a condition. Only a real ``true`` counts — never a merely "truthy" value."""
    return evaluate(parse(source), context) is True


def walk(node: Node) -> Iterator[Node]:
    yield node
    kind = node[0]
    if kind == "not":
        yield from walk(node[1])
    elif kind in ("and", "or"):
        yield from walk(node[1])
        yield from walk(node[2])
    elif kind == "cmp":
        yield from walk(node[2])
        yield from walk(node[3])


def paths(node: Node) -> list[tuple[str, ...]]:
    return [n[1] for n in walk(node) if n[0] == "path"]


def numbers(node: Node) -> list[int | Decimal]:
    """Every numeric literal in the expression (the drafter checks these against the user's words)."""
    out: list[int | Decimal] = []
    for n in walk(node):
        values = [n[1]] if n[0] == "lit" else list(n[1]) if n[0] == "list" else []
        out += [v for v in values if isinstance(v, int | Decimal) and not isinstance(v, bool)]
    return out


def conjuncts(node: Node) -> list[Node]:
    """Flatten ``a and b and c`` into [a, b, c]."""
    if node[0] == "and":
        return conjuncts(node[1]) + conjuncts(node[2])
    return [node]


# ---------------------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------------------

_SLOT = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_SLOT_BODY = re.compile(
    r"\s*([A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*)\s*(?:\|\s*([A-Za-z_]+)\s*)?\Z")


@dataclass(frozen=True, slots=True)
class Slot:
    path: tuple[str, ...]
    filter: str | None


@dataclass(frozen=True, slots=True)
class Template:
    """A parsed template: literal text interleaved with slots."""

    parts: tuple[str | Slot, ...]

    @property
    def slots(self) -> list[Slot]:
        return [p for p in self.parts if isinstance(p, Slot)]

    @property
    def is_single_slot(self) -> bool:
        return len(self.parts) == 1 and isinstance(self.parts[0], Slot)


def parse_template(source: str) -> Template:
    if not isinstance(source, str):
        raise ExprError("a template must be text")
    if len(source) > MAX_TEMPLATE_CHARS:
        raise ExprError(f"template is longer than {MAX_TEMPLATE_CHARS} characters")
    parts: list[str | Slot] = []
    cursor = 0
    for slots, match in enumerate(_SLOT.finditer(source), start=1):
        literal = source[cursor:match.start()]
        if "{{" in literal or "}}" in literal:
            raise ExprError("unbalanced {{ }} in template")
        if literal:
            parts.append(literal)
        body = _SLOT_BODY.match(match.group(1))
        if body is None:
            raise ExprError(f"template slots may only contain a path and an optional filter: {match.group(0)[:60]!r}")
        segments = tuple(body.group(1).split("."))
        if segments[0] not in ROOTS:
            raise ExprError(f"unknown name {segments[0]!r} in template: values come from 'event' or 'steps'")
        if len(segments) > MAX_PATH_SEGMENTS or any("__" in s for s in segments):
            raise ExprError("template path is not allowed")
        name = body.group(2)
        if name is not None and name not in FILTERS:
            raise ExprError(f"unknown template filter {name!r} (allowed: {', '.join(FILTERS)})")
        if slots > MAX_TEMPLATE_SLOTS:
            raise ExprError(f"templates are limited to {MAX_TEMPLATE_SLOTS} slots")
        parts.append(Slot(segments, name))
        cursor = match.end()
    tail = source[cursor:]
    if "{{" in tail or "}}" in tail:
        raise ExprError("unbalanced {{ }} in template")
    if tail:
        parts.append(tail)
    return Template(tuple(parts))


def has_slots(source: str) -> bool:
    return isinstance(source, str) and "{{" in source


def _apply(value: Any, name: str | None) -> Any:
    if name is None:
        return value
    if name == "inr":
        if isinstance(value, bool) or not isinstance(value, int) or abs(value) > MAX_MINOR:
            raise ExprError("the 'inr' filter needs a whole number of paise")
        return format_inr(value)
    text = _text(value)
    return text.upper() if name == "upper" else text.lower()


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | Decimal | str):
        return str(value)
    if isinstance(value, float):
        return ""
    return "[data]"  # lists / objects are never spliced into text


def render(template: Template, context: Mapping[str, Any]) -> Any:
    """Render a template.

    A template that is exactly one slot (``"{{ event.payload.total_minor }}"``) yields the value
    itself, with its type intact, so numeric parameters stay numeric. Anything else yields text.
    Substituted values are inserted verbatim and never re-scanned for ``{{ }}``.
    """
    try:
        if template.is_single_slot:
            slot = template.parts[0]
            assert isinstance(slot, Slot)
            value = _apply(lookup(context, slot.path), slot.filter)
            if isinstance(value, float | list | tuple | dict):
                return None if isinstance(value, float) else "[data]"
            return value[:MAX_RENDERED_CHARS] if isinstance(value, str) else value
        out: list[str] = []
        for part in template.parts:
            out.append(part if isinstance(part, str) else _text(_apply(lookup(context, part.path), part.filter)))
        return "".join(out)[:MAX_RENDERED_CHARS]
    except ExprError:
        raise
    except Exception as exc:  # defensive, as for evaluate()
        raise ExprError("the template could not be rendered") from exc


def render_text(source: str, context: Mapping[str, Any]) -> Any:
    return render(parse_template(source), context)
