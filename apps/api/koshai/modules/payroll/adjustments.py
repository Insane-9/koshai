"""Payroll adjustment providers — how other modules put lines on a payslip without editing payroll.

A provider proposes earnings (an approved reimbursement) or deductions (a salary-advance
instalment) for one employee and one pay period. Payroll decides how much of each deduction can
actually be recovered — net pay never goes negative — and, when the payslip is finalised
(the run or settlement is approved and posted), tells every listener the amount that was applied:

    from koshai.modules.payroll.adjustments import Adjustment, adjustment_provider, on_payslip_finalised

    @adjustment_provider("salary_advance")
    async def instalments(tx, employee, period) -> list[Adjustment]:
        return [Adjustment(kind="deduction", code="ADVANCE", label="Salary advance instalment",
                           amount_minor=10_000_00, cap_priority=10, reference_type="salary_advance",
                           reference_id=advance_id, account="employee_advances")]

    @on_payslip_finalised("salary_advance")
    async def recovered(tx, payslip, applied) -> None:
        for item in applied:               # item.applied_minor may be less than what was asked
            ...                            # item.carried_forward_minor stays owed; present it again next month

Rules of the road
  * Providers are called while a run is being computed, inside the tenant transaction. They must
    be read-only and deterministic: a run may be recomputed any number of times before approval.
  * Nothing is final until the callback fires. It fires exactly once per payslip, in the same
    transaction that posts the payroll journal — raise to veto the approval.
  * ``employee`` is a plain dict (id, employee_code, user_id, entity_id, full_name, joining_date,
    exit_date, cost_center_id, employment_type). It never contains decrypted identifiers.
  * ``cap_priority``: when earnings cannot cover every deduction, statutory deductions are met
    first, then the rest in ascending ``cap_priority`` (ties keep provider order).
  * ``account`` is a ledger ``system_key`` (or account code). Earnings debit it (default: salaries
    expense); deductions credit it (default: salaries expense, i.e. a reduction of salary cost).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal, overload

from koshai.core.db import Tx

PeriodKind = Literal["regular", "off_cycle", "fnf"]


@dataclass(frozen=True, slots=True)
class Adjustment:
    kind: Literal["earning", "deduction"]
    code: str
    label: str
    amount_minor: int
    reference_type: str
    reference_id: uuid.UUID | str
    cap_priority: int = 100
    taxable: bool = False
    account: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ("earning", "deduction"):
            raise ValueError("adjustment kind must be 'earning' or 'deduction'")
        if isinstance(self.amount_minor, bool) or not isinstance(self.amount_minor, int) or self.amount_minor <= 0:
            raise ValueError("adjustment amount_minor must be a positive integer number of paise")
        if not self.code or not self.label or not self.reference_type or not str(self.reference_id):
            raise ValueError("adjustment needs a code, a label and a reference (type + id)")
        if isinstance(self.cap_priority, bool) or not isinstance(self.cap_priority, int) or not 1 <= self.cap_priority <= 100_000:
            raise ValueError("adjustment cap_priority must be between 1 and 100000")


@dataclass(frozen=True, slots=True)
class PayPeriod:
    start: date
    end: date
    pay_date: date
    kind: PeriodKind
    entity_id: uuid.UUID
    run_id: uuid.UUID | None = None
    fnf_settlement_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class AppliedAdjustment:
    provider: str
    adjustment: Adjustment
    applied_minor: int
    carried_forward_minor: int


@dataclass(frozen=True, slots=True)
class FinalisedPayslip:
    payslip_id: uuid.UUID
    employee_id: uuid.UUID
    period: PayPeriod
    net_minor: int
    journal_entry_id: uuid.UUID | None


AdjustmentProvider = Callable[[Tx, dict[str, Any], PayPeriod], Awaitable[list[Adjustment]]]
FinalisedCallback = Callable[[Tx, FinalisedPayslip, list[AppliedAdjustment]], Awaitable[None]]

_PROVIDERS: dict[str, AdjustmentProvider] = {}
_CALLBACKS: list[tuple[str | None, FinalisedCallback]] = []


def adjustment_provider(name: str) -> Callable[[AdjustmentProvider], AdjustmentProvider]:
    """Register ``async (tx, employee, period) -> list[Adjustment]`` under a unique provider name."""

    def register(fn: AdjustmentProvider) -> AdjustmentProvider:
        if name in _PROVIDERS and _PROVIDERS[name] is not fn:
            raise RuntimeError(f"duplicate payroll adjustment provider '{name}'")
        _PROVIDERS[name] = fn
        return fn

    return register


@overload
def on_payslip_finalised(arg: FinalisedCallback) -> FinalisedCallback: ...
@overload
def on_payslip_finalised(arg: str | None = None) -> Callable[[FinalisedCallback], FinalisedCallback]: ...


def on_payslip_finalised(arg: FinalisedCallback | str | None = None) -> Any:
    """Register ``async (tx, payslip, applied) -> None``.

    ``@on_payslip_finalised`` receives every provider's adjustments on each finalised payslip;
    ``@on_payslip_finalised("name")`` receives only that provider's, and only when there are any.
    """
    if callable(arg):
        _CALLBACKS.append((None, arg))
        return arg

    def register(fn: FinalisedCallback) -> FinalisedCallback:
        _CALLBACKS.append((arg, fn))
        return fn

    return register


def unregister(name: str) -> None:
    """Remove a provider and its named callbacks (tests, plugin unload)."""
    _PROVIDERS.pop(name, None)
    _CALLBACKS[:] = [(n, fn) for n, fn in _CALLBACKS if n != name]


def remove_callback(fn: FinalisedCallback) -> None:
    _CALLBACKS[:] = [(n, f) for n, f in _CALLBACKS if f is not fn]


def providers() -> list[str]:
    return sorted(_PROVIDERS)


async def collect(tx: Tx, employee: dict[str, Any], period: PayPeriod) -> list[tuple[str, Adjustment]]:
    """Ask every provider, in name order, for this employee's adjustments in ``period``."""
    out: list[tuple[str, Adjustment]] = []
    for name in sorted(_PROVIDERS):
        for item in await _PROVIDERS[name](tx, employee, period):
            if not isinstance(item, Adjustment):
                raise TypeError(f"payroll adjustment provider '{name}' returned {type(item).__name__}, not Adjustment")
            out.append((name, item))
    return out


async def notify_finalised(tx: Tx, payslip: FinalisedPayslip, applied: list[AppliedAdjustment]) -> None:
    for name, callback in list(_CALLBACKS):
        if name is None:
            await callback(tx, payslip, applied)
        else:
            mine = [a for a in applied if a.provider == name]
            if mine:
                await callback(tx, payslip, mine)
