"""Compliance calendar built from ``compliance.due`` statutory rules.

Nothing about a due date lives in code: each rule's ``params`` says who it applies to
(``applies``: entity types, required registrations, turnover / headcount thresholds) and when
it falls due (``schedule``: monthly / quarterly / instalments / annual). This module only does
the calendar arithmetic and the matching against the workspace's facts.

Facts come from the compliance profile (what the owner told us) and, where that is blank, from
the books (entity type, State and GSTIN of the entity, revenue of the last financial year,
active employees). A rule whose applicability depends on a fact nobody has given us is still
shown, marked ``to_confirm`` with the reason — never silently dropped, never silently assumed.

The version of a rule used for an occurrence is the one in force at the start of the period it
covers, so FY 2025-26 obligations come from Income-tax Act, 1961 rules and FY 2026-27 ones from
the Income-tax Act, 2025 rules.
"""

from __future__ import annotations

import calendar as _cal
import re
import uuid
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

from pydantic import BaseModel, Field

from koshai.core import statutory
from koshai.core.clock import today_ist
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid
from koshai.core.money import format_inr
from koshai.modules.copilot.common import (
    ADVISORY_NOTICE,
    entity_profile,
    fiscal_label,
    india_fy_start,
    table_exists,
)
from koshai.modules.ledger import reports

RULE_CODE = "compliance.due"
LOOKBACK_DAYS = 60          # how far back an unfinished occurrence is still shown as overdue
DEFAULT_HORIZON_DAYS = 180
MAX_HORIZON_DAYS = 400
_FLAGS = ("gst_registered", "gst_filing", "tds_deductor", "pf_registered", "esi_registered", "pt_registered")


@dataclass(slots=True)
class Facts:
    entity_id: uuid.UUID | None
    entity_type: str | None
    state: str | None
    gst_registered: bool | None
    gst_filing: str | None
    tds_deductor: bool | None
    pf_registered: bool | None
    esi_registered: bool | None
    pt_registered: bool | None
    annual_turnover_minor: int
    turnover_source: str
    headcount: int
    headcount_source: str
    sources: dict[str, str] = field(default_factory=dict)

    def public(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in (
            "entity_id", "entity_type", "state", *_FLAGS, "annual_turnover_minor", "turnover_source", "headcount",
            "headcount_source")} | {"sources": self.sources}


class ProfileIn(BaseModel):
    gst_registered: bool | None = None
    gst_filing: str | None = Field(default=None, pattern=r"^(monthly|qrmp|composition)$")
    tds_deductor: bool | None = None
    pf_registered: bool | None = None
    esi_registered: bool | None = None
    pt_registered: bool | None = None
    annual_turnover_minor: int | None = Field(default=None, ge=0, le=10**17)
    headcount: int | None = Field(default=None, ge=0, le=10_000_000)


class CompletionIn(BaseModel):
    occurrence_key: str = Field(min_length=3, max_length=200)
    due_date: date
    completed_on: date
    evidence_note: str = Field(min_length=3, max_length=2000)
    reference: str | None = Field(default=None, max_length=120)


# --- facts ---------------------------------------------------------------------------------------


async def get_profile(tx: Tx) -> dict[str, Any] | None:
    return await tx.fetch_one("SELECT * FROM compliance_profiles WHERE org_id = app.current_org()")


async def put_profile(tx: Tx, p: Principal, body: ProfileIn) -> dict[str, Any]:
    row = await tx.fetch_one(
        "INSERT INTO compliance_profiles (org_id, gst_registered, gst_filing, tds_deductor, pf_registered, esi_registered, "
        " pt_registered, annual_turnover_minor, headcount, updated_by) VALUES (app.current_org(), %(gst_registered)s, "
        " %(gst_filing)s, %(tds_deductor)s, %(pf_registered)s, %(esi_registered)s, %(pt_registered)s, "
        " %(annual_turnover_minor)s, %(headcount)s, %(u)s) "
        "ON CONFLICT (org_id) DO UPDATE SET gst_registered = EXCLUDED.gst_registered, gst_filing = EXCLUDED.gst_filing, "
        " tds_deductor = EXCLUDED.tds_deductor, pf_registered = EXCLUDED.pf_registered, "
        " esi_registered = EXCLUDED.esi_registered, pt_registered = EXCLUDED.pt_registered, "
        " annual_turnover_minor = EXCLUDED.annual_turnover_minor, headcount = EXCLUDED.headcount, "
        " updated_by = EXCLUDED.updated_by, updated_at = now() RETURNING *",
        {**body.model_dump(), "u": p.user_id})
    assert row is not None
    await tx.audit("copilot.compliance_profile_updated", "compliance_profile", None, body.model_dump())
    return row


