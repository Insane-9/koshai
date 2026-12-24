"""Vendors and customers, and the controls around how a vendor gets paid.

Bank-detail change control (BEC defence)
    request  ->  vendor frozen at once (hold) + security event + notification
             ->  approval engine, subject ``vendor_bank_change``
                   * approver must hold a fresh authenticator check (step-up)
                   * maker ≠ checker whenever more than one controlling member exists,
                     whatever an approval policy says
                   * solo workspace: the founder re-confirms with step-up
             ->  cooling-off (configurable) -> applied -> hold released

Until a change is applied the vendor's previous details stay in force and no payment to the
vendor can be created or posted. Account numbers, IFSC and UPI ids exist only as ciphertext
(tenant key, AES-256-GCM) with a masked display string and a keyed blind index.

Public functions for other modules: :func:`known_vendor_domains`, :func:`find_vendor`,
:func:`freeze_vendor`, :func:`assert_vendor_payable`.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import EmailStr, Field, model_validator

from koshai.core import statutory
from koshai.core.container import Container, get_container
from koshai.core.crypto import FieldCipher, mask
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound, StepUpRequired
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission
from koshai.modules.commerce import common
from koshai.modules.commerce.common import Name, Note, RuleKey, StateCode, StrictModel

F_PAN = "parties.pan"
F_ACCOUNT = "vendors.bank_account"
F_IFSC = "vendors.ifsc"
F_UPI = "vendors.upi"

OPEN_CHANGE_STATES = ("awaiting_confirmation", "pending_approval", "cooling_off")
# Mailbox providers anyone can register at: never treated as "the vendor's domain".
PUBLIC_MAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "yahoo.com", "yahoo.in", "yahoo.co.in", "outlook.com", "hotmail.com", "live.com",
    "icloud.com", "me.com", "proton.me", "protonmail.com", "rediffmail.com", "zoho.com", "zohomail.in", "aol.com",
    "msn.com", "ymail.com",
})


# ---------------------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------------------
class PartyIn(StrictModel):
    name: Name
    legal_name: Name | None = None
    gstin: str | None = Field(default=None, max_length=20)
    pan: str | None = Field(default=None, max_length=12)
    registration: Literal["registered", "unregistered", "composition", "overseas"] | None = None
    state_code: StateCode | None = None
    country: str = Field(default="IN", pattern=r"^[A-Z]{2}$")
    email: EmailStr | None = None
    email_domains: list[str] = Field(default_factory=list, max_length=10)
    phone: str | None = Field(default=None, max_length=32)
    address: str | None = Field(default=None, max_length=1000)
    payment_terms_days: int = Field(default=30, ge=0, le=365)
    default_account: str | None = Field(default=None, max_length=64, description="Account id, system_key or code")
    default_tds_key: RuleKey | None = None
    tds_payee_type: Literal["individual_huf", "other"] | None = None
    default_rcm_category: RuleKey | None = None
    is_msme: bool = False
    msme_udyam: str | None = Field(default=None, max_length=32)
    currency: common.Currency = "INR"
    notes: Note | None = None


class PartyPatch(StrictModel):
    name: Name | None = None
    legal_name: Name | None = None
    gstin: str | None = Field(default=None, max_length=20)
    pan: str | None = Field(default=None, max_length=12)
    registration: Literal["registered", "unregistered", "composition", "overseas"] | None = None
    state_code: StateCode | None = None
    country: str | None = Field(default=None, pattern=r"^[A-Z]{2}$")
    email: EmailStr | None = None
    email_domains: list[str] | None = Field(default=None, max_length=10)
    phone: str | None = Field(default=None, max_length=32)
    address: str | None = Field(default=None, max_length=1000)
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    default_account: str | None = Field(default=None, max_length=64)
    default_tds_key: RuleKey | None = None
    tds_payee_type: Literal["individual_huf", "other"] | None = None
    default_rcm_category: RuleKey | None = None
    is_msme: bool | None = None
    msme_udyam: str | None = Field(default=None, max_length=32)
    currency: common.Currency | None = None
    notes: Note | None = None
    clear: list[Literal["gstin", "email", "default_account", "default_tds_key", "default_rcm_category", "notes",
                        "phone", "address", "legal_name", "msme_udyam"]] = Field(default_factory=list)


class BankChangeIn(StrictModel):
    account_number: str | None = Field(default=None, min_length=6, max_length=40)
    ifsc: str | None = Field(default=None, min_length=11, max_length=11)
    upi_id: str | None = Field(default=None, min_length=5, max_length=320)
    holder_name: Name | None = None
    reason: str | None = Field(default=None, max_length=1000)

    @model_validator(mode="after")
    def _shape(self) -> BankChangeIn:
        if (self.account_number is None) != (self.ifsc is None):
            raise ValueError("a bank account needs both the account number and the IFSC")
        if self.account_number is None and self.upi_id is None:
            raise ValueError("provide a bank account (number + IFSC) or a UPI id")
        return self


# ---------------------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------------------
_PUBLIC_COLUMNS = (
    "p.id, p.kind, p.name, p.legal_name, p.gstin, p.pan_masked, p.registration, p.state_code, p.country, p.email, "
    "p.email_domains, p.phone, p.address, p.payment_terms_days, p.default_account_id, p.default_tds_key, "
    "p.tds_payee_type, p.default_rcm_category, p.is_msme, p.msme_udyam, p.currency, p.verification_status, "
    "p.verified_by, p.verified_at, p.source, p.status, p.notes, p.created_by, p.created_at, p.updated_at, "
    "(p.pan_enc IS NOT NULL) AS has_pan, "
    "EXISTS (SELECT 1 FROM vendor_holds h WHERE h.org_id = p.org_id AND h.party_id = p.id AND h.released_at IS NULL) AS frozen"
)


def _decorate(row: dict[str, Any]) -> dict[str, Any]:
    row["payable"] = (row["kind"] == "vendor" and row["status"] == "active" and not row["frozen"]
                      and row["verification_status"] == "verified")
    return row


async def load_party(tx: Tx, party_id: uuid.UUID, *, kind: str | None = None, lock: bool = False) -> dict[str, Any]:
    """One party of this tenant (no ciphertext). ``lock`` serialises document numbering / TDS aggregation per party."""
    if lock:
        await tx.fetch_one("SELECT id FROM parties WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                           {"i": party_id})
    row = await tx.fetch_one(
        f"SELECT {_PUBLIC_COLUMNS} FROM parties p WHERE p.org_id = app.current_org() AND p.id = %(i)s "  # noqa: S608
        "AND (%(k)s::text IS NULL OR p.kind = %(k)s)", {"i": party_id, "k": kind})
    if row is None:
        raise NotFound(f"{(kind or 'party').capitalize()} not found.")
    return _decorate(row)


async def _bank_view(tx: Tx, party_id: uuid.UUID) -> dict[str, Any]:
    active = await tx.fetch_one(
        "SELECT id, account_masked, ifsc_masked, upi_masked, holder_name, effective_from, change_id "
        "FROM party_bank_accounts WHERE org_id = app.current_org() AND party_id = %(p)s AND status = 'active'",
        {"p": party_id})
    change = await tx.fetch_one(
        f"SELECT {_CHANGE_COLUMNS} FROM vendor_bank_changes c WHERE c.org_id = app.current_org() "  # noqa: S608
        "AND c.party_id = %(p)s AND c.status = ANY (%(s)s)", {"p": party_id, "s": list(OPEN_CHANGE_STATES)})
    holds = await tx.fetch_all(
        "SELECT id, kind, reason, bank_change_id, created_by, created_at FROM vendor_holds "
        "WHERE org_id = app.current_org() AND party_id = %(p)s AND released_at IS NULL ORDER BY created_at",
        {"p": party_id})
    return {"bank": active, "open_bank_change": change, "holds": holds}


async def get_party(tx: Tx, party_id: uuid.UUID, *, kind: str | None = None) -> dict[str, Any]:
    await apply_due_bank_changes(tx, party_id=party_id)
    party = await load_party(tx, party_id, kind=kind)
    if party["kind"] == "vendor":
        party.update(await _bank_view(tx, party_id))
    return party


async def list_parties(tx: Tx, *, kind: str, q: str | None, status: str | None, frozen: bool | None,
                       unverified: bool | None, limit: int, offset: int) -> dict[str, Any]:
    needle = common.norm_name(q) if q else None
    rows = await tx.fetch_all(
        f"SELECT {_PUBLIC_COLUMNS}, count(*) OVER () AS total FROM parties p "  # noqa: S608
        "WHERE p.org_id = app.current_org() AND p.kind = %(k)s "
        "AND (%(st)s::text IS NULL OR p.status = %(st)s) "
        "AND (%(q)s::text IS NULL OR p.name_norm LIKE '%%' || %(q)s || '%%' OR p.gstin = upper(%(raw)s)) "
        "AND (%(fr)s::boolean IS NULL OR %(fr)s = EXISTS (SELECT 1 FROM vendor_holds h WHERE h.org_id = p.org_id "
        "     AND h.party_id = p.id AND h.released_at IS NULL)) "
        "AND (%(uv)s::boolean IS NULL OR %(uv)s = (p.verification_status = 'unverified')) "
        "ORDER BY p.name_norm, p.created_at LIMIT %(limit)s OFFSET %(offset)s",
        {"k": kind, "st": status, "q": needle.replace("%", "").replace("_", " ") if needle else None,
         "raw": (q or "").strip(), "fr": frozen, "uv": unverified, **common.clamp_page(limit, offset)})
    out = common.paged(rows)
    out["items"] = [_decorate(r) for r in out["items"]]
    return out


# ---------------------------------------------------------------------------------------
# Create / update
# ---------------------------------------------------------------------------------------
async def _tax_identity(gstin_raw: str | None, pan_raw: str | None, state_raw: str | None, country: str,
                        registration: str | None) -> dict[str, Any]:
    """Validate GSTIN / PAN / state together and work out the registration type."""
    gstin = common.validate_gstin(gstin_raw) if gstin_raw else None
    pan = common.validate_pan(pan_raw) if pan_raw else None
    state = common.normalize_state(state_raw) if state_raw else None
    if country != "IN":
        if gstin:
            raise Invalid("An overseas party cannot carry an Indian GSTIN.", code="invalid_gstin")
        if registration not in (None, "overseas"):
            raise Invalid("A party outside India is registered as 'overseas'.", code="invalid_registration")
        return {"gstin": None, "pan": pan, "state": None, "registration": "overseas"}
    if registration == "overseas":
        raise Invalid("An 'overseas' party needs a country other than IN.", code="invalid_registration")
    if gstin:
        from_gstin = common.gstin_state(gstin)
        if state and from_gstin and state != from_gstin:
            raise Invalid(f"The GSTIN belongs to state {from_gstin}, not {state}.", code="gstin_state_mismatch")
        state = state or from_gstin
        if pan and pan != common.gstin_pan(gstin):
            raise Invalid("The PAN does not match the PAN embedded in the GSTIN.", code="gstin_pan_mismatch")
        pan = pan or common.gstin_pan(gstin)
        if registration == "unregistered":
            raise Invalid("A party with a GSTIN is not unregistered.", code="invalid_registration")
        registration = registration or "registered"
    else:
        if registration in ("registered", "composition"):
            raise Invalid("A GST-registered party needs its GSTIN.", code="gstin_required")
        registration = "unregistered"
    return {"gstin": gstin, "pan": pan, "state": state, "registration": registration}


def _domains(email: str | None, extra: list[str]) -> list[str]:
    out: list[str] = []
    derived = common.email_domain(email)
    for domain in ([derived] if derived else []) + [common.norm_domain(d) for d in extra]:
        if domain and domain not in out:
            out.append(domain)
    return out


async def _default_account(tx: Tx, kind: str, ref: str | None) -> uuid.UUID | None:
    if ref is None:
        return None
    types = ("expense", "asset") if kind == "vendor" else ("income",)
    return (await common.require_account(tx, ref, types=types, what="default account"))["id"]


async def _check_rule_keys(tx: Tx, tds_key: str | None, rcm_category: str | None, state: str | None) -> None:
    today = common.today()
    if tds_key:
        await statutory.get(tx, "tds.section", on=today, key=tds_key, state=state)
    if rcm_category:
        await statutory.get(tx, "gst.reverse_charge", on=today, key=rcm_category, state=state)


async def create_party(tx: Tx, c: Container, p: Principal | None, kind: str, body: PartyIn, *,
                       source: str = "manual", verified: bool = True) -> dict[str, Any]:
    ident = await _tax_identity(body.gstin, body.pan, body.state_code, body.country, body.registration)
    if kind == "customer" and (body.default_tds_key or body.default_rcm_category):
        raise Invalid("TDS section and reverse-charge category apply to vendors only.")
    await _check_rule_keys(tx, body.default_tds_key, body.default_rcm_category, ident["state"])
    account_id = await _default_account(tx, kind, body.default_account)
    if ident["gstin"]:
        clash = await tx.fetch_one(
            "SELECT id, name FROM parties WHERE org_id = app.current_org() AND kind = %(k)s AND gstin = %(g)s "
            "AND status = 'active'", {"k": kind, "g": ident["gstin"]})
        if clash:
            raise Conflict(f"{clash['name']} already carries this GSTIN.", code="duplicate_gstin",
                           details={"party_id": str(clash["id"])})
    pan_enc = pan_masked = pan_bidx = None
    payee = body.tds_payee_type
    if ident["pan"]:
        cipher = await c.keyring.cipher(tx)
        pan_enc = cipher.encrypt(F_PAN, ident["pan"])
        pan_masked = mask(ident["pan"])
        pan_bidx = cipher.blind_index(F_PAN, ident["pan"])
        payee = payee or common.pan_payee_type(ident["pan"])
    user_id = p.user_id if p else None
    row = await tx.fetch_one(
        "INSERT INTO parties (org_id, kind, name, name_norm, legal_name, gstin, pan_enc, pan_masked, pan_bidx, "
        " registration, state_code, country, email, email_domains, phone, address, payment_terms_days, "
        " default_account_id, default_tds_key, tds_payee_type, default_rcm_category, is_msme, msme_udyam, currency, "
        " verification_status, verified_by, verified_at, source, notes, created_by) "
        "VALUES (app.current_org(), %(kind)s, %(name)s, %(norm)s, %(legal)s, %(gstin)s, %(pan_enc)s, %(pan_masked)s, "
        " %(pan_bidx)s, %(reg)s, %(state)s, %(country)s, %(email)s, %(domains)s, %(phone)s, %(address)s, %(terms)s, "
        " %(account)s, %(tds)s, %(payee)s, %(rcm)s, %(msme)s, %(udyam)s, %(currency)s, %(vs)s, %(vby)s, "
        " CASE WHEN %(vs)s = 'verified' THEN now() END, %(source)s, %(notes)s, %(by)s) RETURNING id",
        {"kind": kind, "name": body.name, "norm": common.norm_name(body.name), "legal": body.legal_name,
         "gstin": ident["gstin"], "pan_enc": pan_enc, "pan_masked": pan_masked, "pan_bidx": pan_bidx,
         "reg": ident["registration"], "state": ident["state"], "country": body.country,
         "email": str(body.email).lower() if body.email else None,
         "domains": _domains(str(body.email) if body.email else None, body.email_domains),
         "phone": body.phone, "address": body.address, "terms": body.payment_terms_days, "account": account_id,
         "tds": body.default_tds_key, "payee": payee or "other", "rcm": body.default_rcm_category,
         "msme": body.is_msme, "udyam": body.msme_udyam, "currency": body.currency,
         "vs": "verified" if verified else "unverified", "vby": user_id if verified else None,
         "source": source, "notes": body.notes, "by": user_id})
    assert row is not None
    await tx.audit(f"commerce.{kind}_created", kind, row["id"],
                   {"name": body.name, "gstin": ident["gstin"], "has_pan": pan_enc is not None, "source": source,
                    "registration": ident["registration"], "verified": verified})
    await tx.emit(f"{kind}.created", {f"{kind}_id": str(row["id"])})
    return await get_party(tx, row["id"])


async def update_party(tx: Tx, c: Container, p: Principal, party_id: uuid.UUID, kind: str,
                       body: PartyPatch) -> dict[str, Any]:
    current = await tx.fetch_one(
        "SELECT * FROM parties WHERE org_id = app.current_org() AND id = %(i)s AND kind = %(k)s FOR UPDATE",
        {"i": party_id, "k": kind})
    if current is None:
        raise NotFound(f"{kind.capitalize()} not found.")
    sent = body.model_fields_set - {"clear"}
    clear = set(body.clear)
    changes: dict[str, Any] = {}
    cipher: FieldCipher | None = None

    identity_touched = bool(sent & {"gstin", "pan", "state_code", "country", "registration"}) or "gstin" in clear
    if identity_touched:
        cipher = await c.keyring.cipher(tx)
        gstin = None if "gstin" in clear else (body.gstin if "gstin" in sent else current["gstin"])
        pan = body.pan if "pan" in sent else cipher.decrypt(F_PAN, current["pan_enc"])
        if "gstin" in sent and "pan" not in sent:
            pan = None  # re-derive from the new GSTIN rather than keep a PAN that no longer matches
        registration = body.registration if "registration" in sent else (
            None if ("gstin" in sent or "gstin" in clear) else current["registration"])
        ident = await _tax_identity(gstin, pan, body.state_code if "state_code" in sent else
                                    (None if "gstin" in sent else current["state_code"]),
                                    body.country or current["country"], registration)
        if ident["gstin"] and ident["gstin"] != current["gstin"]:
            clash = await tx.fetch_one(
                "SELECT id, name FROM parties WHERE org_id = app.current_org() AND kind = %(k)s AND gstin = %(g)s "
                "AND status = 'active' AND id <> %(i)s", {"k": kind, "g": ident["gstin"], "i": party_id})
            if clash:
                raise Conflict(f"{clash['name']} already carries this GSTIN.", code="duplicate_gstin",
                               details={"party_id": str(clash["id"])})
        changes.update(gstin=ident["gstin"], registration=ident["registration"], state_code=ident["state"],
                       country=body.country or current["country"])
        if ident["pan"]:
            changes.update(pan_enc=cipher.encrypt(F_PAN, ident["pan"]), pan_masked=mask(ident["pan"]),
                           pan_bidx=cipher.blind_index(F_PAN, ident["pan"]))
            if "tds_payee_type" not in sent:
                changes["tds_payee_type"] = common.pan_payee_type(ident["pan"])

    for name in ("name", "legal_name", "phone", "address", "payment_terms_days", "is_msme", "msme_udyam", "currency",
                 "notes", "tds_payee_type"):
        if name in sent and getattr(body, name) is not None:
            changes[name] = getattr(body, name)
    if "name" in changes:
        changes["name_norm"] = common.norm_name(changes["name"])
    if "email" in sent or "email_domains" in sent or "email" in clear:
        email = None if "email" in clear else (str(body.email).lower() if body.email else current["email"])
        extra = body.email_domains if body.email_domains is not None else [
            d for d in current["email_domains"] if d != common.email_domain(current["email"])]
        changes.update(email=email, email_domains=_domains(email, extra))
    state = changes.get("state_code", current["state_code"])
    if kind == "customer" and (body.default_tds_key or body.default_rcm_category):
        raise Invalid("TDS section and reverse-charge category apply to vendors only.")
    await _check_rule_keys(tx, body.default_tds_key, body.default_rcm_category, state)
    if body.default_tds_key:
        changes["default_tds_key"] = body.default_tds_key
    if body.default_rcm_category:
        changes["default_rcm_category"] = body.default_rcm_category
    if body.default_account:
        changes["default_account_id"] = await _default_account(tx, kind, body.default_account)
    for name in clear - {"gstin", "email"}:
        changes["default_account_id" if name == "default_account" else name] = None
    if not changes:
        return await get_party(tx, party_id)

    columns = sorted(changes)
    assignments = ", ".join(f"{col} = %({col})s" for col in columns)  # column names are code constants
    await tx.execute(
        f"UPDATE parties SET {assignments} WHERE org_id = app.current_org() AND id = %(_id)s",  # noqa: S608
        {**changes, "_id": party_id})
    hidden = {"pan_enc", "pan_bidx", "pan_masked", "name_norm"}
    await tx.audit(f"commerce.{kind}_updated", kind, party_id, {
        "changed": [col for col in columns if col not in hidden] + (["pan"] if "pan_enc" in changes else []),
        "before": {col: _plain(current[col]) for col in columns if col not in hidden},
        "after": {col: _plain(changes[col]) for col in columns if col not in hidden}})
    return await get_party(tx, party_id)


def _plain(value: Any) -> Any:
    return value if isinstance(value, str | int | bool | list) or value is None else str(value)


async def set_status(tx: Tx, p: Principal, party_id: uuid.UUID, kind: str, status: str) -> dict[str, Any]:
    party = await load_party(tx, party_id, kind=kind, lock=True)
    if status == "archived":
        table, column = ("bills", "vendor_id") if kind == "vendor" else ("invoices", "customer_id")
        open_docs = await tx.fetch_val(
            f"SELECT count(*) FROM {table} WHERE org_id = app.current_org() AND {column} = %(i)s "  # noqa: S608
            "AND status IN ('draft', 'submitted', 'posted') AND settled_minor < total_minor", {"i": party_id})
        if open_docs:
            raise Conflict(f"{party['name']} still has {open_docs} open document(s).", code="party_has_open_documents")
    await tx.execute("UPDATE parties SET status = %(s)s WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": status, "i": party_id})
    await tx.audit(f"commerce.{kind}_{status}", kind, party_id, {"name": party["name"]})
    return await get_party(tx, party_id)


async def verify_party(tx: Tx, p: Principal, party_id: uuid.UUID, kind: str) -> dict[str, Any]:
    """Mark a party as reviewed. With a team, whoever created the record cannot be the one to vouch for it."""
    party = await load_party(tx, party_id, kind=kind, lock=True)
    if party["verification_status"] == "verified":
        return await get_party(tx, party_id)
    if party["created_by"] == p.user_id and not await common.is_solo(tx):
        raise Forbidden("Segregation of duties: someone other than the person who added this record must verify it.",
                        code="sod_violation")
    await tx.execute(
        "UPDATE parties SET verification_status = 'verified', verified_by = %(u)s, verified_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"u": p.user_id, "i": party_id})
    await tx.audit(f"commerce.{kind}_verified", kind, party_id, {"name": party["name"], "source": party["source"]})
    await tx.emit(f"{kind}.verified", {f"{kind}_id": str(party_id)})
    return await get_party(tx, party_id)


# ---------------------------------------------------------------------------------------
# Lookups for other modules (mail, capture, connectors)
# ---------------------------------------------------------------------------------------
async def known_vendor_domains(tx: Tx) -> dict[str, list[uuid.UUID]]:
    """Email domains the workspace's active vendors are known to write from -> vendor ids.

    Public mailbox providers are excluded: 'gmail.com' identifies nobody.
    """
    rows = await tx.fetch_all(
        "SELECT p.id, d AS domain FROM parties p CROSS JOIN LATERAL unnest(p.email_domains) AS d "
        "WHERE p.org_id = app.current_org() AND p.kind = 'vendor' AND p.status = 'active' ORDER BY p.created_at")
    out: dict[str, list[uuid.UUID]] = {}
    for row in rows:
        if row["domain"] not in PUBLIC_MAIL_DOMAINS:
            out.setdefault(row["domain"], []).append(row["id"])
    return out


async def find_vendor(tx: Tx, *, gstin: str | None = None, email: str | None = None, domain: str | None = None,
                      name: str | None = None) -> dict[str, Any] | None:
    """Best single match for a vendor: GSTIN, then exact email, then a domain or name owned by exactly one vendor."""
    base = (f"SELECT {_PUBLIC_COLUMNS} FROM parties p WHERE p.org_id = app.current_org() AND p.kind = 'vendor' "  # noqa: S608
            "AND p.status = 'active' AND ")
    if gstin:
        cleaned = re.sub(r"\s", "", gstin).upper()
        row = await tx.fetch_one(base + "p.gstin = %(g)s", {"g": cleaned})
        if row:
            return _decorate(row)
    if email:
        rows = await tx.fetch_all(base + "p.email = %(e)s LIMIT 2", {"e": email.strip().lower()})
        if len(rows) == 1:
            return _decorate(rows[0])
    lookup = (domain or common.email_domain(email) or "").strip().lower().lstrip("@")
    if lookup and lookup not in PUBLIC_MAIL_DOMAINS:
        rows = await tx.fetch_all(base + "%(d)s = ANY (p.email_domains) LIMIT 2", {"d": lookup})
        if len(rows) == 1:
            return _decorate(rows[0])
    if name:
        rows = await tx.fetch_all(base + "p.name_norm = %(n)s LIMIT 2", {"n": common.norm_name(name)})
        if len(rows) == 1:
            return _decorate(rows[0])
    return None


# ---------------------------------------------------------------------------------------
# Holds ("freezes")
# ---------------------------------------------------------------------------------------
_DIGIT_RUN = re.compile(r"[0-9]{9,}")
_VPA = re.compile(r"[A-Za-z0-9._-]{2,}@[A-Za-z]{2,}(?![A-Za-z0-9.-]*\.[A-Za-z])")


def sanitize_evidence(value: Any, *, depth: int = 0) -> Any:
    """Bound and scrub evidence that originated outside (emails, imports) before it is stored.

    Long digit runs are masked so a bank account number quoted in a suspicious email never lands in
    the database in the clear; strings and collections are truncated.
    """
    if depth > 4:
        return None
    if isinstance(value, str):
        text = _DIGIT_RUN.sub(lambda m: "•" * (len(m.group(0)) - 4) + m.group(0)[-4:], value[:500])
        return _VPA.sub(lambda m: common.mask_upi(m.group(0).lower()) or "", text)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value if abs(value) < 10**8 else sanitize_evidence(str(value), depth=depth)
    if isinstance(value, float):
        return str(value)
    if isinstance(value, dict):
        return {str(k)[:60]: sanitize_evidence(v, depth=depth + 1) for k, v in list(value.items())[:30]}
    if isinstance(value, list | tuple):
        return [sanitize_evidence(v, depth=depth + 1) for v in list(value)[:30]]
    return str(value)[:200]


async def freeze_vendor(tx: Tx, vendor_id: uuid.UUID, reason: str, evidence: dict[str, Any] | None = None, *,
                        kind: str = "manual", created_by: uuid.UUID | None = None,
                        bank_change_id: uuid.UUID | None = None, source_event_id: int | None = None,
                        severity: str = "high") -> dict[str, Any]:
    """Stop all payments to a vendor until a human releases the hold. Idempotent per ``source_event_id``.

    Raises a security event, notifies people who manage vendor bank details and emits ``vendor.frozen``.
    """
    vendor = await load_party(tx, vendor_id, kind="vendor", lock=True)
    if source_event_id is not None:
        existing = await tx.fetch_one(
            "SELECT * FROM vendor_holds WHERE org_id = app.current_org() AND source_event_id = %(e)s",
            {"e": source_event_id})
        if existing:
            return existing
    clean = sanitize_evidence(evidence or {})
    hold = await tx.fetch_one(
        "INSERT INTO vendor_holds (org_id, party_id, kind, reason, evidence, bank_change_id, source_event_id, created_by) "
        "VALUES (app.current_org(), %(p)s, %(k)s, %(r)s, %(e)s, %(c)s, %(s)s, %(u)s) RETURNING *",
        {"p": vendor_id, "k": kind, "r": reason[:1000], "e": J(clean), "c": bank_change_id, "s": source_event_id,
         "u": created_by})
    assert hold is not None
    if kind != "bank_change":  # a bank-change request raises its own, richer security event
        await common.security_event(tx, "vendor_frozen", severity,
                                    {"vendor_id": str(vendor_id), "hold_id": str(hold["id"]), "kind": kind,
                                     "reason": reason[:300]}, created_by)
    await common.notify(tx, permission="commerce.vendors.bank", kind="commerce.vendor_frozen", severity="critical",
                        title=f"Payments to {vendor['name']} are frozen", body=reason[:500],
                        link=f"/commerce/vendors/{vendor_id}")
    await tx.audit("commerce.vendor_frozen", "vendor", vendor_id,
                   {"hold_id": str(hold["id"]), "kind": kind, "reason": reason[:300]})
    await tx.emit("vendor.frozen", {"vendor_id": str(vendor_id), "hold_id": str(hold["id"]), "kind": kind})
    return hold


async def release_hold(tx: Tx, p: Principal, vendor_id: uuid.UUID, hold_id: uuid.UUID, reason: str) -> dict[str, Any]:
    """Lift a manual or detection hold after review. Holds owned by an open bank-detail change cannot be lifted
    here — approve, reject or cancel the change instead."""
    await load_party(tx, vendor_id, kind="vendor", lock=True)
    hold = await tx.fetch_one(
        "SELECT * FROM vendor_holds WHERE org_id = app.current_org() AND id = %(i)s AND party_id = %(p)s FOR UPDATE",
        {"i": hold_id, "p": vendor_id})
    if hold is None:
        raise NotFound("Hold not found.")
    if hold["released_at"] is not None:
        raise Conflict("This hold has already been released.", code="hold_already_released")
    if hold["kind"] == "bank_change":
        raise Conflict("This freeze belongs to a pending bank-detail change. Approve, reject or cancel that change.",
                       code="hold_owned_by_bank_change")
    await _release(tx, hold["id"], p.user_id, reason)
    await tx.audit("commerce.vendor_hold_released", "vendor", vendor_id,
                   {"hold_id": str(hold_id), "kind": hold["kind"], "reason": reason[:300]})
    await _announce_if_unfrozen(tx, vendor_id)
    return await get_party(tx, vendor_id)


async def _release(tx: Tx, hold_id: uuid.UUID, user_id: uuid.UUID | None, reason: str) -> None:
    await tx.execute(
        "UPDATE vendor_holds SET released_at = now(), released_by = %(u)s, release_reason = %(r)s "
        "WHERE org_id = app.current_org() AND id = %(i)s AND released_at IS NULL",
        {"u": user_id, "r": reason[:1000], "i": hold_id})


async def _announce_if_unfrozen(tx: Tx, vendor_id: uuid.UUID) -> None:
    still = await tx.fetch_val(
        "SELECT 1 FROM vendor_holds WHERE org_id = app.current_org() AND party_id = %(p)s AND released_at IS NULL LIMIT 1",
        {"p": vendor_id})
    if not still:
        await tx.emit("vendor.unfrozen", {"vendor_id": str(vendor_id)})


async def assert_vendor_payable(tx: Tx, vendor_id: uuid.UUID) -> dict[str, Any]:
    """Gate for every payment: the vendor must be active, reviewed and free of holds. Called both when a
    payment is created and again inside the approval handler, immediately before money leaves."""
    await apply_due_bank_changes(tx, party_id=vendor_id)
    vendor = await load_party(tx, vendor_id, kind="vendor")
    if vendor["status"] != "active":
        raise Conflict(f"{vendor['name']} is archived.", code="vendor_archived")
    if vendor["frozen"]:
        holds = await tx.fetch_all(
            "SELECT id, kind, reason FROM vendor_holds WHERE org_id = app.current_org() AND party_id = %(p)s "
            "AND released_at IS NULL ORDER BY created_at", {"p": vendor_id})
        raise Conflict(f"Payments to {vendor['name']} are frozen: {holds[0]['reason']}", code="vendor_frozen",
                       details={"vendor_id": str(vendor_id),
                                "holds": [{"id": str(h["id"]), "kind": h["kind"]} for h in holds]})
    if vendor["verification_status"] != "verified":
        raise Conflict(f"{vendor['name']} has not been reviewed yet. Verify the vendor before paying.",
                       code="vendor_unverified", details={"vendor_id": str(vendor_id)})
    return vendor


# ---------------------------------------------------------------------------------------
# Bank-detail change control
# ---------------------------------------------------------------------------------------
_CHANGE_COLUMNS = (
    "c.id, c.party_id, c.source, c.status, c.old_account_masked, c.old_ifsc_masked, c.old_upi_masked, "
    "c.new_account_masked, c.new_ifsc_masked, c.new_upi_masked, c.new_holder_name, c.shared_with_party_ids, "
    "c.reason, c.evidence, c.requested_by, c.confirmed_by, c.approval_request_id, c.approved_by, c.approved_at, "
    "c.effective_at, c.applied_at, c.closed_reason, c.created_at, c.updated_at"
)


def _snapshot(change: dict[str, Any]) -> dict[str, Any]:
    """What an approver signs: the vendor, the masked before/after and a keyed digest of the new details.
    Contains no plaintext identifier."""

    def hexed(value: Any) -> str | None:
        return bytes(value).hex() if value is not None else None

    return {"change_id": str(change["id"]), "vendor_id": str(change["party_id"]), "source": change["source"],
            "old": [change["old_account_masked"], change["old_ifsc_masked"], change["old_upi_masked"]],
            "new": [change["new_account_masked"], change["new_ifsc_masked"], change["new_upi_masked"]],
            "new_account_digest": hexed(change["new_account_bidx"]), "new_upi_digest": hexed(change["new_upi_bidx"]),
            "holder_name": change["new_holder_name"]}


async def get_bank_change(tx: Tx, change_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_CHANGE_COLUMNS}, p.name AS vendor_name, ar.status AS approval_status, ar.version AS approval_version "  # noqa: S608
        "FROM vendor_bank_changes c JOIN parties p ON p.org_id = c.org_id AND p.id = c.party_id "
        "LEFT JOIN approval_requests ar ON ar.org_id = c.org_id AND ar.id = c.approval_request_id "
        "WHERE c.org_id = app.current_org() AND c.id = %(i)s", {"i": change_id})
    if row is None:
        raise NotFound("Bank-detail change not found.")
    return row


async def list_bank_changes(tx: Tx, *, vendor_id: uuid.UUID | None, status: str | None, limit: int,
                            offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT {_CHANGE_COLUMNS}, p.name AS vendor_name, count(*) OVER () AS total "  # noqa: S608
        "FROM vendor_bank_changes c JOIN parties p ON p.org_id = c.org_id AND p.id = c.party_id "
        "WHERE c.org_id = app.current_org() AND (%(v)s::uuid IS NULL OR c.party_id = %(v)s) "
        "AND (%(s)s::text IS NULL OR c.status = %(s)s) ORDER BY c.created_at DESC LIMIT %(limit)s OFFSET %(offset)s",
        {"v": vendor_id, "s": status, **common.clamp_page(limit, offset)})
    return common.paged(rows)


async def request_bank_change(tx: Tx, c: Container, p: Principal | None, vendor_id: uuid.UUID, *,
                              account_number: str | None = None, ifsc: str | None = None, upi_id: str | None = None,
                              holder_name: str | None = None, reason: str | None = None, source: str = "manual",
                              evidence: dict[str, Any] | None = None) -> dict[str, Any]:
    """Record a request to set or change how a vendor is paid, and freeze the vendor until it is resolved.

    With a team the request goes straight to the approval engine. In a solo workspace (and for requests
    that arrived by email or import, which have no human maker yet) it waits for an explicit, stepped-up
    confirmation via :func:`confirm_bank_change`.
    """
    vendor = await load_party(tx, vendor_id, kind="vendor", lock=True)
    if vendor["status"] != "active":
        raise Conflict(f"{vendor['name']} is archived.", code="vendor_archived")
    if (account_number is None) != (ifsc is None) or (account_number is None and upi_id is None):
        raise Invalid("Provide a bank account (number + IFSC) or a UPI id.", code="invalid_bank_details")
    account = common.validate_account_number(account_number) if account_number else None
    branch = common.validate_ifsc(ifsc) if ifsc else None
    upi = common.validate_upi(upi_id) if upi_id else None

    open_change = await tx.fetch_one(
        "SELECT id FROM vendor_bank_changes WHERE org_id = app.current_org() AND party_id = %(p)s "
        "AND status = ANY (%(s)s)", {"p": vendor_id, "s": list(OPEN_CHANGE_STATES)})
    if open_change:
        raise Conflict("A bank-detail change for this vendor is already awaiting review.",
                       code="bank_change_in_progress", details={"change_id": str(open_change["id"])})

    cipher = await c.keyring.cipher(tx)
    account_bidx = cipher.blind_index(F_ACCOUNT, f"{branch}:{account}") if account else None
    upi_bidx = cipher.blind_index(F_UPI, upi) if upi else None
    current = await tx.fetch_one(
        "SELECT account_masked, ifsc_masked, upi_masked, account_bidx, upi_bidx FROM party_bank_accounts "
        "WHERE org_id = app.current_org() AND party_id = %(p)s AND status = 'active'", {"p": vendor_id})
    if current and _same(current["account_bidx"], account_bidx) and _same(current["upi_bidx"], upi_bidx):
        raise Invalid("These are already the vendor's bank details.", code="bank_details_unchanged")
    shared = await tx.fetch_all(
        "SELECT DISTINCT party_id FROM party_bank_accounts WHERE org_id = app.current_org() AND status = 'active' "
        "AND party_id <> %(p)s AND ((%(a)s::bytea IS NOT NULL AND account_bidx = %(a)s) "
        "  OR (%(u)s::bytea IS NOT NULL AND upi_bidx = %(u)s))", {"p": vendor_id, "a": account_bidx, "u": upi_bidx})
    shared_ids = [r["party_id"] for r in shared]

    user_id = p.user_id if p else None
    change = await tx.fetch_one(
        "INSERT INTO vendor_bank_changes (org_id, party_id, source, old_account_masked, old_ifsc_masked, "
        " old_upi_masked, new_account_enc, new_ifsc_enc, new_upi_enc, new_account_masked, new_ifsc_masked, "
        " new_upi_masked, new_account_bidx, new_upi_bidx, new_holder_name, shared_with_party_ids, reason, evidence, "
        " requested_by) "
        "VALUES (app.current_org(), %(p)s, %(src)s, %(oa)s, %(oi)s, %(ou)s, %(na)s, %(ni)s, %(nu)s, %(nam)s, %(nim)s, "
        " %(num)s, %(nab)s, %(nub)s, %(holder)s, %(shared)s, %(reason)s, %(ev)s, %(by)s) RETURNING *",
        {"p": vendor_id, "src": source,
         "oa": current["account_masked"] if current else None, "oi": current["ifsc_masked"] if current else None,
         "ou": current["upi_masked"] if current else None,
         "na": cipher.encrypt(F_ACCOUNT, account) if account else None,
         "ni": cipher.encrypt(F_IFSC, branch) if branch else None,
         "nu": cipher.encrypt(F_UPI, upi) if upi else None,
         "nam": mask(account), "nim": mask(branch), "num": common.mask_upi(upi),
         "nab": account_bidx, "nub": upi_bidx, "holder": holder_name, "shared": shared_ids,
         "reason": reason, "ev": J(sanitize_evidence(evidence or {})), "by": user_id})
    assert change is not None

    first_time = current is None
    await freeze_vendor(
        tx, vendor_id,
        ("Bank details are being set for the first time" if first_time else "A change to bank details was requested")
        + f" ({source}). Payments stay frozen until it is approved.",
        {"change_id": str(change["id"]), "source": source}, kind="bank_change", created_by=user_id,
        bank_change_id=change["id"])
    await common.security_event(
        tx, "bank_change_attempt", "high" if (source != "manual" or shared_ids or not first_time) else "medium",
        {"vendor_id": str(vendor_id), "change_id": str(change["id"]), "source": source, "first_time": first_time,
         "new_account_masked": change["new_account_masked"], "new_upi_masked": change["new_upi_masked"],
         "shared_with_other_vendors": len(shared_ids)}, user_id)
    await tx.audit("commerce.vendor_bank_change_requested", "vendor_bank_change", change["id"],
                   {"vendor_id": str(vendor_id), "source": source, "first_time": first_time,
                    "old": [change["old_account_masked"], change["old_ifsc_masked"], change["old_upi_masked"]],
                    "new": [change["new_account_masked"], change["new_ifsc_masked"], change["new_upi_masked"]],
                    "shared_with_party_ids": [str(i) for i in shared_ids]})
    await tx.emit("vendor.bank_change_requested", {"vendor_id": str(vendor_id), "change_id": str(change["id"])})

    if p is not None and source == "manual" and not await _self_approving(tx, p):
        await _submit_change(tx, p, change, vendor)
    return await get_bank_change(tx, change["id"])


def _same(a: Any, b: Any) -> bool:
    return (None if a is None else bytes(a)) == (None if b is None else bytes(b))


async def _self_approving(tx: Tx, p: Principal) -> bool:
    """True when the approval engine would approve this person's own submission on the spot (solo mode)."""
    solo = await common.is_solo(tx)
    return solo and bool(await tx.fetch_val("SELECT app.is_controlling_member(%(u)s)", {"u": p.user_id}))


