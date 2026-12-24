"""FX: reference rates, realised gain/loss on settlement, unrealised revaluation with auto-reversal."""

from __future__ import annotations

from datetime import timedelta

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from koshai.core.money import convert
from koshai.modules.accounting.fx import realised_fx
from tests.accounting.support import (
    TODAY,
    approve,
    audit_actions,
    balance,
    month_end,
    month_start,
    with_history,
)
from tests.helpers import cr, dr

R83, R84_5, R81_25, R85 = 8_300_000_000, 8_450_000_000, 8_125_000_000, 8_500_000_000
PERIOD_END = month_end(TODAY, -1)            # last day of the previous month
NEXT_DAY = month_start(TODAY)
INVOICE_DAY = month_start(TODAY, -1) + timedelta(days=9)


def _net(lines) -> int:
    return sum(x.debit_minor for x in lines) - sum(x.credit_minor for x in lines)


def _by_account(lines) -> dict[str, tuple[int, int]]:
    return {x.account: (x.debit_minor, x.credit_minor) for x in lines}


# --- realised FX: pure arithmetic ------------------------------------------------------


def test_receivable_settled_at_a_higher_rate_is_a_realised_gain():
    # USD 1,000.00 invoiced at 83.00 = ₹83,000.00; the customer pays when the dollar is at 84.50.
    r = realised_fx(kind="receivable", currency="USD", original_txn_minor=100_000, booking_rate_e8=R83,
                    settled_txn_minor=100_000, settlement_rate_e8=R84_5)
    assert _by_account(r.lines) == {"bank_primary": (8_450_000, 0), "accounts_receivable": (0, 8_300_000),
                                    "fx_gain_realized": (0, 150_000)}
    assert (r.gain_minor, r.loss_minor, r.remaining_txn_minor, r.remaining_base_minor) == (150_000, 0, 0, 0)
    assert _net(r.lines) == 0
    control = next(x for x in r.lines if x.account == "accounts_receivable")
    assert (control.txn_currency, control.txn_amount_minor, control.fx_rate_e8) == ("USD", 100_000, R83)
    assert next(x for x in r.lines if x.account == "bank_primary").txn_currency is None   # an INR account holds rupees


def test_receivable_settled_at_a_lower_rate_is_a_realised_loss():
    r = realised_fx(kind="receivable", currency="USD", original_txn_minor=100_000, booking_rate_e8=R83,
                    settled_txn_minor=100_000, settlement_rate_e8=R81_25)
    assert _by_account(r.lines) == {"bank_primary": (8_125_000, 0), "fx_loss_realized": (175_000, 0),
                                    "accounts_receivable": (0, 8_300_000)}
    assert (r.gain_minor, r.loss_minor) == (0, 175_000) and _net(r.lines) == 0


def test_payable_mirror_cases_and_no_difference_case():
    dearer = realised_fx(kind="payable", currency="EUR", original_txn_minor=250_050, booking_rate_e8=9_012_345_678,
                         settled_txn_minor=250_050, settlement_rate_e8=9_100_000_000)
    booked, paid = convert(250_050, 9_012_345_678), convert(250_050, 9_100_000_000)
    assert _by_account(dearer.lines) == {"accounts_payable": (booked, 0), "fx_loss_realized": (paid - booked, 0),
                                         "bank_primary": (0, paid)}
    cheaper = realised_fx(kind="payable", currency="EUR", original_txn_minor=250_050, booking_rate_e8=9_012_345_678,
                          settled_txn_minor=250_050, settlement_rate_e8=8_900_000_000)
    assert cheaper.gain_minor == booked - convert(250_050, 8_900_000_000) and cheaper.loss_minor == 0
    assert _net(dearer.lines) == _net(cheaper.lines) == 0
    flat = realised_fx(kind="payable", currency="EUR", original_txn_minor=100, booking_rate_e8=R83,
                       settled_txn_minor=100, settlement_rate_e8=R83)
    assert [x.account for x in flat.lines] == ["accounts_payable", "bank_primary"] and flat.gain_minor == flat.loss_minor == 0


