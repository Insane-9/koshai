"""Mail service: mailboxes, the in-memory privacy gate pipeline, BEC quarantine, IMAP polling.

Pipeline for one message (``deliver``):

1. Parse the raw MIME in memory (``mime.parse``).
2. Classify in memory (rules; Prism when available). **Non-financial: increment the mailbox's
   counter and return. Nothing else about the message is written anywhere** — no row, no audit
   entry, no event, no log line with its content.
3. Financial: one transaction records the metadata (de-duplicated by Message-ID hash), raises
   BEC signals (security event; ``mail.bank_change_detected`` → commerce freezes the vendor) and
   puts non-document attachments through the storage sandbox (EICAR etc. are quarantined).
4. Outside that transaction, clean mail becomes capture drafts (source ``email``); documents go
   through ``capture.ingest_document``. Both are idempotent on a client id derived from the
   message, so a provider retry of a half-finished delivery completes it instead of duplicating.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

import structlog
from pydantic import BaseModel, EmailStr, Field, SecretStr, field_validator

from koshai.core import filesafety, storage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Forbidden, Invalid, NotFound, RateLimited, Unavailable
from koshai.modules.mail import mime, privacy_gate, providers

log = structlog.get_logger("mail")

RELAY_WINDOW_SECONDS = 300
RELAY_RATE_PER_MINUTE = 240
SIGNATURE_HEADER = "X-Kosh-Signature"
TIMESTAMP_HEADER = "X-Kosh-Timestamp"
MAILBOX_HEADER = "X-Kosh-Mailbox"

_MESSAGE_COLUMNS = (
    "id, mailbox_id, source, sender_domain, sender_masked, subject, received_at, classification, classifier, "
    "auth_spf, auth_dkim, auth_dmarc, spoof_reasons, bec_flagged, bank_change, lookalike_of, lookalike_score, "
    "attachment_count, quarantined_count, capture_draft_id, status, reviewed_by, reviewed_at, review_note, created_at")
_MAILBOX_COLUMNS = (
    "id, provider, email, status, authserv_id, dropped_non_financial, financial_count, last_synced_at, last_error, "
    "imap_last_uid, (credentials_enc IS NOT NULL) AS has_credentials, (inbound_secret_enc IS NOT NULL) AS has_relay_secret, "
    "label, (oauth_token_enc IS NOT NULL) AS signed_in, created_by, created_at, updated_at")
_AUTH_FAIL = {"fail", "softfail", "permerror"}
_HOST = re.compile(r"^(?=.{1,253}$)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")


class Quarantined(Unavailable):
    code = "integrations_quarantined"


# ---------------------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------------------
class ImapIn(BaseModel):
    host: str = Field(min_length=3, max_length=253)
    port: int = Field(default=993, ge=1, le=65535)
    username: str = Field(min_length=1, max_length=254)
    password: SecretStr = Field(min_length=1, max_length=1024)
    folder: str = Field(default="INBOX", min_length=1, max_length=120, pattern=r"^[\w ./\[\]-]+$")

    @field_validator("host")
    @classmethod
    def _public_host(cls, value: str) -> str:
        host = value.strip().lower().rstrip(".")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            if not _HOST.match(host) or host in ("localhost",) or host.endswith((".local", ".internal", ".localhost")):
                raise ValueError("Enter the mail server's public host name.") from None
            return host
        if not ip.is_global:
            raise ValueError("Private, loopback and link-local addresses are not allowed.")
        return host


class MailboxIn(BaseModel):
    provider: Literal["manual_relay", "imap"] = "manual_relay"  # Gmail and Microsoft 365 connect by signing in
    email: EmailStr
    label: str | None = Field(default=None, min_length=1, max_length=80)
    authserv_id: str | None = Field(default=None, min_length=1, max_length=253, pattern=r"^[A-Za-z0-9.-]+$")
    imap: ImapIn | None = None


class MailboxPatch(BaseModel):
    status: Literal["active", "paused"] | None = None
    authserv_id: str | None = Field(default=None, min_length=1, max_length=253, pattern=r"^[A-Za-z0-9.-]+$")
    clear_authserv_id: bool = False
    label: str | None = Field(default=None, max_length=80, description="An empty text removes it")


class ManualMailIn(BaseModel):
    mailbox_id: uuid.UUID
    mime: str = Field(min_length=10, max_length=mime.MAX_MIME_BYTES)


class ReviewIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)


# ---------------------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------------------
def _paged(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = int(rows[0].pop("total")) if rows else 0
    for row in rows[1:]:
        row.pop("total", None)
    return {"items": rows, "total": total}


async def integrations_quarantined(tx: Tx) -> bool:
    """True while trust has quarantined the workspace's integrations (audit/trust module optional)."""
    if not await tx.fetch_val("SELECT to_regclass('public.containment_actions') IS NOT NULL"):
        return False
    last = await tx.fetch_val(
        "SELECT action FROM containment_actions WHERE org_id = app.current_org() "
        "AND action IN ('quarantine_connectors', 'release_connectors') ORDER BY id DESC LIMIT 1")
    return last == "quarantine_connectors"


