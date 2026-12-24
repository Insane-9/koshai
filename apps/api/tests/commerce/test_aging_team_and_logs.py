"""Aging in every bucket as of a date, a finance-manager maker in a team workspace, auditor read-only on
every commerce write, and card numbers kept out of the logs."""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
import structlog

from tests.commerce.helpers import (
    TODAY,
    approve,
    bill,
    customer,
    iline,
    invoice,
    line,
    pay,
    pay_body,
    tied,
    vendor,
)

# days past due -> bucket on TODAY; amounts differ so no two bills look like near-duplicates.
SPREAD = ((-10, "current", 1_000), (10, "1_30", 2_000), (45, "31_60", 3_000), (75, "61_90", 4_000), (120, "90_plus", 5_000))


async def test_ar_and_ap_aging_fill_every_bucket_as_of_a_date_and_tie_to_the_ledger(world):
    founder = await world.founder()
    cust = await customer(founder)
    supplier = await vendor(founder, "Hosur Fabricators")
    invoices, bills = {}, {}
    for overdue, bucket, rupees in SPREAD:
        due = TODAY - timedelta(days=overdue)
        issued = due - timedelta(days=15)
        invoices[bucket] = await invoice(founder, cust["id"], [iline(rupees)], on=issued, due_date=due.isoformat())
        bills[bucket] = await bill(founder, supplier["id"], f"HF-{rupees}", [line(rupees + 7)], on=issued,
                                   due_date=due.isoformat())
        assert bills[bucket]["status"] == "posted" and bills[bucket]["tds_minor"] == 0

    ar = await tied(founder, "ar", 15_000_00)
    assert ar["buckets"] == {b: r * 100 for _, b, r in SPREAD}
    assert {i["number"]: i["bucket"] for i in ar["items"]} == {invoices[b]["number"]: b for _, b, _ in SPREAD}
    assert ar["by_party"][0]["90_plus"] == 5_000_00 and ar["by_party"][0]["total_minor"] == 15_000_00
    ap = await tied(founder, "ap", 15_035_00)
    assert ap["buckets"] == {b: (r + 7) * 100 for _, b, r in SPREAD}

    # As of 50 days ago: documents issued later do not exist yet, and every age is measured from that day.
    past = TODAY - timedelta(days=50)
    then = await tied(founder, "ar", as_of=past)
    # issued <= past: 31_60 (issued 60 days ago, due 45 ago -> not yet due then), 61_90 (due 75 ago -> 25 overdue),
    # 90_plus (due 120 ago -> 70 overdue).
    assert then["buckets"] == {"current": 3_000_00, "1_30": 4_000_00, "31_60": 0, "61_90": 5_000_00, "90_plus": 0}
    assert (await tied(founder, "ap", as_of=past))["buckets"]["61_90"] == 5_007_00

    # A partial receipt and a partial payment move the oldest bucket, and the books still agree.
    await pay(founder, "inbound", cust["id"], 3_000_00, [{"invoice_id": invoices["90_plus"]["id"], "amount_minor": 3_000_00}])
    await pay(founder, "outbound", supplier["id"], 5_007_00, [{"bill_id": bills["90_plus"]["id"], "amount_minor": 5_007_00}])
    ar = await tied(founder, "ar", 12_000_00)
    assert ar["buckets"]["90_plus"] == 2_000_00
    ap = await tied(founder, "ap", 10_028_00)
    assert ap["buckets"]["90_plus"] == 0 and len(ap["items"]) == 4
    # The receipt is dated today: as of yesterday the full amount was still open.
    assert (await tied(founder, "ar", as_of=TODAY - timedelta(days=1)))["buckets"]["90_plus"] == 5_000_00

    bad = await founder.get("/commerce/aging/xx")
    assert bad.status_code in (404, 422)


