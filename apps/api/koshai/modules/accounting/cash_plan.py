"""Will the money last? Day by day, from what is really on file.

The forecast in ``fpa`` repeats monthly averages. This looks at actual documents: bills, unpaid invoices and what customers
promised, salaries, taxes already owed and known items. It is careful on purpose: money that is already late and not promised
is never counted as coming in. It ends with what to do about it, in the order that helps most. Rules only, no model.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.money import format_inr
from koshai.modules.accounting import common
from koshai.modules.copilot import compliance
from koshai.modules.org.common import notify

SCOPE = "(%(e)s::uuid[] IS NULL OR {t}.entity_id = ANY (%(e)s))"
MSME_DAYS = 45  # the longest an agreed term may be with a registered micro or small supplier
MAX_ACTIONS = 6
WARN_DAYS = 30  # first word about a tax this early, and once more when it is close
WARN_AGAIN_DAYS = 10
REPEAT_SHORT_DAYS = 7
# tax head -> (label, accounts owed, accounts that reduce it, the filings whose due date applies)
TAXES = {
    "gst": ("GST", ("gst_output_cgst", "gst_output_sgst", "gst_output_igst", "gst_rcm_payable"),
            ("gst_input_cgst", "gst_input_sgst", "gst_input_igst"), ("gstr3b_monthly", "gstr3b_qrmp")),
    "tds": ("TDS", ("tds_payable", "tds_salary_payable"), (), ("tds_deposit",)),
    "pf": ("Provident fund", ("pf_payable",), (), ("pf_deposit",)),
    "esi": ("ESI", ("esi_payable",), (), ("esi_deposit",)),
}


def _inr(minor: int) -> str:
    return format_inr(minor, paise=minor % 100 != 0)


def _event(on: date, minor: int, what: str, kind: str, *, sure: bool = True, note: str | None = None, **ref: Any) -> dict[str, Any]:
    return {"on": on, "amount_minor": minor, "what": what, "kind": kind, "sure": sure, "note": note, **ref}


async def _cash(tx: Tx, as_of: date, scope: list[uuid.UUID] | None) -> int:
    return int(await tx.fetch_val(
        "SELECT coalesce(sum(l.debit_minor - l.credit_minor), 0) FROM ledger_lines l "  # noqa: S608 - constant text
        "JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.is_cash AND l.entry_date <= %(d)s AND " + SCOPE.format(t="l"),
        {"d": as_of, "e": scope}) or 0)


async def _money_in(tx: Tx, today: date, scope: list[uuid.UUID] | None) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(what should arrive, what is late and has to be asked for)."""
    rows = await tx.fetch_all(
        "WITH habit AS (SELECT i.customer_id, percentile_disc(0.5) WITHIN GROUP (ORDER BY greatest(0, a.applied_on - i.due_date)) AS late "  # noqa: S608
        "  FROM payment_allocations a JOIN invoices i ON i.org_id = a.org_id AND i.id = a.invoice_id "
        "  WHERE a.org_id = app.current_org() AND a.status = 'posted' AND i.settled_minor >= i.total_minor "
        "  GROUP BY i.customer_id HAVING count(DISTINCT i.id) >= 2) "
        "SELECT i.id, i.number, i.due_date, i.currency, i.base_total_minor - i.base_settled_minor AS open_minor, pt.name, "
        "       coalesce(h.late, 0)::int AS late, t.answer, t.promised_on, t.promised_minor "
        "FROM invoices i JOIN parties pt ON pt.org_id = i.org_id AND pt.id = i.customer_id "
        "LEFT JOIN habit h ON h.customer_id = i.customer_id "
        "LEFT JOIN LATERAL (SELECT k.answer, k.promised_on, k.promised_minor FROM payment_talks k WHERE k.org_id = i.org_id "
        "  AND k.invoice_id = i.id AND k.status = 'answered' ORDER BY k.answered_at DESC LIMIT 1) t ON true "
        "WHERE i.org_id = app.current_org() AND i.status = 'posted' AND i.doc_type <> 'credit_note' "
        "  AND i.base_total_minor > i.base_settled_minor AND " + SCOPE.format(t="i") + " ORDER BY i.due_date, i.number", {"e": scope})
    coming, chase = [], []
    for r in rows:
        left, ref = int(r["open_minor"]), {"invoice_id": r["id"], "party": r["name"], "number": r["number"]}
        if r["answer"] == "promise" and r["promised_on"] >= today:
            part = min(left, int(r["promised_minor"]))
            coming.append(_event(r["promised_on"], part, f"{r['name']} pays {r['number']}", "invoice", note="Promised", **ref))
            left -= part
        if left <= 0:
            continue
        expected = r["due_date"] + timedelta(days=r["late"])
        if r["due_date"] >= today:
            note = f"Usually pays {r['late']} days late" if r["late"] else None
            coming.append(_event(expected, left, f"{r['name']} pays {r['number']}", "invoice", sure=False, note=note, **ref))
        else:
            broken = r["answer"] == "promise" and r["promised_on"] < today
            chase.append({**ref, "amount_minor": left, "days_late": (today - r["due_date"]).days, "broken": broken, "answer": r["answer"],
                          "can_link": r["currency"] == "INR" and r["answer"] != "stop"})
    chase.sort(key=lambda x: (not x["broken"], -x["amount_minor"]))
    return coming, chase


