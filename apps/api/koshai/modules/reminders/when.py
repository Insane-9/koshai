"""Reading when to remind someone: "50 min", "after 5.5 hr", "kal subah 10 baje", "dhai ghante baad".

Pure rules, no model: free, instant, and it never invents a time. Anything unclear comes back as a
``problem`` for Mira to ask about. All clock times are Indian Standard Time.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Literal

from koshai.modules.capture.nlu import dates
from koshai.modules.capture.nlu.dates import IST

Problem = Literal["none", "unit", "past", "soon", "far", "repeat"]
SOONEST = timedelta(minutes=1)
FURTHEST = timedelta(days=366)
DEFAULT_TIME = time(10, 0)


@dataclass(slots=True)
class When:
    at: datetime | None = None
    problem: Problem | None = None
    number: str | None = None                       # "50" with no unit: ask "minutes, hours or days?"
    spans: list[tuple[int, int]] = field(default_factory=list)


_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "ek": 1, "एक": 1, "two": 2, "do": 2, "दो": 2, "couple of": 2, "a couple of": 2, "three": 3, "teen": 3, "तीन": 3,
    "few": 3, "a few": 3, "four": 4, "char": 4, "chaar": 4, "चार": 4, "five": 5, "paanch": 5, "panch": 5, "पांच": 5, "पाँच": 5,
    "six": 6, "chhe": 6, "che": 6, "chah": 6, "छह": 6, "छः": 6, "seven": 7, "saat": 7, "sat": 7, "सात": 7, "eight": 8, "aath": 8, "आठ": 8,
    "nine": 9, "nau": 9, "नौ": 9, "ten": 10, "das": 10, "दस": 10, "eleven": 11, "gyarah": 11, "ग्यारह": 11, "twelve": 12, "barah": 12, "बारह": 12,
    "fifteen": 15, "pandrah": 15, "पंद्रह": 15, "twenty": 20, "bees": 20, "बीस": 20, "twenty five": 25, "pachees": 25, "thirty": 30, "tees": 30, "तीस": 30,
    "forty": 40, "chalis": 40, "chalees": 40, "चालीस": 40, "forty five": 45, "paintalis": 45, "fifty": 50, "pachas": 50, "pachaas": 50, "पचास": 50,
    "sixty": 60, "ninety": 90,
    "half": 0.5, "half a": 0.5, "half an": 0.5, "aadha": 0.5, "aadhe": 0.5, "adha": 0.5, "adhe": 0.5, "आधा": 0.5, "आधे": 0.5,
    "quarter": 0.25, "a quarter": 0.25, "quarter of an": 0.25, "a quarter of an": 0.25, "paun": 0.75, "paune": 0.75, "पौन": 0.75, "पौने": 0.75, "sava": 1.25, "सवा": 1.25,
    "dedh": 1.5, "derh": 1.5, "डेढ़": 1.5, "डेढ": 1.5, "dhai": 2.5, "adhai": 2.5, "ढाई": 2.5, "अढ़ाई": 2.5,
}
_W = r"A-Za-z0-9\u0900-\u0963\u0966-\u097f"
_L, _R = rf"(?<![{_W}.])", rf"(?![{_W}])"
_NUM = r"(?:\d{1,9}(?:\.\d+)?|" + "|".join(sorted((re.escape(w).replace(r"\ ", r"[\s-]+") for w in _NUMBERS), key=len, reverse=True)) + ")"
_SHIFT = r"(?:(sava|sadhe|saadhe|sarhe|paune|सवा|साढ़े|साढे|पौने)\s+)?"
_SHIFTS = {"sava": 0.25, "सवा": 0.25, "sadhe": 0.5, "saadhe": 0.5, "sarhe": 0.5, "साढ़े": 0.5, "साढे": 0.5, "paune": -0.25, "पौने": -0.25}
_UNITS = {
    "second": r"seconds?|secs?|सेकंड", "minute": r"minutes?|mins?|minat|minit|मिनट|मिनिट", "hour": r"hours?|hrs?|ghant[aeo]n?|घंट[ाेों]+|घण्ट[ाे]",
    "day": r"days?|dino?n?|दिन(?:ों)?", "week": r"weeks?|wks?|haft[aeo]n?|हफ़्?त[ाेों]+|सप्ताह", "month": r"months?|mahin[aeo]n?|महीन[ाेों]+|माह",
    "year": r"years?|yrs?|saal|साल"}
_SECONDS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400, "week": 7 * 86400}
_UNIT = "(?:" + "|".join(f"(?P<{k}>{v})" for k, v in _UNITS.items()) + ")"
_DURATION = re.compile(rf"(?P<minus>(?:-|\bminus\s+)\s*)?{_L}{_SHIFT}(?P<n>{_NUM})(?P<half>\s+and\s+a\s+half)?\s*-?\s*{_UNIT}{_R}(?P<half2>\s+and\s+a\s+half)?"
                       rf"(?P<rest>\s+\d{{1,2}}(?!\s*(?:am|pm|a\.m|p\.m|baje|बजे|[\d:.%]|{'|'.join(_UNITS.values())})))?", re.IGNORECASE)
_SHORT = re.compile(rf"{_L}(\d{{1,4}}(?:\.\d+)?)\s*([hmd])(?:\s*(\d{{1,2}})\s*m?)?{_R}", re.IGNORECASE)  # 50m, 2h, 1h30m
_CLOCKED = re.compile(rf"{_L}(\d{{1,3}}):([0-5]\d)\s*(?:hours?|hrs?|ghant[aeo]){_R}", re.IGNORECASE)           # 1:30 hours
_AGO = re.compile(rf"\s*(?:ago|back|pehle|pahle|पहले){_R}", re.IGNORECASE)

_PM = r"(?:p\.?\s?m\.?)"
_AM = r"(?:a\.?\s?m\.?)"
_CLOCK = re.compile(
    rf"{_L}(?:at\s+|by\s+|@\s*|around\s+)?{_SHIFT}(?P<h>\d{{1,2}}|{_NUM})(?:[:.](?P<m>[0-5]\d))?\s*"
    rf"(?:(?P<pm>{_PM})|(?P<am>{_AM})|(?P<baje>baje|bajey|o'?\s?clock|बजे)){_R}(?:\s*(?:(?P<pm2>{_PM})|(?P<am2>{_AM})){_R})?", re.IGNORECASE)
_CLOCK_24 = re.compile(rf"{_L}(?:at\s+|by\s+|@\s*)?(\d{{1,2}}):([0-5]\d){_R}", re.IGNORECASE)
_AT = re.compile(rf"{_L}(?:at|by|@)\s*(\d{{1,2}})(?:\.([0-5]\d))?{_R}(?!\s*(?:%|percent|rs|rupees))", re.IGNORECASE)
_PARTS: list[tuple[str, int, re.Pattern[str]]] = [(name, hour, re.compile(rf"{_L}(?:in\s+the\s+|this\s+|by\s+|at\s+|every\s+)?(?:{words}){_R}(?:\s+(?:ko|mein|me|को|में){_R})?", re.IGNORECASE)) for name, hour, words in (
    ("evening", 18, r"end\s+of\s+(?:the\s+)?day|eod|evening|shaam|sham|शाम"),
    ("midnight", 0, r"midnight|aadhi\s+raat"), ("noon", 12, r"noon|midday"),
    ("afternoon", 14, r"after\s*lunch|lunch\s+ke\s+baad|afternoon|dopahar|dophar|दोपहर"),
    ("morning", 10, r"morning|subah|subha|savere|सुबह|सवेरे"), ("night", 20, r"tonight|night|raat|रात"))]

_TODAY = re.compile(rf"{_L}(?:today|aaj|आज){_R}", re.IGNORECASE)
_TOMORROW = re.compile(rf"{_L}(?:tomorrow|tomorow|tommorow|tommorrow|tmrw?|kal|कल){_R}", re.IGNORECASE)
_AFTER = re.compile(rf"{_L}(?:(?:the\s+)?day\s+after(?:\s+tomorrow)?|parso(?:n)?|परसों){_R}", re.IGNORECASE)
_WEEKDAYS = [r"mon(?:day)?|somvaar|somwar|सोमवार", r"tue(?:s|sday)?|mangal(?:vaar|war)|मंगलवार", r"wed(?:nesday)?|budh(?:vaar|war)|बुधवार",
             r"thu(?:rs|rsday)?|guru(?:vaar|war)|गुरुवार", r"fri(?:day)?|shukra?(?:vaar|war)|शुक्रवार", r"sat(?:urday)?|shani(?:vaar|war)|शनिवार|weekend",
             r"sun(?:day)?|ravi(?:vaar|war)|itwaar|रविवार"]
_WEEKDAY = [re.compile(rf"{_L}(?:on\s+|this\s+|next\s+|coming\s+|agle\s+|over\s+the\s+|the\s+)*(?:{names}){_R}(?:\s+(?:ko|को){_R})?", re.IGNORECASE) for names in _WEEKDAYS]
_NEXT_WEEK = re.compile(rf"{_L}(?:next|agle|अगले)\s+(?:week|haft[ae]|हफ्ते){_R}", re.IGNORECASE)
_NEXT_MONTH = re.compile(rf"{_L}(?:next|agle|अगले)\s+(?:month|mahin[ae]|महीने){_R}", re.IGNORECASE)
_MONTH_END = re.compile(rf"{_L}(?:month[\s-]?end|end\s+of\s+(?:the\s+|this\s+)?month|mahine\s+ke\s+(?:end|aakhir)(?:\s+(?:mein|me))?){_R}", re.IGNORECASE)
_ANYTIME = re.compile(rf"{_L}(?:any\s*time|whenever|you\s+decide|your\s+choice|kabhi\s+bhi|jab\s+bhi){_R}", re.IGNORECASE)
_REPEAT = re.compile(rf"{_L}(?:every|each|har|हर)\s+(?:single\s+|other\s+)?(?:day|week|month|year|hour|morning|evening|night|\d+|roz|din|haft[ae]|mahin[ae]|saal|"
                     rf"monday|tuesday|wednesday|thursday|friday|saturday|sunday|दिन|हफ्ते|महीने){_R}|{_L}(?:daily|roz|rozana|everyday|रोज़?){_R}", re.IGNORECASE)
_GONE = re.compile(rf"{_L}(?:yesterday|(?:last|previous|past|pichhl[aei]|pichl[aei]|पिछल[ाेी])\s+(?:night|week|month|year|weekend|haft[ae]|mahin[ae]|saal|raat|हफ्ते|महीने|"
                   rf"(?:mon|tues|wednes|thurs|fri|satur|sun)day))(?P<of>['’]?s)?{_R}", re.IGNORECASE)
_LEAD = r"(?:in|after|within|about|around|approx(?:imately)?|like|maybe|say|for|another|next|aur|just|please|ok(?:ay)?|hmm|umm?)"
_BARE = re.compile(rf"^\W*(?:{_LEAD}\s+)*({_NUM})\s*(?:baad|later|se)?\W*$", re.IGNORECASE)
_PAD_BEFORE = re.compile(rf"(?:{_L}(?:in|after|within|about|around|on|at|by|for|another|the|next|approximately)\s+)+$", re.IGNORECASE)
_PAD_AFTER = re.compile(rf"^\s+(?:from\s+now|later|baad(?:\s+(?:mein|me))?|ke\s+baad|time|tak|mein|me|ko|बाद(?:\s+में)?|के\s+बाद|में|को){_R}", re.IGNORECASE)


def _number(word: str) -> float:
    try:
        return float(word)
    except ValueError:
        return float(_NUMBERS[re.sub(r"[\s-]+", " ", word.lower())])


def _add_months(start: datetime, months: int) -> datetime:
    index = start.month - 1 + months
    year, month = start.year + index // 12, index % 12 + 1
    return start.replace(year=year, month=month, day=min(start.day, calendar.monthrange(year, month)[1]))


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    out = list(text)
    for a, b in spans:
        out[a:b] = " " * (b - a)
    return "".join(out)


def _clock_hour(hour: int, part: str | None, *, pm: bool, am: bool) -> int | None:
    """24-hour value, or None when it could be either half of the day."""
    if hour > 12:
        return hour if hour < 24 and not (am or pm) else None
    if pm or am:
        return hour % 12 + (12 if pm else 0)
    if part in ("evening", "afternoon", "noon"):
        return 12 if hour == 12 else hour + 12
    if part in ("morning", "midnight"):
        return hour % 12
    if part == "night":
        return hour % 12 + (12 if 6 <= hour <= 11 else 0)      # "raat 9 baje" = 21:00, "raat 2 baje" = 02:00
    return None


def parse_when(text: str, now: datetime | None = None) -> When:
    now = (now or datetime.now(IST)).astimezone(IST)
    out = When()
    text = re.sub(r"(\d{4}-\d{2}-\d{2})T(\d{2}:\d{2})", r"\1 \2", text)   # from the date picker
    spans = out.spans
    if m := _REPEAT.search(text):
        spans.append(m.span())
        out.problem = "repeat"
        return out

    # --- "5.5 hours", "1h30m", "dhai ghante" ---
    seconds, months, whole_days, counted, backwards = 0.0, 0.0, True, False, False
    for m in _CLOCKED.finditer(text):
        seconds += int(m[1]) * 3600 + int(m[2]) * 60
        counted, whole_days = True, False
        spans.append(m.span())
    rest = _mask(text, spans)
    for m in _DURATION.finditer(rest):
        unit = next(u for u in _UNITS if m[u])
        count = _number(m["n"]) + _SHIFTS.get((m[2] or "").lower(), 0.0) + (0.5 if m["half"] or m["half2"] else 0.0)
        tail = int(m["rest"]) if m["rest"] else 0
        if unit in ("month", "year"):
            months += count * (12 if unit == "year" else 1)
        else:
            seconds += count * _SECONDS[unit]
        end = m.end()
        if tail and unit == "hour":
            seconds += tail * 60                                  # "1 hour 30"
        elif m["rest"]:
            end = m.start("rest")
        whole_days &= unit in ("day", "week", "month", "year")
        backwards |= bool(m["minus"]) or bool(_AGO.match(rest, end))
        counted = True
        spans.append((m.start(), end))
    rest = _mask(text, spans)
    for m in _SHORT.finditer(rest):
        unit = m[2].lower()
        seconds += float(m[1]) * {"h": 3600, "m": 60, "d": 86400}[unit] + (int(m[3]) * 60 if m[3] and unit == "h" else 0)
        whole_days &= unit == "d"
        counted = True
        spans.append(m.span())
    rest = _mask(text, spans)
    if backwards:
        out.problem = "past"
        return _pad(out, text)
    if counted and (seconds > FURTHEST.total_seconds() or months > 12):
        out.problem = "far"
        return _pad(out, text)

    # --- the day ---
    gone = False
    for m in _GONE.finditer(rest):                                 # "yesterday at 5" is over; "yesterday's bill" is what it is about
        gone |= not m["of"]
        rest = _mask(rest, [m.span()])
    day: date | None = None
    fixed_year = False
    today = now.date()
    for pattern, value in ((_AFTER, today + timedelta(days=2)), (_TOMORROW, today + timedelta(days=1)), (_TODAY, today),
                           (_NEXT_WEEK, today + timedelta(days=7)), (_NEXT_MONTH, _add_months(now.replace(day=1), 1).date()),
                           (_MONTH_END, today.replace(day=calendar.monthrange(today.year, today.month)[1]))):
        if day is None and (m := pattern.search(rest)):
            day = value
            spans.append(m.span())
            rest = _mask(rest, [m.span()])
    if day is not None and day == today and _MONTH_END.search(text):
        day = _add_months(now.replace(day=1), 1).date()
        day = day.replace(day=calendar.monthrange(day.year, day.month)[1])
    if day is None:
        for index, pattern in enumerate(_WEEKDAY):
            if m := pattern.search(rest):
                word = m.group(0).strip().lower()
                if len(word) <= 3:
                    continue                                       # a bare "sat" or "sun" is rarely a day
                day = today + timedelta(days=(index - today.weekday()) % 7 or 7)
                spans.append(m.span())
                rest = _mask(rest, [m.span()])
                break
    if day is None:
        for found in dates.find_dates(rest, today=today):
            fixed_year = bool(re.search(r"\d{4}|\d[/.-]\d{1,2}[/.-]\d{2}$", found.text))
            day = found.value
            if day < today and not fixed_year:                    # capture reads dates as past; a reminder is ahead
                moved = datetime.combine(day, time())
                day = _add_months(moved, 1 if found.note == "month_assumed" else 12).date()
            spans.append((found.start, found.end))
            rest = _mask(rest, [(found.start, found.end)])
            break

    # --- the time of day ---
    part: str | None = None
    part_hour = 0
    for name, hour_, pattern in _PARTS:
        if m := pattern.search(rest):
            part, part_hour = name, hour_
            spans.append(m.span())
            rest = _mask(rest, [m.span()])
            break
    hour: int | None = None
    minute, sure = 0, True
    if m := _CLOCK.search(rest):
        spoken = _number(m["h"]) + _SHIFTS.get((m[1] or "").lower(), 0.0)
        hour, minute = int(spoken), int(m["m"] or 0) + round((spoken % 1) * 60)
        half = _clock_hour(hour, part, pm=bool(m["pm"] or m["pm2"]), am=bool(m["am"] or m["am2"]))
        sure = half is not None
        hour = half if half is not None else hour
        spans.append(m.span())
    elif m := (_CLOCK_24.search(rest) or _AT.search(rest)):
        hour, minute = int(m[1]), int(m[2] or 0)
        half = _clock_hour(hour, part, pm=False, am=False)
        sure = half is not None or (len(m[1]) == 2 and m[1].startswith("0"))
        hour = half if half is not None else hour
        spans.append(m.span())
    elif part:
        hour, minute = part_hour, 0
    if hour is not None and (hour > 23 or minute > 59):
        out.problem = "none"
        return out

    # --- put them together ---
    if gone and not counted and day is None:
        out.problem = "past"
        return _pad(out, text)
    if counted:
        at = _add_months(now, int(months)) + timedelta(seconds=seconds + (months % 1) * 30 * 86400)
        if hour is not None and whole_days:                       # "2 din baad subah 10 baje"
            at = datetime.combine(at.date(), time(hour if sure else hour + 12 if 1 <= hour <= 6 else hour, minute), IST)
        if at - now < SOONEST - timedelta(seconds=1):
            out.problem = "soon"
            return _pad(out, text)
    elif day is not None or hour is not None:
        if hour is None and day == today:
            out.problem = "none"                                   # "today" needs a time
            return _pad(out, text)
        at = _on_the_clock(now, day, hour, minute, sure=sure, late=part in ("midnight", "night"))
        if at <= now:
            out.problem = "past"
            return _pad(out, text)
        if at - now < SOONEST - timedelta(seconds=1):
            out.problem = "soon"
            return _pad(out, text)
    elif m := _ANYTIME.search(text):
        spans.append(m.span())
        at = datetime.combine(today + timedelta(days=1), DEFAULT_TIME, IST)
    else:
        bare = _BARE.match(text)
        out.problem = "unit" if bare else "none"
        out.number = f"{_number(bare[1]):g}" if bare else None
        return out
    if at - now > FURTHEST:
        out.problem = "far"
        return _pad(out, text)
    out.at = at
    return _pad(out, text)


_MOVE_WORDS = re.compile(rf"{_L}(?:is|us|ise|use|isko|usko|it|that|this|the|a|bit|reminder|wala|wali|kar|karo|kardo|do|de|dena|dijiye|kijiye|make|change|move|shift|push|set|to|for|"
                         r"instead|nahi+n?|no|not|actually|sorry|please|ko|ka|ke|pe|par|ab|rakho|rakh|badal|badlo|time|at|on|by|haan|ok(?:ay)?|"
                         rf"इसे|इसको|उसे|उसको|को|का|के|पर|कर|करो|दो|दीजिए|रखो|रख|बदल|नहीं|समय|रिमाइंडर|वाला){_R}", re.IGNORECASE)


def move_when(text: str, before: datetime, now: datetime | None = None) -> datetime | None:
    """The new time of a reminder that was at ``before``: "11 baje kar do" keeps its day, "make it Monday" keeps its hour.
    None when the words say anything besides a time."""
    now = (now or datetime.now(IST)).astimezone(IST)
    before = before.astimezone(IST)
    got = parse_when(text, now)
    if got.at is None or re.search(r"\w", _MOVE_WORDS.sub(" ", without(text, got.spans))):
        return None
    if _DURATION.search(text) or _SHORT.search(text) or _CLOCKED.search(text):
        return got.at
    a_day = any(p.search(text) for p in (_TODAY, _TOMORROW, _AFTER, _NEXT_WEEK, _NEXT_MONTH, _MONTH_END, *_WEEKDAY)) or bool(re.search(r"\d{4}-\d{2}|\d/\d", text))
    a_clock = any(p.search(text) for p in (_CLOCK, _CLOCK_24, _AT, *(p for _, _, p in _PARTS)))
    if a_day and not a_clock:
        at = datetime.combine(got.at.astimezone(IST).date(), before.time(), IST)
    elif a_clock and not a_day and got.at.astimezone(IST).date() in (now.date(), now.date() + timedelta(days=1)):
        midnight = datetime.combine(before.date(), time(0, 0), IST)
        same_day = parse_when(text, midnight).at
        at = same_day if same_day is not None else got.at
    else:
        return got.at
    return at if at > now else got.at


def _on_the_clock(now: datetime, day: date | None, hour: int | None, minute: int, *, sure: bool, late: bool) -> datetime:
    if hour is None:
        assert day is not None
        return datetime.combine(day, DEFAULT_TIME, IST)
    if day is not None:
        if not sure and 1 <= hour <= 6:
            hour += 12                                             # "tomorrow at 5" is the afternoon
        at = datetime.combine(day, time(hour, minute), IST)
        if not sure and at <= now and hour < 12:
            at += timedelta(hours=12)                              # "today at 9", said at noon
        return at + timedelta(days=1) if late and hour < 5 else at
    hours = [hour] if sure else [h for h in (hour % 12, hour % 12 + 12) if 7 <= h <= 21] or [hour % 12 + 12]
    options = [datetime.combine(now.date() + timedelta(days=d), time(h, minute), IST) for d in (0, 1) for h in hours]
    return min(o for o in options if o > now)


def _pad(out: When, text: str) -> When:
    """Grow each span over its small words ("in", "after", "baad"), so removing it leaves clean text."""
    grown = []
    for a, b in out.spans:
        before, after = _PAD_BEFORE.search(text[:a]), _PAD_AFTER.match(text[b:])
        grown.append((before.start() if before else a, b + after.end() if after else b))
    out.spans = sorted(grown)
    return out


def without(text: str, spans: list[tuple[int, int]]) -> str:
    return " ".join(_mask(text, spans).split())


def describe(at: datetime, now: datetime | None = None, *, hinglish: bool = False) -> str:
    """"today at 3:40 PM (in 50 minutes)": always the exact time, so a misheard one is caught at once."""
    now = (now or datetime.now(IST)).astimezone(IST)
    at = at.astimezone(IST)
    clock = f"{at.hour % 12 or 12}:{at.minute:02d} {'AM' if at.hour < 12 else 'PM'}"
    days = (at.date() - now.date()).days
    if hinglish:
        day = {0: "aaj", 1: "kal"}.get(days, f"{at.day} {at.strftime('%B')}" + (f" {at.year}" if at.year != now.year else ""))
        text = f"{day} {clock} par"
    else:
        day = {0: "today", 1: "tomorrow"}.get(days, f"on {at.day} {at.strftime('%B')}" + (f" {at.year}" if at.year != now.year else ""))
        text = f"{day} at {clock}"
    minutes = round((at - now).total_seconds() / 60)
    if 0 < minutes < 12 * 60:
        h, m = divmod(minutes, 60)
        words = [f"{h} {'ghante' if hinglish else 'hour' if h == 1 else 'hours'}"] if h else []
        words += [f"{m} {'minute' if hinglish or m == 1 else 'minutes'}"] if m else []
        text += f" ({' '.join(words)} mein)" if hinglish else f" (in {' '.join(words)})"
    return text
