"""Deterministic Indian amount parsing.

The model never decides money: every amount in a capture draft is produced here, from the
literal transcript, with integer paise and exact ``Decimal`` arithmetic.

Understands digits ("₹4,999.50", "12,50,000", "2.5k", "1.2 cr", "5L"), Hindi number words in
Latin and Devanagari script ("do lakh pachees hazaar", "साढ़े तीन हज़ार"), the Hindi fraction
words (dedh 1.5, dhai/adhai 2.5, sawa +¼, paune −¼, saade +½), English words ("fifteen
hundred", "one lakh twenty thousand") and the colloquial pair form ("twelve fifty" = 1,250),
freely mixed inside one sentence.

It also knows what is NOT money: phone numbers, dates and times, invoice / order / account
numbers, HSN codes, percentages, quantities ("5 kg"), ordinals. And it flags phrases that are
genuinely ambiguous ("ek do hazar", "10-15 hazar", a bare "dedh") instead of guessing.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from koshai.core.money import MAX_MINOR
from koshai.modules.capture.nlu import dates
from koshai.modules.capture.nlu.words import (
    CURRENCY_WORDS,
    DIGIT_SUFFIX_SCALES,
    ENGLISH_NUMBER_WORDS,
    ENGLISH_ONES,
    ENGLISH_TENS,
    FRACTION_MODIFIERS,
    FRACTION_VALUES,
    PAISE_WORDS,
    PERCENT_WORDS,
    SAWA,
    SCALES,
    UNITS,
    WEAK_WORDS,
    fold,
    lower_same_length,
)

_W = r"A-Za-z\u0900-\u0963\u0966-\u097f"
_TOKEN = re.compile(rf"(?P<num>\d+(?:,\d+)*(?:\.\d+)?)|(?P<word>[{_W}]+)|(?P<sym>₹|/-|\S)")
_INDIAN_GROUPS = re.compile(r"\d{1,2}(?:,\d{2})*,\d{3}")
_WESTERN_GROUPS = re.compile(r"\d{1,3}(?:,\d{3})+")
_PHONE = re.compile(r"(?<![\d.,₹])(?:\+?91[\s-]?|0)?[6-9]\d{4}[\s-]?\d{5}(?![\d]|[.,]\d)")

_ID_MARKERS = frozenset("no number num nambar nmbr id code ending sankhya नंबर नम्बर संख्या क्रमांक".split())
_ID_STRONG = frozenset("hsn sac otp pin pincode phone mobile mob contact whatsapp pnr utr aadhaar aadhar uan imei "
                       "ph tel fax फोन मोबाइल".split())
_ID_LONG = frozenset("account ac acct card cheque check chq utr txn transaction ref reference order invoice inv bill "
                     "po challan ticket policy folio voucher receipt gstin pan खाता".split())
_ID_SOFT = frozenset("invoice inv order po challan ticket voucher receipt cheque check chq".split())
_PLACE = frozenset("room flat table seat gate plot sector block floor platform house shop road lane nh phase ward "
                   "coach bay tower wing unit kamra".split())
_YEAR_CUES = frozenset("fy year saal sal ay since वर्ष साल".split())
_QUANTITY_UNITS = frozenset(
    "kg kgs kilo kilos gm gms gram grams g litre litres liter liters ltr ltrs ml km kms meter meters metre metres cm mm "
    "ft feet foot inch inches pcs pc piece pieces nos units unit items item boxes box packets packet bags bag dozen "
    "darjan people persons person log logon employees staff members guests days day din dino dinon weeks week hafte "
    "hafta months month mahine mahina mahino years year saal hours hour hrs hr ghante ghanta minutes minute mins min "
    "nights night raat times baar bar x cups cup plates plate bottles bottle seats tickets copies copy pages gb mb tb "
    "users licences licenses rooms tables chairs laptops phones sheets rolls sets pairs trips rides shares "
    "किलो लीटर दिन महीने साल घंटे लोग बार".split())
_TOTAL_CUES = frozenset("total kul grand overall altogether net final कुल टोटल".split())
_CONNECTORS = frozenset("to se ya or - – — से या".split())
_AND = frozenset({"and"})
_ARTICLES = frozenset({"a", "an"})


@dataclass(frozen=True, slots=True)
class AmountMatch:
    minor: int  # paise
    start: int
    end: int
    text: str
    confidence: float
    currency_marked: bool = False
    scaled: bool = False  # had lakh / hazar / k / crore ...
    ambiguous: bool = False
    reason: str | None = None
    alternatives: tuple[int, ...] = ()  # every plausible reading in paise (when ambiguous)
    total_cue: bool = False


@dataclass(frozen=True, slots=True)
class PercentMatch:
    bps: int
    start: int
    end: int
    text: str


@dataclass(frozen=True, slots=True)
class AmountResult:
    """The single amount of a sentence — or an honest "I cannot tell"."""

    minor: int | None
    confidence: float
    match: AmountMatch | None = None
    ambiguous: bool = False
    reason: str | None = None
    options: tuple[int, ...] = ()
    candidates: tuple[AmountMatch, ...] = ()


@dataclass(slots=True)
class _Tok:
    kind: str  # num | word | sym
    text: str  # folded
    start: int
    end: int


@dataclass(slots=True)
class _Phrase:
    value: Decimal
    first: int  # token index
    last: int  # token index (inclusive)
    start: int
    end: int
    scaled: bool = False
    fraction: bool = False
    digits: bool = False
    words: int = 0
    weak_only: bool = True
    implicit_one: bool = False
    colloquial: bool = False
    malformed: bool = False
    lead: Decimal | None = None  # first coefficient (for the "ek do hazar" idiom)
    scale_of_last_group: int = 1
    currency: bool = False
    notes: list[str] = field(default_factory=list)


def _tokens(low: str) -> list[_Tok]:
    out: list[_Tok] = []
    for m in _TOKEN.finditer(low):
        kind = m.lastgroup or "sym"
        text = m.group(0)
        out.append(_Tok(kind, fold(text) if kind == "word" else text, m.start(), m.end()))
    return out


def _digits(text: str) -> tuple[Decimal, bool] | None:
    """Value of a digit literal and whether its comma grouping is malformed."""
    whole = text.split(".", 1)[0]
    malformed = "," in whole and not (_INDIAN_GROUPS.fullmatch(whole) or _WESTERN_GROUPS.fullmatch(whole))
    try:
        return Decimal(text.replace(",", "")), malformed
    except InvalidOperation:
        return None


_AND_A_HALF = re.compile(r"\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)\s+and\s+a\s+half(?=\s+(?:hundred|thousand|lakhs?|lacs?|crores?|million)\b)", re.IGNORECASE)
_SMALL = {w: str(i) for i, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}


def _with_halves(text: str) -> str:
    """"One and a half thousand" -> "1.5 thousand", padded so every position in the text stays where it was."""
    return _AND_A_HALF.sub(lambda m: f"{_SMALL.get(m[1].lower(), m[1])}.5".ljust(len(m[0])), text)


class _Parser:
    def __init__(self, text: str, today: date | None) -> None:
        self.text = text
        self.low = _with_halves(lower_same_length(text))
        self.toks = _tokens(self.low)
        self.blocked = dates.non_amount_spans(text, today=today)
        self.phones = [(m.start(), m.end()) for m in _PHONE.finditer(self.low)]

    # --- token helpers ---------------------------------------------------------------

    def tok(self, i: int) -> _Tok | None:
        return self.toks[i] if 0 <= i < len(self.toks) else None

    def word(self, i: int) -> str | None:
        t = self.tok(i)
        return t.text if t is not None and t.kind == "word" else None

    def attached(self, i: int, j: int) -> bool:
        a, b = self.tok(i), self.tok(j)
        return a is not None and b is not None and a.end == b.start

    def _compound(self, i: int) -> bool:
        """A digit run glued to other characters ("INV-2024-0042", "12/03", "5:30", "A12") is not a number."""
        t = self.toks[i]
        before = self.low[t.start - 1] if t.start > 0 else " "
        before2 = self.low[t.start - 2] if t.start > 1 else " "
        after = self.low[t.end] if t.end < len(self.low) else " "
        after2 = self.low[t.end + 1] if t.end + 1 < len(self.low) else " "
        if before == "#" or (before in "-/:_." and before2.isalnum()):
            if before == "-" and before2.isdigit() and self._range_tail(i):
                return False  # the "15 hazar" of "10-15 hazar"
            prev = self.tok(i - 2) if before == "." else None
            return not (prev is not None and prev.kind == "word" and prev.text in CURRENCY_WORDS)  # "Rs.500"
        if after in "-/:_" and after2.isalnum():
            nxt = self.tok(i + 2)
            return not (after == "-" and nxt is not None and nxt.kind == "num" and nxt.start == t.end + 1
                        and self._range_tail(i + 2))
        if after == "." and after2.isdigit():
            return True
        prev_tok = self.tok(i - 1)
        if prev_tok is not None and prev_tok.kind == "word" and prev_tok.end == t.start:
            return prev_tok.text not in CURRENCY_WORDS  # "rs500" is fine, "xx1234" is not
        return False

    def _range_tail(self, i: int) -> bool:
        """Is the number at token i followed by a scale or currency word ("10-15 hazar", "10-15 rupaye")?"""
        after = self.tok(i + 1)
        end = self.toks[i].end
        if after is None or (end < len(self.low) and self.low[end] in "-/:_"):
            return False
        return after.text in SCALES or after.text in DIGIT_SUFFIX_SCALES or after.text in CURRENCY_WORDS or after.text == "/-"

    def _scale_at(self, i: int, *, after_digits: bool) -> int | None:
        w = self.word(i)
        if w is None:
            return None
        if w in SCALES:
            return SCALES[w]
        if after_digits and w in DIGIT_SUFFIX_SCALES:
            glued = self.attached(i - 1, i)
            if w == "l":  # "5L" / "5 L" is lakh; a spaced lower-case "5 l" could be litres
                original = self.text[self.toks[i].start]
                return DIGIT_SUFFIX_SCALES[w] if glued or original == "L" else None
            nxt = self.tok(i + 1)
            if w == "cr" and nxt is not None and nxt.kind == "word" and not glued and nxt.text in ("note", "notes"):
                return None
            return DIGIT_SUFFIX_SCALES[w]
        return None

    # --- grammar ---------------------------------------------------------------------

    def _english(self, i: int) -> tuple[int, int] | None:
        """An English number 0..99 starting at token i -> (value, next index)."""
        w = self.word(i)
        if w is None or w not in ENGLISH_NUMBER_WORDS:
            return None
        value = UNITS[w]
        j = i + 1
        if w in ENGLISH_TENS:
            k = j + 1 if (self.tok(j) is not None and self.toks[j].text == "-") else j
            nxt = self.word(k)
            if nxt in ENGLISH_ONES:
                return value + UNITS[nxt], k + 1
        return value, j

    def _coefficient(self, i: int, phrase: _Phrase) -> tuple[Decimal, int] | None:
        t = self.tok(i)
        if t is None:
            return None
        if t.kind == "num":
            return self._plain_coefficient(i, phrase)
        if t.kind != "word":
            return None
        w = t.text
        if w in FRACTION_MODIFIERS:
            delta = FRACTION_MODIFIERS[w]
            inner = self._plain_coefficient(i + 1, phrase)
            if inner is not None and inner[0] == inner[0].to_integral_value() and inner[0] >= 1:
                phrase.fraction = True
                phrase.weak_only = False
                phrase.words += 1
                return inner[0] + delta, inner[1]
            if self._scale_at(i + 1, after_digits=False) is not None and (w in SAWA or delta < 0):
                phrase.fraction = True  # "sawa lakh" = 1.25 lakh, "paune lakh" = 0.75 lakh
                phrase.weak_only = False
                phrase.words += 1
                return Decimal(1) + delta, i + 1
            return None
        if w in FRACTION_VALUES:
            value = FRACTION_VALUES[w]
            j = i + 1
            if value < 1:  # "aadha lakh", "half a lakh" — only meaningful in front of a scale
                if self.word(j) in _ARTICLES:
                    j += 1
                if self._scale_at(j, after_digits=False) is None:
                    return None
            phrase.fraction = True
            phrase.weak_only = False
            phrase.words += 1
            return value, j
        return self._plain_coefficient(i, phrase)

    def _plain_coefficient(self, i: int, phrase: _Phrase) -> tuple[Decimal, int] | None:
        t = self.tok(i)
        if t is None:
            return None
        if t.kind == "num":
            if self._compound(i):
                return None
            parsed = _digits(t.text)
            if parsed is None:
                return None
            nxt = self.tok(i + 1)
            if nxt is not None and nxt.kind == "word" and self.attached(i, i + 1) and not (
                    nxt.text in SCALES or nxt.text in DIGIT_SUFFIX_SCALES or nxt.text in CURRENCY_WORDS
                    or nxt.text in PAISE_WORDS):
                return None  # "5kg", "3rd", "4g", "12b"
            if t.text.startswith("0") and "." not in t.text and len(t.text) > 1:
                return None  # leading zeros: a code, not a quantity of money
            phrase.digits = True
            phrase.weak_only = False
            phrase.malformed = phrase.malformed or parsed[1]
            return parsed[0], i + 1
        if t.kind != "word":
            return None
        w = t.text
        english = self._english(i)
        if english is not None:
            value, j = english
            phrase.words += j - i
            if w not in WEAK_WORDS or j - i > 1:
                phrase.weak_only = False
            # Colloquial pair: "twelve fifty" = 1,250, "four ninety nine" = 499.
            second = self._english(j)
            if (1 <= value <= 99 and second is not None and 10 <= second[0] <= 99
                    and self._scale_at(second[1], after_digits=False) is None
                    and self._scale_at(j, after_digits=False) is None):
                phrase.colloquial = True
                phrase.weak_only = False
                phrase.words += second[1] - j
                return Decimal(value * 100 + second[0]), second[1]
            return Decimal(value), j
        if w in UNITS:
            if w in ("saath", "sath") and self.word(i - 1) in ("ke", "k", "के"):
                return None  # "Ramesh ke saath" = with Ramesh, not sixty
            phrase.words += 1
            if w not in WEAK_WORDS:
                phrase.weak_only = False
            return Decimal(UNITS[w]), i + 1
        return None

    def _group(self, i: int, phrase: _Phrase) -> tuple[Decimal, int, int] | None:
        """coefficient [sau|hundred] [hazar|lakh|crore|k|L|cr ...] -> (value, unit, next index)."""
        snapshot = (phrase.digits, phrase.weak_only, phrase.words, phrase.fraction, phrase.colloquial, phrase.malformed)
        coefficient = self._coefficient(i, phrase)
        after_digits = False
        if coefficient is None:
            (phrase.digits, phrase.weak_only, phrase.words, phrase.fraction, phrase.colloquial,
             phrase.malformed) = snapshot
            j = i
            if self.word(j) in _ARTICLES and self._scale_at(j + 1, after_digits=False) is not None:
                j += 1  # "a lakh", "a thousand"
            scale = self._scale_at(j, after_digits=False)
            if scale is None:
                return None
            value: Decimal = Decimal(1)
            phrase.implicit_one = True
            phrase.weak_only = False
        else:
            value, j = coefficient
            after_digits = self.toks[j - 1].kind == "num"
        unit = 1
        scale = self._scale_at(j, after_digits=after_digits)
        if scale == 100 and (value < 100 or value != value.to_integral_value()):
            value *= 100
            unit = 100
            phrase.scaled = True
            phrase.weak_only = False
            j += 1
            scale = self._scale_at(j, after_digits=False)
        if scale is not None and scale >= 1000:
            value *= scale
            unit = scale
            phrase.scaled = True
            phrase.weak_only = False
            j += 1
        if phrase.lead is None:
            phrase.lead = coefficient[0] if coefficient is not None else Decimal(1)
        return value, unit, j

    def _phrase(self, i: int) -> _Phrase | None:
        phrase = _Phrase(Decimal(0), i, i, self.toks[i].start, self.toks[i].end)
        group = self._group(i, phrase)
        if group is None:
            return None
        total, unit, j = group
        while unit > 1:
            k = j + 1 if self.word(j) in _AND else j
            probe = _Phrase(Decimal(0), k, k, 0, 0)
            nxt = self._group(k, probe)
            if nxt is None or nxt[0] >= unit or nxt[0] <= 0 or probe.implicit_one:
                break
            total += nxt[0]
            unit = nxt[1] if nxt[1] > 1 else 1
            j = nxt[2]
            phrase.digits = phrase.digits or probe.digits
            phrase.words += probe.words
            phrase.scaled = phrase.scaled or probe.scaled
            phrase.fraction = phrase.fraction or probe.fraction
            phrase.malformed = phrase.malformed or probe.malformed
        phrase.value = total
        phrase.last = j - 1
        phrase.end = self.toks[j - 1].end
        phrase.scale_of_last_group = unit
        return phrase

    # --- context ---------------------------------------------------------------------

    def _currency_before(self, i: int) -> int | None:
        """Index of the first token of a currency marker right before token i."""
        j = i - 1
        if self.tok(j) is not None and self.toks[j].text == "." and self.word(j - 1) in CURRENCY_WORDS:
            return j - 1
        t = self.tok(j)
        if t is not None and (t.text == "₹" or (t.kind == "word" and t.text in CURRENCY_WORDS)):
            return j
        return None

    def _currency_after(self, i: int) -> int | None:
        """Index of the last token of a currency marker right after token i."""
        t = self.tok(i + 1)
        if t is None:
            return None
        if t.text in ("/-", "₹") or (t.kind == "word" and t.text in CURRENCY_WORDS):
            return i + 2 if (self.tok(i + 2) is not None and self.toks[i + 2].text == "/-") else i + 1
        return None

    def _overlaps(self, spans: Sequence[tuple[int, int]], start: int, end: int) -> bool:
        return any(start < e and s < end for s, e in spans)

    def _previous_words(self, i: int, count: int) -> list[str]:
        out: list[str] = []
        j = i - 1
        while j >= 0 and len(out) < count:
            t = self.toks[j]
            if t.kind == "num":
                break
            if t.kind == "word":
                out.append(t.text)
            elif t.text == "#":
                out.append("#")
            j -= 1
        return out

    def _role(self, p: _Phrase) -> str:
        nxt = self.tok(p.last + 1)
        if nxt is not None and (nxt.text == "%" or (nxt.kind == "word" and nxt.text in PERCENT_WORDS)):
            return "percent"
        if self._overlaps(self.blocked, p.start, p.end):
            return "date"
        if p.currency:
            return "amount"
        if self._overlaps(self.phones, p.start, p.end):
            return "phone"
        before = self._previous_words(p.first, 3)
        integer = p.value == p.value.to_integral_value()
        plain_digits = p.digits and not p.scaled and p.words == 0 and integer
        if before and (before[0] in _ID_MARKERS or before[0] == "#" or before[0] in _ID_STRONG
                       or (len(before) > 1 and before[1] in _ID_STRONG and before[0] not in _QUANTITY_UNITS)):
            return "identifier"
        if plain_digits:
            digits = len(str(int(p.value)))
            grouped = "," in self.low[p.start:p.end]
            if digits >= 9 and not grouped:
                return "identifier"  # nobody dictates ₹10 crore as nine bare digits
            if digits >= 6 and not grouped and any(w in _ID_LONG for w in before[:2]):
                return "identifier"
            if before and before[0] in _PLACE:
                return "identifier"
            if digits == 4 and 1900 <= int(p.value) <= 2100 and before and (
                    before[0] in _YEAR_CUES or before[0] in dates.MONTHS):
                return "date"
        if nxt is not None and nxt.kind == "word" and nxt.text in _QUANTITY_UNITS and not p.scaled:
            return "quantity"
        return "amount"

    def _confidence(self, p: _Phrase) -> float:
        if p.currency:
            score = 0.97
        elif p.scaled:
            score = 0.93
        elif p.digits:
            score = 0.85 if p.value >= 100 else 0.55
        elif p.colloquial:
            score = 0.8
        elif p.words > 1:
            score = 0.75
        else:
            score = 0.5
        if p.implicit_one:
            score = min(score, 0.7)
        before = self._previous_words(p.first, 1)
        if before and before[0] in _ID_SOFT and p.digits and not p.scaled and not p.currency:
            score = min(score, 0.45)  # "invoice 4521": probably a number, possibly the amount
        return score

    # --- driver ----------------------------------------------------------------------

    def phrases(self) -> list[_Phrase]:
        out: list[_Phrase] = []
        i = 0
        while i < len(self.toks):
            t = self.toks[i]
            starts = t.kind == "num" or (t.kind == "word" and (
                t.text in UNITS or t.text in SCALES or t.text in FRACTION_VALUES or t.text in FRACTION_MODIFIERS
                or t.text in _ARTICLES))
            phrase = self._phrase(i) if starts else None
            if phrase is None:
                i += 1
                continue
            first = self._currency_before(phrase.first)
            last = self._currency_after(phrase.last)
            if first is not None:
                phrase.currency = True
                phrase.start = self.toks[first].start
            if last is not None:
                phrase.currency = True
                phrase.end = self.toks[last].end
                # "... rupaye 50 paise"
                paise = _Phrase(Decimal(0), last + 1, last + 1, 0, 0)
                part = self._plain_coefficient(last + 1, paise)
                if part is not None and self.word(part[1]) in PAISE_WORDS and 0 < part[0] < 100:
                    phrase.value += part[0] / 100
                    last = part[1]
                    phrase.end = self.toks[last].end
                phrase.last = max(phrase.last, last)
            elif self.word(phrase.last + 1) in PAISE_WORDS and not phrase.scaled and phrase.value < 100:
                phrase.value = phrase.value / 100  # "50 paise"
                phrase.currency = True
                phrase.last += 1
                phrase.end = self.toks[phrase.last].end
            out.append(phrase)
            i = phrase.last + 1
        return out

    def _match(self, p: _Phrase, *, ambiguous: bool = False, reason: str | None = None,
               alternatives: tuple[int, ...] = (), end: int | None = None, confidence: float | None = None
               ) -> AmountMatch | None:
        paise = p.value * 100
        if paise != paise.to_integral_value():
            ambiguous, reason = True, reason or "sub_paisa_precision"
            paise = paise.to_integral_value(rounding="ROUND_HALF_UP")
        minor = int(paise)
        if minor <= 0 or minor > MAX_MINOR:
            return None
        stop = end if end is not None else p.end
        cue = any(w in _TOTAL_CUES for w in self._previous_words(p.first, 2))
        return AmountMatch(minor=minor, start=p.start, end=stop, text=self.text[p.start:stop],
                           confidence=confidence if confidence is not None else self._confidence(p),
                           currency_marked=p.currency, scaled=p.scaled, ambiguous=ambiguous, reason=reason,
                           alternatives=alternatives, total_cue=cue)

    def amounts(self) -> list[AmountMatch]:
        phrases = [p for p in self.phrases() if self._role(p) == "amount"]
        out: list[AmountMatch] = []
        skip = False
        for index, p in enumerate(phrases):
            if skip:
                skip = False
                continue
            nxt = phrases[index + 1] if index + 1 < len(phrases) else None
            # Ranges and either/or: "10-15 hazar", "5 ya 6 lakh", and the idiom "ek do hazar".
            if nxt is not None:
                between = [t.text for t in self.toks[p.last + 1:nxt.first]]
                adjacent_idiom = (not between and not p.scaled and not p.currency and p.words == 1 and not p.digits
                                  and nxt.lead is not None and nxt.lead == p.value + 1 and nxt.scaled)
                connected = len(between) == 1 and between[0] in _CONNECTORS and (nxt.scaled or nxt.currency or p.currency)
                if adjacent_idiom or connected:
                    low_value = p.value
                    if not p.scaled and nxt.scaled and nxt.lead:
                        low_value = p.value * (nxt.value / nxt.lead) if nxt.value % nxt.lead == 0 else p.value
                    options = tuple(int(v * 100) for v in (low_value, nxt.value) if v * 100 == (v * 100).to_integral_value())
                    merged = _Phrase(low_value, p.first, nxt.last, p.start, nxt.end, scaled=True,
                                     currency=p.currency or nxt.currency)
                    match = self._match(merged, ambiguous=True, reason="range_or_alternatives", alternatives=options,
                                        confidence=0.3)
                    if match is not None:
                        out.append(match)
                        skip = True
                        continue
            if p.weak_only and not p.currency and not p.scaled and not p.fraction:
                continue  # "do", "das", "saath" on their own are words, not numbers
            if p.implicit_one and not p.currency:
                continue  # "thousand thanks", "sau baat"
            if p.malformed:
                match = self._match(p, ambiguous=True, reason="malformed_digit_grouping", confidence=0.3)
            elif p.fraction and not p.scaled and not p.currency:
                match = self._match(p, ambiguous=True, reason="fraction_without_unit", confidence=0.35)
            else:
                match = self._match(p)
            if match is not None:
                out.append(match)
        return out

    def percentages(self) -> list[PercentMatch]:
        out: list[PercentMatch] = []
        for p in self.phrases():
            if self._role(p) != "percent" or p.scaled or not 0 <= p.value <= 100:
                continue
            bps = p.value * 100
            if bps != bps.to_integral_value():
                continue
            end = self.toks[p.last + 1].end
            out.append(PercentMatch(int(bps), p.start, end, self.text[p.start:end]))
        return out


def find_amounts(text: str, *, today: date | None = None) -> list[AmountMatch]:
    """Every phrase in ``text`` that reads as an amount of money, in order of appearance."""
    return _Parser(text, today).amounts()


def find_percentages(text: str, *, today: date | None = None) -> list[PercentMatch]:
    return _Parser(text, today).percentages()


def parse_amount(text: str, *, today: date | None = None,
                 exclude: Sequence[tuple[int, int]] = ()) -> AmountResult:
    """The one amount this sentence is about, or ``minor=None`` with the reason and the options.

    ``exclude`` removes spans the caller has already explained (e.g. a stated tax amount).
    """
    found = [m for m in find_amounts(text, today=today)
             if not any(m.start < e and s < m.end for s, e in exclude)]
    candidates = tuple(found)
    if not found:
        return AmountResult(None, 0.0, reason="no_amount", candidates=candidates)
    cued = [m for m in found if m.total_cue and not m.ambiguous]
    if len({m.minor for m in cued}) == 1:
        best = max(cued, key=lambda m: m.confidence)
        return AmountResult(best.minor, best.confidence, best, candidates=candidates)
    strong = [m for m in found if m.confidence >= 0.8 and not m.ambiguous]
    pool = strong or found
    if any(m.ambiguous for m in pool):
        flagged = next(m for m in pool if m.ambiguous)
        options = flagged.alternatives or tuple(dict.fromkeys(m.minor for m in pool))
        return AmountResult(None, flagged.confidence, flagged, True, flagged.reason, options, candidates)
    values = list(dict.fromkeys(m.minor for m in pool))
    if len(values) > 1:
        return AmountResult(None, 0.3, None, True, "multiple_amounts", tuple(values), candidates)
    best = max(pool, key=lambda m: m.confidence)
    return AmountResult(best.minor, best.confidence, best, candidates=candidates)
