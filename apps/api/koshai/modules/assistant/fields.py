"""Reading form values out of a spoken sentence, without a model.

Used twice: by Mira's tools ("invoice Globex 50,000 for calibration, 18% GST") and by the "Say it" bar on
every form. English, Hinglish and Hindi amounts and dates come from the capture parsers. A value is only
returned when the words support it; anything unclear is left for the person.

    read(text, fields, options)      a whole sentence -> {name: value}
    answer(text, field, options)     a reply to one question -> value | None

Values: money in paise, percent in basis points, dates (and the first day of a month) as ISO strings, choice and ref as the option value,
or ``{"new": "Zenith"}`` for a name that is not in the list yet and may be added.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal

from koshai.core.money import format_inr
from koshai.modules.assistant import dialogue
from koshai.modules.capture.nlu import dates, numbers
from koshai.modules.capture.nlu.words import fold, normalise_text, small_number

Kind = Literal["text", "money", "date", "month", "int", "percent", "choice", "ref", "bool", "email", "phone"]
Option = dict[str, Any]     # {"value", "label", "hint"?, "number"?: the document number people say}
Span = tuple[int, int]


@dataclass(frozen=True, slots=True)
class Field:
    name: str
    label: str
    kind: Kind = "text"
    required: bool = True
    ask: str = ""                       # the question; "" = built from the label
    ask_hi: str = ""
    words: tuple[str, ...] = ()         # other ways people name it; a trailing "_": the value comes before it ("spare parts ke liye")
    options: tuple[tuple[str, str], ...] = ()
    source: str | None = None           # where the choices come from, see toolbox.SOURCES
    default: Any = None                 # "today" for dates
    new: bool = False                   # a name that is not in the list may be added
    future: bool | Literal["near"] = False      # a date without a year means the next one, or the nearest one
    none: str = ""                      # what to say when there is nothing to choose from

    def question(self, hinglish: bool) -> str:
        if hinglish:
            return self.ask_hi or f"{self.label} kya hai?"
        return self.ask or f"What is the {self.label[0].lower() + self.label[1:]}?"


_LEGAL = frozenset("pvt ltd llp private limited opc inc co company corp and the of for ka ki ke se ko a an to in on by from with & m/s mr mrs ms shri".split())
_FILLER = re.compile(r"^\W*(?:for|ke\s+liye|it(?:'|’)?s|it\s+is|its|that(?:'|’)?s|make\s+it|set\s+(?:it\s+)?to|should\s+be|is|are|was|hai|to|as|=|:|-|called|named|the\s+name\s+is|"
                     r"my|the|on|at|of|ka|ki|ko|yeh|ye)\s+", re.IGNORECASE)
_TAIL = re.compile(r"[\s,.;:!।-]*(?:\b(?:and|aur|with|please|hai|the|then|kar\s*do|karo)\b[\s,.;:!।-]*)*$", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_SPOKEN_EMAIL = re.compile(r"\b([\w.+-]+)\s+at(?:\s+the\s+rate)?\s+([\w-]+(?:\s+(?:dot|\.)\s+[\w-]+)+)", re.IGNORECASE)
_DOT = re.compile(r"\s*(?:\bdot\b|\.)\s*", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]+")
_PHONE = re.compile(r"(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}(?!\d)")
_YES = re.compile(r"\b(?:yes|yeah|haan?|ha|ji|on|true|enable[d]?|include[d]?|sure)\b", re.IGNORECASE)
_NO = re.compile(r"\b(?:no|nope|nahi+n?|na|off|false|disable[d]?|not|without|exclude[d]?)\b", re.IGNORECASE)
_NAMED = re.compile(r"\b(?:called|named|name\s+is|naam)\s+(?!is\b)", re.IGNORECASE)


_NO_TAX = re.compile(r"\b(?:exempt(?:ed)?|nil|none|zero|without|no|bina)\b|\b(?:gst|tax)\s+(?:nahi+n?|na|nil|zero|mat)\b", re.IGNORECASE)
_VERB = re.compile(r"^(?:bana\w*|kar\w*|karo|daal\w*|dal\w*|jod\w*|add|create|make|raise|record|bhej\w*|likh\w*|de|do|dena|nay[aie]|new|please|me|mein|hai)\b\s*", re.IGNORECASE)
_WHO = re.compile(r"^(?:(?:my|our|the|a|new)\s+)*(?:customer|client|vendor|supplier)\s+(?:called\s+|named\s+)?(?=\S)")      # "my customer Rohan Traders"
_IS_JUST = re.compile(r"^\W*(?:(?:ka\s+)?(?:name|naam)\s+)?(?:is|should\s+be|hai)\s+(?:just|only|actually|simply)?\s*", re.IGNORECASE)   # "the customer name is just Rohan Traders"
_HINDI_NAME = re.compile(r"^\W*(.{2,60}?)\s+(?:naam\s+)?(?:ka|ki|ke\s+liye|ko|se)\s+", re.IGNORECASE)     # "Zenith Labs ki invoice banao"


def clean_value(text: str) -> str:
    text = " ".join(text.split()).strip(" ,.;:!।\"'“”")
    while (cut := _FILLER.sub("", text, count=1)) != text:
        text = cut
    return _TAIL.sub("", text).strip(" ,.;:\"'“”")


_CODE_FIRST = re.compile(r"^[\dA-Z.-]*\d[\dA-Z.-]*\s*·\s*")      # "5000 · Cost of Goods Sold"
_CURRENCY = {"dollar": "usd", "dollars": "usd", "euro": "eur", "euros": "eur", "pound": "gbp", "pounds": "gbp", "dirham": "aed", "dirhams": "aed"}


def _tokens(text: str) -> list[str]:
    """The words that identify a name. "Nov" and "November" count as the same word."""
    return [f"month{dates.MONTHS[t]}" if len(t) > 2 and t in dates.MONTHS else _CURRENCY.get(t, t) for t in re.findall(r"[^\W_]+", text.lower()) if t not in _LEGAL]


def match_option(text: str, options: Sequence[Option]) -> tuple[Option | None, list[Option]]:
    """The one option these words name, or the several they could mean."""
    said = set(_tokens(text))
    said |= {t[:-1] for t in said if len(t) > 3 and t.endswith("s")}
    low = f" {' '.join(_WORD.findall(text.lower()))} "
    numbers_said = {n.lstrip("0") for n in re.findall(r"(?<![\d,.])\d{1,6}(?![\d,]*[\d%])", text)}
    best: list[Option] = []
    top = 0.0
    for option in options:
        label = str(option.get("label") or "")
        name = _CODE_FIRST.sub("", label) or label
        words = _tokens(name) or _tokens(label)
        if not words:
            continue
        hit = [w for w in words if w in said or (len(w) > 3 and w.endswith("s") and w[:-1] in said)]
        strong = [w for w in hit if len(w) > 2 or w.isdigit()]
        whole = f" {' '.join(_WORD.findall(name.lower()))} "
        score = len(hit) / len(words) + (1 if whole.strip() and whole in low else 0) + (0.5 if hit and hit[0] == words[0] else 0)
        code = re.match(r"^([\dA-Z][\dA-Z/.-]{2,})\s*·", label)
        if option.get("number") and str(option["number"]) in numbers_said:
            score += 3      # "invoice 18"
        elif code and code[1].lower() in text.lower().split() and (hit or not code[1].isdigit() or len(text.split()) < 3
                                                                    or re.search(rf"\b(?:account|code|ac)\s+(?:no\.?\s+|number\s+)?{code[1]}\b", text, re.IGNORECASE)):
            score += 2          # "5000" next to other words is an amount, not account 5000
        elif not strong or (len(hit) / len(words) < 0.5 and hit[0] != words[0]):
            continue
        if score > top + 1e-9:
            best, top = [option], score
        elif abs(score - top) < 1e-9:
            best.append(option)
    return (best[0], best) if len(best) == 1 else (None, best)


def _date(text: str, today: date, future: bool | Literal["near"]) -> tuple[str, Span] | None:
    found = dates.find_dates(text, today=today)
    if not found:
        return None
    hit = found[0]
    value = hit.value
    if future == "near" and (today - value).days < 183:
        future = False
    if future and value < today and str(value.year) not in hit.text:
        try:
            value = value.replace(year=value.year + 1) if value.replace(year=today.year) < today else value.replace(year=today.year)
        except ValueError:      # 29 February
            return None
    return value.isoformat(), (hit.start, hit.end)


_BEFORE_KE_LIYE = re.compile(r"(?:^|[,;\d]|\b(?:ki|ka|ko|invoice|bill|percent|lakh|hazaa?r|rupaye?|advance|claim))\s*((?:[^\W\d_][\w'-]*\s+){1,6}?)ke\s+liye\b", re.IGNORECASE)
_EACH = re.compile(r"(?:a|per|every|each)\b|people$", re.IGNORECASE)
_COUNTER = re.compile(r"\b(?:invoice|bill|entry|voucher|order|number|no|ending|gstr|#)[\s.:#-]*$", re.IGNORECASE)     # "invoice 18" is not ₹18


def _month(text: str, today: date) -> tuple[str, Span] | None:
    """"December", "last month", "is mahine", or any date in the month. A month's name means the nearest one."""
    if m := re.search(r"\b(?:this|current|is|iss|the)\s+(?:month|mahin\w+)\b", text, re.IGNORECASE):
        return today.replace(day=1).isoformat(), m.span()
    if m := re.search(r"\b(?:last|previous|pichl\w+|pichhl\w+)\s+(?:month|mahin\w+)\b", text, re.IGNORECASE):
        return (today.replace(day=1) - timedelta(days=1)).replace(day=1).isoformat(), m.span()
    if m := re.search(r"\b(?:next|agl\w+)\s+(?:month|mahin\w+)\b", text, re.IGNORECASE):
        return (today.replace(day=28) + timedelta(days=7)).replace(day=1).isoformat(), m.span()
    if found := _date(text, today, "near"):
        return f"{found[0][:8]}01", found[1]
    for m in _WORD.finditer(text):
        n = dates.MONTHS.get(fold(m[0]))
        if n is None or (m[0] == "may" and not re.search(r"\b(?:for|in|of|from)\s+$", text[:m.start()]) and len(text.split()) > 2):
            continue
        year = re.match(r"\s*,?\s*(20\d\d)\b", text[m.end():])
        if year:
            return date(int(year[1]), n, 1).isoformat(), (m.start(), m.end() + year.end())
        near = min((date(y, n, 1) for y in (today.year - 1, today.year, today.year + 1)), key=lambda d: abs((d - today.replace(day=1)).days))
        return near.isoformat(), m.span()
    return None