def test_partial_settlements_relieve_exactly_the_booked_value():
    # USD 1,000.01 at 83.3333 = ₹83,334.13. Three awkward part payments at three different rates.
    booked = convert(100_001, 8_333_330_000)
    settled, carried, total_fx = 0, 0, 0
    for part, rate in ((33_333, R84_5), (33_334, R81_25), (33_334, R85)):
        r = realised_fx(kind="receivable", currency="USD", original_txn_minor=100_001, booking_rate_e8=8_333_330_000,
                        settled_txn_minor=part, settlement_rate_e8=rate, already_settled_txn_minor=settled)
        assert _net(r.lines) == 0
        settled += part
        carried += r.carrying_minor
        total_fx += r.gain_minor - r.loss_minor
    assert settled == 100_001 and carried == booked and r.remaining_txn_minor == 0 and r.remaining_base_minor == 0
    assert total_fx == convert(33_333, R84_5) + convert(33_334, R81_25) + convert(33_334, R85) - booked


def test_settlement_guards():
    ok = {"kind": "receivable", "currency": "USD", "original_txn_minor": 100, "booking_rate_e8": R83,
          "settled_txn_minor": 100, "settlement_rate_e8": R83}
    for override in ({"settled_txn_minor": 101}, {"already_settled_txn_minor": 1}, {"settled_txn_minor": 0},
                     {"booking_rate_e8": 0}, {"currency": "usd"}, {"kind": "loan"}):
        with pytest.raises(ValueError):
            realised_fx(**{**ok, **override})
    with pytest.raises(TypeError):
        realised_fx(**{**ok, "settlement_rate_e8": 83.5})      # a float rate never gets in


@given(total=st.integers(1, 10**11), booking=st.integers(10**6, 10**11), data=st.data())
def test_any_sequence_of_part_payments_balances_and_clears_the_receivable(total, booking, data):
    assume(convert(total, booking) > 0)          # a receivable worth less than one paisa cannot be booked at all
    cuts = sorted(data.draw(st.lists(st.integers(1, total), max_size=5, unique=True)) + [total])
    settled = relieved = 0
    for cut in dict.fromkeys(cuts):
        rate = data.draw(st.integers(10**6, 10**11))
        r = realised_fx(kind=data.draw(st.sampled_from(["receivable", "payable"])), currency="USD",
                        original_txn_minor=total, booking_rate_e8=booking, settled_txn_minor=cut - settled,
                        settlement_rate_e8=rate, already_settled_txn_minor=settled)
        assert _net(r.lines) == 0 and r.gain_minor >= 0 and r.loss_minor >= 0 and not (r.gain_minor and r.loss_minor)
        settled, relieved = cut, relieved + r.carrying_minor
    assert relieved == convert(total, booking) and r.remaining_base_minor == 0


# --- realised FX through the ledger ----------------------------------------------------


