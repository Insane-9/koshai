"""Ledger and core reporting endpoints.

Writes never touch the ledger directly: POST /ledger/journals creates a proposal and submits
it to the approval engine. In a solo workspace it is posted before the response returns
(marked self-approved); with a team it waits for a second person.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, StringConstraints

from koshai.core.db import Tx
from koshai.core.deps import Principal, require, tenant_tx
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.ledger import chain, coa, reports, service
from koshai.modules.ledger.service import JournalIn

router = APIRouter(tags=["ledger"])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9A-Za-z][0-9A-Za-z.-]{0,19}$")]

SUBTYPES: dict[str, tuple[str, ...]] = {
    "asset": ("cash", "bank", "receivable", "tax_asset", "prepaid", "advance", "deposit", "inventory",
              "fixed_asset", "intangible", "other_current_asset", "suspense"),
    "liability": ("payable", "card", "tax_payable", "statutory_payable", "payroll_payable", "provision_long",
                  "customer_advance", "deferred_revenue", "accrual", "loan_long", "director_loan"),
    "equity": ("capital", "reserves", "retained_earnings", "drawings"),
    "income": ("revenue", "other_income"),
    "expense": ("cogs", "payroll", "opex", "depreciation", "interest", "fx", "other_expense"),
}


class AccountIn(BaseModel):
    code: Code
    name: Name
    type: Literal["asset", "liability", "equity", "income", "expense"]
    subtype: str
    parent_id: uuid.UUID | None = None
    is_cash: bool = False
    is_contra: bool = False
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] = "INR"
    cash_flow_category: Literal["operating", "investing", "financing"] = "operating"
    schedule_iii_head: str | None = None
    description: Annotated[str, StringConstraints(max_length=500)] | None = None


class AccountPatch(BaseModel):
    name: Name | None = None
    is_active: bool | None = None
    schedule_iii_head: str | None = None
    cash_flow_category: Literal["operating", "investing", "financing"] | None = None
    description: Annotated[str, StringConstraints(max_length=500)] | None = None


class DimensionIn(BaseModel):
    kind: Literal["project", "sku", "job"]
    code: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$")]
    name: Name
    standard_cost_minor: int | None = Field(default=None, ge=0)


class ReverseIn(BaseModel):
    on: date
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=500)]


class PeriodStatusIn(BaseModel):
    status: Literal["open", "soft_closed", "locked"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


class ReopenIn(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)]


class FiscalYearIn(BaseModel):
    any_date: date


# --- chart of accounts -------------------------------------------------------------------


@router.get("/ledger/accounts")
async def list_accounts(include_inactive: bool = False, with_balances: bool = False,
                        p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, code, name, type, subtype, parent_id, is_postable, is_active, is_cash, is_contra, currency, "
        "system_key, schedule_iii_head, cash_flow_category, description FROM accounts "
        "WHERE org_id = app.current_org() AND (%(all)s OR is_active) ORDER BY code", {"all": include_inactive})
    if with_balances:
        moves = await tx.fetch_all("SELECT * FROM app.account_movements(NULL, (now() AT TIME ZONE 'Asia/Kolkata')::date + 366)")
        by_id = {m["account_id"]: m for m in moves}
        for row in rows:
            m = by_id.get(row["id"])
            debit, credit = (int(m["debit_minor"]), int(m["credit_minor"])) if m else (0, 0)
            row["balance_minor"] = debit - credit if row["type"] in ("asset", "expense") else credit - debit
    return {"items": rows, "subtypes": SUBTYPES}


@router.get("/ledger/account-templates/{industry}")
async def account_template(industry: Literal["saas", "agency", "manufacturing", "d2c", "other"],
                           p: Principal = Depends(require("ledger.read"))) -> dict[str, Any]:
    return {"industry": industry, "accounts": coa.template_preview(industry)}


@router.post("/ledger/accounts", status_code=201)
async def create_account(body: AccountIn, p: Principal = Depends(require("ledger.accounts.manage")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    if body.subtype not in SUBTYPES[body.type]:
        raise Invalid(f"'{body.subtype}' is not a valid subtype for {body.type} accounts.",
                      details={"allowed": SUBTYPES[body.type]})
    if body.is_cash and body.type != "asset":
        raise Invalid("Only asset accounts can be cash or bank accounts.")
    row = await tx.fetch_one(
        "INSERT INTO accounts (org_id, code, name, type, subtype, parent_id, is_cash, is_contra, currency, "
        " cash_flow_category, schedule_iii_head, description) "
        "VALUES (app.current_org(), %(code)s, %(name)s, %(type)s, %(subtype)s, %(parent_id)s, %(is_cash)s, %(is_contra)s, "
        " %(currency)s, %(cash_flow_category)s, %(schedule_iii_head)s, %(description)s) RETURNING *",
        body.model_dump())
    assert row is not None
    await tx.audit("ledger.account_created", "account", row["id"], {"code": body.code, "name": body.name})
    return row


@router.patch("/ledger/accounts/{account_id}")
async def update_account(account_id: uuid.UUID, body: AccountPatch,
                         p: Principal = Depends(require("ledger.accounts.manage")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    if not changes:
        raise Invalid("Nothing to change.")
    if changes.get("is_active") is False:
        system_key = await tx.fetch_val(
            "SELECT system_key FROM accounts WHERE org_id = app.current_org() AND id = %(i)s", {"i": account_id})
        if system_key:
            raise Conflict("This account is used by automated postings and cannot be deactivated.", code="system_account")
    row = await tx.fetch_one(
        "UPDATE accounts SET name = coalesce(%(name)s, name), is_active = coalesce(%(is_active)s, is_active), "
        "schedule_iii_head = coalesce(%(schedule_iii_head)s, schedule_iii_head), "
        "cash_flow_category = coalesce(%(cash_flow_category)s, cash_flow_category), "
        "description = coalesce(%(description)s, description) "
        "WHERE org_id = app.current_org() AND id = %(id)s RETURNING *",
        {"name": None, "is_active": None, "schedule_iii_head": None, "cash_flow_category": None, "description": None,
         **changes, "id": account_id})
    if row is None:
        raise NotFound("Account not found.")
    await tx.audit("ledger.account_updated", "account", account_id, changes)
    return row


@router.get("/ledger/dimensions")
async def list_dimensions(kind: Literal["project", "sku", "job"] | None = None,
                          p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT * FROM dimension_values WHERE org_id = app.current_org() AND (%(k)s::text IS NULL OR kind = %(k)s) "
        "ORDER BY kind, code", {"k": kind})
    return {"items": rows}


@router.post("/ledger/dimensions", status_code=201)
async def create_dimension(body: DimensionIn, p: Principal = Depends(require("ledger.accounts.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    row = await tx.fetch_one(
        "INSERT INTO dimension_values (org_id, kind, code, name, standard_cost_minor) "
        "VALUES (app.current_org(), %(kind)s, %(code)s, %(name)s, %(standard_cost_minor)s) RETURNING *",
        body.model_dump())
    assert row is not None
    return row


# --- journals ----------------------------------------------------------------------------


@router.get("/ledger/journals")
async def list_journals(
    date_from: date | None = None, date_to: date | None = None, account_id: uuid.UUID | None = None,
    entry_type: str | None = None, source_type: str | None = None, q: str | None = Query(default=None, max_length=100),
    entity_id: uuid.UUID | None = None, limit: int = 50, offset: int = 0,
    p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.list_entries(tx, date_from=date_from, date_to=date_to, account_id_=account_id,
                                      entry_type=entry_type, source_type=source_type, q=q, entity_id=entity_id,
                                      limit=limit, offset=offset)


@router.get("/ledger/journals/{entry_id}")
async def get_journal(entry_id: uuid.UUID, p: Principal = Depends(require("ledger.read")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_entry(tx, entry_id)


@router.post("/ledger/journals", status_code=201)
async def propose_journal(body: JournalIn, p: Principal = Depends(require("ledger.journal.create")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    if body.entry_type in ("closing", "payroll", "fx_revaluation", "elimination"):
        raise Invalid(f"'{body.entry_type}' entries are created by their own workflows, not by hand.")
    return await service.propose_journal(tx, p, body)


@router.post("/ledger/journals/{entry_id}/reverse", status_code=201)
async def propose_reversal(entry_id: uuid.UUID, body: ReverseIn,
                           p: Principal = Depends(require("ledger.journal.reverse")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.propose_reversal(tx, p, entry_id, on=body.on, reason=body.reason)


@router.get("/ledger/proposals")
async def list_proposals(status: Literal["pending", "posted", "rejected", "cancelled", "failed"] | None = "pending",
                         limit: int = 50, offset: int = 0,
                         p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT jp.id, jp.kind, jp.payload, jp.status, jp.approval_request_id, jp.posted_entry_id, jp.created_at, "
        "       u.full_name AS created_by_name, ar.status AS approval_status, ar.version AS approval_version "
        "FROM journal_proposals jp JOIN users u ON u.id = jp.created_by "
        "LEFT JOIN approval_requests ar ON ar.id = jp.approval_request_id "
        "WHERE jp.org_id = app.current_org() AND (%(s)s::text IS NULL OR jp.status = %(s)s) "
        "ORDER BY jp.created_at DESC LIMIT %(l)s OFFSET %(o)s",
        {"s": status, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    return {"items": rows}


@router.get("/ledger/proposals/{proposal_id}")
async def get_proposal(proposal_id: uuid.UUID, p: Principal = Depends(require("ledger.read")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_proposal(tx, proposal_id)


# --- fiscal calendar ---------------------------------------------------------------------


@router.get("/ledger/periods")
async def list_periods(p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    years = await tx.fetch_all(
        "SELECT * FROM fiscal_years WHERE org_id = app.current_org() ORDER BY start_date DESC")
    periods = await tx.fetch_all(
        "SELECT fp.*, (SELECT count(*) FROM journal_entries e WHERE e.org_id = fp.org_id AND e.period_id = fp.id) AS entries "
        "FROM fiscal_periods fp WHERE fp.org_id = app.current_org() ORDER BY fp.start_date")
    for year in years:
        year["periods"] = [x for x in periods if x["fiscal_year_id"] == year["id"]]
    return {"items": years}


@router.post("/ledger/fiscal-years", status_code=201)
async def create_fiscal_year(body: FiscalYearIn, p: Principal = Depends(require("ledger.periods.manage")),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    fy_id = await tx.fetch_val("SELECT app.create_fiscal_year(%(d)s)", {"d": body.any_date})
    return {"id": fy_id}


@router.post("/ledger/periods/{period_id}/status")
async def set_period_status(period_id: uuid.UUID, body: PeriodStatusIn,
                            p: Principal = Depends(require("ledger.periods.manage")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Close (soft) or lock a period, or re-open a soft-closed one. Re-opening a LOCKED period
    goes through POST /ledger/periods/{id}/reopen (approval + step-up)."""
    current = await tx.fetch_val(
        "SELECT status FROM fiscal_periods WHERE org_id = app.current_org() AND id = %(i)s", {"i": period_id})
    if current is None:
        raise NotFound("Fiscal period not found.")
    if current == "locked" and body.status != "locked":
        raise Conflict("This period is locked. Request an audited re-open instead.", code="period_locked")
    await tx.execute("SELECT app.set_period_status(%(p)s, %(s)s, %(r)s, NULL)",
                     {"p": period_id, "s": body.status, "r": body.reason})
    return {"id": period_id, "status": body.status}


