"""POST /demo opens a sample business for a visitor without an account."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response

from koshai.core.container import Container
from koshai.core.deps import Principal, client_ip, container, optional_principal
from koshai.core.errors import RateLimited
from koshai.modules.demo import service
from koshai.modules.identity.router import SessionOut, new_session

router = APIRouter(tags=["demo"])
A_VISITOR_AN_HOUR = 10
EVERYONE_A_DAY = 150    # each one takes about a third of a megabyte in the database


@router.post("/demo", response_model=SessionOut, status_code=201)
async def open_demo(request: Request, response: Response, p: Principal | None = Depends(optional_principal),
                    c: Container = Depends(container)) -> SessionOut:
    ip = client_ip(request)
    for key, limit, seconds in ((f"demo:{ip or 'unknown'}", A_VISITOR_AN_HOUR, 3600), ("demo:everyone", EVERYONE_A_DAY, 86400)):
        allowed, retry = await c.limiter.hit(key, limit, seconds)
        if not allowed:
            raise RateLimited("Too many sample businesses were opened just now. Please try later, or create a free account.", details={"retry_after": retry})
    issued = await service.open_one(c, ip=ip, ua=request.headers.get("user-agent"))
    return await new_session(c, request, response, issued)
