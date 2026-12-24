"""Payslip PDF (reportlab). Uses the bundled DejaVu Sans so that ₹ renders; amounts use Indian
digit grouping via ``koshai.core.money.format_inr``."""

from __future__ import annotations

import html
import io
from datetime import date
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from koshai.core.money import format_inr

FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
REGULAR, BOLD = "KoshSans", "KoshSans-Bold"
INK, MUTED, RULE, TINT = colors.HexColor("#14202b"), colors.HexColor("#5b6b79"), colors.HexColor("#d5dde4"), colors.HexColor("#f3f6f8")


def _fonts() -> None:
    if REGULAR not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(REGULAR, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont(BOLD, str(FONT_DIR / "DejaVuSans-Bold.ttf")))


def _style(name: str, size: float, *, bold: bool = False, color: Any = INK, align: int = 0, leading: float | None = None) -> ParagraphStyle:
    return ParagraphStyle(name, fontName=BOLD if bold else REGULAR, fontSize=size, leading=leading or size * 1.35,
                          textColor=color, alignment=align)


def escape(value: str) -> str:
    return html.escape(value, quote=False)


def _money(minor: int) -> str:
    return format_inr(int(minor))


def _text(value: Any) -> str:
    return escape("—" if value in (None, "") else str(value))


def render_payslip(slip: dict[str, Any], *, organisation: str, entity: str, ytd: dict[str, int]) -> bytes:
    """Render one stored payslip. ``slip`` is the payslip row (with ``snapshot`` and ``lines``)."""
    _fonts()
    h1, h2 = _style("h1", 15, bold=True), _style("h2", 9, bold=True, color=MUTED)
    body, small = _style("body", 8.5), _style("small", 7.2, color=MUTED)
    right, right_bold = _style("right", 8.5, align=2), _style("right_bold", 8.5, bold=True, align=2)
    bold = _style("bold", 8.5, bold=True)
    employee, attendance, lines = slip["snapshot"]["employee"], slip["snapshot"]["attendance"], slip["lines"]
    period: date = slip["period_start"]
    title = "Full and final settlement" if slip["kind"] == "fnf" else f"Payslip · {period:%B %Y}"
    story: list[Any] = [
        Paragraph(_text(entity or organisation), h1),
        Paragraph(f"{escape(title)} &nbsp;·&nbsp; {_text(slip['number'])}"
                  + ("" if slip.get("finalised_at") else " &nbsp;·&nbsp; DRAFT — not yet approved"), h2),
        Spacer(1, 5 * mm),
    ]
    tax = slip["snapshot"].get("tax") or {}
    regime = {"ITA_1961": "Income-tax Act, 1961", "ITA_2025": "Income-tax Act, 2025"}.get(tax.get("regime") or "", tax.get("regime"))
    facts = [
        ("Employee", employee["full_name"]), ("Employee code", employee["employee_code"]),
        ("Designation", employee.get("designation")), ("Date of joining", employee.get("joining_date")),
        ("PAN", employee.get("pan_masked")), ("UAN", employee.get("uan_masked")),
        ("Bank account", employee.get("bank_account_masked")), ("Work state", employee.get("work_state")),
        ("Days in month", attendance["days_in_month"]), ("Paid days", attendance["paid_days"]),
        ("Loss-of-pay days", attendance["lop_days"]), ("Pay date", slip["pay_date"].isoformat()),
        ("Tax regime", f"{tax.get('option', '—')} regime · {regime or '—'}"), ("Tax year", tax.get("tax_year")),
    ]
    rows = [[Paragraph(_text(a[0]), small), Paragraph(_text(a[1]), body), Paragraph(_text(b[0]), small),
             Paragraph(_text(b[1]), body)] for a, b in zip(facts[0::2], facts[1::2], strict=True)]
    info = Table(rows, colWidths=[28 * mm, 62 * mm, 28 * mm, 62 * mm])
    info.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                              ("TOPPADDING", (0, 0), (-1, -1), 2), ("LINEBELOW", (0, -1), (-1, -1), 0.6, RULE)]))
    story += [info, Spacer(1, 4 * mm)]

    earnings = [(e["label"], e["amount_minor"]) for e in lines["earnings"]]
    deductions = [(d["label"], d["amount_minor"]) for d in lines["deductions"] if d["amount_minor"] or d["shortfall_minor"]]
    height = max(len(earnings), len(deductions), 1)
    grid = [[Paragraph("Earnings", bold), Paragraph("Amount", right_bold), Paragraph("Deductions", bold),
             Paragraph("Amount", right_bold)]]
    for index in range(height):
        e = earnings[index] if index < len(earnings) else ("", None)
        d = deductions[index] if index < len(deductions) else ("", None)
        grid.append([Paragraph(escape(e[0]), body), Paragraph(_money(e[1]) if e[1] is not None else "", right),
                     Paragraph(escape(d[0]), body), Paragraph(_money(d[1]) if d[1] is not None else "", right)])
    grid.append([Paragraph("Total earnings", bold), Paragraph(_money(slip["total_earnings_minor"]), right_bold),
                 Paragraph("Total deductions", bold), Paragraph(_money(slip["total_deductions_minor"]), right_bold)])
    table = Table(grid, colWidths=[58 * mm, 32 * mm, 58 * mm, 32 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), TINT), ("BACKGROUND", (0, -1), (-1, -1), TINT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE), ("LINEABOVE", (0, -1), (-1, -1), 0.6, RULE),
        ("LINEAFTER", (1, 0), (1, -1), 0.6, RULE), ("BOX", (0, 0), (-1, -1), 0.6, RULE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story += [table, Spacer(1, 4 * mm)]

    net = Table([[Paragraph("Net pay", _style("net", 11, bold=True)),
                  Paragraph(_money(slip["net_minor"]), _style("net_amount", 13, bold=True, align=2))]],
                colWidths=[90 * mm, 90 * mm])
    net.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), TINT), ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                             ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                             ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]))
    story += [net, Spacer(1, 2 * mm)]
    if slip.get("shortfall_minor"):
        story.append(Paragraph(
            f"Deductions of {_money(slip['shortfall_minor'])} could not be recovered this month without taking net pay "
            "below zero and have been carried forward.", small))
    story.append(Spacer(1, 3 * mm))

    employer = lines.get("employer_contributions") or []
    if employer:
        cells = [[Paragraph("Employer contributions (not deducted from pay)", bold), Paragraph("Amount", right_bold)]]
        cells += [[Paragraph(escape(x["label"]), body), Paragraph(_money(x["amount_minor"]), right)] for x in employer]
        cells.append([Paragraph("Total", bold), Paragraph(_money(slip["employer_contributions_minor"]), right_bold)])
        block = Table(cells, colWidths=[148 * mm, 32 * mm])
        block.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), TINT), ("BOX", (0, 0), (-1, -1), 0.6, RULE),
                                   ("LINEABOVE", (0, -1), (-1, -1), 0.6, RULE), ("TOPPADDING", (0, 0), (-1, -1), 3),
                                   ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
        story += [block, Spacer(1, 4 * mm)]

    labels = (("Gross earnings", "gross_minor"), ("Provident fund", "epf_employee_minor"), ("ESI", "esi_employee_minor"),
              ("Professional tax", "pt_minor"), ("Income tax (TDS)", "tds_minor"), ("Net pay", "net_minor"))
    year = Table([[Paragraph(f"Year to date · {escape(a)}", small) for a, _ in labels],
                  [Paragraph(_money(ytd.get(k, 0)), body) for _, k in labels]], colWidths=[30 * mm] * 6)
    year.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, RULE), ("INNERGRID", (0, 0), (-1, -1), 0.3, RULE),
                              ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [year, Spacer(1, 5 * mm)]

    if slip.get("unverified_rules"):
        story.append(Paragraph(
            "<b>Unverified statutory rules.</b> One or more statutory rates, slabs or thresholds used for this payslip "
            "have not been verified by a qualified professional. Confirm the figures with your Chartered Accountant.",
            _style("warn", 7.6, color=colors.HexColor("#8a4b00"))))
        story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(
        "This is a computer-generated payslip and does not require a signature. Amounts are in Indian rupees (₹). "
        "Decision support and financial information only — not a statutory certificate.", small))

    buffer = io.BytesIO()
    document = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm,
                                 bottomMargin=14 * mm, title=f"{title} {slip['number']}", author=organisation,
                                 subject="Payslip")
    document.build(story)
    return buffer.getvalue()
