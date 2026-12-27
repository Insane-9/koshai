"""People: salary advances (employer-funded, interest-free only) and expense claims.

Covers the RBI digital-lending boundary, the advance lifecycle (cancel before payout, payroll recovery
with no negative net pay, no-show → recovery or write-off), claims with policy limits, duplicate
receipts across employees, foreign currency at booking vs settlement rate, and who sees what.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from tests.helpers import API
from tests.payroll.support import add_employee, payslips_of, posted_run, set_salary

TODAY = date.today()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64  # a tiny file the sandbox accepts as an image


def advance_body(employee_id: str, **over: Any) -> dict[str, Any]:
    return {"employee_id": employee_id, "amount_minor": 30_000_00, "instalment_minor": 10_000_00,
            "disbursed_on": TODAY.isoformat(), "reason": "Relocation advance", **over}


def lines_of(world: Any, entry_id: str) -> dict[str, int]:
    rows = world.sql("SELECT a.system_key, l.debit_minor - l.credit_minor FROM ledger_lines l JOIN accounts a ON a.id = l.account_id "
                     "WHERE l.entry_id = %s", (entry_id,))
    out: dict[str, int] = {}
    for key, net in rows:
        out[key] = out.get(key, 0) + net
    return out


async def employee(founder: Any, code: str = "P001", **over: Any) -> dict[str, Any]:
    return await add_employee(founder, code, full_name=over.pop("full_name", "Rohan Verma"), **over)


# ---- salary advances ------------------------------------------------------------------------------------------


async def test_interest_bearing_or_third_party_advances_are_refused(world) -> None:
    founder = await world.founder()
    emp = await employee(founder)
    for over in ({"funding_source": "external_nbfc"}, {"interest_bps": 1200}):
        r = await founder.post("/people/advances", advance_body(emp["id"], **over))
        assert r.status_code == 422 and r.json()["error"]["code"] == "rbi_lending_boundary", over
    assert world.sql("SELECT count(*) FROM salary_advances WHERE org_id = %s", (founder.org_id,))[0][0] == 0


async def test_advance_is_disbursed_and_recovered_through_payroll_without_negative_net_pay(world) -> None:
    founder = await world.founder()
    emp = await employee(founder)
    await set_salary(founder, emp["id"], "2024-04-01", basic=15_000, hra=5_000)
    # An instalment far larger than the month's pay: the deduction must be capped, never making net pay negative.
    adv = await founder.ok("post", "/people/advances", advance_body(emp["id"], amount_minor=60_000_00, instalment_minor=60_000_00,
                                                                     disbursed_on="2026-09-15"), status=201)
    await founder.step_up()
    disbursed = await founder.ok("post", f"/people/advances/{adv['id']}/submit")
    assert disbursed["status"] == "disbursed"
    assert lines_of(world, disbursed["posted_entry_id"]) == {"employee_advances": 60_000_00, "bank_primary": -60_000_00}

    run = await posted_run(founder, "2026-10-01")
    slip = (await payslips_of(founder, run["id"]))["P001"]
    assert slip["net_minor"] >= 0, "an advance recovery must never push net pay below zero"
    recovered = (await founder.ok("get", f"/people/advances/{adv['id']}"))
    assert 0 < recovered["recovered_minor"] < 60_000_00 and recovered["status"] == "disbursed"
    assert recovered["remaining_minor"] == 60_000_00 - recovered["recovered_minor"]


async def test_withdrawal_before_payout_cancels_cleanly_with_no_ledger_entry(world) -> None:
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    emp = await employee(founder)
    adv = await founder.ok("post", "/people/advances", advance_body(emp["id"]), status=201)
    await founder.step_up()
    pending = await founder.ok("post", f"/people/advances/{adv['id']}/submit")
    assert pending["status"] == "submitted", "with a second approver the advance waits"

    cancelled = await founder.ok("post", f"/people/advances/{adv['id']}/cancel", {"reason": "Candidate declined the offer"})
    assert cancelled["status"] == "cancelled" and cancelled["posted_entry_id"] is None
    assert world.sql("SELECT status FROM approval_requests WHERE id = %s", (pending["approval_request_id"],))[0][0] == "cancelled"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    # The approver can no longer act on it.
    r = await cfo.post(f"/approvals/{pending['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert r.status_code == 409


async def test_no_show_after_payout_starts_recovery_then_write_off_and_late_recovery(world) -> None:
    founder = await world.founder()
    emp = await employee(founder)
    adv = await founder.ok("post", "/people/advances", advance_body(emp["id"]), status=201)
    await founder.step_up()
    await founder.ok("post", f"/people/advances/{adv['id']}/submit")

    due = await founder.ok("post", f"/people/advances/{adv['id']}/no-show", {"reason": "Did not join on the agreed date."})
    assert due["status"] == "recovery_due" and due["no_show_at"]
    notes = world.sql("SELECT kind, audience_permission FROM notifications WHERE org_id = %s AND kind = 'people.advance_recovery_due'",
                      (founder.org_id,))
    assert notes == [("people.advance_recovery_due", "payroll.advances.manage")]
    # Payroll no longer tries to deduct from someone who is not on the payroll.
    assert world.sql("SELECT count(*) FROM advance_recoveries WHERE advance_id = %s", (adv["id"],))[0][0] == 0

    part = await founder.ok("post", f"/people/advances/{adv['id']}/recoveries",
                            {"amount_minor": 10_000_00, "received_on": TODAY.isoformat()})
    assert part["recovered_minor"] == 10_000_00
    over = await founder.post(f"/people/advances/{adv['id']}/recoveries", {"amount_minor": 50_000_00, "received_on": TODAY.isoformat()})
    assert over.status_code == 422 and over.json()["error"]["code"] == "over_recovery"

    await founder.step_up()
    written = await founder.ok("post", f"/people/advances/{adv['id']}/write-off", {"reason": "Uncontactable; recovery uneconomic."})
    assert written["status"] == "written_off" and written["written_off_minor"] == 20_000_00
    entry = world.sql("SELECT writeoff_entry_id FROM salary_advances WHERE id = %s", (adv["id"],))[0][0]
    assert lines_of(world, entry) == {"bad_debts": 20_000_00, "employee_advances": -20_000_00}

    # Money that turns up after the write-off is income, not a receivable.
    late = await founder.ok("post", f"/people/advances/{adv['id']}/recoveries", {"amount_minor": 5_000_00, "received_on": TODAY.isoformat()})
    assert late["status"] == "written_off"
    last = world.sql("SELECT entry_id FROM advance_recoveries WHERE advance_id = %s ORDER BY created_at DESC LIMIT 1", (adv["id"],))[0][0]
    assert lines_of(world, last) == {"bank_primary": 5_000_00, "other_income": -5_000_00}
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True


# ---- expense claims ---------------------------------------------------------------------------------------------


def claim_body(**over: Any) -> dict[str, Any]:
    return {"title": "Client visit", "claim_date": TODAY.isoformat(),
            "lines": [{"description": "Cab fare", "expense_date": TODAY.isoformat(), "account": "travel_expense",
                       "amount_minor": 1_850_00}], **over}


async def test_claim_is_posted_on_approval_and_paid_out_off_cycle(world) -> None:
    founder = await world.founder()
    claim = await founder.ok("post", "/people/claims", claim_body(), status=201)
    posted = await founder.ok("post", f"/people/claims/{claim['id']}/submit")
    assert posted["status"] == "posted"
    assert lines_of(world, posted["posted_entry_id"]) == {"travel_expense": 1_850_00, "reimbursements_payable": -1_850_00}
    await founder.step_up()
    paid = await founder.ok("post", f"/people/claims/{claim['id']}/payout", {"paid_on": TODAY.isoformat()})
    assert paid["status"] == "paid"
    assert lines_of(world, paid["payout_entry_id"]) == {"reimbursements_payable": 1_850_00, "bank_primary": -1_850_00}


async def test_policy_flags_over_limit_lines_and_blocks_a_missing_mandatory_receipt(world) -> None:
    founder = await world.founder()
    await founder.ok("put", "/people/claim-policy", {"rules": [
        {"account": "travel_expense", "max_per_line_minor": 1_000_00, "receipt_required_above_minor": 500_00}]})
    claim = await founder.ok("post", "/people/claims", claim_body(), status=201)
    assert {f["code"] for f in claim["flags"]} == {"over_policy_limit", "receipt_required"}
    blocked = await founder.post(f"/people/claims/{claim['id']}/submit")
    assert blocked.status_code == 422 and blocked.json()["error"]["code"] == "receipt_required"

    form = {"file": ("cab.png", PNG, "image/png")}
    attached = (await founder.client.post(f"{API}/people/claims/{claim['id']}/receipt", files=form,
                                          headers={"X-CSRF-Token": founder.csrf})).json()
    assert [f["code"] for f in attached["flags"]] == ["over_policy_limit"], "the warning stays for the approver to see"
    posted = await founder.ok("post", f"/people/claims/{claim['id']}/submit")
    assert posted["status"] == "posted"
    summary = world.sql("SELECT summary FROM approval_requests WHERE id = %s", (posted["approval_request_id"],))[0][0]
    assert any("above the policy limit" in m for m in summary["flags"])


@pytest.mark.security
async def test_the_same_receipt_claimed_by_two_employees_is_blocked(world) -> None:
    founder = await world.founder()
    asha = await world.member(founder, "employee", "Asha Rao")
    ravi = await world.member(founder, "employee", "Ravi Kumar")
    await employee(founder, "E1", full_name="Asha Rao", user_id=str(asha.user_id))
    await employee(founder, "E2", full_name="Ravi Kumar", user_id=str(ravi.user_id))
    receipt = PNG + b"same-dinner-bill"

    first = await asha.ok("post", "/people/claims", claim_body(title="Team dinner"), status=201)
    await asha.client.post(f"{API}/people/claims/{first['id']}/receipt", files={"file": ("bill.png", receipt, "image/png")},
                           headers={"X-CSRF-Token": asha.csrf})
    assert (await asha.ok("post", f"/people/claims/{first['id']}/submit"))["status"] == "submitted"

    second = await ravi.ok("post", "/people/claims", claim_body(title="Dinner"), status=201)
    flagged = (await ravi.client.post(f"{API}/people/claims/{second['id']}/receipt", files={"file": ("dup.png", receipt, "image/png")},
                                      headers={"X-CSRF-Token": ravi.csrf})).json()
    duplicate = [f for f in flagged["flags"] if f["code"] == "duplicate_receipt"]
    assert duplicate and "Asha Rao" in duplicate[0]["message"]
    r = await ravi.post(f"/people/claims/{second['id']}/submit")
    assert r.status_code == 422 and r.json()["error"]["code"] == "duplicate_receipt"


async def test_foreign_currency_claim_books_at_one_rate_and_settles_at_another(world) -> None:
    founder = await world.founder()
    # USD 100.00 at ₹83.00 booked, paid out at ₹84.50 -> ₹150 realised loss; and the gain case.
    claim = await founder.ok("post", "/people/claims", claim_body(
        currency="USD", fx_rate_e8=83_00_000_000,
        lines=[{"description": "Conference ticket", "expense_date": TODAY.isoformat(), "account": "travel_expense",
                "amount_minor": 100_00}]), status=201)
    assert claim["total_minor"] == 8_300_00 and claim["txn_total_minor"] == 100_00 and claim["currency"] == "USD"
    await founder.ok("post", f"/people/claims/{claim['id']}/submit")
    await founder.step_up()
    paid = await founder.ok("post", f"/people/claims/{claim['id']}/payout", {"paid_on": TODAY.isoformat(), "fx_rate_e8": 84_50_000_000})
    assert lines_of(world, paid["payout_entry_id"]) == {"reimbursements_payable": 8_300_00, "fx_loss_realized": 150_00,
                                                       "bank_primary": -8_450_00}

    gain = await founder.ok("post", "/people/claims", claim_body(
        currency="USD", fx_rate_e8=83_00_000_000,
        lines=[{"description": "Hotel", "expense_date": TODAY.isoformat(), "account": "travel_expense", "amount_minor": 100_00}]),
        status=201)
    await founder.ok("post", f"/people/claims/{gain['id']}/submit")
    paid2 = await founder.ok("post", f"/people/claims/{gain['id']}/payout", {"paid_on": TODAY.isoformat(), "fx_rate_e8": 82_00_000_000})
    assert lines_of(world, paid2["payout_entry_id"]) == {"reimbursements_payable": 8_300_00, "fx_gain_realized": -100_00,
                                                        "bank_primary": -8_200_00}
    missing = await founder.post("/people/claims", claim_body(currency="EUR"))
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "fx_rate_missing"


@pytest.mark.security
async def test_employees_see_and_file_only_their_own_records(world) -> None:
    founder = await world.founder()
    asha = await world.member(founder, "employee", "Asha Rao")
    ravi = await world.member(founder, "employee", "Ravi Kumar")
    e_asha = await employee(founder, "E1", full_name="Asha Rao", user_id=str(asha.user_id))
    e_ravi = await employee(founder, "E2", full_name="Ravi Kumar", user_id=str(ravi.user_id))
    own = await asha.ok("post", "/people/claims", claim_body(), status=201)
    adv = await founder.ok("post", "/people/advances", advance_body(e_asha["id"]), status=201)

    assert (await asha.ok("get", "/people/claims"))["total"] == 1
    assert (await ravi.ok("get", "/people/claims"))["total"] == 0
    assert (await ravi.get(f"/people/claims/{own['id']}")).status_code in (403, 404)
    assert (await asha.ok("get", f"/people/advances/{adv['id']}"))["employee_name"] == "Asha Rao"
    assert (await ravi.get(f"/people/advances/{adv['id']}")).status_code in (403, 404)
    # Filing a claim on a colleague's employee record is refused.
    r = await asha.post("/people/claims", claim_body(employee_id=e_ravi["id"], settlement_mode="payroll"))
    assert r.status_code == 404
    # Employees cannot create advances or pay out claims.
    assert (await asha.post("/people/advances", advance_body(e_asha["id"]))).status_code == 403

    # The employee's own claim waits for an approver: they are not one.
    submitted = await asha.ok("post", f"/people/claims/{own['id']}/submit")
    assert submitted["status"] == "submitted"

    rival = await world.founder("Rival Co")
    assert (await rival.get(f"/people/claims/{own['id']}")).status_code == 404
    assert (await rival.ok("get", "/people/advances"))["total"] == 0


async def test_claim_update_delete_and_receipt_download(world) -> None:
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    asha = await world.member(founder, "employee", "Asha Rao")
    ravi = await world.member(founder, "employee", "Ravi Kumar")
    await employee(founder, "E1", full_name="Asha Rao", user_id=str(asha.user_id))
    await employee(founder, "E2", full_name="Ravi Kumar", user_id=str(ravi.user_id))

    draft = await asha.ok("post", "/people/claims", claim_body(title="Client flight"), status=201)
    assert (await asha.get(f"/people/claims/{draft['id']}/receipt")).status_code == 404

    uploaded = (await asha.client.post(
        f"{API}/people/claims/{draft['id']}/receipt",
        files={"file": ("ticket invoice.png", PNG, "image/png")},
        headers={"X-CSRF-Token": asha.csrf},
    )).json()
    receipt_id = uploaded["receipt_object_id"]
    assert receipt_id is not None

    # Owner and claim managers may download the receipt with safe attachment headers.
    for actor in (asha, cfo):
        dl = await actor.get(f"/people/claims/{draft['id']}/receipt")
        assert dl.status_code == 200
        assert dl.content == PNG
        assert dl.headers["content-type"].startswith("image/png")
        assert dl.headers["content-disposition"].startswith("attachment; filename")
        assert dl.headers["x-content-type-options"] == "nosniff"

    # Another employee and another workspace cannot read, download, change, or delete the claim.
    assert (await ravi.get(f"/people/claims/{draft['id']}/receipt")).status_code in (403, 404)
    assert (await ravi.put(f"/people/claims/{draft['id']}", claim_body(title="Hijack"))).status_code in (403, 404)
    assert (await ravi.delete(f"/people/claims/{draft['id']}")).status_code in (403, 404)

    rival = await world.founder("Rival Co")
    assert (await rival.get(f"/people/claims/{draft['id']}/receipt")).status_code == 404
    assert (await rival.put(f"/people/claims/{draft['id']}", claim_body(title="Cross tenant"))).status_code == 404
    assert (await rival.delete(f"/people/claims/{draft['id']}")).status_code == 404

    # Updating without receipt_object_id keeps the attached receipt and replaces all lines.
    updated = await asha.ok("put", f"/people/claims/{draft['id']}", claim_body(
        title="Updated flight",
        lines=[
            {"description": "Airfare", "expense_date": TODAY.isoformat(), "account": "travel_expense", "amount_minor": 4_500_00},
            {"description": "Airport cab", "expense_date": TODAY.isoformat(), "account": "travel_expense", "amount_minor": 650_00},
        ],
    ))
    assert updated["title"] == "Updated flight" and updated["total_minor"] == 5_150_00
    assert updated["receipt_object_id"] == receipt_id and len(updated["lines"]) == 2

    # A claim must not become a way to read somebody else's file.
    theirs = await ravi.ok("post", "/people/claims", claim_body(title="Lunch"), status=201)
    assert (await ravi.put(f"/people/claims/{theirs['id']}", claim_body(receipt_object_id=receipt_id))).status_code == 404
    assert (await ravi.post("/people/claims", claim_body(receipt_object_id=receipt_id))).status_code == 404
    copy = await asha.ok("post", "/people/claims", claim_body(receipt_object_id=receipt_id), status=201)
    await asha.ok("delete", f"/people/claims/{copy['id']}", status=204)

    # A file name in Hindi downloads too.
    await asha.client.post(f"{API}/people/claims/{draft['id']}/receipt", files={"file": ("रसीद.png", PNG, "image/png")},
                           headers={"X-CSRF-Token": asha.csrf})
    hindi = await asha.get(f"/people/claims/{draft['id']}/receipt")
    assert hindi.status_code == 200 and hindi.content == PNG
    receipt_id = (await asha.ok("get", f"/people/claims/{draft['id']}"))["receipt_object_id"]

    # Submitted claims cannot be changed or deleted.
    submitted = await asha.ok("post", f"/people/claims/{draft['id']}/submit")
    assert submitted["status"] == "submitted"
    r_put_sub = await asha.put(f"/people/claims/{draft['id']}", claim_body(title="Too late"))
    assert r_put_sub.status_code == 409 and r_put_sub.json()["error"]["code"] == "invalid_status"
    r_del_sub = await asha.delete(f"/people/claims/{draft['id']}")
    assert r_del_sub.status_code == 409 and r_del_sub.json()["error"]["code"] == "invalid_status"

    # Rejecting allows changing (returning to draft) but still blocks deletion because of the approval trail.
    await cfo.ok("post", f"/approvals/{submitted['approval_request_id']}/decide",
                 {"decision": "reject", "version": 1, "comment": "Remove cab line"})
    r_del_rej = await asha.delete(f"/people/claims/{draft['id']}")
    assert r_del_rej.status_code == 409 and r_del_rej.json()["error"]["code"] == "already_submitted"

    reopened = await cfo.ok("put", f"/people/claims/{draft['id']}", claim_body(title="Airfare only"))
    assert reopened["status"] == "draft" and reopened["total_minor"] == 1_850_00 and reopened["receipt_object_id"] == receipt_id

    # A claim that was never submitted may be deleted cleanly.
    never_submitted = await asha.ok("post", "/people/claims", claim_body(title="Mistake"), status=201)
    await asha.ok("delete", f"/people/claims/{never_submitted['id']}", status=204)
    assert (await asha.get(f"/people/claims/{never_submitted['id']}")).status_code == 404


async def test_advance_recoveries_are_listed_oldest_first_with_sources(world) -> None:
    founder = await world.founder()
    emp = await employee(founder, "P099", full_name="Kavya Nair")
    await set_salary(founder, emp["id"], "2024-04-01", basic=25_000, hra=10_000)

    adv = await founder.ok("post", "/people/advances", advance_body(
        emp["id"], amount_minor=20_000_00, instalment_minor=5_000_00, disbursed_on="2026-09-15"), status=201)
    await founder.step_up()
    await founder.ok("post", f"/people/advances/{adv['id']}/submit")

    run = await posted_run(founder, "2026-10-01")
    slip = (await payslips_of(founder, run["id"]))["P099"]
    await founder.ok("post", f"/people/advances/{adv['id']}/recoveries",
                     {"amount_minor": 4_000_00, "received_on": "2026-11-05"})

    detail = await founder.ok("get", f"/people/advances/{adv['id']}")
    recoveries = detail["recoveries"]
    assert [r["source"] for r in recoveries] == ["payroll", "direct"]
    assert recoveries[0]["recovered_on"] <= recoveries[1]["recovered_on"]
    assert recoveries[0]["payslip_number"] == slip["number"]
    assert recoveries[1]["amount_minor"] == 4_000_00 and recoveries[1]["entry_id"] is not None
    assert recoveries[1]["payslip_number"] is None