async def test_invoice_at_one_rate_settled_at_another_posts_gain_and_loss_to_the_paisa(world):
    founder = await world.founder()
    # Two USD 1,000 invoices booked at 83.00.
    for narration in ("INV-1", "INV-2"):
        await founder.journal([
            {"account": "accounts_receivable", "debit_minor": 8_300_000, "txn_currency": "USD",
             "txn_amount_minor": 100_000, "fx_rate_e8": R83},
            {"account": "revenue_services", "credit_minor": 8_300_000}], narration=narration)
    gain = await founder.ok("get", f"/fx/realised?kind=receivable&currency=USD&original_txn_minor=100000"
                                   f"&booking_rate_e8={R83}&settled_txn_minor=100000&settlement_rate_e8={R84_5}")
    loss = await founder.ok("get", f"/fx/realised?kind=receivable&currency=USD&original_txn_minor=100000"
                                   f"&booking_rate_e8={R83}&settled_txn_minor=100000&settlement_rate_e8={R81_25}")
    assert gain["balanced"] and gain["gain_minor"] == 150_000 and loss["balanced"] and loss["loss_minor"] == 175_000
    await founder.journal(gain["lines"], narration="Receipt INV-1")
    await founder.journal(loss["lines"], narration="Receipt INV-2")

    assert await balance(founder, "accounts_receivable") == 0
    assert await balance(founder, "bank_primary") == 8_450_000 + 8_125_000
    assert await balance(founder, "fx_gain_realized") == -150_000      # credit
    assert await balance(founder, "fx_loss_realized") == 175_000       # debit
    assert await balance(founder, "fx_gain_unrealized") == 0 and await balance(founder, "fx_loss_unrealized") == 0
    tb = await founder.ok("get", f"/reports/trial-balance?as_of={TODAY.isoformat()}")
    assert tb["checks"]["balanced"] and tb["checks"]["difference_minor"] == 0
    # Fully settled: nothing is left to revalue, and no rupee residue hides on the receivable.
    preview = await founder.ok("get", f"/fx/revaluation/preview?as_of={TODAY.isoformat()}")
    assert preview["positions"] == [] and preview["residuals"] == [] and preview["journals"] == []
    bad = await founder.get(f"/fx/realised?kind=receivable&currency=USD&original_txn_minor=100&booking_rate_e8={R83}"
                            f"&settled_txn_minor=101&settlement_rate_e8={R83}")
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "invalid_settlement"


# --- reference rates -------------------------------------------------------------------


async def test_fx_rate_crud_and_latest_on_or_before_lookup(world):
    founder = await world.founder()
    d1, d2 = TODAY - timedelta(days=10), TODAY - timedelta(days=3)
    saved = await founder.ok("put", "/fx/rates", {"rates": [
        {"currency": "USD", "rate_date": d1.isoformat(), "rate": "83.4575"},
        {"currency": "USD", "rate_date": d2.isoformat(), "rate_e8": R84_5, "source": "RBI reference"},
        {"currency": "EUR", "rate_date": d1.isoformat(), "rate": "90.1"}]})
    assert saved["created"] == 3 and saved["updated"] == 0
    assert {(r["currency"], r["rate_date"]): r["rate_e8"] for r in saved["items"]}[("USD", d1.isoformat())] == 8_345_750_000

    look = lambda on, cur="USD": founder.get(f"/fx/rates/lookup?currency={cur}&on={on.isoformat()}")  # noqa: E731
    assert (await look(d1 + timedelta(days=4))).json()["rate"] == "83.4575"       # latest on or before
    assert (await look(d2)).json()["rate_e8"] == R84_5 and (await look(TODAY)).json()["source"] == "RBI reference"
    missing = await look(d1 - timedelta(days=1))
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "fx_rate_missing"
    assert (await look(TODAY, "GBP")).status_code == 404

    corrected = await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": d1.isoformat(), "rate": "83.50"}]})
    assert corrected["updated"] == 1 and corrected["items"][0]["rate"] == "83.50"
    listing = await founder.ok("get", "/fx/rates?currency=USD")
    assert listing["total"] == 2 and [r["rate_date"] for r in listing["items"]] == [d2.isoformat(), d1.isoformat()]
    assert (await founder.delete(f"/fx/rates/USD/{d2.isoformat()}")).status_code == 204
    assert (await founder.delete(f"/fx/rates/USD/{d2.isoformat()}")).status_code == 404
    assert (await look(TODAY)).json()["rate"] == "83.50"

    for body, code in (
        ({"currency": "INR", "rate_date": d1.isoformat(), "rate": "1"}, "base_currency_rate"),
        ({"currency": "USD", "rate_date": (TODAY + timedelta(days=2)).isoformat(), "rate": "83"}, "future_rate"),
        ({"currency": "USD", "rate_date": d1.isoformat(), "rate": "-83"}, "invalid"),
        ({"currency": "USD", "rate_date": d1.isoformat(), "rate": "83.123456789"}, "invalid"),
        ({"currency": "USD", "rate_date": d1.isoformat(), "rate": "Infinity"}, "invalid"),
        ({"currency": "USD", "rate_date": d1.isoformat(), "rate": "83", "rate_e8": R83}, "invalid"),
        ({"currency": "usd", "rate_date": d1.isoformat(), "rate": "83"}, "invalid"),
        ({"currency": "USD", "rate_date": d1.isoformat(), "rate_e8": 83.5}, "invalid"),
    ):
        r = await founder.put("/fx/rates", {"rates": [body]})
        assert r.status_code == 422 and r.json()["error"]["code"] == code, r.text
    assert audit_actions(world, founder) == ["accounting.fx_rates_updated", "accounting.fx_rates_updated",
                                             "accounting.fx_rate_deleted"]
    detail = world.sql("SELECT detail FROM audit_log WHERE org_id = %s AND action = 'accounting.fx_rates_updated' "
                       "ORDER BY seq DESC LIMIT 1", (founder.org_id,))[0][0]
    assert detail["changes"][0]["previous_rate_e8"] == 8_345_750_000 and detail["changes"][0]["rate_e8"] == 8_350_000_000


