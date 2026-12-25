"""SQL-first migration runner.

    python -m koshai.db.migrate            # apply pending migrations
    python -m koshai.db.migrate --status   # show what is applied / pending

Migrations are plain, reviewable ``NNNN_name.sql`` files. Each runs in its own
transaction as role ``koshai_owner`` and is recorded with a SHA-256 checksum; an
already-applied file whose contents changed aborts the run (history is immutable
here too).

Bootstrap (run with the admin connection, idempotent):
  * roles  koshai_owner (owns every object, NOBYPASSRLS)
           koshai_app   (tenant plane, NOBYPASSRLS, may assume koshai_auditor)
           koshai_auth  (identity plane)
           koshai_auditor (NOLOGIN, read-only)
  * extensions: vector (required), pgcrypto (enabled when the platform ships it)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import psycopg
from psycopg import sql

MIGRATIONS_DIR = Path(__file__).parent / "migrations"
_NAME = re.compile(r"^(\d{4})_[a-z0-9_]+\.sql$")

ROLES: dict[str, str] = {
    "koshai_owner": "NOLOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE",
    "koshai_app": "LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT",
    "koshai_auth": "LOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT",
    "koshai_auditor": "NOLOGIN NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE",
}


def _ranges() -> list[tuple[int, int]] | None:
    """KOSHAI_MIGRATION_RANGES="1-99,130-149" restricts which files run. A development aid for
    working on one module while another module's migration is half-written; never set in prod."""
    spec = os.environ.get("KOSHAI_MIGRATION_RANGES", "").strip()
    if not spec:
        return None
    out: list[tuple[int, int]] = []
    for part in spec.split(","):
        lo, _, hi = part.strip().partition("-")
        out.append((int(lo), int(hi or lo)))
    return out


def discover() -> list[tuple[str, Path]]:
    files = sorted(p for p in MIGRATIONS_DIR.glob("*.sql"))
    ranges = _ranges()
    out: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for path in files:
        match = _NAME.match(path.name)
        if not match:
            raise SystemExit(f"bad migration filename: {path.name}")
        if ranges is not None and not any(lo <= int(match.group(1)) <= hi for lo, hi in ranges):
            continue
        if match.group(1) in seen:
            raise SystemExit(f"duplicate migration number: {path.name}")
        seen.add(match.group(1))
        out.append((path.name, path))
    return out


def bootstrap(conn: psycopg.Connection, passwords: dict[str, str | None]) -> None:
    """Create roles, extensions and the migration ledger. Safe to re-run."""
    dbname = conn.info.dbname
    for role, attrs in ROLES.items():
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        if not exists:
            conn.execute(sql.SQL("CREATE ROLE {} " + attrs).format(sql.Identifier(role)))
    for role in ("koshai_app", "koshai_auth"):
        password = passwords.get(role)
        if password:
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
            )
    # The app may *drop* to the read-only auditor role; it can never climb to the owner.
    conn.execute("GRANT koshai_auditor TO koshai_app")
    # Let the admin connection act as the owner for DDL. CURRENT_USER and not the login name: a pooler's
    # login name ("postgres.project" on Supabase) is not a role.
    conn.execute("GRANT koshai_owner TO CURRENT_USER")
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO koshai_app, koshai_auth").format(sql.Identifier(dbname)))
    conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO koshai_owner").format(sql.Identifier(dbname)))
    conn.execute("GRANT ALL ON SCHEMA public TO koshai_owner")
    conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")

    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    available = conn.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'pgcrypto'").fetchone()
    if available:
        conn.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    # Created as the owner: Supabase hands its public API roles full rights on tables the admin creates.
    with conn.transaction():
        conn.execute("SET LOCAL ROLE koshai_owner")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS public.schema_migrations ("
            " name text PRIMARY KEY, checksum text NOT NULL, applied_at timestamptz NOT NULL DEFAULT now())"
        )
    conn.execute("ALTER TABLE public.schema_migrations OWNER TO koshai_owner")


