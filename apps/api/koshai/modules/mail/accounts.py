"""Mailboxes connected by signing in with Google or Microsoft.

Each person can connect several (their own company's and a client's, for example). KoshAI asks for read-only
access and pulls new mail every few minutes; every message then goes through the same in-memory privacy gate
as any other source, so personal mail is dropped without a trace.

A sync moves in small steps. After every step its place is saved (``sync_cursor``), so nothing is skipped when
a run is cut short:

* Gmail: first the last 30 days (``messages.list``), then only changes (``history.list``).
* Microsoft: the Inbox ``delta`` query, first limited to the last 30 days, then by its own delta link.

When the provider has forgotten our place (Gmail 404, Microsoft 410), the sync starts again from the day before
the last successful one. Financial mail is de-duplicated by Message-ID, so nothing doubles.
"""

from __future__ import annotations

import base64
import binascii
import json
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import quote

import httpx
import structlog

from koshai.core import oauth
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Invalid
from koshai.modules.mail import service

log = structlog.get_logger("mail.accounts")

FIELD = "mailboxes.oauth_token"
SYNC_JOB = "mail.account_sync"
FIRST_SYNC_DAYS = 30
STEP = 25
BUDGET_SECONDS = 40.0
PROVIDER_OF: dict[str, oauth.ProviderKey] = {"gmail": "google", "microsoft365": "microsoft"}
MAILBOX_OF = {"google": "gmail", "microsoft": "microsoft365"}
_SKIP_LABELS = {"SENT", "DRAFT", "SPAM", "TRASH", "CHAT"}


class LostPlace(Exception):
    """The provider no longer knows our cursor: start again from a date."""


class Expired(Exception):
    """The access token was not accepted (it is renewed once, then the person must sign in again)."""


@dataclass(slots=True)
class Step:
    ids: list[str]
    cursor: dict[str, Any]  # saved once every message in ``ids`` has been handled
    more: bool


class Reader(Protocol):
    async def identity(self) -> str: ...
    async def start(self, since: datetime) -> dict[str, Any]: ...
    async def step(self, cursor: dict[str, Any]) -> Step: ...
    async def raw(self, message_id: str) -> bytes | None: ...


class _Base:
    label = ""

    def __init__(self, client: httpx.AsyncClient, base: str, token: str) -> None:
        self.client, self.base, self.token = client, base, token

    async def _get(self, url: str, *, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None,
                   lost: tuple[int, ...] = (), missing_ok: bool = False) -> httpx.Response | None:
        try:
            r = await self.client.get(url, params=params, headers={"Authorization": f"Bearer {self.token}", **(headers or {})})
        except httpx.HTTPError as exc:
            raise oauth.Unreachable(f"{self.label} could not be reached.") from exc
        if r.status_code in lost:
            raise LostPlace
        if r.status_code == 404 and missing_ok:
            return None
        if r.status_code == 401:
            raise Expired
        if r.status_code == 403 and not self._busy(r):
            raise oauth.Refused(f"{self.label} no longer allows KoshAI to read this mailbox. Please sign in again.")
        if r.status_code >= 400:
            raise oauth.Unreachable(f"{self.label} is busy right now ({r.status_code}). The next sync will continue.")
        return r

    def _busy(self, r: httpx.Response) -> bool:
        return False

    async def _json(self, url: str, **kw: Any) -> dict[str, Any]:
        r = await self._get(url, **kw)
        try:
            data = r.json() if r is not None else {}
        except ValueError as exc:
            raise oauth.Unreachable(f"{self.label} returned an unreadable answer.") from exc
        return data if isinstance(data, dict) else {}


