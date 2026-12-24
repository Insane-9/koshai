"""Payroll run state machine: lock, maker-checker, step-up, journal = payslips, idempotency, bank file, payout."""

from __future__ import annotations

import asyncio
import csv
import io
from pathlib import Path

import psycopg
import pytest

from tests.payroll.support import (
    add_employee,
    approve,
    computed_run,
    cost_center,
    expire_step_up,
    journal_lines,
    payslips_of,
    posted_run,
    set_bank,
    set_salary,
)

ACCOUNT_1, ACCOUNT_2 = "50100123456789", "919020011223344"


async def team(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    return founder, cfo, accountant


async def two_employees(world, founder, cfo):
    center = await cost_center(world, founder)
    e1 = await add_employee(founder, "E001", cost_center_id=center, pan="ABCDE1234F", uan="100200300400")
    e2 = await add_employee(founder, "E002", full_name="=HYPERLINK(evil)", esi_applicable=True)
    await set_salary(founder, e1["id"], "2024-04-01", basic=200_000, hra=150_000, special=50_000)
    await set_salary(founder, e2["id"], "2024-04-01", basic=9_000, hra=9_000)
    await set_bank(founder, e1["id"], ACCOUNT_1, approver=cfo)
    await set_bank(founder, e2["id"], ACCOUNT_2, approver=cfo, ifsc="ICIC0000456")
    return center, e1, e2


async def test_full_run_lifecycle_with_lock_dual_control_journal_bank_file_and_payout(world):
    founder, cfo, accountant = await team(world)
    center, e1, e2 = await two_employees(world, founder, cfo)

    # --- draft → computed ---------------------------------------------------------------------------------
    run = await founder.ok("post", "/payroll/runs", {"period": "2026-11-15"}, status=201)
    assert (run["status"], run["period_start"], run["period_end"]) == ("draft", "2026-11-01", "2026-11-30")
    dup = await founder.post("/payroll/runs", {"period": "2026-11-01"})
    assert dup.status_code == 409 and dup.json()["error"]["code"] == "run_exists"
    not_yet = await founder.post(f"/payroll/runs/{run['id']}/submit")
    assert not_yet.status_code == 409 and not_yet.json()["error"]["code"] == "run_not_computed"
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/compute")
    assert run["status"] == "computed" and run["employee_count"] == 2 and run["unverified_rules"] is True
    slips = await payslips_of(founder, run["id"])
    assert set(slips) == {"E001", "E002"} and all(s["finalised_at"] is None for s in slips.values())

    # Totals of the run equal the sum of its payslips, to the paisa.
    for column in ("gross_minor", "net_minor", "total_deductions_minor", "tds_minor", "epf_employee_minor",
                   "esi_employee_minor", "pt_minor", "gratuity_accrual_minor"):
        assert run["totals"][column] == sum(s[column] for s in slips.values()), column
    assert run["net_minor"] == run["totals"]["net_minor"] > 0

    # An edit while the run is only computed is allowed — but the run goes stale and must be recomputed.
    await set_salary(founder, e1["id"], "2026-12-01", basic=210_000, hra=150_000, special=50_000)
    stale = await founder.post(f"/payroll/runs/{run['id']}/submit")
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "run_stale"
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/compute")

    # --- submit needs a fresh authenticator check ------------------------------------------------------------
    expire_step_up(world, founder)
    needs = await founder.post(f"/payroll/runs/{run['id']}/submit")
    assert needs.status_code == 403 and needs.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    assert run["status"] == "submitted" and run["approval_status"] == "pending" and run["journal_entry_id"] is None
    request_id = run["approval_request_id"]

    # --- the payroll lock: nothing about the included employees or the run can change now --------------------
    locked = [
        await founder.post(f"/payroll/employees/{e1['id']}/salary", {"effective_from": "2026-11-20", "lines": [
            {"component_code": "BASIC", "monthly_minor": 99_000_00}]}),
        await founder.post(f"/payroll/employees/{e1['id']}/bank-change", {"account_number": "666600001111", "ifsc": "SBIN0000001"}),
        await founder.patch(f"/payroll/employees/{e1['id']}", {"pf_applicable": False}),
        await founder.post(f"/payroll/employees/{e2['id']}/locations", {"state_code": "MH", "effective_from": "2026-12-01"}),
    ]
    assert [r.status_code for r in locked] == [409] * 4 and {r.json()["error"]["code"] for r in locked} == {"payroll_locked"}
    for response in (await founder.put(f"/payroll/runs/{run['id']}/inputs", {"items": [{"employee_id": e1["id"], "lop_days": 3}]}),
                     await founder.post(f"/payroll/runs/{run['id']}/compute")):
        assert response.status_code == 409 and response.json()["error"]["code"] == "run_locked"
    assert (await founder.ok("get", f"/payroll/employees/{e1['id']}"))["payroll_locked"] is True
    # ... and the database refuses the same edits even if the API is bypassed.
    for statement, state in (
            ("UPDATE employees SET bank_account_enc = '\\x00', bank_account_bidx = '\\x01' WHERE id = %(e)s", "KX050"),
            ("INSERT INTO salary_assignments (org_id, employee_id, effective_from, monthly_gross_minor) "
             "VALUES (app.current_org(), %(e)s, '2026-11-25', 1)", "KX050"),
            ("UPDATE payroll_runs SET status = 'paid' WHERE id = %(r)s", "KX033"),
            ("UPDATE payroll_runs SET status = 'posted' WHERE id = %(r)s", "KX033")):
        with pytest.raises(psycopg.Error) as exc:
            async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
                await tx.execute(statement, {"e": e1["id"], "r": run["id"]})
        assert exc.value.sqlstate == state, statement

    # --- maker ≠ checker, and the checker needs step-up -------------------------------------------------------
    own = await founder.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] in ("sod_violation", "not_an_approver")
    no_right = await accountant.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert no_right.status_code == 403
    expire_step_up(world, cfo)
    cold = await cfo.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 1})
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    assert (await founder.ok("get", f"/payroll/runs/{run['id']}"))["status"] == "submitted"
    assert (await approve(cfo, request_id))["status"] == "approved"

    # --- approved → posted in the same transaction; the journal equals the payslips ---------------------------
    run = await founder.ok("get", f"/payroll/runs/{run['id']}")
    assert run["status"] == "posted" and run["approved_at"] and run["posted_at"] and run["journal_entry_id"]
    slips = await payslips_of(founder, run["id"])
    assert all(s["finalised_at"] for s in slips.values())
    entry = await journal_lines(founder, run["journal_entry_id"])
    assert entry["entry_type"] == "payroll" and entry["source_type"] == "payroll_run" and entry["source_id"] == run["id"]
    assert entry["entry_date"] == "2026-11-30" and entry["approval_request_id"] == request_id
    assert sum(x["debit_minor"] for x in entry["lines"]) == sum(x["credit_minor"] for x in entry["lines"]) == entry["total_minor"]
    totals, books = run["totals"], entry["by_account"]
    assert -books["salaries_payable"] == totals["net_minor"] == sum(s["net_minor"] for s in slips.values())
    assert books["salaries_expense"] == totals["gross_minor"] == sum(s["gross_minor"] for s in slips.values())
    assert -books["tds_salary_payable"] == totals["tds_minor"] > 0 and -books["pt_payable"] == totals["pt_minor"] > 0
    assert -books["esi_payable"] == totals["esi_employee_minor"] + totals["esi_employer_minor"] > 0
    charge = totals["establishment_charges_minor"]
    assert -books["pf_payable"] == sum(totals[k] for k in ("epf_employee_minor", "vpf_minor", "epf_employer_minor",
                                                           "eps_minor", "edli_minor", "epf_admin_minor")) + charge
    assert books["employer_pf_expense"] == totals["epf_employer_minor"] + totals["eps_minor"] + totals["edli_minor"] \
        + totals["epf_admin_minor"] + charge
    assert books["gratuity_expense"] == -books["gratuity_provision"] == totals["gratuity_accrual_minor"] > 0
    assert entry["total_minor"] == totals["employer_cost_minor"]
    # Salaries are debited by cost centre.
    by_center = {x["cost_center_id"]: x["debit_minor"] for x in entry["lines"] if x["account_code"] == "6000"}
    assert by_center == {center: slips["E001"]["gross_minor"], None: slips["E002"]["gross_minor"]}

    # A finalised payslip is immutable, even for the application's own database role.
    for statement in ("UPDATE payslips SET net_minor = net_minor WHERE id = %(i)s", "DELETE FROM payslips WHERE id = %(i)s"):
        with pytest.raises(psycopg.Error) as exc:
            async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
                await tx.execute(statement, {"i": slips["E001"]["id"]})
        assert exc.value.sqlstate == "KX010"

    # --- idempotency: approving or posting again changes nothing ---------------------------------------------
    again = await cfo.post(f"/approvals/{request_id}/decide", {"decision": "approve", "version": 2})
    assert again.status_code == 409 and again.json()["error"]["code"] == "already_resolved"
    await founder.step_up()
    for _ in range(2):
        reposted = await founder.ok("post", f"/payroll/runs/{run['id']}/post")
        assert reposted["status"] == "posted" and reposted["journal_entry_id"] == run["journal_entry_id"]
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND source_type = 'payroll_run'", (founder.org_id,))[0][0] == 1
    assert world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND action = 'payroll.run_posted'", (founder.org_id,))[0][0] == 1

    # --- bank disbursement file: payroll.pii.read + step-up, audited, encrypted at rest -----------------------
    assert (await accountant.post(f"/payroll/runs/{run['id']}/bank-file")).status_code == 403
    assert (await accountant.get(f"/payroll/runs/{run['id']}/bank-file")).status_code == 403
    expire_step_up(world, cfo)
    cold = await cfo.post(f"/payroll/runs/{run['id']}/bank-file")
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    assert (await cfo.get(f"/payroll/runs/{run['id']}/bank-file")).status_code == 403
    await cfo.step_up()
    assert (await cfo.get(f"/payroll/runs/{run['id']}/bank-file")).status_code == 404         # not generated yet
    made = await cfo.ok("post", f"/payroll/runs/{run['id']}/bank-file", status=201)
    assert made["payees"] == 2 and made["total_minor"] == run["net_minor"] and made["matches_run_net"] is True
    download = await cfo.get(f"/payroll/runs/{run['id']}/bank-file")
    assert download.status_code == 200 and download.headers["content-type"].startswith("text/csv")
    rows = list(csv.DictReader(io.StringIO(download.text)))
    assert [(r["employee_code"], r["account_number"], r["ifsc"]) for r in rows] == [
        ("E001", ACCOUNT_1, "HDFC0001234"), ("E002", ACCOUNT_2, "ICIC0000456")]
    assert [r["amount"] for r in rows] == [f"{slips[c]['net_minor'] / 100:.2f}" for c in ("E001", "E002")]
    assert rows[1]["beneficiary_name"] == "'=HYPERLINK(evil)"                       # formula injection neutralised
    actions = [r[0] for r in world.sql(
        "SELECT action FROM audit_log WHERE org_id = %s AND action LIKE 'payroll.bank_file%%' ORDER BY seq", (founder.org_id,))]
    assert actions == ["payroll.bank_file_generated", "payroll.bank_file_downloaded"]
    key = world.sql("SELECT storage_key FROM stored_objects WHERE org_id = %s AND purpose = 'payroll_bank_file'", (founder.org_id,))[0][0]
    at_rest = (Path(world.container.settings.storage_dir) / key).read_bytes()
    assert ACCOUNT_1.encode() not in at_rest and b"E001" not in at_rest

    # --- posted → paid -------------------------------------------------------------------------------------
    assert (await founder.post(f"/payroll/runs/{run['id']}/cancel", {"reason": "changed my mind"})).json()["error"]["code"] == "run_locked"
    await founder.step_up()
    paid = await founder.ok("post", f"/payroll/runs/{run['id']}/pay", {"paid_on": "2026-12-01"})
    assert paid["status"] == "paid" and paid["payment_entry_id"]
    payment = await journal_lines(founder, paid["payment_entry_id"])
    assert payment["by_account"] == {"salaries_payable": run["net_minor"], "bank_primary": -run["net_minor"]}
    again = await founder.ok("post", f"/payroll/runs/{run['id']}/pay", {})
    assert again["payment_entry_id"] == paid["payment_entry_id"]
    balance = world.sql(
        "SELECT coalesce(sum(l.credit_minor - l.debit_minor), 0) FROM ledger_lines l JOIN accounts a ON a.id = l.account_id "
        "WHERE l.org_id = %s AND a.system_key = 'salaries_payable'", (founder.org_id,))[0][0]
    assert balance == 0
    assert (await founder.ok("get", "/ledger/verify"))["ok"]

    # The lock lifts once the money has gone out.
    assert (await founder.ok("get", f"/payroll/employees/{e1['id']}"))["payroll_locked"] is False
    await founder.ok("patch", f"/payroll/employees/{e1['id']}", {"designation": "Staff engineer"})
    # Every state change left an audit record.
    audited = {r[0] for r in world.sql("SELECT DISTINCT action FROM audit_log WHERE org_id = %s AND action LIKE 'payroll.%%'", (founder.org_id,))}
    assert {"payroll.employee_created", "payroll.salary_assigned", "payroll.bank_change_requested",
            "payroll.bank_change_applied", "payroll.run_created", "payroll.run_computed", "payroll.run_submitted",
            "payroll.run_approved", "payroll.run_posted", "payroll.run_paid", "payroll.employee_updated"} <= audited