def apply(conn: psycopg.Connection, *, verbose: bool = True) -> list[str]:
    applied = {
        r[0]: r[1] for r in conn.execute("SELECT name, checksum FROM public.schema_migrations").fetchall()
    }
    ran: list[str] = []
    for name, path in discover():
        body = path.read_text(encoding="utf-8")
        checksum = hashlib.sha256(body.encode()).hexdigest()
        if name in applied:
            if applied[name] != checksum:
                raise SystemExit(
                    f"migration {name} was modified after being applied "
                    "(write a new migration instead of editing history)"
                )
            continue
        with conn.transaction():
            conn.execute("SET LOCAL ROLE koshai_owner")
            conn.execute(body)  # type: ignore[arg-type]  # no params => simple protocol, multi-statement
            conn.execute(
                "INSERT INTO public.schema_migrations (name, checksum) VALUES (%s, %s)", (name, checksum)
            )
        ran.append(name)
        if verbose:
            print(f"  applied {name}")
    return ran


def sync_roles(conn: psycopg.Connection) -> int:
    """Bring every tenant's system roles in line with the permission catalogue in code."""
    from koshai.core.permissions import system_roles_payload

    with conn.transaction():
        conn.execute("SET LOCAL ROLE koshai_owner")
        row = conn.execute("SELECT app.sync_system_roles(%s::jsonb)", (json.dumps(system_roles_payload()),)).fetchone()
    return int(row[0]) if row else 0


def migrate(
    admin_url: str, *, app_password: str | None = None, auth_password: str | None = None, verbose: bool = True
) -> list[str]:
    with psycopg.connect(admin_url, autocommit=True) as conn:
        # One migrator at a time, cluster-wide.
        conn.execute("SELECT pg_advisory_lock(hashtext('koshai.migrate'))")
        bootstrap(conn, {"koshai_app": app_password, "koshai_auth": auth_password})
        ran = apply(conn, verbose=verbose)
        sync_roles(conn)
        from koshai.core.statutory import load_seeds

        with conn.transaction():
            conn.execute("SET LOCAL ROLE koshai_owner")
            load_seeds(conn)
        return ran


def main() -> None:
    parser = argparse.ArgumentParser(description="KoshAI database migrations")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args()
    admin_url = os.environ.get("KOSHAI_OWNER_DATABASE_URL") or os.environ.get("DATABASE_URL")
    if not admin_url:
        sys.exit("KOSHAI_OWNER_DATABASE_URL (or DATABASE_URL) is not set")
    from koshai.config import derive_role_password, normalize_pg_url

    admin_url = normalize_pg_url(admin_url)
    if args.status:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            try:
                applied = {r[0] for r in conn.execute("SELECT name FROM public.schema_migrations").fetchall()}
            except psycopg.errors.UndefinedTable:
                applied = set()
        for name, _ in discover():
            print(("applied  " if name in applied else "PENDING  ") + name)
        return
    pepper = os.environ.get("KOSHAI_PEPPER") or ""
    if not pepper and os.environ.get("KOSHAI_MASTER_SECRET"):
        import hashlib
        import hmac

        ms = os.environ["KOSHAI_MASTER_SECRET"]
        pepper = hmac.new(ms.encode("utf-8"), b"koshai:pepper:v1", hashlib.sha256).hexdigest()
    app_pw = os.environ.get("KOSHAI_APP_DB_PASSWORD") or (derive_role_password(pepper, "koshai_app") if pepper else None)
    auth_pw = os.environ.get("KOSHAI_AUTH_DB_PASSWORD") or (derive_role_password(pepper, "koshai_auth") if pepper else None)
    ran = migrate(admin_url, app_password=app_pw, auth_password=auth_pw)
    print(f"{len(ran)} migration(s) applied" if ran else "database is up to date")


if __name__ == "__main__":
    main()
