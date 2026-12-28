"""Mira asks a customer when they will pay.

The owner makes a link for one unpaid invoice and sends it themselves. The customer opens it, with no account, and
talks to Mira or picks a date. Mira only listens and suggests: what counts is what the customer confirms on screen.
Nothing here posts to the ledger, because a promise is not a payment.
"""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
import structlog
from pydantic import BaseModel, ConfigDict, Field

from koshai.ai import cache
from koshai.ai.gateway import AIError
from koshai.core import security
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound, RateLimited
from koshai.core.money import format_inr
from koshai.modules.capture.nlu.dates import IST, find_dates
from koshai.modules.commerce import common
from koshai.modules.reminders import service as reminders

log = structlog.get_logger("commerce.talks")
LINK_DAYS = 14
LONGEST_PROMISE_DAYS = 180
MAX_CALLS = 3
CALL_SECONDS = 180
Language = Literal["en-IN", "hi-IN", "bn-IN", "ta-IN", "te-IN", "mr-IN", "gu-IN", "kn-IN", "ml-IN", "pa-IN", "od-IN"]
LANGUAGE_NAMES = {"en-IN": "English", "hi-IN": "Hindi", "bn-IN": "Bengali", "ta-IN": "Tamil", "te-IN": "Telugu", "mr-IN": "Marathi",
                  "gu-IN": "Gujarati", "kn-IN": "Kannada", "ml-IN": "Malayalam", "pa-IN": "Punjabi", "od-IN": "Odia"}
# The line about the invoice, then what the customer is asked to do.
MESSAGES = {
    "en-IN": ("Invoice {n}: {a}. Payment date: {d}.", "Please open this link and tell us which day you will pay."),
    "hi-IN": ("इनवॉइस {n}: {a}। भुगतान की तारीख: {d}।", "कृपया यह लिंक खोलकर बताएँ कि आप किस दिन भुगतान करेंगे।"),
    "bn-IN": ("ইনভয়েস {n}: {a}। টাকা দেওয়ার তারিখ: {d}।", "অনুগ্রহ করে এই লিঙ্কটি খুলে জানান আপনি কোন দিন টাকা দেবেন।"),
    "ta-IN": ("இன்வாய்ஸ் {n}: {a}. செலுத்த வேண்டிய தேதி: {d}.", "இந்த இணைப்பைத் திறந்து எந்த நாளில் பணம் செலுத்துவீர்கள் என்று தெரிவிக்கவும்."),
    "te-IN": ("ఇన్‌వాయిస్ {n}: {a}. చెల్లించాల్సిన తేదీ: {d}.", "దయచేసి ఈ లింక్ తెరిచి మీరు ఏ రోజు చెల్లిస్తారో తెలియజేయండి."),
    "mr-IN": ("इनव्हॉइस {n}: {a}. पैसे देण्याची तारीख: {d}.", "कृपया ही लिंक उघडून तुम्ही कोणत्या दिवशी पैसे द्याल ते कळवा."),
    "gu-IN": ("ઇન્વોઇસ {n}: {a}. ચુકવણીની તારીખ: {d}.", "કૃપા કરીને આ લિંક ખોલીને જણાવો કે તમે કયા દિવસે ચુકવણી કરશો."),
    "kn-IN": ("ಇನ್‌ವಾಯ್ಸ್ {n}: {a}. ಪಾವತಿಸಬೇಕಾದ ದಿನಾಂಕ: {d}.", "ದಯವಿಟ್ಟು ಈ ಲಿಂಕ್ ತೆರೆದು ನೀವು ಯಾವ ದಿನ ಪಾವತಿಸುತ್ತೀರಿ ಎಂದು ತಿಳಿಸಿ."),
    "ml-IN": ("ഇൻവോയ്സ് {n}: {a}. പണം നൽകേണ്ട തീയതി: {d}.", "ദയവായി ഈ ലിങ്ക് തുറന്ന് ഏത് ദിവസം പണം നൽകുമെന്ന് അറിയിക്കൂ."),
    "pa-IN": ("ਇਨਵੌਇਸ {n}: {a}। ਭੁਗਤਾਨ ਦੀ ਤਾਰੀਖ: {d}।", "ਕਿਰਪਾ ਕਰਕੇ ਇਹ ਲਿੰਕ ਖੋਲ੍ਹ ਕੇ ਦੱਸੋ ਕਿ ਤੁਸੀਂ ਕਿਸ ਦਿਨ ਭੁਗਤਾਨ ਕਰੋਗੇ।"),
    "od-IN": ("ଇନଭଏସ୍ {n}: {a}। ଟଙ୍କା ଦେବାର ତାରିଖ: {d}।", "ଦୟାକରି ଏହି ଲିଙ୍କ ଖୋଲି କେଉଁ ଦିନ ଟଙ୍କା ଦେବେ ଜଣାନ୍ତୁ।"),
}
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
_SELECT = (
    "SELECT t.id, t.invoice_id, t.customer_id, t.language, t.status, t.answer, t.promised_on, t.promised_minor, t.note, "
    "       t.answered_at, t.calls, t.opened_at, t.expires_at, t.created_by, t.created_at, i.number AS invoice_number, "
    "       i.due_date, i.total_minor - i.settled_minor AS open_minor, i.status AS invoice_status, pt.name AS customer_name, "
    "       e.name AS entity_name, t.status = 'open' AND t.expires_at <= now() AS expired "
    "FROM payment_talks t JOIN invoices i ON i.org_id = t.org_id AND i.id = t.invoice_id "
    "JOIN parties pt ON pt.org_id = t.org_id AND pt.id = t.customer_id "
    "JOIN entities e ON e.org_id = i.org_id AND e.id = i.entity_id WHERE t.org_id = app.current_org() ")


class CreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    language: Language = "en-IN"
    note: str | None = Field(default=None, max_length=300)


class AnswerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: Literal["promise", "paid", "question", "stop"]
    promised_on: date | None = None
    promised_minor: int | None = Field(default=None, gt=0, le=10**15)
    note: str | None = Field(default=None, max_length=500)


# -- the owner's side ---------------------------------------------------------------------


async def create(c: Container, tx: Tx, p: Principal, invoice_id: uuid.UUID, body: CreateIn) -> dict[str, Any]:
    if p.user_id is None:
        raise Forbidden("A person has to make this link.")
    inv = await tx.fetch_one(
        "SELECT id, customer_id, number, doc_type, status, currency, due_date, total_minor - settled_minor AS open_minor FROM invoices "
        "WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": invoice_id})
    if inv is None:
        raise NotFound("Invoice not found.")
    if inv["status"] != "posted" or inv["doc_type"] == "credit_note" or inv["open_minor"] <= 0:
        raise Conflict("There is nothing left to collect on this invoice.", code="nothing_due")
    if inv["currency"] != "INR":
        raise Conflict("Mira can only talk about rupee invoices for now.", code="rupees_only")
    if await tx.fetch_val("SELECT 1 FROM payment_talks WHERE org_id = app.current_org() AND customer_id = %(c)s AND answer = 'stop' LIMIT 1",
                          {"c": inv["customer_id"]}):
        raise Conflict("This customer asked not to be contacted by Mira. Please speak to them yourself.", code="asked_to_stop")
    # A new link replaces the old one, so an old message cannot be answered by mistake.
    await tx.execute("UPDATE payment_talks SET status = 'withdrawn' WHERE org_id = app.current_org() AND invoice_id = %(i)s AND status = 'open'",
                     {"i": invoice_id})
    token = security.new_token()
    row = await tx.fetch_one(
        "INSERT INTO payment_talks (org_id, invoice_id, customer_id, token_hash, language, expires_at, created_by) "
        "VALUES (app.current_org(), %(i)s, %(c)s, %(h)s, %(l)s, %(e)s, %(u)s) RETURNING id",
        {"i": invoice_id, "c": inv["customer_id"], "h": security.token_digest(token), "l": body.language,
         "e": datetime.now(UTC) + timedelta(days=LINK_DAYS), "u": p.user_id})
    assert row is not None
    await tx.audit("commerce.payment_talk_created", "invoice", invoice_id, {"talk_id": str(row["id"]), "language": body.language})
    talk = await get(tx, row["id"])
    # The token rides in the fragment, which browsers never send to a server. It is shown once and not stored.
    link = f"{c.settings.public_url.rstrip('/')}/talk#t={token}"
    return {**talk, "link": link}


async def write_message(c: Container, talk: dict[str, Any], note: str | None = None) -> dict[str, Any]:
    """The words the owner sends. Called after the link is saved, so nothing in the database waits for a translator.

    The amount and date are in fixed words: a translator once turned 2026 into 2027. Only the owner's own note is translated.
    """
    language = talk["language"]
    about, ask = MESSAGES[language]
    values = {"n": talk["invoice_number"], "a": format_inr(talk["open_minor"]), "d": f"{talk['due_date']:%d-%m-%Y}"}
    own = " ".join((note or "").split())
    translated = await _translate(c, own, "en-IN", language) if own and language != "en-IN" else None
    paragraphs = [f"{talk['customer_name']},", about.format(**values), translated or own, f"{ask}\n{talk['link']}", talk["entity_name"]]
    return {**talk, "message": "\n\n".join(x for x in paragraphs if x), "note_translated": translated is not None}


