"""Capture drafts: storage, review state, confirmation.

The life of a draft:

    draft ──────────────► confirmed ──(approval)──► posted
      ▲  │                    │                       ▲
      │  ├─► needs_clarification (a question is open) │ solo workspace: immediately
      │  ├─► needs_attention (locked period, unreadable document, …)
      │  └─► discarded
      └───── rejected (approver said no — editable again)      rejected + refusal_reason = refused input, final

Nothing here writes to the ledger. ``confirm`` hands the draft either to the module that
claimed its kind (``CAPTURE_CONSUMERS``) or to ``ledger.propose_journal`` — i.e. to the
approval engine, which posts at once for a solo founder and waits for a second person in a team.
"""

from __future__ import annotations

import contextlib
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import structlog
from pydantic import ValidationError

from koshai.ai.usage import Usage
from koshai.core import statutory
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Forbidden, Invalid, NotFound
from koshai.core.registry import CAPTURE_CONSUMERS
from koshai.modules.capture import config, journal, readback, review
from koshai.modules.capture.nlu import dates
from koshai.modules.capture.nlu.intent import (
    AUTO_CONFIRM_THRESHOLD,
    INCOME_LIKE,
    MONEY_KINDS,
    Account,
    CaptureIntent,
    Dimension,
    Memory,
    TaxIntent,
    WorkspaceContext,
    counterparty_key,
)
from koshai.modules.ledger import service as ledger

log = structlog.get_logger("capture")

OPEN_STATUSES = ("draft", "needs_clarification", "needs_attention")
GST_RATE_RULE = "gst.rate"  # params: {"rate_bps": int}; key = expense/income account system_key, or "" for the default
GST_SLABS_RULE = "gst.rate_slabs"  # params: {"rates_bps": [int, ...]}

_EFFECTIVE_STATUS = (
    "CASE WHEN d.status = 'confirmed' AND jp.status = 'posted' THEN 'posted' "
    "     WHEN d.status = 'confirmed' AND jp.status IN ('rejected', 'cancelled', 'failed') THEN 'rejected' "
    "     ELSE d.status END")
_SELECT = (  # constants only; every value is a bound parameter
    "SELECT d.id, d.created_by, d.source, d.kind, d.status, d.status_reason, d.refusal_reason, d.transcript, d.language, "  # noqa: S608
    "       d.audio_object_id, encode(d.audio_sha256, 'hex') AS audio_sha256, d.document_object_id, "
    "       encode(d.document_sha256, 'hex') AS document_sha256, d.intent, d.proposed_journal, d.confidences, "
    "       d.confidence_bps, d.clarifications, d.warnings, d.extracted, d.amount_minor, d.currency, d.entry_date, "
    "       d.counterparty, d.client_id, d.captured_at, d.latency, d.journal_proposal_id, d.approval_request_id, "
    "       d.posted_entry_id, d.consumer_result, d.reviewed_by, d.confirmed_at, d.discarded_at, d.created_at, d.updated_at, "
    "       u.full_name AS created_by_name, so.filename AS document_filename, so.mime AS document_mime, "
    "       jp.status AS proposal_status, jp.posted_entry_id AS proposal_entry_id, ar.status AS approval_status, "
    "       (SELECT jsonb_agg(jsonb_build_object('field', e.field, 'value', e.value, 'object_id', e.object_id) ORDER BY e.created_at) "
    "          FROM entry_details e WHERE e.org_id = d.org_id AND e.draft_id = d.id) AS details, "
    f"      {_EFFECTIVE_STATUS} AS effective_status "
    "FROM capture_drafts d JOIN users u ON u.id = d.created_by "
    "LEFT JOIN stored_objects so ON so.org_id = d.org_id AND so.id = d.document_object_id "
    "LEFT JOIN journal_proposals jp ON jp.org_id = d.org_id AND jp.id = d.journal_proposal_id "
    "LEFT JOIN approval_requests ar ON ar.org_id = d.org_id AND ar.id = d.approval_request_id "
    "WHERE d.org_id = app.current_org() ")


# ---------------------------------------------------------------------------------------
# Plumbing
# ---------------------------------------------------------------------------------------


@asynccontextmanager
async def scope(c: Container, p: Principal) -> AsyncIterator[Tx]:
    """A tenant transaction for this principal, for handlers that must not hold one across a model call."""
    assert p.org_id is not None
    async with c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind, db_role="auditor" if p.is_auditor else "app",
                           request_id=p.request_id, request_ip=p.ip, session_id=p.session_id) as tx:
        yield tx


def can_read(p: Principal, row: dict[str, Any]) -> bool:
    return p.can("capture.read") or p.can("capture.review") or (p.can("capture.create") and row["created_by"] == p.user_id)


def can_edit(p: Principal, row: dict[str, Any]) -> bool:
    return p.can("capture.review") or (p.can("capture.create") and row["created_by"] == p.user_id)


async def workspace_settings(tx: Tx) -> dict[str, Any]:
    settings = await tx.fetch_val("SELECT settings FROM organizations WHERE id = app.current_org()")
    section = (settings or {}).get("capture") if isinstance(settings, dict) else None
    return section if isinstance(section, dict) else {}


_KINDS = {"saas": "a software company", "agency": "an agency that sells services", "manufacturing": "a manufacturer", "d2c": "a shop or online seller"}


async def _business(tx: Tx) -> str:
    row = await tx.fetch_one("SELECT name, industry FROM organizations WHERE id = app.current_org()")
    return "" if row is None else ", ".join(x for x in (str(row["name"])[:80], _KINDS.get(row["industry"] or "")) if x)


