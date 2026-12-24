"""Period close checklist, fiscal-year rollover and opening balances."""

from __future__ import annotations

from datetime import date, timedelta

import psycopg
import pytest

from tests.accounting.support import (
    TODAY,
    add_entity,
    approve,
    audit_actions,
    balance,
    month_start,
    stale_mfa,
    with_history,
)
from tests.helpers import cr, dr

# --- period close ----------------------------------------------------------------------


def _period_of(years: dict, on: date) -> dict:
    for year in (years["previous"], years["current"]):
        for period in year["periods"]:
            if period["start_date"] <= on.isoformat() <= period["end_date"]:
                return period
    raise AssertionError(f"no period for {on}")


def _items(checklist: dict) -> dict[str, dict]:
    return {i["key"]: i for i in checklist["items"]}


async def test_period_checklist_blocks_on_suspense_and_passes_with_evidence(world):
    founder = await world.founder()
    years = await with_history(founder)
    last_month = month_start(TODAY, -1)
    period = _period_of(years, last_month)
    await founder.journal([dr("bank_primary", 5000), cr("owner_capital", 5000)], on=last_month)
    await founder.journal([dr("suspense", 750), cr("bank_primary", 750)], on=last_month, narration="Unknown debit")

    checklist = await founder.ok("get", f"/close/periods/{period['id']}/checklist")
    items = _items(checklist)
    assert checklist["ready"] is False and checklist["blockers_failed"] == ["suspense_zero"]
    assert items["suspense_zero"]["evidence"]["balance_minor"] == 75_000 and items["suspense_zero"]["hint"]
    assert items["trial_balance_balanced"]["passed"] and items["trial_balance_balanced"]["evidence"]["difference_minor"] == 0
    assert items["ledger_chain_verifies"]["evidence"]["database"]["checked"] == 2
    assert items["ledger_chain_verifies"]["evidence"]["independent"]["ok"] is True
    assert {i["key"] for i in checklist["items"] if i["severity"] == "blocker"} == {
        "period_started", "trial_balance_balanced", "balance_sheet_balanced", "suspense_zero", "no_pending_proposals",
        "ledger_chain_verifies"}

    refused = await founder.post(f"/close/periods/{period['id']}/close", {"status": "locked"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "close_blocked"
    assert refused.json()["error"]["details"]["blockers_failed"] == ["suspense_zero"]

    await founder.journal([dr("bank_charges", 750), cr("suspense", 750)], on=last_month, narration="It was a bank fee")
    # Earlier months are still open: a warning to acknowledge, not a reason to refuse.
    warned = await founder.post(f"/close/periods/{period['id']}/close", {"status": "locked"})
    assert warned.status_code == 409 and warned.json()["error"]["details"]["warnings_failed"] == ["earlier_periods_closed"]
    closed = await founder.ok("post", f"/close/periods/{period['id']}/close",
                              {"status": "locked", "note": "Month-end", "acknowledge_warnings": True})
    assert closed["period"]["status"] == "locked" and closed["checklist"]["ready"] is True
    late = await founder.post("/ledger/journals", {"entry_date": last_month.isoformat(), "narration": "late",
                                                   "lines": [dr("rent_expense", 1), cr("bank_primary", 1)]})
    assert late.status_code == 409 and late.json()["error"]["code"] == "period_locked"
    packs = await founder.ok("get", f"/close/packs?period_id={period['id']}")
    assert packs["total"] == 1 and packs["items"][0]["outcome"] == "locked" and packs["items"][0]["checklist"]["ready"] is True
    assert (await founder.post(f"/close/periods/{period['id']}/close", {"status": "locked"})).status_code == 409
    assert "accounting.period_closed" in audit_actions(world, founder)
    # The pack is evidence: nobody rewrites it afterwards, not even through raw SQL as the app.
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("UPDATE close_checklists SET ready = false")
    assert exc.value.sqlstate in ("42501", "KX010")


async def test_warnings_must_be_acknowledged_and_pending_proposals_block(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    years = await with_history(founder)
    current = _period_of(years, TODAY)
    pending = await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])     # waits for the CFO

    checklist = await founder.ok("get", f"/close/periods/{current['id']}/checklist")
    items = _items(checklist)
    assert items["no_pending_proposals"]["passed"] is False and items["no_pending_proposals"]["evidence"]["count"] == 1
    assert items["no_pending_proposals"]["evidence"]["journal_proposals"][0]["id"] == pending["id"]
    assert (await founder.post(f"/close/periods/{current['id']}/close", {"status": "soft_closed"})).status_code == 409

    await approve(cfo, pending["approval_request_id"])
    checklist = await founder.ok("get", f"/close/periods/{current['id']}/checklist")
    assert checklist["ready"] is True
    # The month is not over and the bank is overdrawn in the books: warnings, not blockers.
    assert set(checklist["warnings_failed"]) >= {"period_ended", "cash_not_negative"}
    unconfirmed = await founder.post(f"/close/periods/{current['id']}/close", {"status": "soft_closed"})
    assert unconfirmed.status_code == 409 and unconfirmed.json()["error"]["code"] == "close_warnings"
    done = await founder.ok("post", f"/close/periods/{current['id']}/close",
                            {"status": "soft_closed", "acknowledge_warnings": True})
    assert done["period"]["status"] == "soft_closed"
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    assert (await accountant.post(f"/close/periods/{current['id']}/close", {"status": "locked"})).status_code == 403
    assert (await accountant.get(f"/close/periods/{current['id']}/checklist")).status_code == 200


# --- fiscal-year rollover --------------------------------------------------------------


async def _a_year_of_trading(founder, years) -> dict:
    """Books for the previous fiscal year: ₹5,00,000 revenue, ₹3,20,000 expenses, plus a little this year."""
    prev = years["previous"]
    start = date.fromisoformat(prev["start_date"])
    mid, late = start + timedelta(days=75), start + timedelta(days=280)
    await founder.journal([dr("bank_primary", 1_000_000), cr("owner_capital", 1_000_000)], on=start, narration="Capital")
    await founder.journal([dr("bank_primary", 300_000), cr("revenue_services", 300_000)], on=mid)
    await founder.journal([dr("accounts_receivable", 200_000), cr("revenue_subscriptions", 200_000)], on=late)
    await founder.journal([dr("salaries_expense", 250_000), cr("bank_primary", 250_000)], on=mid)
    await founder.journal([dr("cloud_expense", 70_000), cr("accounts_payable", 70_000)], on=late)
    await founder.journal([dr("rent_expense", 10_000), cr("bank_primary", 10_000)], on=TODAY, narration="New year rent")
    return prev


async def test_fiscal_year_rollover_moves_profit_to_retained_earnings_and_locks_the_year(world):
    founder = await world.founder()
    years = await with_history(founder)
    prev = await _a_year_of_trading(founder, years)
    fy, start, end = prev["id"], prev["start_date"], prev["end_date"]
    new_year = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
    pnl_before = await founder.ok("get", f"/reports/profit-loss?date_from={start}&date_to={end}")
    assert pnl_before["summary"]["net_profit_minor"] == 18_000_000

    checklist = await founder.ok("get", f"/close/fiscal-years/{fy}/checklist")
    assert checklist["ready"] is True and checklist["net_profit_minor"] == 18_000_000
    closing = checklist["closing_entries"][0]
    assert closing["income_minor"] == 50_000_000 and closing["expense_minor"] == 32_000_000
    assert closing["net_profit_minor"] == closing["year_profit_and_loss_minor"] == 18_000_000
    assert {(line["account"], line["debit_minor"], line["credit_minor"]) for line in closing["journal"]["lines"]} >= {
        (a["account_id"], a["amount_minor"] if a["type"] == "income" else 0, a["amount_minor"] if a["type"] == "expense" else 0)
        for a in closing["accounts"]}

    # Irreversible => a fresh authenticator check, even for the owner.
    stale_mfa(world, founder)
    no_totp = await founder.post(f"/close/fiscal-years/{fy}/close", {})
    assert no_totp.status_code == 403 and no_totp.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    result = await founder.ok("post", f"/close/fiscal-years/{fy}/close", {}, status=201)
    assert result["run"]["status"] == "posted" and result["fiscal_year"]["status"] == "closed"
    assert result["fiscal_year"]["closing_entry_id"] == result["run"]["entries"][0]["entry_id"]

    entry = await founder.ok("get", f"/ledger/journals/{result['run']['entries'][0]['entry_id']}")
    assert entry["entry_type"] == "closing" and entry["entry_date"] == end and entry["source_type"] == "fy_close"
    retained = next(line for line in entry["lines"] if line["account_code"] == "3100")
    assert retained["credit_minor"] == 18_000_000                      # exactly the year's net profit

    # 1. The closed year's P&L reads exactly as before (statements ignore closing entries).
    pnl_after = await founder.ok("get", f"/reports/profit-loss?date_from={start}&date_to={end}")
    assert pnl_after["summary"] == pnl_before["summary"] and pnl_after["sections"] == pnl_before["sections"]
    # 2. Temporary accounts carry nothing into the new year.
    tb = await founder.ok("get", f"/reports/trial-balance?as_of={end}")
    temporary = [r for r in tb["rows"] if r["type"] in ("income", "expense")]
    assert temporary and all(r["debit_minor"] == 0 and r["credit_minor"] == 0 for r in temporary)
    assert tb["checks"]["balanced"]
    # 3. Retained earnings moved by exactly the profit; the balance sheet balances on both sides of the year-end.
    assert await balance(founder, "retained_earnings", date.fromisoformat(end)) == -18_000_000
    for as_of in (end, new_year, TODAY.isoformat()):
        sheet = await founder.ok("get", f"/reports/balance-sheet?as_of={as_of}")
        assert sheet["checks"]["balanced"] and sheet["checks"]["difference_minor"] == 0
    year_end_sheet = await founder.ok("get", f"/reports/balance-sheet?as_of={end}")
    equity = {line["name"]: line["amount_minor"] for line in year_end_sheet["groups"]["equity"]}
    assert equity["Retained Earnings"] == 18_000_000 and "Current period earnings" not in equity
    # 4. The new year starts clean: only this year's rent.
    this_year = await founder.ok("get", f"/reports/profit-loss?date_from={new_year}&date_to={TODAY.isoformat()}")
    assert this_year["summary"]["net_profit_minor"] == -1_000_000
    today_sheet = await founder.ok("get", f"/reports/balance-sheet?as_of={TODAY.isoformat()}")
    assert {line["name"]: line["amount_minor"] for line in today_sheet["groups"]["equity"]}["Current period earnings"] == -1_000_000

    # 5. Every period of the year is locked, and stays locked.
    periods = next(y for y in (await founder.ok("get", "/ledger/periods"))["items"] if y["id"] == fy)
    assert periods["status"] == "closed" and all(p["status"] == "locked" for p in periods["periods"])
    late = await founder.post("/ledger/journals", {"entry_date": end, "narration": "one more thing",
                                                   "lines": [dr("rent_expense", 1), cr("bank_primary", 1)]})
    assert late.status_code == 409 and late.json()["error"]["code"] == "period_locked"
    await founder.step_up()
    reopen = await founder.post(f"/ledger/periods/{periods['periods'][0]['id']}/reopen",
                                {"reason": "Please let me change last year"})
    assert reopen.status_code == 409 and reopen.json()["error"]["code"] == "invalid_period_transition"
    assert all(p["status"] == "locked" for p in next(
        y for y in (await founder.ok("get", "/ledger/periods"))["items"] if y["id"] == fy)["periods"])
    # ...even for someone holding the database app role.
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("SELECT app.set_period_status(%(p)s, 'open', 'reopen the closed year please', NULL)",
                             {"p": periods["periods"][0]["id"]})
    assert exc.value.sqlstate == "KX033"

    # 6. A second close attempt fails.
    again = await founder.post(f"/close/fiscal-years/{fy}/close", {})
    assert again.status_code == 409 and again.json()["error"]["code"] == "fiscal_year_closed"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND entry_type = 'closing'", (founder.org_id,))[0][0] == 1
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True
    actions = audit_actions(world, founder)
    assert actions[-3:] == ["accounting.fy_close_submitted", "accounting.fiscal_year_closed", "accounting.fy_close_posted"]
    packs = await founder.ok("get", f"/close/packs?fiscal_year_id={fy}")
    assert sorted(p["outcome"] for p in packs["items"]) == ["closed", "submitted"]


async def test_loss_year_and_second_entity_each_close_into_their_own_retained_earnings(world):
    founder = await world.founder()
    years = await with_history(founder)
    prev = years["previous"]
    other = add_entity(world, founder, "Acme Retail Pvt Ltd")
    start = date.fromisoformat(prev["start_date"])
    await founder.journal([dr("bank_primary", 1000), cr("revenue_services", 1000)], on=start)
    await founder.journal([dr("rent_expense", 4000), cr("bank_primary", 4000)], on=start)                     # loss of 3,000
    await founder.journal([dr("bank_primary", 9000), cr("revenue_services", 9000)], on=start, entity_id=str(other))  # profit 9,000
    await founder.step_up()
    result = await founder.ok("post", f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True}, status=201)
    assert len(result["run"]["entries"]) == 2 and result["checklist"]["net_profit_minor"] == 600_000
    end = date.fromisoformat(prev["end_date"])
    default = world.sql("SELECT id FROM entities WHERE org_id = %s AND is_default", (founder.org_id,))[0][0]
    assert await balance(founder, "retained_earnings", end, entity_id=default) == 300_000        # debit: a loss
    assert await balance(founder, "retained_earnings", end, entity_id=other) == -900_000         # credit: a profit
    for entity in (default, other):
        sheet = await founder.ok("get", f"/reports/balance-sheet?as_of={end.isoformat()}&entity_id={entity}")
        assert sheet["checks"]["balanced"]


