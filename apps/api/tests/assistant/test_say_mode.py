"""Talking to Mira the way people really do: short replies that point back, corrections, two languages in one conversation.

Modelled on real sessions that went wrong, with other names and figures. The first part runs without any model, so it holds
when Sarvam is slow or switched off. The second part checks what is taken from the model's reading of a longer reply.
"""

from __future__ import annotations

import struct
from datetime import date
from types import SimpleNamespace

import pytest

from koshai.ai.audio import pcm16_to_wav, probe_duration, steady_clock
from koshai.ai.gateway import AIUnavailable, Transcript
from koshai.core.clock import today_ist
from koshai.modules.capture import ingest
from koshai.modules.capture.nlu.dates import parse_date
from tests.assistant.conftest import Chat


async def _talk(world, *lines: str) -> tuple[Chat, dict]:
    mira = Chat(await world.founder())
    for line in lines:
        await mira(line)
    return mira, mira.last["draft"]


def _saved(world, actor) -> int:
    return world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (actor.org_id,))[0][0]


@pytest.mark.parametrize(("lines", "amount", "account", "person"), [
    (["Paid 900 for taxi", "to Rahul, not anyone else", "not cash, bank"], 90_000, "Bank", "Rahul"),
    (["मैंने एक कुर्सी खरीदी 4500 की", "credit card से नहीं, cash से"], 450_000, "Cash", None),
    (["paid 700 for lunch", "bank nahi cash", "no", "amount", "750"], 75_000, "Cash", None),
    (["received 5000 from Kiran in bank", "service", "kiran nahi karan se"], 500_000, "Bank", "karan"),
    (["500 ka petrol dalwaya", "cash"], 50_000, "Cash", None),
])
async def test_short_replies_belong_to_the_open_entry(world, lines, amount, account, person):
    mira, draft = await _talk(world, *lines)
    assert mira.last["kind"] == "confirm", mira.last["reply"]
    fields = draft["fields"]
    assert fields["amount_minor"] == amount and account in fields["payment_account"]["name"]
    assert (fields["counterparty"] or "").lower() == (person or "").lower()
    assert (await mira("yes"))["kind"] == "done"
    assert _saved(world, mira.actor) == 1


async def test_a_word_for_one_is_not_one_rupee(world):
    mira, first = await _talk(world, "80000 travel ke liye diye the")
    r = await mira("ये मैंने एक agent को दिए थे")
    assert r["draft"]["id"] == first["id"] and r["draft"]["fields"]["amount_minor"] == 8_000_000
    assert "₹1." not in r["reply"] and (r["draft"]["fields"]["counterparty"] or "") not in ("थे", "किए थे")


async def test_a_one_word_reply_keeps_the_language(world):
    mira, _ = await _talk(world, "500 ka petrol dalwaya")
    assert "Save kar doon?" in (await mira("cash"))["reply"]


async def test_nothing_is_called_changed_when_it_was_not(world):
    mira, _ = await _talk(world, "paid 900 cash for taxi")
    r = await mira("change the amount to 900")
    assert "Updated" not in r["reply"] and r["draft"]["fields"]["amount_minor"] == 90_000


async def test_save_it_with_nothing_open_saves_nothing(world):
    mira, _ = await _talk(world, "isko save karo")
    assert _saved(world, mira.actor) == 0 and "no entry open" in mira.last["reply"]


# -- What the model may and may not add ---------------------------------------------------------


def _reading(**says) -> dict:
    return {"about": "this_entry", "person": None, "paid_from": None, "spent_on": None, "amount_text": None, "date_text": None, **says}


LONG = "that money was for the yearly trip and I gave it to Farhan who arranges everything"


async def test_a_longer_reply_is_read_with_the_conversation(world, fake_ai):
    mira, first = await _talk(world, "paid 80000 from bank")
    fake_ai.chat_output = _reading(person="Farhan")
    r = await mira(LONG)
    assert r["draft"]["id"] == first["id"] and r["draft"]["fields"]["counterparty"] == "Farhan"
    assert r["draft"]["fields"]["amount_minor"] == 8_000_000


