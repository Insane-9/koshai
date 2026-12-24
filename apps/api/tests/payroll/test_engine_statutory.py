"""The statutory engine against the seeded rules. Expected figures are derived here from the rule
parameters (with an independent Decimal implementation), never restated as constants."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pytest

import koshai.modules.payroll.engine as engine_package
from koshai.core.statutory import RuleMissing
from koshai.modules.payroll.engine import (
    AdjustmentLine,
    CtcProposal,
    EmployeeFacts,
    OneTime,
    PayslipInput,
    ProposedLine,
    RuleSet,
    TaxContext,
    compute_payslip,
    model_ctc,
)
from koshai.modules.payroll.engine.epf import compute_epf
from koshai.modules.payroll.engine.esi import compute_esi, contribution_period
from koshai.modules.payroll.engine.state_levies import compute_lwf, compute_pt
from koshai.modules.payroll.engine.tds import tax_for_year
from koshai.modules.payroll.engine.wages import wage_base
from tests.payroll.support import (
    OTHER_DEDUCTION,
    SEED,
    expected_tax,
    param,
    pct,
    rounded,
    ruleset,
    segment,
    view,
)

BEFORE, AFTER = date(2025, 10, 31), date(2025, 12, 31)      # either side of 21 November 2025
NOW = date(2026, 12, 31)
PERMANENT = EmployeeFacts("permanent", date(2020, 1, 1), work_state="KA")


def payslip(on: date, employee: EmployeeFacts = PERMANENT, *, state: str = "KA", option: str = "new", **kw):
    seg = kw.pop("segments", None) or (segment(date(2020, 1, 1), **kw.pop("salary")),)
    return compute_payslip(PayslipInput(kind=kw.pop("kind", "regular"), period_start=on.replace(day=1), period_end=on,
                                        employee=employee, segments=seg, tax=kw.pop("tax", TaxContext(option=option)),
                                        **kw), ruleset(on, state, option))


# --- every seeded rule is provenance-tagged and unverified ----------------------------------------------


def test_every_seeded_rule_has_a_source_and_is_unverified():
    assert len(SEED) >= 30
    for entry in SEED:
        assert entry["source_ref"].strip() and entry["verification_status"] == "unverified", entry["code"]
        assert date.fromisoformat(entry["effective_from"])
    codes = {e["code"] for e in SEED}
    assert {"wages.definition", "epf.contribution", "esi.contribution", "pt.slabs", "lwf.contribution",
            "gratuity.rules", "tds.salary.slabs", "tds.salary.regime_election", "minimum_wage.reference"} <= codes
    assert {"IN-KA", "IN-MH", "IN-TG"} <= {e.get("jurisdiction") for e in SEED if e["code"] == "pt.slabs"}
    assert {"IN-KA", "IN-MH", "IN-TG"} <= {e.get("jurisdiction") for e in SEED if e["code"] == "lwf.contribution"}


def test_engine_source_contains_no_statutory_numbers():
    """A rate, ceiling or slab typed into engine code would be a literal. Only structural numbers are allowed:
    0/1/2, twelve months, 365 days, the basis-point scale, the deduction ordering and an HTTP status."""
    allowed = {0, 1, 2, 10, 11, 12, 20, 21, 30, 40, 50, 60, 61, 100, 365, 422, 10_000}
    offenders = []
    for path in Path(engine_package.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, int | float) and not isinstance(node.value, bool) \
                    and (isinstance(node.value, float) or node.value not in allowed):
                offenders.append((path.name, node.lineno, node.value))
    assert not offenders, offenders


# --- the 50% wages rule ---------------------------------------------------------------------------------


def test_seventy_percent_allowances_add_twenty_percent_back_after_21_november_2025_but_not_before():
    salary = {"basic": 30_000, "hra": 30_000, "special": 40_000}     # 30% wages, 70% allowances
    employee = replace(PERMANENT, pf_wage_basis="actual")
    before, after = payslip(BEFORE, employee, salary=salary), payslip(AFTER, employee, salary=salary)
    gross = 100_000_00

    assert param("wages", BEFORE, "method") == "component_flags"
    assert before["statutory"]["wages"]["add_back_minor"] == 0
    assert before["totals"]["statutory_wages_minor"] == 30_000_00

    cap = param("wages", AFTER, "excluded_share_cap_bps")
    excess = 70_000_00 - int(pct(gross, cap))
    assert excess == 20_000_00                                    # the "excess 20%" of the spec, derived from the cap
    assert after["statutory"]["wages"]["add_back_minor"] == excess
    assert after["totals"]["statutory_wages_minor"] == 30_000_00 + excess

    # Same structure, two dates, different PF base — and therefore different PF.
    rate = param("epf", AFTER, "employee_rate_bps")
    spec = param("epf", AFTER, "rounding.contribution")
    assert before["columns"]["epf_employee_minor"] == rounded(pct(30_000_00, rate), spec)
    assert after["columns"]["epf_employee_minor"] == rounded(pct(50_000_00, rate), spec)
    assert after["columns"]["epf_employee_minor"] > before["columns"]["epf_employee_minor"]
    # Gratuity provision follows the same base.
    assert after["columns"]["gratuity_accrual_minor"] > before["columns"]["gratuity_accrual_minor"]
    assert {c["regime"] for c in after["citations"] if c["code"] == "wages.definition"} == {"LABOUR_CODES"}
    assert {c["regime"] for c in before["citations"] if c["code"] == "wages.definition"} == {"LEGACY_LABOUR"}


def test_no_add_back_when_allowances_are_within_the_cap_and_terminal_payments_are_outside_the_test():
    rule = ruleset(AFTER).get("wages")
    assert wage_base([(50_000_00, True, True), (50_000_00, False, True)], rule)["add_back_minor"] == 0
    assert wage_base([(50_000_00, True, True), (50_000_01, False, True)], rule)["add_back_minor"] == 1  # half-up of 0.5
    with_gratuity = wage_base([(50_000_00, True, True), (40_000_00, False, True), (9_00_000_00, False, False)], rule)
    assert with_gratuity["add_back_minor"] == 0 and with_gratuity["statutory_wages_minor"] == 50_000_00


def test_ctc_modeller_reports_add_back_employer_cost_deductions_and_net():
    proposal = CtcProposal(lines=(ProposedLine("BASIC", "Basic", 30_000_00, is_wage=True),
                                  ProposedLine("HRA", "HRA", 70_000_00)), month=date(2026, 12, 1), pf_wage_basis="actual")
    model = model_ctc(proposal, ruleset(NOW))
    legacy = model_ctc(replace(proposal, month=date(2025, 10, 1)), ruleset(BEFORE))
    assert model["wages"]["add_back_minor"] == 20_000_00 and legacy["wages"]["add_back_minor"] == 0
    assert model["wages"]["excluded_share_bps"] == 7000
    month = model["month"]
    assert month["net_minor"] == month["gross_minor"] - month["employee_deductions"]["total_minor"]
    assert month["cost_to_company_minor"] == month["gross_minor"] + month["employer_statutory_cost"]["total_minor"]
    assert month["employer_statutory_cost"]["total_minor"] > legacy["month"]["employer_statutory_cost"]["total_minor"]
    assert model["annual"]["gross_minor"] == 12 * month["gross_minor"]
    assert model["unverified_rules"] is True and {c["code"] for c in model["citations"]} >= {"wages.definition", "epf.contribution"}
    # Annual professional tax follows the state's month-specific amounts, not 12 × one month.
    slab = param("pt", NOW, "slabs")[-1]
    assert model["annual"]["employee_deductions"]["pt_minor"] == 11 * slab["amount_minor"] + slab["month_amounts_minor"]["2"]


# --- EPF / EPS / EDLI -------------------------------------------------------------------------------------


@pytest.mark.parametrize("wages_rupees, basis, eps_member", [(12_000, "statutory_ceiling", True),
                                                             (15_000, "statutory_ceiling", True),
                                                             (40_000, "statutory_ceiling", True),
                                                             (40_000, "actual", True), (40_000, "actual", False)])
def test_epf_split_follows_the_rule_parameters(wages_rupees, basis, eps_member):
    rule = ruleset(NOW).get("epf")
    p, wages = rule.params, wages_rupees * 100
    base = wages if basis == "actual" else min(wages, p["wage_ceiling_minor"])
    out = compute_epf(statutory_wages_minor=wages, wage_basis=basis, eps_member=eps_member, vpf_rate_bps=500,
                      vpf_fixed_minor=0, rule=rule)
    contribution, charges = p["rounding"]["contribution"], p["rounding"]["charges"]
    employer_total = rounded(pct(base, p["employer_rate_bps"]), contribution)
    eps = rounded(pct(min(base, p["eps_wage_ceiling_minor"]), p["eps_rate_bps"]), contribution) if eps_member else 0
    assert out["contribution_wages_minor"] == base
    assert out["employee_minor"] == rounded(pct(base, p["employee_rate_bps"]), contribution)
    assert out["eps_minor"] == eps and out["employer_epf_minor"] == employer_total - eps
    assert out["edli_minor"] == rounded(pct(min(base, p["edli_wage_ceiling_minor"]), p["edli_rate_bps"]), charges)
    assert out["admin_minor"] == rounded(pct(base, p["admin_rate_bps"]), charges)
    assert out["vpf_minor"] == rounded(pct(wages, 500), contribution)


def test_a_rule_with_a_missing_parameter_stops_the_computation():
    rules = ruleset(NOW)
    broken = {k: v for k, v in rules.get("epf").params.items() if k != "wage_ceiling_minor"}
    rules.rules["epf"] = replace(rules.get("epf"), params=broken)
    with pytest.raises(RuleMissing) as exc:
        compute_payslip(PayslipInput(kind="regular", period_start=date(2026, 12, 1), period_end=NOW, employee=PERMANENT,
                                     segments=(segment(date(2020, 1, 1), basic=30_000),)), rules)
    assert exc.value.code == "statutory_rule_missing" and "wage_ceiling_minor" in exc.value.message


# --- ESI -----------------------------------------------------------------------------------------------------


def test_esi_threshold_contribution_period_and_rounding_come_from_the_rule():
    rule = ruleset(NOW).get("esi")
    p = rule.params
    threshold = p["wage_threshold_minor"]
    covered = compute_esi(wages_minor=threshold, monthly_rate_minor=threshold, prior_covered=False,
                          paid_days=Fraction(30), rule=rule)
    assert covered["covered"] and covered["employee_minor"] == rounded(pct(threshold, p["employee_rate_bps"]), p["rounding"]["contribution"])
    assert covered["employer_minor"] == rounded(pct(threshold, p["employer_rate_bps"]), p["rounding"]["contribution"])
    above = compute_esi(wages_minor=threshold + 100, monthly_rate_minor=threshold + 100, prior_covered=False,
                        paid_days=Fraction(30), rule=rule)
    assert not above["covered"] and above["employee_minor"] == above["employer_minor"] == 0
    # A raise in the middle of a contribution period does not end coverage until the period does.
    carried = compute_esi(wages_minor=threshold + 5_000_00, monthly_rate_minor=threshold + 5_000_00, prior_covered=True,
                          paid_days=Fraction(30), rule=rule)
    assert carried["covered"] and carried["reason"] == "covered_until_contribution_period_end" and carried["employee_minor"] > 0
    # Contributions round UP to the rupee (rule convention), e.g. on an odd wage.
    odd = compute_esi(wages_minor=17_333_00, monthly_rate_minor=17_333_00, prior_covered=False, paid_days=Fraction(30), rule=rule)
    assert odd["employee_minor"] == rounded(pct(17_333_00, p["employee_rate_bps"]), p["rounding"]["contribution"])
    assert odd["employee_minor"] % 100 == 0 and odd["employee_minor"] > pct(17_333_00, p["employee_rate_bps"])
    # Very low daily wages: the employee's share is waived, the employer's is not.
    daily = p["employee_exempt_daily_wage_minor"]
    low = compute_esi(wages_minor=daily * 30, monthly_rate_minor=daily * 30, prior_covered=False, paid_days=Fraction(30), rule=rule)
    assert low["employee_minor"] == 0 and low["employer_minor"] > 0
    assert contribution_period(rule, date(2026, 12, 15)) == (date(2026, 10, 1), date(2027, 3, 31))
    assert contribution_period(rule, date(2027, 2, 1)) == (date(2026, 10, 1), date(2027, 3, 31))
    assert contribution_period(rule, date(2026, 6, 30)) == (date(2026, 4, 1), date(2026, 9, 30))


def test_esi_wage_basis_switches_with_the_labour_codes():
    salary = {"basic": 6_000, "hra": 14_000}        # ₹20,000 gross; statutory wages ₹10,000 after the add-back
    before, after = payslip(BEFORE, salary=salary), payslip(AFTER, salary=salary)
    assert param("esi", BEFORE, "wage_basis") == "gross_earnings" and param("esi", AFTER, "wage_basis") == "statutory_wages"
    assert before["statutory"]["esi"]["wages_minor"] == 20_000_00
    assert after["statutory"]["esi"]["wages_minor"] == after["totals"]["statutory_wages_minor"] == 10_000_00
    assert before["columns"]["esi_covered"] and after["columns"]["esi_covered"]


# --- state levies ----------------------------------------------------------------------------------------------


def test_professional_tax_slabs_are_state_keyed_with_month_specific_amounts():
    ka, mh, tg, dl = (ruleset(NOW, s).get("pt") for s in ("KA", "MH", "TG", "DL"))
    top = ka.params["slabs"][-1]
    assert compute_pt(basis_minor=top["from_minor"], month=1, gender=None, rule=ka) == top["amount_minor"]
    assert compute_pt(basis_minor=top["from_minor"], month=2, gender=None, rule=ka) == top["month_amounts_minor"]["2"]
    assert compute_pt(basis_minor=top["from_minor"] - 1, month=2, gender=None, rule=ka) == 0
    # Maharashtra: the women's slab applies only to employees recorded as female.
    female = mh.params["slabs_by_gender"]["female"][-1]
    middle = mh.params["slabs"][1]
    assert compute_pt(basis_minor=middle["from_minor"], month=6, gender="male", rule=mh) == middle["amount_minor"]
    assert compute_pt(basis_minor=middle["from_minor"], month=6, gender=None, rule=mh) == middle["amount_minor"]
    assert compute_pt(basis_minor=middle["from_minor"], month=6, gender="female", rule=mh) == 0
    assert compute_pt(basis_minor=female["from_minor"], month=2, gender="female", rule=mh) == female["month_amounts_minor"]["2"]
    assert compute_pt(basis_minor=tg.params["slabs"][1]["from_minor"], month=3, gender=None, rule=tg) == tg.params["slabs"][1]["amount_minor"]
    assert compute_pt(basis_minor=10_00_000_00, month=3, gender=None, rule=dl) == 0     # no professional tax in Delhi
    # The Karnataka rule in force before April 2025 has no February amount.
    old = ruleset(date(2025, 2, 28), "KA").get("pt")
    assert compute_pt(basis_minor=top["from_minor"], month=2, gender=None, rule=old) == old.params["slabs"][-1]["amount_minor"]


def test_labour_welfare_fund_is_deducted_only_in_the_rule_months():
    ka, mh = ruleset(NOW, "KA").get("lwf"), ruleset(NOW, "MH").get("lwf")
    slab = ka.params["slabs"][0]
    assert compute_lwf(basis_minor=50_000_00, month=12, rule=ka) == (slab["employee_minor"], slab["employer_minor"])
    assert all(compute_lwf(basis_minor=50_000_00, month=m, rule=ka) == (0, 0) for m in range(1, 12))
    assert [m for m in range(1, 13) if compute_lwf(basis_minor=50_000_00, month=m, rule=mh) != (0, 0)] == mh.params["deduction_months"]
    with pytest.raises(RuleMissing):
        RuleSet(on=NOW, state="GA").get("pt")       # a state with no rule on file is an error, never ₹0


# --- TDS ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("on, regime, label", [(date(2025, 6, 30), "ITA_1961", "2025-26"),
                                               (date(2026, 3, 31), "ITA_1961", "2025-26"),
                                               (date(2026, 4, 30), "ITA_2025", "2026-27"),
                                               (date(2027, 3, 31), "ITA_2025", "2026-27")])
@pytest.mark.parametrize("option", ["new", "old"])
def test_tds_regime_is_selected_by_financial_year(on, regime, label, option):
    result = payslip(on, salary={"basic": 100_000, "hra": 100_000}, option=option)
    tds = result["statutory"]["tds"]
    assert (tds["regime"], tds["tax_year"], tds["option"]) == (regime, label, option)
    citation = next(c for c in result["citations"] if c["code"] == "tds.salary.slabs")
    assert citation["regime"] == regime and citation["key"] == option and citation["verification_status"] == "unverified"


def test_a_tax_year_without_a_slab_rule_is_an_error_not_a_guess():
    on = date(2027, 4, 30)                                      # FY 2027-28: nothing seeded
    assert not ruleset(on).has("tds")
    with pytest.raises(RuleMissing) as exc:
        payslip(on, salary={"basic": 100_000})
    assert exc.value.status == 422 and exc.value.code == "statutory_rule_missing"


@pytest.mark.parametrize("on", [date(2025, 12, 31), date(2026, 12, 31)])
@pytest.mark.parametrize("option", ["new", "old"])
@pytest.mark.parametrize("income_rupees", [240_000, 500_000, 700_000, 1_200_000, 1_210_000, 1_275_000, 1_800_000, 4_000_000])
def test_annual_tax_matches_the_slab_rule(on, option, income_rupees):
    rule = ruleset(on, option=option).get("tds")
    assert tax_for_year(income_rupees * 100, rule)["total_minor"] == expected_tax(income_rupees * 100, rule.params)


def test_rebate_and_marginal_relief_around_the_limit():
    rule = ruleset(NOW).get("tds")
    limit = rule.params["rebate"]["income_limit_minor"]
    assert tax_for_year(limit, rule)["total_minor"] == 0
    just_over = tax_for_year(limit + 10_000_00, rule)
    # Earning ₹10,000 more may not cost more than ₹10,000 of tax (plus cess).
    assert just_over["slab_tax_minor"] - just_over["rebate_minor"] == 10_000_00
    far = limit + 5_00_000_00
    assert tax_for_year(far, rule)["rebate_minor"] == 0


def test_surcharge_marginal_relief_caps_the_jump_at_the_threshold():
    rule = ruleset(NOW).get("tds")
    threshold = rule.params["surcharge"][0]["above_minor"]
    at, over = tax_for_year(threshold, rule), tax_for_year(threshold + 1_000_00, rule)
    assert at["surcharge_minor"] == 0
    cess = Decimal(rule.params["cess_bps"]) / 10_000
    extra = (over["slab_tax_minor"] + over["surcharge_minor"]) - at["slab_tax_minor"]
    assert 0 < extra <= 1_000_00 and over["total_minor"] - at["total_minor"] <= int(1_000_00 * (1 + cess)) + 1_000


def test_monthly_tds_is_reprojected_from_year_to_date_and_remaining_months():
    on = date(2026, 12, 31)                      # December: 3 pay months remain after this one
    monthly = 200_000_00
    p = ruleset(on).get("tds").params
    ytd, deducted = 8 * monthly, 8 * 15_000_00
    result = payslip(on, salary={"basic": 100_000, "hra": 100_000},
                     tax=TaxContext(option="new", taxable_ytd_minor=ytd, tds_ytd_minor=deducted))
    annual = ytd + monthly + 3 * monthly
    taxable = rounded(Decimal(annual - p["standard_deduction_minor"]), p["rounding"]["taxable_income"])
    tax = expected_tax(taxable, p)
    tds = result["statutory"]["tds"]
    assert tds["annual_income_minor"] == annual and tds["taxable_income_minor"] == taxable and tds["instalments"] == 4
    assert tds["annual_tax_minor"] == tax
    assert result["columns"]["tds_minor"] == rounded(Decimal(tax - deducted) / 4, p["rounding"]["monthly_tds"])
    # The last month of the tax year collects whatever is still owed.
    march = payslip(date(2027, 3, 31), salary={"basic": 100_000, "hra": 100_000},
                    tax=TaxContext(option="new", taxable_ytd_minor=11 * monthly, tds_ytd_minor=11 * 15_000_00))
    assert march["statutory"]["tds"]["instalments"] == 1
    assert march["columns"]["tds_minor"] == march["statutory"]["tds"]["annual_tax_minor"] - 11 * 15_000_00


def test_old_regime_uses_declared_deductions_and_professional_tax_new_regime_ignores_them():
    context = TaxContext(option="old", declared_deductions_minor=2_00_000_00)
    old = payslip(NOW, salary={"basic": 80_000, "hra": 70_000}, option="old", tax=context)["statutory"]["tds"]
    new = payslip(NOW, salary={"basic": 80_000, "hra": 70_000}, option="new",
                  tax=replace(context, option="new"))["statutory"]["tds"]
    assert old["declared_deductions_minor"] == 2_00_000_00 and old["professional_tax_minor"] > 0
    assert new["declared_deductions_minor"] == 0 and new["professional_tax_minor"] == 0
    assert old["standard_deduction_minor"] == param("tds", NOW, "standard_deduction_minor", option="old")
    assert new["standard_deduction_minor"] == param("tds", NOW, "standard_deduction_minor", option="new")


def test_off_cycle_bonus_is_taxed_at_the_marginal_rate_and_carries_no_state_levies():
    bonus = OneTime(replace(OTHER_DEDUCTION, code="BONUS", label="Bonus", kind="earning", taxable=True, counts_in_remuneration=True), 3_00_000_00)
    context = TaxContext(option="new", taxable_ytd_minor=9 * 200_000_00, tds_ytd_minor=9 * 15_000_00)
    result = payslip(NOW, salary={"basic": 100_000, "hra": 100_000}, kind="off_cycle", one_time=(bonus,), tax=context)
    p = ruleset(NOW).get("tds").params
    base_income = 9 * 200_000_00 + 3 * 200_000_00        # regular salary already paid for December + Jan..Mar projected
    with_bonus = expected_tax(rounded(Decimal(base_income + 3_00_000_00 - p["standard_deduction_minor"]), p["rounding"]["taxable_income"]), p)
    without = expected_tax(rounded(Decimal(base_income - p["standard_deduction_minor"]), p["rounding"]["taxable_income"]), p)
    assert result["columns"]["tds_minor"] == rounded(Decimal(with_bonus - without), p["rounding"]["monthly_tds"])
    assert result["totals"]["gross_minor"] == 3_00_000_00 and result["columns"]["pt_minor"] == 0
    assert result["columns"]["lwf_employee_minor"] == 0 and len(result["earnings"]) == 1


# --- golden payslips: every number derived from the seeded parameters ---------------------------------------


def test_golden_payslip_full_month_karnataka_december():
    """₹40,000 basic + ₹25,000 HRA + ₹15,000 special, Karnataka, December 2026 (LWF month), PF on the ceiling."""
    on = date(2026, 12, 31)
    result = payslip(on, salary={"basic": 40_000, "hra": 25_000, "special": 15_000})
    epf, pt, lwf, tds, gratuity, wages = (ruleset(on).get(n).params for n in ("epf", "pt", "lwf", "tds", "gratuity", "wages"))
    gross = 80_000_00
    statutory_wages = 40_000_00 + max(0, 40_000_00 - int(pct(gross, wages["excluded_share_cap_bps"])))
    base = min(statutory_wages, epf["wage_ceiling_minor"])
    employee_pf = rounded(pct(base, epf["employee_rate_bps"]), epf["rounding"]["contribution"])
    eps = rounded(pct(min(base, epf["eps_wage_ceiling_minor"]), epf["eps_rate_bps"]), epf["rounding"]["contribution"])
    employer_pf = rounded(pct(base, epf["employer_rate_bps"]), epf["rounding"]["contribution"]) - eps
    edli = rounded(pct(min(base, epf["edli_wage_ceiling_minor"]), epf["edli_rate_bps"]), epf["rounding"]["charges"])
    admin = rounded(pct(base, epf["admin_rate_bps"]), epf["rounding"]["charges"])
    pt_amount = pt["slabs"][-1]["amount_minor"]
    lwf_slab = lwf["slabs"][0]
    accrual = rounded(Decimal(statutory_wages) * gratuity["formula"]["days_wages_per_year"]
                      / gratuity["formula"]["month_divisor_days"] / gratuity["formula"]["accrual_months_per_year"],
                      gratuity["rounding"]["accrual"])
    annual = gross * 4                                                   # December + three projected months, nothing YTD
    taxable = rounded(Decimal(annual - tds["standard_deduction_minor"]), tds["rounding"]["taxable_income"])
    monthly_tds = rounded(Decimal(expected_tax(taxable, tds)) / 4, tds["rounding"]["monthly_tds"])

    c, t = result["columns"], result["totals"]
    assert t["gross_minor"] == gross and t["statutory_wages_minor"] == statutory_wages == 40_000_00
    assert (c["epf_employee_minor"], c["eps_minor"], c["epf_employer_minor"], c["edli_minor"], c["epf_admin_minor"]) == \
        (employee_pf, eps, employer_pf, edli, admin)
    assert c["esi_covered"] is False and c["esi_employee_minor"] == 0       # above the ESI threshold
    assert c["pt_minor"] == pt_amount
    assert (c["lwf_employee_minor"], c["lwf_employer_minor"]) == (lwf_slab["employee_minor"], lwf_slab["employer_minor"])
    assert c["tds_minor"] == monthly_tds and c["gratuity_accrual_minor"] == accrual
    deductions = employee_pf + pt_amount + lwf_slab["employee_minor"] + monthly_tds
    assert t["total_deductions_minor"] == deductions and t["net_minor"] == gross - deductions
    assert t["employer_contributions_minor"] == employer_pf + eps + edli + admin + lwf_slab["employer_minor"] + accrual
    assert result["unverified_rules"] is True
    assert {c["code"] for c in result["citations"]} == {"wages.definition", "epf.contribution", "esi.contribution",
                                                        "pt.slabs", "lwf.contribution", "gratuity.rules", "tds.salary.slabs"}
    # The trace explains every statutory figure with its formula, inputs and rule.
    by_figure = {item["figure"]: item for item in result["trace"]}
    for figure in ("wages.statutory", "epf.employee", "epf.eps", "pt.employee", "lwf.employee", "tds.monthly",
                   "gratuity.accrual", "net_pay", "earning.BASIC"):
        assert by_figure[figure]["formula"] and isinstance(by_figure[figure]["inputs"], dict)
    assert by_figure["epf.employee"]["rule"]["code"] == "epf.contribution"
    assert by_figure["epf.employee"]["amount_minor"] == employee_pf and by_figure["net_pay"]["amount_minor"] == t["net_minor"]


def test_golden_payslip_esi_covered_joiner_in_maharashtra_february():
    """A woman joining on 9 February 2027 in Maharashtra on ₹9,000 basic + ₹9,000 HRA: prorated 20/28, ESI
    covered, women's PT slab, no LWF outside June/December."""
    on = date(2027, 2, 28)
    employee = EmployeeFacts("permanent", date(2027, 2, 9), gender="female", work_state="MH")
    result = payslip(on, employee, state="MH", salary={"basic": 9_000, "hra": 9_000})
    rules = ruleset(on, "MH")
    epf, esi, pt, wages = (rules.get(n).params for n in ("epf", "esi", "pt", "wages"))
    earned = rounded(Decimal(9_000_00) * 20 / 28, {"mode": "half_up", "unit_minor": 1})
    gross = 2 * earned
    statutory_wages = earned + max(0, earned - int(pct(gross, wages["excluded_share_cap_bps"])))
    esi_wages = statutory_wages if esi["wage_basis"] == "statutory_wages" else gross
    c, t = result["columns"], result["totals"]
    assert [e["amount_minor"] for e in result["earnings"]] == [earned, earned]
    assert t["statutory_wages_minor"] == statutory_wages
    assert c["epf_employee_minor"] == rounded(pct(statutory_wages, epf["employee_rate_bps"]), epf["rounding"]["contribution"])
    assert c["esi_covered"] is True
    assert c["esi_employee_minor"] == rounded(pct(esi_wages, esi["employee_rate_bps"]), esi["rounding"]["contribution"])
    assert c["esi_employer_minor"] == rounded(pct(esi_wages, esi["employer_rate_bps"]), esi["rounding"]["contribution"])
    assert c["pt_minor"] == 0 and gross < pt["slabs_by_gender"]["female"][-1]["from_minor"]
    assert c["lwf_employee_minor"] == 0 and c["tds_minor"] == 0
    assert t["net_minor"] == gross - c["epf_employee_minor"] - c["esi_employee_minor"]
    assert {c["jurisdiction"] for c in result["citations"] if c["code"] in ("pt.slabs", "lwf.contribution")} == {"IN-MH"}


