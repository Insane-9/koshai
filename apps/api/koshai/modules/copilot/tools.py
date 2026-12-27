"""The copilot's tool allow-list: read-only, deterministic SQL projections of the books.

A question never reaches SQL directly. It is matched to tools from ``TOOLS`` (and only
those); each tool returns ``rows`` (what it read) and ``figures`` (the amounts an answer may
quote, each with its source). An answer may state an amount only if it equals, to the paisa,
an amount in some tool's output — ``verify.allowed_amounts`` collects them.

Tools from other modules (ratios from ``accounting.fpa``, aging from ``commerce``) are used
only when that module is importable and its tables are readable; otherwise they are skipped
and the answer says so.
"""

from __future__ import annotations

import importlib
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError
from koshai.core.money import format_inr
from koshai.modules.capture.nlu import lexicon
from koshai.modules.capture.nlu.words import fold
from koshai.modules.copilot.common import table_exists
from koshai.modules.ledger import reports

MAX_ACCOUNT_TOOLS = 2
LEDGER_ROWS = 20


@dataclass(slots=True)
class ToolContext:
    tx: Tx
    p: Principal
    as_of: date
    fy_start: date
    entity_id: uuid.UUID | None
    account_id: uuid.UUID | None = None
    question: str = ""
    date_from: date | None = None      # the period the question names; the year to date when it names none
    date_to: date | None = None

    def __post_init__(self) -> None:
        if self.date_from is None or self.date_to is None:
            self.date_from, self.date_to = period(self.question, self.as_of, self.fy_start)

    @property
    def span(self) -> tuple[date, date]:
        assert self.date_from is not None and self.date_to is not None
        return self.date_from, self.date_to


_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
_MONTH = re.compile(r"\b(?:in|for|of|during|since)?\s*(" + "|".join(_MONTHS) + r"|jan|feb|mar|apr|jun|jul|aug|sept?|oct|nov|dec)\b(?:\s+(20[0-9]{2}))?", re.I)
_LAST = r"(?:last|previous|past|pichhl[aei]|pichl[aei])"
_THIS = r"(?:this|current|is|iss)"


_HINDI_PERIOD = ((r"आज", " aaj "), (r"पिछल\S+", " pichle "), (r"इस\s+(?=महीन|हफ)", " is "), (r"महीन\S+", " mahine "), (r"हफ़?्त\S+", " hafte "))


def period(question: str, as_of: date, fy_start: date) -> tuple[date, date]:
    """The dates a question is about: "last month", "is mahine", "in October", "today"."""
    for hindi, latin in _HINDI_PERIOD:
        question = re.sub(hindi, latin, question)

    def says(pattern: str) -> bool:
        return bool(re.search(pattern, question, re.I))

    month_start = as_of.replace(day=1)
    if says(r"\b(?:today|aaj)\b"):
        return as_of, as_of
    if says(r"\byesterday\b"):
        return as_of - timedelta(days=1), as_of - timedelta(days=1)
    if says(rf"\b{_LAST}\s+(?:week|haft[ae])\b"):
        monday = as_of - timedelta(days=as_of.weekday() + 7)
        return monday, monday + timedelta(days=6)
    if says(rf"\b{_THIS}\s+(?:week|haft[ae])\b"):
        return as_of - timedelta(days=as_of.weekday()), as_of
    if says(rf"\b{_LAST}\s+(?:month|mahin[ae])\b"):
        end = month_start - timedelta(days=1)
        return end.replace(day=1), end
    if says(rf"\b{_THIS}\s+(?:month|mahin[ae])\b"):
        return month_start, as_of
    found = _MONTH.search(question)
    if found and (found[1].lower() not in ("may", "mar") or re.search(rf"\b(?:in|for|of|during)\s+{found[1]}\b", question, re.I)):
        number = next(i for i, name in enumerate(_MONTHS, 1) if name.startswith(found[1].lower()[:3]))
        year = int(found[2]) if found[2] else as_of.year if number <= as_of.month else as_of.year - 1
        start = date(year, number, 1)
        if start <= as_of:
            after = date(year + number // 12, number % 12 + 1, 1)
            return start, min(after - timedelta(days=1), as_of)
    return fy_start, as_of


@dataclass(slots=True)
class ToolResult:
    tool: str
    label: str
    params: dict[str, Any]
    rows: list[dict[str, Any]] = field(default_factory=list)
    figures: list[dict[str, Any]] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)  # pre-composed template lines (use only figures' amounts)
    unavailable: str | None = None

    def figure(self, label: str, amount_minor: int, **source: Any) -> dict[str, Any]:
        fig = {"label": label, "amount_minor": int(amount_minor),
               "source": {"tool": self.tool, **self.params, **source}}
        self.figures.append(fig)
        return fig

    def public(self) -> dict[str, Any]:
        return {"tool": self.tool, "label": self.label, "params": self.params, "rows": self.rows,
                "unavailable": self.unavailable}


