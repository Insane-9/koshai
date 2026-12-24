"""E-signing.

``EsignProvider`` is the seam. Two implementations:

* ``InternalOtpProvider`` — a single-use, expiring signing link (only its SHA-256 is stored) plus
  an emailed one-time code. The signer has no account: the public flow resolves the token hash to
  a tenant through ``app.resolve_signing_token`` and then works inside an ordinary RLS-confined
  transaction with ``actor_kind = 'signer'``. Every state change needs the token AND a fresh
  OTP-derived grant.
* ``AadhaarEspProvider`` — adapter boundary for a licensed Aadhaar eSign Service Provider. It is
  ``not configured`` until credentials AND a vendor transport exist. KoshAI never accepts, stores
  or logs an Aadhaar number: the ESP collects it on its own pages and calls back with a result.

Failures that must leave a trace (wrong email, wrong code, expiry) commit first and raise after.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, Literal, Protocol

import structlog
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from koshai.core import security, storage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import (
    AppError,
    Forbidden,
    Invalid,
    NotFound,
    RateLimited,
    Unauthenticated,
    Unavailable,
)
from koshai.core.mailer import Mail
from koshai.modules.contracts import pdf, service
from koshai.modules.contracts import templates as T

log = structlog.get_logger("contracts.esign")

OTP_MINUTES = 10
OTP_MAX_ATTEMPTS = 5
OTP_MAX_SENDS = 8
GRANT_MINUTES = 15
MAX_MISMATCHES = 10
CONSENT_VERSION = "2026-12"
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
GENERIC_MISMATCH = "We could not verify those details. Use the email address this document was sent to."


def consent_text(name: str, title: str, reference: str, sha256_hex: str) -> str:
    return (f"I, {name}, have read \"{title}\" (reference {reference}, SHA-256 {sha256_hex}). I agree to its terms and "
            "I intend my typed name, confirmed by the one-time code sent to my email address, to be my electronic "
            "signature on it.")


class Gone(AppError):
    status, code = 410, "link_expired"


class EsignSettings(BaseSettings):
    """Read from KOSHAI_ESIGN_* so credentials can be added without touching the core settings."""

    model_config = SettingsConfigDict(env_prefix="KOSHAI_ESIGN_", env_file=".env", extra="ignore")

    aadhaar_esp_base_url: str | None = None
    aadhaar_esp_client_id: str | None = None
    aadhaar_esp_api_key: SecretStr | None = None
    aadhaar_esp_webhook_secret: SecretStr | None = None
    callback_window_seconds: int = 300


@lru_cache
def esign_settings() -> EsignSettings:
    return EsignSettings()


# ---- provider seam -----------------------------------------------------------------------------------------
class EsignProvider(Protocol):
    name: str

    def configured(self) -> bool: ...

    def require_configured(self) -> None: ...

    async def start(self, c: Container, tx: Tx, contract: dict[str, Any], *, expires_at: datetime,
                    sender: Principal) -> None:
        """Open a signing request for a contract that has just been marked sent (same transaction)."""
        ...


async def _open_request(tx: Tx, contract: dict[str, Any], provider: str, secret: str, expires_at: datetime,
                        sender: Principal, provider_ref: str | None = None) -> None:
    await tx.execute(
        "INSERT INTO contract_signing_requests (org_id, contract_id, provider, token_hash, document_sha256, expires_at, "
        " provider_ref, created_by) VALUES (app.current_org(), %(c)s, %(p)s, %(h)s, decode(%(d)s, 'hex'), %(e)s, %(r)s, %(u)s)",
        {"c": contract["id"], "p": provider, "h": security.token_digest(secret), "d": contract["pdf_sha256"],
         "e": expires_at, "r": provider_ref, "u": sender.user_id})


class InternalOtpProvider:
    name = "internal_otp"

    def configured(self) -> bool:
        return True

    def require_configured(self) -> None:
        return None

    async def start(self, c: Container, tx: Tx, contract: dict[str, Any], *, expires_at: datetime,
                    sender: Principal) -> None:
        token = security.new_token()
        await _open_request(tx, contract, self.name, token, expires_at, sender)
        org = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
        # The token rides in the URL fragment: browsers never send a fragment to a server, so it stays
        # out of access logs, proxies and Referer headers. The web page reads it and sends X-Signing-Token.
        link = f"{c.settings.public_url.rstrip('/')}/sign#t={token}"
        await c.mailer.send(Mail(
            to=contract["counterparty_email"], subject=f"{org} has sent you a document to sign: {contract['title']}",
            body=(f"Hello {contract['counterparty_name']},\n\n{org} has sent you \"{contract['title']}\" "
                  f"(reference {contract['reference']}) to read and sign.\n\nOpen it here:\n{link}\n\n"
                  f"The link works once and expires on {expires_at:%d %b %Y}. You will be asked to confirm this email "
                  "address with a one-time code before signing. If you were not expecting this, ignore this email.\n")))


@dataclass(frozen=True, slots=True)
class EspSession:
    provider_ref: str  # the ESP's transaction id
    signing_url: str  # where the signer completes Aadhaar eSign, on the ESP's own pages


class EspTransport(Protocol):
    """Vendor-specific client for a licensed ESP. None ships with KoshAI: write one against the
    vendor's documented API and register it with ``register_esp_transport``."""

    async def initiate(self, *, reference: str, document: bytes, document_sha256: str, signer_name: str,
                       signer_email: str, callback_url: str, settings: EsignSettings) -> EspSession: ...


