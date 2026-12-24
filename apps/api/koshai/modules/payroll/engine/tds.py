"""Tax deducted at source on salary: project the year, tax it under the elected regime's slab
rule, spread what is still owed over the remaining pay months. Re-projected every month."""

from __future__ import annotations

from fractions import Fraction
from typing import Any

from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine.base import RuleView, Trace, bps, round_by, to_paisa


def _slab_tax(income_minor: int, rule: RuleView) -> Fraction:
    slabs = sorted(rule.req("slabs"), key=lambda s: int(s["from_minor"]))
    if not slabs or int(slabs[0]["from_minor"]) != 0:
        raise RuleMissing(f"Statutory rule '{rule.code}' [{rule.key}] has no slab starting at zero.",
                          details={"code": rule.code, "parameter": "slabs"})
    tax = Fraction(0)
    for index, slab in enumerate(slabs):
        lower = int(slab["from_minor"])
        upper = int(slabs[index + 1]["from_minor"]) if index + 1 < len(slabs) else None
        if income_minor <= lower:
            break
        band = (min(income_minor, upper) if upper is not None else income_minor) - lower
        tax += bps(band, int(slab["rate_bps"]))
    return tax


def _after_rebate(income_minor: int, rule: RuleView) -> tuple[Fraction, Fraction]:
    tax = _slab_tax(income_minor, rule)
    limit = rule.int("rebate.income_limit_minor")
    if income_minor <= limit:
        rebate = min(tax, Fraction(rule.int("rebate.max_rebate_minor")))
    elif rule.flag("rebate.marginal_relief"):
        # Just above the limit the tax may not exceed the income earned above it.
        rebate = max(Fraction(0), tax - (income_minor - limit))
    else:
        rebate = Fraction(0)
    return tax, rebate


def _surcharge_rate(income_minor: int, rule: RuleView) -> tuple[int, int | None]:
    rate, threshold = 0, None
    for row in sorted(rule.req("surcharge"), key=lambda r: int(r["above_minor"])):
        if income_minor > int(row["above_minor"]):
            rate, threshold = int(row["rate_bps"]), int(row["above_minor"])
    return rate, threshold


def _with_surcharge(income_minor: int, rule: RuleView) -> tuple[Fraction, Fraction, Fraction]:
    slab_tax, rebate = _after_rebate(income_minor, rule)
    base = slab_tax - rebate
    rate, threshold = _surcharge_rate(income_minor, rule)
    surcharge = bps(base, rate)
    if threshold is not None and rule.flag("surcharge_marginal_relief"):
        at_tax, at_rebate, at_surcharge = _with_surcharge(threshold, rule)
        ceiling = (at_tax - at_rebate + at_surcharge) + (income_minor - threshold)
        if base + surcharge > ceiling:
            surcharge = max(Fraction(0), ceiling - base)
    return slab_tax, rebate, surcharge


def tax_for_year(taxable_income_minor: int, rule: RuleView) -> dict[str, int]:
    """Income tax for a full tax year on ``taxable_income_minor`` under one slab rule."""
    slab_tax, rebate, surcharge = _with_surcharge(taxable_income_minor, rule)
    cess = bps(slab_tax - rebate + surcharge, rule.int("cess_bps"))
    total = round_by(slab_tax - rebate + surcharge + cess, rule, "rounding.annual_tax")
    # Components are reported to the paisa; only the total follows the rule's rounding convention.
    return {"slab_tax_minor": to_paisa(slab_tax), "rebate_minor": to_paisa(rebate),
            "surcharge_minor": to_paisa(surcharge), "cess_minor": to_paisa(cess), "total_minor": total}


