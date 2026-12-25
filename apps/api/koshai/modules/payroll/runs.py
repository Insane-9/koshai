"""Payroll runs: draft → computed → submitted → approved → posted → paid (+ cancelled).

* Computing snapshots employee data, inputs and the rule versions onto immutable-once-final payslips.
* Submitting goes through the approval engine; the approved-handler posts the payroll journal in
  the same transaction and tells adjustment providers what was actually applied.
* Between submission and payout the included employees' salary and bank details are frozen
  (enforced by the database, see migration 0150).
"""

from __future__ import annotations

import csv
import hashlib
import io
import uuid
from datetime import date
from fractions import Fraction
from typing import Any, Literal

from koshai.core import jsonio, storage
from koshai.core.clock import today_ist
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.filesafety import TEXT_TYPES
from koshai.core.money import format_inr, from_minor
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.ledger import service as ledger
from koshai.modules.payroll import adjustments as adjustment_registry
from koshai.modules.payroll import common, journal
from koshai.modules.payroll.adjustments import Adjustment, AppliedAdjustment, FinalisedPayslip, PayPeriod
from koshai.modules.payroll.engine import esi as esi_engine
from koshai.modules.payroll.engine.arrears import ArrearSource, compute_arrear_month
from koshai.modules.payroll.engine.base import Component, RuleSet, Segment
from koshai.modules.payroll.engine.payslip import (
    OVERTIME,
    STATUTORY_KEYS,
    AdjustmentLine,
    ArrearMonth,
    CarryForward,
    OneTime,
    PayslipInput,
    TaxContext,
    compute_payslip,
)
from koshai.modules.payroll.engine.proration import month_bounds
from koshai.modules.payroll.rules import EPF, ESI, GRATUITY, PAYROLL_RULE_CODES, TDS_SLABS, WAGES, RuleLoader
from koshai.modules.payroll.schemas import PayIn, RunIn, RunInputsIn

SUM_COLUMNS = (
    "gross_minor", "adjustment_earnings_minor", "total_earnings_minor", "statutory_deductions_minor",
    "other_deductions_minor", "total_deductions_minor", "net_minor", "employer_contributions_minor", "taxable_minor",
    "statutory_wages_minor", "epf_employee_minor", "vpf_minor", "epf_employer_minor", "eps_minor", "edli_minor",
    "epf_admin_minor", "esi_employee_minor", "esi_employer_minor", "pt_minor", "lwf_employee_minor",
    "lwf_employer_minor", "tds_minor", "gratuity_accrual_minor", "shortfall_minor",
)
PAYSLIP_COLUMNS = (
    "epf_employee_minor", "vpf_minor", "epf_employer_minor", "eps_minor", "edli_minor", "epf_admin_minor",
    "esi_employee_minor", "esi_employer_minor", "esi_covered", "pt_minor", "lwf_employee_minor", "lwf_employer_minor",
    "tds_minor", "gratuity_accrual_minor",
)
_FACT_COLUMNS = ("employment_type", "joining_date", "exit_date", "exit_reason", "contract_end_date", "gender",
                 "cost_center_id", "pf_applicable", "pf_wage_basis", "eps_member", "vpf_rate_bps", "vpf_fixed_minor",
                 "esi_applicable", "pt_applicable", "lwf_applicable")
_ELIGIBLE = (
    "SELECT e.* FROM employees e WHERE e.org_id = app.current_org() AND e.entity_id = %(entity)s "
    "AND e.joining_date <= %(end)s AND (e.exit_date IS NULL OR e.exit_date >= %(start)s) "
    "AND NOT EXISTS (SELECT 1 FROM fnf_settlements f WHERE f.org_id = e.org_id AND f.employee_id = e.id "
    "                AND f.status <> 'cancelled' AND f.period_start <= %(end)s) "
    "ORDER BY e.employee_code")


def _public(run: dict[str, Any]) -> dict[str, Any]:
    out = dict(run)
    out.pop("facts_hash", None)
    out["has_bank_file"] = out.pop("bank_file_object_id", None) is not None
    out["statutory_date"] = run["period_end"]
    return out


async def get_run(tx: Tx, p: Principal, run_id: uuid.UUID, *, for_update: bool = False) -> dict[str, Any]:
    run = await tx.fetch_one(
        "SELECT * FROM payroll_runs WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE" if for_update
        else "SELECT * FROM payroll_runs WHERE org_id = app.current_org() AND id = %(i)s", {"i": run_id})
    if run is None or not common.entity_visible(p, run["entity_id"]):
        raise NotFound("Payroll run not found.")
    return run


async def run_detail(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    run = await get_run(tx, p, run_id)
    out = _public(run)
    out["entity_name"] = await tx.fetch_val("SELECT name FROM entities WHERE org_id = app.current_org() AND id = %(i)s",
                                            {"i": run["entity_id"]})
    out["approval_status"] = await tx.fetch_val(
        "SELECT status FROM approval_requests WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": run["approval_request_id"]}) if run["approval_request_id"] else None
    return out


