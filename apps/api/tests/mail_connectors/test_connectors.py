"""Connectors: webhooks (custom, Razorpay, Stripe), registry and secrets, exports, notes import."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import hmac
import io
import json
import time
import uuid
import xml.etree.ElementTree as ET
from datetime import date

import httpx
import pytest

from koshai import worker
from koshai.modules.connectors import notes
from tests.helpers import cr, dr
from tests.mail_connectors.support import (
    EICAR,
    razorpay_event,
    razorpay_headers,
    rows_containing,
    stripe_event,
    stripe_headers,
)

pytestmark = pytest.mark.asyncio


async def _connector(actor, provider: str, **extra):  # type: ignore[no-untyped-def]
    await actor.step_up()
    return await actor.ok("post", "/connectors", {"provider": provider, "display_name": f"{provider} live", **extra},
                          status=201)


async def _customer(actor) -> dict:  # type: ignore[no-untyped-def]
    return await actor.ok("post", "/commerce/customers", {"name": f"Customer {uuid.uuid4().hex[:6]}", "state_code": "KA",
                                                           "registration": "unregistered"}, status=201)


# --- custom HMAC webhook ----------------------------------------------------------------------
@pytest.mark.security
async def test_custom_webhook_forged_stale_duplicate(world) -> None:
    founder = await world.founder()
    conn = await _connector(founder, "custom_webhook")
    secret = conn["webhook_secret"]
    assert conn["webhook_path"] == f"/api/v1/inbound/{conn['id']}" and conn["has_webhook_secret"]
    raw = json.dumps({"id": "evt_1001", "event": "payment.captured", "amount_minor": 50000}).encode()
    ts = str(int(time.time()))
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
    url = f"/api/v1/inbound/{conn['id']}"

    def headers(s: str, t: str) -> dict[str, str]:
        return {"Content-Type": "application/json", "X-Kosh-Signature": f"sha256={s}", "X-Kosh-Timestamp": t}

    assert (await founder.client.post(url, content=raw, headers=headers("deadbeef", ts))).status_code == 403
    old = str(int(time.time()) - 600)
    old_sig = hmac.new(secret.encode(), f"{old}.".encode() + raw, hashlib.sha256).hexdigest()
    stale = await founder.client.post(url, content=raw, headers=headers(old_sig, old))
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "webhook_stale"
    assert (await founder.client.post(url, content=raw)).status_code == 403
    # Signature is checked before parsing: a forged non-JSON body is a 403, not a 422.
    assert (await founder.client.post(url, content=b"not json", headers=headers("00" * 32, ts))).status_code == 403

    ok1 = await founder.client.post(url, content=raw, headers=headers(sig, ts))
    assert ok1.status_code == 200 and ok1.json()["duplicate"] is False, ok1.text
    ok2 = await founder.client.post(url, content=raw, headers=headers(sig, ts))
    assert ok2.status_code == 200 and ok2.json()["duplicate"] is True
    events = await founder.ok("get", f"/connectors/{conn['id']}/events")
    assert events["total"] == 1 and events["items"][0]["summary"]["event"] == "payment.captured"


# --- Razorpay ---------------------------------------------------------------------------------
@pytest.mark.security
async def test_razorpay_webhook_records_receipt_once_out_of_order_safe(world) -> None:
    founder = await world.founder()
    conn = await _connector(founder, "razorpay")
    secret = conn["webhook_secret"]
    url = f"/api/v1/hooks/razorpay/{conn['id']}"
    customer = await _customer(founder)
    notes_ = {"koshai_customer_id": customer["id"]}
    now = int(time.time())

    async def send(raw: bytes, event_id: str, **kw):  # type: ignore[no-untyped-def]
        return await founder.client.post(url, content=raw, headers=razorpay_headers(secret, raw, event_id, **kw))

    captured = razorpay_event("payment.captured", "pay_A1", created_at=now - 60, notes=notes_)
    forged = await send(captured, "evt_r1", signature="0" * 64)
    assert forged.status_code == 403
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'webhook_rejected'",
                     (founder.org_id,))[0][0] == 1
    old = razorpay_event("payment.captured", "pay_OLD", created_at=now - 26 * 3600, notes=notes_)
    assert (await send(old, "evt_old")).status_code == 403

    # Concurrent duplicate deliveries: exactly one takes effect.
    first, second = await asyncio.gather(send(captured, "evt_r1"), send(captured, "evt_r1"))
    assert sorted([first.json()["duplicate"], second.json()["duplicate"]]) == [False, True], (first.text, second.text)
    winner = first if not first.json()["duplicate"] else second
    assert winner.json()["status"] == "processed"
    payment_id = winner.json()["event"]["payment_id"]
    assert payment_id

    # order.paid for the same payment (different event id): processed, but no second payment.
    order_paid = razorpay_event("order.paid", "pay_A1", created_at=now - 50, notes=notes_)
    again = await send(order_paid, "evt_r2")
    assert again.json()["status"] == "processed" and again.json()["event"]["payment_id"] == payment_id
    # An older 'authorized' arriving late changes nothing.
    late = await send(razorpay_event("payment.authorized", "pay_A1", created_at=now - 120, notes=notes_), "evt_r0")
    assert late.json()["status"] == "stale"
    state = world.sql("SELECT state FROM connector_objects WHERE org_id = %s AND external_id = 'pay_A1'",
                      (founder.org_id,))
    assert state == [("captured",)]

    pays = world.sql("SELECT amount_minor, fee_minor, idempotency_key, status FROM payments WHERE org_id = %s",
                     (founder.org_id,))
    assert len(pays) == 1 and pays[0][:3] == (118_000, 2_360, "razorpay:payment:pay_A1")
    assert pays[0][3] == "posted"  # solo workspace: posted through approvals
    # The gateway clearing account carries the net receipt; the ledger balances.
    totals = world.sql("SELECT sum(debit_minor), sum(credit_minor) FROM ledger_lines WHERE org_id = %s",
                       (founder.org_id,))
    assert totals[0][0] == totals[0][1] == 118_000
    # Payer contact details are not kept in the event log.
    assert rows_containing(world.admin_url, "+919999999999") == []

    unmatched = await send(razorpay_event("payment.captured", "pay_B2", created_at=now), "evt_r3")
    assert unmatched.status_code == 200 and unmatched.json()["status"] == "unmatched"
    refund = json.dumps({"event": "refund.processed", "created_at": now, "payload": {"refund": {"entity": {
        "id": "rfnd_1", "amount": 1000, "currency": "INR"}}}}).encode()
    assert (await send(refund, "evt_r4")).json()["status"] == "needs_review"
    assert world.sql("SELECT count(*) FROM payments WHERE org_id = %s", (founder.org_id,))[0][0] == 1


# --- Stripe -----------------------------------------------------------------------------------
@pytest.mark.security
async def test_stripe_webhook_signature_window_and_dedup(world) -> None:
    founder = await world.founder()
    whsec = "whsec_" + "k" * 32
    missing = await founder.post("/connectors", {"provider": "stripe", "display_name": "Stripe"})
    assert missing.status_code == 422
    conn = await _connector(founder, "stripe", webhook_secret=whsec)
    assert "webhook_secret" not in conn  # a secret the caller supplied is never echoed
    url = f"/api/v1/hooks/stripe/{conn['id']}"
    customer = await _customer(founder)
    raw = stripe_event("evt_S1", "payment_intent.succeeded", "pi_1", metadata={"koshai_customer_id": customer["id"]})

    stale = await founder.client.post(url, content=raw, headers=stripe_headers(whsec, raw, ts=int(time.time()) - 301))
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "webhook_stale"
    bad = await founder.client.post(url, content=raw, headers=stripe_headers(whsec, raw, signature="1" * 64))
    assert bad.status_code == 403
    malformed = await founder.client.post(url, content=raw, headers={"Stripe-Signature": "v1=abc"})
    assert malformed.status_code == 403
    tampered = raw.replace(b"50000", b"99999")
    assert (await founder.client.post(url, content=tampered, headers=stripe_headers(whsec, raw))).status_code == 403

    ok = await founder.client.post(url, content=raw, headers=stripe_headers(whsec, raw, extra_bad=True))
    assert ok.status_code == 200 and ok.json()["status"] == "processed", ok.text
    dup = await founder.client.post(url, content=raw, headers=stripe_headers(whsec, raw))
    assert dup.json()["duplicate"] is True
    charge = json.dumps({"id": "evt_S2", "type": "charge.succeeded", "created": int(time.time()), "data": {"object": {
        "id": "ch_1", "payment_intent": "pi_1", "amount": 50000, "amount_captured": 50000, "currency": "inr",
        "metadata": {"koshai_customer_id": customer["id"]}}}}).encode()
    second = await founder.client.post(url, content=charge, headers=stripe_headers(whsec, charge))
    assert second.json()["status"] == "processed"
    assert world.sql("SELECT count(*) FROM payments WHERE org_id = %s", (founder.org_id,))[0][0] == 1
    # The Razorpay endpoint does not accept a Stripe connector.
    wrong = await founder.client.post(f"/api/v1/hooks/razorpay/{conn['id']}", content=raw,
                                      headers=razorpay_headers(whsec, raw, "evt_x"))
    assert wrong.status_code == 403


# --- registry ---------------------------------------------------------------------------------
@pytest.mark.security
async def test_tokens_are_encrypted_never_returned_and_quarantine_is_honoured(world) -> None:
    founder = await world.founder()
    token = "secret_notion_" + uuid.uuid4().hex
    conn = await _connector(founder, "notion")
    assert conn["status"] == "needs_reauth" and conn["has_credentials"] is False
    run = await founder.ok("post", f"/connectors/{conn['id']}/sync")
    assert run["status"] == "needs_reauth"

    await founder.step_up()
    updated = await founder.ok("put", f"/connectors/{conn['id']}/credentials", {"token": token})
    assert updated["status"] == "active" and updated["has_credentials"] is True
    listed = await founder.get("/connectors")
    assert token not in listed.text and "credentials_enc" not in listed.text
    assert rows_containing(world.admin_url, token) == []  # ciphertext only, nothing in audit or events

    zoho = await _connector(founder, "zoho_books")
    oauth = await founder.get(f"/connectors/{zoho['id']}/oauth/start")
    assert oauth.status_code == 503 and oauth.json()["error"]["code"] == "oauth_not_configured"

    hook = await _connector(founder, "razorpay")
    world.sql("INSERT INTO events (org_id, type, payload) VALUES (%s, 'trust.connectors_quarantined', '{}')",
              (founder.org_id,))
    await worker.drain(world.container)
    statuses = {r["provider"]: r["status"] for r in (await founder.ok("get", "/connectors"))["items"]}
    assert statuses["razorpay"] == statuses["notion"] == "quarantined"
    raw = razorpay_event("payment.captured", "pay_Q", notes={})
    blocked = await founder.client.post(f"/api/v1/hooks/razorpay/{hook['id']}", content=raw,
                                        headers=razorpay_headers(hook["webhook_secret"], raw, "evt_q"))
    assert blocked.status_code == 503  # the provider retries after release; nothing is lost
    assert (await founder.post(f"/connectors/{conn['id']}/sync")).status_code == 409
    enable = await founder.patch(f"/connectors/{hook['id']}", {"enabled": True})
    assert enable.status_code == 409


# --- exports ----------------------------------------------------------------------------------
async def test_tally_and_zoho_exports_balance(world) -> None:
    founder = await world.founder()
    today = date.today()
    await founder.journal([dr("bank_primary", "1180.50"), cr("revenue_sales", "1000.25"), cr("gst_output_igst", "180.25")],
                          narration='=HYPERLINK("http://evil.example")')
    await founder.journal([dr("rent_expense", 25000), cr("bank_primary", 25000)], narration="Office rent")
    expected = world.sql("SELECT sum(debit_minor), sum(credit_minor), count(DISTINCT entry_id) FROM ledger_lines "
                         "WHERE org_id = %s AND entry_date = %s", (founder.org_id, today))[0]
    assert expected[0] == expected[1]

    tally = await founder.get(f"/connectors/export/tally?date_from={today}&date_to={today}")
    assert tally.status_code == 200 and "<ENVELOPE>" in tally.text
    assert int(tally.headers["x-koshai-total-debit-minor"]) == expected[0]
    root = ET.fromstring(tally.content)
    vouchers = root.findall(".//VOUCHER")
    assert len(vouchers) == expected[2]
    debit_total = 0
    for voucher in vouchers:
        amounts = [int(a.text.replace(".", "")) for a in voucher.iter("AMOUNT")]  # type: ignore[union-attr]
        assert sum(amounts) == 0  # every voucher balances
        debit_total += -sum(a for a in amounts if a < 0)
    assert debit_total == expected[0]

    zoho = await founder.get(f"/connectors/export/zoho?date_from={today}&date_to={today}")
    assert zoho.status_code == 200
    rows = list(csv.DictReader(io.StringIO(zoho.content.decode("utf-8-sig"))))
    debit = sum(int(r["Debit"].replace(".", "")) for r in rows if r["Debit"])
    credit = sum(int(r["Credit"].replace(".", "")) for r in rows if r["Credit"])
    assert debit == credit == expected[0]
    assert all(not r["Notes"].startswith("=") for r in rows)
    assert any(r["Notes"].startswith("'=HYPERLINK") for r in rows)
    assert (await founder.get(f"/connectors/export/zoho?date_from={today}&date_to=2000-01-01")).status_code == 422
    audits = world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action = 'connectors.export_generated'",
                       (founder.org_id,))
    assert audits[0][0] == 2


# --- notes ------------------------------------------------------------------------------------
async def test_obsidian_import_lists_action_items_and_survives_malformed_markdown(world) -> None:
    founder = await world.founder()
    note = (b"---\ntitle: Finance\ntags: [money\n---\n# Week\n- [ ] Pay [[Acme Cloud|Acme]] invoice \xe2\x82\xb911,800 "
            b"\xf0\x9f\x93\x85 2026-05-05\n- [x] Done already\n* [ ] File TDS return due:2026-07-31\n"
            b"TODO: chase **Beta Corp** for Rs. 4,500\n```\n- [ ] not a task inside code\n")
    broken = b"[[[[ ]] ** - [ ] \x00\xff\xfe ``` - [ ]\n- [ ]\n- [ ] [unclosed](link\n" + b"#" * 5000
    files = [("files", ("finance.md", note, "text/markdown")), ("files", ("broken.md", broken, "text/markdown")),
             ("files", ("virus.md", EICAR, "text/markdown"))]
    res = await founder.client.post("/api/v1/connectors/notes/obsidian", files=files,
                                    headers={"X-CSRF-Token": founder.csrf})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["files"][2]["rejected"] and body["files"][0]["items"] == 3
    items = (await founder.ok("get", "/connectors/notes/action-items?status=pending_review"))["items"]
    by_text = {i["text"]: i for i in items}
    pay = by_text["Pay Acme invoice ₹11,800 📅 2026-05-05"]
    assert pay["amount_minor"] == 1_180_000 and pay["due_on"] == "2026-05-05"
    assert by_text["File TDS return due:2026-07-31"]["due_on"] == "2026-07-31"
    assert by_text["chase Beta Corp for Rs. 4,500"]["amount_minor"] == 450_000
    assert not any("inside code" in t or "Done already" in t for t in by_text)
    # Only items are stored, never the note.
    assert rows_containing(world.admin_url, "tags: [money") == []

    again = await founder.client.post("/api/v1/connectors/notes/obsidian", files=files[:1],
                                      headers={"X-CSRF-Token": founder.csrf})
    assert again.json()["created"] == 0
    accepted = await founder.ok("post", f"/connectors/notes/action-items/{pay['id']}/accept")
    assert accepted["status"] == "accepted" and accepted["capture_draft_id"]
    assert (await founder.post(f"/connectors/notes/action-items/{pay['id']}/dismiss")).status_code == 409
    other = by_text["File TDS return due:2026-07-31"]
    assert (await founder.ok("post", f"/connectors/notes/action-items/{other['id']}/dismiss"))["status"] == "dismissed"


async def test_notion_adapter_with_token(world, monkeypatch) -> None:
    founder = await world.founder()
    page_id = "0f1e2d3c4b5a69788796a5b4c3d2e1f0"
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.headers["authorization"] != "Bearer notion-good-token":
            return httpx.Response(401, json={"message": "unauthorized"})
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"results": [{"id": page_id, "properties": {
                "Name": {"type": "title", "title": [{"plain_text": "Ops"}]}}}]})
        return httpx.Response(200, json={"results": [
            {"type": "to_do", "to_do": {"checked": False, "rich_text": [{"plain_text": "Renew GST cert ₹2,000"}]}},
            {"type": "to_do", "to_do": {"checked": True, "rich_text": [{"plain_text": "old"}]}},
            {"type": "paragraph", "paragraph": {}}, "junk"]})

    monkeypatch.setattr(notes, "notion_transport", httpx.MockTransport(handler))
    conn = await _connector(founder, "notion", token="notion-good-token")
    run = await founder.ok("post", f"/connectors/{conn['id']}/sync")
    assert run["status"] == "completed" and run["items_processed"] == 1
    items = (await founder.ok("get", "/connectors/notes/action-items"))["items"]
    assert [(i["source"], i["text"], i["amount_minor"]) for i in items] == [("notion", "Renew GST cert ₹2,000", 200_000)]
    assert calls == ["/v1/search", f"/v1/blocks/{page_id}/children"]

    await founder.step_up()
    await founder.ok("put", f"/connectors/{conn['id']}/credentials", {"token": "notion-bad-token"})
    run = await founder.ok("post", f"/connectors/{conn['id']}/sync")
    assert run["status"] == "needs_reauth"
    assert (await founder.ok("get", f"/connectors/{conn['id']}"))["status"] == "needs_reauth"


@pytest.mark.security
async def test_connectors_are_tenant_isolated(world) -> None:
    a = await world.founder("Alpha")
    b = await world.founder("Beta")
    conn_a = await _connector(a, "razorpay")
    conn_b = await _connector(b, "razorpay")
    assert (await b.get(f"/connectors/{conn_a['id']}")).status_code == 404
    assert (await b.get(f"/connectors/{conn_a['id']}/events")).status_code == 404
    assert (await b.ok("get", "/connectors"))["total"] == 1
    # A delivery signed with B's secret cannot land in A's connector.
    raw = razorpay_event("payment.captured", "pay_X", notes={})
    cross = await b.client.post(f"/api/v1/hooks/razorpay/{conn_a['id']}", content=raw,
                                headers=razorpay_headers(conn_b["webhook_secret"], raw, "evt_x"))
    assert cross.status_code == 403
    accountant = await world.member(a, "accountant")
    assert (await accountant.ok("get", "/connectors"))["total"] == 1
    assert (await accountant.post("/connectors", {"provider": "tally", "display_name": "T"})).status_code == 403
    employee = await world.member(a, "employee")
    assert (await employee.get("/connectors")).status_code == 403