async def _submit_change(tx: Tx, p: Principal, change: dict[str, Any], vendor: dict[str, Any]) -> None:
    await tx.execute(
        "UPDATE vendor_bank_changes SET status = 'pending_approval', confirmed_by = %(u)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"u": p.user_id, "i": change["id"]})
    request = await approvals.submit(tx, p, Submission(
        subject_type="vendor_bank_change", subject_id=change["id"],
        title=f"Bank details change · {vendor['name']}"[:300],
        summary={"vendor": vendor["name"], "vendor_id": str(vendor["id"]), "source": change["source"],
                 "old_account": change["old_account_masked"], "old_upi": change["old_upi_masked"],
                 "new_account": change["new_account_masked"], "new_ifsc": change["new_ifsc_masked"],
                 "new_upi": change["new_upi_masked"], "holder_name": change["new_holder_name"],
                 "shared_with_other_vendors": len(change["shared_with_party_ids"]), "reason": change["reason"]},
        payload=_snapshot(change)))
    await tx.execute(
        "UPDATE vendor_bank_changes SET approval_request_id = %(r)s WHERE org_id = app.current_org() AND id = %(i)s "
        "AND approval_request_id IS NULL", {"r": request["id"], "i": change["id"]})


async def confirm_bank_change(tx: Tx, c: Container, p: Principal, change_id: uuid.UUID) -> dict[str, Any]:
    """A human adopts a waiting request. The route demands step-up; the approval handler checks it again."""
    change = await tx.fetch_one(
        "SELECT * FROM vendor_bank_changes WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": change_id})
    if change is None:
        raise NotFound("Bank-detail change not found.")
    if change["status"] != "awaiting_confirmation":
        raise Conflict(f"This change is already {change['status'].replace('_', ' ')}.", code="bank_change_not_waiting")
    vendor = await load_party(tx, change["party_id"], kind="vendor", lock=True)
    await tx.audit("commerce.vendor_bank_change_confirmed", "vendor_bank_change", change_id,
                   {"vendor_id": str(vendor["id"]), "source": change["source"]})
    await _submit_change(tx, p, change, vendor)
    return await get_bank_change(tx, change_id)


