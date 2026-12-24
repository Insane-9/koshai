"""Contracts API.

Three surfaces, three trust levels:

* ``/contracts/*`` — signed-in members. Templates, drafting, linting, final PDF, sending, files.
* ``/sign/*``      — the signer. No account and no session: every call carries the single-use
  signing token in the ``X-Signing-Token`` header (the emailed link puts it in the URL fragment,
  so it never reaches access logs or Referer headers). State changes also need the OTP grant.
* ``/hooks/esign/*`` — the Aadhaar eSign Service Provider. HMAC-signed, timestamp-windowed,
  idempotent. Exempt from the browser Origin check because it carries no cookies.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, client_ip, container, require, tenant_tx
from koshai.core.errors import Invalid
from koshai.modules.contracts import esign, service
from koshai.modules.contracts.linter import LintConfig, lint_text

router = APIRouter()
contracts = APIRouter(prefix="/contracts", tags=["contracts"])
signer = APIRouter(prefix="/sign", tags=["contracts: signer"])
hooks = APIRouter(prefix="/hooks/esign", tags=["contracts: hooks"])

READ = "payroll.read"
MANAGE = "payroll.contracts.manage"
_LINT_KINDS = frozenset({"offer_letter", "employment", "fixed_term", "salary_advance", "cost_recovery", "nda"})


def _pdf(data: bytes, filename: str) -> Response:
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{filename}"', "X-Content-Type-Options": "nosniff"})


# ---- templates ----------------------------------------------------------------------------------------------
# Static paths are declared before /contracts/{contract_id} so they are never read as an id.


@contracts.get("/templates")
async def list_templates(p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_templates(tx)


@contracts.get("/templates/{key}")
async def get_template(key: str, version: int | None = Query(default=None, ge=1),
                       p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.template_view(tx, await service.resolve_template(tx, key, version))


@contracts.post("/templates/{key}/clone", status_code=201)
async def clone_template(key: str, body: service.CloneIn, p: Principal = Depends(require(MANAGE)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.clone_template(tx, p, key, body)


@contracts.post("/templates/{key}/clauses", status_code=201)
async def add_clause(key: str, body: service.TemplateClauseIn, p: Principal = Depends(require(MANAGE)),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.add_clause(tx, p, key, body)


@contracts.patch("/templates/{key}/clauses/{clause_id}")
async def edit_clause(key: str, clause_id: str, body: service.ClausePatch, p: Principal = Depends(require(MANAGE)),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.change_clause(tx, p, key, clause_id, body)


@contracts.delete("/templates/{key}/clauses/{clause_id}")
async def remove_clause(key: str, clause_id: str, p: Principal = Depends(require(MANAGE)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.change_clause(tx, p, key, clause_id, None)


@contracts.post("/templates/{key}/versions/{version}/review", status_code=201)
async def record_review(key: str, version: int, body: service.ReviewIn,
                        p: Principal = Depends(require(MANAGE, step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Record that qualified counsel reviewed this exact template version (bound to its content hash)."""
    return await service.record_review(tx, p, key, version, body)


# ---- settings, free-text lint, verification ---------------------------------------------------------------------


