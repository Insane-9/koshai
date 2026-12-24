"""Red-flag scan, compliance calendar, scenario simulator, CA review brief, tenant isolation."""

from __future__ import annotations

import hashlib
import uuid
from datetime import date, timedelta

import pytest

from koshai.modules.copilot import compliance
from tests.helpers import cr, dr


async def _seed_flags(founder) -> None:
    await founder.journal([dr("bank_primary", 100000), cr("owner_capital", 100000)], narration="Capital")
    await founder.journal([dr("bank_primary", 50000), cr("director_loan", 50000)], narration="Loan from founder")
    await founder.journal([dr("suspense", 5000), cr("bank_primary", 5000)], narration="Unknown UPI debit")
    await founder.journal([dr("meals_expense", 2500), cr("bank_primary", 2500)], narration="Netflix family plan")
    await founder.journal([dr("travel_expense", 15000), cr("cash_on_hand", 15000)], narration="Cab hire paid in cash")


async def _seed_clean(founder) -> None:
    await founder.journal([dr("bank_primary", 100000), cr("owner_capital", 100000)], narration="Capital")
    await founder.journal([dr("bank_primary", 40000), cr("revenue_services", 40000)], narration="Invoice INV-1")
    await founder.journal([dr("cloud_expense", 8000), cr("bank_primary", 8000)], narration="AWS hosting")
    await founder.journal([dr("cash_on_hand", 2000), cr("bank_primary", 2000)], narration="Petty cash")
    await founder.journal([dr("office_expense", 1500), cr("cash_on_hand", 1500)], narration="Printer paper")


@pytest.mark.asyncio
async def test_red_flags_on_seeded_data(world) -> None:
    founder = await world.founder()
    await _seed_flags(founder)
    res = await founder.ok("get", "/copilot/red-flags")
    by_code = {f["code"]: f for f in res["items"]}
    assert {"suspense_balance", "negative_cash", "personal_expense", "founder_loan_movement",
            "large_cash_expense"} <= by_code.keys()
    assert by_code["suspense_balance"]["amount_minor"] == 500000
    assert by_code["negative_cash"]["account"]["code"] == "1000" and by_code["negative_cash"]["amount_minor"] == -1500000
    assert by_code["personal_expense"]["review_only"] is True and by_code["personal_expense"]["count"] == 1
    assert by_code["personal_expense"]["evidence"][0]["narration"] == "Netflix family plan"
    assert by_code["founder_loan_movement"]["received_minor"] == 5000000
    big = by_code["large_cash_expense"]
    assert big["amount_minor"] == 1500000 and big["evidence"][0]["rule"]["code"] == "copilot.cash_expense_limit"
    assert big["evidence"][0]["limit_minor"] < 1500000  # the limit came from the rule, not code
    assert big["citation"] and big["citation"]["topic"] == "cash_payments"
    assert all(set(f) >= {"severity", "code", "title", "detail"} for f in res["items"])  # web shape
    # the ledger figures in the flags are the SQL figures
    suspense = world.sql("SELECT sum(l.debit_minor - l.credit_minor) FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id "
                         "AND a.id = l.account_id WHERE l.org_id = %s AND a.subtype = 'suspense'", (founder.org_id,))[0][0]
    assert by_code["suspense_balance"]["amount_minor"] == suspense


@pytest.mark.asyncio
async def test_no_red_flags_on_a_clean_ledger(world) -> None:
    founder = await world.founder()
    assert (await founder.ok("get", "/copilot/red-flags"))["items"] == []
    await _seed_clean(founder)
    res = await founder.ok("get", "/copilot/red-flags")
    assert res["items"] == [] and res["total"] == 0
    assert any(n["code"] == "unverified_statutory_rules" for n in res["notices"])


