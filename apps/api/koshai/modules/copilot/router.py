"""Copilot API: Personal CA Q&A, red-flag scan, compliance calendar, scenarios, CA briefs, corpus curation."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, Query, Response

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, require_any, tenant_tx
from koshai.core.errors import Forbidden
from koshai.modules.copilot import brief, compliance, corpus, scan, service, simulate
from koshai.modules.copilot.common import entity_profile, resolve_entity, today_ist

router = APIRouter(prefix="/copilot", tags=["copilot"])

ASK = require("copilot.ask")
BRIEF = require("copilot.brief")
CURATE = require("copilot.corpus.manage")
CURATE_STEP_UP = require("copilot.corpus.manage", step_up=True)
CALENDAR = require_any("copilot.ask", "payroll.read")
FLAGS = require_any("copilot.ask", "audit.read")


# --- Q&A -----------------------------------------------------------------------------------------


@router.post("/ask")
async def ask_copilot(body: service.AskIn, p: Principal = Depends(ASK), tx: Tx = Depends(tenant_tx, scope="function"),
                      c: Container = Depends(container)) -> dict[str, Any]:
    return await service.ask(c, tx, p, body)


@router.get("/sessions")
async def list_sessions(p: Principal = Depends(ASK), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_sessions(tx, p)


@router.get("/sessions/{session_id}")
async def get_session(session_id: uuid.UUID, p: Principal = Depends(ASK), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_session(tx, p, session_id)


# --- scans, calendar, scenarios -------------------------------------------------------------------


@router.get("/red-flags")
async def get_red_flags(as_of: date | None = None, entity_id: uuid.UUID | None = None, p: Principal = Depends(FLAGS),
                        tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    if not p.can("ledger.read"):
        raise Forbidden("The red-flag scan reads the books; your role cannot see them.")
    scope = await resolve_entity(tx, p, entity_id)
    entity = await entity_profile(tx, scope)
    return await scan.red_flags(c, tx, as_of=as_of or today_ist(), entity_id=scope, state=entity.get("state_code"))


@router.get("/calendar")
async def get_calendar(as_of: date | None = None, entity_id: uuid.UUID | None = None,
                       horizon_days: int = Query(compliance.DEFAULT_HORIZON_DAYS, ge=1, le=compliance.MAX_HORIZON_DAYS),
                       p: Principal = Depends(CALENDAR), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    scope = await resolve_entity(tx, p, entity_id)
    return await compliance.calendar(tx, as_of=as_of or today_ist(), entity_id=scope, horizon_days=horizon_days)


@router.post("/calendar/completions", status_code=201)
async def complete_filing(body: compliance.CompletionIn, p: Principal = Depends(BRIEF),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await compliance.complete(tx, p, body)


@router.get("/compliance-profile")
async def get_compliance_profile(entity_id: uuid.UUID | None = None, p: Principal = Depends(CALENDAR),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    scope = await resolve_entity(tx, p, entity_id)
    return {"profile": await compliance.get_profile(tx),
            "facts": (await compliance.load_facts(tx, scope, today_ist())).public()}


@router.put("/compliance-profile")
async def put_compliance_profile(body: compliance.ProfileIn, p: Principal = Depends(BRIEF),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await compliance.put_profile(tx, p, body)


@router.post("/simulate")
async def run_simulation(body: simulate.SimulateIn, p: Principal = Depends(ASK),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await simulate.simulate(tx, p, body)


# --- CA review briefs ----------------------------------------------------------------------------


@router.get("/briefs")
async def list_briefs(p: Principal = Depends(BRIEF), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await brief.list_briefs(tx)


@router.post("/briefs", status_code=201)
async def create_brief(as_of: date | None = None, entity_id: uuid.UUID | None = None, p: Principal = Depends(BRIEF),
                       tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await brief.generate(c, tx, p, as_of=as_of, entity_id=entity_id)


@router.get("/briefs/{brief_id}")
async def get_brief(brief_id: uuid.UUID, p: Principal = Depends(BRIEF), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await brief.get_brief(tx, brief_id)


@router.get("/briefs/{brief_id}/pdf")
async def download_brief(brief_id: uuid.UUID, p: Principal = Depends(BRIEF), tx: Tx = Depends(tenant_tx, scope="function"),
                         c: Container = Depends(container)) -> Response:
    data, name = await brief.brief_file(c, tx, brief_id)
    return Response(content=data, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"', "X-Content-Type-Options": "nosniff"})


# --- regulatory corpus ---------------------------------------------------------------------------


@router.get("/corpus")
async def list_corpus(regime: str | None = None, topic: str | None = None, state: str | None = None,
                      q: str | None = Query(None, max_length=200), on: date | None = None, include_history: bool = False,
                      limit: int = 200, offset: int = 0, p: Principal = Depends(ASK), tx: Tx = Depends(tenant_tx, scope="function"),
                      c: Container = Depends(container)) -> dict[str, Any]:
    await corpus.ensure_loaded(c)
    return await corpus.list_chunks(tx, regime=regime, topic=topic, state=state, q=q, on=on,
                                    include_history=include_history, limit=limit, offset=offset)


@router.post("/corpus/reload")
async def reload_corpus(p: Principal = Depends(CURATE_STEP_UP), c: Container = Depends(container)) -> dict[str, Any]:
    return await corpus.reload(c)


@router.get("/corpus/{chunk_id}")
async def get_chunk(chunk_id: uuid.UUID, p: Principal = Depends(ASK), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await corpus.get_chunk(tx, chunk_id)


@router.post("/corpus/{chunk_id}/attestations", status_code=201)
async def attest_chunk(chunk_id: uuid.UUID, body: corpus.AttestationIn, p: Principal = Depends(CURATE_STEP_UP),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await corpus.attest(tx, p, chunk_id, body)


@router.get("/notes")
async def list_notes(limit: int = 100, offset: int = 0, p: Principal = Depends(ASK),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await corpus.list_notes(tx, limit=limit, offset=offset)


@router.post("/notes", status_code=201)
async def create_note(body: corpus.NoteIn, p: Principal = Depends(CURATE), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await corpus.create_note(tx, p, body)


@router.delete("/notes/{note_id}", status_code=204)
async def delete_note(note_id: uuid.UUID, p: Principal = Depends(CURATE), tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    await corpus.delete_note(tx, note_id)
    return Response(status_code=204)