async def load_context(tx: Tx, *, today: date | None = None) -> WorkspaceContext:
    """Everything the rule-based analysis needs from the workspace, in one short read."""
    accounts = [Account(r["id"], r["code"], r["name"], r["type"], r["subtype"], r["system_key"], r["is_cash"])
                for r in await tx.fetch_all(
                    "SELECT id, code, name, type, subtype, system_key, is_cash FROM accounts "
                    "WHERE org_id = app.current_org() AND is_active AND is_postable ORDER BY code")]
    memory = {(r["counterparty_key"], r["kind"]): Memory(r["counterparty"], r["kind"], r["category_account_id"],
                                                         r["payment_account_id"], r["hits"])
              for r in await tx.fetch_all(
                  "SELECT counterparty_key, counterparty, kind, category_account_id, payment_account_id, hits "
                  "FROM capture_account_memory WHERE org_id = app.current_org() ORDER BY last_used_at DESC LIMIT 2000")}
    keyterms = [r["term"] for r in await tx.fetch_all(
        "SELECT term FROM capture_keyterms WHERE org_id = app.current_org() ORDER BY created_at LIMIT 50")]
    centers = [Dimension(r["id"], r["code"], r["name"]) for r in await tx.fetch_all(
        "SELECT id, code, name FROM org_nodes WHERE org_id = app.current_org() AND status = 'active' ORDER BY name LIMIT 500")]
    projects = [Dimension(r["id"], r["code"], r["name"]) for r in await tx.fetch_all(
        "SELECT id, code, name FROM dimension_values WHERE org_id = app.current_org() AND kind = 'project' "
        "AND status = 'active' ORDER BY name LIMIT 500")]
    settings = await workspace_settings(tx)
    default_payment: uuid.UUID | None = None
    with contextlib.suppress(ValueError, TypeError, AttributeError):
        default_payment = uuid.UUID(str(settings.get("default_payment_account_id")))
    return WorkspaceContext(
        accounts=accounts, memory=memory, keyterms=keyterms, cost_centers=centers, projects=projects,
        default_payment_account_id=default_payment, today=today or dates.today_ist(),
        prism_thresholds=config.prism_thresholds(settings), retain_audio=settings.get("retain_audio") is True, business=await _business(tx))


async def record_usage(tx: Tx, p: Principal, used: list[Usage], draft_id: uuid.UUID | None = None, *,
                       module: str = "capture") -> None:
    for item in used:
        await tx.execute(
            "INSERT INTO ai_usage (org_id, user_id, module, draft_id, capability, provider, model, input_tokens, "
            " output_tokens, reasoning_tokens, cached_tokens, audio_ms, characters, pages, images, latency_ms, attempts, "
            " ok, error_code, request_id) VALUES (app.current_org(), %(u)s, %(mod)s, %(d)s, %(cap)s, %(prov)s, %(model)s, "
            " %(it)s, %(ot)s, %(rt)s, %(ct)s, %(am)s, %(ch)s, %(pg)s, %(im)s, %(lat)s, %(att)s, %(ok)s, %(err)s, %(rid)s)",
            {"u": p.user_id, "mod": module, "d": draft_id, "cap": item.capability, "prov": item.provider, "model": item.model,
             "it": item.input_tokens, "ot": item.output_tokens, "rt": item.reasoning_tokens, "ct": item.cached_tokens,
             "am": item.audio_ms, "ch": item.characters, "pg": item.pages, "im": item.images, "lat": item.latency_ms,
             "att": item.attempts, "ok": item.ok, "err": (item.error_code or "")[:100] or None,
             "rid": (item.request_id or "")[:200] or None})


# ---------------------------------------------------------------------------------------
# Finalising: tax rules, open questions, proposed journal, status
# ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class Finalised:
    intent: CaptureIntent
    confidences: dict[str, float]
    status: str
    status_reason: str | None
    clarifications: list[dict[str, Any]]
    warnings: list[dict[str, str]]
    proposed_journal: dict[str, Any] | None
    confidence: float


def _warn(warnings: list[dict[str, str]], code: str, message: str) -> None:
    if not any(w.get("code") == code for w in warnings):
        warnings.append({"code": code, "message": message})


def _drop(warnings: list[dict[str, str]], *codes: str) -> list[dict[str, str]]:
    return [w for w in warnings if w.get("code") not in codes]


async def _resolve_tax(tx: Tx, intent: CaptureIntent, confidences: dict[str, float], hints: review.Hints,
                       warnings: list[dict[str, str]], ctx: WorkspaceContext) -> None:
    """GST rate from the user's own words or from a statutory rule on file — never from code."""
    tax = intent.tax
    if tax is None or tax.treatment == "none" or intent.kind not in MONEY_KINDS or intent.kind == "transfer":
        if tax is not None and (tax.treatment == "none" or intent.kind == "transfer"):
            intent.tax = None
        return
    on = intent.entry_date or ctx.today or dates.today_ist()
    slabs: list[int] = []
    slab_rule = await statutory.find(tx, GST_SLABS_RULE, on=on)
    if slab_rule is not None and isinstance(slab_rule.get("rates_bps"), list):
        slabs = [r for r in slab_rule.get("rates_bps") if isinstance(r, int) and not isinstance(r, bool) and 0 <= r <= 10_000]
    if tax.components or tax.tax_minor is not None:
        pass  # explicit tax amounts (a document, or "plus 1,800 GST"): nothing to look up
    elif tax.rate_bps is None:
        account = ctx.account(intent.category_account.id) if intent.category_account else None
        rule = None
        if account is not None and account.system_key:
            rule = await statutory.find(tx, GST_RATE_RULE, on=on, key=account.system_key)
        rule = rule or await statutory.find(tx, GST_RATE_RULE, on=on)
        rate = rule.get("rate_bps") if rule is not None else None
        if rule is not None and isinstance(rate, int) and not isinstance(rate, bool) and 0 <= rate <= 10_000:
            tax.rate_bps, tax.rate_source, tax.citation = rate, "rule", rule.citation()
            if not rule.verified:
                _warn(warnings, "gst_rate_unverified",
                      f"GST at {rate / 100:g}% comes from a rule that has not been verified ({rule.source_ref}). Confirm with your CA.")
        else:
            hints.tax_rate_missing = True
            hints.tax_rate_options = slabs
    elif slabs and tax.rate_bps not in slabs:
        confidences["tax"] = min(confidences.get("tax", 0.9), 0.5)
        _warn(warnings, "gst_rate_unusual", f"{tax.rate_bps / 100:g}% is not a GST rate on file for {on.isoformat()}. Please check it.")
    if tax.supply is None:
        tax.supply, tax.supply_assumed = "intra", True
    if tax.supply_assumed and not tax.components:
        _warn(warnings, "gst_supply_assumed", "GST was split as CGST + SGST (same-state supply). Switch to IGST if the "
                                              "supplier is in another state.")


