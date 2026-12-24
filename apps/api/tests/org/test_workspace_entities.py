"""Workspace profile and legal entities: identifiers, PAN encryption, conversion, archiving."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from koshai.modules.org import validators
from tests.helpers import cr, dr
from tests.org.util import LINES, age_step_up, audit_actions, default_entity, error_code

PAN = "AAACK1234F"                      # 4th character C = company
GSTIN = "29AAACK1234F1Z" + validators.gstin_check_character("29AAACK1234F1Z")
TODAY = date.today()


def test_identifier_validators_know_real_checksums():
    for known in ("27AAPFU0939F1ZV", "29AAGCB7383J1Z4", "27AAACR5055K1Z7", "33AAACH7409R1Z8"):
        assert validators.validate_gstin(known.lower()) == known
    assert validators.gstin_state("29AAGCB7383J1Z4") == "KA" and validators.gstin_state("27AAPFU0939F1ZV") == "MH"
    assert validators.validate_gstin(" 29 aagcb7383j 1z4 ") == "29AAGCB7383J1Z4"
    for bad in ("29AAGCB7383J1Z5", "29AAGCB7338J1Z4", "00AAGCB7383J1Z4", "29AAGCB7383J1Z", "29AAGCB7383J0Z4"):
        with pytest.raises(Exception) as exc:
            validators.validate_gstin(bad)
        assert getattr(exc.value, "code", None) == "invalid_gstin", bad
    assert validators.validate_pan("abcpk1234f", entity_type="sole_prop") == "ABCPK1234F"
    for bad_pan, kind in (("ABCPK1234", None), ("ABCXK1234F", None), ("ABCPK1234F", "pvt_ltd"), ("AAACK1234F", "huf")):
        with pytest.raises(Exception) as exc:
            validators.validate_pan(bad_pan, entity_type=kind)
        assert getattr(exc.value, "code", "") in ("invalid_pan", "pan_entity_type_mismatch")
    assert validators.validate_cin("u72200ka2015ptc081234") == "U72200KA2015PTC081234"
    assert validators.validate_cin("AAB-1234") == "AAB-1234"


async def test_workspace_profile_mode_and_guarded_settings(world):
    founder = await world.founder("Acme Labs")
    profile = await founder.ok("get", "/org")
    assert profile["name"] == "Acme Labs" and profile["industry"] == "saas" and profile["fy_start_month"] == 4
    assert profile["mode"] == "solo" and profile["status"] == "active" and profile["controlling_members"] == 1
    assert profile["counts"] == {"members": 1, "suspended_members": 0, "entities": 1, "nodes": 0, "positions": 0,
                                 "vacant_positions": 0}
    assert profile["step_up"]["is_default"] is True and profile["escalation_proxy"] is None

    # A preparer does not make a team; an approver does.
    clerk = await world.member(founder, "accountant", "Asha Clerk")
    assert (await founder.ok("get", "/org"))["mode"] == "solo"
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    assert (await founder.ok("get", "/org"))["mode"] == "team"

    renamed = await founder.ok("patch", "/org", {"name": "  Acme Labs India  ", "industry": "agency"})
    assert renamed["name"] == "Acme Labs India" and renamed["industry"] == "agency"
    assert (await founder.patch("/org", {})).status_code == 422
    assert (await founder.patch("/org", {"fy_start_month": 1})).status_code == 422        # not editable here
    assert (await founder.patch("/org", {"settings": {"anything": 1}})).status_code == 422
    assert (await founder.patch("/org", {"settings": {"step_up_threshold_minor": -5}})).status_code == 422
    assert (await founder.patch("/org", {"settings": {"step_up_threshold_minor": 10**12}})).status_code == 422

    # Approval safeguards are policy: changing them needs a fresh authenticator code.
    age_step_up(world, founder)
    for body in ({"settings": {"step_up_threshold_minor": 0}}, {"escalation_proxy_user_id": str(cfo.user_id)}):
        r = await founder.patch("/org", body)
        assert r.status_code == 403 and error_code(r) == "step_up_required"
    assert (await founder.ok("patch", "/org", {"name": "Acme Labs India"}))["name"] == "Acme Labs India"  # not sensitive
    await founder.step_up()

    world.sql("UPDATE organizations SET settings = settings || '{\"other_module\": {\"keep\": true}}' WHERE id = %s",
              (founder.org_id,))
    tightened = await founder.ok("patch", "/org", {"settings": {"step_up_threshold_minor": 25_000_00}})
    assert tightened["step_up"]["threshold_minor"] == 25_000_00 and tightened["step_up"]["is_default"] is False
    assert tightened["settings"] == {"other_module": {"keep": True}, "step_up_threshold_minor": 25_000_00}
    # ... and the approval engine honours it: ₹30,000 now needs step-up.
    proposal = await clerk.journal([dr("office_expense", 30000), cr("bank_primary", 30000)])
    assert (await cfo.ok("get", f"/approvals/{proposal['approval_request_id']}"))["requires_step_up"] is True
    reset = await founder.ok("patch", "/org", {"settings": {"step_up_threshold_minor": None}})
    assert reset["step_up"]["is_default"] is True and reset["settings"] == {"other_module": {"keep": True}}

    # The escalation proxy must be someone who can actually approve, and a member.
    outsider = await world.user("Olga Outsider")
    for user, code in ((clerk, "proxy_cannot_approve"), (outsider, "proxy_not_active_member")):
        r = await founder.patch("/org", {"escalation_proxy_user_id": str(user.user_id)})
        assert r.status_code == 422 and error_code(r) == code
    proxied = await founder.ok("patch", "/org", {"escalation_proxy_user_id": str(cfo.user_id)})
    assert proxied["escalation_proxy"] == {"user_id": str(cfo.user_id), "name": "Meera CFO"}
    assert [m["is_escalation_proxy"] for m in (await founder.ok("get", "/org/members?role=finance_manager"))["items"]] == [True]
    assert (await founder.ok("patch", "/org", {"escalation_proxy_user_id": None}))["escalation_proxy"] is None

    # Permissions: finance can read the workspace but not edit it; an employee sees neither.
    assert (await cfo.ok("get", "/org"))["name"] == "Acme Labs India"
    assert (await cfo.patch("/org", {"name": "Hijacked"})).status_code == 403
    employee = await world.member(founder, "employee", "Esha Employee")
    assert (await employee.get("/org")).status_code == 403 and (await employee.get("/org/members")).status_code == 403
    assert audit_actions(world, founder).count("org.updated") == 6


@pytest.mark.security
async def test_entity_identifiers_are_validated_and_pan_is_never_stored_or_shown_in_clear(world):
    founder = await world.founder()
    clerk = await world.member(founder, "accountant", "Asha Clerk")

    created = await founder.ok("post", "/org/entities", {
        "name": "Acme Karnataka", "entity_type": "pvt_ltd", "state_code": "ka", "pan": f" {PAN.lower()} ",
        "cin": "U72200KA2015PTC081234", "incorporated_on": "2015-06-01"}, status=201)
    assert created["pan_masked"] == "••••••234F" and created["has_pan"] is True and created["state_code"] == "KA"
    assert "pan" not in created and "pan_enc" not in created and PAN not in str(created)
    assert created["is_default"] is False and created["legal_name"] == "Acme Karnataka" and created["gstin"] is None

    # Nowhere in the database in the clear: the row holds ciphertext and the last four characters only.
    row_text, cipher_text, last4 = world.sql(
        "SELECT (to_jsonb(e) - 'pan_enc')::text, e.pan_enc, e.pan_last4 FROM entities e WHERE id = %s", (created["id"],))[0]
    assert PAN not in row_text and last4 == "234F"
    assert PAN.encode() not in bytes(cipher_text) and len(bytes(cipher_text)) > len(PAN)
    for viewer in (founder, clerk):
        listed = (await viewer.ok("get", "/org/entities"))
        assert listed["total"] == 2 and PAN not in str(listed)
        assert PAN not in str(await viewer.ok("get", f"/org/entities/{created['id']}"))

    # A GSTIN is validated against the stored PAN (it must embed it), and the state is read from it.
    mismatch = await founder.patch(f"/org/entities/{created['id']}", {"gstin": "27AAPFU0939F1ZV"})
    assert mismatch.status_code == 422 and error_code(mismatch) == "gstin_pan_mismatch"
    registered = await founder.ok("patch", f"/org/entities/{created['id']}", {"gstin": GSTIN.lower()})
    assert registered["gstin"] == GSTIN and registered["gstin_state_code"] == "KA"
    assert registered["pan_masked"] == "••••••234F" and "pan" not in registered
    # Audit trail, events and notifications never carry the PAN — not even indirectly through the GSTIN.
    for table in ("audit_log", "events", "notifications"):
        hits = world.sql(f"SELECT count(*) FROM {table} t WHERE org_id = %s AND to_jsonb(t)::text ILIKE %s",
                         (founder.org_id, f"%{PAN}%"))
        assert hits[0][0] == 0, table

    # Revealing it is a deliberate, stepped-up, audited act — for people who manage the workspace.
    assert (await clerk.post(f"/org/entities/{created['id']}/pan/reveal")).status_code == 403
    age_step_up(world, founder)
    stale = await founder.post(f"/org/entities/{created['id']}/pan/reveal")
    assert stale.status_code == 403 and error_code(stale) == "step_up_required"
    await founder.step_up()
    revealed = await founder.post(f"/org/entities/{created['id']}/pan/reveal")
    assert revealed.status_code == 200 and revealed.json()["pan"] == PAN
    assert revealed.headers["cache-control"] == "no-store"
    assert audit_actions(world, founder).count("org.entity_pan_revealed") == 1
    bare = default_entity(world, founder)
    assert error_code(await founder.post(f"/org/entities/{bare}/pan/reveal")) == "pan_not_set"

    # Typos and mismatches are caught before they reach a return.
    def body(**over):
        return {"name": "Second", "entity_type": "pvt_ltd", **over}
    for payload, code in (
        (body(gstin=GSTIN[:-1] + ("A" if GSTIN[-1] != "A" else "B")), "invalid_gstin"),
        (body(gstin="29AAACK1234F1Z"), "invalid_gstin"),
        (body(pan="AAACK1234"), "invalid_pan"),
        (body(pan="ABCPK1234F"), "pan_entity_type_mismatch"),
        (body(gstin="27AAPFU0939F1ZV", pan=PAN), "gstin_pan_mismatch"),
        (body(cin="NOT-A-CIN"), "invalid_cin"),
        (body(parent_entity_id="00000000-0000-0000-0000-000000000009"), "invalid_parent_entity"),
    ):
        r = await founder.post("/org/entities", payload)
        assert r.status_code == 422 and error_code(r) == code, (payload, r.text)
        assert PAN not in r.text and "ABCPK1234F" not in r.text
    duplicate = await founder.post("/org/entities", body(gstin=GSTIN))
    assert duplicate.status_code == 409 and error_code(duplicate) == "gstin_in_use"
    assert (await founder.post("/org/entities", body(unknown_field=1))).status_code == 422
    assert (await clerk.post("/org/entities", body())).status_code == 403

    # Changing or clearing a PAN needs step-up; other edits do not.
    age_step_up(world, founder)
    assert error_code(await founder.patch(f"/org/entities/{created['id']}", {"pan": None})) == "step_up_required"
    patched = await founder.ok("patch", f"/org/entities/{created['id']}", {"legal_name": "Acme Karnataka Pvt Ltd",
                                                                           "state_code": "KA"})
    assert patched["legal_name"] == "Acme Karnataka Pvt Ltd" and patched["pan_masked"] == "••••••234F"
    await founder.step_up()
    cleared = await founder.ok("patch", f"/org/entities/{created['id']}", {"pan": None, "gstin": None})
    assert cleared["has_pan"] is False and cleared["pan_masked"] is None and cleared["gstin"] is None
    assert world.sql("SELECT pan_enc, pan_last4 FROM entities WHERE id = %s", (created["id"],))[0] == (None, None)
    child = await founder.ok("post", "/org/entities", body(name="Subsidiary", parent_entity_id=created["id"]), status=201)
    loop = await founder.patch(f"/org/entities/{created['id']}", {"parent_entity_id": child["id"]})
    assert loop.status_code == 422 and error_code(loop) == "entity_cycle"
    assert {"org.entity_created", "org.entity_updated"} <= set(audit_actions(world, founder))
    detail = world.sql("SELECT detail FROM audit_log WHERE org_id = %s AND action = 'org.entity_created' ORDER BY seq LIMIT 1",
                       (founder.org_id,))[0][0]
    assert detail["pan_set"] is True and detail["gstin_set"] is False and "pan" not in detail and "gstin" not in detail


async def test_conversion_creates_a_successor_and_keeps_the_two_sets_of_books_apart(world):
    founder = await world.founder("Asha Traders")
    proprietorship = default_entity(world, founder)
    # No entries yet, so the legal form can still be corrected in place.
    fixed = await founder.ok("patch", f"/org/entities/{proprietorship}", {"entity_type": "sole_prop"})
    assert fixed["entity_type"] == "sole_prop"
    tomorrow = TODAY + timedelta(days=1)
    await founder.ok("post", "/ledger/fiscal-years", {"any_date": tomorrow.isoformat()})
    before = await founder.journal(LINES, narration="Shop rent as a proprietor")
    assert before["status"] == "posted"

    # With entries in the books, the legal form can only change through conversion.
    edit = await founder.patch(f"/org/entities/{proprietorship}", {"entity_type": "pvt_ltd"})
    assert edit.status_code == 409 and error_code(edit) == "entity_has_postings"
    body = {"name": "Asha Traders Pvt Ltd", "entity_type": "pvt_ltd", "books_start_date": TODAY.isoformat(),
            "pan": PAN, "gstin": GSTIN, "incorporated_on": TODAY.isoformat()}
    overlap = await founder.post(f"/org/entities/{proprietorship}/convert", body)
    assert overlap.status_code == 409 and error_code(overlap) == "entries_after_books_start"
    same = await founder.post(f"/org/entities/{proprietorship}/convert", {**body, "entity_type": "sole_prop"})
    assert same.status_code == 422
    age_step_up(world, founder)
    assert error_code(await founder.post(f"/org/entities/{proprietorship}/convert", body)) == "step_up_required"
    await founder.step_up()

    unit = await founder.ok("post", "/org/nodes", {"kind": "department", "code": "OPS", "name": "Operations"}, status=201)
    helper = await world.member(founder, "accountant", "Hari Helper")
    await founder.ok("patch", f"/org/members/{helper.user_id}", {"entity_scope": [str(proprietorship)]})
    policy = await founder.ok("post", "/approval-policies", {
        "name": "Shop journals", "subject_type": "journal", "conditions": {"entity_ids": [str(proprietorship)]},
        "steps": [{"mode": "any", "approvers": [{"type": "role", "ref": "owner"}]}]}, status=201)
    body["books_start_date"] = tomorrow.isoformat()
    result = await founder.ok("post", f"/org/entities/{proprietorship}/convert", body, status=201)
    assert result["members_rescoped"] == 1 and [p["id"] for p in result["policies_to_review"]] == [policy["id"]]
    assert len((await helper.ok("get", "/org/entities"))["items"]) == 2          # still sees the business, both forms
    assert "org.policies_need_review" in [n["kind"] for n in (await founder.ok("get", "/notifications"))["items"]]
    successor, predecessor = result["successor"], result["predecessor"]
    assert successor["converted_from_entity_id"] == str(proprietorship) and successor["entity_type"] == "pvt_ltd"
    assert successor["books_start_date"] == tomorrow.isoformat() and successor["is_default"] is True
    assert successor["state_code"] == "KA" and successor["pan_masked"] == "••••••234F"
    assert predecessor["successor_entity_id"] == successor["id"] and predecessor["is_default"] is False
    assert predecessor["status"] == "active" and predecessor["entity_type"] == "sole_prop"
    assert result["org_nodes_moved"] == 1
    assert (await founder.ok("get", f"/org/nodes/{unit['id']}"))["entity_id"] == successor["id"]

    # New entries land in the company's books by default; the proprietor's books are untouched.
    after = await founder.journal([dr("rent_expense", 7000), cr("bank_primary", 7000)], on=tomorrow,
                                  narration="Office rent as a company")
    old_books = await founder.ok("get", f"/ledger/journals?entity_id={proprietorship}")
    new_books = await founder.ok("get", f"/ledger/journals?entity_id={successor['id']}")
    assert [e["id"] for e in old_books["items"]] == [before["posted_entry_id"]]
    assert [e["id"] for e in new_books["items"]] == [after["posted_entry_id"]]
    tb_old = await founder.ok("get", f"/reports/trial-balance?as_of={tomorrow.isoformat()}&entity_id={proprietorship}")
    tb_new = await founder.ok("get", f"/reports/trial-balance?as_of={tomorrow.isoformat()}&entity_id={successor['id']}")
    assert tb_old["checks"]["balanced"] and tb_new["checks"]["balanced"]
    assert tb_old["total_debit_minor"] == 5000_00 and tb_new["total_debit_minor"] == 7000_00

    # One successor only; and neither set of books can be archived while it can still take entries.
    twice = await founder.post(f"/org/entities/{proprietorship}/convert", {**body, "name": "Again", "gstin": None, "pan": None})
    assert twice.status_code == 409 and error_code(twice) == "already_converted"
    r = await founder.post(f"/org/entities/{successor['id']}/archive")
    assert r.status_code == 409 and error_code(r) == "default_entity"
    r = await founder.post(f"/org/entities/{proprietorship}/archive")
    assert r.status_code == 409 and error_code(r) == "entity_has_open_postings"
    actions = audit_actions(world, founder)
    assert "org.entity_converted" in actions
    assert "org.entity_converted" in {r[0] for r in world.sql("SELECT type FROM events WHERE org_id = %s", (founder.org_id,))}


async def test_entities_are_archived_only_when_nothing_can_still_post_to_them(world):
    founder = await world.founder()
    main = default_entity(world, founder)
    branch = await founder.ok("post", "/org/entities", {"name": "Branch LLP", "entity_type": "llp", "state_code": "MH"},
                              status=201)
    unit = await founder.ok("post", "/org/nodes", {"kind": "department", "code": "BR-OPS", "name": "Branch ops",
                                                   "entity_id": branch["id"]}, status=201)
    assert unit["entity_id"] == branch["id"]
    tree = await founder.ok("get", "/org/tree")
    assert [e["name"] for e in tree["entities"]] == ["Acme Labs", "Branch LLP"]
    assert (await founder.ok("get", f"/org/tree?entity_id={branch['id']}"))["total_nodes"] == 1

    r = await founder.post(f"/org/entities/{main}/archive")
    assert r.status_code == 409 and error_code(r) == "default_entity"
    r = await founder.post(f"/org/entities/{branch['id']}/archive")
    assert r.status_code == 409 and error_code(r) == "entity_has_org_nodes"
    await founder.ok("post", f"/org/nodes/{unit['id']}/archive")

    posted = await founder.journal(LINES, entity_id=branch["id"])
    r = await founder.post(f"/org/entities/{branch['id']}/archive")
    assert r.status_code == 409 and error_code(r) == "entity_has_open_postings"
    # Once every period that holds its entries is locked, the books are final and it can go.
    period = world.sql("SELECT period_id FROM journal_entries WHERE id = %s", (posted["posted_entry_id"],))[0][0]
    await founder.ok("post", f"/ledger/periods/{period}/status", {"status": "soft_closed"})
    await founder.ok("post", f"/ledger/periods/{period}/status", {"status": "locked", "reason": "Year closed"})
    archived = await founder.ok("post", f"/org/entities/{branch['id']}/archive")
    assert archived["status"] == "archived"
    assert (await founder.ok("get", "/org/entities"))["total"] == 1
    assert (await founder.ok("get", "/org/entities?include_archived=true"))["total"] == 2
    assert (await founder.patch(f"/org/entities/{branch['id']}", {"name": "x"})).status_code == 409
    no_units = await founder.post("/org/nodes", {"kind": "team", "code": "T-X", "name": "x", "entity_id": branch["id"]})
    assert no_units.status_code == 422 and error_code(no_units) == "invalid_entity"

    # Making another entity the default is stepped-up; restoring brings an archived one back.
    restored = await founder.ok("post", f"/org/entities/{branch['id']}/restore")
    assert restored["status"] == "active"
    switched = await founder.ok("post", f"/org/entities/{branch['id']}/make-default")
    assert switched["is_default"] is True
    assert world.sql("SELECT count(*) FROM entities WHERE org_id = %s AND is_default", (founder.org_id,))[0][0] == 1
    for action in ("org.entity_archived", "org.entity_restored", "org.entity_default_changed"):
        assert action in audit_actions(world, founder), action


@pytest.mark.security
async def test_entity_scoped_member_sees_and_manages_only_their_entities(world):
    founder = await world.founder()
    main = default_entity(world, founder)
    branch = await founder.ok("post", "/org/entities", {"name": "Branch LLP", "entity_type": "llp"}, status=201)
    await founder.ok("post", "/org/nodes", {"kind": "department", "code": "HQ", "name": "HQ"}, status=201)
    b_unit = await founder.ok("post", "/org/nodes", {"kind": "department", "code": "BR", "name": "Branch",
                                                     "entity_id": branch["id"]}, status=201)
    manager = await world.member(founder, "admin", "Bina Branch")
    await founder.ok("patch", f"/org/members/{manager.user_id}", {"entity_scope": [branch["id"]]})

    assert [e["id"] for e in (await manager.ok("get", "/org/entities"))["items"]] == [branch["id"]]
    assert (await manager.get(f"/org/entities/{main}")).status_code == 404
    assert (await manager.patch(f"/org/entities/{main}", {"name": "Mine now"})).status_code == 404
    tree = await manager.ok("get", "/org/tree")
    assert [e["id"] for e in tree["entities"]] == [branch["id"]] and tree["total_nodes"] == 1
    assert [n["code"] for n in (await manager.ok("get", "/org/nodes"))["items"]] == ["BR"]
    hq = world.sql("SELECT id FROM org_nodes WHERE org_id = %s AND code = 'HQ'", (founder.org_id,))[0][0]
    assert (await manager.get(f"/org/nodes/{hq}")).status_code == 404
    assert (await manager.post(f"/org/nodes/{hq}/lock")).status_code == 404
    out_of_scope = await manager.post("/org/nodes", {"kind": "team", "code": "T1", "name": "x", "entity_id": str(main)})
    assert out_of_scope.status_code == 422 and error_code(out_of_scope) == "invalid_entity"
    inside = await manager.ok("post", "/org/nodes", {"kind": "team", "code": "BR-T1", "name": "Branch team",
                                                     "parent_id": b_unit["id"]}, status=201)
    assert inside["entity_id"] == branch["id"]
    # Workspace-wide changes are not for scoped members, and they cannot widen anyone's reach.
    for attempt in (manager.post("/org/entities", {"name": "New Co", "entity_type": "pvt_ltd"}),
                    manager.patch("/org", {"name": "Renamed"})):
        r = await attempt
        assert r.status_code == 403 and error_code(r) == "entity_scope_restricted"
    someone = await world.user("Nina New")
    wide = await manager.post("/org/invitations", {"email": someone.email, "role_key": "accountant"})
    assert wide.status_code == 403 and error_code(wide) == "privilege_escalation"