ToolFn = Callable[[ToolContext, ToolResult], Awaitable[None]]


def _optional(module: str) -> Any | None:
    try:
        return importlib.import_module(module)
    except ImportError:  # pragma: no cover - module removed from the build
        return None


# --- tools --------------------------------------------------------------------------------------


async def _cash_position(ctx: ToolContext, out: ToolResult) -> None:
    total = await reports.cash_position(ctx.tx, ctx.as_of, ctx.entity_id)
    rows = await ctx.tx.fetch_all(
        "SELECT a.id AS account_id, a.code, a.name, coalesce(sum(l.debit_minor - l.credit_minor), 0)::bigint AS balance_minor "
        "FROM accounts a LEFT JOIN ledger_lines l ON l.org_id = a.org_id AND l.account_id = a.id AND l.entry_date <= %(d)s "
        " AND (%(e)s::uuid IS NULL OR l.entity_id = %(e)s) "
        "WHERE a.org_id = app.current_org() AND a.is_cash GROUP BY a.id, a.code, a.name ORDER BY a.code",
        {"d": ctx.as_of, "e": ctx.entity_id})
    out.rows = [{**r, "balance_minor": int(r["balance_minor"])} for r in rows if int(r["balance_minor"]) != 0]
    fig = out.figure("Cash and bank balance", total)
    out.lines.append(f"Cash and bank balance on {ctx.as_of:%d %b %Y}: {format_inr(fig['amount_minor'])}")
    for r in out.rows:
        f = out.figure(f"{r['name']} ({r['code']})", r["balance_minor"], account_code=r["code"])
        out.lines.append(f"  – {r['name']}: {format_inr(f['amount_minor'])}")


async def _profit_and_loss(ctx: ToolContext, out: ToolResult) -> None:
    start, end = ctx.span
    pnl = await reports.profit_and_loss(ctx.tx, date_from=start, date_to=end, entity_id=ctx.entity_id)
    s = pnl["summary"]
    out.rows = [{"key": sec["key"], "label": sec["label"], "total_minor": sec["total_minor"]} for sec in pnl["sections"]]
    dates = _dates(start, end)
    for key, label in (("revenue_minor", "Revenue"), ("gross_profit_minor", "Gross profit"),
                       ("ebitda_minor", "EBITDA"), ("total_expense_minor", "Total expenses"),
                       ("net_profit_minor", "Net profit")):
        fig = out.figure(label, s[key], field=key)
        out.lines.append(f"{label} ({dates}): {format_inr(fig['amount_minor'])}")


def _dates(start: date, end: date) -> str:
    return f"{start:%d %b %Y}" if start == end else f"{start:%d %b %Y} to {end:%d %b %Y}"


async def _spending(ctx: ToolContext, out: ToolResult) -> None:
    start, end = ctx.span
    pnl = await reports.profit_and_loss(ctx.tx, date_from=start, date_to=end, entity_id=ctx.entity_id)
    lines = [ln for sec in pnl["sections"] if sec["key"] not in ("revenue", "other_income") for ln in sec["lines"]]
    lines.sort(key=lambda ln: -ln["amount_minor"])
    out.rows = [{"code": ln["code"], "name": ln["name"], "amount_minor": ln["amount_minor"]} for ln in lines]
    total = out.figure("Total expenses", pnl["summary"]["total_expense_minor"], field="total_expense_minor")
    out.lines.append(f"You spent {format_inr(total['amount_minor'])} ({_dates(start, end)}).")
    for ln in lines[:5]:
        fig = out.figure(ln["name"], ln["amount_minor"], account_code=ln["code"])
        out.lines.append(f"  – {ln['name']}: {format_inr(fig['amount_minor'])}")
    if len(lines) > 5:
        out.lines.append(f"  – and {len(lines) - 5} more, in Reports → Profit and loss")
    out.lines.append("Machines, laptops and other things kept as fixed assets are not counted here.")