@pytest.mark.security
async def test_finance_manager_maker_waits_for_a_second_approver_and_cannot_approve_their_own(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    v = await vendor(cfo, "Shakti Couriers")
    cust = await customer(cfo, "Vega Retail")

    b = await bill(cfo, v["id"], "SC-1", [line(12000)])
    assert b["status"] == "submitted" and b["approval_status"] == "pending" and b["posted_entry_id"] is None
    own = await cfo.post(f"/approvals/{b['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403
    early = await cfo.post("/commerce/payments", pay_body("outbound", v["id"], 12_000_00,
                                                          [{"bill_id": b["id"], "amount_minor": 12_000_00}]))
    assert early.status_code in (409, 422)  # nothing payable until the bill is posted
    await tied(founder, "ap", 0)
    await approve(founder, b["approval_request_id"])
    assert (await cfo.ok("get", f"/commerce/bills/{b['id']}"))["status"] == "posted"
    await tied(founder, "ap", 12_000_00)

    payment = await pay(cfo, "outbound", v["id"], 12_000_00, [{"bill_id": b["id"], "amount_minor": 12_000_00}])
    assert payment["status"] == "submitted" and payment["posted_entry_id"] is None
    own = await cfo.post(f"/approvals/{payment['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403
    assert (await cfo.ok("get", f"/commerce/payments/{payment['id']}"))["status"] == "submitted"
    await tied(founder, "ap", 12_000_00)
    await approve(founder, payment["approval_request_id"])
    assert (await cfo.ok("get", f"/commerce/payments/{payment['id']}"))["status"] == "posted"
    assert (await cfo.ok("get", f"/commerce/bills/{b['id']}"))["payment_status"] == "paid"
    await tied(founder, "ap", 0)

    # The receivables side follows the same rule.
    inv = await invoice(cfo, cust["id"], [iline(8000)])
    assert inv["status"] == "submitted"
    assert (await cfo.post(f"/approvals/{inv['approval_request_id']}/decide",
                           {"decision": "approve", "version": 1})).status_code == 403
    await approve(founder, inv["approval_request_id"])
    receipt = await pay(cfo, "inbound", cust["id"], 8_000_00, [{"invoice_id": inv["id"], "amount_minor": 8_000_00}])
    assert receipt["status"] == "submitted"
    assert (await cfo.post(f"/approvals/{receipt['approval_request_id']}/decide",
                           {"decision": "approve", "version": 1})).status_code == 403
    await approve(founder, receipt["approval_request_id"])
    await tied(founder, "ar", 0)
    decided = world.sql("SELECT r.subject_type, d.decided_by FROM approval_decisions d JOIN approval_requests r "
                        "ON r.id = d.request_id WHERE r.org_id = %s", (founder.org_id,))
    assert decided and all(actor == founder.user_id for _, actor in decided)


@pytest.mark.security
async def test_auditor_is_read_only_on_every_commerce_write(world):
    founder = await world.founder()
    v = await vendor(founder)
    cust = await customer(founder)
    b = await bill(founder, v["id"], "AUD-1", [line(1000)])
    draft = await bill(founder, v["id"], "AUD-2", [line(2000)], submit=False)
    inv = await invoice(founder, cust["id"], [iline(1000)])
    receipt = await pay(founder, "inbound", cust["id"], 1_500_00, [{"invoice_id": inv["id"], "amount_minor": 1_000_00}])
    po = await founder.ok("post", "/commerce/purchase-orders", {"vendor_id": v["id"], "po_date": TODAY.isoformat(), "lines": [
        {"description": "x", "rate_minor": 100, "account": "office_expense"}]}, status=201)
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    await auditor.step_up()

    reads = ("/commerce/vendors", "/commerce/customers", "/commerce/bills", "/commerce/invoices", "/commerce/payments",
             "/commerce/purchase-orders", "/commerce/vendor-bank-changes", "/commerce/luts", "/commerce/ar-reminders")
    for path in reads:
        assert (await auditor.ok("get", path))["total"] >= 0, path
    assert (await auditor.ok("get", "/commerce/aging/ar"))["ties_to_ledger"]["ok"]

    writes = [
        ("post", "/commerce/vendors", {"name": "X Traders", "state_code": "KA"}),
        ("patch", f"/commerce/vendors/{v['id']}", {"name": "Renamed"}),
        ("post", f"/commerce/vendors/{v['id']}/verify", None),
        ("post", f"/commerce/vendors/{v['id']}/bank-changes", {"upi_id": "audit@okaxis"}),
        ("post", f"/commerce/vendors/{v['id']}/freeze", {"reason": "Auditor should not be able to do this"}),
        ("post", "/commerce/customers", {"name": "Y Retail", "state_code": "KA"}),
        ("patch", f"/commerce/customers/{cust['id']}", {"name": "Renamed"}),
        ("post", "/commerce/purchase-orders", {"vendor_id": v["id"], "po_date": TODAY.isoformat(), "lines": [
            {"description": "x", "rate_minor": 100, "account": "office_expense"}]}),
        ("post", f"/commerce/purchase-orders/{po['id']}/submit", None),
        ("post", "/commerce/bills", {"vendor_id": v["id"], "invoice_number": "AUD-3", "bill_date": TODAY.isoformat(),
                                     "lines": [line(10)]}),
        ("put", f"/commerce/bills/{draft['id']}", {"vendor_id": v["id"], "invoice_number": "AUD-2",
                                                   "bill_date": TODAY.isoformat(), "lines": [line(10)]}),
        ("post", f"/commerce/bills/{draft['id']}/submit", None),
        ("post", f"/commerce/bills/{draft['id']}/override-match", {"reason": "An auditor overriding a match"}),
        ("post", f"/commerce/bills/{b['id']}/reverse", {"reason": "An auditor reversing a bill"}),
        ("post", "/commerce/invoices", {"customer_id": cust["id"], "invoice_date": TODAY.isoformat(), "lines": [iline(1)]}),
        ("post", "/commerce/payments", pay_body("outbound", v["id"], 1_000_00, [{"bill_id": b["id"], "amount_minor": 1_000_00}])),
        ("post", f"/commerce/payments/{receipt['id']}/apply", {"invoice_id": inv["id"], "amount_minor": 1}),
        ("post", "/commerce/luts", {"lut_number": "AD2903260009", "valid_from": "2026-04-01", "valid_to": "2027-03-31"}),
        ("post", "/commerce/ar-reminders/draft", {}),
        ("put", "/commerce/settings", {"match_price_tolerance_bps": 500}),
    ]
    for method, path, body in writes:
        r = await getattr(auditor, method)(path, body)
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])
        assert r.json()["error"]["code"] in ("read_only", "forbidden"), (path, r.json())
    assert (await founder.ok("get", "/commerce/vendors"))["total"] == 1
    assert (await founder.ok("get", f"/commerce/bills/{draft['id']}"))["status"] == "draft"


@pytest.mark.security
async def test_card_numbers_never_reach_the_logs(world, caplog, capsys):
    founder = await world.founder()
    pan, spaced = "4111111111111111", "4111 1111 1111 1111"
    caplog.set_level(logging.DEBUG)
    with structlog.testing.capture_logs() as events:
        for body in ({"nickname": f"Ops {spaced}", "last4": "1111", "issuer": "Acme Bank"},
                     {"nickname": "Ops", "last4": pan, "issuer": "Acme Bank"}):
            r = await founder.post("/cards", body)
            assert r.status_code == 422 and pan not in r.text and spaced not in r.text
        r = await founder.get(f"/cards/transactions?q={pan}")
        assert r.status_code == 422 and r.json()["error"]["code"] == "card_number_not_allowed"
        card = await founder.ok("post", "/cards", {"nickname": "Ops", "last4": "4321", "issuer": "Acme Bank"}, status=201)
        dirty = (f"Date,Transaction Details,Amount (INR),Dr/Cr,Ref No\n{TODAY.strftime('%d/%m/%Y')},"
                 f"CARD {spaced} SWIPE,\"99.00\",Dr,R1\n").encode()
        r = await founder.post(f"/cards/{card['id']}/statements", files={"file": ("s.csv", dirty, "text/csv")})
        assert r.status_code == 422 and r.json()["error"]["code"] == "card_number_in_statement"
    assert any(e.get("event") == "http" for e in events)  # the request log ran, and was captured
    # The test's own HTTP client (httpx) logs the URL it requested; that is the caller's side, not the server's.
    server_records = [r.getMessage() for r in caplog.records if not r.name.startswith(("httpx", "httpcore"))]
    logged = repr(events) + "\n".join(server_records) + "".join(capsys.readouterr())
    for needle in (pan, spaced, "4111-1111"):
        assert needle not in logged