@contracts.get("/settings")
async def get_settings(p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_settings(tx)


@contracts.put("/settings")
async def put_settings(body: service.SettingsIn, p: Principal = Depends(require(MANAGE)),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.put_settings(tx, p, body)


@contracts.post("/lint")
async def lint_free_text(body: service.LintIn, p: Principal = Depends(require(READ)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Check wording before it goes into a clause. Deterministic; nothing is stored."""
    kind = body.category if body.category in _LINT_KINDS else "custom"
    cfg = LintConfig((await service.get_settings(tx))["notice_warn_days"])
    return lint_text(body.body, kind=kind, config=cfg)


@contracts.post("/verify")
async def verify_document(file: UploadFile = File(...), c: Container = Depends(container),
                          p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Is this PDF byte-for-byte a document (or completion certificate) signed in this workspace?"""
    limit = c.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise Invalid(f"Uploads are limited to {c.settings.max_upload_mb} MB.", code="payload_too_large", status=413)
    if not data:
        raise Invalid("The file is empty.", code="empty_file")
    return await service.verify_hash(tx, hashlib.sha256(data).hexdigest())


# ---- contracts -------------------------------------------------------------------------------------------------


@contracts.get("")
async def list_contracts(status: str | None = Query(default=None, max_length=30), q: str | None = Query(default=None, max_length=100),
                         limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                         p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_contracts(tx, status=status, q=q, limit=limit, offset=offset)


@contracts.post("", status_code=201)
async def create_contract(body: service.ContractIn, c: Container = Depends(container),
                          p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.create_contract(c, tx, p, body)


@contracts.get("/{contract_id}")
async def get_contract(contract_id: uuid.UUID, p: Principal = Depends(require(READ)),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_contract(tx, contract_id)


@contracts.patch("/{contract_id}")
async def update_contract(contract_id: uuid.UUID, body: service.ContractPatch, p: Principal = Depends(require(MANAGE)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.update_contract(tx, p, contract_id, body)


@contracts.post("/{contract_id}/lint")
async def lint_contract(contract_id: uuid.UUID, c: Container = Depends(container), p: Principal = Depends(require(MANAGE)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.lint_contract(c, tx, contract_id)


@contracts.post("/{contract_id}/finalize")
async def finalize(contract_id: uuid.UUID, c: Container = Depends(container), p: Principal = Depends(require(MANAGE)),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Lint, generate the final PDF and record its SHA-256. Refused while any blocking finding exists."""
    return await service.finalize(c, tx, p, contract_id)


@contracts.post("/{contract_id}/submit", deprecated=True)
async def submit_legacy(contract_id: uuid.UUID, c: Container = Depends(container), p: Principal = Depends(require(MANAGE)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Old name for /finalize, kept for clients built against the first version of this API."""
    return await service.finalize(c, tx, p, contract_id)


@contracts.post("/{contract_id}/send")
async def send(contract_id: uuid.UUID, body: service.SendIn | None = None, c: Container = Depends(container),
               p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.send(c, tx, p, contract_id, body or service.SendIn())


@contracts.post("/{contract_id}/withdraw")
async def withdraw(contract_id: uuid.UUID, body: service.WithdrawIn | None = None, p: Principal = Depends(require(MANAGE)),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.withdraw(tx, p, contract_id, body or service.WithdrawIn())


@contracts.get("/{contract_id}/pdf")
async def download_pdf(contract_id: uuid.UUID, c: Container = Depends(container), p: Principal = Depends(require(READ)),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    data, name = await service.file_of(c, tx, contract_id, "pdf")
    await tx.audit("contracts.file_downloaded", "contract", contract_id, {"file": "document"})
    return _pdf(data, name)


@contracts.get("/{contract_id}/certificate")
async def download_certificate(contract_id: uuid.UUID, c: Container = Depends(container),
                               p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    data, name = await service.file_of(c, tx, contract_id, "certificate")
    await tx.audit("contracts.file_downloaded", "contract", contract_id, {"file": "certificate"})
    return _pdf(data, name)


# ---- public signer flow ----------------------------------------------------------------------------------------


class _SignerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")


class OtpRequestIn(_SignerIn):
    email: EmailStr


class OtpVerifyIn(_SignerIn):
    code: str = Field(pattern=r"^\d{6}$")


class CompleteIn(_SignerIn):
    grant: str = Field(min_length=32, max_length=128)
    typed_name: str = Field(min_length=1, max_length=200)
    consent: bool


class DeclineIn(_SignerIn):
    grant: str = Field(min_length=32, max_length=128)
    reason: str | None = Field(default=None, max_length=1000)


def _token(x_signing_token: str | None = Header(default=None)) -> str | None:
    return x_signing_token


@signer.get("/session")
async def signer_session(request: Request, token: str | None = Depends(_token),
                         c: Container = Depends(container)) -> dict[str, Any]:
    return await esign.open_session(c, token, ip=client_ip(request), ua=request.headers.get("user-agent"),
                                    request_id=getattr(request.state, "request_id", None))


@signer.get("/document")
async def signer_document(request: Request, token: str | None = Depends(_token),
                          c: Container = Depends(container)) -> Response:
    data, name = await esign.document(c, token, ip=client_ip(request))
    return _pdf(data, name)


@signer.post("/otp")
async def signer_request_otp(body: OtpRequestIn, request: Request, token: str | None = Depends(_token),
                             c: Container = Depends(container)) -> dict[str, Any]:
    return await esign.request_otp(c, token, str(body.email), ip=client_ip(request), ua=request.headers.get("user-agent"))


@signer.post("/verify")
async def signer_verify_otp(body: OtpVerifyIn, request: Request, token: str | None = Depends(_token),
                            c: Container = Depends(container)) -> dict[str, Any]:
    return await esign.verify_otp(c, token, body.code, ip=client_ip(request), ua=request.headers.get("user-agent"))


@signer.post("/complete")
async def signer_complete(body: CompleteIn, request: Request, token: str | None = Depends(_token),
                          c: Container = Depends(container)) -> dict[str, Any]:
    return await esign.complete(c, token, grant=body.grant, typed_name=body.typed_name, consent=body.consent,
                                ip=client_ip(request), ua=request.headers.get("user-agent"))


@signer.post("/decline")
async def signer_decline(body: DeclineIn, request: Request, token: str | None = Depends(_token),
                         c: Container = Depends(container)) -> dict[str, Any]:
    return await esign.decline(c, token, grant=body.grant, reason=body.reason, ip=client_ip(request),
                               ua=request.headers.get("user-agent"))


# ---- Aadhaar eSign Service Provider callback -----------------------------------------------------------------------


@hooks.post("/aadhaar-esp")
async def aadhaar_esp_callback(request: Request, c: Container = Depends(container),
                               x_esp_timestamp: str | None = Header(default=None),
                               x_esp_signature: str | None = Header(default=None)) -> dict[str, Any]:
    """Headers: ``X-ESP-Timestamp: <unix seconds>`` and ``X-ESP-Signature: v1=<hex HMAC-SHA256 of "<ts>.<body>">``."""
    body = await request.body()
    if len(body) > 64 * 1024:
        raise Invalid("Callback payload is too large.", code="payload_too_large", status=413)
    return await esign.esp_callback(c, body, timestamp=x_esp_timestamp, signature=x_esp_signature, ip=client_ip(request))


router.include_router(contracts)
router.include_router(signer)
router.include_router(hooks)
