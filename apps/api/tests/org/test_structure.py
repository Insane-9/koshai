"""Org tree and reporting lines: roll-ups, cycles, locking, archiving."""

from __future__ import annotations

from tests.helpers import cr, dr
from tests.org.util import audit_actions, default_entity, error_code


async def _node(actor, kind: str, code: str, name: str, parent: str | None = None, **extra) -> dict:
    return await actor.ok("post", "/org/nodes", {"kind": kind, "code": code, "name": name, "parent_id": parent, **extra},
                          status=201)


async def test_org_tree_rollups_cycles_and_archive_rules(world):
    founder = await world.founder()
    entity = default_entity(world, founder)
    product = await _node(founder, "business_unit", "PROD", "Product")
    eng = await _node(founder, "department", "ENG", "Engineering", product["id"], owner_user_id=str(founder.user_id))
    platform = await _node(founder, "department", "PLAT", "Platform", eng["id"])
    infra = await _node(founder, "cost_center", "CC-INFRA", "Infrastructure", platform["id"])
    sales = await _node(founder, "department", "SALES", "Sales")
    assert product["entity_id"] == str(entity) and eng["owner_name"] == founder.name and infra["status"] == "active"

    await founder.ok("post", "/org/positions", {"title": "Head of Engineering", "node_id": eng["id"],
                                                "holder_user_id": str(founder.user_id)}, status=201)
    sre = await founder.ok("post", "/org/positions", {"title": "SRE", "node_id": infra["id"]}, status=201)

    tree = await founder.ok("get", "/org/tree")
    assert tree["total_nodes"] == 5 and len(tree["entities"]) == 1
    root = tree["entities"][0]
    assert root["rollup"] == {"children": 2, "descendants": 5, "positions": 2, "vacant_positions": 1}
    top = {n["code"]: n for n in root["nodes"]}
    assert set(top) == {"PROD", "SALES"}
    assert top["PROD"]["rollup"] == {"children": 1, "descendants": 3, "positions": 2, "vacant_positions": 1}
    eng_node = top["PROD"]["children"][0]
    assert eng_node["code"] == "ENG" and eng_node["owner"]["name"] == founder.name
    assert eng_node["rollup"] == {"children": 1, "descendants": 2, "positions": 2, "vacant_positions": 1}
    leaf = eng_node["children"][0]["children"][0]
    assert leaf["code"] == "CC-INFRA" and leaf["children"] == []
    assert leaf["rollup"] == {"children": 0, "descendants": 0, "positions": 1, "vacant_positions": 1}
    assert (await founder.ok("get", "/org/nodes?kind=cost_center"))["total"] == 1
    assert (await founder.ok("get", "/org"))["counts"]["nodes"] == 5

    # Cycles: under itself, under a child, under a grandchild — all refused by the database, cleanly.
    for target in (eng["id"], platform["id"], infra["id"]):
        r = await founder.post(f"/org/nodes/{eng['id']}/move", {"parent_id": target})
        assert r.status_code == 422 and error_code(r) == "org_cycle", r.text
    assert (await founder.ok("get", f"/org/nodes/{eng['id']}"))["parent_id"] == product["id"]

    # Nesting order, unknown parents, duplicate codes.
    upside_down = await founder.post(f"/org/nodes/{product['id']}/move", {"parent_id": sales["id"]})
    assert upside_down.status_code == 422 and error_code(upside_down) == "invalid_nesting"
    wrong_kind = await founder.post("/org/nodes", {"kind": "business_unit", "code": "BU2", "name": "x", "parent_id": eng["id"]})
    assert wrong_kind.status_code == 422 and error_code(wrong_kind) == "invalid_nesting"
    ghost = await founder.post("/org/nodes", {"kind": "team", "code": "T1", "name": "x",
                                              "parent_id": "00000000-0000-0000-0000-000000000001"})
    assert ghost.status_code == 422 and error_code(ghost) == "invalid_parent"
    dup = await founder.post("/org/nodes", {"kind": "team", "code": "ENG", "name": "Clash"})
    assert dup.status_code == 409 and error_code(dup) == "code_in_use"
    assert (await founder.post("/org/nodes", {"kind": "team", "code": "bad code!", "name": "x"})).status_code == 422
    stranger = await world.user("Sam Stranger")
    not_member = await founder.patch(f"/org/nodes/{sales['id']}", {"owner_user_id": str(stranger.user_id)})
    assert not_member.status_code == 422 and error_code(not_member) == "not_an_active_member"

    # A legitimate move carries the subtree with it.
    moved = await founder.ok("post", f"/org/nodes/{platform['id']}/move", {"parent_id": sales["id"]})
    assert moved["parent_id"] == sales["id"]
    tree = await founder.ok("get", "/org/tree")
    top = {n["code"]: n for n in tree["entities"][0]["nodes"]}
    assert top["SALES"]["rollup"]["descendants"] == 2 and top["PROD"]["rollup"]["descendants"] == 1
    await founder.ok("post", f"/org/nodes/{platform['id']}/move", {"parent_id": None})
    renamed = await founder.ok("patch", f"/org/nodes/{platform['id']}", {"name": "Platform & SRE", "code": "PLATFORM"})
    assert renamed["code"] == "PLATFORM" and renamed["parent_id"] is None

    # Archiving is blocked while anything live hangs beneath, or sits in, the unit.
    blocked = await founder.post(f"/org/nodes/{platform['id']}/archive")
    assert blocked.status_code == 409 and error_code(blocked) == "has_active_children"
    seated = await founder.post(f"/org/nodes/{infra['id']}/archive")
    assert seated.status_code == 409 and error_code(seated) == "has_active_positions"
    assert (await founder.delete(f"/org/positions/{sre['id']}")).status_code == 204
    archived = await founder.ok("post", f"/org/nodes/{infra['id']}/archive")
    assert archived["status"] == "archived"
    assert (await founder.ok("post", f"/org/nodes/{platform['id']}/archive"))["status"] == "archived"
    assert (await founder.ok("get", "/org/tree"))["total_nodes"] == 3
    assert (await founder.ok("get", "/org/tree?include_archived=true"))["total_nodes"] == 5
    assert (await founder.patch(f"/org/nodes/{infra['id']}", {"name": "x"})).status_code == 409
    # Restore goes top-down, the way the tree is built.
    orphan = await founder.post(f"/org/nodes/{infra['id']}/restore")
    assert orphan.status_code == 409 and error_code(orphan) == "parent_archived"
    await founder.ok("post", f"/org/nodes/{platform['id']}/restore")
    assert (await founder.ok("post", f"/org/nodes/{infra['id']}/restore"))["status"] == "active"
    for action in ("org.node_created", "org.node_moved", "org.node_updated", "org.node_archived", "org.node_restored"):
        assert action in audit_actions(world, founder), action