class Gmail(_Base):
    label = "Google"

    def _busy(self, r: httpx.Response) -> bool:
        return any(word in r.text for word in ("rateLimitExceeded", "userRateLimitExceeded", "quotaExceeded",
                                               "RATE_LIMIT_EXCEEDED"))

    def _url(self, path: str) -> str:
        return f"{self.base}/gmail/v1/users/me/{path}"

    async def identity(self) -> str:
        return str((await self._json(self._url("profile"))).get("emailAddress") or "")

    async def start(self, since: datetime) -> dict[str, Any]:
        # The history id is taken before the first listing, so mail arriving meanwhile is not missed.
        profile = await self._json(self._url("profile"))
        return {"since": int(since.timestamp()), "history_id": str(profile.get("historyId") or "")}

    async def step(self, cursor: dict[str, Any]) -> Step:
        page = cursor.get("page")
        if "since" in cursor:
            query = f"after:{cursor['since']} -in:sent -in:drafts -in:chats"
            data = await self._json(self._url("messages"), params={
                "q": query, "maxResults": STEP, **({"pageToken": page} if page else {})})
            ids = [str(m["id"]) for m in data.get("messages") or [] if m.get("id")]
            following = data.get("nextPageToken")
            if following:
                return Step(ids, {**cursor, "page": following}, True)
            return Step(ids, {"history_id": cursor["history_id"]}, True)
        data = await self._json(self._url("history"), lost=(404,), params={
            "startHistoryId": cursor["history_id"], "historyTypes": "messageAdded", "maxResults": STEP,
            **({"pageToken": page} if page else {})})
        ids = []
        for record in data.get("history") or []:
            for added in record.get("messagesAdded") or []:
                message = added.get("message") or {}
                if message.get("id") and not _SKIP_LABELS & set(message.get("labelIds") or []) and message["id"] not in ids:
                    ids.append(str(message["id"]))
        following = data.get("nextPageToken")
        if following:
            return Step(ids, {**cursor, "page": following}, True)
        return Step(ids, {"history_id": str(data.get("historyId") or cursor["history_id"])}, False)

    async def raw(self, message_id: str) -> bytes | None:
        r = await self._get(self._url(f"messages/{quote(message_id, safe='')}"), params={"format": "raw"}, missing_ok=True)
        if r is None:
            return None
        try:
            text = str(r.json()["raw"])
            return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        except (KeyError, ValueError, binascii.Error) as exc:
            raise oauth.Unreachable("Google returned an unreadable message.") from exc


class Microsoft(_Base):
    label = "Microsoft"

    async def identity(self) -> str:
        me = await self._json(f"{self.base}/v1.0/me", params={"$select": "mail,userPrincipalName"})
        return str(me.get("mail") or me.get("userPrincipalName") or "")

    async def start(self, since: datetime) -> dict[str, Any]:
        return {"since": since.strftime("%Y-%m-%dT%H:%M:%SZ")}

    async def step(self, cursor: dict[str, Any]) -> Step:
        headers = {"Prefer": f"odata.maxpagesize={STEP}"}
        url = cursor.get("url")
        if url:
            if not str(url).startswith(f"{self.base}/v1.0/"):
                raise LostPlace  # never follow a link that leaves Microsoft Graph
            data = await self._json(str(url), headers=headers, lost=(404, 410, 400))
        else:
            data = await self._json(f"{self.base}/v1.0/me/mailFolders/inbox/messages/delta", headers=headers, params={
                "changeType": "created", "$select": "id,receivedDateTime,isDraft",
                "$filter": f"receivedDateTime ge {cursor['since']}"})
        ids = [str(m["id"]) for m in data.get("value") or [] if m.get("id") and "@removed" not in m and not m.get("isDraft")]
        following = data.get("@odata.nextLink")
        if following:
            return Step(ids, {"url": following}, True)
        delta = data.get("@odata.deltaLink")
        return Step(ids, {"url": delta} if delta else cursor, False)

    async def raw(self, message_id: str) -> bytes | None:
        r = await self._get(f"{self.base}/v1.0/me/messages/{quote(message_id, safe='')}/$value", missing_ok=True)
        return r.content if r is not None else None


def reader(c: Container, provider: str, client: httpx.AsyncClient, token: str) -> Reader:
    if provider == "gmail":
        return Gmail(client, c.settings.google_api_url, token)
    return Microsoft(client, c.settings.microsoft_graph_url, token)


# ---------------------------------------------------------------------------------------
# Connecting
# ---------------------------------------------------------------------------------------
def _scope(c: Container, p: Principal) -> Any:
    assert p.org_id is not None
    return c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind, request_id=p.request_id, request_ip=p.ip,
                       session_id=p.session_id)