async def _bills(tx: Tx, today: date, scope: list[uuid.UUID] | None) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT b.id, b.invoice_number AS number, b.bill_date, b.due_date, pt.name, pt.is_msme, "
        "       b.base_total_minor - b.base_settled_minor - greatest(0, b.tds_minor - b.tds_withheld_minor) AS open_minor "
        "FROM bills b JOIN parties pt ON pt.org_id = b.org_id AND pt.id = b.vendor_id "
        "WHERE b.org_id = app.current_org() AND b.status = 'posted' AND b.base_total_minor > b.base_settled_minor AND "
        + SCOPE.format(t="b") + " ORDER BY b.due_date, b.invoice_number", {"e": scope})
    out = []
    for r in rows:
        if r["open_minor"] <= 0:
            continue
        due = min(r["due_date"], r["bill_date"] + timedelta(days=MSME_DAYS)) if r["is_msme"] else r["due_date"]
        out.append(_event(max(due, today), -int(r["open_minor"]), f"Pay {r['name']} for {r['number']}", "bill", bill_id=r["id"], party=r["name"],
                          due=due, can_wait=not r["is_msme"], note="Registered small supplier: pay within 45 days" if r["is_msme"] else
                          f"{(today - due).days} days late" if due < today else None))
    return out


async def _salaries(tx: Tx, today: date, until: date, scope: list[uuid.UUID] | None) -> list[dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT r.kind, r.status, r.period_start, r.pay_date, r.net_minor FROM payroll_runs r WHERE r.org_id = app.current_org() "  # noqa: S608
        "AND r.status IN ('computed', 'submitted', 'approved', 'posted', 'paid') AND r.net_minor > 0 "
        "AND r.period_start >= %(f)s AND " + SCOPE.format(t="r"), {"f": common.add_months(today, -2), "e": scope})
    out = [_event(max(r["pay_date"], today), -int(r["net_minor"]), f"Salaries for {r['period_start']:%B}", "salary") for r in rows if r["status"] != "paid"]
    regular = [r for r in rows if r["kind"] == "regular"]
    if regular:
        last = max(r["period_start"] for r in regular)
        same = [r for r in regular if r["period_start"] == last]
        total, day = sum(int(r["net_minor"]) for r in same), max((r["pay_date"] - r["period_start"]).days for r in same)
        month = common.add_months(last, 1)
        while month + timedelta(days=day) <= until:
            on = month + timedelta(days=day)
            if on >= today:
                out.append(_event(on, -total, f"Salaries for {month:%B}", "salary", sure=False, note="Same as last time"))
            month = common.add_months(month, 1)
    return out


