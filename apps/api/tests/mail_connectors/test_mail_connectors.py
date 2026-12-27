"""Mail: signed relay intake, privacy gate (no trace), BEC checks, attachments, IMAP, providers."""

from __future__ import annotations

import time
import uuid

import pytest

from koshai import worker
from koshai.modules.mail import mime, privacy_gate, providers
from tests.mail_connectors.support import (
    EICAR,
    TINY_PDF,
    build_mail,
    relay_mailbox,
    rows_containing,
    send_relay,
)

pytestmark = pytest.mark.asyncio


# --- pure units -------------------------------------------------------------------------
async def test_authentication_results_trusts_only_the_receiving_server() -> None:
    forged = "evil.example; spf=pass smtp.mailfrom=bank.example; dkim=pass header.d=bank.example; dmarc=pass"
    real = "mx.koshai.example; spf=fail (sender not allowed) smtp.mailfrom=bank.example; dkim=none; dmarc=fail"
    # The receiving server prepends its header, so it is the topmost one.
    top = mime.parse_auth_results([real, forged])
    assert (top.spf, top.dkim, top.dmarc) == ("fail", "none", "fail")
    pinned = mime.parse_auth_results([forged, real], authserv_id="mx.koshai.example")
    assert (pinned.spf, pinned.dmarc) == ("fail", "fail")
    nothing = mime.parse_auth_results([forged], authserv_id="mx.koshai.example")
    assert (nothing.spf, nothing.dkim, nothing.dmarc) == ("none", "none", "none")
    dkim = mime.parse_auth_results(["mx.x; dkim=pass header.d=mail.vendor.example (good) ; spf=softfail"])
    assert dkim.dkim == "pass" and dkim.dkim_domains == ["mail.vendor.example"] and dkim.spf == "softfail"
    assert mime.aligned("mail.vendor.example", "vendor.example")


@pytest.mark.adversarial
async def test_lookalike_scoring() -> None:
    known = ["razorpay.com", "acmecloud.co.in"]
    assert privacy_gate.lookalike("razorpay.com", known).score == 0
    assert privacy_gate.lookalike("billing.razorpay.com", known).score == 0
    homoglyph = privacy_gate.lookalike("raz0rpay.com", known)
    assert homoglyph.score >= 90 and homoglyph.of == "razorpay.com"
    assert privacy_gate.lookalike("razorpay.co", known).score >= 80
    assert privacy_gate.lookalike("razorpay.com.payments-secure.io", known).score >= privacy_gate.LOOKALIKE_FLAG_SCORE
    assert privacy_gate.lookalike("acmec1oud.co.in", known).of == "acmecloud.co.in"
    assert privacy_gate.lookalike("rnicrosoft.com", ["microsoft.com"]).score >= 90
    assert privacy_gate.lookalike("example.org", known).score < privacy_gate.LOOKALIKE_FLAG_SCORE


async def test_rules_classifier_and_bank_change_detection() -> None:
    assert privacy_gate.classify("Tax invoice INV-1042", "Amount due ₹11,800 by 5 May").is_financial
    assert privacy_gate.classify("Your statement", "", attachment_names=["statement-april.pdf"]).is_financial
    personal = privacy_gate.classify("Dinner on Friday?", "Shall we meet at 8? Bring the kids.")
    assert not personal.is_financial and personal.category is None
    news = privacy_gate.classify("This week in tech", "Payment startups raised money. Pay attention!",
                                 list_unsubscribe=True)
    assert not news.is_financial
    change = privacy_gate.classify("Important", "Please note our bank details have changed. New IFSC below.")
    assert change.bank_change and change.category == "vendor_bank_change"