async def load_facts(tx: Tx, entity_id: uuid.UUID | None, as_of: date) -> Facts:
    entity = await entity_profile(tx, entity_id)
    profile = await get_profile(tx) or {}
    sources: dict[str, str] = {}

    def pick(name: str, derived: Any, how: str) -> Any:
        if profile.get(name) is not None:
            sources[name] = "profile"
            return profile[name]
        if derived is not None:
            sources[name] = how
        return derived

    gst = pick("gst_registered", True if entity.get("gstin") else None, "entity_gstin")
    tds_used = await tx.fetch_val(
        "SELECT EXISTS (SELECT 1 FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND a.system_key IN ('tds_payable', 'tds_salary_payable') AND l.credit_minor > 0 "
        "AND l.entry_date <= %(d)s)", {"d": as_of})
    tds = pick("tds_deductor", True if tds_used else None, "ledger_tds_payable")
    fy = india_fy_start(as_of)
    if profile.get("annual_turnover_minor") is not None:
        turnover, t_source = int(profile["annual_turnover_minor"]), "profile"
    else:
        last = await reports.profit_and_loss(tx, date_from=date(fy.year - 1, 4, 1), date_to=fy - timedelta(days=1),
                                             entity_id=entity_id)
        turnover = int(last["summary"]["revenue_minor"])
        t_source = f"ledger revenue {fiscal_label(date(fy.year - 1, 4, 1))}"
        if turnover == 0:
            current = await reports.profit_and_loss(tx, date_from=fy, date_to=as_of, entity_id=entity_id)
            turnover = int(current["summary"]["revenue_minor"])
            t_source = f"ledger revenue {fiscal_label(fy)} to date"
    if profile.get("headcount") is not None:
        headcount, h_source = int(profile["headcount"]), "profile"
    elif await table_exists(tx, "employees"):
        headcount = int(await tx.fetch_val(
            "SELECT count(*) FROM employees WHERE org_id = app.current_org() AND joining_date <= %(d)s "
            "AND (exit_date IS NULL OR exit_date >= %(d)s) AND (%(e)s::uuid IS NULL OR entity_id = %(e)s)",
            {"d": as_of, "e": entity_id}) or 0)
        h_source = "active employees"
    else:
        headcount, h_source = 0, "unknown"
    return Facts(
        entity_id=entity.get("id"), entity_type=entity.get("entity_type"), state=entity.get("state_code"),
        gst_registered=gst, gst_filing=pick("gst_filing", None, ""), tds_deductor=tds,
        pf_registered=pick("pf_registered", None, ""), esi_registered=pick("esi_registered", None, ""),
        pt_registered=pick("pt_registered", None, ""), annual_turnover_minor=turnover, turnover_source=t_source,
        headcount=headcount, headcount_source=h_source, sources=sources)


# --- applicability -------------------------------------------------------------------------------


