"""Talking to Mira the way people really do: short replies that point back, corrections, two languages in one conversation.

Modelled on real sessions that went wrong, with other names and figures. The first part runs without any model, so it holds
when Sarvam is slow or switched off. The second part checks what is taken from the model's reading of a longer reply.
"""

from __future__ import annotations

import struct

import pytest

from koshai.ai.audio import probe_duration, steady_clock
from koshai.ai.gateway import AIUnavailable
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
