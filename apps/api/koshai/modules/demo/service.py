"""Making, handing out and closing sample businesses.

Each visitor gets one of their own, so what they change is seen by nobody else. Making one takes a few seconds of database
work, so a few are kept ready (KOSHAI_DEMO_READY). What a demo may not do is in ``core/deps.py``.
"""

from __future__ import annotations

import asyncio
import uuid

import structlog

from koshai.ai.spend import DEMO_EMAIL
from koshai.core import security
from koshai.core.container import Container
from koshai.core.db import J
from koshai.core.deps import Principal
from koshai.core.permissions import system_roles_payload
from koshai.modules.demo import books
from koshai.modules.identity import service as identity

log = structlog.get_logger("demo")
LOOK_EVERY_SECONDS = 30
_making = asyncio.Lock()


async def make(c: Container) -> None:
    """One more sample business, ready for a visitor."""
    email = f"guest-{uuid.uuid4().hex[:12]}{DEMO_EMAIL}"
    async with c.db.auth() as tx:
        user_id = await tx.fetch_val(
            "INSERT INTO users (email, email_normalized, full_name, is_demo) VALUES (%(e)s, %(e)s, 'Guest', true) RETURNING id",
            {"e": email})
        # Nobody knows this password, and no email can arrive to change it: the only way in is the session given out below.
        await tx.execute("INSERT INTO user_secrets (user_id, password_hash) VALUES (%(u)s, %(h)s)",
                         {"u": user_id, "h": security.hash_password(security.new_token())})
        org_id = await tx.fetch_val(
            "SELECT app.create_organization(%(u)s, %(n)s, %(n)s, 'pvt_ltd', 'KA', 'd2c', %(r)s)",
            {"u": user_id, "n": books.NAME, "r": J(system_roles_payload())})
        await tx.execute("SELECT app.demo_mark(%(o)s, %(u)s)", {"o": org_id, "u": user_id})
    owner = Principal(user_id=user_id, email=email, full_name="Guest", org_id=org_id, org_name=books.NAME,
                      org_mode="solo", org_status="active", role_key="owner", permissions=frozenset({"*"}), is_demo=True)
    async with c.db.tenant(org_id, user_id, actor_kind="user") as tx:
        await books.fill(c, tx, owner)
    async with c.db.auth() as tx:
        await tx.execute("SELECT app.demo_ready(%(o)s, %(u)s)", {"o": org_id, "u": user_id})


async def _take(c: Container) -> uuid.UUID | None:
    async with c.db.auth() as tx:
        return await tx.fetch_val("SELECT app.demo_take()")  # type: ignore[no-any-return]


async def open_one(c: Container, *, ip: str | None, ua: str | None) -> identity.SessionIssued:
    user_id = await _take(c)
    while user_id is None:
        async with _making:
            user_id = await _take(c)        # the one before us in the queue may have left one
            if user_id is None:
                await make(c)
                user_id = await _take(c)
    return await identity.start_demo_session(c, user_id, ip=ip, ua=ua)


async def keep_ready(c: Container, wanted: int) -> None:
    """Closes old ones and makes new ones, one at a time, for as long as the server runs."""
    while True:
        try:
            async with c.db.auth() as tx:
                await tx.fetch_val("SELECT app.demo_close_old()")
                ready = int(await tx.fetch_val("SELECT app.demo_ready_count()"))
            if ready < wanted:
                async with _making:
                    await make(c)
                continue
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("demo.not_made")
        await asyncio.sleep(LOOK_EVERY_SECONDS)
