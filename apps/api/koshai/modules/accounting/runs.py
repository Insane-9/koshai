"""Accounting runs: system-prepared journals on their way through approval.

A run is the proposal form of a close, an allocation, a revaluation, an elimination or an
opening balance. The flow is always the same and is the only one this module has:

    compute (pure read of the ledger)  ->  accounting_runs row (payload = the exact proposal)
        ->  approvals.submit(subject_type=<kind>, payload=...)        # solo: approved at once
        ->  approved-handler: payload hash unchanged?  proposal still what the ledger says?
        ->  kind-specific poster -> ledger.post(..., approval_request_id=...)

Two independent guards stop a stale or doctored proposal from reaching the ledger:
``approvals.assert_unchanged`` (the row was not edited after submission) and the poster's
own recompute-and-compare (the *books* did not move after submission).
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

from koshai.core import jsonio
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalIn

KINDS = ("opening_balance", "cost_allocation", "fy_close", "fx_revaluation", "ic_elimination")
KIND_LABELS = {
    "opening_balance": "Opening balances", "cost_allocation": "Overhead allocation", "fy_close": "Fiscal-year close",
    "fx_revaluation": "FX revaluation", "ic_elimination": "Intercompany elimination",
}

Poster = Callable[[Tx, dict[str, Any], dict[str, Any], Principal | None], Awaitable[None]]
_POSTERS: dict[str, Poster] = {}


def poster(kind: str) -> Callable[[Poster], Poster]:
    """Register the function that posts an approved run of ``kind``."""
    if kind not in KINDS:
        raise RuntimeError(f"unknown accounting run kind: {kind}")

    def register(fn: Poster) -> Poster:
        _POSTERS[kind] = fn
        return fn

    return register


def jsonable(value: Any) -> Any:
    """Normalise to plain JSON types (what jsonb hands back), so proposals compare and hash stably."""
    return jsonio.loads(jsonio.dumps(value, default=str, sort_keys=True))


def books_changed() -> Conflict:
    return Conflict("The books changed after this was prepared. Withdraw it and prepare it again.",
                    code="books_changed")


async def assert_postable(tx: Tx, on: date) -> None:
    """Fail at submission — not days later at approval — when the kernel would refuse the date anyway."""
    period = await tx.fetch_one(
        "SELECT name, status FROM fiscal_periods WHERE org_id = app.current_org() AND %(d)s BETWEEN start_date AND end_date",
        {"d": on})
    if period is None:
        latest = await tx.fetch_val("SELECT max(end_date) FROM fiscal_years WHERE org_id = app.current_org()")
        if latest is not None and on > latest:
            return  # the kernel opens future fiscal years on demand
        raise Invalid(f"No fiscal period covers {on.isoformat()}; create the fiscal year first.", code="no_fiscal_period")
    if period["status"] == "locked":
        raise Conflict(f"Period {period['name']} is locked; this entry cannot be posted into it.", code="period_locked")


async def submit(tx: Tx, p: Principal, *, kind: str, title: str, entry_date: date, dedupe_key: str,
                 payload: dict[str, Any], amount_minor: int = 0, entity_id: uuid.UUID | None = None,
                 ref_id: uuid.UUID | None = None, period_start: date | None = None,
                 period_end: date | None = None, summary: dict[str, Any] | None = None,
                 also_posts_on: tuple[date, ...] = ()) -> dict[str, Any]:
    """Store the proposal and hand it to the approval engine. Solo workspaces post before this returns."""
    payload = jsonable(payload)
    for posting_date in (entry_date, *also_posts_on):
        await assert_postable(tx, posting_date)
    await tx.lock(f"accounting_run:{dedupe_key}")
    pending = await tx.fetch_val(
        "SELECT id FROM accounting_runs WHERE org_id = app.current_org() AND dedupe_key = %(k)s AND status = 'pending'",
        {"k": dedupe_key})
    if pending is not None:
        raise Conflict(f"{KIND_LABELS[kind]}: an identical request is already awaiting approval.",
                       code="run_pending", details={"run_id": str(pending)})
    run = await tx.fetch_one(
        "INSERT INTO accounting_runs (org_id, kind, entity_id, ref_id, period_start, period_end, entry_date, "
        " dedupe_key, title, amount_minor, payload, created_by) "
        "VALUES (app.current_org(), %(kind)s, %(entity)s, %(ref)s, %(ps)s, %(pe)s, %(d)s, %(k)s, %(t)s, %(amt)s, "
        " %(payload)s, %(by)s) RETURNING id",
        {"kind": kind, "entity": entity_id, "ref": ref_id, "ps": period_start, "pe": period_end, "d": entry_date,
         "k": dedupe_key, "t": title[:300], "amt": amount_minor, "payload": J(payload), "by": p.user_id})
    assert run is not None
    await tx.audit(f"accounting.{kind}_submitted", "accounting_run", run["id"],
                   {"title": title[:300], "entry_date": entry_date.isoformat(), "amount_minor": amount_minor,
                    "entity_id": str(entity_id) if entity_id else None})
    request = await approvals.submit(tx, p, Submission(
        subject_type=kind, subject_id=run["id"], title=title[:300], amount_minor=amount_minor, entity_id=entity_id,
        summary=jsonable({"kind": kind, "entry_date": entry_date, **(summary or {})}), payload=payload))
    await tx.execute("UPDATE accounting_runs SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"r": request["id"], "i": run["id"]})
    return await get(tx, run["id"])


async def record_entry(tx: Tx, run_id: uuid.UUID, entry_id: uuid.UUID, *, role: str = "entry") -> None:
    await tx.execute(
        "INSERT INTO accounting_run_entries (org_id, run_id, entry_id, role, entity_id) "
        "SELECT app.current_org(), %(r)s, e.id, %(role)s, e.entity_id FROM journal_entries e "
        "WHERE e.org_id = app.current_org() AND e.id = %(e)s ON CONFLICT DO NOTHING",
        {"r": run_id, "e": entry_id, "role": role})


async def post_journal(tx: Tx, run: dict[str, Any], request: dict[str, Any], journal: dict[str, Any], *,
                       allow_soft_closed: bool) -> uuid.UUID:
    """Post one journal of a run (validated again on the way in) and remember what it produced."""
    entry_id = await ledger.post(tx, JournalIn.model_validate(journal), approval_request_id=request["id"],
                                 allow_soft_closed=allow_soft_closed)
    await record_entry(tx, run["id"], entry_id)
    return entry_id


async def get(tx: Tx, run_id: uuid.UUID) -> dict[str, Any]:
    run = await tx.fetch_one(
        "SELECT r.*, ar.status AS approval_status, ar.resolution, ar.version AS approval_version, "
        "       u.full_name AS created_by_name "
        "FROM accounting_runs r LEFT JOIN approval_requests ar ON ar.org_id = r.org_id AND ar.id = r.approval_request_id "
        "LEFT JOIN users u ON u.id = r.created_by "
        "WHERE r.org_id = app.current_org() AND r.id = %(i)s", {"i": run_id})
    if run is None:
        raise NotFound("Accounting run not found.")
    run["entries"] = await tx.fetch_all(
        "SELECT x.entry_id, x.role, x.entity_id, e.seq, e.entry_date, e.entry_type, e.total_minor "
        "FROM accounting_run_entries x JOIN journal_entries e ON e.org_id = x.org_id AND e.id = x.entry_id "
        "WHERE x.org_id = app.current_org() AND x.run_id = %(i)s ORDER BY e.seq", {"i": run_id})
    return run


async def list_runs(tx: Tx, *, kind: str | None, status: str | None, entities: list[uuid.UUID] | None,
                    limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT r.id, r.kind, r.entity_id, r.ref_id, r.period_start, r.period_end, r.entry_date, r.title, "
        "       r.amount_minor, r.status, r.approval_request_id, r.created_by, u.full_name AS created_by_name, "
        "       r.created_at, r.posted_at, ar.status AS approval_status, ar.version AS approval_version, "
        "       count(*) OVER () AS total "
        "FROM accounting_runs r LEFT JOIN approval_requests ar ON ar.org_id = r.org_id AND ar.id = r.approval_request_id "
        "LEFT JOIN users u ON u.id = r.created_by "
        "WHERE r.org_id = app.current_org() AND (%(k)s::text IS NULL OR r.kind = %(k)s) "
        "AND (%(s)s::text IS NULL OR r.status = %(s)s) "
        "AND (%(e)s::uuid[] IS NULL OR r.entity_id = ANY (%(e)s)) "
        "ORDER BY r.created_at DESC, r.id LIMIT %(l)s OFFSET %(o)s",
        {"k": kind, "s": status, "e": entities, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


# ---------------------------------------------------------------------------------------
# Approval handlers (one pair, shared by every kind)
# ---------------------------------------------------------------------------------------


async def _approved(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    run = await tx.fetch_one(
        "SELECT * FROM accounting_runs WHERE org_id = app.current_org() AND id = %(i)s AND kind = %(k)s FOR UPDATE",
        {"i": request["subject_id"], "k": request["subject_type"]})
    if run is None or run["status"] != "pending":
        raise Invalid("This accounting run is no longer pending.", code="run_not_pending", status=409)
    approvals.assert_unchanged(request, run["payload"])
    handler = _POSTERS.get(run["kind"])
    if handler is None:  # pragma: no cover - every kind registers a poster at import time
        raise RuntimeError(f"no poster registered for accounting run kind {run['kind']}")
    await handler(tx, run, request, actor)
    await tx.execute(
        "UPDATE accounting_runs SET status = 'posted', posted_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": run["id"]})
    entries = await tx.fetch_all(
        "SELECT entry_id, role FROM accounting_run_entries WHERE org_id = app.current_org() AND run_id = %(i)s",
        {"i": run["id"]})
    await tx.audit(f"accounting.{run['kind']}_posted", "accounting_run", run["id"],
                   {"approval_request_id": str(request["id"]), "resolution": request.get("resolution"),
                    "entries": sorted(str(e["entry_id"]) for e in entries if e["role"] == "entry"),
                    "reversals": sorted(str(e["entry_id"]) for e in entries if e["role"] == "reversal")})
    await tx.emit(f"accounting.{run['kind']}_posted", {"run_id": str(run["id"]), "kind": run["kind"],
                                                       "entry_date": run["entry_date"].isoformat()})


async def _rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    status = "cancelled" if request["status"] == "cancelled" else "rejected"
    changed = await tx.execute(
        "UPDATE accounting_runs SET status = %(s)s WHERE org_id = app.current_org() AND id = %(i)s AND status = 'pending'",
        {"s": status, "i": request["subject_id"]})
    if changed:
        await tx.audit(f"accounting.{request['subject_type']}_{status}", "accounting_run", request["subject_id"],
                       {"approval_request_id": str(request["id"])})


for _kind in KINDS:
    approvals.on_approved(_kind)(_approved)
    approvals.on_rejected(_kind)(_rejected)
