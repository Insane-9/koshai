"""Sentences from a real sitting that Mira once got wrong. Each stays here for good."""

from __future__ import annotations

from datetime import date

import pytest

from koshai.modules.copilot.tools import period
from tests.assistant.conftest import Chat
from tests.capture.conftest import add_hdfc_card


async def _mira(world):
    founder = await world.founder()
    await add_hdfc_card(founder)
    return founder, Chat(founder)


def _category(r) -> str | None:
    return (r["draft"]["fields"]["category_account"] or {}).get("name") if r["draft"] else None


async def test_a_founder_puts_in_capital(world):
    _, mira = await _mira(world)
    r = await mira("received 25 lakh capital from me into bank")
    assert r["kind"] == "confirm" and _category(r) == "Share Capital / Owner's Capital", r["reply"]
    assert (await mira("yes"))["kind"] == "done"
    r = await mira("received 10 lakh director loan in bank")
    assert _category(r) == "Loans from Directors / Founders", r["reply"]


async def test_a_customer_called_capital_is_not_capital(world):
    _, mira = await _mira(world)
    r = await mira("received 90000 from Zenith Capital in bank for consulting services")
    assert "Capital" not in (_category(r) or ""), r["reply"]


async def test_a_coffee_roaster_machine_is_not_a_meal(world):
    _, mira = await _mira(world)
    r = await mira("bought coffee roaster machine for 6 lakh from bank")
    assert r["kind"] == "ask" and r["options"][0]["label"] == "Fixed Assets", r["reply"]
    r = await mira("paid 1200 cash for chai samosa")
    assert _category(r) == "Meals and Entertainment"


async def test_naming_an_account_at_the_read_back_changes_it(world):
    _, mira = await _mira(world)
    assert _category(await mira("paid 1200 cash for chai samosa")) == "Meals and Entertainment"
    r = await mira("staff welfare")
    assert _category(r) == "Staff Welfare" and r["kind"] == "confirm", r["reply"]
    assert (await mira("asdfghjkl"))["draft"]["fields"]["category_account"]["name"] == "Staff Welfare"


async def test_a_guard_is_not_a_security_deposit(world):
    _, mira = await _mira(world)
    assert _category(await mira("paid security guard 5000 cash")) != "Security Deposits"


async def test_delete_my_last_entry_never_picks_the_last_option(world):
    _, mira = await _mira(world)
    r = await mira("paid 50000 for office rent")
    assert r["kind"] == "ask"
    r = await mira("delete my last entry")
    assert "Reverse entry" in r["reply"] and r["draft"]["fields"]["payment_account"] is None
    r = await mira("show me last 5 transactions")
    assert "no entries" in r["reply"], r["reply"]
    r = await mira("the last one please")            # a real choice still works
    assert r["kind"] == "confirm", r["reply"]


async def test_after_cancel_the_next_expense_is_heard(world):
    _, mira = await _mira(world)
    await mira("paid 50000 for office rent")
    assert "throw this entry away" in (await mira("cancel"))["reply"]
    r = await mira("paid 1200 cash for chai samosa")
    assert r["draft"]["fields"]["amount_minor"] == 120_000 and "draft" in r["reply"], r["reply"]


@pytest.mark.parametrize("said", ["how much did I spend this month?", "is mahine kitna kharcha hua?", "what are my expenses this month"])
async def test_spending_is_answered_from_the_books(world, said):
    _, mira = await _mira(world)
    await mira("paid 1200 cash for chai samosa")
    await mira("yes")
    r = await mira(said)
    assert "₹1,200" in r["reply"] and "Meals and Entertainment" in r["reply"] and "Income-tax" not in r["reply"], r["reply"]
    r = await mira("show me last 5 transactions")
    assert "₹1,200" in r["reply"] and "newest first" in r["reply"]


async def test_runway_answers_runway_in_plain_words(world):
    _, mira = await _mira(world)
    r = await mira("what is my runway")
    assert "nothing is recorded in your books yet" in r["reply"] and "not burning" not in r["reply"], r["reply"]
    assert "Runway" in r["reply"] and "Quick ratio" not in r["reply"] and "_" not in r["reply"].split("Decision support")[0], r["reply"]


async def test_can_i_claim_gst_is_about_input_credit(world):
    _, mira = await _mira(world)
    r = await mira("can I claim GST on my new laptop?")
    assert "input tax credit" in r["reply"].lower() and "Letter of Undertaking" not in r["reply"].split("•")[1], r["reply"]


@pytest.mark.parametrize(("question", "start", "end"), [
    ("spend this month", (2026, 12, 1), (2026, 12, 24)), ("is mahine ka kharcha", (2026, 12, 1), (2026, 12, 24)),
    ("expenses last month", (2026, 11, 1), (2026, 11, 30)), ("pichle mahine kitna kharcha hua", (2026, 11, 1), (2026, 11, 30)),
    ("sales in October", (2026, 10, 1), (2026, 10, 31)), ("spent in feb 2026", (2026, 2, 1), (2026, 2, 28)), ("aaj ka kharcha", (2026, 12, 24), (2026, 12, 24)),
    ("spend this week", (2026, 12, 21), (2026, 12, 24)), ("last week", (2026, 12, 14), (2026, 12, 20)), ("may I see my profit", (2026, 4, 1), (2026, 12, 24)),
    ("what is my profit", (2026, 4, 1), (2026, 12, 24)), ("december spend", (2026, 12, 1), (2026, 12, 24))])
def test_the_period_a_question_names(question, start, end):
    assert period(question, date(2026, 12, 24), date(2026, 4, 1)) == (date(*start), date(*end))


@pytest.mark.parametrize("said", ["50000 salary advance to Ramesh", "Ramesh ko 50000 salary advance diya"])
async def test_salary_advance_is_not_logged_as_an_expense(world, said):
    _, mira = await _mira(world)
    r = await mira(said)
    assert "no employees on payroll" in r["reply"] and not r.get("draft"), r["reply"]
