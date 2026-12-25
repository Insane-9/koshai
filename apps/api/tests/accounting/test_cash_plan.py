"""The cash plan: built from documents, careful about late money, and its advice adds up."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from koshai.modules.accounting import cash_plan
from koshai.modules.accounting.common import today_ist
from tests.commerce.helpers import bill, customer, iline, invoice, line, pay, vendor
from tests.helpers import cr, dr

TODAY = today_ist()
D = timedelta


def _out(on: date, minor: int, **kw: Any) -> dict[str, Any]:
    return {"on": on, "amount_minor": -minor, "what": "Pay X", "kind": "bill", "note": None, "party": "X", "bill_id": "b", "can_wait": True, **kw}


def test_money_goes_out_before_it_comes_in_on_the_same_day():
    events = [_out(TODAY, 100), {"on": TODAY, "amount_minor": 100, "kind": "invoice"}]
    got = cash_plan.walk(50, events, TODAY, TODAY + D(7))
    assert (got["lowest_minor"], got["short_on"], got["closing_minor"], len(got["days"])) == (-50, TODAY, 50, 8)


@given(st.integers(-10**9, 10**9), st.lists(st.tuples(st.integers(0, 30), st.integers(-10**8, 10**8)), max_size=30))
def test_every_rupee_lands_on_some_day(opening, moves):
    events = [{"on": TODAY + D(n), "amount_minor": m} for n, m in moves]
    got = cash_plan.walk(opening, events, TODAY, TODAY + D(30))
    assert got["closing_minor"] == opening + sum(m for _, m in moves) == got["days"][-1]["cash_minor"]
    assert got["lowest_minor"] <= min(opening, *(d["cash_minor"] for d in got["days"]))
    assert (got["short_on"] is not None) == (got["lowest_minor"] < 0) or opening < 0


def test_advice_stops_marking_once_the_gap_is_closed_and_urgent_dues_stay_on_the_list():
    chase = [{"party": f"C{i}", "number": f"I{i}", "amount_minor": 100, "days_late": 9, "broken": False, "answer": None, "can_link": True, "invoice_id": i}
             for i in range(9)]
    tax = _out(TODAY + D(1), 70, kind="tax", what="GST to the government", can_wait=False)
    got = cash_plan.advise({"lowest_minor": -150, "lowest_on": TODAY + D(5)}, [tax], chase, TODAY)
    assert len(got) == cash_plan.MAX_ACTIONS and [a["closes_gap"] for a in got].count(True) == 2
    assert got[-1]["do"] == "pay" and "GST" in got[-1]["title"]
    # Nothing to collect: ask suppliers for time, the biggest first, but never a registered small supplier.
    events = [_out(TODAY, 40, party="Small"), _out(TODAY, 200, party="Big"), _out(TODAY, 900, party="MSME", can_wait=False)]
    got = cash_plan.advise({"lowest_minor": -150, "lowest_on": TODAY}, events, [], TODAY)
    assert [a["title"].split(" for ")[0] for a in got if a["do"] == "delay"] == ["Ask Big"]


async def _plan(actor: Any, **params: Any) -> dict[str, Any]:
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return await actor.ok("get", f"/reports/cash-plan?{query}")


async def test_an_empty_business_has_a_calm_plan(world):
    got = await _plan(await world.founder())
    assert got["cash_minor"] == 0 and got["short_on"] is None and got["events"] == [] and got["actions"] == []


async def test_short_then_fixed_by_a_promise(world, admin_conn):
    f = await world.founder()
    await f.journal([dr("bank_primary", 10_000), cr("owner_capital", 10_000)], on=TODAY)
    who, supplier = await customer(f, "Asha Stores"), await vendor(f)
    owed = await invoice(f, who["id"], [iline(30_000)], on=TODAY - D(20), due_date=(TODAY - D(5)).isoformat())
    await bill(f, supplier["id"], "B-1", [line(25_000)], on=TODAY, due_date=(TODAY + D(3)).isoformat())

    got = await _plan(f)
    # Late and not promised: never counted, but first on the list of things to do.
    assert got["cash_minor"] == 1_000_000 and got["in_minor"] == 0 and got["late_minor"] == 3_000_000
    assert got["short_on"] == (TODAY + D(3)).isoformat() and got["gap_minor"] == 1_500_000 and got["gap_can_close"] is True
    first = got["actions"][0]
    assert first["title"] == "Ask Asha Stores for ₹30,000" and first["can_link"] and first["closes_gap"]

    link = (await f.ok("post", f"/commerce/invoices/{owed['id']}/talks", {}, status=201))["link"].split("#t=")[1]
    r = await f.client.post("/api/v1/talk/answer", headers={"X-Talk-Token": link},
                            json={"answer": "promise", "promised_on": (TODAY + D(2)).isoformat(), "promised_minor": 2_000_000})
    assert r.status_code == 200
    got = await _plan(f)
    assert got["short_on"] is None and got["in_minor"] == 2_000_000 and got["late_minor"] == 1_000_000
    # The day passes without the money: the promise stops counting and goes to the top.
    admin_conn.execute("UPDATE payment_talks SET promised_on = %s WHERE invoice_id = %s", (TODAY - D(1), owed["id"]))
    got = await _plan(f)
    assert got["short_on"] and "Promised to pay and did not" in got["actions"][0]["why"]


async def test_a_customer_who_always_pays_late_is_expected_late(world):
    f = await world.founder()
    who = await customer(f)
    for _ in range(2):
        old = await invoice(f, who["id"], [iline(100)], on=TODAY - D(20), due_date=(TODAY - D(10)).isoformat())
        await pay(f, "inbound", who["id"], 10_000, [{"invoice_id": old["id"], "amount_minor": 10_000}])
    await invoice(f, who["id"], [iline(500)], on=TODAY, due_date=(TODAY + D(5)).isoformat())
    event = (await _plan(f))["events"][0]
    assert event["on"] == (TODAY + D(15)).isoformat() and event["note"] == "Usually pays 10 days late" and event["sure"] is False


async def test_taxes_small_suppliers_and_known_items(world):
    f = await world.founder()
    small = await vendor(f, "Ramesh Works", is_msme=True, payment_terms_days=90)
    await bill(f, small["id"], "R-1", [line(1_000)], on=TODAY)
    await f.journal([dr("bank_primary", 500), cr("tds_payable", 500)], on=TODAY)
    await f.ok("post", "/forecast-items", {"name": "Office rent", "kind": "expense", "section": "opex", "amount_minor": 1_200_000,
                                           "recurrence": "monthly", "start_month": TODAY.replace(day=1).isoformat()}, status=201)
    got = await _plan(f, days=60)
    by = {e["kind"]: e for e in got["events"]}
    assert by["bill"]["on"] == (TODAY + D(45)).isoformat() and "45 days" in by["bill"]["note"]
    assert by["tax"]["amount_minor"] == -50_000 and by["tax"]["on"] > TODAY.isoformat()  # withheld this month: due after it ends
    assert by["known"]["what"] == "Office rent" and by["known"]["on"][8:] == "01"


async def test_limits_and_other_businesses(world):
    f, other = await world.founder(), await world.founder()
    await f.journal([dr("bank_primary", 10_000), cr("owner_capital", 10_000)], on=TODAY)
    assert (await _plan(other))["cash_minor"] == 0
    for days in (6, 91, "x"):
        assert (await f.get(f"/reports/cash-plan?days={days}")).status_code == 422


async def _warn(world, actor: Any, today: date) -> int:
    async with world.container.db.tenant(actor.org_id, actor_kind="system") as tx:
        return await cash_plan.warn(tx, today)


async def test_a_tax_nobody_saw_coming_is_told_early_and_then_once_more(world):
    f = await world.founder()
    first = TODAY.replace(day=1)
    assert await _warn(world, f, TODAY) == 0  # an empty business hears nothing
    await f.journal([dr("bank_primary", 500), cr("tds_payable", 500)], on=first)
    due = date.fromisoformat(next(e for e in (await _plan(f, days=60))["events"] if e["kind"] == "tax")["on"])
    assert await _warn(world, f, due - D(25)) == 1
    assert await _warn(world, f, due - D(24)) == 0  # once is enough
    assert await _warn(world, f, due - D(9)) == 1
    assert await _warn(world, f, due - D(8)) == 0
    items = (await f.ok("get", "/notifications"))["items"]
    told = [n for n in items if n["kind"] == "cash.tax_due"]
    assert told and "TDS of ₹500 is due in" in told[0]["title"] and "You have ₹500" in told[0]["body"]


async def test_a_shortage_is_told_with_the_first_thing_to_do(world):
    f = await world.founder()
    await bill(f, (await vendor(f, "Big Supplier"))["id"], "B-1", [line(9_000)], on=TODAY)
    assert await _warn(world, f, TODAY) == 1
    assert await _warn(world, f, TODAY) == 0
    told = next(n for n in (await f.ok("get", "/notifications"))["items"] if n["kind"] == "cash.short")
    assert "Money runs short on" in told["title"] and told["link"].startswith("/cash-plan") and told["severity"] == "warning"
