"""My reminders. Everyone sees only their own; a reminder can never change the books."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, require_any, tenant_tx
from koshai.core.errors import AppError
from koshai.modules.reminders import service

router = APIRouter(prefix="/reminders", tags=["reminders"])
TALK = require_any("capture.create", "copilot.ask")


class ReminderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    when: str = Field(min_length=1, max_length=100)   # "50 minutes", "5.5 hours", "tomorrow at 10 am"


class SnoozeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    when: str = Field(min_length=1, max_length=100)


async def _limit(c: Container, p: Principal) -> None:
    allowed, retry = await c.limiter.hit(f"reminders:{p.user_id}", 30, 60)
    if not allowed:
        raise AppError("You're going a little fast. Try again in a moment.", code="rate_limited", status=429, details={"retry_after": retry})


@router.get("")
async def list_reminders(p: Principal = Depends(require()), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return {"items": [], "closed": [], "due": 0} if p.is_auditor else await service.list_mine(tx, p)


@router.post("", status_code=201)
async def add_reminder(body: ReminderIn, p: Principal = Depends(TALK), tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    await _limit(c, p)
    return await service.create(tx, p, title=body.title, due_at=service.when_or_error(body.when))


@router.post("/{reminder_id}/snooze")
async def snooze_reminder(reminder_id: uuid.UUID, body: SnoozeIn, p: Principal = Depends(TALK), tx: Tx = Depends(tenant_tx, scope="function"),
                          c: Container = Depends(container)) -> dict[str, Any]:
    await _limit(c, p)
    return await service.snooze(tx, p, reminder_id, service.when_or_error(body.when))


@router.post("/{reminder_id}/done")
async def finish_reminder(reminder_id: uuid.UUID, p: Principal = Depends(TALK), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.close(tx, p, reminder_id)


@router.post("/{reminder_id}/cancel")
async def cancel_reminder(reminder_id: uuid.UUID, p: Principal = Depends(TALK), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.close(tx, p, reminder_id, "cancelled")