async def _known_vendor_domains(tx: Tx) -> dict[str, list[uuid.UUID]]:
    try:
        from koshai.modules.commerce import parties
    except ImportError:
        return {}
    return await parties.known_vendor_domains(tx)


def _capture() -> Any | None:
    try:
        from koshai.modules.capture import config, ingest
    except ImportError:
        return None
    return ingest if hasattr(ingest, "ingest_document") and hasattr(config, "DOCUMENT_TYPES") else None


def _capture_document_types() -> frozenset[str]:
    try:
        from koshai.modules.capture import config
    except ImportError:
        return frozenset()
    return frozenset(config.DOCUMENT_TYPES)


def _capture_text_limit() -> int:
    try:
        from koshai.modules.capture import config
    except ImportError:
        return 2000
    return int(config.MAX_TEXT_CHARS)


def sign(secret: str, timestamp: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------------------
# Mailboxes
# ---------------------------------------------------------------------------------------
async def create_mailbox(c: Container, tx: Tx, p: Principal, body: MailboxIn) -> dict[str, Any]:
    cipher = await c.keyring.cipher(tx)
    secret: str | None = None
    secret_enc: bytes | None = None
    creds_enc: bytes | None = None
    if body.provider == "manual_relay":
        if body.imap is not None:
            raise Invalid("A relay mailbox does not take IMAP settings.", code="unexpected_imap")
        secret = f"mrs_{secrets.token_urlsafe(32)}"
        secret_enc = cipher.encrypt("mailboxes.inbound_secret", secret)
    else:
        if body.imap is None:
            raise Invalid("IMAP host, username and password are required.", code="imap_required")
        creds = {"host": body.imap.host, "port": body.imap.port, "username": body.imap.username,
                 "password": body.imap.password.get_secret_value(), "folder": body.imap.folder}
        creds_enc = cipher.encrypt("mailboxes.credentials", json.dumps(creds))
    exists = await tx.fetch_val("SELECT status FROM mailboxes WHERE org_id = app.current_org() AND email = %(e)s",
                                {"e": str(body.email).lower()})
    if exists and exists != "disconnected":
        raise Conflict("That mailbox is already registered.", code="mailbox_exists")
    row = await tx.fetch_one(
        "INSERT INTO mailboxes (org_id, provider, email, inbound_secret_enc, credentials_enc, authserv_id, label, created_by) "  # noqa: S608 - constant column list
        "VALUES (app.current_org(), %(prov)s, %(em)s, %(sec)s, %(cred)s, %(asid)s, %(l)s, %(u)s) "
        "ON CONFLICT (org_id, email) DO UPDATE SET provider = EXCLUDED.provider, status = 'active', last_error = NULL, "
        " inbound_secret_enc = EXCLUDED.inbound_secret_enc, credentials_enc = EXCLUDED.credentials_enc, "
        " oauth_token_enc = NULL, sync_cursor = NULL, imap_last_uid = 0, imap_uidvalidity = NULL, "
        " authserv_id = EXCLUDED.authserv_id, label = coalesce(EXCLUDED.label, mailboxes.label), created_by = EXCLUDED.created_by "
        f"RETURNING {_MAILBOX_COLUMNS}",
        {"prov": body.provider, "em": str(body.email).lower(), "sec": secret_enc, "cred": creds_enc,
         "asid": body.authserv_id.lower() if body.authserv_id else None, "l": body.label, "u": p.user_id})
    assert row is not None
    if body.provider == "imap":
        from koshai.modules.mail.hooks import FETCH_JOB

        await tx.enqueue(FETCH_JOB, {"mailbox_id": str(row["id"])}, dedupe_key=str(row["id"]), max_attempts=3)
    await tx.audit("mail.mailbox_added", "mailbox", row["id"], {"provider": body.provider})
    out = dict(row)
    if secret is not None:
        out["inbound_secret"] = secret  # shown once; only the ciphertext is kept
        out["inbound_path"] = "/api/v1/inbound/email"
    return out


async def list_mailboxes(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(f"SELECT {_MAILBOX_COLUMNS} FROM mailboxes WHERE org_id = app.current_org() "  # noqa: S608
                              "ORDER BY created_at DESC")
    return {"items": rows, "total": len(rows)}


async def mailbox(tx: Tx, mailbox_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM mailboxes WHERE org_id = app.current_org() AND id = %(i)s"  # noqa: S608 - constant
                             + (" FOR UPDATE" if lock else ""), {"i": mailbox_id})
    if row is None:
        raise NotFound("Mailbox not found.")
    return row


async def update_mailbox(tx: Tx, p: Principal, mailbox_id: uuid.UUID, body: MailboxPatch) -> dict[str, Any]:
    mb = await mailbox(tx, mailbox_id)
    status = body.status or mb["status"]
    if body.status == "active" and mb["status"] == "needs_reauth":
        raise Conflict("Update the mailbox login first.", code="mailbox_needs_reauth")
    if mb["status"] == "disconnected" and body.status:
        raise Conflict("Connect this mailbox again first.", code="mailbox_disconnected")
    label = mb["label"] if body.label is None else (body.label.strip() or None)
    authserv = None if body.clear_authserv_id else (body.authserv_id.lower() if body.authserv_id else mb["authserv_id"])
    row = await tx.fetch_one(
        "UPDATE mailboxes SET status = %(s)s, authserv_id = %(a)s, label = %(l)s WHERE org_id = app.current_org() AND id = %(i)s "  # noqa: S608 - constant column list
        f"RETURNING {_MAILBOX_COLUMNS}", {"s": status, "a": authserv, "l": label, "i": mailbox_id})
    await tx.audit("mail.mailbox_updated", "mailbox", mailbox_id,
                   {"status": status, "authserv_id_set": authserv is not None})
    assert row is not None
    return row


async def rotate_relay_secret(c: Container, tx: Tx, p: Principal, mailbox_id: uuid.UUID) -> dict[str, Any]:
    mb = await mailbox(tx, mailbox_id)
    if mb["provider"] != "manual_relay":
        raise Conflict("Only relay mailboxes have a signing secret.", code="not_a_relay_mailbox")
    secret = f"mrs_{secrets.token_urlsafe(32)}"
    cipher = await c.keyring.cipher(tx)
    await tx.execute("UPDATE mailboxes SET inbound_secret_enc = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": cipher.encrypt("mailboxes.inbound_secret", secret), "i": mailbox_id})
    await tx.audit("mail.relay_secret_rotated", "mailbox", mailbox_id, {})
    return {"id": mailbox_id, "inbound_secret": secret}


async def set_imap_credentials(c: Container, tx: Tx, p: Principal, mailbox_id: uuid.UUID, body: ImapIn) -> dict[str, Any]:
    mb = await mailbox(tx, mailbox_id)
    if mb["provider"] != "imap":
        raise Conflict("Only IMAP mailboxes take a login.", code="not_an_imap_mailbox")
    cipher = await c.keyring.cipher(tx)
    creds = {"host": body.host, "port": body.port, "username": body.username,
             "password": body.password.get_secret_value(), "folder": body.folder}
    row = await tx.fetch_one(
        "UPDATE mailboxes SET credentials_enc = %(c)s, status = 'active', last_error = NULL "  # noqa: S608 - constant column list
        f"WHERE org_id = app.current_org() AND id = %(i)s RETURNING {_MAILBOX_COLUMNS}",
        {"c": cipher.encrypt("mailboxes.credentials", json.dumps(creds)), "i": mailbox_id})
    await tx.audit("mail.imap_credentials_set", "mailbox", mailbox_id, {"host": body.host})
    assert row is not None
    return row


async def list_messages(tx: Tx, *, limit: int = 50, offset: int = 0, status: str | None = None) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT {_MESSAGE_COLUMNS}, count(*) OVER () AS total FROM mail_messages "  # noqa: S608
        "WHERE org_id = app.current_org() AND (%(s)s::text IS NULL OR status = %(s)s) "
        "ORDER BY received_at DESC LIMIT %(l)s OFFSET %(o)s",
        {"s": status, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    return _paged(rows)


async def get_message(tx: Tx, message_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(f"SELECT {_MESSAGE_COLUMNS} FROM mail_messages "  # noqa: S608
                             "WHERE org_id = app.current_org() AND id = %(i)s", {"i": message_id})
    if row is None:
        raise NotFound("Message not found.")
    attachments = await tx.fetch_all(
        "SELECT id, position, filename, mime, size_bytes, encode(sha256, 'hex') AS sha256, status, reasons, object_id, "
        "capture_draft_id, created_at FROM mail_attachments WHERE org_id = app.current_org() AND message_id = %(i)s "
        "ORDER BY position", {"i": message_id})
    return {**row, "attachments": attachments}


async def review_message(tx: Tx, p: Principal, message_id: uuid.UUID, body: ReviewIn) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE mail_messages SET status = 'reviewed', reviewed_by = %(u)s, reviewed_at = now(), review_note = %(n)s "
        "WHERE org_id = app.current_org() AND id = %(i)s AND status IN ('quarantined_bec', 'needs_review') "
        "RETURNING id", {"u": p.user_id, "n": body.note, "i": message_id})
    if row is None:
        await get_message(tx, message_id)  # 404 when missing
        raise Conflict("Only quarantined or needs-review messages can be marked reviewed.", code="not_reviewable")
    await tx.audit("mail.message_reviewed", "mail_message", message_id, {"note_chars": len(body.note)})
    return await get_message(tx, message_id)


async def stats(tx: Tx) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT coalesce(sum(dropped_non_financial), 0)::bigint AS dropped_non_financial, "
        "coalesce(sum(financial_count), 0)::bigint AS financial FROM mailboxes WHERE org_id = app.current_org()")
    quarantined = await tx.fetch_val(
        "SELECT count(*) FROM mail_messages WHERE org_id = app.current_org() AND status = 'quarantined_bec'")
    return {**(row or {}), "quarantined_bec": quarantined}


# ---------------------------------------------------------------------------------------
# The pipeline
# ---------------------------------------------------------------------------------------
@dataclass(slots=True)
class Assessment:
    auth: mime.AuthResults
    lookalike: privacy_gate.Lookalike
    reasons: list[str] = field(default_factory=list)
    bec: bool = False
    vendor_id: uuid.UUID | None = None


def assess(parsed: mime.ParsedMail, verdict: privacy_gate.Classification, known: dict[str, list[uuid.UUID]],
           authserv_id: str | None) -> Assessment:
    auth = mime.parse_auth_results(parsed.auth_header_values, authserv_id=authserv_id)
    reasons: list[str] = []
    if auth.spf in _AUTH_FAIL:
        reasons.append(f"spf_{auth.spf}")
    if auth.dkim in {"fail", "permerror"}:
        reasons.append(f"dkim_{auth.dkim}")
    if auth.dmarc in _AUTH_FAIL or auth.dmarc == "fail":
        reasons.append(f"dmarc_{auth.dmarc}")
    if auth.dkim == "pass" and not any(mime.aligned(d, parsed.from_domain) for d in auth.dkim_domains):
        reasons.append("dkim_not_aligned")
    if (auth.spf, auth.dkim, auth.dmarc) == ("none", "none", "none"):
        reasons.append("no_authentication_results")
    if parsed.reply_to_domain and not mime.aligned(parsed.reply_to_domain, parsed.from_domain):
        reasons.append("reply_to_differs")
    domains = list(known)
    look = privacy_gate.lookalike(parsed.from_domain, domains)
    if parsed.reply_to_domain:
        reply_look = privacy_gate.lookalike(parsed.reply_to_domain, domains)
        if reply_look.score > look.score:
            look = reply_look
    if look.score >= privacy_gate.LOOKALIKE_FLAG_SCORE:
        reasons.append(f"lookalike_of:{look.of}")
    if verdict.bank_change:
        reasons.append("bank_detail_change_requested")
    explicit_fail = auth.dmarc == "fail" or (auth.spf in _AUTH_FAIL and auth.dkim in {"fail", "permerror"})
    bec = verdict.bank_change or look.score >= privacy_gate.LOOKALIKE_FLAG_SCORE or explicit_fail
    vendor_id: uuid.UUID | None = None
    own = known.get(parsed.from_domain) or []
    if len(own) == 1:
        vendor_id = own[0]
    elif look.of and look.score >= privacy_gate.LOOKALIKE_FLAG_SCORE and len(known.get(look.of) or []) == 1:
        vendor_id = known[look.of][0]  # the vendor being imitated: freeze it until a human checks
    return Assessment(auth, look, reasons, bec, vendor_id)


def _owner_principal(org_id: uuid.UUID, user_id: uuid.UUID) -> Principal:
    """Drafts from email are attributed to the person who connected the mailbox."""
    return Principal(user_id=user_id, email="", full_name="Mail intake", org_id=org_id, org_status="active",
                     permissions=frozenset({"capture.create"}))


async def deliver(c: Container, org_id: uuid.UUID, mailbox_id: uuid.UUID, raw: bytes, *,
                  source: Literal["relay", "imap", "manual", "push", "sync"],
                  actor: Principal | None = None) -> dict[str, Any]:
    parsed = mime.parse(raw)
    user_id = actor.user_id if actor else None
    actor_kind = actor.actor_kind if actor else ("webhook" if source in ("relay", "push") else "system")
    msg_hash = parsed.message_hash

    async with c.db.tenant(org_id, user_id, actor_kind=actor_kind) as tx:
        mb = await mailbox(tx, mailbox_id)
        if mb["status"] != "active":
            raise Conflict("This mailbox is paused.", code="mailbox_paused")
        if await integrations_quarantined(tx):
            raise Quarantined("Integrations are quarantined for this workspace. Deliveries resume after release.")
        known = await _known_vendor_domains(tx)
        owner_ok = bool(mb["created_by"]) and bool(await tx.fetch_val(
            "SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s AND status = 'active'",
            {"u": mb["created_by"]}))
        existing = await tx.fetch_one(
            f"SELECT {_MESSAGE_COLUMNS} FROM mail_messages WHERE org_id = app.current_org() "  # noqa: S608
            "AND mailbox_id = %(m)s AND message_id_hash = %(h)s", {"m": mailbox_id, "h": msg_hash})
    if existing is not None and existing["status"] != "processing":
        return {"stored": True, "duplicate": True, "message": existing}

    names = [a.filename for a in parsed.attachments]
    rules = privacy_gate.classify(parsed.subject, parsed.body, attachment_names=names,
                                  list_unsubscribe=parsed.list_unsubscribe)
    verdict = await privacy_gate.classify_with_model(c.ai, parsed.subject, parsed.body, rules)

    if not verdict.is_financial and existing is None:
        async with c.db.tenant(org_id, user_id, actor_kind=actor_kind) as tx:
            await tx.execute(
                "UPDATE mailboxes SET dropped_non_financial = dropped_non_financial + 1, last_synced_at = now() "
                "WHERE org_id = app.current_org() AND id = %(i)s", {"i": mailbox_id})
        return {"stored": False, "duplicate": False, "reason": "non_financial_dropped_in_memory"}

    check = assess(parsed, verdict, known, mb["authserv_id"])
    ingest = _capture() if owner_ok else None
    doc_types = _capture_document_types()
    pending_docs: list[tuple[int, mime.Attachment]] = []

    async with c.db.tenant(org_id, user_id, actor_kind=actor_kind) as tx:
        status = "quarantined_bec" if check.bec else ("processing" if ingest is not None else "needs_review")
        row = await tx.fetch_one(
            "INSERT INTO mail_messages (org_id, mailbox_id, message_id_hash, source, sender_domain, sender_masked, "  # noqa: S608 - constant column list
            " subject, received_at, classification, classifier, auth_spf, auth_dkim, auth_dmarc, spoof_reasons, "
            " bec_flagged, bank_change, lookalike_of, lookalike_score, attachment_count, status) "
            "VALUES (app.current_org(), %(mb)s, %(h)s, %(src)s, %(dom)s, %(sm)s, %(sub)s, LEAST(COALESCE(%(sent)s, now()), now()), %(cls)s, %(clf)s, "
            " %(spf)s, %(dkim)s, %(dmarc)s, %(sr)s, %(bec)s, %(bank)s, %(lk)s, %(lks)s, %(ac)s, %(st)s) "
            f"ON CONFLICT (org_id, mailbox_id, message_id_hash) DO NOTHING RETURNING {_MESSAGE_COLUMNS}",
            {"mb": mailbox_id, "h": msg_hash, "sent": parsed.sent_at, "src": source, "dom": parsed.from_domain,
             "sm": privacy_gate.mask_email(parsed.from_address), "sub": parsed.subject or "(no subject)",
             "cls": verdict.category or "payment", "clf": verdict.classifier, "spf": check.auth.spf,
             "dkim": check.auth.dkim, "dmarc": check.auth.dmarc, "sr": J(check.reasons), "bec": check.bec,
             "bank": verdict.bank_change, "lk": check.lookalike.of if check.lookalike.score else None,
             "lks": check.lookalike.score, "ac": len(parsed.attachments), "st": status})
        fresh = row is not None
        if row is None:
            row = await tx.fetch_one(
                f"SELECT {_MESSAGE_COLUMNS} FROM mail_messages WHERE org_id = app.current_org() "  # noqa: S608
                "AND mailbox_id = %(m)s AND message_id_hash = %(h)s FOR UPDATE", {"m": mailbox_id, "h": msg_hash})
            assert row is not None
            if row["status"] != "processing":
                return {"stored": True, "duplicate": True, "message": row}
        message_id = row["id"]
        if fresh:
            await tx.execute(
                "UPDATE mailboxes SET financial_count = financial_count + 1, last_synced_at = now() "
                "WHERE org_id = app.current_org() AND id = %(i)s", {"i": mailbox_id})
            await tx.audit("mail.message_received", "mail_message", message_id,
                           {"classification": row["classification"], "classifier": verdict.classifier,
                            "bec_flagged": check.bec, "source": source, "attachments": len(parsed.attachments)})
            if check.bec:
                await tx.execute(
                    "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
                    "VALUES (app.current_org(), 'bec_suspected', 'high', %(u)s, %(d)s)",
                    {"u": user_id, "d": J({"mail_message_id": str(message_id), "sender_domain": parsed.from_domain,
                                           "reasons": check.reasons, "lookalike_score": check.lookalike.score})})
            if verdict.bank_change:
                await tx.emit("mail.bank_change_detected", {
                    "vendor_id": str(check.vendor_id) if check.vendor_id else None,
                    "sender_email": parsed.from_address, "sender_domain": parsed.from_domain,
                    "evidence": {"mail_message_id": str(message_id), "reasons": check.reasons,
                                 "lookalike_of": check.lookalike.of, "lookalike_score": check.lookalike.score,
                                 "spf": check.auth.spf, "dkim": check.auth.dkim, "dmarc": check.auth.dmarc}})
        done = {r["position"] for r in await tx.fetch_all(
            "SELECT position FROM mail_attachments WHERE org_id = app.current_org() AND message_id = %(m)s",
            {"m": message_id})}
        quarantined = 0
        for position, att in enumerate(parsed.attachments):
            if position in done:
                continue
            sniffed = filesafety.sniff(att.data)
            if ingest is not None and not check.bec and sniffed in doc_types:
                pending_docs.append((position, att))
                continue
            quarantined += await _store_attachment(c, tx, message_id, position, att, sniffed)
        if quarantined:
            await tx.execute("UPDATE mail_messages SET quarantined_count = quarantined_count + %(q)s "
                             "WHERE org_id = app.current_org() AND id = %(i)s", {"q": quarantined, "i": message_id})

    if row["status"] != "processing" or ingest is None:
        return await _result(c, org_id, message_id, fresh)

    principal = _owner_principal(org_id, mb["created_by"])
    stem = f"mail-{msg_hash.hex()[:24]}"
    outcomes: list[tuple[int, mime.Attachment, str, uuid.UUID | None, uuid.UUID | None, list[str]]] = []
    for position, att in pending_docs:
        try:
            draft, _ = await ingest.ingest_document(c, principal, att.data, filename=att.filename,
                                                    client_id=f"{stem}-a{position}", source="email")
        except storage.UnsafeUpload as exc:
            reasons = list((exc.details or {}).get("reasons") or [exc.message])
            outcomes.append((position, att, "quarantined", None, None, reasons))
        except AppError as exc:
            outcomes.append((position, att, "skipped", None, None, [exc.message[:200]]))
        else:
            outcomes.append((position, att, "draft", draft.get("document_object_id"), draft["id"], []))
    first_draft = next((o[4] for o in outcomes if o[4] is not None), None)
    if first_draft is None:
        limit = _capture_text_limit()
        text = f"Email from {parsed.from_domain}: {parsed.subject}\n{parsed.body}".strip()[:limit]
        try:
            draft, _ = await ingest.ingest_text(c, principal, text, client_id=stem, source="email")
            first_draft = draft["id"]
        except AppError as exc:
            log.info("mail.text_draft_failed", code=exc.code)

    async with c.db.tenant(org_id, user_id, actor_kind=actor_kind) as tx:
        quarantined = 0
        for position, att, state, object_id, draft_id, reasons in outcomes:
            quarantined += state == "quarantined"
            await tx.execute(
                "INSERT INTO mail_attachments (org_id, message_id, position, filename, mime, size_bytes, sha256, status, "
                " reasons, object_id, capture_draft_id) VALUES (app.current_org(), %(m)s, %(p)s, %(f)s, %(t)s, %(s)s, "
                " %(h)s, %(st)s, %(r)s, %(o)s, %(d)s) ON CONFLICT (org_id, message_id, position) DO NOTHING",
                {"m": message_id, "p": position, "f": storage.clean_filename(att.filename),
                 "t": filesafety.sniff(att.data)[:100], "s": len(att.data), "h": hashlib.sha256(att.data).digest(),
                 "st": state, "r": J(reasons), "o": object_id, "d": draft_id})
        await tx.execute(
            "UPDATE mail_messages SET status = %(st)s, capture_draft_id = coalesce(capture_draft_id, %(d)s), "
            "quarantined_count = quarantined_count + %(q)s WHERE org_id = app.current_org() AND id = %(i)s",
            {"st": "processed" if first_draft else "needs_review", "d": first_draft, "q": quarantined, "i": message_id})
        await tx.audit("mail.message_processed", "mail_message", message_id,
                       {"capture_draft_id": str(first_draft) if first_draft else None,
                        "documents": sum(1 for o in outcomes if o[2] == "draft"), "quarantined": quarantined})
    return await _result(c, org_id, message_id, fresh)


async def _store_attachment(c: Container, tx: Tx, message_id: uuid.UUID, position: int, att: mime.Attachment,
                            sniffed: str) -> int:
    """Sandbox + encrypted storage for an attachment that is not becoming a capture draft. Returns 1 if quarantined."""
    status, reasons, object_id = "stored", [], None
    try:
        obj = await storage.put(c, tx, att.data, filename=att.filename, purpose="mail_attachment")
        object_id = obj["id"]
    except storage.UnsafeUpload as exc:  # storage already recorded the security event; bytes are discarded
        status, reasons = "quarantined", list((exc.details or {}).get("reasons") or [exc.message])
    await tx.execute(
        "INSERT INTO mail_attachments (org_id, message_id, position, filename, mime, size_bytes, sha256, status, reasons, "
        " object_id) VALUES (app.current_org(), %(m)s, %(p)s, %(f)s, %(t)s, %(s)s, %(h)s, %(st)s, %(r)s, %(o)s) "
        "ON CONFLICT (org_id, message_id, position) DO NOTHING",
        {"m": message_id, "p": position, "f": storage.clean_filename(att.filename), "t": sniffed[:100],
         "s": len(att.data), "h": hashlib.sha256(att.data).digest(), "st": status, "r": J(reasons), "o": object_id})
    return 1 if status == "quarantined" else 0


async def _result(c: Container, org_id: uuid.UUID, message_id: uuid.UUID, fresh: bool) -> dict[str, Any]:
    async with c.db.tenant(org_id, actor_kind="system") as tx:
        message = await get_message(tx, message_id)
    return {"stored": True, "duplicate": not fresh, "message": message}


# ---------------------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------------------
_SEEN: dict[str, float] = {}  # signature -> expiry (process-local, in memory only)


def _seen_recently(signature: str) -> bool:
    now = time.monotonic()
    if len(_SEEN) > 10_000:
        for key in [k for k, v in _SEEN.items() if v < now]:
            del _SEEN[key]
    expiry = _SEEN.get(signature)
    return expiry is not None and expiry > now


def _remember(signature: str) -> None:
    _SEEN[signature] = time.monotonic() + RELAY_WINDOW_SECONDS * 2


async def _record_rejection(c: Container, org_id: uuid.UUID, mailbox_id: uuid.UUID, reason: str) -> None:
    async with c.db.tenant(org_id, actor_kind="webhook") as tx:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, detail) "
            "VALUES (app.current_org(), 'webhook_rejected', 'medium', %(d)s)",
            {"d": J({"channel": "mail_relay", "mailbox_id": str(mailbox_id), "reason": reason})})


