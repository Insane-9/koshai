"""Saving a problem report. Server faults are saved too, so they are seen even when nobody presses Report."""

from __future__ import annotations

import uuid
from contextlib import suppress
from typing import Any

from fastapi import Request

from koshai.core.container import Container

_FIELDS = ("source", "shown", "said", "note", "page", "code", "request_id")


async def add_report(c: Container, report: dict[str, Any], *, browser: str | None = None, user_id: uuid.UUID | None = None,
                     org_id: uuid.UUID | None = None) -> int:
    async with c.db.system() as tx:
        return int(await tx.fetch_val(
            "SELECT app.problem_report_add(%(source)s, %(shown)s, %(said)s, %(note)s, %(page)s, %(code)s, %(request_id)s, %(browser)s, %(u)s, %(o)s)",
            {**{f: report.get(f) or None for f in _FIELDS}, "browser": (browser or "")[:300] or None, "u": user_id, "o": org_id}))


async def note_fault(c: Container, request: Request, exc: Exception) -> None:
    """The address pattern and the kind of error only: the error's own text can hold someone's figures. Three an hour for the same fault."""
    with suppress(Exception):
        where = f"{request.method} {getattr(request.scope.get('route'), 'path', 'unknown address')}"
        kind = type(exc).__name__
        allowed, _ = await c.limiter.hit(f"report:server:{where}:{kind}", 3, 3600)
        if allowed:
            await add_report(c, {"source": "server", "shown": f"{kind} in {where}"[:2000], "code": "internal",
                                 "request_id": getattr(request.state, "request_id", None)})