async def connect(c: Container, p: Principal, key: oauth.ProviderKey, tokens: oauth.Tokens, *, label: str | None,
                  mailbox_id: uuid.UUID | None) -> dict[str, Any]:
    """Finish a sign-in: find out whose mailbox it is, keep the sign-in encrypted, and start the first sync."""
    needed = oauth.GMAIL_SCOPE if key == "google" else "Mail.Read"
    if tokens.scope and needed.lower() not in tokens.scope.lower():
        raise oauth.Refused("Permission to read mail was not ticked. Sign in again and leave it ticked.",
                            code="mail_permission_missing")
    if not tokens.refresh_token:
        raise oauth.Refused("The sign-in did not allow access while you are away. Please sign in again.")
    provider = MAILBOX_OF[key]
    async with oauth.http() as client:
        try:
            email = (await reader(c, provider, client, tokens.access_token).identity()).strip().lower()
        except Expired as exc:
            raise oauth.Refused("The new sign-in was not accepted. Please try again.") from exc
    if "@" not in email or len(email) > 254:
        raise oauth.Refused("The provider did not say which mailbox this is. Please try again.")

    async with _scope(c, p) as tx:
        await tx.lock(f"mailbox:{email}")
        existing = await tx.fetch_one("SELECT id, email, provider, status FROM mailboxes WHERE org_id = app.current_org() "
                                      "AND email = %(e)s FOR UPDATE", {"e": email})
        if mailbox_id is not None and (existing is None or existing["id"] != mailbox_id):
            wanted = await tx.fetch_val("SELECT email FROM mailboxes WHERE org_id = app.current_org() AND id = %(i)s",
                                        {"i": mailbox_id})
            raise Conflict(f"You signed in as {email}. To renew this mailbox, sign in as {wanted}.", code="wrong_account")
        enc = (await c.keyring.cipher(tx)).encrypt(FIELD, json.dumps(tokens.dump()))
        params = {"prov": provider, "em": email, "tok": enc, "u": p.user_id, "l": label,
                  # Only Google's own server may vouch for a sender in a Gmail mailbox.
                  "asid": "mx.google.com" if provider == "gmail" else None}
        if existing is None:
            target = await tx.fetch_val(
                "INSERT INTO mailboxes (org_id, provider, email, oauth_token_enc, authserv_id, label, created_by) "
                "VALUES (app.current_org(), %(prov)s, %(em)s, %(tok)s, %(asid)s, %(l)s, %(u)s) RETURNING id", params)
        else:
            target = existing["id"]
            # The cursor only makes sense for the provider that issued it.
            await tx.execute(
                "UPDATE mailboxes SET provider = %(prov)s, oauth_token_enc = %(tok)s, status = 'active', last_error = NULL, "
                " authserv_id = coalesce(%(asid)s, authserv_id), label = coalesce(%(l)s, label), created_by = %(u)s, "
                " credentials_enc = NULL, inbound_secret_enc = NULL, "
                " sync_cursor = CASE WHEN provider = %(prov)s THEN sync_cursor END "
                "WHERE org_id = app.current_org() AND id = %(i)s", {**params, "i": target})
        await tx.audit("mail.account_connected", "mailbox", target, {"provider": provider, "renewed": existing is not None})
        await tx.enqueue(SYNC_JOB, {"mailbox_id": str(target)}, dedupe_key=str(target), max_attempts=3)
    return {"kind": "mailbox", "id": target, "name": email, "renewed": existing is not None}


async def disconnect(c: Container, p: Principal, mailbox_id: uuid.UUID) -> dict[str, Any]:
    """Forget the sign-in or password of any mailbox. Bills already received stay."""
    async with _scope(c, p) as tx:
        mb = await service.mailbox(tx, mailbox_id, lock=True)
        raw = (await c.keyring.cipher(tx)).decrypt(FIELD, mb["oauth_token_enc"]) if mb["oauth_token_enc"] else None
        await tx.execute(
            "UPDATE mailboxes SET oauth_token_enc = NULL, credentials_enc = NULL, inbound_secret_enc = NULL, "
            "status = 'disconnected', last_error = NULL WHERE org_id = app.current_org() AND id = %(i)s", {"i": mailbox_id})
        await tx.audit("mail.mailbox_disconnected", "mailbox", mailbox_id, {"provider": mb["provider"]})
        shared = raw is not None and mb["provider"] == "gmail"
    revoked = False
    key = PROVIDER_OF.get(mb["provider"])
    if shared and raw and key and oauth.is_set_up(c.settings, key):
        revoked = await oauth.revoke(oauth.provider(c.settings, key), oauth.Tokens.load(json.loads(raw)))
    return {"id": mailbox_id, "status": "disconnected", "revoked": revoked}


