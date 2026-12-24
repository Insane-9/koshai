"""Starting and finishing a sign-in at Google, Microsoft or Razorpay.

``start`` makes a one-time handshake and returns the address of the provider's page. The provider sends the
browser back to ``/connect/callback`` in the web app, which posts the result to ``complete`` with the person's
own session. So a stolen or forged callback link does nothing: the handshake must belong to the signed-in
person and workspace, be less than ten minutes old, and never have been used.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from koshai.core import oauth
from koshai.core.container import Container
from koshai.core.db import J
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Forbidden, NotFound

MINUTES = 10
FIELD = "oauth_handshakes.verifier"
PERMISSION = {"google": "mail.manage", "microsoft": "mail.manage", "razorpay": "connectors.manage"}
LABEL = {"google": "Google", "microsoft": "Microsoft", "razorpay": "Razorpay"}


class SignInRefused(AppError):
    status, code = 409, "sign_in_declined"


class StartIn(BaseModel):
    provider: Literal["google", "microsoft", "razorpay"]
    label: str | None = Field(default=None, min_length=1, max_length=80)
    mailbox_id: uuid.UUID | None = None
    connector_id: uuid.UUID | None = None


class CompleteIn(BaseModel):
    state: str = Field(min_length=20, max_length=200)
    code: str | None = Field(default=None, min_length=1, max_length=4096)
    error: str | None = Field(default=None, max_length=200)
    error_description: str | None = Field(default=None, max_length=2000)


def _allowed(p: Principal, provider: str) -> None:
    if not p.can(PERMISSION[provider]):
        raise Forbidden("Your role does not allow connecting this account.")


def _scope(c: Container, p: Principal) -> Any:
    assert p.org_id is not None
    return c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind, request_id=p.request_id, request_ip=p.ip,
                       session_id=p.session_id)


async def start(c: Container, p: Principal, body: StartIn) -> dict[str, Any]:
    _allowed(p, body.provider)
    spec = oauth.provider(c.settings, body.provider)
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
    mail = body.provider != "razorpay"
    async with _scope(c, p) as tx:
        hint = None
        if mail and body.mailbox_id is not None:
            hint = await tx.fetch_val("SELECT email FROM mailboxes WHERE org_id = app.current_org() AND id = %(i)s",
                                      {"i": body.mailbox_id})
            if hint is None:
                raise NotFound("Mailbox not found.")
        await tx.execute("DELETE FROM oauth_handshakes WHERE org_id = app.current_org() AND expires_at < now() - interval '1 day'")
        await tx.execute(
            "INSERT INTO oauth_handshakes (org_id, user_id, provider, state_hash, verifier_enc, mailbox_id, connector_id, "
            " options, expires_at) VALUES (app.current_org(), %(u)s, %(p)s, %(s)s, %(v)s, %(m)s, %(c)s, %(o)s, %(e)s)",
            {"u": p.user_id, "p": body.provider, "s": hashlib.sha256(state.encode()).digest(),
             "v": (await c.keyring.cipher(tx)).encrypt(FIELD, verifier), "m": body.mailbox_id if mail else None,
             "c": None if mail else body.connector_id, "o": J({"label": body.label}),
             "e": datetime.now(UTC) + timedelta(minutes=MINUTES)})
    return {"url": oauth.authorize_url(c.settings, spec, state=state, verifier=verifier, login_hint=hint)}


async def complete(c: Container, p: Principal, body: CompleteIn) -> dict[str, Any]:
    async with _scope(c, p) as tx:
        # Used up on the first attempt, whatever happens next.
        row = await tx.fetch_one(
            "UPDATE oauth_handshakes SET used_at = now() WHERE org_id = app.current_org() AND user_id = %(u)s "
            "AND state_hash = %(s)s AND used_at IS NULL AND expires_at > now() "
            "RETURNING provider, verifier_enc, mailbox_id, connector_id, options",
            {"u": p.user_id, "s": hashlib.sha256(body.state.encode()).digest()})
        verifier = (await c.keyring.cipher(tx)).decrypt(FIELD, row["verifier_enc"]) if row else None
    if row is None or verifier is None:
        raise Conflict("This sign-in link has expired or was already used. Start again.", code="sign_in_expired")
    key: oauth.ProviderKey = row["provider"]
    _allowed(p, key)
    if body.error or not body.code:
        raise _declined(c, key, body)
    spec = oauth.provider(c.settings, key)
    tokens = await oauth.exchange(c.settings, spec, code=body.code, verifier=verifier)
    label = (row["options"] or {}).get("label")
    if key == "razorpay":
        from koshai.modules.connectors import razorpay

        return {"provider": key, **await razorpay.connect_oauth(c, p, tokens, name=label, connector_id=row["connector_id"])}
    from koshai.modules.mail import accounts

    return {"provider": key, **await accounts.connect(c, p, key, tokens, label=label, mailbox_id=row["mailbox_id"])}


def _declined(c: Container, key: oauth.ProviderKey, body: CompleteIn) -> SignInRefused:
    text = f"{body.error or ''} {body.error_description or ''}".lower()
    if key == "microsoft" and any(w in text for w in ("aadsts90094", "aadsts90093", "aadsts65001", "admin", "consent_required")):
        return SignInRefused(
            "This company's Microsoft 365 administrator must approve KoshAI first. Send them the approval link, "
            "then sign in again.", code="admin_approval_needed",
            details={"admin_url": oauth.admin_consent_url(c.settings)})
    if "access_denied" in text or "cancel" in text or not body.error:
        details = {"admin_url": oauth.admin_consent_url(c.settings)} if key == "microsoft" else None
        return SignInRefused(f"The {LABEL[key]} sign-in was cancelled. Nothing was connected.", details=details)
    return SignInRefused(f"{LABEL[key]} could not complete the sign-in. Try again, or check this server's setup.",
                         code="sign_in_failed")
