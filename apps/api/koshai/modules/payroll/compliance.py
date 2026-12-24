"""Compliance outputs for a run: statutory totals by state and the due dates taken from rules."""

from __future__ import annotations

import uuid
from typing import Any

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict
from koshai.modules.payroll.engine.base import RuleView
from koshai.modules.payroll.engine.dates import due_date
from koshai.modules.payroll.rules import EPF, ESI, LWF, PT, TDS_DEPOSIT, RuleLoader
from koshai.modules.payroll.runs import get_run


async def statutory_summary(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    run = await get_run(tx, p, run_id)
    if run["status"] in ("draft", "cancelled"):
        raise Conflict("Compute the run to see its statutory summary.", code="run_not_computed")
    states = await tx.fetch_all(
        "SELECT work_state AS state, count(*)::int AS employees, "
        " coalesce(sum(epf_employee_minor), 0)::bigint AS epf_employee_minor, coalesce(sum(vpf_minor), 0)::bigint AS vpf_minor, "
        " coalesce(sum(epf_employer_minor), 0)::bigint AS epf_employer_minor, coalesce(sum(eps_minor), 0)::bigint AS eps_minor, "
        " coalesce(sum(edli_minor), 0)::bigint AS edli_minor, coalesce(sum(epf_admin_minor), 0)::bigint AS epf_admin_minor, "
        " coalesce(sum(esi_employee_minor), 0)::bigint AS esi_employee_minor, "
        " coalesce(sum(esi_employer_minor), 0)::bigint AS esi_employer_minor, coalesce(sum(pt_minor), 0)::bigint AS pt_minor, "
        " coalesce(sum(lwf_employee_minor), 0)::bigint AS lwf_employee_minor, "
        " coalesce(sum(lwf_employer_minor), 0)::bigint AS lwf_employer_minor, coalesce(sum(tds_minor), 0)::bigint AS tds_minor "
        "FROM payslips WHERE org_id = app.current_org() AND run_id = %(r)s GROUP BY work_state ORDER BY work_state",
        {"r": run_id})
    for row in states:
        row["pf_minor"] = sum(row[k] for k in ("epf_employee_minor", "vpf_minor", "epf_employer_minor", "eps_minor",
                                               "edli_minor", "epf_admin_minor"))
        row["esi_minor"] = row["esi_employee_minor"] + row["esi_employer_minor"]
        row["lwf_minor"] = row["lwf_employee_minor"] + row["lwf_employer_minor"]
    charges = sum(int(c["amount_minor"]) for c in run["establishment_charges"])
    totals = {k: sum(int(r[k]) for r in states) for k in ("pf_minor", "esi_minor", "pt_minor", "lwf_minor", "tds_minor")}
    totals["pf_minor"] += charges
    loader = RuleLoader(tx)
    on, month = run["period_end"], run["period_start"]
    dues: list[dict[str, Any]] = []
    used: list[RuleView] = []

    def due(levy: str, amount: int, rule: RuleView, state: str | None = None) -> None:
        used.append(rule)
        dues.append({"levy": levy, "state": state, "amount_minor": amount, "due_date": due_date(rule, month),
                     "rule": rule.citation()})

    if totals["pf_minor"]:
        due("pf", totals["pf_minor"], await loader.view(EPF, on=on))
    if totals["esi_minor"]:
        due("esi", totals["esi_minor"], await loader.view(ESI, on=on))
    if totals["tds_minor"]:
        due("tds_salary", totals["tds_minor"], await loader.view(TDS_DEPOSIT, on=on))
    for row in states:
        if row["pt_minor"]:
            due("pt", row["pt_minor"], await loader.view(PT, on=on, state=row["state"]), row["state"])
        if row["lwf_minor"]:
            due("lwf", row["lwf_minor"], await loader.view(LWF, on=on, state=row["state"]), row["state"])
    return {"run_id": run_id, "period_start": run["period_start"], "period_end": run["period_end"],
            "status": run["status"], "by_state": states, "establishment_charges": run["establishment_charges"],
            "totals": totals, "dues": sorted(dues, key=lambda d: (d["due_date"], d["levy"], d["state"] or "")),
            "citations": run["rules_snapshot"],
            "unverified_rules": run["unverified_rules"] or any(not r.verified for r in used)}