async def test_year_close_preconditions(world):
    founder = await world.founder()
    years = await with_history(founder)
    await founder.step_up()
    # The current year has not ended.
    early = await founder.post(f"/close/fiscal-years/{years['current']['id']}/close", {"acknowledge_warnings": True})
    assert early.status_code == 409 and "year_ended" in early.json()["error"]["details"]["blockers_failed"]
    # A locked final period cannot take the closing entry: the checklist says so instead of failing halfway.
    prev = years["previous"]
    await founder.journal([dr("bank_primary", 100), cr("revenue_services", 100)], on=date.fromisoformat(prev["start_date"]))
    final = prev["periods"][-1]
    await founder.ok("post", f"/ledger/periods/{final['id']}/status", {"status": "locked"})
    blocked = await founder.post(f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True})
    assert blocked.status_code == 409 and blocked.json()["error"]["details"]["blockers_failed"] == ["final_period_postable"]
    assert world.sql("SELECT status FROM fiscal_years WHERE id = %s", (prev["id"],))[0][0] == "open"
    assert (await founder.get(f"/close/fiscal-years/{founder.org_id}/checklist")).status_code == 404


@pytest.mark.security
async def test_team_year_close_needs_a_second_person_with_fresh_totp_and_unchanged_books(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    years = await with_history(founder)
    prev = years["previous"]
    start = date.fromisoformat(prev["start_date"])
    for lines in ([dr("bank_primary", 9000), cr("revenue_services", 9000)], [dr("rent_expense", 2000), cr("bank_primary", 2000)]):
        proposal = await founder.journal(lines, on=start)
        await approve(cfo, proposal["approval_request_id"])

    await founder.step_up()
    submitted = await founder.ok("post", f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True}, status=201)
    run = submitted["run"]
    assert run["status"] == "pending" and submitted["fiscal_year"]["status"] == "open" and run["entries"] == []
    request_id = run["approval_request_id"]
    own = await founder.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] in ("sod_violation", "not_an_approver")
    twice = await founder.post(f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True})
    assert twice.status_code == 409 and twice.json()["error"]["code"] == "run_pending"

    # The approver's authenticator check has gone stale: the close itself demands a fresh one.
    stale_mfa(world, cfo)
    no_totp = await cfo.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert no_totp.status_code == 403 and no_totp.json()["error"]["code"] == "step_up_required"
    assert world.sql("SELECT status FROM fiscal_years WHERE id = %s", (prev["id"],))[0][0] == "open"

    # Someone posts into the year after the close was prepared: the prepared entry is now wrong and must not post.
    await cfo.step_up()
    extra = await cfo.journal([dr("travel_expense", 500), cr("bank_primary", 500)], on=start)
    await approve(founder, extra["approval_request_id"])
    stale = await cfo.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "books_changed"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND entry_type = 'closing'", (founder.org_id,))[0][0] == 0
    await founder.ok("post", f"/approvals/{request_id}/cancel")

    await founder.step_up()
    fresh = (await founder.ok("post", f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True}, status=201))["run"]
    await cfo.step_up()
    await approve(cfo, fresh["approval_request_id"])
    assert world.sql("SELECT status FROM fiscal_years WHERE id = %s", (prev["id"],))[0][0] == "closed"
    assert await balance(founder, "retained_earnings", date.fromisoformat(prev["end_date"])) == -650_000
    closing = world.sql("SELECT approval_request_id, created_by FROM journal_entries WHERE org_id = %s AND entry_type = 'closing'",
                        (founder.org_id,))[0]
    assert str(closing[0]) == fresh["approval_request_id"] and closing[1] == cfo.user_id


