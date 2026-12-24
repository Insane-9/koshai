"""A reply that says "saved" must come after the commit, never before it."""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from fastapi import Depends, FastAPI
from fastapi.routing import APIRoute

from koshai.core.db import Tx
from koshai.core.deps import tenant_tx


def _routes(routes: Any) -> list[APIRoute]:
    found = []
    for route in routes:
        if isinstance(route, APIRoute):
            found.append(route)
        inner = getattr(route, "routes", None) or getattr(getattr(route, "original_router", None), "routes", None)
        found += _routes(inner or [])
    return found


def _generators(dependant: Any) -> Any:
    for d in dependant.dependencies:
        if inspect.isasyncgenfunction(d.call) or inspect.isgeneratorfunction(d.call):
            yield d
        yield from _generators(d)


def test_every_transaction_ends_before_the_reply(app: FastAPI) -> None:
    routes = _routes(app.routes)
    checked = [(r.path, d) for r in routes for d in _generators(r.dependant)]
    assert len(checked) > 100, "the walk found too few routes to mean anything"
    late = {path for path, d in checked if d.scope != "function"}
    assert not late, f'use Depends(tenant_tx, scope="function"): {sorted(late)}'


@pytest.mark.asyncio
async def test_a_failed_commit_is_never_reported_as_saved(world, app: FastAPI) -> None:
    """A deferred check that fails at commit time must reach the caller as an error."""
    founder = await world.founder()

    async def unbalanced(tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, bool]:
        await tx.execute("CREATE TEMP TABLE late_check (id int PRIMARY KEY DEFERRABLE INITIALLY DEFERRED) ON COMMIT DROP")
        await tx.execute("INSERT INTO late_check VALUES (1), (1)")
        return {"saved": True}

    app.add_api_route("/api/v1/_late_check", unbalanced, methods=["POST"])
    try:
        res = await founder.post("/_late_check", {})
        assert res.status_code >= 400 and "saved" not in res.text
    finally:
        app.router.routes.pop()
