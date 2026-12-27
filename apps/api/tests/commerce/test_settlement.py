"""Settlement edge cases: TDS-netted receipts and payments, partials, advances, credit / debit notes,
multi-currency, and the aging tie-out to the ledger in every state."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta

from tests.commerce.helpers import (
    CODE,
    TODAY,
    bill,
    customer,
    entry_lines,
    iline,
    invoice,
    line,
    pay,
    pay_body,
    tied,
    vendor,
)

L = 100_000_00  # one lakh rupees in paise


async def test_one_lakh_invoice_settled_with_ninety_thousand_cash_and_ten_thousand_tds(world):
    founder = await world.founder()
    cust = await customer(founder)
    inv = await invoice(founder, cust["id"], [iline(100000)])
    assert inv["status"] == "posted" and inv["total_minor"] == L
    await tied(founder, "ar", L)

    receipt = await pay(founder, "inbound", cust["id"], 90_000_00,
                        [{"invoice_id": inv["id"], "amount_minor": 90_000_00, "tds_minor": 10_000_00}])
    assert receipt["status"] == "posted" and receipt["tds_minor"] == 10_000_00
    lines = await entry_lines(founder, receipt["posted_entry_id"])
    assert lines == {CODE["bank"]: (90_000_00, 0), CODE["tds_receivable"]: (10_000_00, 0), CODE["ar"]: (0, L)}
    paid = await founder.ok("get", f"/commerce/invoices/{inv['id']}")
    assert paid["outstanding_minor"] == 0
    await tied(founder, "ar", 0)


async def test_vendor_fee_of_one_lakh_is_paid_ninety_thousand_with_ten_thousand_tds_payable(world):
    founder = await world.founder()
    v = await vendor(founder, "Nair & Co Chartered Accountants", pan="AAAFN1234C", default_tds_key="professional_fees")
    assert v["pan_masked"].endswith("234C") and "AAAFN" not in v["pan_masked"] and v["tds_payee_type"] == "other"
    b = await bill(founder, v["id"], "NC/001", [line(100000)])
    assert b["status"] == "posted" and b["tds_minor"] == 10_000_00 and b["cash_payable_minor"] == 90_000_00
    citation = b["tax_detail"]["tds"]["rule"]
    assert citation["verification_status"] == "unverified" and citation["regime"] == "ITA_2025"
    booked = await entry_lines(founder, b["posted_entry_id"])
    assert booked[CODE["ap"]] == (0, L) and CODE["tds_payable"] not in booked
    await tied(founder, "ap", L)

    payment = await pay(founder, "outbound", v["id"], 90_000_00, [{"bill_id": b["id"], "amount_minor": 90_000_00}])
    assert payment["status"] == "posted" and payment["tds_minor"] == 10_000_00
    lines = await entry_lines(founder, payment["posted_entry_id"])
    assert lines == {CODE["ap"]: (L, 0), CODE["bank"]: (0, 90_000_00), CODE["tds_payable"]: (0, 10_000_00)}
    after = await founder.ok("get", f"/commerce/bills/{b['id']}")
    assert after["payment_status"] == "paid" and after["tds_withheld_minor"] == 10_000_00
    await tied(founder, "ap", 0)


async def test_partial_vendor_payments_withhold_tds_in_proportion_with_no_residual(world):
    founder = await world.founder()
    v = await vendor(founder, "Studio Kiln", pan="AAAFK1234C", default_tds_key="professional_fees")
    b = await bill(founder, v["id"], "SK-7", [line(100000)])
    first = await pay(founder, "outbound", v["id"], 30_000_00, [{"bill_id": b["id"], "amount_minor": 30_000_00}])
    assert first["tds_minor"] == 3_333_33  # 10,000 × 30,000 / 90,000, half-up
    mid = await founder.ok("get", f"/commerce/bills/{b['id']}")
    assert mid["payment_status"] == "partial" and mid["cash_payable_minor"] == 60_000_00
    too_much = await founder.post("/commerce/payments", pay_body("outbound", v["id"], 60_000_01,
                                                                 [{"bill_id": b["id"], "amount_minor": 60_000_01}]))
    assert too_much.status_code == 409 and too_much.json()["error"]["code"] == "over_settled"
    last = await pay(founder, "outbound", v["id"], 60_000_00, [{"bill_id": b["id"], "amount_minor": 60_000_00}])
    assert last["tds_minor"] == 6_666_67
    done = await founder.ok("get", f"/commerce/bills/{b['id']}")
    assert done["outstanding_minor"] == 0 and done["tds_withheld_minor"] == done["tds_minor"] == 10_000_00
    await tied(founder, "ap", 0)


async def test_partial_receipts_across_documents_over_allocation_and_advances(world):
    founder = await world.founder()
    cust = await customer(founder)
    a = await invoice(founder, cust["id"], [iline(50000)])
    b = await invoice(founder, cust["id"], [iline(30000)])
    assert tied_total(await tied(founder, "ar")) == 80_000_00

    await pay(founder, "inbound", cust["id"], 60_000_00, [{"invoice_id": a["id"], "amount_minor": 50_000_00},
                                                         {"invoice_id": b["id"], "amount_minor": 10_000_00}])
    report = await tied(founder, "ar", 20_000_00)
    assert report["by_party"][0]["party_id"] == cust["id"] and report["by_party"][0]["total_minor"] == 20_000_00
    await tied(founder, "ar", 0, as_of=TODAY - timedelta(days=1))  # nothing existed yesterday, in both books

    over = await founder.post("/commerce/payments", pay_body("inbound", cust["id"], 25_000_00,
                                                             [{"invoice_id": b["id"], "amount_minor": 25_000_00}]))
    assert over.status_code == 409 and over.json()["error"]["code"] == "over_settled"
    spread = await founder.post("/commerce/payments", pay_body("inbound", cust["id"], 5_000_00,
                                                               [{"invoice_id": b["id"], "amount_minor": 6_000_00}]))
    assert spread.status_code == 422 and spread.json()["error"]["code"] == "over_allocated"
    twice = await founder.post("/commerce/payments", pay_body("inbound", cust["id"], 2_00, [
        {"invoice_id": b["id"], "amount_minor": 1_00}, {"invoice_id": b["id"], "amount_minor": 1_00}]))
    assert twice.status_code == 422

    # Pays the rest and leaves ₹10,000 on account: it is a customer advance, not a negative receivable.
    receipt = await pay(founder, "inbound", cust["id"], 30_000_00, [{"invoice_id": b["id"], "amount_minor": 20_000_00}])
    assert receipt["unallocated_minor"] == 10_000_00
    lines = await entry_lines(founder, receipt["posted_entry_id"])
    assert lines[CODE["customer_advances"]] == (0, 10_000_00) and lines[CODE["ar"]] == (0, 20_000_00)
    report = await tied(founder, "ar", 0)
    assert report["unapplied_advances_minor"] == 10_000_00

    later = await invoice(founder, cust["id"], [iline(15000)])
    await tied(founder, "ar", 15_000_00)
    greedy = await founder.post(f"/commerce/payments/{receipt['id']}/apply", {"invoice_id": later["id"], "amount_minor": 10_000_01})
    assert greedy.status_code == 409
    applied = await founder.ok("post", f"/commerce/payments/{receipt['id']}/apply",
                               {"invoice_id": later["id"], "amount_minor": 10_000_00})
    assert applied["unallocated_minor"] == 0
    application = next(x for x in applied["allocations"] if x["kind"] == "advance_application")
    assert application["status"] == "posted"
    assert await entry_lines(founder, application["entry_id"]) == {
        CODE["customer_advances"]: (10_000_00, 0), CODE["ar"]: (0, 10_000_00)}
    report = await tied(founder, "ar", 5_000_00)
    assert report["unapplied_advances_minor"] == 0
    statement = await founder.ok("get", f"/commerce/parties/{cust['id']}/statement?date_from={TODAY}&date_to={TODAY}")
    assert statement["closing_balance_minor"] == 5_000_00 and statement["opening_balance_minor"] == 0
    wc = await founder.ok("get", "/commerce/working-capital")
    assert wc["receivables_minor"] == 5_000_00 and wc["credit_sales_minor"] == 95_000_00 and wc["dso_days"] is None  # too early to say
    wc = await founder.ok("get", f"/commerce/working-capital?as_of={TODAY + timedelta(days=40)}")
    assert wc["dso_days"] == "4.7"


def tied_total(report):
    return report["total_minor"]


async def test_credit_note_debit_note_and_unapplied_credit_against_a_later_invoice(world):
    founder = await world.founder()
    cust = await customer(founder)
    inv = await invoice(founder, cust["id"], [iline(100000, gst=1800)])
    assert inv["total_minor"] == 118_000_00 and inv["cgst_minor"] == inv["sgst_minor"] == 9_000_00
    assert inv["supply_type"] == "intra_state" and inv["tax_detail"]["unverified_rules"] is True

    too_big = await founder.post("/commerce/invoices", {
        "customer_id": cust["id"], "invoice_date": TODAY.isoformat(), "doc_type": "credit_note",
        "original_invoice_id": inv["id"], "lines": [iline(100001, gst=1800)]})
    assert too_big.status_code == 422 and too_big.json()["error"]["code"] == "credit_exceeds_invoice"
    orphan = await founder.post("/commerce/invoices", {"customer_id": cust["id"], "invoice_date": TODAY.isoformat(),
                                                       "doc_type": "credit_note", "lines": [iline(10)]})
    assert orphan.status_code == 422

    note = await invoice(founder, cust["id"], [iline(20000, gst=1800)], doc_type="credit_note",
                         original_invoice_id=inv["id"], reason="Scope reduced")
    assert note["status"] == "posted" and note["number"].startswith("CN/") and note["original_invoice_id"] == inv["id"]
    assert await entry_lines(founder, note["posted_entry_id"]) == {
        CODE["ar"]: (0, 23_600_00), "4000": (20_000_00, 0), CODE["cgst_out"]: (1_800_00, 0), CODE["sgst_out"]: (1_800_00, 0)}
    assert note["outstanding_minor"] == 0  # applied to its invoice on posting
    assert (await founder.ok("get", f"/commerce/invoices/{inv['id']}"))["outstanding_minor"] == 94_400_00
    await tied(founder, "ar", 94_400_00)

    debit = await invoice(founder, cust["id"], [iline(5000, gst=1800)], doc_type="debit_note",
                          original_invoice_id=inv["id"], reason="Additional licences")
    assert debit["number"].startswith("DN/") and debit["total_minor"] == 5_900_00
    await tied(founder, "ar", 100_300_00)

    await pay(founder, "inbound", cust["id"], 100_300_00, [{"invoice_id": inv["id"], "amount_minor": 94_400_00},
                                                          {"invoice_id": debit["id"], "amount_minor": 5_900_00}])
    await tied(founder, "ar", 0)

    # A credit note against a fully paid invoice stays open as a credit...
    second = await invoice(founder, cust["id"], [iline(10000, gst=1800)], doc_type="credit_note",
                           original_invoice_id=inv["id"], reason="Goodwill credit")
    assert second["outstanding_minor"] == 11_800_00
    report = await tied(founder, "ar", -11_800_00)
    assert [i["doc_type"] for i in report["items"]] == ["credit_note"]
    # ...until it is applied to a later invoice.
    nxt = await invoice(founder, cust["id"], [iline(50000, gst=1800)])
    await tied(founder, "ar", 47_200_00)
    over = await founder.post(f"/commerce/invoices/{second['id']}/apply-credit", {"invoice_id": nxt["id"], "amount_minor": 11_800_01})
    assert over.status_code == 409
    applied = await founder.ok("post", f"/commerce/invoices/{second['id']}/apply-credit",
                               {"invoice_id": nxt["id"], "amount_minor": 11_800_00})
    assert applied["outstanding_minor"] == 0
    assert (await founder.ok("get", f"/commerce/invoices/{nxt['id']}"))["outstanding_minor"] == 47_200_00
    report = await tied(founder, "ar", 47_200_00)
    assert len(report["items"]) == 1
    numbers = [r[0] for r in world.sql("SELECT number FROM invoices WHERE org_id = %s AND doc_type = 'invoice' ORDER BY seq_no",
                                       (founder.org_id,))]
    assert [n.rsplit("/", 1)[1] for n in numbers] == ["0001", "0002"] and all(len(n) <= 16 for n in numbers)


async def test_multi_currency_invoice_settled_at_a_different_rate_books_realised_gain_and_loss(world):
    founder = await world.founder()
    cust = await customer(founder, "Initech Inc", state_code=None, country="US", currency="USD")
    assert cust["registration"] == "overseas"
    no_rate = await founder.post("/commerce/invoices", {"customer_id": cust["id"], "invoice_date": TODAY.isoformat(),
                                                        "lines": [iline(1000)]})
    assert no_rate.status_code == 422 and no_rate.json()["error"]["code"] == "fx_rate_missing"

    # No Letter of Undertaking on file: flagged for GST review and charged to IGST, never silently zero-rated.
    flagged = await invoice(founder, cust["id"], [iline(1000, gst=1800)], fx_rate_e8=83 * 10**8)
    assert "lut_missing" in flagged["flags"] and flagged["supply_type"] == "export"
    assert flagged["igst_minor"] == 180_00 and flagged["lut_number"] is None

    await founder.ok("post", "/commerce/luts", {"lut_number": "AD290326000123X", "valid_from": f"{TODAY.year}-04-01",
                                                "valid_to": f"{TODAY.year + 1}-03-31"}, status=201)
    gain = await invoice(founder, cust["id"], [iline(1000, gst=1800)], fx_rate_e8=83 * 10**8)
    assert gain["flags"] == [] and gain["igst_minor"] == 0 and gain["lut_number"] == "AD290326000123X"
    assert gain["total_minor"] == 1_000_00 and gain["base_total_minor"] == 83_000_00
    loss = await invoice(founder, cust["id"], [iline(1000)], fx_rate_e8=83 * 10**8)
    before = (await tied(founder, "ar"))["total_minor"]

    up = await pay(founder, "inbound", cust["id"], 1_000_00, [{"invoice_id": gain["id"], "amount_minor": 1_000_00}],
                   currency="USD", fx_rate_e8=85 * 10**8)
    assert await entry_lines(founder, up["posted_entry_id"]) == {
        CODE["bank"]: (85_000_00, 0), CODE["ar"]: (0, 83_000_00), CODE["fx_gain"]: (0, 2_000_00)}
    down = await pay(founder, "inbound", cust["id"], 1_000_00, [{"invoice_id": loss["id"], "amount_minor": 1_000_00}],
                     currency="USD", fx_rate_e8=80 * 10**8)
    assert await entry_lines(founder, down["posted_entry_id"]) == {
        CODE["bank"]: (80_000_00, 0), CODE["fx_loss"]: (3_000_00, 0), CODE["ar"]: (0, 83_000_00)}
    assert down["allocations"][0]["fx_diff_minor"] == -3_000_00
    await tied(founder, "ar", before - 2 * 83_000_00)

    # Partial settlement of a foreign invoice in two parts at two rates leaves no stray paisa in AR.
    odd = await invoice(founder, cust["id"], [iline("333.33")], fx_rate_e8=8_312_345_678)
    await pay(founder, "inbound", cust["id"], 111_11, [{"invoice_id": odd["id"], "amount_minor": 111_11}],
              currency="USD", fx_rate_e8=84 * 10**8)
    await pay(founder, "inbound", cust["id"], 222_22, [{"invoice_id": odd["id"], "amount_minor": 222_22}],
              currency="USD", fx_rate_e8=82 * 10**8)
    final = await founder.ok("get", f"/commerce/invoices/{odd['id']}")
    assert final["outstanding_minor"] == 0 and final["base_outstanding_minor"] == 0
    await tied(founder, "ar", before - 2 * 83_000_00)
    assert (await founder.ok("get", "/ledger/verify"))["ok"]


async def test_two_simultaneous_payments_cannot_overpay_a_bill(world):
    founder = await world.founder()
    v = await vendor(founder)
    b = await bill(founder, v["id"], "RACE-1", [line(40000)])
    body = pay_body("outbound", v["id"], 40_000_00, [{"bill_id": b["id"], "amount_minor": 40_000_00}])
    r1, r2 = await asyncio.gather(founder.post("/commerce/payments", body), founder.post("/commerce/payments", body))
    assert sorted([r1.status_code, r2.status_code]) == [201, 409], (r1.text[:200], r2.text[:200])
    after = await founder.ok("get", f"/commerce/bills/{b['id']}")
    assert after["settled_minor"] == after["total_minor"] == 40_000_00
    assert world.sql("SELECT count(*) FROM payments WHERE org_id = %s AND status = 'posted'", (founder.org_id,))[0][0] == 1
    await tied(founder, "ap", 0)
    # Raw SQL as the app role cannot over-settle either: the database refuses it.
    import psycopg
    import pytest

    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error):
            await tx.execute("UPDATE bills SET settled_minor = total_minor + 1 WHERE id = %(i)s", {"i": b["id"]})


async def test_invoice_numbers_stay_gapless_under_parallel_posting(world):
    founder = await world.founder()
    cust = await customer(founder)
    drafts = [await invoice(founder, cust["id"], [iline(1000 + i)], submit=False) for i in range(8)]
    assert all(d["number"] is None for d in drafts)
    bad = await founder.post(f"/commerce/invoices/{uuid.uuid4()}/submit")
    assert bad.status_code == 404
    results = await asyncio.gather(*(founder.post(f"/commerce/invoices/{d['id']}/submit") for d in drafts))
    posted = [r.json() for r in results if r.status_code == 200]
    for failed in (d for d, r in zip(drafts, results, strict=True) if r.status_code != 200):
        posted.append(await founder.ok("post", f"/commerce/invoices/{failed['id']}/submit"))  # a retry takes the next number
    rows = world.sql("SELECT seq_no, number FROM invoices WHERE org_id = %s AND status = 'posted' ORDER BY seq_no",
                     (founder.org_id,))
    assert [r[0] for r in rows] == list(range(1, 9)) and len({r[1] for r in rows}) == 8
    assert world.sql("SELECT last_number FROM invoice_sequences WHERE org_id = %s", (founder.org_id,))[0][0] == 8
    assert len(posted) == 8


async def test_gateway_receipt_webhook_is_idempotent_under_duplicates_and_out_of_order_delivery(world):
    from koshai.modules.commerce import payments

    founder = await world.founder()
    cust = await customer(founder)
    inv = await invoice(founder, cust["id"], [iline(5000)])
    draft = await invoice(founder, cust["id"], [iline(700)], submit=False)

    async def deliver(key: str, invoice_id: str, amount: int, **kw):
        async with world.container.db.tenant(founder.org_id, None, actor_kind="webhook") as tx:
            return await payments.record_receipt(tx, idempotency_key=key, amount_minor=amount, received_on=TODAY,
                                                 invoice_id=uuid.UUID(invoice_id), reference="pay_Nx1", **kw)

    results = await asyncio.gather(*(deliver("rzp:pay_Nx1:captured", inv["id"], 5_000_00, fee_minor=118_00) for _ in range(4)))
    assert len({r["id"] for r in results}) == 1 and all(r["status"] == "posted" for r in results)
    assert world.sql("SELECT count(*) FROM payments WHERE org_id = %s", (founder.org_id,))[0][0] == 1
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND source_type = 'payment'",
                     (founder.org_id,))[0][0] == 1
    lines = await entry_lines(founder, str(results[0]["posted_entry_id"]))
    assert lines == {"1020": (4_882_00, 0), "6210": (118_00, 0), CODE["ar"]: (0, 5_000_00)}
    await tied(founder, "ar", 0)

    # The "captured" event arrives before the invoice is even issued: the money is held on account, not lost.
    early = await deliver("rzp:pay_Nx2:captured", draft["id"], 700_00)
    assert early["status"] == "posted" and early["unallocated_minor"] == 700_00 and early["allocations"] == []
    issued = await founder.ok("post", f"/commerce/invoices/{draft['id']}/submit")
    replay = await deliver("rzp:pay_Nx2:captured", draft["id"], 700_00)
    assert replay["id"] == early["id"]
    assert world.sql("SELECT count(*) FROM payments WHERE org_id = %s", (founder.org_id,))[0][0] == 2
    # A second delivery for an invoice that is already settled cannot over-apply: it goes on account too.
    again = await deliver("rzp:pay_Nx3:captured", inv["id"], 100_00)
    assert again["unallocated_minor"] == 100_00
    await founder.ok("post", f"/commerce/payments/{early['id']}/apply", {"invoice_id": issued["id"], "amount_minor": 700_00})
    report = await tied(founder, "ar", 0)
    assert report["unapplied_advances_minor"] == 100_00

    # With a team, a machine cannot post on its own: the receipt is parked for a person to submit.
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    team_inv = await invoice(founder, cust["id"], [iline(900)])
    await approve_latest(world, cfo, founder.org_id)
    parked = await deliver("rzp:pay_Nx4:captured", team_inv["id"], 900_00)
    assert parked["status"] == "pending_submission" and parked["posted_entry_id"] is None
    blocked = await founder.post("/commerce/payments", pay_body("inbound", cust["id"], 900_00,
                                                                [{"invoice_id": team_inv["id"], "amount_minor": 900_00}]))
    assert blocked.status_code == 409  # the parked receipt already reserves the invoice
    submitted = await founder.ok("post", f"/commerce/payments/{parked['id']}/submit")
    assert submitted["status"] == "submitted"
    await approve_latest(world, cfo, founder.org_id)
    assert (await founder.ok("get", f"/commerce/payments/{parked['id']}"))["status"] == "posted"


async def approve_latest(world, approver, org_id):
    rid, version = world.sql("SELECT id, version FROM approval_requests WHERE org_id = %s AND status = 'pending' "
                             "ORDER BY created_at DESC LIMIT 1", (org_id,))[0]
    return await approver.ok("post", f"/approvals/{rid}/decide", {"decision": "approve", "version": version})