async def _recent_entries(ctx: ToolContext, out: ToolResult) -> None:
    asked = re.search(r"\b([1-9]|1[0-9]|20)\b", ctx.question)
    rows = await ctx.tx.fetch_all(
        "SELECT seq, entry_date, narration, total_minor FROM journal_entries WHERE org_id = app.current_org() "
        "AND (%(e)s::uuid IS NULL OR entity_id = %(e)s) ORDER BY seq DESC LIMIT %(n)s",
        {"e": ctx.entity_id, "n": int(asked[1]) if asked else 5})
    out.rows = rows
    out.lines.append(f"Your last {len(rows)} entries, newest first:" if rows else "There are no entries in your books yet.")
    for r in rows:
        fig = out.figure(f"Entry {r['seq']}", r["total_minor"], entry_seq=r["seq"])
        out.lines.append(f"  – {r['entry_date']:%d %b}: {r['narration'][:80]}, {format_inr(fig['amount_minor'])}")


async def _balance_sheet(ctx: ToolContext, out: ToolResult) -> None:
    bs = await reports.balance_sheet(ctx.tx, as_of=ctx.as_of, entity_id=ctx.entity_id)
    out.rows = [{"group": k, "total_minor": v} for k, v in bs["totals"].items()]
    out.rows.append({"check": "balanced", "ok": bs["checks"]["balanced"], "difference_minor": bs["checks"]["difference_minor"]})
    for key, label in (("total_assets_minor", "Total assets"), ("total_liabilities_minor", "Total liabilities"),
                       ("total_equity_minor", "Total equity")):
        fig = out.figure(label, bs[key], field=key)
        out.lines.append(f"{label} on {ctx.as_of:%d %b %Y}: {format_inr(fig['amount_minor'])}")
    if not bs["checks"]["balanced"]:
        out.lines.append("The balance sheet does not tie out — investigate before relying on it.")


async def _trial_balance(ctx: ToolContext, out: ToolResult) -> None:
    tb = await reports.trial_balance(ctx.tx, as_of=ctx.as_of, entity_id=ctx.entity_id)
    out.rows = [{"code": r["code"], "name": r["name"], "debit_minor": r["debit_minor"], "credit_minor": r["credit_minor"]}
                for r in tb["rows"]]
    d = out.figure("Trial balance — total debits", tb["total_debit_minor"], field="total_debit_minor")
    c = out.figure("Trial balance — total credits", tb["total_credit_minor"], field="total_credit_minor")
    out.lines.append(f"Trial balance on {ctx.as_of:%d %b %Y}: debits {format_inr(d['amount_minor'])}, "
                     f"credits {format_inr(c['amount_minor'])} — "
                     + ("balanced." if tb["checks"]["balanced"] else "NOT balanced."))


async def _cash_flow(ctx: ToolContext, out: ToolResult) -> None:
    cf = await reports.cash_flow(ctx.tx, date_from=ctx.fy_start, date_to=ctx.as_of, entity_id=ctx.entity_id)
    out.rows = [{"key": a["key"], "label": a["label"], "inflow_minor": a["inflow_minor"], "outflow_minor": a["outflow_minor"],
                 "net_minor": a["net_minor"]} for a in cf["activities"]]
    o = out.figure("Opening cash", cf["opening_cash_minor"], field="opening_cash_minor")
    out.lines.append(f"Cash flow {ctx.fy_start:%d %b %Y} to {ctx.as_of:%d %b %Y}: opening {format_inr(o['amount_minor'])}")
    for a in cf["activities"]:
        f = out.figure(f"Net cash from {a['label'].lower()}", a["net_minor"], activity=a["key"])
        out.lines.append(f"  – {a['label']}: {format_inr(f['amount_minor'])}")
    cl = out.figure("Closing cash", cf["closing_cash_minor"], field="closing_cash_minor")
    out.lines.append(f"  Closing cash: {format_inr(cl['amount_minor'])}")


