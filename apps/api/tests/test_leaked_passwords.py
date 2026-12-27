"""Have I Been Pwned k-anonymity password check and auth integration tests."""

from __future__ import annotations

import hashlib
from typing import Any

import httpx
import pytest

from koshai.config import Settings
from koshai.core import leaked, security
from tests.helpers import API, Actor

pytestmark = pytest.mark.asyncio

STRONG_OK = "KoshAI-Strong-Unique-42!"
LEAKED_PW = "Leaked-Passphrase-99!"
REACHABLE_PW = "Reachable-Pass-101!"
CHANGED_PW = "Changed-Pass-202!"
RESET_PW = "Reset-Pass-303!"


async def test_is_leaked_queries_range_with_prefix_only_and_checks_suffix_count() -> None:
    digest = hashlib.sha1(STRONG_OK.encode("utf-8")).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = {k.lower(): v for k, v in request.headers.items()}
        return httpx.Response(200, text=f"00000000000000000000000000000000000:0\r\n{suffix}:17\r\n")

    transport = httpx.MockTransport(handler)
    assert await leaked.is_leaked(STRONG_OK, transport=transport) is True
    assert seen["url"] == f"https://api.pwnedpasswords.com/range/{prefix}"
    assert digest not in seen["url"]
    assert STRONG_OK not in seen["url"]
    assert seen["headers"]["add-padding"] == "true"
    assert seen["headers"]["user-agent"] == "KoshAI"


async def test_is_leaked_ignores_zero_count_padding_entries() -> None:
    digest = hashlib.sha1(STRONG_OK.encode("utf-8")).hexdigest().upper()
    suffix = digest[5:]

    transport = httpx.MockTransport(lambda _req: httpx.Response(200, text=f"{suffix}:0\r\n"))
    assert await leaked.is_leaked(STRONG_OK, transport=transport) is False


async def test_is_leaked_fails_open_and_never_logs_password_hash_or_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    digest = hashlib.sha1(LEAKED_PW.encode("utf-8")).hexdigest().upper()
    prefix, suffix = digest[:5], digest[5:]
    logged: list[tuple[str, dict[str, Any]]] = []

    def fake_warning(event: str, **kwargs: Any) -> None:
        logged.append((event, kwargs))

    monkeypatch.setattr(leaked.log, "warning", fake_warning)

    def raise_timeout(_req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out")

    assert await leaked.is_leaked(LEAKED_PW, transport=httpx.MockTransport(raise_timeout)) is False
    assert await leaked.is_leaked(LEAKED_PW, transport=httpx.MockTransport(lambda _req: httpx.Response(503))) is False
    assert len(logged) == 2

    serialised = repr(logged)
    for forbidden in (LEAKED_PW, digest, digest.lower(), prefix, prefix.lower(), suffix, suffix.lower()):
        assert forbidden not in serialised


def test_check_leaked_passwords_setting_defaults() -> None:
    assert Settings.model_fields["check_leaked_passwords"].default is True
    assert Settings(env="test").check_leaked_passwords is False
    assert Settings(env="test", check_leaked_passwords=True).check_leaked_passwords is True


@pytest.mark.security
async def test_signup_change_and_reset_refuse_leaked_and_allow_unreachable(world, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(world.container.settings, "check_leaked_passwords", True)
    assert world.container.settings.check_leaked_passwords is True
    orig_is_leaked = leaked.is_leaked
    orig_async_client = httpx.AsyncClient

    # 1. Leaked password refused across signup, change_password, and reset_password.
    async def always_leaked(_password: str) -> bool:
        return True

    def unreachable_client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        if "app" not in kwargs and "base_url" not in kwargs:
            kwargs.setdefault(
                "transport",
                httpx.MockTransport(lambda _req: (_ for _ in ()).throw(httpx.ConnectError("offline"))),
            )
        return orig_async_client(*args, **kwargs)

    monkeypatch.setattr(leaked, "is_leaked", always_leaked)

    r_signup = await world.client().post(f"{API}/auth/signup", json={
        "email": "leaked-signup@example.com", "password": LEAKED_PW, "full_name": "Leaked Tester",
    })
    assert r_signup.status_code == 422
    assert r_signup.json()["error"]["code"] == "weak_password"
    assert r_signup.json()["error"]["message"] == "This password has appeared in a known data leak. Choose another."

    # 2. Unreachable HIBP lets signup and change_password through.
    monkeypatch.setattr(leaked, "is_leaked", orig_is_leaked)
    monkeypatch.setattr(leaked.httpx, "AsyncClient", unreachable_client_factory)

    actor = Actor(world, world.client(), "pwn-user@example.com", "Pwn Tester")
    actor.password = REACHABLE_PW
    await actor.signup()

    await actor.step_up()
    r_chg_ok = await actor.post("/auth/password/change", {"current_password": REACHABLE_PW, "new_password": CHANGED_PW})
    assert r_chg_ok.status_code == 204
    actor.password = CHANGED_PW

    # Request a password reset link.
    r_forgot = await actor.post("/auth/password/forgot", {"email": actor.email})
    assert r_forgot.status_code == 202
    token = world.container.account_mailer.outbox[-1].body.split("token=")[-1].split()[0]

    # 3. Leaked password refused by change_password and reset_password without consuming the reset token.
    monkeypatch.setattr(leaked, "is_leaked", always_leaked)

    await actor.step_up()
    r_chg_bad = await actor.post("/auth/password/change", {"current_password": CHANGED_PW, "new_password": LEAKED_PW})
    assert r_chg_bad.status_code == 422
    assert r_chg_bad.json()["error"]["code"] == "weak_password"
    assert r_chg_bad.json()["error"]["message"] == "This password has appeared in a known data leak. Choose another."

    r_reset_bad = await actor.post("/auth/password/reset", {"token": token, "new_password": LEAKED_PW})
    assert r_reset_bad.status_code == 422
    assert r_reset_bad.json()["error"]["code"] == "weak_password"
    assert r_reset_bad.json()["error"]["message"] == "This password has appeared in a known data leak. Choose another."

    # 4. Unreachable HIBP lets reset_password succeed with the still-unconsumed token.
    monkeypatch.setattr(leaked, "is_leaked", orig_is_leaked)

    r_reset_ok = await actor.post("/auth/password/reset", {"token": token, "new_password": RESET_PW})
    assert r_reset_ok.status_code == 204
    actor.password = RESET_PW
    await actor.login()
    assert security.current_totp(actor.totp_secret)
