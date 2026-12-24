"""External-auditor workspace: engagements, the audit pack, sampling and the access trail.

Auditors are ordinary members holding the system ``auditor`` role; the API and a read-only
database role already stop them writing. An *engagement* records why that access exists
(firm, lead, entities, period) and when it ends:

* attaching an auditor to an engagement caps their membership expiry at the end of the
  engagement's last day (IST) and narrows their entity scope — so access ends structurally,
  whether or not any job runs;
* the hourly sweep then marks the engagement ended, revokes sessions still open in this
  workspace and tells the owners (also a week ahead);
* every voucher, attachment and sample an auditor pulls is written to the audit trail with
  ``app.audit`` (the one write the auditor role may perform).
"""

from __future__ import annotations

import secrets
import uuid
from datetime import date, timedelta
from typing import Any

from koshai.core import storage
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.mailer import Mail
from koshai.core.permissions import AUDITOR_ROLE_KEY
from koshai.modules.audit import common, stats
from koshai.modules.identity import service as identity
from koshai.modules.ledger import reports
from koshai.modules.ledger import service as ledger

EXPIRY_NOTICE_DAYS = 7
MAX_ENGAGEMENT_DAYS = 400
MAX_SAMPLE_POPULATION = 200_000


def _public(row: dict[str, Any]) -> dict[str, Any]:
    today = common.today_ist()
    row["days_remaining"] = max(0, (row["ends_on"] - today).days) if row["status"] == "active" else 0
    row["access_open"] = row["status"] == "active" and row["starts_on"] <= today <= row["ends_on"]
    return row


async def _members(tx: Tx, engagement_id: uuid.UUID) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT em.user_id, u.full_name, u.email, em.added_at, em.removed_at, m.expires_at, m.status AS membership_status "
        "FROM audit_engagement_members em JOIN users u ON u.id = em.user_id "
        "JOIN memberships m ON m.org_id = em.org_id AND m.user_id = em.user_id "
        "WHERE em.org_id = app.current_org() AND em.engagement_id = %(e)s ORDER BY em.added_at", {"e": engagement_id})