async def test_rejected_run_returns_to_computed_and_can_be_fixed_and_resubmitted(world):
    founder, cfo, _ = await team(world)
    employee = await add_employee(founder)
    await set_salary(founder, employee["id"], "2024-04-01", basic=30_000, hra=30_000)
    run = await computed_run(founder, "2026-11-01")
    await founder.step_up()
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    await cfo.ok("post", f"/approvals/{run['approval_request_id']}/decide",
                 {"decision": "reject", "version": 1, "comment": "LOP for Ravi is missing"})
    run = await founder.ok("get", f"/payroll/runs/{run['id']}")
    assert run["status"] == "computed" and run["journal_entry_id"] is None
    await founder.ok("put", f"/payroll/runs/{run['id']}/inputs", {"items": [{"employee_id": employee["id"], "lop_days": "2.5"}]})
    assert (await founder.ok("get", f"/payroll/runs/{run['id']}"))["status"] == "draft"
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/compute")
    slip = (await payslips_of(founder, run["id"]))["E001"]
    assert slip["attendance"]["lop_days"] == "2.5" and slip["gross_minor"] == round(60_000_00 * 27.5 / 30)
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    assert run["status"] == "submitted" and run["approval_request_id"]
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    # The submitter may withdraw; cancelling a submitted run withdraws the approval request with it.
    cancelled = await founder.ok("post", f"/payroll/runs/{run['id']}/cancel", {"reason": "wrong month"})
    assert cancelled["status"] == "cancelled" and cancelled["approval_status"] == "cancelled"
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["payroll_locked"] is False
    assert (await founder.ok("post", "/payroll/runs", {"period": "2026-11-01"}, status=201))["status"] == "draft"


