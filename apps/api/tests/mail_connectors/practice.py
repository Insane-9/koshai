"""The practice Google / Microsoft / Razorpay server, mounted in-process for tests."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

_PATH = Path(__file__).resolve().parents[4] / "scripts" / "practice_providers.py"
_spec = importlib.util.spec_from_file_location("practice_providers", _PATH)
assert _spec and _spec.loader
server = importlib.util.module_from_spec(_spec)
import sys  # noqa: E402

sys.modules["practice_providers"] = server
_spec.loader.exec_module(server)
BASE = "http://practice.example"


class Practice:
    def __init__(self, monkeypatch: Any, settings: Any) -> None:
        from koshai.core import oauth

        self.app = server.create_app()
        self.world = self.app.state.world
        self.transport = httpx.ASGITransport(app=self.app)
        monkeypatch.setattr(oauth, "transport", self.transport)
        for key, value in server.environment(BASE).items():
            name = key.removeprefix("KOSHAI_").lower()
            monkeypatch.setattr(settings, name, type(self)._secret(value) if name.endswith("secret") else value)

    @staticmethod
    def _secret(value: str) -> Any:
        from pydantic import SecretStr

        return SecretStr(value)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self.transport, base_url=BASE, follow_redirects=False)

    async def choose(self, url: str, account: str) -> dict[str, str]:
        """What a person does on the provider's page: pick an account. Returns the callback's parameters."""
        async with self.client() as http:
            page = await http.get(url)
            fields = dict(re.findall(r'type="hidden" name="([^"]+)" value="([^"]*)"', page.text))
            import html

            answer = await http.post(url.split("?")[0], data={k: html.unescape(v) for k, v in fields.items()} | {"account": account})
        assert answer.status_code == 302, page.text
        where = urlsplit(answer.headers["location"])
        assert where.path == "/connect/callback"
        return {k: v[0] for k, v in parse_qs(where.query).items()}

    async def act(self, path: str, json: Any = None) -> None:
        async with self.client() as http:
            assert (await http.post(f"/_practice/{path}", json=json)).status_code == 200


async def sign_in(actor: Any, practice: Practice, provider: str, account: str, status: int = 200, **extra: Any) -> dict[str, Any]:
    await actor.step_up()
    start = await actor.ok("post", "/connectors/sign-in/start", {"provider": provider, **extra})
    back = await practice.choose(start["url"], account)
    return await actor.ok("post", "/connectors/sign-in/complete", back, status=status)
