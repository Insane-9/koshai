"""Problems people report, and the switches that belong to whoever runs the server.

  POST /support/reports         anyone, signed in or not: what was on their screen, and a note
  GET /support/credits          a person's own AI credits; POST .../ask sends the operator a request for more
  GET, PUT /support/admin...    only the operators named in KOSHAI_OPERATOR_EMAILS (on a developer's own machine, anyone)

A report holds only what its form showed the person before they pressed Send.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from koshai.core.container import Container
from koshai.core.deps import Principal, client_ip, container, current_principal, optional_principal
from koshai.core.errors import NotFound, RateLimited
from koshai.modules.support import credits
from koshai.modules.support.reports import add_report

router = APIRouter(prefix="/support", tags=["support"])


def _line(longest: int) -> Any:
    return Annotated[str, StringConstraints(strip_whitespace=True, max_length=longest)]


class ReportIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: Literal["error", "mira", "page", "other"] = "error"
    shown: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    said: _line(1000) | None = None
    note: _line(1000) | None = None
    page: _line(200) | None = None
    code: _line(80) | None = None
    request_id: _line(64) | None = None


class SwitchIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sarvam_on: bool


class StatusIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["open", "fixed"] = Field()


async def operator(p: Principal = Depends(current_principal), c: Container = Depends(container)) -> Principal:
    """Everyone else gets "not found", so the page does not announce itself."""
    if p.session_id is None or not c.spend.is_operator(p.email):
        raise NotFound("Not found.")
    return p


@router.post("/reports", status_code=201)
async def report(body: ReportIn, request: Request, p: Principal | None = Depends(optional_principal), c: Container = Depends(container)) -> dict[str, int]:
    who, limit = (f"user:{p.user_id}", 20) if p else (f"ip:{client_ip(request) or 'unknown'}", 6)
    allowed, retry = await c.limiter.hit(f"report:{who}", limit, 3600)
    if allowed and p is None:       # many addresses at once: what strangers can store is limited as a whole too
        allowed, retry = await c.limiter.hit("report:strangers", 100, 3600)
    if not allowed:
        raise RateLimited("Thank you, we have your reports. Please send more in an hour.", details={"retry_after": retry})
    number = await add_report(c, body.model_dump(), browser=request.headers.get("user-agent"), user_id=p.user_id if p else None,
                              org_id=p.org_id if p else None)
    return {"id": number}


@router.get("/admin")
async def admin(_: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    async with c.db.system() as tx:
        waiting = await tx.fetch_val("SELECT app.problem_report_count()")
        asking = await tx.fetch_val("SELECT app.ai_credit_waiting()")
    return {"asking": int(asking), "has_sarvam": c.ai.provider != "offline", "sarvam_on": not c.spend.off, "open_reports": int(waiting)}


@router.put("/admin/sarvam")
async def switch(body: SwitchIn, p: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    """Off stops every call to Sarvam, for every workspace on this server, from the next one on."""
    await c.spend.set_off(not body.sarvam_on)
    if p.org_id is not None:
        async with c.db.tenant(p.org_id, p.user_id) as tx:
            await tx.audit("ai.switched_on" if body.sarvam_on else "ai.switched_off", "organization", p.org_id, {})
    return await admin(p, c)


@router.get("/admin/reports")
async def reports(status: Literal["open", "fixed"] = "open", before: Annotated[int | None, Query(ge=1)] = None,
                  _: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    async with c.db.system() as tx:
        rows = await tx.fetch_all("SELECT * FROM app.problem_report_list(%(s)s, %(b)s, 31)", {"s": status, "b": before})
    return {"items": rows[:30], "has_more": len(rows) > 30}


@router.put("/admin/reports/{report_id}")
async def set_status(report_id: int, body: StatusIn, _: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    async with c.db.system() as tx:
        if not await tx.fetch_val("SELECT app.problem_report_set(%(i)s, %(s)s)", {"i": report_id, "s": body.status}):
            raise NotFound("That report was not found.")
    return {"id": report_id, "status": body.status}


# --- AI credits ------------------------------------------------------------------------------


Micro = Annotated[int, Field(ge=0, le=100_000 * 1_000_000)]


class GiveIn(BaseModel):
    """``add_micro`` on top of what is left, or exactly ``left_micro``. An ``add_micro`` of 0 only settles the request."""

    model_config = ConfigDict(extra="forbid")
    add_micro: Micro | None = None
    left_micro: Micro | None = None

    @model_validator(mode="after")
    def _one(self) -> GiveIn:
        if (self.add_micro is None) == (self.left_micro is None):
            raise ValueError("give either an amount to add or the amount left")
        return self


class WelcomeIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    account_micro: Micro
    demo_micro: Micro
    demo_day_micro: Micro


@router.get("/credits")
async def my_credits(p: Principal = Depends(current_principal), c: Container = Depends(container)) -> dict[str, Any]:
    return await credits.mine(c, p)


@router.post("/credits/ask")
async def ask_for_credits(after: BackgroundTasks, p: Principal = Depends(current_principal), c: Container = Depends(container)) -> dict[str, Any]:
    if p.session_id is None:
        raise NotFound("Not found.")
    if await credits.ask(c, p):
        after.add_task(credits.tell_operators, c, p)
    return await credits.mine(c, p)


@router.get("/admin/people")
async def people(show: Literal["waiting", "accounts", "demos"] = "accounts", find: Annotated[str, Query(max_length=100)] = "",
                 offset: Annotated[int, Query(ge=0, le=100_000)] = 0, _: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    return await credits.people(c, show, find.strip(), offset)


@router.put("/admin/people/{user_id}/credits")
async def give_credits(user_id: uuid.UUID, body: GiveIn, after: BackgroundTasks, p: Principal = Depends(operator),
                       c: Container = Depends(container)) -> dict[str, Any]:
    row = await credits.give(c, p, user_id, add=body.add_micro, left=body.left_micro)
    if body.add_micro and not row["is_demo"]:
        after.add_task(credits.tell_person, c, row)
    return {"left_micro": row["left_micro"]}


@router.get("/admin/welcome-credits")
async def welcome_credits(_: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    return await credits.welcome(c)


@router.put("/admin/welcome-credits")
async def set_welcome_credits(body: WelcomeIn, _: Principal = Depends(operator), c: Container = Depends(container)) -> dict[str, Any]:
    """For people who join from now on. Nobody's present credits change."""
    async with c.db.system() as tx:
        await tx.execute("SELECT app.ai_welcome_set(%(account_micro)s, %(demo_micro)s, %(demo_day_micro)s)", body.model_dump())
    return await credits.welcome(c)
