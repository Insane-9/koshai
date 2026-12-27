"""Authentication: every session is born from password + TOTP. No exceptions."""

from __future__ import annotations

import time

import pytest

from koshai.core import security
from tests.helpers import API, PASSWORD, Actor

pytestmark = pytest.mark.security


async def test_signup_forces_totp_enrolment_before_any_session(world):
    client = world.client()
    r = await client.post(f"{API}/auth/signup", json={"email": "new-user-1@example.com", "password": PASSWORD,
                                                      "full_name": "New User"})
    assert r.status_code == 201 and r.json()["next"] == "mfa_enroll"
    # The challenge cookie is not a session: nothing is readable with it.
    assert (await client.get(f"{API}/auth/session")).status_code == 401
    assert (await client.get(f"{API}/ledger/accounts")).status_code == 401

    setup = (await client.post(f"{API}/auth/mfa/totp/begin")).json()
    assert setup["otpauth_uri"].startswith("otpauth://totp/KoshAI:")
    bad = await client.post(f"{API}/auth/mfa/totp/confirm", json={"code": "000000"})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_code"
    assert (await client.get(f"{API}/auth/session")).status_code == 401

    good = await client.post(f"{API}/auth/mfa/totp/confirm", json={"code": security.current_totp(setup["secret"])})
    assert good.status_code == 200
    body = good.json()
    assert len(body["recovery_codes"]) == 10 and body["session"]["workspace"] is None
    assert (await client.get(f"{API}/auth/session")).status_code == 200


async def test_login_requires_password_then_totp(world):
    actor = await world.user()
    fresh = Actor(world, world.client(), actor.email, actor.name)
    fresh.totp_secret = actor.totp_secret

    r = await fresh.post("/auth/login", {"email": actor.email, "password": PASSWORD})
    assert r.status_code == 200 and r.json()["next"] == "mfa_verify"
    assert (await fresh.get("/auth/session")).status_code == 401  # password alone gets you nothing

    wrong = await fresh.post("/auth/mfa/verify", {"code": "123456"})
    assert wrong.status_code == 401 and wrong.json()["error"]["code"] == "invalid_code"
    assert (await fresh.get("/auth/session")).status_code == 401

    ok = await fresh.post("/auth/mfa/verify", {"code": fresh.code()})
    assert ok.status_code == 200
    assert (await fresh.get("/auth/session")).status_code == 200


async def test_wrong_password_and_unknown_email_are_indistinguishable(world):
    actor = await world.user()
    client = world.client()
    a = await client.post(f"{API}/auth/login", json={"email": actor.email, "password": "not the password at all"})
    b = await client.post(f"{API}/auth/login", json={"email": "nobody-here@example.com", "password": PASSWORD})
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["message"] == b.json()["error"]["message"]
    assert a.json()["error"]["code"] == b.json()["error"]["code"] == "invalid_credentials"


async def test_totp_code_cannot_be_replayed(world):
    actor = await world.user()
    code = actor.code()
    await actor.ok("post", "/auth/step-up", {"code": code}, status=204)
    replay = await actor.post("/auth/step-up", {"code": code})
    assert replay.status_code == 401


async def test_account_locks_after_repeated_failures_even_with_right_password(world, settings):
    actor = await world.user()
    client = world.client()
    for _ in range(settings.max_failed_logins):
        r = await client.post(f"{API}/auth/login", json={"email": actor.email, "password": "wrong wrong wrong wrong"})
        assert r.status_code == 401
    locked = await client.post(f"{API}/auth/login", json={"email": actor.email, "password": PASSWORD})
    assert locked.status_code == 401, "a locked account must refuse the correct password too"
    assert world.sql("SELECT locked_until > now() FROM user_secrets s JOIN users u ON u.id = s.user_id "
                     "WHERE u.email_normalized = %s", (actor.email,))[0][0] is True


async def test_recovery_code_works_once(world):
    actor = await world.user()
    code = actor.recovery_codes[0]
    for expected in (200, 401):
        client = world.client()
        r = await client.post(f"{API}/auth/login", json={"email": actor.email, "password": PASSWORD})
        assert r.status_code == 200
        r = await client.post(f"{API}/auth/mfa/verify", json={"code": code})
        assert r.status_code == expected


async def test_logout_revokes_the_session_server_side(world):
    actor = await world.user()
    cookie = actor.client.cookies.get("kosh_sid")
    assert cookie
    r = await actor.post("/auth/logout")
    assert r.status_code == 204 and "storage" in r.headers["clear-site-data"]
    # Replaying the stolen cookie after logout must fail: the server forgot it.
    thief = world.client()
    thief.cookies.set("kosh_sid", cookie)
    assert (await thief.get(f"{API}/auth/session")).status_code == 401


async def test_state_changes_need_the_csrf_token(world):
    actor = await world.founder()
    no_token = await actor.client.post(f"{API}/ledger/dimensions", json={"kind": "project", "code": "P1", "name": "x"})
    assert no_token.status_code == 403 and no_token.json()["error"]["code"] == "csrf_failed"
    cross_site = await actor.client.post(f"{API}/ledger/dimensions", json={"kind": "project", "code": "P1", "name": "x"},
                                         headers={"X-CSRF-Token": actor.csrf, "Origin": "https://evil.example"})
    assert cross_site.status_code == 403 and cross_site.json()["error"]["code"] == "origin_not_allowed"
    await actor.ok("post", "/ledger/dimensions", {"kind": "project", "code": "P1", "name": "x"}, status=201)