def applicability(applies: dict[str, Any], facts: Facts) -> tuple[str, list[str]]:
    """``('applies' | 'to_confirm' | 'no', reasons)`` for a rule's ``applies`` block."""
    reasons: list[str] = []
    status = "applies"
    types = applies.get("entity_types")
    if types:
        if facts.entity_type is None:
            status, reasons = "to_confirm", [*reasons, "Entity type is not known."]
        elif facts.entity_type not in types:
            return "no", [f"Not for {facts.entity_type}."]
    for flag, wanted in (applies.get("requires") or {}).items():
        have = getattr(facts, flag, None)
        options = wanted if isinstance(wanted, list) else [wanted]
        if have is None:
            if flag == "gst_filing" and "monthly" not in options:
                return "no", ["GST filing frequency not set; only the monthly variant is shown."]
            status = "to_confirm"
            reasons.append("Assumes monthly GST filing — set your filing frequency in the compliance profile."
                           if flag == "gst_filing" else f"Confirm whether '{flag.replace('_', ' ')}' applies to you.")
        elif have not in options:
            return "no", [f"{flag} is {have}."]
    if "min_turnover_minor" in applies and not facts.annual_turnover_minor > int(applies["min_turnover_minor"]):
        return "no", ["Turnover is at or below the threshold in the rule."]
    if "max_turnover_minor" in applies and facts.annual_turnover_minor > int(applies["max_turnover_minor"]):
        return "no", ["Turnover is above the threshold in the rule."]
    if "min_headcount" in applies:
        flag = applies.get("or_flag")
        flagged = bool(flag and getattr(facts, flag, None))
        if not (facts.headcount >= int(applies["min_headcount"]) or flagged):
            return "no", ["Headcount is below the coverage threshold in the rule."]
    return status, reasons


# --- schedule arithmetic -------------------------------------------------------------------------


def _month_add(d: date, months: int) -> date:
    index = d.year * 12 + d.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)


def _on(year: int, month: int, day: int) -> date:
    return date(year, month, min(day, _cal.monthrange(year, month)[1]))


def _fy_label_of(d: date) -> str:
    return fiscal_label(india_fy_start(d))


def occurrences(schedule: dict[str, Any], start: date, end: date) -> list[tuple[date, date, str, str]]:
    """``(anchor, due, period_code, period_label)`` for each period whose due date is in [start, end]."""
    kind = schedule.get("type")
    out: list[tuple[date, date, str, str]] = []
    if kind == "monthly":
        period = _month_add(date(start.year, start.month, 1), -4)
        while period <= end:
            if period.month not in schedule.get("skip_period_months", []):
                spec = (schedule.get("overrides") or {}).get(str(period.month), {})
                target = _month_add(period, int(spec.get("month_offset", schedule.get("month_offset", 1))))
                due = _on(target.year, target.month, int(spec.get("day", schedule["day"])))
                out.append((period, due, f"{period:%Y-%m}", f"{period:%b %Y}"))
            period = _month_add(period, 1)
    elif kind == "quarterly":
        q_start = _month_add(india_fy_start(start), -3)
        while q_start <= end:
            q_end = _month_add(q_start, 2)
            by_end = schedule.get("by_quarter_end_month")
            if by_end:
                spec = by_end.get(str(q_end.month))
                if spec is None:
                    q_start = _month_add(q_start, 3)
                    continue
                year = q_end.year if int(spec["month"]) > q_end.month else q_end.year + 1
                due = _on(year, int(spec["month"]), int(spec["day"]))
            else:
                target = _month_add(q_end, int(schedule.get("month_offset", 1)))
                due = _on(target.year, target.month, int(schedule["day"]))
            quarter = (q_start.month - 4) % 12 // 3 + 1
            out.append((q_start, due, f"{india_fy_start(q_start).year}-Q{quarter}",
                        f"Q{quarter} {_fy_label_of(q_start)} ({q_start:%b}–{q_end:%b %Y})"))
            q_start = _month_add(q_start, 3)
    elif kind in ("instalments", "annual"):
        fy = date(india_fy_start(start).year - 2, 4, 1)
        while fy <= end:
            label = fiscal_label(fy)
            if kind == "instalments":
                for idx, inst in enumerate(schedule.get("instalments", [])):
                    month = int(inst["month"])
                    due = _on(fy.year if month >= 4 else fy.year + 1, month, int(inst["day"]))
                    out.append((fy, due, f"{fy.year}-i{idx + 1}", f"{inst.get('label', f'Instalment {idx + 1}')}, {label}"))
            else:
                month = int(schedule["month"])
                year = fy.year + 1 + int(schedule.get("year_offset", 0)) + (1 if month <= 3 else 0)
                out.append((fy, _on(year, month, int(schedule["day"])), f"{fy.year}", label))
            fy = date(fy.year + 1, 4, 1)
    return [o for o in out if start <= o[1] <= end]


