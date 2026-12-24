"""Contract and completion-certificate PDFs (reportlab, bundled DejaVu Sans so ₹ renders).

Text that the bundled font cannot draw is refused rather than printed as empty boxes: a
person must never be asked to sign a document they cannot read.
"""

from __future__ import annotations

import html
import io
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from koshai.core.errors import Invalid

FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
REGULAR, BOLD = "KoshSans", "KoshSans-Bold"
INK, MUTED, RULE = colors.HexColor("#14202b"), colors.HexColor("#5b6b79"), colors.HexColor("#d5dde4")
IST = timezone(timedelta(hours=5, minutes=30), "IST")


def _fonts() -> None:
    if REGULAR not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(REGULAR, str(FONT_DIR / "DejaVuSans.ttf")))
        pdfmetrics.registerFont(TTFont(BOLD, str(FONT_DIR / "DejaVuSans-Bold.ttf")))


def unrenderable(text: str) -> list[str]:
    _fonts()
    glyphs = pdfmetrics.getFont(REGULAR).face.charToGlyph
    return sorted({ch for ch in text if ord(ch) not in glyphs and not ch.isspace()})


def assert_renderable(*texts: str) -> None:
    missing = unrenderable(" ".join(texts))
    if missing:
        raise Invalid("The PDF cannot show some characters in this document (for example Devanagari). "
                      "Use English wording for now: " + " ".join(missing[:12]),
                      code="unsupported_characters", details={"characters": missing[:40]})


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(html.escape(text, quote=False), style)


def _style(name: str, size: float, *, bold: bool = False, color: Any = INK, space: float = 0) -> ParagraphStyle:
    return ParagraphStyle(name, fontName=BOLD if bold else REGULAR, fontSize=size, leading=size * 1.45, textColor=color,
                          spaceAfter=space)


class _Numbered(canvas.Canvas):
    """Two-pass canvas so every page can say 'Page n of m' and carry the footer."""

    footer_left = ""
    footer_banner = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pages: list[dict[str, Any]] = []

    def showPage(self) -> None:
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self) -> None:
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self.setFont(REGULAR, 7.5)
            self.setFillColor(MUTED)
            self.drawString(20 * mm, 12 * mm, self.footer_left)
            self.drawRightString(190 * mm, 12 * mm, f"Page {self._pageNumber} of {total}")
            if self.footer_banner:
                self.setFillColor(colors.HexColor("#9a3412"))
                self.drawString(20 * mm, 8 * mm, self.footer_banner)
            super().showPage()
        super().save()


def _build(story: list[Any], *, title: str, footer_left: str, banner: str) -> bytes:
    _fonts()
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm,
                            bottomMargin=22 * mm, title=title, author="KoshAI")

    def factory(*args: Any, **kwargs: Any) -> _Numbered:
        c = _Numbered(*args, **kwargs)
        c.footer_left, c.footer_banner = footer_left, banner
        return c

    doc.build(story, canvasmaker=factory)
    return buffer.getvalue()


def contract_pdf(*, title: str, reference: str, employer: str, counterparty: str, clauses: list[dict[str, Any]],
                 banner: str | None) -> bytes:
    assert_renderable(title, employer, counterparty, *(f"{c['title']} {c['text']}" for c in clauses))
    h1, small = _style("h1", 16, bold=True, space=2), _style("small", 8.5, color=MUTED, space=10)
    h2, body = _style("h2", 10.5, bold=True, space=2), _style("body", 9.5, space=8)
    story: list[Any] = [_p(title, h1), _p(f"{employer} · Reference {reference} · For {counterparty}", small)]
    if banner:
        story.append(_p(banner, _style("banner", 8.5, bold=True, color=colors.HexColor("#9a3412"), space=10)))
    for number, clause in enumerate(clauses, start=1):
        story.append(_p(f"{number}. {clause['title']}", h2))
        for para in clause["text"].split("\n"):
            if para.strip():
                story.append(_p(para.strip(), body))
    story += [Spacer(1, 8 * mm), _p("Signed electronically. The signature, its time and the SHA-256 fingerprint of this "
                                    "file are recorded on the completion certificate.", small)]
    return _build(story, title=title, footer_left=f"{reference} · {employer}"[:110], banner=banner or "")


def stamp(at: datetime) -> str:
    return f"{at.astimezone(IST):%d %b %Y %H:%M:%S} IST ({at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ})"


def certificate_pdf(*, certificate_id: str, title: str, reference: str, employer: str, document_sha256: str,
                    signature: dict[str, Any], events: list[dict[str, Any]], banner: str | None) -> bytes:
    h1, small = _style("h1", 16, bold=True, space=2), _style("small", 8.5, color=MUTED, space=8)
    label, value = _style("label", 8, color=MUTED), _style("value", 8.5)
    rows = [
        ("Certificate ID", certificate_id), ("Document", f"{title} ({reference})"), ("Issued by", employer),
        ("Document SHA-256", document_sha256), ("Signer", signature["signer_name"]),
        ("Signer email", signature["signer_email"]), ("Method", signature["method"]),
        ("Signed at", stamp(signature["signed_at"])), ("IP address", signature.get("ip") or "not recorded"),
        ("Device", (signature.get("user_agent") or "not recorded")[:300]), ("Consent given", signature["consent_text"]),
    ]
    for extra_label, extra_value in signature.get("extra", []):
        rows.append((extra_label, extra_value))
    assert_renderable(*(str(v) for _, v in rows))
    table = Table([[_p(k, label), _p(str(v), value)] for k, v in rows], colWidths=[38 * mm, 132 * mm])
    table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE),
                               ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    trail = Table([[_p("Time", label), _p("Event", label), _p("By", label), _p("IP", label)]] + [
        [_p(stamp(e["at"]), value), _p(e["kind"].replace("_", " "), value), _p(e["actor_kind"], value),
         _p(str(e["ip"] or "—"), value)] for e in events], colWidths=[68 * mm, 46 * mm, 22 * mm, 34 * mm], repeatRows=1)
    trail.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.4, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story = [_p("Completion certificate", h1),
             _p("This certificate records how the document below was signed. To check a copy of the document, compare "
                "its SHA-256 fingerprint with the one shown here, or upload it to the workspace's verify page.", small),
             table, Spacer(1, 6 * mm), _p("Audit trail", _style("h2", 10.5, bold=True, space=4)), trail]
    return _build(story, title=f"Completion certificate {certificate_id}", footer_left=f"{certificate_id} · {reference}",
                  banner=banner or "")
