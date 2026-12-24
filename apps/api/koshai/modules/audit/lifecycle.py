"""Data lifecycle: take everything out (workspace export) and leave (crypto-shred offboarding).

Export — a background job writes one ZIP: ``manifest.json`` plus one JSON-lines file per
tenant table, discovered from the catalogue so later modules are included automatically.
Ciphertext columns and credential digests are left out (they are useless outside KoshAI and
dangerous inside an archive); the archive itself is stored through ``core.storage``, i.e.
encrypted under the tenant key.

Offboarding — two steps, both by an owner with a fresh authenticator code and the workspace
name typed out: a request starts a cooling-off period; after it, confirmation destroys the
wrapped tenant key (``app.offboard_org``). From then on every encrypted field and stored file
of the tenant is undecryptable, the workspace is tombstoned, and all sessions and API keys
are revoked. The periods are fixed inside the database functions.
"""

from __future__ import annotations

import hashlib
import io
import uuid
import zipfile
from datetime import UTC, datetime
from typing import Any

import orjson
from psycopg import sql

from koshai.core import storage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.modules.audit import common
from koshai.modules.identity import service as identity

EXPORT_MAX_ROWS_PER_TABLE = 250_000
EXPORT_MAX_BYTES = 256 * 1024 * 1024
EXPORT_BATCH = 2_000
# Plumbing with no business meaning, or the export's own storage.
EXPORT_SKIP_TABLES = frozenset({"jobs", "events", "idempotency_keys", "job_schedule_marks", "notification_reads",
                                "stored_object_blobs", "sign_in_observations"})
_SECRET_SUFFIXES = ("_enc", "_bidx", "_hash", "_wrapped", "_secret", "ciphertext")
OFFBOARD_ACKNOWLEDGEMENT = "I understand this permanently destroys this workspace's data"


def _require_owner(p: Principal, what: str) -> None:
    if p.role_key != "owner" or p.api_key_id is not None or p.session_id is None:
        raise Forbidden(f"Only a workspace owner, signed in interactively, can {what}.", code="owner_required")


# ---------------------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------------------


async def request_export(tx: Tx, p: Principal) -> dict[str, Any]:
    _require_owner(p, "export the workspace")
    running = await tx.fetch_val(
        "SELECT id FROM data_exports WHERE org_id = app.current_org() AND status = 'queued' "
        "AND requested_at > now() - interval '1 hour'")
    if running:
        raise Conflict("An export is already being prepared.", code="export_in_progress")
    row = await tx.fetch_one(
        "INSERT INTO data_exports (org_id, requested_by) VALUES (app.current_org(), %(u)s) RETURNING *",
        {"u": p.user_id})
    assert row is not None
    await tx.enqueue("trust.data_export", {"export_id": str(row["id"])}, dedupe_key=str(row["id"]), max_attempts=3)
    await tx.audit("trust.data_export_requested", "data_export", row["id"], {})
    return row


async def _tables(tx: Tx) -> list[tuple[str, list[str]]]:
    rows = await tx.fetch_all(
        "SELECT c.relname AS name, array_agg(a.attname::text ORDER BY a.attnum) AS columns "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
        "WHERE n.nspname = 'public' AND c.relkind = 'r' AND has_table_privilege(c.oid, 'SELECT') "
        "AND EXISTS (SELECT 1 FROM pg_attribute o WHERE o.attrelid = c.oid AND o.attname = 'org_id' AND NOT o.attisdropped) "
        "GROUP BY c.relname ORDER BY c.relname")
    return [(r["name"], list(r["columns"])) for r in rows if r["name"] not in EXPORT_SKIP_TABLES]