async def test_password_change_needs_step_up_and_kills_other_sessions(world):
    actor = await world.user()
    other = Actor(world, world.client(), actor.email, actor.name)
    other.totp_secret = actor.totp_secret
    await other.login()

    world.sql("UPDATE sessions SET step_up_at = now() - interval '1 hour', mfa_verified_at = now() - interval '1 hour' "
              "WHERE user_id = %s", (actor.user_id,))
    body = {"current_password": PASSWORD, "new_password": "an entirely different long passphrase"}
    stale = await actor.post("/auth/password/change", body)
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "step_up_required"
    await actor.step_up()
    assert (await actor.post("/auth/password/change", body)).status_code == 204
    assert (await other.get("/auth/session")).status_code == 401, "other sessions die on password change"
    assert (await actor.get("/auth/session")).status_code == 200


async def test_weak_passwords_are_refused(world):
    client = world.client()
    for password in ("short", "password1234", "aaaaaaaaaaaaaaaa"):
        r = await client.post(f"{API}/auth/signup", json={"email": f"weak-{time.time_ns()}@example.com",
                                                          "password": password, "full_name": "Weak"})
        assert r.status_code == 422, password


async def test_idle_session_expires(world):
    actor = await world.user()
    world.sql("UPDATE sessions SET idle_expires_at = now() - interval '1 second' WHERE user_id = %s", (actor.user_id,))
    assert (await actor.get("/auth/session")).status_code == 401


async def test_api_key_is_scoped_and_cannot_exceed_its_creator(world):
    founder = await world.founder()
    await founder.step_up()
    created = await founder.ok("post", "/auth/api-keys", {"name": "ci", "scopes": ["ledger.read"]}, status=201)
    client = world.client()
    headers = {"Authorization": f"Bearer {created['key']}"}
    assert (await client.get(f"{API}/ledger/accounts", headers=headers)).status_code == 200
    denied = await client.post(f"{API}/ledger/dimensions", json={"kind": "project", "code": "K1", "name": "x"}, headers=headers)
    assert denied.status_code == 403
    # Security administration is never available to machine credentials.
    r = await founder.post("/auth/api-keys", {"name": "bad", "scopes": ["trust.manage"]})
    assert r.status_code == 403
    await founder.ok("delete", f"/auth/api-keys/{created['id']}", status=204)
    assert (await client.get(f"{API}/ledger/accounts", headers=headers)).status_code == 401


async def test_profile_name_can_be_changed_by_its_owner_only(world):
    actor = await world.user("Asha Founder")
    updated = await actor.ok("patch", "/auth/profile", {"full_name": "  Asha   Verma "})
    assert updated["user"]["full_name"] == "Asha Verma"
    assert (await actor.ok("get", "/auth/session"))["user"]["full_name"] == "Asha Verma"
    assert (await actor.patch("/auth/profile", {"full_name": ""})).status_code == 422
    stranger = world.client()
    assert (await stranger.patch(f"{API}/auth/profile", json={"full_name": "Mallory"})).status_code == 401


# --- "I'll do it later" ---------------------------------------------------------------------


async def _later(world) -> Actor:
    actor = Actor(world, world.client(), f"later-{time.time_ns()}@example.com", "Asha Verma")
    r = await actor.post("/auth/signup", {"email": actor.email, "password": PASSWORD, "full_name": actor.name})
    assert r.status_code == 201
    assert (await actor.post("/auth/mfa/later")).status_code == 200
    await actor.refresh_session()
    return actor


async def test_the_authenticator_can_wait_and_is_asked_again_after_two_days(world):
    actor = await _later(world)
    session = await actor.refresh_session()
    assert (session["second_lock_on"], session["remind_second_lock"], session["step_up_fresh"]) == (False, False, False)

    again = Actor(world, world.client(), actor.email, actor.name)
    r = await again.post("/auth/login", {"email": actor.email, "password": PASSWORD})
    assert r.json()["next"] == "signed_in"
    assert (await again.refresh_session())["remind_second_lock"] is False

    world.sql("UPDATE users SET second_lock_asked_at = now() - interval '49 hours' WHERE id = %s", (actor.user_id,))
    assert (await again.refresh_session())["remind_second_lock"] is True
    await again.ok("post", "/auth/second-lock/later", status=204)
    assert (await again.refresh_session())["remind_second_lock"] is False


async def test_a_sensitive_action_needs_the_authenticator_set_up_first(world):
    actor = await _later(world)
    body = {"current_password": PASSWORD, "new_password": "an entirely different long passphrase"}
    refused = await actor.post("/auth/password/change", body)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "step_up_required"
    assert (await actor.post("/auth/step-up", {"code": "123456"})).status_code == 401

    other = Actor(world, world.client(), actor.email, actor.name)
    await other.post("/auth/login", {"email": actor.email, "password": PASSWORD})
    setup = await actor.ok("post", "/auth/second-lock/begin")
    assert (await actor.post("/auth/second-lock/confirm", {"code": "000000"})).status_code == 422
    done = await actor.ok("post", "/auth/second-lock/confirm", {"code": security.current_totp(setup["secret"])})
    assert len(done["recovery_codes"]) == 10
    assert done["session"]["second_lock_on"] and done["session"]["step_up_fresh"]
    assert (await other.get("/auth/session")).status_code == 401, "a password-only session ends"
    assert (await actor.post("/auth/password/change", body)).status_code == 204


async def test_once_set_up_the_authenticator_cannot_be_skipped_or_replaced(world):
    actor = await world.user()
    fresh = Actor(world, world.client(), actor.email, actor.name)
    assert (await fresh.post("/auth/login", {"email": actor.email, "password": PASSWORD})).json()["next"] == "mfa_verify"
    assert (await fresh.post("/auth/mfa/later")).status_code == 401
    assert (await fresh.get("/auth/session")).status_code == 401
    for path, body in (("begin", None), ("confirm", {"code": "123456"})):
        r = await actor.post(f"/auth/second-lock/{path}", body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "totp_exists"