async def test_the_model_cannot_add_what_was_not_said(world, fake_ai):
    mira, _ = await _talk(world, "paid 80000 from bank")
    fake_ai.chat_output = _reading(person="Imaginary Traders", amount_text="9 lakh", paid_from="9999")
    r = await mira(LONG)
    fields = r["draft"]["fields"]
    assert fields["amount_minor"] == 8_000_000 and "Imaginary" not in (fields["counterparty"] or "") and "Bank" in fields["payment_account"]["name"]


async def test_the_conversation_goes_on_when_the_model_fails(world, fake_ai):
    mira, first = await _talk(world, "paid 80000 from bank")
    fake_ai.chat_output = AIUnavailable("down")
    r = await mira(LONG)
    assert r["draft"]["id"] == first["id"] and r["draft"]["fields"]["amount_minor"] == 8_000_000


# -- Recordings from a phone whose clock carries on ------------------------------------------------


def _clip(packets: int, first_ms: int) -> bytes:
    """A browser recording of 20 ms Opus packets whose clock starts at ``first_ms``, as Chrome on Android writes it."""
    blocks = b"".join(b"\xa3" + bytes([0x80 | 24]) + b"\x81" + struct.pack(">h", i * 20) + b"\x80" + bytes([9 << 3]) + bytes(19) for i in range(packets))
    return (b"\x1a\x45\xdf\xa3\x80\x18\x53\x80\x67\x01\xff\xff\xff\xff\xff\xff\xff\x16\x54\xae\x6b\x88\x86\x86A_OPUS"[:-1] + b"S"
            + b"\x1f\x43\xb6\x75\x01\xff\xff\xff\xff\xff\xff\xff\xe7\x84" + struct.pack(">I", first_ms) + blocks)


@pytest.mark.parametrize("first_ms", [0, 31_000, 250_000])
def test_a_short_clip_is_short_however_late_its_clock_starts(first_ms):
    clip = _clip(100, first_ms)
    assert probe_duration(clip, "audio/webm") == pytest.approx(2.0, abs=0.05)
    fixed = steady_clock(clip, "audio/webm;codecs=opus")
    assert len(fixed) == len(clip) and probe_duration(fixed, "audio/webm") == pytest.approx(2.0, abs=0.05)
    assert (fixed == clip) is (first_ms == 0)
    assert steady_clock(fixed, "audio/webm") == fixed


def test_a_long_clip_is_still_long():
    assert probe_duration(_clip(1600, 0), "audio/webm") == pytest.approx(32.0, abs=0.1)


# -- The whole chat is remembered -----------------------------------------------------------------


async def test_the_choices_are_shown_and_said(world):
    mira = Chat(await world.founder())
    r = await mira("Rajesh ko 5000 bheja tha")
    names = [o["label"] for o in r["options"]]
    assert "Cash on Hand" in names and r["draft"]["fields"]["counterparty"] == "Rajesh"
    for name in names[:4]:
        assert name in r["reply"] and name in r["speech"]["text"]
    assert (await mira("pehla wala"))["draft"]["fields"]["payment_account"]["name"] == names[0]


async def test_a_new_message_is_completed_from_the_chat(world, fake_ai):
    mira, _ = await _talk(world, "Rajesh ko 5000 cash diya petrol ke liye", "haan")
    assert mira.last["kind"] == "done", mira.last["reply"]
    fake_ai.chat_output = {"kind": "needs_chat", "text": "Rajesh ko 2000 aur cash diya petrol ke liye"}
    r = await mira("usko 2000 aur diye")
    assert (r["draft"]["fields"]["counterparty"], r["draft"]["fields"]["amount_minor"]) == ("Rajesh", 200_000)
    sent = str(next(c for c in reversed(fake_ai.calls) if c[0] == "chat"))
    assert "Rajesh ko 5000 cash diya" in sent       # the chat went with it


async def test_what_was_said_in_the_chat_can_be_asked(world, fake_ai):
    mira, _ = await _talk(world, "Rajesh ko 5000 cash diya petrol ke liye", "haan")
    fake_ai.chat_output = {"kind": "about_chat", "text": "Aapne kaha ki Rajesh ko ₹5,000 cash diye, petrol ke liye."}
    r = await mira("maine abhi kya bola tha?")
    assert r["kind"] == "answer" and "₹5,000" in r["reply"] and _saved(world, mira.actor) == 1


