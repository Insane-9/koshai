"""Links that let a customer tell Mira when they will pay. ``/commerce`` is the owner, ``/talk`` is the customer.

The customer has no account and no session: every ``/talk`` call carries the link's token in a header.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, client_ip, container, require, tenant_tx
from koshai.modules.capture.service import scope
from koshai.modules.commerce import talks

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


class ReadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


def _token(x_talk_token: str | None = Header(default=None)) -> str | None:
    return x_talk_token


@customer.get("/session")
async def open_link(request: Request, token: str | None = Depends(_token), c: Container = Depends(container)) -> dict[str, Any]:
    return await talks.open_link(c, token, ip=client_ip(request))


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
