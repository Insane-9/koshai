"""Trust console: security events, incidents with the two Indian reporting clocks, containment
and the automated reactions that tie them together.

Incidents carry ONE awareness timestamp (immutable in the database). Both reporting clocks —
CERT-In and the DPDP Rules — are computed from it using effective-dated statutory rules
(``incident.report.certin`` / ``incident.report.dpdp``): the windows, authorities, penalties
and commencement dates are data, never constants here. A clock whose commencement date lies
after the awareness date is shown as "not yet in force"; a missing rule is reported as a
statutory error, never guessed.

Response targets and reaction thresholds below ARE constants: they are this product's
operating policy and tuning values, not statute.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from koshai.core import statutory
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.registry import Event
from koshai.modules.audit import common, snapshots
from koshai.modules.identity import service as identity_service

# Severity -> (objective, minutes from awareness). Product policy (spec §4.3).
SEVERITY_TARGETS: dict[str, tuple[str, int]] = {
    "SEV-1": ("contain", 15),
    "SEV-2": ("contain", 30),
    "SEV-3": ("resolve", 24 * 60),
}

# --- automated-containment tuning values ---------------------------------------------------
RLS_BURST_COUNT = 5  # tenant-boundary violations by ONE user ...
RLS_BURST_WINDOW_MINUTES = 10  # ... within this window => SEV-2 and that user is signed out
MASS_EXPORT_COUNT = 3  # large exports by one user ...
MASS_EXPORT_WINDOW_MINUTES = 60  # ... within this window => SEV-2
BANK_CHANGE_COUNT = 3  # vendor bank-detail change attempts (any user) ...
BANK_CHANGE_WINDOW_MINUTES = 24 * 60  # ... within this window => SEV-2
BANK_CHANGE_KINDS = ("bank_change_attempt", "vendor_bank_change_attempt", "bank_change_blocked")
CLOCK_REMINDER_MINUTES_BEFORE = (120, 30, 0)  # reminders before each reporting deadline (0 = at the deadline)

CLOCK_RULES: tuple[tuple[str, str], ...] = (("certin", "incident.report.certin"), ("dpdp", "incident.report.dpdp"))
_STATUS_FLOW: dict[str, tuple[str, ...]] = {
    "open": ("contained", "closed"),
    "contained": ("reported", "closed"),
    "reported": ("closed",),
    "closed": ("open",),  # re-opening is allowed and leaves its mark on the timeline
}

# ---------------------------------------------------------------------------------------
# Security events
# ---------------------------------------------------------------------------------------


async def list_security_events(tx: Tx, *, severity: str | None = None, kind: str | None = None,
                               unresolved_only: bool = False, user_id: uuid.UUID | None = None,
                               date_from: date | None = None, date_to: date | None = None,
                               limit: int = 50, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT se.id, se.at, se.kind, se.severity, se.user_id, u.full_name AS user_name, host(se.ip) AS ip, se.detail, "
        " ser.note AS resolution_note, coalesce(ser.resolved_at, se.resolved_at) AS resolved_at, ser.resolved_by, "
        " ser.incident_id, count(*) OVER () AS total "
        "FROM security_events se "
        "LEFT JOIN security_event_resolutions ser ON ser.org_id = se.org_id AND ser.event_id = se.id "
        "LEFT JOIN users u ON u.id = se.user_id "
        "WHERE se.org_id = app.current_org() AND (%(sev)s::text IS NULL OR se.severity = %(sev)s) "
        "AND (%(k)s::text IS NULL OR se.kind = %(k)s) AND (%(u)s::uuid IS NULL OR se.user_id = %(u)s) "
        "AND (NOT %(open)s OR (ser.event_id IS NULL AND se.resolved_at IS NULL)) "
        "AND (%(f)s::timestamptz IS NULL OR se.at >= %(f)s) AND (%(t)s::timestamptz IS NULL OR se.at < %(t)s) "
        "ORDER BY se.id DESC LIMIT %(l)s OFFSET %(o)s",
        {**common.page(limit, offset), "sev": severity, "k": kind, "u": user_id, "open": unresolved_only,
         "f": common.ist_day_start(date_from) if date_from else None,
         "t": common.ist_day_end(date_to) if date_to else None})
    items, total = common.split_total(rows)
    return {"items": items, "total": total}


async def resolve_security_event(tx: Tx, p: Principal, event_id: int, *, note: str,
                                 incident_id: uuid.UUID | None = None) -> dict[str, Any]:
    found = await tx.fetch_val(
        "UPDATE security_events SET resolved_at = coalesce(resolved_at, now()) "
        "WHERE org_id = app.current_org() AND id = %(id)s RETURNING id", {"id": event_id})
    if found is None:
        raise NotFound("Security event not found.")
    if incident_id is not None:
        await _incident(tx, incident_id)
    row = await tx.fetch_one(
        "INSERT INTO security_event_resolutions (org_id, event_id, note, incident_id, resolved_by) "
        "VALUES (app.current_org(), %(id)s, %(n)s, %(inc)s, %(u)s) "
        "ON CONFLICT (org_id, event_id) DO UPDATE SET note = EXCLUDED.note, incident_id = EXCLUDED.incident_id, "
        " resolved_by = EXCLUDED.resolved_by, resolved_at = now() RETURNING *",
        {"id": event_id, "n": note, "inc": incident_id, "u": p.user_id})
    await tx.audit("trust.security_event_resolved", "security_event", str(event_id),
                   {"note": note, "incident_id": str(incident_id) if incident_id else None})
    assert row is not None
    return row


# ---------------------------------------------------------------------------------------
# Reporting clocks
# ---------------------------------------------------------------------------------------


def _clock(rule: statutory.Rule, key: str, incident: dict[str, Any], now: datetime) -> dict[str, Any]:
    params = rule.params
    aware: datetime = incident["aware_at"]
    try:
        commencement = date.fromisoformat(str(params["commencement_date"]))
    except (KeyError, ValueError) as exc:
        raise statutory.RuleMissing(
            f"Statutory rule {rule.code} has no usable commencement date. KoshAI will not guess whether it is in force.",
            details={"code": rule.code}) from exc
    in_force = commencement <= aware.astimezone(common.IST).date()
    applies = not (params.get("applies_when") == "personal_data" and incident["personal_data_affected"] is False)
    filings = incident.get("filings") or {}
    milestones = []
    for spec in params.get("milestones") or []:
        without_delay = bool(spec.get("without_delay"))
        hours = spec.get("window_hours")
        if not without_delay and (isinstance(hours, bool) or not isinstance(hours, int) or hours <= 0):
            raise statutory.RuleMissing(
                f"Statutory rule {rule.code} has no reporting window for '{spec.get('key')}'.",
                details={"code": rule.code})
        due = aware if without_delay else aware + timedelta(hours=int(hours))
        milestone_id = f"{key}.{spec['key']}"
        filed = filings.get(milestone_id)
        filed_at = datetime.fromisoformat(filed["at"]) if filed and filed.get("at") else None
        if not in_force:
            status = "not_yet_in_force"
        elif not applies:
            status = "not_applicable"
        elif filed_at is not None:
            status = "met" if without_delay or filed_at <= due else "met_late"
        elif without_delay:
            status = "due_now"
        else:
            status = "overdue" if now > due else "pending"
        milestones.append({
            "id": milestone_id, "key": spec["key"], "label": spec.get("label") or spec["key"],
            "recipients": spec.get("recipients") or [], "without_delay": without_delay,
            "window_hours": None if without_delay else int(hours), "due_at": due.isoformat(), "status": status,
            "seconds_remaining": None if filed_at is not None else int((due - now).total_seconds()), "filed": filed})
    return {
        "code": rule.code, "authority": params.get("authority"), "authority_name": params.get("authority_name"),
        "title": rule.title, "in_force": in_force, "applies": applies,
        "status": "in_force" if in_force else "not_yet_in_force",
        "commencement_date": commencement.isoformat(), "commencement_status": params.get("commencement_status"),
        "clock_starts": params.get("clock_starts"), "penalties": params.get("penalties") or [],
        "channels": params.get("channels") or {}, "verification_status": rule.verification_status,
        "citation": rule.citation(), "milestones": milestones,
    }


async def reporting_clocks(tx: Tx, incident: dict[str, Any], *, strict: bool = False) -> tuple[dict[str, Any], dict[str, Any]]:
    """(clocks, errors). With ``strict`` a missing rule raises the statutory error instead."""
    on = incident["aware_at"].astimezone(common.IST).date()
    now = datetime.now(UTC)
    clocks: dict[str, Any] = {}
    errors: dict[str, Any] = {}
    for key, code in CLOCK_RULES:
        try:
            clocks[key] = _clock(await statutory.get(tx, code, on=on), key, incident, now)
        except statutory.RuleMissing as exc:
            if strict:
                raise
            errors[key] = {"code": exc.code, "message": exc.message, "rule": code}
    return clocks, errors


async def _decorate(tx: Tx, row: dict[str, Any]) -> dict[str, Any]:
    clocks, errors = await reporting_clocks(tx, row)
    # `deadlines` lists the obligations that apply to this incident; `clocks` has every clock.
    row["deadlines"] = {k: v for k, v in clocks.items() if v["applies"]}
    row["clocks"] = clocks
    row["deadline_errors"] = errors
    objective, minutes = SEVERITY_TARGETS[row["severity"]]
    done = row["contained_at"] if objective == "contain" else row["closed_at"]
    row["response_target"] = {
        "objective": objective, "minutes": minutes, "due_at": row["response_due_at"], "met_at": done,
        "met": None if done is None else done <= row["response_due_at"],
        "seconds_remaining": None if done else int((row["response_due_at"] - datetime.now(UTC)).total_seconds())}
    return row


# ---------------------------------------------------------------------------------------
# Incidents
# ---------------------------------------------------------------------------------------


async def _incident(tx: Tx, incident_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM incidents WHERE org_id = app.current_org() AND id = %(id)s" + (" FOR UPDATE" if lock else ""),  # noqa: S608 - constant SQL fragments only
        {"id": incident_id})
    if row is None:
        raise NotFound("Incident not found.")
    return row


async def add_timeline(tx: Tx, incident_id: uuid.UUID, kind: str, message: str, *,
                       actor: uuid.UUID | None = None, detail: dict[str, Any] | None = None) -> None:
    await tx.execute(
        "INSERT INTO incident_events (org_id, incident_id, kind, actor_user_id, actor_kind, message, detail) "
        "VALUES (app.current_org(), %(i)s, %(k)s, %(u)s, %(ak)s, %(m)s, %(d)s)",
        {"i": incident_id, "k": kind, "u": actor, "ak": "user" if actor else "system", "m": message[:4000],
         "d": J(detail or {})})


async def create_incident(tx: Tx, p: Principal | None, *, title: str, description: str | None = None,
                          severity: str = "SEV-2", aware_at: datetime | None = None,
                          occurred_at: datetime | None = None, personal_data_affected: bool | None = None,
                          source: str = "manual", trigger_kind: str | None = None,
                          dedupe_key: str | None = None) -> dict[str, Any]:
    now = datetime.now(UTC)
    aware = aware_at or now
    if aware.tzinfo is None or (occurred_at is not None and occurred_at.tzinfo is None):
        raise Invalid("Timestamps need a timezone offset.", code="naive_timestamp")
    if aware > now + timedelta(minutes=1):
        raise Invalid("The awareness time cannot be in the future.", code="invalid_aware_at")
    if occurred_at is not None and occurred_at > aware + timedelta(minutes=1):
        raise Invalid("An incident cannot occur after you became aware of it.", code="invalid_occurred_at")
    if severity not in SEVERITY_TARGETS:
        raise Invalid("Invalid severity.", code="invalid_severity")
    await tx.lock("trust.incidents")
    if dedupe_key:
        existing = await tx.fetch_one(
            "SELECT * FROM incidents WHERE org_id = app.current_org() AND dedupe_key = %(dk)s AND status <> 'closed'",
            {"dk": dedupe_key})
        if existing is not None:
            existing["already_open"] = True
            return await _decorate(tx, existing)
    number = int(await tx.fetch_val(
        "SELECT coalesce(max(number), 0) + 1 FROM incidents WHERE org_id = app.current_org()") or 1)
    actor = p.user_id if p else None
    row = await tx.fetch_one(
        "INSERT INTO incidents (org_id, number, title, description, severity, source, trigger_kind, dedupe_key, "
        " aware_at, occurred_at, response_due_at, personal_data_affected, lead_user_id, created_by) "
        "VALUES (app.current_org(), %(num)s, %(t)s, %(d)s, %(sev)s, %(src)s, %(tk)s, %(dk)s, %(aw)s, %(oc)s, %(rd)s, "
        " %(pda)s, %(u)s, %(u)s) RETURNING *",
        {"num": number, "t": title, "d": description, "sev": severity, "src": source, "tk": trigger_kind,
         "dk": dedupe_key, "aw": aware, "oc": occurred_at,
         "rd": aware + timedelta(minutes=SEVERITY_TARGETS[severity][1]), "pda": personal_data_affected, "u": actor})
    assert row is not None
    await add_timeline(tx, row["id"], "opened", f"Incident INC-{number:04d} opened ({severity}).", actor=actor,
                       detail={"source": source, "trigger_kind": trigger_kind, "aware_at": aware.isoformat()})
    await tx.audit("trust.incident_opened", "incident", row["id"],
                   {"number": number, "severity": severity, "source": source, "trigger_kind": trigger_kind,
                    "aware_at": aware.isoformat()})
    row["already_open"] = False
    out = await _decorate(tx, row)
    for clock in out["clocks"].values():  # nudge the responders before each live deadline
        for milestone in clock["milestones"]:
            if milestone["status"] != "pending":
                continue
            due = datetime.fromisoformat(milestone["due_at"])
            for minutes in CLOCK_REMINDER_MINUTES_BEFORE:
                delay = int((due - timedelta(minutes=minutes) - now).total_seconds())
                if delay > 0:
                    await tx.enqueue("trust.clock_reminder",
                                     {"incident_id": str(row["id"]), "milestone": milestone["id"], "minutes": minutes},
                                     delay_seconds=delay, dedupe_key=f"{row['id']}:{milestone['id']}:{minutes}")
    return out


async def clock_reminder(tx: Tx, payload: dict[str, Any]) -> None:
    row = await tx.fetch_one("SELECT * FROM incidents WHERE org_id = app.current_org() AND id = %(i)s",
                             {"i": payload["incident_id"]})
    if row is None or row["status"] == "closed":
        return
    clocks, _ = await reporting_clocks(tx, row)
    for clock in clocks.values():
        for milestone in clock["milestones"]:
            if milestone["id"] != payload["milestone"] or milestone["status"] not in ("pending", "overdue"):
                continue
            left = int(payload.get("minutes") or 0)
            text = (f"{milestone['label']}: the deadline has passed." if left == 0
                    else f"{milestone['label']}: {left} minutes left.")
            await add_timeline(tx, row["id"], "reminder", text, detail={"milestone": milestone["id"]})
            await common.notify(tx, kind="security.alert", severity="critical", audience_permission="trust.manage",
                                title=f"INC-{row['number']:04d} · {text}"[:200], link=f"/trust?incident={row['id']}")


async def list_incidents(tx: Tx, *, status: str | None = None, severity: str | None = None,
                         limit: int = 50, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT *, count(*) OVER () AS total FROM incidents WHERE org_id = app.current_org() "
        "AND (%(st)s::text IS NULL OR status = %(st)s) AND (%(sev)s::text IS NULL OR severity = %(sev)s) "
        "ORDER BY aware_at DESC, number DESC LIMIT %(l)s OFFSET %(o)s",
        {**common.page(limit, offset), "st": status, "sev": severity})
    items, total = common.split_total(rows)
    return {"items": [await _decorate(tx, r) for r in items], "total": total}


async def get_incident(tx: Tx, incident_id: uuid.UUID) -> dict[str, Any]:
    row = await _incident(tx, incident_id)
    row["timeline"] = await tx.fetch_all(
        "SELECT ie.*, u.full_name AS actor_name FROM incident_events ie LEFT JOIN users u ON u.id = ie.actor_user_id "
        "WHERE ie.org_id = app.current_org() AND ie.incident_id = %(id)s ORDER BY ie.id", {"id": incident_id})
    row["review"] = await tx.fetch_one(
        "SELECT * FROM incident_reviews WHERE org_id = app.current_org() AND incident_id = %(id)s", {"id": incident_id})
    row["snapshots"] = await tx.fetch_all(
        "SELECT id, provider, status, reference, label, requested_at FROM forensic_snapshots "
        "WHERE org_id = app.current_org() AND incident_id = %(id)s ORDER BY requested_at", {"id": incident_id})
    row["containment"] = await tx.fetch_all(
        "SELECT id, action, automated, changed, reason, result, at FROM containment_actions "
        "WHERE org_id = app.current_org() AND incident_id = %(id)s ORDER BY id", {"id": incident_id})
    return await _decorate(tx, row)


async def incident_clocks(tx: Tx, incident_id: uuid.UUID) -> dict[str, Any]:
    """Live countdowns. Raises the statutory error when a rule is not on file."""
    row = await _incident(tx, incident_id)
    clocks, _ = await reporting_clocks(tx, row, strict=True)
    return {"incident_id": incident_id, "aware_at": row["aware_at"], "now": datetime.now(UTC), "clocks": clocks}


def _filing(p: Principal, value: Any, now: datetime) -> dict[str, Any]:
    data = value if isinstance(value, dict) else {}
    at = data.get("at")
    try:
        when = datetime.fromisoformat(str(at)) if at else now
    except ValueError as exc:
        raise Invalid("A filing time must be an ISO-8601 timestamp.", code="invalid_filing") from exc
    if when.tzinfo is None or when > now + timedelta(minutes=1):
        raise Invalid("A filing time needs a timezone and cannot be in the future.", code="invalid_filing")
    return {"at": when.isoformat(), "reference": str(data.get("reference") or "")[:200] or None,
            "note": str(data.get("note") or "")[:1000] or None, "recorded_by": str(p.user_id),
            "recorded_at": now.isoformat()}


async def update_incident(tx: Tx, p: Principal, incident_id: uuid.UUID, *, status: str | None = None,
                          personal_data_affected: bool | None = None, filings: dict[str, Any] | None = None,
                          not_reportable_reason: str | None = None, note: str | None = None,
                          title: str | None = None, description: str | None = None, severity: str | None = None,
                          affected_data: dict[str, Any] | None = None,
                          lead_user_id: uuid.UUID | None = None) -> dict[str, Any]:
    row = await _incident(tx, incident_id, lock=True)
    now = datetime.now(UTC)
    warnings: list[str] = []
    new_status = status or row["status"]
    if new_status != row["status"] and new_status not in _STATUS_FLOW[row["status"]]:
        raise Conflict(f"An incident that is {row['status']} cannot become {new_status}.", code="invalid_transition")
    if severity is not None and severity not in SEVERITY_TARGETS:
        raise Invalid("Invalid severity.", code="invalid_severity")
    clocks, _ = await reporting_clocks(tx, row)
    known = {m["id"] for c in clocks.values() for m in c["milestones"]}
    merged = dict(row["filings"] or {})
    for milestone_id, value in (filings or {}).items():
        if milestone_id not in known:
            raise Invalid(f"Unknown reporting milestone '{milestone_id}'.", code="unknown_milestone",
                          details={"allowed": sorted(known)})
        merged[milestone_id] = _filing(p, value, now)
        await add_timeline(tx, incident_id, "filing", f"Filing recorded for {milestone_id}.", actor=p.user_id,
                           detail={"milestone": milestone_id, **merged[milestone_id]})
    if affected_data is not None or personal_data_affected is not None:
        await add_timeline(tx, incident_id, "assessment", "Affected-data assessment updated.", actor=p.user_id,
                           detail={"personal_data_affected": personal_data_affected,
                                   "fields": sorted(affected_data or {})})
    new_severity = severity or row["severity"]
    if new_severity != row["severity"]:
        await add_timeline(tx, incident_id, "severity", f"Severity changed from {row['severity']} to {new_severity}.",
                           actor=p.user_id)
    if new_status != row["status"]:
        outstanding = [m["id"] for c in clocks.values() if c["in_force"] and c["applies"]
                       for m in c["milestones"] if m["id"] not in merged]
        if new_status == "reported" and outstanding:
            warnings.append("Marked reported, but no filing is recorded for: " + ", ".join(outstanding) + ".")
        if new_status == "closed" and outstanding and not (not_reportable_reason or row["not_reportable_reason"]):
            warnings.append("Closed without a recorded filing or a not-reportable reason for: "
                            + ", ".join(outstanding) + ".")
        if new_status == "closed" and row["severity"] in ("SEV-1", "SEV-2") and not await tx.fetch_val(
                "SELECT 1 FROM incident_reviews WHERE org_id = app.current_org() AND incident_id = %(i)s",
                {"i": incident_id}):
            warnings.append("Closed without a post-incident review; record one.")
        await add_timeline(tx, incident_id, "status", note or f"Status changed from {row['status']} to {new_status}.",
                           actor=p.user_id, detail={"from": row["status"], "to": new_status, "warnings": warnings})
    elif note:
        await add_timeline(tx, incident_id, "note", note, actor=p.user_id)
    reopened = row["status"] == "closed" and new_status == "open"
    updated = await tx.fetch_one(
        "UPDATE incidents SET status = %(st)s, severity = %(sev)s, title = coalesce(%(ti)s, title), "
        " description = coalesce(%(de)s, description), lead_user_id = coalesce(%(lead)s, lead_user_id), "
        " personal_data_affected = coalesce(%(pda)s, personal_data_affected), filings = %(fil)s, "
        " affected_data = affected_data || coalesce(%(ad)s, '{}'::jsonb), "
        " not_reportable_reason = coalesce(%(nrr)s, not_reportable_reason), "
        " response_due_at = aware_at + make_interval(mins => %(mins)s), "
        " contained_at = CASE WHEN %(re)s THEN NULL WHEN %(st)s <> 'open' THEN coalesce(contained_at, now()) ELSE contained_at END, "
        " reported_at = CASE WHEN %(re)s THEN NULL WHEN %(st)s = 'reported' THEN coalesce(reported_at, now()) ELSE reported_at END, "
        " closed_at = CASE WHEN %(st)s = 'closed' THEN coalesce(closed_at, now()) ELSE NULL END "
        "WHERE org_id = app.current_org() AND id = %(id)s RETURNING *",
        {"st": new_status, "sev": new_severity, "ti": title, "de": description, "lead": lead_user_id,
         "pda": personal_data_affected, "fil": J(merged), "ad": J(affected_data) if affected_data is not None else None,
         "nrr": not_reportable_reason, "mins": SEVERITY_TARGETS[new_severity][1], "re": reopened, "id": incident_id})
    assert updated is not None
    await tx.audit("trust.incident_updated", "incident", incident_id,
                   {"status": new_status, "from_status": row["status"], "severity": new_severity,
                    "filings": sorted(filings or {}), "personal_data_affected": personal_data_affected})
    updated["warnings"] = warnings
    return await _decorate(tx, updated)


async def record_review(tx: Tx, p: Principal, incident_id: uuid.UUID, *, summary: str, root_cause: str,
                        impact: str | None, what_went_well: str | None, what_went_wrong: str | None,
                        action_items: list[dict[str, Any]]) -> dict[str, Any]:
    await _incident(tx, incident_id, lock=True)
    row = await tx.fetch_one(
        "INSERT INTO incident_reviews (org_id, incident_id, summary, root_cause, impact, what_went_well, "
        " what_went_wrong, action_items, recorded_by) VALUES (app.current_org(), %(i)s, %(s)s, %(rc)s, %(im)s, %(w)s, "
        " %(x)s, %(a)s, %(u)s) ON CONFLICT (org_id, incident_id) DO UPDATE SET summary = EXCLUDED.summary, "
        " root_cause = EXCLUDED.root_cause, impact = EXCLUDED.impact, what_went_well = EXCLUDED.what_went_well, "
        " what_went_wrong = EXCLUDED.what_went_wrong, action_items = EXCLUDED.action_items, "
        " recorded_by = EXCLUDED.recorded_by RETURNING *",
        {"i": incident_id, "s": summary, "rc": root_cause, "im": impact, "w": what_went_well, "x": what_went_wrong,
         "a": J(action_items), "u": p.user_id})
    await add_timeline(tx, incident_id, "review", "Post-incident review recorded.", actor=p.user_id)
    await tx.audit("trust.incident_review_recorded", "incident", incident_id, {"action_items": len(action_items)})
    assert row is not None
    return row


def _ist(value: datetime | None) -> str:
    return value.astimezone(common.IST).strftime("%Y-%m-%d %H:%M IST") if value else "Not known"


async def certin_report_draft(tx: Tx, p: Principal, incident_id: uuid.UUID) -> dict[str, Any]:
    """A pre-filled draft in the shape of CERT-In's incident report. A human reviews and files it."""
    row = await _incident(tx, incident_id)
    clocks, _ = await reporting_clocks(tx, row, strict=True)
    clock = clocks["certin"]
    org = await tx.fetch_one("SELECT name, industry FROM organizations WHERE id = app.current_org()")
    assert org is not None
    timeline = await tx.fetch_all(
        "SELECT at, kind, message FROM incident_events WHERE org_id = app.current_org() AND incident_id = %(i)s "
        "AND kind IN ('automated_action', 'containment', 'status') ORDER BY id", {"i": incident_id})
    data = row["affected_data"] or {}
    fields = {
        "reporting_entity": {"organisation": org["name"], "sector": org["industry"], "reported_by": p.full_name,
                             "email": p.email, "phone": None},
        "incident": {"reference": f"INC-{row['number']:04d}", "type": data.get("incident_type"), "title": row["title"],
                     "severity": row["severity"], "occurred_at": _ist(row["occurred_at"]),
                     "noticed_at": _ist(row["aware_at"]), "description": row["description"]},
        "affected": {"systems": data.get("systems"), "data_categories": data.get("data_categories"),
                     "records_estimate": data.get("records_estimate"),
                     "personal_data_affected": row["personal_data_affected"], "summary": data.get("summary")},
        "actions_taken": [f"{_ist(t['at'])} — {t['message']}" for t in timeline],
        "report_due_at": clock["milestones"][0]["due_at"], "channels": clock["channels"],
    }
    lines = [
        "DRAFT — CYBER SECURITY INCIDENT REPORT TO CERT-In", "",
        f"Organisation: {org['name']}", f"Sector: {org['industry'] or '—'}",
        f"Reported by: {p.full_name} <{p.email}>", "",
        f"Incident reference: {fields['incident']['reference']} ({row['severity']})", f"Title: {row['title']}",
        f"Type of incident: {data.get('incident_type') or '— to be classified —'}",
        f"Date and time of occurrence: {_ist(row['occurred_at'])}",
        f"Date and time noticed: {_ist(row['aware_at'])}",
        f"Report due by: {_ist(datetime.fromisoformat(clock['milestones'][0]['due_at']))}", "",
        "Description:", row["description"] or "—", "",
        f"Affected systems: {data.get('systems') or '—'}",
        f"Data categories involved: {data.get('data_categories') or '—'}",
        f"Estimated records: {data.get('records_estimate') if data.get('records_estimate') is not None else '—'}",
        f"Personal data affected: {'Not assessed yet' if row['personal_data_affected'] is None else 'Yes' if row['personal_data_affected'] else 'No'}",
        "", "Actions taken so far:", *([f"- {a}" for a in fields["actions_taken"]] or ["- —"]), "",
        f"Basis: {clock['citation']['source_ref']} (rule status: {clock['verification_status']}).",
        "This draft was generated by KoshAI from the incident record. Check it against the current CERT-In "
        "reporting format and have it reviewed before filing.",
    ]
    await add_timeline(tx, incident_id, "report_draft", "CERT-In report draft generated.", actor=p.user_id)
    await tx.audit("trust.incident_report_exported", "incident", incident_id, {"format": "certin-draft"})
    return {"format": "certin-incident-report/draft", "incident_id": incident_id, "fields": fields,
            "text": "\n".join(lines), "citation": clock["citation"], "verification_status": clock["verification_status"]}