async def load(tx: Tx, p: Principal, engagement_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    """The engagement, if this caller may see it. An auditor only sees engagements they belong to,
    and only while access is open (started, not past its end date, not ended)."""
    row = await tx.fetch_one(
        "SELECT * FROM audit_engagements WHERE org_id = app.current_org() AND id = %(i)s"  # noqa: S608 - constant SQL fragments only
        + (" FOR UPDATE" if lock else ""), {"i": engagement_id})
    if row is None:
        raise NotFound("Audit engagement not found.")
    if p.is_auditor:
        member = await tx.fetch_val(
            "SELECT 1 FROM audit_engagement_members WHERE org_id = app.current_org() AND engagement_id = %(e)s "
            "AND user_id = %(u)s AND removed_at IS NULL", {"e": engagement_id, "u": p.user_id})
        if not member:
            raise NotFound("Audit engagement not found.")
        if not _public(row)["access_open"]:
            raise Forbidden("This engagement is not open for access.", code="engagement_closed")
    return _public(row)


async def list_engagements(tx: Tx, p: Principal | None = None) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT e.*, (SELECT count(*) FROM audit_engagement_members em WHERE em.org_id = e.org_id "
        "             AND em.engagement_id = e.id AND em.removed_at IS NULL) AS auditors "
        "FROM audit_engagements e WHERE e.org_id = app.current_org() "
        "AND (%(u)s::uuid IS NULL OR EXISTS (SELECT 1 FROM audit_engagement_members em WHERE em.org_id = e.org_id "
        "     AND em.engagement_id = e.id AND em.user_id = %(u)s AND em.removed_at IS NULL)) "
        "ORDER BY e.created_at DESC", {"u": p.user_id if p is not None and p.is_auditor else None})
    return {"items": [_public(r) for r in rows], "total": len(rows)}


async def get_engagement(tx: Tx, p: Principal, engagement_id: uuid.UUID) -> dict[str, Any]:
    row = await load(tx, p, engagement_id)
    row["members"] = await _members(tx, engagement_id)
    return row


def _check_dates(period_from: date, period_to: date, starts_on: date, ends_on: date) -> None:
    if period_to < period_from:
        raise Invalid("The audit period ends before it starts.", code="invalid_dates")
    if ends_on < starts_on:
        raise Invalid("The engagement ends before it starts.", code="invalid_dates")
    if ends_on < common.today_ist():
        raise Invalid("The engagement end date is already in the past.", code="invalid_dates")
    if (ends_on - starts_on).days > MAX_ENGAGEMENT_DAYS:
        raise Invalid(f"An engagement may run for at most {MAX_ENGAGEMENT_DAYS} days; create a new one after that.",
                      code="invalid_dates")


async def create_engagement(tx: Tx, p: Principal, *, firm_name: str, lead_auditor_name: str,
                            lead_auditor_email: str | None = None, period_from: date, period_to: date,
                            starts_on: date, ends_on: date, scope_note: str | None = None,
                            entity_ids: list[uuid.UUID] | None = None,
                            auditor_user_ids: list[uuid.UUID] | None = None) -> dict[str, Any]:
    _check_dates(period_from, period_to, starts_on, ends_on)
    if entity_ids:
        known = await tx.fetch_val(
            "SELECT count(*) FROM entities WHERE org_id = app.current_org() AND id = ANY (%(i)s)", {"i": entity_ids})
        if int(known or 0) != len(set(entity_ids)):
            raise Invalid("An entity in the scope does not exist in this workspace.", code="invalid_reference")
    row = await tx.fetch_one(
        "INSERT INTO audit_engagements (org_id, firm_name, lead_auditor_name, lead_auditor_email, entity_ids, "
        " period_from, period_to, starts_on, ends_on, scope_note, created_by) "
        "VALUES (app.current_org(), %(fn)s, %(ln)s, %(le)s, %(en)s, %(pf)s, %(pt)s, %(so)s, %(eo)s, %(sn)s, %(u)s) "
        "RETURNING *",
        {"fn": firm_name, "ln": lead_auditor_name, "le": lead_auditor_email,
         "en": sorted(set(entity_ids)) if entity_ids else None, "pf": period_from, "pt": period_to,
         "so": starts_on, "eo": ends_on, "sn": scope_note, "u": p.user_id})
    assert row is not None
    await tx.audit("audit.engagement_created", "audit_engagement", row["id"],
                   {"firm": firm_name, "lead": lead_auditor_name, "period_from": period_from.isoformat(),
                    "period_to": period_to.isoformat(), "starts_on": starts_on.isoformat(),
                    "ends_on": ends_on.isoformat(), "entity_ids": [str(e) for e in entity_ids or []]})
    for user_id in dict.fromkeys(auditor_user_ids or []):
        await add_member(tx, p, row["id"], user_id)
    row["members"] = await _members(tx, row["id"])
    return _public(row)


async def _sync_access(tx: Tx, user_id: uuid.UUID) -> bool:
    """Set one auditor's membership expiry and entity scope from the engagements they are still
    on. Returns True when they have no live engagement left (access ended now)."""
    live = await tx.fetch_all(
        "SELECT e.ends_on, e.entity_ids FROM audit_engagement_members em "
        "JOIN audit_engagements e ON e.org_id = em.org_id AND e.id = em.engagement_id "
        "WHERE em.org_id = app.current_org() AND em.user_id = %(u)s AND em.removed_at IS NULL AND e.status = 'active'",
        {"u": user_id})
    if live:
        expires = common.ist_day_end(max(r["ends_on"] for r in live))
        scope: list[uuid.UUID] | None = None
        if all(r["entity_ids"] for r in live):
            scope = sorted({e for r in live for e in r["entity_ids"]})
        await tx.execute(
            "UPDATE memberships m SET expires_at = %(x)s, entity_scope = %(s)s FROM roles r "
            "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s AND r.org_id = m.org_id AND r.id = m.role_id "
            "AND r.key = %(k)s", {"x": expires, "s": scope, "u": user_id, "k": AUDITOR_ROLE_KEY})
        return False
    await tx.execute(
        "UPDATE memberships m SET expires_at = least(coalesce(m.expires_at, now()), now()) FROM roles r "
        "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s AND r.org_id = m.org_id AND r.id = m.role_id "
        "AND r.key = %(k)s", {"u": user_id, "k": AUDITOR_ROLE_KEY})
    return True


async def _revoke_workspace_sessions(c: Container, org_id: uuid.UUID, user_ids: set[uuid.UUID], reason: str) -> int:
    """Sign these people out of THIS workspace only (an auditor may serve other clients)."""
    revoked = 0
    if not user_ids:
        return 0
    for session in await identity.list_org_sessions(c, org_id):
        if session["user_id"] in user_ids and await identity.revoke_session_by_id(
                c, session["id"], org_id=org_id, reason=reason):
            revoked += 1
    return revoked


async def add_member(tx: Tx, p: Principal, engagement_id: uuid.UUID, user_id: uuid.UUID) -> dict[str, Any]:
    engagement = await load(tx, p, engagement_id, lock=True)
    if engagement["status"] != "active":
        raise Conflict("This engagement has ended.", code="engagement_closed")
    role = await tx.fetch_val(
        "SELECT r.key FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.user_id = %(u)s AND m.status = 'active'", {"u": user_id})
    if role is None:
        raise NotFound("That person is not an active member of this workspace.")
    if role != AUDITOR_ROLE_KEY:
        raise Invalid("Only members with the External auditor role can be attached to an engagement.",
                      code="not_an_auditor")
    await tx.execute(
        "INSERT INTO audit_engagement_members (org_id, engagement_id, user_id, added_by) "
        "VALUES (app.current_org(), %(e)s, %(u)s, %(by)s) "
        "ON CONFLICT (engagement_id, user_id) DO UPDATE SET removed_at = NULL, added_by = EXCLUDED.added_by, "
        " added_at = now()", {"e": engagement_id, "u": user_id, "by": p.user_id})
    await _sync_access(tx, user_id)
    await tx.audit("audit.engagement_member_added", "audit_engagement", engagement_id,
                   {"user_id": str(user_id), "access_until": engagement["ends_on"].isoformat()})
    return await get_engagement(tx, p, engagement_id)


async def remove_member(c: Container, tx: Tx, p: Principal, engagement_id: uuid.UUID,
                        user_id: uuid.UUID) -> dict[str, Any]:
    await load(tx, p, engagement_id, lock=True)
    changed = await tx.execute(
        "UPDATE audit_engagement_members SET removed_at = now() WHERE org_id = app.current_org() "
        "AND engagement_id = %(e)s AND user_id = %(u)s AND removed_at IS NULL", {"e": engagement_id, "u": user_id})
    if not changed:
        raise NotFound("That auditor is not on this engagement.")
    revoked = 0
    if await _sync_access(tx, user_id):
        assert tx.ctx.org_id is not None
        revoked = await _revoke_workspace_sessions(c, tx.ctx.org_id, {user_id}, "engagement_access_removed")
    await tx.audit("audit.engagement_member_removed", "audit_engagement", engagement_id,
                   {"user_id": str(user_id), "sessions_revoked": revoked})
    return await get_engagement(tx, p, engagement_id)


async def update_engagement(tx: Tx, p: Principal, engagement_id: uuid.UUID, *, ends_on: date | None = None,
                            scope_note: str | None = None) -> dict[str, Any]:
    row = await load(tx, p, engagement_id, lock=True)
    if row["status"] != "active":
        raise Conflict("This engagement has ended.", code="engagement_closed")
    new_end = ends_on or row["ends_on"]
    _check_dates(row["period_from"], row["period_to"], row["starts_on"], new_end)
    await tx.execute(
        "UPDATE audit_engagements SET ends_on = %(e)s, scope_note = coalesce(%(n)s, scope_note), "
        " expiry_notice_at = CASE WHEN %(e)s > ends_on THEN NULL ELSE expiry_notice_at END "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"e": new_end, "n": scope_note, "i": engagement_id})
    for member in await _members(tx, engagement_id):
        if member["removed_at"] is None:
            await _sync_access(tx, member["user_id"])
    await tx.audit("audit.engagement_updated", "audit_engagement", engagement_id,
                   {"ends_on_from": row["ends_on"].isoformat(), "ends_on": new_end.isoformat()})
    return await get_engagement(tx, p, engagement_id)


