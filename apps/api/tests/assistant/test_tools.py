"""Mira's tools: she collects what a form would ask, reads it back, saves on a yes, and stays inside the person's role."""

from __future__ import annotations

from datetime import date

import pytest

from koshai.modules.assistant import fields
from koshai.modules.assistant.toolbox import EXAMPLES, SOURCES, TOOLS, as_order, by_words, how_to

TODAY = date(2026, 12, 24)
CUSTOMERS = [{"value": "1", "label": "Globex Retail LLP"}, {"value": "2", "label": "Lotus Hospitals"}]
INVOICE = TOOLS["create_invoice"].fields


def read(tool: str, text: str, **options):
    return fields.read(text, TOOLS[tool].fields, options, TODAY)


async def founder(world, chat):
    actor = await world.founder()
    return actor, chat(actor)


def test_every_tool_has_an_example_that_reaches_it():
    assert set(EXAMPLES) == set(TOOLS)
    wrong = {n: (t.name if (t := by_words(said)) else None) for n, said in EXAMPLES.items() if (t := by_words(said)) is None or t.name != n}
    assert not wrong


def test_every_choice_has_a_source():
    missing = [f"{t.name}.{f.name}" for t in TOOLS.values() for f in t.fields if f.kind == "ref" and f.source not in SOURCES]
    assert not missing


@pytest.mark.parametrize("text", ["paid 500 for chai", "what is GST on laptops?", "how do I file GST", "how can I claim ITC on a laptop?", "how much did we spend last month",
                                  "received 20000 from Globex", "good morning", "log a 1 lakh laptop from HDFC card",
                                  "add 500 lunch from HDFC card", "add 5000 electricity bill paid by cash", "add expense 400 for project Pune", "log 5000 vendor payment to Acme",
                                  "enter 200 stationery bill cash", "add 700 for employee snacks from bank", "put 900 for team outing"])
def test_other_requests_are_left_alone(text):
    tool = by_words(text)
    assert (tool is None or not tool.writes) and how_to(text) is None


@pytest.mark.parametrize(("text", "expected"), [
    ("invoice Globex 50,000 for robot calibration at 18% GST due 20 January", {"customer": "1", "amount": 5000000, "work": "robot calibration", "gst": 1800, "due": "2027-01-20"}),
    ("create an invoice for Zenith Labs of 75 hazaar, no gst", {"customer": {"new": "Zenith Labs"}, "amount": 7500000, "gst": 0}),
    ("Lotus Hospitals ki invoice banao spare parts ke liye 2 lakh ki 18 percent gst", {"customer": "2", "amount": 20000000, "gst": 1800, "work": "spare parts"}),
    ("Zenith Labs ki invoice banao 2 lakh ki", {"customer": {"new": "Zenith Labs"}, "amount": 20000000}),
])
def test_an_invoice_in_one_sentence(text, expected):
    assert read("create_invoice", text, customer=CUSTOMERS) == expected


@pytest.mark.parametrize(("text", "customer"), [
    ("Make an invoice to my customer Rohan Traders for 12000 rupees of tea", {"new": "Rohan Traders"}),
    ("invoice my client Rohan Traders 12000 for tea", {"new": "Rohan Traders"}),
    ("No GST. The customer name is just Rohan Traders", {"new": "Rohan Traders"}),
])
def test_the_word_customer_is_not_part_of_the_name(text, customer):
    assert read("create_invoice", text, customer=CUSTOMERS)["customer"] == customer


@pytest.mark.parametrize("text", ["Rohan Traders owes me 12000 rupees for tea", "Rohan Traders still owes us ₹12,000 for tea", "Rohan Traders has to pay me 12000 for tea"])
def test_money_owed_to_us_is_an_invoice(text):
    said = as_order(text)
    assert by_words(said) is TOOLS["create_invoice"]
    assert read("create_invoice", said, customer=CUSTOMERS) == {"customer": {"new": "Rohan Traders"}, "amount": 1200000, "work": "tea"}


@pytest.mark.parametrize("text", ["who owes me money", "who owes me more than 5000", "Rohan owes me 5000 I lent him", "does Rohan owe me 5000?", "I owe Rohan 5000", "paid 500 for chai"])
def test_other_words_about_owing_are_not(text):
    assert as_order(text) == text


async def test_owed_money_and_a_corrected_name(world, chat):
    actor, mira = await founder(world, chat)
    r = await mira("Rohan Traders owes me 12000 rupees for tea")
    assert r["card"]["title"] == "New invoice" and r["draft"] is None
    r = await mira("No GST. The customer name is just Rohan Tea Traders")
    assert r["kind"] == "confirm" and {x["label"]: x["value"] for x in r["card"]["rows"]}["Customer"] == "Rohan Tea Traders (new)"
    await mira("yes")
    [made] = (await actor.ok("get", "/commerce/invoices"))["items"]
    assert made["customer_name"] == "Rohan Tea Traders" and made["total_minor"] == 1200000


def test_a_document_number_is_not_an_amount():
    got = read("record_receipt", "Globex paid their invoice 18", invoice=[{"value": "a", "label": "INV/26-27/0018 · Globex Retail LLP", "number": 18}])
    assert got == {"invoice": "a"}