def _number(text: str) -> int | None:
    found = re.search(r"(?<![\d.])\d{1,9}(?![\d.]*\d)", text.replace(",", ""))
    if found:
        return int(found[0])
    for word in re.findall(r"[^\W\d_]+", text.lower()):
        n = small_number(word)
        if n is not None:
            return n
    return None


def _money(text: str, today: date) -> tuple[int, Span] | None:
    got = numbers.parse_amount(text, today=today)
    if got.minor is not None and got.match is not None:
        return got.minor, (got.match.start, got.match.end)
    return None


def _email(text: str) -> tuple[str, Span] | None:
    if found := _EMAIL.search(text):
        return found[0].lower().rstrip("."), found.span()
    if found := _SPOKEN_EMAIL.search(text):
        return f"{found[1]}@{_DOT.sub('.', found[2])}".lower(), found.span()
    return None


def answer(text: str, field: Field, options: Sequence[Option], today: date) -> Any:
    """The person was asked for exactly this field, so the whole reply is about it."""
    text = normalise_text(text)
    body = clean_value(text)
    if not body:
        return None
    if field.kind == "money":
        got = _money(text, today)
        return got[0] if got else None
    if field.kind == "date":
        found = _date(text, today, field.future)
        return found[0] if found else None
    if field.kind == "month":
        month = _month(text, today)
        return month[0] if month else None
    if field.kind == "percent":
        cents = numbers.find_percentages(text, today=today)
        if cents:
            return cents[0].bps
        if dialogue.is_no(text) or _NO_TAX.search(text):
            return 0
        n = _number(text)
        return n * 100 if n is not None and n <= 100 else None
    if field.kind == "int":
        return _number(text)
    if field.kind == "bool":
        return False if _NO.search(text) else True if _YES.search(text) else None
    if field.kind == "email":
        mail = _email(text)
        return mail[0] if mail else None
    if field.kind == "phone":
        phone = _PHONE.search(text)
        return re.sub(r"[\s-]", "", phone[0]) if phone else None
    if dialogue.is_yes(text) or re.fullmatch(r"(?:no|nahi+n?|na)", body, re.IGNORECASE):
        return None         # "yes" is not a bank's name
    if field.kind in ("choice", "ref"):
        one, several = match_option(body, options)
        if one is not None:
            return one["value"]
        if several or not field.new or dialogue.is_question(text) or len(body.split()) > 7:
            return None
        return {"new": _title(body)}
    return body[:300]