def test_golden_payslip_high_earner_old_regime_with_voluntary_pf_and_overtime():
    on = date(2026, 11, 30)
    employee = replace(PERMANENT, pf_wage_basis="actual", vpf_rate_bps=800, esi_applicable=False)
    context = TaxContext(option="old", taxable_ytd_minor=7 * 300_000_00, tds_ytd_minor=7 * 50_000_00,
                         pt_ytd_minor=7 * 200_00, declared_deductions_minor=1_50_000_00)
    result = payslip(on, employee, option="old", salary={"basic": 150_000, "hra": 100_000, "special": 50_000},
                     overtime_hours=Fraction(10), tax=context)
    rules = ruleset(on, option="old")
    epf, tds, ot, pt = (rules.get(n).params for n in ("epf", "tds", "overtime", "pt"))
    overtime = rounded(Decimal(300_000_00) / (ot["monthly_divisor_days"] * ot["hours_per_day"]) * 10
                       * ot["multiplier_bps"] / 10_000, ot["rounding"]["amount"])
    gross = 300_000_00 + overtime
    assert result["totals"]["gross_minor"] == gross and result["earnings"][-1]["code"] == "OVERTIME"
    # Overtime is an excluded payment: wages stay at basic, and allowances (50%) + overtime tip just over the cap.
    wages = 150_000_00 + max(0, rounded(Decimal(150_000_00 + overtime) - pct(gross, rules.get("wages").params["excluded_share_cap_bps"]),
                                        {"mode": "half_up", "unit_minor": 1}))
    assert result["totals"]["statutory_wages_minor"] == wages
    c = result["columns"]
    assert c["epf_employee_minor"] == rounded(pct(wages, epf["employee_rate_bps"]), epf["rounding"]["contribution"])
    assert c["vpf_minor"] == rounded(pct(wages, 800), epf["rounding"]["contribution"])
    pt_slab = pt["slabs"][-1]
    # Paid so far + November + the four months still to come (December, January, March and the February amount).
    pt_year = 7 * 200_00 + pt_slab["amount_minor"] + 3 * pt_slab["amount_minor"] + pt_slab["month_amounts_minor"]["2"]
    annual = 7 * 300_000_00 + gross + 4 * 300_000_00
    taxable = rounded(Decimal(annual - tds["standard_deduction_minor"] - 1_50_000_00 - pt_year), tds["rounding"]["taxable_income"])
    info = result["statutory"]["tds"]
    assert info["professional_tax_minor"] == pt_year and info["taxable_income_minor"] == taxable
    assert info["annual_tax_minor"] == expected_tax(taxable, tds)
    assert c["tds_minor"] == rounded(Decimal(info["annual_tax_minor"] - 7 * 50_000_00) / 5, tds["rounding"]["monthly_tds"])
    assert result["totals"]["net_minor"] == gross - c["epf_employee_minor"] - c["vpf_minor"] - c["pt_minor"] - c["tds_minor"]