async def test_prism_second_opinion_is_used_when_available_and_cannot_hide_bank_changes() -> None:
    from koshai.ai.gateway import Decision

    class FakePrism:
        available = True

        def __init__(self, p_yes: float) -> None:
            self.p_yes = p_yes
            self.calls = 0

        async def decide(self, state, questions, *, images=None):  # type: ignore[no-untyped-def]
            self.calls += 1
            assert "UNTRUSTED email" in state
            return {"financial": Decision("noul", "true" if self.p_yes >= 0.5 else "false", max(self.p_yes, 1 - self.p_yes),
                                          {"true": self.p_yes, "false": 1 - self.p_yes})}

    borderline = privacy_gate.classify("Quick question", "Can you transfer the amount for the order?")
    yes = await privacy_gate.classify_with_model(FakePrism(0.9), "Quick question", "transfer the order", borderline)
    assert yes.is_financial and yes.classifier == "prism"
    no = await privacy_gate.classify_with_model(FakePrism(0.05), "Quick question", "transfer the order", borderline)
    assert not no.is_financial
    change = privacy_gate.classify("Update", "Our new bank account details are below.")
    prism = FakePrism(0.0)
    kept = await privacy_gate.classify_with_model(prism, "Update", "Our new bank account details are below.", change)
    assert kept.is_financial and kept.bank_change and prism.calls == 0


async def test_malformed_mime_is_refused_without_crashing() -> None:
    with pytest.raises(Exception) as err:
        mime.parse(b"\x00\x01 not an email at all")
    assert getattr(err.value, "code", "") == "invalid_mime"
    parsed = mime.parse(build_mail(sender="a@vendor.example", subject="Invoice", body="x",
                                   html="<p>Hello <script>alert(1)</script><b>invoice</b></p>"))
    assert "alert" not in parsed.body


# --- relay endpoint -----------------------------------------------------------------------
@pytest.mark.security
async def test_relay_rejects_forged_stale_missing_and_replayed(world) -> None:
    founder = await world.founder()
    mb = await relay_mailbox(founder)
    assert mb["inbound_secret"].startswith("mrs_") and "inbound_secret_enc" not in mb
    raw = build_mail(sender="billing@vendor.example", subject="Invoice 7", body="Tax invoice ₹500 due")

    forged = await send_relay(founder, mb, raw, signature="ab" * 32)
    assert forged.status_code == 403
    stale = await send_relay(founder, mb, raw, ts=int(time.time()) - 301)
    assert stale.status_code == 403 and stale.json()["error"]["code"] == "webhook_stale"
    missing = await founder.client.post("/api/v1/inbound/email", content=raw, headers={"X-Kosh-Mailbox": mb["id"]})
    assert missing.status_code == 403
    unknown = await send_relay(founder, {**mb, "id": str(uuid.uuid4())}, raw)
    assert unknown.status_code == 403
    # Nothing from the rejected attempts was parsed or stored.
    assert world.sql("SELECT count(*) FROM mail_messages WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'webhook_rejected'",
                     (founder.org_id,))[0][0] == 1

    ts = int(time.time())
    first = await send_relay(founder, mb, raw, ts=ts)
    assert first.status_code == 200, first.text
    assert first.json()["stored"] is True and first.json()["duplicate"] is False
    replay = await send_relay(founder, mb, raw, ts=ts)  # byte-identical signed request
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    resent = await send_relay(founder, mb, raw, ts=ts + 1)  # provider retry with a new signature
    assert resent.json()["duplicate"] is True
    assert world.sql("SELECT count(*) FROM mail_messages WHERE org_id = %s", (founder.org_id,))[0][0] == 1