async def _period_problem(tx: Tx, p: Principal | None, on: date) -> str | None:
    """Why an entry dated ``on`` could not be posted right now, or None."""
    today = dates.today_ist()
    if on > today + timedelta(days=366):
        return f"{on.isoformat()} is more than a year in the future."
    period = await tx.fetch_one(
        "SELECT name, status FROM fiscal_periods WHERE org_id = app.current_org() AND %(d)s BETWEEN start_date AND end_date",
        {"d": on})
    if period is None:
        earliest = await tx.fetch_val("SELECT min(start_date) FROM fiscal_years WHERE org_id = app.current_org()")
        if earliest is not None and on < earliest:
            return (f"{on.isoformat()} is before this workspace's first financial year. "
                    "Change the date, or ask a period manager to open that year.")
        return None  # later years are created on demand when the entry is posted
    if period["status"] == "locked":
        return (f"The books for {period['name']} are locked, so an entry dated {on.isoformat()} cannot be posted. "
                "Change the date or ask for an audited re-open of the period.")
    if period["status"] == "soft_closed" and not (p is not None and p.can("ledger.periods.manage")):
        return (f"{period['name']} is closed for adjustments. Change the date, or ask a period manager to post this entry.")
    return None


async def finalise(tx: Tx, p: Principal | None, ctx: WorkspaceContext, intent: CaptureIntent, confidences: dict[str, float],
                   warnings: list[dict[str, str]], *, draft_id: uuid.UUID, source: str, hints: review.Hints | None = None,
                   previous: list[dict[str, Any]] | None = None, attention: str | None = None) -> Finalised:
    """Deterministically derive status, open questions and the proposed entry from an intent."""
    hints = hints or review.Hints()
    warnings = _drop(list(warnings), "low_confidence", "locked_period", "gst_supply_assumed", "gst_rate_unusual",
                     "gst_rate_unverified", "not_postable")
    confidences = dict(confidences)
    await _resolve_tax(tx, intent, confidences, hints, warnings, ctx)
    evaluation = review.evaluate(intent, confidences, ctx, hints=hints, previous=previous)

    proposed: dict[str, Any] | None = None
    blocker: str | None = None
    if intent.kind in MONEY_KINDS and not evaluation.clarifications:
        try:
            proposed = journal.preview(journal.build_journal(intent, ctx, draft_id=draft_id, source=source), ctx)
        except journal.NotReady as exc:
            blocker = str(exc)
        except (ValidationError, ValueError) as exc:  # e.g. the tax swallowed the whole amount
            blocker = f"This entry cannot be balanced: {str(exc)[:200]}"

    status, reason = "draft", None
    if evaluation.clarifications:
        status = "needs_clarification"
    if blocker is not None:
        status, reason = "needs_attention", blocker
        _warn(warnings, "not_postable", blocker)
    if intent.kind in MONEY_KINDS and intent.entry_date is not None:
        problem = await _period_problem(tx, p, intent.entry_date)
        if problem is not None:
            status, reason = "needs_attention", problem
            _warn(warnings, "locked_period", problem)
    if attention is not None:
        status, reason = "needs_attention", attention
    if evaluation.low_confidence and status == "draft":
        _warn(warnings, "low_confidence", "Some details were uncertain. Check the highlighted fields before confirming.")
    return Finalised(intent, confidences, status, reason, [q.as_dict() for q in evaluation.clarifications], warnings,
                     proposed, evaluation.confidence)


def can_auto_confirm(row: dict[str, Any]) -> bool:
    """Automation (rules, workflows) may confirm only complete drafts at or above the confidence bar."""
    return row["status"] == "draft" and not row["refusal_reason"] and \
        row["confidence_bps"] >= int(AUTO_CONFIRM_THRESHOLD * 10_000)


def _columns(f: Finalised) -> dict[str, Any]:
    intent = f.intent
    return {
        "kind": intent.kind, "status": f.status, "reason": f.status_reason, "intent": J(intent.model_dump(mode="json")),
        "journal": J(f.proposed_journal) if f.proposed_journal is not None else None,
        "conf": J({k: round(v, 3) for k, v in f.confidences.items()}), "bps": round(f.confidence * 10_000),
        "clar": J(f.clarifications), "warn": J(f.warnings), "amount": intent.amount_minor,
        "entry_date": intent.entry_date, "party": (intent.counterparty or None),
    }


_UPDATE = (
    "UPDATE capture_drafts SET kind = %(kind)s, status = %(status)s, status_reason = %(reason)s, intent = %(intent)s, "
    "proposed_journal = %(journal)s, confidences = %(conf)s, confidence_bps = %(bps)s, clarifications = %(clar)s, "
    "warnings = %(warn)s, amount_minor = %(amount)s, entry_date = %(entry_date)s, counterparty = %(party)s ")


# ---------------------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------------------


