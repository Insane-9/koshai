"""Workflow documents: validation, cross-workflow loops, step-up, the API surface."""

from __future__ import annotations

import pytest

from tests.platform.support import NOTIFY_OWNER, definition, workflow


def _notify(step_id: str, needs: list[str] | None = None) -> dict:
    return {**NOTIFY_OWNER, "id": step_id, "needs": needs or []}


async def _problems(actor, defn) -> tuple[str, set[str]]:
    r = await actor.post("/platform/workflows/validate", {"definition": defn})
    assert r.status_code == 422, r.text
    error = r.json()["error"]
    return error["code"], {p["code"] for p in error["details"]["problems"]}


async def test_invalid_documents_are_rejected_with_problems(world):
    founder = await world.founder()
    # A loop inside the step graph.
    code, problems = await _problems(founder, definition(steps=[_notify("a", ["b"]), _notify("b", ["a"])]))
    assert "cycle" in problems
    # A dependency on a step that does not exist, and a template reading a step it does not follow.
    code, problems = await _problems(founder, definition(steps=[_notify("a", ["ghost"])]))
    assert "dangling_reference" in problems
    reads_unknown = {**NOTIFY_OWNER, "with": {**NOTIFY_OWNER["with"], "title": "{{ steps.nope.output.recipients }}"}}
    code, problems = await _problems(founder, definition(steps=[reads_unknown]))
    assert "dangling_reference" in problems
    # Actions outside the catalogue — the privileged ones simply do not exist.
    for action in ("approve", "post_journal", "pay_vendor", "update_bank_details", "grant_role"):
        code, problems = await _problems(founder, definition(steps=[{"id": "x", "action": action, "with": {}}]))
        assert code == "unknown_action" and problems == {"unknown_action"}
    # More than 25 steps.
    many = [_notify("s0")] + [_notify(f"s{i}", [f"s{i - 1}"]) for i in range(1, 26)]
    code, problems = await _problems(founder, definition(steps=many))
    assert problems == {"too_many_steps"}
    # Nothing invalid was stored.
    assert world.sql("SELECT count(*) FROM platform_workflows WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    r = await founder.post("/platform/workflows", {"name": "bad", "definition": definition(steps=[_notify("a", ["a"])])})
    assert r.status_code == 422


async def test_valid_document_round_trip_and_rendering(world):
    founder = await world.founder()
    defn = definition("ledger.entry_posted", where='event.payload.source_type == "bill" and event.payload.total_minor > 5000000')
    checked = await founder.ok("post", "/platform/workflows/validate", {"definition": defn})
    assert checked["rendering"]["summary"] == "When a bill above ₹50,000.00 is posted → notify you"
    wf = await workflow(founder, defn, name="Big bills", enable=False)
    assert wf["status"] == "draft" and wf["current_version"] == 1
    listed = await founder.ok("get", "/platform/workflows")
    assert [w["id"] for w in listed["items"]] == [wf["id"]] and listed["total"] == 1
    changed = await founder.ok("patch", f"/platform/workflows/{wf['id']}",
                               {"definition": definition("ledger.entry_posted")})
    assert changed["current_version"] == 2
    versions = await founder.ok("get", f"/platform/workflows/{wf['id']}/versions")
    assert [v["version"] for v in versions["items"]] == [2, 1]
    v1 = await founder.ok("get", f"/platform/workflows/{wf['id']}/versions/1")
    assert v1["definition"]["trigger"]["where"]
    sim = await founder.ok("post", f"/platform/workflows/{wf['id']}/dry-run",
                           {"sample": {"payload": {"total_minor": 1, "source_type": "bill"}}})
    assert sim["matches"] is True and sim["side_effects"] == "none" and sim["steps"][0]["would_run"] is True
    catalogue = await founder.ok("get", "/platform/catalogue")
    names = {a["name"] for a in catalogue["actions"]}
    assert "propose_journal" in names and not names & {"approve", "post_journal", "pay", "transfer"}
    assert any(e["type"] == "ledger.entry_posted" for e in catalogue["events"])
    archived = await founder.ok("post", f"/platform/workflows/{wf['id']}/archive")
    assert archived["status"] == "archived"
    assert (await founder.ok("get", "/platform/workflows"))["total"] == 0


async def test_two_workflows_that_trigger_each_other_cannot_both_be_enabled(world):
    founder = await world.founder()
    tag = {"id": "tag", "action": "add_tag",
           "with": {"subject_type": "workflow", "subject_id": "{{ event.payload.workflow_id }}", "tag": "seen"}}
    # A: tag added → notify (emits notification_sent).  B: notification sent → add tag (emits tag_added).
    a = await workflow(founder, definition("platform.tag_added"), name="A")
    b = await workflow(founder, definition("platform.notification_sent", [tag]), name="B", enable=False)
    r = await founder.post(f"/platform/workflows/{b['id']}/enable")
    assert r.status_code == 409 and r.json()["error"]["code"] == "workflow_cycle"
    assert [n["name"] for n in r.json()["error"]["details"]["cycle"]] == ["B", "A"]
    assert (await founder.ok("get", f"/platform/workflows/{b['id']}"))["status"] == "draft"
    # Once A is disabled, B is fine.
    await founder.ok("post", f"/platform/workflows/{a['id']}/disable")
    assert (await founder.ok("post", f"/platform/workflows/{b['id']}/enable"))["status"] == "enabled"
    # A workflow that triggers itself is a loop on its own.
    loop = await workflow(founder, definition("platform.tag_added", [tag]), name="Self", enable=False)
    r = await founder.post(f"/platform/workflows/{loop['id']}/enable")
    assert r.status_code == 409 and r.json()["error"]["code"] == "workflow_cycle"


@pytest.mark.security
async def test_enabling_needs_step_up_and_the_right_role(world):
    founder = await world.founder()
    wf = await workflow(founder, definition(), enable=False)
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (founder.user_id,))
    r = await founder.post(f"/platform/workflows/{wf['id']}/enable")
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    assert (await founder.ok("post", f"/platform/workflows/{wf['id']}/enable"))["status"] == "enabled"
    audit = world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action = 'platform.workflow_enabled'",
                      (founder.org_id,))
    assert audit[0][0] == 1

    accountant = await world.member(founder, "accountant")
    assert (await accountant.ok("get", "/platform/workflows"))["total"] == 1  # may read
    r = await accountant.post("/platform/workflows", {"name": "x", "definition": definition()})
    assert r.status_code == 403
    r = await accountant.post(f"/platform/workflows/{wf['id']}/disable")
    assert r.status_code == 403


@pytest.mark.security
async def test_workflows_are_invisible_to_other_workspaces(world):
    alice = await world.founder()
    bob = await world.founder()
    wf = await workflow(alice, definition(), enable=False)
    assert (await bob.ok("get", "/platform/workflows"))["total"] == 0
    assert (await bob.get(f"/platform/workflows/{wf['id']}")).status_code == 404
    assert (await bob.post(f"/platform/workflows/{wf['id']}/enable")).status_code == 404
