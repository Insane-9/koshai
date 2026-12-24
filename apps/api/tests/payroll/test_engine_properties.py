"""Property-based tests: whatever the salary structure, attendance, tax history and deductions,
net pay is never negative and the payroll journal equals the payslips to the paisa."""

from __future__ import annotations

import uuid
from datetime import date
from fractions import Fraction

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from koshai.modules.payroll import journal
from koshai.modules.payroll.engine import (
    AdjustmentLine,
    CarryForward,
    EmployeeFacts,
    OneTime,
    PayslipInput,
    TaxContext,
    compute_payslip,
)
from koshai.modules.payroll.engine.proration import month_bounds
from tests.payroll.support import OTHER_DEDUCTION, ruleset, segment

MONTHS = [date(2026, 11, 1), date(2026, 12, 1), date(2027, 2, 1), date(2025, 10, 1), date(2026, 2, 1)]
STATES = ["KA", "MH", "TG", "DL"]
RULES = {(m, s, o): ruleset(month_bounds(m)[1], s, o) for m in MONTHS for s in STATES for o in ("new", "old")}

money = st.integers(min_value=0, max_value=5_00_000)


@st.composite
def payslip_inputs(draw) -> tuple[PayslipInput, tuple[date, str, str]]:
    month, state, option = draw(st.sampled_from(MONTHS)), draw(st.sampled_from(STATES)), draw(st.sampled_from(["new", "old"]))
    first, last = month_bounds(month)
    join_day = draw(st.integers(min_value=1, max_value=last.day))
    joined = draw(st.sampled_from([date(2020, 1, 1), first.replace(day=join_day)]))
    exit_date = draw(st.one_of(st.none(), st.integers(min_value=joined.day if joined >= first else 1, max_value=last.day)
                               .map(lambda d: first.replace(day=d))))
    active = ((exit_date or last) - max(first, joined)).days + 1
    lop = Fraction(draw(st.integers(min_value=0, max_value=2 * active)), 2)
    employee = EmployeeFacts(
        draw(st.sampled_from(["permanent", "fixed_term", "contract", "intern"])), joined, exit_date=exit_date,
        exit_reason="resignation" if exit_date else None, gender=draw(st.sampled_from([None, "female", "male"])),
        work_state=state, pf_applicable=draw(st.booleans()),
        pf_wage_basis=draw(st.sampled_from(["statutory_ceiling", "actual"])), eps_member=draw(st.booleans()),
        vpf_rate_bps=draw(st.sampled_from([0, 0, 500, 8800])), esi_applicable=draw(st.booleans()),
        pt_applicable=draw(st.booleans()), lwf_applicable=draw(st.booleans()))
    adjustments = tuple(
        AdjustmentLine(provider=f"p{i}", kind=draw(st.sampled_from(["earning", "deduction"])), code=f"ADJ{i}",
                       label=f"Adjustment {i}", amount_minor=draw(st.integers(min_value=1, max_value=3_00_000_00)),
                       cap_priority=draw(st.integers(min_value=1, max_value=200)), taxable=draw(st.booleans()),
                       reference_type="test", reference_id=str(i),
                       account=draw(st.sampled_from([None, "employee_advances", "reimbursements_payable"])))
        for i in range(draw(st.integers(min_value=0, max_value=3))))
    one_time = tuple(OneTime(OTHER_DEDUCTION, draw(st.integers(min_value=1, max_value=2_00_000_00)))
                     for _ in range(draw(st.integers(min_value=0, max_value=1))))
    carried = tuple(CarryForward(id=str(i), code="OLD", label="Earlier shortfall",
                                 amount_minor=draw(st.integers(min_value=1, max_value=1_00_000_00)))
                    for i in range(draw(st.integers(min_value=0, max_value=1))))
    tax = TaxContext(option=option, taxable_ytd_minor=draw(st.integers(min_value=0, max_value=5_00_00_000_00)),
                     tds_ytd_minor=draw(st.integers(min_value=0, max_value=50_00_000_00)),
                     declared_deductions_minor=draw(st.integers(min_value=0, max_value=5_00_000_00)))
    inp = PayslipInput(
        kind="regular", period_start=first, period_end=last, employee=employee,
        segments=(segment(date(2019, 1, 1), basic=draw(money), hra=draw(money), special=draw(money), fixed=draw(st.integers(0, 20_000))),),
        tax=tax, lop_days=lop, overtime_hours=Fraction(draw(st.integers(min_value=0, max_value=60)), 2),
        one_time=one_time, adjustments=adjustments, carry_forwards=carried,
        esi_prior_covered=draw(st.booleans()), gratuity_accrual=draw(st.booleans()))
    return inp, (month, state, option)


def as_row(result: dict, cost_center: uuid.UUID | None) -> dict:
    return {**result["columns"], "net_minor": result["totals"]["net_minor"], "cost_center_id": cost_center,
            "lines": {"earnings": result["earnings"], "deductions": result["deductions"]}}


@settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(payslip_inputs())
def test_net_pay_is_never_negative_and_the_payslip_adds_up(case):
    inp, key = case
    result = compute_payslip(inp, RULES[key])
    t, c = result["totals"], result["columns"]
    assert t["net_minor"] >= 0
    assert t["net_minor"] == t["total_earnings_minor"] - t["total_deductions_minor"]
    assert t["total_earnings_minor"] == sum(e["amount_minor"] for e in result["earnings"])
    assert t["total_deductions_minor"] == sum(d["amount_minor"] for d in result["deductions"]) <= t["total_earnings_minor"]
    assert all(0 <= d["amount_minor"] <= d["requested_minor"] and d["amount_minor"] + d["shortfall_minor"] == d["requested_minor"]
               for d in result["deductions"])
    assert all(v >= 0 for k, v in c.items() if k.endswith("_minor"))
    # A lower-priority deduction is never served while a higher-priority one is short.
    seen_short = False
    for d in result["deductions"]:
        assert not (seen_short and d["amount_minor"] > 0), result["deductions"]
        seen_short = seen_short or d["shortfall_minor"] > 0
    # Providers are told exactly what was applied; nothing is lost between request, applied and carried forward.
    for told, asked in zip(result["adjustments"], inp.adjustments, strict=True):
        assert told["applied_minor"] + told["carried_forward_minor"] == asked.amount_minor
        assert asked.kind == "deduction" or told["applied_minor"] == asked.amount_minor
    assert t["shortfall_minor"] == sum(a["carried_forward_minor"] for a in result["adjustments"]) \
        + sum(x["amount_minor"] for x in result["carry_forwards"])
    assert all(isinstance(i["amount_minor"], int) for i in result["trace"])


@settings(max_examples=120, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(st.lists(payslip_inputs(), min_size=1, max_size=6), st.integers(min_value=0, max_value=1_000_00))
def test_run_totals_always_equal_the_journal(cases, establishment_charge):
    centers = [None, uuid.uuid4(), uuid.uuid4()]
    rows = [as_row(compute_payslip(inp, RULES[key]), centers[i % 3]) for i, (inp, key) in enumerate(cases)]
    total = lambda column: sum(r[column] for r in rows)  # noqa: E731
    book_preview: journal.Ledger = {}
    for r in rows:
        journal.add_payslip(book_preview, r)
    if not any(book_preview.values()) and not establishment_charge:
        return                                                     # nothing net posted: there is no journal
    run = {"id": uuid.uuid4(), "entity_id": uuid.uuid4(), "kind": "regular", "seq": 0, "period_start": date(2026, 11, 1),
           "period_end": date(2026, 11, 30), "pay_date": date(2026, 11, 30),
           "establishment_charges": [{"amount_minor": establishment_charge}] if establishment_charge else []}
    entry = journal.run_journal(run, rows)                         # JournalIn refuses anything unbalanced

    def net(account: str) -> int:                                  # credits minus debits
        return sum(x.credit_minor - x.debit_minor for x in entry.lines if x.account == account)

    assert sum(x.debit_minor for x in entry.lines) == sum(x.credit_minor for x in entry.lines)
    assert net("salaries_payable") == total("net_minor")
    assert net("tds_salary_payable") == total("tds_minor") and net("pt_payable") == total("pt_minor")
    assert net("esi_payable") == total("esi_employee_minor") + total("esi_employer_minor")
    assert net("lwf_payable") == total("lwf_employee_minor") + total("lwf_employer_minor")
    assert net("pf_payable") == sum(total(k) for k in ("epf_employee_minor", "vpf_minor", "epf_employer_minor", "eps_minor",
                                                       "edli_minor", "epf_admin_minor")) + establishment_charge
    assert net("gratuity_provision") == total("gratuity_accrual_minor") == -net("gratuity_expense")
    assert -net("employer_esi_expense") == total("esi_employer_minor")
    # Salary cost = gross earnings, less deductions that have no account of their own (they reduce the cost).
    gross = sum(e["amount_minor"] for r in rows for e in r["lines"]["earnings"] if not e.get("account"))
    unassigned = sum(d["amount_minor"] for r in rows for d in r["lines"]["deductions"] if not d["statutory"] and not d.get("account"))
    assert -net("salaries_expense") == gross - unassigned
    # Cost-centre tagging never changes the totals.
    tagged = sum(x.debit_minor - x.credit_minor for x in entry.lines if x.cost_center_id is not None)
    untagged_expense = sum(x.debit_minor - x.credit_minor for x in entry.lines if x.cost_center_id is None
                           and x.account in ("salaries_expense", *journal.EMPLOYER_COLUMNS))
    assert tagged + untagged_expense == gross - unassigned + sum(
        total(k) for k in ("epf_employer_minor", "eps_minor", "edli_minor", "epf_admin_minor", "esi_employer_minor",
                           "lwf_employer_minor", "gratuity_accrual_minor")) + establishment_charge
