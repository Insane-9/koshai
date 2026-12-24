"""Scenario simulator: what a hire, a turnover milestone or a fundraise changes.

* ``hire``      — employer cost from payroll's CTC modeller (``payroll.structures.model_ctc_request``,
                  i.e. the statutory rules in force), times the number of hires; obligations that
                  start once headcount crosses a threshold in the ``compliance.due`` rules.
* ``turnover``  — obligations that start or stop at the new turnover, from the same rules.
* ``fundraise`` — corpus pointers (allotment, FDI reporting) and the runway effect.

Every amount is integer paise; every threshold comes from a statutory rule; nothing is posted.
"""

from __future__ import annotations

import importlib
import uuid
from dataclasses import replace
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Forbidden, Invalid, Unavailable
from koshai.modules.copilot import compliance, corpus
from koshai.modules.copilot.common import (
    ADVISORY_NOTICE,
    DISCLAIMER,
    entity_profile,
    resolve_entity,
    today_ist,
)

MAX_MINOR = 10**15


class PayLine(BaseModel):
    code: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_]{1,31}$")
    label: str | None = Field(default=None, max_length=120)
    monthly_minor: int = Field(ge=0, le=MAX_MINOR)
    is_wage: bool | None = None


class HireIn(BaseModel):
    count: int = Field(ge=1, le=1000)
    monthly_gross_minor: int | None = Field(default=None, gt=0, le=MAX_MINOR)
    lines: list[PayLine] | None = Field(default=None, min_length=1, max_length=40)
    state: str | None = Field(default=None, pattern=r"^[A-Za-z]{2}$")
    employment_type: Literal["permanent", "fixed_term", "contract", "intern"] = "permanent"

    @model_validator(mode="after")
    def _one_basis(self) -> HireIn:
        if (self.monthly_gross_minor is None) == (self.lines is None):
            raise ValueError("give either monthly_gross_minor or lines")
        return self


class FundraiseIn(BaseModel):
    amount_minor: int = Field(gt=0, le=MAX_MINOR)
    foreign_investors: bool = False


class SimulateIn(BaseModel):
    kind: Literal["hire", "turnover", "fundraise"]
    as_of: date | None = None
    entity_id: uuid.UUID | None = None
    hire: HireIn | None = None
    annual_turnover_minor: int | None = Field(default=None, ge=0, le=MAX_MINOR)
    fundraise: FundraiseIn | None = None

    @model_validator(mode="after")
    def _matching_input(self) -> SimulateIn:
        needed = {"hire": self.hire, "turnover": self.annual_turnover_minor, "fundraise": self.fundraise}[self.kind]
        if needed is None:
            raise ValueError(f"'{self.kind}' needs its own input block")
        return self