async def list_runs(tx: Tx, p: Principal, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT r.*, en.name AS entity_name, count(*) OVER () AS total FROM payroll_runs r "
        "JOIN entities en ON en.org_id = r.org_id AND en.id = r.entity_id "
        "WHERE r.org_id = app.current_org() AND (%(scope)s::uuid[] IS NULL OR r.entity_id = ANY (%(scope)s)) "
        "AND (%(status)s::text IS NULL OR r.status = %(status)s) "
        "ORDER BY r.period_start DESC, r.seq DESC, r.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        {"scope": list(p.entity_scope) if p.entity_scope is not None else None, "status": status, "l": limit, "o": offset})
    total = rows[0]["total"] if rows else 0
    items = []
    for row in rows:
        row.pop("total", None)
        for heavy in ("rules_snapshot", "warnings", "establishment_charges"):
            row.pop(heavy, None)
        items.append(_public(row))
    return {"items": items, "total": total}


async def create_run(tx: Tx, p: Principal, body: RunIn) -> dict[str, Any]:
    entity_id = body.entity_id or await ledger.default_entity_id(tx)
    if not common.entity_visible(p, entity_id) or not await tx.fetch_val(
            "SELECT 1 FROM entities WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active'", {"i": entity_id}):
        raise Invalid("Unknown legal entity.", code="unknown_entity")
    start, end = month_bounds(body.period)
    pay_date = body.pay_date or end
    if pay_date < start:
        raise Invalid("The pay date cannot be before the pay period starts.")
    await tx.lock(f"payroll-run:{entity_id}:{start.isoformat()}")
    seq = 0
    if body.kind == "regular":
        if await tx.fetch_val(
                "SELECT 1 FROM payroll_runs WHERE org_id = app.current_org() AND entity_id = %(e)s AND period_start = %(s)s "
                "AND kind = 'regular' AND status <> 'cancelled'", {"e": entity_id, "s": start}):
            raise Conflict(f"A payroll run for {start:%B %Y} already exists for this entity.", code="run_exists")
    else:
        seq = int(await tx.fetch_val(
            "SELECT coalesce(max(seq), 0) + 1 FROM payroll_runs WHERE org_id = app.current_org() AND entity_id = %(e)s "
            "AND period_start = %(s)s AND kind = 'off_cycle'", {"e": entity_id, "s": start}))
    run = await tx.fetch_one(
        "INSERT INTO payroll_runs (org_id, entity_id, kind, seq, period_start, period_end, pay_date, title, created_by) "
        "VALUES (app.current_org(), %(e)s, %(k)s, %(q)s, %(s)s, %(en)s, %(pd)s, %(t)s, %(u)s) RETURNING *",
        {"e": entity_id, "k": body.kind, "q": seq, "s": start, "en": end, "pd": pay_date, "t": body.title, "u": p.user_id})
    assert run is not None
    await tx.audit("payroll.run_created", "payroll_run", run["id"],
                   {"period": start.isoformat(), "kind": body.kind, "seq": seq, "entity_id": str(entity_id)})
    return _public(run)


async def set_inputs(tx: Tx, p: Principal, run_id: uuid.UUID, body: RunInputsIn) -> dict[str, Any]:
    run = await get_run(tx, p, run_id, for_update=True)
    if run["status"] not in ("draft", "computed"):
        raise Conflict(f"This run is {run['status']}; its inputs can no longer change.", code="run_locked")
    await common.ensure_components(tx)
    components = await common.components_by_code(tx)
    known = {r["id"] for r in await tx.fetch_all(
        "SELECT id FROM employees WHERE org_id = app.current_org() AND entity_id = %(e)s AND id = ANY (%(ids)s)",
        {"e": run["entity_id"], "ids": [x.employee_id for x in body.items]})}
    for item in body.items:
        if item.employee_id not in known:
            raise Invalid("An employee in the inputs does not belong to this run's entity.", code="unknown_employee")
        if item.lop_days > run["period_end"].day:
            raise Invalid("Loss-of-pay days exceed the days in the month.")
        for line in item.one_time:
            component = components.get(line.component_code)
            if component is None:
                raise Invalid(f"Unknown pay component {line.component_code}.", code="unknown_component")
            if component.recurring:
                raise Invalid(f"{line.component_code} is part of the salary structure; revise the salary instead.",
                              code="component_recurring")
        await tx.execute(
            "INSERT INTO payroll_run_inputs (org_id, run_id, employee_id, lop_days, overtime_hours, one_time, updated_by) "
            "VALUES (app.current_org(), %(r)s, %(e)s, %(lop)s, %(ot)s, %(one)s, %(u)s) "
            "ON CONFLICT (run_id, employee_id) DO UPDATE SET lop_days = EXCLUDED.lop_days, "
            " overtime_hours = EXCLUDED.overtime_hours, one_time = EXCLUDED.one_time, updated_by = EXCLUDED.updated_by, "
            " updated_at = clock_timestamp()",
            {"r": run_id, "e": item.employee_id, "lop": item.lop_days, "ot": item.overtime_hours,
             "one": J([x.model_dump() for x in item.one_time]), "u": p.user_id})
    if run["status"] == "computed":
        await tx.execute("UPDATE payroll_runs SET status = 'draft' WHERE org_id = app.current_org() AND id = %(i)s",
                         {"i": run_id})
    await tx.audit("payroll.run_inputs_set", "payroll_run", run_id, {"employees": len(body.items)})
    return await run_detail(tx, p, run_id)


async def list_inputs(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    await get_run(tx, p, run_id)
    rows = await tx.fetch_all(
        "SELECT i.employee_id, e.employee_code, e.full_name, i.lop_days, i.overtime_hours, i.one_time, i.updated_at "
        "FROM payroll_run_inputs i JOIN employees e ON e.org_id = i.org_id AND e.id = i.employee_id "
        "WHERE i.org_id = app.current_org() AND i.run_id = %(r)s ORDER BY e.employee_code", {"r": run_id})
    return {"items": rows, "total": len(rows)}


# ---------------------------------------------------------------------------------------
# Compute
# ---------------------------------------------------------------------------------------


async def _facts_hash(tx: Tx, run: dict[str, Any]) -> bytes:
    """Fingerprint of everything a computed run depends on. If it differs at submission, the
    run is stale and must be recomputed — nobody approves numbers that no longer match the data."""
    params = {"entity": run["entity_id"], "start": run["period_start"], "end": run["period_end"]}
    employees = await tx.fetch_all(_ELIGIBLE, params)
    ids = [e["id"] for e in employees]
    extras = await tx.fetch_all(
        "SELECT e.id, "
        " (SELECT coalesce(jsonb_agg(jsonb_build_array(a.id, a.effective_from) ORDER BY a.effective_from), '[]') "
        "    FROM salary_assignments a WHERE a.org_id = e.org_id AND a.employee_id = e.id) AS salary, "
        " (SELECT coalesce(jsonb_agg(jsonb_build_array(l.state_code, l.effective_from) ORDER BY l.effective_from), '[]') "
        "    FROM employee_locations l WHERE l.org_id = e.org_id AND l.employee_id = e.id) AS locations, "
        " (SELECT coalesce(jsonb_agg(jsonb_build_array(t.tax_year_start, t.option, t.declared_deductions_minor, "
        "           t.previous_employer_income_minor, t.previous_employer_tds_minor) ORDER BY t.tax_year_start), '[]') "
        "    FROM employee_tax_elections t WHERE t.org_id = e.org_id AND t.employee_id = e.id) AS elections "
        "FROM employees e WHERE e.org_id = app.current_org() AND e.id = ANY (%(ids)s) ORDER BY e.id", {"ids": ids})
    inputs = await tx.fetch_all(
        "SELECT employee_id, lop_days, overtime_hours, one_time FROM payroll_run_inputs "
        "WHERE org_id = app.current_org() AND run_id = %(r)s ORDER BY employee_id", {"r": run["id"]})
    components = await tx.fetch_all(
        "SELECT code, kind, is_wage, counts_in_remuneration, taxable, prorated, recurring, cap_priority, ledger_account "
        "FROM pay_components WHERE org_id = app.current_org() ORDER BY code")
    rules_at = await tx.fetch_val("SELECT max(updated_at) FROM statutory_rules WHERE code = ANY (%(c)s)",
                                  {"c": list(PAYROLL_RULE_CODES)})
    attested = await tx.fetch_val("SELECT count(*) FROM statutory_attestations WHERE org_id = app.current_org()")
    document = {
        "employees": [[str(e["id"]), *[e[c] for c in _FACT_COLUMNS]] for e in sorted(employees, key=lambda e: str(e["id"]))],
        "extras": extras, "inputs": inputs, "components": components, "rules_at": rules_at, "attested": attested,
        "providers": adjustment_registry.providers(),
    }
    return hashlib.sha256(jsonio.dumps(document, sort_keys=True, default=str)).digest()


async def _tax_context(tx: Tx, loader: RuleLoader, employee_id: uuid.UUID, on: date) -> tuple[TaxContext, date]:
    """The employee's regime election for the tax year containing ``on`` and the year-to-date figures."""
    default = await loader.default_tax_option(on)
    year_start = (await loader.view(TDS_SLABS, on=on, key=default)).effective_from
    election = await tx.fetch_one(
        "SELECT * FROM employee_tax_elections WHERE org_id = app.current_org() AND employee_id = %(e)s "
        "AND tax_year_start = %(y)s", {"e": employee_id, "y": year_start})
    ytd = await tx.fetch_one(
        "SELECT coalesce(sum(taxable_minor), 0) AS taxable, coalesce(sum(tds_minor), 0) AS tds, "
        "       coalesce(sum(pt_minor), 0) AS pt FROM payslips "
        "WHERE org_id = app.current_org() AND employee_id = %(e)s AND finalised_at IS NOT NULL "
        "AND tax_year_start = %(y)s", {"e": employee_id, "y": year_start})
    assert ytd is not None
    return TaxContext(
        option=election["option"] if election else default,
        taxable_ytd_minor=int(ytd["taxable"]), tds_ytd_minor=int(ytd["tds"]), pt_ytd_minor=int(ytd["pt"]),
        previous_employer_income_minor=election["previous_employer_income_minor"] if election else 0,
        previous_employer_tds_minor=election["previous_employer_tds_minor"] if election else 0,
        declared_deductions_minor=election["declared_deductions_minor"] if election else 0), year_start


async def _esi_prior_covered(tx: Tx, loader: RuleLoader, employee_id: uuid.UUID, on: date) -> bool:
    start, end = esi_engine.contribution_period(await loader.view(ESI, on=on), on)
    return bool(await tx.fetch_val(
        "SELECT 1 FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND finalised_at IS NOT NULL "
        "AND esi_covered AND period_start >= %(s)s AND period_end <= %(en)s AND period_start < %(m)s LIMIT 1",
        {"e": employee_id, "s": start, "en": end, "m": on.replace(day=1)}))


async def _arrears(tx: Tx, loader: RuleLoader, employee: dict[str, Any], run: dict[str, Any],
                   segments: tuple[Segment, ...]) -> list[ArrearMonth]:
    """Months already paid whose salary was revised afterwards. The originals are read, never touched."""
    slips = await tx.fetch_all(
        "SELECT id, number, period_start, period_end, work_state, esi_covered, finalised_at, snapshot, lines "
        "FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND kind = 'regular' "
        "AND finalised_at IS NOT NULL AND period_start < %(s)s ORDER BY period_start",
        {"e": employee["id"], "s": run["period_start"]})
    if not slips:
        return []
    revisions = await tx.fetch_all(
        "SELECT effective_from, created_at FROM salary_assignments WHERE org_id = app.current_org() AND employee_id = %(e)s",
        {"e": employee["id"]})
    out: list[ArrearMonth] = []
    for slip in slips:
        if not any(r["created_at"] > slip["finalised_at"] and r["effective_from"] <= slip["period_end"] for r in revisions):
            continue
        earlier = await tx.fetch_all(
            "SELECT a.detail FROM payroll_arrears a JOIN payslips s ON s.org_id = a.org_id AND s.id = a.paid_payslip_id "
            "WHERE a.org_id = app.current_org() AND a.employee_id = %(e)s AND a.for_period_start = %(p)s "
            "AND s.finalised_at IS NOT NULL", {"e": employee["id"], "p": slip["period_start"]})
        paid: dict[str, int] = {}
        for line in slip["lines"]["earnings"]:
            if line["source"] == "structure":
                paid[line["code"]] = paid.get(line["code"], 0) + int(line["amount_minor"])
        booked = {k: int(slip["lines"]["statutory"]["own"].get(k, 0)) for k in STATUTORY_KEYS}
        for row in earlier:
            for line in row["detail"]["lines"]:
                paid[line["component_code"]] = paid.get(line["component_code"], 0) + int(line["amount_minor"])
            for key in STATUTORY_KEYS:
                booked[key] += int(row["detail"]["statutory"].get(key, 0))
        snap = slip["snapshot"]
        state = slip["work_state"]
        rules = RuleSet(on=slip["period_end"], state=state, rules={
            "wages": await loader.view(WAGES, on=slip["period_end"]),
            "gratuity": await loader.view(GRATUITY, on=slip["period_end"])})
        if employee["pf_applicable"]:
            rules.rules["epf"] = await loader.view(EPF, on=slip["period_end"])
        if employee["esi_applicable"] and slip["esi_covered"]:
            rules.rules["esi"] = await loader.view(ESI, on=slip["period_end"])
        source = ArrearSource(
            period_start=slip["period_start"], period_end=slip["period_end"], original_payslip_id=str(slip["id"]),
            original_number=slip["number"], joining_date=date.fromisoformat(snap["employee"]["joining_date"]),
            exit_date=date.fromisoformat(snap["employee"]["exit_date"]) if snap["employee"].get("exit_date") else None,
            lop_days=Fraction(snap["inputs"]["lop_days"]),
            revised_segments=tuple(s for s in segments if s.start <= slip["period_end"]),
            paid_by_component=paid, paid_statutory=booked,
            other_parts=tuple((int(x["amount_minor"]), bool(x["is_wage"]), bool(x["counts_in_remuneration"]))
                              for x in slip["lines"]["earnings"] if x["source"] in ("overtime", "one_time")),
            esi_covered=bool(slip["esi_covered"]))
        month = compute_arrear_month(
            source, common.facts(employee, state=state), rules,
            gratuity_accrual=employee["employment_type"] in rules.get("gratuity").req("covered_employment_types"))
        if month is not None:
            out.append(month)
    return out


def _one_time(rows: list[dict[str, Any]], components: dict[str, Component]) -> tuple[OneTime, ...]:
    out = []
    for row in rows:
        component = components.get(row["component_code"])
        if component is None:
            raise Invalid(f"Unknown pay component {row['component_code']}.", code="unknown_component")
        out.append(OneTime(component, int(row["amount_minor"]), row.get("note")))
    return tuple(out)


def _snapshot_employee(employee: dict[str, Any], state: str) -> dict[str, Any]:
    return {
        "id": str(employee["id"]), "employee_code": employee["employee_code"], "full_name": employee["full_name"],
        "designation": employee["designation"], "employment_type": employee["employment_type"],
        "gender": employee["gender"], "joining_date": employee["joining_date"].isoformat(),
        "exit_date": employee["exit_date"].isoformat() if employee["exit_date"] else None,
        "work_state": state, "pan_masked": f"••••••{employee['pan_last4']}" if employee["pan_last4"] else None,
        "uan_masked": f"••••••{employee['uan_last4']}" if employee["uan_last4"] else None,
        "bank_account_masked": f"••••••{employee['bank_account_last4']}" if employee["bank_account_last4"] else None,
        "pf_applicable": employee["pf_applicable"], "pf_wage_basis": employee["pf_wage_basis"],
        "esi_applicable": employee["esi_applicable"],
    }


async def store_payslip(tx: Tx, *, result: dict[str, Any], employee: dict[str, Any], state: str, number: str,
                        kind: str, period_start: date, period_end: date, pay_date: date, tax_year_start: date,
                        inputs: dict[str, Any], run_id: uuid.UUID | None = None,
                        fnf_settlement_id: uuid.UUID | None = None) -> uuid.UUID:
    """Persist an engine result as a (not yet final) payslip row with its provider adjustments,
    pending carry-forwards and arrears references."""
    totals, columns, tds = result["totals"], result["columns"], result["statutory"]["tds"]
    snapshot = {"employee": _snapshot_employee(employee, state), "attendance": result["attendance"],
                "rates": result["rates"], "inputs": inputs,
                "tax": {"regime": tds["regime"], "option": tds["option"], "tax_year": tds["tax_year"]}}
    lines = {k: result[k] for k in ("earnings", "deductions", "employer_contributions", "adjustments", "arrears",
                                    "carry_forwards", "recovered_carry_forwards", "statutory", "totals", "warnings")}
    for extra in ("gratuity", "minimum_wage_check", "recoverable_from_employee_minor"):
        if extra in result:
            lines[extra] = result[extra]
    row = await tx.fetch_one(
        "INSERT INTO payslips (org_id, run_id, fnf_settlement_id, kind, employee_id, entity_id, number, period_start, "
        " period_end, pay_date, cost_center_id, work_state, tax_regime, tax_option, tax_year_start, gross_minor, "
        " adjustment_earnings_minor, total_earnings_minor, statutory_deductions_minor, other_deductions_minor, "
        " total_deductions_minor, net_minor, employer_contributions_minor, taxable_minor, statutory_wages_minor, "
        " epf_employee_minor, vpf_minor, epf_employer_minor, eps_minor, edli_minor, epf_admin_minor, "
        " esi_employee_minor, esi_employer_minor, esi_covered, pt_minor, lwf_employee_minor, lwf_employer_minor, "
        " tds_minor, gratuity_accrual_minor, shortfall_minor, snapshot, lines, trace, citations, unverified_rules) "
        "VALUES (app.current_org(), %(run)s, %(fnf)s, %(kind)s, %(emp)s, %(entity)s, %(number)s, %(ps)s, %(pe)s, "
        " %(pd)s, %(cc)s, %(state)s, %(regime)s, %(option)s, %(ty)s, %(gross_minor)s, %(adjustment_earnings_minor)s, "
        " %(total_earnings_minor)s, %(statutory_deductions_minor)s, %(other_deductions_minor)s, "
        " %(total_deductions_minor)s, %(net_minor)s, %(employer_contributions_minor)s, %(taxable_minor)s, "
        " %(statutory_wages_minor)s, %(epf_employee_minor)s, %(vpf_minor)s, %(epf_employer_minor)s, %(eps_minor)s, "
        " %(edli_minor)s, %(epf_admin_minor)s, %(esi_employee_minor)s, %(esi_employer_minor)s, %(esi_covered)s, "
        " %(pt_minor)s, %(lwf_employee_minor)s, %(lwf_employer_minor)s, %(tds_minor)s, %(gratuity_accrual_minor)s, "
        " %(shortfall_minor)s, %(snapshot)s, %(lines)s, %(trace)s, %(citations)s, %(unverified)s) RETURNING id",
        {"run": run_id, "fnf": fnf_settlement_id, "kind": kind, "emp": employee["id"], "entity": employee["entity_id"],
         "number": number, "ps": period_start, "pe": period_end, "pd": pay_date, "cc": employee["cost_center_id"],
         "state": state, "regime": tds["regime"], "option": tds["option"], "ty": tax_year_start,
         **{k: totals[k] for k in ("gross_minor", "adjustment_earnings_minor", "total_earnings_minor",
                                   "statutory_deductions_minor", "other_deductions_minor", "total_deductions_minor",
                                   "net_minor", "employer_contributions_minor", "taxable_minor",
                                   "statutory_wages_minor", "shortfall_minor")},
         **{k: columns[k] for k in PAYSLIP_COLUMNS},
         "snapshot": J(snapshot), "lines": J(lines), "trace": J(result["trace"]), "citations": J(result["citations"]),
         "unverified": result["unverified_rules"]})
    assert row is not None
    payslip_id: uuid.UUID = row["id"]
    for adj in result["adjustments"]:
        await tx.execute(
            "INSERT INTO payslip_adjustments (org_id, payslip_id, provider, kind, code, label, requested_minor, "
            " applied_minor, carried_forward_minor, taxable, cap_priority, reference_type, reference_id, ledger_account) "
            "VALUES (app.current_org(), %(p)s, %(provider)s, %(kind)s, %(code)s, %(label)s, %(requested_minor)s, "
            " %(applied_minor)s, %(carried_forward_minor)s, %(taxable)s, %(cap_priority)s, %(reference_type)s, "
            " %(reference_id)s, %(account)s)", {"p": payslip_id, **adj})
    for cf in result["carry_forwards"]:
        await tx.execute(
            "INSERT INTO payroll_carry_forwards (org_id, employee_id, code, label, amount_minor, cap_priority, "
            " ledger_account, source_payslip_id, status) "
            "VALUES (app.current_org(), %(e)s, %(code)s, %(label)s, %(amount_minor)s, %(cap_priority)s, %(account)s, "
            " %(p)s, 'pending')", {"e": employee["id"], "p": payslip_id, **cf})
    for month in result["arrears"]:
        await tx.execute(
            "INSERT INTO payroll_arrears (org_id, employee_id, for_period_start, original_payslip_id, paid_payslip_id, "
            " gross_minor, detail) VALUES (app.current_org(), %(e)s, %(fp)s, %(o)s, %(p)s, %(g)s, %(d)s)",
            {"e": employee["id"], "fp": month["for_period"], "o": month["original_payslip_id"], "p": payslip_id,
             "g": month["gross_minor"], "d": J({"lines": month["lines"], "statutory": month["statutory"],
                                                "original_number": month["original_number"]})})
    return payslip_id


async def provider_adjustments(tx: Tx, employee: dict[str, Any], period: PayPeriod) -> tuple[AdjustmentLine, ...]:
    found = await adjustment_registry.collect(tx, common.provider_view(employee), period)
    accounts = {a.account for _, a in found if a.account}
    if accounts:
        await ledger.resolve_accounts(tx, accounts)
    return tuple(AdjustmentLine(provider=name, kind=a.kind, code=a.code, label=a.label, amount_minor=a.amount_minor,
                                cap_priority=a.cap_priority, taxable=a.taxable, reference_type=a.reference_type,
                                reference_id=str(a.reference_id), account=a.account) for name, a in found)


async def open_carry_forwards(tx: Tx, employee_id: uuid.UUID) -> tuple[CarryForward, ...]:
    rows = await tx.fetch_all(
        "SELECT * FROM payroll_carry_forwards WHERE org_id = app.current_org() AND employee_id = %(e)s AND status = 'open' "
        "ORDER BY created_at, id", {"e": employee_id})
    return tuple(CarryForward(id=str(r["id"]), code=r["code"], label=r["label"], amount_minor=r["amount_minor"],
                              cap_priority=r["cap_priority"], account=r["ledger_account"]) for r in rows)


async def compute_run(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    run = await get_run(tx, p, run_id, for_update=True)
    if run["status"] not in ("draft", "computed"):
        raise Conflict(f"This run is {run['status']}; it can no longer be recomputed.", code="run_locked")
    await common.ensure_components(tx)
    await tx.execute("DELETE FROM payslips WHERE org_id = app.current_org() AND run_id = %(r)s", {"r": run_id})
    loader = RuleLoader(tx)
    components = await common.components_by_code(tx)
    on: date = run["period_end"]  # statutory date: the rules of the wage month govern
    params = {"entity": run["entity_id"], "start": run["period_start"], "end": run["period_end"]}
    employees = await tx.fetch_all(_ELIGIBLE, params)
    inputs = {r["employee_id"]: r for r in await tx.fetch_all(
        "SELECT * FROM payroll_run_inputs WHERE org_id = app.current_org() AND run_id = %(r)s", {"r": run_id})}
    warnings: list[dict[str, Any]] = []
    citations: dict[str, dict[str, Any]] = {}
    suffix = "" if run["kind"] == "regular" else f"-OC{run['seq']}"
    count = 0
    for employee in employees:
        entry = inputs.get(employee["id"])
        one_time_rows = list(entry["one_time"]) if entry else []
        if run["kind"] == "off_cycle" and not one_time_rows:
            continue
        active_to = min(run["period_end"], employee["exit_date"]) if employee["exit_date"] else run["period_end"]
        segments = await common.segments_for(tx, employee["id"], upto=run["period_end"])
        if not any(s.start <= active_to for s in segments):
            warnings.append({"employee_code": employee["employee_code"], "code": "no_salary_structure",
                             "message": "No salary structure is in force for this period; the employee was skipped."})
            continue
        state = await common.state_on(tx, employee, active_to)
        tax, year_start = await _tax_context(tx, loader, employee["id"], on)
        overtime_hours = Fraction(entry["overtime_hours"]) if entry else Fraction(0)
        regular = run["kind"] == "regular"
        rules = await loader.rule_set(
            on=on, state=state, tax_option=tax.option, pf=employee["pf_applicable"], esi=employee["esi_applicable"],
            pt=employee["pt_applicable"] and regular, lwf=employee["lwf_applicable"] and regular,
            overtime=overtime_hours > 0)
        period = PayPeriod(start=run["period_start"], end=run["period_end"], pay_date=run["pay_date"],
                           kind=run["kind"], entity_id=run["entity_id"], run_id=run_id)
        paid_this_month = bool(await tx.fetch_val(
            "SELECT 1 FROM payslips WHERE org_id = app.current_org() AND employee_id = %(e)s AND kind = 'regular' "
            "AND finalised_at IS NOT NULL AND period_start = %(s)s", {"e": employee["id"], "s": run["period_start"]}))
        payslip_input = PayslipInput(
            kind=run["kind"], period_start=run["period_start"], period_end=run["period_end"],
            employee=common.facts(employee, state=state), segments=segments, tax=tax,
            lop_days=Fraction(entry["lop_days"]) if entry and regular else Fraction(0),
            overtime_hours=overtime_hours, one_time=_one_time(one_time_rows, components),
            adjustments=await provider_adjustments(tx, employee, period) if regular else (),
            carry_forwards=await open_carry_forwards(tx, employee["id"]) if regular else (),
            arrears=tuple(await _arrears(tx, loader, employee, run, segments)) if regular else (),
            esi_prior_covered=employee["esi_applicable"] and await _esi_prior_covered(tx, loader, employee["id"], on),
            gratuity_accrual=employee["employment_type"] in rules.get("gratuity").req("covered_employment_types"),
            project_current_month=not regular and not paid_this_month,
            overtime_component=components.get("OVERTIME", OVERTIME))
        result = compute_payslip(payslip_input, rules)
        await store_payslip(
            tx, result=result, employee=employee, state=state, kind=run["kind"], run_id=run_id,
            number=f"{run['period_start']:%Y%m}-{employee['employee_code']}{suffix}",
            period_start=run["period_start"], period_end=run["period_end"], pay_date=run["pay_date"],
            tax_year_start=year_start,
            inputs={"lop_days": str(payslip_input.lop_days), "overtime_hours": str(overtime_hours),
                    "one_time": one_time_rows, "assignments": [s.assignment_id for s in segments]})
        count += 1
        for citation in result["citations"]:
            citations[citation["rule_id"]] = citation
        warnings.extend({"employee_code": employee["employee_code"], "code": "deduction_short", "message": w}
                        for w in result["warnings"])

    sums = await tx.fetch_one(
        "SELECT " + ", ".join(f"coalesce(sum({c}), 0)::bigint AS {c}" for c in SUM_COLUMNS) +  # noqa: S608 - constant list
        " FROM payslips WHERE org_id = app.current_org() AND run_id = %(r)s", {"r": run_id})
    assert sums is not None
    totals = {k: int(v) for k, v in sums.items()}
    charges: list[dict[str, Any]] = []
    if run["kind"] == "regular" and totals["epf_admin_minor"] > 0:
        epf_rule = await loader.view(EPF, on=on)
        minimum = epf_rule.int("admin_minimum_per_establishment_minor")
        if totals["epf_admin_minor"] < minimum:
            charges.append({"code": "EPF_ADMIN_MINIMUM", "label": "PF administrative charges — establishment minimum",
                            "amount_minor": minimum - totals["epf_admin_minor"], "rule": epf_rule.citation(),
                            "formula": "minimum per establishment − charges on individual wages"})
            citations[epf_rule.id] = epf_rule.citation()
    totals["establishment_charges_minor"] = sum(c["amount_minor"] for c in charges)
    totals["employer_cost_minor"] = (totals["gross_minor"] + totals["employer_contributions_minor"]
                                     + totals["establishment_charges_minor"])
    snapshot = sorted(citations.values(), key=lambda c: (c["code"], c["key"], c["jurisdiction"]))
    unverified = any(not c["verified"] for c in snapshot)
    updated = await tx.fetch_one(
        "UPDATE payroll_runs SET status = 'computed', employee_count = %(n)s, gross_minor = %(g)s, "
        " total_earnings_minor = %(te)s, total_deductions_minor = %(td)s, net_minor = %(net)s, "
        " employer_contributions_minor = %(ec)s, totals = %(totals)s, establishment_charges = %(charges)s, "
        " rules_snapshot = %(rules)s, unverified_rules = %(unv)s, warnings = %(w)s, facts_hash = %(fh)s, "
        " computed_at = now(), computed_by = %(u)s WHERE org_id = app.current_org() AND id = %(i)s RETURNING *",
        {"n": count, "g": totals["gross_minor"], "te": totals["total_earnings_minor"],
         "td": totals["total_deductions_minor"], "net": totals["net_minor"],
         "ec": totals["employer_contributions_minor"] + totals["establishment_charges_minor"],
         "totals": J(totals), "charges": J(charges), "rules": J(snapshot), "unv": unverified, "w": J(warnings),
         "fh": await _facts_hash(tx, run), "u": p.user_id, "i": run_id})
    assert updated is not None
    await tx.audit("payroll.run_computed", "payroll_run", run_id,
                   {"employees": count, "gross_minor": totals["gross_minor"], "net_minor": totals["net_minor"],
                    "unverified_rules": unverified, "rules": [c["rule_id"] for c in snapshot]})
    return await run_detail(tx, p, run_id)


# ---------------------------------------------------------------------------------------
# Submit → approve → post
# ---------------------------------------------------------------------------------------


async def _approval_snapshot(tx: Tx, run: dict[str, Any]) -> dict[str, Any]:
    slips = await tx.fetch_all(
        "SELECT id, employee_id, gross_minor, total_deductions_minor, net_minor, employer_contributions_minor "
        "FROM payslips WHERE org_id = app.current_org() AND run_id = %(r)s ORDER BY id", {"r": run["id"]})
    return {"run_id": str(run["id"]), "entity_id": str(run["entity_id"]), "period_start": run["period_start"].isoformat(),
            "kind": run["kind"], "seq": run["seq"], "totals": run["totals"],
            "establishment_charges": run["establishment_charges"],
            "payslips": [[str(s["id"]), str(s["employee_id"]), s["gross_minor"], s["total_deductions_minor"],
                          s["net_minor"], s["employer_contributions_minor"]] for s in slips]}


async def submit_run(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    run = await get_run(tx, p, run_id, for_update=True)
    if run["status"] != "computed":
        raise Conflict("Compute the run before submitting it for approval." if run["status"] == "draft"
                       else f"This run is already {run['status']}.", code="run_not_computed")
    if run["employee_count"] == 0:
        raise Conflict("This run has no payslips to approve.", code="run_empty")
    if bytes(run["facts_hash"] or b"") != await _facts_hash(tx, run):
        raise Conflict("Employee data, inputs or statutory rules changed after this run was computed. "
                       "Recompute it so the numbers you submit are the numbers that will be paid.", code="run_stale")
    run = await tx.fetch_one(
        "UPDATE payroll_runs SET status = 'submitted', submitted_by = %(u)s, submitted_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s RETURNING *", {"u": p.user_id, "i": run_id})
    assert run is not None
    totals = run["totals"]
    request = await approvals.submit(tx, p, Submission(
        subject_type="payroll_run", subject_id=run_id,
        title=f"Payroll {run['period_start']:%b %Y} · {run['employee_count']} {'person' if run['employee_count'] == 1 else 'people'} · net {format_inr(run['net_minor'])}",
        amount_minor=totals["employer_cost_minor"], entity_id=run["entity_id"],
        summary={"period": run["period_start"].isoformat(), "kind": run["kind"], "employees": run["employee_count"],
                 "gross_minor": run["gross_minor"], "net_minor": run["net_minor"],
                 "total_deductions_minor": run["total_deductions_minor"],
                 "employer_cost_minor": totals["employer_cost_minor"], "unverified_rules": run["unverified_rules"],
                 "warnings": len(run["warnings"])},
        payload=await _approval_snapshot(tx, run)))
    await tx.execute(
        "UPDATE payroll_runs SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s "
        "AND approval_request_id IS DISTINCT FROM %(r)s", {"r": request["id"], "i": run_id})
    await tx.audit("payroll.run_submitted", "payroll_run", run_id,
                   {"request_id": str(request["id"]), "net_minor": run["net_minor"], "resolution": request["resolution"]})
    return await run_detail(tx, p, run_id)


_UNFINALISED = {
    "run": "SELECT * FROM payslips WHERE org_id = app.current_org() AND run_id = %(i)s AND finalised_at IS NULL "
           "ORDER BY id FOR UPDATE",
    "settlement": "SELECT * FROM payslips WHERE org_id = app.current_org() AND fnf_settlement_id = %(i)s "
                  "AND finalised_at IS NULL ORDER BY id FOR UPDATE",
}


async def finalise_payslips(tx: Tx, owner: Literal["run", "settlement"], owner_id: uuid.UUID, *, period_kind: str,
                            journal_entry_id: uuid.UUID | None) -> int:
    """Make payslips final, settle carry-forwards and report applied amounts to adjustment providers."""
    slips = await tx.fetch_all(_UNFINALISED[owner], {"i": owner_id})
    for slip in slips:
        await tx.execute("UPDATE payslips SET finalised_at = clock_timestamp() WHERE org_id = app.current_org() AND id = %(i)s",
                         {"i": slip["id"]})
        await tx.execute(
            "UPDATE payroll_carry_forwards SET status = 'open' WHERE org_id = app.current_org() "
            "AND source_payslip_id = %(i)s AND status = 'pending'", {"i": slip["id"]})
        for recovered in slip["lines"].get("recovered_carry_forwards") or []:
            await tx.execute(
                "UPDATE payroll_carry_forwards SET status = 'recovered', recovered_payslip_id = %(p)s "
                "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'open'",
                {"p": slip["id"], "i": recovered["id"]})
        rows = await tx.fetch_all(
            "SELECT * FROM payslip_adjustments WHERE org_id = app.current_org() AND payslip_id = %(i)s "
            "AND notified_at IS NULL ORDER BY created_at, id FOR UPDATE", {"i": slip["id"]})
        applied = [AppliedAdjustment(
            provider=r["provider"],
            adjustment=Adjustment(kind=r["kind"], code=r["code"], label=r["label"], amount_minor=r["requested_minor"],
                                  reference_type=r["reference_type"], reference_id=r["reference_id"],
                                  cap_priority=r["cap_priority"], taxable=r["taxable"], account=r["ledger_account"]),
            applied_minor=r["applied_minor"], carried_forward_minor=r["carried_forward_minor"]) for r in rows]
        period = PayPeriod(start=slip["period_start"], end=slip["period_end"], pay_date=slip["pay_date"],
                           kind=period_kind, entity_id=slip["entity_id"], run_id=slip["run_id"],  # type: ignore[arg-type]
                           fnf_settlement_id=slip["fnf_settlement_id"])
        await adjustment_registry.notify_finalised(tx, FinalisedPayslip(
            payslip_id=slip["id"], employee_id=slip["employee_id"], period=period, net_minor=slip["net_minor"],
            journal_entry_id=journal_entry_id), applied)
        await tx.execute(
            "UPDATE payslip_adjustments SET notified_at = now() WHERE org_id = app.current_org() AND payslip_id = %(i)s",
            {"i": slip["id"]})
    return len(slips)


async def post_run(tx: Tx, run_id: uuid.UUID, actor: Principal | None) -> dict[str, Any]:
    """Post the payroll journal of an approved run. Idempotent: a posted run is returned as it is."""
    run = await tx.fetch_one(
        "SELECT * FROM payroll_runs WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": run_id})
    if run is None:
        raise NotFound("Payroll run not found.")
    if run["status"] in ("posted", "paid"):
        return run
    if run["status"] != "approved":
        raise Conflict("Only an approved payroll run can be posted.", code="run_not_approved")
    slips = await tx.fetch_all(
        "SELECT * FROM payslips WHERE org_id = app.current_org() AND run_id = %(r)s ORDER BY id", {"r": run_id})
    entry = journal.run_journal(run, slips)
    entry_id = await ledger.post(tx, entry, approval_request_id=run["approval_request_id"],
                                 allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    posted = await tx.fetch_one(
        "UPDATE payroll_runs SET status = 'posted', posted_at = now(), journal_entry_id = %(e)s "
        "WHERE org_id = app.current_org() AND id = %(i)s RETURNING *", {"e": entry_id, "i": run_id})
    assert posted is not None
    await finalise_payslips(tx, "run", run_id, period_kind=run["kind"], journal_entry_id=entry_id)
    await tx.audit("payroll.run_posted", "payroll_run", run_id,
                   {"journal_entry_id": str(entry_id), "journal_total_minor": entry.total_minor,
                    "net_minor": run["net_minor"], "payslips": len(slips)})
    await tx.emit("payroll.run_posted", {"run_id": str(run_id), "journal_entry_id": str(entry_id),
                                         "period": run["period_start"].isoformat(), "net_minor": run["net_minor"]})
    return posted


@approvals.on_approved("payroll_run")
async def _run_approved(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    run = await tx.fetch_one(
        "SELECT * FROM payroll_runs WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if run is None or run["status"] != "submitted":
        raise Conflict("This payroll run is not awaiting approval.", code="run_not_submitted")
    approvals.assert_unchanged(request, await _approval_snapshot(tx, run))
    await tx.execute(
        "UPDATE payroll_runs SET status = 'approved', approved_at = now(), approval_request_id = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"r": request["id"], "i": run["id"]})
    await tx.audit("payroll.run_approved", "payroll_run", run["id"],
                   {"request_id": str(request["id"]), "resolution": request["resolution"]})
    await post_run(tx, run["id"], actor)


@approvals.on_rejected("payroll_run")
async def _run_rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    changed = await tx.execute(
        "UPDATE payroll_runs SET status = 'computed' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'submitted'",
        {"i": request["subject_id"]})
    if changed:
        await tx.audit("payroll.run_returned", "payroll_run", request["subject_id"],
                       {"request_id": str(request["id"]), "outcome": request["status"]})


async def post_run_request(tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    await get_run(tx, p, run_id)
    await post_run(tx, run_id, p)
    return await run_detail(tx, p, run_id)


async def pay_run(tx: Tx, p: Principal, run_id: uuid.UUID, body: PayIn) -> dict[str, Any]:
    """Record the disbursement: salaries payable DR, bank CR. Idempotent on the run."""
    run = await get_run(tx, p, run_id, for_update=True)
    if run["status"] == "paid":
        return await run_detail(tx, p, run_id)
    if run["status"] != "posted":
        raise Conflict("Only a posted payroll run can be marked as paid.", code="run_not_posted")
    paid_on = body.paid_on or today_ist()
    if paid_on < run["period_start"]:
        raise Invalid("The payment date cannot be before the pay period.")
    entry_id = await post_payment(tx, p, entity_id=run["entity_id"], paid_on=paid_on, net_minor=run["net_minor"],
                                  bank_account=body.bank_account, approval_request_id=run["approval_request_id"],
                                  narration=f"Salary disbursement · {run['period_start']:%b %Y}",
                                  source_type="payroll_run", source_id=run_id)
    await tx.execute(
        "UPDATE payroll_runs SET status = 'paid', paid_at = now(), payment_entry_id = %(e)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"e": entry_id, "i": run_id})
    await tx.audit("payroll.run_paid", "payroll_run", run_id,
                   {"payment_entry_id": str(entry_id) if entry_id else None, "net_minor": run["net_minor"],
                    "paid_on": paid_on.isoformat()})
    await tx.emit("payroll.run_paid", {"run_id": str(run_id), "net_minor": run["net_minor"],
                                       "paid_on": paid_on.isoformat()})
    return await run_detail(tx, p, run_id)


async def post_payment(tx: Tx, p: Principal, *, entity_id: uuid.UUID, paid_on: date, net_minor: int, bank_account: str,
                       approval_request_id: uuid.UUID | None, narration: str, source_type: str,
                       source_id: uuid.UUID) -> uuid.UUID | None:
    if net_minor <= 0:
        return None
    account_id = await ledger.account_id(tx, bank_account)
    if not await tx.fetch_val("SELECT is_cash FROM accounts WHERE org_id = app.current_org() AND id = %(i)s",
                              {"i": account_id}):
        raise Invalid("Salaries are paid from a cash or bank account.", code="not_a_bank_account")
    entry = journal.payment_journal(entity_id=entity_id, paid_on=paid_on, net_minor=net_minor,
                                    bank_account=bank_account, narration=narration, source_type=source_type,
                                    source_id=source_id)
    return await ledger.post(tx, entry, approval_request_id=approval_request_id,
                             allow_soft_closed=p.can("ledger.periods.manage"))


async def cancel_run(tx: Tx, p: Principal, run_id: uuid.UUID, reason: str) -> dict[str, Any]:
    run = await get_run(tx, p, run_id, for_update=True)
    if run["status"] in ("approved", "posted", "paid"):
        raise Conflict("An approved payroll run cannot be cancelled. Correct it with a reversal journal and an "
                       "off-cycle run.", code="run_locked")
    if run["status"] == "cancelled":
        return await run_detail(tx, p, run_id)
    if run["status"] == "submitted" and run["approval_request_id"]:
        await approvals.cancel(tx, p, run["approval_request_id"])  # returns the run to 'computed'
    await tx.execute(
        "UPDATE payroll_runs SET status = 'cancelled', cancelled_at = now(), cancel_reason = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"r": reason, "i": run_id})
    await tx.execute("DELETE FROM payslips WHERE org_id = app.current_org() AND run_id = %(r)s", {"r": run_id})
    await tx.audit("payroll.run_cancelled", "payroll_run", run_id, {"reason": reason, "was": run["status"]})
    return await run_detail(tx, p, run_id)


# ---------------------------------------------------------------------------------------
# Bank disbursement file — the only place account numbers ever appear
# ---------------------------------------------------------------------------------------


def _csv_safe(value: str) -> str:
    """Neutralise spreadsheet formula injection in free-text cells."""
    return f"'{value}" if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


def _pii_guard(p: Principal) -> None:
    if p.is_auditor or p.api_key_id is not None:
        raise Forbidden("Bank disbursement files are available only to a signed-in member of the payroll team.")


async def generate_bank_file(c: Container, tx: Tx, p: Principal, run_id: uuid.UUID) -> dict[str, Any]:
    _pii_guard(p)
    run = await get_run(tx, p, run_id, for_update=True)
    if run["status"] not in ("posted", "paid"):
        raise Conflict("The bank file is available once the run has been approved and posted.", code="run_not_posted")
    rows = await tx.fetch_all(
        "SELECT s.net_minor, e.employee_code, e.full_name, e.bank_account_enc, e.bank_ifsc_enc "
        "FROM payslips s JOIN employees e ON e.org_id = s.org_id AND e.id = s.employee_id "
        "WHERE s.org_id = app.current_org() AND s.run_id = %(r)s AND s.net_minor > 0 ORDER BY e.employee_code",
        {"r": run_id})
    missing = [r["employee_code"] for r in rows if r["bank_account_enc"] is None or r["bank_ifsc_enc"] is None]
    if missing:
        raise Conflict("Bank details are missing for: " + ", ".join(missing[:20]) + ".", code="bank_details_missing",
                       details={"employee_codes": missing})
    if not rows:
        raise Conflict("Nobody in this run has a net amount to be paid.", code="nothing_to_pay")
    cipher = await c.keyring.cipher(tx)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(["employee_code", "beneficiary_name", "account_number", "ifsc", "amount", "narration"])
    narration = f"SALARY {run['period_start']:%b %Y}".upper()
    for row in rows:
        writer.writerow([_csv_safe(row["employee_code"]), _csv_safe(row["full_name"]),
                         cipher.decrypt("employees.bank_account", row["bank_account_enc"]),
                         cipher.decrypt("employees.bank_ifsc", row["bank_ifsc_enc"]),
                         f"{from_minor(row['net_minor'])}", narration])
    data = buffer.getvalue().encode("utf-8")
    stored = await storage.put(c, tx, data, filename=f"payroll-{run['period_start']:%Y-%m}-bank.csv",
                               purpose="payroll_bank_file", uploaded_by=p.user_id, allowed=TEXT_TYPES)
    await tx.execute("UPDATE payroll_runs SET bank_file_object_id = %(o)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"o": stored["id"], "i": run_id})
    total = sum(int(r["net_minor"]) for r in rows)
    await tx.audit("payroll.bank_file_generated", "payroll_run", run_id,
                   {"object_id": str(stored["id"]), "sha256": stored["sha256"], "payees": len(rows), "total_minor": total})
    return {"run_id": run_id, "object_id": stored["id"], "filename": stored["filename"], "sha256": stored["sha256"],
            "size_bytes": stored["size_bytes"], "payees": len(rows), "total_minor": total,
            "matches_run_net": total == run["net_minor"]}


async def download_bank_file(c: Container, tx: Tx, p: Principal, run_id: uuid.UUID) -> tuple[bytes, str]:
    _pii_guard(p)
    run = await get_run(tx, p, run_id)
    if run["bank_file_object_id"] is None:
        raise NotFound("No bank file has been generated for this run.")
    data, meta = await storage.get(c, tx, run["bank_file_object_id"])
    await tx.audit("payroll.bank_file_downloaded", "payroll_run", run_id,
                   {"object_id": str(run["bank_file_object_id"]), "sha256": meta["sha256"]})
    return data, meta["filename"]

