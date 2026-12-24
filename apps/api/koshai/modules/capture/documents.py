"""Invoices and receipts: the extraction schema we ask Sarvam Document AI to fill, and the
deterministic re-validation of whatever comes back.

OCR output is untrusted. Every number is re-parsed into integer paise here; the arithmetic
a tax invoice must satisfy is re-checked (quantity × rate = line amount, lines add up to the
subtotal, tax matches the stated rates, subtotal + tax = total); identifiers are validated
(GSTIN check digit, PAN shape, PAN embedded in the GSTIN). A failed check never blocks the
draft — it lowers confidence and is shown to the reviewer, who decides.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from koshai.core.crypto import mask
from koshai.core.money import MAX_MINOR, format_inr
from koshai.modules.capture.config import RUPEE_TOLERANCE_MINOR
from koshai.modules.capture.nlu import dates, guard
from koshai.modules.capture.nlu.intent import TaxIntent

EXTRACTION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "document_type": {"type": "string", "enum": ["invoice", "receipt", "other"],
                          "description": "invoice = a bill requesting payment; receipt = proof that payment was made"},
        "supplier_name": {"type": "string", "description": "Legal or trade name of the seller issuing the document"},
        "supplier_gstin": {"type": "string", "description": "Seller's 15-character GSTIN"},
        "supplier_pan": {"type": "string", "description": "Seller's 10-character PAN, if printed"},
        "buyer_name": {"type": "string", "description": "Name of the customer the document is addressed to"},
        "buyer_gstin": {"type": "string", "description": "Customer's 15-character GSTIN"},
        "invoice_number": {"type": "string", "description": "Invoice, bill or receipt number"},
        "invoice_date": {"type": "string", "description": "Date of the document exactly as printed"},
        "currency": {"type": "string", "description": "ISO currency code of the amounts, e.g. INR"},
        "line_items": {
            "type": "array",
            "items": {"type": "object", "properties": {
                "description": {"type": "string", "description": "Item or service description"},
                "hsn_sac": {"type": "string", "description": "HSN or SAC code"},
                "quantity": {"type": "number", "description": "Quantity"},
                "unit_rate": {"type": "number", "description": "Price per unit before tax"},
                "amount": {"type": "number", "description": "Line amount before tax"},
                "tax_rate_percent": {"type": "number", "description": "Total GST rate applied to this line, in percent"},
            }},
        },
        "subtotal": {"type": "number", "description": "Total before tax"},
        "cgst_amount": {"type": "number", "description": "Total CGST"},
        "sgst_amount": {"type": "number", "description": "Total SGST or UTGST"},
        "igst_amount": {"type": "number", "description": "Total IGST"},
        "cess_amount": {"type": "number", "description": "Total cess"},
        "round_off": {"type": "number", "description": "Rounding adjustment, negative if subtracted"},
        "total_amount": {"type": "number", "description": "Grand total payable including tax"},
    },
}
EXTRACTION_INSTRUCTIONS = (
    "Indian tax invoice or payment receipt. Copy values exactly as printed. Amounts are plain numbers without "
    "currency symbols or thousands separators. Leave a field empty if it is not on the document.")

_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_PAN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_MONEY_JUNK = re.compile(r"(?i)rs\.?|inr|₹|,|\s|/-")
_REFERENCE = re.compile(r"[^A-Za-z0-9/_.#-]+")
MAX_LINES = 200


def gstin_is_valid(value: str) -> bool:
    """Format plus the mod-36 check digit."""
    if not _GSTIN.fullmatch(value):
        return False
    total = 0
    for index, ch in enumerate(value[:14]):
        product = _BASE36.index(ch) * (2 if index % 2 else 1)
        total += product // 36 + product % 36
    return _BASE36[(36 - total % 36) % 36] == value[14]


def to_minor(value: Any, *, allow_negative: bool = False) -> int | None:
    """Paise from whatever the OCR returned (number or string). ``None`` when it is not an amount."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        cleaned = _MONEY_JUNK.sub("", value)
        negative = cleaned.startswith("(") and cleaned.endswith(")")
        cleaned = cleaned.strip("()")
        if not cleaned:
            return None
        text = f"-{cleaned}" if negative else cleaned
    else:
        text = repr(value) if isinstance(value, float) else str(value)  # repr(float) is the shortest exact literal
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    if not number.is_finite():
        return None
    minor = int((number * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    if abs(minor) > MAX_MINOR or (minor < 0 and not allow_negative):
        return None
    return minor


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(repr(value) if isinstance(value, float) else str(value).replace(",", "").strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    return cleaned[:limit] or None


def _identifier(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return re.sub(r"[^A-Za-z0-9]", "", value).upper() or None


def parse_document_date(value: Any, today: date) -> date | None:
    text = _text(value, 40)
    if not text:
        return None
    spaced = re.sub(r"(?<=[A-Za-z])[-/,.]|[-/,.](?=[A-Za-z])", " ", text)  # "12-Mar-2026" -> "12 Mar 2026"
    found = dates.find_dates(spaced, today=today)
    explicit = [d for d in found if d.note not in ("month_assumed",)]
    return explicit[0].value if explicit else None


@dataclass(slots=True)
class Reading:
    """A validated document: JSON-safe ``extracted`` for display plus what the draft needs."""

    extracted: dict[str, Any]
    kind: str  # bill | expense
    amount_minor: int | None
    amount_confidence: float
    entry_date: date | None
    counterparty: str | None
    counterparty_confidence: float
    reference: str | None
    tax: TaxIntent | None
    description: str  # text used to pick a category
    supplier_pan: str | None  # never stored in clear: the service encrypts it
    warnings: list[dict[str, str]] = field(default_factory=list)
    suspicious: bool = False


def read(raw: dict[str, Any], *, today: date, confidence: Any = None) -> Reading:
    """Validate an extraction result. ``confidence(*path)`` returns the provider's 0-1 confidence or None."""
    warnings: list[dict[str, str]] = []
    checks: list[dict[str, Any]] = []
    suspicious = False

    def provider(*path: str | int) -> float | None:
        return confidence(*path) if callable(confidence) else None

    def warn(code: str, message: str) -> None:
        if not any(w["code"] == code for w in warnings):
            warnings.append({"code": code, "message": message})

    def safe_text(key: str, value: Any, limit: int) -> str | None:
        nonlocal suspicious
        text = _text(value, limit)
        if text and guard.scan(text):
            suspicious = True
            warn("suspicious_text", f"The {key.replace('_', ' ')} on this document contains instruction-like text. "
                                    "It was kept as plain text and not used.")
        return text

    def check(code: str, ok: bool, message: str, expected: int | None = None, found: int | None = None) -> None:
        checks.append({"code": code, "ok": ok, "message": message, "expected_minor": expected, "found_minor": found})
        if not ok:
            warn(code, message)

    def close(a: int, b: int, slack: int = RUPEE_TOLERANCE_MINOR) -> bool:
        return abs(a - b) <= slack

    document_type = raw.get("document_type") if raw.get("document_type") in ("invoice", "receipt", "other") else "other"
    supplier = safe_text("supplier_name", raw.get("supplier_name"), 200)
    buyer = safe_text("buyer_name", raw.get("buyer_name"), 200)
    gstin = _identifier(raw.get("supplier_gstin"))
    buyer_gstin = _identifier(raw.get("buyer_gstin"))
    pan = _identifier(raw.get("supplier_pan"))
    number_text = _text(raw.get("invoice_number"), 100)
    reference = _REFERENCE.sub("", number_text)[:60] if number_text and not guard.scan(number_text) else None
    invoice_date = parse_document_date(raw.get("invoice_date"), today)
    currency = (_identifier(raw.get("currency")) or "INR")[:3]

    if gstin and not gstin_is_valid(gstin):
        check("gstin_invalid", False, f"The supplier GSTIN {gstin[:2]}…{gstin[-3:]} fails its check digit — it may be misread or fake.")
    if pan and not _PAN.fullmatch(pan):
        check("pan_invalid", False, "The supplier PAN is not in the PAN format.")
        pan = None
    if pan and gstin and gstin_is_valid(gstin) and gstin[2:12] != pan:
        check("pan_gstin_mismatch", False, "The PAN printed on the document does not match the PAN inside the GSTIN.")
    if currency != "INR":
        warn("foreign_currency", f"This document is in {currency}. Capture records rupee amounts only — enter the INR value.")

    lines: list[dict[str, Any]] = []
    lines_total = 0
    lines_tax = Decimal(0)
    lines_complete = True
    raw_lines = raw.get("line_items") if isinstance(raw.get("line_items"), list) else []
    if len(raw_lines) > MAX_LINES:
        warn("too_many_lines", f"Only the first {MAX_LINES} line items were read.")
    for index, item in enumerate(raw_lines[:MAX_LINES]):
        if not isinstance(item, dict):
            continue
        quantity = _decimal(item.get("quantity"))
        rate_minor = to_minor(item.get("unit_rate"))
        amount_minor = to_minor(item.get("amount"))
        percent = _decimal(item.get("tax_rate_percent"))
        tax_bps = int(percent * 100) if percent is not None and 0 <= percent <= 100 and percent * 100 == int(percent * 100) else None
        hsn = _identifier(item.get("hsn_sac"))
        line = {
            "description": safe_text("line description", item.get("description"), 300),
            "hsn_sac": hsn if hsn and hsn.isdigit() and 4 <= len(hsn) <= 8 else None,
            "quantity": format(quantity.normalize(), "f") if quantity is not None and 0 < quantity < 10**9 else None,
            "unit_rate_minor": rate_minor, "amount_minor": amount_minor, "tax_rate_bps": tax_bps,
        }
        if quantity is not None and rate_minor is not None and amount_minor is not None:
            expected = int((quantity * rate_minor).quantize(Decimal(1), rounding=ROUND_HALF_UP))
            slack = max(RUPEE_TOLERANCE_MINOR, expected // 200)
            if not close(expected, amount_minor, slack):
                check("line_total_mismatch", False,
                      f"Line {index + 1}: {line['quantity']} × {format_inr(rate_minor)} is {format_inr(expected)}, "
                      f"but the line says {format_inr(amount_minor)}.", expected, amount_minor)
        if amount_minor is None:
            lines_complete = False
        else:
            lines_total += amount_minor
            if tax_bps is not None:
                lines_tax += Decimal(amount_minor) * tax_bps / Decimal(10_000)
        lines.append(line)

    subtotal = to_minor(raw.get("subtotal"))
    cgst = to_minor(raw.get("cgst_amount")) or 0
    sgst = to_minor(raw.get("sgst_amount")) or 0
    igst = to_minor(raw.get("igst_amount")) or 0
    cess = to_minor(raw.get("cess_amount")) or 0
    round_off = to_minor(raw.get("round_off"), allow_negative=True) or 0
    total = to_minor(raw.get("total_amount"))
    tax_total = cgst + sgst + igst

    if lines and lines_complete and subtotal is not None:
        ok = close(lines_total, subtotal)
        check("lines_subtotal", ok, "The line items add up to the subtotal." if ok else
              f"The line items add up to {format_inr(lines_total)}, but the subtotal says {format_inr(subtotal)}.",
              lines_total, subtotal)
    rated = [x for x in lines if x["tax_rate_bps"] is not None and x["amount_minor"] is not None]
    if rated and len(rated) == len(lines) and tax_total > 0:
        expected_tax = int(lines_tax.quantize(Decimal(1), rounding=ROUND_HALF_UP))
        ok = close(expected_tax, tax_total, RUPEE_TOLERANCE_MINOR * max(1, len(lines)))
        check("tax_matches_rates", ok, "The tax matches the rates on the lines." if ok else
              f"Tax at the stated rates comes to {format_inr(expected_tax)}, but the document says {format_inr(tax_total)}.",
              expected_tax, tax_total)
    if cgst and sgst and not close(cgst, sgst):
        check("cgst_sgst_unequal", False, f"CGST ({format_inr(cgst)}) and SGST ({format_inr(sgst)}) should be equal.", cgst, sgst)
    if igst and (cgst or sgst):
        check("igst_with_cgst", False, "A supply carries either IGST or CGST+SGST, not both.")
    base = subtotal if subtotal is not None else (lines_total if lines and lines_complete else None)
    if total is not None and base is not None:
        expected_total = base + tax_total + cess + round_off
        ok = close(expected_total, total)
        check("total_adds_up", ok, "Subtotal plus tax equals the total." if ok else
              f"Subtotal plus tax comes to {format_inr(expected_total)}, but the total says {format_inr(total)}.",
              expected_total, total)

    amount = total
    amount_confidence = 0.92
    if amount is None and base is not None:
        amount = base + tax_total + cess + round_off
        amount_confidence = 0.6
        warn("total_missing", "No grand total was found; it was computed from the subtotal and tax.")
    if amount is not None and amount <= 0:
        amount = None
    reported = provider("total_amount")
    if reported is not None:
        amount_confidence = min(amount_confidence, max(reported, 0.3))
    failures = sum(1 for c in checks if not c["ok"])
    for _ in range(failures):
        amount_confidence *= 0.6
    amount_confidence = round(max(0.3, amount_confidence), 3) if amount is not None else 0.0

    tax: TaxIntent | None = None
    if amount is not None and 0 < tax_total + cess < amount and currency == "INR":
        components = {k: v for k, v in (("cgst", cgst), ("sgst", sgst), ("igst", igst)) if v > 0}
        if components:
            tax = TaxIntent(treatment="inclusive", tax_minor=sum(components.values()), components=components,
                            supply="inter" if igst and not (cgst or sgst) else "intra", rate_source="document")
    if currency != "INR":
        amount, amount_confidence = None, 0.0

    counterparty = supplier if supplier and not guard.scan(supplier) else None
    party_confidence = min(0.9, provider("supplier_name") or 0.85) if counterparty else 0.0
    if invoice_date is None:
        warn("date_missing", "The document date could not be read; today's date was used.")
    elif invoice_date > today:
        warn("future_date", f"The document is dated {invoice_date.isoformat()}, which is in the future.")

    extracted = {
        "document_type": document_type, "supplier_name": supplier, "supplier_gstin": gstin,
        "supplier_gstin_valid": gstin_is_valid(gstin) if gstin else None,
        "supplier_pan_masked": mask(pan) if pan else None, "buyer_name": buyer, "buyer_gstin": buyer_gstin,
        "invoice_number": number_text if reference else None,
        "invoice_date": invoice_date.isoformat() if invoice_date else None, "currency": currency, "line_items": lines,
        "subtotal_minor": subtotal, "cgst_minor": cgst or None, "sgst_minor": sgst or None, "igst_minor": igst or None,
        "cess_minor": cess or None, "round_off_minor": round_off or None, "total_minor": total, "checks": checks,
    }
    description = " ".join(filter(None, [supplier if counterparty else None, *[x["description"] for x in lines[:20]]]))
    if guard.scan(description):
        description = ""
    return Reading(extracted=extracted, kind="expense" if document_type == "receipt" else "bill", amount_minor=amount,
                   amount_confidence=amount_confidence, entry_date=invoice_date, counterparty=counterparty,
                   counterparty_confidence=party_confidence, reference=reference, tax=tax, description=description,
                   supplier_pan=pan, warnings=warnings, suspicious=suspicious)
