"""Employees: encrypted identifiers, masking, reveal under step-up, bank changes under dual control,
tenant isolation, auditor read-only access, regime election."""

from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.payroll.support import (
    add_employee,
    approve,
    computed_run,
    expire_step_up,
    payslips_of,
    posted_run,
    set_bank,
    set_salary,
)

pytestmark = pytest.mark.security

PAN, UAN, ACCOUNT, IFSC = "ABCDE1234F", "100200300400", "50100987654321", "HDFC0001234"
SECRETS = (PAN, UAN, ACCOUNT, IFSC)
PAYROLL_TABLES = ("employees", "employee_bank_changes", "employee_locations", "employee_tax_elections",
                  "salary_assignments", "salary_assignment_lines", "pay_components", "payroll_runs", "payroll_run_inputs",
                  "payslips", "payslip_adjustments", "payroll_carry_forwards", "payroll_arrears", "fnf_settlements",
                  "payroll_settings")


async def test_identifiers_are_encrypted_at_rest_masked_everywhere_and_never_in_the_audit_log(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    employee = await add_employee(founder, pan=PAN.lower(), uan=UAN)
    assert employee["pan_masked"] == "••••••234F" and employee["uan_masked"] == "••••••0400"
    assert not {"pan", "uan", "pan_enc", "uan_enc", "bank_account_enc", "bank_ifsc_enc", "bank_account_bidx"} & employee.keys()
    change = await set_bank(founder, employee["id"], ACCOUNT, approver=cfo, ifsc=IFSC)
    assert change["bank_account_masked"] == "••••••4321" and ACCOUNT not in str(change)
    await set_salary(founder, employee["id"], "2024-04-01", basic=60_000, hra=40_000)
    run = await computed_run(founder, "2026-11-01")
    await founder.step_up()
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    await approve(cfo, run["approval_request_id"])
    await cfo.ok("post", f"/payroll/runs/{run['id']}/bank-file", status=201)
    slip = (await payslips_of(founder, run["id"]))["E001"]

    # Every API representation is masked.
    surfaces = [await founder.ok("get", f"/payroll/employees/{employee['id']}"), await founder.ok("get", "/payroll/employees"),
                await founder.ok("get", f"/payroll/employees/{employee['id']}/bank-changes"), slip,
                await founder.ok("get", f"/payroll/runs/{run['id']}"), await founder.ok("get", "/approvals?view=all"),
                await cfo.ok("get", f"/approvals/{change['approval_request_id']}")]
    for surface in surfaces:
        assert not any(secret in str(surface) for secret in SECRETS)
    assert slip["employee"]["pan_masked"] == "••••••234F" and slip["employee"]["bank_account_masked"] == "••••••4321"

    # Nothing in the database holds the plaintext: not the payroll tables, not the audit log, not the outbox.
    org = founder.org_id
    for table in (*PAYROLL_TABLES, "audit_log", "approval_requests", "events", "notifications", "security_events", "stored_objects"):
        for (text,) in world.sql(f"SELECT t::text FROM {table} t WHERE org_id = %s", (org,)):
            assert not any(secret in text for secret in SECRETS), table
    row = world.sql("SELECT pan_enc, uan_enc, bank_account_enc, bank_ifsc_enc, pan_last4, bank_account_last4 FROM employees WHERE org_id = %s", (org,))[0]
    for blob, secret in zip(row[:4], SECRETS, strict=True):
        assert blob is not None and secret.encode() not in bytes(blob) and len(bytes(blob)) > len(secret) + 16
    assert row[4:] == ("234F", "4321")

    # Aadhaar numbers are never accepted, and there is nowhere to put one.
    refused = await founder.post("/payroll/employees", {"employee_code": "E777", "full_name": "X", "employment_type": "permanent",
                                                        "joining_date": "2026-01-01", "work_state": "KA", "aadhaar": "123412341234"})
    assert refused.status_code == 422
    assert world.sql("SELECT count(*) FROM information_schema.columns WHERE table_schema = 'public' "
                     "AND (column_name ILIKE '%%aadhaar%%' OR column_name ILIKE '%%aadhar%%')")[0][0] == 0

    # Reveal: payroll.pii.read + fresh step-up, and it is audited without the values.
    assert (await accountant.post(f"/payroll/employees/{employee['id']}/reveal")).status_code == 403
    expire_step_up(world, cfo)
    cold = await cfo.post(f"/payroll/employees/{employee['id']}/reveal")
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    await cfo.step_up()
    revealed = await cfo.ok("post", f"/payroll/employees/{employee['id']}/reveal")
    assert (revealed["pan"], revealed["uan"], revealed["bank_account"], revealed["bank_ifsc"]) == SECRETS
    audit = world.sql("SELECT actor_user_id, detail FROM audit_log WHERE org_id = %s AND action = 'payroll.pii_revealed'", (org,))
    assert len(audit) == 1 and audit[0][0] == cfo.user_id
    assert audit[0][1]["fields"] == ["bank_account", "bank_ifsc", "pan", "uan"] and not any(s in str(audit[0][1]) for s in SECRETS)
    # Replacing an identifier is audited by name only.
    await founder.ok("patch", f"/payroll/employees/{employee['id']}", {"pan": "ZZZZZ9999Z"})
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["pan_masked"] == "••••••999Z"
    assert world.sql("SELECT count(*) FROM audit_log WHERE org_id = %s AND detail::text LIKE '%%ZZZZZ9999Z%%'", (org,))[0][0] == 0


async def test_bank_details_change_only_through_maker_checker_with_step_up(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    employee = await add_employee(founder)
    other = await add_employee(founder, "E002")
    # There is no direct path: the employee API has no bank fields at all.
    assert (await founder.patch(f"/payroll/employees/{employee['id']}", {"bank_account": ACCOUNT})).status_code == 422
    assert (await founder.post("/payroll/employees", {"employee_code": "E9", "full_name": "X", "employment_type": "permanent",
                                                      "joining_date": "2026-01-01", "work_state": "KA",
                                                      "bank_account_enc": "00"})).status_code == 422
    expire_step_up(world, founder)
    body = {"account_number": ACCOUNT, "ifsc": IFSC, "bank_name": "HDFC Bank", "reason": "First salary account"}
    cold = await founder.post(f"/payroll/employees/{employee['id']}/bank-change", body)
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    change = await founder.ok("post", f"/payroll/employees/{employee['id']}/bank-change", body, status=201)
    assert change["status"] == "pending" and change["approval_status"] == "pending"
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["has_bank_details"] is False
    again = await founder.post(f"/payroll/employees/{employee['id']}/bank-change", body)
    assert again.status_code == 409 and again.json()["error"]["code"] == "bank_change_pending"

    rid = change["approval_request_id"]
    own = await founder.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] in ("sod_violation", "not_an_approver")
    expire_step_up(world, cfo)
    cold = await cfo.post(f"/approvals/{rid}/decide", {"decision": "approve", "version": 1})
    assert cold.status_code == 403 and cold.json()["error"]["code"] == "step_up_required"
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["has_bank_details"] is False
    await approve(cfo, rid)
    detail = await founder.ok("get", f"/payroll/employees/{employee['id']}")
    assert detail["has_bank_details"] and detail["bank_account_masked"] == "••••••4321" and detail["pending_bank_change"] is False

    # A rejected change leaves the approved details in place.
    await founder.step_up()
    swap = await founder.ok("post", f"/payroll/employees/{employee['id']}/bank-change",
                            {"account_number": "999988887777", "ifsc": "SBIN0000001"}, status=201)
    await cfo.ok("post", f"/approvals/{swap['approval_request_id']}/decide",
                 {"decision": "reject", "version": 1, "comment": "Not confirmed with the employee"})
    history = (await founder.ok("get", f"/payroll/employees/{employee['id']}/bank-changes"))["items"]
    assert [h["status"] for h in history] == ["rejected", "approved"]
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["bank_account_masked"] == "••••••4321"

    # The same account on a second employee is flagged to the approver and recorded as a security event.
    shared = await founder.ok("post", f"/payroll/employees/{other['id']}/bank-change", body, status=201)
    assert shared["also_used_by"] == ["E001"]
    assert (await cfo.ok("get", f"/approvals/{shared['approval_request_id']}"))["summary"]["also_used_by"] == ["E001"]
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'payroll_shared_bank_account'", (founder.org_id,))[0][0] == 1

    # A swap approved while payroll awaits payout is refused: the approval is vetoed and stays pending.
    await set_salary(founder, employee["id"], "2024-04-01", basic=50_000)
    await set_salary(founder, other["id"], "2024-04-01", basic=50_000)
    run = await computed_run(founder, "2026-11-01")
    run = await founder.ok("post", f"/payroll/runs/{run['id']}/submit")
    await cfo.step_up()
    vetoed = await cfo.post(f"/approvals/{shared['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert vetoed.status_code == 409 and vetoed.json()["error"]["code"] == "payroll_locked"
    assert (await founder.ok("get", f"/payroll/employees/{other['id']}"))["has_bank_details"] is False
    assert (await cfo.ok("get", f"/approvals/{shared['approval_request_id']}"))["status"] == "pending"


async def test_solo_workspace_bank_change_is_applied_at_once_and_marked_self_approved(world):
    founder = await world.founder()
    employee = await add_employee(founder)
    change = await set_bank(founder, employee["id"], ACCOUNT)
    assert change["approval_status"] == "approved"
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["bank_account_masked"] == "••••••4321"
    applied = world.sql("SELECT detail->>'resolution' FROM audit_log WHERE org_id = %s AND action = 'payroll.bank_change_applied'", (founder.org_id,))
    assert applied == [("solo_self_approved",)]


async def test_cross_tenant_access_is_not_found_at_the_api_and_invisible_in_sql(world):
    a = await world.founder("Alpha Pvt Ltd")
    b = await world.founder("Bravo LLP")
    employee = await add_employee(a, pan=PAN)
    await set_salary(a, employee["id"], "2024-04-01", basic=60_000, hra=40_000)
    await set_bank(a, employee["id"], ACCOUNT)
    run = await posted_run(a, "2026-11-01")
    slip = (await payslips_of(a, run["id"]))["E001"]
    settlement = await a.ok("post", "/payroll/fnf", {"employee_id": employee["id"], "last_working_day": "2026-12-10",
                                                    "exit_reason": "resignation"}, status=201)
    component = (await a.ok("get", "/payroll/components"))["items"][0]

    gets = [f"/payroll/employees/{employee['id']}", f"/payroll/employees/{employee['id']}/salary",
            f"/payroll/employees/{employee['id']}/locations", f"/payroll/employees/{employee['id']}/bank-changes",
            f"/payroll/employees/{employee['id']}/gratuity", f"/payroll/employees/{employee['id']}/register",
            f"/payroll/employees/{employee['id']}/tax-elections", f"/payroll/runs/{run['id']}",
            f"/payroll/runs/{run['id']}/payslips", f"/payroll/runs/{run['id']}/statutory-summary",
            f"/payroll/runs/{run['id']}/inputs", f"/payroll/payslips/{slip['id']}", f"/payroll/payslips/{slip['id']}/pdf",
            f"/payroll/fnf/{settlement['id']}"]
    for path in gets:
        assert (await b.get(path)).status_code == 404, path
    await b.step_up()
    posts = [(f"/payroll/employees/{employee['id']}/reveal", None),
             (f"/payroll/employees/{employee['id']}/bank-change", {"account_number": "111122223333", "ifsc": IFSC}),
             (f"/payroll/employees/{employee['id']}/salary", {"effective_from": "2026-12-01", "lines": [{"component_code": "BASIC", "monthly_minor": 1}]}),
             (f"/payroll/employees/{employee['id']}/locations", {"state_code": "MH", "effective_from": "2027-01-01"}),
             (f"/payroll/runs/{run['id']}/compute", None), (f"/payroll/runs/{run['id']}/submit", None),
             (f"/payroll/runs/{run['id']}/pay", {}), (f"/payroll/runs/{run['id']}/bank-file", None),
             (f"/payroll/runs/{run['id']}/cancel", {"reason": "not mine"}),
             (f"/payroll/fnf/{settlement['id']}/submit", None), (f"/payroll/fnf/{settlement['id']}/hold", {"reason": "not mine"}),
             ("/payroll/fnf", {"employee_id": employee["id"], "last_working_day": "2026-12-10", "exit_reason": "resignation"})]
    for path, body in posts:
        assert (await b.post(path, body)).status_code == 404, path
    assert (await b.patch(f"/payroll/employees/{employee['id']}", {"designation": "pwned"})).status_code == 404
    assert (await b.patch(f"/payroll/components/{component['id']}", {"name": "pwned"})).status_code == 404
    assert (await b.get(f"/payroll/runs/{run['id']}/bank-file")).status_code == 404
    # B cannot pull A's employee into its own run, nor link A's cost objects.
    b_run = await b.ok("post", "/payroll/runs", {"period": "2026-11-01"}, status=201)
    smuggle = await b.put(f"/payroll/runs/{b_run['id']}/inputs", {"items": [{"employee_id": employee["id"], "lop_days": 1}]})
    assert smuggle.status_code == 422 and smuggle.json()["error"]["code"] == "unknown_employee"
    assert (await b.ok("get", "/payroll/employees"))["total"] == 0 and (await b.ok("get", "/payroll/fnf"))["total"] == 0
    assert (await b.ok("get", "/payroll/runs"))["total"] == 1

    # Raw SQL as the app role pinned to B: A's payroll rows do not exist and cannot be written or referenced.
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        for table in PAYROLL_TABLES:
            assert await tx.fetch_val(f"SELECT count(*) FROM {table} WHERE org_id = %(o)s", {"o": a.org_id}) == 0, table
        assert await tx.execute("UPDATE employees SET full_name = 'pwned' WHERE id = %(i)s", {"i": employee["id"]}) == 0
        assert await tx.execute("DELETE FROM payslips WHERE id = %(i)s", {"i": slip["id"]}) == 0
        assert await tx.fetch_val("SELECT app.employee_payroll_locked(%(e)s)", {"e": employee["id"]}) is False
    for statement, state in (
            ("INSERT INTO employees (org_id, entity_id, employee_code, full_name, employment_type, joining_date, work_state) "
             "SELECT %(o)s, entity_id, 'X1', 'x', 'permanent', current_date, 'KA' FROM employees LIMIT 1", None),
            ("INSERT INTO payroll_run_inputs (org_id, run_id, employee_id) VALUES (app.current_org(), %(r)s, %(e)s)", "23503"),
            ("INSERT INTO pay_components (org_id, code, name, kind) VALUES (%(o)s, 'EVIL', 'x', 'earning')", "42501")):
        async with world.container.db.tenant(b.org_id, b.user_id) as tx:
            if state is None:                      # nothing to copy from: A's employees are invisible
                assert await tx.execute(statement, {"o": a.org_id}) == 0
                continue
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement, {"o": a.org_id, "r": b_run["id"], "e": employee["id"]})
        assert exc.value.sqlstate == state, statement
    # A's ciphertext is useless to B even if it were copied across: the key and the binding differ.
    blob = world.sql("SELECT pan_enc FROM employees WHERE id = %s", (employee["id"],))[0][0]
    theirs = await add_employee(b, "B001")
    world.sql("UPDATE employees SET pan_enc = %s, pan_last4 = '234F' WHERE id = %s", (blob, theirs["id"]))
    leaked = await b.post(f"/payroll/employees/{theirs['id']}/reveal")
    assert leaked.status_code == 500 and PAN not in leaked.text


async def test_auditor_reads_masked_payroll_but_can_change_nothing_and_reveal_nothing(world):
    founder = await world.founder()
    employee = await add_employee(founder, pan=PAN, uan=UAN)
    await set_salary(founder, employee["id"], "2024-04-01", basic=60_000, hra=40_000)
    await set_bank(founder, employee["id"], ACCOUNT)
    run = await posted_run(founder, "2026-11-01")
    slip = (await payslips_of(founder, run["id"]))["E001"]
    await founder.ok("post", f"/payroll/runs/{run['id']}/bank-file", status=201)
    auditor = await world.member(founder, "auditor", "Anita Auditor")

    for path in ("/payroll/employees", f"/payroll/employees/{employee['id']}", f"/payroll/employees/{employee['id']}/salary",
                 f"/payroll/employees/{employee['id']}/register", f"/payroll/employees/{employee['id']}/gratuity",
                 "/payroll/components", "/payroll/settings", "/payroll/runs", f"/payroll/runs/{run['id']}",
                 f"/payroll/runs/{run['id']}/payslips", f"/payroll/runs/{run['id']}/statutory-summary",
                 f"/payroll/payslips/{slip['id']}", "/payroll/statutory/rules", "/payroll/fnf"):
        response = await auditor.get(path)
        assert response.status_code == 200, path
        assert not any(secret in response.text for secret in SECRETS)
    assert (await auditor.get(f"/payroll/payslips/{slip['id']}/pdf")).content.startswith(b"%PDF-")

    await auditor.step_up()
    writes = [("post", "/payroll/employees", {"employee_code": "A1", "full_name": "x", "employment_type": "permanent",
                                              "joining_date": "2026-01-01", "work_state": "KA"}),
              ("patch", f"/payroll/employees/{employee['id']}", {"designation": "x"}),
              ("post", f"/payroll/employees/{employee['id']}/salary", {"effective_from": "2027-01-01", "lines": [{"component_code": "BASIC", "monthly_minor": 1}]}),
              ("post", f"/payroll/employees/{employee['id']}/bank-change", {"account_number": "111122223333", "ifsc": IFSC}),
              ("post", f"/payroll/employees/{employee['id']}/reveal", None),
              ("post", "/payroll/runs", {"period": "2026-12-01"}), ("post", f"/payroll/runs/{run['id']}/pay", {}),
              ("post", f"/payroll/runs/{run['id']}/bank-file", None), ("post", "/payroll/ctc/model", {"lines": [], "state": "KA"}),
              ("post", "/payroll/fnf", {"employee_id": employee["id"], "last_working_day": "2026-12-10", "exit_reason": "resignation"}),
              ("put", "/payroll/settings", {"leave_encashment_divisor_days": 26, "notice_pay_divisor_days": 30, "notice_pay_basis": "gross"})]
    for method, path, body in writes:
        response = await getattr(auditor, method)(path, body)
        assert response.status_code == 403, (method, path, response.text[:200])
    # The role catalogue gives auditors every "*.read" permission; identifiers and the bank file stay closed anyway.
    download = await auditor.get(f"/payroll/runs/{run['id']}/bank-file")
    assert download.status_code == 403 and ACCOUNT not in download.text
    # Bypass the API: the auditor database role cannot write payroll tables at all.
    async with world.container.db.tenant(founder.org_id, auditor.user_id, db_role="auditor") as tx:
        assert await tx.fetch_val("SELECT count(*) FROM payslips") == 1
        for statement in ("UPDATE employees SET full_name = 'x'", "DELETE FROM payroll_runs",
                          "INSERT INTO pay_components (org_id, code, name, kind) VALUES (app.current_org(), 'EVIL', 'x', 'earning')",
                          "UPDATE payslips SET net_minor = 0", "UPDATE fnf_settlements SET on_hold = false",
                          "INSERT INTO payroll_settings (org_id) VALUES (app.current_org())"):
            await tx.execute("SAVEPOINT s")
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement)
            assert exc.value.sqlstate == "42501", statement
            await tx.execute("ROLLBACK TO SAVEPOINT s")


