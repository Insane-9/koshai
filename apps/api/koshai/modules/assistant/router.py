"""Mira: one conversation for logging entries and asking questions.

  capture.create  log entries by voice or text (confirming also needs capture.review)
  copilot.ask     ask about the books, tax and law
Either one is enough to talk to Mira; each part checks its own permission.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field, model_validator

from koshai.ai import models
from koshai.core.container import Container
from koshai.core.deps import Principal, container, org_principal, require, require_any
from koshai.core.errors import AppError, Forbidden, Invalid
from koshai.modules.assistant import fill, history, layout, looks, service, tasks
from koshai.modules.assistant.caller import Caller
from koshai.modules.capture import config, ingest
from koshai.modules.capture import service as capture
from koshai.modules.capture.languages import Choice
from koshai.modules.capture.speech import DEFAULT_VOICE, Voice

router = APIRouter(prefix="/assistant", tags=["assistant"])
TALK = require_any("capture.create", "copilot.ask")


class TurnIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(default="", max_length=service.MAX_TEXT)
    session_id: uuid.UUID | None = None
    choice: str | None = Field(default=None, max_length=64)   # the value of an option that was just offered
    draft_id: uuid.UUID | None = None                          # continue with this capture draft
    reminder_id: uuid.UUID | None = None                       # answer this reminder now

    language: Choice = "auto"                                 # what to answer in; auto follows the person

    @model_validator(mode="after")
    def _something(self) -> TurnIn:
        if not self.text.strip() and self.draft_id is None and self.reminder_id is None:
            raise ValueError("Say or type something.")
        return self


class SpeakIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: uuid.UUID
    voice: Voice = DEFAULT_VOICE


class LayoutIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=1, max_length=500)
    widgets: list[Annotated[str, Field(min_length=1, max_length=160)]] = Field(min_length=1, max_length=30)


@router.post("/layout")
async def suggest_layout(body: LayoutIn, p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    """Plain layout commands for a request the browser could not read. Reads and changes no workspace data."""
    return await layout.suggest(c, p, body.request, body.widgets)


@router.get("/credits")
async def credits(p: Principal = Depends(require("org.manage")), c: Container = Depends(container)) -> dict[str, Any]:
    """The models to choose from and, only for whoever runs the server, the estimated spend on its Sarvam key.
    A person's own credits are at /support/credits. Sarvam itself has no balance endpoint."""
    whole = await c.spend.summary(p.email) if c.spend.is_operator(p.email) else {}
    return {"provider": c.ai.provider, **whole, "model": models.chosen(), "models": models.catalogue()}


class CreditsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    balance_micro: int | None = Field(default=None, ge=0, le=10**13)  # millionths of a rupee, up to one crore
    stop_percent: int | None = Field(default=None, ge=1, le=100)


@router.put("/credits")
async def set_credits(body: CreditsIn, p: Principal = Depends(require("org.manage")), c: Container = Depends(container)) -> dict[str, Any]:
    """The balance as Sarvam's billing page shows it now (counting goes on from there), and the share of it at which to stop."""
    if not c.spend.editable_by(p.email):
        raise Forbidden("Sarvam credits are set by whoever runs this server.", code="credits_not_editable")
    changes = body.model_dump(exclude_none=True)
    if not changes:
        raise Invalid("Give a balance or a stopping point.", code="nothing_to_change")
    if body.balance_micro is not None:
        await c.spend.set_balance(body.balance_micro)
    if body.stop_percent is not None:
        await c.spend.set_stop_percent(body.stop_percent)
    async with capture.scope(c, p) as tx:
        await tx.audit("ai.credits_set", "organization", p.org_id, changes)
    return await credits(p, c)


class ModelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(max_length=80)


@router.put("/model")
async def choose_model(body: ModelIn, p: Principal = Depends(require("org.manage")), c: Container = Depends(container)) -> dict[str, Any]:
    """Which model writes this workspace's answers. Applies from the next request."""
    if body.model not in models.CHAT_MODELS:
        raise Invalid("That model is not available.", code="unknown_model")
    async with capture.scope(c, p) as tx:
        await tx.execute("UPDATE organizations SET settings = settings || jsonb_build_object('ai', "
                         "coalesce(settings->'ai', '{}'::jsonb) || jsonb_build_object('chat_model', %(m)s::text)) "
                         "WHERE id = app.current_org()", {"m": body.model})
        await tx.audit("ai.model_changed", "organization", p.org_id, {"model": body.model})
    return {"model": body.model}