async def receive_relay(c: Container, *, mailbox_header: str | None, timestamp_header: str | None,
                        signature_header: str | None, raw: bytes) -> dict[str, Any]:
    """``POST /inbound/email``: verify, then (and only then) parse and process."""
    if not mailbox_header or not timestamp_header or not signature_header:
        raise Forbidden("Missing mailbox, timestamp or signature header.", code="webhook_unsigned")
    try:
        mailbox_id = uuid.UUID(mailbox_header.strip())
        ts = int(timestamp_header.strip())
    except ValueError as exc:
        raise Forbidden("Malformed mailbox or timestamp header.", code="webhook_unsigned") from exc
    if abs(int(time.time()) - ts) > RELAY_WINDOW_SECONDS:
        raise Forbidden("Timestamp outside the replay window.", code="webhook_stale")
    allowed, _ = await c.limiter.hit(f"mail-relay:{mailbox_id}", RELAY_RATE_PER_MINUTE, 60)
    if not allowed:
        raise RateLimited("Too many deliveries for this mailbox.")
    async with c.db.system() as stx:
        org_id = await stx.fetch_val("SELECT app.mailbox_org(%(i)s)", {"i": mailbox_id})
    if org_id is None:
        raise Forbidden("Unknown mailbox.", code="webhook_rejected")
    async with c.db.tenant(org_id, actor_kind="webhook") as tx:
        mb = await mailbox(tx, mailbox_id)
        secret: str | None = None
        if mb["provider"] == "manual_relay" and mb["inbound_secret_enc"] is not None:
            secret = (await c.keyring.cipher(tx)).decrypt("mailboxes.inbound_secret", mb["inbound_secret_enc"])
    provided = signature_header.strip().removeprefix("sha256=")
    expected = sign(secret, str(ts), raw) if secret else None
    if expected is None or not hmac.compare_digest(expected, provided):
        await _record_rejection(c, org_id, mailbox_id, "bad_signature")
        raise Forbidden("Invalid signature.", code="webhook_rejected")
    # An exact replay of a successfully processed signed request is answered without re-processing
    # (financial mail is also de-duplicated by Message-ID; this stops a replay inflating the counter).
    if _seen_recently(provided):
        return {"accepted": True, "duplicate": True}
    result = await deliver(c, org_id, mailbox_id, raw, source="relay")
    _remember(provided)
    out: dict[str, Any] = {"accepted": True, "stored": result["stored"], "duplicate": result["duplicate"]}
    if result["stored"]:
        out["message_id"] = str(result["message"]["id"])
        out["status"] = result["message"]["status"]
    return out


