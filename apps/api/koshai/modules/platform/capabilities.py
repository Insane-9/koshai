"""Optional capabilities provided by other modules.

The platform module must load and work when its neighbours are absent, so nothing here is
imported at module import time. A capability is looked up when a step or tool actually needs
it; if nobody provides it the caller gets :class:`CapabilityUnavailable` and fails the step
with a clear message instead of guessing.

Capture drafts
--------------
``create_capture_draft`` hands free text to the capture module, which interprets it and
stores a *draft* for a person to review (capture never posts at ingest). Providers, in order:

1. a provider registered with :func:`register_capture_provider` (tests do this), then
2. ``koshai.modules.capture.ingest.ingest_text_for_sync`` if the capture module is installed.

Provider contract::

    async def provider(c, principal, *, text: str, client_id: str) -> dict   # {"id", "status"}

``client_id`` is a stable idempotency key (workflow run + step, or MCP request), so a retried
step never creates a second draft. Capture manages its own transactions.
"""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable
from typing import Any

from koshai.core.container import Container
from koshai.core.deps import Principal
from koshai.core.errors import AppError

CaptureProvider = Callable[..., Awaitable[dict[str, Any]]]

_capture_provider: CaptureProvider | None = None


class CapabilityUnavailable(AppError):
    status, code = 503, "capability_unavailable"


def register_capture_provider(fn: CaptureProvider | None) -> None:
    global _capture_provider  # noqa: PLW0603 - a process-wide seam, set once at import time
    _capture_provider = fn


async def _capture_module_provider(c: Container, principal: Principal, *, text: str, client_id: str) -> dict[str, Any]:
    ingest = importlib.import_module("koshai.modules.capture.ingest")
    row, _created = await ingest.ingest_text_for_sync(c, principal, text, client_id, None)
    return {"id": row["id"], "status": row.get("status")}


def capture_provider() -> CaptureProvider | None:
    if _capture_provider is not None:
        return _capture_provider
    try:
        module = importlib.import_module("koshai.modules.capture.ingest")
    except ImportError:
        return None  # capture is not installed (or not importable) in this deployment
    return _capture_module_provider if callable(getattr(module, "ingest_text_for_sync", None)) else None


def capture_available() -> bool:
    return capture_provider() is not None


async def create_capture_draft(c: Container, principal: Principal, *, text: str, client_id: str) -> dict[str, Any]:
    provider = capture_provider()
    if provider is None:
        raise CapabilityUnavailable(
            "Capture is not available in this deployment, so no draft could be created.",
            details={"capability": "capture.text_draft"})
    draft = await provider(c, principal, text=text, client_id=client_id)
    if not isinstance(draft, dict) or draft.get("id") is None:
        raise CapabilityUnavailable("Capture did not return a draft.", details={"capability": "capture.text_draft"})
    return {"draft_id": str(draft["id"]), "status": str(draft.get("status") or "draft")}
