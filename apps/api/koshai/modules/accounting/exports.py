"""CSV exports: trial balance, general ledger, journal register.

* Streamed: rows are read through a server-side cursor in batches and written as they come;
  a ten-year ledger never sits in memory.
* Formula-injection safe: any text cell that a spreadsheet would treat as a formula (it starts
  with ``=``, ``+``, ``-``, ``@``, a tab or a carriage return) is prefixed with an apostrophe.
  Amount cells are produced here from integers and are written as plain decimals.
* Audited: every export is written to the audit chain before the first byte leaves. Exports
  above the workspace's row threshold also raise a ``mass_export`` security event.
* Auditors can export (read-only database role): the data transaction never writes.

Amounts are rupees with exactly two decimals (``1234.50``), derived from integer paise.
"""

from __future__ import annotations

import csv
import io
import uuid
from collections.abc import AsyncIterator, Callable
from datetime import date
from typing import Any

from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, NotFound
from koshai.modules.accounting import common
from koshai.modules.ledger import reports as ledger_reports

DEFAULT_MASS_EXPORT_ROWS = 10_000
BATCH_ROWS = 2_000
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
BOM = "\ufeff"  # lets Excel open UTF-8 (₹, Indic narration) correctly


def safe_cell(value: Any) -> str:
    """Text for one CSV cell, neutralised against spreadsheet formula injection."""
    if value is None:
        return ""
    text = str(value)
    if text.startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def rupees(minor: int | None) -> str:
    """Integer paise -> '1234.50' (no float, no grouping). Negative values keep their sign."""
    if minor is None:
        return ""
    sign = "-" if minor < 0 else ""
    whole, paise = divmod(abs(int(minor)), 100)
    return f"{sign}{whole}.{paise:02d}"


def render(rows: list[list[str]]) -> bytes:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL).writerows(rows)
    return buffer.getvalue().encode("utf-8")


async def mass_export_threshold(tx: Tx) -> int:
    value = await tx.fetch_val(
        "SELECT (settings->>'mass_export_row_threshold')::bigint FROM organizations WHERE id = app.current_org()")
    return int(value) if value is not None and int(value) > 0 else DEFAULT_MASS_EXPORT_ROWS


async def record_export(tx: Tx, p: Principal, *, export: str, rows: int, params: dict[str, Any]) -> dict[str, Any]:
    """Audit the export (and flag it when it is unusually large). Returns what was recorded."""
    threshold = await mass_export_threshold(tx)
    mass = rows > threshold
    detail = {"export": export, "format": "csv", "rows": rows, "params": params, "mass_export": mass,
              "actor_role": p.role_key}
    await tx.audit("accounting.export", "export", export, detail)
    if mass:
        await tx.fetch_val("SELECT app.record_mass_export(%(x)s, %(n)s, %(d)s)",
                           {"x": export, "n": rows, "d": J({"params": params, "threshold": threshold})})
    return {"rows": rows, "mass_export": mass, "threshold": threshold}


def _tenant(c: Container, p: Principal) -> Any:
    assert p.org_id is not None
    return c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind, db_role="auditor" if p.is_auditor else "app",
                       request_id=p.request_id, request_ip=p.ip, session_id=p.session_id)


async def _stream(c: Container, p: Principal, header: list[str], sql: str, params: dict[str, Any],
                  to_rows: Callable[[dict[str, Any]], list[list[str]]]) -> AsyncIterator[bytes]:
    """Yield the CSV in chunks from its own read-only pass over the data (server-side cursor)."""
    yield (BOM + render([header]).decode("utf-8")).encode("utf-8")
    async with _tenant(c, p) as tx, tx.conn.cursor(name=f"export_{uuid.uuid4().hex}") as cursor:
        await cursor.execute(sql, params)
        while True:
            batch = await cursor.fetchmany(BATCH_ROWS)
            if not batch:
                break
            out: list[list[str]] = []
            for row in batch:
                out.extend(to_rows(row))
            if out:
                yield render(out)


# ---------------------------------------------------------------------------------------
# Trial balance
# ---------------------------------------------------------------------------------------

TRIAL_BALANCE_HEADER = ["Account code", "Account name", "Type", "Debit", "Credit", "Turnover debit", "Turnover credit"]