async def reporting_obligations(tx: Tx) -> dict[str, Any]:
    today = common.today_ist()
    rules = await statutory.list_effective(tx, "incident.", on=today)
    return {"as_of": today, "items": [{**r.citation(), "params": r.params} for r in rules]}


# ---------------------------------------------------------------------------------------
# Containment
# ---------------------------------------------------------------------------------------

ACTIONS = ("freeze", "unfreeze", "revoke_sessions", "revoke_user_sessions", "revoke_api_keys",
           "quarantine_connectors", "release_connectors", "snapshot")


async def _connectors_quarantined(tx: Tx) -> dict[str, Any] | None:
    last = await tx.fetch_one(
        "SELECT action, result, at FROM containment_actions WHERE org_id = app.current_org() "
        "AND action IN ('quarantine_connectors', 'release_connectors') ORDER BY id DESC LIMIT 1")
    return last if last and last["action"] == "quarantine_connectors" else None


async def contain(c: Container, tx: Tx, p: Principal | None, *, action: str, reason: str,
                  incident_id: uuid.UUID | None = None, target_user_id: uuid.UUID | None = None,
                  automated: bool = False, include_current_session: bool = False) -> dict[str, Any]:
    """One containment action. Every action is idempotent (``changed`` says whether anything
    moved), logged append-only, audited and — when tied to an incident — on its timeline."""
    org_id = tx.ctx.org_id
    assert org_id is not None
    if action not in ACTIONS:
        raise Invalid(f"Unsupported containment action: {action}", code="invalid_action")
    if incident_id is not None:
        await _incident(tx, incident_id)
    result: dict[str, Any] = {}
    changed = True
    if action in ("freeze", "unfreeze"):
        target = "frozen" if action == "freeze" else "active"
        current = await tx.fetch_val("SELECT status FROM organizations WHERE id = app.current_org()")
        changed = current != target
        if changed:
            await tx.execute("SELECT app.set_org_status(%(s)s, %(r)s)", {"s": target, "r": reason[:500]})
        result = {"frozen": action == "freeze"}
    elif action == "revoke_sessions":
        keep = p.session_id if p is not None and not include_current_session else None
        count = 0
        if keep is None:
            count = await identity_service.revoke_org_sessions(c, org_id, reason="incident_containment")
        else:  # the responder just proved who they are with a fresh code; they stay signed in
            for session in await identity_service.list_org_sessions(c, org_id):
                if session["id"] != keep and await identity_service.revoke_session_by_id(
                        c, session["id"], org_id=org_id, reason="incident_containment"):
                    count += 1
        changed = count > 0
        result = {"revoked_sessions": count, "kept_current_session": keep is not None}
    elif action == "revoke_user_sessions":
        if target_user_id is None:
            raise Invalid("target_user_id is required.", code="missing_user_id")
        member = await tx.fetch_val(
            "SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s", {"u": target_user_id})
        if not member:
            raise NotFound("That person is not a member of this workspace.")
        count = await identity_service.revoke_sessions(
            c, target_user_id, reason="incident_containment", org_id=org_id)
        changed = count > 0
        result = {"revoked_sessions": count, "user_id": str(target_user_id)}
    elif action == "revoke_api_keys":
        count = await identity_service.revoke_org_api_keys(c, org_id)
        changed = count > 0
        result = {"revoked_api_keys": count}
    elif action == "quarantine_connectors":
        changed = await _connectors_quarantined(tx) is None
        ids: list[str] = []
        if changed:
            if await common.has_columns(tx, "connectors", ("id", "status")):
                ids = [str(r["id"]) for r in await tx.fetch_all(
                    "UPDATE connectors SET status = 'quarantined' WHERE org_id = app.current_org() "
                    "AND status = 'active' RETURNING id")]
            await tx.emit("trust.connectors_quarantined",
                          {"reason": reason[:500], "incident_id": str(incident_id) if incident_id else None,
                           "connector_ids": ids})
        result = {"quarantined": True, "connector_ids": ids}
    elif action == "release_connectors":
        held = await _connectors_quarantined(tx)
        changed = held is not None
        ids = list((held or {}).get("result", {}).get("connector_ids") or [])
        if changed:
            if ids and await common.has_columns(tx, "connectors", ("id", "status")):
                await tx.execute(
                    "UPDATE connectors SET status = 'active' WHERE org_id = app.current_org() "
                    "AND status = 'quarantined' AND id = ANY (%(i)s::uuid[])", {"i": ids})
            await tx.emit("trust.connectors_released", {"reason": reason[:500], "connector_ids": ids})
        result = {"quarantined": False, "connector_ids": ids}
    elif action == "snapshot":
        existing = None
        if incident_id is not None:
            existing = await tx.fetch_one(
                "SELECT id, provider, status, reference, label FROM forensic_snapshots WHERE org_id = app.current_org() "
                "AND incident_id = %(i)s AND status = 'created' ORDER BY requested_at LIMIT 1", {"i": incident_id})
        changed = existing is None
        if existing is None:
            provider = snapshots.get_provider()
            label = f"forensic-{org_id.hex[:12]}-{datetime.now(UTC):%Y%m%d%H%M%S}"
            outcome = await provider.create(label=label)
            existing = await tx.fetch_one(
                "INSERT INTO forensic_snapshots (org_id, incident_id, provider, status, reference, label, reason, detail, "
                " requested_by) VALUES (app.current_org(), %(i)s, %(p)s, %(s)s, %(r)s, %(l)s, %(why)s, %(d)s, %(u)s) "
                "RETURNING id, provider, status, reference, label",
                {"i": incident_id, "p": provider.name, "s": outcome.status, "r": outcome.reference, "l": label,
                 "why": reason[:1000], "d": J(outcome.detail), "u": p.user_id if p else None})
            assert existing is not None
            changed = outcome.status == "created"
        result = {"snapshot": {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in existing.items()}}

    row = await tx.fetch_one(
        "INSERT INTO containment_actions (org_id, action, incident_id, automated, changed, reason, result, actor_user_id) "
        "VALUES (app.current_org(), %(a)s, %(inc)s, %(auto)s, %(chg)s, %(r)s, %(res)s, %(u)s) RETURNING *",
        {"a": action, "inc": incident_id, "auto": automated, "chg": changed, "r": reason[:1000], "res": J(result),
         "u": p.user_id if p else None})
    await tx.audit("trust.containment_executed", "containment", action,
                   {"changed": changed, "automated": automated, "reason": reason[:500],
                    "incident_id": str(incident_id) if incident_id else None, **result})
    if incident_id is not None:
        await add_timeline(
            tx, incident_id, "automated_action" if automated else "containment",
            f"{'Automated containment' if automated else 'Containment'}: {action.replace('_', ' ')}"
            + ("" if changed else " (already in effect)") + ".",
            actor=p.user_id if p else None, detail={"action": action, "changed": changed, "reason": reason, **result})
    assert row is not None
    return row


