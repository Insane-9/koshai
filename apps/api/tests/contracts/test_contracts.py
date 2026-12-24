"""Contracts: the Section 27 clause linter, locked templates, lifecycle, and e-signing.

Legal ground rules under test (Indian Contract Act 1872 s.27; bonded-labour prohibition):
  * forced-retention bonds, post-employment non-competes, forfeitures and interest-bearing
    advances are BLOCKED — and a blocked document cannot leave the building by any path;
  * confidentiality, in-employment exclusivity, ordinary notice and proportionate recovery of an
    actual documented cost are ALLOWED.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import date, timedelta
from typing import Any

import pytest

from koshai.modules.contracts.linter import lint_text
from tests.contracts.corpus import LAWFUL, UNLAWFUL, WARN_ONLY
from tests.helpers import API

TODAY = date.today()


# ---- the linter, against the regression corpus -------------------------------------------------------------------


@pytest.mark.adversarial
@pytest.mark.parametrize(("rule_id", "text"), UNLAWFUL, ids=[f"{r}-{i}" for i, (r, _) in enumerate(UNLAWFUL)])
def test_every_unlawful_clause_is_blocked(rule_id: str, text: str) -> None:
    report = lint_text(text)
    blocking = {f["rule_id"] for f in report["findings"] if f["severity"] == "block"}
    assert report["status"] == "blocked", f"not blocked: {text!r} -> {report['findings']}"
    assert rule_id in blocking, f"expected {rule_id}, got {sorted(blocking)} for {text!r}"


@pytest.mark.adversarial
@pytest.mark.parametrize("text", LAWFUL, ids=[f"lawful-{i}" for i in range(len(LAWFUL))])
def test_no_lawful_clause_is_blocked(text: str) -> None:
    report = lint_text(text)
    blocks = [f for f in report["findings"] if f["severity"] == "block"]
    assert not blocks, f"wrongly blocked: {text!r} -> {blocks}"


@pytest.mark.parametrize(("rule_id", "text"), WARN_ONLY, ids=[f"{r}-{i}" for i, (r, _) in enumerate(WARN_ONLY)])
def test_counsel_judgement_clauses_warn_but_never_block(rule_id: str, text: str) -> None:
    report = lint_text(text)
    assert report["blocks"] == 0, report["findings"]
    assert rule_id in {f["rule_id"] for f in report["findings"]}, report["findings"]


def test_corpus_is_large_enough_to_mean_something() -> None:
    assert len(UNLAWFUL) >= 50 and len(LAWFUL) >= 30


def test_findings_explain_themselves() -> None:
    finding = lint_text("The Employee cannot leave the company before 24 months of service.")["findings"][0]
    for key in ("rule_id", "severity", "title", "excerpt", "explanation", "legal_basis", "remedy"):
        assert finding[key], key
    assert "27" in finding["legal_basis"]


# ---- helpers ------------------------------------------------------------------------------------------------------


def offer_body(email: str, **extra: Any) -> dict[str, Any]:
    return {
        "template_key": "offer_letter",
        "counterparty_name": "Asha Rao",
        "counterparty_email": email,
        "variables": {
            "designation": "Product Engineer", "work_location": "Bengaluru",
            "joining_date": (TODAY + timedelta(days=30)).isoformat(), "ctc_annual_minor": 18_00_000_00,
            "probation_months": 6, "notice_period_days": 30,
            "offer_valid_until": (TODAY + timedelta(days=14)).isoformat(),
        },
        **extra,
    }


def last_mail(container: Any, to: str) -> Any:
    mails = [m for m in container.mailer.outbox if m.to == to]
    assert mails, f"no mail to {to}"
    return mails[-1]


def link_token(container: Any, to: str) -> str:
    match = re.search(r"/sign#t=([A-Za-z0-9_-]+)", last_mail(container, to).body)
    assert match, "signing link not found in the email"
    return match.group(1)


def otp_code(container: Any, to: str) -> str:
    match = re.search(r"one-time code is (\d{6})", last_mail(container, to).body)
    assert match, "OTP not found in the email"
    return match.group(1)


async def sent_contract(founder: Any, container: Any, email: str) -> tuple[dict[str, Any], str]:
    draft = await founder.ok("post", "/contracts", offer_body(email), status=201)
    assert draft["status"] == "draft" and draft["lint"]["blocks"] == 0, draft["lint"]
    ready = await founder.ok("post", f"/contracts/{draft['id']}/finalize")
    assert ready["status"] == "ready" and len(ready["pdf_sha256"]) == 64
    sent = await founder.ok("post", f"/contracts/{draft['id']}/send", {"provider": "internal_otp"})
    assert sent["status"] == "sent"
    return sent, link_token(container, email)


class Signer:
    """The candidate: no account, no cookies — only the token from the emailed link."""

    def __init__(self, world: Any, token: str) -> None:
        self.client = world.client()
        self.headers = {"X-Signing-Token": token}

    async def get(self, path: str) -> Any:
        return await self.client.get(f"{API}/sign{path}", headers=self.headers)

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        return await self.client.post(f"{API}/sign{path}", json=body, headers=self.headers)


def email_for(tag: str) -> str:
    return f"{tag}-{uuid.uuid4().hex[:8]}@example.com"


# ---- the full lifecycle ----------------------------------------------------------------------------------------------


async def test_offer_letter_end_to_end_with_email_otp_signature(world, container) -> None:
    founder = await world.founder()
    email = email_for("asha")
    contract, token = await sent_contract(founder, container, email)
    assert contract["review_banner"] and contract["verification_status"] == "unverified"

    # The stored PDF is exactly what was hashed.
    pdf = await founder.get(f"/contracts/{contract['id']}/pdf")
    assert pdf.status_code == 200 and pdf.headers["content-type"] == "application/pdf"
    assert hashlib.sha256(pdf.content).hexdigest() == contract["pdf_sha256"]

    signer = Signer(world, token)
    session = await signer.get("/session")
    assert session.status_code == 200, session.text
    view = session.json()
    assert view["signer_name"] == "Asha Rao" and view["document_sha256"] == contract["pdf_sha256"]
    assert view["review_banner"] and view["clauses"]
    assert (await founder.ok("get", f"/contracts/{contract['id']}"))["status"] == "viewed"
    document = await signer.get("/document")
    assert hashlib.sha256(document.content).hexdigest() == contract["pdf_sha256"]

    # Signing is impossible before the email is confirmed with a code.
    early = await signer.post("/complete", {"grant": "x" * 43, "typed_name": "Asha Rao", "consent": True})
    assert early.status_code == 403 and early.json()["error"]["code"] == "otp_required"

    assert (await signer.post("/otp", {"email": email.upper()})).status_code == 200  # case-insensitive match
    verified = (await signer.post("/verify", {"code": otp_code(container, email)})).json()
    grant = verified["grant"]

    no_consent = await signer.post("/complete", {"grant": grant, "typed_name": "Asha Rao", "consent": False})
    assert no_consent.json()["error"]["code"] == "consent_required"
    wrong_name = await signer.post("/complete", {"grant": grant, "typed_name": "Someone Else", "consent": True})
    assert wrong_name.json()["error"]["code"] == "name_mismatch"

    done = await signer.post("/complete", {"grant": grant, "typed_name": "  asha   rao ", "consent": True})
    assert done.status_code == 200, done.text
    result = done.json()
    assert result["status"] == "signed" and result["certificate_id"].startswith("KC-")
    assert result["document_sha256"] == contract["pdf_sha256"]

    signed = await founder.ok("get", f"/contracts/{contract['id']}")
    assert signed["status"] == "signed" and signed["signature"]["signer_email"] == email
    assert [e["kind"] for e in signed["events"]][-1] == "signed"
    assert "You signed" in last_mail(container, email).subject

    # The link is spent.
    again = await signer.get("/session")
    assert again.status_code == 410 and again.json()["error"]["code"] == "link_used"

    # Verification: the original verifies, a single changed byte does not, the certificate is recognised.
    files = {"file": ("offer.pdf", pdf.content, "application/pdf")}
    ok = (await founder.client.post(f"{API}/contracts/verify", files=files, headers={"X-CSRF-Token": founder.csrf})).json()
    assert ok["match"] is True and ok["matched_as"] == "signed_document"
    tampered = pdf.content[:-20] + b"%% edited %%" + pdf.content[-8:]
    bad = (await founder.client.post(f"{API}/contracts/verify", files={"file": ("x.pdf", tampered, "application/pdf")},
                                     headers={"X-CSRF-Token": founder.csrf})).json()
    assert bad["match"] is False
    cert = await founder.get(f"/contracts/{contract['id']}/certificate")
    assert cert.status_code == 200 and hashlib.sha256(cert.content).hexdigest() == signed["certificate_sha256"]
    as_cert = (await founder.client.post(f"{API}/contracts/verify", files={"file": ("c.pdf", cert.content, "application/pdf")},
                                         headers={"X-CSRF-Token": founder.csrf})).json()
    assert as_cert["matched_as"] == "completion_certificate"

    # A signed contract is frozen, even for the table owner.
    with pytest.raises(Exception, match="no longer be changed"):
        world.sql("UPDATE contracts SET title = 'edited' WHERE id = %s", (contract["id"],))


@pytest.mark.security
async def test_signing_secrets_are_never_stored_in_plaintext(world, container) -> None:
    founder = await world.founder()
    email = email_for("plain")
    contract, token = await sent_contract(founder, container, email)
    signer = Signer(world, token)
    await signer.get("/session")
    await signer.post("/otp", {"email": email})
    code = otp_code(container, email)
    dump = json.dumps([
        world.sql("SELECT row_to_json(r)::text FROM contract_signing_requests r WHERE contract_id = %s", (contract["id"],)),
        world.sql("SELECT row_to_json(o)::text FROM contract_signing_otps o JOIN contract_signing_requests r ON r.id = o.request_id "
                  "WHERE r.contract_id = %s", (contract["id"],)),
        world.sql("SELECT detail::text FROM audit_log WHERE org_id = %s", (founder.org_id,)),
        world.sql("SELECT detail::text FROM contract_events WHERE contract_id = %s", (contract["id"],)),
    ], default=str)
    assert token not in dump
    assert f'"{code}"' not in dump and f":{code}" not in dump


async def test_wrong_email_is_refused_generically_and_logged(world, container) -> None:
    founder = await world.founder()
    email = email_for("mismatch")
    contract, token = await sent_contract(founder, container, email)
    signer = Signer(world, token)
    r = await signer.post("/otp", {"email": "attacker@example.com"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "signer_not_verified"
    assert "attacker" not in r.text
    assert not [m for m in container.mailer.outbox if m.to == "attacker@example.com"]
    kinds = [row[0] for row in world.sql("SELECT kind FROM security_events WHERE org_id = %s", (founder.org_id,))]
    assert "esign_email_mismatch" in kinds
    assert (await founder.ok("get", f"/contracts/{contract['id']}"))["events"][-1]["kind"] == "email_mismatch"


async def test_five_wrong_codes_lock_the_code_and_a_replayed_code_is_refused(world, container) -> None:
    founder = await world.founder()
    email = email_for("brute")
    _, token = await sent_contract(founder, container, email)
    signer = Signer(world, token)
    await signer.post("/otp", {"email": email})
    code = otp_code(container, email)
    wrong = "000000" if code != "000000" else "111111"
    for attempt in range(5):
        r = await signer.post("/verify", {"code": wrong})
        assert r.json()["error"]["code"] == "otp_invalid", attempt
    locked = await signer.post("/verify", {"code": code})
    assert locked.json()["error"]["code"] == "otp_locked", "the right code must not work after five wrong ones"

    # A fresh code works once; the same code a second time does not.
    await signer.post("/otp", {"email": email})
    fresh = otp_code(container, email)
    assert (await signer.post("/verify", {"code": fresh})).status_code == 200
    replay = await signer.post("/verify", {"code": fresh})
    assert replay.json()["error"]["code"] == "otp_invalid"


async def test_expired_and_withdrawn_links_cannot_be_used(world, container) -> None:
    founder = await world.founder()
    email = email_for("expiry")
    contract, token = await sent_contract(founder, container, email)
    world.sql("UPDATE contract_signing_requests SET expires_at = now() - interval '1 minute' WHERE contract_id = %s",
              (contract["id"],))
    r = await Signer(world, token).get("/session")
    assert r.status_code == 410 and r.json()["error"]["code"] == "link_expired"
    assert (await founder.ok("get", f"/contracts/{contract['id']}"))["status"] == "expired"

    email2 = email_for("withdrawn")
    contract2, token2 = await sent_contract(founder, container, email2)
    signer = Signer(world, token2)
    await signer.post("/otp", {"email": email2})
    grant = (await signer.post("/verify", {"code": otp_code(container, email2)})).json()["grant"]
    await founder.ok("post", f"/contracts/{contract2['id']}/withdraw", {"reason": "Role closed"})
    late = await signer.post("/complete", {"grant": grant, "typed_name": "Asha Rao", "consent": True})
    assert late.status_code == 410 and late.json()["error"]["code"] == "link_withdrawn"

    garbage = await Signer(world, "not-a-real-token-" + "x" * 30).get("/session")
    assert garbage.status_code == 404 and garbage.json()["error"]["code"] == "link_invalid"
    missing = await world.client().get(f"{API}/sign/session")
    assert missing.status_code == 404


async def test_signer_can_decline_with_a_reason(world, container) -> None:
    founder = await world.founder()
    email = email_for("decline")
    contract, token = await sent_contract(founder, container, email)
    signer = Signer(world, token)
    await signer.post("/otp", {"email": email})
    grant = (await signer.post("/verify", {"code": otp_code(container, email)})).json()["grant"]
    r = await signer.post("/decline", {"grant": grant, "reason": "Accepted another offer"})
    assert r.status_code == 200 and r.json()["status"] == "declined"
    detail = await founder.ok("get", f"/contracts/{contract['id']}")
    assert detail["status"] == "declined" and detail["close_reason"] == "Accepted another offer"


# ---- a blocked document cannot leave, by any path ------------------------------------------------------------------


@pytest.mark.adversarial
async def test_a_blocked_clause_cannot_be_finalised_sent_or_smuggled_out(world, container) -> None:
    founder = await world.founder()
    email = email_for("blocked")
    bond = {"title": "Retention", "text": "The Employee shall not resign from the services of the Company within the first eighteen months."}
    draft = await founder.ok("post", "/contracts", offer_body(email, additional_clauses=[bond]), status=201)
    assert draft["linter_status"] == "blocked" and draft["lint"]["blocks"] >= 1

    for path in (f"/contracts/{draft['id']}/finalize", f"/contracts/{draft['id']}/submit"):
        r = await founder.post(path)
        assert r.status_code == 422 and r.json()["error"]["code"] == "contract_clause_blocked", path
    r = await founder.post(f"/contracts/{draft['id']}/send", {"provider": "internal_otp"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "contract_clause_blocked"

    # Forcing the status in the database does not work either: a check constraint refuses a "ready"
    # contract that still carries blocking findings, even with the transition trigger switched off.
    world.sql("ALTER TABLE contracts DISABLE TRIGGER contracts_guard")
    try:
        with pytest.raises(Exception, match="contracts_clean_before_signature"):
            world.sql("UPDATE contracts SET status = 'ready' WHERE id = %s", (draft["id"],))
    finally:
        world.sql("ALTER TABLE contracts ENABLE TRIGGER contracts_guard")
    assert not [m for m in container.mailer.outbox if m.to == email]

    # Fixing the document is the only way forward.
    fixed = await founder.ok("patch", f"/contracts/{draft['id']}", {"additional_clauses": []})
    assert fixed["status"] == "draft" and fixed["lint"]["blocks"] == 0
    assert (await founder.ok("post", f"/contracts/{draft['id']}/finalize"))["status"] == "ready"


async def test_editing_after_finalise_discards_the_pdf_and_skipping_states_is_refused(world, container) -> None:
    founder = await world.founder()
    draft = await founder.ok("post", "/contracts", offer_body(email_for("edit")), status=201)
    early = await founder.post(f"/contracts/{draft['id']}/send", {"provider": "internal_otp"})
    assert early.status_code == 409 and early.json()["error"]["code"] == "invalid_status"
    ready = await founder.ok("post", f"/contracts/{draft['id']}/finalize")
    edited = await founder.ok("patch", f"/contracts/{draft['id']}", {"variables": {"designation": "Staff Engineer"}})
    assert edited["status"] == "draft" and edited["pdf_sha256"] is None
    again = await founder.ok("post", f"/contracts/{draft['id']}/finalize")
    assert again["pdf_sha256"] != ready["pdf_sha256"]
    with pytest.raises(Exception, match="cannot move"):
        world.sql("UPDATE contracts SET status = 'signed' WHERE id = %s", (draft["id"],))


async def test_signer_email_is_required_before_sending(world) -> None:
    founder = await world.founder()
    body = offer_body("x@example.com")
    body.pop("counterparty_email")
    draft = await founder.ok("post", "/contracts", body, status=201)
    await founder.ok("post", f"/contracts/{draft['id']}/finalize")
    r = await founder.post(f"/contracts/{draft['id']}/send", {"provider": "internal_otp"})
    assert r.json()["error"]["code"] == "signer_email_required"


# ---- templates and locked clauses -----------------------------------------------------------------------------------


async def test_shipped_templates_are_unverified_and_their_clauses_locked(world) -> None:
    founder = await world.founder()
    listing = await founder.ok("get", "/contracts/templates")
    keys = {t["key"] for t in listing["items"]}
    assert {"offer_letter", "employment_contract_permanent", "employment_contract_fixed_term", "salary_advance_addendum",
            "cost_recovery_agreement", "nda"} <= keys
    assert all(t["verification_status"] == "unverified" and t["review_banner"] for t in listing["items"])

    offer = await founder.ok("get", "/contracts/templates/offer_letter")
    assert offer["variables"] and all(len(c["sha256"]) == 64 for c in offer["clauses"])
    r = await founder.patch("/contracts/templates/offer_letter/clauses/offer", {"text": "We may change anything we like here."})
    assert r.status_code == 409 and r.json()["error"]["code"] == "clause_locked"


async def test_custom_template_clauses_are_linted_and_used_versions_are_immutable(world, container) -> None:
    founder = await world.founder()
    clone = await founder.ok("post", "/contracts/templates/offer_letter/clone", {"key": "our_offer", "title": "Our offer"}, status=201)
    assert clone["origin"] == "custom" and clone["version"] == 1

    locked = await founder.patch("/contracts/templates/our_offer/clauses/offer", {"text": "Replaced wording that is long enough."})
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "clause_locked"
    bad = await founder.post("/contracts/templates/our_offer/clauses",
                             {"title": "Bond", "text": "Employee 2 saal se pehle naukri nahi chhod sakta."})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "contract_clause_blocked"
    added = await founder.ok("post", "/contracts/templates/our_offer/clauses",
                             {"title": "Hybrid work", "text": "The Employee may work from home up to two days a week."}, status=201)
    assert added["version"] == 1, "an unused version is edited in place"
    custom_id = next(c["id"] for c in added["clauses"] if c["kind"] == "custom")

    body = offer_body(email_for("custom"), template_key="our_offer")
    await founder.ok("post", "/contracts", body, status=201)
    edited = await founder.ok("patch", f"/contracts/templates/our_offer/clauses/{custom_id}",
                              {"text": "The Employee may work from home up to three days a week."})
    assert edited["version"] == 2, "a used version is never changed; edits create a new version"
    with pytest.raises(Exception, match="immutable"):
        world.sql("UPDATE contract_template_versions SET clauses = '[]' WHERE version = 1 AND template_id = "
                  "(SELECT id FROM contract_templates WHERE org_id = %s AND key = 'our_offer')", (founder.org_id,))


async def test_counsel_review_needs_step_up_and_clears_the_banner(world) -> None:
    founder = await world.founder()
    review = {"reviewer_name": "Adv. Meera Iyer", "reviewer_enrolment_no": "KAR/1234/2010", "reviewed_on": TODAY.isoformat(),
              "note": "Reviewed for Karnataka."}
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (founder.user_id,))
    r = await founder.post("/contracts/templates/nda/versions/1/review", review)
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    reviewed = await founder.ok("post", "/contracts/templates/nda/versions/1/review", review, status=201)
    assert reviewed["verification_status"] == "counsel_reviewed" and reviewed["review_banner"] is None
    other = await world.founder("Other Co")
    assert (await other.ok("get", "/contracts/templates/nda"))["verification_status"] == "unverified", \
        "a review is recorded per workspace"


# ---- cost recovery and salary advances -------------------------------------------------------------------------------


def recovery_body(**overrides: Any) -> dict[str, Any]:
    variables = {"cost_category": "relocation", "cost_description": "Relocation from Pune to Bengaluru",
                 "documented_amount_minor": 1_50_000_00, "supporting_document_ref": "INV-2026-0042",
                 "recovery_cap_minor": 1_50_000_00, "amortisation_months": 12,
                 "disbursement_date": (TODAY - timedelta(days=10)).isoformat()}
    variables.update(overrides)
    return {"template_key": "cost_recovery_agreement", "counterparty_name": "Ravi Kumar",
            "counterparty_email": email_for("ravi"), "variables": {k: v for k, v in variables.items() if v is not None}}


@pytest.mark.parametrize(("override", "rule_id"), [
    ({"recovery_cap_minor": 2_00_000_00}, "KSH-REC-010"),
    ({"supporting_document_ref": None}, "KSH-DOC-001"),
    ({"amortisation_months": None}, "KSH-DOC-001"),
])
async def test_recovery_must_be_capped_documented_and_amortised(world, override: dict[str, Any], rule_id: str) -> None:
    founder = await world.founder()
    draft = await founder.ok("post", "/contracts", recovery_body(**override), status=201)
    assert draft["lint"]["blocks"] >= 1
    assert rule_id in {f["rule_id"] for f in draft["lint"]["findings"] if f["severity"] == "block"}, draft["lint"]["findings"]
    r = await founder.post(f"/contracts/{draft['id']}/finalize")
    assert r.json()["error"]["code"] == "contract_clause_blocked"


async def test_lawful_recovery_and_interest_free_advance_go_through(world) -> None:
    founder = await world.founder()
    recovery = await founder.ok("post", "/contracts", recovery_body(), status=201)
    assert recovery["lint"]["blocks"] == 0, recovery["lint"]["findings"]
    assert (await founder.ok("post", f"/contracts/{recovery['id']}/finalize"))["status"] == "ready"

    advance = await founder.ok("post", "/contracts", {
        "template_key": "salary_advance_addendum", "counterparty_name": "Ravi Kumar", "counterparty_email": email_for("adv"),
        "variables": {"advance_amount_minor": 50_000_00, "disbursement_date": TODAY.isoformat(), "instalments": 3,
                      "first_deduction_month": (TODAY.replace(day=1) + timedelta(days=32)).replace(day=1).isoformat()}}, status=201)
    assert advance["lint"]["blocks"] == 0, advance["lint"]["findings"]
    interest = await founder.post("/contracts/lint", {"body": "The salary advance shall carry interest at 12% per annum.",
                                                       "category": "salary_advance"})
    assert interest.json()["status"] == "blocked"


@pytest.mark.security
async def test_aadhaar_numbers_are_never_accepted(world) -> None:
    founder = await world.founder()
    body = offer_body(email_for("aadhaar"), additional_clauses=[
        {"title": "Identity", "text": "Employee Aadhaar number 2345 6789 0124 is recorded for verification."}])
    r = await founder.post("/contracts", body)
    assert r.status_code == 422, r.text
    assert not world.sql("SELECT 1 FROM contracts WHERE additional_clauses::text LIKE '%%2345%%'")


# ---- Aadhaar eSign Service Provider boundary -------------------------------------------------------------------------


async def test_aadhaar_esp_fails_closed_until_configured(world) -> None:
    founder = await world.founder()
    r = await founder.post("/contracts", offer_body(email_for("esp"), esign_provider="aadhaar_esp"))
    assert r.status_code == 503 and r.json()["error"]["code"] == "esign_not_configured"
    hook = await world.client().post(f"{API}/hooks/esign/aadhaar-esp", content=b"{}")
    assert hook.status_code == 503


@pytest.fixture
def esp(monkeypatch):
    """A configured ESP with a fake vendor transport (no network)."""
    from koshai.modules.contracts import esign

    secret = "s" * 40
    for key, value in {"BASE_URL": "https://esp.example", "CLIENT_ID": "koshai-test", "API_KEY": "k" * 32,
                       "WEBHOOK_SECRET": secret}.items():
        monkeypatch.setenv(f"KOSHAI_ESIGN_AADHAAR_ESP_{key}", value)
    esign.esign_settings.cache_clear()
    started: list[dict[str, Any]] = []

    class FakeTransport:
        async def initiate(self, **kw: Any) -> Any:
            started.append(kw)
            return esign.EspSession(provider_ref=f"TXN-{len(started)}", signing_url="https://esp.example/sign/abc")

    esign.register_esp_transport(FakeTransport())
    yield {"secret": secret, "started": started, "sign": esign.sign_callback}
    esign.register_esp_transport(None)
    monkeypatch.undo()
    esign.esign_settings.cache_clear()


async def test_esp_callback_is_authenticated_windowed_and_idempotent(world, container, esp) -> None:
    founder = await world.founder()
    draft = await founder.ok("post", "/contracts", offer_body(email_for("espok")), status=201)
    ready = await founder.ok("post", f"/contracts/{draft['id']}/finalize")
    await founder.ok("post", f"/contracts/{draft['id']}/send", {"provider": "aadhaar_esp"})
    reference = esp["started"][-1]["reference"]
    hook = world.client()

    def post(payload: dict[str, Any], *, ts: int | None = None, secret: str | None = None) -> Any:
        body = json.dumps(payload).encode()
        stamp = ts if ts is not None else int(time.time())
        signature = esp["sign"](secret or esp["secret"], stamp, body)
        return hook.post(f"{API}/hooks/esign/aadhaar-esp", content=body,
                         headers={"X-ESP-Timestamp": str(stamp), "X-ESP-Signature": signature, "Content-Type": "application/json"})

    event = {"event_id": "evt-0001-signed", "reference": reference, "status": "signed",
             "document_sha256": ready["pdf_sha256"], "signer_name": "Asha Rao", "provider_transaction_id": "TXN-1"}
    forged = await post(event, secret="w" * 40)
    assert forged.status_code == 401 and forged.json()["error"]["code"] == "callback_signature"
    stale = await post(event, ts=int(time.time()) - 3600)
    assert stale.status_code == 401 and stale.json()["error"]["code"] == "callback_stale"
    assert (await founder.ok("get", f"/contracts/{draft['id']}"))["status"] == "sent"

    first = await post(event)
    assert first.status_code == 200 and first.json()["status"] == "signed"
    duplicate = await post(event)
    assert duplicate.json()["status"] == "duplicate"
    detail = await founder.ok("get", f"/contracts/{draft['id']}")
    assert detail["status"] == "signed" and detail["signature"]["provider"] == "aadhaar_esp"
    assert world.sql("SELECT count(*) FROM contract_signatures WHERE contract_id = %s", (draft["id"],))[0][0] == 1

    with_aadhaar = {**event, "event_id": "evt-0002-aadhaar", "signer_name": "Asha 2345 6789 0124"}
    assert (await post(with_aadhaar)).status_code == 422


# ---- isolation and roles ------------------------------------------------------------------------------------------------


@pytest.mark.security
async def test_other_workspaces_and_restricted_roles_cannot_reach_contracts(world, container) -> None:
    founder = await world.founder()
    email = email_for("iso")
    contract, _ = await sent_contract(founder, container, email)
    pdf = await founder.get(f"/contracts/{contract['id']}/pdf")

    rival = await world.founder("Rival Co")
    for path in (f"/contracts/{contract['id']}", f"/contracts/{contract['id']}/pdf"):
        assert (await rival.get(path)).status_code == 404, path
    assert (await rival.post(f"/contracts/{contract['id']}/withdraw", {})).status_code == 404
    assert (await rival.ok("get", "/contracts"))["total"] == 0
    probe = (await rival.client.post(f"{API}/contracts/verify", files={"file": ("x.pdf", pdf.content, "application/pdf")},
                                     headers={"X-CSRF-Token": rival.csrf})).json()
    assert probe["match"] is False and probe["contract"] is None

    auditor = await world.member(founder, "auditor", "Anita Auditor")
    assert (await auditor.ok("get", "/contracts"))["total"] == 1
    assert (await auditor.post("/contracts", offer_body(email_for("aud")))).status_code == 403
    employee = await world.member(founder, "employee", "Esha Employee")
    assert (await employee.get("/contracts")).status_code == 403