def _diff(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    b = {o["rule_key"]: o for o in before}
    a = {o["rule_key"]: o for o in after}
    return {"starts": [a[k] for k in sorted(a.keys() - b.keys())], "stops": [b[k] for k in sorted(b.keys() - a.keys())]}


async def _citations(tx: Tx, topics: list[str], on: date, state: str | None) -> list[dict[str, Any]]:
    out = []
    for topic in topics:
        cite = await corpus.cite_topic(tx, topic, on=on, state=state)
        if cite:
            out.append(cite)
    return out


async def _runway(tx: Tx, p: Principal, entity_id: uuid.UUID | None, as_of: date, **change: int) -> dict[str, Any] | None:
    try:
        fpa = importlib.import_module("koshai.modules.accounting.fpa")
    except ImportError:  # pragma: no cover
        return None
    try:
        result = await fpa.scenario(tx, p, change=fpa.Scenario(**change), months=12, as_of=as_of, entity_id=entity_id,
                                    revenue_growth_bps=0)
    except AppError:
        return None
    return {k: result[k] for k in ("baseline", "scenario", "delta") if k in result} or result


async def _hire(tx: Tx, p: Principal, body: HireIn, *, on: date, state: str) -> dict[str, Any]:
    try:
        schemas = importlib.import_module("koshai.modules.payroll.schemas")
        structures = importlib.import_module("koshai.modules.payroll.structures")
    except ImportError as exc:  # pragma: no cover
        raise Unavailable("Payroll is not installed, so employer cost cannot be modelled.") from exc
    if body.lines is not None:
        lines = [{"code": ln.code, "label": ln.label or ln.code.title(), "monthly_minor": ln.monthly_minor,
                  "is_wage": ln.is_wage if ln.is_wage is not None else ln.code.upper() in ("BASIC", "DA")}
                 for ln in body.lines]
    else:
        assert body.monthly_gross_minor is not None
        lines = [{"code": "BASIC", "label": "Basic", "monthly_minor": body.monthly_gross_minor, "is_wage": True}]
    request = schemas.CtcModelIn(lines=lines, on=on, state=state, employment_type=body.employment_type)
    model = await structures.model_ctc_request(tx, p, request)
    month, year = model["month"], model["annual"]
    n = body.count
    return {
        "per_employee": {"monthly_gross_minor": month["gross_minor"],
                         "monthly_employer_statutory_minor": month["employer_statutory_cost"]["total_minor"],
                         "monthly_cost_to_company_minor": month["cost_to_company_minor"],
                         "monthly_net_pay_minor": month["net_minor"],
                         "annual_cost_to_company_minor": year["cost_to_company_minor"]},
        "total": {"count": n, "monthly_gross_minor": month["gross_minor"] * n,
                  "monthly_employer_statutory_minor": month["employer_statutory_cost"]["total_minor"] * n,
                  "monthly_cost_to_company_minor": month["cost_to_company_minor"] * n,
                  "annual_cost_to_company_minor": year["cost_to_company_minor"] * n},
        "employer_statutory_breakdown": month["employer_statutory_cost"],
        "rule_citations": model.get("citations", []), "unverified_rules": model.get("unverified_rules", []),
        "warnings": model.get("warnings", []), "esi": model.get("esi"),
    }


async def simulate(tx: Tx, p: Principal, body: SimulateIn) -> dict[str, Any]:
    as_of = body.as_of or today_ist()
    entity_id = await resolve_entity(tx, p, body.entity_id)
    entity = await entity_profile(tx, entity_id)
    facts = await compliance.load_facts(tx, entity_id, as_of)
    rules = await compliance.load_rules(tx, facts.state)
    before = compliance.obligations(rules, facts, as_of)
    out: dict[str, Any] = {"kind": body.kind, "as_of": as_of, "entity_id": entity_id, "facts_before": facts.public()}
    checklist: list[str] = []

    if body.kind == "hire":
        assert body.hire is not None
        state = (body.hire.state or entity.get("state_code") or "").upper()
        if not state:
            raise Invalid("Give the State the new hires will work in.", code="state_required")
        if not p.can("payroll.read"):
            raise Forbidden("Modelling employer cost needs payroll access.", code="payroll_access_required")
        cost = await _hire(tx, p, body.hire, on=as_of, state=state)
        after_facts = replace(facts, headcount=facts.headcount + body.hire.count)
        out["cost"] = cost
        out["headcount"] = {"before": facts.headcount, "after": after_facts.headcount, "source": facts.headcount_source}
        out["runway"] = await _runway(tx, p, entity_id, as_of,
                                      extra_monthly_cost_minor=cost["total"]["monthly_cost_to_company_minor"])
        topics = ["epf", "esi", "gratuity", "professional_tax", "wages_definition"]
        checklist.append("Confirm each hire's wage structure against the wages definition before issuing offer letters.")
    elif body.kind == "turnover":
        assert body.annual_turnover_minor is not None
        after_facts = replace(facts, annual_turnover_minor=body.annual_turnover_minor, turnover_source="scenario")
        out["turnover"] = {"before_minor": facts.annual_turnover_minor, "after_minor": body.annual_turnover_minor,
                           "source": facts.turnover_source}
        topics = ["gst.registration", "income_tax_return", "small_company", "presumptive_taxation", "gst.einvoice"]
        checklist.append("Confirm how 'turnover' is measured for each threshold (aggregate turnover for GST, "
                         "gross receipts for income tax) — they are not the same number.")
    else:
        assert body.fundraise is not None
        after_facts = facts
        out["fundraise"] = body.fundraise.model_dump()
        out["runway"] = await _runway(tx, p, entity_id, as_of, one_off_cash_minor=body.fundraise.amount_minor)
        topics = ["equity_fundraise"] + (["fdi"] if body.fundraise.foreign_investors else [])
        checklist += ["Board and shareholder approvals, valuation report and allotment filings must precede or "
                      "follow the allotment within the prescribed time — confirm with your CS/CA."]
        if body.fundraise.foreign_investors:
            checklist.append("Foreign investment needs pricing, sectoral-cap and reporting checks with your AD bank.")
    after = compliance.obligations(rules, after_facts, as_of)
    out["obligations"] = {"before": before, "after": after, **_diff(before, after)}
    out["citations"] = await _citations(tx, topics, as_of, facts.state)
    checklist.append("Every rule and provision used here is unverified — confirm with your CA before acting.")
    out["ca_checklist"] = checklist
    out["disclaimer"] = f"{DISCLAIMER} {ADVISORY_NOTICE}"
    await tx.audit("copilot.scenario_simulated", "copilot_scenario", None, {"kind": body.kind})
    return out