def _title(name: str) -> str:
    return " ".join(w if any(c.isupper() for c in w) else w[:1].upper() + w[1:] for w in name.split())[:120]


def _labels(field: Field) -> list[str]:
    plain = re.sub(r"\([^)]*\)|[*:?]", " ", field.label)
    return sorted({" ".join(x.lower().split()) for x in (plain, *(w for w in field.words if not w.endswith("_"))) if x.strip()}, key=len, reverse=True)


def _mentions(text: str, fields: Sequence[Field]) -> list[tuple[int, int, Field, bool]]:
    """Where the sentence names a field: "amount 5 lakh, due 20 January". Longest name first, no overlaps."""
    found: list[tuple[int, int, Field, bool]] = []
    named = sorted(((label, f) for f in fields for label in _labels(f)), key=lambda x: -len(x[0]))
    for label, f in named:
        if len(label) < 2:
            continue
        body = r"[\s-]+".join(re.escape(w) for w in label.split())
        for m in re.finditer(rf"(?<![\w@.]){body}(?:'s)?(?![\w@])", text, re.IGNORECASE):
            if any(m.start() < e and s < m.end() for s, e, _, _ in found) or any(g is f for _, _, g, _ in found):
                continue
            strong = label == _labels(f)[0] or label not in ("for", "to", "from", "at", "as", "with", "by", "on", "in", "about")
            found.append((m.start(), m.end(), f, strong))
    return sorted(found, key=lambda x: x[0])


