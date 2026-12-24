"""`propose_journal`: a workflow may propose, never post. A person decides, through the normal path."""

from __future__ import annotations

import pytest

from tests.platform.support import definition, emit, run_all, runs, steps, workflow

PROPOSE = {"id": "propose", "action": "propose_journal",
           "with": {"narration": "Accrual for {{ event.payload.thing_id }}",
                    "lines": [{"account": "rent_expense", "debit_minor": 250_000},
                              {"account": "bank_primary", "credit_minor": 250_000}]}}


def _posted(world, org_id) -> int:
    return world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND narration LIKE 'Accrual for%%'",
                     (org_id,))[0][0]


@pytest.mark.security
async def test_solo_workspace_proposal_waits_for_explicit_confirmation(world):
    founder = await world.founder()
    wf = await workflow(founder, definition(steps=[PROPOSE]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "march"})
    await run_all(world)
    [(run_id, status, _, _)] = runs(world, wf["id"])
    assert status == "awaiting_confirmation"
    assert steps(world, run_id)["propose"][0] == "awaiting_confirmation"
    # The approval engine's solo rule would have self-approved and posted on the spot: nothing reached it.
    assert _posted(world, founder.org_id) == 0
    assert world.sql("SELECT count(*) FROM approval_requests WHERE org_id = %s AND subject_type = 'journal'",
                     (founder.org_id,))[0][0] == 0
    [proposal] = (await founder.ok("get", "/platform/proposals", params={"status": "awaiting_confirmation"}))["items"]
    assert proposal["amount_minor"] == 250_000 and proposal["approval_request_id"] is None

    confirmed = await founder.ok("post", f"/platform/proposals/{proposal['id']}/confirm")
    assert confirmed["status"] == "submitted" and confirmed["approval_request_id"]
    request = world.sql("SELECT status, submitted_by FROM approval_requests WHERE id = %s",
                        (confirmed["approval_request_id"],))[0]
    assert request == ("approved", founder.user_id)  # the person, not the workflow, is the maker
    entry = world.sql("SELECT approval_request_id FROM journal_entries WHERE org_id = %s AND narration = 'Accrual for march'",
                      (founder.org_id,))
    assert [str(e[0]) for e in entry] == [confirmed["approval_request_id"]]
    assert runs(world, wf["id"])[0][1] == "succeeded"
    again = await founder.post(f"/platform/proposals/{proposal['id']}/confirm")
    assert again.status_code == 409


async def test_solo_proposal_can_be_declined(world):
    founder = await world.founder()
    wf = await workflow(founder, definition(steps=[PROPOSE]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "april"})
    await run_all(world)
    [proposal] = (await founder.ok("get", "/platform/proposals"))["items"]
    declined = await founder.ok("post", f"/platform/proposals/{proposal['id']}/decline", {"reason": "not needed"})
    assert declined["status"] == "declined"
    assert runs(world, wf["id"])[0][1] == "failed"
    assert _posted(world, founder.org_id) == 0


@pytest.mark.security
async def test_team_workspace_proposal_enters_the_approval_queue_and_is_not_posted(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    wf = await workflow(founder, definition(steps=[PROPOSE]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "may"})
    await run_all(world)
    [(run_id, status, _, _)] = runs(world, wf["id"])
    assert status == "succeeded"
    output = (await founder.ok("get", f"/platform/runs/{run_id}"))["steps"][0]["output"]
    assert output["status"] == "pending_approval"
    assert _posted(world, founder.org_id) == 0
    request_id = output["approval_request_id"]
    assert world.sql("SELECT status FROM approval_requests WHERE id = %s", (request_id,)) == [("pending",)]
    # It is decided like any other journal: by a different person, through /approvals.
    inbox = (await cfo.ok("get", "/approvals"))["items"]
    assert request_id in [i["id"] for i in inbox]
    await cfo.ok("post", f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert _posted(world, founder.org_id) == 1


@pytest.mark.security
async def test_a_proposal_cannot_be_confirmed_with_an_api_key(world, api_key):
    founder = await world.founder()
    await workflow(founder, definition(steps=[PROPOSE]))
    await emit(world, founder.org_id, "test.thing_happened", {"thing_id": "june"})
    await run_all(world)
    [proposal] = (await founder.ok("get", "/platform/proposals"))["items"]
    key = await api_key(founder, ["platform.workflows.read", "ledger.journal.create"])
    r = await founder.client.post(f"/api/v1/platform/proposals/{proposal['id']}/confirm",
                                  headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "session_required"
    assert _posted(world, founder.org_id) == 0
