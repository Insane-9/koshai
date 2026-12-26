"""Links that let a customer tell Mira when they will pay. ``/commerce`` is the owner, ``/talk`` is the customer.

The customer has no account and no session: every ``/talk`` call carries the link's token in a header.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Header, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, client_ip, container, require, tenant_tx
from koshai.core.errors import Invalid
from koshai.modules.capture.service import scope
from koshai.modules.commerce import talks, voice_notes

router = APIRouter(prefix="/commerce", tags=["commerce"])
customer = APIRouter(prefix="/talk", tags=["commerce: customer"])
MANAGE = require("commerce.invoices.manage")


@router.post("/invoices/{invoice_id}/talks", status_code=201)
async def create_talk(invoice_id: uuid.UUID, body: talks.CreateIn, p: Principal = Depends(MANAGE),
                      c: Container = Depends(container)) -> dict[str, Any]:
    """A link the owner sends to the customer. Shown once; KoshAI sends nothing by itself."""
    async with scope(c, p) as tx:
        talk = await talks.create(c, tx, p, invoice_id, body)
    return await talks.write_message(c, talk, body.note)


@router.get("/invoices/{invoice_id}/talks")
async def list_talks(invoice_id: uuid.UUID, p: Principal = Depends(require("commerce.read")),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await talks.list_for_invoice(tx, invoice_id)


@router.get("/promises")
async def list_promises(p: Principal = Depends(require("commerce.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await talks.promises(tx)


@router.post("/talks/{talk_id}/withdraw")
async def withdraw_talk(talk_id: uuid.UUID, p: Principal = Depends(MANAGE), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await talks.withdraw(tx, talk_id)


@router.post("/talks/{talk_id}/note-in-english")
async def talk_note_in_english(talk_id: uuid.UUID, p: Principal = Depends(MANAGE), c: Container = Depends(container)) -> dict[str, Any]:
    async with scope(c, p) as tx:
        talk = await talks.get(tx, talk_id)
    return await talks.note_in_english(c, talk)


# -- the owner's own voice on the link ------------------------------------------------------


def _wav(data: bytes) -> Response:
    return Response(content=data, media_type="audio/wav", headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.post("/talks/{talk_id}/voice", status_code=201)
async def record_voice(talk_id: uuid.UUID, audio: UploadFile = File(...), spoken: talks.Language = Form(...), p: Principal = Depends(MANAGE),
                       c: Container = Depends(container)) -> dict[str, Any]:
    """Keep a short recording and, if the customer reads another language, have it said in that one in the same voice."""
    data = await audio.read(voice_notes.MAX_BYTES + 1)
    if len(data) > voice_notes.MAX_BYTES:
        raise Invalid("Please keep it under half a minute.", code="too_long")
    return await voice_notes.create(c, p, talk_id, data, spoken)


@router.get("/talks/{talk_id}/voice")
async def voice_state(talk_id: uuid.UUID, p: Principal = Depends(MANAGE), c: Container = Depends(container)) -> dict[str, Any]:
    return await voice_notes.look(c, p, talk_id)


@router.get("/talks/{talk_id}/voice/sound")
async def voice_sound(talk_id: uuid.UUID, original: bool = False, p: Principal = Depends(MANAGE), c: Container = Depends(container),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    return _wav(await voice_notes.sound(c, tx, talk_id, original=original))


@router.post("/talks/{talk_id}/voice/approve")
async def approve_voice(talk_id: uuid.UUID, p: Principal = Depends(MANAGE), c: Container = Depends(container),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await voice_notes.approve(c, tx, p, talk_id)


@router.delete("/talks/{talk_id}/voice")
async def remove_voice(talk_id: uuid.UUID, p: Principal = Depends(MANAGE), c: Container = Depends(container),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await voice_notes.remove(c, tx, p, talk_id)


class ReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


def _token(x_talk_token: str | None = Header(default=None)) -> str | None:
    return x_talk_token


@customer.get("/session")
async def open_link(request: Request, token: str | None = Depends(_token), c: Container = Depends(container)) -> dict[str, Any]:
    return await talks.open_link(c, token, ip=client_ip(request))


@customer.get("/voice")
async def hear_voice(request: Request, original: bool = False, token: str | None = Depends(_token), c: Container = Depends(container)) -> Response:
    return _wav(await talks.voice_note_sound(c, token, original=original, ip=client_ip(request)))


@customer.post("/read-date")
async def read_date(body: ReadIn, request: Request, token: str | None = Depends(_token), c: Container = Depends(container)) -> dict[str, Any]:
    return await talks.read_date(c, token, body.text, ip=client_ip(request))


@customer.post("/answer")
async def answer(body: talks.AnswerIn, request: Request, token: str | None = Depends(_token),
                 c: Container = Depends(container)) -> dict[str, Any]:
    return await talks.answer(c, token, body, ip=client_ip(request))


@customer.post("/call")
async def start_call(body: talks.CreateIn, request: Request, token: str | None = Depends(_token),
                     c: Container = Depends(container)) -> dict[str, Any]:
    """A one-use address for one call with Mira. The Sarvam key never leaves the server."""
    return await talks.start_call(c, token, body.language, ip=client_ip(request))