# --- opening balances ------------------------------------------------------------------


async def test_opening_balances_must_balance_and_are_offered_once(world):
    founder = await world.founder()
    status = await founder.ok("get", "/accounting/opening-balances")
    fy_start = (await founder.ok("get", "/ledger/periods"))["items"][0]["start_date"]
    assert status["offered"] is True and status["default_date"] == fy_start and status["entries_posted"] == 0

    lines = [dr("bank_primary", 250_000), dr("accounts_receivable", 80_000), dr("fixed_assets", 120_000),
             cr("accounts_payable", 50_000), cr("owner_capital", 300_000)]
    lopsided = await founder.post("/accounting/opening-balances", {"lines": lines})
    assert lopsided.status_code == 422 and lopsided.json()["error"]["code"] == "opening_unbalanced"
    assert lopsided.json()["error"]["details"] == {"debit_minor": 45_000_000, "credit_minor": 35_000_000,
                                                   "difference_minor": 10_000_000}
    lines.append(cr("retained_earnings", 100_000))
    run = await founder.ok("post", "/accounting/opening-balances", {"lines": lines}, status=201)
    assert run["status"] == "posted" and run["entry_date"] == fy_start
    entry = await founder.ok("get", f"/ledger/journals/{run['entries'][0]['entry_id']}")
    assert entry["entry_type"] == "opening" and entry["total_minor"] == 45_000_000 and entry["entry_date"] == fy_start
    sheet = await founder.ok("get", f"/reports/balance-sheet?as_of={fy_start}")
    assert sheet["checks"]["balanced"] and sheet["total_assets_minor"] == 45_000_000

    status = await founder.ok("get", "/accounting/opening-balances")
    assert status["offered"] is False and status["opening_entry"]["id"] == entry["id"]
    second = await founder.post("/accounting/opening-balances", {"lines": lines})
    assert second.status_code == 409 and second.json()["error"]["code"] == "opening_exists"
    # Reversing the opening entry is the audited way to redo it.
    await founder.ok("post", f"/ledger/journals/{entry['id']}/reverse", {"on": fy_start, "reason": "Wrong trial balance imported"})
    redo = await founder.ok("post", "/accounting/opening-balances", {"lines": lines, "entry_date": fy_start}, status=201)
    assert redo["status"] == "posted"
    assert audit_actions(world, founder, "accounting.opening") == ["accounting.opening_balance_submitted",
                                                                   "accounting.opening_balance_posted"] * 2


