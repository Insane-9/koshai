"""Capture API: voice, text and document intake, the draft review loop, keyterms and AI usage.

Permissions
  capture.create  capture; see, answer, edit and discard YOUR OWN drafts
  capture.read    see every draft in the workspace
  capture.review  edit, confirm and discard any draft; manage keyterms
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import date, datetime
from typing import Any, Literal

import structlog
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Query,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field

from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import AIError
from koshai.ai.usage import collect_usage
from koshai.core import security
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, session_cookie_name, tenant_tx
from koshai.core.errors import AppError, Forbidden, Invalid
from koshai.modules.capture import config, day, ingest, service

log = structlog.get_logger("capture")
router = APIRouter(prefix="/capture", tags=["capture"])

Kind = Literal["expense", "income", "transfer", "bill", "invoice", "claim", "note"]
KeytermKind = Literal["vendor", "customer", "account", "project", "cost_center", "product", "person", "other"]
Status = Literal["draft", "needs_clarification", "confirmed", "posted", "discarded", "rejected", "needs_attention"]


def any_of(*permissions: str) -> Callable[..., Awaitable[Principal]]:
    """Authenticated, in a workspace (same write guards as ``require``), holding at least ONE permission."""
    base = require()
    for permission in permissions:
        require(permission)  # validates the name against the catalogue at import time

    async def dependency(p: Principal = Depends(base)) -> Principal:
        if not any(p.can(x) for x in permissions):
            raise Forbidden("Your role does not allow this.", details={"missing_any_of": list(permissions)})
        return p

    return dependency


VIEW = any_of("capture.read", "capture.review", "capture.create")
WORK = any_of("capture.review", "capture.create")


class TextCaptureIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=config.MAX_TEXT_CHARS)
    client_id: str | None = Field(default=None, max_length=100)
    captured_at: datetime | None = None


class TaxPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    treatment: Literal["none", "inclusive", "exclusive"]
    rate_bps: int | None = Field(default=None, ge=0, le=10_000)
    tax_minor: int | None = Field(default=None, ge=0)
    supply: Literal["intra", "inter"] | None = None


class DraftPatchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")  # mass-assignment guard: status, links and scores are not editable
    kind: Kind | None = None
    amount_minor: int | None = Field(default=None, gt=0, le=9_000_000_000_000_000)
    entry_date: date | None = None
    counterparty: str | None = Field(default=None, max_length=200)
    memo: str | None = Field(default=None, max_length=500)
    category_account_id: uuid.UUID | None = None
    payment_account_id: uuid.UUID | None = None
    transfer_to_account_id: uuid.UUID | None = None
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    tax: TaxPatchIn | None = None


class ClarifyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: str = Field(min_length=1, max_length=64)
    value: str | int = Field(...)


class ConfirmIn(BaseModel):
    acknowledge_low_confidence: bool = False


class KeytermIn(BaseModel):
    term: str = Field(min_length=1, max_length=64)
    kind: KeytermKind = "other"


class KeytermPatchIn(BaseModel):
    term: str | None = Field(default=None, min_length=1, max_length=64)
    kind: KeytermKind | None = None


class SyncItemIn(BaseModel):
    client_id: str = Field(min_length=1, max_length=100)
    text: str = Field(max_length=config.MAX_TEXT_CHARS * 2)
    captured_at: datetime | None = None


class SyncIn(BaseModel):
    items: list[SyncItemIn] = Field(min_length=1, max_length=config.MAX_SYNC_ITEMS)


# --- intake --------------------------------------------------------------------------------


@router.post("/text", status_code=201)
async def capture_text(body: TextCaptureIn, response: Response, p: Principal = Depends(require("capture.create")),
                       c: Container = Depends(container)) -> dict[str, Any]:
    """Typed capture. Replaying the same ``client_id`` returns the original draft with 200."""
    row, created = await ingest.ingest_text(c, p, body.text, client_id=body.client_id, captured_at=body.captured_at)
    if not created:
        response.status_code = 200
    return service.present(row)


async def _read_upload(upload: UploadFile, limit: int, what: str) -> bytes:
    data = await upload.read(limit + 1)
    if len(data) > limit:
        raise Invalid(f"{what} are limited to {limit // (1024 * 1024)} MB.", code="payload_too_large", status=413)
    return data


@router.post("/voice", status_code=201)
async def capture_voice(response: Response, audio: UploadFile = File(...), language: str | None = Form(default=None, max_length=16),
                        client_id: str | None = Form(default=None, max_length=100),
                        captured_at: datetime | None = Form(default=None),
                        p: Principal = Depends(require("capture.create")), c: Container = Depends(container)) -> dict[str, Any]:
    """A recording of at most 30 seconds. Transcribed in code-mixed mode with the workspace keyterms."""
    data = await _read_upload(audio, config.MAX_AUDIO_BYTES, "Recordings")
    row, created = await ingest.ingest_voice(c, p, data, language=language, client_id=client_id, captured_at=captured_at)
    if not created:
        response.status_code = 200
    return service.present(row)


@router.post("/day")
async def capture_day(audio: UploadFile = File(...), p: Principal = Depends(require("capture.create")),
                      c: Container = Depends(container)) -> dict[str, Any]:
    """Up to five minutes about many payments. Returns the entries heard; saves nothing. Keep one with ``POST /text``."""
    return await day.listen(c, p, await _read_upload(audio, config.MAX_AUDIO_BYTES, "Recordings"))


@router.post("/document", status_code=201)
async def capture_document(response: Response, file: UploadFile = File(...),
                           language: str = Form(default="en-IN", max_length=16),
                           client_id: str | None = Form(default=None, max_length=100),
                           captured_at: datetime | None = Form(default=None),
                           p: Principal = Depends(require("capture.create")), c: Container = Depends(container)) -> dict[str, Any]:
    """An invoice or receipt (PDF, JPEG, PNG). Stored in the sandbox, read, re-validated, drafted."""
    data = await _read_upload(file, c.settings.max_upload_mb * 1024 * 1024, "Uploads")
    row, created = await ingest.ingest_document(c, p, data, filename=file.filename, client_id=client_id,
                                                captured_at=captured_at, language=language)
    if not created:
        response.status_code = 200
    return service.present(row)


@router.post("/sync")
async def capture_sync(body: SyncIn, p: Principal = Depends(require("capture.create")),
                       c: Container = Depends(container)) -> dict[str, Any]:
    """Offline queue replay. Per item: created | duplicate | needs_attention | failed."""
    results = await ingest.ingest_sync(c, p, [item.model_dump() for item in body.items])
    return {"results": results}


# --- review ----------------------------------------------------------------------------------


@router.get("/drafts")
async def list_drafts(status: Status | None = None,
                      source: Literal["voice", "text", "document", "email", "sync"] | None = None,
                      kind: Literal["expense", "income", "transfer", "bill", "invoice", "claim", "note", "unknown"] | None = None,
                      mine: bool = False, q: str | None = Query(default=None, max_length=100),
                      date_from: date | None = None, date_to: date | None = None,
                      limit: int = 50, offset: int = 0,
                      p: Principal = Depends(VIEW), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Without capture.read / capture.review you only ever see your own drafts."""
    return await service.list_drafts(tx, p, status=status, source=source, kind=kind, mine=mine, q=q,
                                     date_from=date_from, date_to=date_to, limit=limit, offset=offset)


