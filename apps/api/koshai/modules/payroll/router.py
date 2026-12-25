"""Payroll HTTP surface (mounted under /api/v1)."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from fastapi import APIRouter, Depends, Response

from koshai.core.clock import today_ist
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, org_principal, page_params, require, tenant_tx
from koshai.core.errors import Forbidden, NotFound
from koshai.modules.payroll import compliance, employees, fnf, payslips, rules, runs, structures
from koshai.modules.payroll.schemas import (
    AttestIn,
    BankChangeIn,
    CancelIn,
    ComponentIn,
    ComponentPatch,
    CtcModelIn,
    EmployeeIn,
    EmployeePatch,
    FnfIn,
    HoldIn,
    LocationIn,
    PayIn,
    RunIn,
    RunInputsIn,
    SalaryIn,
    SettingsIn,
    State,
    TaxElectionIn,
)

router = APIRouter(tags=["payroll"])

READ = require("payroll.read")
EMPLOYEES = require("payroll.employees.manage")
RUNS = require("payroll.run.manage")

# --- pay components & settings ---------------------------------------------------------------------


@router.get("/payroll/components")
async def list_components(p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await structures.list_components(tx, p)


@router.post("/payroll/components", status_code=201)
async def create_component(body: ComponentIn, p: Principal = Depends(EMPLOYEES), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await structures.create_component(tx, p, body)


@router.patch("/payroll/components/{component_id}")
async def update_component(component_id: uuid.UUID, body: ComponentPatch, p: Principal = Depends(EMPLOYEES),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await structures.update_component(tx, p, component_id, body)


@router.get("/payroll/settings")
async def get_settings(p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.settings(tx, p)


@router.put("/payroll/settings")
async def put_settings(body: SettingsIn, p: Principal = Depends(EMPLOYEES), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.save_settings(tx, p, body.model_dump())


# --- employees -----------------------------------------------------------------------------------------


@router.get("/payroll/employees")
async def list_employees(q: str | None = None, status: Literal["active", "exited"] | None = None,
                         entity_id: uuid.UUID | None = None, page: dict[str, Any] = Depends(page_params),
                         p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.list_employees(tx, p, q=q, status=status, entity_id=entity_id, **page)


@router.post("/payroll/employees", status_code=201)
async def create_employee(body: EmployeeIn, p: Principal = Depends(EMPLOYEES), tx: Tx = Depends(tenant_tx, scope="function"),
                          c: Container = Depends(container)) -> dict[str, Any]:
    return await employees.create_employee(c, tx, p, body)


@router.get("/payroll/employees/{employee_id}")
async def get_employee(employee_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.get_employee_detail(tx, p, employee_id)


@router.patch("/payroll/employees/{employee_id}")
async def update_employee(employee_id: uuid.UUID, body: EmployeePatch, p: Principal = Depends(EMPLOYEES),
                          tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await employees.update_employee(c, tx, p, employee_id, body)


@router.post("/payroll/employees/{employee_id}/reveal")
async def reveal_identifiers(employee_id: uuid.UUID, p: Principal = Depends(require("payroll.pii.read", step_up=True)),
                             tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    """Decrypted PAN, UAN and bank details. Needs a fresh authenticator check; every call is audited."""
    return await employees.reveal(c, tx, p, employee_id)


@router.post("/payroll/employees/{employee_id}/bank-change", status_code=201)
async def request_bank_change(employee_id: uuid.UUID, body: BankChangeIn,
                              p: Principal = Depends(require("payroll.employees.manage", step_up=True)),
                              tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    """Bank details never change directly: this raises an approval request (maker ≠ checker)."""
    return await employees.request_bank_change(c, tx, p, employee_id, body)


@router.get("/payroll/employees/{employee_id}/bank-changes")
async def list_bank_changes(employee_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.list_bank_changes(tx, p, employee_id)


@router.get("/payroll/employees/{employee_id}/locations")
async def list_locations(employee_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.list_locations(tx, p, employee_id)


@router.post("/payroll/employees/{employee_id}/locations", status_code=201)
async def add_location(employee_id: uuid.UUID, body: LocationIn, p: Principal = Depends(EMPLOYEES),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.add_location(tx, p, employee_id, body)


@router.get("/payroll/employees/{employee_id}/tax-elections")
async def list_tax_elections(employee_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.list_tax_elections(tx, p, employee_id)


@router.put("/payroll/employees/{employee_id}/tax-election")
async def set_tax_election(employee_id: uuid.UUID, body: TaxElectionIn, p: Principal = Depends(EMPLOYEES),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.set_tax_election(tx, p, employee_id, body)


@router.get("/payroll/employees/{employee_id}/salary")
async def salary_history(employee_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await structures.salary_history(tx, p, employee_id)


@router.post("/payroll/employees/{employee_id}/salary", status_code=201)
async def assign_salary(employee_id: uuid.UUID, body: SalaryIn, p: Principal = Depends(EMPLOYEES),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await structures.assign_salary(tx, p, employee_id, body)


@router.delete("/payroll/employees/{employee_id}/salary/{assignment_id}", status_code=204)
async def delete_salary_revision(employee_id: uuid.UUID, assignment_id: uuid.UUID, p: Principal = Depends(EMPLOYEES),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    await structures.delete_assignment(tx, p, employee_id, assignment_id)
    return Response(status_code=204)


@router.get("/payroll/employees/{employee_id}/gratuity")
async def gratuity_tracker(employee_id: uuid.UUID, as_of: date | None = None, p: Principal = Depends(READ),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await employees.gratuity_tracker(tx, p, employee_id, as_of)


@router.get("/payroll/employees/{employee_id}/register")
async def employee_register(employee_id: uuid.UUID, on: date | None = None, p: Principal = Depends(READ),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await payslips.employee_register(tx, p, employee_id, on)


# --- CTC modeller ---------------------------------------------------------------------------------------


@router.post("/payroll/ctc/model")
async def model_ctc(body: CtcModelIn, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Model a proposed structure: 50%-wages-rule add-back, employer statutory cost, deductions, net."""
    return await structures.model_ctc_request(tx, p, body)