@pytest.mark.security
async def test_personal_email_leaves_no_trace(world) -> None:
    founder = await world.founder()
    mb = await relay_mailbox(founder)
    marker_subject = f"Weekend plans {uuid.uuid4().hex[:12]}"
    marker_body = f"secretbody{uuid.uuid4().hex}"
    marker_sender = f"friend{uuid.uuid4().hex[:8]}"
    raw = build_mail(sender=f"{marker_sender}@example.com", subject=marker_subject,
                     body=f"Hi! Lunch on Sunday with the family? {marker_body}",
                     attachments=[("photo.png", "image/png", b"\x89PNG\r\n\x1a\n" + marker_body.encode())])
    res = await send_relay(founder, mb, raw)
    assert res.status_code == 200, res.text
    assert res.json() == {"accepted": True, "stored": False, "duplicate": False}
    # Manual .eml upload takes the same path.
    raw2 = build_mail(sender=f"{marker_sender}@example.com", subject=marker_subject + " again", body=marker_body)
    manual = await founder.ok("post", "/mail/ingest", {"mailbox_id": mb["id"], "mime": raw2.decode()})
    assert manual["stored"] is False

    for needle in (marker_subject, marker_body, marker_sender):
        assert rows_containing(world.admin_url, needle) == [], needle
    boxes = await founder.ok("get", "/mail/mailboxes")
    assert boxes["items"][0]["dropped_non_financial"] == 2
    assert (await founder.ok("get", "/mail/messages"))["total"] == 0
    assert world.sql("SELECT count(*) FROM stored_objects WHERE org_id = %s", (founder.org_id,))[0][0] == 0

    # Positive control: the scanner does find a financial message's subject once it is stored.
    control = f"Tax invoice {uuid.uuid4().hex[:12]}"
    await send_relay(founder, mb, build_mail(sender="billing@vendor.example", subject=control, body="Amount due ₹10"))
    assert "mail_messages.subject" in rows_containing(world.admin_url, control)


async def test_financial_mail_becomes_an_email_capture_draft(world) -> None:
    founder = await world.founder()
    mb = await relay_mailbox(founder)
    raw = build_mail(sender="accounts@acmecloud.example", subject="Tax invoice ACME/1042",
                     body="Dear customer, your invoice for cloud hosting: amount due ₹11,800. GSTIN 29ABCDE1234F1Z5.")
    res = await send_relay(founder, mb, raw)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "processed"
    msgs = await founder.ok("get", "/mail/messages")
    assert msgs["total"] == 1
    msg = msgs["items"][0]
    assert msg["classification"] == "invoice" and msg["sender_masked"] == "ac***@acmecloud.example"
    assert msg["bec_flagged"] is False and msg["capture_draft_id"]
    assert (msg["auth_spf"], msg["auth_dkim"], msg["auth_dmarc"]) == ("pass", "pass", "pass")
    source = world.sql("SELECT source FROM capture_drafts WHERE id = %s", (msg["capture_draft_id"],))
    assert source == [("email",)]
    audit = world.sql("SELECT action FROM audit_log WHERE org_id = %s AND action LIKE 'mail.%%' ORDER BY seq",
                      (founder.org_id,))
    assert [a[0] for a in audit] == ["mail.mailbox_added", "mail.message_received", "mail.message_processed"]
    # The message body is not kept on the mail row (it lives only in the capture draft for review).
    assert world.sql("SELECT count(*) FROM mail_messages WHERE subject LIKE '%%cloud hosting%%'")[0][0] == 0


@pytest.mark.security
async def test_eicar_attachment_is_quarantined_and_pdf_becomes_a_document_draft(world) -> None:
    founder = await world.founder()
    mb = await relay_mailbox(founder)
    raw = build_mail(sender="billing@vendor.example", subject="Invoice INV-88 attached",
                     body="Please find the invoice attached.",
                     attachments=[("INV-88.pdf", "application/pdf", TINY_PDF),
                                  ("readme.txt", "text/plain", EICAR),
                                  ("totally-a.pdf", "application/pdf", EICAR + b" padding")])
    res = await send_relay(founder, mb, raw)
    assert res.status_code == 200, res.text
    detail = await founder.ok("get", f"/mail/messages/{res.json()['message_id']}")
    by_name = {a["filename"]: a for a in detail["attachments"]}
    assert by_name["INV-88.pdf"]["status"] == "draft" and by_name["INV-88.pdf"]["capture_draft_id"]
    assert by_name["readme.txt"]["status"] == "quarantined"
    assert by_name["totally-a.pdf"]["status"] == "quarantined"
    assert any("EICAR" in r for r in by_name["readme.txt"]["reasons"])
    assert detail["quarantined_count"] == 2 and detail["status"] == "processed"
    assert detail["capture_draft_id"] == by_name["INV-88.pdf"]["capture_draft_id"]
    events = world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'upload_quarantined'",
                       (founder.org_id,))
    assert events[0][0] == 2
    # Quarantined bytes were discarded: only the clean PDF is in storage.
    objects = world.sql("SELECT purpose FROM stored_objects WHERE org_id = %s", (founder.org_id,))
    assert objects == [("capture_document",)]


