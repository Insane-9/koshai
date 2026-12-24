"""Multi-entity consolidation and intercompany eliminations."""

from __future__ import annotations

import pytest

from tests.accounting.support import TODAY, add_entity, approve, audit_actions, default_entity, month_start
from tests.helpers import cr, dr

AS_OF = TODAY.isoformat()
FROM = month_start(TODAY).isoformat()


async def _group(world, founder):
    """Parent (default entity) and a subsidiary, with intercompany accounts in the shared chart."""
    parent, sub = default_entity(world, founder), add_entity(world, founder, "Acme Retail Pvt Ltd")
    for body in (
        {"code": "1150", "name": "Due from group companies", "type": "asset", "subtype": "other_current_asset"},
        {"code": "2150", "name": "Due to group companies", "type": "liability", "subtype": "accrual"},
        {"code": "4090", "name": "Intercompany revenue", "type": "income", "subtype": "revenue"},
        {"code": "6990", "name": "Intercompany charges", "type": "expense", "subtype": "opex"},
    ):
        await founder.ok("post", "/ledger/accounts", body, status=201)
    return parent, sub


async def _trial_balance(actor, entity=None) -> dict[str, int]:
    path = f"/reports/trial-balance?as_of={AS_OF}" + (f"&entity_id={entity}" if entity else "")
    return {r["code"]: r["debit_minor"] - r["credit_minor"] for r in (await actor.ok("get", path))["rows"]}