# --- runs ---------------------------------------------------------------------------------------------------


@router.get("/payroll/runs")
async def list_runs(status: Literal["draft", "computed", "submitted", "approved", "posted", "paid", "cancelled"] | None = None,
                    page: dict[str, Any] = Depends(page_params), p: Principal = Depends(READ),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.list_runs(tx, p, status=status, **page)


@router.post("/payroll/runs", status_code=201)
async def create_run(body: RunIn, p: Principal = Depends(RUNS), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.create_run(tx, p, body)


@router.get("/payroll/runs/{run_id}")
async def get_run(run_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.run_detail(tx, p, run_id)


@router.get("/payroll/runs/{run_id}/inputs")
async def list_inputs(run_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.list_inputs(tx, p, run_id)


@router.put("/payroll/runs/{run_id}/inputs")
async def set_inputs(run_id: uuid.UUID, body: RunInputsIn, p: Principal = Depends(RUNS),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.set_inputs(tx, p, run_id, body)


@router.post("/payroll/runs/{run_id}/compute")
async def compute_run(run_id: uuid.UUID, p: Principal = Depends(RUNS), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.compute_run(tx, p, run_id)


@router.post("/payroll/runs/{run_id}/submit")
async def submit_run(run_id: uuid.UUID, p: Principal = Depends(require("payroll.run.manage", step_up=True)),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.submit_run(tx, p, run_id)


@router.post("/payroll/runs/{run_id}/post")
async def post_run(run_id: uuid.UUID, p: Principal = Depends(require("payroll.run.manage", step_up=True)),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Post the journal of an approved run. Safe to repeat: a posted run is returned unchanged."""
    return await runs.post_run_request(tx, p, run_id)


@router.post("/payroll/runs/{run_id}/pay")
async def pay_run(run_id: uuid.UUID, body: PayIn, p: Principal = Depends(require("payroll.run.manage", step_up=True)),
                  tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.pay_run(tx, p, run_id, body)


@router.post("/payroll/runs/{run_id}/cancel")
async def cancel_run(run_id: uuid.UUID, body: CancelIn, p: Principal = Depends(RUNS),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await runs.cancel_run(tx, p, run_id, body.reason)


@router.get("/payroll/runs/{run_id}/payslips")
async def run_payslips(run_id: uuid.UUID, page: dict[str, Any] = Depends(page_params), p: Principal = Depends(READ),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await payslips.list_for_run(tx, p, run_id, **page)


@router.get("/payroll/runs/{run_id}/statutory-summary")
async def statutory_summary(run_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await compliance.statutory_summary(tx, p, run_id)


@router.post("/payroll/runs/{run_id}/bank-file", status_code=201)
async def generate_bank_file(run_id: uuid.UUID,
                             p: Principal = Depends(require("payroll.run.manage", "payroll.pii.read", step_up=True)),
                             tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await runs.generate_bank_file(c, tx, p, run_id)


@router.get("/payroll/runs/{run_id}/bank-file")
async def download_bank_file(run_id: uuid.UUID, p: Principal = Depends(require("payroll.pii.read", step_up=True)),
                             tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> Response:
    data, filename = await runs.download_bank_file(c, tx, p, run_id)
    return Response(content=data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# --- payslips ---------------------------------------------------------------------------------------------


async def payslip_reader(principal: Principal = Depends(org_principal)) -> Principal:
    """Payroll readers, or employees who may see their own payslips (ownership is checked per payslip)."""
    if not (principal.can("payroll.read") or principal.can("payroll.self")):
        raise Forbidden("Your role does not allow this.", details={"missing": ["payroll.read"]})
    return principal


@router.get("/payroll/me/payslips")
async def my_payslips(page: dict[str, Any] = Depends(page_params), p: Principal = Depends(require("payroll.self")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await payslips.my_payslips(tx, p, **page)


@router.get("/payroll/payslips/{payslip_id}")
async def get_payslip(payslip_id: uuid.UUID, p: Principal = Depends(payslip_reader), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await payslips.get_payslip(tx, p, payslip_id)


@router.get("/payroll/payslips/{payslip_id}/pdf")
async def payslip_pdf(payslip_id: uuid.UUID, p: Principal = Depends(payslip_reader), tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    data, filename = await payslips.payslip_pdf(tx, p, payslip_id)
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{filename}"'})


# --- full and final ---------------------------------------------------------------------------------------


@router.get("/payroll/fnf")
async def list_settlements(status: Literal["computed", "submitted", "approved", "paid", "cancelled"] | None = None,
                           page: dict[str, Any] = Depends(page_params), p: Principal = Depends(READ),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.list_settlements(tx, p, status=status, **page)


@router.post("/payroll/fnf/preview")
async def preview_settlement(body: FnfIn, p: Principal = Depends(RUNS), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Run the settlement calculator without saving anything."""
    return await fnf.preview(tx, p, body)


@router.post("/payroll/fnf", status_code=201)
async def create_settlement(body: FnfIn, p: Principal = Depends(RUNS), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.create(tx, p, body)


@router.get("/payroll/fnf/{settlement_id}")
async def get_settlement(settlement_id: uuid.UUID, p: Principal = Depends(READ), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.detail(tx, p, settlement_id)


@router.put("/payroll/fnf/{settlement_id}")
async def recompute_settlement(settlement_id: uuid.UUID, body: FnfIn, p: Principal = Depends(RUNS),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.recompute(tx, p, settlement_id, body)


@router.post("/payroll/fnf/{settlement_id}/hold")
async def hold_settlement(settlement_id: uuid.UUID, body: HoldIn, p: Principal = Depends(RUNS),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.hold(tx, p, settlement_id, body.reason)


@router.post("/payroll/fnf/{settlement_id}/release")
async def release_settlement(settlement_id: uuid.UUID, body: HoldIn,
                             p: Principal = Depends(require("payroll.run.manage", step_up=True)),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.release(tx, p, settlement_id, body.reason)


@router.post("/payroll/fnf/{settlement_id}/submit")
async def submit_settlement(settlement_id: uuid.UUID, p: Principal = Depends(require("payroll.run.manage", step_up=True)),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.submit(tx, p, settlement_id)


@router.post("/payroll/fnf/{settlement_id}/pay")
async def pay_settlement(settlement_id: uuid.UUID, body: PayIn,
                         p: Principal = Depends(require("payroll.run.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.pay(tx, p, settlement_id, body)


@router.post("/payroll/fnf/{settlement_id}/cancel")
async def cancel_settlement(settlement_id: uuid.UUID, body: CancelIn, p: Principal = Depends(RUNS),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await fnf.cancel(tx, p, settlement_id, body.reason)


# --- statutory rules ---------------------------------------------------------------------------------------


@router.get("/payroll/statutory/rules")
async def list_statutory_rules(on: date | None = None, state: State | None = None, p: Principal = Depends(READ),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Payroll rules in force on a date (state rows win over central), with source and verification status."""
    items = await rules.list_rules(tx, on=on or today_ist(), state=state)
    return {"items": items, "total": len(items), "unverified": sum(1 for r in items if not r["verified"]),
            "disclaimer": "Unverified rules have not been checked by a qualified professional — confirm with your CA."}


@router.post("/payroll/statutory/rules/{rule_id}/attest", status_code=201)
async def attest_rule(rule_id: uuid.UUID, body: AttestIn,
                      p: Principal = Depends(require("payroll.rules.manage", step_up=True)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Record that this workspace's own CA has confirmed (or disputes) a rule. The platform-wide
    verification status is not changed; a confirmation clears the 'unverified' flag for this workspace."""
    rule = await tx.fetch_one("SELECT id, code, key, jurisdiction, effective_from FROM statutory_rules WHERE id = %(i)s",
                              {"i": rule_id})
    if rule is None or rule["code"] not in rules.PAYROLL_RULE_CODES:
        raise NotFound("Statutory rule not found.")
    row = await tx.fetch_one(
        "INSERT INTO statutory_attestations (org_id, rule_id, status, reviewer_name, reviewer_membership_no, note, attested_by) "
        "VALUES (app.current_org(), %(r)s, %(s)s, %(n)s, %(m)s, %(note)s, %(u)s) RETURNING *",
        {"r": rule_id, "s": body.status, "n": body.reviewer_name, "m": body.reviewer_membership_no, "note": body.note,
         "u": p.user_id})
    assert row is not None
    await tx.audit("payroll.rule_attested", "statutory_rule", rule_id,
                   {"code": rule["code"], "key": rule["key"], "jurisdiction": rule["jurisdiction"],
                    "effective_from": rule["effective_from"].isoformat(), "status": body.status,
                    "reviewer_name": body.reviewer_name})
    return row
