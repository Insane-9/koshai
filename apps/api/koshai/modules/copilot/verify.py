"""Deterministic checks on generated answer text.

A model-written answer is shown only if:

* every amount it states equals, to the paisa, an amount the tools returned (figures, or any
  ``*_minor`` value in the rows they read) — a rounded "₹12.3 lakh" for ₹12,34,567.89 fails;
* every corpus chunk it cites was among the chunks retrieved for this question;
* every section / rule number it mentions appears in one of those retrieved chunks.

Otherwise the answer is discarded and the deterministic template is used instead.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation
from typing import Any

_MULTIPLIER = {"lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000, "crore": 10_000_000,
               "crores": 10_000_000, "cr": 10_000_000, "k": 1_000, "thousand": 1_000, "million": 1_000_000}
_NUM = r"\d[\d,]*(?:\.\d+)?"
_UNIT = r"(?:lakhs?|lacs?|crores?|cr|k|thousand|million)\b"
_AMOUNT = re.compile(
    rf"(?P<pre>₹|\bRs\.?|\bINR|\brupees?)\s*(?P<neg1>-)?\s*(?P<n1>{_NUM})(?:\s*(?P<u1>{_UNIT}))?"
    rf"|(?P<neg2>-)?(?P<n2>{_NUM})\s*(?:(?P<u2>{_UNIT})\s*(?:rupees?|rs\.?|inr)?|(?P<post>rupees?\b|rs\b\.?|inr\b))"
    rf"|(?P<n3>\b\d{{1,3}}(?:,\d{{2,3}})+(?:\.\d{{1,2}})?\b)"
    rf"|(?P<n4>(?<![\w.\-/])\d{{5,}}(?:\.\d{{1,2}})?(?![\w\-/]))",
    re.IGNORECASE)
_SECTION = re.compile(r"\b(?:sections?|secs?\.?|s\.|u/s\.?|rules?)\s*(\d+[A-Z]{0,4}(?:-[A-Z]{1,4})?)", re.IGNORECASE)


def _to_minor(number: str, unit: str | None) -> int | None:
    try:
        value = Decimal(number.replace(",", ""))
    except InvalidOperation:
        return None
    if unit:
        value *= _MULTIPLIER[unit.lower().rstrip(".")]
    minor = value * 100
    if minor != minor.to_integral_value():
        return None  # fractions of a paisa: cannot match anything
    return int(minor)


def extract_amounts(text: str) -> list[dict[str, Any]]:
    """Every money-like number in ``text`` as paise (absolute values)."""
    out: list[dict[str, Any]] = []
    for m in _AMOUNT.finditer(text):
        number = m.group("n1") or m.group("n2") or m.group("n3") or m.group("n4")
        unit = m.group("u1") or m.group("u2")
        if number is None:
            continue
        number = number.rstrip(",.")
        minor = _to_minor(number, unit)
        out.append({"text": m.group(0).strip(), "amount_minor": minor})
    return out


def _walk_minor(value: Any, into: set[int]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if isinstance(v, int) and not isinstance(v, bool) and str(k).endswith("_minor"):
                into.add(abs(v))
            else:
                _walk_minor(v, into)
    elif isinstance(value, list):
        for v in value:
            _walk_minor(v, into)


def allowed_amounts(figures: Iterable[dict[str, Any]], rows: Iterable[Any] = ()) -> set[int]:
    allowed = {abs(int(f["amount_minor"])) for f in figures}
    _walk_minor(list(rows), allowed)
    return allowed


def _norm_section(token: str) -> str:
    return token.upper().replace("-", "")


def extract_sections(text: str) -> list[str]:
    return sorted({_norm_section(m.group(1)) for m in _SECTION.finditer(text)})


def _section_haystack(chunks: Iterable[dict[str, Any]]) -> set[str]:
    tokens: set[str] = set()
    for ch in chunks:
        blob = " ".join(str(ch.get(k) or "") for k in ("section_ref", "title", "content", "act_or_rule"))
        tokens |= {_norm_section(t) for t in re.findall(r"\b\d+[A-Za-z]{0,4}(?:-[A-Za-z]{1,4})?\b", blob)}
    return tokens


def check(text: str, *, cited_keys: Iterable[str], figures: list[dict[str, Any]], rows: Iterable[Any],
          chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Problems with a generated answer; empty means it may be shown."""
    problems: list[dict[str, Any]] = []
    allowed = allowed_amounts(figures, rows)
    for amount in extract_amounts(text):
        if amount["amount_minor"] is None or amount["amount_minor"] not in allowed:
            problems.append({"kind": "amount_not_in_tool_rows", "text": amount["text"],
                             "amount_minor": amount["amount_minor"]})
    retrieved = {ch["chunk_key"] for ch in chunks}
    for key in cited_keys:
        if key not in retrieved:
            problems.append({"kind": "citation_not_retrieved", "chunk_key": str(key)[:120]})
    known = _section_haystack(chunks)
    for section in extract_sections(text):
        if section not in known:
            problems.append({"kind": "section_not_in_retrieved_chunks", "section": section})
    return problems