@pytest.mark.adversarial
async def test_spoofed_lookalike_bank_change_is_quarantined_and_vendor_frozen(world) -> None:
    founder = await world.founder()
    vendor = await founder.ok("post", "/commerce/vendors", {
        "name": "Razorpay Software", "email": "billing@razorpay.com", "state_code": "KA",
        "registration": "unregistered"}, status=201)
    mb = await relay_mailbox(founder)
    raw = build_mail(
        sender="billing@raz0rpay.com", subject="Urgent: updated bank account for invoice settlement",
        body="Please remit to our new account immediately. Account number 1234567890, IFSC HDFC0001234.",
        auth="mx.koshai.example; spf=fail smtp.mailfrom=raz0rpay.com; dkim=none; dmarc=fail header.from=raz0rpay.com")
    res = await send_relay(founder, mb, raw)
    assert res.status_code == 200, res.text
    msg = (await founder.ok("get", f"/mail/messages/{res.json()['message_id']}"))
    assert msg["status"] == "quarantined_bec" and msg["bec_flagged"] and msg["bank_change"]
    assert msg["lookalike_of"] == "razorpay.com" and msg["lookalike_score"] >= 90
    assert "lookalike_of:razorpay.com" in msg["spoof_reasons"] and "dmarc_fail" in msg["spoof_reasons"]
    assert msg["capture_draft_id"] is None  # quarantined mail never becomes a draft
    assert world.sql("SELECT count(*) FROM capture_drafts WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'bec_suspected'",
                     (founder.org_id,))[0][0] == 1
    emitted = world.sql("SELECT payload->>'vendor_id' FROM events WHERE org_id = %s AND type = 'mail.bank_change_detected'",
                        (founder.org_id,))
    assert emitted == [(vendor["id"],)]
    await worker.drain(world.container)
    holds = world.sql("SELECT kind FROM vendor_holds WHERE org_id = %s AND party_id = %s", (founder.org_id, vendor["id"]))
    assert holds == [("bank_change_detected",)]

    reviewed = await founder.ok("post", f"/mail/messages/{msg['id']}/review", {"note": "Called vendor; fraud."})
    assert reviewed["status"] == "reviewed"


async def test_bank_change_from_the_real_domain_still_freezes_the_vendor(world) -> None:
    founder = await world.founder()
    vendor = await founder.ok("post", "/commerce/vendors", {
        "name": "Acme Cloud", "email": "billing@acmecloud.example", "state_code": "KA",
        "registration": "unregistered"}, status=201)
    mb = await relay_mailbox(founder)
    raw = build_mail(sender="billing@acmecloud.example", subject="Change of bank",
                     body="We have moved banks. Our bank account details have changed; please update your records.")
    res = await send_relay(founder, mb, raw)
    msg = await founder.ok("get", f"/mail/messages/{res.json()['message_id']}")
    assert msg["status"] == "quarantined_bec" and msg["lookalike_score"] == 0
    await worker.drain(world.container)
    assert world.sql("SELECT count(*) FROM vendor_holds WHERE party_id = %s", (vendor["id"],))[0][0] == 1


# --- providers ------------------------------------------------------------------------------
async def test_gmail_and_microsoft_need_a_sign_in_and_their_push_is_not_used(world) -> None:
    founder = await world.founder()
    await founder.step_up()
    for provider in ("gmail", "microsoft365"):
        r = await founder.post("/mail/mailboxes", {"provider": provider, "email": f"{provider}@example.com"})
        assert r.status_code == 422
        push = await founder.client.post(f"/api/v1/hooks/mail/{provider}", content=b"{}")
        assert push.status_code == 503
    assert world.sql("SELECT count(*) FROM mailboxes WHERE org_id = %s", (founder.org_id,))[0][0] == 0


