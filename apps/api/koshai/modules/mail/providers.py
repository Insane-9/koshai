"""Where mail comes from.

* ``manual_relay`` — a mail provider (SES, Postmark, Mailgun, a forwarding rule…) POSTs the raw
  MIME to ``/api/v1/inbound/email``, HMAC-signed with the mailbox's relay secret.
* ``imap`` — the ``mail.imap_poll`` job fetches new messages over IMAPS with stored credentials.
* ``gmail`` / ``microsoft365`` — the person signs in with Google or Microsoft and new mail is pulled every
  few minutes (``accounts.py``). Their push notifications (Google Pub/Sub, Graph subscriptions) would need a
  public address and are not used; ``/hooks/mail/{provider}`` refuses rather than pretend.
"""

from __future__ import annotations

import asyncio
import contextlib
import imaplib
import re
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from koshai.core.errors import AppError

FETCH_LIMIT = 25
IMAP_TIMEOUT_SECONDS = 30


class ProviderNotConfigured(AppError):
    status, code = 503, "mail_provider_not_configured"


class ProviderAuthFailed(AppError):
    status, code = 409, "mail_provider_reauth"


@dataclass(slots=True)
class FetchedMessage:
    uid: int
    raw: bytes


@dataclass(slots=True)
class FetchResult:
    uidvalidity: int | None
    messages: list[FetchedMessage]


class PushProvider(Protocol):
    name: str

    async def handle_push(self, headers: dict[str, str], body: bytes) -> list[bytes]: ...


class _UnconfiguredPush:
    def __init__(self, name: str, label: str) -> None:
        self.name = name
        self.label = label

    def _refuse(self) -> ProviderNotConfigured:
        return ProviderNotConfigured(
            f"{self.label} push notifications are not used here. Connected mailboxes are read every few minutes.")

    async def handle_push(self, headers: dict[str, str], body: bytes) -> list[bytes]:
        raise self._refuse()


PUSH_PROVIDERS: dict[str, PushProvider] = {
    "gmail": _UnconfiguredPush("gmail", "Gmail"),
    "microsoft365": _UnconfiguredPush("microsoft365", "Microsoft 365"),
}


def push_provider(name: str) -> PushProvider:
    provider = PUSH_PROVIDERS.get(name)
    if provider is None:
        raise ProviderNotConfigured(f"Unknown mail provider {name}.")
    return provider


# ---------------------------------------------------------------------------------------
# IMAP
# ---------------------------------------------------------------------------------------
class ImapClient(Protocol):
    def login(self, user: str, password: str) -> Any: ...
    def select(self, mailbox: str = ..., readonly: bool = ...) -> Any: ...
    def response(self, code: str) -> Any: ...
    def uid(self, command: str, *args: Any) -> Any: ...
    def logout(self) -> Any: ...


def _default_factory(host: str, port: int) -> ImapClient:
    context = ssl.create_default_context()
    return imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=IMAP_TIMEOUT_SECONDS)


# Tests replace this with a fake; production connects with verified TLS.
imap_factory: Callable[[str, int], ImapClient] = _default_factory

_UIDVALIDITY = re.compile(rb"UIDVALIDITY\s+(\d+)")


def _fetch_sync(creds: dict[str, Any], *, last_uid: int, uidvalidity: int | None) -> FetchResult:
    client = imap_factory(str(creds["host"]), int(creds.get("port") or 993))
    try:
        try:
            client.login(str(creds["username"]), str(creds["password"]))
        except imaplib.IMAP4.error as exc:
            raise ProviderAuthFailed("The mail server refused the stored login.") from exc
        status, _ = client.select(str(creds.get("folder") or "INBOX"), readonly=True)
        if status != "OK":
            raise AppError("The mail folder could not be opened.", code="mail_folder_unavailable", status=502)
        current_validity: int | None = None
        _, data = client.response("UIDVALIDITY")
        for item in data or []:
            if isinstance(item, bytes):
                found = _UIDVALIDITY.search(item) or re.match(rb"(\d+)", item)
                if found:
                    current_validity = int(found.group(1))
        start = last_uid + 1
        if uidvalidity is not None and current_validity is not None and current_validity != uidvalidity:
            start = 1  # the server renumbered the folder; message-id de-duplication absorbs re-fetches
        status, data = client.uid("SEARCH", None, f"UID {start}:*")
        uids = sorted({int(u) for u in (data[0].split() if data and data[0] else []) if int(u) >= start})
        messages: list[FetchedMessage] = []
        for uid in uids[:FETCH_LIMIT]:
            status, parts = client.uid("FETCH", str(uid), "(BODY.PEEK[])")
            if status != "OK":
                continue
            for part in parts or []:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], bytes):
                    messages.append(FetchedMessage(uid, part[1]))
                    break
        return FetchResult(current_validity, messages)
    finally:
        with contextlib.suppress(Exception):  # best-effort goodbye
            client.logout()


async def imap_fetch(creds: dict[str, Any], *, last_uid: int, uidvalidity: int | None) -> FetchResult:
    return await asyncio.wait_for(
        asyncio.to_thread(_fetch_sync, creds, last_uid=last_uid, uidvalidity=uidvalidity),
        IMAP_TIMEOUT_SECONDS + 5)
