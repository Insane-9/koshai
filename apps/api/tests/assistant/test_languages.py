"""Bengali, Tamil, Telugu and Marathi: what must never go wrong when a translator stands between a person and their books."""

from __future__ import annotations

import pytest

from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import Transcript
from koshai.modules.capture import languages as lang
from koshai.modules.capture.nlu import numbers
from tests.assistant.conftest import Chat


@pytest.mark.parametrize(("text", "extra", "code"), [
    ("রমেশকে ৫০০০ টাকা দিয়েছি", {}, "bn-IN"), ("HDFC-ல இருந்து 5000 கொடுத்தேன்", {}, "ta-IN"), ("రమేష్‌కి 5000 ఇచ్చాను", {}, "te-IN"),
    ("खुर्च्यांसाठी 5000 रुपये दिले", {}, "mr-IN"), ("रमेश को 5000 रुपये दिए", {}, None), ("रमेश को 5000 रुपये दिए", {"hint": "mr-IN", "previous": "mr-IN"}, None),
    ("हो", {"previous": "mr-IN"}, "mr-IN"), ("हो", {}, None), ("Paid 5000 to Ramesh", {"chosen": "ta-IN"}, None), ("ramesh ku 5000 kuduthen", {"chosen": "ta-IN"}, "ta-IN"),
    ("ramesh ku 5000 kuduthen", {}, None), ("ರಮೇಶ್‌ಗೆ 5000 ಕೊಟ್ಟೆ", {}, "kn-IN"), ("HDFC", {"chosen": "ta-IN"}, None)])
def test_which_language(text, extra, code):
    assert lang.detect(text, **extra) == code


@pytest.mark.parametrize(("code", "text", "means"), [
    ("mr-IN", "सेव्ह करू नको", "no"), ("mr-IN", "हो, सेव्ह करा", "yes"), ("mr-IN", "रद्द करा", "cancel it"), ("mr-IN", "आठवत नाही", "I don't remember"),
    ("ta-IN", "save பண்ணாதே", "no"), ("ta-IN", "ஆமாம், சேமி", "yes"), ("ta-IN", "வேண்டாம்", "no"), ("ta-IN", "ரத்து செய்", "cancel it"),
    ("te-IN", "సేవ్ చేయకు", "no"), ("te-IN", "అవును, సేవ్ చేయి", "yes"), ("te-IN", "గుర్తు లేదు", "I don't remember"),
    ("bn-IN", "সেভ করো না", "no"), ("bn-IN", "হ্যাঁ, সেভ করো", "yes"), ("bn-IN", "বাতিল করো", "cancel it"), ("bn-IN", "ঠিক আছে", "yes"),
    ("bn-IN", "হ্যাঁ, কিন্তু ৬০০০", None), ("ta-IN", "ரமேஷுக்கு வேண்டாம்", None), ("bn-IN", "বাতিল করো না", None)])
def test_yes_and_no_come_from_the_language_itself(code, text, means):
    assert lang.steer(text, code) == means


def test_every_button_says_what_its_english_says():
    for code, language in lang.LANGUAGES.items():
        for english, means in (("Yes, save it", "yes"), ("Yes", "yes"), ("No", "no"), ("Cancel entry", "cancel it"), ("I don't remember", "I don't remember")):
            assert lang.steer(language.buttons[english], code) == means, (code, english)


def test_figures_must_survive():
    assert lang.figures_kept("৫০০০ টাকা", "5,000 rupees")
    assert lang.figures_kept("5 ஆயிரம்", "5 thousand rupees") and lang.figures_kept("5 ஆயிரம்", "Rs 5000")
    assert not lang.figures_kept("5000 ரூபாய்", "500 rupees")
    assert not lang.figures_kept("50 ரூபாய்", "5000 rupees")
    assert not lang.figures_kept("5000 आणि 200", "5000 rupees")


@pytest.mark.parametrize(("text", "minor"), [("one and a half thousand rupees", 1_500_00), ("two and a half lakhs rupees", 2_50_000_00), ("One and a half lakh rupees were given", 1_50_000_00), ("3 and a half crore", 3_50_00_000_00)])
def test_and_a_half(text, minor):
    assert [a.minor for a in numbers.find_amounts(text)] == [minor]


