"""Shared building blocks for the commerce module: identifier validation, masking, the
"no card numbers, ever" guard, settings, entities, FX and notifications.

Nothing in here is a statutory rate or threshold — those live in ``tax.py`` and come from
``koshai.core.statutory``. What is here are identifier *formats* (GSTIN check digit, PAN and
IFSC shapes, the Luhn test) which are definitions, not rules that change with a Finance Act.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from typing import Annotated, Any
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from koshai.core.crypto import mask
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Forbidden, Invalid, NotFound
from koshai.core.money import MAX_MINOR, convert

# ---------------------------------------------------------------------------------------
# Field types shared by the request models
# ---------------------------------------------------------------------------------------
Paise = Annotated[int, Field(ge=0, le=MAX_MINOR)]
PositivePaise = Annotated[int, Field(gt=0, le=MAX_MINOR)]
Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]
StateCode = Annotated[str, StringConstraints(strip_whitespace=True, to_upper=True, pattern=r"^[A-Z]{2}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=10, max_length=1000)]
RuleKey = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_]{1,40}$")]
HsnSac = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{4,8}$")]
FxRate = Annotated[int, Field(gt=0, le=10**14)]
QuantityMilli = Annotated[int, Field(gt=0, le=10**12)]
RateBps = Annotated[int, Field(ge=0, le=10_000)]

BASE_CURRENCY = "INR"
_IST = ZoneInfo("Asia/Kolkata")


def today() -> date:
    """The business date: India time, the same clock the ledger kernel uses."""
    return datetime.now(_IST).date()


class StrictModel(BaseModel):
    """Request bodies refuse unknown fields: a typo must not be silently ignored on a financial document."""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------------------
# GSTIN / PAN / bank identifiers
# ---------------------------------------------------------------------------------------
_GSTIN_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_PAN_RE = re.compile(r"^[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]$")
_IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_ACCOUNT_RE = re.compile(r"^[A-Z0-9]{6,34}$")
_UPI_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,254}@[a-z][a-z0-9]{1,63}$")

# GST state code (first two digits of a GSTIN) -> ISO 3166-2:IN subdivision.
GST_STATE_CODES: dict[str, str] = {
    "01": "JK", "02": "HP", "03": "PB", "04": "CH", "05": "UK", "06": "HR", "07": "DL", "08": "RJ", "09": "UP",
    "10": "BR", "11": "SK", "12": "AR", "13": "NL", "14": "MN", "15": "MZ", "16": "TR", "17": "ML", "18": "AS",
    "19": "WB", "20": "JH", "21": "OD", "22": "CG", "23": "MP", "24": "GJ", "26": "DH", "27": "MH", "29": "KA",
    "30": "GA", "31": "LD", "32": "KL", "33": "TN", "34": "PY", "35": "AN", "36": "TS", "37": "AP", "38": "LA",
}
STATE_ALIASES = {"OR": "OD", "CT": "CG", "TG": "TS", "UT": "UK", "DN": "DH", "DD": "DH"}
VALID_STATES = frozenset(GST_STATE_CODES.values())


def normalize_state(code: str | None) -> str | None:
    if not code:
        return None
    value = code.strip().upper().removeprefix("IN-")
    value = STATE_ALIASES.get(value, value)
    if value not in VALID_STATES:
        raise Invalid(f"'{code}' is not a recognised Indian state or union territory code.", code="unknown_state")
    return value


def gstin_check_char(first14: str) -> str:
    """Check character of a GSTIN (base-36 Luhn variant, weights 1,2,1,2…)."""
    total = 0
    for index, char in enumerate(first14):
        product = _GSTIN_ALPHABET.index(char) * (2 if index % 2 else 1)
        total += product // 36 + product % 36
    return _GSTIN_ALPHABET[(36 - total % 36) % 36]


def validate_gstin(value: str) -> str:
    gstin = value.strip().upper()
    if not _GSTIN_RE.match(gstin):
        raise Invalid("That GSTIN is not in the 15-character format.", code="invalid_gstin")
    if gstin[:2] not in GST_STATE_CODES and gstin[:2] not in ("97", "99"):
        raise Invalid("That GSTIN starts with an unknown state code.", code="invalid_gstin")
    if gstin_check_char(gstin[:14]) != gstin[14]:
        raise Invalid("That GSTIN fails its check digit — one character is wrong.", code="invalid_gstin")
    return gstin


def gstin_state(gstin: str) -> str | None:
    return GST_STATE_CODES.get(gstin[:2])


def gstin_pan(gstin: str) -> str:
    return gstin[2:12]


def validate_pan(value: str) -> str:
    pan = value.strip().upper()
    if not _PAN_RE.match(pan):
        raise Invalid("That PAN is not in the AAAAA9999A format.", code="invalid_pan")
    return pan


def pan_payee_type(pan: str) -> str:
    """Fourth character of a PAN encodes the holder type; TDS rules distinguish individuals/HUFs from the rest."""
    return "individual_huf" if pan[3] in ("P", "H") else "other"


def validate_ifsc(value: str) -> str:
    ifsc = value.strip().upper()
    if not _IFSC_RE.match(ifsc):
        raise Invalid("That IFSC is not valid (4 letters, a zero, 6 characters).", code="invalid_ifsc")
    return ifsc


def validate_account_number(value: str) -> str:
    number = re.sub(r"[\s-]", "", value).upper()
    if not _ACCOUNT_RE.match(number):
        raise Invalid("That bank account number is not valid.", code="invalid_account_number")
    return number


def validate_upi(value: str) -> str:
    upi = value.strip().lower()
    if not _UPI_RE.match(upi):
        raise Invalid("That UPI id is not valid (expected name@handle).", code="invalid_upi")
    return upi


def mask_upi(upi: str | None) -> str | None:
    if not upi:
        return upi
    local, _, handle = upi.partition("@")
    shown = local[:2] if len(local) > 3 else ""
    return f"{shown}{'•' * max(2, len(local) - len(shown))}@{handle}"


def mask_identifier(value: str | None) -> str | None:
    return mask(value)


def norm_name(name: str) -> str:
    """Comparison form of a party / merchant name: lowercase alphanumerics, legal suffixes dropped."""
    cleaned = re.sub(r"[^a-z0-9 ]+", " ", name.lower())
    words = [w for w in cleaned.split() if w not in _LEGAL_SUFFIXES]
    return " ".join(words) or cleaned.strip() or name.lower().strip()


_LEGAL_SUFFIXES = frozenset({"pvt", "private", "ltd", "limited", "llp", "inc", "llc", "co", "company", "corp",
                             "corporation", "india", "the", "and", "opc", "plc", "gmbh"})


def norm_document_number(number: str) -> str:
    """Vendor invoice numbers compared without case, spaces, punctuation or leading zeros: 'INV-0042' == 'inv 42'."""
    cleaned = re.sub(r"[^A-Z0-9]+", "", number.upper())
    digits = re.sub(r"(?<![0-9])0+(?=[0-9])", "", cleaned)
    return (digits or cleaned or number.strip().upper())[:64]


def email_domain(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    return email.rsplit("@", 1)[1].strip().lower().rstrip(".") or None


def norm_domain(domain: str) -> str:
    value = domain.strip().lower().lstrip("@").rstrip(".")
    if not re.match(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$", value):
        raise Invalid(f"'{domain}' is not a valid email domain.", code="invalid_domain")
    return value


# ---------------------------------------------------------------------------------------
# PCI minimisation: a full card number must never enter the system, in any field
# ---------------------------------------------------------------------------------------
_PAN_CANDIDATE = re.compile(r"(?<![0-9])(?:[0-9][ -]?){12,18}[0-9](?![0-9])")


def luhn_valid(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        n = ord(char) - 48
        if index % 2:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


_DIGIT_GROUPS = re.compile(r"[0-9]+(?:[ -][0-9]+)*")


def find_card_number(text: str) -> bool:
    """True when ``text`` contains 13–19 digits (written solid or in space / dash separated groups) that pass
    the Luhn test. Every window of whole groups is tried, so '4111 1111 1111 1111 250.00' is still caught."""
    for match in _DIGIT_GROUPS.finditer(text):
        groups = re.split(r"[ -]", match.group(0))
        for start in range(len(groups)):
            digits = ""
            for group in groups[start:]:
                digits += group
                if len(digits) > 19:
                    break
                if len(digits) >= 13 and len(set(digits)) > 1 and luhn_valid(digits):
                    return True
    return False


_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _walk(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        if not _UUID_RE.match(value):  # ids are not free text; an all-digit UUID group is not a card number
            yield value
    elif isinstance(value, bool):
        return
    elif isinstance(value, int):
        yield str(value)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _walk(item)
    elif isinstance(value, list | tuple | set):
        for item in value:
            yield from _walk(item)


def contains_card_number(payload: Any) -> bool:
    return any(find_card_number(text) for text in _walk(payload))


def scrub_card_numbers(text: str) -> str:
    """Replace anything that looks like a full card number with a masked form keeping the last four digits."""

    def _mask(match: re.Match[str]) -> str:
        digits = re.sub(r"[ -]", "", match.group(0))
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and luhn_valid(digits):
            return "•" * (len(digits) - 4) + digits[-4:]
        return match.group(0)

    return _PAN_CANDIDATE.sub(_mask, text)


CARD_NUMBER_MESSAGE = ("This looks like a full card number. KoshAI never stores card numbers, expiry dates or CVVs — "
                       "send only the last four digits.")


class CardSafeModel(StrictModel):
    """Base for every card-related request body: rejects a full card number in ANY field, and never echoes it."""

    @model_validator(mode="before")
    @classmethod
    def _no_card_numbers(cls, data: Any) -> Any:
        if contains_card_number(data):
            # The message deliberately carries no part of the input: validation errors are logged and returned.
            raise ValueError(CARD_NUMBER_MESSAGE)
        return data


# ---------------------------------------------------------------------------------------
# Settings, entities, FX
# ---------------------------------------------------------------------------------------
SETTINGS_DEFAULTS: dict[str, Any] = {
    "match_qty_tolerance_bps": 0, "match_price_tolerance_bps": 0,
    "bank_change_cooling_hours_solo": 24, "bank_change_cooling_hours_team": 0,
    "near_duplicate_days": 7, "card_match_window_days": 5, "card_limit_alert_bps": 8000,
    "invoice_prefix": "INV", "credit_note_prefix": "CN", "debit_note_prefix": "DN",
}


async def get_settings(tx: Tx) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM commerce_settings WHERE org_id = app.current_org()")
    if row is None:
        return dict(SETTINGS_DEFAULTS)
    return {key: row[key] for key in SETTINGS_DEFAULTS}


async def is_solo(tx: Tx) -> bool:
    return int(await tx.fetch_val("SELECT app.controlling_member_count()") or 0) <= 1


async def resolve_entity(tx: Tx, p: Principal | None, entity_id: uuid.UUID | None) -> dict[str, Any]:
    """The legal entity a document belongs to (default entity when omitted), scope-checked for the caller."""
    if entity_id is None:
        row = await tx.fetch_one(
            "SELECT id, name, state_code, gstin FROM entities WHERE org_id = app.current_org() AND status = 'active' "
            "ORDER BY is_default DESC, created_at LIMIT 1")
    else:
        row = await tx.fetch_one(
            "SELECT id, name, state_code, gstin FROM entities WHERE org_id = app.current_org() AND id = %(i)s "
            "AND status = 'active'", {"i": entity_id})
    if row is None:
        raise NotFound("Legal entity not found.")
    if p is not None and not p.can_see_entity(row["id"]):
        raise Forbidden("That entity is outside your access.")
    return row


async def fiscal_year_start(tx: Tx, on: date) -> date:
    month = int(await tx.fetch_val("SELECT fy_start_month FROM organizations WHERE id = app.current_org()") or 4)
    return date(on.year - (1 if on.month < month else 0), month, 1)


def fiscal_label(fy_start: date) -> str:
    """'26-27' for a year starting April 2026; '2026' for a calendar fiscal year."""
    if fy_start.month == 1:
        return str(fy_start.year)
    return f"{fy_start.year % 100:02d}-{(fy_start.year + 1) % 100:02d}"


async def document_rate(tx: Tx, currency: str, on: date, supplied: int | None) -> int | None:
    """Rate (INR per unit × 10^8) to book a foreign-currency document at; ``None`` for INR.

    The caller's rate wins. Otherwise the most recent rate on file within seven days is used; if there
    is none we stop — guessing an exchange rate would silently misstate the books.
    """
    if currency == BASE_CURRENCY:
        if supplied is not None:
            raise Invalid("An exchange rate does not apply to an INR document.", code="fx_rate_not_applicable")
        return None
    if supplied is not None:
        return supplied
    row = await tx.fetch_one(
        "SELECT rate_e8 FROM fx_rates WHERE org_id = app.current_org() AND currency = %(c)s "
        "AND rate_date <= %(d)s AND rate_date >= %(d)s::date - 7 ORDER BY rate_date DESC LIMIT 1",
        {"c": currency, "d": on})
    if row is None:
        raise Invalid(f"No {currency}/INR rate is on file for {on.isoformat()}. Enter the rate for this document.",
                      code="fx_rate_missing", details={"currency": currency, "on": on.isoformat()})
    return int(row["rate_e8"])


def to_base(amount_minor: int, rate_e8: int | None) -> int:
    return amount_minor if rate_e8 is None else convert(amount_minor, rate_e8)


def relieve_base(settled_minor: int, outstanding_minor: int, base_outstanding_minor: int, rate_e8: int | None) -> int:
    """INR carrying amount released when ``settled_minor`` of a document is settled.

    The final settlement releases whatever carrying amount is left, so a document never ends with a
    stray paisa in the control account.
    """
    if settled_minor >= outstanding_minor:
        return base_outstanding_minor
    return min(base_outstanding_minor, to_base(settled_minor, rate_e8))


# ---------------------------------------------------------------------------------------
# Accounts, dimensions, notifications, security events
# ---------------------------------------------------------------------------------------
async def require_account(tx: Tx, ref: str | uuid.UUID, *, types: tuple[str, ...] | None = None,
                          what: str = "account") -> dict[str, Any]:
    """An active, postable account of this tenant by id, system_key or code (optionally restricted by type)."""
    text = str(ref)
    try:
        params: dict[str, Any] = {"i": uuid.UUID(text), "k": None}
    except ValueError:
        params = {"i": None, "k": text}
    row = await tx.fetch_one(
        "SELECT id, code, name, type, subtype, system_key, is_cash, is_postable, is_active FROM accounts "
        "WHERE org_id = app.current_org() AND (id = %(i)s OR system_key = %(k)s OR code = %(k)s) "
        "ORDER BY (system_key = %(k)s) DESC NULLS LAST LIMIT 1", params)
    if row is None:
        raise Invalid(f"Unknown {what}.", code="unknown_account", details={"account": text})
    if not row["is_postable"] or not row["is_active"]:
        raise Invalid(f"The {what} {row['code']} is not open for posting.", code="account_not_postable")
    if types is not None and row["type"] not in types:
        raise Invalid(f"The {what} must be one of: {', '.join(types)} (got {row['type']} account {row['code']}).",
                      code="wrong_account_type")
    return row


async def check_dimensions(tx: Tx, cost_centers: set[uuid.UUID], projects: set[uuid.UUID]) -> None:
    if cost_centers:
        found = await tx.fetch_all(
            "SELECT id FROM org_nodes WHERE org_id = app.current_org() AND id = ANY (%(i)s)", {"i": list(cost_centers)})
        if len(found) != len(cost_centers):
            raise Invalid("Unknown cost centre.", code="unknown_cost_center")
    if projects:
        found = await tx.fetch_all(
            "SELECT id FROM dimension_values WHERE org_id = app.current_org() AND kind = 'project' AND id = ANY (%(i)s)",
            {"i": list(projects)})
        if len(found) != len(projects):
            raise Invalid("Unknown project.", code="unknown_project")


async def notify(tx: Tx, *, permission: str, kind: str, title: str, body: str, link: str | None = None,
                 severity: str = "info", user_id: uuid.UUID | None = None) -> None:
    await tx.execute(
        "INSERT INTO notifications (org_id, user_id, audience_permission, kind, severity, title, body, link) "
        "VALUES (app.current_org(), %(u)s, %(p)s, %(k)s, %(s)s, %(t)s, %(b)s, %(l)s)",
        {"u": user_id, "p": None if user_id else permission, "k": kind, "s": severity, "t": title[:300],
         "b": body[:2000], "l": link})


async def security_event(tx: Tx, kind: str, severity: str, detail: dict[str, Any],
                         user_id: uuid.UUID | None = None) -> None:
    await tx.execute(
        "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
        "VALUES (app.current_org(), %(k)s, %(s)s, %(u)s, nullif(%(ip)s, '')::inet, %(d)s)",
        {"k": kind, "s": severity, "u": user_id, "ip": tx.ctx.request_ip or "", "d": J(detail)})


def paged(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Turn rows carrying a ``total`` window column into the standard list envelope."""
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


def clamp_page(limit: int, offset: int) -> dict[str, int]:
    return {"limit": max(1, min(limit, 200)), "offset": max(0, offset)}


def drop_secrets(row: dict[str, Any]) -> dict[str, Any]:
    """Remove ciphertext and blind-index columns before a row leaves the service layer."""
    return {k: v for k, v in row.items() if not (k.endswith("_enc") or k.endswith("_bidx"))}