async def test_consolidation_worksheet_and_intercompany_elimination(world):
    founder = await world.founder()
    parent, sub = await _group(world, founder)
    # Outside business in both entities.
    await founder.journal([dr("bank_primary", 100_000), cr("owner_capital", 100_000)], entity_id=str(parent))
    await founder.journal([dr("bank_primary", 40_000), cr("revenue_services", 40_000)], entity_id=str(sub))
    # The parent bills the subsidiary ₹50,000 of management fees; the subsidiary has booked only ₹45,000 so far.
    await founder.journal([dr("1150", 50_000), cr("4090", 50_000)], entity_id=str(parent), narration="Mgmt fee to sub")
    await founder.journal([dr("6990", 45_000), cr("2150", 45_000)], entity_id=str(sub), narration="Mgmt fee from parent")

    before = await founder.ok("get", f"/consolidation/balance-sheet?as_of={AS_OF}")
    assert before["eliminations"] == {"included": False, "entity_id": None, "reason": "no eliminations have been posted"}
    assert before["checks"]["balanced"] and before["total_assets_minor"] == 19_000_000   # grossed up by the IC receivable

    pair = await founder.ok("post", "/consolidation/intercompany-links", {
        "kind": "account_pair", "label": "Group current accounts", "account_a": "1150", "account_b": "2150"}, status=201)
    await founder.ok("post", "/consolidation/intercompany-links", {
        "kind": "account_pair", "label": "Management fees", "account_a": "6990", "account_b": "4090"}, status=201)
    assert pair["account_a_code"] == "1150" and (await founder.ok("get", "/consolidation/intercompany-links"))["total"] == 2

    preview = await founder.ok("get", f"/consolidation/eliminations/preview?as_of={AS_OF}")
    pairs = {p["label"]: p for p in preview["pairs"]}
    assert pairs["Group current accounts"]["account_a"]["amount_minor"] == 5_000_000
    assert pairs["Group current accounts"]["account_b"]["amount_minor"] == 4_500_000
    assert pairs["Group current accounts"]["matched_minor"] == 4_500_000              # the smaller side; nothing is plugged
    assert pairs["Group current accounts"]["unreconciled_minor"] == 500_000
    assert pairs["Management fees"]["matched_minor"] == 4_500_000 and preview["unreconciled_minor"] == 1_000_000
    assert {(a["code"], a["amount_minor"]) for a in preview["adjustments"]} == {
        ("1150", -4_500_000), ("2150", 4_500_000), ("4090", 4_500_000), ("6990", -4_500_000)}
    assert preview["checks"] == {"balanced": True, "targets_balanced": True}
    assert preview["elimination_entity_id"] is None            # previewing creates nothing

    parent_before, sub_before = await _trial_balance(founder, parent), await _trial_balance(founder, sub)
    run = await founder.ok("post", "/consolidation/eliminations", {"as_of": AS_OF}, status=201)
    assert run["status"] == "posted" and run["amount_minor"] == 9_000_000
    entry = await founder.ok("get", f"/ledger/journals/{run['entries'][0]['entry_id']}")
    settings_ = await founder.ok("get", "/consolidation/settings")
    elim = settings_["elimination_entity_id"]
    assert entry["entry_type"] == "elimination" and entry["entity_id"] == elim == run["entity_id"]
    assert settings_["elimination_entity"]["name"] == "Consolidation eliminations"
    assert [e["id"] for e in settings_["operating_entities"]] == [str(parent), str(sub)]

    # Single-entity books are untouched by the elimination.
    assert await _trial_balance(founder, parent) == parent_before and await _trial_balance(founder, sub) == sub_before
    for entity in (parent, sub):
        assert (await founder.ok("get", f"/reports/balance-sheet?as_of={AS_OF}&entity_id={entity}"))["checks"]["balanced"]

    # Consolidated statements: entity columns + eliminations, and they tie out.
    tb = await founder.ok("get", f"/consolidation/trial-balance?as_of={AS_OF}")
    assert tb["eliminations"]["included"] is True and tb["column_keys"] == [str(parent), str(sub), "eliminations"]
    rows = {r["code"]: r for r in tb["rows"]}
    assert rows["1150"]["columns"] == {str(parent): 5_000_000, str(sub): 0, "eliminations": -4_500_000}
    assert rows["1150"]["debit_minor"] == 500_000 and rows["2150"]["debit_minor"] == rows["2150"]["credit_minor"] == 0
    assert rows["4090"]["credit_minor"] == 500_000 and rows["6990"]["debit_minor"] == 0
    assert tb["checks"] == {"balanced": True, "difference_minor": 0}
    sheet = await founder.ok("get", f"/consolidation/balance-sheet?as_of={AS_OF}")
    assert sheet["checks"]["balanced"] and sheet["total_assets_minor"] == 14_500_000     # 1,00,000 + 40,000 + 5,000 unreconciled
    pnl = await founder.ok("get", f"/consolidation/profit-loss?date_from={FROM}&date_to={AS_OF}")
    assert pnl["summary"]["revenue_minor"] == 4_500_000 and pnl["summary"]["net_profit_minor"] == 4_500_000
    assert pnl["summary_by_column"]["eliminations"]["net_profit_minor"] == 0            # eliminations never create profit
    assert pnl["summary_by_column"][str(parent)]["net_profit_minor"] == 5_000_000
    # The unfiltered ledger view IS the consolidated view.
    assert (await founder.ok("get", f"/reports/balance-sheet?as_of={AS_OF}"))["total_assets_minor"] == 14_500_000

    # Nothing changed -> nothing more to eliminate.
    again = await founder.post("/consolidation/eliminations", {"as_of": AS_OF})
    assert again.status_code == 422 and again.json()["error"]["code"] == "nothing_to_eliminate"
    # The subsidiary books the missing ₹5,000: the next run posts only that difference.
    await founder.journal([dr("6990", 5_000), cr("2150", 5_000)], entity_id=str(sub), narration="Catch-up accrual")
    top_up = await founder.ok("post", "/consolidation/eliminations", {"as_of": AS_OF}, status=201)
    assert top_up["amount_minor"] == 1_000_000
    final = {r["code"]: r for r in (await founder.ok("get", f"/consolidation/trial-balance?as_of={AS_OF}"))["rows"]}
    assert all(final[c]["debit_minor"] == final[c]["credit_minor"] == 0 for c in ("1150", "2150", "4090", "6990"))
    done = await founder.ok("get", f"/consolidation/eliminations/preview?as_of={AS_OF}")
    assert done["journal"] is None and done["unreconciled_minor"] == 0
    assert audit_actions(world, founder, "accounting.elimination_entity") == ["accounting.elimination_entity_created"]
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True


