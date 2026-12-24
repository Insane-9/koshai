"""Mail API.

Signed-in (``/mail/*``): mailboxes, captured financial mail metadata, manual .eml upload.
Machine (``/inbound/email``, ``/hooks/mail/*``): no cookies, HMAC-signed, Origin-check exempt.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, Query, Request

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Conflict, Invalid
from koshai.modules.mail import accounts, mime, providers, service

router = APIRouter()
api = APIRouter(prefix="/mail", tags=["mail"])
machine = APIRouter(tags=["mail: inbound"])


@api.get("/mailboxes")
async def list_mailboxes(p: Principal = Depends(require("mail.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_mailboxes(tx)


@api.post("/mailboxes", status_code=201)
async def create_mailbox(body: service.MailboxIn, p: Principal = Depends(require("mail.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.create_mailbox(c, tx, p, body)


@api.patch("/mailboxes/{mailbox_id}")
async def update_mailbox(mailbox_id: uuid.UUID, body: service.MailboxPatch,
                         p: Principal = Depends(require("mail.manage")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.update_mailbox(tx, p, mailbox_id, body)


@api.post("/mailboxes/{mailbox_id}/rotate-secret")
async def rotate_secret(mailbox_id: uuid.UUID, p: Principal = Depends(require("mail.manage", step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.rotate_relay_secret(c, tx, p, mailbox_id)


@api.put("/mailboxes/{mailbox_id}/imap")
async def set_imap(mailbox_id: uuid.UUID, body: service.ImapIn,
                   p: Principal = Depends(require("mail.manage", step_up=True)),
                   tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.set_imap_credentials(c, tx, p, mailbox_id, body)


@api.post("/mailboxes/{mailbox_id}/poll", status_code=202)
async def poll_now(mailbox_id: uuid.UUID, p: Principal = Depends(require("mail.manage")),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    from koshai.modules.mail.hooks import FETCH_JOB

    mb = await service.mailbox(tx, mailbox_id)
    if mb["provider"] == "manual_relay":
        raise Invalid("A forwarding mailbox receives mail by itself; there is nothing to fetch.", code="not_an_imap_mailbox")
    if mb["status"] != "active":
        raise Conflict("Connect this mailbox again first.", code="mailbox_needs_reauth")
    await tx.enqueue(FETCH_JOB if mb["provider"] == "imap" else accounts.SYNC_JOB, {"mailbox_id": str(mailbox_id)},
                     dedupe_key=str(mailbox_id), max_attempts=3)
    await tx.audit("mail.poll_requested", "mailbox", mailbox_id, {})
    return {"queued": True}


@api.post("/mailboxes/{mailbox_id}/disconnect")
async def disconnect(mailbox_id: uuid.UUID, p: Principal = Depends(require("mail.manage")),
                     c: Container = Depends(container)) -> dict[str, Any]:
    return await accounts.disconnect(c, p, mailbox_id)


@api.get("/messages")
async def list_messages(limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                        status: Literal["processing", "processed", "quarantined_bec", "needs_review", "reviewed"]
                        | None = None,
                        p: Principal = Depends(require("mail.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_messages(tx, limit=limit, offset=offset, status=status)


@api.get("/messages/{message_id}")
async def get_message(message_id: uuid.UUID, p: Principal = Depends(require("mail.read")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_message(tx, message_id)


@api.post("/messages/{message_id}/review")
async def review_message(message_id: uuid.UUID, body: service.ReviewIn,
                         p: Principal = Depends(require("mail.manage")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.review_message(tx, p, message_id, body)


@api.get("/stats")
async def stats(p: Principal = Depends(require("mail.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.stats(tx)


@api.post("/ingest")
async def ingest(body: service.ManualMailIn, p: Principal = Depends(require("mail.manage")),
                 c: Container = Depends(container)) -> dict[str, Any]:
    return await service.ingest_manual(c, p, body)


@machine.post("/inbound/email")
async def inbound_email(request: Request, c: Container = Depends(container),
                        x_kosh_mailbox: str | None = Header(default=None),
                        x_kosh_timestamp: str | None = Header(default=None),
                        x_kosh_signature: str | None = Header(default=None)) -> dict[str, Any]:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > mime.MAX_MIME_BYTES:
        raise Invalid("The email is too large.", code="email_too_large")
    raw = await request.body()
    return await service.receive_relay(c, mailbox_header=x_kosh_mailbox, timestamp_header=x_kosh_timestamp,
                                       signature_header=x_kosh_signature, raw=raw[: mime.MAX_MIME_BYTES + 1])


@machine.post("/hooks/mail/{provider}")
async def provider_push(provider: Literal["gmail", "microsoft365"], request: Request) -> dict[str, Any]:
    await providers.push_provider(provider).handle_push(dict(request.headers), b"")
    return {"accepted": False}


router.include_router(api)
router.include_router(machine)
