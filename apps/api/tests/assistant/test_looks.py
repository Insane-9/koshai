"""Look into it: a Sarvam Managed Agent may ask for facts, never act, and never shows a figure we did not give it."""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import Any

import httpx
import pytest
import respx
from pydantic import SecretStr

from koshai.ai import managed_agent
from koshai.core.clock import today_ist
from koshai.modules.assistant import looks
from koshai.modules.platform import mcp
from tests.commerce.helpers import customer, iline, invoice

pytestmark = pytest.mark.asyncio
HOST = "https://chat.sarvamclaw.sarvam.ai"


class Sarvam:
    """Stands in for the Managed Agents service: each script step is a list of calls, or the final output."""

    def __init__(self, router: respx.MockRouter) -> None:
        self.script: list[Any] = []
        self.agents: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []       # results our server gave
        self.asked: list[str] = []
        self.deleted: list[str] = []
        self.deployed = self.conversations = 0
        self.refuse_conversations: list[int] = []
        router.get("/v2/agents").mock(side_effect=self._list)
        router.post("/v2/agents").mock(side_effect=self._make)
        router.post(url__regex=r"/v2/agents/\w+/versions").respond(200, json={})
        router.post(url__regex=r"/v2/agents/\w+/deploy").mock(side_effect=self._deploy)
        router.post("/v1/conversations").mock(side_effect=self._open)
        router.delete(url__regex=r"/v1/conversations/(?P<s>\w+)$").mock(side_effect=self._delete)
        router.post("/v1/responses").mock(side_effect=self._first)
        router.post(url__regex=r"/v1/conversations/\w+/tool-results").mock(side_effect=self._results)

    def _list(self, r: httpx.Request) -> httpx.Response:
        start = int(r.url.params["offset"])
        return httpx.Response(200, json={"data": self.agents[start:start + 50], "hasMore": len(self.agents) > start + 50})

    def _make(self, r: httpx.Request) -> httpx.Response:
        assert r.headers["authorization"] == "Bearer sk-test" and r.headers["x-panja-origin"] == "managed_agents"
        self.agents.append({"id": f"ag{len(self.agents) + 1}", **json.loads(r.content)})
        return httpx.Response(200, json=self.agents[-1])

    def _deploy(self, r: httpx.Request) -> httpx.Response:
        self.deployed += 1
        return httpx.Response(200, json={})

    def _open(self, r: httpx.Request) -> httpx.Response:
        if self.refuse_conversations:
            return httpx.Response(self.refuse_conversations.pop(0), json={"error": {"code": "CHAT_NOT_FOUND"}})
        self.conversations += 1
        return httpx.Response(200, json={"id": f"s{self.conversations}"})

    def _delete(self, r: httpx.Request, s: str) -> httpx.Response:
        self.deleted.append(s)
        return httpx.Response(204)

    def _first(self, r: httpx.Request) -> httpx.Response:
        self.asked.append(json.loads(r.content)["message"]["parts"][0]["text"])
        return self._step()

    def _results(self, r: httpx.Request) -> httpx.Response:
        body = json.loads(r.content)
        assert r.headers["idempotency-key"] == body["requestId"]
        self.sent += body["results"]
        return self._step()

    def _step(self) -> httpx.Response:
        step = self.script.pop(0)
        if isinstance(step, httpx.Response):
            return step
        finish: dict[str, Any] = {"type": "finish"}
        if isinstance(step, dict) and "type" in step:  # as at Sarvam: only a turn that ends in words says what it used
            finish["messageMetadata"] = {"usage": {"inputTokens": 1000, "cachedInputTokens": 0, "outputTokens": 100}}
        if isinstance(step, list):
            event = {"type": "data-function-call-request", "data": {"requestId": "rq", "calls": [
                {"toolCallId": f"c{i}", "name": n, "arguments": a} for i, (n, a) in enumerate(step)]}}
        elif "type" in step:
            event = step
        else:
            event = {"type": "data-function-call-request", "data": {"requestId": "end", "calls": [
                {"toolCallId": "z", "name": looks.HAND_IN, "arguments": step}]}}
        return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in (event, finish)) + "data: [DONE]\n\n",
                              headers={"content-type": "text/event-stream"})


@pytest.fixture
def sarvam(monkeypatch: pytest.MonkeyPatch, container: Any):
    managed_agent._ids.clear()
    monkeypatch.setattr(container.settings, "sarvam_api_key", SecretStr("sk-test"))
    monkeypatch.setattr(container.ai, "provider", "sarvam", raising=False)
    with respx.mock(base_url=HOST, assert_all_called=False) as router:
        yield Sarvam(router)


