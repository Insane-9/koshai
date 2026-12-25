"""Tell Mira your whole day: entries are only suggested, invented amounts are marked, and nothing is saved by listening."""

from __future__ import annotations

import json

import pytest

from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import AIError, Dictation
from koshai.modules.capture import day
from tests.capture.conftest import counts

WAV = pcm16_to_wav(b"\x01\x00" * 16_000 * 40)


def test_entries_are_read_from_whatever_came_back():
    assert day.read_entries('{"entries": ["Paid ₹500 to Ramesh", "", 7, "  Received  ₹200 "]}', "") == ["Paid ₹500 to Ramesh", "Received ₹200"]
    assert day.read_entries('```json\n{"entries": []}\n```', "Paid ₹500.") == []
    # No usable list: fall back to the sentences that hold money.
    assert day.read_entries("sorry", "Good morning. Paid ₹500 to Ramesh. It rained.") == ["Paid ₹500 to Ramesh."]
    assert day.read_entries(None, "") == []
    assert len(day.read_entries(json.dumps({"entries": [f"Paid ₹{i}" for i in range(1, 99)]}), "")) == day.MAX_ENTRIES


def test_an_amount_nobody_said_is_marked():
    got = day.check_amounts(["Paid ₹1,50,000 to AWS", "Paid ₹900 to Ramesh", "Met the bank manager"], "aws ko dedh lakh diya aur ramesh ko 500")
    assert [x["sure"] for x in got] == [True, False, False]


async def test_listening_saves_nothing(world, fake_ai):
    founder = await world.founder()
    fake_ai.dictation = Dictation("Paid ₹500 to Ramesh for tea. Received ₹2,000 from Asha.", "paid 500 to ramesh for tea received 2000 from asha",
                                  '{"entries": ["Paid ₹500 to Ramesh for tea", "Received ₹2,000 from Asha"]}')
    before = counts(world, founder.org_id)
    r = await founder.post("/capture/day", files={"audio": ("day.webm", WAV, "audio/webm")})
    assert r.status_code == 200, r.text
    assert [(e["text"], e["sure"]) for e in r.json()["entries"]] == [("Paid ₹500 to Ramesh for tea", True), ("Received ₹2,000 from Asha", True)]
    assert counts(world, founder.org_id) == before
    call = next(args for name, args in fake_ai.calls if name == "dictate")
    assert call["mime"] == "audio/wav" and round(call["seconds"]) == 40  # read from the bytes, not from what the browser claims


@pytest.mark.parametrize(("answer", "status"), [
    (Dictation("", ""), 422), (AIError("busy", retryable=True, code="timeout"), 503), (AIError("bad", code="invalid_audio"), 502)])
async def test_nothing_heard_and_failures(world, fake_ai, answer, status):
    founder = await world.founder()
    fake_ai.dictation = answer
    assert (await founder.post("/capture/day", files={"audio": ("a.wav", WAV, "audio/wav")})).status_code == status


async def test_too_long_and_not_audio_never_reach_sarvam(world, fake_ai):
    founder = await world.founder()
    long = pcm16_to_wav(b"\x00\x00" * 16_000 * 306)
    for data in (long, b"MZ not audio at all", b""):
        assert (await founder.post("/capture/day", files={"audio": ("a.wav", data, "audio/wav")})).status_code in (413, 415, 422)
    assert fake_ai.count("dictate") == 0