async def test_entity_scope_and_role_permissions_are_enforced_on_every_surface(world):
    founder = await world.founder()
    employee = await add_employee(founder)
    await set_salary(founder, employee["id"], "2024-04-01", basic=60_000)
    run = await computed_run(founder, "2026-11-01")
    scoped = await world.member(founder, "finance_manager", "Scoped Manager")
    world.sql("UPDATE memberships SET entity_scope = ARRAY[%s]::uuid[] WHERE user_id = %s", (uuid.uuid4(), scoped.user_id))
    assert (await scoped.ok("get", "/payroll/employees"))["total"] == 0 and (await scoped.ok("get", "/payroll/runs"))["total"] == 0
    for path in (f"/payroll/employees/{employee['id']}", f"/payroll/runs/{run['id']}", f"/payroll/runs/{run['id']}/payslips"):
        assert (await scoped.get(path)).status_code == 404, path
    assert (await scoped.post("/payroll/employees", {"employee_code": "S1", "full_name": "x", "employment_type": "permanent",
                                                     "joining_date": "2026-01-01", "work_state": "KA"})).status_code == 422
    approver = await world.member(founder, "approver", "Arun Approver")     # approves spend, holds no payroll rights
    for method, path, body in (("get", "/payroll/employees", None), ("get", f"/payroll/runs/{run['id']}", None),
                               ("post", "/payroll/runs", {"period": "2026-12-01"}),
                               ("post", "/payroll/ctc/model", {"lines": [{"code": "BASIC", "monthly_minor": 1}], "state": "KA"}),
                               ("post", f"/payroll/employees/{employee['id']}/reveal", None)):
        response = await (approver.get(path) if method == "get" else approver.post(path, body))
        assert response.status_code == 403, path
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    assert (await accountant.ok("get", f"/payroll/employees/{employee['id']}"))["employee_code"] == "E001"
    assert (await accountant.post(f"/payroll/statutory/rules/{uuid.uuid4()}/attest",
                                  {"status": "confirmed", "reviewer_name": "x"})).status_code == 403
    assert (await founder.get("/payroll/employees", headers={})).status_code == 200
    anonymous = world.client()
    assert (await anonymous.get("/api/v1/payroll/employees")).status_code == 401


