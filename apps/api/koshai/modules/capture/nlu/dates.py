"""Deterministic date understanding for captured speech (English, Hindi, Hinglish).

Understands: explicit ISO and Indian day-first dates, "3rd March", "5 tarikh", aaj / kal /
parso (direction taken from tense words — "kal diya" is yesterday, "kal dena hai" is
tomorrow), yesterday / tomorrow, "last Friday", "3 din pehle". With no date in the text the
entry date is today in Asia/Kolkata.

Capture records what already happened, so a date that could be read either way resolves to
the past — and says so through a lower confidence and a ``note``.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from koshai.modules.capture.nlu.words import fold, lower_same_length, small_number

IST = ZoneInfo("Asia/Kolkata")
_W = r"A-Za-z\u0900-\u0963\u0966-\u097f"  # word characters we tokenise on (Latin + Devanagari incl. matras)


def today_ist(now: datetime | None = None) -> date:
    return (now or datetime.now(IST)).astimezone(IST).date()


@dataclass(frozen=True, slots=True)
class DateMatch:
    value: date
    start: int
    end: int
    text: str
    confidence: float
    explicit: bool = True
    note: str | None = None


_MONTHS: dict[str, int] = {}
for _number, _names in enumerate((
    "january jan janvari janwari जनवरी", "february feb farvari farwari फरवरी", "march mar मार्च",
    "april apr aprail अप्रैल", "may मई", "june jun joon जून", "july jul julai जुलाई",
    "august aug agast अगस्त", "september sep sept sitambar सितंबर सितम्बर", "october oct aktubar अक्टूबर अक्तूबर",
    "november nov navambar नवंबर नवम्बर", "december dec disambar दिसंबर दिसम्बर"), start=1):
    for _name in _names.split():
        _MONTHS[fold(_name)] = _number
MONTHS = _MONTHS  # public: month name (folded) -> month number
_MONTH_RE = "|".join(sorted((re.escape(m) for m in _MONTHS), key=len, reverse=True))

_WEEKDAYS: dict[str, int] = {}
for _number, _names in enumerate((
    "monday mon somvar somwar सोमवार", "tuesday tue tues mangalvar mangalwar मंगलवार",
    "wednesday wed budhvar budhwar बुधवार", "thursday thu thur thurs guruvar guruwar veervar brihaspativar गुरुवार बृहस्पतिवार",
    "friday fri shukravar shukrawar shukrvar शुक्रवार", "saturday sat shanivar shaniwar शनिवार",
    "sunday sun ravivar raviwar itvar itwar रविवार इतवार")):
    for _name in _names.split():
        _WEEKDAYS[fold(_name)] = _number
# "sat", "sun", "mon", "wed" ... are ambiguous alone; only full names or names with a cue match bare.
_WEEKDAY_FULL = {k for k in _WEEKDAYS if len(k) > 4}
_WEEKDAY_RE = "|".join(sorted((re.escape(w) for w in _WEEKDAYS), key=len, reverse=True))

_PAST = frozenset(
    "paid bought spent received got gave sent purchased sold was did deposited withdrew transferred credited debited "
    "tha thi kiya kiye kia diya diye dia liya gaya gayi gaye hua hui hue mila mile mili aaya aaye aayi bheja "
    "bheje kharida kharide becha beche bhara bhare chukaya nikala nikale chuka chuki "
    "था थी थे किया दिया दिए लिया गया गई हुआ हुई मिला मिले आया आए भेजा खरीदा बेचा भरा चुकाया निकाला".split())
_FUTURE = frozenset(
    "will shall due karunga karungi karenge karega karegi karna karni dena denge dunga dungi doonga hoga hogi "
    "aayega aayegi milega milenge jayega bhejunga bharna chukana tak baad dene deni "
    "करूंगा करूँगा करेंगे करेगा करना देना देने देनी देंगे दूंगा दूँगा होगा होगी आएगा मिलेगा तक बाद".split())

_TODAY = frozenset("today aaj aj आज".split())
_YESTERDAY = frozenset({"yesterday"})
_TOMORROW = frozenset({"tomorrow"})
_KAL = frozenset("kal kl कल".split())
_PARSO = frozenset("parso parson parsoon परसों".split())
_LAST = r"(?:last|past|previous|pichle|pichhle|pichla|gaye|beete|पिछले|पिछला)"
_NEXT = r"(?:next|coming|agle|agla|aane\s+wale|अगले|अगला)"
_TARIKH = r"(?:tarikh|tareekh|taarikh|tarik|तारीख|तारीख़)"

_ISO = re.compile(r"(?<![\d/.-])(\d{4})-(\d{1,2})-(\d{1,2})(?![\d/-])")
_DMY = re.compile(r"(?<![\d/.-])(\d{1,2})([/.-])(\d{1,2})\2(\d{4}|\d{2})(?![\d/-])")
_DM = re.compile(r"(?<![\d/.,-])(\d{1,2})/(\d{1,2})(?![\d/.,-])")
_DAY_MONTH = re.compile(
    rf"(?<![\d{_W}])(\d{{1,2}})(?:st|nd|rd|th)?\s*(?:of\s+)?({_MONTH_RE})(?![{_W}])(?:[\s,]+(\d{{4}})(?![\d,.]))?")
_MONTH_DAY = re.compile(
    rf"(?<![{_W}])({_MONTH_RE})\s+(\d{{1,2}})(?:st|nd|rd|th)?(?!\d|[,.]\d|\s*(?:k\b|lakh|hazar|thousand|crore|rupee|rs))"
    rf"(?:[\s,]+(\d{{4}})(?![\d,.]))?")
_TARIKH_RE = re.compile(rf"(?<![\d{_W}])(?:(\d{{1,2}})(?:st|nd|rd|th)?|([{_W}]+))\s+{_TARIKH}(?![{_W}])")
_ORDINAL = re.compile(rf"(?<![\d{_W}])(?:on\s+(?:the\s+)?)?(\d{{1,2}})(?:st|nd|rd|th)(?![{_W}])(?:\s+ko(?![{_W}]))?")
# "Paid the same last month". "Last month's rent" and "pichle mahine ka kiraya" only say what was paid for.
_LAST_PERIOD = re.compile(rf"(?<![{_W}])(?<!for )(?<!of ){_LAST}\s+(?:(month|mahin[ae]|mahiney|महीने|महीना)|(week|hafte?a?|हफ्ते|हफ़्ते|सप्ताह)|(year|saal|साल))"
                          rf"(?![{_W}'’])(?!\s+(?:ka|ki|ke|का|की|के)(?![{_W}]))")
_AGO = re.compile(rf"(?<![\d{_W}])(?:(\d{{1,3}})|([{_W}]+))\s+(?:days?|din|दिन)\s+(ago|back|pehle|pahle|pehele|पहले|baad|later|बाद)(?![{_W}])")
_DAY_BEFORE = re.compile(r"day\s+before\s+yesterday")
_DAY_AFTER = re.compile(r"day\s+after\s+tomorrow")
_WEEKDAY = re.compile(
    rf"(?<![{_W}])(?:({_LAST}|{_NEXT}|this|is|इस)\s+)?(?:on\s+)?({_WEEKDAY_RE})(?![{_W}])(?:\s+(?:ko|को)(?![{_W}]))?")
_WORD = re.compile(rf"[{_W}]+")

# Not dates, but numbers that are clock times — exported so the amount parser can skip them.
TIME_RE = re.compile(
    rf"(?<![\d{_W}])\d{{1,2}}(?::\d{{2}}){{1,2}}(?:\s*(?:am|pm|a\.m\.|p\.m\.))?(?![{_W}\d])"
    rf"|(?<![\d{_W}.,])\d{{1,2}}(?:\.\d{{2}})?\s*(?:am|pm|a\.m\.|p\.m\.|baje|bajey|बजे|o'?clock|hrs)(?![{_W}])")


def detect_tense(text: str) -> str | None:
    words = {fold(w) for w in _WORD.findall(lower_same_length(text))}
    past, future = bool(words & _PAST), bool(words & _FUTURE)
    if past == future:
        return None
    return "past" if past else "future"


def _safe(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _day_of_month(day: int, today: date, tense: str | None) -> date | None:
    """Most recent (or, for future tense, next) occurrence of a day-of-month."""
    if not 1 <= day <= 31:
        return None
    year, month = today.year, today.month
    for _ in range(14):
        if day <= calendar.monthrange(year, month)[1]:
            candidate = date(year, month, day)
            if (tense == "future" and candidate >= today) or (tense != "future" and candidate <= today):
                return candidate
        month += 1 if tense == "future" else -1
        if month == 0:
            year, month = year - 1, 12
        elif month == 13:
            year, month = year + 1, 1
    return None


def _yearless(day: int, month: int, today: date, tense: str | None) -> date | None:
    candidate = _safe(today.year, month, day)
    if candidate is None:
        return _safe(today.year - 1, month, day) or _safe(today.year + 1, month, day)
    if tense == "future":
        return candidate if candidate >= today else _safe(today.year + 1, month, day)
    return candidate if candidate <= today else (_safe(today.year - 1, month, day) or candidate)


def find_dates(text: str, *, today: date | None = None) -> list[DateMatch]:
    """Every date expression in ``text`` (sorted by position, overlaps resolved to the earliest/longest)."""
    today = today or today_ist()
    low = lower_same_length(text)
    tense = detect_tense(text)
    found: list[DateMatch] = []

    def add(match: re.Match[str], value: date | None, confidence: float, note: str | None = None) -> None:
        if value is not None:
            found.append(DateMatch(value, match.start(), match.end(), text[match.start():match.end()], confidence,
                                   True, note))

    for m in _ISO.finditer(low):
        add(m, _safe(int(m[1]), int(m[2]), int(m[3])), 0.99)
    for m in _DMY.finditer(low):
        first, second, year = int(m[1]), int(m[3]), int(m[4])
        year = year + 2000 if year < 100 else year
        if not 1990 <= year <= 2100:
            continue
        if second > 12 >= first:  # can only be month/day
            add(m, _safe(year, first, second), 0.7, "read_as_month_day")
        else:  # Indian convention: day first
            add(m, _safe(year, second, first), 0.97)
    for m in _DM.finditer(low):
        day, month = int(m[1]), int(m[2])
        if 1 <= month <= 12:
            add(m, _yearless(day, month, today, tense), 0.8, "year_assumed")
    for m in _DAY_MONTH.finditer(low):
        day, month = int(m[1]), _MONTHS[fold(m[2])]
        if m[3]:
            add(m, _safe(int(m[3]), month, day), 0.98)
        else:
            add(m, _yearless(day, month, today, tense), 0.88, "year_assumed")
    for m in _MONTH_DAY.finditer(low):
        day, month = int(m[2]), _MONTHS[fold(m[1])]
        if m[3]:
            add(m, _safe(int(m[3]), month, day), 0.98)
        else:
            add(m, _yearless(day, month, today, tense), 0.85, "year_assumed")
    for m in _TARIKH_RE.finditer(low):
        day = int(m[1]) if m[1] else small_number(m[2])
        if day is not None:
            add(m, _day_of_month(day, today, tense), 0.85, "month_assumed")
    for m in _ORDINAL.finditer(low):
        add(m, _day_of_month(int(m[1]), today, tense), 0.7, "month_assumed")
    for m in _AGO.finditer(low):
        count = int(m[1]) if m[1] else small_number(m[2])
        if count is None or not 0 < count <= 366:
            continue
        forward = fold(m[3]) in ("baad", "later", "बाद")
        add(m, today + timedelta(days=count if forward else -count), 0.93)
    for m in _LAST_PERIOD.finditer(low):
        if m[2]:
            add(m, today - timedelta(days=7), 0.7, "day_assumed")
            continue
        year, month = (today.year - 1, today.month) if m[3] or today.month == 1 else (today.year, today.month - 1)
        if m[1] and today.month == 1:
            month = 12
        add(m, date(year, month, min(today.day, calendar.monthrange(year, month)[1])), 0.7, "day_assumed")
    for m in _DAY_BEFORE.finditer(low):
        add(m, today - timedelta(days=2), 0.97)
    for m in _DAY_AFTER.finditer(low):
        add(m, today + timedelta(days=2), 0.97)
    for m in _WEEKDAY.finditer(low):
        cue, name = (m[1] or "").strip(), fold(m[2])
        weekday = _WEEKDAYS[name]
        has_ko = m.group(0).rstrip().endswith(("ko", "को"))
        if not cue and name not in _WEEKDAY_FULL and not has_ko and not m.group(0).startswith("on "):
            continue  # a bare "sat" / "sun" / "mon" is not a date
        back = (today.weekday() - weekday) % 7 or 7  # strictly before today
        ahead = (weekday - today.weekday()) % 7 or 7  # strictly after today
        if cue and re.fullmatch(_NEXT, cue):
            add(m, today + timedelta(days=ahead), 0.9)
        elif cue and re.fullmatch(_LAST, cue):
            add(m, today - timedelta(days=back), 0.93)
        elif cue:  # "this Friday": the one in the current Monday-to-Sunday week
            add(m, today - timedelta(days=today.weekday()) + timedelta(days=weekday), 0.75, "this_week_assumed")
        elif tense == "future":
            add(m, today + timedelta(days=ahead), 0.8)
        else:
            add(m, today - timedelta(days=back), 0.8 if tense == "past" else 0.7,
                None if tense == "past" else "weekday_assumed_past")
    for m in _WORD.finditer(low):
        word = fold(m.group(0))
        if word in _TODAY:
            add(m, today, 0.97)
        elif word in _YESTERDAY:
            add(m, today - timedelta(days=1), 0.97)
        elif word in _TOMORROW:
            add(m, today + timedelta(days=1), 0.97)
        elif word in _KAL or word in _PARSO:
            days = 1 if word in _KAL else 2
            if tense == "future":
                add(m, today + timedelta(days=days), 0.9)
            elif tense == "past":
                add(m, today - timedelta(days=days), 0.9)
            else:  # no tense word: capture records the past, but say that it was assumed
                add(m, today - timedelta(days=days), 0.6, "direction_assumed_past")

    # Resolve overlaps: the longest match wins ("day before yesterday" over "yesterday", "3rd March" over "3rd").
    kept: list[DateMatch] = []
    for item in sorted(found, key=lambda d: (-(d.end - d.start), -d.confidence, d.start)):
        if all(item.end <= k.start or item.start >= k.end for k in kept):
            kept.append(item)
    return sorted(kept, key=lambda d: d.start)


def parse_date(text: str, *, today: date | None = None) -> DateMatch:
    """The entry date for a capture. Defaults to today (``explicit=False``) when none is mentioned."""
    today = today or today_ist()
    matches = find_dates(text, today=today)
    if not matches:
        return DateMatch(today, 0, 0, "", 0.9, False, "defaulted_to_today")
    best = max(matches, key=lambda d: (d.confidence, -d.start))
    distinct = {m.value for m in matches}
    if len(distinct) > 1:
        return DateMatch(best.value, best.start, best.end, best.text, min(best.confidence, 0.6), True, "multiple_dates")
    return best


def non_amount_spans(text: str, *, today: date | None = None) -> list[tuple[int, int]]:
    """Character spans that are dates or clock times — digits inside them are never money."""
    spans = [(d.start, d.end) for d in find_dates(text, today=today)]
    spans += [(m.start(), m.end()) for m in TIME_RE.finditer(lower_same_length(text))]
    return spans
