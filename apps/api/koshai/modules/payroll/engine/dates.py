"""Statutory due dates, read from rule parameters."""

from __future__ import annotations

import calendar
from collections.abc import Mapping
from datetime import date
from typing import Any

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import RuleView
from koshai.modules.payroll.engine.proration import add_months


def due_date(rule: RuleView, wage_month: date) -> date:
    """Due date for the wage month under ``rule`` (``due`` with optional ``due_by_wage_month`` overrides)."""
    spec: Any = (rule.opt("due_by_wage_month") or {}).get(str(wage_month.month)) or rule.req("due")
    if not isinstance(spec, Mapping) or "day" not in spec or "month_offset" not in spec:
        raise RuleMissing(f"Statutory rule '{rule.code}' has an unusable due-date definition.",
                          details={"code": rule.code, "parameter": "due"})
    target = add_months(wage_month.replace(day=1), int(spec["month_offset"]))
    last = calendar.monthrange(target.year, target.month)[1]
    day = last if spec["day"] == "last" else min(int(spec["day"]), last)
    return target.replace(day=day)
