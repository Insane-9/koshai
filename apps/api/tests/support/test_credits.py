"""Everyone has their own AI credits. At zero nothing is sent; asking reaches the operator, and more credits reach the person."""

from __future__ import annotations

import httpx
import pytest

from koshai.ai.gateway import AIUnavailable
from koshai.ai.sarvam import SarvamGateway
from koshai.ai.spend import MICRO, NO_CREDITS, SpendMeter
from koshai.core.mailer import ConsoleMailer
from tests.ai.test_spend import _settings
from tests.capture.conftest import fake_ai  # noqa: F401 - fixture
from tests.helpers import API, Actor
from tests.support.test_support import WAV


def _mailbox(world, monkeypatch) -> ConsoleMailer:
    """After the people have signed up, or they would have to verify their email first."""
    box = ConsoleMailer(delivers=True)
    monkeypatch.setattr(world.container, "account_mailer", box)
    return box


def _run_by(world, monkeypatch, operator: Actor) -> SpendMeter:
    settings = _settings().model_copy(update={"env": "prod", "operator_emails": [operator.email]})
    meter = SpendMeter(settings, world.container.db)
    monkeypatch.setattr(world.container, "spend", meter)
    monkeypatch.setattr(world.container, "settings", world.container.settings.model_copy(update={"operator_emails": [operator.email]}))
    return meter


async def test_calls_are_taken_off_the_person_who_made_them(world, monkeypatch) -> None:
    boss, one, two = await world.founder(), await world.founder(), await world.founder()
    meter = _run_by(world, monkeypatch, boss)
    ai = SarvamGateway(_settings(), spend=meter, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"request_id": "x", "audios": ["UklGRiQAAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQAAAAA="]})))
    before = (await one.ok("get", "/support/credits"))["left_micro"]
    assert before == 10 * MICRO
    meter.bill_to(one.user_id, one.email, before)
    await ai.speak("x" * 100, language="en-IN")
    mine = await one.ok("get", "/support/credits")
    assert mine["left_micro"] == before - 200_000 and mine["items"] == [{"capability": "speak", "calls": 1, "cost_micro": 200_000}]
    assert (await one.ok("get", "/auth/session"))["credits_left_micro"] == before - 200_000
    assert (await two.ok("get", "/support/credits"))["left_micro"] == 10 * MICRO
    meter.bill_to(one.user_id, one.email, 1)     # almost nothing left: one call goes through, the next does not
    await ai.speak("hello", language="en-IN")
    assert not ai.available
    with pytest.raises(AIUnavailable) as caught:
        await ai.speak("hello", language="en-IN")
    assert caught.value.code == "no_credits"
    meter.bill_to(boss.user_id, boss.email, 0)   # whoever runs the server has no limit of their own
    assert ai.available
    await ai.aclose()


async def test_nothing_left_asking_and_getting_more(world, monkeypatch, fake_ai) -> None:  # noqa: F811
    boss, person = await world.founder(), await world.founder()
    _run_by(world, monkeypatch, boss)
    mail = _mailbox(world, monkeypatch)
    who = f"/support/admin/people/{person.user_id}/credits"
    await boss.ok("put", who, {"left_micro": 0})
    r = await person.post("/assistant/transcribe", files={"audio": WAV})
    assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]) == (503, "ai_no_credits", NO_CREDITS), r.text
    assert fake_ai.calls == []

    assert (await person.ok("post", "/support/credits/ask"))["asked_at"]
    await person.ok("post", "/support/credits/ask")     # twice, but one email
    assert [m.to for m in mail.outbox] == [boss.email] and person.email in mail.outbox[0].body
    assert (await boss.ok("get", "/support/admin"))["asking"] >= 1
    waiting = (await boss.ok("get", "/support/admin/people", params={"show": "waiting"}))["items"]
    assert any(w["id"] == str(person.user_id) and w["left_micro"] == 0 for w in waiting)

    assert (await boss.ok("put", who, {"add_micro": 5 * MICRO}))["left_micro"] == 5 * MICRO
    assert mail.outbox[-1].to == person.email and "You now have 5 credits" in mail.outbox[-1].body
    now = await person.ok("get", "/support/credits")
    assert now["left_micro"] == 5 * MICRO and now["asked_at"] is None
    assert (await person.post("/assistant/transcribe", files={"audio": WAV})).status_code == 200