async def containment_state(tx: Tx) -> dict[str, Any]:
    org = await tx.fetch_one("SELECT status, frozen_reason FROM organizations WHERE id = app.current_org()")
    assert org is not None
    recent = await tx.fetch_all(
        "SELECT ca.id, ca.action, ca.incident_id, ca.automated, ca.changed, ca.reason, ca.result, ca.at, "
        " u.full_name AS actor_name FROM containment_actions ca LEFT JOIN users u ON u.id = ca.actor_user_id "
        "WHERE ca.org_id = app.current_org() ORDER BY ca.id DESC LIMIT 50")
    return {"frozen": org["status"] == "frozen", "frozen_reason": org["frozen_reason"],
            "connectors_quarantined": await _connectors_quarantined(tx) is not None,
            "snapshot_provider": snapshots.get_provider().name, "actions": ACTIONS, "recent": recent}


# ---------------------------------------------------------------------------------------
# Automated containment (reacts to `security.event_recorded`; must stay idempotent)
# ---------------------------------------------------------------------------------------


async def _recent(tx: Tx, kinds: tuple[str, ...], minutes: int, user_id: uuid.UUID | None) -> list[int]:
    rows = await tx.fetch_all(
        "SELECT id FROM security_events WHERE org_id = app.current_org() AND kind = ANY (%(k)s) "
        "AND at > now() - make_interval(mins => %(m)s) AND (%(u)s::uuid IS NULL OR user_id = %(u)s) ORDER BY id",
        {"k": list(kinds), "m": minutes, "u": user_id})
    return [int(r["id"]) for r in rows]


