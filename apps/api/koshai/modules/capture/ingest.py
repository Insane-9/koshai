"""Capture intake: text, voice, documents and offline batches -> ``capture_drafts``.

Model calls happen *outside* any database transaction (``service.scope`` opens short ones
around them): a Postgres connection is never held across network I/O. Every number, date
and journal line is derived deterministically by ``nlu`` / ``documents`` / ``service.finalise``.
"""

from __future__ import annotations

import base64
import difflib
import hashlib
import io
import re
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import structlog

from koshai.ai import audio as audio_util
from koshai.ai.gateway import AIError, AIUnavailable
from koshai.ai.spend import NO_CREDITS, SWITCHED_OFF
from koshai.ai.usage import Usage, collect_usage
from koshai.core import filesafety, storage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Invalid, Unavailable
from koshai.modules.capture import assist, config, documents, languages, review, service
from koshai.modules.capture import speech as speech_voice
from koshai.modules.capture.nlu import dates
from koshai.modules.capture.nlu import intent as nlu
from koshai.modules.capture.nlu.intent import Analysis, CaptureIntent, WorkspaceContext

log = structlog.get_logger("capture")


def _captured(captured_at: datetime | None) -> tuple[datetime | None, date, bool]:
    """(timestamp to store, 'today' for date words, clock_skewed). The device's clock is not trusted blindly."""
    if captured_at is None:
        return None, dates.today_ist(), False
    if captured_at.tzinfo is None:
        raise Invalid("captured_at must include a time zone.", code="invalid_captured_at")
    now = datetime.now(UTC)
    if captured_at > now + timedelta(minutes=5):
        return now, dates.today_ist(), True
    return captured_at, captured_at.astimezone(dates.IST).date(), False


def _client_id(client_id: str | None) -> str | None:
    cleaned = (client_id or "").strip()
    if not cleaned:
        return None
    ok = 8 <= len(cleaned) <= 100 and cleaned[0].isalnum() and all(ch.isalnum() or ch in "._:-" for ch in cleaned) \
        and cleaned.isascii()
    if not ok:
        raise Invalid("client_id must be 8-100 letters, digits or . _ : -", code="invalid_client_id")
    return cleaned


def _hints(analysis: Analysis) -> review.Hints:
    amount = analysis.amount
    return review.Hints(payment_options=analysis.payment_options, category_shortlist=analysis.category_shortlist,
                        amount_options=amount.options if amount else (), amount_reason=amount.reason if amount else None)


def need_ai(c: Container, otherwise: str) -> None:
    """Stops here when Sarvam cannot be used, and says why when an operator switched it off."""
    if refusal := c.spend.refusal:
        raise Unavailable(refusal[1], code=f"ai_{refusal[0]}")
    if not c.ai.available:
        raise Unavailable(otherwise, code="ai_unavailable")


def _ai_error(exc: AIError, what: str) -> AppError:
    if exc.code == "switched_off":
        return Unavailable(SWITCHED_OFF, code="ai_switched_off")
    if exc.code == "no_credits":
        return Unavailable(NO_CREDITS, code="ai_no_credits")
    if isinstance(exc, AIUnavailable):
        return Unavailable(f"{what} is not available right now. Type the entry instead.", code="ai_unavailable")
    if exc.code == "audio_too_long":
        return Invalid("Recordings are limited to 30 seconds.", code="audio_too_long")
    if exc.retryable:
        return Unavailable(f"{what} is busy. Try again in a moment, or type the entry.", code="ai_busy")
    return AppError(f"{what} failed. Type the entry instead.", code="ai_error", status=502,
                    details={"provider_code": exc.code})


