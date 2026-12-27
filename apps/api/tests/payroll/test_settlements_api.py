"""Full-and-final settlements over the API: work out, hold, submit, pay, and cancel without losing the employee."""

from __future__ import annotations

from tests.payroll.support import add_employee, journal_lines, set_salary


async def leaver(actor, **over):
    employee = await add_employee(actor)
    await set_salary(actor, employee["id"], "2024-04-01", basic=60_000, hra=40_000)
    return employee, {"employee_id": employee["id"], "last_working_day": "2026-12-10", "exit_reason": "resignation", **over}


async def test_settlement_is_previewed_saved_held_submitted_and_paid(world):
    founder = await world.founder()
    employee, body = await leaver(founder, leave_encashment_days="4", notice_recovery_days="5",
                                  one_time=[{"component_code": "VARIABLE", "amount_minor": 500_000, "note": "Bonus"}])
    preview = await founder.ok("post", "/payroll/fnf/preview", body)
    assert (await founder.ok("get", "/payroll/fnf"))["total"] == 0  # a preview stores nothing
    codes = {line["code"] for line in preview["earnings"]} | {line["code"] for line in preview["deductions"]}
    assert {"LEAVE_ENCASHMENT", "NOTICE_RECOVERY", "VARIABLE"} <= codes

    saved = await founder.ok("post", "/payroll/fnf", body, status=201)
    assert saved["status"] == "computed" and saved["net_minor"] == preview["totals"]["net_minor"] > 0
    changed = await founder.ok("put", f"/payroll/fnf/{saved['id']}", {**body, "one_time": []})
    assert changed["total_earnings_minor"] == saved["total_earnings_minor"] - 500_000

    await founder.step_up()
    await founder.ok("post", f"/payroll/fnf/{saved['id']}/hold", {"reason": "Laptop not returned"})
    held = await founder.post(f"/payroll/fnf/{saved['id']}/submit")
    assert held.status_code == 409 and held.json()["error"]["code"] == "settlement_on_hold"
    await founder.ok("post", f"/payroll/fnf/{saved['id']}/release", {"reason": "Laptop returned"})

    approved = await founder.ok("post", f"/payroll/fnf/{saved['id']}/submit")
    assert approved["status"] == "approved" and approved["journal_entry_id"] and approved["payslip_id"]
    late = await founder.post(f"/payroll/fnf/{saved['id']}/cancel", {"reason": "Changed our mind"})
    assert late.status_code == 409
    paid = await founder.ok("post", f"/payroll/fnf/{saved['id']}/pay", {"paid_on": "2026-12-15"})
    assert paid["status"] == "paid"
    lines = await journal_lines(founder, paid["payment_entry_id"])
    assert lines
    assert (await founder.ok("get", f"/payroll/employees/{employee['id']}"))["status"] == "exited"


async def test_cancelling_a_settlement_keeps_the_employee_on_payroll(world):
    founder = await world.founder()
    employee, body = await leaver(founder)
    path = f"/payroll/employees/{employee['id']}"
    first = await founder.ok("post", "/payroll/fnf", body, status=201)
    assert (await founder.ok("get", path))["exit_date"] == "2026-12-10"
    await founder.ok("put", f"/payroll/fnf/{first['id']}", {**body, "last_working_day": "2026-12-12"})
    await founder.ok("post", f"/payroll/fnf/{first['id']}/cancel", {"reason": "Decided to stay"})
    after = await founder.ok("get", path)
    assert (after["exit_date"], after["exit_reason"], after["status"]) == (None, None, "active")

    # A leaving date that was on file before the settlement comes back as it was.
    await founder.ok("patch", path, {"exit_date": "2027-03-31", "exit_reason": "contract_end"})
    second = await founder.ok("post", "/payroll/fnf", body, status=201)
    await founder.ok("post", f"/payroll/fnf/{second['id']}/cancel", {"reason": "Wrong date"})
    after = await founder.ok("get", path)
    assert (after["exit_date"], after["exit_reason"]) == ("2027-03-31", "contract_end")