# --- unrealised revaluation ------------------------------------------------------------


async def _open_foreign_balances(founder):
    """USD 1,000 receivable and USD 500 payable, both booked at 83.00 in the previous month."""
    await founder.journal([
        {"account": "accounts_receivable", "debit_minor": 8_300_000, "txn_currency": "USD",
         "txn_amount_minor": 100_000, "fx_rate_e8": R83},
        {"account": "revenue_services", "credit_minor": 8_300_000}], on=INVOICE_DAY, narration="Export invoice")
    await founder.journal([
        {"account": "cloud_expense", "debit_minor": 4_150_000},
        {"account": "accounts_payable", "credit_minor": 4_150_000, "txn_currency": "USD",
         "txn_amount_minor": 50_000, "fx_rate_e8": R83}], on=INVOICE_DAY, narration="AWS bill in USD")
    await founder.journal([dr("accounts_receivable", 1000), cr("revenue_services", 1000)], on=INVOICE_DAY,
                          narration="Domestic invoice — must not be revalued")


async def test_revaluation_and_auto_reversal_net_to_zero_over_the_two_periods(world):
    founder = await world.founder()
    await with_history(founder)
    await _open_foreign_balances(founder)

    blocked = await founder.post("/fx/revaluation", {"as_of": PERIOD_END.isoformat()})
    assert blocked.status_code == 422 and blocked.json()["error"]["code"] == "fx_rate_missing"
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "85"}]})
    mid_month = await founder.post("/fx/revaluation", {"as_of": INVOICE_DAY.isoformat()})
    assert mid_month.status_code == 422 and mid_month.json()["error"]["code"] in ("not_a_period_end", "fx_rate_missing")

    preview = await founder.ok("get", f"/fx/revaluation/preview?as_of={PERIOD_END.isoformat()}")
    by = {p["code"]: p for p in preview["positions"]}
    assert by["1100"]["open_txn_minor"] == 100_000 and by["1100"]["carrying_minor"] == 8_300_000
    assert by["1100"]["revalued_minor"] == 8_500_000 and by["1100"]["adjustment_minor"] == 200_000      # asset up: gain
    assert by["2000"]["open_txn_minor"] == -50_000 and by["2000"]["adjustment_minor"] == -100_000       # liability up: loss
    assert preview["totals"] == {"gain_minor": 200_000, "loss_minor": 100_000, "net_minor": 100_000}
    assert preview["ready"] and preview["reversal_date"] == NEXT_DAY.isoformat()

    run = await founder.ok("post", "/fx/revaluation", {"as_of": PERIOD_END.isoformat()}, status=201)
    assert run["status"] == "posted" and sorted(e["role"] for e in run["entries"]) == ["entry", "reversal"]
    entry = next(e for e in run["entries"] if e["role"] == "entry")
    reversal = next(e for e in run["entries"] if e["role"] == "reversal")
    assert (entry["entry_type"], entry["entry_date"]) == ("fx_revaluation", PERIOD_END.isoformat())
    assert (reversal["entry_type"], reversal["entry_date"]) == ("reversal", NEXT_DAY.isoformat())
    posted = await founder.ok("get", f"/ledger/journals/{entry['entry_id']}")
    assert {(line["account_code"], line["debit_minor"], line["credit_minor"]) for line in posted["lines"]} == {
        ("1100", 200_000, 0), ("2000", 0, 100_000), ("4121", 0, 200_000), ("6301", 100_000, 0)}
    assert posted["reversed_by_id"] == reversal["entry_id"]

    # At the period end the books show closing-rate values and the unrealised result...
    assert await balance(founder, "accounts_receivable", PERIOD_END) == 8_500_000 + 100_000
    assert await balance(founder, "accounts_payable", PERIOD_END) == -4_250_000
    assert await balance(founder, "fx_gain_unrealized", PERIOD_END) == -200_000
    assert await balance(founder, "fx_loss_unrealized", PERIOD_END) == 100_000
    # ...and one day later everything is back at booking values: the two periods net to zero.
    assert await balance(founder, "accounts_receivable", NEXT_DAY) == 8_300_000 + 100_000
    assert await balance(founder, "accounts_payable", NEXT_DAY) == -4_150_000
    assert await balance(founder, "fx_gain_unrealized", NEXT_DAY) == 0 and await balance(founder, "fx_loss_unrealized", NEXT_DAY) == 0
    assert await balance(founder, "fx_gain_realized") == 0 and await balance(founder, "fx_loss_realized") == 0
    pnl_then = await founder.ok("get", f"/reports/profit-loss?date_from={month_start(PERIOD_END).isoformat()}&date_to={PERIOD_END.isoformat()}")
    pnl_next = await founder.ok("get", f"/reports/profit-loss?date_from={NEXT_DAY.isoformat()}&date_to={month_end(TODAY).isoformat()}")
    base = 8_300_000 + 100_000 - 4_150_000
    assert pnl_then["summary"]["net_profit_minor"] == base + 100_000 and pnl_next["summary"]["net_profit_minor"] == -100_000
    assert (await founder.ok("get", f"/reports/balance-sheet?as_of={PERIOD_END.isoformat()}"))["checks"]["balanced"]
    assert (await founder.ok("get", "/ledger/verify"))["ok"] is True

    # Same date again: the balances already sit at the closing rate, so there is nothing to post.
    again = await founder.post("/fx/revaluation", {"as_of": PERIOD_END.isoformat()})
    assert again.status_code == 422 and again.json()["error"]["code"] == "nothing_to_revalue"
    # A corrected closing rate posts only the difference (85 -> 86: ₹1,000 more on AR, ₹500 more on AP).
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "86"}]})
    delta = await founder.ok("get", f"/fx/revaluation/preview?as_of={PERIOD_END.isoformat()}")
    assert delta["totals"] == {"gain_minor": 100_000, "loss_minor": 50_000, "net_minor": 50_000}
    assert audit_actions(world, founder, "accounting.fx_revaluation") == [
        "accounting.fx_revaluation_submitted", "accounting.fx_revaluation_posted"]