async def test_two_approvers_at_once_post_exactly_one_journal(world):
    founder, cfo, _ = await team(world)
    admin = await world.member(founder, "admin", "Second Approver")
    employee = await add_employee(founder)
    await set_salary(founder, employee["id"], "2024-04-01", basic=50_000)
    run = await computed_run(founder, "2026-11-01")
    await founder.step_up()
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    await cfo.step_up()
    await admin.step_up()
    r1, r2 = await asyncio.gather(
        cfo.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1}),
        admin.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1}))
    assert sorted([r1.status_code, r2.status_code]) == [200, 409]
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 1
    assert (await founder.ok("get", f"/payroll/runs/{run['id']}"))["status"] == "posted"


async def test_solo_founder_submit_is_an_audited_self_approval_that_posts_at_once(world):
    founder = await world.founder()
    employee = await add_employee(founder)
    await set_salary(founder, employee["id"], "2024-04-01", basic=30_000, hra=20_000)
    run = await posted_run(founder, "2026-10-01")
    assert run["journal_entry_id"] and run["approval_status"] == "approved"
    marker = world.sql("SELECT detail->>'marker' FROM audit_log WHERE org_id = %s AND action = 'approval.self_approved' "
                       "AND subject_type = 'payroll_run'", (founder.org_id,))
    assert marker == [("solo_self_approved",)]
    # A run with nobody in it has nothing to approve.
    empty = await computed_run(founder, "2023-01-01")
    assert empty["employee_count"] == 0
    assert (await founder.post(f"/payroll/runs/{empty['id']}/submit")).json()["error"]["code"] == "run_empty"


