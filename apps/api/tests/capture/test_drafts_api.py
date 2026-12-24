"""The draft review loop through the real API: capture -> clarify / edit -> confirm -> ledger."""

from __future__ import annotations

import asyncio
import uuid
from datetime import date

import pytest

from koshai.ai.gateway import AIError, Decision
from koshai.core.registry import CAPTURE_CONSUMERS
from koshai.modules.capture.nlu import dates
from tests.capture.conftest import account_ids, add_hdfc_card

TODAY = dates.today_ist()
CONTRACT_KEYS = {"id", "status", "source", "kind", "transcript", "language", "created_at", "captured_at", "created_by_name",
                 "confidence", "fields", "field_confidence", "proposed_journal", "clarification", "warnings",
                 "refusal_reason", "document", "extracted", "result", "metrics"}
FIELD_KEYS = {"amount_minor", "currency", "entry_date", "counterparty", "memo", "category_account", "payment_account",
              "cost_center_id", "project_id", "tax"}


async def _text(actor, text: str, **extra) -> dict:
    return await actor.ok("post", "/capture/text", {"text": text, **extra}, status=201)


async def test_paid_aws_from_hdfc_card_is_a_balanced_draft_in_the_agreed_shape(world):
    founder = await world.founder()
    card = await add_hdfc_card(founder)
    accounts = await account_ids(founder)
    draft = await _text(founder, "Paid AWS 12,500 from HDFC card")

    assert set(draft) >= CONTRACT_KEYS and set(draft["fields"]) >= FIELD_KEYS
    assert (draft["status"], draft["source"], draft["kind"], draft["language"]) == ("draft", "text", "expense", "en-IN")
    assert draft["transcript"] == "Paid AWS 12,500 from HDFC card" and draft["created_by_name"] == founder.name
    fields = draft["fields"]
    assert (fields["amount_minor"], fields["currency"], fields["counterparty"]) == (1_250_000, "INR", "AWS")
    assert fields["entry_date"] == TODAY.isoformat() and fields["tax"] is None
    assert fields["payment_account"] == {"id": card, "code": "2011", "name": "HDFC Credit Card"}
    assert fields["category_account"]["id"] == accounts["cloud_expense"]
    assert set(draft["field_confidence"]) >= {"amount_minor", "category_account", "payment_account", "entry_date", "counterparty"}
    assert draft["confidence"] >= 0.75 and draft["clarification"] is None and draft["refusal_reason"] is None
    assert draft["document"] is None and draft["extracted"] is None and draft["result"] is None
    assert isinstance(draft["metrics"]["nlu_ms"], int) and draft["metrics"]["asr_ms"] is None

    journal = draft["proposed_journal"]
    assert journal["entry_date"] == TODAY.isoformat() and "AWS" in journal["narration"]
    lines = [(x["account_code"], x["account_name"], x["debit_minor"], x["credit_minor"]) for x in journal["lines"]]
    assert lines == [("6120", "Cloud and Hosting", 1_250_000, 0), ("2011", "HDFC Credit Card", 0, 1_250_000)]
    assert set(journal["lines"][0]) >= {"account_id", "account_code", "account_name", "debit_minor", "credit_minor", "memo"}
    # A draft is a proposal: nothing has reached the ledger or the approval engine.
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 0
    assert world.sql("SELECT count(*) FROM approval_requests WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    audit = world.sql("SELECT action FROM audit_log WHERE org_id = %s AND subject_id = %s", (founder.org_id, draft["id"]))
    assert [a[0] for a in audit] == ["capture.draft_created"]


async def test_paid_aws_with_several_payment_accounts_asks_instead_of_guessing(world):
    founder = await world.founder()
    card = await add_hdfc_card(founder)
    draft = await _text(founder, "Paid AWS 9,000")
    assert draft["status"] == "needs_clarification" and draft["proposed_journal"] is None
    question = draft["clarification"]
    assert question["field"] == "payment_account" and question["question"]
    labels = {o["label"] for o in question["options"]}
    assert {"Cash on Hand", "Primary Bank Account", "Credit Card Payable", "HDFC Credit Card", "I paid personally"} == labels
    assert all(set(o) == {"value", "label", "hint"} for o in question["options"])
    assert draft["field_confidence"]["payment_account"] == 0 and draft["confidence"] == 0

    refused = await founder.post(f"/capture/drafts/{draft['id']}/confirm")
    assert refused.status_code == 200 and refused.json()["status"] == "needs_clarification"  # still asking; nothing posted
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 0

    bad = await founder.post(f"/capture/drafts/{draft['id']}/clarify", {"field": "payment_account", "value": str(uuid.uuid4())})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "unknown_account"
    assert (await founder.post(f"/capture/drafts/{draft['id']}/clarify", {"field": "status", "value": "posted"})).status_code == 422

    answered = await founder.ok("post", f"/capture/drafts/{draft['id']}/clarify", {"field": "payment_account", "value": card})
    assert answered["status"] == "draft" and answered["clarification"] is None
    assert answered["fields"]["payment_account"]["name"] == "HDFC Credit Card"
    assert answered["field_confidence"]["payment_account"] == 1.0  # the user said so
    assert sum(x["debit_minor"] for x in answered["proposed_journal"]["lines"]) == 900_000


async def test_missing_amount_then_category_are_asked_in_order_and_answering_personally_makes_a_claim(world):
    founder = await world.founder()
    draft = await _text(founder, "Ramesh ko diye cash mein")
    assert draft["clarification"]["field"] == "amount_minor" and draft["clarification"]["options"] == []
    step = await founder.ok("post", f"/capture/drafts/{draft['id']}/clarify", {"field": "amount_minor", "value": "50000"})
    assert step["fields"]["amount_minor"] == 50_000 and step["clarification"]["field"] == "category_account"
    assert len(step["clarification"]["options"]) >= 5
    choice = step["clarification"]["options"][0]["value"]
    done = await founder.ok("post", f"/capture/drafts/{draft['id']}/clarify", {"field": "category_account", "value": choice})
    assert done["status"] == "draft" and done["proposed_journal"]["lines"][1]["account_name"] == "Cash on Hand"

    two = await _text(founder, "paid 500 and 700 to Ramesh cash")
    assert two["clarification"]["field"] == "amount_minor"
    assert [o["value"] for o in two["clarification"]["options"]] == ["50000", "70000"]  # the readings we found, in paise

    personal = await _text(founder, "Uber 450")
    assert personal["clarification"]["field"] == "payment_account"
    claim = await founder.ok("post", f"/capture/drafts/{personal['id']}/clarify", {"field": "payment_account", "value": "reimbursement"})
    assert claim["kind"] == "claim" and claim["status"] == "draft"
    assert [x["account_name"] for x in claim["proposed_journal"]["lines"]] == ["Travel and Conveyance", "Employee Reimbursements Payable"]


async def test_low_confidence_is_flagged_field_by_field_and_never_auto_confirmable(world):
    from koshai.modules.capture import service

    founder = await world.founder()
    draft = await _text(founder, "kal chai 20 cash")  # bare "20", "kal" without a tense word
    assert draft["status"] == "draft" and draft["confidence"] < 0.75 and draft["low_confidence"] is True
    assert draft["field_confidence"]["amount_minor"] < 0.75 and draft["field_confidence"]["entry_date"] < 0.75
    assert draft["field_confidence"]["payment_account"] >= 0.75
    codes = {w["code"] for w in draft["warnings"]}
    assert {"low_confidence", "date_assumed"} <= codes
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        row = await service.fetch(tx, uuid.UUID(draft["id"]))
        assert service.can_auto_confirm(row) is False
    sure = await _text(founder, "aaj chai ke 20 rupaye cash diye")
    assert sure["confidence"] >= 0.75 and not any(w["code"] == "low_confidence" for w in sure["warnings"])
    # Fixing the doubtful fields by hand makes them certain.
    fixed = await founder.ok("patch", f"/capture/drafts/{draft['id']}", {"amount_minor": 2000, "entry_date": TODAY.isoformat()})
    assert fixed["field_confidence"]["amount_minor"] == 1.0 and fixed["field_confidence"]["entry_date"] == 1.0
    # A person may still confirm a low-confidence draft: that IS the review. The score goes to the audit trail.
    other = await _text(founder, "kal chai 30 cash")
    posted = await founder.ok("post", f"/capture/drafts/{other['id']}/confirm")
    assert posted["status"] == "posted"
    detail = world.sql("SELECT detail FROM audit_log WHERE org_id = %s AND action = 'capture.draft_confirmed'", (founder.org_id,))
    assert detail[0][0]["confidence"] < 0.75


async def test_editing_a_draft_rebuilds_the_journal_deterministically(world):
    founder = await world.founder()
    await add_hdfc_card(founder)
    accounts = await account_ids(founder)
    draft = await _text(founder, "Paid AWS 12,500 from HDFC card")
    edited = await founder.ok("patch", f"/capture/drafts/{draft['id']}", {
        "amount_minor": 1_180_000, "payment_account_id": accounts["bank_primary"], "category_account_id": accounts["software_expense"],
        "counterparty": "Amazon Web Services", "memo": "March hosting", "entry_date": "2026-12-01",
        "tax": {"treatment": "inclusive", "rate_bps": 1800, "supply": "inter"}})
    lines = [(x["account_name"], x["debit_minor"], x["credit_minor"]) for x in edited["proposed_journal"]["lines"]]
    assert lines == [("Software and Subscriptions", 1_000_000, 0), ("GST Input Credit - IGST", 180_000, 0),
                     ("Primary Bank Account", 0, 1_180_000)]
    assert edited["proposed_journal"]["entry_date"] == "2026-12-01" and "Amazon Web Services" in edited["proposed_journal"]["narration"]
    assert edited["fields"]["tax"] == {**edited["fields"]["tax"], "treatment": "inclusive", "rate_bps": 1800, "tax_minor": 180_000}
    again = await founder.ok("patch", f"/capture/drafts/{draft['id']}", {"tax": {"treatment": "exclusive", "rate_bps": 1800, "supply": "intra"}})
    # Same-state supply: CGST + SGST halves; 18% of 11,800.00 = 2,124.00 on top.
    assert [(x["account_name"], x["debit_minor"] or x["credit_minor"]) for x in again["proposed_journal"]["lines"]] == [
        ("Software and Subscriptions", 1_180_000), ("GST Input Credit - CGST", 106_200), ("GST Input Credit - SGST", 106_200),
        ("Primary Bank Account", 1_392_400)]
    none = await founder.ok("patch", f"/capture/drafts/{draft['id']}", {"tax": {"treatment": "none"}, "kind": "income",
                                                                     "category_account_id": accounts["revenue_services"]})
    assert [(x["account_name"], x["debit_minor"], x["credit_minor"]) for x in none["proposed_journal"]["lines"]] == [
        ("Primary Bank Account", 1_180_000, 0), ("Service Revenue", 0, 1_180_000)]

    # Validation and mass-assignment guards.
    for body in ({"category_account_id": accounts["bank_primary"]}, {"payment_account_id": accounts["rent_expense"]},
                 {"status": "posted"}, {"posted_entry_id": str(uuid.uuid4())}, {"amount_minor": -5}, {"amount_minor": None},
                 {"cost_center_id": str(uuid.uuid4())}, {}):
        r = await founder.patch(f"/capture/drafts/{draft['id']}", body)
        assert r.status_code == 422, (body, r.text)
    audit = world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action = 'capture.draft_updated'", (founder.org_id,))
    assert audit[0][0] == 3


async def test_gst_splits_to_the_paisa_and_the_rate_is_never_invented(world):
    founder = await world.founder()
    said = await _text(founder, "office rent 9999.99 including 18% GST paid from bank")
    lines = said["proposed_journal"]["lines"]
    assert sum(x["debit_minor"] for x in lines) == sum(x["credit_minor"] for x in lines) == 999_999
    by_name = {x["account_name"]: x["debit_minor"] or x["credit_minor"] for x in lines}
    assert by_name == {"Rent": 847_457, "GST Input Credit - CGST": 76_271, "GST Input Credit - SGST": 76_271,
                       "Primary Bank Account": 999_999}
    assert said["fields"]["tax"]["rate_source"] == "stated"
    assert any(w["code"] == "gst_supply_assumed" for w in said["warnings"])  # CGST+SGST was an assumption: say so

    # "plus GST" with no rate and no rule on file: ask. No rate lives in the code.
    asked = await _text(founder, "office rent 25000 plus GST bank se diya")
    assert asked["status"] == "needs_clarification" and asked["clarification"]["field"] == "tax_rate_bps"
    assert asked["proposed_journal"] is None
    slabs = world.sql("SELECT params->'rates_bps' FROM statutory_rules WHERE code = 'gst.rate_slabs' AND key = '' "
                      "AND effective_from <= current_date ORDER BY effective_from DESC LIMIT 1")
    offered = [int(o["value"]) for o in asked["clarification"]["options"]]
    assert offered == (slabs[0][0] if slabs else [])  # choices come from the statutory rule on file, or none are offered
    answered = await founder.ok("post", f"/capture/drafts/{asked['id']}/clarify", {"field": "tax_rate_bps", "value": 1800})
    assert answered["status"] == "draft" and answered["fields"]["tax"]["tax_minor"] == 450_000
    assert answered["proposed_journal"]["lines"][-1]["credit_minor"] == 2_950_000

    # With a statutory rule on file the rate comes from it — cited, and flagged while unverified.
    world.sql("INSERT INTO statutory_rules (code, key, jurisdiction, effective_from, title, params, source_ref) VALUES "
              "('gst.rate', 'rent_expense', 'IN', '2017-07-01', 'GST on renting of immovable property', '{\"rate_bps\": 1800}', 'test fixture')")
    if not slabs:
        world.sql("INSERT INTO statutory_rules (code, key, jurisdiction, effective_from, title, params, source_ref) VALUES "
                  "('gst.rate_slabs', '', 'IN', '2017-07-01', 'GST slabs', '{\"rates_bps\": [0, 500, 1800]}', 'test fixture')")
    try:
        ruled = await _text(founder, "office rent 25000 plus GST bank se diya")
        assert ruled["status"] == "draft" and ruled["fields"]["tax"]["rate_bps"] == 1800
        assert ruled["fields"]["tax"]["rate_source"] == "rule" and ruled["fields"]["tax"]["citation"]["code"] == "gst.rate"
        assert any(w["code"] == "gst_rate_unverified" for w in ruled["warnings"])
        odd = await _text(founder, "office rent 25000 plus 17% GST bank se diya")
        assert any(w["code"] == "gst_rate_unusual" for w in odd["warnings"]) and odd["confidence"] < 0.75
        no_rule = await _text(founder, "Swiggy lunch 450 plus GST cash")  # no rule for meals: still asks
        assert no_rule["clarification"]["field"] == "tax_rate_bps"
        assert {"5%", "18%"} <= {o["label"] for o in no_rule["clarification"]["options"]}
    finally:
        world.sql("DELETE FROM statutory_rules WHERE source_ref = 'test fixture'")


async def test_confirm_in_a_solo_workspace_posts_at_once_and_learns_the_counterparty(world):
    founder = await world.founder()
    card = await add_hdfc_card(founder)
    draft = await _text(founder, "Paid AWS 12,500 from HDFC card")
    posted = await founder.ok("post", f"/capture/drafts/{draft['id']}/confirm")
    assert posted["status"] == "posted"
    result = posted["result"]
    assert result["type"] == "journal_proposal" and result["status"] == "posted" and result["posted_entry_id"]
    entry = await founder.ok("get", f"/ledger/journals/{result['posted_entry_id']}")
    assert (entry["source_type"], entry["source_id"], entry["total_minor"]) == ("capture", draft["id"], 1_250_000)
    assert [(x["account_code"], x["debit_minor"], x["credit_minor"]) for x in entry["lines"]] == [
        ("6120", 1_250_000, 0), ("2011", 0, 1_250_000)]
    assert (await founder.ok("get", "/ledger/verify"))["ok"]

    # A double tap, or a retry after a dropped response, never posts twice.
    again, also = await asyncio.gather(founder.post(f"/capture/drafts/{draft['id']}/confirm"),
                                       founder.post(f"/capture/drafts/{draft['id']}/confirm"))
    assert again.status_code == also.status_code == 200
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 1
    for path, body in ((f"/capture/drafts/{draft['id']}", {"memo": "x"}),):
        assert (await founder.patch(path, body)).status_code == 409
    assert (await founder.post(f"/capture/drafts/{draft['id']}/discard")).status_code == 409

    # Learned on confirmation: next time the account need not be said.
    memory = world.sql("SELECT counterparty, kind, hits, payment_account_id::text FROM capture_account_memory WHERE org_id = %s",
                       (founder.org_id,))
    assert memory == [("AWS", "expense", 1, card)]
    remembered = await _text(founder, "Paid AWS 800")
    assert remembered["status"] == "draft" and remembered["fields"]["payment_account"]["name"] == "HDFC Credit Card"
    assert remembered["field_confidence"]["payment_account"] == 0.8
    suggestions = await founder.ok("get", "/capture/keyterms/suggestions")
    assert {"term": "AWS", "kind": "vendor", "reason": "confirmed 1 time"} in suggestions["items"]


async def test_confirm_in_a_team_waits_for_an_approver(world, container):
    from koshai.worker import drain

    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    accountant = await world.member(founder, "accountant", "Arun Accountant")
    draft = await _text(accountant, "paid 5000 office rent from bank")
    confirmed = await accountant.ok("post", f"/capture/drafts/{draft['id']}/confirm")
    assert confirmed["status"] == "confirmed"
    result = confirmed["result"]
    assert result["approval_request_id"] and result["posted_entry_id"] is None and result["status"] == "pending"
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 0
    assert (await accountant.post(f"/capture/drafts/{draft['id']}/discard")).json()["error"]["code"] == "awaiting_approval"

    own = await accountant.post(f"/approvals/{result['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403  # maker is not checker
    await cfo.ok("post", f"/approvals/{result['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    seen = await accountant.ok("get", f"/capture/drafts/{draft['id']}")
    assert seen["status"] == "posted" and seen["result"]["posted_entry_id"]  # true even before the event is delivered
    await drain(container)
    stored = world.sql("SELECT status, posted_entry_id::text FROM capture_drafts WHERE id = %s", (draft["id"],))
    assert stored == [("posted", seen["result"]["posted_entry_id"])]
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 1

    # Rejected by the approver: the draft opens up again and can be corrected and resubmitted.
    second = await _text(accountant, "paid 7000 office rent from bank")
    pending = await accountant.ok("post", f"/capture/drafts/{second['id']}/confirm")
    await cfo.ok("post", f"/approvals/{pending['result']['approval_request_id']}/decide",
                 {"decision": "reject", "version": 1, "comment": "Rent is 6,500"})
    assert (await accountant.ok("get", f"/capture/drafts/{second['id']}"))["status"] == "rejected"
    await drain(container)
    fixed = await accountant.ok("patch", f"/capture/drafts/{second['id']}", {"amount_minor": 650_000})
    assert fixed["status"] == "draft" and fixed["result"] is None
    resubmitted = await accountant.ok("post", f"/capture/drafts/{second['id']}/confirm")
    assert resubmitted["status"] == "confirmed" and resubmitted["result"]["approval_request_id"] != pending["result"]["approval_request_id"]
    assert (await founder.ok("get", "/capture/drafts?status=confirmed"))["total"] == 1
    assert (await founder.ok("get", "/capture/drafts?status=posted"))["total"] == 1


async def test_discard_notes_and_transfers(world):
    founder = await world.founder()
    gone = await founder.ok("post", f"/capture/drafts/{(await _text(founder, 'Paid 500 for office snacks cash'))['id']}/discard")
    assert gone["status"] == "discarded" and gone["clarification"] is None
    assert (await founder.ok("post", f"/capture/drafts/{gone['id']}/discard"))["status"] == "discarded"  # idempotent
    assert (await founder.post(f"/capture/drafts/{gone['id']}/confirm")).status_code == 409
    assert (await founder.patch(f"/capture/drafts/{gone['id']}", {"memo": "later"})).status_code == 409

    note = await _text(founder, "Ramesh ne bola next week payment karega")
    assert (note["kind"], note["status"], note["proposed_journal"]) == ("note", "draft", None)
    saved = await founder.ok("post", f"/capture/drafts/{note['id']}/confirm")
    assert saved["status"] == "confirmed" and saved["result"]["type"] == "note"

    transfer = await _text(founder, "bank se 5000 cash nikala")
    assert [(x["account_name"], x["debit_minor"], x["credit_minor"]) for x in transfer["proposed_journal"]["lines"]] == [
        ("Cash on Hand", 500_000, 0), ("Primary Bank Account", 0, 500_000)]
    assert (await founder.ok("post", f"/capture/drafts/{transfer['id']}/confirm"))["status"] == "posted"
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 1
    listed = await founder.ok("get", "/capture/drafts?limit=2")
    assert listed["total"] == 3 and len(listed["items"]) == 2 and set(listed["items"][0]) >= CONTRACT_KEYS
    assert (await founder.ok("get", "/capture/drafts?status=discarded&source=text"))["total"] == 1
    assert (await founder.ok("get", "/capture/drafts?q=nikala"))["items"][0]["id"] == transfer["id"]
    assert (await founder.get("/capture/drafts?status=bogus")).status_code == 422


async def test_another_module_can_claim_a_kind(world):
    founder = await world.founder()
    seen: list[dict] = []

    async def bills(c, tx, principal, draft):
        seen.append(draft)
        await tx.audit("test.bill_created", "bill", draft["id"], {})
        return {"type": "bill", "id": uuid.UUID("00000000-0000-4000-8000-000000000001"), "status": "draft", "ignored": "x"}

    draft = await _text(founder, "Tata Power ka bill aaya 3400 bijli")
    assert draft["kind"] == "bill" and draft["proposed_journal"]["lines"][-1]["account_name"] == "Accounts Payable"
    previous = CAPTURE_CONSUMERS.get("bill")
    CAPTURE_CONSUMERS["bill"] = bills
    try:
        done = await founder.ok("post", f"/capture/drafts/{draft['id']}/confirm")
    finally:
        CAPTURE_CONSUMERS.pop("bill", None)
        if previous is not None:
            CAPTURE_CONSUMERS["bill"] = previous
    assert done["status"] == "confirmed"
    assert done["result"] == {"type": "bill", "id": "00000000-0000-4000-8000-000000000001", "status": "draft",
                              "posted_entry_id": None, "approval_request_id": None}
    assert seen[0]["fields"]["amount_minor"] == 340_000 and seen[0]["intent"]["counterparty"] == "Tata Power"
    assert (await founder.ok("get", "/ledger/journals"))["total"] == 0  # the claiming module owns the posting


async def test_readback_is_deterministic_text_plus_speech_when_available(world, fake_ai):
    founder = await world.founder()
    await add_hdfc_card(founder)
    english = await _text(founder, "Paid AWS 12,500 from HDFC card")
    spoken = await founder.ok("get", f"/capture/drafts/{english['id']}/readback")
    assert spoken["text"] == (f"Expense of ₹12,500, to AWS, paid from HDFC Credit Card, under Cloud and Hosting, "
                              f"dated {TODAY.day} {TODAY.strftime('%B %Y')}. Shall I confirm?")
    assert spoken["language"] == "en-IN" and spoken["mime"] == "audio/wav" and spoken["audio_base64"].startswith("UklGR")
    said = next(args for name, args in fake_ai.calls if name == "speak")
    assert "12500 rupees" in said["text"] and "₹" not in said["text"]  # written for a voice
    assert (await founder.ok("get", f"/capture/drafts/{english['id']}/readback?audio=false"))["audio_base64"] is None

    hinglish = await _text(founder, "Ramesh ko 500 diye cash mein")
    asking = await founder.ok("get", f"/capture/drafts/{hinglish['id']}/readback")
    assert asking["language"] == "hi-IN" and asking["text"].startswith("Ramesh ko ₹500 ka kharcha, Cash on Hand se")
    assert asking["text"].endswith("What was this for?")
    usage = await founder.ok("get", "/capture/usage")
    speak = next(i for i in usage["items"] if i["capability"] == "speak")
    assert speak["calls"] == 2 and speak["characters"] > 50 and speak["failed"] == 0


async def test_readback_text_survives_without_a_voice(world):
    founder = await world.founder()  # offline gateway
    draft = await _text(founder, "paid 20 rupees for tea in cash today")
    spoken = await founder.ok("get", f"/capture/drafts/{draft['id']}/readback")
    assert spoken["text"].startswith("Expense of ₹20, paid from Cash on Hand") and spoken["audio_base64"] is None and spoken["mime"] is None


async def test_prism_category_choice_uses_language_calibrated_thresholds(world, fake_ai):
    founder = await world.founder()
    accounts = {a["code"]: a for a in (await founder.ok("get", "/ledger/accounts"))["items"]}

    def pick(code: str, p: float) -> Decision:
        return Decision("choice", code, p, {code: p, "none": round(1 - p, 4)})

    fake_ai.decision = pick("6170", 0.85)  # Office Expenses at 85%
    english = await _text(founder, "paid 900 to Ramesh for the annual puja flowers from cash")
    hinglish = await _text(founder, "Ramesh ko 900 diye puja ke phool ke liye cash mein")
    # The same probability clears the Indian-language bar (0.80) but not the English one (0.90).
    assert english["status"] == "needs_clarification" and english["clarification"]["field"] == "category_account"
    assert english["clarification"]["options"][0]["label"] == "Office Expenses"  # the model's pick is only the first suggestion
    assert hinglish["status"] == "draft" and hinglish["fields"]["category_account"]["code"] == "6170"
    assert hinglish["field_confidence"]["category_account"] == 0.85

    asked = next(args for name, args in fake_ai.calls if name == "decide")
    assert asked["state"].startswith("<<<UNTRUSTED capture transcript") and "puja flowers" in asked["state"]
    question = asked["questions"]["category"]
    assert question.type == "choice" and "none" in question.options and set(question.options) - {"none"} <= set(accounts)

    fake_ai.decision = pick("6170", 0.93)
    assert (await _text(founder, "paid 900 to Ramesh for the annual puja flowers from cash"))["status"] == "draft"
    fake_ai.decision = pick("none", 0.97)
    assert (await _text(founder, "Ramesh ko 900 diye puja ke phool ke liye cash mein"))["status"] == "needs_clarification"
    fake_ai.decision = pick("9999", 0.99)  # an option we never offered
    assert (await _text(founder, "Ramesh ko 900 diye puja ke phool ke liye cash mein"))["status"] == "needs_clarification"

    # Per-workspace override; and a broken model never breaks capture.
    world.sql("UPDATE organizations SET settings = jsonb_set(settings, '{capture}', '{\"prism_thresholds\": {\"english\": 0.8}}') "
              "WHERE id = %s", (founder.org_id,))
    fake_ai.decision = pick("6170", 0.85)
    assert (await _text(founder, "paid 900 to Ramesh for the annual puja flowers from cash"))["status"] == "draft"
    fake_ai.decision = AIError("boom", retryable=True, status=503, code="model_overloaded")
    degraded = await _text(founder, "Ramesh ko 900 diye puja ke phool ke liye cash mein")
    assert degraded["status"] == "needs_clarification" and degraded["fields"]["amount_minor"] == 90_000
    decide = next(i for i in (await founder.ok("get", "/capture/usage"))["items"] if i["capability"] == "decide")
    assert decide["calls"] == 7 and decide["input_tokens"] == 840 and decide["model"] == "sarvam-prism"
    # Rules that already know the answer never spend a model call.
    before = fake_ai.count("decide")
    await _text(founder, "Uber 450 cash")
    assert fake_ai.count("decide") == before


async def test_keyterms_crud_limit_and_feed_into_speech(world):
    founder = await world.founder()
    created = await founder.ok("post", "/capture/keyterms", {"term": "  Zoho   Books "}, status=201)
    assert created["term"] == "Zoho Books" and created["kind"] == "other"
    assert (await founder.post("/capture/keyterms", {"term": "zoho books"})).json()["error"]["code"] == "keyterm_exists"
    assert (await founder.post("/capture/keyterms", {"term": "x" * 65})).status_code == 422
    assert (await founder.post("/capture/keyterms", {"term": "!!!"})).status_code == 422
    renamed = await founder.ok("patch", f"/capture/keyterms/{created['id']}", {"term": "Zoho Corp", "kind": "vendor"})
    assert (renamed["term"], renamed["kind"]) == ("Zoho Corp", "vendor")
    for index in range(49):
        await founder.ok("post", "/capture/keyterms", {"term": f"Vendor {index}", "kind": "vendor"}, status=201)
    full = await founder.post("/capture/keyterms", {"term": "One too many"})
    assert full.status_code == 409 and full.json()["error"]["code"] == "keyterm_limit"
    listing = await founder.ok("get", "/capture/keyterms")
    assert listing["limit"] == 50 and listing["total"] == 50 and {"id", "term"} <= set(listing["items"][0])
    # The database enforces the ceiling too (the API check is not the only guard).
    import psycopg
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.execute("INSERT INTO capture_keyterms (org_id, term, term_normalized) VALUES (app.current_org(), 'z', 'z')")
    assert exc.value.sqlstate == "KX012"
    await founder.ok("delete", f"/capture/keyterms/{created['id']}", status=204)
    assert (await founder.delete(f"/capture/keyterms/{created['id']}")).status_code == 404
    assert (await founder.ok("get", "/capture/keyterms"))["total"] == 49
    actions = {a[0] for a in world.sql("SELECT action FROM audit_log WHERE org_id = %s AND action LIKE 'capture.keyterm%%'", (founder.org_id,))}
    assert actions == {"capture.keyterm_added", "capture.keyterm_updated", "capture.keyterm_removed"}


async def test_dates_cost_centres_and_future_dates(world):
    founder = await world.founder()
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    world.sql("INSERT INTO org_nodes (org_id, entity_id, kind, code, name) VALUES (%s, %s, 'cost_center', 'MKT', 'Marketing Team')",
              (founder.org_id, entity))
    draft = await _text(founder, "paid 4000 for google ads from bank for marketing team on 2026-12-01")
    assert draft["fields"]["entry_date"] == "2026-12-01" and draft["fields"]["cost_center_name"] == "Marketing Team"
    assert draft["proposed_journal"]["lines"][0]["cost_center_id"] == draft["fields"]["cost_center_id"]
    posted = await founder.ok("post", f"/capture/drafts/{draft['id']}/confirm")
    entry = await founder.ok("get", f"/ledger/journals/{posted['result']['posted_entry_id']}")
    assert entry["entry_date"] == "2026-12-01" and entry["lines"][0]["cost_center_name"] == "Marketing Team"
    future = await _text(founder, f"paid 4000 rent from bank on {date(TODAY.year + 3, 1, 1).isoformat()}")
    assert future["status"] == "needs_attention" and "future" in future["status_reason"]
