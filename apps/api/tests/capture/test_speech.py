"""How Mira's lines are written for the voice, and which voice says them."""

from __future__ import annotations

import re

from koshai.ai.sarvam import DEFAULT_SPEAKER
from koshai.modules.assistant.phrases import _P
from koshai.modules.capture.languages import LANGUAGES
from koshai.modules.capture.speech import _HINDI, for_voice, voice_for


def test_hindi_words_are_written_in_hindi_letters() -> None:
    assert for_voice("Maine doosri entry nahi banayi. Journal mein use kholkar Reverse entry dabaiye.", "hi-IN") == \
        "मैंने दूसरी entry नहीं बनाई। Journal में उसे खोलकर Reverse entry दबाइए।"
    assert for_voice("Main aapki kya madad kar sakti hoon?", "hi-IN") == "मैं आपकी क्या मदद कर सकती हूँ?"
    assert for_voice("Ramesh ko petrol ke liye 2500.50 rupees cash se diye. Save kar doon?", "hi-IN") == \
        "Ramesh को petrol के लिए 2500.50 rupees cash से दिए। Save कर दूँ?"


def test_english_and_names_are_left_alone() -> None:
    for text in ("You have 1 overdue invoice, 420000 rupees in all.", "Use the main page to do this.", "Tax is due on 20 January.", "Meridian Cafes: 420000 rupees"):
        assert for_voice(text, "hi-IN") == text
    assert "Main Street Traders" in for_voice("Yeh paise Main Street Traders ko diye.", "hi-IN")
    assert for_voice("Maine kiya", "en-IN") == "Maine kiya"


def test_every_hinglish_line_of_hers_is_covered() -> None:
    """A new line with an unknown Hindi word shows up here, not in someone's ear."""
    english = set("""a about about accha act ad add advance advances agent ago already am amount an and answers api approval ask attach books box boxes brand budget button
        by calendar cancel cancelled capture card cards cash category chat check claim claims company compliance confirm conversation correct cost customer dashboard date details
        device draft drafts due dues email employee english entry entries error example expense field file form gst high home i id in inc income intelligence invoice invoices it item
        journal later law limit line link list log look mail manage may memory microphone minute minutes mira money month more my name new no notice number of off ok on open option
        options or owner page payable paperclip pay payment payments payroll payslips percent period photo phone press print private process profit question questions read ready
        reason receipt record reject reminder report repository request reset return reverse reviewer right role rules runway salary save saved screen see security send serial service
        set share skip small sorry status sticker system tax tds team text that topic total transfer type under understand undo upload vendor voice warranty workspace write yes your
        rupees rate rates rent account business delete digits flag model""".split())
    either = {"ban", "band", "bas", "de", "di", "din", "hi", "do", "galat", "galti", "hue", "is", "ise", "ja", "jod", "le", "main", "mil", "na", "par", "tab", "the", "to", "us", "use", "ya"}
    unknown = {w for _, line in _P.values() for w in re.findall(r"[a-z']+", re.sub(r"\{.*?\}", " ", line).lower())} - english - either - set(_HINDI)
    assert not unknown, " ".join(sorted(unknown))


def test_mira_has_a_womans_voice_wherever_sarvam_has_one() -> None:
    assert voice_for("hi-IN") == "simran_enhi_customer" and voice_for("en-IN") == "simran_en_customer"
    assert voice_for("en-IN", "aparna") == "aparna_en_companion" and voice_for("hi-IN", "someone else") == "simran_enhi_customer"
    women = {"simran", "aparna", "roopa", "nila", "bindu", "ishita", "pooja", "sahana", "anagha", "ipsita"}     # each one measured, docs/VOICE.md
    voices = [voice_for(code) for code in ("en-IN", "hi-IN", *LANGUAGES) if code != "pa-IN"]     # Sarvam's Punjabi voices are all men
    assert len(voices) == 10 and all(v and v.split("_")[0] in women for v in voices), voices
    assert DEFAULT_SPEAKER.split("_")[0] in women
    lines = " ".join(x for pair in _P.values() for x in pair)
    assert not re.search(r"(?i)\b(?:sakta|karta|chahta|deta|dunga|karunga|lunga|dilaunga|sunaunga)\b(?! hai)", lines.replace("nahi kiya ja sakta", "").replace("nahi ho sakta", ""))
