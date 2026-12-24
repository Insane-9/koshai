"""Audit & Trust API.

Audit (``audit.read`` / ``audit.manage``): detector runs, findings and suppressions, the
audit-log explorer and CSV export, chain verification, Benford, sampling and the external
auditor workspace (engagements, the audit pack, vouchers and their attachments).

Trust (``trust.read`` / ``trust.manage``): security events, sign-in anomalies, incidents
with their reporting clocks, containment (every action behind step-up and usable while the
workspace is frozen), workspace export and crypto-shred offboarding.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import BaseModel, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Forbidden
from koshai.modules.audit import common, engagements, lifecycle, service, telemetry, trust

router = APIRouter(tags=["audit", "trust"], dependencies=[Depends(telemetry.observe)])

OWNER_ROLE_KEY = "owner"


def _owner(p: Principal, what: str) -> None:
    """Some actions belong to the owner alone, whatever permissions another role carries."""
    if p.role_key != OWNER_ROLE_KEY or p.api_key_id is not None:
        raise Forbidden(f"Only a workspace owner can {what}.", code="owner_required")


def _csv(data: bytes, filename: str) -> Response:
    return Response(content=data, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"',
                             "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


def _file(data: bytes, meta: dict[str, Any], fallback: str) -> Response:
    name = str(meta.get("filename") or fallback).replace('"', "").replace("\r", "").replace("\n", "")
    return Response(content=data, media_type=str(meta.get("mime") or "application/octet-stream"),
                    headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
                             "X-Content-Type-Options": "nosniff"})


# =======================================================================================
# Request bodies
# =======================================================================================


class RunAuditIn(BaseModel):
    as_of: date | None = None
    detectors: list[str] | None = Field(default=None, max_length=50)


class DetectorPatchIn(BaseModel):
    enabled: bool | None = None
    params: dict[str, Any] | None = None


class DecideFindingIn(BaseModel):
    status: Literal["acknowledged", "resolved", "false_positive", "open"]
    note: common.OptionalNote | None = None
    suppress_days: int | None = Field(default=None, ge=1, le=service.MAX_SUPPRESSION_DAYS)
    suppress_scope: Literal["detector", "party", "account", "user"] | None = None


class SuppressionIn(BaseModel):
    detector: str = Field(min_length=2, max_length=41)
    reason: common.Note
    days: int = Field(ge=1, le=service.MAX_SUPPRESSION_DAYS)
    party_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    subject_user_id: uuid.UUID | None = None


class EngagementIn(BaseModel):
    firm_name: common.Name
    lead_auditor_name: common.Name
    lead_auditor_email: str | None = Field(default=None, max_length=254)
    period_from: date
    period_to: date
    starts_on: date
    ends_on: date
    scope_note: common.OptionalNote | None = None
    entity_ids: list[uuid.UUID] | None = Field(default=None, max_length=100)
    auditor_user_ids: list[uuid.UUID] | None = Field(default=None, max_length=50)


class EngagementPatchIn(BaseModel):
    ends_on: date | None = None
    scope_note: common.OptionalNote | None = None


class MemberIn(BaseModel):
    user_id: uuid.UUID


class CloseEngagementIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class ResolveEventIn(BaseModel):
    note: common.Note
    incident_id: uuid.UUID | None = None


class IncidentIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=8000)
    severity: Literal["SEV-1", "SEV-2", "SEV-3"] = "SEV-2"
    aware_at: datetime | None = None
    occurred_at: datetime | None = None
    personal_data_affected: bool | None = None


class IncidentPatchIn(BaseModel):
    status: Literal["open", "contained", "reported", "closed"] | None = None
    severity: Literal["SEV-1", "SEV-2", "SEV-3"] | None = None
    title: str | None = Field(default=None, min_length=3, max_length=200)
    description: str | None = Field(default=None, max_length=8000)
    personal_data_affected: bool | None = None
    affected_data: dict[str, Any] | None = None
    lead_user_id: uuid.UUID | None = None
    filings: dict[str, Any] | None = None
    not_reportable_reason: str | None = Field(default=None, max_length=2000)
    note: str | None = Field(default=None, max_length=2000)


class ReviewIn(BaseModel):
    summary: str = Field(min_length=10, max_length=8000)
    root_cause: str = Field(min_length=3, max_length=8000)
    impact: str | None = Field(default=None, max_length=8000)
    what_went_well: str | None = Field(default=None, max_length=8000)
    what_went_wrong: str | None = Field(default=None, max_length=8000)
    action_items: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


class ContainIn(BaseModel):
    action: Literal["freeze", "unfreeze", "revoke_sessions", "revoke_user_sessions", "revoke_api_keys",
                    "quarantine_connectors", "release_connectors", "snapshot"]
    reason: str = Field(min_length=3, max_length=1000)
    incident_id: uuid.UUID | None = None
    target_user_id: uuid.UUID | None = None
    include_current_session: bool = False


class ContainmentStepIn(BaseModel):
    reason: str = Field(min_length=3, max_length=1000)
    incident_id: uuid.UUID | None = None
    include_current_session: bool = False


class WorkspaceNameIn(BaseModel):
    workspace_name: str = Field(min_length=1, max_length=200)


class ConfirmOffboardingIn(BaseModel):
    workspace_name: str = Field(min_length=1, max_length=200)
    acknowledgement: str = Field(min_length=1, max_length=200)


# =======================================================================================
# Audit · runs, detectors, findings, suppressions
# =======================================================================================


@router.get("/audit/summary")
async def audit_summary(p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.summary(tx)


@router.get("/audit/detectors")
async def list_detectors(p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_detectors(tx)


@router.patch("/audit/detectors/{key}")
async def update_detector(key: str, body: DetectorPatchIn, p: Principal = Depends(require("audit.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.update_detector(tx, p, key, enabled=body.enabled, params=body.params)


@router.post("/audit/runs", status_code=201)
async def start_audit_run(body: RunAuditIn | None = None, p: Principal = Depends(require("audit.manage")),
                          tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await service.run_audit(c, tx, trigger_kind="manual", started_by=p.user_id,
                                   as_of=body.as_of if body else None, detector_keys=body.detectors if body else None)


@router.get("/audit/runs")
async def list_audit_runs(limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                          p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_runs(tx, limit=limit, offset=offset)


@router.get("/audit/findings")
async def list_audit_findings(status: str | None = None, severity: str | None = None, detector: str | None = None,
                              limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                              p: Principal = Depends(require("audit.read")),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_findings(tx, status=status, severity=severity, detector=detector, limit=limit,
                                       offset=offset)


@router.get("/audit/findings/{finding_id}")
async def get_audit_finding(finding_id: uuid.UUID, p: Principal = Depends(require("audit.read")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.get_finding(tx, finding_id)


@router.post("/audit/findings/{finding_id}/decide")
async def decide_audit_finding(finding_id: uuid.UUID, body: DecideFindingIn,
                               p: Principal = Depends(require("audit.manage")),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.decide_finding(tx, p, finding_id, status=body.status, note=body.note,
                                        suppress_days=body.suppress_days, suppress_scope=body.suppress_scope)


@router.get("/audit/suppressions")
async def list_suppressions(active_only: bool = False, p: Principal = Depends(require("audit.read")),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_suppressions(tx, active_only=active_only)


@router.post("/audit/suppressions", status_code=201)
async def create_suppression(body: SuppressionIn, p: Principal = Depends(require("audit.manage")),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.create_suppression(tx, p, detector=body.detector, reason=body.reason, days=body.days,
                                            party_id=body.party_id, account_id=body.account_id,
                                            subject_user_id=body.subject_user_id)


@router.post("/audit/suppressions/{suppression_id}/revoke")
async def revoke_suppression(suppression_id: uuid.UUID, p: Principal = Depends(require("audit.manage")),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.revoke_suppression(tx, p, suppression_id)


# =======================================================================================
# Audit · chains, Benford, sampling, the audit-log explorer
# =======================================================================================


@router.get("/audit/verify-chains")
async def verify_chains(p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.verify_chains(tx)


@router.get("/audit/benford")
async def benford_report(population: str | None = None, date_from: date | None = None, date_to: date | None = None,
                         p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.benford_report(tx, population=population, date_from=date_from, date_to=date_to)


@router.get("/audit/sample")
async def sample_entries(date_from: date, date_to: date, size: int = Query(default=25, ge=1, le=500),
                         method: Literal["monetary_unit", "random"] = "monetary_unit",
                         seed: str | None = Query(default=None, min_length=1, max_length=64),
                         min_amount_minor: int = Query(default=0, ge=0),
                         p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.sample_entries(tx, date_from=date_from, date_to=date_to, size=size, method=method,
                                            seed=seed, min_amount_minor=min_amount_minor,
                                            entity_ids=list(p.entity_scope) if p.entity_scope else None)


@router.get("/audit/log")
async def list_audit_log(actor_user_id: uuid.UUID | None = None, action: str | None = None,
                         action_prefix: str | None = Query(default=None, max_length=100),
                         subject_type: str | None = None, subject_id: str | None = None,
                         date_from: date | None = None, date_to: date | None = None,
                         limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                         p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.list_audit_log(tx, limit=limit, offset=offset, actor_user_id=actor_user_id, action=action,
                                        action_prefix=action_prefix, subject_type=subject_type, subject_id=subject_id,
                                        date_from=date_from, date_to=date_to)


@router.get("/audit/log/export")
async def export_audit_log(actor_user_id: uuid.UUID | None = None, action: str | None = None,
                           action_prefix: str | None = Query(default=None, max_length=100),
                           subject_type: str | None = None, subject_id: str | None = None,
                           date_from: date | None = None, date_to: date | None = None,
                           p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> Response:
    data, _ = await service.export_audit_log_csv(tx, actor_user_id=actor_user_id, action=action,
                                                 action_prefix=action_prefix, subject_type=subject_type,
                                                 subject_id=subject_id, date_from=date_from, date_to=date_to)
    return _csv(data, "audit-log.csv")


@router.get("/audit/log/subjects/{subject_type}/{subject_id}")
async def subject_history(subject_type: str, subject_id: str, p: Principal = Depends(require("audit.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await service.subject_history(tx, subject_type, subject_id)


# =======================================================================================
# Audit · external-auditor engagements
# =======================================================================================


@router.get("/audit/engagements")
async def list_engagements(p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.list_engagements(tx, p)


@router.post("/audit/engagements", status_code=201)
async def create_engagement(body: EngagementIn, p: Principal = Depends(require("audit.manage", step_up=True)),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    _owner(p, "open an audit engagement")
    return await engagements.create_engagement(
        tx, p, firm_name=body.firm_name, lead_auditor_name=body.lead_auditor_name,
        lead_auditor_email=body.lead_auditor_email, period_from=body.period_from, period_to=body.period_to,
        starts_on=body.starts_on, ends_on=body.ends_on, scope_note=body.scope_note, entity_ids=body.entity_ids,
        auditor_user_ids=body.auditor_user_ids)


@router.get("/audit/engagements/{engagement_id}")
async def get_engagement(engagement_id: uuid.UUID, p: Principal = Depends(require("audit.read")),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.get_engagement(tx, p, engagement_id)


@router.patch("/audit/engagements/{engagement_id}")
async def update_engagement(engagement_id: uuid.UUID, body: EngagementPatchIn,
                            p: Principal = Depends(require("audit.manage", step_up=True)),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    _owner(p, "change an audit engagement")
    return await engagements.update_engagement(tx, p, engagement_id, ends_on=body.ends_on, scope_note=body.scope_note)


@router.post("/audit/engagements/{engagement_id}/members")
async def add_engagement_member(engagement_id: uuid.UUID, body: MemberIn,
                                p: Principal = Depends(require("audit.manage", step_up=True)),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    _owner(p, "grant auditor access")
    return await engagements.add_member(tx, p, engagement_id, body.user_id)


@router.delete("/audit/engagements/{engagement_id}/members/{user_id}")
async def remove_engagement_member(engagement_id: uuid.UUID, user_id: uuid.UUID,
                                   p: Principal = Depends(require("audit.manage")),
                                   tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await engagements.remove_member(c, tx, p, engagement_id, user_id)


@router.post("/audit/engagements/{engagement_id}/close")
async def close_engagement(engagement_id: uuid.UUID, body: CloseEngagementIn | None = None,
                           p: Principal = Depends(require("audit.manage")),
                           tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    # Ending access early only ever reduces exposure, so it needs no step-up.
    return await engagements.close_engagement(c, tx, p, engagement_id, reason=body.reason if body else None)


@router.get("/audit/engagements/{engagement_id}/pack")
async def engagement_pack(engagement_id: uuid.UUID, p: Principal = Depends(require("audit.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.pack(tx, p, engagement_id)


@router.get("/audit/engagements/{engagement_id}/vouchers")
async def engagement_vouchers(engagement_id: uuid.UUID, limit: int = Query(default=50, ge=1, le=200),
                              offset: int = Query(default=0, ge=0), p: Principal = Depends(require("audit.read")),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.vouchers(tx, p, engagement_id, limit=limit, offset=offset)


@router.get("/audit/engagements/{engagement_id}/vouchers/{entry_id}")
async def engagement_voucher(engagement_id: uuid.UUID, entry_id: uuid.UUID,
                             p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.voucher(tx, p, engagement_id, entry_id)


@router.get("/audit/engagements/{engagement_id}/vouchers/{entry_id}/attachments/{object_id}")
async def engagement_attachment(engagement_id: uuid.UUID, entry_id: uuid.UUID, object_id: uuid.UUID,
                                p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function"),
                                c: Container = Depends(container)) -> Response:
    data, meta = await engagements.attachment(c, tx, p, engagement_id, entry_id, object_id)
    return _file(data, meta, "attachment")


@router.get("/audit/engagements/{engagement_id}/sample")
async def engagement_sample(engagement_id: uuid.UUID, size: int = Query(default=25, ge=1, le=500),
                            method: Literal["monetary_unit", "random"] = "monetary_unit",
                            seed: str | None = Query(default=None, min_length=1, max_length=64),
                            min_amount_minor: int = Query(default=0, ge=0),
                            p: Principal = Depends(require("audit.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await engagements.engagement_sample(tx, p, engagement_id, size=size, method=method, seed=seed,
                                               min_amount_minor=min_amount_minor)


# =======================================================================================
# Trust · overview, events, telemetry
# =======================================================================================


@router.get("/trust/overview")
async def trust_overview(p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function"),
                         c: Container = Depends(container)) -> dict[str, Any]:
    assert p.org_id is not None
    return await telemetry.overview(c, tx, p.org_id)


@router.get("/trust/events")
async def list_security_events(severity: str | None = None, kind: str | None = None, unresolved_only: bool = False,
                               user_id: uuid.UUID | None = None, date_from: date | None = None,
                               date_to: date | None = None, limit: int = Query(default=50, ge=1, le=200),
                               offset: int = Query(default=0, ge=0), p: Principal = Depends(require("trust.read")),
                               tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.list_security_events(tx, severity=severity, kind=kind, unresolved_only=unresolved_only,
                                            user_id=user_id, date_from=date_from, date_to=date_to, limit=limit,
                                            offset=offset)


@router.post("/trust/events/{event_id}/resolve")
async def resolve_security_event(event_id: int, body: ResolveEventIn, p: Principal = Depends(require("trust.manage")),
                                 tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.resolve_security_event(tx, p, event_id, note=body.note, incident_id=body.incident_id)


@router.get("/trust/sign-in-anomalies")
async def sign_in_anomalies(p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function"),
                            c: Container = Depends(container)) -> dict[str, Any]:
    assert p.org_id is not None
    return await telemetry.sign_in_anomalies(c, tx, p.org_id)


@router.get("/trust/access")
async def access_overview(p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function"),
                          c: Container = Depends(container)) -> dict[str, Any]:
    assert p.org_id is not None
    return await telemetry.access_overview(c, tx, p.org_id)


@router.get("/trust/data-access")
async def data_access_log(actor_user_id: uuid.UUID | None = None, limit: int = Query(default=50, ge=1, le=200),
                          offset: int = Query(default=0, ge=0), p: Principal = Depends(require("trust.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await telemetry.data_access_log(tx, actor_user_id=actor_user_id, limit=limit, offset=offset)


@router.get("/trust/obligations")
async def reporting_obligations(p: Principal = Depends(require("trust.read")),
                                tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.reporting_obligations(tx)


# =======================================================================================
# Trust · incidents
# =======================================================================================


@router.get("/trust/incidents")
async def list_incidents(status: str | None = None, severity: str | None = None,
                         limit: int = Query(default=50, ge=1, le=200), offset: int = Query(default=0, ge=0),
                         p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.list_incidents(tx, status=status, severity=severity, limit=limit, offset=offset)


@router.post("/trust/incidents", status_code=201)
async def create_incident(body: IncidentIn, p: Principal = Depends(require("trust.manage", allow_frozen=True)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.create_incident(tx, p, title=body.title, description=body.description, severity=body.severity,
                                       aware_at=body.aware_at, occurred_at=body.occurred_at,
                                       personal_data_affected=body.personal_data_affected)


@router.get("/trust/incidents/{incident_id}")
async def get_incident(incident_id: uuid.UUID, p: Principal = Depends(require("trust.read")),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.get_incident(tx, incident_id)


@router.get("/trust/incidents/{incident_id}/clocks")
async def incident_clocks(incident_id: uuid.UUID, p: Principal = Depends(require("trust.read")),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.incident_clocks(tx, incident_id)


@router.patch("/trust/incidents/{incident_id}")
async def update_incident(incident_id: uuid.UUID, body: IncidentPatchIn,
                          p: Principal = Depends(require("trust.manage", allow_frozen=True)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.update_incident(
        tx, p, incident_id, status=body.status, personal_data_affected=body.personal_data_affected,
        filings=body.filings, not_reportable_reason=body.not_reportable_reason, note=body.note, title=body.title,
        description=body.description, severity=body.severity, affected_data=body.affected_data,
        lead_user_id=body.lead_user_id)


@router.post("/trust/incidents/{incident_id}/review")
async def record_review(incident_id: uuid.UUID, body: ReviewIn,
                        p: Principal = Depends(require("trust.manage", allow_frozen=True)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.record_review(tx, p, incident_id, summary=body.summary, root_cause=body.root_cause,
                                     impact=body.impact, what_went_well=body.what_went_well,
                                     what_went_wrong=body.what_went_wrong, action_items=body.action_items)


@router.post("/trust/incidents/{incident_id}/certin-draft")
async def certin_report_draft(incident_id: uuid.UUID, p: Principal = Depends(require("trust.manage", allow_frozen=True)),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.certin_report_draft(tx, p, incident_id)


# =======================================================================================
# Trust · containment (step-up, idempotent, audited, usable while frozen)
# =======================================================================================


@router.get("/trust/containment")
async def containment_state(p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await trust.containment_state(tx)


@router.post("/trust/contain")
async def execute_containment(body: ContainIn,
                              p: Principal = Depends(require("trust.manage", step_up=True, allow_frozen=True)),
                              tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await trust.contain(c, tx, p, action=body.action, reason=body.reason, incident_id=body.incident_id,
                               target_user_id=body.target_user_id, include_current_session=body.include_current_session)


async def _step(c: Container, tx: Tx, p: Principal, action: str, body: ContainmentStepIn) -> dict[str, Any]:
    return await trust.contain(c, tx, p, action=action, reason=body.reason, incident_id=body.incident_id,
                               include_current_session=body.include_current_session)


_CONTAIN = require("trust.manage", step_up=True, allow_frozen=True)


@router.post("/trust/containment/revoke-sessions")
async def contain_revoke_sessions(body: ContainmentStepIn, p: Principal = Depends(_CONTAIN),
                                  tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await _step(c, tx, p, "revoke_sessions", body)


@router.post("/trust/containment/revoke-api-keys")
async def contain_revoke_api_keys(body: ContainmentStepIn, p: Principal = Depends(_CONTAIN),
                                  tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await _step(c, tx, p, "revoke_api_keys", body)


@router.post("/trust/containment/freeze")
async def contain_freeze(body: ContainmentStepIn, p: Principal = Depends(_CONTAIN),
                         tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await _step(c, tx, p, "freeze", body)


@router.post("/trust/containment/unfreeze")
async def contain_unfreeze(body: ContainmentStepIn, p: Principal = Depends(_CONTAIN),
                           tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await _step(c, tx, p, "unfreeze", body)


@router.post("/trust/containment/quarantine-integrations")
async def contain_quarantine(body: ContainmentStepIn, p: Principal = Depends(_CONTAIN),
                             tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await _step(c, tx, p, "quarantine_connectors", body)


# =======================================================================================
# Trust · data lifecycle (owner, step-up)
# =======================================================================================


@router.get("/trust/exports")
async def list_exports(p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await lifecycle.list_exports(tx)


@router.post("/trust/exports", status_code=201)
async def request_export(p: Principal = Depends(require("trust.manage", step_up=True)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await lifecycle.request_export(tx, p)


@router.get("/trust/exports/{export_id}/download")
async def download_export(export_id: uuid.UUID, p: Principal = Depends(require("trust.manage", step_up=True)),
                          tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> Response:
    data, meta = await lifecycle.download_export(c, tx, p, export_id)
    return _file(data, meta, "koshai-export.zip")


@router.get("/trust/offboarding")
async def offboarding_status(p: Principal = Depends(require("trust.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await lifecycle.offboarding_status(tx)


@router.post("/trust/offboarding", status_code=201)
async def request_offboarding(body: WorkspaceNameIn, p: Principal = Depends(require("trust.manage", step_up=True)),
                              tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await lifecycle.request_offboarding(tx, p, body.workspace_name)


@router.post("/trust/offboarding/{request_id}/cancel")
async def cancel_offboarding(request_id: uuid.UUID, p: Principal = Depends(require("trust.manage")),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await lifecycle.cancel_offboarding(tx, p, request_id)


@router.post("/trust/offboarding/{request_id}/confirm")
async def confirm_offboarding(request_id: uuid.UUID, body: ConfirmOffboardingIn,
                              p: Principal = Depends(require("trust.manage", step_up=True)),
                              tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await lifecycle.confirm_offboarding(c, tx, p, request_id, workspace_name=body.workspace_name,
                                               acknowledgement=body.acknowledgement)
