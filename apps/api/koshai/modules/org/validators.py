"""Format and checksum validation for Indian business identifiers (GSTIN, PAN, CIN / LLPIN).

These are structural checks only: they catch typos and transposed characters before a wrong
number reaches a return or an invoice. They do not prove that a registration exists.
"""

from __future__ import annotations

import re

from koshai.core.errors import Invalid

_GSTIN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_PAN = re.compile(r"^[A-Z]{3}[ABCFGHJLPT][A-Z][0-9]{4}[A-Z]$")
_CIN = re.compile(r"^[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$")
_LLPIN = re.compile(r"^[A-Z]{3}-[0-9]{4}$")
_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# GST state code (first two digits of a GSTIN) -> ISO 3166-2:IN subdivision. Where the ISO code
# changed over the years, the current one comes first and the older spellings are still accepted.
GST_STATE_CODES: dict[str, tuple[str, ...]] = {
    "01": ("JK",), "02": ("HP",), "03": ("PB",), "04": ("CH",), "05": ("UK", "UT"), "06": ("HR",),
    "07": ("DL",), "08": ("RJ",), "09": ("UP",), "10": ("BR",), "11": ("SK",), "12": ("AR",),
    "13": ("NL",), "14": ("MN",), "15": ("MZ",), "16": ("TR",), "17": ("ML",), "18": ("AS",),
    "19": ("WB",), "20": ("JH",), "21": ("OD", "OR"), "22": ("CG", "CT"), "23": ("MP",), "24": ("GJ",),
    "25": ("DH", "DD"), "26": ("DH", "DN"), "27": ("MH",), "28": ("AP",), "29": ("KA",), "30": ("GA",),
    "31": ("LD",), "32": ("KL",), "33": ("TN",), "34": ("PY",), "35": ("AN",), "36": ("TS", "TG"),
    "37": ("AP",), "38": ("LA",),
    "97": (), "99": (),  # other territory / centre jurisdiction: no single state
}

# Fourth character of a PAN = status of the holder. Only the unambiguous legal forms are enforced;
# trusts (T, A or C) and "other" may legitimately hold several.
_PAN_HOLDER_BY_ENTITY_TYPE: dict[str, tuple[str, str]] = {
    "pvt_ltd": ("C", "a company"),
    "public_ltd": ("C", "a company"),
    "opc": ("C", "a company"),
    "sole_prop": ("P", "an individual (the proprietor)"),
    "huf": ("H", "a Hindu Undivided Family"),
    "partnership": ("F", "a firm"),
    "llp": ("F", "a firm / LLP"),
}


def normalize_identifier(value: str) -> str:
    return re.sub(r"\s+", "", value).upper()


def gstin_check_character(first_fourteen: str) -> str:
    """Mod-36 check character defined by GSTN for the 15th position."""
    total = 0
    for index, char in enumerate(first_fourteen):
        product = _BASE36.index(char) * (2 if index % 2 else 1)
        total += product // 36 + product % 36
    return _BASE36[(36 - total % 36) % 36]


def validate_gstin(value: str) -> str:
    """Return the normalised GSTIN or raise ``Invalid`` (format, state code, checksum)."""
    gstin = normalize_identifier(value)
    if not _GSTIN.fullmatch(gstin):
        raise Invalid("That GSTIN is not in the right format (15 characters, e.g. 29ABCDE1234F1Z5).",
                      code="invalid_gstin", details={"field": "gstin"})
    if gstin[:2] not in GST_STATE_CODES:
        raise Invalid("That GSTIN starts with an unknown state code.", code="invalid_gstin",
                      details={"field": "gstin"})
    if gstin_check_character(gstin[:14]) != gstin[14]:
        raise Invalid("That GSTIN fails its checksum. Check for a mistyped or swapped character.",
                      code="invalid_gstin", details={"field": "gstin"})
    return gstin


def gstin_state(gstin: str) -> str | None:
    """ISO state code encoded in a (valid) GSTIN, or None for territory-less registrations."""
    states = GST_STATE_CODES.get(gstin[:2], ())
    return states[0] if states else None


def gstin_matches_state(gstin: str, state_code: str) -> bool:
    states = GST_STATE_CODES.get(gstin[:2], ())
    return not states or state_code.upper() in states


def validate_pan(value: str, *, entity_type: str | None = None) -> str:
    """Return the normalised PAN or raise ``Invalid``. The PAN itself is never echoed in errors."""
    pan = normalize_identifier(value)
    if not _PAN.fullmatch(pan):
        raise Invalid("That PAN is not in the right format (10 characters, e.g. five letters, four digits, "
                      "one letter).", code="invalid_pan", details={"field": "pan"})
    expected = _PAN_HOLDER_BY_ENTITY_TYPE.get(entity_type or "")
    if expected and pan[3] != expected[0]:
        raise Invalid(f"That PAN does not belong to {expected[1]}: its fourth character should be "
                      f"'{expected[0]}' for this type of entity.", code="pan_entity_type_mismatch",
                      details={"field": "pan"})
    return pan


def assert_gstin_embeds_pan(gstin: str, pan: str) -> None:
    """Characters 3-12 of a GSTIN are the registrant's PAN."""
    if gstin[2:12] != pan:
        raise Invalid("The GSTIN and PAN do not belong together: a GSTIN contains the PAN of the registrant.",
                      code="gstin_pan_mismatch", details={"field": "gstin"})


def validate_cin(value: str) -> str:
    """Company CIN (21 characters) or LLP identification number (AAA-1234)."""
    cin = normalize_identifier(value)
    if not (_CIN.fullmatch(cin) or _LLPIN.fullmatch(cin)):
        raise Invalid("That is not a valid CIN (21 characters) or LLPIN (e.g. AAB-1234).", code="invalid_cin",
                      details={"field": "cin"})
    return cin
