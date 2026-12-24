"""Test actors that use the product the way a browser does: cookies, CSRF, TOTP and all."""

from __future__ import annotations

import time
import uuid
from datetime import date
from typing import Any

import httpx
import psycopg

from koshai.core import security

PASSWORD = "correct horse battery staple 42"
API = "/api/v1"


class Actor:
    def __init__(self, world: World, client: httpx.AsyncClient, email: str, name: str) -> None:
        self.world = world
        self.client = client
        self.email = email
        self.name = name
        self.password = PASSWORD
        self.totp_secret = ""
        self.recovery_codes: list[str] = []
        self.csrf = ""
        self.user_id: uuid.UUID | None = None
        self.org_id: uuid.UUID | None = None

    # -- second factor -------------------------------------------------------------
    def code(self) -> str:
        """A fresh, acceptable TOTP code (resets replay protection so tests need not wait 30 s)."""
        with psycopg.connect(self.world.admin_url, autocommit=True) as conn:
            conn.execute("UPDATE user_secrets SET totp_last_step = NULL, failed_attempts = 0, locked_until = NULL "
                         "WHERE user_id = (SELECT id FROM users WHERE email_normalized = %s)", (self.email.lower(),))
        return security.current_totp(self.totp_secret, time.time())

    # -- http ----------------------------------------------------------------------
    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"X-CSRF-Token": self.csrf} if self.csrf else {}
        headers.update(extra or {})
        return headers

    async def get(self, path: str, **kw: Any) -> httpx.Response:
        return await self.client.get(API + path, **kw)

    async def post(self, path: str, json: Any = None, headers: dict[str, str] | None = None, **kw: Any) -> httpx.Response:
        return await self.client.post(API + path, json=json, headers=self._headers(headers), **kw)

    async def put(self, path: str, json: Any = None, **kw: Any) -> httpx.Response:
        return await self.client.put(API + path, json=json, headers=self._headers(), **kw)

    async def patch(self, path: str, json: Any = None, **kw: Any) -> httpx.Response:
        return await self.client.patch(API + path, json=json, headers=self._headers(), **kw)

    async def delete(self, path: str, **kw: Any) -> httpx.Response:
        return await self.client.delete(API + path, headers=self._headers(), **kw)

    async def ok(self, method: str, path: str, json: Any = None, status: int | tuple[int, ...] = (200, 201, 204), **kw: Any) -> Any:
        fn = getattr(self, method)
        response = await (fn(path, **kw) if method in ("get", "delete") else fn(path, json=json, **kw))
        allowed = (status,) if isinstance(status, int) else status
        assert response.status_code in allowed, f"{method.upper()} {path} -> {response.status_code}: {response.text[:600]}"
        return response.json() if response.content else None

    # -- flows ---------------------------------------------------------------------
    async def refresh_session(self) -> dict[str, Any]:
        data = await self.ok("get", "/auth/session")
        self.csrf = data["csrf_token"]
        self.user_id = uuid.UUID(data["user"]["id"])
        self.org_id = uuid.UUID(data["workspace"]["id"]) if data["workspace"] else None
        return data

    async def signup(self) -> None:
        r = await self.post("/auth/signup", {"email": self.email, "password": self.password, "full_name": self.name})
        assert r.status_code == 201, r.text
        setup = await self.ok("post", "/auth/mfa/totp/begin")
        self.totp_secret = setup["secret"]
        confirmed = await self.ok("post", "/auth/mfa/totp/confirm", {"code": security.current_totp(self.totp_secret)})
        self.recovery_codes = confirmed["recovery_codes"]
        await self.refresh_session()

    async def login(self) -> None:
        r = await self.post("/auth/login", {"email": self.email, "password": self.password})
        assert r.status_code == 200, r.text
        assert r.json()["next"] == "mfa_verify"
        await self.ok("post", "/auth/mfa/verify", {"code": self.code()})
        await self.refresh_session()

    async def step_up(self) -> None:
        await self.ok("post", "/auth/step-up", {"code": self.code()})

    async def create_workspace(self, name: str = "Acme Labs", industry: str = "saas") -> uuid.UUID:
        data = await self.ok("post", "/onboarding/workspace",
                             {"name": name, "entity_type": "pvt_ltd", "state_code": "KA", "industry": industry})
        await self.refresh_session()
        assert self.org_id == uuid.UUID(data["id"])
        return self.org_id

    async def journal(self, lines: list[dict[str, Any]], *, on: date | None = None, narration: str = "Test entry",
                      **extra: Any) -> dict[str, Any]:
        body = {"entry_date": (on or date.today()).isoformat(), "narration": narration, "lines": lines, **extra}
        return await self.ok("post", "/ledger/journals", body)


class World:
    def __init__(self, app: Any, container: Any, admin_url: str) -> None:
        self.app = app
        self.container = container
        self.admin_url = admin_url
        self._clients: list[httpx.AsyncClient] = []

    def client(self) -> httpx.AsyncClient:
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://testserver")
        self._clients.append(client)
        return client

    async def user(self, name: str = "Asha Founder") -> Actor:
        email = f"{name.split()[0].lower()}-{uuid.uuid4().hex[:10]}@example.com"
        actor = Actor(self, self.client(), email, name)
        await actor.signup()
        return actor

    async def founder(self, workspace: str = "Acme Labs", industry: str = "saas") -> Actor:
        """A solo founder with a fresh workspace, chart of accounts and open fiscal year."""
        actor = await self.user()
        await actor.create_workspace(workspace, industry)
        return actor

    async def member(self, owner: Actor, role: str, name: str = "Ravi Teammate", **attrs: Any) -> Actor:
        """Add a second person to the owner's workspace (direct insert: invitations have their own tests)."""
        actor = await self.user(name)
        with psycopg.connect(self.admin_url, autocommit=True) as conn:
            conn.execute(
                "INSERT INTO memberships (org_id, user_id, role_id, status, approval_limit_minor, expires_at) "
                "SELECT %s, %s, r.id, 'active', %s, %s FROM roles r WHERE r.org_id = %s AND r.key = %s",
                (owner.org_id, actor.user_id, attrs.get("approval_limit_minor"), attrs.get("expires_at"),
                 owner.org_id, role))
            conn.execute("UPDATE sessions SET org_id = %s WHERE user_id = %s", (owner.org_id, actor.user_id))
        await actor.refresh_session()
        assert actor.org_id == owner.org_id
        return actor

    def sql(self, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        """Superuser SQL — for assertions and for simulating an attacker with database access."""
        with psycopg.connect(self.admin_url, autocommit=True) as conn:
            cur = conn.execute(query, params)
            return cur.fetchall() if cur.description else []

    async def aclose(self) -> None:
        for client in self._clients:
            await client.aclose()


def dr(account: str, rupees: int | float | str, **dims: Any) -> dict[str, Any]:
    from koshai.core.money import to_minor

    return {"account": account, "debit_minor": to_minor(str(rupees)), **dims}


def cr(account: str, rupees: int | float | str, **dims: Any) -> dict[str, Any]:
    from koshai.core.money import to_minor

    return {"account": account, "credit_minor": to_minor(str(rupees)), **dims}
