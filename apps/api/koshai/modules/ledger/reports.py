"""Financial statements — deterministic projections of the ledger.

Every figure here is integer arithmetic over ``app.account_movements`` /
``app.cash_flow_lines``. No model is involved, and each statement carries its own proof
(`checks`) that it ties out: trial balance debits = credits, assets = liabilities + equity,
opening cash + net cash flow = closing cash.

Sign convention in outputs: ``balance_minor`` is positive in the account's natural
direction (assets/expenses debit-positive, liabilities/equity/income credit-positive).
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

from koshai.core.db import Tx
from koshai.core.errors import Invalid, NotFound
from koshai.modules.ledger.coa import NON_CURRENT_SUBTYPES

DEBIT_NORMAL = ("asset", "expense")


async def _accounts(tx: Tx) -> dict[uuid.UUID, dict[str, Any]]:
    rows = await tx.fetch_all(
        "SELECT id, code, name, type, subtype, is_cash, is_contra, schedule_iii_head, cash_flow_category, system_key "
        "FROM accounts WHERE org_id = app.current_org()")
    return {r["id"]: r for r in rows}


async def _movements(tx: Tx, date_from: date | None, date_to: date, *, entity_id: uuid.UUID | None = None,
                     cost_center_id: uuid.UUID | None = None, exclude_closing: bool = False,
                     project_id: uuid.UUID | None = None, sku_id: uuid.UUID | None = None) -> dict[uuid.UUID, tuple[int, int]]:
    rows = await tx.fetch_all(
        "SELECT * FROM app.account_movements(%(f)s, %(t)s, %(e)s, %(c)s, %(x)s, %(p)s, %(s)s)",
        {"f": date_from, "t": date_to, "e": entity_id, "c": cost_center_id, "x": exclude_closing,
         "p": project_id, "s": sku_id})
    return {r["account_id"]: (int(r["debit_minor"]), int(r["credit_minor"])) for r in rows}


def _natural(account_type: str, debit: int, credit: int) -> int:
    return debit - credit if account_type in DEBIT_NORMAL else credit - debit


async def fiscal_year_start(tx: Tx, on: date) -> date:
    month = int(await tx.fetch_val("SELECT fy_start_month FROM organizations WHERE id = app.current_org()") or 4)
    year = on.year - (1 if on.month < month else 0)
    return date(year, month, 1)


async def trial_balance(tx: Tx, *, as_of: date, entity_id: uuid.UUID | None = None) -> dict[str, Any]:
    accounts = await _accounts(tx)
    moves = await _movements(tx, None, as_of, entity_id=entity_id)
    rows: list[dict[str, Any]] = []
    total_debit = total_credit = 0
    for account_id, (debit, credit) in moves.items():
        account = accounts[account_id]
        net = debit - credit
        if net == 0 and debit == 0:
            continue
        row_debit, row_credit = (net, 0) if net >= 0 else (0, -net)
        total_debit += row_debit
        total_credit += row_credit
        rows.append({"account_id": account_id, "code": account["code"], "name": account["name"],
                     "type": account["type"], "debit_minor": row_debit, "credit_minor": row_credit,
                     "turnover_debit_minor": debit, "turnover_credit_minor": credit})
    rows.sort(key=lambda r: r["code"])
    subtotals: dict[str, dict[str, int]] = {}
    for row in rows:
        bucket = subtotals.setdefault(row["type"], {"debit_minor": 0, "credit_minor": 0,
                                                    "turnover_debit_minor": 0, "turnover_credit_minor": 0})
        for key in bucket:
            bucket[key] += row[key]
    return {"as_of": as_of, "entity_id": entity_id, "rows": rows, "subtotals": subtotals,
            "total_debit_minor": total_debit, "total_credit_minor": total_credit,
            "checks": {"balanced": total_debit == total_credit, "difference_minor": total_debit - total_credit}}


_PNL_SECTIONS: list[tuple[str, str, tuple[str, ...]]] = [
    ("revenue", "Revenue", ("revenue",)),
    ("cogs", "Cost of revenue", ("cogs",)),
    ("payroll", "People", ("payroll",)),
    ("opex", "Operating expenses", ("opex",)),
    ("depreciation", "Depreciation and amortisation", ("depreciation",)),
    ("interest", "Finance costs", ("interest",)),
    ("other_income", "Other income", ("other_income",)),
    ("other_expense", "Other expenses", ("other_expense", "fx")),
]


async def profit_and_loss(tx: Tx, *, date_from: date, date_to: date, entity_id: uuid.UUID | None = None,
                          cost_center_id: uuid.UUID | None = None, project_id: uuid.UUID | None = None,
                          sku_id: uuid.UUID | None = None) -> dict[str, Any]:
    if date_from > date_to:
        raise Invalid("The start date is after the end date.")
    accounts = await _accounts(tx)
    moves = await _movements(tx, date_from, date_to, entity_id=entity_id, cost_center_id=cost_center_id,
                             exclude_closing=True, project_id=project_id, sku_id=sku_id)
    buckets: dict[str, list[dict[str, Any]]] = {key: [] for key, _, _ in _PNL_SECTIONS}
    subtype_to_section = {sub: key for key, _, subs in _PNL_SECTIONS for sub in subs}
    for account_id, (debit, credit) in moves.items():
        account = accounts[account_id]
        if account["type"] not in ("income", "expense"):
            continue
        amount = _natural(account["type"], debit, credit)
        if amount == 0:
            continue
        fallback = "revenue" if account["type"] == "income" else "opex"
        section = subtype_to_section.get(account["subtype"], fallback)
        buckets[section].append({"account_id": account_id, "code": account["code"], "name": account["name"],
                                 "amount_minor": amount})
    sections = []
    totals: dict[str, int] = {}
    for key, label, _ in _PNL_SECTIONS:
        lines = sorted(buckets[key], key=lambda r: r["code"])
        totals[key] = sum(line["amount_minor"] for line in lines)
        sections.append({"key": key, "label": label, "lines": lines, "total_minor": totals[key]})
    revenue = totals["revenue"]
    gross = revenue - totals["cogs"]
    ebitda = gross - totals["payroll"] - totals["opex"]
    ebit = ebitda - totals["depreciation"]
    net = ebit - totals["interest"] + totals["other_income"] - totals["other_expense"]
    return {"date_from": date_from, "date_to": date_to, "entity_id": entity_id, "cost_center_id": cost_center_id,
            "sections": sections,
            "summary": {"revenue_minor": revenue, "gross_profit_minor": gross, "ebitda_minor": ebitda,
                        "operating_profit_minor": ebit, "net_profit_minor": net,
                        "total_income_minor": revenue + totals["other_income"],
                        "total_expense_minor": revenue + totals["other_income"] - net}}


async def balance_sheet(tx: Tx, *, as_of: date, entity_id: uuid.UUID | None = None) -> dict[str, Any]:
    accounts = await _accounts(tx)
    moves = await _movements(tx, None, as_of, entity_id=entity_id)
    groups: dict[str, list[dict[str, Any]]] = {k: [] for k in (
        "current_assets", "non_current_assets", "current_liabilities", "non_current_liabilities", "equity")}
    earnings = 0  # income - expense since inception; closing entries have already moved closed years to equity
    for account_id, (debit, credit) in moves.items():
        account = accounts[account_id]
        typ = account["type"]
        amount = _natural(typ, debit, credit)
        if typ in ("income", "expense"):
            earnings += amount if typ == "income" else -amount
            continue
        if amount == 0:
            continue
        line = {"account_id": account_id, "code": account["code"], "name": account["name"], "amount_minor": amount,
                "schedule_iii_head": account["schedule_iii_head"]}
        non_current = account["subtype"] in NON_CURRENT_SUBTYPES
        if typ == "asset":
            groups["non_current_assets" if non_current else "current_assets"].append(line)
        elif typ == "liability":
            groups["non_current_liabilities" if non_current else "current_liabilities"].append(line)
        else:
            groups["equity"].append(line)
    for lines in groups.values():
        lines.sort(key=lambda r: r["code"])
    if earnings != 0:
        groups["equity"].append({"account_id": None, "code": "—", "name": "Current period earnings",
                                 "amount_minor": earnings, "schedule_iii_head": "Reserves and surplus"})
    total = {k: sum(line["amount_minor"] for line in v) for k, v in groups.items()}
    assets = total["current_assets"] + total["non_current_assets"]
    liabilities = total["current_liabilities"] + total["non_current_liabilities"]
    return {"as_of": as_of, "entity_id": entity_id, "groups": groups, "totals": total,
            "total_assets_minor": assets, "total_liabilities_minor": liabilities, "total_equity_minor": total["equity"],
            "total_equity_and_liabilities_minor": liabilities + total["equity"],
            "checks": {"balanced": assets == liabilities + total["equity"],
                       "difference_minor": assets - liabilities - total["equity"]}}


async def schedule_iii(tx: Tx, *, as_of: date, entity_id: uuid.UUID | None = None) -> dict[str, Any]:
    """Balance sheet regrouped under Companies Act 2013, Schedule III (Division I) line items."""
    sheet = await balance_sheet(tx, as_of=as_of, entity_id=entity_id)
    out: dict[str, dict[str, int]] = {"assets": {}, "equity_and_liabilities": {}}
    for group, lines in sheet["groups"].items():
        side = "assets" if group.endswith("assets") else "equity_and_liabilities"
        for line in lines:
            head = line["schedule_iii_head"] or "Unmapped"
            out[side][head] = out[side].get(head, 0) + line["amount_minor"]
    return {"as_of": as_of, "assets": [{"head": k, "amount_minor": v} for k, v in sorted(out["assets"].items())],
            "total_assets_minor": sheet["total_assets_minor"],
            "total_equity_and_liabilities_minor": sheet["total_equity_and_liabilities_minor"],
            "equity_and_liabilities": [{"head": k, "amount_minor": v}
                                       for k, v in sorted(out["equity_and_liabilities"].items())],
            "checks": sheet["checks"],
            "note": "Mapping is decision support. Statutory financial statements must be finalised by your CA."}


async def cash_position(tx: Tx, as_of: date, entity_id: uuid.UUID | None = None) -> int:
    return int(await tx.fetch_val(
        "SELECT coalesce(sum(l.debit_minor - l.credit_minor), 0) FROM ledger_lines l "
        "JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.is_cash AND l.entry_date <= %(d)s "
        "AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s)", {"d": as_of, "e": entity_id}) or 0)


async def cash_flow(tx: Tx, *, date_from: date, date_to: date, entity_id: uuid.UUID | None = None) -> dict[str, Any]:
    if date_from > date_to:
        raise Invalid("The start date is after the end date.")
    accounts = await _accounts(tx)
    rows = await tx.fetch_all("SELECT * FROM app.cash_flow_lines(%(f)s, %(t)s, %(e)s)",
                              {"f": date_from, "t": date_to, "e": entity_id})
    activities: dict[str, dict[str, Any]] = {
        k: {"key": k, "label": label, "lines": [], "inflow_minor": 0, "outflow_minor": 0, "net_minor": 0}
        for k, label in (("operating", "Operating activities"), ("investing", "Investing activities"),
                         ("financing", "Financing activities"))}
    for row in rows:
        account = accounts[row["account_id"]]
        net = int(row["inflow_minor"]) - int(row["outflow_minor"])
        if net == 0:
            continue
        bucket = activities[row["cash_flow_category"]]
        bucket["lines"].append({"account_id": row["account_id"], "code": account["code"], "name": account["name"],
                                "inflow_minor": int(row["inflow_minor"]), "outflow_minor": int(row["outflow_minor"]),
                                "net_minor": net})
        bucket["net_minor"] += net
        bucket["inflow_minor"] += int(row["inflow_minor"])
        bucket["outflow_minor"] += int(row["outflow_minor"])
    for bucket in activities.values():
        bucket["lines"].sort(key=lambda r: r["code"])
    opening = await cash_position(tx, date_from - timedelta(days=1), entity_id)
    closing = await cash_position(tx, date_to, entity_id)
    net_change = sum(b["net_minor"] for b in activities.values())
    return {"date_from": date_from, "date_to": date_to, "method": "direct",
            "activities": list(activities.values()), "opening_cash_minor": opening, "closing_cash_minor": closing,
            "net_change_minor": net_change,
            "checks": {"reconciles": opening + net_change == closing,
                       "difference_minor": opening + net_change - closing}}


async def general_ledger(tx: Tx, *, account_id: uuid.UUID, date_from: date, date_to: date,
                         entity_id: uuid.UUID | None = None, limit: int = 500, offset: int = 0) -> dict[str, Any]:
    account = await tx.fetch_one(
        "SELECT id, code, name, type, subtype FROM accounts WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": account_id})
    if account is None:
        raise NotFound("Account not found.")
    opening_row = await tx.fetch_one(
        "SELECT coalesce(sum(debit_minor), 0) AS d, coalesce(sum(credit_minor), 0) AS c FROM ledger_lines "
        "WHERE org_id = app.current_org() AND account_id = %(a)s AND entry_date < %(f)s "
        "AND (%(e)s::uuid IS NULL OR entity_id = %(e)s)", {"a": account_id, "f": date_from, "e": entity_id})
    assert opening_row is not None
    opening = _natural(account["type"], int(opening_row["d"]), int(opening_row["c"]))
    rows = await tx.fetch_all(
        "SELECT l.id, l.entry_id, e.seq, l.entry_date, e.narration, e.entry_type, e.source_type, e.source_id, "
        "       l.debit_minor, l.credit_minor, l.memo, l.cost_center_id, l.party_type, l.party_id, "
        "       count(*) OVER () AS total "
        "FROM ledger_lines l JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
        "WHERE l.org_id = app.current_org() AND l.account_id = %(a)s AND l.entry_date BETWEEN %(f)s AND %(t)s "
        "AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "ORDER BY l.entry_date, e.seq, l.line_no LIMIT %(l)s OFFSET %(o)s",
        {"a": account_id, "f": date_from, "t": date_to, "e": entity_id,
         "l": max(1, min(limit, 2000)), "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    running = opening
    if offset:
        skipped = await tx.fetch_one(
            "SELECT coalesce(sum(debit_minor), 0) AS d, coalesce(sum(credit_minor), 0) AS c FROM ("
            " SELECT l.debit_minor, l.credit_minor FROM ledger_lines l "
            " JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
            " WHERE l.org_id = app.current_org() AND l.account_id = %(a)s AND l.entry_date BETWEEN %(f)s AND %(t)s "
            " AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) ORDER BY l.entry_date, e.seq, l.line_no LIMIT %(o)s) s",
            {"a": account_id, "f": date_from, "t": date_to, "e": entity_id, "o": offset})
        assert skipped is not None
        running += _natural(account["type"], int(skipped["d"]), int(skipped["c"]))
    for row in rows:
        row.pop("total", None)
        running += _natural(account["type"], row["debit_minor"], row["credit_minor"])
        row["balance_minor"] = running
    closing_row = await tx.fetch_one(
        "SELECT coalesce(sum(debit_minor), 0) AS d, coalesce(sum(credit_minor), 0) AS c FROM ledger_lines "
        "WHERE org_id = app.current_org() AND account_id = %(a)s AND entry_date <= %(t)s "
        "AND (%(e)s::uuid IS NULL OR entity_id = %(e)s)", {"a": account_id, "t": date_to, "e": entity_id})
    assert closing_row is not None
    return {"account": account, "date_from": date_from, "date_to": date_to, "opening_balance_minor": opening,
            "closing_balance_minor": _natural(account["type"], int(closing_row["d"]), int(closing_row["c"])),
            "rows": rows, "total": total}


async def account_balance(tx: Tx, ref: str, *, as_of: date, entity_id: uuid.UUID | None = None) -> int:
    """Natural-direction balance of one account (by id, system_key or code)."""
    from koshai.modules.ledger.service import account_id as resolve

    acc_id = await resolve(tx, ref)
    row = await tx.fetch_one(
        "SELECT a.type, coalesce(sum(l.debit_minor), 0) AS d, coalesce(sum(l.credit_minor), 0) AS c "
        "FROM accounts a LEFT JOIN ledger_lines l ON l.org_id = a.org_id AND l.account_id = a.id "
        "  AND l.entry_date <= %(d)s AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "WHERE a.org_id = app.current_org() AND a.id = %(a)s GROUP BY a.type",
        {"a": acc_id, "d": as_of, "e": entity_id})
    assert row is not None
    return _natural(row["type"], int(row["d"]), int(row["c"]))
