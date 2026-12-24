"""Release gate 4 for capture: tenant isolation and role checks on every endpoint."""

from __future__ import annotations

import uuid

import psycopg
import pytest

from koshai.ai.audio import pcm16_to_wav
from tests.capture.conftest import account_ids, counts

pytestmark = pytest.mark.security
WAV = pcm16_to_wav(b"\x00\x00" * 1600)
PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)


async def _draft(actor, text: str = "paid 500 for office snacks in cash today") -> dict:
    return await actor.ok("post", "/capture/text", {"text": text}, status=201)


async def test_every_endpoint_requires_a_signed_in_member(world):
    founder = await world.founder()
    draft = await _draft(founder)
    anonymous = world.client()
    no_workspace = await world.user("Nina Newcomer")
    calls = [
        ("post", "/capture/text", {"text": "paid 5"}), ("post", "/capture/sync", {"items": [{"client_id": "anon-0000001", "text": "x"}]}),
        ("get", "/capture/drafts", None), ("get", f"/capture/drafts/{draft['id']}", None),
        ("patch", f"/capture/drafts/{draft['id']}", {"memo": "x"}),
        ("post", f"/capture/drafts/{draft['id']}/clarify", {"field": "kind", "value": "note"}),
        ("post", f"/capture/drafts/{draft['id']}/confirm", None), ("post", f"/capture/drafts/{draft['id']}/discard", None),
        ("get", f"/capture/drafts/{draft['id']}/readback", None), ("get", "/capture/keyterms", None),
        ("post", "/capture/keyterms", {"term": "X"}), ("patch", f"/capture/keyterms/{uuid.uuid4()}", {"term": "Y"}),
        ("delete", f"/capture/keyterms/{uuid.uuid4()}", None), ("get", "/capture/keyterms/suggestions", None),
        ("get", "/capture/usage", None),
    ]
    for method, path, body in calls:
        r = await anonymous.request(method.upper(), "/api/v1" + path, json=body)
        assert r.status_code == 401, (method, path, r.status_code)
        fn = getattr(no_workspace, method)
        r = await (fn(path) if method in ("get", "delete") else fn(path, json=body))
        assert r.status_code == 403 and r.json()["error"]["code"] == "no_workspace", (method, path)
    for path, files in (("/capture/voice", {"audio": ("a.wav", WAV, "audio/wav")}), ("/capture/document", {"file": ("a.png", PNG, "image/png")})):
        assert (await anonymous.post("/api/v1" + path, files=files)).status_code == 401
    # Cookie-authenticated writes need the CSRF token, and foreign origins are refused outright.
    cookies = {"kosh_sid": founder.client.cookies.get("kosh_sid")}
    forged = await anonymous.post("/api/v1/capture/text", json={"text": "paid 5 cash"}, cookies=cookies)
    assert forged.status_code == 403 and forged.json()["error"]["code"] == "csrf_failed"
    cross = await founder.post("/capture/text", {"text": "paid 5 cash"}, headers={"Origin": "https://evil.example"})
    assert cross.status_code == 403 and cross.json()["error"]["code"] == "origin_not_allowed"
    assert (await founder.ok("get", "/capture/drafts"))["total"] == 1