# --- negative net pay is impossible --------------------------------------------------------------------------------


def test_deductions_are_capped_statutory_first_then_by_priority_and_the_shortfall_is_carried_forward():
    advance = AdjustmentLine("salary_advance", "deduction", "ADVANCE", "Salary advance", 60_000_00, cap_priority=10,
                             reference_type="salary_advance", reference_id="adv-1", account="employee_advances")
    gym = AdjustmentLine("perks", "deduction", "GYM", "Gym", 5_000_00, cap_priority=90, reference_type="perk",
                         reference_id="gym-1")
    canteen = OneTime(OTHER_DEDUCTION, 3_000_00)     # cap priority 100
    context = TaxContext(option="new", taxable_ytd_minor=8 * 250_000_00, tds_ytd_minor=0)   # a big TDS catch-up
    result = payslip(NOW, salary={"basic": 125_000, "hra": 125_000}, lop_days=Fraction(25), adjustments=(advance, gym),
                     one_time=(canteen,), tax=context)
    t = result["totals"]
    by_code = {d["code"]: d for d in result["deductions"]}
    assert t["net_minor"] == 0 and t["total_deductions_minor"] == t["total_earnings_minor"]
    statutory_due = sum(d["requested_minor"] for d in result["deductions"] if d["statutory"])
    left = max(0, t["total_earnings_minor"] - min(statutory_due, t["total_earnings_minor"]))
    # Statutory deductions are met first, in full if earnings allow; the advance (priority 10) gets what remains.
    assert by_code["EPF"]["shortfall_minor"] == 0 and by_code["PT"]["shortfall_minor"] == 0
    assert by_code["ADVANCE"]["amount_minor"] == min(60_000_00, left)
    assert by_code["GYM"]["amount_minor"] == 0 and by_code["CANTEEN"]["amount_minor"] == 0
    told = {a["code"]: a for a in result["adjustments"]}
    assert told["ADVANCE"]["applied_minor"] + told["ADVANCE"]["carried_forward_minor"] == 60_000_00
    assert told["GYM"] == {**told["GYM"], "applied_minor": 0, "carried_forward_minor": 5_000_00}
    # Only non-provider deductions become payroll carry-forwards; providers own their own balances.
    assert result["carry_forwards"] == [{"code": "CANTEEN", "label": "Canteen recovery", "amount_minor": 3_000_00,
                                         "cap_priority": 100, "account": None}]
    assert t["shortfall_minor"] == sum(d["shortfall_minor"] for d in result["deductions"] if not d["statutory"])


def test_tenant_attestation_clears_the_unverified_flag_without_touching_the_rule():
    rules = ruleset(NOW)
    for name, rule in list(rules.rules.items()):
        rules.rules[name] = replace(rule, attestation="confirmed")
    result = compute_payslip(PayslipInput(kind="regular", period_start=date(2026, 12, 1), period_end=NOW,
                                          employee=PERMANENT, segments=(segment(date(2020, 1, 1), basic=30_000),)), rules)
    assert result["unverified_rules"] is False
    assert all(c["verification_status"] == "unverified" and c["attestation"] == "confirmed" for c in result["citations"])
    assert view(SEED[0]).verified is False