@router.post("/turn")
async def take_turn(body: TurnIn, request: Request, p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.turn(c, p, body.text, session_id=body.session_id, choice=body.choice, draft_id=body.draft_id,
                              reminder_id=body.reminder_id, call=Caller(request), language=body.language)


@router.post("/turn/voice")
async def take_voice_turn(request: Request, audio: UploadFile = File(...), session_id: uuid.UUID | None = Form(default=None),
                          language: Choice = Form(default="auto"), p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    data = await audio.read(config.MAX_AUDIO_BYTES + 1)
    if len(data) > config.MAX_AUDIO_BYTES:
        raise Invalid(f"Recordings are limited to {config.MAX_AUDIO_BYTES // (1024 * 1024)} MB.", code="payload_too_large", status=413)
    return await service.turn_voice(c, p, data, session_id=session_id, call=Caller(request), language=language)


@router.post("/attach")
async def attach_invoice(file: UploadFile = File(...), session_id: uuid.UUID = Form(...), p: Principal = Depends(TALK),
                         c: Container = Depends(container)) -> dict[str, Any]:
    """The invoice Mira is waiting for, filed with its entry. No model reads it."""
    limit = c.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise Invalid(f"Files are limited to {c.settings.max_upload_mb} MB.", code="payload_too_large", status=413)
    return await service.attach(c, p, session_id, data, file.filename)


@router.post("/transcribe")
async def transcribe(audio: UploadFile = File(...), wake: bool = Form(False), p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, str]:
    """Speak to type: the words, for the person to check and send themselves. Nothing is logged.
    ``wake`` is the check for "Hey Mira". No hints go with it: given her name, the model wrote "Hey Mira" for silence, a fan and babble."""
    allowed, retry = await c.limiter.hit(f"{'wake' if wake else 'transcribe'}:{p.user_id}", 40 if wake else 20, 60)  # a busy room must not use up what they dictate
    if not allowed:
        raise AppError("You're going a little fast. Try again in a moment.", code="rate_limited", status=429, details={"retry_after": retry})
    data = await audio.read(config.MAX_AUDIO_BYTES + 1)
    if len(data) > config.MAX_AUDIO_BYTES:
        raise Invalid(f"Recordings are limited to {config.MAX_AUDIO_BYTES // (1024 * 1024)} MB.", code="payload_too_large", status=413)
    heard, _ = await ingest.transcribe_clip(c, p, data, hints=not wake)
    assert heard is not None
    async with capture.scope(c, p) as tx:
        await capture.record_usage(tx, p, heard.used, module="assistant")
    return {"text": heard.text}


@router.get("/tools")
async def tools(p: Principal = Depends(TALK)) -> dict[str, Any]:
    """Everything this person can ask Mira to do."""
    return {"items": tasks.catalogue(p)}


class FillField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=60)
    label: str = Field(min_length=1, max_length=120)
    kind: Literal["text", "money", "date", "month", "int", "percent", "choice", "bool", "email", "phone"] = "text"
    required: bool = False
    options: list[Annotated[str, Field(max_length=160)]] = Field(default_factory=list, max_length=400)


class FillIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=service.MAX_TEXT)
    form: str = Field(default="", max_length=120)
    fields: list[FillField] = Field(min_length=1, max_length=60)
    rules_only: bool = False        # boxes that appeared after the first answer: no second model call


@router.post("/fill")
async def fill_form(body: FillIn, p: Principal = Depends(org_principal), c: Container = Depends(container)) -> dict[str, Any]:
    """Which box gets which words, for the "Say it" bar on forms. Saves nothing: the person checks and presses the button."""
    return await fill.fill(c, p, body.text, body.form, [f.model_dump() for f in body.fields], rules_only=body.rules_only)


@router.post("/speak")
async def speak_reply(body: SpeakIn, p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    """Audio for Mira's last reply. ``audio_base64`` is null when no voice is configured."""
    return await service.speak(c, p, body.session_id, body.voice)


@router.get("/current")
async def current(p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.resume(c, p)


@router.get("/sessions")
async def past_conversations(q: str | None = Query(default=None, max_length=100), before: datetime | None = None,
                             p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    """Your own conversations, newest first. ``q`` searches everything said in them."""
    async with capture.scope(c, p) as tx:
        return await history.listing(tx, p, q=q, before=before)


@router.get("/sessions/{session_id}")
async def open_conversation(session_id: uuid.UUID, p: Principal = Depends(TALK), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.resume(c, p, session_id)


@router.delete("/sessions/{session_id}", status_code=204)
async def delete_conversation(session_id: uuid.UUID, p: Principal = Depends(TALK), c: Container = Depends(container)) -> Response:
    async with capture.scope(c, p) as tx:
        await history.delete(tx, p, session_id)
    return Response(status_code=204)


class LookIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=3, max_length=looks.LONGEST_QUESTION)


@router.get("/looks")
async def my_looks(p: Principal = Depends(org_principal), c: Container = Depends(container)) -> dict[str, Any]:
    """Your own last questions to the agent, and whether you can ask another."""
    return await looks.listing(c, p)


@router.post("/looks", status_code=202)
async def look_into(body: LookIn, after: BackgroundTasks, p: Principal = Depends(org_principal), c: Container = Depends(container)) -> dict[str, Any]:
    """A Sarvam Managed Agent works on it. Ask for the result with GET, which also shows what it has read so far."""
    row = await looks.ask(c, p, body.question)
    after.add_task(looks.work, c, p, row["id"], body.question)
    return row


@router.get("/looks/{look_id}")
async def one_look(look_id: uuid.UUID, p: Principal = Depends(org_principal), c: Container = Depends(container)) -> dict[str, Any]:
    return await looks.get(c, p, look_id)


@router.delete("/looks/{look_id}", status_code=204)
async def delete_look(look_id: uuid.UUID, p: Principal = Depends(org_principal), c: Container = Depends(container)) -> Response:
    await looks.remove(c, p, look_id)
    return Response(status_code=204)
