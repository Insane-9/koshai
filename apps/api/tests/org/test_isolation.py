"""Gate 4 for the org module: two workspaces share a database; neither can see, reference or
influence the other's entities, units, positions, people, roles, invitations or notifications."""

from __future__ import annotations

import psycopg
import pytest

from tests.org.util import default_entity, error_code, invite

pytestmark = pytest.mark.security

PAN = "AAACK1234F"


async def test_another_workspace_cannot_read_or_modify_org_objects(world):
    a = await world.founder("Alpha Secret Pvt Ltd")
    b = await world.founder("Bravo LLP")
    a_member = await world.member(a, "finance_manager", "Alpha Insider")

    a_entity = await a.ok("post", "/org/entities", {"name": "Alpha Holdings", "entity_type": "pvt_ltd", "pan": PAN},
                          status=201)
    a_node = await a.ok("post", "/org/nodes", {"kind": "department", "code": "ALPHA-ENG", "name": "Alpha Eng"}, status=201)
    a_seat = await a.ok("post", "/org/positions", {"title": "Alpha CFO", "holder_user_id": str(a_member.user_id)},
                        status=201)
    a_role = await a.ok("post", "/org/roles", {"name": "Alpha reader", "permissions": ["org.read"]}, status=201)
    outsider = await world.user("Ina Invitee")
    a_invitation, a_token = await invite(world, a, outsider.email, "accountant")
    a_notification = world.sql(
        "INSERT INTO notifications (org_id, user_id, kind, title) VALUES (%s, %s, 'test', 'Alpha eyes only') RETURNING id",
        (a.org_id, a.user_id))[0][0]
    a_broadcast = world.sql(
        "INSERT INTO notifications (org_id, audience_permission, kind, title) VALUES (%s, 'org.read', 'test', 'Alpha all') "
        "RETURNING id", (a.org_id,))[0][0]
    b_seat = await b.ok("post", "/org/positions", {"title": "Bravo seat"}, status=201)
    b_node = await b.ok("post", "/org/nodes", {"kind": "department", "code": "BRAVO", "name": "Bravo"}, status=201)

    eid, nid, sid, rid, uid = a_entity["id"], a_node["id"], a_seat["id"], a_role["id"], str(a_member.user_id)
    not_found = [
        ("get", f"/org/entities/{eid}", None), ("patch", f"/org/entities/{eid}", {"name": "Pwned"}),
        ("post", f"/org/entities/{eid}/pan/reveal", None), ("post", f"/org/entities/{eid}/archive", None),
        ("post", f"/org/entities/{eid}/restore", None), ("post", f"/org/entities/{eid}/make-default", None),
        ("post", f"/org/entities/{eid}/convert", {"name": "X", "entity_type": "llp", "books_start_date": "2030-01-01"}),
        ("get", f"/org/tree?entity_id={eid}", None),
        ("get", f"/org/nodes/{nid}", None), ("patch", f"/org/nodes/{nid}", {"name": "Pwned"}),
        ("post", f"/org/nodes/{nid}/move", {"parent_id": None}), ("post", f"/org/nodes/{nid}/lock", None),
        ("post", f"/org/nodes/{nid}/unlock", None), ("post", f"/org/nodes/{nid}/archive", None),
        ("post", f"/org/nodes/{nid}/restore", None),
        ("get", f"/org/positions/{sid}", None), ("patch", f"/org/positions/{sid}", {"title": "Pwned"}),
        ("put", f"/org/positions/{sid}/holder", {"user_id": str(b.user_id)}),
        ("delete", f"/org/positions/{sid}/holder", None), ("delete", f"/org/positions/{sid}", None),
        ("get", f"/org/members/{uid}", None), ("put", f"/org/members/{uid}/role", {"role_key": "employee"}),
        ("patch", f"/org/members/{uid}", {"approval_limit_minor": 0}), ("post", f"/org/members/{uid}/suspend", None),
        ("post", f"/org/members/{uid}/reactivate", None), ("delete", f"/org/members/{uid}", None),
        ("post", f"/org/members/{uid}/reset-mfa", None),
        ("get", f"/org/roles/{rid}", None), ("patch", f"/org/roles/{rid}", {"permissions": ["org.read", "org.manage"]}),
        ("delete", f"/org/roles/{rid}", None),
        ("delete", f"/org/invitations/{a_invitation['id']}", None),
        ("post", f"/org/invitations/{a_invitation['id']}/resend", None),
        ("post", f"/notifications/{a_notification}/read", None), ("post", f"/notifications/{a_broadcast}/read", None),
    ]
    for method, path, body in not_found:
        r = await (getattr(b, method)(path) if method in ("get", "delete") else getattr(b, method)(path, body))
        assert r.status_code == 404, f"{method.upper()} {path} -> {r.status_code}: {r.text[:300]}"
        assert "Alpha" not in r.text and PAN not in r.text

    # Pointing Bravo's own objects at Alpha's ids is a validation error, never a link.
    invalid = [
        ("post", "/org/nodes", {"kind": "team", "code": "X1", "name": "x", "parent_id": nid}, "invalid_parent"),
        ("post", "/org/nodes", {"kind": "team", "code": "X2", "name": "x", "entity_id": eid}, "invalid_entity"),
        ("post", f"/org/nodes/{b_node['id']}/move", {"parent_id": nid}, "invalid_parent"),
        ("patch", f"/org/nodes/{b_node['id']}", {"owner_user_id": uid}, "not_an_active_member"),
        ("post", "/org/positions", {"title": "x", "node_id": nid}, "invalid_node"),
        ("post", "/org/positions", {"title": "x", "reports_to_id": sid}, "invalid_manager"),
        ("post", "/org/positions", {"title": "x", "holder_user_id": uid}, "not_an_active_member"),
        ("patch", f"/org/positions/{b_seat['id']}", {"reports_to_id": sid}, "invalid_manager"),
        ("put", f"/org/positions/{b_seat['id']}/holder", {"user_id": uid}, "not_an_active_member"),
        ("patch", "/org", {"escalation_proxy_user_id": uid}, "proxy_not_active_member"),
        ("post", "/org/entities", {"name": "x", "entity_type": "llp", "parent_entity_id": eid}, "invalid_parent_entity"),
        ("post", "/org/invitations", {"email": "new-person@example.com", "role_key": "accountant", "entity_scope": [eid]},
         "invalid_entity_scope"),
        ("post", "/org/invitations", {"email": "new-person@example.com", "role_key": a_role["key"]}, "unknown_role"),
        ("patch", f"/org/members/{b.user_id}", {"entity_scope": [eid]}, None),
    ]
    for method, path, body, code in invalid:
        r = await getattr(b, method)(path, body)
        assert r.status_code in (403, 422), f"{method.upper()} {path} -> {r.status_code}: {r.text[:300]}"
        if code:
            assert error_code(r) == code, (path, r.text)
        assert "Alpha" not in r.text

    # Bravo's lists hold nothing of Alpha's.
    alpha_ids = {eid, nid, sid, rid, uid, str(a.user_id), a_invitation["id"], str(a_notification), str(a_broadcast)}
    for path in ("/org/entities?include_archived=true", "/org/tree?include_archived=true", "/org/nodes", "/org/positions",
                 "/org/chart", "/org/members?status=all", "/org/roles", "/org/invitations?status=all", "/notifications"):
        text = (await b.get(path)).text
        assert not any(i in text for i in alpha_ids), path
        assert "Alpha" not in text and outsider.email not in text, path
    assert (await b.ok("get", "/org"))["counts"] == {"members": 1, "suspended_members": 0, "entities": 1, "nodes": 1,
                                                     "positions": 1, "vacant_positions": 1}

    # Alpha is exactly as it was.
    assert (await a.ok("get", f"/org/entities/{eid}"))["name"] == "Alpha Holdings"
    assert (await a.ok("get", f"/org/nodes/{nid}"))["status"] == "active"
    assert (await a.ok("get", f"/org/positions/{sid}"))["holder"]["user_id"] == uid
    assert (await a.ok("get", f"/org/members/{uid}"))["status"] == "active"
    assert (await a.ok("get", f"/org/roles/{rid}"))["permissions"] == ["org.read"]
    assert (await a.ok("get", "/org/invitations"))["total"] == 1
    assert (await a_member.get("/auth/session")).status_code == 200
    assert world.sql("SELECT read_at FROM notifications WHERE id = %s", (a_notification,))[0][0] is None

    # Accepting an invitation is the one way across — and only for the invited address.
    assert (await b.post("/invitations/accept", {"token": a_token})).status_code == 403
    assert world.sql("SELECT count(*) FROM memberships WHERE org_id = %s AND user_id = %s", (a.org_id, b.user_id))[0][0] == 0

    # Raw SQL as the application role, pinned to Bravo: Alpha's rows do not exist and cannot be planted.
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        for table in ("entities", "org_nodes", "positions", "memberships", "roles", "role_permissions", "notifications",
                      "notification_reads", "statutory_attestations"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table} WHERE org_id = %(o)s", {"o": a.org_id}) == 0, table
        assert await tx.execute("UPDATE memberships SET status = 'removed' WHERE user_id = %(u)s", {"u": a_member.user_id}) == 0
        assert await tx.execute("UPDATE roles SET name = 'pwned' WHERE id = %(r)s", {"r": rid}) == 0
        assert await tx.execute("DELETE FROM positions WHERE id = %(s)s", {"s": sid}) == 0
        assert await tx.fetch_val("SELECT count(*) FROM users WHERE id = %(u)s", {"u": a_member.user_id}) == 0
    planted = (
        ("INSERT INTO notification_reads (org_id, notification_id, user_id) VALUES (%(a)s, %(n)s, %(me)s)", "42501"),
        ("INSERT INTO notification_reads (org_id, notification_id, user_id) VALUES (app.current_org(), %(n)s, %(me)s)", "23503"),
        ("INSERT INTO memberships (org_id, user_id, role_id) VALUES (%(a)s, %(me)s, %(r)s)", "42501"),
        ("INSERT INTO memberships (org_id, user_id, role_id) VALUES (app.current_org(), %(them)s, %(r)s)", "23503"),
        ("INSERT INTO role_permissions (org_id, role_id, permission) VALUES (app.current_org(), %(r)s, '*')", "23503"),
        ("SELECT * FROM invitations", "42501"),
        ("UPDATE users SET mfa_enrolled_at = NULL WHERE id = %(them)s", "42501"),
    )
    for statement, sqlstate in planted:
        async with world.container.db.tenant(b.org_id, b.user_id) as tx:
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement, {"a": a.org_id, "n": a_notification, "me": b.user_id, "r": rid,
                                             "them": a_member.user_id})
        assert exc.value.sqlstate == sqlstate, statement