@pytest.mark.security
async def test_an_employee_reads_only_their_own_finalised_payslips(world):
    founder = await world.founder()
    asha = await world.member(founder, "employee", "Asha Employee")
    ravi = await world.member(founder, "employee", "Ravi Employee")
    e1 = await add_employee(founder, "E001", user_id=str(asha.user_id))
    e2 = await add_employee(founder, "E002", user_id=str(ravi.user_id))
    for employee in (e1, e2):
        await set_salary(founder, employee["id"], "2024-04-01", basic=40_000, hra=20_000)
    october = await posted_run(founder, "2026-10-01")
    final = await payslips_of(founder, october["id"])
    november = await computed_run(founder, "2026-11-01")                      # computed, not approved
    draft = await payslips_of(founder, november["id"])

    mine = await asha.ok("get", "/payroll/me/payslips")
    assert [i["id"] for i in mine["items"]] == [final["E001"]["id"]] and mine["total"] == 1
    own = await asha.ok("get", f"/payroll/payslips/{final['E001']['id']}")
    assert own["net_minor"] == final["E001"]["net_minor"] and own["employee"]["employee_code"] == "E001"
    pdf = await asha.get(f"/payroll/payslips/{final['E001']['id']}/pdf")
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF-")
    # Someone else's payslip, an unapproved one, and everything else in payroll: not for them.
    for path in (f"/payroll/payslips/{final['E002']['id']}", f"/payroll/payslips/{final['E002']['id']}/pdf",
                 f"/payroll/payslips/{draft['E001']['id']}"):
        assert (await asha.get(path)).status_code == 404, path
    for path in ("/payroll/employees", f"/payroll/employees/{e1['id']}", "/payroll/runs", f"/payroll/runs/{october['id']}",
                 f"/payroll/runs/{october['id']}/payslips", f"/payroll/employees/{e1['id']}/register", "/payroll/fnf",
                 "/payroll/components", "/payroll/statutory/rules"):
        assert (await asha.get(path)).status_code == 403, path
    assert (await asha.post(f"/payroll/employees/{e1['id']}/reveal")).status_code == 403
    assert (await asha.post("/payroll/runs", {"period": "2026-12-01"})).status_code == 403
    # A member with no payroll permission at all is refused outright.
    outsider = await world.user("Olga Outsider")
    assert (await outsider.get(f"/payroll/payslips/{final['E001']['id']}")).status_code == 403


