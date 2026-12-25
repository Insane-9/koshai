"""Database access.

Three pools, three privilege levels:

* ``tenant(...)``  — role ``koshai_app`` (NOBYPASSRLS). Every transaction pins the tenant
  with transaction-scoped settings, so a connection returned to the pool carries no
  identity. Auditor principals additionally ``SET LOCAL ROLE koshai_auditor``: the
  database itself, not the API, guarantees they cannot write.
* ``auth()``       — role ``koshai_auth``. Identity tables only.
* ``system()``     — role ``koshai_app`` with *no* tenant set. Sees zero tenant rows; used
  only to call narrow SECURITY DEFINER entry points (job / event claiming).

All SQL is parameterised (``%(name)s``). Identifiers are never built from input.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from koshai.config import Settings

Row = dict[str, Any]
Params = Mapping[str, Any] | Sequence[Any] | None


def J(value: Any) -> Jsonb:
    """Wrap a Python object for a jsonb parameter."""
    return Jsonb(value)


@dataclass(slots=True)
class TxContext:
    org_id: uuid.UUID | None = None
    user_id: uuid.UUID | None = None
    actor_kind: str = "system"
    db_role: Literal["app", "auditor"] = "app"
    request_id: str | None = None
    request_ip: str | None = None
    session_id: uuid.UUID | None = None


class Tx:
    """A thin, explicit wrapper around one open transaction."""

    __slots__ = ("conn", "ctx")

    def __init__(self, conn: psycopg.AsyncConnection[Row], ctx: TxContext) -> None:
        self.conn = conn
        self.ctx = ctx

    async def execute(self, sql: str, params: Params = None) -> int:
        cur = await self.conn.execute(sql, params)  # type: ignore[arg-type]
        return cur.rowcount

    async def fetch_all(self, sql: str, params: Params = None) -> list[Row]:
        cur = await self.conn.execute(sql, params)  # type: ignore[arg-type]
        return await cur.fetchall()

    async def fetch_one(self, sql: str, params: Params = None) -> Row | None:
        cur = await self.conn.execute(sql, params)  # type: ignore[arg-type]
        return await cur.fetchone()

    async def fetch_val(self, sql: str, params: Params = None) -> Any:
        row = await self.fetch_one(sql, params)
        if row is None:
            return None
        return next(iter(row.values()))

    async def audit(
        self,
        action: str,
        subject_type: str | None = None,
        subject_id: Any = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """Append to the tamper-evident audit chain of the current tenant."""
        await self.conn.execute(
            "SELECT app.audit(%(a)s, %(st)s, %(sid)s, %(d)s)",
            {
                "a": action,
                "st": subject_type,
                "sid": None if subject_id is None else str(subject_id),
                "d": Jsonb(dict(detail or {})),
            },
        )

    async def emit(self, event_type: str, payload: Mapping[str, Any], *, causation_id: int | None = None, depth: int = 0) -> int:
        """Write to the transactional outbox (delivered after commit by the dispatcher)."""
        row = await self.fetch_one(
            "INSERT INTO events (org_id, type, payload, causation_id, depth) "
            "VALUES (app.current_org(), %(t)s, %(p)s, %(c)s, %(d)s) RETURNING id",
            {"t": event_type, "p": Jsonb(dict(payload)), "c": causation_id, "d": depth},
        )
        assert row is not None
        return int(row["id"])

    async def enqueue(
        self,
        kind: str,
        payload: Mapping[str, Any] | None = None,
        *,
        delay_seconds: int = 0,
        dedupe_key: str | None = None,
        max_attempts: int = 5,
    ) -> None:
        await self.conn.execute(
            "INSERT INTO jobs (org_id, kind, payload, run_at, dedupe_key, max_attempts) "
            "VALUES (app.current_org(), %(k)s, %(p)s, now() + make_interval(secs => %(s)s), %(dk)s, %(m)s) "
            "ON CONFLICT DO NOTHING",
            {"k": kind, "p": Jsonb(dict(payload or {})), "s": delay_seconds, "dk": dedupe_key, "m": max_attempts},
        )

    async def lock(self, name: str) -> None:
        """Transaction-scoped advisory lock, namespaced by tenant. Released on commit/rollback."""
        await self.conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%(k)s, 0))",
            {"k": f"{self.ctx.org_id}:{name}"},
        )


class Database:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._app: AsyncConnectionPool[psycopg.AsyncConnection[Row]] | None = None
        self._auth: AsyncConnectionPool[psycopg.AsyncConnection[Row]] | None = None

    def _pool(self, url: str, name: str) -> AsyncConnectionPool[psycopg.AsyncConnection[Row]]:
        s = self._settings
        kwargs: dict[str, Any] = {"row_factory": dict_row}
        if s.db_pgbouncer:
            kwargs["prepare_threshold"] = None

        async def limits(conn: psycopg.AsyncConnection[Row]) -> None:
            # Set after connecting, not as startup options: Supabase's pooler drops those without a word.
            await conn.execute(
                "SELECT set_config('statement_timeout', %(t)s, false),"
                "       set_config('idle_in_transaction_session_timeout', '60000', false)",
                {"t": str(s.db_statement_timeout_ms)},
            )
            await conn.commit()

        return AsyncConnectionPool(
            url,
            min_size=s.db_pool_min,
            max_size=s.db_pool_max,
            kwargs=kwargs,
            configure=limits,
            name=name,
            open=False,
        )

    async def open(self) -> None:
        s = self._settings
        if not s.database_url or not s.auth_database_url:
            raise RuntimeError("KOSHAI_DATABASE_URL and KOSHAI_AUTH_DATABASE_URL must be set (see scripts/dev)")
        self._app = self._pool(s.database_url, "koshai-app")
        self._auth = self._pool(s.auth_database_url, "koshai-auth")
        await self._app.open(wait=True, timeout=30)
        await self._auth.open(wait=True, timeout=30)

    async def close(self) -> None:
        for pool in (self._app, self._auth):
            if pool is not None:
                await pool.close()

    @asynccontextmanager
    async def tenant(
        self,
        org_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        *,
        actor_kind: str = "system",
        db_role: Literal["app", "auditor"] = "app",
        request_id: str | None = None,
        request_ip: str | None = None,
        session_id: uuid.UUID | None = None,
    ) -> AsyncIterator[Tx]:
        assert self._app is not None, "database not opened"
        ctx = TxContext(org_id, user_id, actor_kind, db_role, request_id, request_ip, session_id)
        async with self._app.connection() as conn, conn.transaction():
            await conn.execute(
                "SELECT set_config('app.current_org_id', %(o)s, true),"
                "       set_config('app.current_user_id', %(u)s, true),"
                "       set_config('app.actor_kind', %(k)s, true),"
                "       set_config('app.request_id', %(r)s, true),"
                "       set_config('app.request_ip', %(ip)s, true),"
                "       set_config('app.session_id', %(s)s, true)",
                {
                    "o": str(org_id),
                    "u": str(user_id) if user_id else "",
                    "k": actor_kind,
                    "r": request_id or "",
                    "ip": request_ip or "",
                    "s": str(session_id) if session_id else "",
                },
            )
            if db_role == "auditor":
                await conn.execute("SET LOCAL ROLE koshai_auditor")
            yield Tx(conn, ctx)

    @asynccontextmanager
    async def system(self) -> AsyncIterator[Tx]:
        assert self._app is not None, "database not opened"
        async with self._app.connection() as conn, conn.transaction():
            yield Tx(conn, TxContext())

    @asynccontextmanager
    async def auth(self) -> AsyncIterator[Tx]:
        assert self._auth is not None, "database not opened"
        async with self._auth.connection() as conn, conn.transaction():
            yield Tx(conn, TxContext(actor_kind="auth"))