async def cancel_bank_change(tx: Tx, p: Principal, change_id: uuid.UUID, reason: str) -> dict[str, Any]:
    change = await tx.fetch_one(
        "SELECT * FROM vendor_bank_changes WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": change_id})
    if change is None:
        raise NotFound("Bank-detail change not found.")
    if change["status"] == "pending_approval":
        raise Conflict("This change is with an approver. Withdraw the approval request to cancel it.",
                       code="bank_change_pending_approval",
                       details={"approval_request_id": str(change["approval_request_id"])})
    if change["status"] not in ("awaiting_confirmation", "cooling_off"):
        raise Conflict(f"This change is already {change['status'].replace('_', ' ')}.", code="bank_change_closed")
    await _close_change(tx, change, "cancelled", reason, p.user_id)
    return await get_bank_change(tx, change_id)


async def _close_change(tx: Tx, change: dict[str, Any], status: str, reason: str, user_id: uuid.UUID | None) -> None:
    """Reject / cancel: the previous details stay in force and the change's own hold is lifted."""
    await tx.execute(
        "UPDATE vendor_bank_changes SET status = %(s)s, closed_reason = %(r)s WHERE org_id = app.current_org() "
        "AND id = %(i)s", {"s": status, "r": reason[:1000], "i": change["id"]})
    hold = await tx.fetch_one(
        "SELECT id FROM vendor_holds WHERE org_id = app.current_org() AND bank_change_id = %(c)s AND released_at IS NULL",
        {"c": change["id"]})
    if hold:
        await _release(tx, hold["id"], user_id, f"bank-detail change {status}; previous details remain in force")
    await tx.audit(f"commerce.vendor_bank_change_{status}", "vendor_bank_change", change["id"],
                   {"vendor_id": str(change["party_id"]), "reason": reason[:300]})
    await _announce_if_unfrozen(tx, change["party_id"])