def _cut(segment: str) -> str:
    """A value runs to the next comma or full stop ("Globex, for calibration"), but not inside 1,50,000."""
    stop = re.search(r"(?<!\d)[,;\n]|,(?!\d)|[.](?:\s|$)|\s(?:and|aur)\s+(?=(?:the\s+)?(?:amount|date|name|due|for)\b)", segment)
    return segment[:stop.start()] if stop and stop.start() > 0 else segment


def read(text: str, fields: Sequence[Field], options: dict[str, list[Option]], today: date, *, form: bool = False) -> dict[str, Any]:
    """``form``: the words only describe the form's boxes, so what is left over ("Globex, calibration, 50,000") has a box too."""
    text = normalise_text(text)
    out: dict[str, Any] = {}
    used: list[Span] = []
    mentions = _mentions(text, fields)
    free = lambda s, e: not any(s < b and a < e for a, b in used)  # noqa: E731

    typed = ("money", "date", "month", "percent", "int", "email", "phone")
    for i, (_start, end, field, _strong) in enumerate(mentions):
        limit = mentions[i + 1][0] if i + 1 < len(mentions) else len(text)
        segment = text[end:limit]
        # "for calibration at 18% GST": the words after "for" stop where a figure with its own field begins
        if field.kind in typed:
            segment = segment[:60]
            value: Any = None
            span: Span | None = None
            if field.kind == "money" and (m := _money(segment, today)):
                value, span = m
            elif field.kind == "date" and (d := _date(segment, today, field.future)):
                value, span = d
            elif field.kind == "month" and (mo := _month(segment, today)):
                value, span = mo
            elif field.kind == "email" and (mail := _email(segment)):
                value, span = mail
            elif field.kind == "phone" and (ph := _PHONE.search(segment)):
                value, span = re.sub(r"[\s-]", "", ph[0]), ph.span()
            elif field.kind == "percent" and (pc := numbers.find_percentages(segment, today=today)):
                value, span = pc[0].bps, (pc[0].start, pc[0].end)
            elif field.kind in ("percent", "int"):
                near = re.match(r"^\W*(?:is|of|=|to|hai)?\W*([\w.]+)", segment)
                n = _number(near[1]) if near else None
                if n is not None and near and not re.match(r"\s*(?:lakh|crore|thousand|hazar|k\b|rupees|rs)", segment[near.end():], re.IGNORECASE):
                    value, span = (n * 100 if field.kind == "percent" else n), near.span(1)
            if field.kind in ("money", "int") and (value is None or _EACH.match(text[_start:end])):     # "5000 a month", "3 people"
                before = text[max(0, _start - 24):_start]
                shift = _start - len(before)
                near = re.search(r"(\d[\d,]*|[^\W\d_]+)[\s-]*$", before)
                n = _number(near[1]) if near and field.kind == "int" else None
                last = [a for a in numbers.find_amounts(text, today=today) if field.kind == "money" and 0 <= _start - a.end <= 1 and not a.ambiguous]
                if last:
                    value, span = last[0].minor, (last[0].start - end, last[0].end - end)
                elif near and n is not None:
                    value, span = n, (shift + near.start(1) - end, shift + near.end(1) - end)
            if value is not None and span is not None:
                out[field.name] = value
                used.append((end + span[0], end + span[1]))
        elif field.kind == "bool":
            before = text[max(0, _start - 14):_start]
            out[field.name] = not (_NO.search(before) or re.match(r"^\W*(?:no|off|nahi)\b", segment, re.IGNORECASE))
        elif field.kind in ("choice", "ref"):
            piece, begin = _own_words(_cut(segment), today)
            choices = options.get(field.name, [])
            one, several = match_option(piece, choices)
            if one is None and not several:         # "Lotus ki invoice banao": the name came before
                one, several = match_option(text, choices)
            if one is not None:
                out[field.name] = one["value"]
            elif not several and field.new and _strong is not None:
                before = _HINDI_NAME.match(text)
                name = _name(piece, today) or (_name(before[1], today) if before else None)
                if name:
                    out[field.name] = {"new": name}
            if field.name in out:
                used.append((end + begin, end + begin + len(piece)))
        elif _IS_CODE.search(field.label):          # "reference ARN 5566", "bill number AC-991"
            if (m := re.match(r"\W*(?:is\s+|hai\s+)?((?:[A-Za-z]{1,6}\s+(?=\S*\d))?[\w/.-]*\d[\w/-]*|[A-Z][\w/-]+)", segment)) and m[1].lower() not in _LEGAL:
                out[field.name] = m[1]
                used.append((end + m.start(1), end + m.end(1)))
        else:
            piece, begin = _own_words(_cut(segment), today)
            if clean_value(piece):
                out[field.name] = clean_value(piece)[:300]
                used.append((end + begin, end + begin + len(piece)))

    # What was said without naming its field.
    for field in fields:
        if field.name in out:
            continue
        if field.kind in ("choice", "ref"):
            one, _ = match_option(text, options.get(field.name, []))
            taken = {str(v) for v in out.values() if isinstance(v, str)}
            if one is not None and form and not field.required and not _says_all(text, one):
                continue        # a box nobody named that may stay empty: half a match is a guess
            if one is not None and field.label == "State" and not re.search(rf"\b(?:in|from|at|state)\s+{re.escape(str(one['label']))}\b", text, re.IGNORECASE):
                continue        # "Goa Foods" is a name, "in Goa" is a place
            if one is not None and str(one["value"]) not in taken:
                out[field.name] = one["value"]
        elif field.kind == "email" and (mail := _email(text)):
            out[field.name] = mail[0]
        elif field.kind == "phone" and (ph := _PHONE.search(text)):
            out[field.name] = re.sub(r"[\s-]", "", ph[0])
    # A percentage is never money, and a date's digits are never an amount: the parsers already know that.
    amounts = [a for a in numbers.find_amounts(text, today=today) if free(a.start, a.end) and not a.ambiguous
               and (a.currency_marked or a.scaled or not _COUNTER.search(text[:a.start]))]
    wanted = [f for f in fields if f.kind == "money" and f.name not in out and not (form and _SIDE_MONEY.search(f.label))]
    wanted.sort(key=lambda f: not f.required)
    if amounts and wanted and (len({a.minor for a in amounts}) == 1 or amounts[0].currency_marked or amounts[0].scaled):
        out[wanted[0].name] = amounts[0].minor
        used.append((amounts[0].start, amounts[0].end))
    cents = [c for c in numbers.find_percentages(text, today=today) if free(c.start, c.end)]
    for f, c in zip([f for f in fields if f.kind == "percent" and f.name not in out], cents, strict=False):
        out[f.name] = c.bps
    for f in fields:
        if f.kind == "percent" and f.name not in out and re.search(r"\b(?:no|without|bina|nil|zero|exempt\s+from)\s+(?:gst|tax)\b|\b(?:gst|tax)\s+(?:nahi+n?|nil|mat|exempt)\b", text, re.IGNORECASE):
            out[f.name] = 0
        elif f.kind == "month" and f.name not in out and (mo := _month(text, today)):
            out[f.name] = mo[0]
            used.append(mo[1])
    said = [d for d in dates.find_dates(text, today=today) if free(d.start, d.end)]
    open_dates = [f for f in fields if f.kind == "date" and f.name not in out]
    if len(said) == 1 and open_dates:
        f = next((x for x in open_dates if x.required), open_dates[0])
        got = _date(text[said[0].start:said[0].end], today, f.future)
        if got:
            out[f.name] = got[0]
    for f in fields:
        if f.kind == "text" and f.name not in out and any(w.endswith("_") for w in f.words) and (hit := _BEFORE_KE_LIYE.search(text)):
            piece = clean_value(hit[1].split(",")[-1])
            piece = re.split(r"\b(?:invoice|bill|advance|claim|entry|bana\w*|kar\w*|daal\w*|do|de|diya)\s+", piece, flags=re.IGNORECASE)[-1]
            chosen, _ = match_option(piece, [o for g in fields for o in options.get(g.name, [])])
            if piece and chosen is None and not any(isinstance(v, dict) and v.get("new", "").lower() == piece.lower() for v in out.values()):
                out[f.name] = piece[:300]
                used.append(hit.span(1))
    if named := _NAMED.search(text):
        f_name = next((f for f in fields if f.kind == "text" and f.name not in out and re.search(r"name|title", f"{f.name} {f.label}", re.IGNORECASE)), None)
        if f_name:
            piece = clean_value(_trim_figures(_cut(text[named.end():]), today))
            if piece:
                out[f_name.name] = piece[:300]
    for f in fields:            # "as design engineer in Karnataka": the state has its own box
        if f.kind == "text" and isinstance(out.get(f.name), str):
            for g in fields:
                label = next((str(o["label"]) for o in options.get(g.name, []) if o["value"] == out.get(g.name)), "")
                if len(label) > 3:
                    out[f.name] = re.sub(rf"\s+(?:in|at|from)\s+{re.escape(label)}\s*$", "", out[f.name], flags=re.IGNORECASE)
    if form:
        _leftover(text, fields, options, out, used, [m[0] for m in mentions], today)
    return out