async def test_employee_validation_and_regime_election_follow_the_rule_on_file(world):
    founder = await world.founder()
    employee = await add_employee(founder, joining_date="2025-04-01")
    assert (await founder.post("/payroll/employees", {"employee_code": "E001", "full_name": "Dup", "employment_type": "permanent",
                                                      "joining_date": "2026-01-01", "work_state": "KA"})).status_code == 409
    bad = [{"employment_type": "fixed_term"}, {"work_state": "Karnataka"}, {"pan": "12345"}, {"uan": "12"},
           {"cost_center_id": str(uuid.uuid4())}, {"user_id": str(uuid.uuid4())}, {"vpf_rate_bps": 500, "vpf_fixed_minor": 100}]
    for extra in bad:
        response = await founder.post("/payroll/employees", {"employee_code": "E050", "full_name": "X", "employment_type": "permanent",
                                                             "joining_date": "2026-01-01", "work_state": "KA", **extra})
        assert response.status_code == 422, extra
    await set_salary(founder, employee["id"], "2025-04-01", basic=150_000, hra=150_000)
    assert (await founder.post(f"/payroll/employees/{employee['id']}/salary", {
        "effective_from": "2025-04-01", "lines": [{"component_code": "BASIC", "monthly_minor": 1}]})).json()["error"]["code"] == "salary_revision_exists"
    assert (await founder.post(f"/payroll/employees/{employee['id']}/salary", {
        "effective_from": "2025-03-01", "lines": [{"component_code": "BASIC", "monthly_minor": 1}]})).status_code == 422
    assert (await founder.post(f"/payroll/employees/{employee['id']}/salary", {
        "effective_from": "2027-01-01", "lines": [{"component_code": "VARIABLE", "monthly_minor": 1}]})).json()["error"]["code"] == "component_not_recurring"

    # Elections are per tax year; the regime (1961 Act / 2025 Act) follows the year.
    old_2026 = await founder.ok("put", f"/payroll/employees/{employee['id']}/tax-election",
                                {"on": "2026-06-01", "option": "old", "declared_deductions_minor": 1_50_000_00})
    assert (old_2026["regime"], old_2026["tax_year"], old_2026["tax_year_start"]) == ("ITA_2025", "2026-27", "2026-04-01")
    assert old_2026["unverified_rules"] is True and len(old_2026["rules"]) == 2
    assert (await founder.put(f"/payroll/employees/{employee['id']}/tax-election", {"on": "2026-06-01", "option": "flat"})).status_code == 422
    missing = await founder.put(f"/payroll/employees/{employee['id']}/tax-election", {"on": "2027-06-01", "option": "new"})
    assert missing.status_code == 422 and missing.json()["error"]["code"] == "statutory_rule_missing"

    # Pay March 2026 under the default (new) regime, then try to switch that year to the old regime.
    await founder.ok("post", "/ledger/fiscal-years", {"any_date": "2026-03-01"}, status=201)
    march = await posted_run(founder, "2026-03-01")
    april = await computed_run(founder, "2026-04-01")
    slips = {**{"mar": (await payslips_of(founder, march["id"]))["E001"]}, "apr": (await payslips_of(founder, april["id"]))["E001"]}
    assert (slips["mar"]["tax_regime"], slips["mar"]["tax_option"], slips["mar"]["tax"]["tax_year"]) == ("ITA_1961", "new", "2025-26")
    assert (slips["apr"]["tax_regime"], slips["apr"]["tax_option"], slips["apr"]["tax"]["tax_year"]) == ("ITA_2025", "old", "2026-27")
    assert slips["apr"]["statutory"]["tds"]["declared_deductions_minor"] == 1_50_000_00
    switch = await founder.put(f"/payroll/employees/{employee['id']}/tax-election", {"on": "2026-03-15", "option": "old"})
    assert switch.status_code == 409
    error = switch.json()["error"]
    assert error["code"] == "regime_switch_not_allowed" and error["details"]["rule"]["code"] == "tds.salary.regime_election"
    assert error["details"]["rule"]["regime"] == "ITA_1961" and error["details"]["current_option"] == "new"
    # Re-stating the same regime with new declarations stays possible; so does a year with no payslips yet.
    await founder.ok("put", f"/payroll/employees/{employee['id']}/tax-election",
                     {"on": "2026-03-15", "option": "new", "previous_employer_income_minor": 5_00_000_00})
    await founder.ok("put", f"/payroll/employees/{employee['id']}/tax-election", {"on": "2026-06-01", "option": "new"})
    assert [(e["tax_year_start"], e["option"]) for e in (await founder.ok("get", f"/payroll/employees/{employee['id']}/tax-elections"))["items"]] == [
        ("2026-04-01", "new"), ("2025-04-01", "new")]