async def close_engagement(c: Container, tx: Tx, p: Principal | None, engagement_id: uuid.UUID, *,
                           reason: str | None = None) -> dict[str, Any]:
    """End the engagement: expire the auditor memberships tied to it and sign them out."""
    row = await tx.fetch_one(
        "UPDATE audit_engagements SET status = 'ended', ended_at = now(), ended_by = %(u)s, ended_reason = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(id)s AND status = 'active' RETURNING *",
        {"u": p.user_id if p else None, "r": reason or "Engagement closed", "id": engagement_id})
    if row is None:
        raise NotFound("Active audit engagement not found.")
    ended: set[uuid.UUID] = set()
    for member in await _members(tx, engagement_id):
        if member["removed_at"] is None and await _sync_access(tx, member["user_id"]):
            ended.add(member["user_id"])
    assert tx.ctx.org_id is not None
    revoked = await _revoke_workspace_sessions(c, tx.ctx.org_id, ended, "engagement_ended")
    await tx.audit("audit.engagement_closed", "audit_engagement", engagement_id,
                   {"firm": row["firm_name"], "reason": row["ended_reason"], "auditors_expired": len(ended),
                    "sessions_revoked": revoked, "automatic": p is None})
    row["auditors_expired"], row["sessions_revoked"] = len(ended), revoked
    return _public(row)