async def trial_balance(tx: Tx, p: Principal, *, as_of: date, entity_id: uuid.UUID | None) -> tuple[bytes, dict[str, Any]]:
    """Small by nature (one row per account): rendered in one piece from the ledger's own trial balance."""
    entities = common.entity_filter(p, entity_id)
    if entities is not None and len(entities) > 1:
        raise Invalid("Choose one entity for this export.", code="entity_required")
    tb = await ledger_reports.trial_balance(tx, as_of=as_of, entity_id=entities[0] if entities else None)
    rows = [TRIAL_BALANCE_HEADER]
    rows += [[safe_cell(r["code"]), safe_cell(r["name"]), safe_cell(r["type"]), rupees(r["debit_minor"]),
              rupees(r["credit_minor"]), rupees(r["turnover_debit_minor"]), rupees(r["turnover_credit_minor"])]
             for r in tb["rows"]]
    rows.append(["", "Total", "", rupees(tb["total_debit_minor"]), rupees(tb["total_credit_minor"]), "", ""])
    recorded = await record_export(tx, p, export="trial_balance", rows=len(tb["rows"]),
                                   params={"as_of": as_of.isoformat(), "entity_id": str(entity_id) if entity_id else None})
    return (BOM + render(rows).decode("utf-8")).encode("utf-8"), recorded


# ---------------------------------------------------------------------------------------
# Journal register (every line of every entry, in posting order)
# ---------------------------------------------------------------------------------------

JOURNAL_HEADER = ["Entry no", "Date", "Posted at", "Type", "Entity", "Narration", "Source", "Line", "Account code",
                  "Account name", "Debit", "Credit", "Currency", "Foreign amount", "FX rate", "Cost centre",
                  "Party type", "Memo", "Reverses entry no", "Entry hash"]

_JOURNAL_FILTER = (
    "FROM ledger_lines l JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
    "JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
    "JOIN entities en ON en.org_id = e.org_id AND en.id = e.entity_id "
    "LEFT JOIN org_nodes n ON n.org_id = l.org_id AND n.id = l.cost_center_id "
    "LEFT JOIN journal_entries o ON o.org_id = e.org_id AND o.id = e.reverses_entry_id "
    "WHERE l.org_id = app.current_org() AND l.entry_date BETWEEN %(f)s AND %(t)s "
    "AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) AND e.seq <= %(max_seq)s ")


def _journal_rows(row: dict[str, Any]) -> list[list[str]]:
    return [[str(row["seq"]), row["entry_date"].isoformat(), row["posted_at"].isoformat(), safe_cell(row["entry_type"]),
             safe_cell(row["entity_name"]), safe_cell(row["narration"]), safe_cell(row["source_type"]),
             str(row["line_no"]), safe_cell(row["code"]), safe_cell(row["name"]), rupees(row["debit_minor"]),
             rupees(row["credit_minor"]), safe_cell(row["txn_currency"]), rupees(row["txn_amount_minor"]),
             _rate(row["fx_rate_e8"]), safe_cell(row["cost_center_code"]), safe_cell(row["party_type"]),
             safe_cell(row["memo"]), "" if row["reverses_seq"] is None else str(row["reverses_seq"]),
             safe_cell(row["entry_hash_hex"])]]


def _rate(rate_e8: int | None) -> str:
    if rate_e8 is None:
        return ""
    whole, frac = divmod(int(rate_e8), 10**8)
    return f"{whole}.{frac:08d}"


async def _max_seq(tx: Tx) -> int:
    return int(await tx.fetch_val(
        "SELECT coalesce(max(seq), 0) FROM journal_entries WHERE org_id = app.current_org()") or 0)


async def journal_register(c: Container, tx: Tx, p: Principal, *, date_from: date, date_to: date,
                           entity_id: uuid.UUID | None) -> tuple[AsyncIterator[bytes], dict[str, Any]]:
    if date_from > date_to:
        raise Invalid("The start date is after the end date.")
    # Pin the export to what exists right now: entries posted while it streams are not half-included.
    params = {"f": date_from, "t": date_to, "e": common.entity_filter(p, entity_id), "max_seq": await _max_seq(tx)}
    rows = int(await tx.fetch_val("SELECT count(*) " + _JOURNAL_FILTER, params) or 0)
    recorded = await record_export(tx, p, export="journal_register", rows=rows, params={
        "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
        "entity_id": str(entity_id) if entity_id else None})
    sql = ("SELECT e.seq, l.entry_date, e.posted_at, e.entry_type, en.name AS entity_name, e.narration, e.source_type, "
           "l.line_no, a.code, a.name, l.debit_minor, l.credit_minor, l.txn_currency, l.txn_amount_minor, l.fx_rate_e8, "
           "n.code AS cost_center_code, l.party_type, l.memo, o.seq AS reverses_seq, "
           "encode(e.entry_hash, 'hex') AS entry_hash_hex " + _JOURNAL_FILTER + "ORDER BY e.seq, l.line_no")
    return _stream(c, p, JOURNAL_HEADER, sql, params, _journal_rows), recorded