async def test_partial_selection_leaves_eliminations_out_and_says_so(world):
    founder = await world.founder()
    parent, sub = await _group(world, founder)
    await founder.journal([dr("1150", 1000), cr("4090", 1000)], entity_id=str(parent))
    await founder.journal([dr("6990", 1000), cr("2150", 1000)], entity_id=str(sub))
    await founder.ok("post", "/consolidation/intercompany-links", {
        "kind": "account_pair", "label": "Current accounts", "account_a": "1150", "account_b": "2150"}, status=201)
    await founder.ok("post", "/consolidation/eliminations", {"as_of": AS_OF}, status=201)

    only_parent = await founder.ok("get", f"/consolidation/trial-balance?as_of={AS_OF}&entity_ids={parent}")
    assert only_parent["eliminations"]["included"] is False and "partial selection" in only_parent["eliminations"]["reason"]
    assert only_parent["column_keys"] == [str(parent)] and only_parent["checks"]["balanced"]
    forced = await founder.get(f"/consolidation/trial-balance?as_of={AS_OF}&entity_ids={parent}&include_eliminations=true")
    assert forced.status_code == 422 and forced.json()["error"]["code"] == "eliminations_need_whole_group"
    both = await founder.ok("get", f"/consolidation/balance-sheet?as_of={AS_OF}&entity_ids={parent}&entity_ids={sub}")
    assert both["eliminations"]["included"] is True and both["checks"]["balanced"]
    gross = await founder.ok("get", f"/consolidation/balance-sheet?as_of={AS_OF}&include_eliminations=false")
    assert gross["eliminations"]["reason"] == "left out on request"
    assert gross["total_assets_minor"] == both["total_assets_minor"] + 100_000
    unknown = await founder.get(f"/consolidation/trial-balance?as_of={AS_OF}&entity_ids={founder.org_id}")
    assert unknown.status_code == 404
    # The elimination entity itself can never be picked as an operating entity.
    elim = (await founder.ok("get", "/consolidation/settings"))["elimination_entity_id"]
    assert (await founder.get(f"/consolidation/trial-balance?as_of={AS_OF}&entity_ids={elim}")).status_code == 404


async def test_party_links_eliminate_trade_balances_between_entities(world):
    founder = await world.founder()
    parent, sub = await _group(world, founder)
    customer, vendor, outsider = ("11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222",
                                  "33333333-3333-4333-8333-333333333333")
    # Parent invoices the subsidiary ₹10,000 (a customer in its books); the sub records the bill from its vendor.
    await founder.journal([dr("accounts_receivable", 10_000, party_type="customer", party_id=customer),
                           cr("revenue_services", 10_000)], entity_id=str(parent))
    await founder.journal([dr("cloud_expense", 10_000), cr("accounts_payable", 10_000, party_type="vendor", party_id=vendor)],
                          entity_id=str(sub))
    await founder.journal([dr("accounts_receivable", 7_000, party_type="customer", party_id=outsider),
                           cr("revenue_services", 7_000)], entity_id=str(parent))          # a real customer
    for body in ({"entity_id": str(parent), "party_type": "customer", "party_id": customer, "counterparty_entity_id": str(sub)},
                 {"entity_id": str(sub), "party_type": "vendor", "party_id": vendor, "counterparty_entity_id": str(parent)}):
        await founder.ok("post", "/consolidation/intercompany-links", {"kind": "party", "label": "Parent <> Sub trade", **body}, status=201)

    preview = await founder.ok("get", f"/consolidation/eliminations/preview?as_of={AS_OF}")
    assert len(preview["party_pairs"]) == 1
    link = preview["party_pairs"][0]
    assert (link["receivable_minor"], link["payable_minor"], link["matched_minor"], link["unreconciled_minor"]) == (
        1_000_000, 1_000_000, 1_000_000, 0)
    assert {(a["code"], a["amount_minor"]) for a in preview["adjustments"]} == {("1100", -1_000_000), ("2000", 1_000_000)}
    await founder.ok("post", "/consolidation/eliminations", {"as_of": AS_OF}, status=201)
    rows = {r["code"]: r for r in (await founder.ok("get", f"/consolidation/trial-balance?as_of={AS_OF}"))["rows"]}
    assert rows["1100"]["debit_minor"] == 700_000 and rows["2000"]["credit_minor"] == 0   # only the outside customer remains
    # Settled between the companies: the next run unwinds the elimination by itself.
    await founder.journal([dr("bank_primary", 10_000), cr("accounts_receivable", 10_000, party_type="customer", party_id=customer)],
                          entity_id=str(parent))
    await founder.journal([dr("accounts_payable", 10_000, party_type="vendor", party_id=vendor), cr("bank_primary", 10_000)],
                          entity_id=str(sub))
    unwind = await founder.ok("get", f"/consolidation/eliminations/preview?as_of={AS_OF}")
    assert {(a["code"], a["amount_minor"]) for a in unwind["adjustments"]} == {("1100", 1_000_000), ("2000", -1_000_000)}