@pytest.mark.parametrize("made_up", ["Rajesh ko 9000 aur diye cash", "Suresh Traders ko nahi, to Suresh ko 2000 aur diye"])
async def test_nothing_is_added_that_nobody_said(world, fake_ai, made_up):
    mira, _ = await _talk(world, "Rajesh ko 5000 cash diya petrol ke liye", "haan")
    fake_ai.chat_output = {"kind": "needs_chat", "text": made_up}
    r = await mira("usko 2000 aur diye")
    assert r["draft"]["fields"]["amount_minor"] == 200_000 and "Suresh" not in (r["draft"]["fields"]["counterparty"] or "")


async def test_a_reminder_says_what_and_when_and_can_be_moved(world):
    mira, _ = await _talk(world, "एक reminder set करना मुझे Friday को एक आदमी को ₹40,000 pay करना है। उस आदमी का नाम है Suresh और ये payment printers के लिए है।")
    assert mira.last["kind"] == "reminder" and "Suresh" in mira.last["reply"] and "₹40,000" in mira.last["reply"], mira.last["reply"]
    assert mira.last["draft"] is None and _saved(world, mira.actor) == 0

    def due():
        return world.sql("SELECT due_at AT TIME ZONE 'Asia/Kolkata', status FROM reminders WHERE org_id = %s", (mira.actor.org_id,))

    [(first, _)] = due()
    assert first.weekday() == 4 and first.hour == 10
    assert "4:00 PM" in (await mira("4 baje kar do"))["reply"]
    [(moved, _)] = due()
    assert moved.date() == first.date() and moved.hour == 16
    await mira("make it Monday")
    [(monday, _)] = due()
    assert monday.weekday() == 0 and monday.hour == 16
    await mira("usko cancel kar do")
    assert due()[0][1] == "cancelled"
    assert "no reminders" in (await mira("did I set a reminder?"))["reply"].lower() or "koi reminder nahi" in mira.last["reply"].lower()


async def test_what_it_was_for_can_be_corrected_after_the_read_back(world):
    mira, draft = await _talk(world, "Rajesh ko 2000 cash diya travel ke liye")
    assert "Travel" in draft["fields"]["category_account"]["name"]
    r = await mira("office ke saaman ke liye")
    assert "Office" in r["draft"]["fields"]["category_account"]["name"] and "Office" in r["reply"]
    r = await mira("hmm pata nahi kuch to")       # not understood: read out again, so "yes" is never to something unheard
    assert r["kind"] != "done" and _saved(world, mira.actor) == 0
    assert (await mira("इसे account करके रख दो"))["kind"] == "done"


async def test_totals_come_from_the_books_not_from_the_chat(world, fake_ai):
    mira, _ = await _talk(world, "Rajesh ko 5000 cash diya petrol ke liye", "haan")
    fake_ai.chat_output = {"kind": "about_chat", "text": "Aapne ₹5,000 kharch kiye."}
    r = await mira("aur petrol par kitna kharcha hua")
    assert r["reply"] != "Aapne ₹5,000 kharch kiye." and r["answer"] is not None


# -- Found by replaying longer conversations ------------------------------------------------------


@pytest.mark.parametrize("no", ["Isko mat record karo", "isko save mat karo", "इसे मत लिखो"])
async def test_do_not_save_never_saves(world, no):
    mira, _ = await _talk(world, "Paid 1200 to Uber for taxi, cash")
    assert (await mira(no))["kind"] != "done" and _saved(world, mira.actor) == 0


async def test_put_it_in_another_account_is_a_change_first(world):
    mira, draft = await _talk(world, "Ramesh ko 5000 diye petrol ke liye, bank se")
    assert "Bank" in draft["fields"]["payment_account"]["name"]
    r = await mira("Isko cash mein daal do")
    assert r["kind"] == "confirm" and "Cash" in r["draft"]["fields"]["payment_account"]["name"] and _saved(world, mira.actor) == 0
    assert (await mira("हाँ, लिख दो"))["kind"] == "done"


@pytest.mark.parametrize("wrong", ["isme galti hai, 22000 tha", "that was wrong, it was 22000", "ये गलत है, 22000 था"])
async def test_a_mistake_in_a_saved_entry_is_not_a_second_entry(world, wrong):
    mira, _ = await _talk(world, "Paid 20000 for rent, bank", "yes")
    assert mira.last["kind"] == "done", mira.last["reply"]
    r = await mira(wrong)
    assert r["draft"] is None and "Reverse entry" in r["reply"] and _saved(world, mira.actor) == 1


