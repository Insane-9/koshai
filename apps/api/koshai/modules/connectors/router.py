"""Connectors API.

Signed-in: registry, credentials, sync runs, webhook event log, exports, notes import.
Machine (no cookies, Origin-check exempt, HMAC-verified before parsing):
``POST /inbound/{connector_id}`` (custom), ``/hooks/razorpay/{connector_id}``, ``/hooks/stripe/{connector_id}``.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Request, Response, UploadFile
from pydantic import ValidationError

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, require_any, tenant_tx
from koshai.core.errors import Invalid
from koshai.modules.commerce.statements import CsvMapping
from koshai.modules.connectors import catalogue, channels, exports, notes, razorpay, service, signin, webhooks

router = APIRouter(tags=["connectors"])


# --- static paths first (so they never parse as a connector id) --------------------------
@router.get("/connectors")
async def list_connectors(p: Principal = Depends(require("connectors.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_connectors(tx)


@router.post("/connectors", status_code=201)
async def create_connector(body: service.ConnectorIn, p: Principal = Depends(require("connectors.manage", step_up=True)),
                           tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.create_connector(c, tx, p, body)


@router.get("/connectors/catalogue")
async def list_catalogue(p: Principal = Depends(require("connectors.read")), c: Container = Depends(container)) -> dict[str, Any]:
    """Everything that can be added, and whether this server is ready for it."""
    return catalogue.entries(c.settings)


@router.post("/connectors/sign-in/start")
async def sign_in_start(body: signin.StartIn, p: Principal = Depends(require_any("mail.manage", "connectors.manage", step_up=True)),
                        c: Container = Depends(container)) -> dict[str, Any]:
    return await signin.start(c, p, body)


@router.post("/connectors/sign-in/complete")
async def sign_in_complete(body: signin.CompleteIn, p: Principal = Depends(require_any("mail.manage", "connectors.manage")),
                           c: Container = Depends(container)) -> dict[str, Any]:
    return await signin.complete(c, p, body)


@router.post("/connectors/razorpay/key", status_code=201)
async def razorpay_key(body: razorpay.KeyIn, p: Principal = Depends(require("connectors.manage", step_up=True)),
                       c: Container = Depends(container)) -> dict[str, Any]:
    return await razorpay.connect_key(c, p, body)


@router.post("/connectors/channels", status_code=201)
async def create_channel(body: channels.ChannelIn, p: Principal = Depends(require("connectors.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await channels.create_channel(c, tx, p, body)


@router.get("/connectors/transactions")
async def list_transactions(connector_id: uuid.UUID | None = None,
                            state: Literal["to_review", "awaiting_approval", "recorded", "ignored", "not_final"] | None = None,
                            kind: channels.ItemKind | None = None,
                            limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                            p: Principal = Depends(require("connectors.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await channels.list_items(tx, connector_id=connector_id, state=state, kind=kind, limit=limit, offset=offset)


@router.get("/connectors/transactions/totals")
async def transaction_totals(p: Principal = Depends(require("connectors.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await channels.totals(tx)


@router.patch("/connectors/transactions/{item_id}")
async def patch_transaction(item_id: uuid.UUID, body: channels.ItemPatch, p: Principal = Depends(require("connectors.manage")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await channels.patch_item(tx, p, item_id, body)


@router.post("/connectors/transactions/{item_id}/record")
async def record_transaction(item_id: uuid.UUID, body: channels.RecordIn, p: Principal = Depends(require("connectors.manage")),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await channels.record(tx, p, item_id, body)


def _export_response(data: bytes, totals: exports.Totals, media: str, filename: str) -> Response:
    return Response(content=data, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-Koshai-Entries": str(totals.entries),
        "X-Koshai-Total-Debit-Minor": str(totals.debit_minor),
        "X-Koshai-Total-Credit-Minor": str(totals.credit_minor),
        "Cache-Control": "no-store"})


@router.get("/connectors/export/tally")
async def export_tally(date_from: date, date_to: date, p: Principal = Depends(require("connectors.read", "ledger.export")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    data, totals = await exports.tally_xml(tx, date_from=date_from, date_to=date_to)
    return _export_response(data, totals, "application/xml; charset=utf-8", "koshai-tally-export.xml")


@router.get("/connectors/export/zoho")
async def export_zoho(date_from: date, date_to: date, p: Principal = Depends(require("connectors.read", "ledger.export")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    data, totals = await exports.zoho_csv(tx, date_from=date_from, date_to=date_to)
    return _export_response(data, totals, "text/csv; charset=utf-8", "koshai-zoho-journals.csv")


@router.post("/connectors/notes/obsidian", status_code=201)
async def import_obsidian(files: list[UploadFile] = File(...), p: Principal = Depends(require("connectors.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    if not files or len(files) > notes.MAX_FILES:
        raise Invalid(f"Upload between 1 and {notes.MAX_FILES} markdown files.", code="invalid_files")
    loaded: list[tuple[str, bytes]] = []
    for upload in files:
        data = await upload.read(notes.MAX_FILE_BYTES + 1)
        loaded.append((upload.filename or "note.md", data))
    return await notes.import_obsidian(tx, p, loaded)


@router.get("/connectors/notes/action-items")
async def list_action_items(status: Literal["pending_review", "accepted", "dismissed"] | None = None,
                            limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                            p: Principal = Depends(require("connectors.read")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await notes.list_items(tx, status=status, limit=limit, offset=offset)


@router.post("/connectors/notes/action-items/{item_id}/accept")
async def accept_action_item(item_id: uuid.UUID, p: Principal = Depends(require("connectors.manage", "capture.create")),
                             c: Container = Depends(container)) -> dict[str, Any]:
    return await notes.accept(c, p, item_id)


@router.post("/connectors/notes/action-items/{item_id}/dismiss")
async def dismiss_action_item(item_id: uuid.UUID, p: Principal = Depends(require("connectors.manage")),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await notes.dismiss(tx, p, item_id)


# --- one connector -------------------------------------------------------------------------
@router.get("/connectors/{connector_id}")
async def get_connector(connector_id: uuid.UUID, p: Principal = Depends(require("connectors.read")),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_connector(tx, connector_id)


@router.patch("/connectors/{connector_id}")
async def update_connector(connector_id: uuid.UUID, body: service.ConnectorPatch,
                           p: Principal = Depends(require("connectors.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.update_connector(tx, p, connector_id, body)


@router.put("/connectors/{connector_id}/credentials")
async def set_credentials(connector_id: uuid.UUID, body: service.CredentialsIn,
                          p: Principal = Depends(require("connectors.manage", step_up=True)),
                          tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.set_credentials(c, tx, p, connector_id, body)


@router.delete("/connectors/{connector_id}/credentials")
async def clear_credentials(connector_id: uuid.UUID, p: Principal = Depends(require("connectors.manage")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.clear_credentials(tx, p, connector_id)


@router.put("/connectors/{connector_id}/webhook-secret")
async def set_webhook_secret(connector_id: uuid.UUID, body: service.WebhookSecretIn,
                             p: Principal = Depends(require("connectors.manage", step_up=True)),
                             tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.set_webhook_secret(c, tx, p, connector_id, body)


@router.get("/connectors/{connector_id}/oauth/start")
async def oauth_start(connector_id: uuid.UUID, p: Principal = Depends(require("connectors.manage")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.oauth_start(tx, connector_id)


@router.get("/connectors/{connector_id}/runs")
async def list_runs(connector_id: uuid.UUID, p: Principal = Depends(require("connectors.read")),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_sync_runs(tx, connector_id)


@router.get("/connectors/{connector_id}/events")
async def list_events(connector_id: uuid.UUID, limit: int = Query(default=50, ge=1, le=200),
                      offset: int = Query(default=0, ge=0), p: Principal = Depends(require("connectors.read")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_events(tx, connector_id, limit=limit, offset=offset)


@router.post("/connectors/{connector_id}/sync")
async def sync_connector(connector_id: uuid.UUID, p: Principal = Depends(require("connectors.manage")),
                         c: Container = Depends(container)) -> dict[str, Any]:
    assert p.org_id is not None
    async with razorpay.scope(c, p) as tx:
        conn = await service.load(tx, connector_id)
        if conn["auth_kind"] is None:
            return await service.run_sync(c, tx, p, connector_id)
    return await razorpay.sync(c, p.org_id, connector_id)


@router.post("/connectors/{connector_id}/disconnect")
async def disconnect_connector(connector_id: uuid.UUID, p: Principal = Depends(require("connectors.manage")),
                               c: Container = Depends(container)) -> dict[str, Any]:
    return await razorpay.disconnect(c, p, connector_id)


@router.post("/connectors/{connector_id}/statements", status_code=201)
async def import_channel_statement(connector_id: uuid.UUID, file: UploadFile = File(...),
                                   mapping: Annotated[str | None, Form(max_length=4000)] = None,
                                   p: Principal = Depends(require("connectors.manage")), tx: Tx = Depends(tenant_tx, scope="function"),
                                   c: Container = Depends(container)) -> dict[str, Any]:
    chosen = None
    if mapping:
        try:
            chosen = CsvMapping.model_validate_json(mapping)
        except ValidationError as exc:
            raise Invalid("Choose the date, the description, and the amount columns.", code="statement_mapping_invalid") from exc
    return await channels.import_statement(c, tx, p, connector_id, data=await file.read(c.settings.max_upload_mb * 1024 * 1024 + 1),
                                           filename=file.filename, mapping=chosen)


# --- machine endpoints ---------------------------------------------------------------------
async def _body(request: Request) -> bytes:
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > webhooks.MAX_BODY_BYTES:
        raise Invalid("Webhook payload is too large.", code="webhook_too_large")
    return await request.body()


@router.post("/inbound/{connector_id:uuid}", tags=["connectors: inbound"])
async def inbound_custom(connector_id: uuid.UUID, request: Request, c: Container = Depends(container)) -> dict[str, Any]:
    return await webhooks.receive(c, "custom_webhook", connector_id, await _body(request), dict(request.headers))


@router.post("/hooks/razorpay-app", tags=["connectors: inbound"])
async def inbound_razorpay_app(request: Request, c: Container = Depends(container)) -> dict[str, Any]:
    return await webhooks.receive_razorpay_app(c, await _body(request), dict(request.headers))


@router.post("/hooks/razorpay/{connector_id}", tags=["connectors: inbound"])
async def inbound_razorpay(connector_id: uuid.UUID, request: Request, c: Container = Depends(container)) -> dict[str, Any]:
    return await webhooks.receive(c, "razorpay", connector_id, await _body(request), dict(request.headers))


@router.post("/hooks/stripe/{connector_id}", tags=["connectors: inbound"])
async def inbound_stripe(connector_id: uuid.UUID, request: Request, c: Container = Depends(container)) -> dict[str, Any]:
    return await webhooks.receive(c, "stripe", connector_id, await _body(request), dict(request.headers))