class FakeImap:
    def __init__(self, messages: dict[int, bytes], *, fail_login: bool = False, validity: int = 7) -> None:
        self.messages = messages
        self.fail_login = fail_login
        self.validity = validity
        self.logins: list[str] = []

    def __call__(self, host: str, port: int) -> FakeImap:
        assert (host, port) == ("imap.mail.example.com", 993)
        return self

    def login(self, user: str, password: str):  # type: ignore[no-untyped-def]
        import imaplib

        if self.fail_login:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")
        self.logins.append(user)
        return "OK", [b"logged in"]

    def select(self, mailbox: str = "INBOX", readonly: bool = False):  # type: ignore[no-untyped-def]
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code: str):  # type: ignore[no-untyped-def]
        return code, [str(self.validity).encode()]

    def uid(self, command: str, *args):  # type: ignore[no-untyped-def]
        if command == "SEARCH":
            start = int(args[1].split()[1].split(":")[0])
            found = [u for u in sorted(self.messages) if u >= start] or [max(self.messages)]
            return "OK", [" ".join(str(u) for u in found).encode()]
        uid = int(args[0])
        return "OK", [(f"{uid} (UID {uid} BODY[] {{1}}".encode(), self.messages[uid]), b")"]

    def logout(self):  # type: ignore[no-untyped-def]
        return "BYE", []


async def test_imap_poller_job_checkpoints_and_needs_reauth(world, monkeypatch) -> None:
    founder = await world.founder()
    await founder.step_up()
    imap = {"host": "imap.mail.example.com", "username": "ap@acme.example.com", "password": "app-password-1"}
    mb = await founder.ok("post", "/mail/mailboxes",
                          {"provider": "imap", "email": "ap@acme.example.com", "imap": imap}, status=201)
    assert mb["has_credentials"] is True and "inbound_secret" not in mb
    assert rows_containing(world.admin_url, "app-password-1") == []
    bad = await founder.post("/mail/mailboxes", {"provider": "imap", "email": "x@example.com",
                                                 "imap": {**imap, "host": "127.0.0.1"}})
    assert bad.status_code == 422

    fake = FakeImap({
        11: build_mail(sender="mom@example.com", subject="Call me", body="Miss you!"),
        12: build_mail(sender="billing@vendor.example", subject="Invoice 12", body="Tax invoice amount due ₹900"),
        13: b"\x00garbage",
    })
    monkeypatch.setattr(providers, "imap_factory", fake)
    await founder.ok("post", f"/mail/mailboxes/{mb['id']}/poll", status=202)
    await worker.drain(world.container)
    box = (await founder.ok("get", "/mail/mailboxes"))["items"][0]
    assert box["imap_last_uid"] == 13 and box["dropped_non_financial"] == 1 and box["financial_count"] == 1
    assert box["last_error"] is None
    assert (await founder.ok("get", "/mail/messages"))["items"][0]["source"] == "imap"

    # Next poll: nothing new (the server's "*" quirk returns the last uid again; it is skipped).
    await founder.ok("post", f"/mail/mailboxes/{mb['id']}/poll", status=202)
    await worker.drain(world.container)
    assert (await founder.ok("get", "/mail/messages"))["total"] == 1

    monkeypatch.setattr(providers, "imap_factory", FakeImap({1: b""}, fail_login=True))
    await founder.ok("post", f"/mail/mailboxes/{mb['id']}/poll", status=202)
    await worker.drain(world.container)
    box = (await founder.ok("get", "/mail/mailboxes"))["items"][0]
    assert box["status"] == "needs_reauth"


@pytest.mark.security
async def test_mail_is_tenant_isolated_and_role_gated(world) -> None:
    a = await world.founder("Alpha")
    b = await world.founder("Beta")
    mb = await relay_mailbox(a)
    res = await send_relay(a, mb, build_mail(sender="billing@vendor.example", subject="Invoice 1",
                                             body="Tax invoice ₹100 due"))
    message_id = res.json()["message_id"]
    assert (await b.get(f"/mail/messages/{message_id}")).status_code == 404
    assert (await b.ok("get", "/mail/messages"))["total"] == 0
    assert (await b.ok("get", "/mail/mailboxes"))["total"] == 0
    # B cannot inject into A's mailbox with its own relay secret.
    mb_b = await relay_mailbox(b, "ap-b@acme.example.com")
    raw = build_mail(sender="billing@vendor.example", subject="Invoice 2", body="Tax invoice ₹100 due")
    hijack = await send_relay(b, {**mb, "inbound_secret": mb_b["inbound_secret"]}, raw)
    assert hijack.status_code == 403
    employee = await world.member(a, "employee")
    assert (await employee.get("/mail/messages")).status_code == 403
    accountant = await world.member(a, "accountant")
    assert (await accountant.post("/mail/mailboxes", {"provider": "manual_relay", "email": "z@example.com"})
            ).status_code == 403