async def test_one_workspace_can_never_see_or_touch_anothers_capture_data(world):
    a = await world.founder("Alpha Pvt Ltd")
    b = await world.founder("Bravo LLP")
    draft = await _draft(a, "Paid 4,200 to Secret Supplier for the confidential project from bank")
    keyterm = await a.ok("post", "/capture/keyterms", {"term": "Secret Supplier", "kind": "vendor"}, status=201)
    a_accounts = await account_ids(a)
    b_draft = await _draft(b)
    before = counts(world, a.org_id)

    for method, path, body in (
        ("get", f"/capture/drafts/{draft['id']}", None), ("get", f"/capture/drafts/{draft['id']}/readback", None),
        ("patch", f"/capture/drafts/{draft['id']}", {"memo": "pwned"}),
        ("post", f"/capture/drafts/{draft['id']}/clarify", {"field": "kind", "value": "note"}),
        ("post", f"/capture/drafts/{draft['id']}/confirm", None), ("post", f"/capture/drafts/{draft['id']}/discard", None),
        ("patch", f"/capture/keyterms/{keyterm['id']}", {"term": "pwned"}), ("delete", f"/capture/keyterms/{keyterm['id']}", None),
    ):
        fn = getattr(b, method)
        r = await (fn(path) if method in ("get", "delete") else fn(path, json=body))
        assert r.status_code == 404, (method, path, r.status_code)
    listing = await b.ok("get", "/capture/drafts")
    assert [d["id"] for d in listing["items"]] == [b_draft["id"]]
    assert (await b.ok("get", "/capture/drafts?q=Secret"))["total"] == 0
    assert (await b.ok("get", "/capture/keyterms"))["items"] == []
    assert "Secret Supplier" not in str(await b.ok("get", "/capture/keyterms/suggestions"))
    assert (await b.ok("get", "/capture/usage"))["items"] == []
    # B cannot point its own draft at A's accounts.
    r = await b.patch(f"/capture/drafts/{b_draft['id']}", {"category_account_id": a_accounts["rent_expense"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_account"
    r = await b.post(f"/capture/drafts/{b_draft['id']}/clarify", {"field": "payment_account", "value": a_accounts["bank_primary"]})
    assert r.status_code == 422
    # A's client ids mean nothing in B, and B's text never matches A's learned memory.
    await a.ok("post", "/capture/text", {"text": "paid 1 cash chai", "client_id": "shared-id-0001"}, status=201)
    assert (await b.post("/capture/text", {"text": "paid 2 cash chai", "client_id": "shared-id-0001"})).status_code == 201
    await a.ok("post", f"/capture/drafts/{draft['id']}/clarify",
               {"field": "category_account", "value": a_accounts["professional_fees"]})
    await a.ok("post", f"/capture/drafts/{draft['id']}/confirm")
    theirs = await _draft(b, "Paid 4,200 to Secret Supplier from bank")
    assert theirs["fields"]["category_account"] is None

    # Raw SQL as the app role pinned to B: A's rows do not exist and cannot be written or referenced.
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        for table in ("capture_drafts", "capture_keyterms", "capture_account_memory", "ai_usage"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table} WHERE org_id = %(o)s", {"o": a.org_id}) == 0
        assert await tx.execute("UPDATE capture_drafts SET status = 'discarded' WHERE id = %(i)s", {"i": draft["id"]}) == 0
        assert await tx.execute("DELETE FROM capture_keyterms WHERE id = %(i)s", {"i": keyterm["id"]}) == 0
    for statement, params in (
        ("INSERT INTO capture_drafts (org_id, created_by, source) VALUES (%(o)s, %(u)s, 'text')", {"o": a.org_id, "u": b.user_id}),
        ("INSERT INTO capture_keyterms (org_id, term, term_normalized) VALUES (%(o)s, 'x', 'x')", {"o": a.org_id}),
        ("INSERT INTO ai_usage (org_id, capability, provider, model) VALUES (%(o)s, 'chat', 'x', 'y')", {"o": a.org_id}),
    ):
        async with world.container.db.tenant(b.org_id, b.user_id) as tx:
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement, params)
        assert exc.value.sqlstate == "42501", statement
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:  # composite FK: B's memory cannot reference A's account
            await tx.execute("INSERT INTO capture_account_memory (org_id, counterparty_key, counterparty, kind, category_account_id) "
                             "VALUES (app.current_org(), 'x', 'x', 'expense', %(a)s)", {"a": a_accounts["rent_expense"]})
    assert exc.value.sqlstate == "23503"
    async with world.container.db.system() as tx:  # no tenant context: zero rows
        for table in ("capture_drafts", "capture_keyterms", "capture_account_memory", "ai_usage"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table}") == 0
    after = counts(world, a.org_id)
    assert after["capture_keyterms"] == before["capture_keyterms"] == 1


async def test_an_employee_sees_and_changes_only_their_own_drafts(world, fake_ai):
    founder = await world.founder()
    employee = await world.member(founder, "employee", "Esha Employee")
    colleague = await world.member(founder, "employee", "Kabir Colleague")
    accounts = await account_ids(founder)
    mine = await _draft(employee, "Uber 450")
    assert mine["created_by_name"] == "Esha Employee" and mine["clarification"]["field"] == "payment_account"
    theirs = await _draft(colleague, "paid 900 for lunch in cash today")
    founders = await _draft(founder)

    assert [d["id"] for d in (await employee.ok("get", "/capture/drafts"))["items"]] == [mine["id"]]
    assert (await employee.ok("get", "/capture/drafts?mine=false"))["total"] == 1  # cannot widen the view
    assert (await employee.ok("get", f"/capture/drafts/{mine['id']}"))["id"] == mine["id"]
    for other in (theirs["id"], founders["id"]):
        for method, path, body in (("get", f"/capture/drafts/{other}", None), ("get", f"/capture/drafts/{other}/readback", None),
                                   ("patch", f"/capture/drafts/{other}", {"memo": "x"}),
                                   ("post", f"/capture/drafts/{other}/clarify", {"field": "kind", "value": "note"}),
                                   ("post", f"/capture/drafts/{other}/discard", None)):
            fn = getattr(employee, method)
            r = await (fn(path) if method == "get" else fn(path, json=body))
            assert r.status_code == 404, (method, path)  # indistinguishable from "does not exist"
    assert (await employee.ok("get", "/capture/drafts?mine=true"))["total"] == 1
    assert (await founder.ok("get", "/capture/drafts"))["total"] == 3 and (await founder.ok("get", "/capture/drafts?mine=true"))["total"] == 1

    # Own draft: may answer the question, edit and discard — but never confirm.
    claimed = await employee.ok("post", f"/capture/drafts/{mine['id']}/clarify", {"field": "payment_account", "value": "reimbursement"})
    assert claimed["kind"] == "claim" and claimed["status"] == "draft"
    assert (await employee.ok("patch", f"/capture/drafts/{mine['id']}", {"memo": "Airport drop"}))["fields"]["memo"] == "Airport drop"
    denied = await employee.post(f"/capture/drafts/{mine['id']}/confirm")
    assert denied.status_code == 403 and denied.json()["error"]["details"]["missing"] == ["capture.review"]
    for method, path, body in (("post", "/capture/keyterms", {"term": "X"}), ("get", "/capture/keyterms/suggestions", None),
                               ("get", "/capture/usage", None), ("delete", f"/capture/keyterms/{uuid.uuid4()}", None)):
        fn = getattr(employee, method)
        r = await (fn(path) if method in ("get", "delete") else fn(path, json=body))
        assert r.status_code == 403, (method, path)
    assert (await employee.get("/ledger/accounts")).status_code == 403  # capture does not open the ledger
    assert (await employee.ok("post", f"/capture/drafts/{mine['id']}/discard"))["status"] == "discarded"
    assert accounts and (await founder.ok("get", "/ledger/journals"))["total"] == 0

    # Voice, documents and sync are open to capture.create; what they produce is still only theirs.
    voice = await employee.client.post("/api/v1/capture/voice", headers={"X-CSRF-Token": employee.csrf},
                                       files={"audio": ("a.wav", WAV, "audio/wav")})
    assert voice.status_code == 201
    synced = await employee.ok("post", "/capture/sync", {"items": [{"client_id": "emp-device-0001", "text": "chai 20 rupaye cash"}]})
    assert synced["results"][0]["status"] == "created"
    # Someone else's client_id is not a way to read their draft.
    await colleague.ok("post", "/capture/text", {"text": "paid 70 cash chai", "client_id": "colleague-00001"}, status=201)
    probe = await employee.post("/capture/text", {"text": "anything", "client_id": "colleague-00001"})
    assert probe.status_code == 409 and probe.json()["error"]["code"] == "client_id_in_use" and "chai" not in probe.text
    batch = await employee.ok("post", "/capture/sync", {"items": [{"client_id": "colleague-00001", "text": "anything"}]})
    assert batch["results"][0]["status"] == "failed" and batch["results"][0]["draft"] is None


async def test_role_matrix(world):
    founder = await world.founder()
    approver = await world.member(founder, "approver", "Anil Approver")  # capture.create + capture.read
    auditor = await world.member(founder, "auditor", "Anita Auditor")  # capture.read, read-only database role
    accountant = await world.member(founder, "accountant", "Arun Accountant")  # create + read + review
    draft = await _draft(founder)

    assert (await approver.ok("get", "/capture/drafts"))["total"] == 1  # capture.read sees everything
    assert (await approver.post(f"/capture/drafts/{draft['id']}/confirm")).status_code == 403
    assert (await approver.patch(f"/capture/drafts/{draft['id']}", {"memo": "x"})).status_code == 403  # not theirs, no review
    assert (await approver.post(f"/capture/drafts/{draft['id']}/discard")).status_code == 403
    assert (await approver.post("/capture/keyterms", {"term": "X"})).status_code == 403
    assert (await approver.ok("get", "/capture/usage"))["items"] == []

    assert (await auditor.ok("get", f"/capture/drafts/{draft['id']}"))["id"] == draft["id"]
    assert (await auditor.ok("get", f"/capture/drafts/{draft['id']}/readback"))["text"]
    assert (await auditor.ok("get", "/capture/keyterms"))["total"] == 0
    for method, path, body in (("post", "/capture/text", {"text": "paid 5 cash"}), ("post", "/capture/sync", {"items": [{"client_id": "aud-00000001", "text": "x"}]}),
                               ("patch", f"/capture/drafts/{draft['id']}", {"memo": "x"}),
                               ("post", f"/capture/drafts/{draft['id']}/confirm", None),
                               ("post", f"/capture/drafts/{draft['id']}/discard", None), ("post", "/capture/keyterms", {"term": "X"})):
        r = await getattr(auditor, method)(path, json=body)
        assert r.status_code == 403, (method, path)
    async with world.container.db.tenant(founder.org_id, auditor.user_id, db_role="auditor") as tx:
        assert await tx.fetch_val("SELECT count(*) FROM capture_drafts") == 1
        for statement in ("UPDATE capture_drafts SET status = 'discarded'",
                          "INSERT INTO capture_keyterms (org_id, term, term_normalized) VALUES (app.current_org(), 'a', 'a')",
                          "INSERT INTO ai_usage (org_id, capability, provider, model) VALUES (app.current_org(), 'c', 'p', 'm')",
                          "DELETE FROM capture_account_memory"):
            await tx.execute("SAVEPOINT s")
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement)
            assert exc.value.sqlstate == "42501", statement
            await tx.execute("ROLLBACK TO SAVEPOINT s")

    # A reviewer may edit and confirm someone else's draft; in a team that goes to approval, not to the ledger.
    edited = await accountant.ok("patch", f"/capture/drafts/{draft['id']}", {"memo": "Diwali snacks"})
    assert edited["fields"]["memo"] == "Diwali snacks"
    assert (await accountant.ok("post", f"/capture/drafts/{draft['id']}/confirm"))["status"] == "confirmed"
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 0

    # A frozen workspace is read-only for capture too.
    world.sql("UPDATE organizations SET status = 'frozen', frozen_reason = 'incident' WHERE id = %s", (founder.org_id,))
    assert (await founder.post("/capture/text", {"text": "paid 5 cash"})).status_code == 423
    assert (await founder.post(f"/capture/drafts/{draft['id']}/discard")).status_code == 423
    assert (await founder.get("/capture/drafts")).status_code == 200


async def test_ai_usage_is_append_only_and_drafts_cannot_be_erased(world, fake_ai):
    founder = await world.founder()
    await founder.client.post("/api/v1/capture/voice", headers={"X-CSRF-Token": founder.csrf},
                              files={"audio": ("a.wav", WAV, "audio/wav")})
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        assert await tx.fetch_val("SELECT count(*) FROM ai_usage") >= 1
        for statement in ("UPDATE ai_usage SET input_tokens = 0", "DELETE FROM ai_usage", "DELETE FROM capture_drafts",
                          "UPDATE capture_drafts SET created_by = gen_random_uuid()", "UPDATE capture_drafts SET source = 'email'"):
            await tx.execute("SAVEPOINT s")
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement)
            assert exc.value.sqlstate in ("42501", "KX010", "23503"), statement
            await tx.execute("ROLLBACK TO SAVEPOINT s")
