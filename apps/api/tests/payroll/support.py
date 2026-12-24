"""Helpers for payroll tests.

``seed_rule`` / ``ruleset`` read the reviewed seed file directly, so pure engine tests need no
database, and expected figures can be derived from the same rule parameters the engine reads —
the tests never restate a statutory rate.
"""

from __future__ import annotations

import json
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Any

from koshai.core.statutory import SEED_DIR
from koshai.modules.payroll.engine.base import Component, RuleSet, RuleView, Segment, StructureLine

SEED: list[dict[str, Any]] = json.loads((SEED_DIR / "payroll.json").read_text(encoding="utf-8"))

RULE_NAMES = {
    "wages": ("wages.definition", ""), "epf": ("epf.contribution", ""), "esi": ("esi.contribution", ""),
    "pt": ("pt.slabs", ""), "lwf": ("lwf.contribution", ""), "gratuity": ("gratuity.rules", ""),
    "overtime": ("overtime.rate", ""), "minimum_wage": ("minimum_wage.reference", ""),
    "exempt_gratuity": ("tds.salary.exemption", "gratuity"), "exempt_leave": ("tds.salary.exemption", "leave_encashment"),
}

BASIC = Component("BASIC", "Basic", is_wage=True)
DA = Component("DA", "Dearness allowance", is_wage=True)
HRA = Component("HRA", "House rent allowance")
SPECIAL = Component("SPECIAL", "Special allowance")
FIXED = Component("FIXED", "Fixed allowance", prorated=False)
OTHER_DEDUCTION = Component("CANTEEN", "Canteen recovery", kind="deduction", taxable=False, prorated=False,
                            recurring=False, counts_in_remuneration=False)


def seed_rule(code: str, on: date, *, key: str = "", state: str | None = None) -> dict[str, Any] | None:
    """Same resolution as ``koshai.core.statutory.find``: state row wins, then the latest effective row."""
    jurisdictions = [f"IN-{state}", "IN"] if state else ["IN"]
    hits = [e for e in SEED if e["code"] == code and e.get("key", "") == key
            and e.get("jurisdiction", "IN") in jurisdictions
            and date.fromisoformat(e["effective_from"]) <= on
            and (e.get("effective_to") is None or date.fromisoformat(e["effective_to"]) >= on)]
    hits.sort(key=lambda e: (e.get("jurisdiction", "IN") != "IN", e["effective_from"]), reverse=True)
    return hits[0] if hits else None


def view(entry: dict[str, Any]) -> RuleView:
    return RuleView(
        id=f"{entry['code']}|{entry.get('key', '')}|{entry.get('jurisdiction', 'IN')}|{entry['effective_from']}",
        code=entry["code"], key=entry.get("key", ""), jurisdiction=entry.get("jurisdiction", "IN"),
        regime=entry.get("regime"), title=entry["title"], effective_from=date.fromisoformat(entry["effective_from"]),
        effective_to=date.fromisoformat(entry["effective_to"]) if entry.get("effective_to") else None,
        params=entry["params"], source_ref=entry["source_ref"], source_url=entry.get("source_url"),
        verification_status=entry.get("verification_status", "unverified"))


def ruleset(on: date, state: str = "KA", option: str = "new") -> RuleSet:
    rules: dict[str, RuleView] = {}
    for name, (code, key) in RULE_NAMES.items():
        entry = seed_rule(code, on, key=key, state=state)
        if entry is not None:
            rules[name] = view(entry)
    slab = seed_rule("tds.salary.slabs", on, key=option)
    if slab is not None:
        rules["tds"] = view(slab)
    return RuleSet(on=on, state=state, rules=rules)


def param(name: str, on: date, path: str, *, state: str = "KA", option: str = "new") -> Any:
    node: Any = ruleset(on, state, option).get(name).params
    for part in path.split("."):
        node = node[part]
    return node


def rounded(value: Decimal, spec: dict[str, Any]) -> int:
    """Independent implementation of a rule's rounding convention (Decimal, not Fraction)."""
    mode = {"half_up": ROUND_HALF_UP, "up": ROUND_CEILING, "down": ROUND_FLOOR}[spec["mode"]]
    unit = Decimal(spec["unit_minor"])
    return int((value / unit).quantize(Decimal(1), rounding=mode) * unit)


def pct(amount: int, rate_bps: int) -> Decimal:
    return Decimal(amount) * rate_bps / Decimal(10_000)


def slab_tax(income: int, slabs: list[dict[str, Any]]) -> Decimal:
    tax = Decimal(0)
    for index, slab in enumerate(slabs):
        upper = slabs[index + 1]["from_minor"] if index + 1 < len(slabs) else None
        if income > slab["from_minor"]:
            band = (min(income, upper) if upper is not None else income) - slab["from_minor"]
            tax += Decimal(band) * slab["rate_bps"] / 10_000
    return tax