async def test_every_org_route_checks_permissions(world):
    founder = await world.founder()
    entity = default_entity(world, founder)
    node = await founder.ok("post", "/org/nodes", {"kind": "department", "code": "ENG", "name": "Eng"}, status=201)
    seat = await founder.ok("post", "/org/positions", {"title": "Lead"}, status=201)
    role = await founder.ok("post", "/org/roles", {"name": "Viewer", "permissions": ["org.read"]}, status=201)
    accountant = await world.member(founder, "accountant", "Asha Clerk")     # org.read only
    employee = await world.member(founder, "employee", "Esha Employee")      # nothing in org
    auditor = await world.member(founder, "auditor", "Anita Auditor")        # read-only by database role
    target = str(accountant.user_id)

    writes = [
        ("patch", "/org", {"name": "x"}),
        ("post", "/org/entities", {"name": "x", "entity_type": "llp"}),
        ("patch", f"/org/entities/{entity}", {"name": "x"}),
        ("post", f"/org/entities/{entity}/pan/reveal", None), ("post", f"/org/entities/{entity}/archive", None),
        ("post", f"/org/entities/{entity}/restore", None), ("post", f"/org/entities/{entity}/make-default", None),
        ("post", f"/org/entities/{entity}/convert", {"name": "x", "entity_type": "llp", "books_start_date": "2030-01-01"}),
        ("post", "/org/nodes", {"kind": "team", "code": "T", "name": "x"}),
        ("patch", f"/org/nodes/{node['id']}", {"name": "x"}), ("post", f"/org/nodes/{node['id']}/move", {"parent_id": None}),
        ("post", f"/org/nodes/{node['id']}/lock", None), ("post", f"/org/nodes/{node['id']}/unlock", None),
        ("post", f"/org/nodes/{node['id']}/archive", None), ("post", f"/org/nodes/{node['id']}/restore", None),
        ("post", "/org/positions", {"title": "x"}), ("patch", f"/org/positions/{seat['id']}", {"title": "x"}),
        ("put", f"/org/positions/{seat['id']}/holder", {"user_id": target}),
        ("delete", f"/org/positions/{seat['id']}/holder", None), ("delete", f"/org/positions/{seat['id']}", None),
        ("post", "/org/invitations", {"email": "someone@example.com", "role_key": "employee"}),
        ("put", f"/org/members/{target}/role", {"role_key": "admin"}),
        ("patch", f"/org/members/{target}", {"approval_limit_minor": None}),
        ("post", f"/org/members/{target}/suspend", None), ("post", f"/org/members/{target}/reactivate", None),
        ("delete", f"/org/members/{target}", None), ("post", f"/org/members/{target}/reset-mfa", None),
        ("post", "/org/roles", {"name": "Mine", "permissions": ["org.read"]}),
        ("patch", f"/org/roles/{role['id']}", {"name": "x"}), ("delete", f"/org/roles/{role['id']}", None),
        ("post", "/statutory/rules/00000000-0000-0000-0000-000000000001/attest",
         {"status": "confirmed", "reviewer_name": "x"}),
    ]
    for actor in (accountant, employee, auditor):
        for method, path, body in writes:
            r = await (getattr(actor, method)(path) if method == "delete" else getattr(actor, method)(path, body))
            assert r.status_code == 403, f"{actor.name}: {method.upper()} {path} -> {r.status_code}: {r.text[:200]}"
    manager_only_reads = ["/org/invitations"]
    reads = ["/org", "/org/entities", f"/org/entities/{entity}", "/org/tree", "/org/nodes", f"/org/nodes/{node['id']}",
             "/org/positions", f"/org/positions/{seat['id']}", "/org/chart", "/org/members", f"/org/members/{target}",
             "/org/roles", f"/org/roles/{role['id']}", "/org/permissions"]
    for path in reads:
        assert (await accountant.get(path)).status_code == 200, path
        assert (await auditor.get(path)).status_code == 200, path
        assert (await employee.get(path)).status_code == 403, path
    for path in manager_only_reads:
        for actor in (accountant, employee, auditor):
            assert (await actor.get(path)).status_code == 403, path

    # Signed out: nothing. A session without CSRF token: no writes.
    anonymous = world.client()
    for path in [*reads, *manager_only_reads, "/notifications", "/statutory/rules"]:
        assert (await anonymous.get(f"/api/v1{path}")).status_code == 401, path
    assert (await anonymous.post("/api/v1/org/nodes", json={"kind": "team", "code": "T", "name": "x"})).status_code == 401
    forged = await founder.client.post("/api/v1/org/nodes", json={"kind": "team", "code": "T", "name": "x"})
    assert forged.status_code == 403 and error_code(forged) == "csrf_failed"
    # Nothing above changed anything.
    assert world.sql("SELECT count(*) FROM org_nodes WHERE org_id = %s", (founder.org_id,))[0][0] == 1
    assert (await founder.ok("get", f"/org/members/{target}"))["role_key"] == "accountant"


