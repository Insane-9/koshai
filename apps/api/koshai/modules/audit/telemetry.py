"""Trust-console telemetry: who has access, who read what, and sign-in anomalies.

Country of a sign-in comes ONLY from the edge: the ``CF-IPCountry`` header that the CDN /
reverse proxy sets (and overwrites) on every request. It is honoured only when the deployment
says it sits behind a trusted proxy (``trusted_proxy_hops > 0``); otherwise a client could
forge it, so nothing is recorded and the impossible-travel detector reports itself as skipped
rather than guess a location from an IP address.
"""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import Any

from fastapi import Request

from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal, optional_principal, told_by_website
from koshai.modules.audit import common
from koshai.modules.identity import service as identity

EDGE_COUNTRY_HEADER = "CF-IPCountry"  # ISO 3166-1 alpha-2; "XX" = unknown, "T1" = Tor (both ignored)
IMPOSSIBLE_TRAVEL_WINDOW_MINUTES = 120  # two countries for one person inside this window is not travel
FAILURE_BURST_COUNT = 5  # failed sign-in attempts for one person ...
FAILURE_BURST_WINDOW_MINUTES = 10  # ... within this window
LOGIN_HISTORY_EVENTS = 500
_COUNTRY = re.compile(r"^[A-Z]{2}$")
_FAILURES = frozenset({"login.password_failed", "mfa.failed", "mfa.enroll_failed"})

# Audit actions that mean "someone read, revealed or took data out".
DATA_ACCESS_PATTERNS = ("%export%", "%\\_viewed", "%reveal%", "%download%", "%.pii\\_%", "audit.sample\\_drawn")

_last_seen: dict[uuid.UUID, str] = {}  # session -> last country recorded (bounded, per process)


def edge_country(c: Container, request: Request) -> str | None:
    if c.settings.trusted_proxy_hops <= 0:
        return None
    header = "x-kosh-visitor-country" if told_by_website(request) else EDGE_COUNTRY_HEADER
    value = (request.headers.get(header) or "").strip().upper()
    return value if _COUNTRY.match(value) and value != "XX" else None


async def observe(request: Request) -> None:
    """Router dependency: remember the edge-asserted country of this session. Never fails a request."""
    try:
        c: Container = request.app.state.container
        country = edge_country(c, request)
        if country is None:
            return
        p = await optional_principal(request)
        if p is None or p.org_id is None or p.session_id is None or _last_seen.get(p.session_id) == country:
            return
        async with c.db.tenant(p.org_id, p.user_id, actor_kind="system", request_ip=p.ip) as tx:
            await record_observation(tx, p, country)
        if len(_last_seen) > 10_000:
            _last_seen.clear()
        _last_seen[p.session_id] = country
    except Exception:  # noqa: S110 - telemetry must never break the request it rides on
        pass


async def record_observation(tx: Tx, p: Principal, country: str) -> dict[str, Any]:
    previous = await tx.fetch_one(
        "SELECT country, observed_at, session_id FROM sign_in_observations WHERE org_id = app.current_org() "
        "AND user_id = %(u)s ORDER BY id DESC LIMIT 1", {"u": p.user_id})
    if previous and previous["country"] == country and previous["session_id"] == p.session_id:
        return {"recorded": False, "impossible_travel": False}
    await tx.execute(
        "INSERT INTO sign_in_observations (org_id, user_id, session_id, country, ip) "
        "VALUES (app.current_org(), %(u)s, %(s)s, %(c)s, nullif(%(ip)s, '')::inet)",
        {"u": p.user_id, "s": p.session_id, "c": country, "ip": p.ip or ""})
    recent = await tx.fetch_one(
        "SELECT country, observed_at FROM sign_in_observations WHERE org_id = app.current_org() AND user_id = %(u)s "
        "AND country <> %(c)s AND observed_at > now() - make_interval(mins => %(m)s) ORDER BY id DESC LIMIT 1",
        {"u": p.user_id, "c": country, "m": IMPOSSIBLE_TRAVEL_WINDOW_MINUTES})
    if recent is None:
        return {"recorded": True, "impossible_travel": False}
    await tx.execute(
        "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
        "VALUES (app.current_org(), 'impossible_travel', 'high', %(u)s, nullif(%(ip)s, '')::inet, %(d)s)",
        {"u": p.user_id, "ip": p.ip or "",
         "d": J({"from_country": recent["country"], "to_country": country,
                 "minutes_apart": IMPOSSIBLE_TRAVEL_WINDOW_MINUTES, "previous_at": recent["observed_at"].isoformat()})})
    return {"recorded": True, "impossible_travel": True}