_transport: EspTransport | None = None


def register_esp_transport(transport: EspTransport | None) -> None:
    global _transport  # noqa: PLW0603 - process-wide adapter registration
    _transport = transport


class AadhaarEspProvider:
    name = "aadhaar_esp"

    def configured(self) -> bool:
        s = esign_settings()
        secret = s.aadhaar_esp_webhook_secret.get_secret_value() if s.aadhaar_esp_webhook_secret else ""
        return bool(s.aadhaar_esp_base_url and s.aadhaar_esp_client_id and s.aadhaar_esp_api_key and len(secret) >= 32
                    and _transport is not None)

    def require_configured(self) -> None:
        if not self.configured():
            raise AppError("Aadhaar eSign is not configured: no licensed eSign Service Provider credentials are "
                           "installed in this deployment. Use the email one-time-code signature instead.",
                           code="esign_not_configured", status=503)

    async def start(self, c: Container, tx: Tx, contract: dict[str, Any], *, expires_at: datetime,
                    sender: Principal) -> None:
        self.require_configured()
        assert _transport is not None
        reference = security.new_token()
        document, _ = await service.file_of(c, tx, contract["id"], "pdf")
        session = await _transport.initiate(
            reference=reference, document=document, document_sha256=contract["pdf_sha256"],
            signer_name=contract["counterparty_name"], signer_email=contract["counterparty_email"],
            callback_url=f"{c.settings.public_url.rstrip('/')}/api/v1/hooks/esign/aadhaar-esp", settings=esign_settings())
        T.refuse_aadhaar(session.provider_ref)
        await _open_request(tx, contract, self.name, reference, expires_at, sender, session.provider_ref[:128])
        org = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
        await c.mailer.send(Mail(
            to=contract["counterparty_email"], subject=f"{org} has sent you a document to sign: {contract['title']}",
            body=(f"Hello {contract['counterparty_name']},\n\n{org} asks you to sign \"{contract['title']}\" with "
                  f"Aadhaar eSign. Continue on the eSign provider's page:\n{session.signing_url}\n\n"
                  "KoshAI never asks for or stores your Aadhaar number.\n")))


_PROVIDERS: dict[str, EsignProvider] = {"internal_otp": InternalOtpProvider(), "aadhaar_esp": AadhaarEspProvider()}


def provider(name: str) -> EsignProvider:
    return _PROVIDERS[name]