async def test_opening_balances_after_other_postings_need_an_explicit_date(world):
    founder = await world.founder()
    await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    status = await founder.ok("get", "/accounting/opening-balances")
    assert status["offered"] is False and status["needs_explicit_date"] is True
    lines = [dr("bank_primary", 5000), cr("owner_capital", 5000)]
    undated = await founder.post("/accounting/opening-balances", {"lines": lines})
    assert undated.status_code == 409 and undated.json()["error"]["code"] == "opening_needs_date"
    future = await founder.post("/accounting/opening-balances", {"lines": lines, "entry_date": (TODAY + timedelta(days=3)).isoformat()})
    assert future.status_code == 422 and future.json()["error"]["code"] == "future_date"
    dated = await founder.ok("post", "/accounting/opening-balances", {"lines": lines, "entry_date": TODAY.isoformat()}, status=201)
    assert dated["status"] == "posted" and dated["entry_date"] == TODAY.isoformat()
    unknown = await founder.post("/accounting/opening-balances", {"entity_id": str(founder.org_id), "lines": lines})
    assert unknown.status_code == 404


@pytest.mark.security
async def test_team_opening_balances_wait_for_approval(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    lines = [dr("bank_primary", 5000), cr("owner_capital", 5000)]
    run = await founder.ok("post", "/accounting/opening-balances", {"lines": lines}, status=201)
    assert run["status"] == "pending"
    assert (await founder.ok("get", "/accounting/opening-balances"))["pending_run_id"] == run["id"]
    duplicate = await founder.post("/accounting/opening-balances", {"lines": lines})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "run_pending"
    detail = await cfo.ok("get", f"/approvals/{run['approval_request_id']}")
    await cfo.ok("post", f"/approvals/{run['approval_request_id']}/decide",
                 {"decision": "reject", "version": detail["version"], "comment": "Attach the signed trial balance"})
    assert (await founder.ok("get", f"/accounting/runs/{run['id']}"))["status"] == "rejected"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    retry = await founder.ok("post", "/accounting/opening-balances", {"lines": lines}, status=201)
    await approve(cfo, retry["approval_request_id"])
    assert (await founder.ok("get", f"/accounting/runs/{retry['id']}"))["status"] == "posted"


async def test_concurrent_year_close_requests_close_the_year_once(world):
    import asyncio

    founder = await world.founder()
    years = await with_history(founder)
    prev = await _a_year_of_trading(founder, years)
    await founder.step_up()
    responses = await asyncio.gather(*[
        founder.post(f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True}) for _ in range(4)])
    codes = sorted(r.status_code for r in responses)
    assert codes == [201, 409, 409, 409], [r.text[:200] for r in responses]
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND entry_type = 'closing'", (founder.org_id,))[0][0] == 1
    assert await balance(founder, "retained_earnings", date.fromisoformat(prev["end_date"])) == -18_000_000


