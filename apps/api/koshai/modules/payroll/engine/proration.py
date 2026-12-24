"""Calendar-day proration: joiners, leavers, loss of pay and mid-month salary revisions."""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from fractions import Fraction
from typing import Any

from koshai.modules.payroll.engine.base import Component, ComputationBlocked, Segment, to_paisa


def month_bounds(day: date) -> tuple[date, date]:
    return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])


def add_months(day: date, months: int) -> date:
    """Same day-of-month ``months`` later, clamped to the month's length (31 Jan + 1 -> 28/29 Feb)."""
    index = day.year * 12 + (day.month - 1) + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


@dataclass(frozen=True, slots=True)
class Attendance:
    period_start: date
    period_end: date
    days_in_month: int
    active_from: date | None
    active_to: date | None
    active_days: int
    lop_days: Fraction
    paid_days: Fraction

    def as_dict(self) -> dict[str, Any]:
        return {
            "period_start": self.period_start.isoformat(), "period_end": self.period_end.isoformat(),
            "days_in_month": self.days_in_month,
            "active_from": self.active_from.isoformat() if self.active_from else None,
            "active_to": self.active_to.isoformat() if self.active_to else None,
            "active_days": self.active_days, "lop_days": str(_decimal(self.lop_days)),
            "paid_days": str(_decimal(self.paid_days)),
        }


def _decimal(value: Fraction) -> float | int:
    return int(value) if value.denominator == 1 else round(float(value), 2)


def attendance(period_start: date, period_end: date, joining_date: date, exit_date: date | None,
               lop_days: Fraction = Fraction(0)) -> Attendance:
    """Days payable inside ``[period_start, period_end]`` — always measured against the calendar
    days of that month (28, 29, 30 or 31), never a notional 30."""
    first, last = month_bounds(period_start)
    if period_start < first or period_end > last or period_end < period_start:
        raise ComputationBlocked("A pay period must lie within one calendar month.")
    days_in_month = last.day
    active_from = max(period_start, joining_date)
    active_to = min(period_end, exit_date) if exit_date else period_end
    if active_from > active_to:
        return Attendance(period_start, period_end, days_in_month, None, None, 0, Fraction(0), Fraction(0))
    active_days = (active_to - active_from).days + 1
    if lop_days < 0 or lop_days > active_days:
        raise ComputationBlocked(
            f"Loss-of-pay days ({_decimal(lop_days)}) exceed the {active_days} day(s) the employee was on the rolls "
            "in this period.", details={"lop_days": str(lop_days), "active_days": active_days})
    return Attendance(period_start, period_end, days_in_month, active_from, active_to, active_days,
                      Fraction(lop_days), Fraction(active_days) - Fraction(lop_days))


def prorate(monthly_minor: int, days: Fraction | int, days_in_month: int) -> int:
    """``monthly × days / days_in_month`` half-up to the paisa."""
    return to_paisa(Fraction(monthly_minor) * Fraction(days) / days_in_month)


def _windows(segments: tuple[Segment, ...], att: Attendance) -> list[tuple[Segment, int]]:
    """Each salary segment with the number of active days it covers in the period."""
    if att.active_from is None or att.active_to is None:
        return []
    ordered = sorted(segments, key=lambda s: s.start)
    out: list[tuple[Segment, int]] = []
    for index, segment in enumerate(ordered):
        start = max(segment.start, att.active_from)
        end = min(ordered[index + 1].start - timedelta(days=1), att.active_to) if index + 1 < len(ordered) else att.active_to
        if start <= end:
            out.append((segment, (end - start).days + 1))
    return out


def current_segment(segments: tuple[Segment, ...], on: date) -> Segment | None:
    live = [s for s in segments if s.start <= on]
    return max(live, key=lambda s: s.start) if live else None


def structure_earnings(segments: tuple[Segment, ...], att: Attendance) -> list[dict[str, Any]]:
    """Earned amount of every recurring earning component for the period.

    Prorated components earn ``rate × days / days_in_month`` per salary segment; loss of pay is
    valued at the rate in force at the end of the period. Non-prorated components are paid in
    full when at least one day is payable.
    """
    windows = _windows(segments, att)
    if not windows:
        return []
    last = windows[-1][0]
    last_rates = {line.component.code: line.monthly_minor for line in last.lines}
    order: list[Component] = []
    seen: set[str] = set()
    for segment in [last, *[w[0] for w in windows[:-1]]]:
        for line in segment.lines:
            if line.component.code not in seen and line.component.kind == "earning" and line.component.recurring:
                seen.add(line.component.code)
                order.append(line.component)
    out: list[dict[str, Any]] = []
    for component in order:
        rate = last_rates.get(component.code, 0)
        parts: list[dict[str, Any]] = []
        if component.prorated:
            total = Fraction(0)
            for segment, days in windows:
                monthly = next((x.monthly_minor for x in segment.lines if x.component.code == component.code), 0)
                total += Fraction(monthly) * days / att.days_in_month
                parts.append({"from": segment.start.isoformat(), "monthly_minor": monthly, "days": days})
            total -= Fraction(rate) * att.lop_days / att.days_in_month
            amount = max(0, to_paisa(total))
            formula = "sum(monthly × segment_days) / days_in_month − rate × lop_days / days_in_month"
        else:
            amount = rate if att.paid_days > 0 else 0
            formula = "fixed monthly amount (not prorated)"
        out.append({"component": component, "rate_minor": rate, "amount_minor": amount, "formula": formula,
                    "segments": parts})
    return out
