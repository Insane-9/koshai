"""Verifying an email address with a code, and the Gmail API behind it."""

from __future__ import annotations

import base64
import email
import json
import re
import time

import httpx
import pytest

from koshai.core import account_mail
from koshai.core.account_mail import GmailMailer, MailFailed, code_mail
from koshai.core.container import get_container
from koshai.core.mailer import ConsoleMailer
from tests.helpers import API, PASSWORD, Actor

pytestmark = pytest.mark.security


@pytest.fixture
def outbox(world, monkeypatch):
    mailer = ConsoleMailer(delivers=True)
    monkeypatch.setattr(get_container(), "account_mailer", mailer)
    return mailer.outbox


def _code(mail) -> str:
    return re.search(r"^(\d{6}) is your KoshAI code$", mail.subject)[1]


async def _signup(world) -> Actor:
    actor = Actor(world, world.client(), f"verify-{time.time_ns()}@example.com", "Asha Verma")
    r = await actor.post("/auth/signup", {"email": actor.email, "password": PASSWORD, "full_name": actor.name})
    assert r.status_code == 201 and r.json()["next"] == "email_verify"
    return actor


def _wrong(code: str) -> str:
    return "111111" if code != "111111" else "222222"


async def test_an_account_opens_only_after_its_email_is_verified(world, outbox):
    actor = await _signup(world)
    assert [m.to for m in outbox] == [actor.email]
    assert (await actor.get("/auth/session")).status_code == 401
    assert (await actor.post("/auth/mfa/totp/begin")).status_code == 401, "the authenticator comes after the email"
    assert (await actor.post("/auth/mfa/later")).status_code == 401

    assert (await actor.post("/auth/email/verify", {"code": _wrong(_code(outbox[0]))})).status_code == 401
    r = await actor.post("/auth/email/verify", {"code": _code(outbox[0])})
    assert r.status_code == 200 and r.json()["next"] == "mfa_enroll"
    assert (await actor.post("/auth/mfa/later")).status_code == 200
    assert (await actor.refresh_session())["email_verified"] is True


async def test_signing_in_unverified_sends_a_new_code(world, outbox):
    actor = await _signup(world)
    world.sql("UPDATE email_codes SET created_at = now() - interval '2 minutes' "
              "WHERE user_id = (SELECT id FROM users WHERE email_normalized = %s)", (actor.email,))
    r = await actor.post("/auth/signup", {"email": actor.email, "password": PASSWORD, "full_name": "Other"})
    assert r.status_code == 409 and "recorded but not verified" in r.json()["error"]["message"]

    back = Actor(world, world.client(), actor.email, actor.name)
    r = await back.post("/auth/login", {"email": actor.email, "password": PASSWORD})
    assert r.json()["next"] == "email_verify" and len(outbox) == 2
    if _code(outbox[0]) != _code(outbox[1]):
        assert (await back.post("/auth/email/verify", {"code": _code(outbox[0])})).status_code == 401, "only the newest counts"
    assert (await back.post("/auth/email/verify", {"code": _code(outbox[1])})).json()["next"] == "mfa_enroll"


async def test_a_code_works_once_and_dies_with_age_or_guessing(world, outbox):
    actor = await _signup(world)
    code = _code(outbox[0])
    world.sql("UPDATE email_codes SET expires_at = now() - interval '1 second' "
              "WHERE user_id = (SELECT id FROM users WHERE email_normalized = %s)", (actor.email,))
    assert (await actor.post("/auth/email/verify", {"code": code})).status_code == 401
    other = await _signup(world)
    code = _code(outbox[-1])
    for _ in range(5):
        assert (await other.post("/auth/email/verify", {"code": _wrong(code)})).status_code == 401
    assert (await other.post("/auth/email/verify", {"code": code})).status_code == 401


async def test_codes_are_limited(world, outbox):
    actor = await _signup(world)
    await actor.ok("post", "/auth/email/resend", status=204)
    assert len(outbox) == 1, "one is already on its way"
    for _ in range(4):
        world.sql("UPDATE email_codes SET created_at = created_at - interval '2 minutes' "
                  "WHERE user_id = (SELECT id FROM users WHERE email_normalized = %s)", (actor.email,))
        await actor.ok("post", "/auth/email/resend", status=204)
    world.sql("UPDATE email_codes SET created_at = created_at - interval '2 minutes' "
              "WHERE user_id = (SELECT id FROM users WHERE email_normalized = %s)", (actor.email,))
    assert (await actor.post("/auth/email/resend")).status_code == 429 and len(outbox) == 5


async def test_someone_already_signed_in_can_verify(world, outbox):
    get_container().account_mailer.delivers = False  # signed up before the server could send email
    actor = await world.user()
    get_container().account_mailer.delivers = True
    assert (await actor.refresh_session())["email_verified"] is False
    await actor.ok("post", "/auth/email/mine/send", status=204)
    assert (await actor.post("/auth/email/mine/verify", {"code": _wrong(_code(outbox[-1]))})).status_code == 401
    await actor.ok("post", "/auth/email/mine/verify", {"code": _code(outbox[-1])}, status=204)
    assert (await actor.refresh_session())["email_verified"] is True
    assert (await actor.post("/auth/email/mine/send")).status_code == 409
    # The authenticator is still asked for at the next sign-in.
    r = await world.client().post(f"{API}/auth/login", json={"email": actor.email, "password": PASSWORD})
    assert r.json()["next"] == "mfa_verify"


async def test_a_failed_email_does_not_use_up_a_code(world, monkeypatch):
    class Broken:
        delivers = True

        async def send(self, mail):
            raise MailFailed("down")

    monkeypatch.setattr(get_container(), "account_mailer", Broken())
    actor = await _signup(world)
    r = await actor.post("/auth/email/resend")
    assert r.status_code == 502 and r.json()["error"]["code"] == "email_not_sent"
    assert (await actor.post("/auth/password/forgot", {"email": actor.email})).status_code == 202


async def test_mail_goes_through_the_gmail_api(monkeypatch):
    calls: list[httpx.Request] = []

    def google(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if request.url.path == "/token":
            return httpx.Response(200, json={"access_token": "short-lived", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer short-lived"
        return httpx.Response(200 if len(calls) < 4 else 403, json={"id": "1"})

    monkeypatch.setattr(account_mail, "transport", httpx.MockTransport(google))
    gmail = GmailMailer("id", "secret", "refresh", "sender@example.com", "https://oauth.test", "https://gmail.test")
    mail = code_mail("https://app.test", to="asha@example.com", name="<b>Asha</b>", code="123456", minutes=10)
    await gmail.send(mail)
    await gmail.send(mail)
    assert [c.url.path for c in calls] == ["/token", *["/gmail/v1/users/me/messages/send"] * 2], "one sign-in serves many emails"
    sent = email.message_from_bytes(base64.urlsafe_b64decode(json.loads(calls[1].content)["raw"]))
    assert sent["From"] == "KoshAI <sender@example.com>" and sent["To"] == "asha@example.com"
    page = sent.get_payload()[1].get_payload(decode=True).decode()
    assert "123456" in page and "on behalf of KoshAI" in page and "<b>Asha" not in page
    with pytest.raises(MailFailed):
        await gmail.send(mail)