_IS_CODE = re.compile(r"\b(?:number|no|code|reference|gstin|pan|uan|ifsc|hsn|sac|id|arn|cin|tan)\b", re.IGNORECASE)
_SIDE_MONEY = re.compile(r"charge|discount|fee\b|limit|\btds\b|minimum|round|tax\b|advance adjusted", re.IGNORECASE)     # only when the person names it
_NOUNS = re.compile(r"(?:salary|amount|rate|price|recover\w*|limit|quantity|total|basic|gross|pay|instal\w*|per\s+month|a\s+month|each)", re.IGNORECASE)


def _says_all(text: str, option: Option) -> bool:
    """Every word of the choice was said."""
    said = set(_tokens(text))
    words = _tokens(_CODE_FIRST.sub("", str(option["label"])))
    return bool(words) and all(w in said for w in words)


def _leftover(text: str, fields: Sequence[Field], options: dict[str, list[Option]], out: dict[str, Any], used: list[Span], named: list[int], today: date) -> None:
    """Give phrases nobody claimed to the text boxes that must be filled, in the order they were said."""
    open_boxes = [f for f in fields if f.kind == "text" and f.required and f.name not in out and not _IS_CODE.search(f.label)]
    every = [o for f in fields for o in options.get(f.name, [])]
    at, given = 0, []
    for part in re.split(r"(?<!\d),|,(?!\d)|;|\n", text):
        start, at = at, at + len(part) + 1
        stop = min((s - start for s in named if start < s < start + len(part)), default=len(part))
        raw = _trim_figures(part[:stop], today)
        phrase = re.sub(r"\s+(?:card|above|over|below|under)$", "", clean_value(raw), flags=re.IGNORECASE)
        stop = min(stop, len(raw))
        if not open_boxes:
            break
        chosen = match_option(phrase, every)[0]
        own = _tokens(phrase)
        if (not phrase or not re.search(r"[^\W\d_]{2}", phrase) or any(start == s for s in named) or any(s < start + stop and start < e for s, e in used)
                or (chosen and sum(w in _tokens(str(chosen["label"])) for w in own) * 2 > len(own)) or re.search(r"\d{3}", phrase) or _NOUNS.fullmatch(phrase)):
            continue
        out[open_boxes.pop(0).name] = phrase[:300]
        given.append(phrase)
    about = [f for f in fields if f.kind == "text" and f.required and f.name not in out and re.search(r"description|narration|title|what", f.label, re.IGNORECASE)]
    if len(given) == 1 and about:       # a claim's title and its first line ask for the same words
        out[about[0].name] = given[0]


