"""CA Review Brief PDF (reportlab, bundled DejaVu Sans so ₹ renders)."""

from __future__ import annotations

import html
import io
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
REGULAR, BOLD = "KoshBriefSans", "KoshBriefSans-Bold"
INK, MUTED, RULE = colors.HexColor("#14202b"), colors.HexColor("#5b6b79"), colors.HexColor("#d5dde4")
WARN = colors.HexColor("#9a3412")


def _fonts() -> None:
    if REGULAR not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(REGULAR, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont(BOLD, str(FONT_DIR / "DejaVuSans-Bold.ttf")))


def _safe(text: Any) -> str:
    """Characters the bundled font cannot draw become '?' (a brief must never show empty boxes silently)."""
    glyphs = pdfmetrics.getFont(REGULAR).face.charToGlyph
    return "".join(ch if ch.isspace() or ord(ch) in glyphs else "?" for ch in str(text))


def _style(name: str, size: float, *, bold: bool = False, color: Any = INK, space: float = 0) -> ParagraphStyle:
    return ParagraphStyle(name, fontName=BOLD if bold else REGULAR, fontSize=size, leading=size * 1.45,
                          textColor=color, spaceAfter=space)


def _p(text: Any, style: ParagraphStyle) -> Paragraph:
    return Paragraph(html.escape(_safe(text), quote=False), style)


def _table(rows: list[list[Any]], widths: list[float], body: ParagraphStyle, head: ParagraphStyle) -> Table:
    data = [[_p(cell, head if i == 0 else body) for cell in row] for i, row in enumerate(rows)]
    table = Table(data, colWidths=widths, repeatRows=1)
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE), ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 3),
                               ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    return table


def brief_pdf(brief: dict[str, Any]) -> bytes:
    _fonts()
    h1 = _style("h1", 16, bold=True, space=2)
    h2 = _style("h2", 11, bold=True, space=4)
    body, small = _style("body", 9), _style("small", 8, color=MUTED, space=6)
    head = _style("head", 8.5, bold=True, color=MUTED)
    warn = _style("warn", 8.5, bold=True, color=WARN, space=8)
    s = brief["summary"]
    story: list[Any] = [
        _p("CA Review Brief", h1),
        _p(f"{s['organization']} · {s.get('entity_name') or 'All entities'} · {brief['fiscal_year_label']} · "
           f"as of {brief['as_of']:%d %b %Y}", small),
        _p("Prepared by KoshAI as decision support for your Chartered Accountant. It is not an audit report, "
           "certificate or opinion and carries no UDIN.", warn),
        _p("1. Snapshot from the books", h2),
        _table([["Figure", "Amount", "Source"]] +
               [[f["label"], format_inr(f["amount_minor"]), f["source"]] for f in s["figures"]],
               [70 * mm, 40 * mm, 60 * mm], body, head),
        Spacer(1, 3 * mm),
        _p("Trial balance ties out." if s["trial_balance_balanced"] else
           "WARNING: the trial balance does not tie out.", body),
        Spacer(1, 5 * mm),
        _p(f"2. Pre-audit red flags ({len(s['red_flags'])})", h2),
    ]
    if s["red_flags"]:
        story.append(_table([["Severity", "Flag", "What to do"]] +
                            [[f["severity"], f["title"], f["detail"]] for f in s["red_flags"]],
                            [20 * mm, 65 * mm, 85 * mm], body, head))
    else:
        story.append(_p("No red flags found by the scan.", body))
    story += [Spacer(1, 5 * mm), _p(f"3. Compliance due in the next {s['calendar_days']} days", h2)]
    if s["upcoming"]:
        story.append(_table([["Due", "Filing", "Period", "Status"]] +
                            [[i["due_date"], i["title"], i["period"], f"{i['status']} · {i['verification_status']}"]
                             for i in s["upcoming"]], [24 * mm, 76 * mm, 40 * mm, 30 * mm], body, head))
    else:
        story.append(_p("Nothing due in this window on the rules on file.", body))
    story += [Spacer(1, 5 * mm), _p("4. For the CA to confirm", h2)]
    story += [_p(f"• {item}", body) for item in s["checklist"]]
    story += [Spacer(1, 6 * mm),
              _p(f"{s['unverified_rules_count']} statutory rule(s) used by KoshAI are unverified. "
                 f"{s['open_findings_count']} open audit finding(s).", small),
              _p(s["disclaimer"], small)]
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=18 * mm, title="CA Review Brief", author="KoshAI")
    doc.build(story)
    return buffer.getvalue()
