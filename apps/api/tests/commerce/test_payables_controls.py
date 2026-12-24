"""Payables controls: GST split / reverse charge / rounding, TDS thresholds across regimes, duplicate
detection, 3-way match, vendor bank-detail change control, capture hand-off, team workflow, isolation."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from tests.commerce.helpers import (
    CODE,
    PDF,
    TODAY,
    approve,
    bill,
    customer,
    entry_lines,
    gstin,
    iline,
    invoice,
    line,
    pay,
    pay_body,
    tied,
    vendor,
)

ACCOUNT_NUMBER = "50100123456789"


# --- GST ---------------------------------------------------------------------------------


async def test_gstin_checksum_and_identity_rules(world):
    founder = await world.founder()
    good = gstin("27", "AAACM1234C")
    v = await vendor(founder, "Mumbai Traders", gstin=good)
    assert v["state_code"] == "MH" and v["registration"] == "registered" and v["has_pan"] is True
    assert v["pan_masked"] == "••••••234C"
    stored = world.sql("SELECT pan_enc, pan_masked FROM parties WHERE id = %s", (v["id"],))[0]
    assert b"AAACM1234C" not in bytes(stored[0]) and len(bytes(stored[0])) > 20
    wrong = good[:-1] + ("A" if good[-1] != "A" else "B")
    r = await founder.post("/commerce/vendors", {"name": "Typo Traders", "gstin": wrong})
    assert r.status_code == 422 and r.json()["error"]["code"] == "invalid_gstin"
    r = await founder.post("/commerce/vendors", {"name": "Twin", "gstin": good})
    assert r.status_code == 409 and r.json()["error"]["code"] == "duplicate_gstin"
    r = await founder.post("/commerce/vendors", {"name": "Mismatch", "gstin": gstin("29", "AAACX1234C"), "state_code": "MH"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "gstin_state_mismatch"
    r = await founder.post("/commerce/vendors", {"name": "No rule", "state_code": "KA", "default_tds_key": "lottery_winnings"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "statutory_rule_missing"


async def test_multi_rate_bill_intra_and_inter_state_split_and_rounding_to_the_paisa(world):
    founder = await world.founder()  # entity is in Karnataka
    local = await vendor(founder, "Bengaluru Print Works", gstin=gstin("29", "AAACP1234C"))
    b = await bill(founder, local["id"], "BPW/101", [
        line("33.33", gst=500, quantity_milli=3000, account="office_expense", description="Paper reams"),
        line("1999.99", gst=1800, account="software_expense", description="Design tool"),
        line("250.05", gst=1800, itc_eligible=False, account="meals_expense", description="Team lunch"),
    ], discount_minor=100_01)
    assert b["supply_type"] == "intra_state" and b["igst_minor"] == 0 and b["cgst_minor"] == b["sgst_minor"]
    assert all(ln["cgst_minor"] == ln["sgst_minor"] for ln in b["lines"])
    assert sum(ln["discount_minor"] for ln in b["lines"]) == 100_01
    assert b["total_minor"] == b["taxable_minor"] + b["cgst_minor"] + b["sgst_minor"]
    assert {c["verification_status"] for c in b["tax_detail"]["gst"]["rules"]} == {"unverified"}
    lines = await entry_lines(founder, b["posted_entry_id"])
    assert lines[CODE["ap"]] == (0, b["total_minor"]) and CODE["rounding"] not in lines
    blocked = next(ln for ln in b["lines"] if not ln["itc_eligible"])
    creditable = b["cgst_minor"] - blocked["cgst_minor"]
    assert lines[CODE["cgst_in"]] == (creditable, 0) and lines[CODE["sgst_in"]] == (creditable, 0)
    assert lines["6160"] == (blocked["taxable_minor"] + 2 * blocked["cgst_minor"], 0)  # blocked credit is cost

    far = await vendor(founder, "Pune Components", gstin=gstin("27", "AAACQ1234C"))
    inter = await bill(founder, far["id"], "PC-9", [line(1000, gst=1800, account="office_expense")], round_off_minor=-20)
    assert inter["supply_type"] == "inter_state" and inter["igst_minor"] == 180_00 and inter["cgst_minor"] == 0
    assert inter["total_minor"] == 1_179_80
    lines = await entry_lines(founder, inter["posted_entry_id"])
    assert lines[CODE["igst_in"]] == (180_00, 0) and lines[CODE["rounding"]] == (0, 20) and lines[CODE["ap"]] == (0, 1_179_80)

    off_slab = await founder.post("/commerce/bills", {
        "vendor_id": far["id"], "invoice_number": "PC-10", "bill_date": TODAY.isoformat(),
        "lines": [line(1000, gst=1200, account="office_expense")]})
    assert off_slab.status_code == 422 and off_slab.json()["error"]["code"] == "gst_rate_not_on_file"
    assert 1800 in off_slab.json()["error"]["details"]["allowed_bps"]
    await tied(founder, "ap", b["total_minor"] + inter["total_minor"])
    assert (await founder.ok("get", f"/reports/trial-balance?as_of={TODAY}"))["checks"]["balanced"]


async def test_reverse_charge_on_an_unregistered_vendor_purchase(world):
    founder = await world.founder()
    advocate = await vendor(founder, "Adv. Rao Associates", default_rcm_category="legal_services")
    assert advocate["registration"] == "unregistered"
    b = await bill(founder, advocate["id"], "RAO/22", [line(50000, gst=1800)])
    assert b["reverse_charge"] is True and b["rcm_category"] == "legal_services"
    assert b["total_minor"] == 50_000_00 and b["cgst_minor"] == b["sgst_minor"] == 4_500_00
    rule = b["tax_detail"]["gst"]["reverse_charge"]["rule"]
    assert rule["code"] == "gst.reverse_charge" and rule["verification_status"] == "unverified"
    assert await entry_lines(founder, b["posted_entry_id"]) == {
        "6130": (50_000_00, 0), CODE["cgst_in"]: (4_500_00, 0), CODE["sgst_in"]: (4_500_00, 0),
        CODE["rcm"]: (0, 9_000_00), CODE["ap"]: (0, 50_000_00)}

    # An ordinary unregistered supplier: the rule on file says no reverse charge, so GST cannot appear at all.
    kirana = await vendor(founder, "Corner Stationers")
    r = await founder.post("/commerce/bills", {"vendor_id": kirana["id"], "invoice_number": "CS-1",
                                               "bill_date": TODAY.isoformat(), "lines": [line(500, gst=1800)]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "gst_not_chargeable"
    plain = await bill(founder, kirana["id"], "CS-1", [line(500)])
    assert plain["reverse_charge"] is False and plain["total_minor"] == 500_00
    assert plain["tax_detail"]["gst"]["reverse_charge"]["applies"] is False
    # Before the rule's effective date nothing is on file: refuse rather than guess.
    old = await founder.post("/commerce/bills", {"vendor_id": kirana["id"], "invoice_number": "CS-0",
                                                 "bill_date": "2017-08-01", "lines": [line(500)]})
    assert old.status_code == 422 and old.json()["error"]["code"] == "statutory_rule_missing"


# --- TDS ---------------------------------------------------------------------------------


async def test_tds_thresholds_regimes_and_missing_rule(world):
    founder = await world.founder()
    v = await vendor(founder, "BuildRight Contractors", pan="AAACB1234C", default_tds_key="contractor")

    async def post(number: str, rupees: int, on: date = TODAY) -> dict:
        return await bill(founder, v["id"], number, [line(rupees, account="repairs_expense")], on=on)

    first = await post("BR-1", 25000)      # below ₹30,000 single and ₹1,00,000 aggregate
    assert first["tds_minor"] == 0 and first["tax_detail"]["tds"]["reason"] == "below_threshold"
    second = await post("BR-2", 40000)     # above the single-bill threshold: 2% of this bill
    assert second["tds_minor"] == 800_00 and second["tax_detail"]["tds"]["reason"] == "single_threshold_exceeded"
    third = await post("BR-3", 20000)      # small again, aggregate ₹85,000
    assert third["tds_minor"] == 0
    fourth = await post("BR-4", 26000)     # aggregate ₹1,11,000 crosses: 2% of everything, less what was deducted
    detail = fourth["tax_detail"]["tds"]
    assert fourth["tds_minor"] == 1_420_00 and detail["reason"] == "aggregate_threshold_exceeded"
    assert detail["aggregate_after_minor"] == 111_000_00 and detail["tds_already_determined_minor"] == 800_00
    assert detail["rule"]["regime"] == "ITA_2025" and detail["rule"]["verification_status"] == "unverified"
    assert detail["section"] is None  # the 2025-Act section is deliberately not asserted by the seed

    # A bill dated before 1 April 2026 falls under the 1961 Act rule and its own financial year.
    await founder.ok("post", "/ledger/fiscal-years", {"any_date": "2026-02-10"}, status=201)
    old = await post("BR-0", 120000, on=date(2026, 2, 10))
    old_detail = old["tax_detail"]["tds"]
    assert old_detail["rule"]["regime"] == "ITA_1961" and old_detail["section"] == "194C"
    assert old_detail["aggregate_before_minor"] == 0 and old["tds_minor"] == 2_400_00
    assert old_detail["period_start"] == "2025-04-01"

    # Individuals / HUFs carry a different rate; a vendor without PAN carries the higher no-PAN rate.
    solo_trader = await vendor(founder, "R. Mistry (Prop.)", pan="ABCPM1234D", default_tds_key="contractor")
    assert solo_trader["tds_payee_type"] == "individual_huf"
    assert (await bill(founder, solo_trader["id"], "RM-1", [line(50000, account="repairs_expense")]))["tds_minor"] == 500_00
    no_pan = await vendor(founder, "Cash & Carry Works", default_tds_key="contractor")
    held = await bill(founder, no_pan["id"], "CC-1", [line(50000, account="repairs_expense")])
    assert held["tds_rate_bps"] == 2000 and held["tax_detail"]["tds"]["pan_missing"] is True

    # No rule on file for the date -> the statutory error, never a default rate.
    r = await founder.post("/commerce/bills", {"vendor_id": v["id"], "invoice_number": "BR-OLD",
                                               "bill_date": "2025-03-15", "lines": [line(90000, account="repairs_expense")]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "statutory_rule_missing"
    assert r.json()["error"]["details"]["code"] == "tds.section"
    skipped = await bill(founder, v["id"], "BR-5", [line(1000, account="repairs_expense")], apply_tds=False)
    assert skipped["tds_minor"] == 0 and skipped["tax_detail"]["tds_skipped"] is True


# --- duplicates, 3-way match, team workflow -------------------------------------------------


async def test_duplicate_bills_by_number_file_hash_and_near_duplicate(world):
    founder = await world.founder()
    v = await vendor(founder)
    original = await bill(founder, v["id"], "INV-0042", [line(11800)], submit=False)
    same = await founder.post("/commerce/bills", {"vendor_id": v["id"], "invoice_number": "inv 42",
                                                  "bill_date": TODAY.isoformat(), "lines": [line(11800)]})
    assert same.status_code == 409 and same.json()["error"]["code"] == "duplicate_bill"
    assert same.json()["error"]["details"]["bill_id"] == original["id"]

    near = await bill(founder, v["id"], "INV-0043", [line(11800)], submit=False,
                      on=TODAY - timedelta(days=3))
    assert [f["kind"] for f in near["duplicate_flags"]] == ["near_duplicate"] and near["duplicates_blocking"] is True
    far = await bill(founder, v["id"], "INV-0001", [line(11800)], submit=False, on=TODAY - timedelta(days=40))
    assert far["duplicate_flags"] == []

    first = await founder.ok("post", f"/commerce/bills/{original['id']}/attach", files={"file": ("acme.pdf", PDF, "application/pdf")})
    assert first["duplicates"] == [] and len(first["attachment"]["sha256"]) == 64
    exe = await founder.post(f"/commerce/bills/{original['id']}/attach", files={"file": ("x.pdf", b"MZ\x90\x00" + b"0" * 64, "application/pdf")})
    assert exe.status_code == 422 and exe.json()["error"]["code"] == "unsafe_upload"

    # A colleague uploads byte-identical content (renamed) against another bill.
    accountant = await world.member(founder, "accountant", "Asha Maker")
    other = await bill(accountant, v["id"], "INV-0099", [line(7000)], submit=False)
    upload = await accountant.ok("post", f"/commerce/bills/{other['id']}/attach",
                                 files={"file": ("scan-final.pdf", PDF, "application/pdf")})
    flag = upload["duplicates"][0]
    assert flag["kind"] == "file_hash" and flag["bill_id"] == original["id"] and flag["same_uploader"] is False
    assert flag["uploaded_by"] == str(founder.user_id)
    blocked = await accountant.post(f"/commerce/bills/{other['id']}/submit")
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "duplicate_suspected"
    await accountant.ok("post", f"/commerce/bills/{other['id']}/clear-duplicates",
                        {"reason": "Same PDF covers two separate monthly invoices"})

    # Team workspace: the bill waits for a second person; the maker cannot approve it.
    waiting = await accountant.ok("post", f"/commerce/bills/{other['id']}/submit")
    assert waiting["status"] == "submitted" and waiting["approval_status"] == "pending" and waiting["posted_entry_id"] is None
    own = await accountant.post(f"/approvals/{waiting['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403
    frozen_edit = await accountant.put(f"/commerce/bills/{other['id']}", json={
        "vendor_id": v["id"], "invoice_number": "INV-0099", "bill_date": TODAY.isoformat(), "lines": [line(9000)]})
    assert frozen_edit.status_code == 409
    await approve(founder, waiting["approval_request_id"])
    posted = await founder.ok("get", f"/commerce/bills/{other['id']}")
    assert posted["status"] == "posted"

    # Payments also wait for a second approver, and reserve the bill while they wait.
    payment = await pay(accountant, "outbound", v["id"], 7_000_00, [{"bill_id": other["id"], "amount_minor": 7_000_00}])
    assert payment["status"] == "submitted" and payment["posted_entry_id"] is None
    second = await founder.post("/commerce/payments", pay_body("outbound", v["id"], 7_000_00,
                                                               [{"bill_id": other["id"], "amount_minor": 7_000_00}]))
    assert second.status_code == 409 and second.json()["error"]["code"] == "over_settled"
    await approve(founder, payment["approval_request_id"])
    assert (await founder.ok("get", f"/commerce/payments/{payment['id']}"))["status"] == "posted"
    await tied(founder, "ap", 0)

    # The auditor reads everything and writes nothing.
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    assert (await auditor.ok("get", "/commerce/bills"))["total"] == 4
    assert (await auditor.ok("get", f"/commerce/vendors/{v['id']}"))["name"] == v["name"]
    assert (await auditor.ok("get", "/commerce/aging/ap"))["ties_to_ledger"]["ok"]
    for path, body in (("/commerce/vendors", {"name": "X"}), (f"/commerce/bills/{far['id']}/submit", None),
                       ("/commerce/payments", pay_body("outbound", v["id"], 1, []))):
        assert (await auditor.post(path, body)).status_code == 403
    audited = {r[0] for r in world.sql("SELECT action FROM audit_log WHERE org_id = %s", (founder.org_id,))}
    assert {"commerce.vendor_created", "commerce.bill_created", "commerce.bill_attachment_added",
            "commerce.bill_duplicates_cleared", "commerce.bill_posted", "commerce.payment_recorded",
            "commerce.payment_posted"} <= audited
    events = {r[0] for r in world.sql("SELECT type FROM events WHERE org_id = %s", (founder.org_id,))}
    assert {"bill.posted", "payment.posted", "vendor.created"} <= events


async def test_three_way_match_pass_tolerance_mismatch_block_and_audited_override(world):
    founder = await world.founder()
    v = await vendor(founder, "Deccan Hardware", default_account="office_expense")
    po = await founder.ok("post", "/commerce/purchase-orders", {
        "vendor_id": v["id"], "po_date": TODAY.isoformat(),
        "lines": [{"description": "Monitors", "quantity_milli": 10_000, "rate_minor": 1_000_00}]}, status=201)
    assert po["status"] == "draft" and po["po_number"] == "PO-00001" and po["total_minor"] == 10_000_00
    early = await founder.post(f"/commerce/purchase-orders/{po['id']}/receipts", {
        "received_on": TODAY.isoformat(), "lines": [{"po_line_id": po["lines"][0]["id"], "accepted_milli": 1000}]})
    assert early.status_code == 409  # not issued yet
    po = await founder.ok("post", f"/commerce/purchase-orders/{po['id']}/submit")
    assert po["status"] == "open"
    po_line = po["lines"][0]["id"]
    po = await founder.ok("post", f"/commerce/purchase-orders/{po['id']}/receipts", {
        "received_on": TODAY.isoformat(), "lines": [{"po_line_id": po_line, "accepted_milli": 6000, "rejected_milli": 500}]},
        status=201)
    assert po["status"] == "partially_received" and po["lines"][0]["received_milli"] == 6000
    over = await founder.post(f"/commerce/purchase-orders/{po['id']}/receipts", {
        "received_on": TODAY.isoformat(), "lines": [{"po_line_id": po_line, "accepted_milli": 5000}]})
    assert over.status_code == 422 and over.json()["error"]["code"] == "over_receipt"

    def po_line_item(qty_milli: int, rate_minor: int) -> dict:
        return {"description": "Monitors", "quantity_milli": qty_milli, "rate_minor": rate_minor, "po_line_id": po_line}

    exact = await bill(founder, v["id"], "DH-1", [po_line_item(4000, 1_000_00)], po_id=po["id"])
    assert exact["match_status"] == "matched" and exact["status"] == "posted"

    await founder.step_up()
    settings = await founder.ok("put", "/commerce/settings", {"match_price_tolerance_bps": 200})
    assert settings["match_price_tolerance_bps"] == 200
    tolerated = await bill(founder, v["id"], "DH-2", [po_line_item(2000, 1_015_00)], po_id=po["id"])
    assert tolerated["match_status"] == "within_tolerance" and tolerated["status"] == "posted"
    assert "price_within_tolerance" in tolerated["match_detail"]["lines"][0]["issues"]

    # Everything received (6) is now billed. One more unit, and at a price 5% above the order: blocked.
    extra = await bill(founder, v["id"], "DH-3", [po_line_item(1000, 1_050_00)], po_id=po["id"], submit=False)
    assert extra["match_status"] == "mismatch"
    assert set(extra["match_detail"]["lines"][0]["issues"]) == {"price_above_order", "quantity_exceeds_received"}
    blocked = await founder.post(f"/commerce/bills/{extra['id']}/submit")
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "three_way_mismatch"
    assert (await founder.post(f"/commerce/bills/{extra['id']}/override-match", {"reason": "ok"})).status_code == 422

    accountant = await world.member(founder, "accountant", "Asha Maker")
    denied = await accountant.post(f"/commerce/bills/{extra['id']}/override-match",
                                   {"reason": "Supplier confirmed delivery by phone"})
    assert denied.status_code == 403
    world.sql("DELETE FROM memberships WHERE user_id = %s", (accountant.user_id,))  # back to a solo workspace

    overridden = await founder.ok("post", f"/commerce/bills/{extra['id']}/override-match",
                                  {"reason": "Seventh monitor delivered today; GRN to follow. Price rise agreed by email."})
    assert overridden["match_status"] == "overridden" and overridden["match_override_by"] == str(founder.user_id)
    posted = await founder.ok("post", f"/commerce/bills/{extra['id']}/submit")
    assert posted["status"] == "posted" and posted["match_status"] == "overridden"
    trail = world.sql("SELECT detail->>'reason', detail->'exceptions' FROM audit_log WHERE org_id = %s "
                      "AND action = 'commerce.bill_match_overridden'", (founder.org_id,))
    assert len(trail) == 1 and "Seventh monitor" in trail[0][0] and trail[0][1][0]["line_no"] == 1
    stray = await founder.post("/commerce/bills", {"vendor_id": v["id"], "invoice_number": "DH-4", "po_id": po["id"],
                                                   "bill_date": TODAY.isoformat(),
                                                   "lines": [{"description": "Cables", "rate_minor": 500_00}]})
    assert stray.status_code == 201 and stray.json()["match_status"] == "mismatch"
    assert stray.json()["match_detail"]["lines"][0]["issues"] == ["not_on_purchase_order"]


# --- vendor bank-detail change control -------------------------------------------------------


def _plaintext_hits(world, needle: str) -> list[str]:
    """Every public table holding ``needle`` as text or as raw bytes."""
    hits = []
    tables = [r[0] for r in world.sql("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")]
    for table in tables:
        for probe in (needle, needle.encode().hex()):
            if world.sql(f'SELECT 1 FROM "{table}" t WHERE t::text ILIKE %s LIMIT 1', (f"%{probe}%",)):
                hits.append(table)
    return hits


@pytest.mark.security
async def test_vendor_bank_change_freezes_payments_until_a_second_person_approves_with_step_up(world):
    founder = await world.founder()
    v = await vendor(founder, "Lakshmi Logistics", email="accounts@lakshmilogistics.in")
    b = await bill(founder, v["id"], "LL-1", [line(20000)])
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    await founder.step_up()
    # A policy that tries to switch segregation of duties off for bank changes must not weaken the control.
    await founder.ok("post", "/approval-policies", {
        "name": "Bank changes, SoD off", "subject_type": "vendor_bank_change", "require_sod": False,
        "steps": [{"mode": "any", "approvers": [{"type": "role", "ref": "finance_manager"},
                                                {"type": "role", "ref": "owner"}]}]}, status=201)

    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s", (cfo.user_id,))
    body = {"account_number": ACCOUNT_NUMBER, "ifsc": "HDFC0001234", "holder_name": "Lakshmi Logistics",
            "reason": "First-time bank details from signed vendor form"}
    cold = await cfo.post(f"/commerce/vendors/{v['id']}/bank-changes", body)
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    await cfo.step_up()
    change = await cfo.ok("post", f"/commerce/vendors/{v['id']}/bank-changes", body, status=201)
    assert change["status"] == "pending_approval" and change["new_account_masked"] == "••••••••••6789"
    assert "new_account_enc" not in change and change["source"] == "manual"

    frozen = await founder.ok("get", f"/commerce/vendors/{v['id']}")
    assert frozen["frozen"] is True and frozen["payable"] is False and frozen["holds"][0]["kind"] == "bank_change"
    assert frozen["bank"] is None and frozen["open_bank_change"]["id"] == change["id"]
    refused = await founder.post("/commerce/payments", pay_body("outbound", v["id"], 20_000_00,
                                                                [{"bill_id": b["id"], "amount_minor": 20_000_00}]))
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "vendor_frozen"
    events = world.sql("SELECT severity, detail->>'change_id' FROM security_events WHERE org_id = %s AND kind = 'bank_change_attempt'",
                       (founder.org_id,))
    assert events and events[0][1] == change["id"]
    assert world.sql("SELECT count(*) FROM notifications WHERE org_id = %s AND kind = 'commerce.vendor_frozen'",
                     (founder.org_id,))[0][0] == 1
    again = await cfo.post(f"/commerce/vendors/{v['id']}/bank-changes", {**body, "account_number": "999888777666"})
    assert again.status_code == 409 and again.json()["error"]["code"] == "bank_change_in_progress"

    rid = change["approval_request_id"]
    own = await cfo.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] == "sod_violation"
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s", (founder.user_id,))
    stale = await founder.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "step_up_required"
    assert world.sql("SELECT count(*) FROM party_bank_accounts WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    await founder.step_up()
    await approve(founder, rid)

    live = await founder.ok("get", f"/commerce/vendors/{v['id']}")
    assert live["frozen"] is False and live["payable"] is True and live["open_bank_change"] is None
    assert live["bank"]["account_masked"] == "••••••••••6789" and "account_number_enc" not in live["bank"]
    enc, ifsc_enc, bidx = world.sql("SELECT account_number_enc, ifsc_enc, account_bidx FROM party_bank_accounts WHERE party_id = %s",
                                    (v["id"],))[0]
    assert ACCOUNT_NUMBER.encode() not in bytes(enc) and b"HDFC0001234" not in bytes(ifsc_enc) and len(bytes(bidx)) == 32
    assert _plaintext_hits(world, ACCOUNT_NUMBER) == []
    revealed = await founder.ok("get", f"/commerce/vendors/{v['id']}/bank-details")
    assert revealed["account_number"] == ACCOUNT_NUMBER and revealed["ifsc"] == "HDFC0001234"
    assert _plaintext_hits(world, ACCOUNT_NUMBER) == []  # revealing is audited without the value

    payment = await pay(founder, "outbound", v["id"], 20_000_00, [{"bill_id": b["id"], "amount_minor": 20_000_00}])
    assert payment["status"] == "submitted"  # payments resume (and wait for the second approver)

    # Raw SQL as the app role cannot plant bank details without an approved change.
    import psycopg

    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("UPDATE party_bank_accounts SET account_masked = 'x' WHERE party_id = %(p)s", {"p": v["id"]})
    assert exc.value.sqlstate == "KX010"

    # BEC: the mail module reports an email asking to change this vendor's account.
    from koshai import worker

    async with world.container.db.tenant(founder.org_id, None) as tx:
        await tx.emit("mail.bank_change_detected", {
            "sender_email": "billing@lakshmilogistics.in", "sender_domain": "lakshmilogistics.in",
            "evidence": {"subject": "Updated bank details", "quote": "Please pay into A/c 918273645546372 from now on"}})
    await worker.drain(world.container)
    await worker.drain(world.container)  # at-least-once delivery: a second pass must not add a second hold
    hit = await founder.ok("get", f"/commerce/vendors/{v['id']}")
    assert hit["frozen"] is True and [h["kind"] for h in hit["holds"]] == ["bank_change_detected"]
    # (the `events` row is the mail module's own payload, written by this test; everything commerce stores is scrubbed)
    assert [t for t in _plaintext_hits(world, "918273645546372") if t != "events"] == []
    assert "•••••••••••6372" in str(world.sql("SELECT evidence FROM vendor_holds WHERE id = %s", (hit["holds"][0]["id"],))[0][0])
    blocked = await cfo.post(f"/approvals/{payment['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert blocked.status_code == 409 and blocked.json()["error"]["code"] == "vendor_frozen"  # frozen at the last step too
    assert (await founder.get(f"/commerce/vendors/{v['id']}/bank-details")).status_code == 409
    await founder.step_up()
    hold_id = hit["holds"][0]["id"]
    released = await founder.ok("post", f"/commerce/vendors/{v['id']}/holds/{hold_id}/release",
                                {"reason": "Called the vendor's CFO on the number on file: email was fraudulent"})
    assert released["frozen"] is False
    await cfo.ok("post", f"/approvals/{payment['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert (await founder.ok("get", f"/commerce/payments/{payment['id']}"))["status"] == "posted"
    vendor_events = [r[0] for r in world.sql("SELECT type FROM events WHERE org_id = %s AND type LIKE 'vendor.%%' ORDER BY id",
                                             (founder.org_id,))]
    assert vendor_events.count("vendor.frozen") == 2 and "vendor.bank_changed" in vendor_events


@pytest.mark.security
async def test_solo_founder_must_reconfirm_bank_change_and_wait_out_the_cooling_off(world):
    from koshai.modules.commerce import parties

    founder = await world.founder()
    v = await vendor(founder, "Solo Supplies")
    b = await bill(founder, v["id"], "SS-1", [line(1000)])
    await founder.step_up()
    change = await founder.ok("post", f"/commerce/vendors/{v['id']}/bank-changes", {"upi_id": "solosupplies@okaxis"}, status=201)
    assert change["status"] == "awaiting_confirmation" and change["approval_request_id"] is None
    assert change["new_upi_masked"] == "so••••••••••@okaxis"
    pay_attempt = pay_body("outbound", v["id"], 1_000_00, [{"bill_id": b["id"], "amount_minor": 1_000_00}])
    assert (await founder.post("/commerce/payments", pay_attempt)).status_code == 409

    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s", (founder.user_id,))
    cold = await founder.post(f"/commerce/vendor-bank-changes/{change['id']}/confirm")
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    confirmed = await founder.ok("post", f"/commerce/vendor-bank-changes/{change['id']}/confirm")
    assert confirmed["status"] == "cooling_off" and confirmed["approval_status"] == "approved"
    assert (await founder.ok("get", f"/commerce/vendors/{v['id']}"))["frozen"] is True  # still frozen while cooling off
    assert (await founder.post("/commerce/payments", pay_attempt)).status_code == 409
    hours = world.sql("SELECT extract(epoch FROM effective_at - approved_at) / 3600 FROM vendor_bank_changes WHERE id = %s",
                      (change["id"],))[0][0]
    assert 23.9 < float(hours) < 24.1

    world.sql("UPDATE vendor_bank_changes SET effective_at = now() - interval '1 minute' WHERE id = %s", (change["id"],))
    async with world.container.db.tenant(founder.org_id, None) as tx:
        assert await parties.apply_due_bank_changes(tx) == 1
    live = await founder.ok("get", f"/commerce/vendors/{v['id']}")
    assert live["payable"] is True and live["bank"]["upi_masked"] == "so••••••••••@okaxis"
    assert (await pay(founder, "outbound", v["id"], 1_000_00, [{"bill_id": b["id"], "amount_minor": 1_000_00}]))["status"] == "posted"

    # A second vendor asking to be paid into the same UPI id is called out; cancelling keeps the old state.
    twin = await vendor(founder, "Lookalike Supplies")
    dup = await founder.ok("post", f"/commerce/vendors/{twin['id']}/bank-changes", {"upi_id": "SoloSupplies@okaxis"}, status=201)
    assert dup["shared_with_party_ids"] == [v["id"]]
    cancelled = await founder.ok("post", f"/commerce/vendor-bank-changes/{dup['id']}/cancel",
                                 {"reason": "Same UPI as another vendor - suspicious"})
    assert cancelled["status"] == "cancelled"
    assert (await founder.ok("get", f"/commerce/vendors/{twin['id']}"))["frozen"] is False
    known = None
    async with world.container.db.tenant(founder.org_id, None) as tx:
        known = await parties.known_vendor_domains(tx)
        assert await parties.find_vendor(tx, name="solo supplies pvt ltd") is not None
    assert known == {}


# --- capture hand-off, reminders, isolation --------------------------------------------------


async def test_capture_draft_becomes_a_draft_bill_with_an_unverified_vendor_that_cannot_be_paid(world):
    from koshai.core.deps import Principal
    from koshai.core.registry import CAPTURE_CONSUMERS
    from koshai.modules.commerce import bills

    assert CAPTURE_CONSUMERS["bill"] is bills.bill_from_capture
    founder = await world.founder()
    accounts = {a["system_key"]: a for a in (await founder.ok("get", "/ledger/accounts"))["items"]}
    supplier_gstin = gstin("29", "AAACZ1234C")
    draft = {
        "id": str(uuid.uuid4()), "amount_minor": 11_800_00, "document_object_id": None,
        "intent": {"kind": "bill", "amount_minor": 11_800_00, "counterparty": "Zenith Cloud Services",
                   "category_account": {"id": accounts["cloud_expense"]["id"], "code": "6120", "name": "Cloud"},
                   "entry_date": TODAY.isoformat(), "reference": "ZC/2026/0077"},
        "extracted": {"supplier_name": "Zenith Cloud Services Pvt Ltd", "supplier_gstin": supplier_gstin,
                      "invoice_number": "ZC/2026/0077", "invoice_date": TODAY.isoformat(), "currency": "INR",
                      "line_items": [{"description": "Compute", "hsn_sac": "998315", "quantity": "2",
                                      "unit_rate_minor": 4_000_00, "amount_minor": 8_000_00, "tax_rate_bps": 1800},
                                     {"description": "Storage", "quantity": None, "unit_rate_minor": None,
                                      "amount_minor": 2_000_00, "tax_rate_bps": 1800}],
                      "subtotal_minor": 10_000_00, "cgst_minor": 900_00, "sgst_minor": 900_00, "total_minor": 11_800_00},
    }
    principal = Principal(user_id=founder.user_id, email=founder.email, full_name=founder.name, org_id=founder.org_id,
                          role_key="owner", permissions=frozenset({"*"}))
    async with world.container.db.tenant(founder.org_id, founder.user_id, actor_kind="user") as tx:
        result = await bills.bill_from_capture(world.container, tx, principal, draft)
    assert result["type"] == "bill" and result["vendor_created"] is True and result["vendor_verified"] is False
    b = await founder.ok("get", f"/commerce/bills/{result['id']}")
    assert b["status"] == "draft" and b["source"] == "capture" and b["total_minor"] == 11_800_00
    assert b["lines"][0]["quantity_milli"] == 2000 and b["lines"][0]["account_code"] == "6120"
    v = await founder.ok("get", f"/commerce/vendors/{b['vendor_id']}")
    assert v["verification_status"] == "unverified" and v["gstin"] == supplier_gstin and v["payable"] is False

    posted = await founder.ok("post", f"/commerce/bills/{b['id']}/submit")
    assert posted["status"] == "posted"
    attempt = pay_body("outbound", v["id"], 11_800_00, [{"bill_id": b["id"], "amount_minor": 11_800_00}])
    refused = await founder.post("/commerce/payments", attempt)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "vendor_unverified"
    await founder.ok("post", f"/commerce/vendors/{v['id']}/verify")
    assert (await founder.ok("post", "/commerce/payments", attempt, status=201))["status"] == "posted"

    # The same document confirmed again is a duplicate; a total that disagrees with its lines is refused.
    async with world.container.db.tenant(founder.org_id, founder.user_id, actor_kind="user") as tx:
        with pytest.raises(Exception) as dup:
            await bills.bill_from_capture(world.container, tx, principal, {**draft, "id": str(uuid.uuid4())})
    assert getattr(dup.value, "code", None) == "duplicate_bill"
    wrong = {**draft, "id": str(uuid.uuid4()), "extracted": {**draft["extracted"], "invoice_number": "ZC/2026/0078",
                                                             "total_minor": 12_500_00}}
    async with world.container.db.tenant(founder.org_id, founder.user_id, actor_kind="user") as tx:
        with pytest.raises(Exception) as bad:
            await bills.bill_from_capture(world.container, tx, principal, wrong)
    assert getattr(bad.value, "code", None) == "capture_total_mismatch"


async def test_overdue_reminders_are_drafts_until_a_human_approves(world):
    founder = await world.founder()
    cust = await customer(founder, email="ap@globex.example")
    old = await invoice(founder, cust["id"], [iline(40000)], on=TODAY - timedelta(days=60),
                        due_date=(TODAY - timedelta(days=30)).isoformat())
    await invoice(founder, cust["id"], [iline(100)])  # not due yet
    drafted = await founder.ok("post", "/commerce/ar-reminders/draft", {})
    assert drafted["created"] == 1
    assert (await founder.ok("post", "/commerce/ar-reminders/draft", {}))["created"] == 0  # idempotent
    reminder = (await founder.ok("get", "/commerce/ar-reminders"))["items"][0]
    assert reminder["status"] == "draft" and reminder["level"] == 2 and reminder["days_overdue"] == 30
    assert old["number"] in reminder["subject"] and "₹40,000.00" in reminder["body"] and reminder["to_email"] == "ap@globex.example"
    assert world.sql("SELECT count(*) FROM events WHERE org_id = %s AND type = 'ar.reminder_approved'", (founder.org_id,))[0][0] == 0
    approved = await founder.ok("post", f"/commerce/ar-reminders/{reminder['id']}/approve")
    assert approved["status"] == "approved" and approved["decided_by"] == str(founder.user_id)
    assert (await founder.post(f"/commerce/ar-reminders/{reminder['id']}/dismiss")).status_code == 409
    assert world.sql("SELECT count(*) FROM events WHERE org_id = %s AND type = 'ar.reminder_approved'", (founder.org_id,))[0][0] == 1
    report = await tied(founder, "ar", 40_100_00)
    assert report["buckets"]["1_30"] == 40_000_00 and report["buckets"]["current"] == 100_00


@pytest.mark.security
async def test_commerce_resources_are_invisible_across_tenants(world):
    a = await world.founder("Alpha Pvt Ltd")
    b = await world.founder("Bravo LLP")
    v = await vendor(a)
    c = await customer(a)
    po = await a.ok("post", "/commerce/purchase-orders", {"vendor_id": v["id"], "po_date": TODAY.isoformat(), "lines": [
        {"description": "x", "rate_minor": 100, "account": "office_expense"}]}, status=201)
    a_bill = await bill(a, v["id"], "A-1", [line(1000)])
    a_inv = await invoice(a, c["id"], [iline(1000)])
    a_pay = await pay(a, "inbound", c["id"], 500_00, [{"invoice_id": a_inv["id"], "amount_minor": 500_00}])
    await a.step_up()
    change = await a.ok("post", f"/commerce/vendors/{v['id']}/bank-changes", {"upi_id": "alpha@okicici"}, status=201)
    lut = await a.ok("post", "/commerce/luts", {"lut_number": "AD2903260001", "valid_from": "2026-04-01", "valid_to": "2027-03-31"}, status=201)
    await a.ok("post", "/commerce/ar-reminders/draft", {"as_of": (TODAY + timedelta(days=90)).isoformat()})
    reminder = (await a.ok("get", "/commerce/ar-reminders"))["items"][0]

    for path in (f"/commerce/vendors/{v['id']}", f"/commerce/customers/{c['id']}", f"/commerce/bills/{a_bill['id']}",
                 f"/commerce/invoices/{a_inv['id']}", f"/commerce/payments/{a_pay['id']}",
                 f"/commerce/purchase-orders/{po['id']}", f"/commerce/vendor-bank-changes/{change['id']}",
                 f"/commerce/parties/{c['id']}/statement?date_from={TODAY}&date_to={TODAY}"):
        assert (await b.get(path)).status_code == 404, path
    for path in ("/commerce/vendors", "/commerce/customers", "/commerce/bills", "/commerce/invoices", "/commerce/payments",
                 "/commerce/purchase-orders", "/commerce/vendor-bank-changes", "/commerce/luts", "/commerce/ar-reminders"):
        assert (await b.ok("get", path))["total"] == 0, path
    assert (await b.ok("get", "/commerce/aging/ar"))["total_minor"] == 0
    await b.step_up()
    writes = [
        ("post", f"/commerce/bills/{a_bill['id']}/submit", None), ("post", f"/commerce/invoices/{a_inv['id']}/submit", None),
        ("post", f"/commerce/vendors/{v['id']}/verify", None), ("post", f"/commerce/vendors/{v['id']}/bank-changes", {"upi_id": "evil@okaxis"}),
        ("post", f"/commerce/vendor-bank-changes/{change['id']}/confirm", None),
        ("post", f"/commerce/purchase-orders/{po['id']}/submit", None),
        ("post", f"/commerce/payments/{a_pay['id']}/apply", {"invoice_id": a_inv["id"], "amount_minor": 1}),
        ("post", f"/commerce/ar-reminders/{reminder['id']}/approve", None),
        ("delete", f"/commerce/luts/{lut['id']}", None),
        ("post", "/commerce/bills", {"vendor_id": v["id"], "invoice_number": "B-1", "bill_date": TODAY.isoformat(), "lines": [line(1)]}),
        ("post", "/commerce/invoices", {"customer_id": c["id"], "invoice_date": TODAY.isoformat(), "lines": [iline(1)]}),
    ]
    for method, path, body in writes:
        r = await (b.delete(path) if method == "delete" else b.post(path, body))
        assert r.status_code == 404, (path, r.status_code, r.text[:200])
    own = await customer(b, "Bravo's customer")
    cross = await b.post("/commerce/payments", pay_body("inbound", own["id"], 100, [{"invoice_id": a_inv["id"], "amount_minor": 100}]))
    assert cross.status_code == 422 and cross.json()["error"]["code"] == "unknown_document"
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        for table in ("parties", "bills", "bill_lines", "invoices", "invoice_lines", "payments", "payment_allocations",
                      "purchase_orders", "vendor_bank_changes", "vendor_holds", "export_luts", "ar_reminders",
                      "invoice_sequences", "commerce_settings", "credit_applications", "party_bank_accounts"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table}") == (1 if table == "parties" else 0), table
        assert await tx.execute("UPDATE bills SET notes = 'pwned' WHERE id = %(i)s", {"i": a_bill["id"]}) == 0