async def test_money_that_came_back_is_its_own_entry(world):
    mira, first = await _talk(world, "paid 3000 to Anil for petrol, bank")
    r = await mira("actually he returned 500 in cash")
    assert r["draft"]["id"] != first["id"] and r["draft"]["fields"]["amount_minor"] == 50_000
    kept = world.sql("SELECT amount_minor FROM capture_drafts WHERE id = %s", (first["id"],))
    assert kept[0][0] == 300_000


async def test_what_was_paid_to_someone_comes_from_the_saved_entries(world):
    mira, _ = await _talk(world, "Anil ko 3000 cash diya petrol ke liye", "haan", "Anil ko 1500 cash diya petrol ke liye", "haan", "Suresh ko 900 cash diya petrol ke liye", "haan")
    assert _saved(world, mira.actor) == 3
    assert "₹4,500" in (await mira("what did I pay Anil?"))["reply"]
    assert "₹4,500" in (await mira("अनिल को कुल कितना दिया?"))["reply"]
    assert "₹900" in (await mira("Suresh ko is mahine kitna diya?"))["reply"]
    last = (await mira("how much did I pay Anil last month?"))["reply"]
    assert "no saved entry" in last and "₹" not in last
    other = Chat(await world.founder("Bravo"))       # another workspace sees none of it
    assert "4,500" not in (await other("what did I pay Anil?"))["reply"]


async def test_a_reversed_entry_is_not_counted(world):
    mira, _ = await _talk(world, "Anil ko 3000 cash diya petrol ke liye", "haan")
    [(entry,)] = world.sql("SELECT id FROM journal_entries WHERE org_id = %s", (mira.actor.org_id,))
    r = await mira.actor.post(f"/ledger/journals/{entry}/reverse", json={"reason": "Wrong amount", "on": today_ist().isoformat()})
    assert r.status_code < 300, r.text
    assert "3,000" not in (await mira("what did I pay Anil?"))["reply"]


@pytest.mark.parametrize("text", ["Kal 10 baje Ramesh ko 5000 dene ka reminder lagao", "कल 10 बजे रमेश को 5000 देने का रिमाइंडर लगा दो"])
async def test_a_reminder_said_last_makes_no_entry(world, text):
    mira, _ = await _talk(world, text)
    assert mira.last["kind"] == "reminder" and "5000" in mira.last["reply"].replace(",", ""), mira.last["reply"]
    assert world.sql("SELECT count(*) FROM capture_drafts WHERE org_id = %s", (mira.actor.org_id,))[0][0] == 0


async def test_money_cannot_arrive_on_a_credit_card(world):
    mira, _ = await _talk(world, "Received 20000 from Amit")
    r = await mira("put it on my credit card please")
    assert r["draft"]["fields"]["amount_minor"] == 2_000_000 and not r["draft"]["fields"]["payment_account"]


async def test_an_off_topic_question_is_forgotten_once_work_goes_on(world, fake_ai):
    mira, _ = await _talk(world, "Paid 500 for petrol", "what is the weather today?", "cash", "yes")
    assert mira.last["kind"] == "done", mira.last["reply"]
    r = await mira("paid 200 for petrol, cash")
    assert r["kind"] == "confirm" and r["draft"]["fields"]["amount_minor"] == 20_000


async def test_one_name_for_another(world):
    mira, _ = await _talk(world, "Paid 800 to Rajesh for petrol, cash")
    assert (await mira("Rajesh nahi Suresh"))["draft"]["fields"]["counterparty"] == "Suresh"
    mira, _ = await _talk(world, "Paid 1000 for petrol")
    assert "Cash" in (await mira("HDFC Bank se nahi, cash se"))["draft"]["fields"]["payment_account"]["name"]


@pytest.mark.parametrize(("text", "kind"), [("राजेश से 10000 लेना बाकी है", "invoice"), ("सुरेश का 5000 उधार है", "bill")])
async def test_owed_is_not_paid(world, text, kind):
    assert (await _talk(world, text))[1]["kind"] == kind


