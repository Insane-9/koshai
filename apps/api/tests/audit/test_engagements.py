"""External-auditor engagements: owner + step-up to open, the auditor reads the pack and
vouchers (every read on the audit trail), cannot write anything, and loses access — sessions
included — when the engagement ends."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest

from koshai.core import storage
from koshai.core.registry import JOBS
from tests.audit.util import expense, expire_step_up, live_sessions

pytestmark = pytest.mark.security

PDF = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<< /Root 1 0 R >>\n%%EOF\n"


async def _sweep(world, org_id: uuid.UUID) -> None:
    async with world.container.db.tenant(org_id, actor_kind="system") as tx:
        await JOBS["audit.engagements_sweep"](world.container, tx, {})


def _engagement_body(**extra):
    today = date.today()
    return {"firm_name": "Rao & Co LLP", "lead_auditor_name": "CA Kavya Rao", "lead_auditor_email": "kavya@raoco.in",
            "period_from": (today - timedelta(days=30)).isoformat(), "period_to": today.isoformat(),
            "starts_on": today.isoformat(), "ends_on": (today + timedelta(days=30)).isoformat(), **extra}


async def test_only_an_owner_with_step_up_opens_an_engagement(world) -> None:
    founder = await world.founder("Engage Rules Pvt Ltd")
    admin = await world.member(founder, "admin", name="Arjun Admin")
    r = await admin.post("/audit/engagements", _engagement_body())
    assert r.status_code == 403 and r.json()["error"]["code"] == "owner_required"
    expire_step_up(world, founder)
    r = await founder.post("/audit/engagements", _engagement_body())
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    bad = _engagement_body(ends_on=(date.today() - timedelta(days=1)).isoformat(),
                           starts_on=(date.today() - timedelta(days=5)).isoformat())
    assert (await founder.post("/audit/engagements", bad)).status_code == 422
    created = await founder.ok("post", "/audit/engagements", _engagement_body(), status=201)
    assert created["status"] == "active" and created["access_open"] is True
    other = await world.founder("Engage Other Pvt Ltd")
    assert (await other.get(f"/audit/engagements/{created['id']}")).status_code == 404
    assert (await other.ok("get", "/audit/engagements"))["total"] == 0


async def test_auditor_reads_pack_writes_nothing_and_access_ends_with_the_engagement(world) -> None:
    founder = await world.founder("Audited Pvt Ltd")
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        stored = await storage.put(world.container, tx, PDF, filename="invoice-42.pdf", purpose="attachment",
                                   uploaded_by=founder.user_id)
    object_id = str(stored["id"])
    posted = await founder.journal(
        [{"account": "office_expense", "debit_minor": 4_200_00}, {"account": "bank_primary", "credit_minor": 4_200_00}],
        narration="Invoice 42", metadata={"attachment_ids": [object_id]})
    entry_id = posted["posted_entry_id"]
    await expense(founder, 1_500, narration="Courier")
    # Posted while the founder is still solo; colleagues join afterwards.
    bystander = await world.member(founder, "finance_manager", name="Farah Finance")
    auditor = await world.member(founder, "auditor", name="Kavya Auditor")

    engagement = await founder.ok("post", "/audit/engagements",
                                  _engagement_body(auditor_user_ids=[str(auditor.user_id)]), status=201)
    eid = engagement["id"]
    assert [m["user_id"] for m in engagement["members"]] == [str(auditor.user_id)]
    expires = world.sql("SELECT expires_at FROM memberships WHERE org_id = %s AND user_id = %s",
                        (founder.org_id, auditor.user_id))[0][0]
    assert expires is not None  # access is time-boxed structurally, not only by the sweep

    # --- the auditor reads ---------------------------------------------------------------
    mine = await auditor.ok("get", "/audit/engagements")
    assert [e["id"] for e in mine["items"]] == [eid]
    pack = await auditor.ok("get", f"/audit/engagements/{eid}/pack")
    assert pack["journal_register"]["entries"] == 2 and pack["chains"]["ok"] is True
    assert pack["statements"][0]["trial_balance"]["checks"]["balanced"] is True
    vouchers = await auditor.ok("get", f"/audit/engagements/{eid}/vouchers")
    assert vouchers["total"] == 2
    withdoc = next(v for v in vouchers["items"] if v["id"] == entry_id)
    assert withdoc["attachments"][0]["object_id"] == object_id
    voucher = await auditor.ok("get", f"/audit/engagements/{eid}/vouchers/{entry_id}")
    assert voucher["id"] == entry_id
    doc = await auditor.get(f"/audit/engagements/{eid}/vouchers/{entry_id}/attachments/{object_id}")
    assert doc.status_code == 200 and doc.content == PDF
    sample = await auditor.ok("get", f"/audit/engagements/{eid}/sample?size=1&method=random&seed=audit-2026")
    again = await auditor.ok("get", f"/audit/engagements/{eid}/sample?size=1&method=random&seed=audit-2026")
    assert sample["selection_digest"] == again["selection_digest"] and sample["seed"] == "audit-2026"

    trail = await founder.ok("get", f"/audit/log?actor_user_id={auditor.user_id}&limit=200")
    actions = {i["action"] for i in trail["items"]}
    assert {"audit.pack_viewed", "audit.register_viewed", "audit.entry_viewed", "audit.attachment_viewed",
            "audit.sample_drawn"} <= actions
    assert all(i["actor_kind"] == "auditor" for i in trail["items"])
    viewed = next(i for i in trail["items"] if i["action"] == "audit.attachment_viewed")
    assert viewed["subject_id"] == object_id and viewed["detail"]["entry_id"] == entry_id

    # --- ... and writes nothing -------------------------------------------------------------
    writes = [("post", "/audit/runs", {}), ("post", f"/audit/engagements/{eid}/close", {}),
              ("patch", f"/audit/engagements/{eid}", {"scope_note": "widened"}),
              ("post", "/audit/engagements", _engagement_body()),
              ("post", "/audit/suppressions", {"detector": "benford", "reason": "noise", "days": 3}),
              ("patch", "/audit/detectors/benford", {"enabled": False}),
              ("post", f"/audit/findings/{uuid.uuid4()}/decide", {"status": "acknowledged"}),
              ("post", "/trust/incidents", {"title": "Auditor incident"}),
              ("post", "/trust/contain", {"action": "freeze", "reason": "auditor try"}),
              ("post", "/ledger/journals", {"entry_date": date.today().isoformat(), "narration": "x",
                                            "lines": [{"account": "office_expense", "debit_minor": 100},
                                                      {"account": "bank_primary", "credit_minor": 100}]})]
    for method, path, body in writes:
        r = await getattr(auditor, method)(path, body)
        assert r.status_code == 403, (method, path, r.status_code, r.text[:200])
    r = await auditor.delete(f"/audit/engagements/{eid}/members/{auditor.user_id}")
    assert r.status_code == 403
    assert (await auditor.get("/trust/events")).status_code == 403  # the trust console is not theirs

    # --- a week before the end, the owners hear about it (once) -------------------------------
    world.sql("UPDATE audit_engagements SET ends_on = current_date + 3 WHERE id = %s", (eid,))
    await _sweep(world, founder.org_id)
    await _sweep(world, founder.org_id)
    notices = world.sql("SELECT title FROM notifications WHERE org_id = %s AND user_id = %s AND kind = 'audit.engagement'",
                        (founder.org_id, founder.user_id))
    assert len(notices) == 1 and "ends on" in notices[0][0]

    # --- the last day passes: access stops at once, the job then signs the auditor out ---------
    world.sql("UPDATE audit_engagements SET starts_on = current_date - 20, ends_on = current_date - 1 WHERE id = %s",
              (eid,))
    r = await auditor.get(f"/audit/engagements/{eid}/pack")
    assert r.status_code == 403 and r.json()["error"]["code"] == "engagement_closed"
    assert live_sessions(world, auditor.user_id) == 1
    await _sweep(world, founder.org_id)
    assert live_sessions(world, auditor.user_id) == 0
    assert (await auditor.get("/audit/engagements")).status_code == 401
    assert live_sessions(world, founder.user_id) >= 1 and live_sessions(world, bystander.user_id) >= 1
    assert (await bystander.get("/audit/log")).status_code == 200
    ended = await founder.ok("get", f"/audit/engagements/{eid}")
    assert ended["status"] == "ended" and ended["access_open"] is False
    expired = world.sql("SELECT expires_at <= now() FROM memberships WHERE org_id = %s AND user_id = %s",
                        (founder.org_id, auditor.user_id))[0][0]
    assert expired is True
    titles = [t for (t,) in world.sql("SELECT title FROM notifications WHERE org_id = %s AND user_id = %s "
                                      "AND kind = 'audit.engagement' ORDER BY created_at", (founder.org_id, founder.user_id))]
    assert len(titles) == 2 and "has ended" in titles[-1]
    closed = await founder.ok("get", "/audit/log?action=audit.engagement_closed")
    assert closed["items"][0]["detail"]["sessions_revoked"] == 1 and closed["items"][0]["detail"]["automatic"] is True