async def _taxes(tx: Tx, today: date, until: date, scope: list[uuid.UUID] | None, entity_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """What the books already owe the government. This month's part falls due after the month closes, the rest is due now."""
    rows = await tx.fetch_all(
        "SELECT a.system_key AS k, sum(l.credit_minor - l.debit_minor)::bigint AS owed, "
        "  coalesce(sum(l.credit_minor) FILTER (WHERE l.entry_date >= %(m)s), 0)::bigint AS cr, "
        "  coalesce(sum(l.debit_minor) FILTER (WHERE l.entry_date >= %(m)s), 0)::bigint AS dr "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND l.entry_date <= %(t)s AND a.system_key = ANY (%(keys)s) AND " + SCOPE.format(t="l")
        + " GROUP BY a.system_key",
        {"m": common.month_start(today), "t": today, "e": scope, "keys": [k for _, owed, less, _ in TAXES.values() for k in (*owed, *less)]})
    book = {r["k"]: r for r in rows}
    due: dict[str, list[date]] = {}
    for item in (await compliance.calendar(tx, as_of=today, entity_id=entity_id, horizon_days=100))["items"]:
        if item["status"] != "completed":
            due.setdefault(item["rule_key"], []).append(date.fromisoformat(item["due_date"]))
    out = []
    for key, (label, owed_keys, less_keys, filings) in TAXES.items():
        total = sum(int(book[k]["owed"]) for k in (*owed_keys, *less_keys) if k in book)
        fresh = sum(int(book[k]["cr"]) for k in owed_keys if k in book) - sum(int(book[k]["dr"]) for k in less_keys if k in book)
        if total <= 0:
            continue
        older = min(total, max(0, total - fresh))
        dates = sorted(d for f in filings for d in due.get(f, []))
        month_end = common.month_end(today)
        now = next((d for d in dates if today <= d <= month_end), today)
        after = next((d for d in dates if d > month_end), common.add_months(today, 1) + timedelta(days=14))
        for minor, on in ((older, now), (total - older, after)):
            if minor > 0 and on <= until:
                out.append(_event(on, -minor, f"{label} to the government", "tax", tax=key, label=label,
                                  note="From your books so far. Confirm the date with your CA."))
    return out


async def _known(tx: Tx, today: date, until: date) -> list[dict[str, Any]]:
    rows = await tx.fetch_all("SELECT name, kind, amount_minor, recurrence, start_month, end_month FROM forecast_items "
                              "WHERE org_id = app.current_org() AND status = 'active' ORDER BY start_month, name", {})
    out = []
    for month in common.month_range(today, until):
        for r in rows:
            last = r["start_month"] if r["recurrence"] == "once" else r["end_month"]
            if month < r["start_month"] or (last is not None and month > last):
                continue
            income = r["kind"] in ("revenue", "cash_in")
            on = common.month_end(month) if income else month  # careful: money out early, money in late
            if today <= on <= until:
                out.append(_event(on, int(r["amount_minor"]) * (1 if income else -1), r["name"], "known", sure=False))
    return out


def walk(opening: int, events: list[dict[str, Any]], today: date, until: date) -> dict[str, Any]:
    """The balance at the end of every day. On one day money goes out before it comes in, as it does in real life."""
    days, cash, lowest, short_on = [], opening, (opening, today), None
    by_day: dict[date, list[dict[str, Any]]] = {}
    for e in events:
        by_day.setdefault(e["on"], []).append(e)
    for n in range((until - today).days + 1):
        on = today + timedelta(days=n)
        todays = by_day.get(on, [])
        cash += sum(e["amount_minor"] for e in todays if e["amount_minor"] < 0)
        if cash < lowest[0]:
            lowest = (cash, on)
        if cash < 0 and short_on is None:
            short_on = on
        cash += sum(e["amount_minor"] for e in todays if e["amount_minor"] > 0)
        days.append({"on": on, "cash_minor": cash})
    return {"days": days, "lowest_minor": lowest[0], "lowest_on": lowest[1], "short_on": short_on, "closing_minor": cash}


def advise(result: dict[str, Any], events: list[dict[str, Any]], chase: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    """What to do, most useful first. When money runs short, only as much as closes the gap is marked ``closes_gap``."""
    gap = max(0, -result["lowest_minor"])
    left, actions = gap, []

    def helps(amount: int) -> bool:
        nonlocal left
        needed = left > 0
        left -= amount
        return needed

    for c in chase:
        why = ("Promised to pay and did not" if c["broken"] else "Says it is paid. Check your bank" if c["answer"] == "paid"
               else "Has a question. Answer it first" if c["answer"] == "question" else f"{c['days_late']} days late")
        actions.append({"do": "collect", "title": f"Ask {c['party']} for {_inr(c['amount_minor'])}", "why": f"{c['number']}: {why}",
                        "amount_minor": c["amount_minor"], "invoice_id": c["invoice_id"], "bill_id": None,
                        "can_link": c["can_link"] and c["answer"] not in ("paid", "question"), "closes_gap": helps(c["amount_minor"])})
    if left > 0:
        waits = [e for e in events if e["kind"] == "bill" and e["can_wait"] and e["on"] <= result["lowest_on"]]
        for e in sorted(waits, key=lambda e: e["amount_minor"]):
            if left <= 0:
                break
            actions.append({"do": "delay", "title": f"Ask {e['party']} for more time on {_inr(-e['amount_minor'])}",
                            "why": f"Paying after {result['lowest_on']:%d %b} keeps your balance up", "amount_minor": -e["amount_minor"],
                            "invoice_id": None, "bill_id": e["bill_id"], "can_link": False, "closes_gap": helps(-e["amount_minor"])})
    soon = [e for e in events if e["amount_minor"] < 0 and e["on"] <= today + timedelta(days=7) and (e["kind"] == "tax" or (e["kind"] == "bill" and not e["can_wait"]))]
    pay = [{"do": "pay", "title": f"{'Pay ' if e['kind'] == 'tax' else ''}{e['what']}: {_inr(-e['amount_minor'])}",
            "why": f"By {e['on']:%d %b}. {e['note'] or ''}".strip(), "amount_minor": -e["amount_minor"], "invoice_id": None,
            "bill_id": e.get("bill_id"), "can_link": False, "closes_gap": False} for e in sorted(soon, key=lambda e: e["on"])]
    # Dues that cannot wait must not be pushed off the list by a long list of late customers.
    return actions[:MAX_ACTIONS - min(2, len(pay))] + pay[:2]


async def plan(tx: Tx, p: Principal, *, days: int, entity_id: uuid.UUID | None, today: date | None = None) -> dict[str, Any]:
    return await _plan(tx, common.entity_filter(p, entity_id), days=days, entity_id=entity_id, today=today or common.today_ist())


async def _plan(tx: Tx, scope: list[uuid.UUID] | None, *, days: int, entity_id: uuid.UUID | None, today: date) -> dict[str, Any]:
    until = today + timedelta(days=days)
    opening = await _cash(tx, today, scope)
    coming, chase = await _money_in(tx, today, scope)
    # Known items are kept for the whole workspace, so they would mislead in a plan for one entity.
    events = [*coming, *await _bills(tx, today, scope), *await _salaries(tx, today, until, scope), *await _taxes(tx, today, until, scope, entity_id),
              *(await _known(tx, today, until) if scope is None else [])]
    events = sorted((e for e in events if e["on"] <= until), key=lambda e: (e["on"], e["amount_minor"]))
    result = walk(opening, events, today, until)
    actions = advise(result, events, chase, today)
    gap = max(0, -result["lowest_minor"])
    return {"as_of": today, "until": until, "cash_minor": opening, **result, "gap_minor": gap,
            "gap_can_close": gap > 0 and sum(a["amount_minor"] for a in actions if a["closes_gap"]) >= gap,
            "in_minor": sum(e["amount_minor"] for e in events if e["amount_minor"] > 0),
            "out_minor": -sum(e["amount_minor"] for e in events if e["amount_minor"] < 0),
            "late_minor": sum(c["amount_minor"] for c in chase), "events": events, "actions": actions,
            "left_out": ["Late invoices nobody has promised to pay", "Everyday spending that is not a bill yet",
                         "Card payments and loan instalments, unless you add them as known items"]}


async def warn(tx: Tx, today: date | None = None) -> int:
    """Once a day: say it in the bell before it hurts. Each tax twice at most (a month ahead, then ten days ahead); a shortage once a week.

    Only for whoever runs the workspace: the figures cover every entity, and other members may be limited to some of them.
    """
    today = today or common.today_ist()
    got = await _plan(tx, None, days=WARN_DAYS, entity_id=None, today=today)
    sent = 0

    async def tell(kind: str, link: str, title: str, body: str, again_after: int) -> None:
        nonlocal sent
        like = link if kind == "cash.tax_due" else "/cash-plan%"
        if await tx.fetch_val("SELECT 1 FROM notifications WHERE org_id = app.current_org() AND kind = %(k)s AND link LIKE %(l)s "
                              "AND created_at > now() - make_interval(days => %(d)s) LIMIT 1", {"k": kind, "l": like, "d": again_after}):
            return
        await notify(tx, kind=kind, title=title, body=body, link=link, audience_permission="org.manage", severity="warning")
        sent += 1

    if got["short_on"] is not None:
        first = next((a for a in got["actions"] if a["closes_gap"]), None)
        await tell("cash.short", f"/cash-plan?short={got['short_on']}", f"Money runs short on {got['short_on']:%d %b}: {_inr(got['gap_minor'])} missing",
                   f"{first['title']}. {first['why']}." if first else "Open the cash plan to see what is due and when.", REPEAT_SHORT_DAYS)
    for e in got["events"]:
        if e["kind"] != "tax":
            continue
        left = (e["on"] - today).days
        stage = WARN_AGAIN_DAYS if left <= WARN_AGAIN_DAYS else WARN_DAYS
        when = f"now-{today:%Y-%m}" if left == 0 else f"{e['on']}-{stage}"
        await tell("cash.tax_due", f"/cash-plan?tax={e['tax']}-{when}",
                   f"{e['label']} of {_inr(-e['amount_minor'])} is due {'now' if left == 0 else f'in {left} day' + ('' if left == 1 else 's')}",
                   f"You have {_inr(got['cash_minor'])} today. {e['note']}", 60)
    return sent