async def _open_automated(tx: Tx, event: Event, *, title: str, description: str, severity: str, trigger_kind: str,
                          dedupe_key: str, evidence: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Open (or find) the incident for a trigger and note the trigger on its timeline once."""
    incident = await create_incident(tx, None, title=title, description=description, severity=severity,
                                     source="automated", trigger_kind=trigger_kind, dedupe_key=dedupe_key)
    event_id = event.payload.get("security_event_id")
    seen = await tx.fetch_val(
        "SELECT 1 FROM incident_events WHERE org_id = app.current_org() AND incident_id = %(i)s AND kind = 'trigger' "
        "AND detail->>'security_event_id' = %(e)s", {"i": incident["id"], "e": str(event_id)})
    if not seen:
        await add_timeline(tx, incident["id"], "trigger", f"Triggered by security event #{event_id} ({trigger_kind}).",
                           detail={"security_event_id": str(event_id), "trigger_kind": trigger_kind, **evidence})
    return incident, not incident["already_open"]


async def handle_security_event(c: Container, tx: Tx, event: Event) -> None:
    kind = event.payload.get("kind")
    raw_user = event.payload.get("user_id")
    user_id = uuid.UUID(raw_user) if raw_user else None
    if kind == "chain_mismatch":
        incident, fresh = await _open_automated(
            tx, event, title="Hash-chain mismatch: the books or the audit trail were altered",
            description=("Automated verification found that the ledger or audit log no longer matches its hash "
                         "chain. The workspace was frozen (reads still work) pending investigation."),
            severity="SEV-1", trigger_kind="chain_mismatch", dedupe_key="auto:chain_mismatch", evidence={})
        if fresh:  # a repeat on a live incident does not undo a responder's deliberate unfreeze
            reason = f"Automated containment for INC-{incident['number']:04d}: hash-chain mismatch"
            await contain(c, tx, None, action="freeze", reason=reason, incident_id=incident["id"], automated=True)
            await contain(c, tx, None, action="snapshot", reason=reason, incident_id=incident["id"], automated=True)
            await common.notify_owners(
                tx, kind="security.alert", severity="critical", link=f"/trust?incident={incident['id']}",
                title=f"INC-{incident['number']:04d}: workspace frozen after a hash-chain mismatch",
                body="A SEV-1 incident was opened automatically. Reporting clocks are running from now.")
    elif kind == "rls_violation" and user_id is not None:
        ids = await _recent(tx, ("rls_violation",), RLS_BURST_WINDOW_MINUTES, user_id)
        if len(ids) >= RLS_BURST_COUNT:
            incident, fresh = await _open_automated(
                tx, event, title="Repeated attempts to cross the workspace boundary",
                description=(f"{len(ids)} blocked tenant-boundary violations by one account within "
                             f"{RLS_BURST_WINDOW_MINUTES} minutes. That account was signed out everywhere."),
                severity="SEV-2", trigger_kind="rls_violation_burst", dedupe_key=f"auto:rls:{user_id}",
                evidence={"user_id": str(user_id), "events": ids, "window_minutes": RLS_BURST_WINDOW_MINUTES})
            await contain(c, tx, None, action="revoke_user_sessions", incident_id=incident["id"], automated=True,
                          target_user_id=user_id,
                          reason=f"Automated containment for INC-{incident['number']:04d}: tenant-boundary violations")
            if fresh:
                await _alert(tx, incident)
    elif kind == "mass_export":
        ids = await _recent(tx, ("mass_export",), MASS_EXPORT_WINDOW_MINUTES, user_id)
        if len(ids) >= MASS_EXPORT_COUNT:
            incident, fresh = await _open_automated(
                tx, event, title="Repeated large exports",
                description=(f"{len(ids)} unusually large exports within {MASS_EXPORT_WINDOW_MINUTES} minutes. "
                             "Confirm with the person that these were intended."),
                severity="SEV-2", trigger_kind="mass_export_burst", dedupe_key=f"auto:mass_export:{user_id or 'any'}",
                evidence={"user_id": str(user_id) if user_id else None, "events": ids})
            if fresh:
                await _alert(tx, incident)
    elif kind in BANK_CHANGE_KINDS:
        ids = await _recent(tx, BANK_CHANGE_KINDS, BANK_CHANGE_WINDOW_MINUTES, None)
        if len(ids) >= BANK_CHANGE_COUNT:
            incident, fresh = await _open_automated(
                tx, event, title="Repeated vendor bank-detail change attempts",
                description=(f"{len(ids)} attempts to change vendor bank details within "
                             f"{BANK_CHANGE_WINDOW_MINUTES // 60} hours — the classic payment-diversion pattern. "
                             "Verify each request with the vendor on a known phone number."),
                severity="SEV-2", trigger_kind="bank_change_burst", dedupe_key="auto:bank_change", evidence={"events": ids})
            if fresh:
                await _alert(tx, incident)


async def _alert(tx: Tx, incident: dict[str, Any]) -> None:
    await common.notify(tx, kind="security.alert", severity="critical", audience_permission="trust.manage",
                        title=f"INC-{incident['number']:04d} opened automatically: {incident['title']}"[:200],
                        link=f"/trust?incident={incident['id']}")