async def test_settled_items_drop_out_of_revaluation_and_foreign_bank_accounts_join_it(world):
    founder = await world.founder()
    await with_history(founder)
    await _open_foreign_balances(founder)
    # Half the receivable is collected into a USD (EEFC) account before the period end.
    eefc = await founder.ok("post", "/ledger/accounts", {"code": "1015", "name": "EEFC USD Account", "type": "asset",
                                                         "subtype": "bank", "is_cash": True, "currency": "USD"}, status=201)
    part = realised_fx(kind="receivable", currency="USD", original_txn_minor=100_000, booking_rate_e8=R83,
                       settled_txn_minor=50_000, settlement_rate_e8=R84_5, settlement_account=eefc["id"],
                       settlement_account_currency="USD")
    await founder.journal([line.model_dump(mode="json", exclude_none=True) for line in part.lines],
                          on=INVOICE_DAY + timedelta(days=5), narration="Part receipt into EEFC")
    assert part.gain_minor == 75_000
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "85"}]})
    preview = await founder.ok("get", f"/fx/revaluation/preview?as_of={PERIOD_END.isoformat()}")
    by = {p["code"]: p for p in preview["positions"]}
    assert by["1100"]["open_txn_minor"] == 50_000 and by["1100"]["carrying_minor"] == 4_150_000    # net of the settlement
    assert by["1100"]["adjustment_minor"] == 100_000
    assert by["1015"]["open_txn_minor"] == 50_000 and by["1015"]["carrying_minor"] == 4_225_000    # held at 84.50
    assert by["1015"]["adjustment_minor"] == 25_000
    assert preview["totals"]["net_minor"] == 100_000 + 25_000 - 100_000