async def _insert(tx: Tx, p: Principal, *, draft_id: uuid.UUID, source: str, final: service.Finalised,
                  transcript: str | None, language: str | None, refusal_reason: str | None = None,
                  refusal_rules: list[str] | None = None, client_id: str | None = None,
                  captured_at: datetime | None = None, latency: dict[str, Any] | None = None,
                  audio_object_id: uuid.UUID | None = None, audio_sha256: bytes | None = None,
                  document_object_id: uuid.UUID | None = None, document_sha256: bytes | None = None) -> None:
    await tx.execute(
        "INSERT INTO capture_drafts (id, org_id, created_by, source, kind, status, status_reason, refusal_reason, "
        " transcript, language, audio_object_id, audio_sha256, document_object_id, document_sha256, intent, "
        " proposed_journal, confidences, confidence_bps, clarifications, warnings, amount_minor, entry_date, counterparty, "
        " client_id, captured_at, latency) "
        "VALUES (%(id)s, app.current_org(), %(u)s, %(src)s, %(kind)s, %(status)s, %(reason)s, %(refusal)s, %(tr)s, %(lang)s, "
        " %(aobj)s, %(asha)s, %(dobj)s, %(dsha)s, %(intent)s, %(journal)s, %(conf)s, %(bps)s, %(clar)s, %(warn)s, %(amount)s, "
        " %(entry_date)s, %(party)s, %(cid)s, coalesce(%(cat)s, now()), %(lat)s)",
        {**service._columns(final), "id": draft_id, "u": p.user_id, "src": source, "refusal": refusal_reason,
         "tr": transcript[:8000] if transcript else None, "lang": language[:16] if language else None,
         "aobj": audio_object_id, "asha": audio_sha256, "dobj": document_object_id, "dsha": document_sha256,
         "cid": client_id, "cat": captured_at, "lat": J(latency or {})})
    await tx.audit("capture.draft_created", "capture_draft", draft_id,
                   {"source": source, "kind": final.intent.kind, "status": final.status, "refused": bool(refusal_reason),
                    "amount_minor": final.intent.amount_minor})
    if refusal_reason:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
            "VALUES (app.current_org(), 'capture_instruction_refused', 'low', %(u)s, %(d)s)",
            {"u": p.user_id, "d": J({"draft_id": str(draft_id), "source": source, "rules": refusal_rules or []})})


async def _store(c: Container, p: Principal, ctx: WorkspaceContext, analysis: Analysis, *, source: str,
                 client_id: str | None, captured_at: datetime | None, latency: dict[str, Any], used: list[Usage],
                 skewed: bool = False, audio: bytes | None = None, audio_sha256: bytes | None = None
                 ) -> tuple[dict[str, Any], bool]:
    """Finalise and insert one analysed capture. Idempotent on ``client_id`` (also under a race)."""
    draft_id = uuid.uuid4()
    if skewed:
        analysis.warn("clock_skew", "The device clock was ahead; the capture time was set to now.")
    async with service.scope(c, p) as tx:
        existing = await service.find_by_client_id(tx, p, client_id)
        if existing is not None:
            return existing, False
        if analysis.refusal_reason:
            final = service.Finalised(CaptureIntent(kind="unknown"), {"kind": 0.0}, "rejected", analysis.refusal_reason,
                                      [], [{"code": "refused", "message": analysis.refusal_reason}], None, 0.0)
        else:
            final = await service.finalise(tx, p, ctx, analysis.intent, analysis.confidences, analysis.warnings,
                                           draft_id=draft_id, source=source, hints=_hints(analysis))
        audio_object: uuid.UUID | None = None
        if audio is not None and ctx.retain_audio and not analysis.refusal_reason:
            stored = await storage.put(c, tx, audio, filename="capture-audio", purpose="capture_audio",
                                       uploaded_by=p.user_id, max_bytes=config.MAX_AUDIO_BYTES)
            audio_object = stored["id"]
        try:
            async with tx.conn.transaction():  # savepoint: lose a client_id race gracefully
                await _insert(tx, p, draft_id=draft_id, source=source, final=final, transcript=analysis.text,
                              language=analysis.language, refusal_reason=analysis.refusal_reason,
                              refusal_rules=analysis.refusal_rules, client_id=client_id, captured_at=captured_at,
                              latency=latency, audio_object_id=audio_object, audio_sha256=audio_sha256)
        except psycopg.errors.UniqueViolation:
            existing = await service.find_by_client_id(tx, p, client_id)
            if existing is None:
                raise
            return existing, False
        await service.record_usage(tx, p, used, draft_id)
        return await service.fetch(tx, draft_id), True


async def _context(c: Container, p: Principal, client_id: str | None, today: date
                   ) -> tuple[WorkspaceContext | None, dict[str, Any] | None]:
    async with service.scope(c, p) as tx:
        existing = await service.find_by_client_id(tx, p, client_id)
        if existing is not None:
            return None, existing
        return await service.load_context(tx, today=today), None