@pytest.mark.asyncio
async def test_calendar_differs_by_entity_type(world) -> None:
    company = await world.founder()
    llp = await world.user("Lata Partner")
    await llp.ok("post", "/onboarding/workspace", {"name": "Lata & Co LLP", "entity_type": "llp", "state_code": "MH",
                                                   "industry": "agency"})
    await llp.refresh_session()
    on = "2026-04-15"
    a = await company.ok("get", "/copilot/calendar", params={"as_of": on, "horizon_days": 365})
    b = await llp.ok("get", "/copilot/calendar", params={"as_of": on, "horizon_days": 365})
    keys_a, keys_b = {i["rule_key"] for i in a["items"]}, {i["rule_key"] for i in b["items"]}
    assert {"roc_aoc4", "roc_mgt7", "itr_company"} <= keys_a and not {"llp_form8", "llp_form11"} & keys_a
    assert {"llp_form8", "llp_form11", "itr_non_audit"} <= keys_b and not {"roc_aoc4", "itr_company"} & keys_b
    assert a["facts"]["entity_type"] == "pvt_ltd" and b["facts"]["entity_type"] == "llp"
    # web shape
    assert all({"key", "title", "due_date", "authority", "verification_status", "note"} <= set(i) for i in a["items"])
    assert {i["verification_status"] for i in a["items"]} == {"unverified"}
    # FY 2025-26 company return comes from the 1961-Act rule, FY 2026-27 instalments from the 2025-Act rule
    itr = [i for i in a["items"] if i["rule_key"] == "itr_company"]
    assert itr and itr[0]["regime"] == "ITA_1961" and itr[0]["due_date"] == "2026-10-31"
    adv = [i for i in a["items"] if i["rule_key"] == "advance_tax" and i["due_date"] >= "2026-04-01"]
    assert adv and {i["regime"] for i in adv} == {"ITA_2025"}
    assert [i["due_date"] for i in adv][:2] == ["2026-06-15", "2026-09-15"]
    tds_march = [i for i in a["items"] if i["key"] == "tds_deposit:2026-03"]
    assert tds_march and tds_march[0]["due_date"] == "2026-04-30" and tds_march[0]["regime"] == "ITA_1961"
    assert tds_march[0]["applicability"] == "to_confirm"


@pytest.mark.asyncio
async def test_calendar_follows_the_profile_turnover_and_completions(world) -> None:
    founder = await world.founder()
    on = "2026-07-01"
    base = await founder.ok("get", "/copilot/calendar", params={"as_of": on})
    keys = {i["rule_key"] for i in base["items"]}
    assert "gstr1_monthly" in keys and "gstr1_qrmp" not in keys
    assert "pf_deposit" not in keys  # headcount 0, not registered
    await founder.ok("put", "/copilot/compliance-profile", {"gst_registered": True, "gst_filing": "qrmp",
                                                             "tds_deductor": False, "pf_registered": True,
                                                             "annual_turnover_minor": 2_00_00_00_000_00})
    cal = await founder.ok("get", "/copilot/calendar", params={"as_of": on, "horizon_days": 200})
    keys = {i["rule_key"] for i in cal["items"]}
    assert {"gstr1_qrmp", "gstr3b_qrmp", "gst_pmt06", "pf_deposit", "tax_audit_report"} <= keys
    assert not {"gstr1_monthly", "tds_deposit", "tds_return"} & keys
    assert next(i for i in cal["items"] if i["rule_key"] == "gstr3b_qrmp")["jurisdiction"] == "IN-KA"
    assert all(i["applicability"] == "applies" for i in cal["items"] if i["rule_key"].startswith("gst"))
    target = next(i for i in cal["items"] if i["rule_key"] == "gstr1_qrmp")
    await founder.ok("post", "/copilot/calendar/completions",
                     {"occurrence_key": target["key"], "due_date": target["due_date"], "completed_on": "2026-07-10",
                      "evidence_note": "Filed on the GST portal", "reference": "ARN AA290726000001"}, status=201)
    again = await founder.ok("get", "/copilot/calendar", params={"as_of": on, "horizon_days": 200})
    done = next(i for i in again["items"] if i["key"] == target["key"])
    assert done["status"] == "completed" and done["completion"]["reference"] == "ARN AA290726000001"
    dup = await founder.post("/copilot/calendar/completions",
                             {"occurrence_key": target["key"], "due_date": target["due_date"], "completed_on": "2026-07-10",
                              "evidence_note": "again"})
    assert dup.status_code == 409


