"""Mail background work: polling IMAP mailboxes and the ones connected by sign-in."""

from __future__ import annotations

import uuid
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import job, recurring
from koshai.modules.mail.accounts import SYNC_JOB

POLL_JOB = "mail.imap_poll"
FETCH_JOB = "mail.imap_fetch"


@recurring(POLL_JOB, every_minutes=5)
async def poll(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    """Queue one fetch per active mailbox (at most one queued fetch per mailbox)."""
    rows = await tx.fetch_all(
        "SELECT id, provider FROM mailboxes WHERE org_id = app.current_org() AND status = 'active' "
        "AND ((provider = 'imap' AND credentials_enc IS NOT NULL) "
        " OR (provider IN ('gmail', 'microsoft365') AND oauth_token_enc IS NOT NULL))")
    for row in rows:
        await tx.enqueue(FETCH_JOB if row["provider"] == "imap" else SYNC_JOB, {"mailbox_id": str(row["id"])},
                         dedupe_key=str(row["id"]), max_attempts=3)


@job(FETCH_JOB)
async def imap_fetch(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    from koshai.modules.mail import service

    await service.poll_imap(c, tx, uuid.UUID(str(payload["mailbox_id"])))


@job(SYNC_JOB)
async def account_sync(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    from koshai.modules.mail import accounts

    await accounts.sync(c, tx, uuid.UUID(str(payload["mailbox_id"])))