def taxable_income(*, annual_income_minor: int, declared_deductions_minor: int, professional_tax_minor: int,
                   rule: RuleView) -> dict[str, int]:
    standard = min(rule.int("standard_deduction_minor"), max(annual_income_minor, 0))
    declared = declared_deductions_minor if rule.flag("allows_declared_deductions") else 0
    pt = professional_tax_minor if rule.flag("professional_tax_deductible") else 0
    net = max(0, annual_income_minor - standard - declared - pt)
    return {"standard_deduction_minor": standard, "declared_deductions_minor": declared,
            "professional_tax_minor": pt, "taxable_income_minor": round_by(net, rule, "rounding.taxable_income")}


def compute_tds(*, kind: str, current_taxable_minor: int, taxable_ytd_minor: int, projected_future_minor: int,
                instalments: int, tds_ytd_minor: int, previous_employer_income_minor: int,
                previous_employer_tds_minor: int, declared_deductions_minor: int, professional_tax_minor: int,
                rule: RuleView, trace: Trace | None = None) -> dict[str, Any]:
    """Monthly instalment = (tax on the projected year − tax already deducted) / pay months left.

    ``kind == 'off_cycle'`` deducts the extra annual tax caused by the one-off payment instead.
    """
    t = trace if trace is not None else Trace()
    annual = previous_employer_income_minor + taxable_ytd_minor + current_taxable_minor + projected_future_minor
    income = taxable_income(annual_income_minor=annual, declared_deductions_minor=declared_deductions_minor,
                            professional_tax_minor=professional_tax_minor, rule=rule)
    t.add("tds.taxable_income", income["taxable_income_minor"],
          "previous employer + paid this year + this month + projected remaining months − deductions",
          {"previous_employer_income_minor": previous_employer_income_minor, "taxable_ytd_minor": taxable_ytd_minor,
           "current_taxable_minor": current_taxable_minor, "projected_future_minor": projected_future_minor,
           **{k: v for k, v in income.items() if k != "taxable_income_minor"},
           "regime": rule.regime, "option": rule.key, "tax_year": rule.opt("tax_year_label")}, rule)
    tax = tax_for_year(income["taxable_income_minor"], rule)
    t.add("tds.annual_tax", tax["total_minor"], "slab tax − rebate + surcharge + cess",
          {"taxable_income_minor": income["taxable_income_minor"], **{k: v for k, v in tax.items() if k != "total_minor"}},
          rule)
    already = tds_ytd_minor + previous_employer_tds_minor
    if kind == "off_cycle":
        without = taxable_income(annual_income_minor=annual - current_taxable_minor,
                                 declared_deductions_minor=declared_deductions_minor,
                                 professional_tax_minor=professional_tax_minor, rule=rule)
        base_tax = tax_for_year(without["taxable_income_minor"], rule)["total_minor"]
        amount = round_by(max(0, tax["total_minor"] - base_tax), rule, "rounding.monthly_tds")
        t.add("tds.monthly", amount, "annual tax with this payment − annual tax without it",
              {"annual_tax_with_minor": tax["total_minor"], "annual_tax_without_minor": base_tax}, rule)
        balance = max(0, tax["total_minor"] - already)
    else:
        balance = max(0, tax["total_minor"] - already)
        count = max(1, instalments)
        amount = min(balance, round_by(Fraction(balance, count), rule, "rounding.monthly_tds"))
        t.add("tds.monthly", amount, "(annual tax − tax already deducted) / pay months remaining",
              {"annual_tax_minor": tax["total_minor"], "tds_ytd_minor": tds_ytd_minor,
               "previous_employer_tds_minor": previous_employer_tds_minor, "instalments": count}, rule)
    return {"regime": rule.regime, "option": rule.key, "tax_year": rule.opt("tax_year_label"),
            "tax_year_start": rule.effective_from.isoformat(),
            "tax_year_end": rule.effective_to.isoformat() if rule.effective_to else None,
            "annual_income_minor": annual, **income, "tax": tax, "annual_tax_minor": tax["total_minor"],
            "tds_already_deducted_minor": already, "balance_minor": balance, "instalments": max(1, instalments),
            "monthly_tds_minor": amount}