async def test_a_year_without_profit_or_loss_closes_with_no_entry(world):
    founder = await world.founder()
    years = await with_history(founder)
    prev = years["previous"]
    await founder.journal([dr("bank_primary", 5000), cr("owner_capital", 5000)], on=date.fromisoformat(prev["start_date"]))
    await founder.step_up()
    result = await founder.ok("post", f"/close/fiscal-years/{prev['id']}/close", {"acknowledge_warnings": True}, status=201)
    assert result["run"]["status"] == "posted" and result["run"]["entries"] == [] and result["checklist"]["closing_entries"] == []
    assert result["fiscal_year"]["status"] == "closed" and result["fiscal_year"]["closing_entry_id"] is None
    assert world.sql("SELECT count(*) FROM fiscal_periods WHERE fiscal_year_id = %s AND status <> 'locked'", (prev["id"],))[0][0] == 0


@pytest.mark.security
async def test_entity_scoped_members_cannot_run_or_read_workspace_wide_closes(world):
    founder = await world.founder()
    years = await with_history(founder)
    sub = add_entity(world, founder, "Acme Retail Pvt Ltd")
    scoped = await world.member(founder, "finance_manager", "Sub Controller")
    world.sql("UPDATE memberships SET entity_scope = %s WHERE user_id = %s", ([sub], scoped.user_id))
    await scoped.refresh_session()
    period, fy = years["previous"]["periods"][0]["id"], years["previous"]["id"]
    await scoped.step_up()
    for method, path, body in (("get", f"/close/periods/{period}/checklist", None), ("get", f"/close/fiscal-years/{fy}/checklist", None),
                               ("get", "/close/packs", None), ("post", f"/close/periods/{period}/close", {"status": "locked"}),
                               ("post", f"/close/fiscal-years/{fy}/close", {})):
        r = await (scoped.get(path) if method == "get" else scoped.post(path, body))
        assert r.status_code == 403 and r.json()["error"]["code"] == "entity_out_of_scope", path
    # Their own entity's opening balances are theirs to prepare; the other entity's are not.
    own = await scoped.ok("post", "/accounting/opening-balances", {
        "entity_id": str(sub), "lines": [dr("bank_primary", 10), cr("owner_capital", 10)]}, status=201)
    assert own["entity_id"] == str(sub)
    other = await scoped.post("/accounting/opening-balances", {"lines": [dr("bank_primary", 10), cr("owner_capital", 10)]})
    assert other.status_code == 403
    assert [r["id"] for r in (await scoped.ok("get", "/accounting/runs"))["items"]] == [own["id"]]


async def test_runs_dated_outside_the_calendar_or_in_a_locked_period_fail_at_submission(world):
    founder = await world.founder()
    lines = [dr("bank_primary", 10), cr("owner_capital", 10)]
    ancient = await founder.post("/accounting/opening-balances", {"lines": lines, "entry_date": "2019-04-01"})
    assert ancient.status_code == 422 and ancient.json()["error"]["code"] == "no_fiscal_period"
    period = next(p for p in (await founder.ok("get", "/ledger/periods"))["items"][0]["periods"]
                  if p["start_date"] <= TODAY.isoformat() <= p["end_date"])
    await founder.ok("post", f"/ledger/periods/{period['id']}/status", {"status": "locked"})
    locked = await founder.post("/accounting/opening-balances", {"lines": lines, "entry_date": TODAY.isoformat()})
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "period_locked"
    assert world.sql("SELECT count(*) FROM accounting_runs WHERE org_id = %s", (founder.org_id,))[0][0] == 0