def _own_words(piece: str, today: date) -> tuple[str, int]:
    """The words of a value without the figures around them, and where they start: " 42,000 cloud hosting" -> "cloud hosting"."""
    begin = 0
    for found in (*numbers.find_amounts(piece, today=today), *dates.find_dates(piece, today=today), *numbers.find_percentages(piece, today=today)):
        if not piece[begin:found.start].strip(" ,₹") and found.end > begin:
            begin = found.end
    if begin and (joiner := re.match(r"\s*(?:for|of|towards|ka|ki|ke|ke\s+liye)\s+", piece[begin:], re.IGNORECASE)):
        begin += joiner.end()
    if not piece[begin:].strip():
        begin = 0 if not re.search(r"\d", piece) else begin
    return _trim_figures(piece[begin:], today), begin


def _trim_figures(piece: str, today: date) -> str:
    """Words up to the first amount, date or percentage: those belong to other fields."""
    starts = [a.start for a in numbers.find_amounts(piece, today=today) if a.confidence >= 0.6]
    starts += [d.start for d in dates.find_dates(piece, today=today)] + [c.start for c in numbers.find_percentages(piece, today=today)]
    cut = min((s for s in starts if s > 2), default=None)
    if cut is None:
        return piece
    return re.sub(r"\s+(?:at|of|on|for|by|plus|with|@|ka|ke|ko|se|worth|due|dated|₹|rs\.?|gst)\s*$", "", piece[:cut].rstrip(), flags=re.IGNORECASE)