async def sign_in_anomalies(c: Container, tx: Tx, org_id: uuid.UUID) -> dict[str, Any]:
    history = await identity.org_login_history(c, org_id, limit=LOGIN_HISTORY_EVENTS)
    new_devices = [{"type": "new_device", "severity": "low", "at": e["at"], "email": e["email"], "name": e["full_name"],
                    "ip": e["ip"], "user_agent": e["user_agent"]}
                   for e in history if e["event"] == "login.success" and (e["detail"] or {}).get("new_device")]
    bursts: list[dict[str, Any]] = []
    by_person: dict[str, list[dict[str, Any]]] = {}
    for e in history:
        if not e["success"] and e["event"] in _FAILURES:
            by_person.setdefault(e["email"], []).append(e)
    window = timedelta(minutes=FAILURE_BURST_WINDOW_MINUTES)
    for email, failures in by_person.items():
        failures.sort(key=lambda e: e["at"])
        i = 0
        while i < len(failures):
            j = i
            while j < len(failures) and failures[j]["at"] - failures[i]["at"] <= window:
                j += 1
            if j - i >= FAILURE_BURST_COUNT:
                bursts.append({"type": "failure_burst", "severity": "medium", "at": failures[j - 1]["at"],
                               "email": email, "name": failures[i]["full_name"], "failures": j - i,
                               "first_at": failures[i]["at"], "ips": sorted({f["ip"] for f in failures[i:j] if f["ip"]})})
                i = j
            else:
                i += 1
    observations = await tx.fetch_all(
        "SELECT o.user_id, u.email, u.full_name, o.country, host(o.ip) AS ip, o.observed_at "
        "FROM sign_in_observations o JOIN users u ON u.id = o.user_id WHERE o.org_id = app.current_org() "
        "AND o.observed_at > now() - interval '30 days' ORDER BY o.user_id, o.id")
    # identity may also stamp the edge country on login events; use it when present.
    for e in history:
        country = str((e["detail"] or {}).get("country") or "").upper()
        if e["event"] == "login.success" and _COUNTRY.match(country) and country != "XX":
            observations.append({"user_id": e["email"], "email": e["email"], "full_name": e["full_name"],
                                 "country": country, "ip": e["ip"], "observed_at": e["at"]})
    travel: list[dict[str, Any]] = []
    limit = timedelta(minutes=IMPOSSIBLE_TRAVEL_WINDOW_MINUTES)
    people: dict[str, list[dict[str, Any]]] = {}
    for o in observations:
        people.setdefault(o["email"], []).append(o)
    for email, seen in people.items():
        seen.sort(key=lambda o: o["observed_at"])
        for a, b in zip(seen, seen[1:], strict=False):
            if a["country"] != b["country"] and b["observed_at"] - a["observed_at"] <= limit:
                travel.append({"type": "impossible_travel", "severity": "high", "at": b["observed_at"], "email": email,
                               "name": b["full_name"], "from_country": a["country"], "to_country": b["country"],
                               "minutes_apart": int((b["observed_at"] - a["observed_at"]).total_seconds() // 60),
                               "ip": b["ip"]})
    travel_state: dict[str, Any] = {"status": "ok", "items": len(travel)}
    if not observations:
        travel_state = {"status": "skipped", "items": 0,
                        "reason": f"no trusted edge country header ({EDGE_COUNTRY_HEADER}) has been observed"}
    items = sorted(new_devices + bursts + travel, key=lambda x: x["at"], reverse=True)
    return {"items": items, "total": len(items), "events_examined": len(history),
            "detectors": {"new_device": {"status": "ok", "items": len(new_devices)},
                          "failure_burst": {"status": "ok", "items": len(bursts), "count": FAILURE_BURST_COUNT,
                                            "window_minutes": FAILURE_BURST_WINDOW_MINUTES},
                          "impossible_travel": {**travel_state, "window_minutes": IMPOSSIBLE_TRAVEL_WINDOW_MINUTES}}}


async def access_overview(c: Container, tx: Tx, org_id: uuid.UUID) -> dict[str, Any]:
    sessions = await identity.list_org_sessions(c, org_id)
    keys = await identity.list_api_keys(c, org_id)
    integrations: list[dict[str, Any]] | None = None
    if await common.has_columns(tx, "connectors", ("id", "provider", "display_name", "status", "config", "last_sync_at")):
        rows = await tx.fetch_all(
            "SELECT id, provider, display_name, status, config->'scopes' AS scopes, last_sync_at, created_at "
            "FROM connectors WHERE org_id = app.current_org() ORDER BY created_at")
        integrations = [{**r, "scopes": r["scopes"] if isinstance(r["scopes"], list) else []} for r in rows]
    members = await tx.fetch_all(
        "SELECT m.user_id, u.full_name, u.email, r.key AS role_key, m.status, m.expires_at FROM memberships m "
        "JOIN users u ON u.id = m.user_id JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' ORDER BY u.full_name")
    return {"sessions": sessions, "api_keys": keys, "integrations": integrations or [],
            "integrations_available": integrations is not None, "members": members,
            "counts": {"sessions": len(sessions), "active_api_keys": sum(1 for k in keys if k["revoked_at"] is None),
                       "integrations": len(integrations or []), "members": len(members),
                       "time_boxed_members": sum(1 for m in members if m["expires_at"] is not None)}}


async def data_access_log(tx: Tx, *, actor_user_id: uuid.UUID | None = None, limit: int = 50,
                          offset: int = 0) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT a.seq, a.at, a.actor_user_id, u.full_name AS actor_name, a.actor_kind, a.action, a.subject_type, "
        " a.subject_id, a.detail, host(a.ip) AS ip, count(*) OVER () AS total "
        "FROM audit_log a LEFT JOIN users u ON u.id = a.actor_user_id WHERE a.org_id = app.current_org() "
        "AND a.action LIKE ANY (%(p)s) AND (%(u)s::uuid IS NULL OR a.actor_user_id = %(u)s) "
        "ORDER BY a.seq DESC LIMIT %(l)s OFFSET %(o)s",
        {**common.page(limit, offset), "p": list(DATA_ACCESS_PATTERNS), "u": actor_user_id})
    items, total = common.split_total(rows)
    return {"items": items, "total": total}


async def overview(c: Container, tx: Tx, org_id: uuid.UUID) -> dict[str, Any]:
    org = await tx.fetch_one("SELECT name, status, frozen_reason FROM organizations WHERE id = app.current_org()")
    events = await tx.fetch_all(
        "SELECT se.severity, count(*) AS n FROM security_events se LEFT JOIN security_event_resolutions r "
        "ON r.org_id = se.org_id AND r.event_id = se.id WHERE se.org_id = app.current_org() AND r.event_id IS NULL "
        "AND se.resolved_at IS NULL GROUP BY 1")
    incidents = await tx.fetch_all(
        "SELECT severity, count(*) AS n FROM incidents WHERE org_id = app.current_org() AND status <> 'closed' GROUP BY 1")
    assert org is not None
    return {"workspace": org, "open_events_by_severity": {r["severity"]: int(r["n"]) for r in events},
            "open_incidents_by_severity": {r["severity"]: int(r["n"]) for r in incidents},
            "sessions": len(await identity.list_org_sessions(c, org_id)),
            "active_api_keys": sum(1 for k in await identity.list_api_keys(c, org_id) if k["revoked_at"] is None)}