async def build_archive(tx: Tx) -> tuple[bytes, dict[str, Any]]:
    org = await tx.fetch_one(
        "SELECT id, name, mode, status, base_currency, country, fy_start_month, industry, settings, created_at "
        "FROM organizations WHERE id = app.current_org()")
    assert org is not None
    manifest: dict[str, Any] = {"format": "koshai-workspace-export/1", "generated_at": datetime.now(UTC).isoformat(),
                                "workspace": {"id": str(org["id"]), "name": org["name"]}, "tables": {},
                                "notes": ["Amounts are integer paise (*_minor).",
                                          "Encrypted identifiers, credential digests and file contents are not included."]}
    buffer = io.BytesIO()
    # Stored, not deflated: the archive is encrypted at rest anyway and stays far from zip-bomb heuristics.
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("organization.json", orjson.dumps(org, option=orjson.OPT_INDENT_2, default=str))
        people = await tx.fetch_all(
            "SELECT m.user_id, u.full_name, u.email, r.key AS role_key, m.status, m.created_at, m.expires_at "
            "FROM memberships m JOIN users u ON u.id = m.user_id JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
            "WHERE m.org_id = app.current_org() ORDER BY m.created_at")
        archive.writestr("members.jsonl", b"".join(orjson.dumps(r, default=str) + b"\n" for r in people))
        for table, columns in await _tables(tx):
            dropped = [col for col in columns if col.endswith(_SECRET_SUFFIXES)]
            query = sql.SQL("SELECT to_jsonb(t) - %(drop)s::text[] AS row FROM {} t WHERE t.org_id = app.current_org() "
                            "LIMIT %(cap)s").format(sql.Identifier("public", table))
            count = 0
            lines = io.BytesIO()
            async with tx.conn.cursor(name=f"export_{table}") as cursor:
                await cursor.execute(query, {"drop": dropped, "cap": EXPORT_MAX_ROWS_PER_TABLE + 1})
                while batch := await cursor.fetchmany(EXPORT_BATCH):
                    for record in batch:
                        if count < EXPORT_MAX_ROWS_PER_TABLE:
                            lines.write(orjson.dumps(record["row"]) + b"\n")
                        count += 1
            truncated = count > EXPORT_MAX_ROWS_PER_TABLE
            manifest["tables"][table] = {"rows": min(count, EXPORT_MAX_ROWS_PER_TABLE), "truncated": truncated,
                                         "omitted_columns": dropped}
            if count:
                archive.writestr(f"tables/{table}.jsonl", lines.getvalue())
            if buffer.tell() > EXPORT_MAX_BYTES:
                raise Invalid("This workspace is too large for a single export archive.", code="export_too_large")
        archive.writestr("manifest.json", orjson.dumps(manifest, option=orjson.OPT_INDENT_2))
    return buffer.getvalue(), manifest


async def run_export(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    export = await tx.fetch_one(
        "SELECT * FROM data_exports WHERE org_id = app.current_org() AND id = %(i)s AND status = 'queued' FOR UPDATE",
        {"i": payload["export_id"]})
    if export is None:
        return
    try:
        async with tx.conn.transaction():
            data, manifest = await build_archive(tx)
            stored = await storage.put(
                c, tx, data, filename=f"koshai-export-{datetime.now(UTC):%Y%m%d-%H%M%S}.zip", purpose="workspace_export",
                uploaded_by=export["requested_by"], allowed=frozenset({"application/zip"}), max_bytes=EXPORT_MAX_BYTES)
    except Exception as exc:
        await tx.execute(
            "UPDATE data_exports SET status = 'failed', error = %(e)s, finished_at = now() WHERE id = %(i)s",
            {"e": f"{type(exc).__name__}: {exc}"[:500], "i": export["id"]})
        await tx.audit("trust.data_export_failed", "data_export", export["id"], {"error": type(exc).__name__})
        return
    await tx.execute(
        "UPDATE data_exports SET status = 'ready', object_id = %(o)s, manifest = %(m)s, size_bytes = %(s)s, "
        " sha256 = %(h)s, finished_at = now() WHERE id = %(i)s",
        {"o": stored["id"], "m": J(manifest), "s": len(data), "h": hashlib.sha256(data).hexdigest(), "i": export["id"]})
    await tx.audit("trust.data_export_ready", "data_export", export["id"],
                   {"size_bytes": len(data), "tables": len(manifest["tables"])})
    await common.notify(tx, kind="trust.data_export", user_id=export["requested_by"], severity="success",
                        title="Your workspace export is ready", link="/trust?tab=data",
                        body="Download it from the Trust console. You will be asked for an authenticator code.")


async def list_exports(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT e.id, e.status, e.size_bytes, e.sha256, e.error, e.requested_by, u.full_name AS requested_by_name, "
        " e.requested_at, e.finished_at, e.manifest->'tables' AS tables FROM data_exports e "
        "LEFT JOIN users u ON u.id = e.requested_by WHERE e.org_id = app.current_org() "
        "ORDER BY e.requested_at DESC LIMIT 50")
    return {"items": rows, "total": len(rows)}


async def download_export(c: Container, tx: Tx, p: Principal, export_id: uuid.UUID) -> tuple[bytes, dict[str, Any]]:
    _require_owner(p, "download a workspace export")
    export = await tx.fetch_one(
        "SELECT * FROM data_exports WHERE org_id = app.current_org() AND id = %(i)s", {"i": export_id})
    if export is None:
        raise NotFound("Export not found.")
    if export["status"] != "ready" or export["object_id"] is None:
        raise Conflict("This export is not ready.", code="export_not_ready")
    data, meta = await storage.get(c, tx, export["object_id"])
    await tx.audit("trust.data_export_downloaded", "data_export", export_id,
                   {"size_bytes": len(data), "sha256": export["sha256"]})
    await tx.execute(
        "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
        "VALUES (app.current_org(), 'workspace_export', 'medium', %(u)s, nullif(%(ip)s, '')::inet, %(d)s)",
        {"u": p.user_id, "ip": p.ip or "", "d": J({"export_id": str(export_id), "size_bytes": len(data)})})
    return data, meta


# ---------------------------------------------------------------------------------------
# Offboarding
# ---------------------------------------------------------------------------------------


async def offboarding_status(tx: Tx) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT r.*, u.full_name AS requested_by_name, (r.confirm_after <= now()) AS can_confirm "
        "FROM offboarding_requests r JOIN users u ON u.id = r.requested_by "
        "WHERE r.org_id = app.current_org() AND r.status = 'pending' AND r.expires_at > now()")
    return {"pending": row, "acknowledgement": OFFBOARD_ACKNOWLEDGEMENT}