async def test_a_demo_visitor_can_ask_and_gets_no_mail(world, monkeypatch) -> None:
    boss = await world.founder()
    _run_by(world, monkeypatch, boss)
    mail = _mailbox(world, monkeypatch)
    guest = Actor(world, world.client(), "", "Guest")
    assert (await guest.client.post(API + "/demo")).status_code == 201
    await guest.refresh_session()
    await guest.ok("post", "/support/credits/ask")
    assert [m.to for m in mail.outbox] == [boss.email] and "demo visitor" in mail.outbox[0].subject
    await boss.ok("put", f"/support/admin/people/{guest.user_id}/credits", {"add_micro": 20 * MICRO})
    assert len(mail.outbox) == 1
    assert (await guest.ok("get", "/support/credits"))["left_micro"] == 25 * MICRO


async def test_demo_visitors_share_a_daily_amount(world, container) -> None:
    guest = Actor(world, world.client(), "", "Guest")
    await guest.client.post(API + "/demo")
    await guest.refresh_session()
    async with container.db.system() as tx:
        await tx.execute("SELECT app.ai_credit_spend(%(u)s, 'chat', 4000000)", {"u": guest.user_id})
        await tx.execute("SELECT app.ai_welcome_set(10000000, 5000000, 4500000)")
        try:
            assert await tx.fetch_val("SELECT app.ai_credit_left(%(u)s)", {"u": guest.user_id}) <= 500_000
        finally:
            await tx.execute("SELECT app.ai_welcome_set(10000000, 5000000, 50000000)")


async def test_what_a_demo_and_an_account_use_comes_off_the_one_balance(world, monkeypatch) -> None:
    boss, person = await world.founder(), await world.founder()
    meter = _run_by(world, monkeypatch, boss)
    await meter.load()
    guest = Actor(world, world.client(), "", "Guest")
    await guest.client.post(API + "/demo")
    await guest.refresh_session()
    ai = SarvamGateway(_settings(), spend=meter, transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"request_id": "x", "audios": ["UklGRiQAAABXQVZFZm10IBAAAAABAAEAgD4AAAB9AAACABAAZGF0YQAAAAA="]})))
    before = await boss.ok("get", "/assistant/credits")
    for who, letters in ((guest, 100), (person, 50)):
        meter.bill_to(who.user_id, who.email, 5 * MICRO)
        await ai.speak("x" * letters, language="en-IN")
    await ai.aclose()
    now = await boss.ok("get", "/assistant/credits")
    assert now["spent_micro"] - before["spent_micro"] == 300_000
    assert (now["who"]["demo_micro"] - before["who"]["demo_micro"], now["who"]["account_micro"] - before["who"]["account_micro"]) == (200_000, 100_000)
    assert "who" not in await person.ok("get", "/assistant/credits")


async def test_only_the_operator_sees_people_and_sets_credits(world, monkeypatch) -> None:
    boss, other = await world.founder(), await world.founder()
    _run_by(world, monkeypatch, boss)
    for method, path, body in (("get", "/support/admin/people", None), ("get", "/support/admin/welcome-credits", None),
                               ("put", f"/support/admin/people/{other.user_id}/credits", {"add_micro": 1})):
        assert (await getattr(other, method)(path, **({"json": body} if body else {}))).status_code == 404, path
    assert "spent_micro" not in await other.ok("get", "/assistant/credits")     # the server's own balance is not theirs to see
    assert (await boss.put(f"/support/admin/people/{other.user_id}/credits", {})).status_code == 422
    found = await boss.ok("get", "/support/admin/people", params={"find": other.email[:20]})
    assert [f["email"] for f in found["items"]] == [other.email]
    amounts = {"account_micro": 12 * MICRO, "demo_micro": 5 * MICRO, "demo_day_micro": 50 * MICRO}
    try:
        assert await boss.ok("put", "/support/admin/welcome-credits", amounts) == amounts
        late = await world.founder()
        assert (await late.ok("get", "/support/credits"))["left_micro"] == 12 * MICRO
    finally:
        await boss.ok("put", "/support/admin/welcome-credits", {**amounts, "account_micro": 10 * MICRO})


async def test_the_app_role_cannot_touch_credits_directly(world) -> None:
    for verb in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        for table in ("ai_credits", "ai_person_spend", "ai_welcome", "demo_businesses"):
            for role in ("koshai_app", "koshai_auth"):
                assert world.sql("SELECT has_table_privilege(%s, %s, %s)", (role, f"public.{table}", verb))[0][0] is False