# --- rules ---------------------------------------------------------------------------------------


async def load_rules(tx: Tx, state: str | None) -> dict[str, list[statutory.Rule]]:
    jurisdictions = ["IN"] + ([f"IN-{state.upper()}"] if state else [])
    rows = await tx.fetch_all(
        "SELECT id, code, key, jurisdiction, effective_from, effective_to, regime, title, params, source_ref, source_url, "
        "verification_status FROM statutory_rules WHERE code = %(c)s AND jurisdiction = ANY(%(j)s) "
        "AND verification_status <> 'superseded' ORDER BY key, (jurisdiction <> 'IN') DESC, effective_from DESC",
        {"c": RULE_CODE, "j": jurisdictions})
    rules: dict[str, list[statutory.Rule]] = {}
    for r in rows:
        rules.setdefault(r["key"], []).append(statutory.Rule(**{k: r[k] for k in statutory.Rule.__slots__}))
    return rules


def _version_on(versions: list[statutory.Rule], on: date) -> statutory.Rule | None:
    for rule in versions:  # state-specific first, newest first
        if rule.effective_from <= on and (rule.effective_to is None or rule.effective_to >= on):
            return rule
    return None


_DEADLINE = re.compile(r"\b(?:due|deadline|last\s+da(?:te|y)|when|by\s+which|what\s+date|which\s+date|kab|kis\s+din|कब)\b", re.I)
_ALIASES = ((r"\be?pf\b|provident", "pf"), (r"\besic?\b", "esi"), (r"gstr\W*1\b", "gstr1"), (r"gstr\W*3\s*b", "gstr3b"),
            (r"gstr\W*9\b", "gstr9"), (r"pmt\W*0?6", "pmt06"), (r"cmp\W*0?8", "cmp08"), (r"aoc\W*4", "aoc4"),
            (r"mgt\W*7a?", "mgt7"), (r"dpt\W*3", "dpt3"), (r"income\W*tax\s+return|\bitr\b", "itr"),
            (r"tax\s+deducted\s+at\s+source|\btds\b", "tds"), (r"advance\s+tax", "advance"), (r"tax\s+audit", "audit"),
            (r"form\s*11\b", "form11"), (r"form\s*8\b", "form8"))
_DEPOSIT = re.compile(r"\b(?:deposit\w*|pay\w*|remit\w*|challan)\b", re.I)
_STATEMENT = re.compile(r"\b(?:return\w*|statement\w*|fil(?:e|ing)|24q|26q|27q)\b", re.I)


async def deadlines(tx: Tx, question: str, *, state: str | None, on: date) -> list[dict[str, Any]]:
    """The due-date rules a "when is ... due?" question names, in force on ``on``, with the next date. No model."""
    if not _DEADLINE.search(question):
        return []
    named = {token for pattern, token in _ALIASES if re.search(pattern, question, re.I)}
    if not named & {"gstr1", "gstr3b", "gstr9", "pmt06", "cmp08"} and re.search(r"\bgst\b|जीएसटी", question, re.I):
        named |= {"gstr1", "gstr3b"}      # plain "GST": the two everyone files
    if not named:
        return []
    out = []
    for key, versions in sorted((await load_rules(tx, state)).items()):
        words = set(key.split("_"))
        rule = _version_on(versions, on)
        if rule is None or not words & named or ("audit" in words and "audit" not in named):
            continue
        # "Deposit" and "return" are different dates for the same tax; when only one is asked about, give that one.
        deposit, statement = bool(_DEPOSIT.search(question)), bool(_STATEMENT.search(question))
        if deposit != statement and (("return" in words and deposit) or ("deposit" in words and statement)):
            continue
        schedule = rule.params.get("schedule")
        upcoming = sorted(o[1:] for o in occurrences(schedule, on, on + timedelta(days=400))) if schedule else []
        out.append({"title": rule.title, "rule": str(rule.params.get("basis") or ""), "status": rule.verification_status,
                    "source_ref": rule.source_ref,
                    "next": f"{upcoming[0][0]:%d %b %Y} ({upcoming[0][2]})" if upcoming else None})
    return out[:4]


