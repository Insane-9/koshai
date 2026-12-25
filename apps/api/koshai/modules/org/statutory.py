"""Statutory rules browser.

Rates, slabs, ceilings and due dates live in ``statutory_rules`` — global, effective-dated,
with provenance — and are read-only to tenants. What a workspace *can* do is record that its
own CA has checked a rule (or disputes it). Attestations are append-only: a later one
supersedes an earlier one without erasing it.

The badge is the product's promise of honesty: anything not marked ``verified`` by the
platform is shown as "confirm with your CA", whatever the workspace's own attestation says —
and the workspace's attestation is shown next to it, never instead of it.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, StringConstraints

from koshai.core.db import Tx
from koshai.core.deps import Principal, require, tenant_tx
from koshai.core.errors import Invalid, NotFound
from koshai.modules.org.common import Name, StateCode, notify, split_total

router = APIRouter(tags=["statutory"])

_BADGES: dict[str, dict[str, str]] = {
    "verified": {"label": "Verified", "tone": "success",
                 "hint": "Checked against the cited source by a qualified reviewer."},
    "unverified": {"label": "Unverified — confirm with your CA", "tone": "warning",
                   "hint": "Entered from the cited source but not yet independently reviewed."},
    "stale": {"label": "May be out of date — confirm with your CA", "tone": "warning",
              "hint": "The underlying law or notification may have changed since this was reviewed."},
    "superseded": {"label": "Superseded", "tone": "neutral",
                   "hint": "Replaced by a newer rule; kept for past periods."},
}

_COLUMNS = (
    "sr.id, sr.code, sr.key, sr.jurisdiction, sr.effective_from, sr.effective_to, sr.regime, sr.title, sr.params, "
    "sr.source_ref, sr.source_url, sr.verification_status, sr.verified_by, sr.verified_at, sr.notes, sr.version, "
    "sr.updated_at, "
    "(sr.effective_from <= (now() AT TIME ZONE 'Asia/Kolkata')::date AND (sr.effective_to IS NULL OR sr.effective_to >= (now() AT TIME ZONE 'Asia/Kolkata')::date)) AS in_force, "
    "(SELECT jsonb_build_object('id', a.id, 'status', a.status, 'reviewer_name', a.reviewer_name, "
    "         'reviewer_membership_no', a.reviewer_membership_no, 'note', a.note, 'attested_at', a.attested_at, "
    "         'attested_by', a.attested_by) "
    "   FROM statutory_attestations a WHERE a.org_id = app.current_org() AND a.rule_id = sr.id "
    "  ORDER BY a.attested_at DESC, a.id DESC LIMIT 1) AS attestation"
)


class AttestationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["confirmed", "disputed"]
    reviewer_name: Name
    reviewer_membership_no: Annotated[
        str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{5,6}$")] | None = None  # ICAI: 5-6 digits
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)] | None = None


def _public(row: dict[str, Any]) -> dict[str, Any]:
    status = row["verification_status"]
    row["badge"] = {"status": status, **_BADGES.get(status, _BADGES["unverified"])}
    row["verified"] = status == "verified"
    return row


def _jurisdictions(state: str | None) -> list[str] | None:
    return [f"IN-{state.upper()}", "IN"] if state else None


@router.get("/statutory/rules")
async def list_rules(code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=80)] | None = None,
                     on: date | None = None, state: StateCode | None = None,
                     status: Literal["verified", "unverified", "stale", "superseded"] | None = None,
                     attested: Literal["confirmed", "disputed", "none"] | None = None,
                     limit: int = 100, offset: int = 0,
                     p: Principal = Depends(require("payroll.read")), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Browse rules. ``code`` is a prefix ("epf", "tds.section"); ``on`` keeps rules in force that
    day; ``state`` ("KA") keeps that state's rules plus the central ones."""
    prefix = (code or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = await tx.fetch_all(
        f"SELECT x.*, count(*) OVER () AS total FROM (SELECT {_COLUMNS} FROM statutory_rules sr "  # noqa: S608
        "WHERE sr.code LIKE %(prefix)s "
        "AND (%(on)s::date IS NULL OR (sr.effective_from <= %(on)s AND (sr.effective_to IS NULL OR sr.effective_to >= %(on)s))) "
        "AND (%(j)s::text[] IS NULL OR sr.jurisdiction = ANY (%(j)s)) "
        "AND (%(status)s::text IS NULL OR sr.verification_status = %(status)s)) x "
        "WHERE (%(att)s::text IS NULL OR coalesce(x.attestation->>'status', 'none') = %(att)s) "
        "ORDER BY x.code, x.key, (x.jurisdiction <> 'IN') DESC, x.jurisdiction, x.effective_from DESC "
        "LIMIT %(l)s OFFSET %(o)s",
        {"prefix": prefix, "on": on, "j": _jurisdictions(state), "status": status, "att": attested,
         "l": max(1, min(limit, 500)), "o": max(0, offset)})
    items, total = split_total(rows)
    summary = await tx.fetch_all(
        "SELECT verification_status AS status, count(*) AS rules FROM statutory_rules GROUP BY 1 ORDER BY 1")
    return {"items": [_public(r) for r in items], "total": total,
            "filters": {"code": code, "on": on, "state": state.upper() if state else None, "status": status,
                        "attested": attested},
            "catalogue": {row["status"]: row["rules"] for row in summary}}


@router.get("/statutory/rules/{rule_id}")
async def get_rule(rule_id: uuid.UUID, p: Principal = Depends(require("payroll.read")),
                   tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """One rule with its parameters, this workspace's attestation history, and the other
    effective-dated versions of the same rule (the timeline)."""
    row = await tx.fetch_one(f"SELECT {_COLUMNS} FROM statutory_rules sr WHERE sr.id = %(i)s",  # noqa: S608
                             {"i": rule_id})
    if row is None:
        raise NotFound("Statutory rule not found.")
    history = await tx.fetch_all(
        "SELECT a.id, a.status, a.reviewer_name, a.reviewer_membership_no, a.note, a.attested_at, a.attested_by, "
        "       u.full_name AS attested_by_name "
        "FROM statutory_attestations a LEFT JOIN users u ON u.id = a.attested_by "
        "WHERE a.org_id = app.current_org() AND a.rule_id = %(i)s ORDER BY a.attested_at DESC, a.id DESC LIMIT 100",
        {"i": rule_id})
    timeline = await tx.fetch_all(
        "SELECT id, effective_from, effective_to, regime, title, verification_status, version FROM statutory_rules "
        "WHERE code = %(c)s AND key = %(k)s AND jurisdiction = %(j)s ORDER BY effective_from DESC",
        {"c": row["code"], "k": row["key"], "j": row["jurisdiction"]})
    return {**_public(row), "attestations": history, "timeline": timeline}


@router.post("/statutory/rules/{rule_id}/attest", status_code=201)
async def attest_rule(rule_id: uuid.UUID, body: AttestationIn,
                      p: Principal = Depends(require("payroll.rules.manage")),
                      tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """Record that this workspace's reviewer (typically its CA) confirms or disputes a rule."""
    rule = await tx.fetch_one("SELECT id, code, key, jurisdiction, title, version FROM statutory_rules WHERE id = %(i)s",
                              {"i": rule_id})
    if rule is None:
        raise NotFound("Statutory rule not found.")
    if body.status == "disputed" and not body.note:
        raise Invalid("Say what is wrong with the rule, so it can be corrected.", code="note_required",
                      details={"field": "note"})
    attestation = await tx.fetch_one(
        "INSERT INTO statutory_attestations (org_id, rule_id, status, reviewer_name, reviewer_membership_no, note, "
        " attested_by) VALUES (app.current_org(), %(r)s, %(s)s, %(n)s, %(m)s, %(note)s, %(by)s) "
        "RETURNING id, rule_id, status, reviewer_name, reviewer_membership_no, note, attested_by, attested_at",
        {"r": rule_id, "s": body.status, "n": body.reviewer_name, "m": body.reviewer_membership_no,
         "note": body.note or None, "by": p.user_id})
    assert attestation is not None
    detail = {"code": rule["code"], "key": rule["key"], "jurisdiction": rule["jurisdiction"],
              "rule_version": rule["version"], "status": body.status, "reviewer_name": body.reviewer_name,
              "reviewer_membership_no": body.reviewer_membership_no}
    await tx.audit("statutory.rule_attested", "statutory_rule", rule_id, detail)
    await tx.emit("statutory.rule_attested", {"rule_id": str(rule_id), "attestation_id": str(attestation["id"]),
                                              "code": rule["code"], "status": body.status})
    if body.status == "disputed":
        await notify(tx, kind="statutory.rule_disputed", severity="warning", audience_permission="payroll.rules.manage",
                     title=f"Statutory rule disputed: {rule['title']}"[:200],
                     body=f"{body.reviewer_name} disputes {rule['code']}. Calculations that rely on it should be "
                          "reviewed before the next run.",
                     link=f"/statutory/rules/{rule_id}")
    return attestation
