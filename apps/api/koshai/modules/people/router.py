"""People API: salary advances and expense claims."""

from __future__ import annotations

import uuid
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, require_any, tenant_tx
from koshai.core.errors import Invalid
from koshai.modules.people import service

router = APIRouter(prefix="/people", tags=["people"])


@router.get("/advances")
async def list_advances(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require_any("payroll.read", "payroll.self", "payroll.advances.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.list_advances(tx, p, limit=limit, offset=offset)


@router.post("/advances", status_code=201)
async def create_advance(
    body: service.AdvanceIn,
    p: Principal = Depends(require("payroll.advances.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.create_advance(tx, p, body)


@router.get("/advances/{advance_id}")
async def get_advance(
    advance_id: uuid.UUID,
    p: Principal = Depends(require_any("payroll.read", "payroll.self", "payroll.advances.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.get_advance(tx, p, advance_id)


@router.post("/advances/{advance_id}/submit")
async def submit_advance(
    advance_id: uuid.UUID,
    p: Principal = Depends(require("payroll.advances.manage", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.submit_advance(tx, p, advance_id)


@router.post("/advances/{advance_id}/cancel")
async def cancel_advance(advance_id: uuid.UUID, body: service.CloseIn, p: Principal = Depends(require("payroll.advances.manage")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Withdrawn before payout: closes the advance with no ledger entry."""
    return await service.cancel_advance(tx, p, advance_id, body)


@router.post("/advances/{advance_id}/no-show")
async def mark_no_show(advance_id: uuid.UUID, body: service.CloseIn, p: Principal = Depends(require("payroll.advances.manage")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.mark_no_show(tx, p, advance_id, body)


@router.post("/advances/{advance_id}/write-off")
async def write_off(advance_id: uuid.UUID, body: service.CloseIn,
                    p: Principal = Depends(require("payroll.advances.manage", step_up=True)),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.request_write_off(tx, p, advance_id, body)


@router.post("/advances/{advance_id}/recoveries")
async def record_recovery(advance_id: uuid.UUID, body: service.RecoveryIn,
                          p: Principal = Depends(require("payroll.advances.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.request_recovery(tx, p, advance_id, body)


@router.get("/claim-policy")
async def get_policy(p: Principal = Depends(require_any("payroll.read", "payroll.self", "payroll.claims.manage")),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_policy(tx)


@router.put("/claim-policy")
async def put_policy(body: service.PolicyIn, p: Principal = Depends(require("payroll.claims.manage")),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.put_policy(tx, p, body)


@router.get("/claims")
async def list_claims(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    p: Principal = Depends(require_any("payroll.read", "payroll.self", "payroll.claims.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.list_claims(tx, p, limit=limit, offset=offset)


@router.post("/claims", status_code=201)
async def create_claim(
    body: service.ClaimIn,
    p: Principal = Depends(require_any("payroll.claims.manage", "payroll.self")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    if body.receipt_object_id is not None:
        await service.check_own_upload(tx, p, body.receipt_object_id)
    return await service.create_claim(tx, p, body)


@router.get("/claims/{claim_id}")
async def get_claim(
    claim_id: uuid.UUID,
    p: Principal = Depends(require_any("payroll.read", "payroll.self", "payroll.claims.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.get_claim(tx, p, claim_id)


@router.put("/claims/{claim_id}")
async def update_claim(
    claim_id: uuid.UUID,
    body: service.ClaimIn,
    p: Principal = Depends(require_any("payroll.claims.manage", "payroll.self")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.update_claim(tx, p, claim_id, body)


@router.delete("/claims/{claim_id}", status_code=204)
async def delete_claim(
    claim_id: uuid.UUID,
    p: Principal = Depends(require_any("payroll.claims.manage", "payroll.self")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> Response:
    await service.delete_claim(tx, p, claim_id)
    return Response(status_code=204)


@router.get("/claims/{claim_id}/receipt")
async def download_receipt(
    claim_id: uuid.UUID,
    p: Principal = Depends(require_any("payroll.read", "payroll.self", "payroll.claims.manage")),
    tx: Tx = Depends(tenant_tx, scope="function"),
    c: Container = Depends(container),
) -> Response:
    data, meta = await service.get_claim_receipt(c, tx, p, claim_id)
    return Response(
        content=data,
        media_type=str(meta.get("mime") or "application/octet-stream"),
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(meta['filename'], safe='')}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/claims/{claim_id}/receipt")
async def attach_receipt(claim_id: uuid.UUID, file: UploadFile = File(...), c: Container = Depends(container),
                         p: Principal = Depends(require_any("payroll.claims.manage", "payroll.self")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    limit = c.settings.max_upload_mb * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise Invalid(f"Uploads are limited to {c.settings.max_upload_mb} MB.", code="payload_too_large", status=413)
    return await service.attach_receipt(c, tx, p, claim_id, data, file.filename)


@router.post("/claims/{claim_id}/submit")
async def submit_claim(
    claim_id: uuid.UUID,
    p: Principal = Depends(require_any("payroll.claims.manage", "payroll.self")),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.submit_claim(tx, p, claim_id)


@router.post("/claims/{claim_id}/payout")
async def payout_claim(
    claim_id: uuid.UUID,
    body: service.PayoutIn,
    p: Principal = Depends(require("payroll.claims.manage", step_up=True)),
    tx: Tx = Depends(tenant_tx, scope="function"),
) -> dict[str, Any]:
    return await service.payout_claim(tx, p, claim_id, body)
