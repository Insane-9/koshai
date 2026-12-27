"""Six-digit codes sent by email, to prove that an address belongs to the person using it.

A code works once, for ten minutes, and dies after five wrong tries. Five codes
an hour for each person; asking again within a minute keeps the one already on its way.
"""

from __future__ import annotations

import secrets
import uuid

import structlog

from koshai.core import security
from koshai.core.account_mail import code_mail
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.errors import AppError, RateLimited

log = structlog.get_logger("identity.email_codes")
MINUTES = 10
PER_HOUR = 5
MAX_TRIES = 5


class CouldNotSend(AppError):
    status, code = 502, "email_not_sent"


def _digest(c: Container, user_id: uuid.UUID, code: str) -> bytes:
    return security.keyed_digest(c.settings.pepper.get_secret_value(), "email-code", f"{user_id}:{code}")


async def send(c: Container, user_id: uuid.UUID) -> None:
    code = f"{secrets.randbelow(1_000_000):06d}"
    async with c.db.auth() as tx:
        # The lock makes two requests at once count as one.
        await tx.fetch_one("SELECT 1 AS x FROM user_secrets WHERE user_id = %(u)s FOR UPDATE", {"u": user_id})
        sent = await tx.fetch_one(
            "SELECT count(*) AS n, coalesce(bool_or(used_at IS NULL AND attempts = 0 "
            "  AND created_at > now() - interval '1 minute'), false) AS on_its_way "
            "FROM email_codes WHERE user_id = %(u)s AND created_at > now() - interval '1 hour'", {"u": user_id})
        assert sent is not None
        if sent["on_its_way"]:
            return
        if sent["n"] >= PER_HOUR:
            raise RateLimited("Five codes were sent in the last hour. Check your spam folder, or try again later.",
                              details={"retry_after": 3600})
        user = await tx.fetch_one("SELECT email, full_name FROM users WHERE id = %(u)s", {"u": user_id})
        assert user is not None
        await tx.execute("DELETE FROM email_codes WHERE user_id = %(u)s AND created_at < now() - interval '1 day'", {"u": user_id})
        code_id = await tx.fetch_val(
            "INSERT INTO email_codes (user_id, code_hash, expires_at) "
            "VALUES (%(u)s, %(h)s, now() + make_interval(mins => %(m)s)) RETURNING id",
            {"u": user_id, "h": _digest(c, user_id, code), "m": MINUTES})
    try:
        await c.account_mailer.send(code_mail(c.settings.public_url, to=user["email"], name=user["full_name"], code=code,
                                              minutes=MINUTES))
    except OSError as exc:
        log.error("email_code.not_sent", reason=str(exc))
        async with c.db.auth() as tx:
            await tx.execute("DELETE FROM email_codes WHERE id = %(i)s", {"i": code_id})
        raise CouldNotSend("We could not send the email just now. Try again in a few minutes.") from exc


async def check(c: Container, tx: Tx, user_id: uuid.UUID, code: str) -> bool:
    """Only the newest code counts."""
    row = await tx.fetch_one(
        "SELECT id, code_hash, attempts, used_at, expires_at > now() AS live FROM email_codes "
        "WHERE user_id = %(u)s ORDER BY id DESC LIMIT 1 FOR UPDATE", {"u": user_id})
    if row is None or row["used_at"] is not None or not row["live"] or row["attempts"] >= MAX_TRIES:
        return False
    if not security.digest_equal(bytes(row["code_hash"]), _digest(c, user_id, code)):
        await tx.execute("UPDATE email_codes SET attempts = attempts + 1 WHERE id = %(i)s", {"i": row["id"]})
        return False
    await tx.execute("UPDATE email_codes SET used_at = now() WHERE id = %(i)s", {"i": row["id"]})
    return True