async def _account_ledger(ctx: ToolContext, out: ToolResult) -> None:
    assert ctx.account_id is not None
    start, end = ctx.span
    gl = await reports.general_ledger(ctx.tx, account_id=ctx.account_id, date_from=start, date_to=end,
                                      entity_id=ctx.entity_id, limit=LEDGER_ROWS)
    acc = gl["account"]
    out.label = f"Account ledger — {acc['name']}"
    out.rows = [{"entry_id": r["entry_id"], "entry_date": r["entry_date"], "narration": r["narration"],
                 "debit_minor": r["debit_minor"], "credit_minor": r["credit_minor"], "balance_minor": r["balance_minor"]}
                for r in gl["rows"]]
    movement = gl["closing_balance_minor"] - gl["opening_balance_minor"]
    o = out.figure(f"{acc['name']} — opening balance", gl["opening_balance_minor"], account_code=acc["code"])
    m = out.figure(f"{acc['name']} — movement", movement, account_code=acc["code"])
    c = out.figure(f"{acc['name']} — closing balance", gl["closing_balance_minor"], account_code=acc["code"])
    out.lines.append(f"{acc['name']} ({acc['code']}): opening {format_inr(o['amount_minor'])}, movement "
                     f"{format_inr(m['amount_minor'])}, closing {format_inr(c['amount_minor'])} "
                     f"({_dates(start, end)}, {gl['total']} entr{'y' if gl['total'] == 1 else 'ies'})")


_ONE_RATIO: list[tuple[str, re.Pattern[str]]] = [
    ("runway", re.compile(r"\brunway\b", re.I)), ("burn", re.compile(r"\bburn", re.I)), ("margin", re.compile(r"\bmargins?\b", re.I)),
    ("current", re.compile(r"\bcurrent\s+ratio", re.I)), ("quick", re.compile(r"\bquick\s+ratio", re.I)), ("debt", re.compile(r"\bdebt", re.I)),
    ("dso", re.compile(r"\bdso\b|\bdays\s+sales", re.I)), ("dpo", re.compile(r"\bdpo\b|\bdays\s+payable", re.I))]
_REASONS = {"nothing_recorded": "nothing is recorded in your books yet, so I cannot work it out",
            "not_burning_cash": "you are not burning cash, so there is no end date", "insufficient_history": "needs a longer history to work out",
            "denominator_is_zero": "not meaningful yet, there is nothing to divide by", "denominator_is_negative": "not meaningful, the figure it divides by is below zero",
            "revenue_did_not_grow": "not meaningful, revenue did not grow"}


async def _ratios(ctx: ToolContext, out: ToolResult) -> None:
    fpa = _optional("koshai.modules.accounting.fpa")
    if fpa is None:
        out.unavailable = "The accounting module is not installed."
        return
    data = await fpa.ratios(ctx.tx, ctx.p, as_of=ctx.as_of, date_from=ctx.fy_start, entity_id=ctx.entity_id)
    about = [key for key, words in _ONE_RATIO if words.search(ctx.question)]
    chosen = [i for i in data["ratios"] if any(key in i["key"] for key in about)]
    for item in chosen or data["ratios"]:
        row = {"key": item["key"], "label": item["label"], "unit": item.get("unit"), "value": item.get("value"),
               "reason": item.get("reason")}
        for k in ("numerator_minor", "denominator_minor"):
            if isinstance(item.get(k), int):
                row[k] = item[k]
        out.rows.append(row)
        if item.get("value") is None:
            out.lines.append(f"{item['label']}: {_REASONS.get(item.get('reason') or '', 'not enough data yet')}")
        else:
            unit = {"percent": "%", "x": "×", "days": " days", "months": " months"}.get(item.get("unit") or "", "")
            out.lines.append(f"{item['label']}: {item['value']}{unit}")