# ---- shared completion ---------------------------------------------------------------------------------------
async def _finish(c: Container, tx: Tx, contract: dict[str, Any], request: dict[str, Any], *, signer_name: str,
                  method: str, consent: str, ip: str | None, ua: str | None, evidence: dict[str, Any],
                  extra_rows: list[tuple[str, str]]) -> dict[str, Any]:
    """Record the signature, issue the completion certificate and close the contract. One transaction."""
    document, _ = await service.file_of(c, tx, contract["id"], "pdf")
    doc_sha = hashlib.sha256(document).hexdigest()
    if doc_sha != contract["pdf_sha256"] or bytes(request["document_sha256"]).hex() != doc_sha:
        raise AppError("The stored document no longer matches what was sent. Signing is stopped.",
                       code="integrity_error", status=409)
    signed_at = datetime.now(UTC)
    await tx.execute(
        "INSERT INTO contract_signatures (org_id, contract_id, request_id, provider, signer_name, signer_email, consent_text, "
        " document_sha256, signed_at, ip, user_agent, evidence) VALUES (app.current_org(), %(c)s, %(r)s, %(p)s, %(n)s, %(e)s, "
        " %(ct)s, decode(%(d)s, 'hex'), %(at)s, %(ip)s, %(ua)s, %(ev)s)",
        {"c": contract["id"], "r": request["id"], "p": request["provider"], "n": signer_name,
         "e": contract["counterparty_email"], "ct": consent, "d": doc_sha, "at": signed_at, "ip": ip,
         "ua": (ua or "")[:400] or None, "ev": J(evidence)})
    await service.log_event(tx, contract["id"], "signed", ip=ip, ua=ua, detail={"provider": request["provider"]})
    events = await tx.fetch_all(
        "SELECT at, kind, actor_kind, host(ip) AS ip FROM contract_events WHERE org_id = app.current_org() "
        "AND contract_id = %(c)s ORDER BY id", {"c": contract["id"]})
    certificate_id = f"KC-{uuid.uuid4().hex[:16].upper()}"
    org = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
    banner = None if contract["verification_status"] == "counsel_reviewed" else T.REVIEW_BANNER
    cert = await asyncio.to_thread(
        pdf.certificate_pdf, certificate_id=certificate_id, title=contract["title"], reference=contract["reference"],
        employer=org, document_sha256=doc_sha, banner=banner, events=events,
        signature={"signer_name": signer_name, "signer_email": contract["counterparty_email"], "method": method,
                   "signed_at": signed_at, "ip": ip, "user_agent": ua, "consent_text": consent, "extra": extra_rows})
    obj = await storage.put(c, tx, cert, filename=f"{contract['reference']}-certificate.pdf",
                            purpose="contract_certificate", allowed=service.PDF_ONLY)
    await tx.execute(
        "UPDATE contracts SET status = 'signed', signed_at = %(at)s, certificate_id = %(cid)s, certificate_object_id = %(o)s, "
        " certificate_sha256 = decode(%(h)s, 'hex') WHERE org_id = app.current_org() AND id = %(i)s",
        {"at": signed_at, "cid": certificate_id, "o": obj["id"], "h": obj["sha256"], "i": contract["id"]})
    await tx.execute(
        "UPDATE contract_signing_requests SET status = 'completed', closed_at = now(), grant_hash = NULL "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"i": request["id"]})
    await tx.audit("contracts.signed", "contract", contract["id"],
                   {"provider": request["provider"], "document_sha256": doc_sha, "certificate_sha256": obj["sha256"],
                    "certificate_id": certificate_id})
    await tx.emit("contract.signed", {"contract_id": str(contract["id"])})
    await service.notify(tx, contract["sent_by"], contract, "contract.signed",
                         f"{contract['counterparty_name']} signed {contract['title']}", severity="success")
    return {"status": "signed", "signed_at": signed_at, "certificate_id": certificate_id, "document_sha256": doc_sha,
            "reference": contract["reference"]}


