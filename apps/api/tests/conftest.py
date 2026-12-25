"""Test harness.

A real PostgreSQL 16 (with pgvector) is started once per session via ``pgserver`` — no
Docker needed. Migrations run exactly as in production (admin connection -> roles ->
``SET ROLE koshai_owner``), and the API connects with the same low-privilege roles it
uses in production, so RLS, grants and triggers are exercised for real.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pgserver
import psycopg
import pytest
import pytest_asyncio
from hypothesis import settings as hypothesis_settings

# The app keeps Indian dates whatever the server's clock says, so "today" in the tests is India's too (GitHub runs on UTC).
os.environ["TZ"] = "Asia/Kolkata"
time.tzset()

# `--hypothesis-profile=nightly` runs the property tests much harder (see .github/workflows/nightly.yml).
hypothesis_settings.register_profile("default", deadline=None)
hypothesis_settings.register_profile("nightly", max_examples=400, deadline=None)
hypothesis_settings.load_profile("default")

APP_PW = "app-test-pw"
AUTH_PW = "auth-test-pw"


def _tcp_free_uri(base: str, user: str, password: str, db: str) -> str:
    # pgserver listens on a unix socket inside its data dir.
    host = base.split("host=")[1]
    return f"postgresql://{user}:{password}@/{db}?host={host}"


@pytest.fixture(scope="session")
def pg_admin_url() -> Iterator[str]:
    root = Path(os.environ.get("KOSHAI_TEST_PGROOT", tempfile.gettempdir()))
    datadir = Path(tempfile.mkdtemp(prefix="koshai_pg_", dir=root))
    server = pgserver.get_server(datadir, cleanup_mode="stop")
    admin = server.get_uri()
    dbname = "koshai_test"
    with psycopg.connect(admin, autocommit=True) as conn:
        conn.execute(f"CREATE DATABASE {dbname}")
        # trust is pgserver's default for local sockets; force password auth for app roles is not
        # needed in tests — role separation (privileges) is what we are exercising.
    url = admin.replace("/postgres?", f"/{dbname}?")
    from koshai.db.migrate import migrate

    migrate(url, app_password=APP_PW, auth_password=AUTH_PW, verbose=False)
    yield url
    server.cleanup()
    shutil.rmtree(datadir, ignore_errors=True)


@pytest.fixture(scope="session")
def settings(pg_admin_url: str):
    from koshai.config import Settings

    host = pg_admin_url.split("host=")[1]
    return Settings(
        env="test",
        database_url=f"postgresql://koshai_app:{APP_PW}@/koshai_test?host={host}",
        auth_database_url=f"postgresql://koshai_auth:{AUTH_PW}@/koshai_test?host={host}",
        owner_database_url=pg_admin_url,
        ai_provider="offline",
        run_worker_in_process=False,
        rate_limit_per_minute=1_000_000,
        auth_rate_limit_per_minute=1_000_000,
        storage_dir=tempfile.mkdtemp(prefix="koshai_obj_"),
    )


@pytest_asyncio.fixture(scope="session")
async def db(settings) -> AsyncIterator:
    from koshai.core.db import Database

    database = Database(settings)
    await database.open()
    yield database
    await database.close()


@pytest.fixture
def admin_conn(pg_admin_url: str) -> Iterator[psycopg.Connection]:
    """Superuser connection — used ONLY to simulate an attacker with raw database access."""
    with psycopg.connect(pg_admin_url, autocommit=True) as conn:
        yield conn


def unique_email(prefix: str = "user") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}@example.com"


@pytest_asyncio.fixture(scope="session")
async def container(settings, db):
    from koshai.core.container import build_container

    return build_container(settings, db)


@pytest_asyncio.fixture(scope="session")
async def app(settings, container):
    from koshai.main import create_app

    return create_app(settings, container)


@pytest_asyncio.fixture
async def world(app, container, pg_admin_url):
    """Factory for users, workspaces and members, driven through the real HTTP API."""
    from tests.helpers import World

    w = World(app, container, pg_admin_url)
    yield w
    await w.aclose()
