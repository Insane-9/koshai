"""Background jobs and event subscribers for continuous audit and trust."""

from __future__ import annotations

from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import Event, job, on_event, recurring
from koshai.modules.audit import engagements, lifecycle, service, trust


@recurring("audit.nightly", every_minutes=1440)
async def _nightly_audit(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await service.run_audit(c, tx, trigger_kind="scheduled", started_by=None)


@recurring("audit.engagements_sweep", every_minutes=60)
async def _engagements_sweep(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    """Auditor access never lingers: end engagements past their last day, warn a week ahead."""
    await engagements.sweep(c, tx)


@on_event("security.event_recorded")
async def _on_security_event(c: Container, tx: Tx, event: Event) -> None:
    await trust.handle_security_event(c, tx, event)


@job("trust.clock_reminder")
async def _clock_reminder(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await trust.clock_reminder(tx, payload)


@job("trust.data_export")
async def _data_export(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    await lifecycle.run_export(c, tx, payload)