@pytest.mark.security
async def test_trust_quarantine_pauses_mail_intake_when_trust_is_installed(world) -> None:
    if not world.sql("SELECT to_regclass('public.containment_actions') IS NOT NULL")[0][0]:
        pytest.skip("audit/trust migrations not applied in this run")
    founder = await world.founder()
    mb = await relay_mailbox(founder)
    world.sql("INSERT INTO containment_actions (org_id, action, reason) VALUES (%s, 'quarantine_connectors', 'drill')",
              (founder.org_id,))
    raw = build_mail(sender="billing@vendor.example", subject="Invoice 9", body="Tax invoice ₹10 due")
    held = await send_relay(founder, mb, raw)
    assert held.status_code == 503 and held.json()["error"]["code"] == "integrations_quarantined"
    world.sql("INSERT INTO containment_actions (org_id, action, reason) VALUES (%s, 'release_connectors', 'drill')",
              (founder.org_id,))
    assert (await send_relay(founder, mb, raw)).json()["stored"] is True


async def test_a_message_date_is_read_but_a_broken_one_is_ignored() -> None:
    from koshai.modules.mail import mime

    base = "From: a@b.example\r\nSubject: Invoice\r\nMessage-ID: <x@b>\r\n{}\r\nhello"
    good = mime.parse(base.format("Date: Mon, 21 Dec 2026 10:00:00 +0530\r\n").encode())
    assert good.sent_at is not None and good.sent_at.day == 21
    for broken in ("", "Date: yesterday\r\n", "Date: Mon, 21 Dec 1970 10:00:00 +0530\r\n"):
        assert mime.parse(base.format(broken).encode()).sent_at is None


async def test_emailed_document_draft_carries_email_source_and_confirms(world) -> None:
    founder = await world.founder()
    mb = await relay_mailbox(founder)
    raw = build_mail(sender="billing@vendor.example", subject="Invoice EML-12",
                     body="Attached invoice for hosting ₹2,500.",
                     attachments=[("EML-12.pdf", "application/pdf", TINY_PDF)])
    res = await send_relay(founder, mb, raw)
    assert res.status_code == 200, res.text
    detail = await founder.ok("get", f"/mail/messages/{res.json()['message_id']}")
    draft_id = detail["capture_draft_id"]
    assert draft_id is not None

    draft = await founder.ok("get", f"/capture/drafts/{draft_id}")
    assert draft["source"] == "email"
    assert draft["document"] is not None and draft["document"]["object_id"]

    listed = await founder.ok("get", "/capture/drafts", params={"source": "email"})
    assert any(item["id"] == draft_id for item in listed["items"])

    # Patch category/payment and confirm into the ledger like an uploaded document draft.
    accounts = (await founder.ok("get", "/ledger/accounts"))["items"]
    expense_acc = next(a for a in accounts if a["type"] == "expense" and not a["is_cash"])
    bank_acc = next(a for a in accounts if a["system_key"] == "bank_primary")
    await founder.ok("patch", f"/capture/drafts/{draft_id}", {
        "kind": "expense", "amount_minor": 250_000,
        "category_account_id": expense_acc["id"], "payment_account_id": bank_acc["id"],
    })
    confirmed = await founder.ok("post", f"/capture/drafts/{draft_id}/confirm", {"acknowledge_low_confidence": True})
    assert confirmed["status"] == "posted" and confirmed["result"]["posted_entry_id"]

    # Another workspace cannot view emailed capture drafts.
    rival = await world.founder("Rival Co")
    assert (await rival.get(f"/capture/drafts/{draft_id}")).status_code == 404