# ---------------------------------------------------------------------------------------
# General ledger (per account: opening balance, movements with running balance, closing)
# ---------------------------------------------------------------------------------------

GENERAL_LEDGER_HEADER = ["Account code", "Account name", "Date", "Entry no", "Type", "Narration", "Memo", "Cost centre",
                         "Debit", "Credit", "Balance"]

_GL_FILTER = (
    "FROM ledger_lines l JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
    "JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
    "LEFT JOIN org_nodes n ON n.org_id = l.org_id AND n.id = l.cost_center_id "
    "WHERE l.org_id = app.current_org() AND l.entry_date BETWEEN %(f)s AND %(t)s "
    "AND (%(a)s::uuid IS NULL OR l.account_id = %(a)s) "
    "AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) AND e.seq <= %(max_seq)s ")


async def general_ledger(c: Container, tx: Tx, p: Principal, *, date_from: date, date_to: date,
                         account_id: uuid.UUID | None, entity_id: uuid.UUID | None) -> tuple[AsyncIterator[bytes], dict[str, Any]]:
    if date_from > date_to:
        raise Invalid("The start date is after the end date.")
    accounts = await common.load_accounts(tx)
    if account_id is not None and account_id not in accounts:
        raise NotFound("Account not found.")
    entities = common.entity_filter(p, entity_id)
    params = {"f": date_from, "t": date_to, "a": account_id, "e": entities, "max_seq": await _max_seq(tx)}
    rows = int(await tx.fetch_val("SELECT count(*) " + _GL_FILTER, params) or 0)
    opening_rows = await tx.fetch_all(
        "SELECT l.account_id, sum(l.debit_minor)::bigint AS d, sum(l.credit_minor)::bigint AS c FROM ledger_lines l "
        "WHERE l.org_id = app.current_org() AND l.entry_date < %(f)s AND (%(a)s::uuid IS NULL OR l.account_id = %(a)s) "
        "AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) GROUP BY l.account_id", params)
    openings = {r["account_id"]: common.natural(accounts[r["account_id"]]["type"], int(r["d"]), int(r["c"]))
                for r in opening_rows}
    recorded = await record_export(tx, p, export="general_ledger", rows=rows, params={
        "date_from": date_from.isoformat(), "date_to": date_to.isoformat(),
        "account_id": str(account_id) if account_id else None, "entity_id": str(entity_id) if entity_id else None})

    state: dict[str, Any] = {"account": None, "balance": 0}

    def to_rows(row: dict[str, Any]) -> list[list[str]]:
        out: list[list[str]] = []
        account = accounts[row["account_id"]]
        if state["account"] != row["account_id"]:
            if state["account"] is not None:
                previous = accounts[state["account"]]
                out.append([safe_cell(previous["code"]), safe_cell(previous["name"]), date_to.isoformat(), "", "",
                            "Closing balance", "", "", "", "", rupees(state["balance"])])
            state["account"] = row["account_id"]
            state["balance"] = openings.get(row["account_id"], 0)
            out.append([safe_cell(account["code"]), safe_cell(account["name"]), date_from.isoformat(), "", "",
                        "Opening balance", "", "", "", "", rupees(state["balance"])])
        state["balance"] += common.natural(account["type"], row["debit_minor"], row["credit_minor"])
        out.append([safe_cell(account["code"]), safe_cell(account["name"]), row["entry_date"].isoformat(),
                    str(row["seq"]), safe_cell(row["entry_type"]), safe_cell(row["narration"]), safe_cell(row["memo"]),
                    safe_cell(row["cost_center_code"]), rupees(row["debit_minor"]), rupees(row["credit_minor"]),
                    rupees(state["balance"])])
        return out

    sql = ("SELECT l.account_id, l.entry_date, e.seq, e.entry_type, e.narration, l.memo, n.code AS cost_center_code, "
           "l.debit_minor, l.credit_minor " + _GL_FILTER + "ORDER BY a.code, l.entry_date, e.seq, l.line_no")

    async def body() -> AsyncIterator[bytes]:
        async for chunk in _stream(c, p, GENERAL_LEDGER_HEADER, sql, params, to_rows):
            yield chunk
        if state["account"] is not None:
            last = accounts[state["account"]]
            yield render([[safe_cell(last["code"]), safe_cell(last["name"]), date_to.isoformat(), "", "",
                           "Closing balance", "", "", "", "", rupees(state["balance"])]])

    return body(), recorded