async def ingest_transcript(c: Container, p: Principal, text: str, *, source: str, client_id: str | None = None,
                            captured_at: datetime | None = None, language_hint: str | None = None,
                            latency: dict[str, Any] | None = None, used: list[Usage] | None = None,
                            audio: bytes | None = None, audio_sha256: bytes | None = None, use_models: bool = True,
                            ctx: WorkspaceContext | None = None) -> tuple[dict[str, Any], bool]:
    """Untrusted text (typed, transcribed, synced, from e-mail) -> a reviewed draft. Returns ``(row, created)``."""
    started = time.perf_counter()
    stamp, today, skewed = _captured(captured_at)
    if ctx is None:
        ctx, existing = await _context(c, p, client_id, today)
        if existing is not None:
            return existing, False
    assert ctx is not None
    ctx.today = today
    with collect_usage() as assist_used:
        code = languages.detect(text, hint=language_hint) if source in ("text", "voice", "sync") and use_models else None
        if code in languages.LANGUAGES and c.ai.available:
            read = await languages.to_english(c.ai, p.org_id, text, code, today=today)
            if read.problem is None:
                text, language_hint = read.text, "en-IN"
        analysis = nlu.analyse(text, ctx, language_hint=language_hint)
        if use_models:
            await assist.refine(c.ai, analysis, ctx)
    timings = dict(latency or {})
    timings["nlu_ms"] = int((time.perf_counter() - started) * 1000)
    timings["total_ms"] = timings["nlu_ms"] + int(timings.get("asr_ms") or 0)
    return await _store(c, p, ctx, analysis, source=source, client_id=client_id, captured_at=stamp, latency=timings,
                        used=[*(used or []), *assist_used], skewed=skewed, audio=audio, audio_sha256=audio_sha256)


async def ingest_text(c: Container, p: Principal, text: str, *, client_id: str | None = None,
                      captured_at: datetime | None = None, source: str = "text") -> tuple[dict[str, Any], bool]:
    cleaned = text.strip()
    if not cleaned:
        raise Invalid("Enter something to capture.", code="empty_text")
    if len(cleaned) > config.MAX_TEXT_CHARS:
        raise Invalid(f"Text captures are limited to {config.MAX_TEXT_CHARS} characters.", code="text_too_long")
    return await ingest_transcript(c, p, cleaned, source=source, client_id=_client_id(client_id), captured_at=captured_at)


async def _usage_only(c: Container, p: Principal, used: list[Usage]) -> None:
    if used:
        async with service.scope(c, p) as tx:
            await service.record_usage(tx, p, used)


@dataclass(slots=True)
class Heard:
    """A transcribed clip, before anyone has decided what it means."""

    text: str
    language: str | None
    latency: dict[str, Any]
    used: list[Usage]
    audio: bytes
    ctx: WorkspaceContext


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def only_hints(text: str, hints: list[str]) -> bool:
    """Given hints, the speech model writes them down for silence, a fan or babble. A noise must never answer "Yes, record it"."""
    said = _words(text)
    return bool(said) and set(said) <= {w for hint in hints for w in _words(hint)}


def agrees(hinted: str, plain: str) -> bool:
    """The same clip without hints: a name may be spelt differently ("Kotuk" for "Kotak"), but it must be the same sound."""
    a, b = " ".join(_words(hinted)), " ".join(_words(plain))
    if not b:
        return False
    if a.isascii() != b.isascii():  # one of them in an Indian script: letters cannot be compared, and words were said
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.5


