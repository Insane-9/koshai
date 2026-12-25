"""Continuous auditing: detector runs, finding lifecycle, suppression rules, detector settings
and the audit-log explorer.

A run executes every enabled detector inside its own savepoint (one broken detector never
hides the others), then reconciles what it found with what is already on file:

* a finding is keyed by (detector, dedupe_key) — re-runs update it instead of repeating it;
* an active suppression rule (detector + optional party / account / person, always expiring)
  silences matching findings;
* ``condition`` findings clear themselves when the state goes away and re-open when it
  returns; decisions on ``event`` findings stick;
* a hash-chain mismatch additionally raises a ``chain_mismatch`` security event (which the
  trust reactions turn into a SEV-1 incident and a freeze) and notifies the owners.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

from koshai.core import jsonio
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.modules.audit import chainverify, common, detectors
from koshai.modules.ledger import chain as ledger_chain

CHAIN_DETECTORS = frozenset({"ledger_chain", "audit_chain"})
CHAIN_REALERT_HOURS = 24  # a mismatch that persists is re-raised at most once a day
MAX_SUPPRESSION_DAYS = 366
MAX_EXPORT_ROWS = 50_000  # one CSV; narrow the date range for more
SUPPRESSION_SCOPES = ("detector", "party", "account", "user")

# ---------------------------------------------------------------------------------------
# Detector settings
# ---------------------------------------------------------------------------------------


def validate_params(detector: str, params: dict[str, Any]) -> dict[str, Any]:
    """Overrides may only name parameters the detector declares, with the declared type."""
    defaults = detectors.DETECTORS[detector].defaults
    out: dict[str, Any] = {}
    for key, value in params.items():
        if key not in defaults:
            raise Invalid(f"'{key}' is not a parameter of the {detector} detector.", code="unknown_parameter",
                          details={"allowed": sorted(defaults)})
        default = defaults[key]
        if isinstance(default, list):
            ok = isinstance(value, list) and len(value) <= 50 and all(
                isinstance(v, int) and not isinstance(v, bool) and 0 <= v <= 10**15 for v in value)
        elif isinstance(default, float):
            ok = isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value <= 10**9
        else:
            ok = isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= 10**15
        if not ok:
            raise Invalid(f"Parameter '{key}' has the wrong type or is out of range.", code="invalid_parameter")
        out[key] = value
    return out


async def _load_settings(tx: Tx) -> dict[str, dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT detector, enabled, params, updated_at FROM audit_detector_settings WHERE org_id = app.current_org()")
    return {r["detector"]: r for r in rows}


def _effective(det: detectors.Detector, override: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(det.defaults)
    for key, value in ((override or {}).get("params") or {}).items():
        if key in params:
            params[key] = value
    return params


async def list_detectors(tx: Tx) -> dict[str, Any]:
    overrides = await _load_settings(tx)
    items = []
    for det in detectors.DETECTORS.values():
        ov = overrides.get(det.key)
        items.append({"key": det.key, "title": det.title, "description": det.description, "kind": det.kind,
                      "enabled": bool(ov["enabled"]) if ov else True, "defaults": det.defaults,
                      "params": _effective(det, ov), "overridden": sorted((ov or {}).get("params") or {})})
    return {"items": items, "total": len(items)}


async def update_detector(tx: Tx, p: Principal, key: str, *, enabled: bool | None,
                          params: dict[str, Any] | None) -> dict[str, Any]:
    if key not in detectors.DETECTORS:
        raise NotFound("Unknown detector.")
    if key in CHAIN_DETECTORS and enabled is False:
        raise Invalid("Hash-chain verification cannot be switched off.", code="detector_required")
    clean = validate_params(key, params) if params is not None else None
    await tx.execute(
        "INSERT INTO audit_detector_settings (org_id, detector, enabled, params, updated_by) "
        "VALUES (app.current_org(), %(d)s, coalesce(%(e)s, true), coalesce(%(p)s, '{}'::jsonb), %(u)s) "
        "ON CONFLICT (org_id, detector) DO UPDATE SET enabled = coalesce(%(e)s, audit_detector_settings.enabled), "
        " params = coalesce(%(p)s, audit_detector_settings.params), updated_by = %(u)s, updated_at = now()",
        {"d": key, "e": enabled, "p": J(clean) if clean is not None else None, "u": p.user_id})
    await tx.audit("audit.detector_updated", "audit_detector", key, {"enabled": enabled, "params": clean})
    return next(i for i in (await list_detectors(tx))["items"] if i["key"] == key)


# ---------------------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------------------


async def _active_suppressions(tx: Tx) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT id, detector, party_id, account_id, subject_user_id FROM audit_suppressions "
        "WHERE org_id = app.current_org() AND revoked_at IS NULL AND expires_at > now()")


def _suppressed_by(rules: list[dict[str, Any]], detector: str, f: detectors.Finding) -> uuid.UUID | None:
    for rule in rules:
        if rule["detector"] == detector \
                and rule["party_id"] in (None, f.party_id) and rule["account_id"] in (None, f.account_id) \
                and rule["subject_user_id"] in (None, f.subject_user_id):
            return rule["id"]  # type: ignore[no-any-return]
    return None


async def _alert_chain_mismatch(tx: Tx, finding_id: uuid.UUID, f: detectors.Finding) -> None:
    await tx.execute(
        "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
        "VALUES (app.current_org(), 'chain_mismatch', 'critical', app.current_user_id(), %(d)s)",
        {"d": J({"source": "audit_run", "finding_id": str(finding_id), "chain": f.evidence.get("chain"),
                 "first_bad_seq": f.evidence.get("first_bad_seq")})})
    await common.notify_owners(
        tx, kind="security.alert", severity="critical", title=f.title, link=f"/audit?finding={finding_id}",
        body="Hash-chain verification failed. The workspace is being frozen pending investigation.")
    await tx.execute("UPDATE audit_findings SET alerted_at = now() WHERE org_id = app.current_org() AND id = %(i)s",
                     {"i": finding_id})


async def _store(tx: Tx, run_id: uuid.UUID, det: detectors.Detector, f: detectors.Finding) -> tuple[str, uuid.UUID]:
    """Insert or update one finding. Returns ('new' | 'updated' | 'reopened', id)."""
    values = {"d": det.key, "k": f.key[:300], "kind": det.kind, "sev": f.severity, "t": f.title[:300],
              "exp": f.explanation, "ev": J(f.evidence), "party": f.party_id, "acc": f.account_id,
              "su": f.subject_user_id, "ent": f.entity_id, "amt": f.amount_minor, "r": run_id}
    existing = await tx.fetch_one(
        "SELECT id, status, cleared_at, alerted_at FROM audit_findings "
        "WHERE org_id = app.current_org() AND detector = %(d)s AND dedupe_key = %(k)s FOR UPDATE", values)
    if existing is None:
        new_id = await tx.fetch_val(
            "INSERT INTO audit_findings (org_id, detector, dedupe_key, kind, severity, title, explanation, evidence, "
            " party_id, account_id, subject_user_id, entity_id, amount_minor, first_run_id, last_run_id) "
            "VALUES (app.current_org(), %(d)s, %(k)s, %(kind)s, %(sev)s, %(t)s, %(exp)s, %(ev)s, %(party)s, %(acc)s, "
            " %(su)s, %(ent)s, %(amt)s, %(r)s, %(r)s) RETURNING id", values)
        return "new", new_id
    # A state that went away and came back, or was "resolved" while still true, is open again.
    # A false-positive decision on a persisting state stands.
    reopen = det.kind == "condition" and (
        existing["status"] == "resolved" or (existing["cleared_at"] is not None and existing["status"] != "open"))
    await tx.execute(
        "UPDATE audit_findings SET severity = %(sev)s, title = %(t)s, explanation = %(exp)s, evidence = %(ev)s, "
        " party_id = %(party)s, account_id = %(acc)s, subject_user_id = %(su)s, amount_minor = %(amt)s, "
        " last_seen_at = now(), seen_count = seen_count + 1, last_run_id = %(r)s, cleared_at = NULL, "
        " status = CASE WHEN %(re)s THEN 'open' ELSE status END, "
        " resolved_at = CASE WHEN %(re)s THEN NULL ELSE resolved_at END, "
        " resolved_by = CASE WHEN %(re)s THEN NULL ELSE resolved_by END, "
        " resolution_note = CASE WHEN %(re)s THEN NULL ELSE resolution_note END "
        "WHERE org_id = app.current_org() AND id = %(id)s", {**values, "re": reopen, "id": existing["id"]})
    return ("reopened" if reopen else "updated"), existing["id"]


async def run_audit(c: Container, tx: Tx, *, trigger_kind: str = "manual", started_by: uuid.UUID | None = None,
                    as_of: date | None = None, detector_keys: list[str] | None = None) -> dict[str, Any]:
    as_of_date = as_of or common.today_ist()
    if as_of_date > common.today_ist():
        raise Invalid("An audit cannot be run as of a future date.")
    selected = list(dict.fromkeys(detector_keys)) if detector_keys else list(detectors.DETECTORS)
    for key in selected:
        if key not in detectors.DETECTORS:
            raise Invalid(f"Unknown detector: {key}", code="unknown_detector")
    await tx.lock("audit.run")
    overrides = await _load_settings(tx)
    rules = await _active_suppressions(tx)
    run_id = await tx.fetch_val(
        "INSERT INTO audit_runs (org_id, trigger_kind, as_of, started_by) "
        "VALUES (app.current_org(), %(tk)s, %(ao)s, %(u)s) RETURNING id",
        {"tk": trigger_kind, "ao": as_of_date, "u": started_by})

    per_detector: dict[str, Any] = {}
    counts = {"new": 0, "updated": 0, "reopened": 0, "cleared": 0, "suppressed": 0}
    had_error = False
    alerts: list[str] = []
    for key in selected:
        det = detectors.DETECTORS[key]
        ov = overrides.get(key)
        if ov and not ov["enabled"] and key not in CHAIN_DETECTORS:
            per_detector[key] = {"status": "disabled"}
            continue
        ctx = detectors.Ctx(c=c, tx=tx, as_of=as_of_date, params=_effective(det, ov))
        try:
            async with tx.conn.transaction():
                res = await det.run(ctx)
        except Exception as exc:
            had_error = True
            per_detector[key] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}
            continue
        capped = len(res.findings) > detectors.MAX_FINDINGS_PER_DETECTOR
        seen: list[str] = []
        local = {"new": 0, "updated": 0, "reopened": 0, "suppressed": 0}
        for f in res.findings[: detectors.MAX_FINDINGS_PER_DETECTOR]:
            seen.append(f.key[:300])
            if _suppressed_by(rules, key, f) is not None:
                local["suppressed"] += 1
                continue
            outcome, finding_id = await _store(tx, run_id, det, f)
            local[outcome] += 1
            if key in CHAIN_DETECTORS:
                stale = await tx.fetch_val(
                    "SELECT alerted_at IS NULL OR alerted_at < now() - make_interval(hours => %(h)s) "
                    "FROM audit_findings WHERE id = %(i)s", {"h": CHAIN_REALERT_HOURS, "i": finding_id})
                if outcome != "updated" or stale:
                    await _alert_chain_mismatch(tx, finding_id, f)
            elif outcome != "updated" and f.severity in ("high", "critical"):
                alerts.append(f.title)
        cleared = 0
        if det.kind == "condition" and not capped:
            cleared = await tx.execute(
                "UPDATE audit_findings SET cleared_at = now(), last_run_id = %(r)s, "
                " status = CASE WHEN status IN ('open', 'acknowledged') THEN 'resolved' ELSE status END, "
                " resolved_at = coalesce(resolved_at, now()), "
                " resolution_note = CASE WHEN status IN ('open', 'acknowledged') "
                "                        THEN 'No longer detected (cleared automatically).' ELSE resolution_note END "
                "WHERE org_id = app.current_org() AND detector = %(d)s AND kind = 'condition' AND cleared_at IS NULL "
                "AND NOT (dedupe_key = ANY (%(keys)s))", {"r": run_id, "d": key, "keys": seen})
        for name, value in local.items():
            counts[name] += value
        counts["cleared"] += cleared
        per_detector[key] = {"status": "skipped" if res.skipped else "ok", "reason": res.skipped,
                             "findings": len(res.findings), "capped": capped, "cleared": cleared, **local,
                             "stats": res.stats}

    final_status = "completed_with_errors" if had_error else "completed"
    run = await tx.fetch_one(
        "UPDATE audit_runs SET status = %(st)s, finished_at = now(), detectors = %(det)s, findings_new = %(fn)s, "
        " findings_updated = %(fu)s, findings_reopened = %(fr)s, findings_cleared = %(fc)s, suppressed = %(sup)s "
        "WHERE org_id = app.current_org() AND id = %(id)s RETURNING *",
        {"st": final_status, "det": J(_jsonable(per_detector)), "fn": counts["new"], "fu": counts["updated"],
         "fr": counts["reopened"], "fc": counts["cleared"], "sup": counts["suppressed"], "id": run_id})
    if alerts:
        await common.notify(tx, kind="audit.findings_alert", severity="warning", audience_permission="audit.read",
                            title=f"{len(alerts)} new high-severity audit finding(s)", body="; ".join(alerts[:3]),
                            link="/audit")
    await tx.audit("audit.run_completed", "audit_run", run_id,
                   {"status": final_status, "trigger": trigger_kind, "as_of": as_of_date.isoformat(), **counts})
    assert run is not None
    return run


def _jsonable(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_jsonable(v) for v in value]
    if isinstance(value, date | datetime | uuid.UUID):
        return str(value) if isinstance(value, uuid.UUID) else value.isoformat()
    return value


async def list_runs(tx: Tx, *, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT *, count(*) OVER () AS total FROM audit_runs WHERE org_id = app.current_org() "
        "ORDER BY started_at DESC LIMIT %(l)s OFFSET %(o)s", common.page(limit, offset))
    items, total = common.split_total(rows)
    return {"items": items, "total": total}


async def summary(tx: Tx) -> dict[str, Any]:
    by = await tx.fetch_all(
        "SELECT status, severity, count(*) AS n FROM audit_findings WHERE org_id = app.current_org() GROUP BY 1, 2")
    last = await tx.fetch_one(
        "SELECT id, status, trigger_kind, as_of, started_at, finished_at, findings_new, detectors FROM audit_runs "
        "WHERE org_id = app.current_org() ORDER BY started_at DESC LIMIT 1")
    chains = None
    if last:
        chains = {k: (last["detectors"].get(k) or {}).get("findings", 0) == 0 for k in CHAIN_DETECTORS
                  if k in last["detectors"]}
        last.pop("detectors")
    open_by: dict[str, int] = {}
    for row in by:
        if row["status"] in ("open", "acknowledged"):
            open_by[row["severity"]] = open_by.get(row["severity"], 0) + int(row["n"])
    return {"open_by_severity": open_by, "by_status": [dict(r) for r in by], "last_run": last, "chains_ok": chains}


# ---------------------------------------------------------------------------------------
# Findings and suppressions
# ---------------------------------------------------------------------------------------


async def list_findings(tx: Tx, *, status: str | None = None, severity: str | None = None,
                        detector: str | None = None, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT *, count(*) OVER () AS total FROM audit_findings WHERE org_id = app.current_org() "
        "AND (%(st)s::text IS NULL OR status = %(st)s) AND (%(sev)s::text IS NULL OR severity = %(sev)s) "
        "AND (%(det)s::text IS NULL OR detector = %(det)s) "
        "ORDER BY CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 "
        "ELSE 4 END, last_seen_at DESC, id LIMIT %(l)s OFFSET %(o)s",
        {**common.page(limit, offset), "st": status, "sev": severity, "det": detector})
    items, total = common.split_total(rows)
    return {"items": items, "total": total}


async def get_finding(tx: Tx, finding_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM audit_findings WHERE org_id = app.current_org() AND id = %(i)s",
                             {"i": finding_id})
    if row is None:
        raise NotFound("Audit finding not found.")
    row["history"] = (await subject_history(tx, "audit_finding", str(finding_id)))["items"]
    return row


_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "open": ("acknowledged", "resolved", "false_positive"),
    "acknowledged": ("resolved", "false_positive", "open"),
    "resolved": ("open",),
    "false_positive": ("open",),
}


async def create_suppression(tx: Tx, p: Principal, *, detector: str, reason: str, days: int,
                             party_id: uuid.UUID | None = None, account_id: uuid.UUID | None = None,
                             subject_user_id: uuid.UUID | None = None,
                             source_finding_id: uuid.UUID | None = None) -> dict[str, Any]:
    if detector not in detectors.DETECTORS:
        raise Invalid("Unknown detector.", code="unknown_detector")
    if detector in CHAIN_DETECTORS or detector == "statement_integrity":
        raise Invalid("Integrity checks cannot be suppressed.", code="not_suppressible")
    if not 1 <= days <= MAX_SUPPRESSION_DAYS:
        raise Invalid(f"A suppression lasts between 1 and {MAX_SUPPRESSION_DAYS} days.")
    row = await tx.fetch_one(
        "INSERT INTO audit_suppressions (org_id, detector, party_id, account_id, subject_user_id, reason, expires_at, "
        " source_finding_id, created_by) VALUES (app.current_org(), %(d)s, %(party)s, %(acc)s, %(su)s, %(r)s, %(x)s, "
        " %(f)s, %(u)s) RETURNING *",
        {"d": detector, "party": party_id, "acc": account_id, "su": subject_user_id, "r": reason,
         "x": datetime.now(UTC) + timedelta(days=days), "f": source_finding_id, "u": p.user_id})
    assert row is not None
    await tx.audit("audit.suppression_created", "audit_suppression", row["id"],
                   {"detector": detector, "party_id": str(party_id) if party_id else None,
                    "account_id": str(account_id) if account_id else None,
                    "subject_user_id": str(subject_user_id) if subject_user_id else None, "days": days,
                    "reason": reason, "finding_id": str(source_finding_id) if source_finding_id else None})
    return row


async def decide_finding(tx: Tx, p: Principal, finding_id: uuid.UUID, *, status: str, note: str | None = None,
                         suppress_days: int | None = None, suppress_scope: str | None = None) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT * FROM audit_findings WHERE org_id = app.current_org() AND id = %(id)s FOR UPDATE", {"id": finding_id})
    if row is None:
        raise NotFound("Audit finding not found.")
    note = (note or "").strip() or None
    if status == row["status"]:
        return row
    if status not in _TRANSITIONS[row["status"]]:
        raise Conflict(f"A finding that is {row['status']} cannot become {status}.", code="invalid_transition")
    if status == "false_positive" and (note is None or len(note) < 3):
        raise Invalid("Say why this is a false positive.", code="reason_required")
    if suppress_days and status != "false_positive":
        raise Invalid("Only a false-positive decision can create a suppression rule.")
    closing = status in ("resolved", "false_positive")
    updated = await tx.fetch_one(
        "UPDATE audit_findings SET status = %(st)s, "
        " resolution_note = CASE WHEN %(st)s = 'open' THEN NULL ELSE coalesce(%(note)s, resolution_note) END, "
        " acknowledged_by = CASE WHEN %(st)s = 'acknowledged' THEN %(u)s ELSE acknowledged_by END, "
        " acknowledged_at = CASE WHEN %(st)s = 'acknowledged' THEN now() ELSE acknowledged_at END, "
        " resolved_by = CASE WHEN %(c)s THEN %(u)s WHEN %(st)s = 'open' THEN NULL ELSE resolved_by END, "
        " resolved_at = CASE WHEN %(c)s THEN now() WHEN %(st)s = 'open' THEN NULL ELSE resolved_at END "
        "WHERE org_id = app.current_org() AND id = %(id)s RETURNING *",
        {"st": status, "note": note, "u": p.user_id, "c": closing, "id": finding_id})
    assert updated is not None
    await tx.audit("audit.finding_decided", "audit_finding", finding_id,
                   {"from": row["status"], "status": status, "note": note, "detector": row["detector"]})
    if status == "false_positive" and suppress_days:
        scope = suppress_scope or ("party" if row["party_id"] else "account" if row["account_id"]
                                   else "user" if row["subject_user_id"] else "detector")
        if scope not in SUPPRESSION_SCOPES:
            raise Invalid("Unknown suppression scope.", details={"allowed": SUPPRESSION_SCOPES})
        column = {"party": "party_id", "account": "account_id", "user": "subject_user_id"}.get(scope)
        if column and row[column] is None:
            raise Invalid(f"This finding has no {scope} to scope a suppression to.", code="scope_unavailable")
        assert note is not None
        updated["suppression"] = await create_suppression(
            tx, p, detector=row["detector"], reason=note, days=suppress_days, source_finding_id=finding_id,
            party_id=row["party_id"] if scope == "party" else None,
            account_id=row["account_id"] if scope == "account" else None,
            subject_user_id=row["subject_user_id"] if scope == "user" else None)
    return updated


async def list_suppressions(tx: Tx, *, active_only: bool = False) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT s.*, (s.revoked_at IS NULL AND s.expires_at > now()) AS active, u.full_name AS created_by_name "
        "FROM audit_suppressions s LEFT JOIN users u ON u.id = s.created_by WHERE s.org_id = app.current_org() "
        "AND (NOT %(a)s OR (s.revoked_at IS NULL AND s.expires_at > now())) ORDER BY s.created_at DESC",
        {"a": active_only})
    return {"items": rows, "total": len(rows)}


async def revoke_suppression(tx: Tx, p: Principal, suppression_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE audit_suppressions SET revoked_at = coalesce(revoked_at, now()), revoked_by = coalesce(revoked_by, %(u)s) "
        "WHERE org_id = app.current_org() AND id = %(i)s RETURNING *", {"u": p.user_id, "i": suppression_id})
    if row is None:
        raise NotFound("Suppression rule not found.")
    await tx.audit("audit.suppression_revoked", "audit_suppression", suppression_id, {"detector": row["detector"]})
    return row


# ---------------------------------------------------------------------------------------
# Chains
# ---------------------------------------------------------------------------------------


async def verify_chains(tx: Tx) -> dict[str, Any]:
    """Both chains, each checked twice: by the database function and independently in Python."""
    ledger_db = await tx.fetch_one("SELECT * FROM app.verify_ledger_chain()")
    audit_db = await tx.fetch_one("SELECT * FROM app.verify_audit_chain()")
    ledger_rep = await ledger_chain.verify(tx)
    audit_rep = await chainverify.verify(tx)
    assert ledger_db is not None and audit_db is not None
    return {
        "ok": ledger_rep.ok and audit_rep.ok and bool(ledger_db["ok"]) and bool(audit_db["ok"]),
        "ledger": {**ledger_rep.as_dict(), "database": ledger_db},
        "audit_log": {**audit_rep.as_dict(), "database": audit_db},
    }


# ---------------------------------------------------------------------------------------
# Benford (on demand, with the workspace's effective detector parameters)
# ---------------------------------------------------------------------------------------


async def benford_report(tx: Tx, *, population: str | None = None, date_from: date | None = None,
                         date_to: date | None = None) -> dict[str, Any]:
    if population is not None and population not in detectors.BENFORD_POPULATIONS:
        raise Invalid("Unknown population.", code="unknown_population",
                      details={"allowed": sorted(detectors.BENFORD_POPULATIONS)})
    det = detectors.DETECTORS["benford"]
    params = _effective(det, (await _load_settings(tx)).get("benford"))
    end = date_to or common.today_ist()
    start = date_from or end - timedelta(days=int(params["window_days"]))
    if end < start:
        raise Invalid("date_to must be on or after date_from.")
    keys = [population] if population else list(detectors.BENFORD_POPULATIONS)
    items = [await detectors.benford_analysis(tx, key, start, end, params) for key in keys]
    return {"date_from": start, "date_to": end, "items": items, "total": len(items)}


# ---------------------------------------------------------------------------------------
# Audit-log explorer
# ---------------------------------------------------------------------------------------

_LOG_WHERE = (
    "FROM audit_log a LEFT JOIN users u ON u.id = a.actor_user_id WHERE a.org_id = app.current_org() "
    "AND (%(actor)s::uuid IS NULL OR a.actor_user_id = %(actor)s) "
    "AND (%(action)s::text IS NULL OR a.action = %(action)s) "
    "AND (%(prefix)s::text IS NULL OR starts_with(a.action, %(prefix)s)) "
    "AND (%(st)s::text IS NULL OR a.subject_type = %(st)s) AND (%(sid)s::text IS NULL OR a.subject_id = %(sid)s) "
    "AND (%(f)s::timestamptz IS NULL OR a.at >= %(f)s) AND (%(t)s::timestamptz IS NULL OR a.at < %(t)s) "
)
_LOG_COLUMNS = (
    "a.id, a.seq, a.at, a.actor_user_id, u.full_name AS actor_name, a.actor_kind, a.action, a.subject_type, "
    "a.subject_id, a.detail, host(a.ip) AS ip, a.request_id, encode(a.hash, 'hex') AS hash"
)


def _log_filters(*, actor_user_id: uuid.UUID | None = None, action: str | None = None,
                 action_prefix: str | None = None, subject_type: str | None = None, subject_id: str | None = None,
                 date_from: date | None = None, date_to: date | None = None) -> dict[str, Any]:
    if date_from and date_to and date_to < date_from:
        raise Invalid("date_to must be on or after date_from.")
    return {"actor": actor_user_id, "action": action or None, "prefix": action_prefix or None,
            "st": subject_type or None, "sid": subject_id or None,
            "f": common.ist_day_start(date_from) if date_from else None,
            "t": common.ist_day_end(date_to) if date_to else None}


async def list_audit_log(tx: Tx, *, limit: int = 50, offset: int = 0, **filters: Any) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT {_LOG_COLUMNS}, count(*) OVER () AS total {_LOG_WHERE} ORDER BY a.seq DESC LIMIT %(l)s OFFSET %(o)s",
        {**_log_filters(**filters), **common.page(limit, offset)})
    items, total = common.split_total(rows)
    return {"items": items, "total": total}


async def subject_history(tx: Tx, subject_type: str, subject_id: str, *, limit: int = 200) -> dict[str, Any]:
    """Everything that ever happened to one record, oldest first."""
    rows = await tx.fetch_all(
        f"SELECT {_LOG_COLUMNS} {_LOG_WHERE} ORDER BY a.seq LIMIT %(l)s",
        {**_log_filters(subject_type=subject_type, subject_id=subject_id), "l": max(1, min(limit, 1000))})
    return {"subject_type": subject_type, "subject_id": subject_id, "items": rows, "total": len(rows)}


async def export_audit_log_csv(tx: Tx, **filters: Any) -> tuple[bytes, dict[str, Any]]:
    args = _log_filters(**filters)
    rows = await tx.fetch_all(
        f"SELECT {_LOG_COLUMNS} {_LOG_WHERE} ORDER BY a.seq LIMIT %(l)s", {**args, "l": MAX_EXPORT_ROWS + 1})
    truncated = len(rows) > MAX_EXPORT_ROWS
    rows = rows[:MAX_EXPORT_ROWS]
    threshold = await common.mass_export_threshold(tx)
    mass = len(rows) > threshold
    described = {k: (v.isoformat() if isinstance(v, datetime) else str(v)) for k, v in args.items() if v is not None}
    await tx.audit("audit.log_exported", "export", "audit_log",
                   {"rows": len(rows), "format": "csv", "filters": described, "mass_export": mass,
                    "truncated": truncated})
    if mass:
        await tx.fetch_val("SELECT app.audit_flag_mass_export('audit_log_csv', %(n)s, %(d)s)",
                           {"n": len(rows), "d": J({"threshold": threshold, "filters": described})})
    header = ["seq", "at", "actor_kind", "actor_user_id", "actor_name", "action", "subject_type", "subject_id",
              "detail", "ip", "request_id", "hash"]

    data = [[r["seq"], r["at"].isoformat(), r["actor_kind"], r["actor_user_id"], r["actor_name"], r["action"],
             r["subject_type"], r["subject_id"], jsonio.dumps(r["detail"]).decode(), r["ip"], r["request_id"],
             r["hash"]] for r in rows]
    return common.render_csv(header, data), {"rows": len(rows), "truncated": truncated, "mass_export": mass}