async def ingest_manual(c: Container, p: Principal, body: ManualMailIn) -> dict[str, Any]:
    """A signed-in person uploads a raw message (an .eml file's contents)."""
    assert p.org_id is not None
    async with c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind) as tx:
        await mailbox(tx, body.mailbox_id)
    return await deliver(c, p.org_id, body.mailbox_id, body.mime.encode("utf-8", "surrogateescape"),
                         source="manual", actor=p)


async def poll_imap(c: Container, tx: Tx, mailbox_id: uuid.UUID) -> dict[str, Any]:
    """Fetch new messages for one IMAP mailbox. Runs as a job; each message is processed in its own transactions."""
    mb = await tx.fetch_one("SELECT * FROM mailboxes WHERE org_id = app.current_org() AND id = %(i)s",
                            {"i": mailbox_id})
    if mb is None or mb["provider"] != "imap" or mb["status"] != "active" or mb["credentials_enc"] is None:
        return {"skipped": True}
    if await integrations_quarantined(tx):
        return {"skipped": True, "reason": "quarantined"}
    org_id = tx.ctx.org_id
    assert org_id is not None
    creds = json.loads((await c.keyring.cipher(tx)).decrypt("mailboxes.credentials", mb["credentials_enc"]) or "{}")
    try:
        fetched = await providers.imap_fetch(creds, last_uid=int(mb["imap_last_uid"] or 0),
                                             uidvalidity=mb["imap_uidvalidity"])
    except providers.ProviderAuthFailed:
        await tx.execute("UPDATE mailboxes SET status = 'needs_reauth', last_error = %(e)s "
                         "WHERE org_id = app.current_org() AND id = %(i)s",
                         {"e": "The mail server refused the stored login.", "i": mailbox_id})
        await tx.audit("mail.mailbox_needs_reauth", "mailbox", mailbox_id, {})
        return {"needs_reauth": True}
    except (OSError, TimeoutError, AppError) as exc:
        await tx.execute("UPDATE mailboxes SET last_error = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
                         {"e": f"Mail server unavailable ({type(exc).__name__}).", "i": mailbox_id})
        return {"error": True}
    last_uid = int(mb["imap_last_uid"] or 0) if fetched.uidvalidity == mb["imap_uidvalidity"] else 0
    counts = {"fetched": 0, "financial": 0, "dropped": 0, "invalid": 0}
    error: str | None = None
    for item in fetched.messages:
        try:
            result = await deliver(c, org_id, mailbox_id, item.raw, source="imap")
        except Invalid:
            counts["invalid"] += 1
        except Exception as exc:
            error = f"Processing stopped ({type(exc).__name__})."
            break
        else:
            counts["financial" if result["stored"] else "dropped"] += 1
        counts["fetched"] += 1
        last_uid = max(last_uid, item.uid)
    await tx.execute(
        "UPDATE mailboxes SET imap_last_uid = %(u)s, imap_uidvalidity = %(v)s, last_synced_at = now(), "
        "last_error = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"u": last_uid, "v": fetched.uidvalidity, "e": error, "i": mailbox_id})
    # Only financial outcomes are audited: a dropped message leaves nothing but the mailbox counter.
    await tx.audit("mail.imap_polled", "mailbox", mailbox_id,
                   {"financial": counts["financial"], "invalid": counts["invalid"], "error": error is not None})
    return {**counts, "last_uid": last_uid}