async def test_missing_statutory_rule_stops_the_run_with_a_clear_error(world):
    founder = await world.founder()
    employee = await add_employee(founder)
    await set_salary(founder, employee["id"], "2024-04-01", basic=100_000)
    run = await founder.ok("post", "/payroll/runs", {"period": "2027-04-01"}, status=201)     # tax year 2027-28: no slabs on file
    failed = await founder.post(f"/payroll/runs/{run['id']}/compute")
    assert failed.status_code == 422
    error = failed.json()["error"]
    assert error["code"] == "statutory_rule_missing" and "will not guess" in error["message"]
    assert error["details"]["code"].startswith("tds.salary.")
    run = await founder.ok("get", f"/payroll/runs/{run['id']}")
    assert run["status"] == "draft" and run["employee_count"] == 0
    assert (await founder.ok("get", f"/payroll/runs/{run['id']}/payslips"))["total"] == 0
    # A state with no professional-tax rule on file stops the run just the same — it is never treated as ₹0.
    goa = await add_employee(founder, "E002", work_state="GA")
    await set_salary(founder, goa["id"], "2024-04-01", basic=50_000)
    november = await founder.ok("post", "/payroll/runs", {"period": "2026-11-01"}, status=201)
    failed = await founder.post(f"/payroll/runs/{november['id']}/compute")
    assert failed.status_code == 422 and failed.json()["error"]["details"] == {
        "code": "pt.slabs", "key": "", "on": "2026-11-30", "state": "GA"}
    # Mark PT and LWF as not applicable for that employee and the run computes.
    await founder.ok("patch", f"/payroll/employees/{goa['id']}", {"pt_applicable": False, "lwf_applicable": False})
    assert (await founder.ok("post", f"/payroll/runs/{november['id']}/compute"))["employee_count"] == 2