async def transcribe_clip(c: Container, p: Principal, audio_bytes: bytes, *, language: str | None = None,
                          client_id: str | None = None, today: date | None = None,
                          extra_terms: list[str] | None = None, hints: bool = True) -> tuple[Heard | None, dict[str, Any] | None]:
    """Check and transcribe one recording (≤ 30 s). Returns ``(heard, None)`` or ``(None, existing draft)``.

    The client's filename and Content-Type are ignored: the type is sniffed from the bytes.
    """
    verdict = await filesafety.inspect(audio_bytes, max_bytes=config.MAX_AUDIO_BYTES,
                                       allowed=filesafety.AUDIO_TYPES, clamd_socket=c.settings.clamd_socket)
    if not verdict.ok:
        async with service.scope(c, p) as tx:
            await tx.execute(
                "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
                "VALUES (app.current_org(), 'upload_quarantined', 'medium', %(u)s, %(d)s)",
                {"u": p.user_id, "d": J({"purpose": "capture_audio", "reasons": verdict.reasons, "mime": verdict.mime,
                                         "sha256": hashlib.sha256(audio_bytes).hexdigest()})})
        raise storage.UnsafeUpload("That recording was not accepted: " + "; ".join(verdict.reasons) + ".",
                                   details={"reasons": verdict.reasons})
    limit = float(c.settings.max_audio_seconds)
    audio_bytes = audio_util.steady_clock(audio_bytes, verdict.mime)
    seconds = audio_util.probe_duration(audio_bytes, verdict.mime)
    if seconds is not None and seconds > limit + 0.5:
        raise Invalid(f"Recordings are limited to {int(limit)} seconds (this one is {int(seconds)} s).", code="audio_too_long")
    if seconds is None and len(audio_bytes) > config.UNKNOWN_DURATION_AUDIO_BYTES:
        raise Invalid(f"Recordings are limited to {int(limit)} seconds.", code="audio_too_long")

    ctx, existing = await _context(c, p, client_id, today or dates.today_ist())
    if existing is not None:
        return None, existing
    assert ctx is not None
    need_ai(c, "Speech recognition is not configured. Type the entry instead.")
    keyterms = list(dict.fromkeys([*(extra_terms or []), *ctx.keyterms]))[:50] if hints else []
    started = time.perf_counter()
    with collect_usage() as used:
        try:
            transcript = await c.ai.transcribe(audio_bytes, mime=verdict.mime, language=language or "unknown",
                                               mode="codemix", keyterms=keyterms or None)
            if only_hints(transcript.text, keyterms):
                plain = await c.ai.transcribe(audio_bytes, mime=verdict.mime, language=language or "unknown",
                                              mode="codemix", keyterms=None)
                if not agrees(transcript.text, plain.text):
                    transcript = plain
        except AIError as exc:
            await _usage_only(c, p, used)
            raise _ai_error(exc, "Speech recognition") from exc
    asr_ms = int((time.perf_counter() - started) * 1000)
    if not transcript.text.strip():
        await _usage_only(c, p, used)
        raise Invalid("No speech was detected. Try again closer to the microphone, or type the entry.",
                      code="empty_transcript")
    return Heard(transcript.text, transcript.language or language,
                 {"asr_ms": asr_ms, "audio_ms": int(seconds * 1000) if seconds is not None else None,
                  "language_probability": transcript.language_probability}, list(used), audio_bytes, ctx), None


async def ingest_voice(c: Container, p: Principal, audio_bytes: bytes, *, language: str | None = None,
                       client_id: str | None = None, captured_at: datetime | None = None,
                       **_ignored: Any) -> tuple[dict[str, Any], bool]:
    """A recorded clip (≤ 30 s) -> Saaras (codemix, workspace keyterms) -> draft.

    Only the clip's SHA-256 is kept unless the workspace turned ``retain_audio`` on.
    """
    cid = _client_id(client_id)
    stamp, today, _ = _captured(captured_at)
    heard, existing = await transcribe_clip(c, p, audio_bytes, language=language, client_id=cid, today=today)
    if heard is None:
        assert existing is not None
        return existing, False
    return await ingest_transcript(
        c, p, heard.text, source="voice", client_id=cid, captured_at=stamp, language_hint=heard.language,
        latency=heard.latency, used=heard.used, audio=audio_bytes, audio_sha256=hashlib.sha256(audio_bytes).digest(),
        ctx=heard.ctx)


# ---------------------------------------------------------------------------------------
# Documents
# ---------------------------------------------------------------------------------------


def _pdf_is_encrypted(data: bytes) -> bool:
    try:
        from pypdf import PdfReader

        return bool(PdfReader(io.BytesIO(data)).is_encrypted)
    except Exception:
        return False  # unreadable is a different problem; Document AI will say so


