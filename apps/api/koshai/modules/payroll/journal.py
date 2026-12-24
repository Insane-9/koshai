"""Payroll journals, built as pure functions of the stored payslips so that the books can be
proven equal to the payslips, to the paisa, before anything is posted."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from koshai.modules.ledger.service import JournalBuilder, JournalIn

SALARIES = "salaries_expense"
EMPLOYER_COLUMNS = {
    "employer_pf_expense": ("epf_employer_minor", "eps_minor", "edli_minor", "epf_admin_minor"),
    "employer_esi_expense": ("esi_employer_minor",),
    "employer_lwf_expense": ("lwf_employer_minor",),
    "gratuity_expense": ("gratuity_accrual_minor",),
}
PAYABLE_COLUMNS = {
    "pf_payable": ("epf_employee_minor", "vpf_minor", "epf_employer_minor", "eps_minor", "edli_minor", "epf_admin_minor"),
    "esi_payable": ("esi_employee_minor", "esi_employer_minor"),
    "pt_payable": ("pt_minor",),
    "lwf_payable": ("lwf_employee_minor", "lwf_employer_minor"),
    "tds_salary_payable": ("tds_minor",),
    "gratuity_provision": ("gratuity_accrual_minor",),
}

Ledger = dict[tuple[str, uuid.UUID | None], int]  # (account, cost centre) -> debit positive / credit negative


def add_payslip(book: Ledger, slip: Mapping[str, Any], *, skip_earning_codes: frozenset[str] = frozenset()) -> None:
    """Add one payslip's postings to ``book``. Balanced by construction of the payslip itself:
    earnings + employer contributions = deductions + employer contributions + net pay."""
    center = slip.get("cost_center_id")
    lines = slip["lines"]

    def post(account: str | None, amount: int) -> None:
        key = (account or SALARIES, center if account in (None, SALARIES, *EMPLOYER_COLUMNS) else None)
        book[key] = book.get(key, 0) + amount

    for earning in lines["earnings"]:
        if earning["code"] not in skip_earning_codes:
            post(earning.get("account"), int(earning["amount_minor"]))
    for account, columns in EMPLOYER_COLUMNS.items():
        post(account, sum(int(slip[c]) for c in columns))
    for account, columns in PAYABLE_COLUMNS.items():
        post(account, -sum(int(slip[c]) for c in columns))
    for deduction in lines["deductions"]:
        if not deduction["statutory"]:
            post(deduction.get("account"), -int(deduction["amount_minor"]))
    post("salaries_payable", -int(slip["net_minor"]))


def build(book: Ledger, *, entry_date: date, narration: str, entity_id: uuid.UUID, source_type: str,
          source_id: uuid.UUID, idempotency_key: str, metadata: dict[str, Any]) -> JournalIn:
    builder = JournalBuilder(entry_date=entry_date, narration=narration, entity_id=entity_id, entry_type="payroll",
                             source_type=source_type, source_id=source_id, idempotency_key=idempotency_key,
                             metadata=metadata)
    for (account, center), amount in sorted(book.items(), key=lambda kv: (kv[1] < 0, kv[0][0], str(kv[0][1] or ""))):
        builder.debit(account, amount, **({"cost_center_id": center} if center else {}))
    return builder.build()


def run_journal(run: Mapping[str, Any], payslips: Sequence[Mapping[str, Any]]) -> JournalIn:
    """Salaries and employer contributions DR (by cost centre); salaries payable and statutory
    payables CR; gratuity provision accrued."""
    book: Ledger = {}
    for slip in payslips:
        add_payslip(book, slip)
    for charge in run.get("establishment_charges") or []:
        book[("employer_pf_expense", None)] = book.get(("employer_pf_expense", None), 0) + int(charge["amount_minor"])
        book[("pf_payable", None)] = book.get(("pf_payable", None), 0) - int(charge["amount_minor"])
    label = run["period_start"].strftime("%b %Y")
    title = f"Payroll {label}" if run["kind"] == "regular" else f"Off-cycle payroll {label} #{run['seq']}"
    return build(book, entry_date=run["period_end"], narration=f"{title} · {len(payslips)} {'person' if len(payslips) == 1 else 'people'}",
                 entity_id=run["entity_id"], source_type="payroll_run", source_id=run["id"],
                 idempotency_key=f"payroll_run:{run['id']}",
                 metadata={"period": run["period_start"].isoformat(), "kind": run["kind"],
                           "employees": len(payslips), "pay_date": run["pay_date"].isoformat()})


def settlement_journal(settlement: Mapping[str, Any], slip: Mapping[str, Any], *, accrued_provision_minor: int,
                       gratuity_minor: int) -> JournalIn:
    """A settlement posts like a payslip, except gratuity: the employee's accrued provision is
    released in full; what is paid beyond it is expensed, what is not needed is written back."""
    book: Ledger = {}
    add_payslip(book, slip, skip_earning_codes=frozenset({"GRATUITY"}))
    center = slip.get("cost_center_id")
    if accrued_provision_minor:
        book[("gratuity_provision", None)] = book.get(("gratuity_provision", None), 0) + accrued_provision_minor
    difference = gratuity_minor - accrued_provision_minor
    if difference:
        book[("gratuity_expense", center)] = book.get(("gratuity_expense", center), 0) + difference
    return build({k: v for k, v in book.items() if v}, entry_date=settlement["last_working_day"],
                 narration=f"Full and final settlement · {slip['snapshot']['employee']['employee_code']}",
                 entity_id=settlement["entity_id"], source_type="fnf_settlement", source_id=settlement["id"],
                 idempotency_key=f"fnf_settlement:{settlement['id']}",
                 metadata={"employee_id": str(settlement["employee_id"]), "exit_reason": settlement["exit_reason"],
                           "gratuity_minor": gratuity_minor, "provision_released_minor": accrued_provision_minor})


def payment_journal(*, entity_id: uuid.UUID, paid_on: date, net_minor: int, bank_account: str, narration: str,
                    source_type: str, source_id: uuid.UUID) -> JournalIn:
    builder = JournalBuilder(entry_date=paid_on, narration=narration, entity_id=entity_id, source_type=source_type,
                             source_id=source_id, idempotency_key=f"{source_type}_payment:{source_id}")
    builder.debit("salaries_payable", net_minor)
    builder.credit(bank_account, net_minor)
    return builder.build()
