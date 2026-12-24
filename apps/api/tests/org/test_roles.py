"""Custom roles: catalogue-only permissions, no escalation past the editor, instant effect."""

from __future__ import annotations

import pytest

from tests.org.util import age_step_up, audit_actions, error_code, invite

pytestmark = pytest.mark.security


async def test_permission_catalogue_and_role_listing(world):
    founder = await world.founder()
    clerk = await world.member(founder, "accountant", "Asha Clerk")

    catalogue = await founder.ok("get", "/org/permissions")
    modules = {m["module"]: m for m in catalogue["modules"]}
    assert {"org", "approvals", "ledger", "payroll", "trust"} <= set(modules)
    keys = [p["key"] for m in catalogue["modules"] for p in m["permissions"]]
    assert len(keys) == catalogue["total"] == len(set(keys)) and "*" not in keys
    assert all(p["held"] for m in catalogue["modules"] for p in m["permissions"])   # the owner holds everything
    mine = {p["key"]: p["held"] for m in (await clerk.ok("get", "/org/permissions"))["modules"] for p in m["permissions"]}
    assert mine["ledger.journal.create"] is True and mine["org.roles.manage"] is False

    roles = (await founder.ok("get", "/org/roles"))["items"]
    assert [r["key"] for r in roles] == ["owner", "admin", "finance_manager", "accountant", "approver", "employee", "auditor"]
    by_key = {r["key"]: r for r in roles}
    assert by_key["owner"]["member_count"] == 1 and by_key["accountant"]["member_count"] == 1
    assert by_key["owner"]["permissions"] == ["*"] and by_key["owner"]["grants_approval"] is True
    assert by_key["accountant"]["grants_approval"] is False and all(r["is_system"] and not r["editable"] for r in roles)
    # What the caller could assign: the clerk nothing, the owner everything.
    assert not any(r["assignable"] for r in (await clerk.ok("get", "/org/roles"))["items"])
    assert all(r["assignable"] for r in roles)


async def test_custom_role_cannot_escalate_beyond_its_editor(world):
    founder = await world.founder()

    for bad in (["*"], ["ledger.*"], ["ledger.read", "made.up.permission"]):
        r = await founder.post("/org/roles", {"name": "Sneaky", "permissions": bad})
        assert r.status_code == 422 and error_code(r) == "unknown_permission", bad
    assert (await founder.post("/org/roles", {"name": "Empty", "permissions": []})).status_code == 422

    billing = await founder.ok("post", "/org/roles", {
        "name": "Billing clerk", "description": "Raises bills only",
        "permissions": ["commerce.read", "commerce.bills.manage", "commerce.read"]}, status=201)
    assert billing["key"] == "billing_clerk" and billing["permissions"] == ["commerce.bills.manage", "commerce.read"]
    assert billing["is_system"] is False and billing["editable"] is True and billing["member_count"] == 0
    twin = await founder.ok("post", "/org/roles", {"name": "Billing clerk", "permissions": ["commerce.read"]}, status=201)
    assert twin["key"] == "billing_clerk_2"
    clash = await founder.post("/org/roles", {"name": "X1", "key": "admin", "permissions": ["org.read"]})
    assert clash.status_code == 409 and error_code(clash) == "role_key_in_use"

    # A delegated role administrator: may manage roles, holds little else.
    keeper = await founder.ok("post", "/org/roles", {
        "name": "Role keeper", "permissions": ["org.read", "org.roles.manage", "org.members.manage", "ledger.read"]},
        status=201)
    rita = await world.member(founder, keeper["key"], "Rita Rolekeeper")

    grab = await rita.post("/org/roles", {"name": "Shadow admin", "permissions": ["ledger.read", "approvals.decide",
                                                                                 "ledger.journal.create"]})
    assert grab.status_code == 403 and error_code(grab) == "privilege_escalation"
    assert grab.json()["error"]["details"]["permissions"] == ["approvals.decide", "ledger.journal.create"]
    # Cannot widen her own role, nor touch a role that already holds more than she does.
    widen = await rita.patch(f"/org/roles/{keeper['id']}", {"permissions": ["org.read", "org.roles.manage", "trust.manage"]})
    assert widen.status_code == 403 and error_code(widen) == "privilege_escalation"
    meddle = await rita.patch(f"/org/roles/{billing['id']}", {"permissions": ["org.read"]})
    assert meddle.status_code == 403 and error_code(meddle) == "insufficient_authority"
    assert (await rita.delete(f"/org/roles/{billing['id']}")).status_code == 403
    # ... nor assign a stronger role to a friend, nor to herself.
    friend = await world.member(founder, twin["key"], "Fay Friend")
    assert (await rita.put(f"/org/members/{friend.user_id}/role", {"role_key": "admin"})).status_code == 403
    assert (await rita.put(f"/org/members/{rita.user_id}/role", {"role_key": "admin"})).status_code == 403
    # Within her own reach she is free to work.
    reader = await rita.ok("post", "/org/roles", {"name": "Ledger reader", "permissions": ["ledger.read"]}, status=201)
    renamed = await rita.ok("patch", f"/org/roles/{reader['id']}", {"name": "Books (read only)", "description": None})
    assert renamed["name"] == "Books (read only)" and renamed["key"] == "ledger_reader"
    assert world.sql("SELECT array_agg(permission ORDER BY permission) FROM role_permissions WHERE role_id = %s",
                     (keeper["id"],))[0][0] == ["ledger.read", "org.members.manage", "org.read", "org.roles.manage"]

    # System roles are immutable for everyone.
    system_role = next(r for r in (await founder.ok("get", "/org/roles"))["items"] if r["key"] == "employee")
    for attempt in (founder.patch(f"/org/roles/{system_role['id']}", {"permissions": ["org.read"]}),
                    founder.delete(f"/org/roles/{system_role['id']}")):
        r = await attempt
        assert r.status_code == 403 and error_code(r) == "system_role_immutable"

    # Role edits need a fresh authenticator code; members without the permission get nowhere.
    age_step_up(world, founder)
    for attempt in (founder.post("/org/roles", {"name": "Later", "permissions": ["org.read"]}),
                    founder.patch(f"/org/roles/{billing['id']}", {"name": "Later"}),
                    founder.delete(f"/org/roles/{billing['id']}")):
        r = await attempt
        assert r.status_code == 403 and error_code(r) == "step_up_required"
    assert (await friend.post("/org/roles", {"name": "Mine", "permissions": ["commerce.read"]})).status_code == 403