async def test_frozen_workspace_allows_containment_but_no_other_org_changes(world):
    founder = await world.founder()
    suspect = await world.member(founder, "admin", "Sam Suspect")
    invitee = await world.user("Ina Invitee")
    invitation, token = await invite(world, founder, invitee.email, "accountant")
    world.sql("UPDATE organizations SET status = 'frozen', frozen_reason = 'incident' WHERE id = %s", (founder.org_id,))

    assert (await founder.ok("get", "/org"))["status"] == "frozen"
    for method, path, body in (("post", "/org/nodes", {"kind": "team", "code": "T", "name": "x"}),
                               ("patch", "/org", {"name": "x"}),
                               ("post", "/org/invitations", {"email": "p@example.com", "role_key": "employee"}),
                               ("put", f"/org/members/{suspect.user_id}/role", {"role_key": "employee"}),
                               ("post", "/org/roles", {"name": "Mine", "permissions": ["org.read"]})):
        r = await getattr(founder, method)(path, body)
        assert r.status_code == 423 and error_code(r) == "workspace_frozen", path
    # Nobody new gets in while frozen ...
    joining = await invitee.post("/invitations/accept", {"token": token})
    assert joining.status_code == 423 and error_code(joining) == "workspace_frozen"
    # ... but cutting access off still works: that is what an incident needs.
    assert (await founder.delete(f"/org/invitations/{invitation['id']}")).status_code == 204
    assert (await founder.ok("post", f"/org/members/{suspect.user_id}/suspend"))["status"] == "suspended"
    assert (await suspect.get("/auth/session")).status_code == 401