@router.post("/ledger/periods/{period_id}/reopen", status_code=201)
async def request_reopen(period_id: uuid.UUID, body: ReopenIn,
                         p: Principal = Depends(require("ledger.periods.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Emergency re-open of a locked period: written reason, fresh TOTP, and (with a team) a second approver."""
    period = await tx.fetch_one(
        "SELECT id, name, status FROM fiscal_periods WHERE org_id = app.current_org() AND id = %(i)s", {"i": period_id})
    if period is None:
        raise NotFound("Fiscal period not found.")
    if period["status"] != "locked":
        raise Conflict("Only locked periods need a re-open request.", code="not_locked")
    request = await approvals.submit(tx, p, Submission(
        subject_type="period_reopen", subject_id=period_id, title=f"Re-open locked period {period['name']}",
        summary={"reason": body.reason, "period": period["name"]}, payload={"period_id": str(period_id), "reason": body.reason}))
    return {"approval_request_id": request["id"], "status": request["status"]}


@router.get("/ledger/verify")
async def verify_chain(p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Tamper check, twice over: inside PostgreSQL and independently in Python."""
    db = await tx.fetch_one("SELECT * FROM app.verify_ledger_chain()")
    independent = await chain.verify(tx)
    audit = await tx.fetch_one("SELECT * FROM app.verify_audit_chain()")
    assert db is not None and audit is not None
    ok = bool(db["ok"]) and independent.ok and bool(audit["ok"])
    if not ok:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
            "VALUES (app.current_org(), 'chain_mismatch', 'critical', %(u)s, %(d)s)",
            {"u": p.user_id, "d": __import__("psycopg").types.json.Jsonb(
                {"ledger_sql": dict(db), "ledger_independent": independent.as_dict(), "audit": dict(audit)})})
    return {"ok": ok, "ledger": {"database": db, "independent": independent.as_dict()}, "audit_log": audit}


# --- core statements ---------------------------------------------------------------------


@router.get("/reports/trial-balance")
async def trial_balance(as_of: date, entity_id: uuid.UUID | None = None,
                        p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await reports.trial_balance(tx, as_of=as_of, entity_id=entity_id)


@router.get("/reports/profit-loss")
async def profit_loss(date_from: date, date_to: date, entity_id: uuid.UUID | None = None,
                      cost_center_id: uuid.UUID | None = None, project_id: uuid.UUID | None = None,
                      sku_id: uuid.UUID | None = None,
                      p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await reports.profit_and_loss(tx, date_from=date_from, date_to=date_to, entity_id=entity_id,
                                         cost_center_id=cost_center_id, project_id=project_id, sku_id=sku_id)


@router.get("/reports/balance-sheet")
async def balance_sheet(as_of: date, entity_id: uuid.UUID | None = None,
                        p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await reports.balance_sheet(tx, as_of=as_of, entity_id=entity_id)


@router.get("/reports/schedule-iii")
async def schedule_iii(as_of: date, entity_id: uuid.UUID | None = None,
                       p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await reports.schedule_iii(tx, as_of=as_of, entity_id=entity_id)


@router.get("/reports/cash-flow")
async def cash_flow(date_from: date, date_to: date, entity_id: uuid.UUID | None = None,
                    p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await reports.cash_flow(tx, date_from=date_from, date_to=date_to, entity_id=entity_id)


@router.get("/reports/general-ledger")
async def general_ledger(account_id: uuid.UUID, date_from: date, date_to: date, entity_id: uuid.UUID | None = None,
                         limit: int = 500, offset: int = 0,
                         p: Principal = Depends(require("ledger.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await reports.general_ledger(tx, account_id=account_id, date_from=date_from, date_to=date_to,
                                        entity_id=entity_id, limit=limit, offset=offset)
