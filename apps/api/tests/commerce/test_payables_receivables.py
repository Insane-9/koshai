"""Payables, receivables and payments API tests."""

from __future__ import annotations

from datetime import date

import pytest


@pytest.mark.asyncio
async def test_vendor_bill_payment_and_customer_invoice_receipt(world) -> None:
    founder = await world.founder("founder-comm@example.com")
    today = date.today().isoformat()

    accounts = (await founder.ok("get", "/ledger/accounts"))["items"]
    bank = next(a for a in accounts if a["system_key"] == "bank_primary")

    vendor = await founder.ok(
        "post",
        "/commerce/vendors",
        {"name": "CloudNine India Pvt Ltd", "state_code": "KA", "registration": "unregistered"},
        status=201,
    )
    bill = await founder.ok(
        "post",
        "/commerce/bills",
        {
            "vendor_id": vendor["id"],
            "invoice_number": "CN-2026-01",
            "bill_date": today,
            "lines": [{"description": "Server hosting", "rate_minor": 100_000, "gst_rate_bps": 0, "account": "cloud_expense"}],
        },
        status=201,
    )
    posted_bill = await founder.ok("post", f"/commerce/bills/{bill['id']}/submit")
    assert posted_bill["status"] == "posted"

    payment = await founder.ok(
        "post",
        "/commerce/payments",
        {
            "direction": "outbound",
            "party_id": vendor["id"],
            "payment_date": today,
            "account_id": bank["id"],
            "amount_minor": 100_000,
            "allocations": [{"bill_id": bill["id"], "amount_minor": 100_000}],
        },
        status=201,
    )
    assert payment["status"] == "posted"

    customer = await founder.ok(
        "post",
        "/commerce/customers",
        {"name": "Acme Retail LLP", "state_code": "KA", "registration": "unregistered"},
        status=201,
    )
    inv = await founder.ok(
        "post",
        "/commerce/invoices",
        {
            "customer_id": customer["id"],
            "invoice_date": today,
            "lines": [{"description": "SaaS subscription", "rate_minor": 250_000, "gst_rate_bps": 0}],
        },
        status=201,
    )
    posted_inv = await founder.ok("post", f"/commerce/invoices/{inv['id']}/submit")
    assert posted_inv["status"] == "posted"
    assert posted_inv["number"].startswith("INV/")

    receipt = await founder.ok(
        "post",
        "/commerce/payments",
        {
            "direction": "inbound",
            "party_id": customer["id"],
            "payment_date": today,
            "account_id": bank["id"],
            "amount_minor": 250_000,
            "allocations": [{"invoice_id": inv["id"], "amount_minor": 250_000}],
        },
        status=201,
    )
    assert receipt["status"] == "posted"

    aging = await founder.ok("get", "/commerce/invoices/aging")
    assert aging["items"] == []