async def _aging(side: str, ctx: ToolContext, out: ToolResult) -> None:
    aging = _optional("koshai.modules.commerce.aging")
    if aging is None or not await table_exists(ctx.tx, "invoices" if side == "ar" else "bills"):
        out.unavailable = "Receivables and payables are not set up in this workspace."
        return
    data = await aging.aging(ctx.tx, side, as_of=ctx.as_of, entity_id=ctx.entity_id)
    who = "Receivables (customers owe you)" if side == "ar" else "Payables (you owe vendors)"
    out.rows = [{"party_name": r["party_name"], "total_minor": r["total_minor"]} for r in data["by_party"][:10]]
    t = out.figure(f"{who} — total outstanding", data["total_minor"], field="total_minor")
    out.lines.append(f"{who} on {ctx.as_of:%d %b %Y}: {format_inr(t['amount_minor'])}")
    for bucket, amount in data["buckets"].items():
        if amount:
            f = out.figure(f"{who} — {bucket.replace('_', ' ')}", amount, bucket=bucket)
            out.lines.append(f"  – {bucket.replace('_', ' ')}: {format_inr(f['amount_minor'])}")


async def _aging_ar(ctx: ToolContext, out: ToolResult) -> None:
    await _aging("ar", ctx, out)


async def _aging_ap(ctx: ToolContext, out: ToolResult) -> None:
    await _aging("ap", ctx, out)


TOOLS: dict[str, tuple[str, ToolFn]] = {
    "cash_position": ("Cash position", _cash_position),
    "profit_and_loss": ("Profit and loss", _profit_and_loss),
    "spending": ("Spending", _spending),
    "recent_entries": ("Recent entries", _recent_entries),
    "balance_sheet": ("Balance sheet", _balance_sheet),
    "trial_balance": ("Trial balance", _trial_balance),
    "cash_flow": ("Cash flow", _cash_flow),
    "account_ledger": ("Account ledger", _account_ledger),
    "ratios": ("Financial ratios", _ratios),
    "aging_ar": ("Receivables aging", _aging_ar),
    "aging_ap": ("Payables aging", _aging_ap),
}


# --- selection ----------------------------------------------------------------------------------

_SELECTORS: list[tuple[str, re.Pattern[str]]] = [
    ("trial_balance", re.compile(r"\btrial\s+balance\b|\bTB\b", re.I)),
    ("balance_sheet", re.compile(r"\bbalance\s+sheet\b|\bnet\s*worth\b|\b(?:total\s+)?(?:assets|liabilities)\b|\bequity\b", re.I)),
    ("cash_flow", re.compile(r"\bcash\s*flows?\b|\bcash\s+(?:in|out)flows?\b", re.I)),
    ("cash_position", re.compile(r"\bcash\b|\bbank\s+balance\b|\bhow\s+much\s+(?:money|cash)\b|\bliquidity\b", re.I)),
    ("profit_and_loss", re.compile(r"\bp\s*&\s*l\b|\bpnl\b|\bprofit|\blos(?:s|ses)\b|\brevenue\b|\bsales\b|\bturnover\b|"
                                   r"\bincome\s+statement\b|\b(?:total\s+)?expenses?\b|\bebitda\b|\bearn", re.I)),
    ("ratios", re.compile(r"\bratios?\b|\brunway\b|\bburn\b|\bmargins?\b|\bdso\b|\bdpo\b|\bdebt[- ]to[- ]equity\b|"
                          r"\bcurrent\s+ratio\b|\bquick\s+ratio\b", re.I)),
    ("aging_ar", re.compile(r"\breceivables?\b|\bdebtors?\b|\bcustomers?\s+owe\b|\bow(?:es?|ns)\s+(?:us|me)\b|\boverdue\s+invoices?\b|"
                            r"\b(?:ar|receivables?)\s+aging\b|\bageing\b|\baging\b", re.I)),
    ("aging_ap", re.compile(r"\bpayables?\b|\bcreditors?\b|\bwe\s+owe\b|\bdo\s+i\s+owe\b|\bvendors?\s+(?:dues|owed)\b|"
                            r"\bunpaid\s+bills?\b|\bap\s+aging\b", re.I)),
]
_SPENDING = re.compile(r"\b(?:spen[dt]|spending|kharch\w*|expenses?)\b|खर्च", re.I)
_RECENT = re.compile(r"\b(?:last|latest|recent|newest|pichhl\w+|aakhri)\b.{0,20}\b(?:entr(?:y|ies)|transactions?|vouchers?|journals?)\b", re.I)
_LEDGER_HINT = re.compile(r"\bledger\b|\baccount\b|\bspen[dt]\b|\bspending\b|\bpaid\b|\bbalance\s+(?:of|in|on)\b|\bhow\s+much\b|\bkitn[aei]\b|\bkharch\w*|कितन|खर्च", re.I)
_SNAPSHOT_HINT = re.compile(r"\bbooks?\b|\bfinanc(?:es|ials?)\b|\bhow\s+(?:are|is)\s+(?:we|my|our|the\s+business)\b|"
                            r"\bsnapshot\b|\bposition\b|\bnumbers\b", re.I)