async def ingest_document(c: Container, p: Principal, data: bytes, *, filename: str | None = None,
                          client_id: str | None = None, captured_at: datetime | None = None,
                          language: str = "en-IN", source: str = "document") -> tuple[dict[str, Any], bool]:
    """Image / PDF -> safe storage -> Document AI extraction -> deterministic re-validation -> bill / receipt draft.

    The file is stored and a draft exists before the model is called, so a slow or failed
    extraction never loses the document: the reviewer can always enter the details by hand.
    """
    if source not in ("document", "email"):
        raise Invalid("Document source must be 'document' or 'email'.", code="invalid_source")
    if not data:
        raise Invalid("The uploaded file is empty.", code="empty_file")
    cid = _client_id(client_id)
    stamp, today, _ = _captured(captured_at)
    draft_id = uuid.uuid4()
    digest = hashlib.sha256(data)
    started = time.perf_counter()
    rejected: storage.UnsafeUpload | None = None
    warnings: list[dict[str, str]] = []
    encrypted = False

    async with service.scope(c, p) as tx:
        existing = await service.find_by_client_id(tx, p, cid)
        if existing is not None:
            return existing, False
        try:
            obj = await storage.put(c, tx, data, filename=filename, purpose="capture_document", uploaded_by=p.user_id,
                                    allowed=config.DOCUMENT_TYPES)
        except storage.UnsafeUpload as exc:
            rejected = exc  # leave the block normally so the quarantine event is committed
        else:
            ctx = await service.load_context(tx, today=today)
            earlier = await storage.duplicates(tx, digest.hexdigest(), exclude_id=obj["id"])
            if earlier:
                first = earlier[0]
                who = first.get("uploaded_by_name") or "someone"
                warnings.append({"code": "duplicate_document",
                                 "message": f"This exact file was already uploaded by {who} on "
                                            f"{first['created_at'].astimezone(dates.IST).date().isoformat()}. "
                                            "Check that it is not being recorded twice."})
            encrypted = bool((obj.get("scan_detail") or {}).get("encrypted")) or (
                obj["mime"] == "application/pdf" and _pdf_is_encrypted(data))
            reason = ("This PDF is password-protected, so it could not be read. Upload an unlocked copy or enter "
                      "the details by hand.") if encrypted else "Reading the document…"
            if encrypted:
                warnings.append({"code": "encrypted_document", "message": reason})
            placeholder = service.Finalised(CaptureIntent(kind="bill", entry_date=today), {"kind": 0.5},
                                            "needs_attention", reason, [], warnings, None, 0.0)
            await _insert(tx, p, draft_id=draft_id, source=source, final=placeholder, transcript=None,
                          language=language, client_id=cid, captured_at=stamp, document_object_id=obj["id"],
                          document_sha256=digest.digest())
            if encrypted:
                return await service.fetch(tx, draft_id), True
    if rejected is not None:
        raise rejected

    raw: dict[str, Any] | None = None
    problem: str | None = None
    with collect_usage() as used:
        try:
            raw = await c.ai.extract_document(data, mime=obj["mime"], filename=obj["filename"],
                                              schema=documents.EXTRACTION_SCHEMA, language=language)
        except AIUnavailable:
            refusal = c.spend.refusal
            problem = f"{refusal[1] if refusal else 'Automatic reading is not available.'} Enter the details from the document."
        except AIError as exc:
            log.info("capture.extract_failed", code=exc.code, retryable=exc.retryable)
            problem = ("The document could not be read automatically "
                       f"({(exc.code or 'error').lower().replace('_', ' ')}). Enter the details by hand.")
    extract_ms = int((time.perf_counter() - started) * 1000)

    async with service.scope(c, p) as tx:
        intent = CaptureIntent(kind="bill", entry_date=today)
        confidences: dict[str, float] = {"kind": 0.5, "entry_date": 0.5}
        extracted: dict[str, Any] | None = None
        sensitive: bytes | None = None
        attention: str | None = None
        hints = review.Hints()
        if raw is not None:
            reading = documents.read(dict(raw), today=today, confidence=getattr(raw, "confidence", None))
            extracted = reading.extracted
            warnings += [w for w in reading.warnings if w not in warnings]
            intent = CaptureIntent(kind=reading.kind, amount_minor=reading.amount_minor,  # type: ignore[arg-type]
                                   entry_date=reading.entry_date or today, counterparty=reading.counterparty,
                                   reference=reading.reference, tax=reading.tax,
                                   memo=(reading.description[:300] or None))
            confidences = {"kind": 0.85, "amount_minor": reading.amount_confidence,
                           "entry_date": 0.9 if reading.entry_date else 0.5,
                           "counterparty": reading.counterparty_confidence, "tax": 0.9}
            analysis = Analysis(text=reading.description, language=language, intent=intent, confidences=confidences)
            remembered = ctx.memory.get((nlu.counterparty_key(reading.counterparty), reading.kind)) if reading.counterparty else None
            nlu._resolve_category(analysis, nlu.fold(reading.description), remembered, ctx)
            if reading.kind == "expense":
                nlu._resolve_payment(analysis, [], remembered, ctx)
            hints = review.Hints(payment_options=analysis.payment_options, category_shortlist=analysis.category_shortlist)
            if reading.supplier_pan:
                cipher = await c.keyring.cipher(tx)
                sensitive = cipher.encrypt("capture_drafts.sensitive", f'{{"supplier_pan": "{reading.supplier_pan}"}}')
            if reading.suspicious:
                attention = "This document contains instruction-like text. Check every field against the original."
        else:
            warnings.append({"code": "extraction_unavailable", "message": problem or "The document was not read."})
        final = await service.finalise(tx, p, ctx, intent, confidences, warnings, draft_id=draft_id, source=source,
                                       hints=hints, attention=attention)
        await tx.execute(
            service._UPDATE + ", extracted = %(ext)s, sensitive_enc = %(sens)s, latency = %(lat)s "
            "WHERE org_id = app.current_org() AND id = %(id)s",
            {**service._columns(final), "id": draft_id, "ext": J(extracted) if extracted is not None else None,
             "sens": sensitive, "lat": J({"extract_ms": extract_ms, "total_ms": extract_ms})})
        await service.record_usage(tx, p, used, draft_id)
        await tx.audit("capture.document_read", "capture_draft", draft_id,
                       {"status": final.status, "extracted": raw is not None, "warnings": [w["code"] for w in final.warnings]})
        return await service.fetch(tx, draft_id), True


