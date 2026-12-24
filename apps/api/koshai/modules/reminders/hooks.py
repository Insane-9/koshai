from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import job
from koshai.modules.reminders import service


@job("reminders.fire")
async def fire_reminder(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await service.fire(tx, uuid.UUID(payload["reminder_id"]), datetime.fromisoformat(payload["due_at"]))
