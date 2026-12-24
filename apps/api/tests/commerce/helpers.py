"""Shared helpers for commerce tests."""

from __future__ import annotations

from datetime import date
from typing import Any

from koshai.modules.commerce.common import gstin_check_char

TODAY = date.today()
CODE = {"bank": "1010", "ar": "1100", "tds_receivable": "1200", "cgst_in": "1210", "sgst_in": "1211",
        "igst_in": "1212", "ap": "2000", "cgst_out": "2100", "sgst_out": "2101", "igst_out": "2102", "rcm": "2110",
        "tds_payable": "2200", "customer_advances": "2400", "fx_gain": "4120", "fx_loss": "6300", "rounding": "6320",
        "vendor_advances": "1320"}
PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"


def gstin(state: str = "29", pan: str = "AAACB1234C") -> str:
    head = f"{state}{pan}1Z"
    return head + gstin_check_char(head)


async def vendor(actor: Any, name: str = "Acme Supplies Pvt Ltd", **extra: Any) -> dict[str, Any]:
    body = {"name": name, "state_code": "KA", **extra}
    if "gstin" in body:
        body.pop("state_code")
    return await actor.ok("post", "/commerce/vendors", body, status=201)


async def customer(actor: Any, name: str = "Globex Retail LLP", **extra: Any) -> dict[str, Any]:
    return await actor.ok("post", "/commerce/customers", {"name": name, "state_code": "KA", **extra}, status=201)


def line(rupees: int | str, *, gst: int = 0, account: str | None = "professional_fees", **extra: Any) -> dict[str, Any]:
    from koshai.core.money import to_minor

    out = {"description": extra.pop("description", "Services"), "rate_minor": to_minor(str(rupees)),
           "gst_rate_bps": gst, **extra}
    if account:
        out["account"] = account
    return out


def iline(rupees: int | str, *, gst: int = 0, **extra: Any) -> dict[str, Any]:
    """An invoice line (revenue account defaults on the server)."""
    return line(rupees, gst=gst, account=None, **extra)


async def bill(actor: Any, vendor_id: str, number: str, lines: list[dict[str, Any]], *, submit: bool = True,
               on: date | None = None, **extra: Any) -> dict[str, Any]:
    created = await actor.ok("post", "/commerce/bills", {
        "vendor_id": vendor_id, "invoice_number": number, "bill_date": (on or TODAY).isoformat(), "lines": lines,
        **extra}, status=201)
    if not submit:
        return created
    return await actor.ok("post", f"/commerce/bills/{created['id']}/submit")


async def invoice(actor: Any, customer_id: str, lines: list[dict[str, Any]], *, submit: bool = True,
                  on: date | None = None, **extra: Any) -> dict[str, Any]:
    created = await actor.ok("post", "/commerce/invoices", {
        "customer_id": customer_id, "invoice_date": (on or TODAY).isoformat(), "lines": lines, **extra}, status=201)
    if not submit:
        return created
    return await actor.ok("post", f"/commerce/invoices/{created['id']}/submit")


def pay_body(direction: str, party_id: str, amount_minor: int, allocations: list[dict[str, Any]], *,
             on: date | None = None, **extra: Any) -> dict[str, Any]:
    return {"direction": direction, "party_id": party_id, "payment_date": (on or TODAY).isoformat(),
            "amount_minor": amount_minor, "allocations": allocations, **extra}


async def pay(actor: Any, direction: str, party_id: str, amount_minor: int, allocations: list[dict[str, Any]],
              **extra: Any) -> dict[str, Any]:
    return await actor.ok("post", "/commerce/payments", pay_body(direction, party_id, amount_minor, allocations, **extra),
                          status=201)


async def entry_lines(actor: Any, entry_id: str) -> dict[str, tuple[int, int]]:
    """account code -> (total debit, total credit) of one journal entry."""
    entry = await actor.ok("get", f"/ledger/journals/{entry_id}")
    out: dict[str, tuple[int, int]] = {}
    for ln in entry["lines"]:
        d, c = out.get(ln["account_code"], (0, 0))
        out[ln["account_code"]] = (d + ln["debit_minor"], c + ln["credit_minor"])
    assert sum(d for d, _ in out.values()) == sum(c for _, c in out.values())
    return out


async def tied(actor: Any, side: str, expected_minor: int | None = None, as_of: date | None = None) -> dict[str, Any]:
    """Aging for a side, asserting it equals the control account in the ledger."""
    query = f"?as_of={as_of.isoformat()}" if as_of else ""
    report = await actor.ok("get", f"/commerce/aging/{side}{query}")
    assert report["ties_to_ledger"]["ok"], report["ties_to_ledger"]
    assert sum(report["buckets"].values()) == report["total_minor"]
    if expected_minor is not None:
        assert report["total_minor"] == expected_minor, report["total_minor"]
    return report


async def approve(actor: Any, request_id: str, version: int = 1) -> dict[str, Any]:
    return await actor.ok("post", f"/approvals/{request_id}/decide", {"decision": "approve", "version": version})
