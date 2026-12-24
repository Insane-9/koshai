"""What a person can add, as data. The "Add an account" screen is drawn from this list and nothing else.

A new gateway, wallet or bank needs no code: it is a row here (a shortcut with a name filled in), or simply a
name typed into "Any other". ``how`` picks the form; the forms are few and general.
"""

from __future__ import annotations

from typing import Any

from koshai.config import Settings
from koshai.core import oauth

_CHANNEL = "Upload its statement, or let it send each transaction here."

_ENTRIES: list[dict[str, Any]] = [
    # --- mail
    {"key": "gmail", "group": "mail", "name": "Gmail or Google Workspace", "how": "google",
     "blurb": "Sign in with Google. KoshAI can read, never send or delete."},
    {"key": "outlook", "group": "mail", "name": "Outlook or Microsoft 365", "how": "microsoft",
     "blurb": "Sign in with Microsoft. KoshAI can read, never send or delete."},
    {"key": "imap", "group": "mail", "name": "Any other mailbox", "how": "imap",
     "blurb": "Zoho Mail, your own domain, or Gmail with an app password."},
    {"key": "forward", "group": "mail", "name": "Forwarding service", "how": "forward",
     "blurb": "A mail service posts signed copies here. For technical teams."},
    # --- payment channels
    {"key": "razorpay_login", "group": "payments", "name": "Razorpay", "how": "razorpay_login",
     "blurb": "Sign in with Razorpay. Read-only: payments, refunds and settlements."},
    {"key": "razorpay_key", "group": "payments", "name": "Razorpay with an API key", "how": "razorpay_key",
     "blurb": "Paste a key from your Razorpay dashboard. Works today."},
    {"key": "stripe", "group": "payments", "name": "Stripe", "how": "stripe",
     "blurb": "Stripe sends each payment here as it happens."},
    *({"key": name.lower().replace(" ", "_"), "group": "payments", "name": name, "how": "channel", "type": kind,
       "blurb": _CHANNEL} for name, kind in (
        ("PhonePe", "gateway"), ("Paytm", "gateway"), ("Cashfree", "gateway"), ("PayU", "gateway"),
        ("Google Pay", "upi"))),
    {"key": "any_channel", "group": "payments", "name": "Any other payment channel", "how": "channel", "type": "gateway",
     "blurb": "Type its name. " + _CHANNEL},
    # --- banks and cards
    {"key": "any_bank", "group": "bank", "name": "Any bank account", "how": "channel", "type": "bank",
     "blurb": "Type its name and upload the statement as CSV."},
    {"key": "card", "group": "cards", "name": "Any company card", "how": "card",
     "blurb": "Credit or debit, any bank. Last four digits only, then upload its statement."},
    # --- other systems
    {"key": "notion", "group": "other", "name": "Notion", "how": "notion",
     "blurb": "Turns to-dos in your notes into items to review."},
    {"key": "webhook", "group": "other", "name": "Any system with webhooks", "how": "webhook",
     "blurb": "Your own software posts signed events here. For technical teams."},
    # --- not available yet, and what to use instead
    {"key": "bank_feed", "group": "bank", "name": "Automatic bank feed", "how": "later",
     "blurb": "Banks share data only through RBI's Account Aggregator system, with a licensed partner. "
              "Until then, upload the bank's CSV."},
    {"key": "card_feed", "group": "cards", "name": "Automatic card feed", "how": "later",
     "blurb": "Needs an agreement with each card issuer. Until then, upload the card statement."},
    {"key": "zoho_sync", "group": "other", "name": "Zoho Books live sync", "how": "later",
     "blurb": "Until then, use Export books, which makes a file Zoho Books can import."},
]

_NEEDS: dict[str, oauth.ProviderKey] = {"google": "google", "microsoft": "microsoft", "razorpay_login": "razorpay"}


def entries(settings: Settings) -> dict[str, Any]:
    items = []
    for entry in _ENTRIES:
        need = _NEEDS.get(entry["how"])
        state = "coming_soon" if entry["how"] == "later" else (
            "needs_setup" if need and not oauth.is_set_up(settings, need) else "ready")
        items.append({**entry, "state": state})
    return {"items": items, "redirect_uri": oauth.redirect_uri(settings),
            "microsoft_admin_url": oauth.admin_consent_url(settings) if oauth.is_set_up(settings, "microsoft") else None}