def test_schedule_arithmetic() -> None:
    occ = compliance.occurrences({"type": "monthly", "day": 31, "month_offset": 1}, date(2027, 1, 1), date(2027, 3, 31))
    assert [o[1] for o in occ] == [date(2027, 1, 31), date(2027, 2, 28), date(2027, 3, 31)]
    occ = compliance.occurrences({"type": "quarterly", "day": 22, "month_offset": 1}, date(2026, 7, 1), date(2027, 5, 1))
    assert [o[1] for o in occ] == [date(2026, 7, 22), date(2026, 10, 22), date(2027, 1, 22), date(2027, 4, 22)]
    occ = compliance.occurrences({"type": "annual", "month": 12, "day": 31, "year_offset": 0}, date(2026, 1, 1),
                                 date(2027, 12, 31))
    assert [(o[1], o[3]) for o in occ] == [(date(2026, 12, 31), "FY 2025-26"), (date(2027, 12, 31), "FY 2026-27")]


@pytest.mark.asyncio
async def test_hire_scenario_uses_the_payroll_ctc_modeller(world) -> None:
    founder = await world.founder()
    body = {"kind": "hire", "as_of": "2026-12-01",
            "hire": {"count": 25, "lines": [{"code": "BASIC", "monthly_minor": 25_000_00},
                                            {"code": "HRA", "monthly_minor": 10_000_00, "is_wage": False}]}}
    sim = await founder.ok("post", "/copilot/simulate", body)
    model = await founder.ok("post", "/payroll/ctc/model", {
        "on": "2026-12-01", "state": "KA",
        "lines": [{"code": "BASIC", "label": "Basic", "monthly_minor": 25_000_00, "is_wage": True},
                  {"code": "HRA", "label": "Hra", "monthly_minor": 10_000_00, "is_wage": False}]})
    per = sim["cost"]["per_employee"]
    assert per["monthly_cost_to_company_minor"] == model["month"]["cost_to_company_minor"]
    assert sim["cost"]["total"]["annual_cost_to_company_minor"] == model["annual"]["cost_to_company_minor"] * 25
    assert sim["headcount"] == {"before": 0, "after": 25, "source": "active employees"}
    starts = {o["rule_key"] for o in sim["obligations"]["starts"]}
    assert {"pf_deposit", "esi_deposit"} <= starts  # thresholds come from the rules' min_headcount
    assert any(c["topic"] == "epf" for c in sim["citations"])

    small = await founder.ok("post", "/copilot/simulate", {**body, "hire": {"count": 2, "monthly_gross_minor": 40_000_00}})
    assert "pf_deposit" not in {o["rule_key"] for o in small["obligations"]["starts"]}


@pytest.mark.asyncio
async def test_turnover_and_fundraise_scenarios(world) -> None:
    founder = await world.founder()
    sim = await founder.ok("post", "/copilot/simulate", {"kind": "turnover", "as_of": "2026-12-01",
                                                         "annual_turnover_minor": 50_00_00_000_00})
    assert "tax_audit_report" in {o["rule_key"] for o in sim["obligations"]["starts"]}
    assert sim["turnover"]["after_minor"] == 50_00_00_000_00
    fund = await founder.ok("post", "/copilot/simulate", {"kind": "fundraise", "as_of": "2026-12-01",
                                                          "fundraise": {"amount_minor": 5_00_00_000_00,
                                                                        "foreign_investors": True}})
    topics = {c["topic"] for c in fund["citations"]}
    assert {"equity_fundraise", "fdi"} <= topics and fund["ca_checklist"]
    bad = await founder.post("/copilot/simulate", {"kind": "hire"})
    assert bad.status_code == 422


