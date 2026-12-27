"""The Sarvam switch and problem reports: only an operator sees them, and off means nothing is sent."""

from __future__ import annotations

import httpx
import pytest

from koshai.ai.gateway import AIUnavailable
from koshai.ai.sarvam import SarvamGateway
from koshai.ai.spend import SWITCHED_OFF, SpendMeter
from koshai.config import Settings
from tests.ai.test_spend import _settings
from tests.capture.conftest import fake_ai  # noqa: F401 - fixture

WAV = ("clip.wav", b"RIFF" + bytes(4) + b"WAVEfmt " + b"\x10\0\0\0\1\0\1\0\x80\x3e\0\0\0\x7d\0\0\2\0\x10\0data" + b"\0\x7d\0\0" + bytes(32000), "audio/wav")


@pytest.fixture(autouse=True)
async def _on_again(world):
    yield
    await world.container.spend.set_off(False)


def _hosted(world, monkeypatch, *operators: str) -> SpendMeter:
    settings: Settings = _settings().model_copy(update={"env": "prod", "operator_emails": list(operators)})
    meter = SpendMeter(settings, world.container.db)
    monkeypatch.setattr(world.container, "spend", meter)
    return meter


async def test_only_an_operator_finds_the_admin_page(world, monkeypatch):
    operator, other = await world.founder("Alpha"), await world.founder("Bravo")
    _hosted(world, monkeypatch, operator.email.upper())
    assert (await operator.ok("get", "/auth/session"))["is_operator"] is True
    assert (await other.ok("get", "/auth/session"))["is_operator"] is False
    assert (await operator.ok("get", "/support/admin"))["sarvam_on"] is True
    for method, path, body in (("get", "/support/admin", None), ("put", "/support/admin/sarvam", {"sarvam_on": False}),
                               ("get", "/support/admin/reports", None), ("put", "/support/admin/reports/1", {"status": "fixed"})):
        assert (await getattr(other, method)(path, **({"json": body} if body else {}))).status_code == 404, path
    assert world.container.spend.off is False


async def test_off_stops_every_call_and_says_who_to_ask(world, fake_ai):  # noqa: F811
    founder = await world.founder()
    assert (await founder.ok("put", "/support/admin/sarvam", {"sarvam_on": False}))["sarvam_on"] is False
    assert (await founder.ok("get", "/auth/session"))["ai_off"] is True
    for path in ("/assistant/transcribe", "/assistant/turn/voice"):
        r = await founder.post(path, files={"audio": WAV})
        assert (r.status_code, r.json()["error"]["code"], r.json()["error"]["message"]) == (503, "ai_switched_off", SWITCHED_OFF), r.text
    assert fake_ai.calls == []
    fresh = SpendMeter(_settings(), world.container.db)      # a restart keeps it off
    await fresh.load()
    assert fresh.off and fresh.paused
    assert (await founder.ok("put", "/support/admin/sarvam", {"sarvam_on": True}))["sarvam_on"] is True
    assert (await founder.ok("get", "/auth/session"))["ai_off"] is False


async def test_the_gateway_itself_sends_nothing_while_off(world):
    sent = []
    settings = _settings()
    meter = SpendMeter(settings, world.container.db)
    ai = SarvamGateway(settings, spend=meter, transport=httpx.MockTransport(lambda r: sent.append(r) or httpx.Response(500)))
    assert ai.available
    await meter.set_off(True)
    assert not ai.available
    with pytest.raises(AIUnavailable) as caught:
        await ai.speak("hello", language="en-IN")
    assert caught.value.code == "switched_off" and sent == []
    await ai.aclose()


async def test_a_report_reaches_the_operator(world):
    founder = await world.founder("Report Works")
    sent = await founder.ok("post", "/support/reports", {"source": "mira", "shown": "₹1. Which account?", "said": "ek agent ko", "note": "It misheard me",
                                                        "page": "/home", "code": "x", "request_id": "abc"})
    items = (await founder.ok("get", "/support/admin/reports"))["items"]
    seen = next(i for i in items if i["id"] == sent["id"])
    assert (seen["shown"], seen["said"], seen["note"], seen["reporter_email"], seen["workspace_name"]) == (
        "₹1. Which account?", "ek agent ko", "It misheard me", founder.email, "Report Works")
    await founder.ok("put", f"/support/admin/reports/{sent['id']}", {"status": "fixed"})
    assert sent["id"] not in [i["id"] for i in (await founder.ok("get", "/support/admin/reports"))["items"]]
    assert sent["id"] in [i["id"] for i in (await founder.ok("get", "/support/admin/reports?status=fixed"))["items"]]
    assert (await founder.put("/support/admin/reports/999999999", {"status": "fixed"})).status_code == 404


async def test_someone_who_cannot_sign_in_may_report_but_not_flood(world, app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as visitor:
        codes = [(await visitor.post("/api/v1/support/reports", json={"shown": "Wrong code"})).status_code for _ in range(7)]
        assert codes == [201] * 6 + [429]
        assert (await visitor.get("/api/v1/support/admin/reports")).status_code == 401


@pytest.mark.parametrize("bad", [{}, {"shown": " "}, {"shown": "x" * 2001}, {"shown": "x", "source": "server"}, {"shown": "x", "org": "1"}])
async def test_a_bad_report_is_refused(world, bad):
    assert (await (await world.founder()).post("/support/reports", bad)).status_code == 422


async def test_a_server_fault_reports_itself_without_the_details(world, app, monkeypatch):
    founder = await world.founder()

    async def broken(*_a, **_k):
        raise RuntimeError("secret figure 12345")

    monkeypatch.setattr("koshai.modules.assistant.looks.listing", broken)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False), base_url="http://testserver",
                                 cookies=founder.client.cookies) as browser:
        r = await browser.get("/api/v1/assistant/looks")
    assert r.status_code == 500 and "secret" not in r.text
    items = (await founder.ok("get", "/support/admin/reports"))["items"]
    fault = next(i for i in items if i["source"] == "server")
    assert "RuntimeError in GET" in fault["shown"] and "secret" not in str(items)


async def test_the_app_role_cannot_touch_the_tables(world):
    for verb in ("SELECT", "INSERT", "UPDATE", "DELETE"):
        for table in ("ai_switch", "problem_reports"):
            assert world.sql("SELECT has_table_privilege('koshai_app', %s, %s)", (f"public.{table}", verb))[0][0] is False


async def test_a_worker_of_its_own_hears_the_switch(world):
    apart = SpendMeter(_settings(), world.container.db)
    await apart.load()
    await world.container.spend.set_off(True)
    assert apart.off is False
    await apart.refresh()
    assert apart.off is True
