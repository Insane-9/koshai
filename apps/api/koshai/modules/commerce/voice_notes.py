"""The owner's own voice on a payment link, in the customer's language (Sarvam Content Studio dubbing).

Someone records half a minute at most. If the customer reads another language, Sarvam says the same thing in that
language in the same voice. The person listens and reads what it says in English, and only then can the customer hear
it: a translated amount nobody checked must never go out in the owner's own voice.
"""

from __future__ import annotations

import math
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from koshai.ai import audio, dubbing
from koshai.ai.gateway import AIError
from koshai.ai.spend import SWITCHED_OFF
from koshai.core import storage
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound, RateLimited
from koshai.core.registry import job
from koshai.modules.capture.service import scope
from koshai.modules.commerce import common, talks

log = structlog.get_logger("commerce.voice_notes")
SHORTEST, LONGEST = 3, 30
MAX_BYTES = 4 * 1024 * 1024
DUBS_A_DAY = 5  # for one workspace: one Sarvam key serves everyone on this server
CHECK_EVERY = 45
GIVE_UP = timedelta(minutes=20)
_FIELDS = ("id, talk_id, spoken, language, seconds, status, source_id, dubbed_id, job_id, words, words_english, approved_at, heard_at, "
           "created_by, created_at")


def can_dub(c: Container) -> bool:
    return c.ai.provider == "sarvam" and c.settings.sarvam_api_key is not None and not c.spend.paused


def _shown(note: dict[str, Any] | None) -> dict[str, Any] | None:
    if note is None:
        return None
    return {k: note[k] for k in ("id", "spoken", "language", "seconds", "status", "words", "words_english", "heard_at", "created_at")}


async def _live(tx: Tx, talk_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any] | None:
    return await tx.fetch_one(
        f"SELECT {_FIELDS} FROM talk_voice_notes WHERE org_id = app.current_org() AND talk_id = %(t)s AND status <> 'removed' "  # noqa: S608 - constant
        f"ORDER BY created_at DESC LIMIT 1{' FOR UPDATE' if lock else ''}", {"t": talk_id})


async def state(c: Container, tx: Tx, talk_id: uuid.UUID) -> dict[str, Any]:
    await talks.get(tx, talk_id)
    return {"note": _shown(await _live(tx, talk_id)), "can_dub": can_dub(c), "longest_seconds": LONGEST}