def test_two_amounts_go_to_their_own_boxes():
    got = read("give_advance", "give Priya Nair a salary advance of 20,000 for medical, recover 5000 a month", employee=[{"value": "p", "label": "Priya Nair"}])
    assert got == {"employee": "p", "amount": 2000000, "each": 500000, "reason": "medical"}


@pytest.mark.parametrize(("text", "month"), [("run payroll for December", "2026-12-01"), ("run last month's payroll last month", "2026-11-01"), ("run payroll for January", "2027-01-01"),
                                             ("is mahine ka payroll chalao", "2026-12-01"), ("run payroll for March 2026", "2026-03-01")])
def test_months(text, month):
    assert read("run_payroll", text) == {"month": month}


def test_joining_date_is_the_nearest_one():
    assert read("add_employee", "add employee Kiran Desai joining 1 January")["joining"] == "2027-01-01"
    assert read("add_employee", "add employee Kiran Desai joining 1 October")["joining"] == "2026-10-01"


async def test_invoice_from_words_to_books(world, chat):
    actor, mira = await founder(world, chat)
    r = await mira("invoice Zenith Labs 50,000 for calibration at 18% GST")
    assert r["kind"] == "confirm" and r["card"]["ready"] and not (await actor.ok("get", "/commerce/invoices"))["items"], "nothing is saved before the yes"
    r = await mira("make it 60,000")
    assert any(x["value"] == "₹70,800" for x in r["card"]["rows"])
    r = await mira("yes")
    assert r["kind"] == "done" and r["card"]["href"] == "/receivables"
    [made] = (await actor.ok("get", "/commerce/invoices"))["items"]
    assert made["total_minor"] == 7080000


async def test_missing_details_are_asked_one_by_one(world, chat):
    _, mira = await founder(world, chat)
    said = ["create an invoice", "Zenith Labs", "75,000", "annual maintenance"]
    assert [((await mira(x))["reply"]) for x in said][-1].startswith("What GST rate")
    r = await mira("yes")
    assert r["kind"] == "ask", "a yes is not a GST rate"
    assert (await mira("no gst"))["kind"] == "confirm"


async def test_cancel_saves_nothing(world, chat):
    actor, mira = await founder(world, chat)
    await mira("add a customer called Riverdale Foods")
    assert (await mira("cancel"))["kind"] == "discarded"
    assert not (await actor.ok("get", "/commerce/customers"))["items"]
    assert (await mira("yes"))["kind"] != "done"


@pytest.mark.parametrize(("said", "name", "state"), [
    ("add a customer called Globex Retail in Karnataka", "Globex Retail", "KA"), ("add a customer called Goa Foods", "Goa Foods", None)])
async def test_a_place_is_not_part_of_the_name(world, chat, said, name, state):
    actor, mira = await founder(world, chat)
    await mira(said)
    await mira("yes")
    [made] = (await actor.ok("get", "/commerce/customers"))["items"]
    assert (made["name"], made["state_code"]) == (name, state)


async def test_nothing_to_choose_from_says_what_to_do(world, chat):
    _, mira = await founder(world, chat)
    r = await mira("submit payroll")
    assert "run payroll" in r["reply"] and r["card"]["href"] == "/payroll"


async def test_a_payment_asks_for_the_authenticator_code(world, chat):
    actor, mira = await founder(world, chat)
    await mira("invoice Zenith Labs 1,000 for calibration, no gst")
    await mira("yes")
    r = await mira("Zenith paid their invoice")
    assert r["kind"] == "confirm"
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s", (actor.user_id,))
    refused = await actor.post("/assistant/turn", {"text": "yes", "session_id": mira.session})
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "step_up_required"
    assert (await actor.ok("get", "/commerce/invoices"))["items"][0]["settled_minor"] == 0
    await actor.step_up()               # the browser asks for the code, then sends the same words again
    assert (await mira("yes"))["kind"] == "done"


async def test_things_done_by_hand_open_the_page(world, chat):
    _, mira = await founder(world, chat)
    for said, page in [("change my password", "/settings"), ("connect my gmail", "/integrations"), ("open payroll", "/payroll")]:
        r = await mira(said)
        assert r["card"]["go"] and r["card"]["href"] == page
    r = await mira("delete all my invoices")
    assert "never delete" in r["reply"] and not r["card"]["go"]


async def test_the_list_follows_the_role(world):
    actor = await world.founder()
    names = {x["name"] for x in (await actor.ok("get", "/assistant/tools"))["items"]}
    assert names == set(TOOLS)


async def test_a_bill_that_is_not_on_file_is_an_expense(world, chat):
    _, mira = await founder(world, chat)
    r = await mira("mobile bill paid 799 from cash")
    assert r["draft"] and r["draft"]["fields"]["amount_minor"] == 79900


async def test_a_role_without_the_right_is_refused(world, chat):
    owner = await world.founder()
    staff = await world.member(owner, "employee")
    names = {x["name"] for x in (await staff.ok("get", "/assistant/tools"))["items"]}
    assert "create_invoice" not in names and "run_payroll" not in names and "add_claim" in names
    r = await chat(staff)("invoice Zenith Labs 50,000 for calibration at 18% GST")
    assert r["kind"] == "help" and not (await owner.ok("get", "/commerce/invoices"))["items"]