async def _tell_owners(c: Container, tx: Tx, *, title: str, body: str) -> None:
    people = await common.notify_owners(tx, kind="audit.engagement", title=title, body=body,
                                        link="/audit?tab=engagements", severity="warning")
    for person in people:
        try:
            await c.mailer.send(Mail(to=person["email"], subject=f"KoshAI: {title}"[:150], body=body))
        except Exception:  # noqa: S112 - the in-app notice above is the record; mail is best-effort
            continue


async def sweep(c: Container, tx: Tx) -> dict[str, int]:
    """Hourly: end engagements whose last day has passed; warn a week before."""
    today = common.today_ist()
    out = {"ended": 0, "notices": 0}
    due = await tx.fetch_all(
        "SELECT id, firm_name, ends_on FROM audit_engagements WHERE org_id = app.current_org() AND status = 'active' "
        "AND ends_on < %(t)s FOR UPDATE", {"t": today})
    for row in due:
        closed = await close_engagement(c, tx, None, row["id"], reason="Engagement period ended")
        await _tell_owners(
            c, tx, title=f"Audit engagement with {row['firm_name']} has ended",
            body=(f"The engagement ended on {row['ends_on'].isoformat()}. {closed['auditors_expired']} auditor "
                  f"account(s) lost access to this workspace and {closed['sessions_revoked']} open session(s) "
                  "were signed out."))
        out["ended"] += 1
    soon = await tx.fetch_all(
        "UPDATE audit_engagements SET expiry_notice_at = now() WHERE org_id = app.current_org() AND status = 'active' "
        "AND expiry_notice_at IS NULL AND ends_on >= %(t)s AND ends_on <= %(w)s RETURNING id, firm_name, ends_on",
        {"t": today, "w": today + timedelta(days=EXPIRY_NOTICE_DAYS)})
    for row in soon:
        await _tell_owners(
            c, tx, title=f"Audit engagement with {row['firm_name']} ends on {row['ends_on'].isoformat()}",
            body=("Auditor access stops automatically at the end of that day (India time). Extend the engagement "
                  "if the audit needs longer; otherwise nothing is required."))
        out["notices"] += 1
    return out


# ---------------------------------------------------------------------------------------
# Audit pack
# ---------------------------------------------------------------------------------------


def _scope(engagement: dict[str, Any]) -> dict[str, Any]:
    return {"pf": engagement["period_from"], "pt": engagement["period_to"], "ents": engagement["entity_ids"]}


_IN_SCOPE = ("e.org_id = app.current_org() AND e.entry_date BETWEEN %(pf)s AND %(pt)s "
             "AND (%(ents)s::uuid[] IS NULL OR e.entity_id = ANY (%(ents)s)) ")


