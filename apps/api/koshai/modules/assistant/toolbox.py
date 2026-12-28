"""Everything Mira can do, one entry per tool. To give her a new ability, add a ``Tool`` here and nothing else.

A tool names the permission it needs, the details to collect and the KoshAI route(s) that do the work.
``writes`` tools always read the details back and wait for a yes; the others only look things up.
Routes are called as the signed-in person (see ``caller.py``), so approvals and limits apply as usual.

Deliberately missing: passwords, API keys, roles, bank account numbers, security settings and anything that
deletes data. For those Mira opens the right screen (``open_page``), where a person does it with their own hands.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from koshai.core.deps import Principal
from koshai.core.errors import Invalid
from koshai.core.money import format_inr
from koshai.modules.assistant.caller import Caller
from koshai.modules.assistant.fields import Field, Option

Values = dict[str, Any]
SHOWN = 8


@dataclass(slots=True)
class Ctx:
    call: Caller
    p: Principal
    today: date
    text: str = ""


@dataclass(slots=True)
class Done:
    text: str
    rows: list[dict[str, str]] = field(default_factory=list)     # {"label", "value", "note"}
    href: str | None = None
    link: str = "Open"
    go: bool = False                                             # take the person to ``href`` now
    title: str | None = None


Run = Callable[[Ctx, Values], Awaitable[Done]]
Preview = Callable[[Ctx, Values], Awaitable[list[dict[str, str]]]]


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    title: str
    about: str                    # one line: what the model is told when it has to choose
    perm: str
    words: re.Pattern[str]
    run: Run
    fields: tuple[Field, ...] = ()
    writes: bool = True
    page: str = "/home"
    preview: Preview | None = None
    note: str = ""                # said with the read-back


# --- words that ask for something -----------------------------------------------------------------

_MAKE = (r"add|pass|post|create|make|raise|new|enter|record|set\s+up|prepare|draft|generate|start|issue|open\s+a|register|log|write|put|book|"
         r"bana(?:o|do|na|iye|ke)?|bana\s+do|jodo|jod\s+do|daal(?:o|do|na)?|likh(?:o|do)?|chahiye")
_SEE = (r"show|list|see|view|which|what(?:'?s|\s+is|\s+are)?|any|are\s+there|how\s+many|how\s+much|give\s+me|tell\s+me|check|do\s+i\s+have|"
        r"do\s+we\s+have|who|status|dikha(?:o|iye|na)?|bata(?:o|iye|na)?|kitn[aei]|kaun(?:s[aei])?|kya|my|all|pending|open|due")


def _w(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def make(noun: str, also: str = "") -> re.Pattern[str]:
    return _w(rf"\b(?:{_MAKE})\b.{{0,30}}?\b(?:{noun})\b|\b(?:{noun})\b.{{0,60}}\b(?:bana\w*|bana\s+do|jod(?:o|\s+do)|daal(?:o|\s+do))\b" + (f"|{also}" if also else ""))


def see(noun: str, also: str = "") -> re.Pattern[str]:
    return _w(rf"\b(?:{_SEE})\b.{{0,40}}?\b(?:{noun})\b|\b(?:{noun})\b.{{0,30}}\b(?:dikha\w*|bata\w*|kitn[aei]|status|list)\b" + (f"|{also}" if also else ""))


def inr(minor: Any) -> str:
    return format_inr(int(minor or 0), paise=int(minor or 0) % 100 != 0)


def whole(minor: Any) -> str:
    """An estimate, so without paise."""
    return format_inr(round(int(minor or 0) / 100) * 100, paise=False)


def day(value: Any) -> str:
    return f"{date.fromisoformat(str(value)[:10]):%d %b %Y}"


def row(label: Any, value: Any = "", note: Any = "") -> dict[str, str]:
    return {"label": str(label or "")[:140], "value": str(value or "")[:80], "note": str(note or "")[:140]}


def many(n: int, one: str, more: str | None = None) -> str:
    return f"{n} {one if n == 1 else more or one + 's'}"


def drop_none(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if v is not None}


# --- where choices come from -----------------------------------------------------------------------

Source = Callable[[Ctx, Values], Awaitable[list[Option]]]


def _named(path: str, *, value: str = "id", label: Callable[[dict[str, Any]], str] = lambda r: str(r["name"]),
           keep: Callable[[dict[str, Any]], bool] = lambda r: True, hint: Callable[[dict[str, Any]], str | None] = lambda r: None,
           number: Callable[[dict[str, Any]], Any] = lambda r: None, **params: Any) -> Source:
    async def load(ctx: Ctx, _v: Values) -> list[Option]:
        return [{"value": str(r[value]), "label": label(r), "hint": hint(r), "number": number(r)}
                for r in await ctx.call.items(path, **params) if keep(r)]
    return load


def _accounts(*types: str, cash: bool = False) -> Source:
    async def load(ctx: Ctx, _v: Values) -> list[Option]:
        rows = await ctx.call.items("/ledger/accounts")
        return [{"value": r["code"], "label": r["name"], "hint": r["code"], "number": r["code"]} for r in rows
                if r["is_postable"] and r["is_active"] and (r["is_cash"] if cash else (not types or r["type"] in types))]
    return load


async def _unpaid_invoices(ctx: Ctx, _v: Values) -> list[Option]:
    names = {c["id"]: c["name"] for c in await ctx.call.items("/commerce/customers", limit=200)}
    return [{"value": r["id"], "label": f"{r['number']} · {names.get(r['customer_id'], '')}", "hint": inr(r["total_minor"] - r["settled_minor"]),
             "number": r["seq_no"]} for r in await ctx.call.items("/commerce/invoices", unpaid=True, limit=200) if r["doc_type"] == "invoice"]


async def _filings(ctx: Ctx, _v: Values) -> list[Option]:
    found = (await ctx.call.get("/copilot/calendar"))["items"]
    return [{"value": f"{r['key']}|{r['due_date']}", "label": f"{r['form'] or r['title']}, {r['period']}", "hint": f"due {day(r['due_date'])}"}
            for r in found if r["status"] != "completed" and date.fromisoformat(r["due_date"]) <= ctx.today + timedelta(days=45)]


async def _periods(ctx: Ctx, _v: Values) -> list[Option]:
    return [{"value": p["id"], "label": f"{date.fromisoformat(p['start_date']):%B %Y}", "hint": p["status"].replace("_", " ")}
            for y in await ctx.call.items("/ledger/periods") for p in y["periods"]
            if p["status"] == "open" and date.fromisoformat(p["start_date"]) <= ctx.today]


async def _spending(ctx: Ctx, v: Values) -> list[Option]:
    """Where a purchase can go: expenses first, then things we own. Bank, tax and receivable accounts are not purchases."""
    owned = [o for o in await _accounts("asset")(ctx, v) if not re.search(r"\b(?:gst|tds|tax|bank|cash|receivables?|suspense|advances?|clearing|deposits?)\b", o["label"], re.IGNORECASE)]
    return [*await _accounts("expense")(ctx, v), *owned]


SOURCES: dict[str, Source] = {
    "customers": _named("/commerce/customers", limit=200),
    "vendors": _named("/commerce/vendors", limit=200),
    "employees": _named("/payroll/employees", label=lambda r: r["full_name"], hint=lambda r: r["employee_code"],
                        keep=lambda r: r["status"] == "active", limit=200),
    "bank": _accounts(cash=True),
    "accounts": _accounts(),
    "spending": _spending,
    "budgetable": _accounts("expense", "income"),
    "unpaid_invoices": _unpaid_invoices,
    "draft_invoices": _named("/commerce/invoices", label=lambda r: f"Draft of {day(r['invoice_date'])} · {inr(r['total_minor'])}", status="draft", limit=100),
    "unpaid_bills": _named("/commerce/bills", label=lambda r: f"{r['invoice_number']} · {r['vendor_name']}", hint=lambda r: inr(r["cash_payable_minor"]),
                           unpaid=True, limit=200),
    "approvals": _named("/approvals", label=lambda r: str(r["title"]), hint=lambda r: inr(r["amount_minor"]) if r.get("amount_minor") else None),
    "entries": _named("/ledger/journals", label=lambda r: f"#{r['seq']} · {r['narration']}", hint=lambda r: f"{day(r['entry_date'])} · {inr(r['total_minor'])}",
                      keep=lambda r: not r["is_reversed"] and not r["reverses_entry_id"], number=lambda r: r["seq"], limit=200),
    "draft_contracts": _named("/contracts", label=lambda r: f"{r['title']} · {r['counterparty_name']}", hint=lambda r: str(r["status"]).replace("_", " "),
                              keep=lambda r: r["status"] in ("draft", "ready", "finalized", "approved"), limit=100),
    "payroll_runs": _named("/payroll/runs", label=lambda r: f"{date.fromisoformat(r['period_start']):%B %Y}", hint=lambda r: str(r["status"]).replace("_", " "),
                           keep=lambda r: r["status"] not in ("paid", "cancelled"), limit=24),
    "subscriptions": _named("/cards/subscriptions", label=lambda r: str(r["display_name"]).title(), hint=lambda r: f"{inr(r['expected_amount_minor'])} {r['cadence']}",
                            status="active", limit=100),
    "filings": _filings,
    "periods": _periods,
    "connectors": _named("/connectors", label=lambda r: r["display_name"], hint=lambda r: str(r["provider"]).replace("_", " "), limit=100),
    "workflows": _named("/platform/workflows", hint=lambda r: str(r["status"]), limit=100),
    "members": _named("/org/members", value="user_id", keep=lambda r: not r["is_me"] and r["status"] == "active", limit=200),
    "roles": _named("/org/roles", value="key", keep=lambda r: r["assignable"] and r["key"] != "owner"),
}

TODAY = "today"
GST = Field("gst", "GST rate", "percent", ask="What GST rate? Say a percentage, or no GST.", ask_hi="GST kitne percent hai? Ya boliye GST nahi hai.",
            words=("gst", "tax"), options=(("1800", "18%"), ("500", "5%"), ("4000", "40%"), ("0", "No GST")))
STATE_OF_WORK = Field("state", "State of work", "choice", ask="Which state do they work in?", words=("work state", "works in", "state"), options=tuple(
    (c, n) for c, n in (("KA", "Karnataka"), ("MH", "Maharashtra"), ("DL", "Delhi"), ("TN", "Tamil Nadu"), ("TS", "Telangana"), ("GJ", "Gujarat"),
                        ("WB", "West Bengal"), ("UP", "Uttar Pradesh"), ("HR", "Haryana"), ("KL", "Kerala"), ("RJ", "Rajasthan"), ("PB", "Punjab"),
                        ("MP", "Madhya Pradesh"), ("AP", "Andhra Pradesh"), ("BR", "Bihar"), ("OD", "Odisha"), ("AS", "Assam"), ("JH", "Jharkhand"),
                        ("CG", "Chhattisgarh"), ("UK", "Uttarakhand"), ("HP", "Himachal Pradesh"), ("GA", "Goa"))))
PARTY_STATE = Field("state", "State", "choice", required=False, words=("state",), options=STATE_OF_WORK.options)


async def _party(ctx: Ctx, kind: str, value: Any) -> str:
    """The id of a customer or vendor, adding it first when the person named someone new."""
    if isinstance(value, dict):
        return str((await ctx.call.post(f"/commerce/{kind}", {"name": value["new"]}))["id"])
    return str(value)


def _state_of(result: dict[str, Any]) -> str:
    status = str(result.get("status") or "")
    return "It is waiting for approval." if "pending" in status or status == "submitted" else "It is in your books." if status in ("posted", "paid", "disbursed") else ""


# --- money in -------------------------------------------------------------------------------------


async def _invoice(ctx: Ctx, v: Values) -> Done:
    made = await ctx.call.post("/commerce/invoices", drop_none({
        "customer_id": await _party(ctx, "customers", v["customer"]), "invoice_date": v["date"], "due_date": v.get("due"),
        "lines": [{"description": v["work"], "rate_minor": v["amount"], "gst_rate_bps": v["gst"]}]}))
    sent = await ctx.call.post(f"/commerce/invoices/{made['id']}/submit")
    now = await ctx.call.get(f"/commerce/invoices/{made['id']}")
    return Done(f"Done. Invoice {now.get('number') or ''} for {inr(now['total_minor'])} is ready. {_state_of(now if now.get('status') else sent)}".replace("  ", " ").strip(),
                href="/receivables", link="Open Receivables")


async def _with_gst(_ctx: Ctx, v: Values) -> list[dict[str, str]]:
    tax = round(v["amount"] * v["gst"] / 10_000)
    return [row("Total with GST", inr(v["amount"] + tax), f"{inr(tax)} GST")] if tax else []


async def _receipt(ctx: Ctx, v: Values) -> Done:
    inv = await ctx.call.get(f"/commerce/invoices/{v['invoice']}")
    amount = v.get("amount") or inv["outstanding_minor"]
    paid = await ctx.call.post("/commerce/payments", drop_none({
        "direction": "inbound", "party_id": inv["customer_id"], "payment_date": v["date"], "amount_minor": amount, "account": v.get("bank"),
        "allocations": [{"invoice_id": inv["id"], "amount_minor": min(amount, inv["outstanding_minor"])}]}))
    left = inv["outstanding_minor"] - amount
    return Done(f"Done. {inr(amount)} received against {inv['number']}. {'It is fully paid.' if left <= 0 else inr(left) + ' is still due.'} {_state_of(paid)}".strip(),
                href="/receivables", link="Open Receivables")


async def _outstanding(ctx: Ctx, v: Values) -> list[dict[str, str]]:
    if v.get("amount"):
        return []
    inv = await ctx.call.get(f"/commerce/invoices/{v['invoice']}")
    return [row("Amount", inr(inv["outstanding_minor"]), "all of it")]


async def _add_party(ctx: Ctx, v: Values, kind: str) -> Done:
    name = v["name"]
    if any(r["name"].lower() == name.lower() for r in await ctx.call.items(f"/commerce/{kind}", q=name[:60], limit=20)):
        raise Invalid(f"{name} is already on your list.")
    made = await ctx.call.post(f"/commerce/{kind}", drop_none({"name": name, "email": v.get("email"), "phone": v.get("phone"), "gstin": v.get("gstin"), "state_code": v.get("state"),
                                                              "payment_terms_days": v.get("terms") if v.get("terms") is not None else 30}))
    page = "/receivables" if kind == "customers" else "/payables"
    return Done(f"Done. {made['name']} is added.", href=f"{page}?tab={kind}", link=f"Open {kind.capitalize()}")


async def _add_customer(ctx: Ctx, v: Values) -> Done:
    return await _add_party(ctx, v, "customers")


async def _add_vendor(ctx: Ctx, v: Values) -> Done:
    return await _add_party(ctx, v, "vendors")


async def _see_invoices(ctx: Ctx, v: Values) -> Done:
    names = {c["id"]: c["name"] for c in await ctx.call.items("/commerce/customers", limit=200)}
    late = bool(re.search(r"\b(?:overdue|late)\b", ctx.text, re.IGNORECASE))
    found = [r for r in await ctx.call.items("/commerce/invoices", unpaid=True, limit=200) if not late or (r["due_date"] and r["due_date"] < ctx.today.isoformat())]
    found.sort(key=lambda r: r["due_date"] or "9999")
    word = "overdue" if late else "unpaid"
    if not found:
        return Done(f"You have no {word} invoices.", href="/receivables")
    total = sum(r["total_minor"] - r["settled_minor"] for r in found)
    return Done(f"You have {many(len(found), word + ' invoice')}, {inr(total)} in all.", [
        row(f"{r['number']} · {names.get(r['customer_id'], '')}", inr(r["total_minor"] - r["settled_minor"]),
            (("was due " if r["due_date"] < ctx.today.isoformat() else "due ") + day(r["due_date"])) if r["due_date"] else "") for r in found[:SHOWN]],
        "/receivables", "Open Receivables")


async def _chase(ctx: Ctx, _v: Values) -> Done:
    await ctx.call.post("/commerce/ar-reminders/draft", {})
    found = await ctx.call.items("/commerce/ar-reminders", status="draft", limit=100)
    if not found:
        return Done("Nobody is late enough to remind right now.", href="/receivables")
    return Done(f"{many(len(found), 'payment reminder')} ready for you to check. Nothing has been sent.",
                [row(r["customer_name"], inr(r["outstanding_minor"]), f"{r['invoice_number']}, {r['days_overdue']} days late") for r in found[:SHOWN]], "/receivables", "Open Receivables")


# --- money out ------------------------------------------------------------------------------------


async def _bill(ctx: Ctx, v: Values) -> Done:
    made = await ctx.call.post("/commerce/bills", drop_none({
        "vendor_id": await _party(ctx, "vendors", v["vendor"]), "invoice_number": v["number"], "bill_date": v["date"], "due_date": v.get("due"),
        "lines": [drop_none({"description": v["work"], "rate_minor": v["amount"], "gst_rate_bps": v["gst"], "account": v.get("account")})]}))
    await ctx.call.post(f"/commerce/bills/{made['id']}/submit")
    now = await ctx.call.get(f"/commerce/bills/{made['id']}")
    tds = f" TDS of {inr(now['tds_minor'])} will be held back when you pay." if now.get("tds_minor") else ""
    return Done(f"Done. Bill {now['invoice_number']} for {inr(now['total_minor'])} is entered. {_state_of(now)}{tds}", href="/payables", link="Open Payables")


async def _pay_bill(ctx: Ctx, v: Values) -> Done:
    bill = await ctx.call.get(f"/commerce/bills/{v['bill']}")
    amount = v.get("amount") or bill["cash_payable_minor"]
    paid = await ctx.call.post("/commerce/payments", drop_none({
        "direction": "outbound", "party_id": bill["vendor_id"], "payment_date": v["date"], "amount_minor": amount, "account": v.get("bank"),
        "allocations": [{"bill_id": bill["id"], "amount_minor": amount}]}))
    return Done(f"Done. The payment of {inr(amount)} for bill {bill['invoice_number']} is recorded. {_state_of(paid)}".strip(), href="/payables?tab=payments", link="Open Payments")


async def _payable(ctx: Ctx, v: Values) -> list[dict[str, str]]:
    if v.get("amount"):
        return []
    bill = await ctx.call.get(f"/commerce/bills/{v['bill']}")
    return [row("Amount", inr(bill["cash_payable_minor"]), f"after {inr(bill['tds_remaining_minor'])} TDS" if bill.get("tds_remaining_minor") else "all of it")]


async def _order(ctx: Ctx, v: Values) -> Done:
    made = await ctx.call.post("/commerce/purchase-orders", drop_none({
        "vendor_id": await _party(ctx, "vendors", v["vendor"]), "po_date": v["date"], "expected_on": v.get("expected"),
        "lines": [{"description": v["work"], "rate_minor": v["amount"], "gst_rate_bps": v["gst"], "account": v["account"]}]}))
    await ctx.call.post(f"/commerce/purchase-orders/{made['id']}/submit")
    now = await ctx.call.get(f"/commerce/purchase-orders/{made['id']}")
    waiting = " It is waiting for approval." if "pending" in str(now.get("status")) else ""
    return Done(f"Done. Purchase order {now.get('po_number') or ''} for {inr(v['amount'] + round(v['amount'] * v['gst'] / 10_000))} is made.{waiting}", href="/payables", link="Open Payables")


async def _see_bills(ctx: Ctx, _v: Values) -> Done:
    found = sorted(await ctx.call.items("/commerce/bills", unpaid=True, limit=200), key=lambda r: r["due_date"] or "9999")
    if not found:
        return Done("You have no unpaid bills.", href="/payables")
    return Done(f"You have {many(len(found), 'unpaid bill')}, {inr(sum(r['cash_payable_minor'] for r in found))} to pay.", [
        row(f"{r['invoice_number']} · {r['vendor_name']}", inr(r["cash_payable_minor"]), f"due {day(r['due_date'])}" if r["due_date"] else "") for r in found[:SHOWN]], "/payables", "Open Payables")


async def _see_vendors(ctx: Ctx, _v: Values) -> Done:
    return await _see_parties(ctx, "vendors", "/payables?tab=vendors")


async def _see_customers(ctx: Ctx, _v: Values) -> Done:
    return await _see_parties(ctx, "customers", "/receivables?tab=customers")


async def _see_parties(ctx: Ctx, kind: str, href: str) -> Done:
    found = await ctx.call.items(f"/commerce/{kind}", limit=200)
    return Done(f"You have {many(len(found), kind[:-1])}.", [row(r["name"], "", " · ".join(x for x in (r.get("gstin"), r.get("state_code")) if x)) for r in found[:SHOWN]],
                href, f"Open {kind.capitalize()}")


async def _see_payments(ctx: Ctx, _v: Values) -> Done:
    names = {r["id"]: r["name"] for kind in ("vendors", "customers") for r in await ctx.call.items(f"/commerce/{kind}", limit=200)}
    found = await ctx.call.items("/commerce/payments", limit=SHOWN)
    return Done("Your latest payments:" if found else "No payments are recorded yet.", [
        row(names.get(r["party_id"], "Payment"), ("+" if r["direction"] == "inbound" else "−") + inr(r["amount_minor"]), day(r["payment_date"])) for r in found], "/payables?tab=payments", "Open Payments")


async def _add_card(ctx: Ctx, v: Values) -> Done:
    network = next((n for n in ("visa", "mastercard", "rupay", "amex", "diners") if re.search(rf"\b{n}\b", ctx.text, re.IGNORECASE)), "other")
    made = await ctx.call.post("/cards", drop_none({"nickname": v["name"], "last4": f"{v['last4']:04d}" if isinstance(v["last4"], int) else v["last4"], "issuer": v["bank"],
                                                    "network": v.get("network") or network, "credit_limit_minor": v.get("limit")}))
    return Done(f"Done. {made['nickname']}, ending {made['last4']}, is added. Only the last four digits are kept.", href="/cards", link="Open Cards")


async def _see_cards(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/cards", limit=50)
    if not found:
        return Done("You have no company cards yet.", href="/cards")
    return Done(f"You owe {inr(sum(r['balance_minor'] for r in found))} on {many(len(found), 'card')}.", [
        row(f"{r['nickname']} ·· {r['last4']}", inr(r["balance_minor"]), f"{inr(r['available_minor'])} still available" if r.get("available_minor") else r["issuer"]) for r in found[:SHOWN]], "/cards", "Open Cards")


async def _see_subscriptions(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/cards/subscriptions", status="active", limit=100)
    if not found:
        return Done("No repeating charges found on your cards.", href="/cards?tab=subscriptions")
    return Done(f"{many(len(found), 'subscription')} on your cards, {inr(sum(r['expected_amount_minor'] for r in found))} each time they renew.", [
        row(str(r["display_name"]).title(), inr(r["expected_amount_minor"]), f"{r['cadence']}, next {day(r['next_expected_on'])}" if r.get("next_expected_on") else r["cadence"]) for r in found[:SHOWN]], "/cards?tab=subscriptions", "Open Cards")


# --- people ---------------------------------------------------------------------------------------


async def _add_employee(ctx: Ctx, v: Values) -> Done:
    codes = [r["employee_code"] for r in await ctx.call.items("/payroll/employees", limit=200)]
    numbers = [int(m[0]) for c in codes if (m := re.search(r"\d+$", c))]
    made = await ctx.call.post("/payroll/employees", drop_none({
        "employee_code": f"E{max(numbers, default=0) + 1:03d}", "full_name": v["name"], "designation": v["role"], "employment_type": v["type"],
        "joining_date": v["joining"], "work_state": v["state"], "work_email": v.get("email")}))
    pay = ""
    if v.get("salary"):
        try:
            half = v["salary"] // 2
            parts = {c["code"]: c["name"] for c in await ctx.call.items("/payroll/components")}
            basic = next(c for c, n in parts.items() if "basic" in f"{c} {n}".lower())
            other = next((c for c, n in parts.items() if "special" in f"{c} {n}".lower()), None) or next(c for c, n in parts.items() if "hra" in f"{c} {n}".lower() or "house" in n.lower())
            await ctx.call.post(f"/payroll/employees/{made['id']}/salary", {"effective_from": v["joining"], "lines": [
                {"component_code": basic, "monthly_minor": v["salary"] - half}, {"component_code": other, "monthly_minor": half}]})
            pay = f" The salary is {inr(v['salary'])} a month, half of it basic. Change the split in Payroll if yours is different."
        except StopIteration:
            pay = " Add the salary in Payroll."
    return Done(f"Done. {made['full_name']} is added as {made['employee_code']}.{pay} Add the PAN and bank account in Payroll before the first pay run.", href="/payroll?tab=employees", link="Open Payroll")


async def _run_payroll(ctx: Ctx, v: Values) -> Done:
    month = date.fromisoformat(v["month"]).replace(day=1)
    last = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    made = await ctx.call.post("/payroll/runs", {"period": month.isoformat(), "pay_date": last.isoformat()})
    await ctx.call.post(f"/payroll/runs/{made['id']}/compute")
    now = await ctx.call.get(f"/payroll/runs/{made['id']}")
    return Done(f"{month:%B} payroll is worked out for {many(now['employee_count'], 'person', 'people')}. Nothing is paid yet. Check it, then say “submit the {month:%B} payroll”.", [
        row("Gross pay", inr(now["gross_minor"])), row("Deductions", inr(now["total_deductions_minor"])), row("Take-home", inr(now["net_minor"])),
        row("Employer PF, ESI and similar", inr(now["employer_contributions_minor"]))], "/payroll", "Open Payroll")


async def _submit_payroll(ctx: Ctx, v: Values) -> Done:
    await ctx.call.post(f"/payroll/runs/{v['run']}/submit")
    now = await ctx.call.get(f"/payroll/runs/{v['run']}")
    return Done(f"Done. The {date.fromisoformat(now['period_start']):%B} payroll is submitted. {_state_of({'status': 'pending' if 'pending' in now['status'] else 'posted'})} The bank file is made in Payroll.", href="/payroll", link="Open Payroll")


async def _see_payroll(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/payroll/runs", limit=6)
    return Done("Your latest payroll runs:" if found else "No payroll has been run yet. Say “run payroll for this month”.", [
        row(f"{date.fromisoformat(r['period_start']):%B %Y}", inr(r["net_minor"]), f"{str(r['status']).replace('_', ' ')}, {many(r['employee_count'], 'person', 'people')}") for r in found], "/payroll", "Open Payroll")


async def _see_employees(ctx: Ctx, _v: Values) -> Done:
    found = [r for r in await ctx.call.items("/payroll/employees", limit=200) if r["status"] == "active"]
    return Done(f"You have {many(len(found), 'person', 'people')} on payroll.", [
        row(r["full_name"], inr(r["monthly_gross_minor"]) if r.get("monthly_gross_minor") else "", r.get("designation")) for r in found[:SHOWN]], "/payroll?tab=employees", "Open Payroll")


async def _advance(ctx: Ctx, v: Values) -> Done:
    each = v.get("each") or -(-v["amount"] // (v.get("months") or 3))
    made = await ctx.call.post("/people/advances", {"employee_id": v["employee"], "amount_minor": v["amount"], "instalment_minor": min(each, v["amount"]),
                                                    "disbursed_on": v["date"], "reason": v["reason"]})
    await ctx.call.post(f"/people/advances/{made['id']}/submit")
    now = await ctx.call.get(f"/people/advances/{made['id']}")
    return Done(f"Done. The advance of {inr(v['amount'])} is recorded. {_state_of(now)} Payroll will take back {inr(min(each, v['amount']))} a month.", href="/people?tab=advances", link="Open Advances")


async def _instalment(_ctx: Ctx, v: Values) -> list[dict[str, str]]:
    if v.get("each"):
        return []
    each = -(-v["amount"] // (v.get("months") or 3))
    return [row("Taken back each month", inr(min(each, v["amount"])), "" if v.get("months") else "over 3 months, unless you say otherwise")]


async def _claim(ctx: Ctx, v: Values) -> Done:
    made = await ctx.call.post("/people/claims", {"title": v["work"], "claim_date": ctx.today.isoformat(),
                                                  "lines": [{"description": v["work"], "expense_date": v["date"], "amount_minor": v["amount"]}]})
    return Done(f"Done. Your claim for {inr(made['total_minor'])} is saved as a draft. Attach the receipt in Claims, then submit it.", href="/people", link="Open Claims")


async def _see_claims(ctx: Ctx, _v: Values) -> Done:
    found = [r for r in await ctx.call.items("/people/claims", limit=100) if r["status"] not in ("paid", "cancelled", "rejected")]
    return Done(f"{many(len(found), 'open claim')}, {inr(sum(r['total_minor'] for r in found))} in all." if found else "There are no open claims.", [
        row(r["title"], inr(r["total_minor"]), f"{r.get('claimant_name') or ''}, {'to be paid' if r['status'] == 'posted' else str(r['status']).replace('_', ' ')}") for r in found[:SHOWN]], "/people", "Open Claims")


async def _see_advances(ctx: Ctx, _v: Values) -> Done:
    found = [r for r in await ctx.call.items("/people/advances", limit=100) if r.get("remaining_minor")]
    return Done(f"{inr(sum(r['remaining_minor'] for r in found))} of salary advances is still to come back." if found else "No salary advances are open.", [
        row(r["employee_name"], inr(r["remaining_minor"]), f"{inr(r['instalment_minor'])} a month") for r in found[:SHOWN]], "/people?tab=advances", "Open Advances")


async def _offer(ctx: Ctx, v: Values) -> Done:
    org = next((e for e in await ctx.call.items("/org/entities") if e["is_default"]), None)
    made = await ctx.call.post("/contracts", {
        "template_key": "offer_letter", "counterparty_name": v["name"], "counterparty_email": v["email"],
        "variables": drop_none({"employer_name": (org or {}).get("legal_name") or ctx.p.org_name, "candidate_name": v["name"], "designation": v["role"],
                                "work_location": v["place"], "joining_date": v["joining"], "ctc_annual_minor": v["ctc"], "notice_period_days": v["notice"],
                                "offer_valid_until": v.get("valid") or min(date.fromisoformat(v["joining"]), ctx.today + timedelta(days=14)).isoformat()})})
    return Done(f"Done. The offer letter for {v['name']} is drafted. Read it, then make the final PDF and send it from Contracts. The wording still needs a lawyer's check.",
                href=f"/contracts?open={made['id']}", link="Open the letter")


async def _see_contracts(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/contracts", limit=SHOWN)
    return Done(("You have 1 contract." if len(found) == 1 else "Your latest contracts:") if found else "You have no contracts yet. Say “draft an offer letter”.", [
        row(f"{r['title']}", str(r["status"]).replace("_", " "), r["counterparty_name"]) for r in found], "/contracts", "Open Contracts")


# --- books ----------------------------------------------------------------------------------------


async def _journal(ctx: Ctx, v: Values) -> Done:
    if v["debit"] == v["credit"]:
        raise Invalid("The two accounts must be different.")
    made = await ctx.call.post("/ledger/journals", {"entry_date": v["date"], "narration": v["work"], "lines": [
        {"account": v["debit"], "debit_minor": v["amount"]}, {"account": v["credit"], "credit_minor": v["amount"]}]})
    return Done(f"Done. {_state_of({'status': 'pending' if 'pending' in str(made.get('status')) else 'posted'})}", href="/ledger", link="Open Journal")


async def _reverse(ctx: Ctx, v: Values) -> Done:
    made = await ctx.call.post(f"/ledger/journals/{v['entry']}/reverse", {"on": ctx.today.isoformat(), "reason": v["reason"]})
    waiting = "pending" in str(made.get("status"))
    return Done("Done. The reversal is waiting for approval." if waiting else "Done. The opposite entry is posted, so the two cancel out. Both stay on record.", href="/ledger", link="Open Journal")


async def _budget(ctx: Ctx, v: Values) -> Done:
    first = date.fromisoformat(v["month"]).replace(day=1)
    end = date(first.year + (1 if first.month > 3 else 0), 3, 1)
    months = [first]
    if v.get("whole_year"):
        while months[-1] < end:
            months.append((months[-1] + timedelta(days=32)).replace(day=1))
    await ctx.call.put("/budgets", {"cells": [{"account": v["account"], "month": m.isoformat(), "amount_minor": v["amount"]} for m in months]})
    span = f"{first:%B %Y}" if len(months) == 1 else f"every month from {first:%B %Y} to {months[-1]:%B %Y}"
    return Done(f"Done. The budget is {inr(v['amount'])} for {span}.", href="/reports/budget-vs-actual", link="Open Budget")


async def _see_budget(ctx: Ctx, _v: Values) -> Done:
    got = await ctx.call.get("/reports/budget-vs-actual")
    found = [r for r in got["rows"] if r["type"] == "expense" and (r["month"]["budget_minor"] or 0) > 0]
    found.sort(key=lambda r: -(r["month"]["variance_minor"] or 0))
    if not found:
        return Done("No budget is set for this month. Say “set a budget of 50,000 for rent”.", href="/reports/budget-vs-actual")
    over = [r for r in found if (r["month"]["variance_minor"] or 0) > 0]
    return Done(f"{many(len(over), 'account')} over budget this month." if over else "You are within budget everywhere this month.", [
        row(r["name"], inr(r["month"]["actual_minor"]), f"budget {inr(r['month']['budget_minor'])}") for r in found[:SHOWN]], "/reports/budget-vs-actual", "Open Budget")


async def _see_cash_plan(ctx: Ctx, _v: Values) -> Done:
    got = await ctx.call.get("/reports/cash-plan")
    if got["short_on"]:
        text = f"No. Money runs short on {day(got['short_on'])}, by {inr(got['gap_minor'])} at the lowest."
        text += " The steps marked first close the gap." if got["gap_can_close"] else ""
    elif not got["events"] and not got["actions"]:
        text = f"You have {inr(got['cash_minor'])} and nothing on file to pay or collect until {day(got['until'])}."
    else:
        text = f"Yes. Until {day(got['until'])} your balance stays above {inr(got['lowest_minor'])}, going by the bills and invoices on file."
    if got["late_minor"]:
        text += f" {inr(got['late_minor'])} is late from customers and is not counted."
    return Done(text, [row(a["title"], "", a["why"]) for a in got["actions"]], "/cash-plan", "Open Cash plan")


async def _see_obligations(ctx: Ctx, _v: Values) -> Done:
    """Everything with a date on it for the next 30 days: money to pay first, then the forms to file."""
    until = ctx.today + timedelta(days=30)
    plan = await ctx.call.get("/reports/cash-plan", days=30)
    pay = [e for e in plan["events"] if e["amount_minor"] < 0]
    filings = (await ctx.call.get("/copilot/calendar"))["items"] if ctx.p.can("copilot.ask") else []
    file = [r for r in filings if r["status"] == "upcoming" and date.fromisoformat(r["due_date"]) <= until]
    late = sum(r["status"] == "overdue" for r in filings)
    text = f"In the next 30 days you have {inr(-sum(e['amount_minor'] for e in pay))} to pay" if pay else "In the next 30 days there is nothing on file to pay"
    text += f" and {many(len(file), 'tax date')} to keep." if file else "."
    if pay:
        text += f" First: {pay[0]['what']}, {inr(-pay[0]['amount_minor'])} by {day(pay[0]['on'])}."
        short = plan["short_on"]
        text += f" Money runs short on {day(short)}, so open Cash plan." if short else " You have enough money for it."
    text += f" {many(late, 'earlier filing')} not marked as filed." if late else ""
    text += " Confirm the tax dates with your CA." if file or late else ""
    return Done(text, [*(row(e["what"], inr(-e["amount_minor"]), day(e["on"]) if e["sure"] else f"{day(e['on'])}, expected") for e in pay[:5]),
                       *(row(r["title"], day(r["due_date"]), r["period"]) for r in file[:5])],
                "/cash-plan" if pay else "/compliance", "Open Cash plan" if pay else "Open Compliance")


async def _see_forecast(ctx: Ctx, _v: Values) -> Done:
    got = await ctx.call.get("/reports/forecast")
    out = got["cash_out_month"]
    return Done(f"At this pace, cash runs out in {date.fromisoformat(out):%B %Y}." if out else f"At this pace, you would have {whole(got['closing_cash_minor'])} in {got['horizon_months']} months. This is an estimate from recent months.", [
        row(f"{date.fromisoformat(m['month']):%B %Y}", whole(m["closing_cash_minor"]), f"{whole(m['net_cash_flow_minor'])} that month") for m in got["months"][:6]], "/reports/forecast", "Open Forecast")


async def _add_dept(ctx: Ctx, v: Values) -> Done:
    code = re.sub(r"[^A-Z0-9]", "", v["name"].upper())[:10] or "UNIT"
    taken = {r["code"] for r in await ctx.call.items("/org/nodes", limit=500)}
    code = next(c for c in (code, *(f"{code}{i}" for i in range(2, 100))) if c not in taken)
    made = await ctx.call.post("/org/nodes", {"kind": v["kind"], "code": code, "name": v["name"]})
    return Done(f"Done. {made['name']} is added.", href="/org?tab=structure", link="Open Structure")


async def _add_project(ctx: Ctx, v: Values) -> Done:
    code = re.sub(r"[^A-Z0-9]", "", v["name"].upper())[:12] or "PROJECT"
    await ctx.call.post("/ledger/dimensions", {"kind": "project", "code": code, "name": v["name"]})
    return Done(f"Done. The project {v['name']} is added.", href="/ledger/accounts?tab=dimensions", link="Open Projects")


async def _rate(ctx: Ctx, v: Values) -> Done:
    await ctx.call.put("/fx/rates", {"rates": [{"currency": v["currency"], "rate_date": v["date"], "rate": f"{v['rate'] / 100:.2f}"}]})
    return Done(f"Done. 1 {v['currency']} is ₹{v['rate'] / 100:.2f} on {day(v['date'])}.", href="/ledger/close?tab=fx", link="Open Exchange rates")


async def _close_month(ctx: Ctx, v: Values) -> Done:
    check = await ctx.call.get(f"/close/periods/{v['period']}/checklist")
    blocking = [c for c in check.get("items", check.get("checks", [])) if c.get("status") in ("fail", "failed", "blocked", "error")]
    if blocking:
        return Done(f"The month is not ready to close: {many(len(blocking), 'item')} to fix first.",
                    [row(c.get("title") or c.get("label") or c.get("key"), "", c.get("detail") or c.get("message")) for c in blocking[:SHOWN]], "/ledger/close", "Open Periods & close")
    await ctx.call.post(f"/close/periods/{v['period']}/close", {"status": "soft_closed", "acknowledge_warnings": True, "note": "Closed with Mira"})
    return Done("Done. The month is closed. You can still reopen it from Periods & close.", href="/ledger/close", link="Open Periods & close")


# --- control --------------------------------------------------------------------------------------


async def _see_approvals(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/approvals")
    return Done(f"{many(len(found), 'request')} waiting for you." if found else "Nothing is waiting for your approval.", [
        row(r["title"], inr(r["amount_minor"]) if r.get("amount_minor") else "", f"from {r['submitted_by_name']}" if r.get("submitted_by_name") else "") for r in found[:SHOWN]], "/approvals", "Open Approvals")


async def _decide(ctx: Ctx, v: Values, decision: str) -> Done:
    now = await ctx.call.get(f"/approvals/{v['request']}")
    now = now.get("request", now)
    await ctx.call.post(f"/approvals/{v['request']}/decide", drop_none({"decision": decision, "version": now["version"], "comment": v.get("reason")}))
    return Done(f"Done. “{now['title']}” is {'approved' if decision == 'approve' else 'rejected'}.", href="/approvals", link="Open Approvals")


async def _approve(ctx: Ctx, v: Values) -> Done:
    return await _decide(ctx, v, "approve")


async def _reject(ctx: Ctx, v: Values) -> Done:
    return await _decide(ctx, v, "reject")


async def _invite(ctx: Ctx, v: Values) -> Done:
    await ctx.call.post("/org/invitations", {"email": v["email"], "role_key": v["role"]})
    return Done(f"Done. {v['email']} is invited.", href="/org?tab=people", link="Open People")


async def _see_team(ctx: Ctx, _v: Values) -> Done:
    found = [r for r in await ctx.call.items("/org/members", limit=100) if r["status"] == "active"]
    return Done(f"{many(len(found), 'person', 'people')} can sign in to this workspace.", [row(r["name"], r["role_name"]) for r in found[:SHOWN]], "/org?tab=people", "Open People")


async def _scan(ctx: Ctx, _v: Values) -> Done:
    await ctx.call.post("/audit/runs", {})
    done = await _see_findings(ctx, {})
    return Done(f"The check is finished. {done.text}", done.rows, done.href, done.link)


async def _see_findings(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/audit/findings", status="open", limit=50)
    return Done(f"{many(len(found), 'thing')} to look at." if found else "The audit found nothing to look at.", [
        row(r["title"], str(r["severity"]).capitalize(), inr(r["amount_minor"]) if r.get("amount_minor") else "") for r in found[:SHOWN]], "/audit", "Open Audit")


async def _verify(ctx: Ctx, _v: Values) -> Done:
    got = await ctx.call.get("/audit/verify-chains")
    if got["ok"]:
        return Done(f"Your books are intact. I checked all {got['ledger']['checked']} entries and {got['audit_log']['checked']} activity records, and nothing has been altered.", href="/ledger", link="Open Journal")
    return Done("The check failed: something in the books does not match its seal. Open Audit now and tell your auditor.", href="/audit", link="Open Audit")


async def _see_dues(ctx: Ctx, _v: Values) -> Done:
    found = (await ctx.call.get("/copilot/calendar"))["items"]
    late = [r for r in found if r["status"] == "overdue"]
    if re.search(r"\b(?:overdue|late|missed)\b", ctx.text, re.IGNORECASE):
        nxt = late
        lead = f"{many(len(late), 'filing')} past the due date and not marked as filed." if late else "No filings are overdue."
    else:
        nxt = [r for r in found if r["status"] == "upcoming"]
        lead = f"Next: {nxt[0]['form'] or nxt[0]['title']} on {day(nxt[0]['due_date'])}." if nxt else "Nothing is due soon."
        lead += f" {many(len(late), 'earlier filing')} not marked as filed." if late else ""
    return Done(lead + " Confirm the dates with your CA.", [row(r["title"], day(r["due_date"]), r["period"]) for r in nxt[:6]], "/compliance", "Open Compliance")


async def _filed(ctx: Ctx, v: Values) -> Done:
    occurrence, due = v["filing"].rsplit("|", 1)
    await ctx.call.post("/copilot/calendar/completions", drop_none({"occurrence_key": occurrence, "due_date": due, "completed_on": v["date"],
                                                                    "evidence_note": v.get("note") or "Marked as filed with Mira", "reference": v.get("reference")}))
    return Done("Done. It is marked as filed.", href="/compliance", link="Open Compliance")


async def _hire(ctx: Ctx, v: Values) -> Done:
    got = await ctx.call.post("/copilot/simulate", {"kind": "hire", "hire": {"count": v["count"], "monthly_gross_minor": v["salary"]}})
    each, total = got["cost"]["per_employee"], got["cost"]["total"]
    return Done(f"Hiring {many(v['count'], 'person', 'people')} at {inr(v['salary'])} a month would cost {inr(total['monthly_cost_to_company_minor'])} a month in all.", [
        row("Pay", inr(total["monthly_gross_minor"]), "each month"), row("Employer PF, gratuity and similar", inr(total["monthly_employer_statutory_minor"]), "each month"),
        row("Whole year", inr(total["annual_cost_to_company_minor"])), row("Take-home per person", inr(each["monthly_net_pay_minor"]), "each month")], "/compliance?tab=simulate", "Open What if")


async def _brief(ctx: Ctx, _v: Values) -> Done:
    await ctx.call.post("/copilot/briefs", {})
    return Done("Done. The brief for your CA is ready to download.", href="/copilot", link="Open CA Copilot")


async def _workflow(ctx: Ctx, v: Values) -> Done:
    draft = await ctx.call.post("/platform/drafts", {"text": v["rule"]})
    if draft.get("refused") or draft.get("problems") or not draft.get("definition"):
        raise Invalid(draft.get("message") or "I could not turn that into a rule. Try “when a bill above 50,000 comes in, notify me”.")
    made = await ctx.call.post("/platform/workflows", {"name": draft["name"][:120], "definition": draft["definition"], "source": "drafter", "source_text": v["rule"]})
    return Done(f"Done. I saved the rule “{made['name']}”. It is off until you switch it on in Workflows.", href="/workflows", link="Open Workflows")


async def _rule_text(ctx: Ctx, v: Values) -> list[dict[str, str]]:
    draft = await ctx.call.post("/platform/drafts", {"text": v["rule"]})
    if draft.get("refused") or draft.get("problems") or not draft.get("definition"):
        raise Invalid(draft.get("message") or "I could not turn that into a rule.")
    told = draft["description"]
    return [row("When", re.sub(r"^When\s+", "", told["trigger"])), *(row("Then", s["text"]) for s in told["steps"])]


async def _see_workflows(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/platform/workflows", limit=50)
    return Done(f"You have {many(len(found), 'workflow')}." if found else "You have no workflows yet. Say “when a bill above 50,000 comes in, notify me”.", [
        row(r["name"], "On" if r["status"] == "enabled" else "Off") for r in found[:SHOWN]], "/workflows", "Open Workflows")


async def _see_accounts(ctx: Ctx, _v: Values) -> Done:
    boxes = await ctx.call.items("/mail/mailboxes") if ctx.p.can("mail.read") else []
    links = await ctx.call.items("/connectors", limit=50)
    total = len(boxes) + len(links)
    return Done(f"{many(total, 'account')} connected." if total else "Nothing is connected yet.", [
        *(row(b.get("email") or b.get("email_masked") or b.get("label"), "Mail", str(b.get("status") or "").replace("_", " ")) for b in boxes),
        *(row(r["display_name"], str(r["provider"]).replace("_", " ").title(), str(r.get("status") or "").replace("_", " ")) for r in links)][:SHOWN], "/integrations", "Open Integrations")


async def _see_found(ctx: Ctx, _v: Values) -> Done:
    found = await ctx.call.items("/connectors/transactions", state="to_review", limit=50)
    return Done(f"{many(len(found), 'transaction')} from your connected accounts to review." if found else "No connected transactions are waiting.", [
        row(r.get("title") or r.get("description") or str(r.get("kind", "")).title(), inr(r.get("amount_minor")), day(r["occurred_at"]) if r.get("occurred_at") else "") for r in found[:SHOWN]],
        "/integrations?tab=transactions", "Open Transactions")


async def _sync(ctx: Ctx, v: Values) -> Done:
    await ctx.call.post(f"/connectors/{v['account']}/sync")
    return Done("Checking it now. New transactions will show in Integrations.", href="/integrations?tab=transactions", link="Open Transactions")


async def _see_drafts(ctx: Ctx, _v: Values) -> Done:
    found = [r for r in await ctx.call.items("/capture/drafts", limit=100) if r["status"] in ("draft", "needs_clarification", "needs_attention")]
    return Done(f"{many(len(found), 'draft')} waiting in Capture." if found else "Capture is clear. Nothing is waiting.", [
        row((r.get("fields") or {}).get("counterparty") or r.get("transcript") or "Draft", inr((r.get("fields") or {}).get("amount_minor")) if (r.get("fields") or {}).get("amount_minor") else "",
            str(r["status"]).replace("_", " ")) for r in found[:SHOWN]], "/capture", "Open Capture")


async def _see_security(ctx: Ctx, _v: Values) -> Done:
    got = await ctx.call.get("/trust/overview")
    events, incidents = sum(got["open_events_by_severity"].values()), sum(got["open_incidents_by_severity"].values())
    return Done("No open security alerts." if not events and not incidents else f"{many(events, 'open security alert')} and {many(incidents, 'open incident')}.", [
        row("Signed-in sessions", got["sessions"] or "0"), row("Active API keys", got["active_api_keys"] or "0")], "/trust", "Open Trust & security")


async def _see_news(ctx: Ctx, _v: Values) -> Done:
    got = await ctx.call.get("/notifications", unread_only=True, limit=SHOWN)
    return Done(f"{many(got['unread'], 'unread notification')}." if got["unread"] else "No new notifications.", [row(r["title"], "", r.get("body")) for r in got["items"]], "/home", "Open Home")


# --- getting around -------------------------------------------------------------------------------

PAGES: tuple[tuple[str, str, str], ...] = (
    ("/ledger/accounts", "Chart of accounts", r"chart\s+of\s+accounts?|coa|projects?"),
    ("/ledger/close", "Periods & close", r"periods?|year[- ]end|closing|exchange\s+rates?"),
    ("/reports/balance-sheet", "Balance sheet", r"balance\s+sheet"),
    ("/reports/profit-loss", "Profit and loss", r"profit\s+(?:and|&)\s+loss|p\s*&\s*l|pnl"),
    ("/reports", "Reports", r"reports?"), ("/ledger", "Journal", r"journal|ledger"),
    ("/cash-plan", "Cash plan", r"cash\s+plan"), ("/payables", "Payables", r"payables?|bills?|vendors?"), ("/receivables", "Receivables", r"receivables?|invoices?|customers?"),
    ("/cards", "Cards", r"cards?"), ("/payroll", "Payroll", r"payroll|salar(?:y|ies)|payslips?"), ("/people", "Claims & advances", r"claims?|advances?"),
    ("/contracts", "Contracts", r"contracts?|e-?sign"), ("/copilot", "CA Copilot", r"(?:ca\s+)?copilot"),
    ("/compliance", "Compliance", r"compliance|due\s+dates?|calendar"), ("/org", "Organisation", r"organi[sz]ation|team|roles?|people"),
    ("/audit", "Audit", r"audit"), ("/trust", "Trust & security", r"trust|security|sessions?|api\s+keys?"),
    ("/integrations", "Integrations", r"integrations?|connect\w*|gmail|outlook|razorpay|stripe"), ("/workflows", "Workflows", r"workflows?|automations?|plugins?"),
    ("/approvals", "Approvals", r"approvals?"), ("/reminders", "Reminders", r"reminders?"), ("/capture", "Capture", r"capture|drafts?"),
    ("/settings", "Settings", r"settings?|password|theme|profile"), ("/home", "Home", r"home|dashboard"),
)
_OPEN = _w(r"^\W*(?:please\s+)?(?:open|go\s+to|take\s+me\s+to|navigate\s+to|bring\s+up)\b(?!\s+a\b)|\b(?:khol(?:o|do|iye)?|khol\s+do|par\s+(?:jao|le\s+chalo))\W*$")
_ERASE = (r"\b(?:delete|erase|wipe|remove)\b.{0,25}\b(?:invoices?|bills?|entries|customers?|vendors?|employees?|accounts?|cards?|everything|books|data|workspace|payroll|"
          r"contracts?|workflows?|users?|members?)\b")
_BY_HAND = _w(r"\b(?:connect|link|add)\b.{0,25}\b(?:gmail|outlook|mailbox|email\s+account|razorpay|stripe|paytm|phonepe|bank\s+account|notion)\b"
              r"|\b(?:change|reset|update)\b.{0,20}\b(?:password|authenticator|2fa|two[- ]factor)\b"
              r"|\b(?:create|make|new|revoke)\b.{0,15}\bapi\s+key\b|\b(?:change|give|make)\b.{0,30}\b(?:role|admin)\b"
              r"|\b(?:change|update|add)\b.{0,30}\bbank\s+(?:details?|account\s+number)\b|\bupload\b.{0,20}\bstatement\b"
              r"|" + _ERASE)


async def _go(ctx: Ctx, _v: Values) -> Done:
    by_hand = bool(_BY_HAND.search(ctx.text))
    if by_hand and re.search(r"\b(?:password|authenticator|2fa|two[- ]factor)\b", ctx.text, re.IGNORECASE):
        href, name = "/settings", "Settings"
    elif by_hand and re.search(r"\bbank\s+details?|account\s+number\b", ctx.text, re.IGNORECASE):
        href, name = ("/payroll", "Payroll") if re.search(r"\b(?:employee|staff|salary)\b", ctx.text, re.IGNORECASE) else ("/payables?tab=vendors", "Vendors")
    elif by_hand and re.search(r"\bstatement\b.*\bcard\b|\bcard\b.*\bstatement\b", ctx.text, re.IGNORECASE):
        href, name = "/cards", "Cards"
    elif by_hand and re.search(r"\b(?:role|admin)\b", ctx.text, re.IGNORECASE):
        href, name = "/org?tab=people", "Organisation"
    elif by_hand and re.search(_ERASE, ctx.text, re.IGNORECASE):
        _, href, name = min(((m.start(), href, name) for href, name, words in PAGES if (m := re.search(rf"\b(?:{words})\b", ctx.text, re.IGNORECASE))), default=(0, "/settings", "Settings"))
        return Done(f"I never delete anything. An entry already in the books can be reversed instead: say “reverse entry” and its number. For the rest, here is {name}.",
                    href=href, link=f"Open {name}")
    elif by_hand and re.search(r"\bapi\s+key\b", ctx.text, re.IGNORECASE):
        href, name = "/trust", "Trust & security"
    elif by_hand:
        href, name = "/integrations", "Integrations"
    else:
        hits = [(m.start(), href, name) for href, name, words in PAGES if (m := re.search(rf"\b(?:{words})\b", ctx.text, re.IGNORECASE))]
        if not hits:
            return Done("Which page? Try “open payroll” or “open reports”.")
        _, href, name = min(hits)
    lead = "You do that one yourself, so nobody can do it by voice. " if by_hand else ""
    return Done(f"{lead}Here is {name}.", href=href, link=f"Open {name}", go=True)


# --- the list -------------------------------------------------------------------------------------

_WORK = Field("work", "Description", ask="What is it for?", ask_hi="Yeh kis cheez ke liye hai?", words=("for", "ke liye_", "description", "towards"))
_DATE = Field("date", "Date", "date", required=False, default=TODAY, words=("dated", "on date"))
_BANK = Field("bank", "Bank account", "ref", required=False, source="bank", words=("from account", "into", "account"))
_AMOUNT = Field("amount", "Amount", "money", ask="How much is it?", ask_hi="Kitni rakam hai?", words=("amount", "of rs"))
_BEFORE_TAX = Field("amount", "Amount before GST", "money", ask="How much, before GST?", ask_hi="GST se pehle kitni rakam hai?", words=("amount", "price", "rate", "worth"))
_MAIL = Field("email", "Email", "email", required=False, words=("mail",))

_LIST = [
    # money in
    Tool("create_invoice", "New invoice", "Bill a customer for work done", "commerce.invoices.manage",
         make(r"invoices?(?!\s+(?:received\s+)?from\b)|tax\s+invoice", r"^\W*(?:please\s+)?invoice\s+(?!\d|number|for\s+the\s+month|kab|ka\b)[a-z]\w+.*\d"), _invoice, (
             Field("customer", "Customer", "ref", source="customers", new=True, ask="Which customer is it for?", ask_hi="Kis customer ke liye?", words=("invoice to", "invoice for", "invoice", "to", "bill to")),
             _BEFORE_TAX, _WORK, GST, _DATE, Field("due", "Due date", "date", required=False, future=True, words=("due", "due on", "due by", "payable by"))),
         page="/receivables", preview=_with_gst),
    Tool("record_receipt", "Payment received", "A customer paid one of our invoices", "commerce.payments.manage",
         _w(r"\b(?:mark|record|received?|got|paid)\b.{0,50}\binvoices?\b.{0,30}(?:\bpaid\b|\d|\bpayment\b)|\b(?:paid|cleared|settled)\b.{0,20}\b(?:their|the|his|her)?\s*invoices?\b|\bpayment\b.{0,30}\b(?:against|for)\b.{0,20}\binvoice\b"), _receipt, (
             Field("invoice", "Invoice", "ref", source="unpaid_invoices", none="No invoice is waiting to be paid.", ask="Which invoice was paid?", ask_hi="Kaunsi invoice ka payment aaya?"),
             Field("amount", "Amount", "money", required=False), _DATE, _BANK), page="/receivables", preview=_outstanding),
    Tool("add_customer", "New customer", "Add a customer to the list", "commerce.vendors.manage", make("customers?|clients?|grahak"), _add_customer, (
        Field("name", "Name", ask="What is the customer's name?", ask_hi="Customer ka naam kya hai?", words=("customer", "client", "customer called", "customer named", "new customer")), _MAIL,
        Field("phone", "Phone", "phone", required=False), Field("gstin", "GSTIN", required=False), PARTY_STATE, Field("terms", "Days to pay", "int", required=False, words=("payment terms", "terms"))), page="/receivables"),
    Tool("see_invoices", "Unpaid invoices", "List invoices customers have not paid", "commerce.read",
         see(r"(?:unpaid|overdue|late|pending|open|outstanding)\s+invoices?|invoices?\s+(?:are\s+|is\s+)?(?:unpaid|overdue|pending|late|not\s+paid)|(?:late|overdue)\s+(?:customers?|clients?|payers?)",
             r"^\W*(?:who(?!.{0,20}\b(?:i|we)\b)|which\s+(?:customers?|clients?))\b.{0,20}\b(?:late(?!\s+(?:to|for|at)\s+(?:the\s+)?(?:work|office|shift))|overdue|(?:not|n.?t)\s+(?:yet\s+)?paid)\b"), _see_invoices, writes=False),
    Tool("chase_customers", "Payment reminders", "Prepare reminder emails for customers who are late", "commerce.invoices.manage",
         _w(r"\b(?:remind|chase|follow\s+up\s+with|nudge)\b.{0,30}\b(?:customers?|clients?|late\s+payers?|debtors?)\b|\bpayment\s+reminders?\b"), _chase, writes=False),
    Tool("see_customers", "Customers", "List our customers", "commerce.read", see(r"customers?|clients?"), _see_customers, writes=False),
    # money out
    Tool("create_bill", "New bill", "Enter a bill a vendor sent us", "commerce.bills.manage", make(r"(?:vendor|supplier|purchase)?\s*bills?|invoice\s+(?:received\s+)?from"), _bill, (
        Field("vendor", "Vendor", "ref", source="vendors", new=True, ask="Which vendor is the bill from?", ask_hi="Kis vendor ka bill hai?", words=("from", "bill from", "vendor", "supplier")),
        Field("number", "Bill number", ask="What is the bill number?", ask_hi="Bill number kya hai?", words=("number", "bill no", "invoice number", "no.")),
        _BEFORE_TAX, _WORK, GST, _DATE, Field("due", "Due date", "date", required=False, future=True, words=("due", "due on", "due by")),
        Field("account", "Expense account", "ref", required=False, source="spending", words=("under", "category"))), page="/payables", preview=_with_gst),
    Tool("pay_bill", "Bill payment", "Record that we paid a vendor's bill", "commerce.payments.manage",
         _w(r"\b(?:pay|paid|mark|record|clear|settle)\b.{0,40}\bbills?\b|\bbills?\b.{0,40}\b(?:paid|pay\s+(?:kar|ho)|bhar\s+d\w+|chuka)\b"), _pay_bill, (
             Field("bill", "Bill", "ref", source="unpaid_bills", none="No bill is waiting to be paid.", ask="Which bill was paid?", ask_hi="Kaunsa bill bhara?"),
             Field("amount", "Amount", "money", required=False), _DATE, _BANK), page="/payables", preview=_payable,
         note="This records the payment. It does not move money from your bank."),
    Tool("create_order", "New purchase order", "Order goods or services from a vendor", "commerce.bills.manage", make(r"purchase\s+orders?|po"), _order, (
        Field("vendor", "Vendor", "ref", source="vendors", new=True, ask="Which vendor is it for?", ask_hi="Kis vendor ke liye?", words=("vendor", "to", "from", "with")),
        _BEFORE_TAX, _WORK, GST, _DATE, Field("account", "Expense account", "ref", source="spending", ask="Which expense account is it for?", ask_hi="Kis kharche ke account mein?", words=("under", "category")), Field("expected", "Expected by", "date", required=False, future=True, words=("by", "delivery", "expected"))), page="/payables", preview=_with_gst),
    Tool("add_vendor", "New vendor", "Add a vendor or supplier to the list", "commerce.vendors.manage", make("vendors?|suppliers?"), _add_vendor, (
        Field("name", "Name", ask="What is the vendor's name?", ask_hi="Vendor ka naam kya hai?", words=("vendor", "supplier", "vendor called", "vendor named", "new vendor")), _MAIL,
        Field("phone", "Phone", "phone", required=False), Field("gstin", "GSTIN", required=False), PARTY_STATE, Field("terms", "Days to pay", "int", required=False, words=("payment terms", "terms"))), page="/payables"),
    Tool("see_bills", "Unpaid bills", "List bills we have not paid", "commerce.read",
         see(r"(?:unpaid|overdue|pending|due|open|outstanding)\s+bills?|bills?\s+(?:are\s+|is\s+)?(?:unpaid|due|pending|overdue|to\s+(?:be\s+)?pa(?:y|id))"), _see_bills, writes=False),
    Tool("see_vendors", "Vendors", "List our vendors", "commerce.read", see(r"vendors?|suppliers?"), _see_vendors, writes=False),
    Tool("see_payments", "Payments", "List the latest payments in and out", "commerce.read", _w(r"\b(?:last|latest|recent|show|list)\b.{0,20}\bpayments?\b(?!\s+reminder)"), _see_payments, writes=False),
    Tool("add_card", "New card", "Add a company card by its last four digits", "commerce.cards.manage", _w(r"^(?!.*\b(?:from|on|via|by|with|using)\b.{0,20}\bcard).*\b(?:add|new|register|save|set\s+up)\b.{0,25}\bcards?\b|\bcard\b.{0,15}\b(?:jod\w*|add)\b"), _add_card, (
        Field("bank", "Bank", ask="Which bank's card is it?", ask_hi="Kis bank ka card hai?", words=("issuer", "from", "bank name")),
        Field("last4", "Last four digits", "int", ask="What are the last four digits?", ask_hi="Aakhri chaar digit kya hain?", words=("ending", "ending in", "last 4", "last four", "last 4 digits")),
        Field("name", "Name for the card", ask="What should I call it?", ask_hi="Ise kya naam dun?", words=("called", "named", "nickname")),
        Field("limit", "Credit limit", "money", required=False, words=("limit",))), page="/cards"),
    Tool("see_subscriptions", "Subscriptions", "List repeating charges on our cards", "commerce.read", see(r"subscriptions?|recurring\s+charges?|renewals?"), _see_subscriptions, writes=False),
    Tool("see_cards", "Cards", "Show our cards and what we owe on them", "commerce.read", see(r"(?:credit\s+|company\s+)?cards?(?:\s+(?:balance|dues?|limit))?"), _see_cards, writes=False),
    # people
    Tool("add_employee", "New employee", "Add someone to payroll", "payroll.employees.manage", make(r"employees?|staff\s+members?|new\s+hire|person\s+to\s+payroll"), _add_employee, (
        Field("name", "Full name", ask="What is their full name?", ask_hi="Unka poora naam kya hai?", words=("employee", "employee called", "employee named", "new employee", "name", "staff member")),
        Field("role", "Job title", ask="What is their job title?", ask_hi="Unka pad kya hai?", words=("as", "as a", "as an", "designation", "role", "title")),
        Field("joining", "Joining date", "date", future="near", ask="When do they join?", ask_hi="Kab join karenge?", words=("joining", "joins", "joins on", "starting", "from", "starts")),
        STATE_OF_WORK, Field("salary", "Monthly salary", "money", required=False, words=("salary", "pay", "gross", "paid")),
        Field("type", "Type", "choice", required=False, default="permanent", options=(("permanent", "Permanent"), ("fixed_term", "Fixed term"), ("contract", "Contract"), ("intern", "Intern"))), _MAIL), page="/payroll"),
    Tool("run_payroll", "Payroll run", "Work out salaries for a month", "payroll.run.manage",
         _w(r"\b(?:run|start|do|prepare|process|compute|make|calculate|work\s+out|chala\w*|nikal\w*)\b.{0,25}\b(?:payroll|salar(?:y|ies)|tankhwah)\b|\bpayroll\b.{0,20}\b(?:chala\w*|run|bana\w*)\b"), _run_payroll, (
             Field("month", "Month", "month", ask="Which month?", ask_hi="Kis mahine ka?", words=("month", "for")),), page="/payroll"),
    Tool("submit_payroll", "Submit payroll", "Send a computed payroll for approval", "payroll.run.manage", _w(r"\bsubmit\b.{0,30}\bpayroll\b|\bpayroll\b.{0,20}\bsubmit\b"), _submit_payroll, (
        Field("run", "Payroll", "ref", source="payroll_runs", none="No payroll is worked out and waiting. Say “run payroll” first.", ask="Which month's payroll?", ask_hi="Kis mahine ka payroll?"),), page="/payroll"),
    Tool("see_employees", "People on payroll", "List employees", "payroll.read", _w(r"\b(?:show|list|see|view|which|what|who|how\s+many|dikha\w*|bata\w*|kitne)\b.{0,30}\b(?:employees?|staff|people\s+on\s+payroll)\b|\bwho\b.{0,12}\bon\s+(?:the\s+)?payroll\b"), _see_employees, writes=False),
    Tool("see_payroll", "Payroll", "Show the latest payroll runs", "payroll.read", see(r"payroll(?:\s+runs?|\s+status)?"), _see_payroll, writes=False),
    Tool("give_advance", "Salary advance", "Give an employee a salary advance", "payroll.advances.manage",
         _w(r"\b(?:salary\s+|staff\s+)?advance\b.{0,40}\b(?:to|for|of|ko|de|diya|do)\b|\b(?:give|gave|pay|paid|record|add|new|de|diya)\b.{0,40}\b(?:salary\s+)?advance\b(?!\s+tax)"), _advance, (
             Field("employee", "Employee", "ref", source="employees", none="There are no employees on payroll yet. Add them first, then give the advance.", ask="Who is the advance for?", ask_hi="Advance kiske liye hai?"), _AMOUNT,
             Field("reason", "Reason", ask="What is the reason?", ask_hi="Kis wajah se?", words=("because", "reason", "for", "towards", "ke liye_")), _DATE,
             Field("months", "Months to recover", "int", required=False, words=("over", "in", "recover over", "months")),
             Field("each", "Monthly recovery", "money", required=False, words=("every month", "per month", "a month", "instalment", "installment", "recover"))), page="/people", preview=_instalment),
    Tool("add_claim", "Expense claim", "Claim back something I paid for myself", "payroll.self", make(r"(?:expense\s+)?claims?|reimbursements?", r"\b(?:claim|reimburse)\b.{0,30}\d"), _claim, (
        _AMOUNT, Field("work", "What it was for", ask="What was it for?", ask_hi="Kis cheez ke liye tha?", words=("for", "ke liye_")),
        Field("date", "Date you paid", "date", required=False, default=TODAY, words=("on", "dated"))), page="/people"),
    Tool("see_claims", "Expense claims", "List open expense claims", "payroll.read", see(r"(?:expense\s+)?claims?|reimbursements?"), _see_claims, writes=False),
    Tool("see_advances", "Salary advances", "List salary advances still being recovered", "payroll.read", see(r"(?:salary\s+)?advances(?!\s+tax)|salary\s+advance"), _see_advances, writes=False),
    Tool("draft_offer", "Offer letter", "Draft an offer letter for a candidate", "payroll.contracts.manage", make(r"offer\s+letters?|offer"), _offer, (
        Field("name", "Candidate's name", ask="Who is the offer for?", ask_hi="Offer kiske liye hai?", words=("letter for", "letter to", "offer for", "offer to", "candidate")),
        Field("email", "Email", "email", ask="What is their email?", ask_hi="Unka email kya hai?"),
        Field("role", "Job title", ask="What is the job title?", ask_hi="Pad kya hai?", words=("as", "as a", "as an", "designation", "role", "position")),
        Field("ctc", "Yearly pay (CTC)", "money", ask="What is the yearly pay?", ask_hi="Saal ki CTC kitni hai?", words=("ctc", "salary", "package", "at")),
        Field("joining", "Joining date", "date", future=True, ask="When do they join?", ask_hi="Kab join karenge?", words=("joining", "joins", "starting", "from")),
        Field("place", "Place of work", ask="Where will they work?", ask_hi="Kahan kaam karenge?", words=("in", "based in", "location", "place", "at the office in")),
        Field("notice", "Notice period in days", "int", ask="How many days of notice?", ask_hi="Notice period kitne din ka hai?", words=("notice", "notice period")),
        Field("valid", "Offer valid until", "date", required=False, future=True, words=("valid until", "valid till"))), page="/contracts"),
    Tool("see_contracts", "Contracts", "List contracts and whether they are signed", "payroll.read", see(r"contracts?|offer\s+letters?|agreements?"), _see_contracts, writes=False),
    # books
    Tool("add_journal", "Journal entry", "Post a debit and a credit between two accounts", "ledger.journal.create", make(r"journal(?:\s+entry)?|jv"), _journal, (
        Field("debit", "Debit account", "ref", source="accounts", ask="Which account is debited?", ask_hi="Kaunsa account debit hoga?", words=("debit", "dr")),
        Field("credit", "Credit account", "ref", source="accounts", ask="Which account is credited?", ask_hi="Kaunsa account credit hoga?", words=("credit", "cr")),
        _AMOUNT, Field("work", "Narration", ask="What should the note say?", ask_hi="Narration kya likhun?", words=("for", "narration", "being")), _DATE), page="/ledger"),
    Tool("reverse_entry", "Reverse an entry", "Cancel a posted entry by posting its opposite", "ledger.journal.reverse", _w(r"\breverse\b.{0,40}\b(?:entry|journal|transaction|voucher|#?\d+)\b|\bentry\b.{0,20}\breverse\b"), _reverse, (
        Field("entry", "Entry", "ref", source="entries", none="There are no entries to reverse yet.", ask="Which entry? Say its number, or what it was for.", ask_hi="Kaunsi entry? Number boliye."),
        Field("reason", "Reason", ask="Why is it being reversed?", ask_hi="Kyun reverse karna hai?", words=("because", "reason", "as"))), page="/ledger"),
    Tool("set_budget", "Budget", "Set a monthly budget for an account", "ledger.budgets.manage", _w(r"\b(?:set|add|make|create|change|keep|rakh\w*)\b.{0,30}\bbudgets?\b|\bbudget\b.{0,40}\b(?:set|rakh\w*)\b"), _budget, (
        Field("account", "Account", "ref", source="budgetable", ask="Which account is the budget for?", ask_hi="Kis account ka budget?", words=("for",)),
        Field("amount", "Amount a month", "money", ask="How much a month?", ask_hi="Har mahine kitna?"),
        Field("month", "From month", "month", required=False, default=TODAY, words=("from", "month", "in")),
        Field("whole_year", "Every month to March", "bool", required=False, words=("every month", "each month", "monthly", "per month", "all year", "whole year", "har mahine"))), page="/reports/budget-vs-actual"),
    Tool("see_budget", "Budget", "Show where we are over budget this month", "ledger.read", see(r"(?:over\s+|within\s+)?budgets?", r"\b(?:over|under|within)\s+(?:the\s+|our\s+)?budget\b"), _see_budget, writes=False),
    Tool("see_cash_plan", "Cash plan", "Say if there is enough money for the coming weeks and what to do about it", "ledger.read",
         _w(r"\bcash\s+plan\b|\benough\s+(?:money|cash|funds?)\b|\b(?:run|running|go|going|fall)\s+(?:out|short)\s+of\s+(?:money|cash|funds?)\b|\bmoney\s+(?:will\s+)?(?:last|run\s+(?:out|short))\b"
            r"|\bcan\s+(?:i|we)\s+(?:pay|afford)\b.{0,20}\b(?:salar(?:y|ies)|bills|everyone|everybody)\b|\bpais[ae]\b.{0,20}\b(?:kam\s+pad\w*|khatam|kaafi|kafi)\b"), _see_cash_plan, writes=False),
    Tool("see_obligations", "What is due", "Everything to pay or file in the next 30 days: bills, salaries, taxes and tax dates", "ledger.read",
         _w(r"\b(?:my|our|any|all|the|show|list|which|what)\b.{0,30}\b(?:obligations?|liabilities\s+due|commitments?)\b|\bwhat(?:'s|\s+is|\s+all\s+is)?\s+(?:all\s+)?due\s+(?:this|next|in)\b"
            r"|\bwhat\s+(?:all\s+)?(?:do|must|should)\s+(?:i|we)\s+(?:owe|(?:have\s+to\s+|need\s+to\s+)?(?:pay|file))\s*(?:(?:this|next|in)\b.*)?\W*$"
            r"|\b(?:kya\s+kya|kitna|kya)\s+(?:bharna|chukana|dena)\s+(?:hai|h)\b\W*$|\bdenadari\w*\b|क्या\s+क्या\s+(?:भरना|चुकाना|देना)\s+है|देनदारी"), _see_obligations, writes=False),
    Tool("see_forecast", "Forecast", "Show the cash forecast", "ledger.read", see(r"(?:cash\s+)?forecast|projections?"), _see_forecast, writes=False),
    Tool("add_department", "New department", "Add a department, team or cost centre", "org.manage", make(r"departments?|teams?|cost\s+cent(?:er|re)s?|business\s+units?"), _add_dept, (
        Field("name", "Name", ask="What is it called?", ask_hi="Naam kya hai?", words=("department", "team", "cost centre", "cost center", "called", "named", "business unit")),
        Field("kind", "Kind", "choice", required=False, default="department", options=(("department", "Department"), ("team", "Team"), ("cost_center", "Cost centre"), ("business_unit", "Business unit")))), page="/org"),
    Tool("add_project", "New project", "Add a project to track income and cost by", "ledger.accounts.manage", make("projects?"), _add_project, (
        Field("name", "Name", ask="What is the project called?", ask_hi="Project ka naam kya hai?", words=("project", "called", "named")),), page="/ledger/accounts"),
    Tool("set_rate", "Exchange rate", "Save a currency's rate for a date", "ledger.periods.manage", _w(r"\b(?:set|add|save|enter|record)\b.{0,30}\b(?:exchange|dollar|euro|usd|eur|gbp|aed|sgd)\s*(?:rate)?\b.{0,20}\d"), _rate, (
        Field("currency", "Currency", "choice", ask="Which currency?", options=(("USD", "Dollar USD"), ("EUR", "Euro EUR"), ("GBP", "Pound GBP"), ("AED", "Dirham AED"), ("SGD", "Singapore SGD"))),
        Field("rate", "Rupees for one", "money", ask="How many rupees for one?", words=("rate", "at", "to", "is")), _DATE), page="/ledger/close"),
    Tool("close_month", "Close a month", "Close a finished month so entries stop changing", "ledger.periods.manage", _w(r"\bclose\b.{0,25}\b(?:month|period|books|jan\w*|feb\w*|march|april|may|june|july|aug\w*|sep\w*|oct\w*|nov\w*|dec\w*)\b"), _close_month, (
        Field("period", "Month", "ref", source="periods", none="There is no open month that can be closed yet.", ask="Which month?", ask_hi="Kaunsa mahina?"),), page="/ledger/close"),
    # control
    Tool("approve", "Approve a request", "Approve something that is waiting for me", "approvals.decide", _w(r"^\W*(?:please\s+)?approve\b(?!.{0,20}\?)|\bapprove\s+kar\w*"), _approve, (
        Field("request", "Request", "ref", source="approvals", none="Nothing is waiting for your approval.", ask="Which request?", ask_hi="Kaunsi request?"), Field("reason", "Comment", required=False, words=("because", "comment", "note"))), page="/approvals"),
    Tool("reject", "Reject a request", "Reject something that is waiting for me", "approvals.decide", _w(r"^\W*(?:please\s+)?(?:reject|decline)\b|\breject\s+kar\w*"), _reject, (
        Field("request", "Request", "ref", source="approvals", none="Nothing is waiting for your approval.", ask="Which request?", ask_hi="Kaunsi request?"),
        Field("reason", "Reason", ask="What is the reason?", ask_hi="Kya wajah hai?", words=("because", "reason", "as"))), page="/approvals"),
    Tool("see_approvals", "Approvals", "List what is waiting for my approval", "approvals.read", see(r"approvals?|(?:requests?|things?|anything)\s+(?:to\s+approve|waiting)|to\s+approve"), _see_approvals, writes=False),
    Tool("invite", "Invite someone", "Invite a person to this workspace", "org.members.manage", _w(r"\binvite\b|\b(?:add|new)\b.{0,15}\b(?:team\s*mate|user|member)\b"), _invite, (
        Field("email", "Email", "email", ask="What is their email?", ask_hi="Unka email kya hai?"),
        Field("role", "Role", "ref", source="roles", ask="Which role should they have?", ask_hi="Unka role kya hoga?", words=("as", "as a", "as an", "role"))), page="/org"),
    Tool("see_team", "Team", "List who can sign in", "org.read", see(r"team(?:\s+members?)?|members?|users?|who\s+can\s+sign\s+in"), _see_team, writes=False),
    Tool("run_audit", "Audit check", "Scan the books for problems now", "audit.manage", _w(r"\b(?:run|start|do)\b.{0,20}\b(?:audit|scan)\b(?!\s+trail)|\bscan\b.{0,15}\b(?:books?|entries|ledger)\b"), _scan, writes=False),
    Tool("see_findings", "Audit findings", "List what the audit found", "audit.read", see(r"(?:audit\s+)?findings|red\s+flags?|(?:audit|suspicious)\s+(?:issues?|entries|problems?)"), _see_findings, writes=False),
    Tool("verify_books", "Check the books", "Prove that no entry was altered", "audit.read", _w(r"\b(?:verify|check)\b.{0,25}\b(?:chain|ledger|books|entries)\b|\b(?:tamper\w*|altered|intact)\b"), _verify, writes=False),
    Tool("see_dues", "Tax dates", "List upcoming and overdue tax filings", "copilot.ask",
         _w(r"\b(?:upcoming|overdue|next|missed|pending|show|list|which|what)\b.{0,30}\b(?:filings?|due\s+dates|deadlines?|returns?\s+(?:are\s+)?due|compliances?)\b"), _see_dues, writes=False),
    Tool("mark_filed", "Mark as filed", "Mark a tax filing as done", "copilot.ask", _w(r"\bmark\b.{0,50}\b(?:filed|done|submitted)\b|\b(?:i|we)(?:'ve|\s+have)?\s+filed\b"), _filed, (
        Field("filing", "Filing", "ref", source="filings", none="No filing is waiting to be marked.", ask="Which filing?", ask_hi="Kaunsi filing?"), Field("date", "Filed on", "date", required=False, default=TODAY, words=("on",)),
        Field("reference", "Reference", required=False, words=("reference", "arn", "acknowledgement"))), page="/compliance"),
    Tool("cost_of_hiring", "Cost of hiring", "Work out the true cost of new hires", "copilot.ask", _w(r"\b(?:what\s+if|if|cost|thinking|plan\w*|afford|kitna)\b.{0,40}\b(?:hir(?:e|ing)|recruit\w*)\b"), _hire, (
        Field("count", "People", "int", ask="How many people?", ask_hi="Kitne log?", words=("hire", "hiring", "people", "recruit", "hiring of")),
        Field("salary", "Monthly pay each", "money", ask="What monthly pay for each?", ask_hi="Har ek ki mahine ki salary?", words=("at", "each", "salary"))), writes=False, page="/compliance"),
    Tool("make_brief", "Brief for the CA", "Compile a pre-audit brief as a PDF", "copilot.brief", make(r"(?:pre-?audit\s+)?brief", r"\bcompile\b.{0,20}\bbrief\b"), _brief, writes=False),
    Tool("make_workflow", "New rule", "Make an automatic rule: when something happens, do something", "platform.workflows.manage",
         _w(r"\b(?:when(?:ever)?|jab\s+bhi|every\s+time)\b.{3,120}\b(?:notify|tell|alert|let\s+me\s+know|inform|bata\w*)\b"), _workflow, (
             Field("rule", "Rule", ask="What should happen, and when?", ask_hi="Kab kya hona chahiye?"),), page="/workflows", preview=_rule_text),
    Tool("see_workflows", "Workflows", "List automatic rules", "platform.workflows.read", see(r"workflows?|automations?"), _see_workflows, writes=False),
    Tool("see_accounts", "Connected accounts", "List connected mail, bank and payment accounts", "connectors.read", see(r"connected\s+accounts?|integrations?|mailbox(?:es)?|connections?|accounts?\s+(?:are\s+)?connected"), _see_accounts, writes=False),
    Tool("sync_account", "Check an account", "Fetch new transactions from a connected account now", "connectors.manage", _w(r"\b(?:sync|refresh|fetch)\b.{0,40}\b(?:account|razorpay|transactions?|connector|notion|stripe)\b"), _sync, (
        Field("account", "Account", "ref", source="connectors", none="No account is connected yet. You can connect one in Integrations.", ask="Which account?", ask_hi="Kaunsa account?"),), page="/integrations"),
    Tool("see_transactions", "Transactions to review", "List transactions found by connected accounts", "connectors.read", see(r"(?:razorpay|gateway|connected|new|unrecorded)\s+transactions?|transactions?\s+to\s+review"), _see_found, writes=False),
    Tool("see_drafts", "Drafts", "List drafts waiting in Capture", "capture.read", see(r"(?:capture\s+)?drafts?|captures?"), _see_drafts, writes=False),
    Tool("see_security", "Security", "Show open security alerts and sessions", "trust.read", see(r"security\s+(?:alerts?|events?|status)|sessions?|incidents?"), _see_security, writes=False),
    Tool("see_notifications", "Notifications", "Read out new notifications", "", see(r"notifications?|alerts?"), _see_news, writes=False),
]
GO = Tool("open_page", "Open a page", "Open a screen in the app, or do something that must be done by hand", "", _OPEN, _go, writes=False)
TOOLS: dict[str, Tool] = {t.name: t for t in [GO, *_LIST]}


# The first tool of each part of the help list.
_PARTS = {"open_page": "Getting around", "create_invoice": "Money in", "create_bill": "Money out", "add_employee": "People", "add_journal": "Books and reports", "approve": "Control and compliance"}


def parts() -> dict[str, str]:
    """Which part of the help list each tool is under."""
    out, part = {}, ""
    for name in TOOLS:
        part = _PARTS.get(name, part)
        out[name] = part
    return out


def allowed(p: Principal, tool: Tool) -> bool:
    return not tool.perm or p.can(tool.perm) or (tool.name in ("see_claims", "see_advances") and p.can("payroll.self"))


_ABOUT_LAW = _w(r"\b(?:rule|rules|law|section|act|rate\s+(?:of|for)|how\s+(?:do|does|to|can|should)|why|explain|meaning|what\s+does|kaise|kyun)\b")


_HOW_TO = _w(r"\b(?:how\s+(?:do|can|should|to|would)\s*(?:i|we)?|kaise)\b")

# One way to ask for each tool: shown in the help list and when someone asks how to do it.
EXAMPLES: dict[str, str] = {
    "open_page": "open payroll", "create_invoice": "invoice Globex 50,000 for robot calibration, 18% GST", "record_receipt": "Globex paid their invoice",
    "add_customer": "add a customer called Riverdale Foods", "see_invoices": "show unpaid invoices", "chase_customers": "remind late customers",
    "see_customers": "show my customers", "create_bill": "add a bill from Acme for 42,000 for cloud hosting, bill number AC-991, 18% GST",
    "pay_bill": "mark the Acme bill as paid", "create_order": "raise a purchase order to Deccan Motors for 80,000 for spare gears, 18% GST",
    "add_vendor": "add vendor Sharma Traders", "see_bills": "which bills are due?", "see_vendors": "show my vendors", "see_payments": "show recent payments",
    "add_card": "add an HDFC card ending 9876 called Travel card", "see_subscriptions": "show subscriptions", "see_cards": "what do we owe on cards?",
    "add_employee": "add employee Kiran Desai as design engineer, joining 1 January, salary 65,000, works in Karnataka", "run_payroll": "run payroll for this month",
    "submit_payroll": "submit the payroll", "see_employees": "who is on payroll?", "see_payroll": "show payroll",
    "give_advance": "give Priya a salary advance of 20,000 for medical, recover 5,000 a month", "add_claim": "claim 850 for cab to the client",
    "see_claims": "show expense claims", "see_advances": "show salary advances", "draft_offer": "draft an offer letter for Meera Joshi",
    "see_contracts": "show contracts", "add_journal": "make a journal entry, debit Travel, credit Cash, 1,200 for taxi", "reverse_entry": "reverse entry 5 because the amount is wrong",
    "set_budget": "set a budget of 30,000 for travel every month", "see_budget": "are we over budget?", "see_forecast": "show the cash forecast", "see_cash_plan": "will I have enough money to pay everyone?", "see_obligations": "what are my obligations this month?",
    "add_department": "add a department called Field Service", "add_project": "add a project called Pune Metro", "set_rate": "save the dollar rate at 84.50",
    "close_month": "close April", "approve": "approve the laptop bill", "reject": "reject the laptop bill because it is a duplicate",
    "see_approvals": "what is waiting for my approval?", "invite": "invite rahul@example.com as accountant", "see_team": "show my team",
    "run_audit": "run an audit check", "see_findings": "show audit findings", "verify_books": "check that nobody altered the books",
    "see_dues": "what filings are due next?", "mark_filed": "I have filed GSTR-3B for November", "cost_of_hiring": "what if I hire 3 people at 50,000 each?",
    "make_brief": "make a brief for my CA", "make_workflow": "when a bill above 50,000 comes in, notify me", "see_workflows": "show workflows",
    "see_accounts": "show connected accounts", "sync_account": "sync Razorpay", "see_transactions": "show transactions to review",
    "see_drafts": "show drafts", "see_security": "any security alerts?", "see_notifications": "any new notifications?",
}


def how_to(text: str) -> Tool | None:
    """"How do I raise an invoice?" is about the app, not the law, when a tool does exactly that."""
    if not _HOW_TO.search(text) or re.search(r"\bwhat\s+if\b", text, re.IGNORECASE):
        return None
    return next((t for t in _LIST if t.writes and t.words.search(text)), None)


# "add 500 for lunch", "paid the electricity bill in cash": money already spent, which Capture logs.
_SPENT = _w(r"^\W*(?:please\s+)?(?:add|log|put|enter|record|write|note)\s+(?:rs\.?|₹|inr)?\s*\d|\b(?:expenses?|kharcha)\b|\bbill\b.{0,30}\b(?:cash|upi|gpay|card|petty)\b")
_NOT_SPENDING = frozenset({"add_claim", "add_journal", "give_advance", "set_budget", "reverse_entry"})


_OWED = re.compile(r"^\W*(?!(?:who|what|which|how|if|kaun|kis\w*|nobody|no\s+one|he|she|they|it|someone|somebody)\b)(?P<who>[^\W\d_][^,;?]{0,60}?)\s+(?:still\s+)?(?:owes?|has\s+to\s+pay|needs\s+to\s+pay)\s+(?:me|us)\s+(?P<rest>.*\d.*)$", re.IGNORECASE)
_LENT = re.compile(r"\b(?:lent|loan(?:ed)?|borrow\w*|udhaar|salary|advance)\b", re.IGNORECASE)


def as_order(text: str) -> str:
    """"Rohan Traders owes me 12,000 for tea" is money to come in, so it is an invoice to make and never a payment."""
    m = _OWED.match(text)
    return text if m is None or text.rstrip().endswith("?") or _LENT.search(text) else f"invoice {m['who']} {m['rest']}"


def by_words(text: str) -> Tool | None:
    """The tool these words clearly ask for. Actions before lists; "how do I raise an invoice?" is a question, not an order."""
    if _BY_HAND.search(text) or _OPEN.search(text):
        return GO
    if _ABOUT_LAW.search(text):
        return None
    hits = [(t, m) for t in _LIST if (m := t.words.search(text))]
    if _SPENT.search(text):
        hits = [(t, m) for t, m in hits if not t.writes or t.name in _NOT_SPENDING or re.search(r"\bbill\s+(?:number|no)\b", text, re.IGNORECASE)]
    if not hits:
        return None
    if text.rstrip().endswith("?") or re.match(r"^\W*(?:show|list|which|what|who|how|any|do\s+i|are\s+there)\b", text, re.IGNORECASE):
        return next((t for t, _ in hits if not t.writes), None)
    return next((t for t, _ in hits if t.writes), hits[0][0])