async def create(c: Container, p: Principal, talk_id: uuid.UUID, data: bytes, spoken: str) -> dict[str, Any]:
    if p.user_id is None or p.session_id is None:
        raise Forbidden("A person has to record this.")
    try:
        wav, length = audio.plain_wav(data)
    except ValueError:
        raise Invalid("That recording could not be read.", code="bad_recording") from None
    if length < SHORTEST:
        raise Invalid("Please speak for at least three seconds.", code="too_short")
    if length > LONGEST + 1:
        raise Invalid("Please keep it under half a minute.", code="too_long")
    seconds = min(LONGEST, math.ceil(length))
    async with scope(c, p) as tx:
        talk = await talks.get(tx, talk_id, lock=True)
        if talk["status"] != "open" or talk["expired"]:
            raise Conflict("This link is no longer open.", code="talk_closed")
        same = talk["language"] == spoken
        if not same:
            if c.spend.off:
                raise Conflict(SWITCHED_OFF, code="ai_switched_off")
            if not can_dub(c):
                raise Conflict("Changing the language is not available right now. Record it in your customer's language instead.", code="dub_off")
            today = await tx.fetch_val("SELECT count(*) FROM talk_voice_notes WHERE org_id = app.current_org() AND spoken <> language "
                                       "AND created_at > now() - interval '1 day'")
            if int(today or 0) >= DUBS_A_DAY:
                raise RateLimited(f"{DUBS_A_DAY} notes a day can be put into another language. Please try tomorrow, or record it in "
                                  "your customer's language.", code="dubs_used_up")
        # A link has one note at a time. The old one goes first, so the customer can never hear it next to its replacement.
        await tx.execute("UPDATE talk_voice_notes SET status = 'removed' WHERE org_id = app.current_org() AND talk_id = %(t)s AND status <> 'removed'",
                         {"t": talk_id})
        source = await storage.put(c, tx, wav, filename="voice-note.wav", purpose="audio", uploaded_by=p.user_id, max_bytes=MAX_BYTES)
        note = await tx.fetch_one(
            "INSERT INTO talk_voice_notes (org_id, talk_id, spoken, language, seconds, status, source_id, approved_at, created_by) "
            "VALUES (app.current_org(), %(t)s, %(s)s, %(l)s, %(n)s, %(st)s, %(o)s, %(at)s, %(u)s) RETURNING id",
            {"t": talk_id, "s": spoken, "l": talk["language"], "n": seconds, "st": "approved" if same else "working", "o": source["id"],
             "at": datetime.now(UTC) if same else None, "u": p.user_id})
        assert note is not None
        await tx.audit("commerce.voice_note_recorded", "payment_talk", talk_id, {"note_id": str(note["id"]), "spoken": spoken, "language": talk["language"]})
    if not same:
        try:
            job_id = await dubbing.start(c.settings, wav, spoken=spoken, target=talk["language"])
        except AIError as exc:
            log.warning("voice_note.not_started", reason=exc.code)
            async with scope(c, p) as tx:
                await _close(tx, note["id"])
            raise Conflict("The language could not be changed just now. Please try again.", code="dub_failed") from None
        await c.spend.record_dub(seconds)
        async with scope(c, p) as tx:
            await tx.execute("UPDATE talk_voice_notes SET job_id = %(j)s WHERE org_id = app.current_org() AND id = %(i)s", {"j": job_id, "i": note["id"]})
            await tx.enqueue("commerce.voice_note", {"note_id": str(note["id"])}, delay_seconds=CHECK_EVERY)
    async with scope(c, p) as tx:
        return await state(c, tx, talk_id)


async def _close(tx: Tx, note_id: uuid.UUID) -> None:
    await tx.execute("UPDATE talk_voice_notes SET status = 'failed' WHERE org_id = app.current_org() AND id = %(i)s AND status = 'working'", {"i": note_id})