def corrected(text: str, fields: Sequence[Field]) -> set[str]:
    """The fields these words set outright: "the customer name is just Rohan Traders", "amount should be 5,000"."""
    text = normalise_text(text)
    return {f.name for _, end, f, _ in _mentions(text, fields) if _IS_JUST.match(text[end:])}


def _name(piece: str, today: date) -> str | None:
    name = clean_value(_WHO.sub("", _IS_JUST.sub("", _trim_figures(piece, today)).strip()))
    while (cut := _VERB.sub("", name, count=1)) != name:
        name = cut
    name = re.split(r"\s+(?:for|at|of|worth|due|by|on|ke\s+liye|ka|ko|se)\b", name, maxsplit=1, flags=re.IGNORECASE)[0].strip(" ,.")
    return _title(name) if name and len(name) > 1 and not name.isdigit() and len(name.split()) <= 6 else None


def show(field: Field, value: Any, options: Sequence[Option] = ()) -> str:
    """The value as the person would say it."""
    if isinstance(value, dict) and "new" in value:
        return f"{value['new']} (new)"
    if field.kind == "money":
        return format_inr(int(value), paise=int(value) % 100 != 0)
    if field.kind == "percent":
        return "No GST" if not int(value) and "GST" in field.label else f"{int(value) / 100:g}%"
    if field.kind == "date":
        return f"{date.fromisoformat(str(value)):%d %b %Y}"
    if field.kind == "month":
        return f"{date.fromisoformat(str(value)):%B %Y}"
    if field.kind == "bool":
        return "Yes" if value else "No"
    if field.kind in ("choice", "ref"):
        return next((str(o["label"]) for o in options if str(o["value"]) == str(value)), str(value))
    return str(value)
