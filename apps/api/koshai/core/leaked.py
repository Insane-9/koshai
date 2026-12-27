"""Check passwords against the Have I Been Pwned k-anonymity range API.

Only the first 5 uppercase hex characters of the SHA-1 digest ever leave KoshAI; the full
digest stays local. Failures degrade open (return ``False``) so an unreachable third party
never locks people out, and logs never contain the password, its hash or the prefix.
"""

from __future__ import annotations

import hashlib

import httpx
import structlog

log = structlog.get_logger("leaked")

_RANGE_URL = "https://api.pwnedpasswords.com/range"
_HEADERS = {"Add-Padding": "true", "User-Agent": "KoshAI"}
_TIMEOUT_SECONDS = 2.0


async def is_leaked(password: str, *, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """Return True if *password* appears in the Pwned Passwords dataset with count > 0."""
    # The lookup service only speaks SHA-1. KoshAI itself stores passwords with argon2id.
    # nosemgrep: python.lang.security.insecure-hash-algorithms.insecure-hash-algorithm-sha1
    digest = hashlib.sha1(password.encode("utf-8"), usedforsecurity=False).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    client_kwargs: dict[str, object] = {"timeout": _TIMEOUT_SECONDS}
    if transport is not None:
        client_kwargs["transport"] = transport

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:  # type: ignore[arg-type]
            resp = await client.get(f"{_RANGE_URL}/{prefix}", headers=_HEADERS)
            resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        # Never log str(exc), which embeds the request URL (and therefore the prefix).
        log.warning("auth.leaked_check_failed", status=exc.response.status_code, error=type(exc).__name__)
        return False
    except Exception as exc:
        log.warning("auth.leaked_check_failed", error=type(exc).__name__)
        return False

    for line in resp.text.splitlines():
        head, sep, tail = line.strip().partition(":")
        if not sep or head.upper() != suffix:
            continue
        try:
            if int(tail) > 0:
                return True
        except ValueError:
            return False
    return False