@approvals.on_approved("vendor_bank_change")
async def _bank_change_approved(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    change = await tx.fetch_one(
        "SELECT * FROM vendor_bank_changes WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if change is None or change["status"] != "pending_approval":
        raise Conflict("This bank-detail change is no longer waiting for approval.", code="bank_change_not_pending")
    approvals.assert_unchanged(request, _snapshot(change))
    settings = get_container().settings
    if actor is None or not actor.has_fresh_step_up(settings.step_up_minutes):
        raise StepUpRequired("Changing how a vendor is paid needs a fresh code from your authenticator app.")
    solo = await common.is_solo(tx)
    makers = {change["requested_by"], change["confirmed_by"], request["submitted_by"]} - {None}
    if actor.user_id in makers and not solo:
        # Enforced here, not left to the policy: a policy with segregation of duties switched off
        # still cannot let the requester approve a change to where money is sent.
        raise Forbidden("Segregation of duties: a bank-detail change must be approved by someone other than "
                        "the person who requested it.", code="sod_violation")
    config = await common.get_settings(tx)
    hours = config["bank_change_cooling_hours_solo"] if solo else config["bank_change_cooling_hours_team"]
    effective = datetime.now(UTC) + timedelta(hours=hours)
    await tx.execute(
        "UPDATE vendor_bank_changes SET status = 'cooling_off', approved_by = %(u)s, approved_at = now(), "
        "approval_request_id = %(r)s, effective_at = %(e)s WHERE org_id = app.current_org() AND id = %(i)s",
        {"u": actor.user_id, "r": request["id"], "e": effective, "i": change["id"]})
    await tx.audit("commerce.vendor_bank_change_approved", "vendor_bank_change", change["id"],
                   {"vendor_id": str(change["party_id"]), "solo": solo, "cooling_off_hours": hours,
                    "effective_at": effective.isoformat()})
    if hours == 0:
        change.update(status="cooling_off", approval_request_id=request["id"])
        await _apply_change(tx, change)
    else:
        vendor = await load_party(tx, change["party_id"])
        await common.notify(
            tx, permission="commerce.vendors.bank", kind="commerce.vendor_bank_change_cooling_off", severity="warning",
            title=f"New bank details for {vendor['name']} take effect in {hours} h",
            body="The vendor stays frozen until then. Cancel the change if this was not expected.",
            link=f"/commerce/vendors/{change['party_id']}")


@approvals.on_rejected("vendor_bank_change")
async def _bank_change_rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    change = await tx.fetch_one(
        "SELECT * FROM vendor_bank_changes WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
        {"i": request["subject_id"]})
    if change is None or change["status"] != "pending_approval":
        return
    status = "cancelled" if request["status"] == "cancelled" else "rejected"
    await _close_change(tx, change, status, f"approval request {request['status']}", actor.user_id if actor else None)


async def _apply_change(tx: Tx, change: dict[str, Any]) -> None:
    """Make approved details live. The database trigger re-checks the approval before accepting the row."""
    await tx.execute(
        "UPDATE vendor_bank_changes SET status = 'applied', applied_at = now() WHERE org_id = app.current_org() "
        "AND id = %(i)s", {"i": change["id"]})
    await tx.execute(
        "UPDATE party_bank_accounts SET status = 'superseded', superseded_at = now() WHERE org_id = app.current_org() "
        "AND party_id = %(p)s AND status = 'active'", {"p": change["party_id"]})
    await tx.execute(
        "INSERT INTO party_bank_accounts (org_id, party_id, account_number_enc, ifsc_enc, upi_enc, account_masked, "
        " ifsc_masked, upi_masked, account_bidx, upi_bidx, holder_name, change_id) "
        "VALUES (app.current_org(), %(p)s, %(a)s, %(i)s, %(u)s, %(am)s, %(im)s, %(um)s, %(ab)s, %(ub)s, %(h)s, %(c)s)",
        {"p": change["party_id"], "a": change["new_account_enc"], "i": change["new_ifsc_enc"],
         "u": change["new_upi_enc"], "am": change["new_account_masked"], "im": change["new_ifsc_masked"],
         "um": change["new_upi_masked"], "ab": change["new_account_bidx"], "ub": change["new_upi_bidx"],
         "h": change["new_holder_name"], "c": change["id"]})
    hold = await tx.fetch_one(
        "SELECT id FROM vendor_holds WHERE org_id = app.current_org() AND bank_change_id = %(c)s AND released_at IS NULL",
        {"c": change["id"]})
    if hold:
        await _release(tx, hold["id"], None, "bank-detail change approved and applied")
    await tx.audit("commerce.vendor_bank_change_applied", "vendor_bank_change", change["id"],
                   {"vendor_id": str(change["party_id"]),
                    "new": [change["new_account_masked"], change["new_ifsc_masked"], change["new_upi_masked"]]})
    await tx.emit("vendor.bank_changed", {"vendor_id": str(change["party_id"]), "change_id": str(change["id"])})
    await _announce_if_unfrozen(tx, change["party_id"])


async def apply_due_bank_changes(tx: Tx, *, party_id: uuid.UUID | None = None) -> int:
    """Apply approved changes whose cooling-off has elapsed (run by a recurring job and before any payment check)."""
    if tx.ctx.db_role == "auditor":
        return 0  # read-only sessions never change state; the recurring job applies due changes
    pending = await tx.fetch_val(
        "SELECT 1 FROM vendor_bank_changes WHERE org_id = app.current_org() AND status = 'cooling_off' "
        "AND effective_at <= now() AND (%(p)s::uuid IS NULL OR party_id = %(p)s) LIMIT 1", {"p": party_id})
    if not pending:
        return 0
    due = await tx.fetch_all(
        "SELECT * FROM vendor_bank_changes WHERE org_id = app.current_org() AND status = 'cooling_off' "
        "AND effective_at <= now() AND (%(p)s::uuid IS NULL OR party_id = %(p)s) FOR UPDATE SKIP LOCKED",
        {"p": party_id})
    for change in due:
        await _apply_change(tx, change)
    return len(due)


async def reveal_bank_details(tx: Tx, c: Container, p: Principal, vendor_id: uuid.UUID) -> dict[str, Any]:
    """Decrypt the live details for someone about to make a payment. Audited; the values are never logged."""
    vendor = await assert_vendor_payable(tx, vendor_id)
    row = await tx.fetch_one(
        "SELECT * FROM party_bank_accounts WHERE org_id = app.current_org() AND party_id = %(p)s AND status = 'active'",
        {"p": vendor_id})
    if row is None:
        raise NotFound("No bank details are on file for this vendor.")
    cipher = await c.keyring.cipher(tx)
    await tx.audit("commerce.vendor_bank_revealed", "vendor", vendor_id, {"bank_account_id": str(row["id"])})
    return {"vendor_id": vendor_id, "vendor_name": vendor["name"], "holder_name": row["holder_name"],
            "account_number": cipher.decrypt(F_ACCOUNT, row["account_number_enc"]),
            "ifsc": cipher.decrypt(F_IFSC, row["ifsc_enc"]), "upi_id": cipher.decrypt(F_UPI, row["upi_enc"]),
            "effective_from": row["effective_from"]}


# ---------------------------------------------------------------------------------------
# Entity GST facts: LUTs and turnover
# ---------------------------------------------------------------------------------------
class LutIn(StrictModel):
    entity_id: uuid.UUID | None = None
    lut_number: str = Field(min_length=4, max_length=40, pattern=r"^[A-Za-z0-9/_-]+$")
    valid_from: date
    valid_to: date

    @model_validator(mode="after")
    def _range(self) -> LutIn:
        if self.valid_to < self.valid_from:
            raise ValueError("the LUT's validity ends before it starts")
        return self


async def add_lut(tx: Tx, p: Principal, body: LutIn) -> dict[str, Any]:
    entity = await common.resolve_entity(tx, p, body.entity_id)
    row = await tx.fetch_one(
        "INSERT INTO export_luts (org_id, entity_id, lut_number, valid_from, valid_to, created_by) "
        "VALUES (app.current_org(), %(e)s, %(n)s, %(f)s, %(t)s, %(u)s) RETURNING *",
        {"e": entity["id"], "n": body.lut_number.upper(), "f": body.valid_from, "t": body.valid_to, "u": p.user_id})
    assert row is not None
    await tx.audit("commerce.lut_added", "export_lut", row["id"],
                   {"entity_id": str(entity["id"]), "lut_number": row["lut_number"],
                    "valid_from": body.valid_from.isoformat(), "valid_to": body.valid_to.isoformat()})
    return row


async def revoke_lut(tx: Tx, p: Principal, lut_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "UPDATE export_luts SET revoked_at = now() WHERE org_id = app.current_org() AND id = %(i)s "
        "AND revoked_at IS NULL RETURNING *", {"i": lut_id})
    if row is None:
        raise NotFound("LUT not found.")
    await tx.audit("commerce.lut_revoked", "export_lut", lut_id, {"lut_number": row["lut_number"]})
    return row


async def list_luts(tx: Tx, entity_id: uuid.UUID | None) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT * FROM export_luts WHERE org_id = app.current_org() AND (%(e)s::uuid IS NULL OR entity_id = %(e)s) "
        "ORDER BY valid_from DESC", {"e": entity_id})
    return {"items": rows, "total": len(rows)}


async def lut_on(tx: Tx, entity_id: uuid.UUID, on: date) -> dict[str, Any] | None:
    return await tx.fetch_one(
        "SELECT id, lut_number, valid_from, valid_to FROM export_luts WHERE org_id = app.current_org() "
        "AND entity_id = %(e)s AND revoked_at IS NULL AND valid_from <= %(d)s AND valid_to >= %(d)s "
        "ORDER BY valid_from DESC LIMIT 1", {"e": entity_id, "d": on})