async def test_intercompany_link_validation(world):
    founder = await world.founder()
    parent, sub = await _group(world, founder)
    ok = {"kind": "account_pair", "label": "Current accounts", "account_a": "1150", "account_b": "2150"}
    link = await founder.ok("post", "/consolidation/intercompany-links", ok, status=201)
    for body, status, code in (
        ({**ok, "label": "again"}, 409, "account_already_paired"),
        ({**ok, "account_a": "6990", "account_b": "6990"}, 422, "same_account"),
        ({**ok, "account_a": "6990", "account_b": "bank_primary"}, 422, "mixed_pair"),
        ({**ok, "account_a": "nope"}, 422, "unknown_account"),
        ({"kind": "party", "label": "x", "entity_id": str(parent), "party_type": "customer",
          "party_id": str(founder.org_id), "counterparty_entity_id": str(parent)}, 422, "invalid"),
        ({"kind": "party", "label": "x", "entity_id": str(parent), "party_type": "customer",
          "party_id": str(founder.org_id), "counterparty_entity_id": str(founder.org_id)}, 422, "unknown_entity"),
        ({"kind": "account_pair", "label": "x", "account_a": "1150"}, 422, "invalid"),
    ):
        r = await founder.post("/consolidation/intercompany-links", body)
        assert r.status_code == status and r.json()["error"]["code"] == code, r.text
    assert (await founder.delete(f"/consolidation/intercompany-links/{link['id']}")).status_code == 204
    assert (await founder.delete(f"/consolidation/intercompany-links/{link['id']}")).status_code == 404
    assert (await founder.ok("get", "/consolidation/intercompany-links?include_archived=true"))["items"][0]["status"] == "archived"
    await founder.ok("post", "/consolidation/intercompany-links", ok, status=201)          # the pair can be re-created
    assert sub is not None


@pytest.mark.security
async def test_team_elimination_waits_for_a_second_approver(world):
    founder = await world.founder()
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    parent, sub = await _group(world, founder)
    for lines, entity in (([dr("1150", 1000), cr("4090", 1000)], parent), ([dr("6990", 1000), cr("2150", 1000)], sub)):
        proposal = await founder.journal(lines, entity_id=str(entity))
        await approve(cfo, proposal["approval_request_id"])
    await founder.ok("post", "/consolidation/intercompany-links", {
        "kind": "account_pair", "label": "Current accounts", "account_a": "1150", "account_b": "2150"}, status=201)
    run = await founder.ok("post", "/consolidation/eliminations", {"as_of": AS_OF}, status=201)
    assert run["status"] == "pending"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND entry_type = 'elimination'", (founder.org_id,))[0][0] == 0
    own = await founder.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403
    await approve(cfo, run["approval_request_id"])
    assert (await founder.ok("get", f"/accounting/runs/{run['id']}"))["status"] == "posted"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND entry_type = 'elimination'", (founder.org_id,))[0][0] == 1


@pytest.mark.security
async def test_entity_scoped_member_sees_only_their_entities(world):
    founder = await world.founder()
    parent, sub = await _group(world, founder)
    await founder.journal([dr("bank_primary", 100), cr("revenue_services", 100)], entity_id=str(parent))
    await founder.journal([dr("bank_primary", 900), cr("revenue_services", 900)], entity_id=str(sub))
    scoped = await world.member(founder, "finance_manager", "Sub Controller")
    world.sql("UPDATE memberships SET entity_scope = %s WHERE user_id = %s", ([sub], scoped.user_id))
    await scoped.refresh_session()

    tb = await scoped.ok("get", f"/consolidation/trial-balance?as_of={AS_OF}")
    assert tb["column_keys"] == [str(sub)] and tb["total_debit_minor"] == 90_000
    assert (await scoped.ok("get", "/reports/dashboard"))["cash"]["total_minor"] == 90_000
    assert (await scoped.ok("get", "/reports/trend?months=1"))["totals"]["revenue_minor"] == 90_000
    for path in (f"/reports/dashboard?entity_id={parent}", f"/reports/burn?entity_id={parent}",
                 f"/fx/revaluation/preview?as_of={AS_OF}&entity_id={parent}",
                 f"/reports/cost-centers?date_from={FROM}&date_to={AS_OF}&entity_id={parent}",
                 f"/exports/journal-register.csv?date_from={FROM}&date_to={AS_OF}&entity_id={parent}"):
        r = await scoped.get(path)
        assert r.status_code == 403 and r.json()["error"]["code"] == "entity_out_of_scope", path
    assert (await scoped.get(f"/consolidation/trial-balance?as_of={AS_OF}&entity_ids={parent}")).status_code == 404
    group_only = await scoped.post("/consolidation/eliminations", {"as_of": AS_OF})
    assert group_only.status_code == 403 and group_only.json()["error"]["code"] == "entity_out_of_scope"
    csv_text = (await scoped.get(f"/exports/journal-register.csv?date_from={FROM}&date_to={AS_OF}")).text
    assert "Acme Retail Pvt Ltd" in csv_text and "Acme Labs" not in csv_text