def present(row: dict[str, Any]) -> dict[str, Any]:
    """The API shape of a draft (the web client's contract)."""
    intent_raw = row["intent"] or {}
    try:
        intent = CaptureIntent.model_validate(intent_raw)
    except ValidationError:
        intent = CaptureIntent(kind=row["kind"])
    status = row.get("effective_status") or row["status"]
    posted_entry = row["posted_entry_id"] or row.get("proposal_entry_id")
    confidences: dict[str, Any] = row["confidences"] or {}
    clarifications: list[dict[str, Any]] = row["clarifications"] or []

    tax: dict[str, Any] | None = None
    if intent.tax is not None:
        tax_minor = intent.tax.tax_minor
        if tax_minor is None and intent.amount_minor is not None:
            with contextlib.suppress(journal.NotReady):
                tax_minor = journal.split_tax(intent.amount_minor, intent.tax).tax_minor
        tax = {"treatment": intent.tax.treatment, "rate_bps": intent.tax.rate_bps, "tax_minor": tax_minor,
               "supply": intent.tax.supply, "supply_assumed": intent.tax.supply_assumed,
               "rate_source": intent.tax.rate_source, "components": intent.tax.components, "citation": intent.tax.citation}

    def ref(account: Any) -> dict[str, Any] | None:
        return {"id": str(account.id), "code": account.code, "name": account.name} if account is not None else None

    result: dict[str, Any] | None = None
    if row["consumer_result"]:
        consumer = dict(row["consumer_result"])
        result = {"type": consumer.get("type"), "id": consumer.get("id"), "status": consumer.get("status") or status,
                  "posted_entry_id": consumer.get("posted_entry_id"), "approval_request_id": consumer.get("approval_request_id")}
    elif row["journal_proposal_id"] is not None:
        result = {"type": "journal_proposal", "id": str(row["journal_proposal_id"]),
                  "status": row.get("proposal_status") or status,
                  "posted_entry_id": str(posted_entry) if posted_entry else None,
                  "approval_request_id": str(row["approval_request_id"]) if row["approval_request_id"] else None,
                  "approval_status": row.get("approval_status")}
    document: dict[str, Any] | None = None
    if row["document_object_id"] is not None:
        document = {"object_id": str(row["document_object_id"]), "filename": row.get("document_filename"),
                    "mime": row.get("document_mime"), "sha256": row.get("document_sha256")}
    latency: dict[str, Any] = row["latency"] or {}
    names = ("amount_minor", "category_account", "payment_account", "entry_date", "counterparty")
    field_confidence = {name: float(confidences.get(name, 0.0)) for name in names}
    field_confidence.update({k: float(v) for k, v in confidences.items() if k not in field_confidence})
    return {
        "id": str(row["id"]), "status": status, "status_reason": row["status_reason"], "source": row["source"],
        "kind": row["kind"], "transcript": row["transcript"], "language": row["language"],
        "created_at": row["created_at"], "updated_at": row["updated_at"], "captured_at": row["captured_at"],
        "created_by": str(row["created_by"]), "created_by_name": row.get("created_by_name"),
        "client_id": row["client_id"], "confidence": row["confidence_bps"] / 10_000,
        "low_confidence": row["confidence_bps"] < int(AUTO_CONFIRM_THRESHOLD * 10_000),
        "fields": {
            "amount_minor": intent.amount_minor, "currency": intent.currency,
            "entry_date": intent.entry_date.isoformat() if intent.entry_date else None,
            "counterparty": intent.counterparty, "memo": intent.memo,
            "category_account": ref(intent.category_account), "payment_account": ref(intent.payment_account),
            "transfer_to_account": ref(intent.transfer_to_account),
            "cost_center_id": str(intent.cost_center_id) if intent.cost_center_id else None,
            "cost_center_name": intent.cost_center_name,
            "project_id": str(intent.project_id) if intent.project_id else None, "project_name": intent.project_name,
            "reference": intent.reference, "tax": tax,
        },
        "field_confidence": field_confidence,
        "proposed_journal": row["proposed_journal"],
        "clarification": clarifications[0] if clarifications and status == "needs_clarification" else None,
        "clarifications": clarifications if status == "needs_clarification" else [],
        "warnings": row["warnings"] or [],
        "refusal_reason": row["refusal_reason"],
        "document": document,
        "details": row.get("details") or [],
        "audio": {"sha256": row["audio_sha256"], "retained": row["audio_object_id"] is not None} if row["audio_sha256"] else None,
        "extracted": row["extracted"],
        "result": result,
        "metrics": {"asr_ms": latency.get("asr_ms"), "nlu_ms": latency.get("nlu_ms"),
                    "extract_ms": latency.get("extract_ms"), "total_ms": latency.get("total_ms")},
    }