async def test_role_permission_changes_apply_on_the_members_next_request(world):
    founder = await world.founder()
    role = await founder.ok("post", "/org/roles", {"name": "Billing clerk", "permissions": ["commerce.read"]}, status=201)
    clerk = await world.member(founder, role["key"], "Bela Billing")

    assert (await clerk.get("/ledger/accounts")).status_code == 403
    widened = await founder.ok("patch", f"/org/roles/{role['id']}", {"permissions": ["commerce.read", "ledger.read"]})
    assert widened["permissions"] == ["commerce.read", "ledger.read"] and widened["member_count"] == 1
    assert (await clerk.get("/ledger/accounts")).status_code == 200      # same session, no re-login
    assert "ledger.read" in (await clerk.ok("get", "/auth/session"))["permissions"]
    await founder.ok("patch", f"/org/roles/{role['id']}", {"permissions": ["commerce.read"]})
    assert (await clerk.get("/ledger/accounts")).status_code == 403

    # Giving the role approval power makes the workspace a team; taking it away hands approvals back.
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    await founder.ok("patch", f"/org/roles/{role['id']}", {"permissions": ["approvals.read", "approvals.decide"]})
    assert (await founder.ok("get", "/org"))["mode"] == "team"
    await founder.ok("post", "/approval-policies", {
        "name": "Clerk checks journals", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "user", "ref": str(clerk.user_id)}]}]}, status=201)
    proposal = await founder.journal([{"account": "rent_expense", "debit_minor": 100_00},
                                      {"account": "bank_primary", "credit_minor": 100_00}])
    rid = proposal["approval_request_id"]
    assert proposal["status"] == "pending"
    assert world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (rid,))[0][0] == [clerk.user_id]
    await founder.ok("patch", f"/org/roles/{role['id']}", {"permissions": ["approvals.read"]})
    assert (await clerk.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})).status_code == 403
    assert clerk.user_id not in world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s", (rid,))[0][0]
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    detail = world.sql("SELECT detail FROM audit_log WHERE org_id = %s AND action = 'org.role_updated' ORDER BY seq DESC LIMIT 1",
                       (founder.org_id,))[0][0]
    assert detail["removed"] == ["approvals.decide"] and detail["added"] == [] and detail["approvals_rerouted"] == 1


async def test_roles_in_use_cannot_be_deleted_and_history_is_retired_not_erased(world):
    founder = await world.founder()
    role = await founder.ok("post", "/org/roles", {"name": "Temp staff", "permissions": ["org.read"]}, status=201)
    temp = await world.member(founder, role["key"], "Tara Temp")

    held = await founder.delete(f"/org/roles/{role['id']}")
    assert held.status_code == 409 and error_code(held) == "role_in_use" and held.json()["error"]["details"] == {"members": 1}

    # A pending invitation also counts as "in use".
    spare = await founder.ok("post", "/org/roles", {"name": "Spare", "permissions": ["org.read"]}, status=201)
    invitee = await world.user("Ina Invitee")
    invitation, _ = await invite(world, founder, invitee.email, spare["key"])
    offered = await founder.delete(f"/org/roles/{spare['id']}")
    assert offered.status_code == 409 and offered.json()["error"]["details"] == {"invitations": 1}
    assert (await founder.delete(f"/org/invitations/{invitation['id']}")).status_code == 204
    # Only history points at it now: it is retired — gone from lists, powerless, key free again.
    assert (await founder.delete(f"/org/roles/{spare['id']}")).status_code == 204
    assert spare["key"] not in [r["key"] for r in (await founder.ok("get", "/org/roles"))["items"]]
    assert (await founder.get(f"/org/roles/{spare['id']}")).status_code == 404
    retired = world.sql("SELECT archived_at IS NOT NULL, key, (SELECT count(*) FROM role_permissions WHERE role_id = r.id) "
                        "FROM roles r WHERE id = %s", (spare["id"],))[0]
    assert retired[0] is True and retired[1] != spare["key"] and retired[2] == 0
    reused = await founder.ok("post", "/org/roles", {"name": "Spare", "key": spare["key"], "permissions": ["org.read"]},
                              status=201)
    assert reused["id"] != spare["id"]
    gone = await founder.post("/org/invitations", {"email": invitee.email, "role_key": retired[1]})
    assert gone.status_code == 422 and error_code(gone) == "unknown_role"

    # Once nobody holds it and nothing references it, a role is deleted outright.
    await founder.ok("put", f"/org/members/{temp.user_id}/role", {"role_key": "employee"})
    assert (await founder.delete(f"/org/roles/{role['id']}")).status_code == 204
    assert world.sql("SELECT count(*) FROM roles WHERE id = %s", (role["id"],))[0][0] == 0
    actions = audit_actions(world, founder)
    assert actions.count("org.role_created") == 3 and actions.count("org.role_deleted") == 2
