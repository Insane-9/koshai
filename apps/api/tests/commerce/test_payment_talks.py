"""Links that let a customer say when they will pay: who can make them, what a customer can do, and what never happens."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from koshai.modules.commerce import common, talks
from tests.capture.conftest import fake_ai  # noqa: F401 - fixture
from tests.commerce.helpers import customer, iline, invoice, pay

pytestmark = pytest.mark.asyncio


class Customer:
    """Someone with the link and nothing else."""

    def __init__(self, app: Any, link: str) -> None:
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://customer")
        self.headers = {"X-Talk-Token": link.split("#t=")[1]}

    async def call(self, method: str, path: str, body: Any = None, *, status: int = 200) -> Any:
        r = await self.http.request(method, f"/api/v1/talk{path}", json=body, headers=self.headers)
        assert r.status_code == status, r.text
        return r.json()


def code(body: Any) -> str:
    return str(body.get("code") or body["error"]["code"])


async def start(world: Any, rupees: int = 5000, **kw: Any) -> tuple[Any, dict[str, Any], dict[str, Any], Customer]:
    owner = await world.founder()
    who = await customer(owner)
    inv = await invoice(owner, who if isinstance(who, str) else who["id"], [iline(rupees)], **kw)
    made = await owner.ok("post", f"/commerce/invoices/{inv['id']}/talks", {"language": "hi-IN"}, status=201)
    return owner, inv, made, Customer(world.app, made["link"])


async def test_customer_promises_and_the_owner_hears_about_it(world) -> None:
    owner, inv, made, them = await start(world)
    assert "/talk#t=" in made["link"] and made["link"] in made["message"] and "₹5,000" in made["message"]
    seen = await them.call("GET", "/session")
    assert seen["open_minor"] == 500_000 and seen["language"] == "hi-IN" and seen["voice"] is False
    # Nothing internal leaks to a stranger holding the link.
    assert not {"id", "invoice_id", "customer_id", "created_by", "org_id"} & set(seen)
    day = common.today() + timedelta(days=5)
    done = await them.call("POST", "/answer", {"answer": "promise", "promised_on": day.isoformat(), "promised_minor": 300_000})
    assert done["promised_minor"] == 300_000
    listed = await owner.ok("get", "/commerce/promises")
    assert listed["promised_minor"] == 300_000 and listed["items"][0]["promised_on"] == day.isoformat()
    notes = (await owner.ok("get", "/notifications"))["items"]
    assert any("will pay ₹3,000" in n["title"] for n in notes)
    rem = (await owner.ok("get", "/reminders"))["items"]
    assert any(inv["number"] in r["title"] and r["due_at"][:10] == (day + timedelta(days=1)).isoformat() for r in rem)
    # A promise is not a payment.
    assert (await owner.ok("get", f"/commerce/invoices/{inv['id']}"))["outstanding_minor"] == 500_000
    assert code(await them.call("GET", "/session", status=409)) == "link_used"
    assert code(await them.call("POST", "/answer", {"answer": "paid"}, status=409)) == "link_used"


@pytest.mark.parametrize("body", [
    {"answer": "promise"}, {"answer": "promise", "promised_on": "2020-01-01"}, {"answer": "promise", "promised_on": "2099-01-01"},
    {"answer": "promise", "promised_on": "TODAY", "promised_minor": 500_001}, {"answer": "promise", "promised_on": "TODAY", "promised_minor": 0},
    {"answer": "promise", "promised_on": "TODAY", "promised_minor": -5}, {"answer": "question"}, {"answer": "question", "note": "   "},
    {"answer": "question", "note": "x" * 501}, {"answer": "forgive"}, {"answer": "paid", "org_id": "x"}])
async def test_bad_answers_are_refused_and_the_link_still_works(world, body) -> None:
    _, _, _, them = await start(world)
    if body.get("promised_on") == "TODAY":
        body = {**body, "promised_on": common.today().isoformat()}
    await them.call("POST", "/answer", body, status=422)
    await them.call("GET", "/session")


async def test_wrong_and_missing_links(world) -> None:
    _, _, _, them = await start(world)
    for token in ("", "short", "A" * 43, "' OR 1=1 --" + "A" * 40):
        them.headers = {"X-Talk-Token": token}
        assert code(await them.call("GET", "/session", status=404)) == "link_invalid"
    them.headers = {}
    await them.call("GET", "/session", status=404)


async def test_new_link_replaces_old_and_withdraw_and_expiry(world, admin_conn) -> None:
    owner, inv, _, old = await start(world)
    made = await owner.ok("post", f"/commerce/invoices/{inv['id']}/talks", {}, status=201)
    assert code(await old.call("GET", "/session", status=409)) == "link_withdrawn"
    new = Customer(world.app, made["link"])
    await new.call("GET", "/session")
    admin_conn.execute("UPDATE payment_talks SET expires_at = now() - interval '1 minute' WHERE id = %s", (made["id"],))
    assert code(await new.call("POST", "/answer", {"answer": "paid"}, status=409)) == "link_expired"
    await owner.ok("post", f"/commerce/talks/{made['id']}/withdraw")
    assert (await owner.post(f"/commerce/talks/{made['id']}/withdraw")).status_code == 409


async def test_two_answers_at_once_record_one(world) -> None:
    owner, _, _, them = await start(world)
    day = common.today().isoformat()
    got = await asyncio.gather(*(them.http.post("/api/v1/talk/answer", json={"answer": "promise", "promised_on": day}, headers=them.headers)
                                 for _ in range(5)))
    assert sorted(r.status_code for r in got) == [200, 409, 409, 409, 409]
    assert len((await owner.ok("get", "/commerce/promises"))["items"]) == 1


async def test_paid_invoice_and_draft_need_no_link(world) -> None:
    owner, inv, made, them = await start(world)
    await pay(owner, "inbound", made["customer_id"], 500_000, [{"invoice_id": inv["id"], "amount_minor": 500_000}])
    assert (await them.call("GET", "/session"))["paid"] is True
    assert code(await them.call("POST", "/answer", {"answer": "paid"}, status=409)) == "already_settled"
    assert (await owner.post(f"/commerce/invoices/{inv['id']}/talks", {})).status_code == 409
    draft = await invoice(owner, made["customer_id"], [iline(10)], submit=False)
    assert (await owner.post(f"/commerce/invoices/{draft['id']}/talks", {})).status_code == 409


async def test_stop_is_respected_everywhere(world) -> None:
    owner, _, made, them = await start(world)
    second = await invoice(owner, made["customer_id"], [iline(70)])
    other = Customer(world.app, (await owner.ok("post", f"/commerce/invoices/{second['id']}/talks", {}, status=201))["link"])
    await them.call("POST", "/answer", {"answer": "stop"})
    assert code(await other.call("GET", "/session", status=409)) == "link_withdrawn"
    r = await owner.post(f"/commerce/invoices/{second['id']}/talks", {})
    assert r.status_code == 409 and code(r.json()) == "asked_to_stop"


async def test_another_business_sees_nothing(world) -> None:
    _, inv, made, _ = await start(world)
    stranger = await world.founder()
    assert (await stranger.post(f"/commerce/invoices/{inv['id']}/talks", {})).status_code == 404
    assert (await stranger.post(f"/commerce/talks/{made['id']}/withdraw")).status_code == 404
    assert (await stranger.ok("get", "/commerce/promises"))["items"] == []
    assert (await stranger.ok("get", f"/commerce/invoices/{inv['id']}/talks"))["items"] == []


async def test_date_is_read_from_what_was_said(world) -> None:
    _, _, _, them = await start(world)
    tomorrow = (common.today() + timedelta(days=1)).isoformat()
    assert (await them.call("POST", "/read-date", {"text": "I will pay tomorrow"}))["promised_on"] == tomorrow
    assert (await them.call("POST", "/read-date", {"text": "kal tak de dunga"}))["promised_on"] in (tomorrow, None)
    assert (await them.call("POST", "/read-date", {"text": "I do not know"}))["promised_on"] is None


async def test_calls_are_limited_counted_and_keep_the_key_on_the_server(world, container, monkeypatch) -> None:
    _, _, _, them = await start(world)
    ask = {"language": "ta-IN"}
    assert code(await them.call("POST", "/call", ask, status=409)) == "voice_off"
    asked: list[tuple[str, str]] = []

    class Sarvam:
        def __init__(self, **_: Any) -> None: ...
        async def __aenter__(self) -> Sarvam:
            return self
        async def __aexit__(self, *_: Any) -> None: ...
        async def get(self, url: str, params: Any, headers: dict[str, str]) -> httpx.Response:
            asked.append((url, headers["X-API-Key"]))
            return httpx.Response(200, json={"url": "wss://apps.sarvam.ai/x", "reference_id": "r1"})

    s = container.settings
    for name, value in {"sarvam_api_key": SecretStr("general-key"), "sarvam_talk_key": SecretStr("test-key"), "sarvam_talk_org": "o", "sarvam_talk_workspace": "w", "sarvam_talk_agent": "a"}.items():
        monkeypatch.setattr(s, name, value)
    monkeypatch.setattr(type(container.ai), "provider", "sarvam", raising=False)
    monkeypatch.setattr(talks.httpx, "AsyncClient", Sarvam)
    before = container.spend.spent
    assert (await them.call("GET", "/session"))["voice"] is True
    for _ in range(talks.MAX_CALLS):
        got = await them.call("POST", "/call", ask)
        assert got["url"] == "wss://apps.sarvam.ai/x" and got["language_name"] == "Tamil"
        assert got["variables"]["amount_due"].startswith("₹5,000") and "test-key" not in str(got)
    assert code(await them.call("POST", "/call", ask, status=409)) == "too_many_calls"
    assert len(asked) == 3 and all("/orgs/o/workspaces/w/apps/a/url" in u and k == "test-key" for u, k in asked)
    assert container.spend.spent - before == 3 * 3 * 3_500_000
    assert (await them.call("GET", "/session"))["voice"] is False


async def test_the_message_is_in_the_customers_language(world, fake_ai) -> None:  # noqa: F811
    owner, inv, made, _ = await start(world)
    path = f"/commerce/invoices/{inv['id']}/talks"
    assert "भुगतान" in made["message"] and "₹5,000" in made["message"] and made["link"] in made["message"]
    assert not [c for c in fake_ai.calls if c[0] == "translate_out"], "amount and date are never translated"
    for language, (about, ask) in talks.MESSAGES.items():
        assert all(x in about for x in ("{n}", "{a}", "{d}")) and ask
        assert ask in (await owner.ok("post", path, {"language": language}, status=201))["message"]
    assert set(talks.MESSAGES) == set(talks.LANGUAGE_NAMES)


async def test_the_owners_own_note_is_translated_or_sent_as_written(world, fake_ai) -> None:  # noqa: F811
    owner, inv, _, _ = await start(world)
    path = f"/commerce/invoices/{inv['id']}/talks"
    good = await owner.ok("post", path, {"language": "ta-IN", "note": "Pay 2,000 now and the rest later"}, status=201)
    assert "«ta-IN» Pay 2,000 now" in good["message"] and good["note_translated"] is True
    sent = next(c[1]["text"] for c in fake_ai.calls if c[0] == "translate_out")
    assert "talk#t=" not in sent and good["customer_name"] not in sent, "the secret link and the name stay here"
    fake_ai.translations["out"] = "இப்போது 200 செலுத்துங்கள்"
    bad = await owner.ok("post", path, {"language": "ta-IN", "note": "Pay 3,000 now"}, status=201)
    assert "Pay 3,000 now" in bad["message"] and "200 " not in bad["message"].replace("2,000", "") and bad["note_translated"] is False
    await owner.ok("post", path, {"note": "x" * 301}, status=422)


async def test_a_question_can_be_read_in_english(world, fake_ai) -> None:  # noqa: F811
    owner, _, made, them = await start(world)
    await them.call("POST", "/answer", {"answer": "question", "note": "क्या मैं ५००० अगले महीने दे सकता हूँ?"})
    fake_ai.translations["out"] = "Can I pay 5000 next month?"
    path = f"/commerce/talks/{made['id']}/note-in-english"
    assert (await owner.ok("post", path))["english"] == "Can I pay 5000 next month?"
    stranger = await world.founder()
    assert (await stranger.post(path)).status_code == 404


async def test_a_question_that_cannot_be_translated_says_so(world) -> None:
    owner, _, made, them = await start(world)
    await them.call("POST", "/answer", {"answer": "question", "note": "मुझे बिल भेजिए"})
    r = await owner.post(f"/commerce/talks/{made['id']}/note-in-english")
    assert r.status_code == 409 and code(r.json()) == "not_translated"