async def _translate(c: Container, text: str, source: str, target: str) -> str | None:
    """None when it could not be done with every figure still in it."""
    if not c.ai.available:
        return None
    key = cache.key("payment-note", source, target, text)
    out: str | None = cache.TRANSLATIONS.get(key)
    if out is None:
        try:
            out = await asyncio.wait_for(c.ai.translate(text, source=source, target=target), 10)
        except (AIError, TimeoutError) as exc:
            log.info("talks.not_translated", source=source, target=target, reason=getattr(exc, "code", None) or type(exc).__name__)
            return None
        cache.TRANSLATIONS.put(key, out, size=len(out.encode()))

    def figures(value: str) -> list[int]:
        return sorted(int(x) for x in re.findall(r"\d+", value))    # \\d and int() read every script's digits

    return out if figures(out) == figures(text) else None


async def note_in_english(c: Container, talk: dict[str, Any]) -> dict[str, Any]:
    """What a customer wrote, for an owner who does not read that language."""
    if not talk["note"]:
        raise NotFound("This customer did not write anything.")
    english = await _translate(c, talk["note"], "auto", "en-IN")
    if english is None:
        raise Conflict("This could not be translated reliably. Please ask someone who reads the language.", code="not_translated")
    return {"english": english}


async def list_for_invoice(tx: Tx, invoice_id: uuid.UUID) -> dict[str, Any]:
    return {"items": await tx.fetch_all(_SELECT + "AND t.invoice_id = %(i)s ORDER BY t.created_at DESC LIMIT 20", {"i": invoice_id})}


async def promises(tx: Tx) -> dict[str, Any]:
    """The latest answer for each invoice that is still unpaid, soonest promise first."""
    rows = await tx.fetch_all(
        "SELECT * FROM (SELECT DISTINCT ON (s.invoice_id) s.* FROM (" + _SELECT + "AND t.status = 'answered') s "  # noqa: S608 - constant text
        "ORDER BY s.invoice_id, s.answered_at DESC) latest WHERE latest.open_minor > 0 AND latest.invoice_status = 'posted' "
        "ORDER BY latest.promised_on NULLS LAST, latest.answered_at DESC LIMIT 200", {})
    today = common.today()
    for row in rows:
        row["broken"] = bool(row["promised_on"] and row["promised_on"] < today)
    return {"items": rows, "promised_minor": sum(min(r["promised_minor"], r["open_minor"]) for r in rows if r["promised_minor"] and not r["broken"]),
            "broken_minor": sum(min(r["promised_minor"], r["open_minor"]) for r in rows if r["broken"])}


async def withdraw(tx: Tx, talk_id: uuid.UUID) -> dict[str, Any]:
    changed = await tx.execute("UPDATE payment_talks SET status = 'withdrawn' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'open'",
                               {"i": talk_id})
    talk = await get(tx, talk_id)
    if not changed:
        raise Conflict("This link has already been answered or withdrawn.", code="talk_closed")
    await tx.audit("commerce.payment_talk_withdrawn", "invoice", talk["invoice_id"], {"talk_id": str(talk_id)})
    return talk


