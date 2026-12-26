"""Each teammate's own assistant (Sarvam Cowork): what it may see, whom it may nudge, and how it is switched off."""

from __future__ import annotations

from typing import Any

import pytest

from tests.commerce.helpers import customer, iline, invoice
from tests.helpers import cr, dr
from tests.platform.test_mcp import Mcp

pytestmark = pytest.mark.asyncio


async def connect(world: Any, actor: Any) -> Mcp:
    return Mcp(world, (await actor.ok("post", "/platform/assistant", status=201))["key"])


async def tools(client: Mcp) -> set[str]:
    return {t["name"] for t in (await client.rpc("tools/list"))[1]["result"]["tools"]}


async def team(world: Any) -> tuple[Any, Any, Any]:
    owner = await world.founder()
    clerk, manager = await world.member(owner, "accountant", "Ravi Clerk"), await world.member(owner, "finance_manager", "Meera Manager")
    await owner.ok("put", "/platform/assistant/teammates", {"allowed": True})
    return owner, clerk, manager


@pytest.mark.security
async def test_teammates_connect_only_after_the_owner_agrees_and_off_means_off(world) -> None:
    owner = await world.founder()
    clerk = await world.member(owner, "accountant")
    assert (await clerk.ok("get", "/platform/assistant"))["may_connect"] is False
    assert (await clerk.post("/platform/assistant")).json()["error"]["code"] == "assistants_off"
    assert (await clerk.put("/platform/assistant/teammates", {"allowed": True})).status_code == 403
    mine = await connect(world, owner)
    await owner.ok("put", "/platform/assistant/teammates", {"allowed": True})
    theirs = await connect(world, clerk)
    assert (await owner.ok("get", "/platform/assistant"))["connected_teammates"] == 1
    assert (await clerk.ok("get", "/platform/assistant"))["connected_teammates"] is None
    assert (await theirs.rpc("ping"))[0] == 200
    await owner.ok("put", "/platform/assistant/teammates", {"allowed": False})
    assert (await theirs.rpc("ping"))[0] == 401 and (await mine.rpc("ping"))[0] == 200


@pytest.mark.security
async def test_an_assistant_sees_what_its_person_sees_and_never_more(world) -> None:
    owner = await world.founder()
    staff, auditor = await world.member(owner, "employee"), await world.member(owner, "auditor", "Anu Auditor")
    await owner.ok("put", "/platform/assistant/teammates", {"allowed": True})
    assert await tools(await connect(world, staff)) == {"who_am_i", "create_capture_draft"}
    assert (await auditor.post("/platform/assistant")).status_code == 403
    client = await connect(world, owner)
    assert not {t for t in await tools(client) if any(w in t for w in ("approve_", "decide", "post_", "pay_"))}
    headers = {"Authorization": f"Bearer {client.key}"}
    for method, path in (("post", "/platform/assistant"), ("get", "/platform/assistant"), ("delete", "/platform/assistant")):
        r = await client.client.request(method, f"/api/v1{path}", headers=headers)
        assert r.status_code in (401, 403), path


@pytest.mark.security
async def test_connecting_needs_the_authenticator_and_replaces_the_old_key(world) -> None:
    owner = await world.founder()
    first = await connect(world, owner)
    second = await connect(world, owner)
    assert (await first.rpc("ping"))[0] == 401 and (await second.rpc("ping"))[0] == 200
    shown = await owner.ok("get", "/platform/assistant")
    assert shown["key"]["prefix"] in second.key and second.key not in str(shown) and shown["address"].endswith("/api/v1/mcp")
    await owner.ok("delete", "/platform/assistant", status=204)
    assert (await second.rpc("ping"))[0] == 401 and (await owner.ok("get", "/platform/assistant"))["key"] is None
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s", (owner.user_id,))
    assert (await owner.post("/platform/assistant")).json()["error"]["code"] == "step_up_required"


async def test_it_knows_who_is_holding_what_and_reminds_them_once_a_day(world) -> None:
    owner, clerk, manager = await team(world)
    await clerk.ok("post", "/ledger/journals", {"entry_date": world.sql("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date::text")[0][0],
                                                "narration": "Office rent", "lines": [dr("rent_expense", 9000), cr("bank_primary", 9000)]})
    client = await connect(world, clerk)
    me = (await client.call("who_am_i"))["structuredContent"]
    assert me["mode"] == "team" and me["people"] == 3 and me["role"] == "accountant"
    item = (await client.call("list_pending_approvals"))["structuredContent"]["items"][0]
    assert item["awaiting_you"] is False and item["days_waiting"] == 0 and item["open_in_koshai"].endswith(f"/approvals/{item['id']}")
    assert {x["untrusted_text"] for x in item["waiting_on"]} == {"Meera Manager", "Asha Founder"}
    sent = (await client.call("remind_approver", request_id=item["id"], note="Landlord calls  tomorrow"))["structuredContent"]
    assert len(sent["reminded"]) == 2
    for who in (owner, manager):
        note = next(n for n in (await who.ok("get", "/notifications"))["items"] if n["kind"] == "approval.reminder")
        assert "Ravi Clerk is waiting" in note["title"] and note["body"].endswith("Landlord calls tomorrow")
    again = await client.call("remind_approver", request_id=item["id"])
    assert again["isError"] and again["structuredContent"]["error"]["code"] == "already_reminded"
    assert (await clerk.post(f"/approvals/{item['id']}/remind", {})).status_code == 409, "the button and the assistant share one limit"
    detail = await manager.ok("get", f"/approvals/{item['id']}")
    await manager.ok("post", f"/approvals/{item['id']}/decide", {"decision": "approve", "version": detail["version"], "comment": "Seen the lease"})
    done = (await client.call("get_approval", request_id=item["id"]))["structuredContent"]
    assert done["status"] == "approved" and done["waiting_on"] == [] and done["decisions"][0]["comment"] == {"untrusted_text": "Seen the lease"}
    assert (await client.call("remind_approver", request_id=item["id"]))["structuredContent"]["error"]["code"] == "already_resolved"


async def test_dues_and_month_end(world) -> None:
    owner = await world.founder()
    who = await customer(owner)
    await invoice(owner, who if isinstance(who, str) else who["id"], [iline(5000)])
    client = await connect(world, owner)
    assert (await client.call("who_am_i"))["structuredContent"]["mode"] == "solo"
    owed = (await client.call("list_money_to_collect"))["structuredContent"]
    assert owed["total_minor"]["minor"] == 500_000 and owed["count"] == 1 and owed["customers_said"] == []
    assert set(owed["items"][0]["customer_name"]) == {"untrusted_text"}
    assert (await client.call("list_bills_to_pay"))["structuredContent"]["count"] == 0
    month = (await client.call("get_month_end_checklist"))["structuredContent"]
    assert month["done"] + len(month["left"]) == month["of"] and month["open_in_koshai"].endswith("/ledger/close")
    assert (await client.call("get_month_end_checklist", month="1999-01"))["isError"]


@pytest.mark.security
async def test_another_workspace_cannot_be_reminded_or_read(world) -> None:
    _owner, clerk, _ = await team(world)
    await clerk.ok("post", "/ledger/journals", {"entry_date": world.sql("SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date::text")[0][0],
                                                "narration": "Private", "lines": [dr("rent_expense", 10), cr("bank_primary", 10)]})
    item = (await (await connect(world, clerk)).call("list_pending_approvals"))["structuredContent"]["items"][0]
    stranger = await connect(world, await world.founder())
    for tool in ("get_approval", "remind_approver"):
        assert (await stranger.call(tool, request_id=item["id"]))["structuredContent"]["error"]["code"] == "not_found"