_TDS = re.compile(r"\b(?:tds|tax\s+deducted|deduct\w*)\b|टीडीएस", re.I)
_PAID_FOR = ((r"\b(?:machine\w*|equipment|plant)\b", "rent_plant_machinery"), (r"\b(?:rent\w*|kiraya|lease)\b|किराया", "rent_land_building"),
             (r"\b(?:sub-?)?contract(?:or)?s?\b|\bthekedar\b", "contractor"), (r"\b(?:professional\w*|consult\w*|lawyer|advocate|doctor|freelanc\w*)\b", "professional_fees"),
             (r"\btechnical\b", "technical_fees"), (r"\b(?:commission|broker\w*)\b", "commission_brokerage"))
_REGISTER = re.compile(r"\b(?:regist\w*|limit|threshold|gstin|gst\s+number)\b", re.I)


async def limits(tx: Tx, question: str, *, state: str | None, on: date) -> list[dict[str, Any]]:
    """The limit and rate on file for "do I need to register for GST?" and "do I cut TDS on rent?". Same shape as ``deadlines``."""
    wanted: list[tuple[str, str]] = []
    if re.search(r"\bgst\b|जीएसटी", question, re.I) and _REGISTER.search(question):
        wanted += [("gst.registration_threshold", "goods"), ("gst.registration_threshold", "services")]
    if _TDS.search(question):
        wanted += [("tds.section", key) for pattern, key in _PAID_FOR if re.search(pattern, question, re.I)][:1]
    out = []
    for code, key in wanted:
        r = await tx.fetch_one(
            "SELECT title, params, source_ref, verification_status FROM statutory_rules WHERE code = %(c)s AND key = %(k)s AND jurisdiction = ANY(%(j)s) "
            "AND verification_status <> 'superseded' AND effective_from <= %(on)s AND (effective_to IS NULL OR effective_to >= %(on)s) "
            "ORDER BY (jurisdiction <> 'IN') DESC, effective_from DESC LIMIT 1",
            {"c": code, "k": key, "j": ["IN"] + ([f"IN-{state.upper()}"] if state else []), "on": on})
        if r is None:
            continue
        p = r["params"]
        if code == "tds.section":
            person, other = (f"{p['rates_bps'][k] / 100:g}%" for k in ("individual_huf", "other"))
            rate = person if person == other else f"{person} when the payee is an individual or HUF, {other} otherwise"
            over = [f"{format_inr(p['aggregate_threshold_minor'], paise=False)} in a {str(p['aggregate_period']).replace('_', ' ')}"] if p.get("aggregate_threshold_minor") else []
            over += [f"{format_inr(p['single_threshold_minor'], paise=False)} in one payment"] if p.get("single_threshold_minor") else []
            rule = f"Deduct {rate} once payments to one payee are more than {' or '.join(over)}. Some small individual and HUF businesses do not have to deduct"
        else:
            rule = f"Register once turnover in a financial year is more than {format_inr(p['aggregate_turnover_minor'], paise=False)}. Some businesses must register at any turnover"
        out.append({"title": r["title"], "rule": rule, "status": r["verification_status"], "source_ref": r["source_ref"], "next": None})
    return out


def obligations(rules: dict[str, list[statutory.Rule]], facts: Facts, on: date) -> list[dict[str, Any]]:
    """Which rule keys apply on ``on`` (no dates) — used by the scenario simulator."""
    out = []
    for key, versions in sorted(rules.items()):
        rule = _version_on(versions, on)
        if rule is None:
            continue
        status, reasons = applicability(rule.params.get("applies") or {}, facts)
        if status != "no":
            out.append({"rule_key": key, "title": rule.title, "form": rule.params.get("form"),
                        "authority": rule.params.get("authority"), "applicability": status, "reasons": reasons,
                        "basis": rule.params.get("basis"), "citation": rule.citation()})
    return out


