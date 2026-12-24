"""Period close, fiscal-year rollover and opening balances.

Close checklist
  Every item carries its own evidence, so "why can't I close?" is answered by numbers, not by
  a red cross. ``blocker`` items must pass; ``warning`` items must be acknowledged.

Fiscal-year close (subject ``fy_close``; step-up for the preparer AND for the approver)
  One closing entry per legal entity, dated the last day of the year, entry_type ``closing``:
  every income and expense account is brought to zero and the difference — the year's profit
  or loss — lands in ``retained_earnings``. The approved-handler then posts the entries, locks
  every period of the year, marks the year closed (after which the database refuses to
  re-open its periods) and opens the next year's calendar. Statements for the closed year are
  unaffected: the P&L ignores closing entries.

  The closing entry is dated inside the year's final period, so that period must still be
  open or soft-closed when the close is approved (the kernel never posts into a locked period).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints

from koshai.config import get_settings
from koshai.core.container import get_container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound, StepUpRequired
from koshai.modules.accounting import common, fx, runs
from koshai.modules.accounting.common import account_ref, natural, today_ist
from koshai.modules.ledger import chain as ledger_chain
from koshai.modules.ledger import reports as ledger_reports
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder, JournalIn, LineIn

MAX_EVIDENCE_ROWS = 20


def _item(key: str, label: str, severity: str, passed: bool, evidence: dict[str, Any], hint: str | None = None) -> dict[str, Any]:
    return {"key": key, "label": label, "severity": severity, "passed": passed, "evidence": evidence,
            "hint": None if passed else hint}


def _summarise(items: list[dict[str, Any]]) -> dict[str, Any]:
    blockers = [i["key"] for i in items if i["severity"] == "blocker" and not i["passed"]]
    warnings = [i["key"] for i in items if i["severity"] == "warning" and not i["passed"]]
    return {"items": items, "ready": not blockers, "blockers_failed": blockers, "warnings_failed": warnings}


# ---------------------------------------------------------------------------------------
# Checks shared by period and year close
# ---------------------------------------------------------------------------------------


async def _books_checks(tx: Tx, *, start: date, end: date, exclude_run_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []

    tb = await ledger_reports.trial_balance(tx, as_of=end)
    items.append(_item(
        "trial_balance_balanced", "Trial balance: debits equal credits", "blocker", bool(tb["checks"]["balanced"]),
        {"as_of": end, "total_debit_minor": tb["total_debit_minor"], "total_credit_minor": tb["total_credit_minor"],
         "difference_minor": tb["checks"]["difference_minor"]},
        "The ledger does not balance. Run the chain verification and contact support before closing."))

    bs = await ledger_reports.balance_sheet(tx, as_of=end)
    items.append(_item(
        "balance_sheet_balanced", "Balance sheet: assets equal liabilities plus equity", "blocker",
        bool(bs["checks"]["balanced"]),
        {"as_of": end, "total_assets_minor": bs["total_assets_minor"],
         "total_liabilities_minor": bs["total_liabilities_minor"], "total_equity_minor": bs["total_equity_minor"],
         "difference_minor": bs["checks"]["difference_minor"]}))

    suspense = await tx.fetch_all(
        "SELECT a.id AS account_id, a.code, a.name, coalesce(sum(l.debit_minor - l.credit_minor), 0)::bigint AS balance_minor, "
        "       count(l.id) AS line_count "
        "FROM accounts a LEFT JOIN ledger_lines l ON l.org_id = a.org_id AND l.account_id = a.id AND l.entry_date <= %(d)s "
        "WHERE a.org_id = app.current_org() AND (a.system_key = 'suspense' OR a.subtype = 'suspense') "
        "GROUP BY a.id, a.code, a.name ORDER BY a.code", {"d": end})
    open_suspense = [s for s in suspense if int(s["balance_minor"]) != 0]
    items.append(_item(
        "suspense_zero", "Suspense account is cleared", "blocker", not open_suspense,
        {"as_of": end, "balance_minor": sum(int(s["balance_minor"]) for s in suspense), "accounts": suspense},
        "Reclassify what is parked in suspense to its proper accounts."))

    pending_journals = await tx.fetch_all(
        "SELECT jp.id, jp.kind, coalesce(jp.payload->>'entry_date', jp.payload->>'on') AS entry_date, "
        "       coalesce(jp.payload->>'narration', jp.payload->>'reason') AS narration, jp.approval_request_id "
        "FROM journal_proposals jp WHERE jp.org_id = app.current_org() AND jp.status = 'pending' "
        "AND coalesce(jp.payload->>'entry_date', jp.payload->>'on') BETWEEN %(f)s AND %(t)s ORDER BY jp.created_at",
        {"f": start.isoformat(), "t": end.isoformat()})
    pending_runs = await tx.fetch_all(
        "SELECT id, kind, entry_date, title, approval_request_id FROM accounting_runs "
        "WHERE org_id = app.current_org() AND status = 'pending' AND entry_date BETWEEN %(f)s AND %(t)s "
        "AND (%(x)s::uuid IS NULL OR id <> %(x)s) ORDER BY created_at", {"f": start, "t": end, "x": exclude_run_id})
    items.append(_item(
        "no_pending_proposals", "Nothing dated in the period is waiting for approval", "blocker",
        not pending_journals and not pending_runs,
        {"from": start, "to": end, "count": len(pending_journals) + len(pending_runs),
         "journal_proposals": pending_journals[:MAX_EVIDENCE_ROWS], "accounting_runs": pending_runs[:MAX_EVIDENCE_ROWS]},
        "Approve, reject or withdraw the pending items first: they could not be posted after the lock."))

    db_chain = await tx.fetch_one("SELECT * FROM app.verify_ledger_chain()")
    independent = await ledger_chain.verify(tx)
    assert db_chain is not None
    items.append(_item(
        "ledger_chain_verifies", "Ledger hash chain verifies (database and independent check)", "blocker",
        bool(db_chain["ok"]) and independent.ok,
        {"database": {"ok": bool(db_chain["ok"]), "checked": int(db_chain["checked"]),
                      "first_bad_seq": db_chain["first_bad_seq"]},
         "independent": independent.as_dict()},
        "The ledger fails tamper verification. Do not close; investigate immediately."))

    negative_cash = await tx.fetch_all(
        "SELECT a.id AS account_id, a.code, a.name, sum(l.debit_minor - l.credit_minor)::bigint AS balance_minor "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.is_cash AND l.entry_date <= %(d)s "
        "GROUP BY a.id, a.code, a.name HAVING sum(l.debit_minor - l.credit_minor) < 0 ORDER BY a.code", {"d": end})
    items.append(_item(
        "cash_not_negative", "No cash or bank account is overdrawn in the books", "warning", not negative_cash,
        {"as_of": end, "accounts": negative_cash},
        "A negative bank balance usually means a receipt is missing or a payment was entered twice."))

    reval = await fx.compute_revaluation(tx, as_of=end, entities=None)
    open_fx = [p for p in reval["positions"] if p["adjustment_minor"] is None or p["adjustment_minor"] != 0]
    items.append(_item(
        "fx_revalued", "Open foreign-currency balances are revalued at the closing rate", "warning",
        not open_fx and not reval["residuals"],
        {"as_of": end, "positions_to_revalue": len(open_fx), "missing_rates": reval["missing_rates"],
         "unrealised_net_minor": reval["totals"]["net_minor"], "residuals": reval["residuals"][:MAX_EVIDENCE_ROWS]},
        "Run the FX revaluation for this date (add the closing rates first if they are missing)."))
    return items


# ---------------------------------------------------------------------------------------
# Period close
# ---------------------------------------------------------------------------------------


class PeriodCloseIn(BaseModel):
    status: Literal["soft_closed", "locked"]
    acknowledge_warnings: bool = False
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] | None = None


async def _period(tx: Tx, period_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT fp.id, fp.name, fp.start_date, fp.end_date, fp.status, fp.fiscal_year_id, fy.label AS fiscal_year, "
        "       fy.status AS fiscal_year_status "
        "FROM fiscal_periods fp JOIN fiscal_years fy ON fy.org_id = fp.org_id AND fy.id = fp.fiscal_year_id "
        "WHERE fp.org_id = app.current_org() AND fp.id = %(i)s", {"i": period_id})
    if row is None:
        raise NotFound("Fiscal period not found.")
    return row


async def period_checklist(tx: Tx, period_id: uuid.UUID) -> dict[str, Any]:
    period = await _period(tx, period_id)
    today = today_ist()
    items = [_item("period_started", "The period has begun", "blocker", period["start_date"] <= today,
                   {"start_date": period["start_date"], "today": today},
                   "A period that has not started cannot be closed.")]
    items += await _books_checks(tx, start=period["start_date"], end=period["end_date"])
    items.append(_item("period_ended", "The period has ended", "warning", period["end_date"] < today,
                       {"end_date": period["end_date"], "today": today},
                       "Closing before the last day means later entries for this period will be refused."))
    earlier_open = await tx.fetch_all(
        "SELECT id, name, status FROM fiscal_periods WHERE org_id = app.current_org() AND end_date < %(s)s "
        "AND status = 'open' ORDER BY start_date", {"s": period["start_date"]})
    items.append(_item("earlier_periods_closed", "Earlier periods are closed", "warning", not earlier_open,
                       {"open_periods": earlier_open[:MAX_EVIDENCE_ROWS], "count": len(earlier_open)},
                       "Close periods in order so that nothing can be back-dated behind this one."))
    return {"period": period, **_summarise(items)}


async def close_period(tx: Tx, p: Principal, period_id: uuid.UUID, body: PeriodCloseIn) -> dict[str, Any]:
    await tx.lock(f"period_close:{period_id}")
    checklist = await period_checklist(tx, period_id)
    period = checklist["period"]
    if period["status"] == "locked":
        raise Conflict("This period is already locked.", code="period_locked")
    if period["status"] == body.status:
        raise Conflict(f"This period is already {body.status.replace('_', '-')}.", code="already_closed")
    if not checklist["ready"]:
        raise Conflict("The period cannot be closed yet.", code="close_blocked",
                       details=runs.jsonable({"blockers_failed": checklist["blockers_failed"], "checklist": checklist}))
    if checklist["warnings_failed"] and not body.acknowledge_warnings:
        raise Conflict("Review the warnings and confirm to close anyway.", code="close_warnings",
                       details=runs.jsonable({"warnings_failed": checklist["warnings_failed"], "checklist": checklist}))
    await tx.execute("SELECT app.set_period_status(%(p)s, %(s)s, %(r)s, NULL)",
                     {"p": period_id, "s": body.status, "r": body.note or "Period close checklist passed"})
    pack = await tx.fetch_one(
        "INSERT INTO close_checklists (org_id, scope, period_id, outcome, ready, checklist, recorded_by) "
        "VALUES (app.current_org(), 'period', %(p)s, %(o)s, true, %(c)s, %(u)s) RETURNING id, recorded_at",
        {"p": period_id, "o": body.status, "c": J(runs.jsonable(checklist)), "u": p.user_id})
    assert pack is not None
    await tx.audit("accounting.period_closed", "fiscal_period", period_id,
                   {"period": period["name"], "status": body.status, "close_pack_id": str(pack["id"]),
                    "warnings_acknowledged": checklist["warnings_failed"], "note": body.note})
    return {"period": {**period, "status": body.status}, "close_pack_id": pack["id"], "checklist": checklist}


async def close_packs(tx: Tx, *, period_id: uuid.UUID | None, fiscal_year_id: uuid.UUID | None, limit: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT c.id, c.scope, c.period_id, c.fiscal_year_id, c.outcome, c.ready, c.checklist, c.run_id, "
        "       c.recorded_by, u.full_name AS recorded_by_name, c.recorded_at "
        "FROM close_checklists c LEFT JOIN users u ON u.id = c.recorded_by "
        "WHERE c.org_id = app.current_org() AND (%(p)s::uuid IS NULL OR c.period_id = %(p)s) "
        "AND (%(f)s::uuid IS NULL OR c.fiscal_year_id = %(f)s) ORDER BY c.recorded_at DESC LIMIT %(l)s",
        {"p": period_id, "f": fiscal_year_id, "l": max(1, min(limit, 100))})
    return {"items": rows, "total": len(rows)}


# ---------------------------------------------------------------------------------------
# Fiscal-year close
# ---------------------------------------------------------------------------------------


async def compute_closing(tx: Tx, fy: dict[str, Any]) -> list[dict[str, Any]]:
    """The closing entry of every entity for a fiscal year (pure read, deterministic order).

    Balances are taken as at the year-end across the whole life of the books; because earlier
    years must already be closed, that is exactly the year's own movement.
    """
    accounts = await common.load_accounts(tx)
    rows = await tx.fetch_all(
        "SELECT l.entity_id, l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.type IN ('income', 'expense') AND l.entry_date <= %(e)s "
        "GROUP BY l.entity_id, l.account_id HAVING sum(l.debit_minor) <> sum(l.credit_minor)", {"e": fy["end_date"]})
    entities = {r["id"]: r for r in await tx.fetch_all(
        "SELECT id, name, is_default FROM entities WHERE org_id = app.current_org()")}
    by_entity: dict[uuid.UUID, list[dict[str, Any]]] = {}
    for row in rows:
        by_entity.setdefault(row["entity_id"], []).append(row)
    out: list[dict[str, Any]] = []
    for entity_id in sorted(by_entity, key=lambda e: (not entities[e]["is_default"], entities[e]["name"], str(e))):
        jb = JournalBuilder(
            entry_date=fy["end_date"], entity_id=entity_id, entry_type="closing", source_type="fy_close",
            narration=f"Year-end closing entry · {fy['label']} · {entities[entity_id]['name']}",
            metadata={"fiscal_year_id": str(fy["id"]), "fiscal_year": fy["label"]})
        income = expense = 0
        lines: list[dict[str, Any]] = []
        for row in sorted(by_entity[entity_id], key=lambda r: accounts[r["account_id"]]["code"]):
            account = accounts[row["account_id"]]
            debit, credit = int(row["d"]), int(row["c"])
            amount = natural(account["type"], debit, credit)
            if account["type"] == "income":
                income += amount
            else:
                expense += amount
            jb.credit(account["id"], debit - credit, memo=f"Close {account['code']} to retained earnings")
            lines.append({**account_ref(account, amount), "type": account["type"], "is_active": account["is_active"]})
        net = income - expense
        jb.balance_to("retained_earnings", memo=f"Net {'profit' if net >= 0 else 'loss'} for {fy['label']}")
        journal = jb.build()
        pnl = await ledger_reports.profit_and_loss(tx, date_from=fy["start_date"], date_to=fy["end_date"],
                                                   entity_id=entity_id)
        out.append({"entity_id": entity_id, "entity_name": entities[entity_id]["name"], "income_minor": income,
                    "expense_minor": expense, "net_profit_minor": net, "accounts": lines,
                    "year_profit_and_loss_minor": pnl["summary"]["net_profit_minor"],
                    "journal": journal.model_dump(mode="json")})
    return runs.jsonable(out)  # type: ignore[no-any-return]


async def fiscal_year_checklist(tx: Tx, fy_id: uuid.UUID, *, exclude_run_id: uuid.UUID | None = None) -> dict[str, Any]:
    fy = await common.fiscal_year_by_id(tx, fy_id)
    today = today_ist()
    items = [
        _item("year_open", "The fiscal year is still open", "blocker", fy["status"] == "open",
              {"status": fy["status"], "closed_at": fy["closed_at"]}, "This fiscal year has already been closed."),
        _item("year_ended", "The fiscal year has ended", "blocker", fy["end_date"] < today,
              {"end_date": fy["end_date"], "today": today}, "A year can be closed only after its last day."),
    ]
    earlier = await tx.fetch_all(
        "SELECT id, label, status FROM fiscal_years WHERE org_id = app.current_org() AND start_date < %(s)s "
        "AND status <> 'closed' ORDER BY start_date", {"s": fy["start_date"]})
    items.append(_item("earlier_years_closed", "Earlier fiscal years are closed", "blocker", not earlier,
                       {"open_years": earlier}, "Close fiscal years in order, oldest first."))
    final = await tx.fetch_one(
        "SELECT id, name, status FROM fiscal_periods WHERE org_id = app.current_org() AND fiscal_year_id = %(f)s "
        "AND end_date = %(e)s", {"f": fy_id, "e": fy["end_date"]})
    items.append(_item(
        "final_period_postable", "The year's last period can take the closing entry", "blocker",
        final is not None and final["status"] != "locked", {"period": final},
        "The closing entry is dated the last day of the year. Request an audited re-open of the final period, "
        "close the year, and the period is locked again automatically."))
    retained = await tx.fetch_one(
        "SELECT id, code, name, is_active, is_postable FROM accounts WHERE org_id = app.current_org() "
        "AND system_key = 'retained_earnings'")
    items.append(_item("retained_earnings_account", "A retained-earnings account is ready", "blocker",
                       retained is not None and retained["is_active"] and retained["is_postable"],
                       {"account": retained}, "Create or re-activate the Retained Earnings account."))

    closings = await compute_closing(tx, fy) if fy["status"] == "open" else []
    inactive = [{"entity_id": c["entity_id"], **a} for c in closings for a in c["accounts"] if not a["is_active"]]
    items.append(_item("temporary_accounts_postable", "Every income and expense account with a balance is active",
                       "blocker", not inactive, {"inactive_accounts": inactive[:MAX_EVIDENCE_ROWS]},
                       "Re-activate these accounts until the year is closed; the closing entry must post to them."))
    mismatched = [{"entity_id": c["entity_id"], "closing_net_minor": c["net_profit_minor"],
                   "profit_and_loss_minor": c["year_profit_and_loss_minor"]}
                  for c in closings if c["net_profit_minor"] != c["year_profit_and_loss_minor"]]
    items.append(_item("closing_matches_profit_and_loss", "Closing entry equals the year's profit and loss", "blocker",
                       not mismatched, {"mismatches": mismatched,
                                        "net_profit_minor": sum(c["net_profit_minor"] for c in closings)}))
    # A close that is already waiting for approval is not "something else pending in the year".
    pending_close = await tx.fetch_val(
        "SELECT id FROM accounting_runs WHERE org_id = app.current_org() AND kind = 'fy_close' AND ref_id = %(f)s "
        "AND status = 'pending'", {"f": fy_id})
    items += await _books_checks(tx, start=fy["start_date"], end=fy["end_date"],
                                 exclude_run_id=exclude_run_id or pending_close)
    periods = await tx.fetch_all(
        "SELECT id, name, status FROM fiscal_periods WHERE org_id = app.current_org() AND fiscal_year_id = %(f)s "
        "ORDER BY start_date", {"f": fy_id})
    return {"fiscal_year": fy, "periods": periods, "closing_entries": closings, "pending_close_run_id": pending_close,
            "net_profit_minor": sum(c["net_profit_minor"] for c in closings), **_summarise(items)}


def _require_fresh_step_up(actor: Principal | None) -> None:
    try:
        minutes = get_container().settings.step_up_minutes
    except RuntimeError:  # no container in this process (scripts, one-off jobs): fall back to configuration
        minutes = get_settings().step_up_minutes
    if actor is not None and not actor.has_fresh_step_up(minutes):
        raise StepUpRequired("Closing a fiscal year is irreversible. Confirm with your authenticator app.")


async def submit_fiscal_year_close(tx: Tx, p: Principal, fy_id: uuid.UUID, *, acknowledge_warnings: bool) -> dict[str, Any]:
    common.require_all_entities(p, "A fiscal-year close")
    await tx.lock(f"fy_close:{fy_id}")
    checklist = await fiscal_year_checklist(tx, fy_id)
    fy = checklist["fiscal_year"]
    if fy["status"] != "open":
        raise Conflict(f"{fy['label']} is already closed.", code="fiscal_year_closed")
    if checklist["pending_close_run_id"] is not None:
        raise Conflict(f"The close of {fy['label']} is already awaiting approval.", code="run_pending",
                       details={"run_id": str(checklist["pending_close_run_id"])})
    if not checklist["ready"]:
        raise Conflict(f"{fy['label']} cannot be closed yet.", code="close_blocked",
                       details=runs.jsonable({"blockers_failed": checklist["blockers_failed"], "checklist": checklist}))
    if checklist["warnings_failed"] and not acknowledge_warnings:
        raise Conflict("Review the warnings and confirm to close anyway.", code="close_warnings",
                       details=runs.jsonable({"warnings_failed": checklist["warnings_failed"], "checklist": checklist}))
    closings = checklist["closing_entries"]
    total = sum(sum(line["debit_minor"] for line in c["journal"]["lines"]) for c in closings)
    run = await runs.submit(
        tx, p, kind="fy_close", ref_id=fy["id"], title=f"Close {fy['label']}", entry_date=fy["end_date"],
        period_start=fy["start_date"], period_end=fy["end_date"], dedupe_key=f"fy_close:{fy['id']}", amount_minor=total,
        summary={"fiscal_year": fy["label"], "net_profit_minor": checklist["net_profit_minor"],
                 "closing_entries": len(closings), "warnings_acknowledged": checklist["warnings_failed"]},
        payload={"fiscal_year_id": fy["id"], "label": fy["label"], "start_date": fy["start_date"],
                 "end_date": fy["end_date"], "closings": closings})
    await tx.execute(
        "INSERT INTO close_checklists (org_id, scope, fiscal_year_id, outcome, ready, checklist, run_id, recorded_by) "
        "VALUES (app.current_org(), 'fiscal_year', %(f)s, 'submitted', true, %(c)s, %(r)s, %(u)s)",
        {"f": fy["id"], "c": J(runs.jsonable(checklist)), "r": run["id"], "u": p.user_id})
    return {"run": run, "fiscal_year": await common.fiscal_year_by_id(tx, fy_id), "checklist": checklist}


@runs.poster("fy_close")
async def _post_fiscal_year_close(tx: Tx, run: dict[str, Any], request: dict[str, Any], actor: Principal | None) -> None:
    _require_fresh_step_up(actor)
    payload = run["payload"]
    fy_id = uuid.UUID(payload["fiscal_year_id"])
    await tx.lock(f"fy_close:{fy_id}")
    checklist = await fiscal_year_checklist(tx, fy_id, exclude_run_id=run["id"])
    fy = checklist["fiscal_year"]
    if fy["status"] != "open":
        raise Conflict(f"{fy['label']} is already closed.", code="fiscal_year_closed")
    if checklist["closing_entries"] != payload["closings"]:
        raise runs.books_changed()
    if not checklist["ready"]:
        raise Conflict(f"{fy['label']} can no longer be closed as prepared.", code="close_blocked",
                       details=runs.jsonable({"blockers_failed": checklist["blockers_failed"]}))

    entry_ids: list[uuid.UUID] = []
    for closing in payload["closings"]:
        journal = {**closing["journal"], "source_id": str(run["id"]),
                   "idempotency_key": f"fy_close:{fy_id}:{closing['entity_id']}"}
        # The close itself is the period-management act: it may post into a soft-closed final period.
        entry_ids.append(await runs.post_journal(tx, run, request, journal, allow_soft_closed=True))
    # Post-condition, checked while this transaction holds the ledger's append lock: no income or
    # expense account carries a balance out of the year. A posting that slipped in between the
    # recompute above and our first append would show up here and veto the close.
    if await compute_closing(tx, fy):
        raise runs.books_changed()
    for period in checklist["periods"]:
        if period["status"] != "locked":
            await tx.execute("SELECT app.set_period_status(%(p)s, 'locked', %(r)s, %(a)s)",
                             {"p": period["id"], "r": f"Fiscal-year close · {fy['label']}", "a": request["id"]})
    await tx.execute("SELECT app.mark_fiscal_year_closed(%(f)s, %(e)s)",
                     {"f": fy_id, "e": entry_ids[0] if entry_ids else None})
    next_year = await tx.fetch_val("SELECT app.create_fiscal_year((%(d)s::date + 1))", {"d": fy["end_date"]})
    await tx.execute(
        "INSERT INTO close_checklists (org_id, scope, fiscal_year_id, outcome, ready, checklist, run_id, recorded_by) "
        "VALUES (app.current_org(), 'fiscal_year', %(f)s, 'closed', true, %(c)s, %(r)s, %(u)s)",
        {"f": fy_id, "c": J(runs.jsonable(checklist)), "r": run["id"], "u": actor.user_id if actor else None})
    await tx.audit("accounting.fiscal_year_closed", "fiscal_year", fy_id,
                   {"label": fy["label"], "net_profit_minor": checklist["net_profit_minor"],
                    "closing_entries": [str(e) for e in entry_ids], "next_fiscal_year_id": str(next_year),
                    "approval_request_id": str(request["id"])})


# ---------------------------------------------------------------------------------------
# Opening balances
# ---------------------------------------------------------------------------------------


class OpeningBalancesIn(BaseModel):
    lines: list[LineIn] = Field(min_length=2, max_length=2000)
    entity_id: uuid.UUID | None = None
    entry_date: date | None = Field(default=None, description="Required once the entity already has postings")
    narration: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)] | None = None


async def _live_opening_entry(tx: Tx, entity_id: uuid.UUID) -> dict[str, Any] | None:
    return await tx.fetch_one(
        "SELECT e.id, e.seq, e.entry_date, e.total_minor FROM journal_entries e "
        "WHERE e.org_id = app.current_org() AND e.entity_id = %(e)s AND e.entry_type = 'opening' "
        "AND NOT EXISTS (SELECT 1 FROM journal_entries r WHERE r.org_id = e.org_id AND r.reverses_entry_id = e.id) "
        "ORDER BY e.seq LIMIT 1", {"e": entity_id})


async def opening_status(tx: Tx, p: Principal, entity_id: uuid.UUID | None) -> dict[str, Any]:
    entity = await common.require_entity(tx, p, entity_id)
    posted = await _live_opening_entry(tx, entity["id"])
    pending = await tx.fetch_val(
        "SELECT id FROM accounting_runs WHERE org_id = app.current_org() AND kind = 'opening_balance' "
        "AND entity_id = %(e)s AND status = 'pending'", {"e": entity["id"]})
    entries = int(await tx.fetch_val(
        "SELECT count(*) FROM journal_entries WHERE org_id = app.current_org() AND entity_id = %(e)s",
        {"e": entity["id"]}) or 0)
    first_year = await tx.fetch_val("SELECT min(start_date) FROM fiscal_years WHERE org_id = app.current_org()")
    default_date = first_year
    if entity["books_start_date"] is not None and first_year is not None and entity["books_start_date"] >= first_year:
        default_date = entity["books_start_date"]
    return {"entity_id": entity["id"], "entity_name": entity["name"], "entries_posted": entries,
            "opening_entry": posted, "pending_run_id": pending, "default_date": default_date,
            "offered": posted is None and pending is None and entries == 0,
            "needs_explicit_date": posted is None and pending is None and entries > 0}


async def submit_opening_balances(tx: Tx, p: Principal, body: OpeningBalancesIn) -> dict[str, Any]:
    entity = await common.require_entity(tx, p, body.entity_id)
    await tx.lock(f"opening_balance:{entity['id']}")
    status = await opening_status(tx, p, entity["id"])
    if status["opening_entry"] is not None:
        raise Conflict("This entity already has opening balances. Reverse that entry before posting new ones.",
                       code="opening_exists", details={"entry_id": str(status["opening_entry"]["id"])})
    debit = sum(line.debit_minor for line in body.lines)
    credit = sum(line.credit_minor for line in body.lines)
    if debit != credit:
        raise Invalid(f"Opening balances do not balance: debits {debit} ≠ credits {credit} (paise).",
                      code="opening_unbalanced",
                      details={"debit_minor": debit, "credit_minor": credit, "difference_minor": debit - credit})
    entry_date = body.entry_date
    if entry_date is None:
        if status["entries_posted"] > 0:
            raise Conflict("This entity already has postings. Give the date the opening balances apply to.",
                           code="opening_needs_date")
        entry_date = status["default_date"]
        if entry_date is None:
            raise Invalid("Create a fiscal year before entering opening balances.", code="no_fiscal_year")
    if entry_date > today_ist():
        raise Invalid("Opening balances cannot be dated in the future.", code="future_date")
    journal = JournalIn(entry_date=entry_date, entity_id=entity["id"], entry_type="opening",
                        source_type="opening_balance", lines=body.lines,
                        narration=body.narration or f"Opening balances · {entity['name']}")
    await ledger.resolve_accounts(tx, {line.account for line in journal.lines})
    return await runs.submit(
        tx, p, kind="opening_balance", entity_id=entity["id"], entry_date=entry_date,
        title=f"Opening balances · {entity['name']} · {entry_date.isoformat()}",
        dedupe_key=f"opening_balance:{entity['id']}", amount_minor=journal.total_minor,
        summary={"entity": entity["name"], "lines": len(journal.lines), "total_minor": journal.total_minor},
        payload={"journal": journal.model_dump(mode="json")})


@runs.poster("opening_balance")
async def _post_opening_balances(tx: Tx, run: dict[str, Any], request: dict[str, Any], actor: Principal | None) -> None:
    await tx.lock(f"opening_balance:{run['entity_id']}")
    if await _live_opening_entry(tx, run["entity_id"]) is not None:
        raise Conflict("This entity already has opening balances.", code="opening_exists")
    journal = {**run["payload"]["journal"], "source_id": str(run["id"]), "idempotency_key": f"opening_balance:{run['id']}"}
    await runs.post_journal(tx, run, request, journal,
                            allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