async def fetch(tx: Tx, draft_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    if lock:  # lock the draft row itself first (outer joins cannot be locked)
        await tx.fetch_val("SELECT id FROM capture_drafts WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                           {"i": draft_id})
    row = await tx.fetch_one(_SELECT + "AND d.id = %(i)s", {"i": draft_id})
    if row is None:
        raise NotFound("Capture draft not found.")
    return row


async def get_draft(tx: Tx, p: Principal, draft_id: uuid.UUID) -> dict[str, Any]:
    row = await fetch(tx, draft_id)
    if not can_read(p, row):
        raise NotFound("Capture draft not found.")  # do not reveal that someone else's draft exists
    return row


async def find_by_client_id(tx: Tx, p: Principal, client_id: str | None) -> dict[str, Any] | None:
    """Offline idempotency: the draft already created for this device-side id, if any."""
    if not client_id:
        return None
    row = await tx.fetch_one(_SELECT + "AND d.client_id = %(c)s", {"c": client_id})
    if row is None:
        return None
    if not can_read(p, row):
        raise Conflict("That client_id was already used by another capture.", code="client_id_in_use")
    return row


async def list_drafts(tx: Tx, p: Principal, *, status: str | None, source: str | None, kind: str | None, mine: bool,
                      q: str | None, date_from: date | None, date_to: date | None, limit: int, offset: int
                      ) -> dict[str, Any]:
    own_only = mine or not (p.can("capture.read") or p.can("capture.review"))
    rows = await tx.fetch_all(
        "SELECT x.*, count(*) OVER () AS total FROM (" + _SELECT + ") x "  # noqa: S608 - constant SQL, bound params
        "WHERE (%(status)s::text IS NULL OR x.effective_status = %(status)s) "
        "AND (%(source)s::text IS NULL OR x.source = %(source)s) AND (%(kind)s::text IS NULL OR x.kind = %(kind)s) "
        "AND (NOT %(own)s OR x.created_by = %(me)s) "
        "AND (%(df)s::date IS NULL OR x.entry_date >= %(df)s) AND (%(dt)s::date IS NULL OR x.entry_date <= %(dt)s) "
        "AND (%(q)s::text IS NULL OR x.transcript ILIKE '%%' || %(q)s || '%%' OR x.counterparty ILIKE '%%' || %(q)s || '%%') "
        "ORDER BY x.created_at DESC, x.id LIMIT %(l)s OFFSET %(o)s",
        {"status": status, "source": source, "kind": kind, "own": own_only, "me": p.user_id, "df": date_from,
         "dt": date_to, "q": (q or "").replace("%", "").replace("_", " ").strip() or None,
         "l": max(1, min(limit, 200)), "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    return {"items": [present(r) for r in rows], "total": total}


# ---------------------------------------------------------------------------------------
# Editing
# ---------------------------------------------------------------------------------------


def _editable(row: dict[str, Any]) -> None:
    status = row["effective_status"]
    if row["refusal_reason"]:
        raise Conflict("This capture was refused and cannot be edited. Capture it again as a plain transaction.",
                       code="capture_refused")
    if status in ("confirmed", "posted", "discarded"):
        raise Conflict(f"This draft is already {status}.", code="draft_closed")


def _account(ctx: WorkspaceContext, value: Any, field: str) -> Account:
    account = ctx.account(value) if value is not None else None
    if account is None:
        raise Invalid("That account does not exist in this workspace or is inactive.", code="unknown_account",
                      details={"field": field})
    return account


def apply_changes(intent: CaptureIntent, confidences: dict[str, float], changes: dict[str, Any],
                  ctx: WorkspaceContext) -> list[str]:
    """Apply reviewer edits. An edited field is the user's own statement: its confidence becomes 1."""
    changed: list[str] = []

    def mark(name: str) -> None:
        confidences[name] = 1.0
        changed.append(name)

    if "kind" in changes:
        kind = changes["kind"]
        if kind != intent.kind:
            intent.kind = kind
            if kind in ("note", "unknown"):
                intent.amount_minor = intent.payment_account = intent.category_account = None
                intent.transfer_to_account = intent.tax = None
            if kind == "transfer":
                intent.category_account = intent.tax = intent.counterparty = None
            else:
                intent.transfer_to_account = None
            if kind in ("bill", "invoice", "claim"):
                intent.payment_account = None
            if intent.category_account is not None:
                account = ctx.account(intent.category_account.id)
                if account is None or not ctx.category_fits(account, kind):
                    intent.category_account = None
            if kind in MONEY_KINDS and intent.entry_date is None:
                intent.entry_date = ctx.today or dates.today_ist()
                confidences.setdefault("entry_date", 0.9)
        mark("kind")
    if "amount_minor" in changes:
        intent.amount_minor = changes["amount_minor"]
        mark("amount_minor")
    if "entry_date" in changes:
        intent.entry_date = changes["entry_date"]
        mark("entry_date")
    if "counterparty" in changes:
        intent.counterparty = (changes["counterparty"] or None)
        mark("counterparty")
    if "memo" in changes:
        intent.memo = changes["memo"] or None
        changed.append("memo")
    if "category_account_id" in changes:
        if changes["category_account_id"] is None:
            intent.category_account = None
        else:
            account = _account(ctx, changes["category_account_id"], "category_account_id")
            wanted = "income" if intent.kind in INCOME_LIKE else "expense"
            if intent.kind in MONEY_KINDS and not ctx.category_fits(account, intent.kind):
                raise Invalid(f"Choose an {wanted} account for this kind of entry.", code="wrong_account_type",
                              details={"field": "category_account_id"})
            intent.category_account = account.ref
        mark("category_account")
    for name, key in (("payment_account_id", "payment_account"), ("transfer_to_account_id", "transfer_to_account")):
        if name not in changes:
            continue
        if changes[name] is None:
            setattr(intent, key, None)
        else:
            account = _account(ctx, changes[name], name)
            cash_only = intent.kind in ("income", "transfer")
            if not account.is_payment or (cash_only and not account.is_cash):
                raise Invalid("Choose a cash or bank account." if cash_only else "Choose a cash, bank or card account.",
                              code="wrong_account_type", details={"field": name})
            setattr(intent, key, account.ref)
        mark(key)
    if "cost_center_id" in changes:
        value = changes["cost_center_id"]
        match = next((d for d in ctx.cost_centers if value is not None and str(d.id) == str(value)), None)
        if value is not None and match is None:
            raise Invalid("That cost centre does not exist or is not active.", code="unknown_cost_center")
        intent.cost_center_id, intent.cost_center_name = (match.id, match.name) if match else (None, None)
        changed.append("cost_center")
    if "project_id" in changes:
        value = changes["project_id"]
        match = next((d for d in ctx.projects if value is not None and str(d.id) == str(value)), None)
        if value is not None and match is None:
            raise Invalid("That project does not exist or is archived.", code="unknown_project")
        intent.project_id, intent.project_name = (match.id, match.name) if match else (None, None)
        changed.append("project")
    if "tax" in changes:
        tax = changes["tax"]
        if tax is None or tax.get("treatment", "none") == "none":
            intent.tax = None
        else:
            current = intent.tax or TaxIntent()
            if tax.get("treatment") == "__keep__":
                tax = {**tax, "treatment": current.treatment if current.treatment != "none" else "inclusive"}
            rate = tax.get("rate_bps", current.rate_bps) if "rate_bps" in tax else current.rate_bps
            amount = tax.get("tax_minor") if "tax_minor" in tax else (current.tax_minor if "rate_bps" not in tax else None)
            supply = tax.get("supply") or (current.supply if not current.supply_assumed else None)
            intent.tax = TaxIntent(treatment=tax["treatment"], rate_bps=rate, tax_minor=amount, supply=supply,
                                   rate_source="user" if rate is not None else None)
        mark("tax")
    return changed


async def update_draft(tx: Tx, p: Principal, draft_id: uuid.UUID, changes: dict[str, Any], *,
                       action: str = "capture.draft_updated") -> dict[str, Any]:
    row = await fetch(tx, draft_id, lock=True)
    if not can_read(p, row):
        raise NotFound("Capture draft not found.")
    if not can_edit(p, row):
        raise Forbidden("Only a reviewer or the person who captured this can change it.")
    _editable(row)
    if not changes:
        raise Invalid("Nothing to change.")
    ctx = await load_context(tx)
    try:
        intent = CaptureIntent.model_validate(row["intent"] or {"kind": row["kind"]})
    except ValidationError:
        intent = CaptureIntent(kind=row["kind"])
    confidences = {k: float(v) for k, v in (row["confidences"] or {}).items()}
    try:
        changed = apply_changes(intent, confidences, changes, ctx)
        intent = CaptureIntent.model_validate(intent.model_dump())  # re-check every constraint after mutation
    except ValidationError as exc:
        raise Invalid("Some fields need attention.", details={"fields": [
            {"field": ".".join(str(x) for x in e["loc"]), "message": e["msg"]} for e in exc.errors()]}) from exc
    final = await finalise(tx, p, ctx, intent, confidences, row["warnings"] or [], draft_id=draft_id,
                           source=row["source"], previous=row["clarifications"] or [])
    await tx.execute(_UPDATE + ", journal_proposal_id = NULL, approval_request_id = NULL "
                     "WHERE org_id = app.current_org() AND id = %(id)s", {**_columns(final), "id": draft_id})
    await tx.audit(action, "capture_draft", draft_id, {"fields": changed, "status": final.status})
    return await fetch(tx, draft_id)


CLARIFY_FIELDS = {"kind", "amount_minor", "counterparty", "payment_account", "transfer_to_account", "category_account",
                  "tax_rate_bps", "entry_date", "memo"}


def clarification_changes(field: str, value: Any) -> dict[str, Any]:
    """Translate one answered question into the same edits PATCH accepts."""
    if field not in CLARIFY_FIELDS:
        raise Invalid("That is not something this draft can be asked about.", code="unknown_field")
    text = str(value).strip() if value is not None else ""
    if not text:
        raise Invalid("An answer is required.", code="empty_answer")
    try:
        if field == "kind":
            return {"kind": text}
        if field == "amount_minor":
            return {"amount_minor": int(text)}
        if field == "tax_rate_bps":
            return {"tax": {"treatment": "__keep__", "rate_bps": int(text)}}
        if field == "entry_date":
            return {"entry_date": date.fromisoformat(text)}
        if field == "payment_account":
            if text == review.PERSONAL_OPTION:
                return {"kind": "claim"}
            return {"payment_account_id": uuid.UUID(text)}
        if field in ("transfer_to_account", "category_account"):
            return {f"{field}_id": uuid.UUID(text)}
    except ValueError as exc:
        raise Invalid("That answer is not valid for this question.", code="invalid_answer") from exc
    return {field: text[:500]}


# ---------------------------------------------------------------------------------------
# Confirm / discard
# ---------------------------------------------------------------------------------------


async def _learn(tx: Tx, draft_id: uuid.UUID, intent: CaptureIntent) -> None:
    """Remember what was confirmed for this counterparty (never learned from a model or an unconfirmed draft)."""
    if not intent.counterparty or intent.kind not in ("expense", "income", "bill", "invoice", "claim"):
        return
    key = counterparty_key(intent.counterparty)
    if not key or (intent.category_account is None and intent.payment_account is None):
        return
    await tx.execute(
        "INSERT INTO capture_account_memory (org_id, counterparty_key, counterparty, kind, category_account_id, "
        " payment_account_id, last_draft_id) VALUES (app.current_org(), %(k)s, %(n)s, %(kind)s, %(cat)s, %(pay)s, %(d)s) "
        "ON CONFLICT (org_id, counterparty_key, kind) DO UPDATE SET counterparty = EXCLUDED.counterparty, "
        " category_account_id = coalesce(EXCLUDED.category_account_id, capture_account_memory.category_account_id), "
        " payment_account_id = coalesce(EXCLUDED.payment_account_id, capture_account_memory.payment_account_id), "
        " hits = capture_account_memory.hits + 1, last_draft_id = EXCLUDED.last_draft_id, last_used_at = now()",
        {"k": key, "n": intent.counterparty[:200], "kind": intent.kind,
         "cat": intent.category_account.id if intent.category_account else None,
         "pay": intent.payment_account.id if intent.payment_account else None, "d": draft_id})


async def confirm_draft(c: Container, tx: Tx, p: Principal, draft_id: uuid.UUID, *,
                        acknowledge_low_confidence: bool = False) -> dict[str, Any]:
    row = await fetch(tx, draft_id, lock=True)
    if not can_read(p, row):
        raise NotFound("Capture draft not found.")
    if not p.can("capture.review"):
        raise Forbidden("Your role does not allow this.", details={"missing": ["capture.review"]})
    status = row["effective_status"]
    if row["refusal_reason"]:
        raise Conflict("This capture was refused and can never be confirmed.", code="capture_refused",
                       details={"refusal_reason": row["refusal_reason"]})
    if status in ("confirmed", "posted"):
        return row  # idempotent: a double tap must not create a second entry
    if status in ("discarded", "rejected"):
        raise Conflict(f"This draft was {status}. Edit it to start again." if status == "rejected"
                       else "This draft was discarded.", code="draft_closed")

    ctx = await load_context(tx)
    try:
        intent = CaptureIntent.model_validate(row["intent"])
    except ValidationError as exc:
        raise Conflict("This draft is incomplete. Edit it first.", code="draft_incomplete") from exc
    # Re-derive everything now: accounts may have been deactivated and periods locked since capture.
    final = await finalise(tx, p, ctx, intent, {k: float(v) for k, v in (row["confidences"] or {}).items()},
                           row["warnings"] or [], draft_id=draft_id, source=row["source"],
                           previous=row["clarifications"] or [])
    if final.status != "draft":
        await tx.execute(_UPDATE + "WHERE org_id = app.current_org() AND id = %(id)s", {**_columns(final), "id": draft_id})
        return await fetch(tx, draft_id)
    # A reviewer pressing Confirm IS the review: low confidence only ever blocks *automatic* confirmation
    # (see can_auto_confirm). The score is kept in the audit trail.

    params: dict[str, Any] = {**_columns(final), "id": draft_id, "by": p.user_id}
    consumer = CAPTURE_CONSUMERS.get(intent.kind)
    outcome: dict[str, Any]
    if consumer is not None:
        # Another module owns this kind (bills -> payables, claims -> payroll ...). It runs in this
        # transaction: if it fails, the confirmation is rolled back with it.
        payload = {**present(row), "status": "draft", "intent": final.intent.model_dump(mode="json"),
                   "proposed_journal": final.proposed_journal, "extracted": row["extracted"],
                   "document_object_id": row["document_object_id"], "created_by": row["created_by"]}
        result = await consumer(c, tx, p, payload)
        if not isinstance(result, dict) or not result.get("type") or not result.get("id"):
            raise AppError("The module that handles this kind of entry returned nothing.", code="consumer_failed", status=500)
        outcome = {k: (str(v) if isinstance(v, uuid.UUID) else v) for k, v in result.items()
                   if k in ("type", "id", "status", "posted_entry_id", "approval_request_id", "number", "title")}
        params.update(status="confirmed", result=J(outcome), proposal=None, approval=None, entry=None)
    elif intent.kind == "note":
        outcome = {"type": "note", "id": str(draft_id), "status": "saved"}
        params.update(status="confirmed", result=J(outcome), proposal=None, approval=None, entry=None)
    else:
        entry = journal.build_journal(final.intent, ctx, draft_id=draft_id, source=row["source"])
        try:
            async with tx.conn.transaction():  # savepoint: a kernel refusal must not poison this request
                proposal = await ledger.propose_journal(tx, p, entry)
        except psycopg.Error as exc:
            if getattr(exc, "sqlstate", None) not in ("KX030", "KX031"):
                raise
            # The period closed between the check above and the posting attempt.
            problem = getattr(exc.diag, "message_primary", None) or "The fiscal period is not open."
            warnings = list(final.warnings)
            _warn(warnings, "locked_period", problem)
            await tx.execute(
                "UPDATE capture_drafts SET status = 'needs_attention', status_reason = %(r)s, warnings = %(w)s "
                "WHERE org_id = app.current_org() AND id = %(id)s", {"r": problem[:1000], "w": J(warnings), "id": draft_id})
            return await fetch(tx, draft_id)
        posted = proposal["status"] == "posted"
        outcome = {"type": "journal_proposal", "id": str(proposal["id"]), "status": proposal["status"]}
        params.update(status="posted" if posted else "confirmed", result=None, proposal=proposal["id"],
                      approval=proposal["approval_request_id"], entry=proposal["posted_entry_id"])
    params["reason"] = None
    await tx.execute(
        _UPDATE + ", consumer_result = %(result)s, journal_proposal_id = %(proposal)s, approval_request_id = %(approval)s, "
        "posted_entry_id = %(entry)s, reviewed_by = %(by)s, confirmed_at = now() "
        "WHERE org_id = app.current_org() AND id = %(id)s", params)
    await _learn(tx, draft_id, final.intent)
    await tx.audit("capture.draft_confirmed", "capture_draft", draft_id,
                   {"kind": intent.kind, "amount_minor": intent.amount_minor, "outcome": outcome,
                    "confidence": round(final.confidence, 3), "low_confidence_acknowledged": acknowledge_low_confidence})
    await tx.emit("capture.draft_confirmed", {"draft_id": str(draft_id), "kind": intent.kind, "outcome": outcome})
    return await fetch(tx, draft_id)


async def discard_draft(tx: Tx, p: Principal, draft_id: uuid.UUID) -> dict[str, Any]:
    row = await fetch(tx, draft_id, lock=True)
    if not can_read(p, row):
        raise NotFound("Capture draft not found.")
    if not can_edit(p, row):
        raise Forbidden("Only a reviewer or the person who captured this can discard it.")
    status = row["effective_status"]
    if status == "discarded":
        return row
    if status == "posted":
        raise Conflict("This entry is already in the ledger. Reverse the journal entry instead.", code="draft_closed")
    if status == "confirmed":
        raise Conflict("This draft is waiting for approval. Withdraw the approval request first.", code="awaiting_approval")
    await tx.execute(
        "UPDATE capture_drafts SET status = 'discarded', discarded_at = now(), status_reason = NULL, clarifications = '[]' "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"i": draft_id})
    await tx.audit("capture.draft_discarded", "capture_draft", draft_id, {"previous_status": status})
    return await fetch(tx, draft_id)


async def sync_proposal_outcome(tx: Tx, proposal_id: uuid.UUID) -> None:
    """An approval resolved: copy the outcome of the journal proposal onto its draft (idempotent)."""
    draft = await tx.fetch_one(
        "SELECT d.id, d.status, jp.status AS proposal_status, jp.posted_entry_id FROM capture_drafts d "
        "JOIN journal_proposals jp ON jp.org_id = d.org_id AND jp.id = d.journal_proposal_id "
        "WHERE d.org_id = app.current_org() AND d.journal_proposal_id = %(p)s FOR UPDATE OF d", {"p": proposal_id})
    if draft is None or draft["status"] != "confirmed":
        return
    if draft["proposal_status"] == "posted":
        await tx.execute(
            "UPDATE capture_drafts SET status = 'posted', posted_entry_id = %(e)s, status_reason = NULL "
            "WHERE org_id = app.current_org() AND id = %(i)s", {"e": draft["posted_entry_id"], "i": draft["id"]})
        await tx.audit("capture.draft_posted", "capture_draft", draft["id"], {"entry_id": str(draft["posted_entry_id"])})
    elif draft["proposal_status"] in ("rejected", "cancelled", "failed"):
        reason = ("The approver rejected this entry. Edit it to submit again." if draft["proposal_status"] == "rejected"
                  else "The approval request was withdrawn. Edit the draft to submit again.")
        await tx.execute(
            "UPDATE capture_drafts SET status = 'rejected', status_reason = %(r)s WHERE org_id = app.current_org() "
            "AND id = %(i)s", {"r": reason, "i": draft["id"]})
        await tx.audit("capture.draft_rejected", "capture_draft", draft["id"], {"proposal_status": draft["proposal_status"]})


# ---------------------------------------------------------------------------------------
# Readback
# ---------------------------------------------------------------------------------------


def build_readback(row: dict[str, Any]) -> readback.Readback:
    try:
        intent = CaptureIntent.model_validate(row["intent"] or {"kind": row["kind"]})
    except ValidationError:
        intent = CaptureIntent(kind="unknown")
    clarifications = row["clarifications"] or []
    return readback.build(intent, language=row["language"], status=row["effective_status"],
                          clarification=clarifications[0] if clarifications else None,
                          refusal_reason=row["refusal_reason"])


# ---------------------------------------------------------------------------------------
# Keyterms
# ---------------------------------------------------------------------------------------


def clean_keyterm(term: str) -> str:
    cleaned = " ".join("".join(ch for ch in term if ch.isprintable()).split())
    if not 1 <= len(cleaned) <= 64:
        raise Invalid("A keyterm is 1 to 64 characters.", code="invalid_keyterm")
    if not any(ch.isalnum() for ch in cleaned):
        raise Invalid("A keyterm needs at least one letter or digit.", code="invalid_keyterm")
    return cleaned


async def list_keyterms(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, term, kind, created_at FROM capture_keyterms WHERE org_id = app.current_org() ORDER BY created_at, term")
    return {"items": rows, "total": len(rows), "limit": config.MAX_KEYTERMS}


async def add_keyterm(tx: Tx, p: Principal, term: str, kind: str) -> dict[str, Any]:
    cleaned = clean_keyterm(term)
    await tx.lock("capture.keyterms")
    count = int(await tx.fetch_val("SELECT count(*) FROM capture_keyterms WHERE org_id = app.current_org()") or 0)
    if count >= config.MAX_KEYTERMS:
        raise Conflict(f"A workspace can have at most {config.MAX_KEYTERMS} keyterms. Remove one first.", code="keyterm_limit")
    row = await tx.fetch_one(
        "INSERT INTO capture_keyterms (org_id, term, term_normalized, kind, created_by) "
        "VALUES (app.current_org(), %(t)s, %(n)s, %(k)s, %(u)s) ON CONFLICT (org_id, term_normalized) DO NOTHING "
        "RETURNING id, term, kind, created_at", {"t": cleaned, "n": cleaned.casefold(), "k": kind, "u": p.user_id})
    if row is None:
        raise Conflict("That keyterm already exists.", code="keyterm_exists")
    await tx.audit("capture.keyterm_added", "capture_keyterm", row["id"], {"term": cleaned, "kind": kind})
    return row


async def update_keyterm(tx: Tx, keyterm_id: uuid.UUID, term: str | None, kind: str | None) -> dict[str, Any]:
    cleaned = clean_keyterm(term) if term is not None else None
    try:
        async with tx.conn.transaction():
            row = await tx.fetch_one(
                "UPDATE capture_keyterms SET term = coalesce(%(t)s, term), term_normalized = coalesce(%(n)s, term_normalized), "
                "kind = coalesce(%(k)s, kind) WHERE org_id = app.current_org() AND id = %(i)s "
                "RETURNING id, term, kind, created_at",
                {"t": cleaned, "n": cleaned.casefold() if cleaned else None, "k": kind, "i": keyterm_id})
    except psycopg.errors.UniqueViolation as exc:
        raise Conflict("That keyterm already exists.", code="keyterm_exists") from exc
    if row is None:
        raise NotFound("Keyterm not found.")
    await tx.audit("capture.keyterm_updated", "capture_keyterm", keyterm_id, {"term": row["term"], "kind": row["kind"]})
    return row


async def delete_keyterm(tx: Tx, keyterm_id: uuid.UUID) -> None:
    row = await tx.fetch_one("DELETE FROM capture_keyterms WHERE org_id = app.current_org() AND id = %(i)s RETURNING term",
                             {"i": keyterm_id})
    if row is None:
        raise NotFound("Keyterm not found.")
    await tx.audit("capture.keyterm_removed", "capture_keyterm", keyterm_id, {"term": row["term"]})


async def suggest_keyterms(tx: Tx, limit: int = 30) -> dict[str, Any]:
    """Names worth teaching the speech model: counterparties you confirm often, your own accounts and projects."""
    existing = {r["term_normalized"] for r in await tx.fetch_all(
        "SELECT term_normalized FROM capture_keyterms WHERE org_id = app.current_org()")}
    candidates: list[dict[str, Any]] = []
    for r in await tx.fetch_all(
            "SELECT counterparty, kind, hits FROM capture_account_memory WHERE org_id = app.current_org() "
            "ORDER BY hits DESC, last_used_at DESC LIMIT 100"):
        candidates.append({"term": r["counterparty"], "kind": "customer" if r["kind"] in INCOME_LIKE else "vendor",
                           "reason": f"confirmed {r['hits']} time{'s' if r['hits'] != 1 else ''}"})
    for r in await tx.fetch_all(
            "SELECT name FROM accounts WHERE org_id = app.current_org() AND is_active AND system_key IS NULL "
            "ORDER BY created_at DESC LIMIT 50"):
        candidates.append({"term": r["name"], "kind": "account", "reason": "an account you added"})
    for r in await tx.fetch_all(
            "SELECT name FROM dimension_values WHERE org_id = app.current_org() AND kind = 'project' AND status = 'active' "
            "ORDER BY created_at DESC LIMIT 50"):
        candidates.append({"term": r["name"], "kind": "project", "reason": "an active project"})
    for r in await tx.fetch_all(
            "SELECT name FROM org_nodes WHERE org_id = app.current_org() AND status = 'active' AND kind = 'cost_center' "
            "ORDER BY created_at DESC LIMIT 50"):
        candidates.append({"term": r["name"], "kind": "cost_center", "reason": "a cost centre"})
    out: list[dict[str, Any]] = []
    seen = set(existing)
    for item in candidates:
        term = " ".join(str(item["term"]).split())[:64]
        if not term or term.casefold() in seen:
            continue
        seen.add(term.casefold())
        out.append({**item, "term": term})
        if len(out) >= limit:
            break
    return {"items": out, "remaining_slots": max(0, config.MAX_KEYTERMS - len(existing))}


# ---------------------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------------------


async def usage_summary(tx: Tx, date_from: date | None, date_to: date | None) -> dict[str, Any]:
    start = datetime.combine(date_from, datetime.min.time(), tzinfo=dates.IST) if date_from else datetime.now(UTC) - timedelta(days=30)
    end = datetime.combine(date_to + timedelta(days=1), datetime.min.time(), tzinfo=dates.IST) if date_to else datetime.now(UTC) + timedelta(minutes=1)
    rows = await tx.fetch_all(
        "SELECT capability, provider, model, count(*) AS calls, count(*) FILTER (WHERE NOT ok) AS failed, "
        "       sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens, "
        "       sum(reasoning_tokens) AS reasoning_tokens, sum(cached_tokens) AS cached_tokens, "
        "       coalesce(sum(audio_ms), 0) AS audio_ms, sum(characters) AS characters, sum(pages) AS pages, "
        "       sum(images) AS images, sum(attempts) AS http_attempts, round(avg(latency_ms)) AS avg_latency_ms, "
        "       max(latency_ms) AS max_latency_ms "
        "FROM ai_usage WHERE org_id = app.current_org() AND created_at >= %(s)s AND created_at < %(e)s "
        "GROUP BY capability, provider, model ORDER BY capability, model", {"s": start, "e": end})
    items = [{**r, **{k: int(r[k] or 0) for k in r if k not in ("capability", "provider", "model")}} for r in rows]
    return {"items": items, "from": start, "to": end,
            "note": "Raw units only. Multiply by your Sarvam plan's current rates to estimate cost."}