async def test_rule_versions_are_snapshotted_and_a_ca_attestation_clears_the_unverified_flag_for_the_workspace(world):
    founder = await world.founder()
    employee = await add_employee(founder)
    await set_salary(founder, employee["id"], "2024-04-01", basic=30_000, hra=20_000)
    run = await computed_run(founder, "2026-11-01")
    assert run["unverified_rules"] is True and len(run["rules_snapshot"]) >= 6
    assert all(c["verification_status"] == "unverified" and c["source_ref"] for c in run["rules_snapshot"])
    slip = (await payslips_of(founder, run["id"]))["E001"]
    assert slip["unverified_rules"] is True and slip["disclaimer"].endswith("confirm with your CA.")
    assert {c["rule_id"] for c in slip["citations"]} <= {c["rule_id"] for c in run["rules_snapshot"]}

    listed = await founder.ok("get", "/payroll/statutory/rules?on=2026-11-30&state=ka")
    assert listed["unverified"] == listed["total"] > 8 and "IN-KA" in {r["jurisdiction"] for r in listed["items"]}
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    rule_id = run["rules_snapshot"][0]["rule_id"]
    body = {"status": "confirmed", "reviewer_name": "CA Priya Nair", "reviewer_membership_no": "123456"}
    assert (await accountant.post(f"/payroll/statutory/rules/{rule_id}/attest", body)).status_code == 403
    await founder.step_up()
    for citation in run["rules_snapshot"]:
        await founder.ok("post", f"/payroll/statutory/rules/{citation['rule_id']}/attest", body, status=201)
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/compute")
    assert run["unverified_rules"] is False
    assert all(c["attestation"] == "confirmed" and c["verification_status"] == "unverified" for c in run["rules_snapshot"])
    # The platform-wide rule is untouched: only a qualified reviewer of the seed can mark it verified.
    assert world.sql(
        "SELECT count(*) FROM statutory_rules WHERE id = ANY(%s) AND verification_status = 'verified'",
        ([c["rule_id"] for c in run["rules_snapshot"]],),
    )[0][0] == 0
    # Another workspace is not affected by this workspace's attestation.
    other = await world.founder("Other Co")
    theirs = await other.ok("get", "/payroll/statutory/rules?on=2026-11-30&state=KA")
    assert theirs["unverified"] == theirs["total"]