async def test_an_entry_from_start_to_finish_in_tamil(world, fake_ai):
    founder = await world.founder()
    chat = Chat(founder)
    said = "அலுவலக நாற்காலிகளுக்கு HDFC-ல இருந்து 5000 ரூபாய் கொடுத்தேன்"
    fake_ai.translations[said] = "Paid 5000 rupees for office chairs from bank"
    out = await chat(said)
    assert out["draft"]["fields"]["amount_minor"] == 5_000_00
    assert out["reply"].startswith("«ta»") and out["speech"]["language"] == "ta-IN"
    for _ in range(4):
        if out["kind"] == "confirm":
            break
        out = await chat(out["options"][0]["label"], choice=out["options"][0]["value"])
        assert out["speech"]["language"] == "ta-IN", "pressing an English label keeps the language"
    assert out["kind"] == "confirm" and "5,000" in out["reply"]
    assert out["quick_replies"][0] == {"label": "ஆமாம், சேமி", "text": "Yes, save it"}
    out = await chat("save பண்ணாதே")
    assert out["kind"] == "ask" and out["draft"]["status"] not in ("posted", "approved")
    out = await chat("ஆமாம்")
    assert not [c for c in fake_ai.calls if c[0] == "translate" and c[1]["text"] == "ஆமாம்"], "a yes is never sent to a model"


async def test_speech_picks_the_language_by_itself(world, fake_ai):
    """No setting touched: each spoken message is answered in the language it was spoken in."""
    founder = await world.founder()
    session = None
    for text, heard, english, code in (
            ("रमेशला 5000 रुपये दिले", "mr-IN", "Gave Ramesh 5000 rupees", "mr-IN"), ("How much cash do I have?", "en-IN", None, "en-IN"),
            ("ரமேஷுக்கு 700 கொடுத்தேன்", "ta-IN", "Gave Ramesh 700 rupees", "ta-IN"), ("मेरे पास कितना कैश है", "hi-IN", None, "hi-IN"),
            ("আমার কত টাকা আছে", "bn-IN", "How much money do I have?", "bn-IN"), ("నా దగ్గర ఎంత డబ్బు ఉంది", "te-IN", "How much money do I have?", "te-IN")):
        fake_ai.transcript = Transcript(text, heard, 0.95, "r")
        if english:
            fake_ai.translations[text] = english
        out = await founder.post("/assistant/turn/voice", files={"audio": ("a.wav", pcm16_to_wav(b"\x01\x00" * 16_000), "audio/wav")}, data={"session_id": session} if session else {})
        assert out.status_code == 200, out.text
        session = out.json()["session_id"]
        assert out.json()["speech"]["language"] == code, text
        assert out.json()["transcript"] == text


async def test_a_lost_figure_is_asked_again(world, fake_ai):
    chat = Chat(await world.founder())
    fake_ai.translations["রমেশকে 5000 টাকা দিয়েছি"] = "I gave Ramesh 500 rupees"
    out = await chat("রমেশকে ৫০০০ টাকা দিয়েছি")
    assert out["draft"] is None and "1500" in out["reply"] and out["kind"] == "ask"


async def test_a_translated_yes_is_not_a_yes(world, fake_ai):
    chat = Chat(await world.founder())
    fake_ai.translations["वाचवू नको बरं का"] = "Yes, save it"
    out = await chat("वाचवू नको बरं का")
    assert out["reply"] == lang.LANGUAGES["mr-IN"].says["yes_or_no"]


async def test_a_reply_that_loses_its_figure_stays_in_english(fake_ai):
    fake_ai.translations["You have ₹5,000.00 in the bank."] = "உங்களிடம் ₹500.00 உள்ளது."
    assert await lang.from_english(fake_ai, "org", "You have ₹5,000.00 in the bank.", "ta-IN") == "You have ₹5,000.00 in the bank."


async def test_other_languages_and_no_key_are_said_plainly(world, fake_ai):
    chat = Chat(await world.founder())
    assert "Kannada" in (await chat("ರಮೇಶ್‌ಗೆ 5000 ಕೊಟ್ಟೆ"))["reply"]
    fake_ai.available = False
    assert (await chat("ரமேஷுக்கு 5000 கொடுத்தேன்"))["reply"] == lang.LANGUAGES["ta-IN"].says["offline"]


async def test_the_chosen_language_wins(world, fake_ai):
    chat = Chat(await world.founder())
    out = await chat("How much cash do I have?", language="te-IN")
    assert out["speech"]["language"] == "te-IN"
    out = await chat("How much cash do I have?", language="en-IN")
    assert out["speech"]["language"] == "en-IN" and "«" not in out["reply"]


async def test_forms_and_quick_entries_understand_it_too(world, fake_ai):
    founder = await world.founder()
    fake_ai.translations["రమేష్‌కి 5000 రూపాయలు".replace("\u200c", "")] = "5000 rupees to Ramesh"
    out = await founder.ok("post", "/assistant/fill", {"text": "రమేష్‌కి 5000 రూపాయలు", "form": "Pay", "fields": [{"name": "amount", "label": "Amount", "kind": "money"}]})
    assert out["values"]["amount"] == 5_000_00 and out["said"] == "రమేష్‌కి 5000 రూపాయలు"


async def test_words_the_model_hands_back_are_asked_again(fake_ai):
    fake_ai.translations["वाचवू नको बरं का"] = "वाचवू नको बरं का"
    assert (await lang.to_english(fake_ai, "org", "वाचवू नको बरं का", "mr-IN")).problem == "again"