async def ask(actor: Any, question: str = "What needs me today?") -> dict[str, Any]:
    row = await actor.ok("post", "/assistant/looks", {"question": question}, status=202)
    return await actor.ok("get", f"/assistant/looks/{row['id']}")


def said(summary: str, *points: tuple[str, str]) -> dict[str, Any]:
    return {"summary": summary, "points": [{"title": t, "detail": d, "page": "receivables"} for t, d in points]}


async def with_invoice(world: Any) -> Any:
    owner = await world.founder()
    who = await customer(owner, "Globex")
    await invoice(owner, who["id"], [iline(45_500)])
    return owner


async def test_it_reads_the_books_and_answers_with_what_it_read(world, sarvam) -> None:
    owner = await with_invoice(world)
    before = world.container.spend.spent
    sarvam.script = [[("list_money_to_collect", {}), ("list_bills_to_pay", {"limit": 5})], said("Globex owes you ₹45,500.00.", ("Ask Globex for ₹45,500.00", "It is unpaid."))]
    got = await ask(owner)
    assert got["status"] == "done", got
    assert got["answer"] == {"summary": "Globex owes you ₹45,500.00.", "left_out": 0,
                             "points": [{"title": "Ask Globex for ₹45,500.00", "detail": "It is unpaid.", "page": "receivables"}]}
    assert got["steps"] == [{"name": "list_money_to_collect", "ok": True}, {"name": "list_bills_to_pay", "ok": True}]
    assert "₹45,500.00" in sarvam.sent[0]["output"] and not sarvam.sent[0]["isError"]
    assert "Only one person can approve here" in sarvam.asked[0]
    assert sarvam.deleted == ["s1"], "the conversation is not left with Sarvam"
    assert world.container.spend.spent - before == 250_000, "₹0.25: a little more than such a question costs"
    shown = await owner.ok("get", "/assistant/looks")
    assert shown["can_look"] and [i["id"] for i in shown["items"]] == [got["id"]]


async def test_the_agent_is_made_once_on_a_sarvam_model_with_nothing_switched_on(world, sarvam) -> None:
    owner = await with_invoice(world)
    for _ in range(2):
        sarvam.script = [[("get_cash_position", {})], said("All fine.")]
        assert (await ask(owner))["status"] == "done"
    assert len(sarvam.agents) == 1 and sarvam.deployed == 1
    settings = sarvam.agents[0]["settings"]
    assert settings["model"] == "sarvam-105b" and set(settings["builtin_tools"]) == set(managed_agent.BUILT_IN) and not any(settings["builtin_tools"].values())
    managed_agent._ids.clear()  # another server, or the same one after a restart, in an account with many other agents
    sarvam.agents[:0] = [{"id": f"other{i}", "name": f"other-{i}"} for i in range(60)]
    sarvam.script = [[("get_cash_position", {})], said("All fine.")]
    await ask(owner)
    assert len(sarvam.agents) == 61, "it found its own agent on the second page"


@pytest.mark.security
async def test_the_agent_has_nothing_that_changes_anything() -> None:
    assert not [n for n in looks.FUNCTIONS if mcp.TOOLS[n].writes]
    assert "entity_id" not in json.dumps(looks.agent().functions)
    assert len(json.dumps(looks.agent().functions)) < 64_000


@pytest.mark.security
async def test_a_tool_outside_the_list_or_the_role_is_refused(world, sarvam) -> None:
    owner = await with_invoice(world)
    sarvam.script = [[("create_capture_draft", {"text": "pay 5000"}), ("remind_approver", {}), ("rm -rf", {}), ("get_profit_and_loss", {"date_from": "x"})],
                     said("Nothing needs you today.")]
    got = await ask(owner)
    assert all(r["isError"] for r in sarvam.sent) and len(sarvam.sent) == 4
    assert got["status"] == "failed" and got["problem"] == "nothing_read", "no fact was read, so 'nothing needs you' is not shown"
    assert world.sql("SELECT count(*) FROM capture_drafts WHERE org_id = %s", (owner.org_id,))[0][0] == 0
    approver = await world.member(owner, "employee")
    assert (await approver.post("/assistant/looks", {"question": "What needs me?"})).status_code == 403
    assert (await approver.ok("get", "/assistant/looks"))["can_look"] is False