# ---------------------------------------------------------------------------------------
# Syncing
# ---------------------------------------------------------------------------------------
async def _token(c: Container, org_id: uuid.UUID, mailbox_id: uuid.UUID, *, not_this: str | None = None) -> str:
    """A valid access token, renewed when needed. The renewal commits at once: a new refresh token must not be lost."""
    async with c.db.tenant(org_id) as tx:
        mb = await service.mailbox(tx, mailbox_id, lock=True)
        cipher = await c.keyring.cipher(tx)
        blob = cipher.decrypt(FIELD, mb["oauth_token_enc"]) if mb["oauth_token_enc"] else None
        if not blob:
            raise oauth.Refused("This mailbox has no sign-in. Please sign in again.")
        tokens = oauth.Tokens.load(json.loads(blob))
        if tokens.fresh_for(120) and tokens.access_token != not_this:
            return tokens.access_token
        tokens = await oauth.refresh(oauth.provider(c.settings, PROVIDER_OF[mb["provider"]]), tokens)
        await tx.execute("UPDATE mailboxes SET oauth_token_enc = %(t)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"t": cipher.encrypt(FIELD, json.dumps(tokens.dump())), "i": mailbox_id})
        return tokens.access_token


async def _save_place(c: Container, org_id: uuid.UUID, mailbox_id: uuid.UUID, cursor: dict[str, Any]) -> None:
    async with c.db.tenant(org_id) as tx:
        await tx.execute("UPDATE mailboxes SET sync_cursor = %(c)s, last_synced_at = now(), last_error = NULL "
                         "WHERE org_id = app.current_org() AND id = %(i)s", {"c": J(cursor), "i": mailbox_id})


async def sync(c: Container, tx: Tx, mailbox_id: uuid.UUID) -> dict[str, Any]:
    """Runs as a job. ``tx`` only holds the per-mailbox lock; every message commits on its own."""
    if not await tx.fetch_val("SELECT pg_try_advisory_xact_lock(hashtextextended(%(k)s, 0))", {"k": f"mail-sync:{mailbox_id}"}):
        return {"skipped": True, "reason": "already_running"}
    mb = await service.mailbox(tx, mailbox_id)
    if mb["provider"] not in PROVIDER_OF or mb["status"] != "active" or mb["oauth_token_enc"] is None:
        return {"skipped": True}
    if await service.integrations_quarantined(tx):
        return {"skipped": True, "reason": "quarantined"}
    org_id = tx.ctx.org_id
    assert org_id is not None
    counts = {"financial": 0, "dropped": 0, "invalid": 0}
    started, more, restarted = time.monotonic(), False, False
    try:
        token = await _token(c, org_id, mailbox_id)
        async with oauth.http() as client:
            box = reader(c, mb["provider"], client, token)
            cursor = mb["sync_cursor"]
            renewed = False
            while True:
                try:
                    if cursor is None:
                        cursor = await box.start(datetime.now(UTC) - timedelta(days=FIRST_SYNC_DAYS))
                    step = await box.step(cursor)
                    for message_id in step.ids:
                        raw = await box.raw(message_id)
                        if raw is None:
                            continue  # deleted in the meantime
                        try:
                            result = await service.deliver(c, org_id, mailbox_id, raw, source="sync")
                            counts["financial" if result["stored"] else "dropped"] += 1
                        except Invalid:
                            counts["invalid"] += 1
                        await tx.fetch_val("SELECT 1")  # keep this transaction (and its lock) alive
                except Expired:
                    if renewed:
                        raise oauth.Refused("The sign-in has ended. Please sign in again.") from None
                    renewed = True
                    box = reader(c, mb["provider"], client, await _token(c, org_id, mailbox_id, not_this=token))
                    continue
                except LostPlace:
                    if restarted:
                        raise oauth.Unreachable("The mailbox could not be read from the last place. Trying again later.") from None
                    restarted = True
                    last = mb["last_synced_at"] or datetime.now(UTC) - timedelta(days=FIRST_SYNC_DAYS)
                    cursor = await box.start(last - timedelta(days=1))
                    continue
                renewed = False
                cursor = step.cursor
                await _save_place(c, org_id, mailbox_id, cursor)
                if not step.more:
                    break
                if time.monotonic() - started > BUDGET_SECONDS:
                    more = True
                    break
    except oauth.Refused as exc:
        await tx.execute("UPDATE mailboxes SET status = 'needs_reauth', last_error = %(e)s "
                         "WHERE org_id = app.current_org() AND id = %(i)s AND status = 'active'",
                         {"e": exc.message[:500], "i": mailbox_id})
        await tx.audit("mail.mailbox_needs_reauth", "mailbox", mailbox_id, {})
        await tx.execute(
            "INSERT INTO notifications (org_id, audience_permission, kind, severity, title, body, link) "
            "VALUES (app.current_org(), 'mail.manage', 'mail.needs_reauth', 'warning', %(t)s, %(b)s, '/integrations')",
            {"t": f"Sign in again to {mb['email']}"[:300], "b": "KoshAI can no longer read this mailbox, so new bills are not arriving."})
        return {**counts, "needs_reauth": True}
    except AppError as exc:
        await tx.execute("UPDATE mailboxes SET last_error = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"e": exc.message[:500], "i": mailbox_id})
        log.info("mail.sync_stopped", code=exc.code)
        return {**counts, "error": exc.code}
    if counts["financial"] or counts["invalid"]:
        await tx.audit("mail.account_synced", "mailbox", mailbox_id,
                       {"financial": counts["financial"], "invalid": counts["invalid"]})
    if more:
        await tx.enqueue(SYNC_JOB, {"mailbox_id": str(mailbox_id)}, dedupe_key=f"{mailbox_id}:{uuid.uuid4().hex[:8]}",
                         delay_seconds=2, max_attempts=3)
    return {**counts, "more": more}
