"""Tests for PaaS single-URL configuration derivation and DB-backed encrypted object storage."""

from __future__ import annotations

import pytest

from koshai.config import Settings
from koshai.core import storage
from koshai.core.errors import NotFound


def test_paas_single_url_and_master_secret_derivation() -> None:
    s = Settings(
        env="prod",
        public_url="koshai-web.onrender.com",
        master_secret="a" * 40,
        owner_database_url="postgres://render_admin:secretpass@dpg-123.oregon-postgres.render.com:5432/koshai",
    )
    assert s.public_url == "https://koshai-web.onrender.com"
    assert s.allowed_origins == ["https://koshai-web.onrender.com"]
    assert s.database_url.startswith("postgresql://koshai_app:")
    assert s.auth_database_url.startswith("postgresql://koshai_auth:")
    assert s.database_url != s.owner_database_url
    assert len(s.kek) == 32


def test_supabase_pooler_keeps_the_project_in_the_user_name() -> None:
    s = Settings(env="prod", public_url="https://koshai-web.onrender.com", master_secret="a" * 40,
                 owner_database_url="postgresql://postgres.abcdefgh:pw@aws-1-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require")
    assert s.database_url.startswith("postgresql://koshai_app.abcdefgh:")
    assert s.auth_database_url.startswith("postgresql://koshai_auth.abcdefgh:")
    assert s.database_url.endswith("@aws-1-ap-south-1.pooler.supabase.com:5432/postgres?sslmode=require")


def test_prod_still_refuses_owner_url_as_app_url() -> None:
    with pytest.raises(ValueError, match="owner/migration database role"):
        Settings(
            env="prod",
            public_url="https://app.example.in",
            master_secret="b" * 40,
            owner_database_url="postgresql://owner:pw@host:5432/db",
            database_url="postgresql://owner:pw@host:5432/db",
            auth_database_url="postgresql://koshai_auth:pw@host:5432/db",
        )


@pytest.mark.asyncio
async def test_db_storage_backend_roundtrip_and_isolation(world) -> None:
    alice = await world.founder("alice-blob@example.com")
    bob = await world.founder("bob-blob@example.com")

    prev = world.container.settings.storage_backend
    world.container.settings.storage_backend = "db"
    try:
        payload = b"%PDF-1.4\n%fake-pdf-body\n%%EOF\n"
        async with world.container.db.tenant(alice.org_id, alice.user_id) as tx:
            obj = await storage.put(
                world.container, tx, payload, filename="invoice.pdf", purpose="bill", uploaded_by=alice.user_id
            )
            fetched, meta = await storage.get(world.container, tx, obj["id"])
            assert fetched == payload
            assert meta["filename"] == "invoice.pdf"

        # Tenant B cannot read Tenant A's object or blob
        async with world.container.db.tenant(bob.org_id, bob.user_id) as tx:
            with pytest.raises(NotFound):
                await storage.get(world.container, tx, obj["id"])
    finally:
        world.container.settings.storage_backend = prev