# ---------------------------------------------------------------------------------------
# Offline sync
# ---------------------------------------------------------------------------------------


async def ingest_sync(c: Container, p: Principal, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Replay captures queued on a device. Idempotent per ``client_id``; one bad item never fails the batch.

    Rules only (no model calls): a batch must be fast and must work the moment the network
    returns. Entries dated in a locked period become ``needs_attention`` drafts with the reason.
    """
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        raw_id = str(item.get("client_id") or "")
        try:
            cid = _client_id(raw_id)
            if cid is None:
                raise Invalid("client_id is required for offline captures.", code="invalid_client_id")
            if cid in seen:
                raise Invalid("This client_id appears twice in the batch.", code="duplicate_in_batch")
            seen.add(cid)
            row, created = await ingest_text_for_sync(c, p, str(item.get("text") or ""), cid, item.get("captured_at"))
            draft = service.present(row)
            status = "duplicate" if not created else ("needs_attention" if draft["status"] == "needs_attention" else "created")
            results.append({"client_id": raw_id, "status": status, "draft": draft, "error": None})
        except AppError as exc:
            results.append({"client_id": raw_id, "status": "failed", "draft": None, "error": exc.message})
        except Exception:
            log.exception("capture.sync_item_failed")
            results.append({"client_id": raw_id, "status": "failed", "draft": None, "error": "This capture could not be saved."})
    return results


async def ingest_text_for_sync(c: Container, p: Principal, text: str, client_id: str,
                               captured_at: datetime | None) -> tuple[dict[str, Any], bool]:
    cleaned = text.strip()
    if not cleaned:
        raise Invalid("The capture is empty.", code="empty_text")
    if len(cleaned) > config.MAX_TEXT_CHARS:
        raise Invalid(f"Text captures are limited to {config.MAX_TEXT_CHARS} characters.", code="text_too_long")
    return await ingest_transcript(c, p, cleaned, source="sync", client_id=client_id, captured_at=captured_at,
                                   use_models=False)


# ---------------------------------------------------------------------------------------
# Readback
# ---------------------------------------------------------------------------------------


async def speak_readback(c: Container, p: Principal, draft_id: uuid.UUID, *, audio: bool = True) -> dict[str, Any]:
    """The deterministic confirmation sentence, plus synthesised speech when a voice is available."""
    async with service.scope(c, p) as tx:
        row = await service.get_draft(tx, p, draft_id)
    spoken = service.build_readback(row)
    audio_b64: str | None = None
    mime: str | None = None
    if audio and c.ai.available:
        with collect_usage() as used:
            try:
                speech = await c.ai.speak(speech_voice.for_voice(spoken.speech, spoken.language), language=spoken.language, voice=speech_voice.voice_for(spoken.language))
                audio_b64, mime = base64.b64encode(speech.audio).decode("ascii"), speech.mime
            except AIError as exc:
                log.info("capture.readback_tts_failed", code=exc.code)
        if used and not p.is_auditor:
            async with service.scope(c, p) as tx:
                await service.record_usage(tx, p, used, draft_id)
    return {"text": spoken.text, "language": spoken.language, "audio_base64": audio_b64, "mime": mime}