async def _attachments(tx: Tx, entries: list[dict[str, Any]]) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Stored documents behind each voucher: ids in entry metadata, bill attachments, capture drafts."""
    links: list[tuple[uuid.UUID, uuid.UUID, str]] = []
    for entry in entries:
        for raw in (entry.get("metadata") or {}).get("attachment_ids") or []:
            try:
                links.append((entry["id"], uuid.UUID(str(raw)), "entry"))
            except ValueError:
                continue
    ids = [e["id"] for e in entries]
    bills = {e["source_id"]: e["id"] for e in entries if e.get("source_type") == "bill" and e.get("source_id")}
    if bills and await common.has_columns(tx, "bill_attachments", ("bill_id", "object_id")):
        for row in await tx.fetch_all(
                "SELECT bill_id, object_id FROM bill_attachments WHERE org_id = app.current_org() "
                "AND bill_id = ANY (%(b)s)", {"b": list(bills)}):
            links.append((bills[row["bill_id"]], row["object_id"], "bill"))
    if ids and await common.has_columns(tx, "capture_drafts", ("posted_entry_id", "document_object_id")):
        for row in await tx.fetch_all(
                "SELECT posted_entry_id, document_object_id FROM capture_drafts WHERE org_id = app.current_org() "
                "AND posted_entry_id = ANY (%(i)s) AND document_object_id IS NOT NULL", {"i": ids}):
            links.append((row["posted_entry_id"], row["document_object_id"], "capture"))
        for row in await tx.fetch_all(  # an invoice uploaded after the entry was posted
                "SELECT coalesce(d.posted_entry_id, jp.posted_entry_id) AS entry_id, e.object_id FROM entry_details e "
                "JOIN capture_drafts d ON d.org_id = e.org_id AND d.id = e.draft_id "
                "LEFT JOIN journal_proposals jp ON jp.org_id = d.org_id AND jp.id = d.journal_proposal_id "
                "WHERE e.org_id = app.current_org() AND e.object_id IS NOT NULL "
                "AND coalesce(d.posted_entry_id, jp.posted_entry_id) = ANY (%(i)s)", {"i": ids}):
            links.append((row["entry_id"], row["object_id"], "capture"))
    out: dict[uuid.UUID, list[dict[str, Any]]] = {i: [] for i in ids}
    if not links:
        return out
    objects = {r["id"]: r for r in await tx.fetch_all(
        "SELECT id, filename, mime, size_bytes, purpose, encode(sha256, 'hex') AS sha256, scan_status, created_at "
        "FROM stored_objects WHERE org_id = app.current_org() AND id = ANY (%(i)s)", {"i": [x[1] for x in links]})}
    for entry_id, object_id, via in links:
        obj = objects.get(object_id)
        if obj and all(a["object_id"] != object_id for a in out[entry_id]):
            out[entry_id].append({"object_id": object_id, "via": via, **{k: v for k, v in obj.items() if k != "id"}})
    return out


async def vouchers(tx: Tx, p: Principal, engagement_id: uuid.UUID, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    engagement = await load(tx, p, engagement_id)
    rows = await tx.fetch_all(
        "SELECT e.id, e.seq, e.entry_date, e.posted_at, e.entry_type, e.narration, e.source_type, e.source_id, "  # noqa: S608 - constant SQL fragments only
        "       e.total_minor, e.entity_id, e.reverses_entry_id, e.approval_request_id, e.metadata, "
        "       encode(e.entry_hash, 'hex') AS entry_hash, encode(e.prev_hash, 'hex') AS prev_hash, "
        "       count(*) OVER () AS total "
        f"FROM journal_entries e WHERE {_IN_SCOPE} ORDER BY e.seq LIMIT %(l)s OFFSET %(o)s",
        {**_scope(engagement), **common.page(limit, offset)})
    items, total = common.split_total(rows)
    attached = await _attachments(tx, items)
    for item in items:
        item["attachments"] = attached[item["id"]]
        item.pop("metadata", None)
    await tx.audit("audit.register_viewed", "audit_engagement", engagement_id,
                   {"offset": max(0, offset), "rows": len(items), "first_seq": items[0]["seq"] if items else None,
                    "last_seq": items[-1]["seq"] if items else None})
    return {"items": items, "total": total}


async def _entry_in_scope(tx: Tx, engagement: dict[str, Any], entry_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT e.id, e.seq, e.source_type, e.source_id, e.metadata FROM journal_entries e WHERE {_IN_SCOPE} "  # noqa: S608
        "AND e.id = %(i)s", {**_scope(engagement), "i": entry_id})
    if row is None:
        raise NotFound("That voucher is not part of this engagement.")
    return row


async def voucher(tx: Tx, p: Principal, engagement_id: uuid.UUID, entry_id: uuid.UUID) -> dict[str, Any]:
    engagement = await load(tx, p, engagement_id)
    head = await _entry_in_scope(tx, engagement, entry_id)
    entry = await ledger.get_entry(tx, entry_id)
    entry["attachments"] = (await _attachments(tx, [head]))[entry_id]
    await tx.audit("audit.entry_viewed", "journal_entry", entry_id,
                   {"engagement_id": str(engagement_id), "seq": entry["seq"]})
    return entry


async def attachment(c: Container, tx: Tx, p: Principal, engagement_id: uuid.UUID, entry_id: uuid.UUID,
                     object_id: uuid.UUID) -> tuple[bytes, dict[str, Any]]:
    engagement = await load(tx, p, engagement_id)
    head = await _entry_in_scope(tx, engagement, entry_id)
    if all(a["object_id"] != object_id for a in (await _attachments(tx, [head]))[entry_id]):
        raise NotFound("That document is not attached to this voucher.")
    data, meta = await storage.get(c, tx, object_id)
    await tx.audit("audit.attachment_viewed", "stored_object", object_id,
                   {"engagement_id": str(engagement_id), "entry_id": str(entry_id), "sha256": meta["sha256"],
                    "size_bytes": meta["size_bytes"]})
    return data, meta


_AGING_SQL = {
    # table -> constant query. Outstanding = total - settled, bucketed by days past due today.
    "bills": "FROM bills t WHERE t.org_id = app.current_org() AND t.status = 'posted' ",
    "invoices": "FROM invoices t WHERE t.org_id = app.current_org() AND t.status = 'posted' ",
}
_AGING_COLUMNS = ("status", "due_date", "base_total_minor", "base_settled_minor", "entity_id")


async def _aging(tx: Tx, table: str, engagement: dict[str, Any]) -> dict[str, Any] | None:
    if not await common.has_columns(tx, table, _AGING_COLUMNS):
        return None
    today = common.today_ist()
    row = await tx.fetch_one(
        "SELECT count(*) AS open_documents, coalesce(sum(o), 0) AS outstanding_minor, "  # noqa: S608 - constant SQL fragments only
        " coalesce(sum(o) FILTER (WHERE d <= 0), 0) AS not_due_minor, "
        " coalesce(sum(o) FILTER (WHERE d BETWEEN 1 AND 30), 0) AS days_1_30_minor, "
        " coalesce(sum(o) FILTER (WHERE d BETWEEN 31 AND 60), 0) AS days_31_60_minor, "
        " coalesce(sum(o) FILTER (WHERE d BETWEEN 61 AND 90), 0) AS days_61_90_minor, "
        " coalesce(sum(o) FILTER (WHERE d > 90), 0) AS over_90_minor "
        "FROM (SELECT t.base_total_minor - t.base_settled_minor AS o, %(today)s::date - t.due_date AS d "
        f"{_AGING_SQL[table]} AND t.base_total_minor > t.base_settled_minor "
        "AND (%(ents)s::uuid[] IS NULL OR t.entity_id = ANY (%(ents)s))) x",
        {"today": today, "ents": engagement["entity_ids"]})
    assert row is not None
    return {"as_of": today, **{k: int(v) for k, v in row.items()}}


async def pack(tx: Tx, p: Principal, engagement_id: uuid.UUID) -> dict[str, Any]:
    """Index of everything the engagement covers: statements, register totals, summaries, seals."""
    engagement = await load(tx, p, engagement_id)
    scope = _scope(engagement)
    entity_rows = await tx.fetch_all(
        "SELECT id, name, legal_name, entity_type FROM entities WHERE org_id = app.current_org() "
        "AND (%(ents)s::uuid[] IS NULL OR id = ANY (%(ents)s)) ORDER BY name", {"ents": scope["ents"]})
    # One set of statements per entity in scope; a single consolidated set when the scope is everything.
    targets: list[uuid.UUID | None] = [r["id"] for r in entity_rows] if scope["ents"] else [None]
    statements = []
    for entity_id in targets:
        statements.append({
            "entity_id": entity_id,
            "trial_balance": await reports.trial_balance(tx, as_of=scope["pt"], entity_id=entity_id),
            "profit_and_loss": await reports.profit_and_loss(tx, date_from=scope["pf"], date_to=scope["pt"],
                                                             entity_id=entity_id),
            "balance_sheet": await reports.balance_sheet(tx, as_of=scope["pt"], entity_id=entity_id),
            "cash_flow": await reports.cash_flow(tx, date_from=scope["pf"], date_to=scope["pt"], entity_id=entity_id),
        })
    register = await tx.fetch_one(
        "SELECT count(*) AS entries, coalesce(sum(e.total_minor), 0) AS total_minor, min(e.seq) AS first_seq, "  # noqa: S608 - constant SQL fragments only
        " max(e.seq) AS last_seq, count(*) FILTER (WHERE e.entry_type = 'reversal') AS reversals "
        f"FROM journal_entries e WHERE {_IN_SCOPE}", scope)
    by_type = await tx.fetch_all(
        "SELECT e.entry_type, count(*) AS entries, sum(e.total_minor) AS total_minor "  # noqa: S608 - constant SQL fragments only
        f"FROM journal_entries e WHERE {_IN_SCOPE} GROUP BY 1 ORDER BY 1", scope)
    from koshai.modules.audit import service

    summaries = {"payables_aging": await _aging(tx, "bills", engagement),
                 "receivables_aging": await _aging(tx, "invoices", engagement)}
    base = f"/audit/engagements/{engagement_id}"
    await tx.audit("audit.pack_viewed", "audit_engagement", engagement_id,
                   {"period_from": scope["pf"].isoformat(), "period_to": scope["pt"].isoformat()})
    return {
        "engagement": engagement, "entities": entity_rows, "statements": statements,
        "journal_register": {**(register or {}), "by_type": by_type},
        "summaries": {k: v for k, v in summaries.items() if v is not None},
        "unavailable": sorted(k for k, v in summaries.items() if v is None),
        "chains": await service.verify_chains(tx),
        "links": {"vouchers": f"{base}/vouchers", "voucher": f"{base}/vouchers/{{entry_id}}",
                  "attachment": f"{base}/vouchers/{{entry_id}}/attachments/{{object_id}}", "sample": f"{base}/sample",
                  "audit_log": "/audit/log"},
    }


# ---------------------------------------------------------------------------------------
# Sampling
# ---------------------------------------------------------------------------------------


async def sample_entries(tx: Tx, *, date_from: date, date_to: date, size: int = 25, method: str = "monetary_unit",
                         seed: str | None = None, entity_ids: list[uuid.UUID] | None = None,
                         min_amount_minor: int = 0, engagement_id: uuid.UUID | None = None) -> dict[str, Any]:
    """A reproducible sample of posted entries. The seed is returned and written to the audit
    trail with the selection fingerprint: the same seed and parameters always re-draw it."""
    if date_to < date_from:
        raise Invalid("date_to must be on or after date_from.")
    rows = await tx.fetch_all(
        "SELECT e.id, e.seq, e.entry_date, e.narration, e.total_minor FROM journal_entries e "  # noqa: S608 - constant SQL fragments only
        f"WHERE {_IN_SCOPE} AND e.total_minor >= %(min)s ORDER BY e.seq LIMIT %(cap)s",
        {"pf": date_from, "pt": date_to, "ents": entity_ids or None, "min": max(0, min_amount_minor),
         "cap": MAX_SAMPLE_POPULATION + 1})
    if len(rows) > MAX_SAMPLE_POPULATION:
        raise Invalid("That population is too large to sample in one draw; narrow the period.", code="population_too_large")
    by_id = {r["id"]: r for r in rows}
    population = [stats.SampleItem(id=r["id"], seq=r["seq"], amount_minor=int(r["total_minor"])) for r in rows]
    used_seed = seed or secrets.token_hex(8)
    meta: dict[str, Any] = {}
    if method == "random":
        chosen = stats.random_sample(population, size, used_seed)
    else:
        chosen, meta = stats.monetary_unit_sample(population, size, used_seed)
    digest = stats.selection_digest(chosen)
    await tx.audit("audit.sample_drawn", "audit_engagement" if engagement_id else "audit_sample",
                   engagement_id or digest[:32],
                   {"method": method, "seed": used_seed, "requested_size": size, "sample_size": len(chosen),
                    "population_size": len(population), "date_from": date_from.isoformat(),
                    "date_to": date_to.isoformat(), "min_amount_minor": max(0, min_amount_minor),
                    "selection_digest": digest})
    return {
        "method": method, "seed": used_seed, "population_size": len(population),
        "population_total_minor": sum(i.amount_minor for i in population), "sample_size": len(chosen),
        "selection_digest": digest, "meta": meta,
        "items": [{"id": str(i.id), "seq": i.seq, "amount_minor": i.amount_minor,
                   "entry_date": by_id[i.id]["entry_date"], "narration": by_id[i.id]["narration"],
                   "label": f"#{i.seq} {by_id[i.id]['narration']}"} for i in chosen],
    }


async def engagement_sample(tx: Tx, p: Principal, engagement_id: uuid.UUID, **kwargs: Any) -> dict[str, Any]:
    engagement = await load(tx, p, engagement_id)
    return await sample_entries(tx, date_from=engagement["period_from"], date_to=engagement["period_to"],
                                entity_ids=engagement["entity_ids"], engagement_id=engagement_id, **kwargs)