async def _decline(tx: Tx, contract: dict[str, Any], request: dict[str, Any], reason: str | None, ip: str | None,
                   ua: str | None) -> dict[str, Any]:
    await tx.execute("UPDATE contract_signing_requests SET status = 'declined', closed_at = now(), grant_hash = NULL "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"i": request["id"]})
    await tx.execute("UPDATE contracts SET status = 'declined', closed_at = now(), close_reason = %(r)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"r": reason, "i": contract["id"]})
    await service.log_event(tx, contract["id"], "declined", ip=ip, ua=ua)
    await tx.audit("contracts.declined", "contract", contract["id"], {"provider": request["provider"]})
    await tx.emit("contract.declined", {"contract_id": str(contract["id"])})
    await service.notify(tx, contract["sent_by"], contract, "contract.declined",
                         f"{contract['counterparty_name']} declined {contract['title']}", severity="warning", body=reason)
    return {"status": "declined", "reference": contract["reference"]}


# ---- public signer flow (InternalOtpProvider) ------------------------------------------------------------------
async def _limit(c: Container, checks: list[tuple[str, int, int]]) -> None:
    for key, limit, window in checks:
        allowed, retry = await c.limiter.hit(f"esign:{key}", limit, window)
        if not allowed:
            raise RateLimited("Too many attempts. Please wait a few minutes.", details={"retry_after": retry})


def _invalid_link() -> NotFound:
    return NotFound("This signing link is not valid.", code="link_invalid")


async def _resolve(c: Container, secret: str | None) -> tuple[uuid.UUID, uuid.UUID, bytes]:
    if not secret or not _TOKEN.match(secret):
        raise _invalid_link()
    digest = security.token_digest(secret)
    async with c.db.system() as tx:
        row = await tx.fetch_one("SELECT org_id, contract_id FROM app.resolve_signing_token(%(h)s)", {"h": digest})
    if row is None:
        raise _invalid_link()
    return row["org_id"], row["contract_id"], digest


async def _gate(tx: Tx, digest: bytes, contract_id: uuid.UUID, provider_name: str) -> tuple[
        dict[str, Any] | None, dict[str, Any] | None, AppError | None]:
    """Load and lock the request + contract and decide whether signing may proceed."""
    request = await tx.fetch_one(
        "SELECT * FROM contract_signing_requests WHERE org_id = app.current_org() AND token_hash = %(h)s "
        "AND contract_id = %(c)s FOR UPDATE", {"h": digest, "c": contract_id})
    if request is None or request["provider"] != provider_name:
        return None, None, _invalid_link()
    contract = await service.load(tx, contract_id, lock=True)
    if await tx.fetch_val("SELECT status FROM organizations WHERE id = app.current_org()") != "active":
        return request, contract, Unavailable("Signing is temporarily unavailable for this workspace.")
    if request["status"] == "active" and contract["status"] in service.OPEN_STATUSES \
            and request["expires_at"] <= datetime.now(UTC):
        await service.expire(tx, contract)
        return request, contract, Gone("This signing link has expired. Ask the sender for a new one.")
    if request["status"] != "active" or contract["status"] not in service.OPEN_STATUSES:
        code, message = {
            "completed": ("link_used", "This document has already been signed. The link cannot be used again."),
            "declined": ("link_used", "This document was declined. The link cannot be used again."),
            "cancelled": ("link_withdrawn", "The sender has withdrawn this document."),
            "locked": ("link_locked", "This link is locked after too many failed attempts. Ask the sender for a new one."),
        }.get(request["status"], ("link_expired", "This signing link has expired. Ask the sender for a new one."))
        return request, contract, Gone(message, code=code)
    return request, contract, None


def _signer_tx(c: Container, org_id: uuid.UUID, ip: str | None, request_id: str | None) -> Any:
    return c.db.tenant(org_id, None, actor_kind="signer", request_ip=ip, request_id=request_id)


async def open_session(c: Container, secret: str | None, *, ip: str | None, ua: str | None,
                       request_id: str | None = None) -> dict[str, Any]:
    await _limit(c, [(f"view-ip:{ip}", 120, 60)])
    org_id, contract_id, digest = await _resolve(c, secret)
    async with _signer_tx(c, org_id, ip, request_id) as tx:
        request, contract, failure = await _gate(tx, digest, contract_id, "internal_otp")
        view: dict[str, Any] = {}
        if failure is None:
            assert request is not None and contract is not None
            if contract["status"] == "sent":
                await tx.execute("UPDATE contracts SET status = 'viewed', viewed_at = now() "
                                 "WHERE org_id = app.current_org() AND id = %(i)s", {"i": contract_id})
                await service.log_event(tx, contract_id, "viewed", ip=ip, ua=ua)
                await tx.audit("contracts.viewed", "contract", contract_id, {})
                await service.notify(tx, contract["sent_by"], contract, "contract.viewed",
                                     f"{contract['counterparty_name']} opened {contract['title']}")
            grant_live = bool(request["grant_hash"] and request["grant_expires_at"] and request["grant_expires_at"] > datetime.now(UTC))
            view = {
                "reference": contract["reference"], "title": contract["title"],
                "issued_by": await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()"),
                "signer_name": contract["counterparty_name"], "status": "viewed", "expires_at": request["expires_at"],
                "document_sha256": contract["pdf_sha256"], "clauses": contract["rendered"] or [],
                "review_status": contract["verification_status"],
                "review_banner": None if contract["verification_status"] == "counsel_reviewed" else T.REVIEW_BANNER,
                "consent_text": consent_text(contract["counterparty_name"], contract["title"], contract["reference"],
                                             contract["pdf_sha256"]),
                "otp_verified": grant_live,
            }
    if failure:
        raise failure
    return view


async def document(c: Container, secret: str | None, *, ip: str | None) -> tuple[bytes, str]:
    await _limit(c, [(f"view-ip:{ip}", 120, 60)])
    org_id, contract_id, digest = await _resolve(c, secret)
    data: tuple[bytes, str] | None = None
    async with _signer_tx(c, org_id, ip, None) as tx:
        _, _, failure = await _gate(tx, digest, contract_id, "internal_otp")
        if failure is None:
            data = await service.file_of(c, tx, contract_id, "pdf")
    if failure:
        raise failure
    assert data is not None
    return data


async def request_otp(c: Container, secret: str | None, email: str, *, ip: str | None, ua: str | None) -> dict[str, Any]:
    org_id, contract_id, digest = await _resolve(c, secret)
    await _limit(c, [(f"otp-send:{digest.hex()}", 3, 600), (f"otp-send-ip:{ip}", 30, 600)])
    mail: Mail | None = None
    async with _signer_tx(c, org_id, ip, None) as tx:
        request, contract, failure = await _gate(tx, digest, contract_id, "internal_otp")
        if failure is None:
            assert request is not None and contract is not None
            typed = email.strip().lower()
            if not security.constant_time_equal(typed, (contract["counterparty_email"] or "").lower()):
                count = request["mismatch_count"] + 1
                locked = count >= MAX_MISMATCHES
                await tx.execute(
                    "UPDATE contract_signing_requests SET mismatch_count = %(n)s, status = CASE WHEN %(l)s THEN 'locked' "
                    "ELSE status END WHERE org_id = app.current_org() AND id = %(i)s", {"n": count, "l": locked, "i": request["id"]})
                await service.log_event(tx, contract_id, "email_mismatch", ip=ip, ua=ua, detail={"count": count})
                await tx.execute(
                    "INSERT INTO security_events (org_id, kind, severity, ip, detail) VALUES (app.current_org(), "
                    "'esign_email_mismatch', %(s)s, %(ip)s, %(d)s)",
                    {"s": "medium" if locked else "low", "ip": ip, "d": J({"contract_id": str(contract_id), "count": count,
                     "typed_email_sha256": hashlib.sha256(typed.encode()).hexdigest()})})
                await tx.audit("contracts.signer_email_mismatch", "contract", contract_id, {"count": count, "locked": locked})
                if count in (1, MAX_MISMATCHES):
                    await service.notify(tx, contract["sent_by"], contract, "contract.signer_mismatch",
                                         f"Someone tried to sign {contract['title']} with a different email address",
                                         severity="warning")
                failure = Forbidden(GENERIC_MISMATCH, code="signer_not_verified")
            elif request["otp_sent_count"] >= OTP_MAX_SENDS:
                await tx.execute("UPDATE contract_signing_requests SET status = 'locked' WHERE org_id = app.current_org() "
                                 "AND id = %(i)s", {"i": request["id"]})
                failure = Gone("This link is locked after too many codes were requested. Ask the sender for a new one.",
                               code="link_locked")
            else:
                code = f"{secrets.randbelow(1_000_000):06d}"
                await tx.execute("UPDATE contract_signing_otps SET consumed_at = now() WHERE org_id = app.current_org() "
                                 "AND request_id = %(r)s AND consumed_at IS NULL", {"r": request["id"]})
                await tx.execute(
                    "INSERT INTO contract_signing_otps (org_id, request_id, code_hash, expires_at, ip) "
                    "VALUES (app.current_org(), %(r)s, %(h)s, now() + make_interval(mins => %(m)s), %(ip)s)",
                    {"r": request["id"], "h": _otp_hash(c, request["id"], code), "m": OTP_MINUTES, "ip": ip})
                await tx.execute(
                    "UPDATE contract_signing_requests SET otp_sent_count = otp_sent_count + 1, grant_hash = NULL, "
                    "grant_expires_at = NULL WHERE org_id = app.current_org() AND id = %(i)s", {"i": request["id"]})
                await service.log_event(tx, contract_id, "otp_sent", ip=ip, ua=ua)
                mail = Mail(to=contract["counterparty_email"], subject=f"Your signing code for {contract['title']}",
                            body=(f"Your one-time code is {code}\n\nIt expires in {OTP_MINUTES} minutes and can be used once. "
                                  f"It lets you sign \"{contract['title']}\" (reference {contract['reference']}). "
                                  "Do not share it. If you did not ask for it, ignore this email.\n"))
    if failure:
        raise failure
    assert mail is not None
    try:
        await c.mailer.send(mail)
    except Exception as exc:
        log.warning("esign.otp_mail_failed", error=type(exc).__name__)
        raise Unavailable("We could not send the code just now. Please try again.") from exc
    return {"sent": True, "expires_in_seconds": OTP_MINUTES * 60}


def _otp_hash(c: Container, request_id: uuid.UUID, code: str) -> bytes:
    # A 6-digit code has only 10^6 values: hash it with the server-side pepper and the request id so a
    # database leak alone cannot be brute-forced back into codes.
    return security.keyed_digest(c.settings.pepper.get_secret_value(), f"esign-otp:{request_id}", code)


async def verify_otp(c: Container, secret: str | None, code: str, *, ip: str | None, ua: str | None) -> dict[str, Any]:
    org_id, contract_id, digest = await _resolve(c, secret)
    await _limit(c, [(f"otp-verify:{digest.hex()}", 12, 600), (f"otp-verify-ip:{ip}", 60, 600)])
    grant: str | None = None
    async with _signer_tx(c, org_id, ip, None) as tx:
        request, _contract, failure = await _gate(tx, digest, contract_id, "internal_otp")
        if failure is None:
            assert request is not None
            otp = await tx.fetch_one(
                "SELECT * FROM contract_signing_otps WHERE org_id = app.current_org() AND request_id = %(r)s "
                "AND consumed_at IS NULL ORDER BY created_at DESC LIMIT 1 FOR UPDATE", {"r": request["id"]})
            if otp is None or otp["expires_at"] <= datetime.now(UTC):
                failure = Invalid("That code is not correct or has expired. Request a new code.", code="otp_invalid")
            elif otp["attempts"] >= OTP_MAX_ATTEMPTS:
                failure = Invalid("Too many incorrect codes. Request a new code.", code="otp_locked")
            elif not security.digest_equal(bytes(otp["code_hash"]), _otp_hash(c, request["id"], code)):
                attempts = otp["attempts"] + 1
                await tx.execute("UPDATE contract_signing_otps SET attempts = %(a)s WHERE org_id = app.current_org() "
                                 "AND id = %(i)s", {"a": attempts, "i": otp["id"]})
                await service.log_event(tx, contract_id, "otp_failed", ip=ip, ua=ua, detail={"attempt": attempts})
                failure = Invalid("That code is not correct or has expired.", code="otp_invalid",
                                  details={"attempts_left": max(0, OTP_MAX_ATTEMPTS - attempts)})
            else:
                grant = security.new_token()
                await tx.execute("UPDATE contract_signing_otps SET consumed_at = now() WHERE org_id = app.current_org() "
                                 "AND id = %(i)s", {"i": otp["id"]})
                await tx.execute(
                    "UPDATE contract_signing_requests SET grant_hash = %(g)s, otp_verified_at = now(), "
                    "grant_expires_at = now() + make_interval(mins => %(m)s) WHERE org_id = app.current_org() AND id = %(i)s",
                    {"g": security.token_digest(grant), "m": GRANT_MINUTES, "i": request["id"]})
                await service.log_event(tx, contract_id, "otp_verified", ip=ip, ua=ua)
    if failure:
        raise failure
    return {"verified": True, "grant": grant, "grant_expires_in_seconds": GRANT_MINUTES * 60}


def _grant_ok(request: dict[str, Any], grant: str) -> bool:
    return bool(request["grant_hash"] and request["grant_expires_at"] and request["grant_expires_at"] > datetime.now(UTC)
                and _TOKEN.match(grant or "") and security.digest_equal(bytes(request["grant_hash"]), security.token_digest(grant)))


def _same_name(a: str, b: str) -> bool:
    return " ".join(a.casefold().split()) == " ".join(b.casefold().split())


async def complete(c: Container, secret: str | None, *, grant: str, typed_name: str, consent: bool, ip: str | None,
                   ua: str | None) -> dict[str, Any]:
    org_id, contract_id, digest = await _resolve(c, secret)
    await _limit(c, [(f"complete:{digest.hex()}", 20, 600)])
    result: dict[str, Any] = {}
    confirmation: Mail | None = None
    async with _signer_tx(c, org_id, ip, None) as tx:
        request, contract, failure = await _gate(tx, digest, contract_id, "internal_otp")
        if failure is None:
            assert request is not None and contract is not None
            if not _grant_ok(request, grant):
                failure = Forbidden("Confirm your email with a one-time code before signing.", code="otp_required")
            elif consent is not True:
                failure = Invalid("Tick the box to confirm that you agree to sign.", code="consent_required")
            elif not _same_name(typed_name, contract["counterparty_name"]):
                failure = Invalid("Type your full name exactly as it appears on the document.", code="name_mismatch")
            else:
                text = consent_text(contract["counterparty_name"], contract["title"], contract["reference"], contract["pdf_sha256"])
                result = await _finish(
                    c, tx, contract, request, signer_name=contract["counterparty_name"],
                    method="Signing link sent to the signer's email + one-time code to the same address", consent=text,
                    ip=ip, ua=ua, extra_rows=[("Email code verified at", pdf.stamp(request["otp_verified_at"]))],
                    evidence={"consent_version": CONSENT_VERSION, "typed_name": " ".join(typed_name.split()),
                              "otp_verified_at": request["otp_verified_at"].isoformat()})
                confirmation = Mail(
                    to=contract["counterparty_email"], subject=f"You signed {contract['title']}",
                    body=(f"You signed \"{contract['title']}\" (reference {contract['reference']}).\n\n"
                          f"Certificate ID: {result['certificate_id']}\nDocument SHA-256: {result['document_sha256']}\n\n"
                          "Ask the sender for a copy of the signed document and its completion certificate.\n"))
    if failure:
        raise failure
    if confirmation:
        try:
            await c.mailer.send(confirmation)
        except Exception as exc:
            log.warning("esign.receipt_mail_failed", error=type(exc).__name__)
    return result


async def decline(c: Container, secret: str | None, *, grant: str, reason: str | None, ip: str | None,
                  ua: str | None) -> dict[str, Any]:
    org_id, contract_id, digest = await _resolve(c, secret)
    await _limit(c, [(f"complete:{digest.hex()}", 20, 600)])
    T.refuse_aadhaar(reason)
    result: dict[str, Any] = {}
    async with _signer_tx(c, org_id, ip, None) as tx:
        request, contract, failure = await _gate(tx, digest, contract_id, "internal_otp")
        if failure is None:
            assert request is not None and contract is not None
            if not _grant_ok(request, grant):
                failure = Forbidden("Confirm your email with a one-time code first.", code="otp_required")
            else:
                result = await _decline(tx, contract, request, reason, ip, ua)
    if failure:
        raise failure
    return result


# ---- Aadhaar ESP callback ---------------------------------------------------------------------------------------
class EspCallback(BaseModel):
    """What we read from an ESP callback. Anything else in the payload is ignored and never stored."""

    model_config = ConfigDict(extra="ignore")

    event_id: str = Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")
    reference: str = Field(min_length=32, max_length=128)
    status: Literal["signed", "declined", "failed"]
    document_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    signer_name: str | None = Field(default=None, max_length=200)
    provider_transaction_id: str | None = Field(default=None, max_length=128)
    reason: str | None = Field(default=None, max_length=500)


def sign_callback(secret: str, timestamp: int, body: bytes) -> str:
    return "v1=" + hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


async def esp_callback(c: Container, body: bytes, *, timestamp: str | None, signature: str | None,
                       ip: str | None) -> dict[str, Any]:
    aadhaar = _PROVIDERS["aadhaar_esp"]
    aadhaar.require_configured()
    s = esign_settings()
    assert s.aadhaar_esp_webhook_secret is not None
    # 1. authenticity and freshness, before anything is parsed or looked up
    if not timestamp or not timestamp.isdigit() or abs(time.time() - int(timestamp)) > s.callback_window_seconds:
        raise Unauthenticated("Callback timestamp is missing or outside the accepted window.", code="callback_stale")
    expected = sign_callback(s.aadhaar_esp_webhook_secret.get_secret_value(), int(timestamp), body)
    if not signature or not hmac.compare_digest(signature.encode(), expected.encode()):
        raise Unauthenticated("Callback signature is not valid.", code="callback_signature")
    try:
        event = EspCallback.model_validate(json.loads(body))
    except (ValueError, ValidationError) as exc:
        raise Invalid("Callback payload is not valid.", code="callback_invalid") from exc
    T.refuse_aadhaar(event.signer_name, event.provider_transaction_id, event.reason, event.event_id)
    org_id, contract_id, digest = await _resolve(c, event.reference)
    failure: AppError | None = None
    outcome = "ignored"
    async with c.db.tenant(org_id, None, actor_kind="webhook", request_ip=ip) as tx:
        request = await tx.fetch_one(
            "SELECT * FROM contract_signing_requests WHERE org_id = app.current_org() AND token_hash = %(h)s FOR UPDATE",
            {"h": digest})
        if request is None or request["provider"] != "aadhaar_esp":
            raise _invalid_link()
        # The request row is locked, so concurrent deliveries of the same event queue up here.
        if await tx.fetch_val("SELECT 1 FROM contract_esign_callbacks WHERE org_id = app.current_org() "
                              "AND provider = 'aadhaar_esp' AND event_id = %(e)s", {"e": event.event_id}):
            return {"status": "duplicate"}
        contract = await service.load(tx, contract_id, lock=True)
        open_ = request["status"] == "active" and contract["status"] in service.OPEN_STATUSES
        if open_ and request["expires_at"] <= datetime.now(UTC):
            await service.expire(tx, contract)
            outcome = "expired"
        elif not open_:
            outcome = "ignored"
        elif event.status == "signed":
            if event.document_sha256 != contract["pdf_sha256"]:
                outcome = "hash_mismatch"
                await tx.execute(
                    "INSERT INTO security_events (org_id, kind, severity, ip, detail) VALUES (app.current_org(), "
                    "'esign_hash_mismatch', 'high', %(ip)s, %(d)s)", {"ip": ip, "d": J({"contract_id": str(contract_id)})})
                failure = AppError("The signed document does not match the document that was sent.",
                                   code="document_mismatch", status=409)
            else:
                name = (event.signer_name or contract["counterparty_name"]).strip()
                await _finish(
                    c, tx, contract, request, signer_name=name, method="Aadhaar eSign through a licensed eSign Service Provider",
                    consent="Consent was given to the eSign Service Provider on its own pages.", ip=None, ua=None,
                    extra_rows=[("ESP transaction", event.provider_transaction_id or request["provider_ref"] or "not provided")],
                    evidence={"esp_event_id": event.event_id, "esp_transaction_id": event.provider_transaction_id})
                outcome = "signed"
        elif event.status == "declined":
            await _decline(tx, contract, request, event.reason, None, None)
            outcome = "declined"
        else:
            await service.log_event(tx, contract_id, "esp_failed", detail={"reason": (event.reason or "")[:200]})
            outcome = "failed"
        await tx.execute(
            "INSERT INTO contract_esign_callbacks (org_id, provider, event_id, request_id, payload_sha256, outcome) "
            "VALUES (app.current_org(), 'aadhaar_esp', %(e)s, %(r)s, %(p)s, %(o)s)",
            {"e": event.event_id, "r": request["id"], "p": hashlib.sha256(body).digest(), "o": outcome})
    if failure:
        raise failure
    return {"status": outcome}


def expiry_default() -> timedelta:
    return timedelta(days=7)