async def calendar(tx: Tx, *, as_of: date, entity_id: uuid.UUID | None, horizon_days: int = DEFAULT_HORIZON_DAYS,
                   overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    if not 1 <= horizon_days <= MAX_HORIZON_DAYS:
        raise Invalid(f"horizon_days must be between 1 and {MAX_HORIZON_DAYS}.")
    facts = await load_facts(tx, entity_id, as_of)
    if overrides:
        facts = replace(facts, **overrides)
    rules = await load_rules(tx, facts.state)
    joined = await tx.fetch_val("SELECT (created_at AT TIME ZONE 'Asia/Kolkata')::date FROM organizations WHERE id = app.current_org()")
    done = {r["occurrence_key"]: r for r in await tx.fetch_all(
        "SELECT occurrence_key, completed_on, reference, evidence_note FROM compliance_completions "
        "WHERE org_id = app.current_org()")}
    start, end = as_of - timedelta(days=LOOKBACK_DAYS), as_of + timedelta(days=horizon_days)
    items: list[dict[str, Any]] = []
    not_applicable: dict[str, dict[str, Any]] = {}
    for key, versions in sorted(rules.items()):
        schedules = {(v.params.get("schedule") or {}).get("type") for v in versions}
        if None in schedules:
            continue
        candidates: dict[str, tuple[date, date, str, str]] = {}
        for version in versions:
            for occ in occurrences(version.params["schedule"], start, end):
                candidates.setdefault(occ[2], occ)
        for anchor, _, code, label in sorted(candidates.values(), key=lambda o: o[1]):
            rule = _version_on(versions, anchor)
            if rule is None:
                continue
            own = [o for o in occurrences(rule.params["schedule"], start, end) if o[2] == code]
            if not own:
                continue
            due = own[0][1]
            status, reasons = applicability(rule.params.get("applies") or {}, facts)
            if status == "no":
                not_applicable.setdefault(key, {"rule_key": key, "title": rule.title, "reasons": reasons})
                continue
            occurrence_key = f"{key}:{code}"
            completion = done.get(occurrence_key)
            # A date that passed before this workspace existed was never ours to track: it may well have been filed.
            state = "completed" if completion else "upcoming" if due >= as_of else "overdue" if due >= joined else "earlier"
            if state == "completed" and due < as_of:
                continue
            note = rule.params.get("basis") or ""
            if reasons:
                note = f"{note} {' '.join(reasons)}".strip()
            items.append({
                "key": occurrence_key, "rule_key": key, "title": rule.title, "form": rule.params.get("form"),
                "family": rule.params.get("family"), "period": label, "due_date": due.isoformat(),
                "authority": rule.params.get("authority") or rule.source_ref, "regime": rule.regime,
                "jurisdiction": rule.jurisdiction, "verification_status": rule.verification_status,
                "source_ref": rule.source_ref, "note": note, "applicability": status, "reasons": reasons,
                "status": state, "completion": completion, "citation": rule.citation()})
    items.sort(key=lambda i: (i["due_date"], i["title"]))
    return {"as_of": as_of, "window": {"from": start, "to": end}, "facts": facts.public(), "items": items,
            "total": len(items), "not_applicable": list(not_applicable.values()),
            "advisory_notice": ADVISORY_NOTICE,
            "note": "Dates come from unverified statutory rules on file; extensions notified later are not reflected. "
                    "Confirm each date with your CA."}


async def complete(tx: Tx, p: Principal, body: CompletionIn) -> dict[str, Any]:
    if body.completed_on > today_ist() + timedelta(days=1):
        raise Invalid("The completion date is in the future.")
    row = await tx.fetch_one(
        "INSERT INTO compliance_completions (org_id, occurrence_key, due_date, completed_on, evidence_note, reference, "
        " completed_by) VALUES (app.current_org(), %(k)s, %(d)s, %(c)s, %(n)s, %(r)s, %(u)s) "
        "ON CONFLICT (org_id, occurrence_key) DO NOTHING RETURNING *",
        {"k": body.occurrence_key, "d": body.due_date, "c": body.completed_on, "n": body.evidence_note,
         "r": body.reference, "u": p.user_id})
    if row is None:
        raise Conflict("This filing is already marked as done.", code="already_completed")
    await tx.audit("copilot.compliance_completed", "compliance_completion", row["id"],
                   {"occurrence_key": body.occurrence_key, "due_date": body.due_date.isoformat(),
                    "completed_on": body.completed_on.isoformat()})
    return row