@router.get("/drafts/{draft_id}")
async def get_draft(draft_id: uuid.UUID, p: Principal = Depends(VIEW), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return service.present(await service.get_draft(tx, p, draft_id))


@router.patch("/drafts/{draft_id}")
async def patch_draft(draft_id: uuid.UUID, body: DraftPatchIn, p: Principal = Depends(WORK),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Edit fields; the proposed journal is rebuilt deterministically."""
    changes = body.model_dump(exclude_unset=True)
    for name in ("kind", "amount_minor", "entry_date"):
        if name in changes and changes[name] is None:
            raise Invalid(f"{name} cannot be cleared.", details={"field": name})
    return service.present(await service.update_draft(tx, p, draft_id, changes))


@router.post("/drafts/{draft_id}/clarify")
async def clarify_draft(draft_id: uuid.UUID, body: ClarifyIn, p: Principal = Depends(WORK),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    changes = service.clarification_changes(body.field, body.value)
    return service.present(await service.update_draft(tx, p, draft_id, changes, action="capture.draft_clarified"))


@router.post("/drafts/{draft_id}/confirm")
async def confirm_draft(draft_id: uuid.UUID, body: ConfirmIn | None = None,
                        p: Principal = Depends(require("capture.review")), tx: Tx = Depends(tenant_tx, scope="function"),
                        c: Container = Depends(container)) -> dict[str, Any]:
    """Solo workspace: posted before this returns. Team: waits for an approver (status ``confirmed``)."""
    row = await service.confirm_draft(c, tx, p, draft_id,
                                      acknowledge_low_confidence=bool(body and body.acknowledge_low_confidence))
    return service.present(row)


@router.post("/drafts/{draft_id}/discard")
async def discard_draft(draft_id: uuid.UUID, p: Principal = Depends(WORK), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return service.present(await service.discard_draft(tx, p, draft_id))


@router.get("/drafts/{draft_id}/readback")
async def readback_draft(draft_id: uuid.UUID, audio: bool = True, p: Principal = Depends(VIEW),
                         c: Container = Depends(container)) -> dict[str, Any]:
    """The confirmation sentence (always) and its speech (when a voice is available)."""
    return await ingest.speak_readback(c, p, draft_id, audio=audio)


# --- keyterms --------------------------------------------------------------------------------


@router.get("/keyterms")
async def list_keyterms(p: Principal = Depends(VIEW), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_keyterms(tx)


@router.get("/keyterms/suggestions")
async def suggest_keyterms(limit: int = Query(default=30, ge=1, le=50), p: Principal = Depends(require("capture.review")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.suggest_keyterms(tx, limit=limit)


@router.post("/keyterms", status_code=201)
async def add_keyterm(body: KeytermIn, p: Principal = Depends(require("capture.review")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.add_keyterm(tx, p, body.term, body.kind)


@router.patch("/keyterms/{keyterm_id}")
async def update_keyterm(keyterm_id: uuid.UUID, body: KeytermPatchIn, p: Principal = Depends(require("capture.review")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    if body.term is None and body.kind is None:
        raise Invalid("Nothing to change.")
    return await service.update_keyterm(tx, keyterm_id, body.term, body.kind)


@router.delete("/keyterms/{keyterm_id}", status_code=204)
async def delete_keyterm(keyterm_id: uuid.UUID, p: Principal = Depends(require("capture.review")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    await service.delete_keyterm(tx, keyterm_id)
    return Response(status_code=204)


@router.get("/usage")
async def usage_summary(date_from: date | None = None, date_to: date | None = None,
                        p: Principal = Depends(any_of("capture.read", "capture.review")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Raw AI units (tokens, audio, pages) per capability for this workspace — no prices."""
    return await service.usage_summary(tx, date_from, date_to)


# --- live dictation --------------------------------------------------------------------------
#
#   client -> {"type": "start", "csrf": "<token>", "language": "auto", "sample_rate": 16000}
#   client -> binary frames: 16 kHz mono signed 16-bit little-endian PCM
#   client -> {"type": "stop"}
#   server -> {"type": "ready"} {"type": "partial", "text"} {"type": "final", "text"}
#             {"type": "draft", "draft": {...}} | {"type": "error", "code", "message"}
#
# Browsers cannot set headers on a WebSocket, so the three browser defences are applied by hand:
# the Origin must be one of ours (before the handshake is accepted), the session cookie must be
# valid, and the first frame must carry the session's CSRF token.

WS_UNAUTHENTICATED, WS_FORBIDDEN, WS_TOO_BIG, WS_UNAVAILABLE = 4401, 4403, 1009, 1013


async def _ws_principal(ws: WebSocket, c: Container) -> tuple[Principal, str] | None:
    from koshai.modules.identity import service as identity

    token = ws.cookies.get(session_cookie_name(c.settings.secure_cookies))
    if not token:
        return None
    ip = ws.client.host if ws.client else None
    principal = await identity.authenticate_session(c, token, ip=ip, request_id=uuid.uuid4().hex)
    return (principal, token) if principal is not None else None


@router.websocket("/stream")
async def capture_stream(ws: WebSocket) -> None:
    c: Container = ws.app.state.container
    origin = ws.headers.get("origin")
    if not origin or origin not in c.settings.allowed_origins:
        await ws.close(code=WS_FORBIDDEN)  # refused before accept: the browser sees a failed handshake
        return
    authenticated = await _ws_principal(ws, c)
    if authenticated is None:
        await ws.close(code=WS_UNAUTHENTICATED)
        return
    p, token = authenticated
    if (p.org_id is None or not p.can("capture.create") or p.is_auditor or p.org_status != "active"):
        await ws.close(code=WS_FORBIDDEN)
        return
    allowed, _ = await c.limiter.hit(f"capture-stream:{p.user_id}", config.STREAMS_PER_MINUTE, 60)
    if not allowed:
        await ws.close(code=WS_UNAVAILABLE)
        return
    await ws.accept()

    async def fail(code: str, message: str, close: int) -> None:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "error", "code": code, "message": message})
            await ws.close(code=close)

    try:
        first = await asyncio.wait_for(ws.receive(), config.STREAM_START_TIMEOUT_SECONDS)
        start = json.loads(first["text"]) if first.get("type") == "websocket.receive" and first.get("text") else None
    except (TimeoutError, ValueError, WebSocketDisconnect):
        start = None
    expected = security.csrf_token(c.settings.pepper.get_secret_value(), token)
    sent = start.get("csrf") if isinstance(start, dict) and start.get("type") == "start" else None
    if not isinstance(sent, str) or not security.constant_time_equal(sent, expected):
        await fail("csrf_failed", "Missing or invalid CSRF token.", WS_FORBIDDEN)
        return
    assert isinstance(start, dict)
    sample_rate = start.get("sample_rate", 16_000)
    if sample_rate != 16_000:
        await fail("unsupported_audio", "Send 16 kHz mono 16-bit PCM.", 1003)
        return
    language = str(start.get("language") or "unknown")[:16]
    language = "unknown" if language == "auto" else language
    c.spend.bill_to(p.user_id, p.email, p.credits_left_micro)
    if refusal := c.spend.refusal:
        await fail(f"ai_{refusal[0]}", refusal[1], WS_UNAVAILABLE)
        return
    if not c.ai.available:
        await fail("ai_unavailable", "Live dictation is not configured. Type the entry instead.", WS_UNAVAILABLE)
        return

    max_bytes = int(c.settings.max_audio_seconds) * sample_rate * 2
    pcm = bytearray()
    finals: list[str] = []
    detected: str | None = None
    started = time.perf_counter()
    try:
        async with service.scope(c, p) as tx:
            ctx = await service.load_context(tx)
        with collect_usage() as used:
            async with c.ai.transcribe_stream(language=language, mode="codemix", keyterms=ctx.keyterms or None,
                                              sample_rate=sample_rate) as stream:
                await ws.send_json({"type": "ready", "max_seconds": int(c.settings.max_audio_seconds)})

                async def relay() -> None:
                    nonlocal detected
                    async for event in stream:
                        if event.type in ("partial", "final") and event.text:
                            detected = event.language or detected
                            if event.type == "final":
                                finals.append(event.text)
                            await ws.send_json({"type": event.type, "text": event.text})

                relaying = asyncio.create_task(relay())
                stopped = False
                try:
                    while not stopped and not relaying.done():
                        message = await asyncio.wait_for(ws.receive(), config.STREAM_IDLE_TIMEOUT_SECONDS)
                        if message["type"] == "websocket.disconnect":
                            raise WebSocketDisconnect(message.get("code", 1005))
                        chunk = message.get("bytes")
                        if chunk is not None:
                            if len(chunk) > config.STREAM_MAX_FRAME_BYTES:
                                relaying.cancel()
                                await fail("frame_too_large", "Audio frames are limited to 64 KB.", WS_TOO_BIG)
                                return
                            room = max_bytes - len(pcm)
                            piece = bytes(chunk[:room])
                            pcm.extend(piece)
                            if piece:
                                await stream.send_audio(piece)
                            stopped = len(pcm) >= max_bytes  # the 30-second ceiling: finish with what we have
                        elif message.get("text"):
                            with contextlib.suppress(ValueError):
                                control = json.loads(message["text"])
                                stopped = isinstance(control, dict) and control.get("type") == "stop"
                except TimeoutError:
                    stopped = True  # the client went quiet: finalise what was said
                except WebSocketDisconnect:
                    relaying.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await relaying
                    return  # hung up without "stop": nothing is saved
                await stream.finish()
                try:
                    await relaying
                except AIError as exc:
                    if not finals:
                        raise
                    log.info("capture.stream_ended_early", code=exc.code)
        asr_ms = int((time.perf_counter() - started) * 1000)
        transcript = " ".join(t.strip() for t in finals if t.strip())
        if not transcript:
            async with service.scope(c, p) as tx:
                await service.record_usage(tx, p, used)
            await fail("empty_transcript", "No speech was detected. Try again, or type the entry.", 1000)
            return
        raw = bytes(pcm)
        row, _ = await ingest.ingest_transcript(
            c, p, transcript, source="voice", language_hint=detected or (None if language == "unknown" else language),
            latency={"asr_ms": asr_ms, "audio_ms": len(raw) * 1000 // (sample_rate * 2), "streamed": True}, used=used,
            audio=pcm16_to_wav(raw, sample_rate), audio_sha256=hashlib.sha256(raw).digest(), ctx=ctx)
        await ws.send_json({"type": "draft", "draft": jsonable_encoder(service.present(row))})
        await ws.close(code=1000)
    except WebSocketDisconnect:
        return
    except AIError as exc:
        retry = "Try again in a moment, or type the entry." if exc.retryable else "Type the entry instead."
        await fail("ai_unavailable" if exc.retryable else "ai_error", f"Live dictation stopped. {retry}", 1011)
    except AppError as exc:
        await fail(exc.code, exc.message, 1011)
    except Exception:
        log.exception("capture.stream_failed")
        await fail("internal", "Something went wrong on our side.", 1011)
