"""The ledger's non-negotiables, attacked from the API and from raw SQL."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date, timedelta

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from koshai.core.money import allocate, format_inr, split_equal, to_minor
from tests.helpers import cr, dr

TODAY = date.today()


# --- money -----------------------------------------------------------------------------


def test_hundred_rupees_across_three_accounts_balances_to_the_paisa():
    parts = split_equal(to_minor("100.00"), 3)
    assert parts == [3334, 3333, 3333] and sum(parts) == 10000


@given(total=st.integers(min_value=-10**12, max_value=10**12),
       weights=st.lists(st.integers(min_value=0, max_value=10**6), min_size=1, max_size=40).filter(lambda w: sum(w) > 0))
def test_allocation_never_loses_or_invents_a_paisa(total, weights):
    parts = allocate(total, weights)
    assert sum(parts) == total and len(parts) == len(weights)
    assert all((p >= 0) == (total >= 0) or p == 0 for p in parts)


def test_money_parsing_refuses_floats_and_sub_paisa():
    assert to_minor("1,23,456.78") == 12345678
    assert format_inr(12345678) == "₹1,23,456.78" and format_inr(-150000000) == "-₹15,00,000.00"
    with pytest.raises(TypeError):
        to_minor(10.1)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        to_minor("10.001")


# --- posting ---------------------------------------------------------------------------


async def test_solo_founder_journal_posts_immediately_and_is_marked_self_approved(world):
    founder = await world.founder()
    proposal = await founder.journal([dr("cloud_expense", 1000), cr("bank_primary", 1000)], narration="AWS")
    assert proposal["status"] == "posted" and proposal["resolution"] == "solo_self_approved"
    entry = await founder.ok("get", f"/ledger/journals/{proposal['posted_entry_id']}")
    assert entry["seq"] == 1 and entry["total_minor"] == 100000 and len(entry["entry_hash_hex"]) == 64
    assert [line["account_code"] for line in entry["lines"]] == ["6120", "1010"]


async def test_unbalanced_entry_is_rejected_by_api_and_by_database(world):
    founder = await world.founder()
    r = await founder.post("/ledger/journals", {"entry_date": TODAY.isoformat(), "narration": "bad",
                                                "lines": [dr("cloud_expense", 1000), cr("bank_primary", 999)]})
    assert r.status_code == 422
    # Bypass the API entirely: call the kernel as the app role with an unbalanced payload.
    accounts = {a["system_key"]: a["id"] for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": psycopg.types.json.Jsonb({
                "entity_id": str(entity), "entry_date": TODAY.isoformat(), "narration": "raw",
                "lines": [{"account_id": accounts["cloud_expense"], "debit_minor": 100},
                          {"account_id": accounts["bank_primary"], "credit_minor": 99}]})})
    assert exc.value.sqlstate == "KX011"


async def test_app_role_cannot_write_ledger_tables_directly(world):
    founder = await world.founder()
    await founder.journal([dr("rent_expense", 500), cr("bank_primary", 500)])
    for statement in (
        "UPDATE ledger_lines SET debit_minor = 1 WHERE debit_minor > 0",
        "DELETE FROM journal_entries",
        "INSERT INTO journal_entries (org_id, seq, entity_id, entry_date, period_id, narration, total_minor, prev_hash) "
        "SELECT org_id, 99, entity_id, entry_date, period_id, 'forged', 1, prev_hash FROM journal_entries LIMIT 1",
        "UPDATE chain_heads SET seq = 0",
        "UPDATE audit_log SET action = 'nothing.happened'",
        "DELETE FROM audit_log",
    ):
        async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement)
        assert exc.value.sqlstate in ("42501", "KX010"), statement


async def test_even_the_table_owner_cannot_edit_posted_rows(world, admin_conn):
    founder = await world.founder()
    await founder.journal([dr("rent_expense", 500), cr("bank_primary", 500)])
    for statement in ("UPDATE ledger_lines SET debit_minor = 1 WHERE org_id = %s AND debit_minor > 0",
                      "DELETE FROM journal_entries WHERE org_id = %s",
                      "UPDATE journal_entries SET narration = 'edited' WHERE org_id = %s"):
        with pytest.raises(psycopg.Error) as exc:
            admin_conn.execute(statement, (founder.org_id,))
        assert exc.value.sqlstate == "KX010"
    with pytest.raises(psycopg.Error):
        admin_conn.execute("TRUNCATE ledger_lines, journal_entries CASCADE")


async def test_tampering_with_triggers_disabled_is_caught_by_the_hash_chain(world, admin_conn):
    founder = await world.founder()
    for amount in (100, 200, 300):
        await founder.journal([dr("office_expense", amount), cr("bank_primary", amount)])
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True

    # A rogue DBA disables the guards and quietly rewrites entry #2.
    admin_conn.execute("ALTER TABLE ledger_lines DISABLE TRIGGER USER")
    try:
        admin_conn.execute(
            "UPDATE ledger_lines SET debit_minor = debit_minor + 5000, credit_minor = credit_minor + CASE WHEN credit_minor > 0 THEN 5000 ELSE 0 END "
            "WHERE org_id = %s AND entry_id = (SELECT id FROM journal_entries WHERE org_id = %s AND seq = 2) AND debit_minor > 0",
            (founder.org_id, founder.org_id))
    finally:
        admin_conn.execute("ALTER TABLE ledger_lines ENABLE TRIGGER USER")

    report = await founder.ok("get", "/ledger/verify")
    assert report["ok"] is False
    assert report["ledger"]["database"]["first_bad_seq"] == 2
    assert report["ledger"]["independent"]["first_bad_seq"] == 2
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'chain_mismatch'",
                     (founder.org_id,))[0][0] == 1


async def test_deleting_the_last_entry_is_caught_by_the_chain_head(world, admin_conn):
    founder = await world.founder()
    for amount in (100, 200):
        await founder.journal([dr("office_expense", amount), cr("bank_primary", amount)])
    for table in ("ledger_lines", "journal_entries"):
        admin_conn.execute(f"ALTER TABLE {table} DISABLE TRIGGER USER")
    try:
        admin_conn.execute("DELETE FROM ledger_lines WHERE org_id = %s AND entry_id = "
                           "(SELECT id FROM journal_entries WHERE org_id = %s AND seq = 2)", (founder.org_id, founder.org_id))
        admin_conn.execute("UPDATE journal_proposals SET posted_entry_id = NULL WHERE org_id = %s", (founder.org_id,))
        admin_conn.execute("DELETE FROM journal_entries WHERE org_id = %s AND seq = 2", (founder.org_id,))
    finally:
        for table in ("ledger_lines", "journal_entries"):
            admin_conn.execute(f"ALTER TABLE {table} ENABLE TRIGGER USER")
    report = await founder.ok("get", "/ledger/verify")
    assert report["ok"] is False and report["ledger"]["independent"]["reason"].startswith("entries are missing")


# --- reversals -------------------------------------------------------------------------


async def test_reversal_mirrors_the_entry_and_can_happen_only_once(world):
    founder = await world.founder()
    posted = await founder.journal([dr("travel_expense", 750), cr("bank_primary", 750)])
    entry_id = posted["posted_entry_id"]
    reversal = await founder.ok("post", f"/ledger/journals/{entry_id}/reverse",
                                {"on": TODAY.isoformat(), "reason": "duplicate booking"})
    rev = await founder.ok("get", f"/ledger/journals/{reversal['posted_entry_id']}")
    assert rev["entry_type"] == "reversal" and rev["reverses_entry_id"] == entry_id
    assert [(line["debit_minor"], line["credit_minor"]) for line in rev["lines"]] == [(0, 75000), (75000, 0)]

    again = await founder.post(f"/ledger/journals/{entry_id}/reverse", {"on": TODAY.isoformat(), "reason": "again please"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_reversed"
    of_reversal = await founder.post(f"/ledger/journals/{reversal['posted_entry_id']}/reverse",
                                     {"on": TODAY.isoformat(), "reason": "undo the undo"})
    assert of_reversal.status_code == 409 and of_reversal.json()["error"]["code"] == "already_reversed"
    tb = await founder.ok("get", f"/reports/trial-balance?as_of={TODAY.isoformat()}")
    assert tb["total_debit_minor"] == 0 and tb["checks"]["balanced"]


# --- periods ---------------------------------------------------------------------------


async def test_backdated_posting_into_a_locked_period_fails_until_an_audited_reopen(world):
    founder = await world.founder()
    periods = (await founder.ok("get", "/ledger/periods"))["items"][0]["periods"]
    current = next(p for p in periods if p["start_date"] <= TODAY.isoformat() <= p["end_date"])
    await founder.ok("post", f"/ledger/periods/{current['id']}/status", {"status": "locked"})

    blocked = await founder.post("/ledger/journals", {"entry_date": TODAY.isoformat(), "narration": "late bill",
                                                      "lines": [dr("rent_expense", 10), cr("bank_primary", 10)]})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "period_locked"

    direct = await founder.post(f"/ledger/periods/{current['id']}/status", {"status": "open"})
    assert direct.status_code == 409, "a locked period cannot simply be flipped back"

    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (founder.user_id,))
    no_step_up = await founder.post(f"/ledger/periods/{current['id']}/reopen", {"reason": "Auditor adjustment AJE-7 for FY close"})
    assert no_step_up.status_code == 403 and no_step_up.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    await founder.ok("post", f"/ledger/periods/{current['id']}/reopen", {"reason": "Auditor adjustment AJE-7 for FY close"})
    await founder.journal([dr("rent_expense", 10), cr("bank_primary", 10)], narration="late bill")
    trail = world.sql("SELECT from_status, to_status, reason FROM period_events WHERE org_id = %s ORDER BY id", (founder.org_id,))
    assert [(a, b) for a, b, _ in trail] == [("open", "locked"), ("locked", "open")] and "AJE-7" in trail[1][2]


async def test_entries_before_the_first_fiscal_year_are_refused_not_silently_opened(world):
    founder = await world.founder()
    r = await founder.post("/ledger/journals", {"entry_date": (TODAY - timedelta(days=800)).isoformat(),
                                                "narration": "ancient", "lines": [dr("rent_expense", 10), cr("bank_primary", 10)]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "no_fiscal_period"


# --- concurrency & idempotency ---------------------------------------------------------


async def test_retried_request_with_same_idempotency_key_posts_once(world):
    founder = await world.founder()
    accounts = {a["system_key"]: a["id"] for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    payload = psycopg.types.json.Jsonb({
        "entity_id": str(entity), "entry_date": TODAY.isoformat(), "narration": "webhook payment",
        "idempotency_key": "razorpay:pay_test_0001",
        "lines": [{"account_id": accounts["bank_primary"], "debit_minor": 5000},
                  {"account_id": accounts["revenue_services"], "credit_minor": 5000}]})

    async def attempt() -> uuid.UUID:
        async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
            return await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": payload})

    ids = await asyncio.gather(*[attempt() for _ in range(12)])
    assert len(set(ids)) == 1
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 1


async def test_concurrent_postings_keep_a_gapless_verifiable_chain(world):
    founder = await world.founder()
    accounts = {a["system_key"]: a["id"] for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]

    async def one(i: int) -> None:
        async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
            await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": psycopg.types.json.Jsonb({
                "entity_id": str(entity), "entry_date": TODAY.isoformat(), "narration": f"parallel {i}",
                "lines": [{"account_id": accounts["office_expense"], "debit_minor": 100 + i},
                          {"account_id": accounts["bank_primary"], "credit_minor": 100 + i}]})})

    await asyncio.gather(*[one(i) for i in range(40)])
    seqs = [r[0] for r in world.sql("SELECT seq FROM journal_entries WHERE org_id = %s ORDER BY seq", (founder.org_id,))]
    assert seqs == list(range(1, 41))
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True


# --- statements ------------------------------------------------------------------------


@pytest.mark.slow
@settings(max_examples=15, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(data=st.data())
async def test_random_split_vouchers_always_tie_out(world, data):
    founder = await world.founder()
    expense = ["cloud_expense", "rent_expense", "travel_expense", "software_expense", "marketing_expense"]
    for i in range(data.draw(st.integers(min_value=3, max_value=12))):
        total = data.draw(st.integers(min_value=1, max_value=50_000_000))
        weights = data.draw(st.lists(st.integers(min_value=1, max_value=1000), min_size=1, max_size=5))
        parts = [p for p in allocate(total, weights) if p > 0]
        lines = [{"account": expense[j % len(expense)], "debit_minor": part} for j, part in enumerate(parts)]
        lines.append({"account": "bank_primary", "credit_minor": sum(parts)})
        await founder.ok("post", "/ledger/journals", {"entry_date": TODAY.isoformat(), "narration": f"split {i}", "lines": lines})
    tb = await founder.ok("get", f"/reports/trial-balance?as_of={TODAY.isoformat()}")
    bs = await founder.ok("get", f"/reports/balance-sheet?as_of={TODAY.isoformat()}")
    assert tb["checks"]["balanced"] and tb["total_debit_minor"] == tb["total_credit_minor"] > 0
    assert bs["checks"]["balanced"] and bs["checks"]["difference_minor"] == 0
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True


async def test_statements_tie_out_for_a_small_business_month(world):
    founder = await world.founder()
    d = TODAY.isoformat()
    await founder.journal([dr("bank_primary", 500000), cr("owner_capital", 500000)], narration="Founder capital")
    await founder.journal([dr("accounts_receivable", 118000), cr("revenue_services", 100000), cr("gst_output_igst", 18000)],
                          narration="Invoice INV-001")
    # Client pays net of 10% TDS: Bank 90,000 + TDS receivable 10,000 + (GST 18,000 in cash) against AR 1,18,000
    await founder.journal([dr("bank_primary", 108000), dr("tds_receivable", 10000), cr("accounts_receivable", 118000)],
                          narration="Receipt INV-001 net of TDS")
    await founder.journal([dr("cloud_expense", 20000), dr("gst_input_igst", 3600), cr("accounts_payable", 23600)], narration="AWS bill")
    await founder.journal([dr("accounts_payable", 23600), cr("bank_primary", 23600)], narration="Pay AWS")
    await founder.journal([dr("fixed_assets", 80000), cr("bank_primary", 80000)], narration="Laptop")

    start = (await founder.ok("get", "/ledger/periods"))["items"][0]["start_date"]
    pnl = await founder.ok("get", f"/reports/profit-loss?date_from={start}&date_to={d}")
    assert pnl["summary"]["revenue_minor"] == 100000_00 and pnl["summary"]["net_profit_minor"] == 80000_00
    bs = await founder.ok("get", f"/reports/balance-sheet?as_of={d}")
    assert bs["checks"]["balanced"] and bs["total_assets_minor"] == 598000_00
    cf = await founder.ok("get", f"/reports/cash-flow?date_from={start}&date_to={d}")
    by = {a["key"]: a["net_minor"] for a in cf["activities"]}
    assert cf["checks"]["reconciles"] and cf["closing_cash_minor"] == 504400_00
    assert by == {"operating": 84400_00, "investing": -80000_00, "financing": 500000_00}
    assert all(a["inflow_minor"] - a["outflow_minor"] == a["net_minor"] for a in cf["activities"])
    tb = await founder.ok("get", f"/reports/trial-balance?as_of={d}")
    assert sum(t["debit_minor"] for t in tb["subtotals"].values()) == tb["total_debit_minor"]
    assert bs["total_equity_and_liabilities_minor"] == bs["total_liabilities_minor"] + bs["total_equity_minor"] == bs["total_assets_minor"]
    s3 = await founder.ok("get", f"/reports/schedule-iii?as_of={d}")
    assert s3["total_assets_minor"] == sum(h["amount_minor"] for h in s3["assets"]) == s3["total_equity_and_liabilities_minor"]
    bank = next(a for a in (await founder.ok("get", "/ledger/accounts"))["items"] if a["system_key"] == "bank_primary")
    gl = await founder.ok("get", f"/reports/general-ledger?account_id={bank['id']}&date_from={start}&date_to={d}")
    assert gl["closing_balance_minor"] == 504400_00 and gl["rows"][-1]["balance_minor"] == 504400_00
