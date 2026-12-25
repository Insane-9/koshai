"""Contracts: templates (shipped + workspace clones), drafting, linting, final PDF, sending.

The rules this module enforces, in code here and again in the database (0170_contracts.sql):

* Clause wording comes from templates. Shipped clauses can never be edited; workspaces may add
  their own clauses, and every such clause is linted.
* A document with a ``block`` finding cannot be finalised or sent. There is no override.
* The final PDF is hashed when it is generated; any edit returns the contract to draft and
  discards it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, EmailStr, Field

from koshai.core import storage
from koshai.core.clock import today_ist
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Invalid, NotFound
from koshai.modules.contracts import pdf
from koshai.modules.contracts import templates as T
from koshai.modules.contracts.linter import LINTER_VERSION, ClauseText, LintConfig, lint_document
from koshai.modules.contracts.linter.prism import second_opinion

PDF_ONLY = frozenset({"application/pdf"})
OPEN_STATUSES = ("sent", "viewed")
_TAIL_CLAUSES = frozenset({"signature", "acceptance", "acknowledgement"})
MAX_ADDITIONAL = 12


class Blocked(Invalid):
    code = "contract_clause_blocked"


# ---- request models ----------------------------------------------------------------------------------
class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClauseIn(_Strict):
    title: str = Field(min_length=1, max_length=120)
    text: str = Field(min_length=10, max_length=4000)


class TemplateClauseIn(ClauseIn):
    after: str | None = Field(default=None, max_length=80)


class ClausePatch(_Strict):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    text: str | None = Field(default=None, min_length=10, max_length=4000)


class CloneIn(_Strict):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{2,60}$")
    title: str = Field(min_length=1, max_length=200)


class ReviewIn(_Strict):
    reviewer_name: str = Field(min_length=2, max_length=200)
    reviewer_enrolment_no: str | None = Field(default=None, max_length=60)
    reviewed_on: date
    note: str | None = Field(default=None, max_length=4000)
    status: str = Field(default="reviewed", pattern=r"^(reviewed|withdrawn)$")


class ContractIn(_Strict):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, max_length=40)
    template_key: str | None = Field(default=None, max_length=61)
    template_version: int | None = Field(default=None, ge=1)
    counterparty_name: str = Field(min_length=1, max_length=200)
    counterparty_email: EmailStr | None = None
    employee_id: uuid.UUID | None = None
    variables: dict[str, Any] = Field(default_factory=dict)
    additional_clauses: list[ClauseIn] = Field(default_factory=list, max_length=MAX_ADDITIONAL)
    body: str | None = Field(default=None, min_length=10, max_length=4000)  # legacy: becomes one additional clause
    esign_provider: str | None = Field(default=None, pattern=r"^(internal_otp|aadhaar_esp|aadhaar_esign)$")


class ContractPatch(_Strict):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    counterparty_name: str | None = Field(default=None, min_length=1, max_length=200)
    counterparty_email: EmailStr | None = None
    employee_id: uuid.UUID | None = None
    variables: dict[str, Any] | None = None
    additional_clauses: list[ClauseIn] | None = Field(default=None, max_length=MAX_ADDITIONAL)


class SendIn(_Strict):
    provider: str = Field(default="internal_otp", pattern=r"^(internal_otp|aadhaar_esp)$")


class WithdrawIn(_Strict):
    reason: str | None = Field(default=None, max_length=1000)


class SettingsIn(_Strict):
    notice_warn_days: int = Field(ge=15, le=365)
    signing_link_days: int = Field(ge=1, le=30)


class LintIn(_Strict):
    body: str = Field(min_length=1, max_length=20000)
    category: str | None = Field(default=None, max_length=40)


# ---- settings / small helpers --------------------------------------------------------------------------
async def get_settings(tx: Tx) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT notice_warn_days, signing_link_days, updated_at FROM contract_settings "
                             "WHERE org_id = app.current_org()")
    return row or {"notice_warn_days": 90, "signing_link_days": 7, "updated_at": None}


async def put_settings(tx: Tx, p: Principal, body: SettingsIn) -> dict[str, Any]:
    await tx.execute(
        "INSERT INTO contract_settings (org_id, notice_warn_days, signing_link_days, updated_by) "
        "VALUES (app.current_org(), %(n)s, %(s)s, %(u)s) ON CONFLICT (org_id) DO UPDATE SET "
        "notice_warn_days = EXCLUDED.notice_warn_days, signing_link_days = EXCLUDED.signing_link_days, "
        "updated_by = EXCLUDED.updated_by, updated_at = now()",
        {"n": body.notice_warn_days, "s": body.signing_link_days, "u": p.user_id})
    await tx.audit("contracts.settings_updated", "contract_settings", None, body.model_dump())
    return await get_settings(tx)


async def log_event(tx: Tx, contract_id: uuid.UUID, kind: str, *, ip: str | None = None, ua: str | None = None,
                    detail: dict[str, Any] | None = None) -> None:
    await tx.execute(
        "INSERT INTO contract_events (org_id, contract_id, kind, actor_kind, actor_user_id, ip, user_agent, detail) "
        "VALUES (app.current_org(), %(c)s, %(k)s, %(ak)s, %(u)s, %(ip)s, %(ua)s, %(d)s)",
        {"c": contract_id, "k": kind, "ak": tx.ctx.actor_kind, "u": tx.ctx.user_id, "ip": ip or tx.ctx.request_ip,
         "ua": (ua or "")[:400] or None, "d": J(detail or {})})


async def notify(tx: Tx, user_id: uuid.UUID | None, contract: dict[str, Any], kind: str, title: str, *,
                 severity: str = "info", body: str | None = None) -> None:
    if user_id is None:
        return
    await tx.execute(
        "INSERT INTO notifications (org_id, user_id, kind, severity, title, body, link) "
        "VALUES (app.current_org(), %(u)s, %(k)s, %(s)s, %(t)s, %(b)s, %(l)s)",
        {"u": user_id, "k": kind, "s": severity, "t": title[:200], "b": body, "l": f"/contracts?open={contract['id']}"})


# ---- templates --------------------------------------------------------------------------------------------
@dataclass(slots=True)
class Resolved:
    key: str
    version: int
    origin: str  # system | custom
    base: T.Template
    clauses: list[dict[str, Any]]
    sha256: str
    title: str
    version_id: uuid.UUID | None = None
    locked: bool = True
    versions: tuple[int, ...] = ()


def _integrity_error() -> AppError:
    return AppError("This template failed its integrity check: a locked clause no longer matches the published wording. "
                    "It cannot be used.", code="template_integrity", status=409)


async def resolve_template(tx: Tx, key: str, version: int | None = None, *, for_update: bool = False) -> Resolved:
    base = T.system_template(key, version)
    if base is not None:
        clauses = base.clause_dicts()
        return Resolved(key, base.version, "system", base, clauses, T.content_sha256(key, base.version, clauses),
                        base.title, versions=tuple(sorted(T.CATALOG[key])))
    if key in T.CATALOG:
        raise NotFound("That template version does not exist.")
    row = await tx.fetch_one(
        "SELECT t.id AS template_id, t.title, t.base_key, t.base_version, v.id, v.version, v.clauses, v.content_sha256, "  # noqa: S608 - only a constant FOR UPDATE suffix is appended
        "       v.locked_at, EXISTS (SELECT 1 FROM contracts c WHERE c.org_id = v.org_id AND c.template_version_id = v.id) AS used, "
        "       (SELECT array_agg(x.version ORDER BY x.version) FROM contract_template_versions x "
        "         WHERE x.org_id = t.org_id AND x.template_id = t.id) AS versions "
        "FROM contract_templates t JOIN contract_template_versions v ON v.org_id = t.org_id AND v.template_id = t.id "
        "WHERE t.org_id = app.current_org() AND t.key = %(k)s AND (%(v)s::int IS NULL OR v.version = %(v)s) "
        "ORDER BY v.version DESC LIMIT 1" + (" FOR UPDATE OF v" if for_update else ""), {"k": key, "v": version})
    if row is None:
        raise NotFound("Template not found.")
    base = T.system_template(row["base_key"], row["base_version"])
    if base is None:
        raise _integrity_error()
    clauses = list(row["clauses"])
    # Locked wording is re-proved against the shipped catalogue on every use, so a row edited behind
    # the API's back (or a bug) can never put altered legal text in front of a signer.
    inherited = [{k: c.get(k) for k in ("id", "title", "text", "kind", "sha256", "when")} for c in clauses if c.get("kind") != "custom"]
    expected = [{k: c[k] for k in ("id", "title", "text", "kind", "sha256", "when")} for c in base.clause_dicts()]
    if inherited != expected or any(T.sha256_hex(c["text"]) != c.get("sha256") for c in clauses) \
            or T.content_sha256(key, row["version"], clauses) != row["content_sha256"]:
        raise _integrity_error()
    return Resolved(key, row["version"], "custom", base, clauses, row["content_sha256"], row["title"], row["id"],
                    bool(row["locked_at"] or row["used"]), tuple(row["versions"] or ()))


async def review_of(tx: Tx, key: str, version: int, sha: str) -> dict[str, Any] | None:
    row = await tx.fetch_one(
        "SELECT id, status, reviewer_name, reviewer_enrolment_no, reviewed_on, note, recorded_by, recorded_at "
        "FROM contract_template_reviews WHERE org_id = app.current_org() AND template_key = %(k)s "
        "AND template_version = %(v)s AND content_sha256 = %(s)s ORDER BY recorded_at DESC, id DESC LIMIT 1",
        {"k": key, "v": version, "s": sha})
    return row if row and row["status"] == "reviewed" else None


def _review_fields(review: dict[str, Any] | None) -> dict[str, Any]:
    status = "counsel_reviewed" if review else "unverified"
    return {"verification_status": status, "review_status": status, "review": review,
            "review_banner": None if review else T.REVIEW_BANNER}


async def template_view(tx: Tx, r: Resolved, *, detail: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": r.key, "key": r.key, "title": r.title, "category": r.base.category, "description": r.base.description,
        "origin": r.origin, "version": r.version, "versions": list(r.versions), "content_sha256": r.sha256,
        "base_key": r.base.key, "base_version": r.base.version, "version_locked": r.locked,
        "source_ref": "Shipped starter wording — not reviewed by counsel",
        "body_template": "\n\n".join(f"{i}. {c['title']}\n{c['text']}" for i, c in enumerate(r.clauses, start=1)),
        **_review_fields(await review_of(tx, r.key, r.version, r.sha256)),
    }
    if detail:
        out["clauses"] = r.clauses
        out["variables"] = [v.spec() for v in r.base.variables]
        out["counterparty_variable"] = r.base.counterparty_var
    return out


async def list_templates(tx: Tx) -> dict[str, Any]:
    items = [await template_view(tx, await resolve_template(tx, key), detail=False) for key in T.CATALOG]
    for row in await tx.fetch_all("SELECT key FROM contract_templates WHERE org_id = app.current_org() ORDER BY title"):
        try:
            items.append(await template_view(tx, await resolve_template(tx, row["key"]), detail=False))
        except AppError as exc:
            items.append({"id": row["key"], "key": row["key"], "origin": "custom", "error": exc.code,
                          "verification_status": "unverified", "review_banner": T.REVIEW_BANNER})
    return {"items": items, "total": len(items)}


async def clone_template(tx: Tx, p: Principal, base_key: str, body: CloneIn) -> dict[str, Any]:
    base = await resolve_template(tx, base_key)
    if body.key in T.CATALOG:
        raise Conflict("That key is reserved for a shipped template.", code="template_key_reserved")
    row = await tx.fetch_one(
        "INSERT INTO contract_templates (org_id, key, title, category, base_key, base_version, created_by) "
        "VALUES (app.current_org(), %(k)s, %(t)s, %(c)s, %(bk)s, %(bv)s, %(u)s) RETURNING id",
        {"k": body.key, "t": body.title, "c": base.base.category, "bk": base.base.key, "bv": base.base.version, "u": p.user_id})
    assert row is not None
    await tx.execute(
        "INSERT INTO contract_template_versions (org_id, template_id, version, clauses, content_sha256, created_by) "
        "VALUES (app.current_org(), %(t)s, 1, %(c)s, %(s)s, %(u)s)",
        {"t": row["id"], "c": J(base.clauses), "s": T.content_sha256(body.key, 1, base.clauses), "u": p.user_id})
    await tx.audit("contracts.template_cloned", "contract_template", row["id"], {"key": body.key, "base": base.key,
                                                                                 "base_version": base.version})
    return await template_view(tx, await resolve_template(tx, body.key))


def _check_custom_text(title: str, text: str) -> None:
    T.refuse_aadhaar(title, text)
    if "{{" in text or "}}" in text or "{{" in title:
        raise Invalid("Custom clauses are plain text; they cannot contain {{fields}}.", code="clause_has_placeholder")


def _lint_custom(category: str, clauses: list[dict[str, Any]], config: LintConfig) -> dict[str, Any]:
    custom = [ClauseText(c["id"], c["title"], c["text"], "custom") for c in clauses if c["kind"] == "custom"]
    return lint_document(category, custom, config=config)


async def _save_clauses(tx: Tx, p: Principal, r: Resolved, clauses: list[dict[str, Any]], action: str,
                        detail: dict[str, Any]) -> dict[str, Any]:
    """Write a changed clause list: in place while the version is unused, otherwise as a new version."""
    cfg = LintConfig((await get_settings(tx))["notice_warn_days"])
    report = _lint_custom(r.base.category, clauses, cfg)
    if report["blocks"]:
        raise Blocked("This clause cannot be added: it contains wording that is not lawful in an Indian employment "
                      "document. Nobody can override this.", details={"findings": report["findings"]})
    pdf.assert_renderable(*(f"{c['title']} {c['text']}" for c in clauses if c["kind"] == "custom"))
    template_id = await tx.fetch_val("SELECT id FROM contract_templates WHERE org_id = app.current_org() AND key = %(k)s",
                                     {"k": r.key})
    version = r.version + 1 if r.locked else r.version
    sha = T.content_sha256(r.key, version, clauses)
    if r.locked:
        await tx.execute(
            "INSERT INTO contract_template_versions (org_id, template_id, version, clauses, content_sha256, created_by) "
            "VALUES (app.current_org(), %(t)s, %(v)s, %(c)s, %(s)s, %(u)s)",
            {"t": template_id, "v": version, "c": J(clauses), "s": sha, "u": p.user_id})
    else:
        await tx.execute("UPDATE contract_template_versions SET clauses = %(c)s, content_sha256 = %(s)s "
                         "WHERE org_id = app.current_org() AND id = %(i)s", {"c": J(clauses), "s": sha, "i": r.version_id})
    await tx.audit(action, "contract_template", template_id, {**detail, "key": r.key, "version": version,
                                                              "content_sha256": sha})
    view = await template_view(tx, await resolve_template(tx, r.key))
    view["lint"] = report
    return view


async def _custom(tx: Tx, key: str) -> Resolved:
    if key in T.CATALOG:
        raise Conflict("Shipped templates are locked. Clone the template to add your own clauses.", code="clause_locked")
    return await resolve_template(tx, key, for_update=True)


async def add_clause(tx: Tx, p: Principal, key: str, body: TemplateClauseIn) -> dict[str, Any]:
    r = await _custom(tx, key)
    _check_custom_text(body.title, body.text)
    if sum(1 for c in r.clauses if c["kind"] == "custom") >= MAX_ADDITIONAL:
        raise Invalid("A template can hold at most 12 custom clauses.")
    text = body.text.strip()
    clause = {"id": f"custom_{secrets.token_hex(4)}", "title": body.title.strip(), "text": text, "kind": "custom",
              "locked": False, "sha256": T.sha256_hex(text), "when": None}
    clauses = list(r.clauses)
    if body.after is not None:
        index = next((i for i, c in enumerate(clauses) if c["id"] == body.after), None)
        if index is None:
            raise Invalid("The clause to insert after does not exist.", code="unknown_clause")
        clauses.insert(index + 1, clause)
    else:
        clauses.insert(len(clauses) - 1 if clauses[-1]["id"] in _TAIL_CLAUSES else len(clauses), clause)
    return await _save_clauses(tx, p, r, clauses, "contracts.template_clause_added", {"clause_id": clause["id"]})


async def change_clause(tx: Tx, p: Principal, key: str, clause_id: str, body: ClausePatch | None) -> dict[str, Any]:
    """Edit (``body``) or remove (``None``) a custom clause. Locked clauses are refused."""
    r = await _custom(tx, key)
    target = next((c for c in r.clauses if c["id"] == clause_id), None)
    if target is None:
        raise NotFound("Clause not found.")
    if target["kind"] != "custom":
        raise Conflict("This clause is locked legal wording and cannot be changed or removed.", code="clause_locked")
    if body is None:
        clauses = [c for c in r.clauses if c["id"] != clause_id]
        return await _save_clauses(tx, p, r, clauses, "contracts.template_clause_removed", {"clause_id": clause_id})
    title = (body.title or target["title"]).strip()
    text = (body.text or target["text"]).strip()
    _check_custom_text(title, text)
    clauses = [{**c, "title": title, "text": text, "sha256": T.sha256_hex(text)} if c["id"] == clause_id else c
               for c in r.clauses]
    return await _save_clauses(tx, p, r, clauses, "contracts.template_clause_edited", {"clause_id": clause_id})


async def record_review(tx: Tx, p: Principal, key: str, version: int, body: ReviewIn) -> dict[str, Any]:
    r = await resolve_template(tx, key, version, for_update=True)
    T.refuse_aadhaar(body.reviewer_name, body.reviewer_enrolment_no, body.note)
    if body.reviewed_on > today_ist():
        raise Invalid("The review date cannot be in the future.")
    await tx.execute(
        "INSERT INTO contract_template_reviews (org_id, template_key, template_version, content_sha256, status, "
        " reviewer_name, reviewer_enrolment_no, reviewed_on, note, recorded_by) "
        "VALUES (app.current_org(), %(k)s, %(v)s, %(s)s, %(st)s, %(n)s, %(e)s, %(d)s, %(note)s, %(u)s)",
        {"k": key, "v": r.version, "s": r.sha256, "st": body.status, "n": body.reviewer_name.strip(),
         "e": body.reviewer_enrolment_no, "d": body.reviewed_on, "note": body.note, "u": p.user_id})
    if r.version_id is not None and not r.locked:
        await tx.execute("UPDATE contract_template_versions SET locked_at = now() WHERE org_id = app.current_org() "
                         "AND id = %(i)s", {"i": r.version_id})
    await tx.audit("contracts.template_review_recorded", "contract_template", key,
                   {"version": r.version, "content_sha256": r.sha256, "status": body.status,
                    "reviewer_name": body.reviewer_name.strip(), "reviewed_on": body.reviewed_on.isoformat()})
    return await template_view(tx, await resolve_template(tx, key, r.version))


# ---- contracts ---------------------------------------------------------------------------------------------
_COLS = (
    "c.id, c.reference, c.title, c.category, c.template_key, c.template_version, c.template_sha256, c.counterparty_name, "
    "c.counterparty_email, c.employee_id, c.variables, c.additional_clauses, c.status, c.linter_status, "
    "c.lint_block_count, c.linter_findings, c.linter_version, c.verification_status, c.rendered, c.rendered_sha256, "
    "c.pdf_object_id, encode(c.pdf_sha256, 'hex') AS pdf_sha256, c.generated_at, c.esign_provider, c.sent_at, c.sent_by, "
    "c.expires_at, c.viewed_at, c.signed_at, c.closed_at, c.close_reason, c.certificate_id, c.certificate_object_id, "
    "encode(c.certificate_sha256, 'hex') AS certificate_sha256, c.created_by, c.created_at, c.updated_at")


async def load(tx: Tx, contract_id: uuid.UUID, *, lock: bool = False) -> dict[str, Any]:
    row = await tx.fetch_one(f"SELECT {_COLS} FROM contracts c WHERE c.org_id = app.current_org() AND c.id = %(i)s"  # noqa: S608
                             + (" FOR UPDATE" if lock else ""), {"i": contract_id})
    if row is None:
        raise NotFound("Contract not found.")
    return row


def _with_additional(clauses: list[dict[str, Any]], additional: list[dict[str, Any]]) -> list[dict[str, Any]]:
    extra = [{"id": f"additional_{i}", "title": a["title"], "text": a["text"], "kind": "additional", "when": None}
             for i, a in enumerate(additional, start=1)]
    cut = len(clauses) - 1 if clauses and clauses[-1]["id"] in _TAIL_CLAUSES else len(clauses)
    return [*clauses[:cut], *extra, *clauses[cut:]]


async def evaluate(tx: Tx, r: Resolved, variables: dict[str, Any], additional: list[dict[str, Any]]) -> tuple[
        list[dict[str, Any]], dict[str, Any]]:
    """Render the document and lint it. Always from scratch: a stored verdict is never trusted."""
    clauses = _with_additional(r.clauses, additional)
    rendered = T.render(r.base, clauses, variables)
    cfg = LintConfig((await get_settings(tx))["notice_warn_days"])
    report = lint_document(r.base.category, [ClauseText(c["id"], c["title"], c["text"], c["kind"]) for c in rendered],
                           variables, config=cfg, missing=T.missing_variables(r.base, variables, clauses))
    return rendered, report


def _clean_additional(items: list[ClauseIn]) -> list[dict[str, Any]]:
    out = []
    for item in items:
        _check_custom_text(item.title, item.text)
        out.append({"title": item.title.strip(), "text": item.text.strip()})
    return out


async def create_contract(c: Container, tx: Tx, p: Principal, body: ContractIn) -> dict[str, Any]:
    from koshai.modules.contracts import esign

    provider = {"aadhaar_esign": "aadhaar_esp"}.get(body.esign_provider or "", body.esign_provider)
    if provider:
        esign.provider(provider).require_configured()
    key = body.template_key or T.CATEGORY_DEFAULT_TEMPLATE.get(body.category or "")
    if not key:
        raise Invalid("Choose a template.", code="template_required",
                      details={"categories": sorted(T.CATEGORY_DEFAULT_TEMPLATE)})
    r = await resolve_template(tx, key, body.template_version)
    T.refuse_aadhaar(body.counterparty_name, body.title)
    raw = dict(body.variables)
    party_var = r.base.var(r.base.counterparty_var)
    if party_var and not raw.get(party_var.name):
        with contextlib.suppress(ValueError):  # left unfilled; the completeness check reports it
            raw[party_var.name] = party_var.clean(body.counterparty_name)
    if not raw.get("employer_name"):
        raw["employer_name"] = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
    variables = T.clean_variables(r.base, raw)
    additional = _clean_additional(body.additional_clauses + ([ClauseIn(title="Additional terms", text=body.body)] if body.body else []))
    if len(additional) > MAX_ADDITIONAL:
        raise Invalid("A contract can hold at most 12 additional clauses.")
    _, report = await evaluate(tx, r, variables, additional)
    contract_id = uuid.uuid4()
    await tx.execute(
        "INSERT INTO contracts (id, org_id, reference, title, category, template_key, template_version, template_version_id, "
        " template_sha256, counterparty_name, counterparty_email, employee_id, variables, additional_clauses, linter_status, "
        " lint_block_count, linter_findings, linter_version, created_by) "
        "VALUES (%(i)s, app.current_org(), %(ref)s, %(t)s, %(cat)s, %(k)s, %(v)s, %(vid)s, %(sha)s, %(cn)s, %(ce)s, %(emp)s, "
        " %(vars)s, %(add)s, %(ls)s, %(lb)s, %(lf)s, %(lv)s, %(u)s)",
        {"i": contract_id, "ref": f"CTR-{contract_id.hex[:10].upper()}", "t": body.title or f"{r.title} — {body.counterparty_name}"[:200],
         "cat": r.base.category, "k": r.key, "v": r.version, "vid": r.version_id, "sha": r.sha256,
         "cn": body.counterparty_name.strip(), "ce": str(body.counterparty_email).lower() if body.counterparty_email else None,
         "emp": body.employee_id, "vars": J(variables), "add": J(additional), "ls": report["status"],
         "lb": report["blocks"], "lf": J(report["findings"]), "lv": LINTER_VERSION, "u": p.user_id})
    await log_event(tx, contract_id, "created")
    await tx.audit("contracts.created", "contract", contract_id, {"template": r.key, "version": r.version,
                                                                  "linter": report["status"]})
    return await get_contract(tx, contract_id)


async def get_contract(tx: Tx, contract_id: uuid.UUID) -> dict[str, Any]:
    row = await load(tx, contract_id)
    r: Resolved | None = None
    try:
        r = await resolve_template(tx, row["template_key"], row["template_version"])
    except AppError as exc:
        row["template_error"] = exc.code
    review = await review_of(tx, row["template_key"], row["template_version"], row["template_sha256"])
    if row["status"] == "draft" and r is not None:
        row["rendered"], _ = await evaluate(tx, r, row["variables"], row["additional_clauses"])
    row["clauses"] = row.pop("rendered") or []
    row["lint"] = {"status": row["linter_status"], "blocks": row["lint_block_count"], "findings": row["linter_findings"],
                   "linter_version": row["linter_version"]}
    row["template"] = {"key": row["template_key"], "version": row["template_version"],
                       "origin": r.origin if r else None, "title": r.title if r else None,
                       "variables": [v.spec() for v in r.base.variables] if r else []}
    live = _review_fields(review)
    if row["status"] == "draft":
        row["verification_status"] = live["verification_status"]
    row["review_status"], row["review"] = row["verification_status"], live["review"]
    row["review_banner"] = None if row["verification_status"] == "counsel_reviewed" else T.REVIEW_BANNER
    row["events"] = await tx.fetch_all(
        "SELECT at, kind, actor_kind, actor_user_id, host(ip) AS ip, detail FROM contract_events "
        "WHERE org_id = app.current_org() AND contract_id = %(i)s ORDER BY id", {"i": contract_id})
    row["signature"] = await tx.fetch_one(
        "SELECT provider, signer_name, signer_email, signed_at, host(ip) AS ip, user_agent, "
        "encode(document_sha256, 'hex') AS document_sha256 FROM contract_signatures "
        "WHERE org_id = app.current_org() AND contract_id = %(i)s", {"i": contract_id})
    row["signers"] = [{"role": "counterparty", "name": row["counterparty_name"], "email": row["counterparty_email"],
                       "status": "signed" if row["signature"] else "declined" if row["status"] == "declined" else "pending",
                       "signed_at": row["signed_at"]}]
    return row


async def list_contracts(tx: Tx, *, status: str | None, q: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT c.id, c.reference, c.title, c.category, c.template_key, c.counterparty_name, c.counterparty_email, "
        "c.linter_status, c.esign_provider, c.verification_status, c.status, c.sent_at, c.expires_at, c.signed_at, "
        "c.created_at, c.updated_at, count(*) OVER () AS total FROM contracts c WHERE c.org_id = app.current_org() "
        "AND (%(st)s::text IS NULL OR c.status = %(st)s) "
        "AND (%(q)s::text IS NULL OR c.title ILIKE %(q)s OR c.counterparty_name ILIKE %(q)s OR c.reference ILIKE %(q)s) "
        "ORDER BY c.created_at DESC, c.id LIMIT %(l)s OFFSET %(o)s",
        {"st": status, "q": f"%{q.replace('%', '').replace('_', '')}%" if q else None, "l": max(1, min(limit, 200)),
         "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total")
    return {"items": rows, "total": total}


async def update_contract(tx: Tx, p: Principal, contract_id: uuid.UUID, body: ContractPatch) -> dict[str, Any]:
    row = await load(tx, contract_id, lock=True)
    if row["status"] not in ("draft", "ready"):
        raise Conflict("Only a draft can be edited. Withdraw the contract and start a new one.", code="invalid_status")
    r = await resolve_template(tx, row["template_key"], row["template_version"])
    sent = body.model_fields_set
    T.refuse_aadhaar(body.counterparty_name, body.title)
    variables = row["variables"]
    if body.variables is not None:
        variables = T.clean_variables(r.base, {**variables, **body.variables})
    additional = _clean_additional(body.additional_clauses) if body.additional_clauses is not None else row["additional_clauses"]
    _, report = await evaluate(tx, r, variables, additional)
    # Any edit discards the generated PDF: the hash on file must always describe the current document.
    await tx.execute(
        "UPDATE contracts SET title = %(t)s, counterparty_name = %(cn)s, counterparty_email = %(ce)s, employee_id = %(emp)s, "
        " variables = %(vars)s, additional_clauses = %(add)s, linter_status = %(ls)s, lint_block_count = %(lb)s, "
        " linter_findings = %(lf)s, linter_version = %(lv)s, status = 'draft', rendered = NULL, rendered_sha256 = NULL, "
        " pdf_object_id = NULL, pdf_sha256 = NULL, generated_at = NULL WHERE org_id = app.current_org() AND id = %(i)s",
        {"t": body.title or row["title"], "cn": (body.counterparty_name or row["counterparty_name"]).strip(),
         "ce": (str(body.counterparty_email).lower() if body.counterparty_email else None) if "counterparty_email" in sent
         else row["counterparty_email"],
         "emp": body.employee_id if "employee_id" in sent else row["employee_id"], "vars": J(variables), "add": J(additional),
         "ls": report["status"], "lb": report["blocks"], "lf": J(report["findings"]), "lv": LINTER_VERSION, "i": contract_id})
    await log_event(tx, contract_id, "edited", detail={"pdf_invalidated": row["pdf_sha256"] is not None})
    await tx.audit("contracts.updated", "contract", contract_id, {"fields": sorted(sent), "linter": report["status"],
                                                                  "pdf_invalidated": row["pdf_sha256"] is not None})
    return await get_contract(tx, contract_id)


async def lint_contract(c: Container, tx: Tx, contract_id: uuid.UUID) -> dict[str, Any]:
    row = await load(tx, contract_id, lock=True)
    r = await resolve_template(tx, row["template_key"], row["template_version"])
    rendered, report = await evaluate(tx, r, row["variables"], row["additional_clauses"])
    report = await second_opinion(c.ai, [ClauseText(x["id"], x["title"], x["text"], x["kind"]) for x in rendered], report)
    if row["status"] == "draft":
        await tx.execute(
            "UPDATE contracts SET linter_status = %(ls)s, lint_block_count = %(lb)s, linter_findings = %(lf)s, "
            "linter_version = %(lv)s WHERE org_id = app.current_org() AND id = %(i)s",
            {"ls": report["status"], "lb": report["blocks"], "lf": J(report["findings"]), "lv": LINTER_VERSION, "i": contract_id})
    return report


def _blocked(report: dict[str, Any]) -> Blocked:
    return Blocked("This document cannot go out for signature: it is incomplete or contains wording that is not lawful in "
                   "an Indian employment document. Change the document — nobody can override this.",
                   details={"findings": [f for f in report["findings"] if f["severity"] == "block"]})


async def finalize(c: Container, tx: Tx, p: Principal, contract_id: uuid.UUID) -> dict[str, Any]:
    """Lint, generate the final PDF, store it, record its SHA-256 and mark the contract ready."""
    row = await load(tx, contract_id, lock=True)
    if row["status"] == "ready":
        return await get_contract(tx, contract_id)
    if row["status"] != "draft":
        raise Conflict("Only a draft can be finalised.", code="invalid_status")
    r = await resolve_template(tx, row["template_key"], row["template_version"])
    rendered, report = await evaluate(tx, r, row["variables"], row["additional_clauses"])
    if report["blocks"]:
        raise _blocked(report)
    review = await review_of(tx, r.key, r.version, r.sha256)
    employer = row["variables"].get("employer_name") or await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
    data = await asyncio.to_thread(
        pdf.contract_pdf, title=row["title"], reference=row["reference"], employer=employer,
        counterparty=row["counterparty_name"], clauses=rendered, banner=None if review else T.REVIEW_BANNER)
    obj = await storage.put(c, tx, data, filename=f"{row['reference']}.pdf", purpose="contract", uploaded_by=p.user_id,
                            allowed=PDF_ONLY)
    await tx.execute(
        "UPDATE contracts SET status = 'ready', rendered = %(r)s, rendered_sha256 = %(rs)s, pdf_object_id = %(o)s, "
        " pdf_sha256 = decode(%(h)s, 'hex'), generated_at = now(), linter_status = %(ls)s, lint_block_count = 0, "
        " linter_findings = %(lf)s, linter_version = %(lv)s, verification_status = %(vs)s "
        "WHERE org_id = app.current_org() AND id = %(i)s",
        {"r": J(rendered), "rs": T.rendered_sha256(rendered), "o": obj["id"], "h": obj["sha256"], "ls": report["status"],
         "lf": J(report["findings"]), "lv": LINTER_VERSION, "vs": "counsel_reviewed" if review else "unverified",
         "i": contract_id})
    await log_event(tx, contract_id, "finalised", detail={"pdf_sha256": obj["sha256"]})
    await tx.audit("contracts.finalised", "contract", contract_id, {"pdf_sha256": obj["sha256"],
                                                                    "review_status": "counsel_reviewed" if review else "unverified"})
    return await get_contract(tx, contract_id)


async def file_of(c: Container, tx: Tx, contract_id: uuid.UUID, which: str) -> tuple[bytes, str]:
    row = await load(tx, contract_id)
    object_id = row["pdf_object_id"] if which == "pdf" else row["certificate_object_id"]
    if object_id is None:
        raise NotFound("That file has not been generated yet.", code="file_not_ready")
    data, _ = await storage.get(c, tx, object_id)
    expected = row["pdf_sha256"] if which == "pdf" else row["certificate_sha256"]
    if hashlib.sha256(data).hexdigest() != expected:
        raise AppError("Stored file failed its integrity check.", code="integrity_error", status=500)
    return data, f"{row['reference']}{'' if which == 'pdf' else '-certificate'}.pdf"


async def send(c: Container, tx: Tx, p: Principal, contract_id: uuid.UUID, body: SendIn) -> dict[str, Any]:
    from koshai.modules.contracts import esign

    row = await load(tx, contract_id, lock=True)
    r = await resolve_template(tx, row["template_key"], row["template_version"])
    rendered, report = await evaluate(tx, r, row["variables"], row["additional_clauses"])
    if report["blocks"]:
        raise _blocked(report)
    if row["status"] != "ready":
        raise Conflict("Finalise the contract before sending it.", code="invalid_status")
    if T.rendered_sha256(rendered) != row["rendered_sha256"]:
        raise Conflict("The document changed after its PDF was generated. Finalise it again.", code="document_changed")
    if not row["counterparty_email"]:
        raise Invalid("Add the signer's email address before sending.", code="signer_email_required")
    await file_of(c, tx, contract_id, "pdf")  # the stored bytes still match the recorded hash
    provider = esign.provider(body.provider)
    provider.require_configured()
    expires = datetime.now(UTC) + timedelta(days=(await get_settings(tx))["signing_link_days"])
    await tx.execute(
        "UPDATE contracts SET status = 'sent', esign_provider = %(pr)s, sent_at = now(), sent_by = %(u)s, expires_at = %(e)s "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"pr": provider.name, "u": p.user_id, "e": expires, "i": contract_id})
    await provider.start(c, tx, row, expires_at=expires, sender=p)
    await log_event(tx, contract_id, "sent", detail={"provider": provider.name})
    await tx.audit("contracts.sent", "contract", contract_id, {"provider": provider.name, "pdf_sha256": row["pdf_sha256"],
                                                               "expires_at": expires.isoformat()})
    await tx.emit("contract.sent", {"contract_id": str(contract_id)})
    return await get_contract(tx, contract_id)


async def _close_requests(tx: Tx, contract_id: uuid.UUID, status: str) -> None:
    await tx.execute(
        "UPDATE contract_signing_requests SET status = %(s)s, closed_at = now(), grant_hash = NULL "
        "WHERE org_id = app.current_org() AND contract_id = %(c)s AND status = 'active'", {"s": status, "c": contract_id})
    await tx.execute(
        "UPDATE contract_signing_otps o SET consumed_at = now() FROM contract_signing_requests r "
        "WHERE o.org_id = app.current_org() AND r.org_id = o.org_id AND r.id = o.request_id AND r.contract_id = %(c)s "
        "AND o.consumed_at IS NULL", {"c": contract_id})


async def withdraw(tx: Tx, p: Principal, contract_id: uuid.UUID, body: WithdrawIn) -> dict[str, Any]:
    row = await load(tx, contract_id, lock=True)
    if row["status"] not in ("draft", "ready", *OPEN_STATUSES):
        raise Conflict(f"A {row['status']} contract cannot be withdrawn.", code="invalid_status")
    await _close_requests(tx, contract_id, "cancelled")
    await tx.execute("UPDATE contracts SET status = 'withdrawn', closed_at = now(), close_reason = %(r)s "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"r": body.reason, "i": contract_id})
    await log_event(tx, contract_id, "withdrawn")
    await tx.audit("contracts.withdrawn", "contract", contract_id, {"from": row["status"]})
    await tx.emit("contract.withdrawn", {"contract_id": str(contract_id)})
    return await get_contract(tx, contract_id)


async def expire(tx: Tx, row: dict[str, Any]) -> None:
    """Mark one overdue contract expired (caller holds the row lock)."""
    await _close_requests(tx, row["id"], "expired")
    await tx.execute("UPDATE contracts SET status = 'expired', closed_at = now(), close_reason = 'Signing link expired' "
                     "WHERE org_id = app.current_org() AND id = %(i)s", {"i": row["id"]})
    await log_event(tx, row["id"], "expired")
    await tx.audit("contracts.expired", "contract", row["id"], {})
    await tx.emit("contract.expired", {"contract_id": str(row["id"])})
    await notify(tx, row["sent_by"], row, "contract.expired", f"Signing link expired: {row['title']}", severity="warning")


async def expire_due(tx: Tx) -> int:
    rows = await tx.fetch_all(
        f"SELECT {_COLS} FROM contracts c WHERE c.org_id = app.current_org() AND c.status IN ('sent', 'viewed') "  # noqa: S608
        "AND c.expires_at <= now() FOR UPDATE SKIP LOCKED")
    for row in rows:
        await expire(tx, row)
    return len(rows)


async def verify_hash(tx: Tx, sha256_hex: str) -> dict[str, Any]:
    """Does this SHA-256 belong to a signed contract (or its certificate) of this workspace?"""
    row = await tx.fetch_one(
        "SELECT c.id, c.reference, c.title, c.status, c.counterparty_name, c.signed_at, c.certificate_id, "
        "       (c.pdf_sha256 = decode(%(h)s, 'hex')) AS is_document "
        "FROM contracts c WHERE c.org_id = app.current_org() "
        "AND (c.pdf_sha256 = decode(%(h)s, 'hex') OR c.certificate_sha256 = decode(%(h)s, 'hex')) "
        "ORDER BY (c.status = 'signed') DESC, c.created_at DESC LIMIT 1", {"h": sha256_hex})
    out: dict[str, Any] = {"sha256": sha256_hex, "match": False, "matched_as": None, "contract": None}
    if row is None:
        out["detail"] = ("No signed contract in this workspace has this fingerprint. The file was changed after signing, "
                         "or it was never issued here.")
    elif row["status"] != "signed":
        out["contract"] = {k: row[k] for k in ("id", "reference", "title", "status")}
        out["detail"] = f"This is a contract PDF issued here, but it has not been signed (status: {row['status']})."
    else:
        out.update(match=True, matched_as="signed_document" if row["is_document"] else "completion_certificate",
                   contract={k: row[k] for k in ("id", "reference", "title", "status", "counterparty_name", "signed_at",
                                                 "certificate_id")},
                   detail="This file is byte-for-byte the document that was signed." if row["is_document"]
                   else "This file is the completion certificate issued for a signed contract.")
    await tx.audit("contracts.document_verified", "contract", row["id"] if row else None,
                   {"sha256": sha256_hex, "match": out["match"]})
    return out
