"""Cost accounting: roll-up through the org tree, dimension profitability, standard-cost
variance and overhead allocation (the ₹100-across-three case included)."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st

from koshai.modules.accounting.costing import variance_figures
from tests.accounting.support import TODAY, add_node, approve, audit_actions, balance, month_end, month_start
from tests.helpers import cr, dr

FROM, TO = month_start(TODAY).isoformat(), month_end(TODAY).isoformat()
RANGE = f"date_from={FROM}&date_to={TO}"


# --- cost-centre roll-up ---------------------------------------------------------------


async def test_cost_centre_rollup_through_a_three_level_tree(world):
    founder = await world.founder()
    eng = add_node(world, founder, "ENG", kind="department")
    platform = add_node(world, founder, "PLATFORM", kind="cost_center", parent=eng)
    sre = add_node(world, founder, "SRE", kind="team", parent=platform)
    sales = add_node(world, founder, "SALES", kind="department")
    await founder.journal([dr("salaries_expense", 1000, cost_center_id=str(eng)), cr("bank_primary", 1000)])
    await founder.journal([dr("cloud_expense", 2000, cost_center_id=str(platform)), cr("bank_primary", 2000)])
    await founder.journal([dr("software_expense", 3000, cost_center_id=str(sre)), cr("bank_primary", 3000)])
    await founder.journal([dr("bank_primary", 10000), cr("revenue_services", 10000, cost_center_id=str(sre))])
    await founder.journal([dr("bank_primary", 4000), cr("revenue_services", 4000, cost_center_id=str(sales))])
    await founder.journal([dr("rent_expense", 500), cr("bank_primary", 500)])        # nobody's cost centre

    report = await founder.ok("get", f"/reports/cost-centers?{RANGE}")
    roots = {n["code"]: n for n in report["tree"]}
    assert set(roots) == {"ENG", "SALES"}
    eng_node = roots["ENG"]
    plat_node = eng_node["children"][0]
    sre_node = plat_node["children"][0]
    assert (eng_node["depth"], plat_node["depth"], sre_node["depth"]) == (0, 1, 2)
    # direct: only what was tagged to the node itself
    assert eng_node["direct"]["expense_minor"] == 100_000 and eng_node["direct"]["income_minor"] == 0
    assert plat_node["direct"]["sections"]["opex"] == 200_000
    assert sre_node["direct"] == sre_node["rollup"] and sre_node["rollup"]["net_minor"] == 700_000
    # roll-up: a department includes its cost centres and their teams
    assert plat_node["rollup"]["expense_minor"] == 500_000 and plat_node["rollup"]["income_minor"] == 1_000_000
    assert eng_node["rollup"]["expense_minor"] == 600_000 and eng_node["rollup"]["net_minor"] == 400_000
    assert eng_node["rollup"]["sections"] == {"revenue": 1_000_000, "cogs": 0, "payroll": 100_000, "opex": 500_000,
                                              "depreciation": 0, "interest": 0, "other_income": 0, "other_expense": 0}
    assert roots["SALES"]["rollup"]["net_minor"] == 400_000
    assert report["unassigned"]["expense_minor"] == 50_000
    assert report["total"]["net_minor"] == 750_000
    assert report["checks"]["ties_to_profit_and_loss"] is True

    detail = await founder.ok("get", f"/reports/cost-centers/{eng}?{RANGE}")
    assert detail["summary"]["net_profit_minor"] == 400_000 and [n["code"] for n in detail["included"]] == ["ENG", "PLATFORM", "SRE"]
    assert {s["key"]: s["total_minor"] for s in detail["sections"]}["opex"] == 500_000
    direct = await founder.ok("get", f"/reports/cost-centers/{eng}?{RANGE}&rollup=false")
    assert direct["summary"]["net_profit_minor"] == -100_000
    assert (await founder.get(f"/reports/cost-centers/{founder.org_id}?{RANGE}")).status_code == 404


# --- project / SKU / job profitability -------------------------------------------------


async def _dimension(actor, kind, code, standard_cost_minor=None):
    body = {"kind": kind, "code": code, "name": f"{code} {kind}"}
    if standard_cost_minor is not None:
        body["standard_cost_minor"] = standard_cost_minor
    return (await actor.ok("post", "/ledger/dimensions", body, status=201))["id"]


async def test_project_profitability_revenue_direct_cost_and_margin(world):
    founder = await world.founder()
    apollo = await _dimension(founder, "project", "APOLLO")
    zeus = await _dimension(founder, "project", "ZEUS")
    await founder.journal([dr("accounts_receivable", 30000), cr("revenue_services", 30000, project_id=apollo)])
    await founder.journal([dr("direct_costs", 10000, project_id=apollo), cr("bank_primary", 10000)])
    await founder.journal([dr("travel_expense", 2000, project_id=apollo), cr("bank_primary", 2000)])
    await founder.journal([dr("direct_costs", 500, project_id=zeus), cr("bank_primary", 500)])      # cost, no revenue yet
    await founder.journal([dr("bank_primary", 7000), cr("revenue_services", 7000)])                 # untagged

    report = await founder.ok("get", f"/reports/profitability?dimension=project&{RANGE}")
    by = {i["code"]: i for i in report["items"]}
    assert by["APOLLO"]["revenue_minor"] == 3_000_000 and by["APOLLO"]["direct_cost_minor"] == 1_000_000
    assert by["APOLLO"]["gross_margin_minor"] == 2_000_000 and by["APOLLO"]["gross_margin_bps"] == 6667
    assert by["APOLLO"]["other_cost_minor"] == 200_000 and by["APOLLO"]["contribution_minor"] == 1_800_000
    assert by["APOLLO"]["contribution_bps"] == 6000
    assert by["ZEUS"]["gross_margin_minor"] == -50_000 and by["ZEUS"]["gross_margin_bps"] is None   # no revenue: null, not ∞
    assert report["unassigned"]["revenue_minor"] == 700_000
    assert report["overall"]["revenue_minor"] == 3_700_000 and report["overall"]["direct_cost_minor"] == 1_050_000


async def test_sku_unit_economics_use_line_quantities(world):
    founder = await world.founder("Chai Co", "d2c")
    sku = await _dimension(founder, "sku", "MASALA-250G")
    await founder.journal([dr("bank_primary", 9000), cr("revenue_sales", 9000, sku_id=sku, quantity_milli=30_000)])
    await founder.journal([dr("cogs", 4200, sku_id=sku, quantity_milli=30_000), cr("inventory", 4200)])
    item = (await founder.ok("get", f"/reports/profitability?dimension=sku&{RANGE}"))["items"][0]
    assert item["revenue_quantity_milli"] == 30_000 and item["revenue_per_unit_minor"] == 30_000      # ₹300 a unit
    assert item["direct_cost_per_unit_minor"] == 14_000 and item["gross_margin_bps"] == 5333


# --- standard vs actual ----------------------------------------------------------------


def test_price_and_volume_variance_arithmetic_is_exact():
    # Standard ₹50.00/unit. Made 1,200 units for ₹66,000 against a plan of 1,000 units.
    v = variance_figures(standard_cost_minor=5000, actual_cost_minor=6_600_000, actual_quantity_milli=1_200_000,
                         planned_quantity_milli=1_000_000)
    assert v["actual_unit_cost_minor"] == 5500
    assert v["standard_cost_at_actual_minor"] == 6_000_000 and v["price_variance_minor"] == 600_000
    assert v["price_variance_bps"] == 1000 and v["price_status"] == "unfavourable"
    assert v["volume_variance_minor"] == 1_000_000 and v["total_variance_minor"] == 1_600_000
    # Cheaper than standard and fewer units than planned: both favourable (negative).
    v = variance_figures(standard_cost_minor=5000, actual_cost_minor=3_600_000, actual_quantity_milli=800_000,
                         planned_quantity_milli=1_000_000)
    assert (v["price_variance_minor"], v["volume_variance_minor"], v["total_variance_minor"]) == (-400_000, -1_000_000, -1_400_000)
    assert v["price_status"] == v["volume_status"] == v["total_status"] == "favourable"
    # Rounding: ₹33.33 × 0.333 units = 1109.889 paise -> 1110 (half-up, once for the period).
    v = variance_figures(standard_cost_minor=3333, actual_cost_minor=1110, actual_quantity_milli=333, planned_quantity_milli=None)
    assert v["standard_cost_at_actual_minor"] == 1110 and v["price_status"] == "on_standard"
    assert v["volume_variance_minor"] is None and v["reason"] == "no_planned_quantity"
    assert variance_figures(standard_cost_minor=None, actual_cost_minor=10, actual_quantity_milli=0,
                            planned_quantity_milli=5)["reason"] == "no_standard_cost"


@given(std=st.integers(0, 10**7), cost=st.integers(0, 10**12), qty=st.integers(0, 10**9), plan=st.integers(0, 10**9))
def test_price_plus_volume_always_equals_total_variance(std, cost, qty, plan):
    v = variance_figures(standard_cost_minor=std, actual_cost_minor=cost, actual_quantity_milli=qty, planned_quantity_milli=plan)
    assert v["price_variance_minor"] + v["volume_variance_minor"] == v["total_variance_minor"]
    assert all(isinstance(v[k], int) for k in ("price_variance_minor", "volume_variance_minor", "total_variance_minor"))


async def test_standard_vs_actual_from_the_ledger(world):
    founder = await world.founder("Chai Co", "manufacturing")
    sku = await _dimension(founder, "sku", "TIN-500G", standard_cost_minor=5000)
    job = await _dimension(founder, "job", "JOB-42")
    await founder.journal([dr("cogs_materials", 36000, sku_id=sku, quantity_milli=700_000), cr("inventory_raw", 36000)])
    posted = await founder.journal([dr("cogs_materials", 30000, sku_id=sku, quantity_milli=500_000), cr("inventory_raw", 30000)])
    await founder.journal([dr("cogs_materials", 1000, job_id=job), cr("inventory_raw", 1000)])
    await founder.ok("put", "/cost/volume-plans", {"plans": [
        {"dimension_id": sku, "month": FROM, "planned_quantity_milli": 1_000_000}]})

    report = await founder.ok("get", f"/reports/cost-variance?kind=sku&{RANGE}")
    row = report["items"][0]
    assert row["actual_cost_minor"] == 6_600_000 and row["actual_quantity_milli"] == 1_200_000
    assert (row["price_variance_minor"], row["volume_variance_minor"], row["total_variance_minor"]) == (600_000, 1_000_000, 1_600_000)
    assert report["totals"]["total_variance_minor"] == 1_600_000

    # A reversal takes both the cost and the quantity back out (the kernel negates quantities).
    await founder.ok("post", f"/ledger/journals/{posted['posted_entry_id']}/reverse", {"on": TODAY.isoformat(), "reason": "wrong batch"})
    row = (await founder.ok("get", f"/reports/cost-variance?kind=sku&{RANGE}"))["items"][0]
    assert row["actual_cost_minor"] == 3_600_000 and row["actual_quantity_milli"] == 700_000
    assert row["price_variance_minor"] == 100_000 and row["volume_variance_minor"] == -1_500_000

    # Jobs: no standard on file -> an honest "cannot say", then set one through the API.
    jobs = await founder.ok("get", f"/reports/cost-variance?kind=job&{RANGE}")
    assert jobs["items"][0]["price_variance_minor"] is None and jobs["items"][0]["reason"] == "no_standard_cost"
    assert jobs["items"][0]["lines_without_quantity"] == 1
    patched = await founder.ok("patch", f"/cost/dimensions/{job}", {"standard_cost_minor": 90_000})
    assert patched["standard_cost_minor"] == 90_000
    assert "accounting.dimension_updated" in audit_actions(world, founder)
    assert (await founder.patch(f"/cost/dimensions/{founder.org_id}", {"standard_cost_minor": 1})).status_code == 404


# --- overhead allocation ---------------------------------------------------------------


async def _three_centres(world, founder):
    return [add_node(world, founder, code) for code in ("CC-A", "CC-B", "CC-C")]


async def test_hundred_rupees_across_three_cost_centres_posts_3334_3333_3333(world):
    founder = await world.founder()
    centres = await _three_centres(world, founder)
    await founder.journal([dr("rent_expense", "100.00"), cr("bank_primary", "100.00")], narration="Office rent")
    rule = await founder.ok("post", "/cost/allocation-rules", {
        "name": "Rent by equal share", "pool_account": "rent_expense", "driver": "equal",
        "targets": [{"cost_center_id": str(c)} for c in centres]}, status=201)

    preview = await founder.ok("get", f"/cost/allocation-rules/{rule['id']}/preview?{RANGE}")
    assert preview["pool_minor"] == 10_000
    assert [t["amount_minor"] for t in preview["targets"]] == [3334, 3333, 3333]
    assert preview["checks"] == {"parts_sum_to_pool": True, "difference_minor": 0, "journal_total_minor": 10_000}
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 1  # preview posts nothing

    run = await founder.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    assert run["status"] == "posted" and run["resolution"] == "solo_self_approved" and len(run["entries"]) == 1
    entry = await founder.ok("get", f"/ledger/journals/{run['entries'][0]['entry_id']}")
    assert entry["entry_type"] == "adjustment" and entry["source_type"] == "cost_allocation"
    assert [(line["cost_center_id"], line["debit_minor"], line["credit_minor"]) for line in entry["lines"]] == [
        (str(centres[0]), 3334, 0), (str(centres[1]), 3333, 0), (str(centres[2]), 3333, 0), (None, 0, 10_000)]
    assert sum(line["debit_minor"] - line["credit_minor"] for line in entry["lines"]) == 0      # balances to 0.00

    # The books still say ₹100.00 of rent; only its cost-centre tagging moved.
    assert await balance(founder, "rent_expense") == 10_000
    tree = await founder.ok("get", f"/reports/cost-centers?{RANGE}")
    assert [n["direct"]["expense_minor"] for n in tree["tree"]] == [3334, 3333, 3333]
    assert tree["unassigned"]["expense_minor"] == 0 and tree["checks"]["ties_to_profit_and_loss"]
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True

    # The pool is drained: a second run of the same period has nothing left to allocate.
    again = await founder.post(f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO})
    assert again.status_code == 422 and again.json()["error"]["code"] == "nothing_to_allocate"
    actions = audit_actions(world, founder)
    assert actions == ["accounting.allocation_rule_created", "accounting.cost_allocation_submitted",
                       "accounting.cost_allocation_posted"]


async def test_weighted_pool_cost_centre_keeps_each_account_and_sums_exactly(world):
    founder = await world.founder()
    a, b, c = await _three_centres(world, founder)
    shared = add_node(world, founder, "SHARED")
    await founder.journal([dr("rent_expense", "1000.01", cost_center_id=str(shared)), cr("bank_primary", "1000.01")])
    await founder.journal([dr("utilities_expense", "77.77", cost_center_id=str(shared)), cr("bank_primary", "77.77")])
    await founder.journal([dr("rent_expense", 50), cr("bank_primary", 50)])       # untagged: not in this pool
    rule = await founder.ok("post", "/cost/allocation-rules", {
        "name": "Shared services", "pool_cost_center_id": str(shared), "driver": "weights",
        "targets": [{"cost_center_id": str(a), "weight": 5}, {"cost_center_id": str(b), "weight": 3},
                    {"cost_center_id": str(c), "weight": 0}]}, status=201)
    preview = await founder.ok("get", f"/cost/allocation-rules/{rule['id']}/preview?{RANGE}")
    assert preview["pool_minor"] == 107_778
    by_account = {x["code"]: x["parts_minor"] for x in preview["accounts"]}
    assert by_account == {"6100": [62501, 37500, 0], "6180": [4861, 2916, 0]}
    assert all(sum(parts) == pool for parts, pool in zip(by_account.values(), (100_001, 7777), strict=True))
    assert [t["share_bps"] for t in preview["targets"]] == [6250, 3750, 0]
    await founder.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    tree = {n["code"]: n["direct"]["expense_minor"] for n in (await founder.ok("get", f"/reports/cost-centers?{RANGE}"))["tree"]}
    assert tree == {"CC-A": 67362, "CC-B": 40416, "CC-C": 0, "SHARED": 0}


async def test_headcount_and_revenue_drivers(world):
    founder = await world.founder()
    a, b, c = await _three_centres(world, founder)
    team = add_node(world, founder, "CC-A-TEAM", kind="team", parent=a)
    for node, holders in ((a, 1), (team, 2), (b, 1)):
        for _ in range(holders):
            world.sql("INSERT INTO positions (org_id, node_id, title, holder_user_id) VALUES (%s, %s, 'Engineer', %s)",
                      (founder.org_id, node, founder.user_id))
    world.sql("INSERT INTO positions (org_id, node_id, title) VALUES (%s, %s, 'Vacant seat')", (founder.org_id, c))
    await founder.journal([dr("software_expense", 400), cr("bank_primary", 400)])
    targets = [{"cost_center_id": str(x)} for x in (a, b, c)]
    by_heads = await founder.ok("post", "/cost/allocation-rules", {
        "name": "Software by headcount", "pool_account": "software_expense", "driver": "headcount", "targets": targets}, status=201)
    preview = await founder.ok("get", f"/cost/allocation-rules/{by_heads['id']}/preview?{RANGE}")
    assert [t["weight"] for t in preview["targets"]] == [3, 1, 0]       # A includes its team; vacant seats do not count
    assert [t["amount_minor"] for t in preview["targets"]] == [30_000, 10_000, 0]

    by_revenue = await founder.ok("post", "/cost/allocation-rules", {
        "name": "Software by revenue", "pool_account": "software_expense", "driver": "revenue", "targets": targets}, status=201)
    none_yet = await founder.get(f"/cost/allocation-rules/{by_revenue['id']}/preview?{RANGE}")
    assert none_yet.status_code == 422 and none_yet.json()["error"]["code"] == "no_allocation_basis"
    await founder.journal([dr("bank_primary", 900), cr("revenue_services", 600, cost_center_id=str(b)),
                           cr("revenue_services", 300, cost_center_id=str(c))])
    preview = await founder.ok("get", f"/cost/allocation-rules/{by_revenue['id']}/preview?{RANGE}")
    assert [t["amount_minor"] for t in preview["targets"]] == [0, 26_667, 13_333]


async def test_allocation_rule_validation_and_lifecycle(world):
    founder = await world.founder()
    a, b, _ = await _three_centres(world, founder)
    locked = add_node(world, founder, "CC-LOCKED", status="locked")
    base = {"name": "Rent", "pool_account": "rent_expense", "driver": "equal"}
    bad = [
        ({**base, "targets": [{"cost_center_id": str(a)}, {"cost_center_id": str(a)}]}, "invalid"),
        ({**base, "pool_account": "bank_primary", "targets": [{"cost_center_id": str(a)}]}, "pool_not_expense"),
        ({**base, "targets": [{"cost_center_id": str(locked)}]}, "cost_center_unavailable"),
        ({**base, "targets": [{"cost_center_id": str(founder.org_id)}]}, "unknown_cost_center"),
        ({"name": "No pool", "driver": "equal", "targets": [{"cost_center_id": str(a)}]}, "invalid"),
        ({**base, "driver": "weights", "targets": [{"cost_center_id": str(a), "weight": 0}]}, "invalid"),
    ]
    for body, code in bad:
        r = await founder.post("/cost/allocation-rules", body)
        assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text
    rule = await founder.ok("post", "/cost/allocation-rules", {**base, "targets": [{"cost_center_id": str(a)}]}, status=201)
    updated = await founder.ok("put", f"/cost/allocation-rules/{rule['id']}", {
        **base, "name": "Rent split", "targets": [{"cost_center_id": str(b), "weight": 2}, {"cost_center_id": str(a), "weight": 1}]})
    assert [t["code"] for t in updated["targets"]] == ["CC-B", "CC-A"]         # order is preserved: it decides the odd paisa
    assert (await founder.ok("get", "/cost/allocation-rules"))["total"] == 1

    await founder.journal([dr("rent_expense", 10), cr("bank_primary", 10)])
    outside = await founder.get(f"/cost/allocation-rules/{rule['id']}/preview?{RANGE}&entry_date=2020-01-01")
    assert outside.status_code == 422 and outside.json()["error"]["code"] == "entry_date_outside_period"
    # A target that gets locked after the rule was written stops the allocation instead of posting untagged.
    world.sql("UPDATE org_nodes SET status = 'locked' WHERE id = %s", (b,))
    blocked = await founder.post(f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO})
    assert blocked.status_code == 422 and blocked.json()["error"]["code"] == "cost_center_unavailable"

    assert (await founder.delete(f"/cost/allocation-rules/{rule['id']}")).status_code == 204
    assert (await founder.ok("get", "/cost/allocation-rules"))["total"] == 0
    archived = await founder.get(f"/cost/allocation-rules/{rule['id']}/preview?{RANGE}")
    assert archived.status_code == 409 and archived.json()["error"]["code"] == "rule_archived"


@pytest.mark.security
async def test_team_allocation_waits_for_a_second_approver_and_maker_cannot_approve(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    centres = await _three_centres(world, founder)
    proposal = await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    await approve(cfo, proposal["approval_request_id"])
    rule = await founder.ok("post", "/cost/allocation-rules", {
        "name": "Rent", "pool_account": "rent_expense", "driver": "equal",
        "targets": [{"cost_center_id": str(c)} for c in centres]}, status=201)
    run = await founder.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    assert run["status"] == "pending" and run["approval_status"] == "pending" and run["entries"] == []
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s", (founder.org_id,))[0][0] == 1

    own = await founder.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] in ("sod_violation", "not_an_approver")
    duplicate = await founder.post(f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO})
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "run_pending"

    # The books move before the approver gets to it: the stale proposal must not post.
    more = await founder.journal([dr("rent_expense", 50), cr("bank_primary", 50)])
    await approve(cfo, more["approval_request_id"])
    stale = await cfo.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "books_changed"
    await founder.ok("post", f"/approvals/{run['approval_request_id']}/cancel")
    assert (await founder.ok("get", f"/accounting/runs/{run['id']}"))["status"] == "cancelled"

    fresh = await founder.ok("post", f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}, status=201)
    await approve(cfo, fresh["approval_request_id"])
    posted = await founder.ok("get", f"/accounting/runs/{fresh['id']}")
    assert posted["status"] == "posted" and posted["amount_minor"] == 15_000 and len(posted["entries"]) == 1
    listing = await founder.ok("get", "/accounting/runs?kind=cost_allocation")
    assert [r["status"] for r in listing["items"]] == ["posted", "cancelled"] and listing["total"] == 2


async def test_concurrent_allocation_runs_post_exactly_once(world):
    import asyncio

    founder = await world.founder()
    centres = await _three_centres(world, founder)
    await founder.journal([dr("rent_expense", "100.00"), cr("bank_primary", "100.00")])
    rule = await founder.ok("post", "/cost/allocation-rules", {
        "name": "Rent", "pool_account": "rent_expense", "driver": "equal",
        "targets": [{"cost_center_id": str(c)} for c in centres]}, status=201)
    responses = await asyncio.gather(*[
        founder.post(f"/cost/allocation-rules/{rule['id']}/run", {"date_from": FROM, "date_to": TO}) for _ in range(6)])
    codes = sorted(r.status_code for r in responses)
    assert codes.count(201) == 1 and all(c in (201, 409, 422) for c in codes), codes
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND source_type = 'cost_allocation'",
                     (founder.org_id,))[0][0] == 1
    assert world.sql("SELECT count(*) FROM accounting_runs WHERE org_id = %s AND status = 'posted'", (founder.org_id,))[0][0] == 1
    tree = await founder.ok("get", f"/reports/cost-centers?{RANGE}")
    assert sorted(n["direct"]["expense_minor"] for n in tree["tree"]) == [3333, 3333, 3334] and tree["unassigned"]["expense_minor"] == 0