async def get(tx: Tx, talk_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(_SELECT + "AND t.id = %(i)s" + (" FOR UPDATE OF t" if lock else ""), {"i": talk_id})
    if row is None:
        raise NotFound("This link was not found.")
    return row


# -- the customer's side: no account, only the link ---------------------------------------


async def _resolve(c: Container, secret: str | None, ip: str | None) -> tuple[uuid.UUID, uuid.UUID]:
    allowed, retry = await c.limiter.hit(f"talk:ip:{ip or 'unknown'}", 60, 600)
    if not allowed:
        raise RateLimited("Too many attempts. Please wait a few minutes.", details={"retry_after": retry})
    row = None
    if secret and _TOKEN.match(secret):
        async with c.db.system() as tx:
            row = await tx.fetch_one("SELECT org_id, talk_id FROM app.resolve_talk_token(%(h)s)", {"h": security.token_digest(secret)})
    if row is None:
        raise NotFound("This link is not valid.", code="link_invalid")
    return row["org_id"], row["talk_id"]


def _still_open(talk: dict[str, Any]) -> None:
    if talk["status"] == "withdrawn":
        raise Conflict("This link was replaced or withdrawn.", code="link_withdrawn")
    if talk["status"] == "answered":
        raise Conflict("This link has already been answered.", code="link_used")
    if talk["expired"]:
        raise Conflict("This link has expired.", code="link_expired")


async def _voice_note(tx: Tx, talk_id: uuid.UUID) -> dict[str, Any] | None:
    from koshai.modules.commerce import voice_notes

    return await voice_notes.for_customer(tx, talk_id)


async def voice_note_sound(c: Container, secret: str | None, *, original: bool, ip: str | None) -> bytes:
    from koshai.modules.commerce import voice_notes

    org_id, talk_id = await _resolve(c, secret, ip)
    async with c.db.tenant(org_id, None, actor_kind="customer", request_ip=ip) as tx:
        _still_open(await get(tx, talk_id))
        return await voice_notes.sound(c, tx, talk_id, original=original, approved_only=True)


def _public(c: Container, talk: dict[str, Any]) -> dict[str, Any]:
    paid = talk["open_minor"] <= 0 or talk["invoice_status"] != "posted"
    return {"seller": talk["entity_name"], "customer": talk["customer_name"], "invoice_number": talk["invoice_number"],
            "due_date": talk["due_date"], "open_minor": max(0, talk["open_minor"]), "language": talk["language"], "paid": paid,
            "today": common.today(), "latest_date": common.today() + timedelta(days=LONGEST_PROMISE_DAYS),
            "voice": bool(not paid and talk["calls"] < MAX_CALLS and voice_ready(c)), "call_seconds": CALL_SECONDS}


async def open_link(c: Container, secret: str | None, *, ip: str | None) -> dict[str, Any]:
    org_id, talk_id = await _resolve(c, secret, ip)
    async with c.db.tenant(org_id, None, actor_kind="customer", request_ip=ip) as tx:
        talk = await get(tx, talk_id)
        _still_open(talk)
        await tx.execute("UPDATE payment_talks SET opened_at = coalesce(opened_at, now()) WHERE org_id = app.current_org() AND id = %(i)s", {"i": talk_id})
        return {**_public(c, talk), "voice_note": await _voice_note(tx, talk_id)}


async def read_date(c: Container, secret: str | None, text: str, *, ip: str | None) -> dict[str, Any]:
    """The last usable day someone named. Only a suggestion: the page shows it and the customer confirms or changes it."""
    await _resolve(c, secret, ip)
    today = common.today()
    good = [m.value for m in find_dates(text, today=today) if m.value and today <= m.value <= today + timedelta(days=LONGEST_PROMISE_DAYS)]
    return {"promised_on": good[-1] if good else None}


async def answer(c: Container, secret: str | None, body: AnswerIn, *, ip: str | None) -> dict[str, Any]:
    org_id, talk_id = await _resolve(c, secret, ip)
    async with c.db.tenant(org_id, None, actor_kind="customer", request_ip=ip) as tx:
        talk = await get(tx, talk_id, lock=True)
        _still_open(talk)
        if talk["open_minor"] <= 0 or talk["invoice_status"] != "posted":
            raise Conflict("This invoice is already settled. Thank you.", code="already_settled")
        today, on, amount = common.today(), None, None
        note = " ".join((body.note or "").split()) or None
        if body.answer == "promise":
            on, amount = body.promised_on, body.promised_minor or talk["open_minor"]
            if on is None or not today <= on <= today + timedelta(days=LONGEST_PROMISE_DAYS):
                raise Invalid("Pick a day from today up to six months ahead.", code="bad_date")
            if amount > talk["open_minor"]:
                raise Invalid("That is more than what is due.", code="too_much")
        elif body.answer == "question" and note is None:
            raise Invalid("Please write your question.", code="empty_question")
        await tx.execute(
            "UPDATE payment_talks SET status = 'answered', answer = %(a)s, promised_on = %(d)s, promised_minor = %(m)s, note = %(n)s, "
            "answered_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
            {"a": body.answer, "d": on, "m": amount, "n": note, "i": talk_id})
        if body.answer == "stop":  # every other link this customer holds stops too
            await tx.execute("UPDATE payment_talks SET status = 'withdrawn' WHERE org_id = app.current_org() AND customer_id = %(c)s "
                             "AND status = 'open'", {"c": talk["customer_id"]})
        await tx.audit("commerce.payment_talk_answered", "invoice", talk["invoice_id"],
                       {"talk_id": str(talk_id), "answer": body.answer, "promised_on": on.isoformat() if on else None, "promised_minor": amount})
        who, number = talk["customer_name"], talk["invoice_number"]
        title = {"promise": f"{who} will pay {format_inr(amount or 0)} on {on:%d %b}" if on else "",
                 "paid": f"{who} says {number} is already paid", "question": f"{who} has a question about {number}",
                 "stop": f"{who} asked Mira not to contact them again"}[body.answer]
        await common.notify(tx, permission="commerce.invoices.manage", kind="commerce.payment_talk_answered", title=title,
                            body=note or f"Invoice {number}", link="/receivables?tab=promises", user_id=talk["created_by"],
                            severity="success" if body.answer == "promise" else "warning")
        if on is not None:
            await _remind_owner(tx, talk, on)
    return {"answer": body.answer, "promised_on": on, "promised_minor": amount, "seller": talk["entity_name"]}


async def _remind_owner(tx: Tx, talk: dict[str, Any], on: date) -> None:
    """The morning after the promised day, ask the owner to check. It stays quiet about nothing else."""
    at = datetime.combine(on + timedelta(days=1), datetime.min.time(), IST) + timedelta(hours=10)
    title = f"Check that {talk['customer_name']} paid {talk['invoice_number']}, promised for {on:%d %b}"
    row = await tx.fetch_one(
        "INSERT INTO reminders (org_id, user_id, kind, title, due_at) VALUES (app.current_org(), %(u)s, 'general', %(t)s, %(at)s) RETURNING id",
        {"u": talk["created_by"], "t": title[:200], "at": at})
    assert row is not None
    await reminders.schedule(tx, row["id"], at)


# -- voice: a Sarvam Voice Agent, in the browser, so no phone number is needed ------------


def voice_ready(c: Container) -> bool:
    s = c.settings
    return bool(c.ai.provider == "sarvam" and s.sarvam_talk_key and s.sarvam_talk_org and s.sarvam_talk_workspace and s.sarvam_talk_agent
                and not c.spend.paused)


async def start_call(c: Container, secret: str | None, language: str, *, ip: str | None) -> dict[str, Any]:
    """A one-use address for one call. The key stays here. Counted before it starts, at the longest a call may last."""
    org_id, talk_id = await _resolve(c, secret, ip)
    if not voice_ready(c):
        raise Conflict("Talking is not available right now. Please pick a date instead.", code="voice_off")
    async with c.db.tenant(org_id, None, actor_kind="customer", request_ip=ip) as tx:
        talk = await get(tx, talk_id, lock=True)
        _still_open(talk)
        if talk["calls"] >= MAX_CALLS:
            raise Conflict("Please pick a date instead.", code="too_many_calls")
        await c.spend.bill_to_user(tx, talk["created_by"])      # the call uses the credits of whoever sent the link
        if c.spend.refusal:
            raise Conflict("Talking is not available right now. Please pick a date instead.", code="voice_off")
        await tx.execute("UPDATE payment_talks SET calls = calls + 1 WHERE org_id = app.current_org() AND id = %(i)s", {"i": talk_id})
        known = _public(c, talk)
    s = c.settings
    assert s.sarvam_talk_key is not None
    url = (f"{s.sarvam_agents_url.rstrip('/')}/orgs/{s.sarvam_talk_org}/workspaces/{s.sarvam_talk_workspace}"
           f"/apps/{s.sarvam_talk_agent}/url")
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            r = await client.get(url, params={"interaction_type": "call"}, headers={"X-API-Key": s.sarvam_talk_key.get_secret_value()})
        data = r.json() if r.is_success else {}
    except (httpx.HTTPError, ValueError):
        data = {}
    address = urlsplit(str(data.get("url", "")))
    if address.scheme != "wss" or not (address.hostname or "").endswith(".sarvam.ai"):
        raise Conflict("Mira could not pick up. Please pick a date instead.", code="voice_off")
    await c.spend.record_call(CALL_SECONDS)
    return {"url": data["url"], "language_name": LANGUAGE_NAMES[language], "variables": call_variables(known), "seconds": CALL_SECONDS}


def call_variables(talk: dict[str, Any]) -> dict[str, str]:
    """What the agent may know: only what is already printed on the customer's own invoice."""
    return {"customer_name": talk["customer"], "seller_name": talk["seller"], "invoice_number": talk["invoice_number"],
            "amount_due": format_inr(talk["open_minor"]), "due_date": f"{talk['due_date']:%d %B %Y}", "today": f"{talk['today']:%d %B %Y}"}