async def test_locked_cost_centre_takes_no_new_postings_but_money_is_not_lost(world):
    founder = await world.founder()
    centre = await _node(founder, "cost_center", "CC-MKT", "Marketing")
    tagged = await founder.journal([dr("rent_expense", 1000, cost_center_id=centre["id"]), cr("bank_primary", 1000)])
    entry = await founder.ok("get", f"/ledger/journals/{tagged['posted_entry_id']}")
    assert entry["lines"][0]["cost_center_id"] == centre["id"]

    locked = await founder.ok("post", f"/org/nodes/{centre['id']}/lock")
    assert locked["status"] == "locked"
    assert (await founder.post(f"/org/nodes/{centre['id']}/restore")).status_code == 409   # locked is not archived
    late = await founder.journal([dr("rent_expense", 250, cost_center_id=centre["id"]), cr("bank_primary", 250)])
    late_entry = await founder.ok("get", f"/ledger/journals/{late['posted_entry_id']}")
    assert late_entry["lines"][0]["cost_center_id"] is None                 # booked, but unassigned
    alerts = [n for n in (await founder.ok("get", "/notifications"))["items"] if n["kind"] == "ledger.cost_center_rerouted"]
    assert len(alerts) == 1 and alerts[0]["broadcast"] is True

    assert (await founder.ok("post", f"/org/nodes/{centre['id']}/unlock"))["status"] == "active"
    again = await founder.journal([dr("rent_expense", 10, cost_center_id=centre["id"]), cr("bank_primary", 10)])
    assert (await founder.ok("get", f"/ledger/journals/{again['posted_entry_id']}"))["lines"][0]["cost_center_id"] == centre["id"]
    events = {r[0] for r in world.sql("SELECT type FROM events WHERE org_id = %s", (founder.org_id,))}
    assert {"org.node_locked", "org.node_unlocked"} <= events