async def _check_name(tx: Tx, p: Principal, workspace_name: str) -> None:
    name = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
    if workspace_name.strip() != name:
        raise Invalid("That is not this workspace's name. Type it exactly to continue.", code="workspace_name_mismatch")


async def request_offboarding(tx: Tx, p: Principal, workspace_name: str) -> dict[str, Any]:
    _require_owner(p, "offboard the workspace")
    await _check_name(tx, p, workspace_name)
    if (await offboarding_status(tx))["pending"]:
        raise Conflict("An offboarding request is already pending.", code="offboarding_pending")
    live = await tx.fetch_val(
        "SELECT count(*) FROM incidents WHERE org_id = app.current_org() AND status <> 'closed'")
    if live:
        raise Conflict("Close the open security incidents first: offboarding destroys the evidence.",
                       code="open_incidents")
    await tx.fetch_val("SELECT app.request_offboarding(%(n)s)", {"n": workspace_name})
    owners = await common.notify_owners(
        tx, kind="security.alert", severity="critical", link="/trust?tab=data",
        title="Workspace offboarding was requested",
        body=f"{p.full_name} asked to permanently delete this workspace. It can be confirmed after the "
             "cooling-off period, or cancelled by any owner or admin before then.")
    out = await offboarding_status(tx)
    out["owners_notified"] = len(owners)
    return out


async def cancel_offboarding(tx: Tx, p: Principal, request_id: uuid.UUID) -> dict[str, Any]:
    if not await tx.fetch_val("SELECT app.cancel_offboarding(%(r)s)", {"r": request_id}):
        raise NotFound("No pending offboarding request.")
    return await offboarding_status(tx)


async def confirm_offboarding(c: Container, tx: Tx, p: Principal, request_id: uuid.UUID, *, workspace_name: str,
                              acknowledgement: str) -> dict[str, Any]:
    _require_owner(p, "offboard the workspace")
    assert p.org_id is not None
    await _check_name(tx, p, workspace_name)
    if acknowledgement.strip() != OFFBOARD_ACKNOWLEDGEMENT:
        raise Invalid("Type the acknowledgement sentence exactly.", code="acknowledgement_required",
                      details={"expected": OFFBOARD_ACKNOWLEDGEMENT})
    pending = (await offboarding_status(tx))["pending"]
    if pending is None or pending["id"] != request_id:
        raise NotFound("No pending offboarding request.")
    if not pending["can_confirm"]:
        raise Conflict("The cooling-off period has not ended yet.", code="cooling_off",
                       details={"confirm_after": pending["confirm_after"]})
    await tx.execute("SELECT app.offboard_org(%(r)s, %(n)s)", {"r": request_id, "n": workspace_name})
    c.keyring.forget(p.org_id)  # drop the unwrapped key from this process at once
    sessions = await identity.revoke_org_sessions(c, p.org_id, reason="workspace_offboarded")
    keys = await identity.revoke_org_api_keys(c, p.org_id)
    return {"status": "offboarded", "key_destroyed": True, "sessions_revoked": sessions, "api_keys_revoked": keys}