async def test_the_shop_is_not_a_person(world):
    _, draft = await _talk(world, "दुकान का किराया 12000 दिया कैश से")
    assert draft["fields"]["counterparty"] is None and draft["fields"]["amount_minor"] == 1_200_000


@pytest.mark.parametrize(("text", "expected"), [
    ("paid 500 last month", date(2026, 2, 28)), ("पिछले महीने 500 दिया", date(2026, 2, 28)), ("pichle hafte 500 diya", date(2026, 3, 24)),
    ("paid 500 today for last month's rent", date(2026, 3, 31)), ("pichle mahine ka kiraya 500 diya", None), ("paid 500 rent for last month", None),
])
def test_last_month_is_a_date_only_when_it_says_when(text, expected):
    found = parse_date(text, today=date(2026, 3, 31))
    assert (found.value if found.explicit else None) == expected


def test_last_year_from_a_leap_day():
    assert parse_date("paid 500 last year", today=date(2028, 2, 29)).value == date(2027, 2, 28)
    assert parse_date("paid 500 last month", today=date(2027, 1, 15)).value == date(2026, 12, 15)


async def test_a_draft_is_not_money_paid(world):
    mira, _ = await _talk(world, "paid 3000 to Anil", "bank", "later")
    r = (await mira("what did I pay Anil?"))["reply"]
    assert "no saved entry for Anil" in r and "1 draft" in r


async def test_the_same_again_last_month_is_an_entry_not_a_question(world, fake_ai):
    mira, _ = await _talk(world, "दुकान का किराया 12000 दिया कैश से", "हाँ")
    fake_ai.chat_output = {"kind": "needs_chat", "text": "पिछले महीने भी ₹12,000 का दुकान का किराया कैश से दिया था, wahi wahi?"}
    r = await mira("पिछले महीने भी यही दिया था")
    fields = r["draft"]["fields"]
    assert r["kind"] == "confirm" and fields["amount_minor"] == 1_200_000 and fields["entry_date"][:7] < today_ist().isoformat()[:7]


@pytest.mark.parametrize("text", ["usne 200 wapas kiye", "उसने 200 वापस किए", "Kavita ne 200 lauta diye"])
async def test_money_given_back_comes_in(world, text):
    mira, _ = await _talk(world, "Kavita ko 2500 diye petrol ke liye, cash", text)
    assert mira.last["draft"]["kind"] == "income" and mira.last["draft"]["fields"]["amount_minor"] == 20_000


async def test_rent_in_hindi_is_business(world):
    mira, _ = await _talk(world, "दुकान का किराया 12000 दिया कैश से", "हाँ", "किराया कितना हुआ?")
    assert "₹12,000" in mira.last["reply"], mira.last["reply"]


@pytest.mark.parametrize(("hinted", "plain", "kept"), [
    ("Yes, record it.", "", False), ("Kotak", "Shelingebum", False), ("Kotak", "Kotuk", True), ("Mira", "Meera", True), ("Yes", "हाँ", True)])
def test_a_noise_is_not_an_answer(hinted, plain, kept):
    assert ingest.only_hints(hinted, ["Mira", "Yes, record it", "Kotak"])
    assert ingest.agrees(hinted, plain) is kept


def test_real_words_are_heard_once():
    assert not ingest.only_hints("Paid Kotak 500", ["Mira", "Kotak"]) and not ingest.only_hints("", ["Mira"])


async def test_noise_while_mira_waits_does_not_record_and_her_name_is_never_a_hint(world, monkeypatch):
    founder = await world.founder()
    asked: list[list[str] | None] = []

    async def noise(_audio, *, mime, language="unknown", mode="codemix", keyterms=None):
        asked.append(keyterms)
        return Transcript(keyterms[0] if keyterms else "", "en-IN")
    monkeypatch.setattr(world.container, "ai", SimpleNamespace(available=True, transcribe=noise))
    clip = {"audio": ("a.wav", pcm16_to_wav(b"\x00\x01" * 16_000), "audio/wav")}
    for path, data in (("/assistant/turn/voice", {}), ("/assistant/transcribe", {"wake": "true"})):
        res = await founder.client.post(f"/api/v1{path}", files=clip, data=data, headers=founder._headers())
        assert res.status_code == 422 and res.json()["error"]["code"] == "empty_transcript", res.text
    assert asked[0] and asked[1:] == [None, None]  # with hints, then without; the wake check never has any