async def test_off_cycle_run_pays_a_bonus_with_marginal_tax_and_no_second_professional_tax(world):
    founder = await world.founder()
    employee = await add_employee(founder, joining_date="2026-04-01")
    await set_salary(founder, employee["id"], "2026-04-01", basic=150_000, hra=100_000)
    regular = await posted_run(founder, "2026-11-01")
    regular_slip = (await payslips_of(founder, regular["id"]))["E001"]
    await founder.ok("post", "/payroll/components", {"code": "BONUS", "name": "Performance bonus", "recurring": False,
                                                    "prorated": False}, status=201)
    recurring = await founder.put("/payroll/runs/" + regular["id"] + "/inputs", {"items": [
        {"employee_id": employee["id"], "one_time": [{"component_code": "BONUS", "amount_minor": 1}]}]})
    assert recurring.status_code == 409
    bonus = await posted_run(founder, "2026-11-20", kind="off_cycle", inputs=[
        {"employee_id": employee["id"], "one_time": [{"component_code": "BONUS", "amount_minor": 2_00_000_00, "note": "FY26 H1"}]}])
    assert (bonus["kind"], bonus["seq"], bonus["employee_count"]) == ("off_cycle", 1, 1)
    slip = (await payslips_of(founder, bonus["id"]))["E001"]
    assert slip["number"].endswith("-OC1") and slip["gross_minor"] == 2_00_000_00 and len(slip["earnings"]) == 1
    assert slip["pt_minor"] == 0 and slip["lwf_employee_minor"] == 0 and regular_slip["pt_minor"] > 0
    assert 0 < slip["tds_minor"] < 2_00_000_00 and slip["net_minor"] == slip["gross_minor"] - slip["total_deductions_minor"]
    assert slip["ytd"]["gross_minor"] == regular_slip["gross_minor"] + 2_00_000_00
    second = await founder.ok("post", "/payroll/runs", {"period": "2026-11-01", "kind": "off_cycle"}, status=201)
    assert second["seq"] == 2
    # The December run sees both payslips in its year-to-date tax figures.
    december = (await payslips_of(founder, (await computed_run(founder, "2026-12-01"))["id"]))["E001"]
    assert december["statutory"]["tds"]["tds_already_deducted_minor"] == regular_slip["tds_minor"] + slip["tds_minor"]


async def test_statutory_summary_register_and_due_dates_come_from_rules(world):
    founder = await world.founder()
    ka = await add_employee(founder, "E001")
    mh = await add_employee(founder, "E002", work_state="MH", gender="male")
    await set_salary(founder, ka["id"], "2024-04-01", basic=400_000, hra=300_000)
    await set_salary(founder, mh["id"], "2024-04-01", basic=9_000, hra=9_000)
    assert (await founder.get(f"/payroll/runs/{(await founder.ok('post', '/payroll/runs', {'period': '2026-12-01'}, status=201))['id']}/statutory-summary")).status_code == 409
    run = (await founder.ok("get", "/payroll/runs"))["items"][0]
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/compute")
    slips = await payslips_of(founder, run["id"])
    summary = await founder.ok("get", f"/payroll/runs/{run['id']}/statutory-summary")
    by_state = {r["state"]: r for r in summary["by_state"]}
    assert set(by_state) == {"KA", "MH"} and by_state["KA"]["employees"] == 1
    assert by_state["KA"]["pt_minor"] == slips["E001"]["pt_minor"] and by_state["MH"]["pt_minor"] == slips["E002"]["pt_minor"]
    assert by_state["MH"]["esi_minor"] == slips["E002"]["esi_employee_minor"] + slips["E002"]["statutory"]["esi"]["employer_minor"] > 0
    assert summary["totals"]["tds_minor"] == slips["E001"]["tds_minor"] > 0
    dues = {(d["levy"], d["state"]): d for d in summary["dues"]}
    assert dues[("pf", None)]["due_date"] == "2027-01-15" and dues[("esi", None)]["due_date"] == "2027-01-15"
    assert dues[("tds_salary", None)]["due_date"] == "2027-01-07"
    assert dues[("pt", "KA")]["due_date"] == "2027-01-20" and dues[("pt", "MH")]["due_date"] == "2026-12-31"
    assert dues[("lwf", "KA")]["due_date"] == "2027-01-15" and dues[("lwf", "MH")]["rule"]["jurisdiction"] == "IN-MH"
    assert all(d["rule"]["source_ref"] for d in summary["dues"]) and summary["unverified_rules"] is True
    assert dues[("pf", None)]["amount_minor"] == summary["totals"]["pf_minor"]

    await founder.step_up()
    await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    register = await founder.ok("get", f"/payroll/employees/{ka['id']}/register?on=2026-12-15")
    assert (register["tax_year"], register["regime"], register["option"], register["total"]) == ("2026-27", "ITA_2025", "new", 1)
    assert register["totals"]["tds_minor"] == slips["E001"]["tds_minor"] and register["totals"]["gross_minor"] == 700_000_00
    assert (await founder.ok("get", f"/payroll/employees/{ka['id']}/register?on=2025-12-15"))["regime"] == "ITA_1961"
