"""Sentences from a real sitting that Mira once got wrong. Each stays here for good."""

from __future__ import annotations

from datetime import date

import pytest

from koshai.modules.assistant import dialogue, recall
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


@pytest.mark.parametrize("words", ["No, for now, just stop, just stop. I'll tell what to do later.", "Yosef, keep it in draft.", "isko draft mein rakh do", "I will finish this later"])
async def test_stop_for_now_keeps_the_draft(world, words):
    founder, mira = await _mira(world)
    r = await mira("I gave five thousand rupees to Ramesh.")
    assert r["draft"]["fields"]["counterparty"] == "Ramesh"      # not "Ramesh."
    assert (await mira("I paid personally."))["kind"] == "confirm"
    r = await mira(words)
    assert r["kind"] == "saved_draft", r["reply"]
    assert [d["status"] for d in (await founder.ok("get", "/capture/drafts"))["items"]] == ["draft"]


async def test_report_and_reminders_in_plain_words(world):
    _, mira = await _mira(world)
    await mira("paid 5000 to Ramesh personally for lunch")
    for words in ("Report this issue.", "isko report karo"):
        r = await mira(words)
        assert r["report"] and "report form" in r["reply"].lower(), r["reply"]
    assert not (await mira("personal"))["report"]
    _, fresh = await _mira(world)
    assert "approval" not in (await fresh("So I am thinking, what are my, is there any reminders for me?"))["reply"]


@pytest.mark.parametrize("words", ["remind me later", "paid 500 for a draft beer", "put 5000 in draft", "stop payment charges 200 cash", "what is a demand draft?", "report the loss of 500"])
def test_words_that_only_look_like_stopping(words):
    steer = dialogue.control(words)
    assert not dialogue.wants_report(words) and (steer is None or steer.act != "skip" or "later" in words)


@pytest.mark.parametrize(("about", "kind", "says"), [("later", "saved_draft", None), ("cancel", "ask", "throw this entry away")])
async def test_sarvam_can_say_the_owner_wants_to_stop(world, fake_ai, about, kind, says):
    _, mira = await _mira(world)
    assert (await mira("paid 1200 cash for chai samosa"))["kind"] == "confirm"
    fake_ai.chat_output = {"about": about, "person": None, "paid_from": None, "spent_on": None, "amount_text": None, "date_text": None}
    r = await mira("abhi rukna zara koi aa gaya hai")
    assert r["kind"] == kind and (says is None or says in r["reply"] or "Entry" in r["reply"] or "entry" in r["reply"]), r["reply"]


async def test_sarvam_is_told_the_date_the_business_and_the_chat(world, fake_ai):
    _, mira = await _mira(world)
    await mira("paid 1200 cash for chai samosa")
    await mira("yes")
    await mira("give him 200 more")
    asked = next(str(call) for name, call in reversed(fake_ai.calls) if name == "chat" and "message_in_chat" in str(call))
    assert "Today is" in asked and "Business: " in asked and "chai samosa" in asked and "Answer language: English" in asked


async def test_obligations_come_from_the_books_and_the_tax_dates(world):
    _, mira = await _mira(world)
    for words in ("what are my obligations this month?", "what do I have to pay this month?", "mujhe kya kya bharna hai?"):
        r = await mira(words)
        assert "next 30 days" in r["reply"] and "Confirm the tax dates with your CA" in r["reply"], (words, r["reply"])
    assert "next 30 days" not in (await mira("what do I owe Rajesh?"))["reply"]


async def test_sarvam_leaves_obligations_to_the_books(world, fake_ai):
    _, mira = await _mira(world)
    await mira("paid 1200 cash for chai samosa")
    await mira("yes")
    fake_ai.chat_output = {"kind": "about_chat", "text": "You paid 1200 for chai samosa."}
    assert "next 30 days" in (await mira("what are my obligations this month?"))["reply"]


async def test_a_question_sarvam_calls_complete_is_not_joined_to_the_last_one(world, fake_ai):
    _, mira = await _mira(world)
    await mira("do I need to cut TDS on office rent?")
    fake_ai.chat_output = {"kind": "complete", "text": ""}
    r = await mira("aur GST kab bharna hai?")
    assert "GSTR-3B" in r["reply"] and "rent" not in r["reply"].lower(), r["reply"]


async def test_the_card_sarvam_names_is_not_the_person_paid(world, fake_ai):
    _, mira = await _mira(world)
    fake_ai.chat_output = {"counterparty": "HDFC card", "memo": "office chairs", "amount_text": None}
    r = await mira("Paid 5,000 for office chairs from HDFC card")
    assert r["draft"]["fields"]["counterparty"] is None and "to HDFC" not in r["reply"], r["reply"]


async def test_a_whole_question_about_the_books_is_never_joined(world, fake_ai):
    _, mira = await _mira(world)
    await mira("do I need to cut TDS on office rent?")
    fake_ai.chat_output = {"kind": "about_chat", "text": "Aapne TDS ke baare mein pucha tha."}
    r = await mira("aur GST kab bharna hai?")
    assert "GSTR-3B" in r["reply"] and "rent" not in r["reply"].lower(), r["reply"]


@pytest.mark.parametrize("words", ["हाँ अभी exit कर दो, बंद करो इसे।", "exit", "Exit kar do", "band karo", "okay bye Mira", "please close the chat", "thank you, goodbye!", "चैट बंद कर दो", "I'm done", "okay, that's all, thank you", "bas itna hi", "stop listening", "nahi, aur kuch nahi"])
async def test_asking_her_to_exit_closes_the_window(world, words):
    _, mira = await _mira(world)
    r = await mira(words)
    assert r["leave"] and r["kind"] == "leave" and not r["expects_reply"], r["reply"]


@pytest.mark.parametrize("words", ["close the March books", "band kaise karun?", "close this entry", "bye-laws kya hote hain?", "don't close it", "isko band mat karo", "company band karni hai",
                                   "no", "cancel", "paid 500 to close the deal", "chat with Ramesh"])
def test_words_that_only_look_like_goodbye(words):
    assert not dialogue.wants_to_leave(words)


async def test_leaving_in_the_middle_keeps_the_entry_as_a_draft(world):
    founder, mira = await _mira(world)
    assert (await mira("paid 1200 cash for chai samosa"))["kind"] == "confirm"
    r = await mira("exit kar do")
    assert r["leave"] and "draft" in r["reply"] and r["draft"] is None and not r["expects_reply"]
    assert len((await founder.ok("get", "/capture/drafts"))["items"]) == 1


async def test_sarvam_can_say_the_owner_is_leaving(world, fake_ai):
    _, mira = await _mira(world)
    await mira("hello")
    fake_ai.chat_output = {"kind": "leave", "text": ""}
    assert (await mira("bas ho gaya, ab tum jao"))["leave"]


async def test_a_note_about_the_user_is_never_her_reply(world, fake_ai):
    _, mira = await _mira(world)
    await mira("hello")
    fake_ai.chat_output = {"kind": "about_chat", "text": "The user has asked to exit and close the session."}
    assert "The user has" not in (await mira("achha ab main nikalta hoon yahan se"))["reply"]


@pytest.mark.parametrize(("text", "note"), [("The user has asked to exit.", True), ("User wants to close.", True), ("यूज़र ने बंद करने को कहा।", True),
                                            ("The owner of the company must sign.", False), ("You asked me to save it.", False), ("The user fee is ₹500.", False)])
def test_notes_about_the_person_are_spotted(text, note):
    assert recall.narrates(text) is note
