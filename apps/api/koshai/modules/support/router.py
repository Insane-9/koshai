"""Problems people report, and the switches that belong to whoever runs the server.

  POST /support/reports         anyone, signed in or not: what was on their screen, and a note
  GET, PUT /support/admin...    only the operators named in KOSHAI_OPERATOR_EMAILS (on a developer's own machine, anyone)

A report holds only what its form showed the person before they pressed Send.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from koshai.core.container import Container
from koshai.core.deps import Principal, client_ip, container, current_principal, optional_principal
from koshai.core.errors import NotFound, RateLimited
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
    return {"has_sarvam": c.ai.provider != "offline", "sarvam_on": not c.spend.off, "open_reports": int(waiting)}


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
