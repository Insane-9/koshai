"""The statutory definition of "wages", including the Labour Codes 50% add-back."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import RuleView, Trace, bps, round_by

WagePart = tuple[int, bool, bool]  # (amount_minor, is_wage, counts_in_remuneration)


def wage_base(parts: Iterable[WagePart], rule: RuleView, trace: Trace | None = None,
              figure: str = "wages.statutory") -> dict[str, Any]:
    """Wages for statutory purposes under the rule in force.

    * ``component_flags`` (before the Labour Codes): the sum of components flagged as wages.
    * ``exclusion_cap`` (Labour Codes): excluded payments above ``excluded_share_cap_bps`` of
      all remuneration are added back to wages.
    """
    wage = excluded = 0
    for amount, is_wage, counts in parts:
        if is_wage:
            wage += amount
        elif counts:
            excluded += amount
    method = rule.req("method")
    remuneration = wage + excluded
    out: dict[str, Any] = {"method": method, "wage_components_minor": wage, "excluded_minor": excluded,
                           "remuneration_minor": remuneration, "add_back_minor": 0, "excluded_share_cap_bps": None}
    if method == "component_flags":
        formula = "sum(components flagged as wages)"
    elif method == "exclusion_cap":
        cap_bps = rule.int("excluded_share_cap_bps")
        allowed = bps(remuneration, cap_bps)
        excess = excluded - allowed
        out["excluded_share_cap_bps"] = cap_bps
        out["add_back_minor"] = round_by(excess, rule, "rounding.add_back") if excess > 0 else 0
        formula = "wage components + max(0, excluded − cap × all remuneration)"
    else:
        raise RuleMissing(f"Statutory rule '{rule.code}' uses an unknown wages method '{method}'.",
                          details={"code": rule.code, "parameter": "method"})
    out["statutory_wages_minor"] = wage + out["add_back_minor"]
    if trace is not None:
        trace.add(figure, out["statutory_wages_minor"], formula,
                  {"wage_components_minor": wage, "excluded_minor": excluded, "remuneration_minor": remuneration,
                   "excluded_share_cap_bps": out["excluded_share_cap_bps"], "add_back_minor": out["add_back_minor"]},
                  rule)
    return out
