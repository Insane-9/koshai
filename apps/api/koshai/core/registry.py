"""Process-wide registries: background jobs and event subscribers.

Modules register handlers at import time from their ``hooks.py``:

    from koshai.core.registry import job, on_event

    @job("audit.verify_chain")
    async def verify(c: Container, tx: Tx, payload: dict) -> None: ...

    @on_event("ledger.entry_posted")
    async def react(c: Container, tx: Tx, event: Event) -> None: ...

Handlers always run inside a tenant transaction for the job's / event's own org.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from koshai.core.container import Container
    from koshai.core.db import Tx


@dataclass(frozen=True, slots=True)
class Event:
    id: int
    org_id: Any
    type: str
    payload: dict[str, Any]
    causation_id: int | None
    depth: int


JobHandler = Callable[["Container", "Tx", dict[str, Any]], Awaitable[None]]
EventHandler = Callable[["Container", "Tx", Event], Awaitable[None]]

JOBS: dict[str, JobHandler] = {}
EVENT_HANDLERS: dict[str, list[EventHandler]] = defaultdict(list)
RECURRING: dict[str, int] = {}  # job kind -> interval in minutes, enqueued once per tenant per interval


def recurring(kind: str, *, every_minutes: int) -> Callable[[JobHandler], JobHandler]:
    """Register a job handler that the scheduler also enqueues for every active tenant."""

    def register(fn: JobHandler) -> JobHandler:
        job(kind)(fn)
        RECURRING[kind] = every_minutes
        return fn

    return register


def job(kind: str) -> Callable[[JobHandler], JobHandler]:
    def register(fn: JobHandler) -> JobHandler:
        if kind in JOBS and JOBS[kind] is not fn:
            raise RuntimeError(f"duplicate job handler for {kind}")
        JOBS[kind] = fn
        return fn

    return register


def on_event(event_type: str) -> Callable[[EventHandler], EventHandler]:
    """Subscribe to an exact event type, a prefix ('ledger.*') or everything ('*')."""

    def register(fn: EventHandler) -> EventHandler:
        EVENT_HANDLERS[event_type].append(fn)
        return fn

    return register


def handlers_for(event_type: str) -> list[EventHandler]:
    out = list(EVENT_HANDLERS.get(event_type, []))
    for pattern, fns in EVENT_HANDLERS.items():
        if pattern == "*" or (pattern.endswith(".*") and event_type.startswith(pattern[:-1])):
            out.extend(fns)
    return out


# ---------------------------------------------------------------------------------------
# Capture consumers: what happens when a reviewed capture draft is confirmed.
# The capture module owns drafts; other modules claim the kinds they understand:
#
#     @capture_consumer("bill")
#     async def bill_from_draft(c, tx, principal, draft) -> dict:   # returns {"type": "bill", "id": ...}
#
# Kinds without a consumer fall back to capture's own journal path.
# ---------------------------------------------------------------------------------------
CaptureConsumer = Callable[["Container", "Tx", Any, dict[str, Any]], Awaitable[dict[str, Any]]]
CAPTURE_CONSUMERS: dict[str, CaptureConsumer] = {}


def capture_consumer(kind: str) -> Callable[[CaptureConsumer], CaptureConsumer]:
    def register(fn: CaptureConsumer) -> CaptureConsumer:
        CAPTURE_CONSUMERS[kind] = fn
        return fn

    return register
