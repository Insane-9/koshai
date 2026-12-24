"""Ledger exports for other accounting tools: Tally XML vouchers and Zoho Books journal CSV.

Amounts are formatted from integer paise with integer arithmetic (no float ever). Each export
returns its totals so the caller (and the UI) can show that debits equal credits.
"""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from typing import Any

from koshai.core.db import J, Tx
from koshai.core.errors import Invalid

MAX_RANGE_DAYS = 400
MASS_EXPORT_LINES = 5000
_XML_BAD = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


@dataclass(slots=True)
class Totals:
    entries: int = 0
    lines: int = 0
    debit_minor: int = 0
    credit_minor: int = 0

    @property
    def balanced(self) -> bool:
        return self.debit_minor == self.credit_minor

    def as_dict(self) -> dict[str, Any]:
        return {"entries": self.entries, "lines": self.lines, "debit_minor": self.debit_minor,
                "credit_minor": self.credit_minor, "balanced": self.balanced}


def rupees(minor: int) -> str:
    sign = "-" if minor < 0 else ""
    whole, paise = divmod(abs(int(minor)), 100)
    return f"{sign}{whole}.{paise:02d}"


def safe_cell(value: Any) -> str:
    """CSV formula-injection guard: a cell may not start with = + - @ or a control character."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


def _xml_text(value: Any) -> str:
    return _XML_BAD.sub("", "" if value is None else str(value))


async def _entries(tx: Tx, date_from: date, date_to: date) -> list[dict[str, Any]]:
    if date_to < date_from:
        raise Invalid("date_to must be on or after date_from.", code="invalid_range")
    if (date_to - date_from).days > MAX_RANGE_DAYS:
        raise Invalid(f"Export at most {MAX_RANGE_DAYS} days at a time.", code="range_too_long")
    rows = await tx.fetch_all(
        "SELECT je.id AS entry_id, je.seq, je.entry_date, je.narration, je.entry_type, je.source_type, je.currency, "
        " ll.line_no, ll.debit_minor, ll.credit_minor, ll.memo, a.code AS account_code, a.name AS account_name "
        "FROM journal_entries je JOIN ledger_lines ll ON ll.org_id = je.org_id AND ll.entry_id = je.id "
        "JOIN accounts a ON a.org_id = ll.org_id AND a.id = ll.account_id "
        "WHERE je.org_id = app.current_org() AND je.entry_date BETWEEN %(f)s AND %(t)s "
        "ORDER BY je.seq, ll.line_no", {"f": date_from, "t": date_to})
    grouped: dict[Any, dict[str, Any]] = {}
    for row in rows:
        entry = grouped.setdefault(row["entry_id"], {**{k: row[k] for k in (
            "entry_id", "seq", "entry_date", "narration", "entry_type", "source_type", "currency")}, "lines": []})
        entry["lines"].append(row)
    return list(grouped.values())


async def _record(tx: Tx, fmt: str, date_from: date, date_to: date, totals: Totals) -> None:
    await tx.audit("connectors.export_generated", "export", fmt,
                   {"format": fmt, "from": date_from.isoformat(), "to": date_to.isoformat(), **totals.as_dict()})
    if totals.lines >= MASS_EXPORT_LINES:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
            "VALUES (app.current_org(), 'mass_export', 'low', app.current_user_id(), %(d)s)",
            {"d": J({"format": fmt, "lines": totals.lines})})


async def tally_xml(tx: Tx, *, date_from: date, date_to: date) -> tuple[bytes, Totals]:
    entries = await _entries(tx, date_from, date_to)
    company = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
    totals = Totals()
    root = ET.Element("ENVELOPE")
    header = ET.SubElement(root, "HEADER")
    ET.SubElement(header, "TALLYREQUEST").text = "Import Data"
    body = ET.SubElement(root, "BODY")
    data = ET.SubElement(body, "IMPORTDATA")
    desc = ET.SubElement(data, "REQUESTDESC")
    ET.SubElement(desc, "REPORTNAME").text = "Vouchers"
    static = ET.SubElement(desc, "STATICVARIABLES")
    ET.SubElement(static, "SVCURRENTCOMPANY").text = _xml_text(company)
    req = ET.SubElement(data, "REQUESTDATA")
    for e in entries:
        msg = ET.SubElement(req, "TALLYMESSAGE")
        voucher = ET.SubElement(msg, "VOUCHER", {"REMOTEID": f"koshai-{e['entry_id']}", "VCHTYPE": "Journal",
                                                 "ACTION": "Create"})
        ET.SubElement(voucher, "DATE").text = e["entry_date"].strftime("%Y%m%d")
        ET.SubElement(voucher, "VOUCHERTYPENAME").text = "Journal"
        ET.SubElement(voucher, "VOUCHERNUMBER").text = str(e["seq"])
        ET.SubElement(voucher, "NARRATION").text = _xml_text(e["narration"])
        totals.entries += 1
        for ln in e["lines"]:
            debit, credit = int(ln["debit_minor"]), int(ln["credit_minor"])
            totals.lines += 1
            totals.debit_minor += debit
            totals.credit_minor += credit
            le = ET.SubElement(voucher, "ALLLEDGERENTRIES.LIST")
            ET.SubElement(le, "LEDGERNAME").text = _xml_text(ln["account_name"])
            # Tally convention: debits are negative amounts with ISDEEMEDPOSITIVE=Yes.
            ET.SubElement(le, "ISDEEMEDPOSITIVE").text = "Yes" if debit > 0 else "No"
            ET.SubElement(le, "AMOUNT").text = rupees(credit - debit)
    await _record(tx, "tally_xml", date_from, date_to, totals)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), totals


ZOHO_COLUMNS = ["Journal Date", "Journal Number", "Reference Number", "Notes", "Journal Type", "Currency", "Account",
                "Account Code", "Description", "Debit", "Credit", "Status"]


async def zoho_csv(tx: Tx, *, date_from: date, date_to: date) -> tuple[bytes, Totals]:
    entries = await _entries(tx, date_from, date_to)
    totals = Totals()
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(ZOHO_COLUMNS)
    for e in entries:
        totals.entries += 1
        for ln in e["lines"]:
            debit, credit = int(ln["debit_minor"]), int(ln["credit_minor"])
            totals.lines += 1
            totals.debit_minor += debit
            totals.credit_minor += credit
            writer.writerow([
                e["entry_date"].isoformat(), f"KOSH-{e['seq']}", safe_cell(f"koshai:{e['entry_id']}"),
                safe_cell(e["narration"]), "both", e["currency"], safe_cell(ln["account_name"]),
                safe_cell(ln["account_code"]), safe_cell(ln["memo"] or ""),
                rupees(debit) if debit else "", rupees(credit) if credit else "", "published"])
    await _record(tx, "zoho_csv", date_from, date_to, totals)
    return buf.getvalue().encode("utf-8-sig"), totals
