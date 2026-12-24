"""Shared engine vocabulary: rule views, rounding by rule parameter, the trace."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any, Literal

from koshai.core.errors import AppError
from koshai.core.statutory import Rule, RuleMissing

Number = int | Fraction


class ComputationBlocked(AppError):
    """Payroll cannot be computed from the data on file; the message says what to fix."""

    status, code = 422, "payroll_input_required"


@dataclass(frozen=True, slots=True)
class RuleView:
    """An immutable snapshot of one effective statutory rule, as the engine sees it."""

    id: str
    code: str
    key: str
    jurisdiction: str
    regime: str | None
    title: str
    effective_from: date
    effective_to: date | None
    params: Mapping[str, Any]
    source_ref: str
    source_url: str | None
    verification_status: str
    attestation: str | None = None  # this workspace's own CA: 'confirmed' | 'disputed' | None

    @classmethod
    def from_rule(cls, rule: Rule, attestation: str | None = None) -> RuleView:
        return cls(id=str(rule.id), code=rule.code, key=rule.key, jurisdiction=rule.jurisdiction, regime=rule.regime,
                   title=rule.title, effective_from=rule.effective_from, effective_to=rule.effective_to,
                   params=rule.params, source_ref=rule.source_ref, source_url=rule.source_url,
                   verification_status=rule.verification_status, attestation=attestation)

    @property
    def verified(self) -> bool:
        return self.verification_status == "verified" or self.attestation == "confirmed"

    def opt(self, path: str) -> Any:
        """A parameter that the rule may legitimately omit (returns ``None``)."""
        node: Any = self.params
        for part in path.split("."):
            if not isinstance(node, Mapping) or part not in node:
                return None
            node = node[part]
        return node

    def req(self, path: str) -> Any:
        value = self.opt(path)
        if value is None:
            raise RuleMissing(
                f"Statutory rule '{self.code}' ({self.jurisdiction}, from {self.effective_from.isoformat()}) has no "
                f"parameter '{path}'. KoshAI will not guess a statutory value — correct the rule or ask your CA.",
                details={"code": self.code, "key": self.key, "parameter": path})
        return value

    def int(self, path: str) -> int:
        value = self.req(path)
        if isinstance(value, bool) or not isinstance(value, int):
            raise RuleMissing(f"Statutory rule '{self.code}' parameter '{path}' must be an integer.",
                              details={"code": self.code, "parameter": path})
        return value

    def flag(self, path: str) -> bool:
        value = self.req(path)
        if not isinstance(value, bool):
            raise RuleMissing(f"Statutory rule '{self.code}' parameter '{path}' must be true or false.",
                              details={"code": self.code, "parameter": path})
        return value

    def citation(self) -> dict[str, Any]:
        return {
            "rule_id": self.id, "code": self.code, "key": self.key, "title": self.title,
            "jurisdiction": self.jurisdiction, "effective_from": self.effective_from.isoformat(),
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "regime": self.regime, "source_ref": self.source_ref, "source_url": self.source_url,
            "verification_status": self.verification_status, "attestation": self.attestation,
            "verified": self.verified,
        }


@dataclass(slots=True)
class RuleSet:
    """The rules in force for one employee on one statutory date. A rule that was not loaded
    is never substituted: asking for it raises :class:`RuleMissing`."""

    on: date
    state: str | None = None
    rules: dict[str, RuleView] = field(default_factory=dict)

    def get(self, name: str) -> RuleView:
        rule = self.rules.get(name)
        if rule is None:
            where = f" in {self.state}" if self.state else ""
            raise RuleMissing(
                f"No statutory rule for '{name}' is on file for {self.on.isoformat()}{where}. "
                "KoshAI will not guess a statutory value — add the rule (with its source) or ask your CA.",
                details={"rule": name, "on": self.on.isoformat(), "state": self.state})
        return rule

    def has(self, name: str) -> bool:
        return name in self.rules


# ---------------------------------------------------------------------------------------
# Rounding: the convention is always a rule parameter {"mode": ..., "unit_minor": ...}
# ---------------------------------------------------------------------------------------


def round_by(value: Number, rule: RuleView, path: str) -> int:
    spec = rule.req(path)
    mode = spec.get("mode") if isinstance(spec, Mapping) else None
    unit = spec.get("unit_minor") if isinstance(spec, Mapping) else None
    if mode not in ("half_up", "up", "down") or isinstance(unit, bool) or not isinstance(unit, int) or unit <= 0:
        raise RuleMissing(f"Statutory rule '{rule.code}' has an unusable rounding convention at '{path}'.",
                          details={"code": rule.code, "parameter": path})
    return round_fraction(Fraction(value), mode, unit)


def round_fraction(value: Fraction, mode: Literal["half_up", "up", "down"], unit: int = 1) -> int:
    sign = -1 if value < 0 else 1
    quotient = abs(value) / unit
    whole = quotient.numerator // quotient.denominator
    remainder = quotient - whole
    if (mode == "up" and remainder > 0) or (mode == "half_up" and remainder >= Fraction(1, 2)):
        whole += 1
    return sign * whole * unit


def to_paisa(value: Number) -> int:
    """Half-up to the paisa: the convention for non-statutory arithmetic (salary proration)."""
    return round_fraction(Fraction(value), "half_up", 1)


def bps(amount: Number, rate_bps: int) -> Fraction:
    return Fraction(amount) * rate_bps / 10_000


# ---------------------------------------------------------------------------------------
# Trace: every figure with its inputs, formula name and the rule it came from
# ---------------------------------------------------------------------------------------


def _plain(value: Any) -> Any:
    if isinstance(value, Fraction):
        return int(value) if value.denominator == 1 else f"{value.numerator}/{value.denominator}"
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return value


class Trace:
    def __init__(self) -> None:
        self.items: list[dict[str, Any]] = []
        self._rules: dict[str, RuleView] = {}

    def add(self, figure: str, amount_minor: int, formula: str, inputs: Mapping[str, Any] | None = None,
            rule: RuleView | None = None) -> int:
        if rule is not None:
            self.cite(rule)
        self.items.append({
            "figure": figure, "amount_minor": amount_minor, "formula": formula, "inputs": _plain(dict(inputs or {})),
            "rule": {"rule_id": rule.id, "code": rule.code, "key": rule.key} if rule else None,
        })
        return amount_minor

    def cite(self, rule: RuleView) -> None:
        self._rules.setdefault(rule.id, rule)

    def extend(self, other: Trace) -> None:
        self.items.extend(other.items)
        for rule in other._rules.values():
            self.cite(rule)

    def citations(self) -> list[dict[str, Any]]:
        return [r.citation() for r in sorted(self._rules.values(), key=lambda r: (r.code, r.key, r.jurisdiction))]

    def unverified(self) -> bool:
        return any(not r.verified for r in self._rules.values())


# ---------------------------------------------------------------------------------------
# Pay structure
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Component:
    code: str
    label: str
    kind: Literal["earning", "deduction"] = "earning"
    is_wage: bool = False               # part of "wages" for statutory purposes
    counts_in_remuneration: bool = True  # counted in "all remuneration" for the wages test
    taxable: bool = True
    prorated: bool = True
    recurring: bool = True
    cap_priority: int = 100
    account: str | None = None


@dataclass(frozen=True, slots=True)
class StructureLine:
    component: Component
    monthly_minor: int


@dataclass(frozen=True, slots=True)
class Segment:
    """The salary in force from ``start`` (inclusive) until the next segment starts."""

    start: date
    lines: tuple[StructureLine, ...]
    assignment_id: str | None = None