@pytest.mark.security
async def test_a_role_without_the_books_cannot_get_them_through_the_agent(world, sarvam, monkeypatch) -> None:
    owner = await with_invoice(world)
    clerk = await world.member(owner, "accountant")
    await world.member(owner, "finance_manager")
    real = mcp.Tool.allowed
    monkeypatch.setattr(mcp.Tool, "allowed", lambda t, p: t.name != "get_cash_position" and real(t, p))
    sarvam.script = [[("get_cash_position", {}), ("list_money_to_collect", {})], said("Globex owes ₹45,500.00.")]
    got = await ask(clerk)
    assert [r["isError"] for r in sarvam.sent] == [True, False] and got["steps"][0] == {"name": "get_cash_position", "ok": False}
    assert "get_cash_position" not in sarvam.asked[0] and "This is a team" in sarvam.asked[0]


@pytest.mark.security
async def test_questions_are_private_to_the_person_and_the_workspace(world, sarvam) -> None:
    owner, stranger = await with_invoice(world), await world.founder("Other Co")
    mate = await world.member(owner, "accountant")
    sarvam.script = [[("list_money_to_collect", {})], said("Globex owes ₹45,500.00.")]
    got = await ask(owner)
    for other in (mate, stranger):
        assert (await other.get(f"/assistant/looks/{got['id']}")).status_code == 404
        assert (await other.delete(f"/assistant/looks/{got['id']}")).status_code == 404
        assert (await other.ok("get", "/assistant/looks"))["items"] == []
    sarvam.script = [[("list_money_to_collect", {})], said("Nobody owes you.")]
    await ask(stranger)
    assert "Globex" not in sarvam.sent[-1]["output"]
    await owner.ok("delete", f"/assistant/looks/{got['id']}", status=204)
    assert (await owner.ok("get", "/assistant/looks"))["items"] == []


@pytest.mark.adversarial
async def test_invented_figures_are_left_out(world, sarvam) -> None:
    owner = await with_invoice(world)
    sarvam.script = [[("list_money_to_collect", {})], said("You are owed ₹99,000.00.", ("Ask Globex for ₹45,500.00", "Unpaid."), ("Pay ₹12 lakh", "Now."))]
    got = await ask(owner)
    assert got["answer"]["summary"] == "" and got["answer"]["left_out"] == 2
    assert [p["title"] for p in got["answer"]["points"]] == ["Ask Globex for ₹45,500.00"]
    sarvam.script = [[("list_money_to_collect", {})], said("You are owed ₹99,000.00.")]
    assert (await ask(owner))["problem"] == "figures_did_not_match"


@pytest.mark.parametrize(("text", "fine"), [
    ("Globex owes ₹45,500.00", True), ("Globex owes Rs 45,500", True), ("about ₹45.5 thousand", True), ("₹46 thousand", False),
    ("due 20 Dec 2026", True), ("due 20 Dec", True), ("due Dec 20, 2026", True), ("due 2026-12-20", True), ("due 21 Dec 2026", False),
    ("due 20 Dec 2025", False), ("due December 25", False), ("today, 27 Dec 2026", True), ("bill 104522 is late", True), ("bill 104523 is late", False),
    ("₹104522", False), ("बकाया ₹45,500.00 है", True), ("20 दिसंबर 2026 को", True), ("20 दिसम्बर को", True), ("21 दिसंबर को", False), ("3 invoices, 7 days late", True),
])
async def test_what_counts_as_a_known_figure(text: str, fine: bool) -> None:
    facts = [{"items": [{"customer_name": {"untrusted_text": "Globex"}, "number": {"untrusted_text": "104522"}, "due_date": "2026-12-20",
                         "outstanding_minor": mcp.money(4_550_000)}]}]
    answer, problem = looks.checked({"summary": text, "points": []}, facts, today=date(2026, 12, 27))
    assert (answer is not None) is fine, (answer, problem)


@pytest.mark.parametrize(("output"), [{"summary": 5, "points": "x"}, {"summary": "", "points": [None, {"title": ""}]}, {}])
async def test_a_misshapen_answer_never_crashes(output: dict[str, Any]) -> None:
    looks.checked(output, [{"a": 1}], today=today_ist())


@pytest.mark.parametrize(("step", "why"), [
    (httpx.Response(500, json={"error": {"code": "CHAT_INTERNAL"}}), "CHAT_INTERNAL"), ({"type": "error", "errorText": "x"}, "agent_failed"),
    ({"type": "data-turn-limit"}, "turn_limit"), ({"type": "text-delta", "delta": " "}, "no_answer")])