@job("commerce.voice_note")
async def collect(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    if not await _finish(c, tx, uuid.UUID(payload["note_id"])):
        await tx.enqueue("commerce.voice_note", payload, delay_seconds=CHECK_EVERY)


async def _finish(c: Container, tx: Tx, note_id: uuid.UUID) -> bool:
    """Fetch the dubbed sound if it is there, and tell the person who recorded it. False: look again later."""
    note = await tx.fetch_one(f"SELECT {_FIELDS} FROM talk_voice_notes WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE SKIP LOCKED",  # noqa: S608
                              {"i": note_id})
    if note is None or note["status"] != "working" or not note["job_id"]:
        return True
    if c.spend.off:
        return False        # fetched when Sarvam is on again
    try:
        dub = await dubbing.result(c.settings, note["job_id"])
        sound = audio.plain_wav(dub.audio)[0] if dub.state == "done" else b""
    except (AIError, ValueError) as exc:
        log.info("voice_note.not_read", reason=getattr(exc, "code", None) or type(exc).__name__)
        dub = dubbing.Dub("working")
    if dub.state == "working" and datetime.now(UTC) - note["created_at"] < GIVE_UP:
        return False
    talk = await talks.get(tx, note["talk_id"])
    if dub.state != "done":
        await _close(tx, note["id"])
        title, severity = f"Your voice note for {talk['customer_name']} could not be put into their language", "warning"
    else:
        words = dub.words[:4000]
        english = None
        if note["language"] != "en-IN" and words and c.ai.available:
            try:
                english = (await c.ai.translate(words, source=note["language"], target="en-IN"))[:4000]
            except AIError as exc:
                log.info("voice_note.no_english", reason=exc.code)
        saved = await storage.put(c, tx, sound, filename="voice-note-dubbed.wav", purpose="audio", uploaded_by=note["created_by"], max_bytes=dubbing.MAX_RESULT_BYTES)
        await tx.execute("UPDATE talk_voice_notes SET status = 'ready', dubbed_id = %(d)s, words = %(w)s, words_english = %(e)s "
                         "WHERE org_id = app.current_org() AND id = %(i)s", {"d": saved["id"], "w": words, "e": english, "i": note["id"]})
        title, severity = f"Check your voice note for {talk['customer_name']} in {talks.LANGUAGE_NAMES[note['language']]}", "info"
    await common.notify(tx, permission="commerce.invoices.manage", kind="commerce.voice_note", title=title, body=f"Invoice {talk['invoice_number']}",
                        link=f"/receivables?invoice={talk['invoice_id']}", user_id=note["created_by"], severity=severity)
    return True


async def look(c: Container, p: Principal, talk_id: uuid.UUID) -> dict[str, Any]:
    """What the open page asks every few seconds. It fetches a finished note at once instead of waiting for the worker."""
    async with scope(c, p) as tx:
        now = await state(c, tx, talk_id)
        if now["note"] and now["note"]["status"] == "working":
            allowed, _ = await c.limiter.hit(f"voice-note:{now['note']['id']}", 1, 4)
            if allowed and await _finish(c, tx, now["note"]["id"]):
                now = await state(c, tx, talk_id)
        return now


async def approve(c: Container, tx: Tx, p: Principal, talk_id: uuid.UUID) -> dict[str, Any]:
    note = await _live(tx, talk_id, lock=True)
    if note is None or note["status"] != "ready":
        raise Conflict("There is no voice note to approve.", code="nothing_to_approve")
    await tx.execute("UPDATE talk_voice_notes SET status = 'approved', approved_at = now() WHERE org_id = app.current_org() AND id = %(i)s", {"i": note["id"]})
    await tx.audit("commerce.voice_note_approved", "payment_talk", talk_id, {"note_id": str(note["id"])})
    return await state(c, tx, talk_id)


async def remove(c: Container, tx: Tx, p: Principal, talk_id: uuid.UUID) -> dict[str, Any]:
    note = await _live(tx, talk_id, lock=True)
    if note is None:
        raise NotFound("There is no voice note on this link.")
    await tx.execute("UPDATE talk_voice_notes SET status = 'removed' WHERE org_id = app.current_org() AND id = %(i)s", {"i": note["id"]})
    await tx.audit("commerce.voice_note_removed", "payment_talk", talk_id, {"note_id": str(note["id"])})
    return await state(c, tx, talk_id)


async def sound(c: Container, tx: Tx, talk_id: uuid.UUID, *, original: bool, approved_only: bool = False) -> bytes:
    note = await _live(tx, talk_id)
    if note is None or (approved_only and note["status"] != "approved"):
        raise NotFound("There is no voice note on this link.")
    chosen = note["source_id"] if original or note["spoken"] == note["language"] else note["dubbed_id"]
    if chosen is None:
        raise NotFound("This voice note is not ready yet.")
    if approved_only:
        await tx.execute("UPDATE talk_voice_notes SET heard_at = coalesce(heard_at, now()) WHERE org_id = app.current_org() AND id = %(i)s", {"i": note["id"]})
    return (await storage.get(c, tx, chosen))[0]


async def for_customer(tx: Tx, talk_id: uuid.UUID) -> dict[str, Any] | None:
    note = await _live(tx, talk_id)
    if note is None or note["status"] != "approved":
        return None
    return {"seconds": note["seconds"], "spoken": note["spoken"], "language": note["language"], "words": note["words"]}
