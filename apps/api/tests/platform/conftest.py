"""Fixtures for the platform tests: deterministic DNS, plugin installs and API keys."""

from __future__ import annotations

from typing import Any

import pytest

from koshai.modules.platform import netguard

PUBLIC_IP = "93.184.216.34"


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    """Every hostname resolves to a public test address unless the test says otherwise."""
    answers: dict[str, list[str]] = {}

    async def resolve(host: str, port: int) -> list[str]:
        return answers.get(host, [PUBLIC_IP])

    monkeypatch.setattr(netguard, "resolve_host", resolve)
    return answers


@pytest.fixture
def install_plugin(dns):
    async def install(actor: Any, scopes: list[str], events: list[str] | None = None, *,
                      endpoint: str = "https://hooks.example.com/koshai", name: str = "acme-sync",
                      status: int = 201) -> Any:
        manifest = {"name": name, "display_name": "Acme Sync", "version": "1.0.0", "publisher": "Acme Partners",
                    "endpoint_url": endpoint, "scopes": scopes, "events": events or []}
        return await actor.ok("post", "/platform/plugins", {"manifest": manifest, "confirm_scopes": scopes}, status=status)

    return install


@pytest.fixture
def api_key():
    async def create(actor: Any, scopes: list[str]) -> str:
        created = await actor.ok("post", "/auth/api-keys", {"name": "test key", "scopes": scopes}, status=201)
        return created["key"]

    return create