async def test_every_failure_ends_the_question_and_clears_up(world, sarvam, step, why) -> None:
    owner = await with_invoice(world)
    before = world.container.spend.spent
    sarvam.script = [step]
    got = await ask(owner)
    assert (got["status"], got["problem"], got["answer"]) == ("failed", why, None)
    assert sarvam.deleted == ["s1"] and world.container.spend.spent > before, "an unknown cost is counted, not ignored"


async def test_an_agent_that_never_stops_asking_is_stopped(world, sarvam) -> None:
    owner = await with_invoice(world)
    sarvam.script = [[("get_cash_position", {})]] * 20
    assert (await ask(owner))["problem"] == "turn_limit" and len(sarvam.sent) <= managed_agent.MAX_ROUNDS


async def test_an_agent_deleted_at_sarvam_is_made_again(world, sarvam) -> None:
    owner = await with_invoice(world)
    sarvam.script = [[("get_cash_position", {})], said("Fine.")]
    await ask(owner)
    sarvam.agents.clear()
    sarvam.refuse_conversations = [404]
    sarvam.script = [[("get_cash_position", {})], said("Fine.")]
    assert (await ask(owner))["status"] == "done" and len(sarvam.agents) == 1


async def test_one_at_a_time_a_daily_limit_and_a_stuck_one_is_closed(world, sarvam, monkeypatch) -> None:
    owner = await with_invoice(world)
    world.sql("INSERT INTO agent_looks (org_id, created_by, question) VALUES (%s, %s, 'old')", (owner.org_id, owner.user_id))
    assert (await owner.post("/assistant/looks", {"question": "And now?"})).json()["error"]["code"] == "look_running"
    world.sql("UPDATE agent_looks SET created_at = now() - interval '10 minutes' WHERE org_id = %s", (owner.org_id,))
    assert (await owner.ok("get", "/assistant/looks"))["items"][0]["problem"] == "stopped"
    monkeypatch.setattr(looks, "A_DAY", 1)
    sarvam.script = [[("get_cash_position", {})], said("Fine.")]
    got = await ask(owner)
    await owner.ok("delete", f"/assistant/looks/{got['id']}", status=204)
    r = await owner.post("/assistant/looks", {"question": "Again?"})
    assert r.status_code == 429 and r.json()["error"]["code"] == "looks_used_up", "deleting a question does not give it back"


async def test_nothing_is_sent_when_the_credits_are_used_up_or_there_is_no_key(world, sarvam, monkeypatch) -> None:
    owner = await with_invoice(world)
    monkeypatch.setattr(type(world.container.spend), "paused", property(lambda self: True))
    assert (await owner.post("/assistant/looks", {"question": "What needs me?"})).json()["error"]["code"] == "look_off"
    monkeypatch.setattr(type(world.container.spend), "paused", property(lambda self: False))
    monkeypatch.setattr(world.container.settings, "sarvam_api_key", None)
    assert (await owner.ok("get", "/assistant/looks"))["can_look"] is False
    assert sarvam.asked == []


async def test_the_cash_plan_tool_gives_amounts_the_checker_knows(world, sarvam) -> None:
    owner = await with_invoice(world)
    end = today_ist() + timedelta(days=30)
    sarvam.script = [[("get_cash_plan", {"days": 30})], said(f"You have enough until {end:%d %b %Y}.")]
    got = await ask(owner, "Will my money last?")
    assert got["status"] == "done" and got["steps"] == [{"name": "get_cash_plan", "ok": True}], (got, sarvam.sent)


@pytest.mark.parametrize(("question", "language"), [("आज मुझे क्या करना है?", "Hindi, in Devanagari"), ("আজ আমার কী করা দরকার?", "Bengali"),
                                                    ("What needs me today?", "the language and script of the question")])
async def test_the_answer_language_is_named(world, sarvam, question, language) -> None:
    sarvam.script = [[("get_cash_position", {})], said("ok")]
    await ask(await world.founder(), question)
    assert f"Write the answer in {language}." in sarvam.asked[0]


async def test_loose_words_are_never_shown_and_it_is_reminded_once(world, sarvam) -> None:
    owner = await with_invoice(world)
    loose = {"type": "text-delta", "delta": "Globex owes ₹45,500.00. The user has already seen this."}
    sarvam.script = [[("list_money_to_collect", {})], loose, said("Globex owes ₹45,500.00.")]
    assert (await ask(owner))["answer"]["summary"] == "Globex owes ₹45,500.00."
    assert "Call give_answer now" in sarvam.asked[-1]
    sarvam.script = [[("list_money_to_collect", {})], loose, loose]
    got = await ask(owner)
    assert got["status"] == "failed" and got["problem"] == "no_answer" and "already seen" not in json.dumps(got)