@pytest.mark.asyncio
async def test_ca_review_brief_pdf_is_stored_with_its_hash(world) -> None:
    founder = await world.founder()
    await _seed_flags(founder)
    brief = await founder.ok("post", "/copilot/briefs", status=201)
    assert brief["fiscal_year_label"] and brief["red_flags_count"] >= 5
    assert brief["object_id"] and len(brief["sha256"]) == 64
    obj = world.sql("SELECT encode(sha256, 'hex'), size_bytes, purpose, mime FROM stored_objects WHERE org_id = %s AND id = %s",
                    (founder.org_id, brief["object_id"]))[0]
    assert obj[0] == brief["sha256"] and obj[1] == brief["size_bytes"] and obj[2] == "ca_brief"
    assert obj[3] == "application/pdf"
    r = await founder.get(f"/copilot/briefs/{brief['id']}/pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF-")
    assert hashlib.sha256(r.content).hexdigest() == brief["sha256"]
    cash = int(world.sql("SELECT coalesce(sum(l.debit_minor - l.credit_minor), 0) FROM ledger_lines l JOIN accounts a "
                         "ON a.org_id = l.org_id AND a.id = l.account_id WHERE l.org_id = %s AND a.is_cash",
                         (founder.org_id,))[0][0])
    assert brief["summary"]["figures"][0]["amount_minor"] == cash
    listed = await founder.ok("get", "/copilot/briefs")
    assert listed["items"][0]["id"] == brief["id"]


@pytest.mark.security
@pytest.mark.asyncio
async def test_tenant_isolation(world) -> None:
    a = await world.founder("Alpha Labs")
    b = await world.founder("Beta Works")
    await a.journal([dr("bank_primary", 777777), cr("owner_capital", 777777)], narration="Alpha capital")
    await _seed_flags(a)
    asked = await a.ok("post", "/copilot/ask", {"question": "What is my cash position?"})
    brief = await a.ok("post", "/copilot/briefs", status=201)

    res_b = await b.ok("post", "/copilot/ask", {"question": "What is my cash position?"})
    assert all(f["amount_minor"] == 0 for f in res_b["figures"])
    assert "7,77,777" not in res_b["answer"]
    assert (await b.ok("get", "/copilot/red-flags"))["items"] == []
    assert (await b.get(f"/copilot/sessions/{asked['session_id']}")).status_code == 404
    assert (await b.post("/copilot/ask", {"question": "cash?", "session_id": str(asked["session_id"])})).status_code == 404
    assert (await b.get(f"/copilot/briefs/{brief['id']}")).status_code == 404
    assert (await b.get(f"/copilot/briefs/{brief['id']}/pdf")).status_code == 404
    assert (await b.ok("get", "/copilot/briefs"))["items"] == []
    assert [s["id"] for s in (await b.ok("get", "/copilot/sessions"))["items"]] == [res_b["session_id"]]
    # another workspace's entity id is not usable
    other_entity = world.sql("SELECT id FROM entities WHERE org_id = %s LIMIT 1", (a.org_id,))[0][0]
    r = await b.post("/copilot/ask", {"question": "cash?", "entity_id": str(other_entity)})
    assert r.status_code == 404
    r = await b.get("/copilot/red-flags", params={"entity_id": str(uuid.uuid4())})
    assert r.status_code == 404


@pytest.mark.security
@pytest.mark.asyncio
async def test_role_checks(world) -> None:
    founder = await world.founder()
    employee = await world.member(founder, "employee", "Esha Employee")
    for method, path, body in (("post", "/copilot/ask", {"question": "What is my cash position?"}),
                               ("get", "/copilot/red-flags", None), ("get", "/copilot/calendar", None),
                               ("post", "/copilot/briefs", None),
                               ("post", "/copilot/simulate", {"kind": "turnover", "annual_turnover_minor": 1})):
        r = await (employee.post(path, body) if method == "post" else employee.get(path))
        assert r.status_code == 403, path
    approver = await world.member(founder, "approver", "Arun Approver")
    assert (await approver.get("/copilot/calendar")).status_code == 200
    assert (await approver.post("/copilot/briefs")).status_code == 403
    assert (await approver.put("/copilot/compliance-profile", {"gst_registered": True})).status_code == 403
    r = await approver.post("/copilot/simulate", {"kind": "hire", "hire": {"count": 1, "monthly_gross_minor": 100}})
    assert r.status_code == 403 and r.json()["error"]["code"] == "payroll_access_required"
    on = (date.today() - timedelta(days=0)).isoformat()
    assert (await founder.get("/copilot/calendar", params={"as_of": on, "horizon_days": 9999})).status_code == 422
