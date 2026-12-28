"""Each person's AI credits: what is left, asking for more, and giving more. The counting itself is in koshai/ai/spend.py."""

from __future__ import annotations

import uuid
from typing import Any

import structlog

from koshai.ai.spend import CREDIT
from koshai.core.account_mail import credits_added_mail, credits_asked_mail
from koshai.core.container import Container
from koshai.core.deps import Principal
from koshai.core.errors import NotFound
from koshai.core.mailer import Mail

log = structlog.get_logger("credits")
PAGE = 50


def shown(micro: int) -> str:
    """Whole credits as "12", otherwise one digit, rounded down so nobody is promised more than they have."""
    tenths = max(0, micro) * 10 // CREDIT
    return str(tenths // 10) if tenths % 10 == 0 else f"{tenths // 10}.{tenths % 10}"


async def mine(c: Container, p: Principal) -> dict[str, Any]:
    async with c.db.system() as tx:
        row = await tx.fetch_one("SELECT * FROM app.ai_credit_mine(%(u)s)", {"u": p.user_id})
        items = await tx.fetch_all("SELECT * FROM app.ai_credit_uses(%(u)s)", {"u": p.user_id})
    assert row is not None  # made with the account
    return {**row, "unlimited": c.spend.is_operator(p.email), "items": items}


async def ask(c: Container, p: Principal) -> bool:
    """True when this request is new. One that is already waiting is not sent again."""
    async with c.db.system() as tx:
        return bool(await tx.fetch_val("SELECT app.ai_credit_ask(%(u)s)", {"u": p.user_id}))


async def _send(c: Container, mail: Mail) -> None:
    """The request and the credits are already saved, so an email that fails must not break anything."""
    if not c.account_mailer.delivers:
        return
    try:
        await c.account_mailer.send(mail)
    except OSError as exc:
        log.warning("credits.mail_not_sent", reason=str(exc)[:200])


async def tell_operators(c: Container, p: Principal) -> None:
    allowed, _ = await c.limiter.hit("mail:credits", 20, 3600)      # the mail allowance is small; the app still shows every request
    if not allowed:
        return
    used = shown((await mine(c, p))["used_micro"])
    for to in c.settings.operator_emails:
        await _send(c, credits_asked_mail(c.settings.public_url.rstrip("/"), to=to, who=f"{p.full_name} ({p.email})", demo=p.is_demo, used=used))


async def tell_person(c: Container, row: dict[str, Any]) -> None:
    await _send(c, credits_added_mail(c.settings.public_url.rstrip("/"), to=row["email"], name=row["full_name"], left=shown(row["left_micro"])))


async def people(c: Container, show: str, find: str, offset: int) -> dict[str, Any]:
    async with c.db.system() as tx:
        rows = await tx.fetch_all("SELECT * FROM app.ai_credit_people(%(s)s, %(f)s, %(o)s, %(l)s)", {"s": show, "f": find, "o": offset, "l": PAGE + 1})
    items = [{**r, "unlimited": c.spend.is_operator(r["email"])} for r in rows[:PAGE]]
    return {"items": items, "has_more": len(rows) > PAGE}


async def give(c: Container, p: Principal, user_id: uuid.UUID, *, add: int | None, left: int | None) -> dict[str, Any]:
    async with c.db.system() as tx:
        row = await tx.fetch_one("SELECT * FROM app.ai_credit_give(%(u)s, %(a)s, %(l)s)", {"u": user_id, "a": add, "l": left})
    if row is None:
        raise NotFound("That person was not found.")
    if p.org_id is not None:
        async with c.db.tenant(p.org_id, p.user_id) as tx:
            await tx.audit("ai.credits_given", "user", user_id, {"add_micro": add, "left_micro": left})
    return row


async def welcome(c: Container) -> dict[str, Any]:
    async with c.db.system() as tx:
        row = await tx.fetch_one("SELECT * FROM app.ai_welcome_get()")
    assert row is not None
    return row