async def test_reporting_lines_reject_cycles_and_the_chart_shows_vacancies(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    ceo_seat = await founder.ok("post", "/org/positions", {"title": "CEO", "holder_user_id": str(founder.user_id)}, status=201)
    cfo_seat = await founder.ok("post", "/org/positions", {
        "title": "CFO", "reports_to_id": ceo_seat["id"], "holder_user_id": str(cfo.user_id),
        "approval_limit_minor": 5_00_000_00}, status=201)
    ap_seat = await founder.ok("post", "/org/positions", {"title": "AP Lead", "reports_to_id": cfo_seat["id"]}, status=201)
    assert ap_seat["vacant"] is True and cfo_seat["holder"]["name"] == "Meera CFO" and cfo_seat["reports_to_title"] == "CEO"

    chart = await founder.ok("get", "/org/chart")
    assert chart["summary"] == {"positions": 3, "filled": 2, "vacant": 1, "inactive_holders": 0}
    assert chart["members_without_position"] == []
    (root,) = chart["roots"]
    assert root["title"] == "CEO" and root["direct_reports"] == 1 and root["total_reports"] == 2
    assert root["reports"][0]["title"] == "CFO" and root["reports"][0]["approval_limit_minor"] == 5_00_000_00
    assert root["reports"][0]["reports"][0]["vacant"] is True

    # A circular reporting line — direct, indirect, or to oneself — is a clean 422.
    for seat, manager in ((ceo_seat, ap_seat), (ceo_seat, cfo_seat), (cfo_seat, cfo_seat)):
        r = await founder.patch(f"/org/positions/{seat['id']}", {"reports_to_id": manager["id"]})
        assert r.status_code == 422 and error_code(r) == "reporting_cycle", r.text
    assert (await founder.ok("get", f"/org/positions/{ceo_seat['id']}"))["reports_to_id"] is None

    # Only an active member can hold a seat.
    stranger = await world.user("Sam Stranger")
    r = await founder.put(f"/org/positions/{ap_seat['id']}/holder", {"user_id": str(stranger.user_id)})
    assert r.status_code == 422 and error_code(r) == "not_an_active_member"
    clerk = await world.member(founder, "accountant", "Asha Clerk")
    assert [m["user_id"] for m in (await founder.ok("get", "/org/chart"))["members_without_position"]] == [str(clerk.user_id)]
    filled = await founder.ok("put", f"/org/positions/{ap_seat['id']}/holder", {"user_id": str(clerk.user_id)})
    assert filled["vacant"] is False and filled["holder"]["email"] == clerk.email
    member = (await founder.ok("get", f"/org/members/{clerk.user_id}"))
    assert [p["title"] for p in member["positions"]] == ["AP Lead"]
    await founder.ok("post", f"/org/members/{clerk.user_id}/suspend")
    r = await founder.put(f"/org/positions/{ceo_seat['id']}/holder", {"user_id": str(clerk.user_id)})
    assert r.status_code == 422 and error_code(r) == "not_an_active_member"
    assert (await founder.ok("get", "/org/chart"))["summary"]["inactive_holders"] == 1

    vacated = await founder.ok("delete", f"/org/positions/{ap_seat['id']}/holder")
    assert vacated["vacant"] is True
    assert (await founder.ok("get", "/org/positions?vacant=true"))["total"] == 1

    # A seat with people reporting to it cannot be archived; re-point them first.
    r = await founder.delete(f"/org/positions/{cfo_seat['id']}")
    assert r.status_code == 409 and error_code(r) == "has_direct_reports"
    await founder.ok("patch", f"/org/positions/{ap_seat['id']}", {"reports_to_id": ceo_seat["id"], "title": "AP Manager"})
    assert (await founder.delete(f"/org/positions/{cfo_seat['id']}")).status_code == 204
    assert (await founder.ok("get", "/org/positions"))["total"] == 2
    assert (await founder.ok("get", "/org/positions?include_archived=true"))["total"] == 3
    assert (await founder.patch(f"/org/positions/{cfo_seat['id']}", {"title": "x"})).status_code == 409
    for action in ("org.position_created", "org.position_updated", "org.position_assigned", "org.position_vacated",
                   "org.position_archived"):
        assert action in audit_actions(world, founder), action


async def test_manager_of_submitter_policy_follows_the_reporting_line_and_skips_vacant_seats(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    maker = await world.member(founder, "accountant", "Asha Maker")
    top = await founder.ok("post", "/org/positions", {"title": "CFO", "holder_user_id": str(cfo.user_id)}, status=201)
    middle = await founder.ok("post", "/org/positions", {"title": "Controller", "reports_to_id": top["id"]}, status=201)
    await founder.ok("post", "/org/positions", {"title": "Accountant", "reports_to_id": middle["id"],
                                                "holder_user_id": str(maker.user_id)}, status=201)
    await founder.step_up()
    await founder.ok("post", "/approval-policies", {
        "name": "Manager approves", "subject_type": "journal",
        "steps": [{"mode": "any", "approvers": [{"type": "manager_of_submitter"}]}]}, status=201)
    proposal = await maker.journal([dr("office_expense", 900), cr("bank_primary", 900)])
    # The Controller seat is vacant, so the request climbs to the CFO.
    assert world.sql("SELECT approver_ids FROM approval_steps WHERE request_id = %s",
                     (proposal["approval_request_id"],))[0][0] == [cfo.user_id]