@pytest.mark.security
async def test_team_revaluation_waits_for_a_second_approver(world):
    founder = await world.founder()
    await with_history(founder)
    await _open_foreign_balances(founder)
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "85"}]})
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    accountant = await world.member(founder, "accountant", "Asha Accountant")
    denied = await accountant.post("/fx/revaluation", {"as_of": PERIOD_END.isoformat()})
    assert denied.status_code == 403                               # preparing a revaluation needs ledger.periods.manage

    run = await founder.ok("post", "/fx/revaluation", {"as_of": PERIOD_END.isoformat()}, status=201)
    assert run["status"] == "pending" and run["entries"] == []
    assert await balance(founder, "fx_gain_unrealized") == 0
    own = await founder.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert own.status_code == 403 and own.json()["error"]["code"] in ("sod_violation", "not_an_approver")
    await approve(cfo, run["approval_request_id"])
    done = await founder.ok("get", f"/accounting/runs/{run['id']}")
    assert done["status"] == "posted" and len(done["entries"]) == 2
    rows = world.sql("SELECT entry_type, approval_request_id FROM journal_entries WHERE org_id = %s AND entry_type IN "
                     "('fx_revaluation', 'reversal')", (founder.org_id,))
    assert len(rows) == 2 and all(str(r[1]) == run["approval_request_id"] for r in rows)


@pytest.mark.security
async def test_a_rate_corrected_after_submission_invalidates_the_pending_revaluation(world):
    founder = await world.founder()
    await with_history(founder)
    await _open_foreign_balances(founder)
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "85"}]})
    cfo = await world.member(founder, "finance_manager", "Meera CFO")
    run = await founder.ok("post", "/fx/revaluation", {"as_of": PERIOD_END.isoformat()}, status=201)
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "84"}]})
    stale = await cfo.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "books_changed"
    assert world.sql("SELECT count(*) FROM journal_entries WHERE org_id = %s AND entry_type = 'fx_revaluation'", (founder.org_id,))[0][0] == 0
    # Tampering with the stored proposal is caught by the approval hash, whatever the books say.
    await founder.ok("put", "/fx/rates", {"rates": [{"currency": "USD", "rate_date": PERIOD_END.isoformat(), "rate": "85"}]})
    world.sql("UPDATE accounting_runs SET payload = jsonb_set(payload, '{proposal,totals,gain_minor}', '1') WHERE id = %s", (run["id"],))
    doctored = await cfo.post(f"/approvals/{run['approval_request_id']}/decide", {"decision": "approve", "version": 1})
    assert doctored.status_code == 409 and doctored.json()["error"]["code"] == "payload_changed"