def expected_tax(income: int, p: dict[str, Any]) -> int:
    """Annual tax under a slab rule's parameters — an independent Decimal implementation (below surcharge)."""
    tax = slab_tax(income, p["slabs"])
    rebate = p["rebate"]
    if income <= rebate["income_limit_minor"]:
        tax -= min(tax, Decimal(rebate["max_rebate_minor"]))
    elif rebate["marginal_relief"]:
        tax = min(tax, Decimal(income - rebate["income_limit_minor"]))
    assert income <= p["surcharge"][0]["above_minor"], "test helper covers incomes below the surcharge threshold"
    return rounded(tax + tax * p["cess_bps"] / 10_000, p["rounding"]["annual_tax"])


def segment(start: date, **monthly_rupees: int) -> Segment:
    known = {"BASIC": BASIC, "DA": DA, "HRA": HRA, "SPECIAL": SPECIAL, "FIXED": FIXED}
    return Segment(start, tuple(StructureLine(known[code.upper()], rupees * 100) for code, rupees in monthly_rupees.items()))


# ------------------------------------------------------------------------------------------------
# API helpers
# ------------------------------------------------------------------------------------------------


async def add_employee(actor: Any, code: str = "E001", **over: Any) -> dict[str, Any]:
    body = {"employee_code": code, "full_name": f"Employee {code}", "employment_type": "permanent",
            "joining_date": "2024-04-01", "work_state": "KA", **over}
    return await actor.ok("post", "/payroll/employees", body, status=201)


async def set_salary(actor: Any, employee_id: str, effective_from: str, *, status: int = 201, **monthly_rupees: int) -> Any:
    body = {"effective_from": effective_from,
            "lines": [{"component_code": code.upper(), "monthly_minor": rupees * 100} for code, rupees in monthly_rupees.items()]}
    return await actor.ok("post", f"/payroll/employees/{employee_id}/salary", body, status=status)


async def computed_run(actor: Any, period: str, *, inputs: list[dict[str, Any]] | None = None, **body: Any) -> dict[str, Any]:
    run = await actor.ok("post", "/payroll/runs", {"period": period, **body}, status=201)
    if inputs:
        await actor.ok("put", f"/payroll/runs/{run['id']}/inputs", {"items": inputs})
    return await actor.ok("post", f"/payroll/runs/{run['id']}/compute")


async def posted_run(actor: Any, period: str, **kw: Any) -> dict[str, Any]:
    """Solo workspace: submitting approves and posts in one step."""
    run = await computed_run(actor, period, **kw)
    await actor.step_up()
    done = await actor.ok("post", f"/payroll/runs/{run['id']}/submit")
    assert done["status"] == "posted", done
    return done


async def payslips_of(actor: Any, run_id: str) -> dict[str, dict[str, Any]]:
    items = (await actor.ok("get", f"/payroll/runs/{run_id}/payslips"))["items"]
    return {i["employee_code"]: await actor.ok("get", f"/payroll/payslips/{i['id']}") for i in items}


def figure(slip: dict[str, Any], name: str) -> dict[str, Any]:
    return next(t for t in slip["trace"] if t["figure"] == name)


def expire_step_up(world: Any, actor: Any) -> None:
    world.sql("UPDATE sessions SET step_up_at = NULL, mfa_verified_at = now() - interval '1 hour' WHERE user_id = %s",
              (actor.user_id,))


async def approve(approver: Any, request_id: str, *, version: int = 1) -> dict[str, Any]:
    await approver.step_up()
    return await approver.ok("post", f"/approvals/{request_id}/decide", {"decision": "approve", "version": version})


async def set_bank(maker: Any, employee_id: str, account: str, *, approver: Any = None, ifsc: str = "HDFC0001234") -> dict[str, Any]:
    """Bank details always travel through the approval engine (immediate in a solo workspace)."""
    await maker.step_up()
    change = await maker.ok("post", f"/payroll/employees/{employee_id}/bank-change",
                            {"account_number": account, "ifsc": ifsc, "bank_name": "HDFC Bank"}, status=201)
    if change["approval_status"] == "pending" and approver is not None:
        await approve(approver, change["approval_request_id"])
    return change


async def cost_center(world: Any, actor: Any, code: str = "ENG") -> str:
    return str(world.sql(
        "INSERT INTO org_nodes (org_id, entity_id, kind, code, name) "
        "SELECT %s, id, 'cost_center', %s, %s FROM entities WHERE org_id = %s AND is_default RETURNING id",
        (actor.org_id, code, f"{code} cost centre", actor.org_id))[0][0])


async def journal_lines(actor: Any, entry_id: str) -> dict[str, Any]:
    entry = await actor.ok("get", f"/ledger/journals/{entry_id}")
    keys = {a["id"]: a["system_key"] for a in (await actor.ok("get", "/ledger/accounts"))["items"]}
    by_account: dict[str, int] = {}
    for line in entry["lines"]:
        key = keys[line["account_id"]]
        by_account[key] = by_account.get(key, 0) + line["debit_minor"] - line["credit_minor"]
    entry["by_account"] = by_account          # debit positive, credit negative
    return entry
