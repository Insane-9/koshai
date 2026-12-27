"""What was paid to, or received from, one person: read from the saved entries, never from the chat and never by a model."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from koshai.core.clock import today_ist
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.money import format_inr
from koshai.modules.assistant import dialogue, recall
from koshai.modules.capture.nlu import intent as nlu
from koshai.modules.capture.nlu.words import fold
from koshai.modules.capture.service import _EFFECTIVE_STATUS
from koshai.modules.copilot.tools import period

_MONEY = re.compile(r"\b(?:paid|pay|gave|give|given|sent|send|received|receive|got|get|owe[sd]?|diy[ae]|diye|mil[aei]|bheja|bheje|liy[ae]|total|len\s*den|spent)\b|दिया|दिए|दिये|मिला|मिले|भेजा|भेजे|लिया|लिए|कुल|टोटल", re.IGNORECASE)
_HOW_MUCH = re.compile(r"\b(?:how\s+much|what|total|kitn[aei]|kul|all)\b|कितन|कुल|टोटल", re.IGNORECASE)
_START = date(2000, 1, 1)
_FROM_THE_BEGINNING = 500       # names looked at; far more people than a small business pays


def asks(text: str) -> bool:
    return dialogue.is_question(text) and bool(_HOW_MUCH.search(text)) and bool(_MONEY.search(text))


def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[^\W\d_][\w\u0900-\u097f]*", text) if len(w) > 2 and nlu._is_name(w)]


def _names(text: str, known: list[str]) -> list[str]:
    """The saved names these words mean. "Anil" means "Anil Kumar"; two different Anils are both returned."""
    said = _words(_MONEY.sub(" ", _HOW_MUCH.sub(" ", re.sub(r"कितन\S*", " ", text))))
    heard, sounds = {fold(w) for w in said}, {recall._sound(w) for w in said if len(recall._sound(w)) > 1}
    # The same letters win. The same sound is only for a name written in the other script.
    exact = [n for n in known if any(fold(w) in heard for w in _words(n))]
    return exact or [n for n in known if any(recall._sound(w) in sounds and (w.isascii() != all(x.isascii() for x in said)) for w in _words(n))]


async def find(tx: Tx, p: Principal, text: str) -> dict[str, Any] | None:
    """Totals for the person this question names. None = it names nobody the person asking may see entries for."""
    start, end = period(text, today_ist(), _START)
    seen = {"own": not (p.can("capture.read") or p.can("capture.review")), "me": p.user_id}
    rows = await tx.fetch_all(
        "SELECT x.counterparty, x.kind, x.effective_status AS status, x.amount_minor, x.entry_date FROM ("  # noqa: S608 - constant SQL, bound params
        "SELECT d.counterparty, d.kind, d.amount_minor, d.entry_date, d.created_by, d.created_at, "
        f"      {_EFFECTIVE_STATUS} AS effective_status, coalesce(d.posted_entry_id, jp.posted_entry_id) AS entry_id "
        "FROM capture_drafts d LEFT JOIN journal_proposals jp ON jp.org_id = d.org_id AND jp.id = d.journal_proposal_id "
        "WHERE d.org_id = app.current_org() AND d.counterparty IS NOT NULL AND d.amount_minor IS NOT NULL "
        "AND d.kind IN ('expense', 'claim', 'income', 'bill', 'invoice') AND d.status <> 'discarded') x "
        "WHERE x.effective_status <> 'rejected' AND (NOT %(own)s OR x.created_by = %(me)s) "
        "AND NOT EXISTS (SELECT 1 FROM journal_entries r WHERE r.org_id = app.current_org() AND r.reverses_entry_id = x.entry_id) "
        "ORDER BY x.created_at DESC", seen)
    known = list(dict.fromkeys(str(r["counterparty"]) for r in rows))[:_FROM_THE_BEGINNING]
    names = _names(text, known)
    if not names:
        return None
    theirs = [r for r in rows if r["counterparty"] in names and r["entry_date"] and start <= r["entry_date"] <= end]
    saved = [r for r in theirs if r["status"] in ("confirmed", "posted")]
    return {"names": names, "start": None if start == _START else start, "end": end, "rows": saved, "drafts": len(theirs) - len(saved)}


def _sum(rows: list[Any], *kinds: str) -> int:
    return sum(int(r["amount_minor"]) for r in rows if r["kind"] in kinds)


def answer(found: dict[str, Any], *, hinglish: bool) -> str:
    rows = found["rows"]
    who = " / ".join(dict.fromkeys(found["names"][:4]))
    when = ""
    if found["start"]:
        same = found["start"] == found["end"]
        when = f" ({found['start']:%d %b %Y})" if same else f" ({found['start']:%d %b} to {found['end']:%d %b %Y})"
    drafts = found["drafts"]
    unsaved = "" if not drafts else f" {drafts} draft abhi save nahi hui, isliye gini nahi." if hinglish else f" {drafts} draft{'' if drafts == 1 else 's'} not saved yet, so not counted."
    if not rows:
        return (f"{who} ke naam par{when} koi entry save nahi hai." if hinglish else f"There is no saved entry for {who}{when}.") + unsaved

    def money(minor: int) -> str:
        return format_inr(minor, paise=minor % 100 != 0)

    parts = [("You paid {n}", "Aapne {n} diye", _sum(rows, "expense", "claim")), ("You received {n}", "Aapko {n} mile", _sum(rows, "income")),
             ("Bills from them come to {n}", "Unke bill {n} ke hain", _sum(rows, "bill")), ("Invoices to them come to {n}", "Unko {n} ke invoice bheje", _sum(rows, "invoice"))]
    told = [(hi if hinglish else en).format(n=money(minor)) for en, hi, minor in parts if minor]
    waiting = sum(1 for r in rows if r["status"] == "confirmed")
    count = len(rows)
    out = f"{who}{when}: " + ". ".join(told) + ". "
    out += f"Yeh {count} save ki hui {'entry' if count == 1 else 'entries'} se hai." if hinglish else f"This is from {count} saved {'entry' if count == 1 else 'entries'}."
    if waiting:
        out += f" Inmein se {waiting} approval ke liye hai." if hinglish else f" {waiting} of them {'is' if waiting == 1 else 'are'} still waiting for approval."
    return out + unsaved