_NAME_STOP = frozenset("and of the expense expenses account accounts payable receivable other - / & primary".split())


@dataclass(frozen=True, slots=True)
class Selection:
    tool: str
    account_id: uuid.UUID | None = None


async def select(tx: Tx, question: str) -> list[Selection]:
    """Deterministic tool choice. Only names from ``TOOLS`` are ever returned."""
    picked: list[Selection] = [Selection(name) for name, pattern in _SELECTORS if pattern.search(question)]
    if _LEDGER_HINT.search(question):
        accounts = await tx.fetch_all(
            "SELECT id, code, name, is_cash, system_key FROM accounts WHERE org_id = app.current_org() AND is_active ORDER BY code")
        words = set(re.findall(r"[a-z]{3,}", question.lower()))
        explicit_ledger = bool(re.search(r"\bledger\b", question, re.I))
        hits = 0
        for acc in accounts:
            if acc["is_cash"] and not explicit_ledger:
                continue
            tokens = {t for t in re.findall(r"[a-z]{4,}", acc["name"].lower()) if t not in _NAME_STOP}
            stems = {t[:-1] if t.endswith("s") else t for t in tokens}
            if tokens and (words & tokens or {w[:-1] if w.endswith("s") else w for w in words} & stems):
                picked.append(Selection("account_ledger", acc["id"]))
                hits += 1
                if hits >= MAX_ACCOUNT_TOOLS:
                    break
        if not hits:        # "kiraya kitna hua?", "petrol par kitna kharcha": the word, not the account's name
            meant = {key for key, words_for in lexicon.EXPENSE_LEXICON if words_for.search(fold(question))}
            if len(meant) == 1:
                picked += [Selection("account_ledger", acc["id"]) for acc in accounts if acc["system_key"] in meant][:MAX_ACCOUNT_TOOLS]
    if not picked and _SNAPSHOT_HINT.search(question):
        picked = [Selection("cash_position"), Selection("profit_and_loss")]
    if _RECENT.search(question):
        picked = [Selection("recent_entries")]
    elif _SPENDING.search(question):
        named = [s for s in picked if s.tool == "account_ledger"]        # "how much did I spend on rent": that account
        if not re.search(r"\bprofit|\brevenue|\bincome\b|\bp\s*&\s*l\b|\bsales\b", question, re.I):
            picked = named or [Selection("spending"), *(s for s in picked if s.tool not in ("profit_and_loss", "account_ledger"))]
    seen: set[tuple[str, uuid.UUID | None]] = set()
    out = []
    for sel in picked:
        if sel.tool in TOOLS and (sel.tool, sel.account_id) not in seen:
            seen.add((sel.tool, sel.account_id))
            out.append(sel)
    return out


async def run(ctx: ToolContext, selections: list[Selection]) -> list[ToolResult]:
    results: list[ToolResult] = []
    for sel in selections:
        label, fn = TOOLS[sel.tool]
        params: dict[str, Any] = {"as_of": ctx.as_of.isoformat(), "entity_id": str(ctx.entity_id) if ctx.entity_id else None}
        if sel.tool in ("cash_flow", "ratios"):
            params["date_from"] = ctx.fy_start.isoformat()
        elif sel.tool in ("profit_and_loss", "spending", "account_ledger"):
            params["date_from"], params["date_to"] = (d.isoformat() for d in ctx.span)
        if sel.account_id is not None:
            params["account_id"] = str(sel.account_id)
        result = ToolResult(sel.tool, label, params)
        ctx.account_id = sel.account_id
        try:
            await fn(ctx, result)
        except AppError as exc:
            result.unavailable = exc.message
            result.figures, result.lines = [], []
        results.append(result)
    return results
