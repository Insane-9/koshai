"""The confirmation sentence read back before a draft is committed.

Built from the draft's own fields with fixed templates — never by a model — so what the
user hears is exactly what will be posted. English, or Hinglish when the capture was in
Hindi / Hinglish. ``speech`` is the same sentence written for a TTS voice (amounts as plain
numbers followed by "rupees"/"rupaye", no symbols).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from koshai.core.money import format_inr
from koshai.modules.capture.journal import NotReady, split_tax
from koshai.modules.capture.nlu.intent import CaptureIntent

_MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
           "November", "December")


@dataclass(frozen=True, slots=True)
class Readback:
    text: str
    speech: str
    language: str  # language_code for text-to-speech


def _spoken_date(value: date) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]} {value.year}"


def _amounts(minor: int) -> tuple[str, str]:
    """(display, spoken-number). ₹12,500 / '12500', ₹4,999.50 / '4999.50'."""
    rupees, paise = divmod(minor, 100)
    return format_inr(minor, paise=paise != 0), f"{rupees}.{paise:02d}" if paise else str(rupees)


def build(intent: CaptureIntent, *, language: str | None, status: str, clarification: dict[str, Any] | None = None,
          refusal_reason: str | None = None) -> Readback:
    hinglish = (language or "").lower().startswith("hi")
    tts = "hi-IN" if hinglish else "en-IN"
    if refusal_reason:
        text = ("Yeh entry nahi ban sakti. " if hinglish else "This could not be captured. ") + refusal_reason
        return Readback(text, text, tts)
    if intent.kind == "unknown":
        text = "Samajh nahi aaya. Kripya dobara bolein ya type karein." if hinglish else \
            "I could not understand that. Please say it again or type it."
        return Readback(text, text, tts)
    if intent.kind == "note":
        memo = (intent.memo or "").strip()
        text = f"Note save hoga: {memo}" if hinglish else f"Saving a note: {memo}"
        return Readback(text, text, tts)

    def sentence(spoken: bool) -> str:
        unit = ("rupaye" if hinglish else "rupees")

        def money(minor: int) -> str:
            display, number = _amounts(minor)
            return f"{number} {unit}" if spoken else display

        amount = money(intent.amount_minor) if intent.amount_minor is not None else ("rakam pata nahi" if hinglish else "an unknown amount")
        party = intent.counterparty
        pay = intent.payment_account.name if intent.payment_account else None
        category = intent.category_account.name if intent.category_account else None
        when = _spoken_date(intent.entry_date) if intent.entry_date else None
        parts: list[str]
        if hinglish:
            if intent.kind == "transfer":
                parts = [f"{amount} ka transfer"]
                if pay and intent.transfer_to_account:
                    parts.append(f"{pay} se {intent.transfer_to_account.name} mein")
            elif intent.kind in ("income", "invoice"):
                parts = [f"{party} se {amount}" if party else amount]
                parts.append("ka invoice" if intent.kind == "invoice" else "mile")
                if pay:
                    parts.append(f"{pay} mein")
                if category:
                    parts.append(f"{category} ke under")
            else:
                label = {"expense": "ka kharcha", "bill": "ka bill", "claim": "ka expense claim"}[intent.kind]
                parts = [f"{party} ko {amount} {label}" if party else f"{amount} {label}"]
                if pay:
                    parts.append(f"{pay} se")
                if category:
                    parts.append(f"{category} mein")
            if when:
                parts.append(f"tarikh {when}")
        else:
            if intent.kind == "transfer":
                parts = [f"Transfer of {amount}"]
                if pay and intent.transfer_to_account:
                    parts.append(f"from {pay} to {intent.transfer_to_account.name}")
            elif intent.kind in ("income", "invoice"):
                parts = [f"Invoice of {amount}" if intent.kind == "invoice" else f"Received {amount}"]
                if party:
                    parts.append(f"{'to' if intent.kind == 'invoice' else 'from'} {party}")
                if pay:
                    parts.append(f"into {pay}")
                if category:
                    parts.append(f"under {category}")
            else:
                label = {"expense": "Expense", "bill": "Bill", "claim": "Expense claim"}[intent.kind]
                parts = [f"{label} of {amount}"]
                if party:
                    parts.append(f"{'from' if intent.kind == 'bill' else 'to'} {party}")
                if pay:
                    parts.append(f"paid from {pay}")
                if category:
                    parts.append(f"under {category}")
            if when:
                parts.append(f"dated {when}")
        text = ", ".join(parts) + "."
        if intent.tax is not None and intent.tax.treatment != "none" and intent.amount_minor is not None:
            try:
                split = split_tax(intent.amount_minor, intent.tax)
            except NotReady:
                split = None
            if split is not None and split.tax_minor:
                rate = f" at {intent.tax.rate_bps / 100:g} percent" if intent.tax.rate_bps is not None else ""
                if hinglish:
                    rate = f" {intent.tax.rate_bps / 100:g} percent" if intent.tax.rate_bps is not None else ""
                    extra = "shamil hai" if intent.tax.treatment == "inclusive" else f"alag se, total {money(split.gross_minor)}"
                    text += f" GST{rate} {money(split.tax_minor)} {extra}."
                else:
                    extra = "is included" if intent.tax.treatment == "inclusive" else f"is extra, total {money(split.gross_minor)}"
                    text += f" GST of {money(split.tax_minor)}{rate} {extra}."
        if status == "needs_clarification" and clarification:
            text += " " + str(clarification.get("question", ""))
        elif status in ("draft", "needs_attention"):
            text += " Confirm karein?" if hinglish else " Shall I confirm?"
        return text

    return Readback(sentence(False), sentence(True), tts)
