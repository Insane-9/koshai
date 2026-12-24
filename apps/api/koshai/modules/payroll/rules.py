"""Loads effective-dated statutory rules into the engine's :class:`RuleSet`.

This is the ONLY place payroll obtains a rate, slab, ceiling, threshold or due date, and it does
so through :mod:`koshai.core.statutory`. A rule that is not on file raises ``RuleMissing``; the
computation stops there.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from koshai.core import statutory
from koshai.core.db import Tx
from koshai.modules.payroll.engine.base import RuleSet, RuleView

WAGES = "wages.definition"
EPF = "epf.contribution"
ESI = "esi.contribution"
PT = "pt.slabs"
LWF = "lwf.contribution"
GRATUITY = "gratuity.rules"
TDS_SLABS = "tds.salary.slabs"
TDS_ELECTION = "tds.salary.regime_election"
TDS_DEPOSIT = "tds.salary.deposit"
TDS_EXEMPTION = "tds.salary.exemption"
OVERTIME = "overtime.rate"
MINIMUM_WAGE = "minimum_wage.reference"

PAYROLL_RULE_CODES = (WAGES, EPF, ESI, PT, LWF, GRATUITY, TDS_SLABS, TDS_ELECTION, TDS_DEPOSIT, TDS_EXEMPTION,
                      OVERTIME, MINIMUM_WAGE)


class RuleLoader:
    """Per-transaction cache of rule lookups, annotated with this workspace's CA attestations."""

    def __init__(self, tx: Tx) -> None:
        self.tx = tx
        self._cache: dict[tuple[str, str, str | None, date], RuleView] = {}
        self._attested: dict[str, str] | None = None

    async def attestations(self) -> dict[str, str]:
        if self._attested is None:
            rows = await self.tx.fetch_all(
                "SELECT DISTINCT ON (rule_id) rule_id, status FROM statutory_attestations "
                "WHERE org_id = app.current_org() ORDER BY rule_id, attested_at DESC, id DESC")
            self._attested = {str(r["rule_id"]): r["status"] for r in rows}
        return self._attested

    async def view(self, code: str, *, on: date, key: str = "", state: str | None = None) -> RuleView:
        cache_key = (code, key, state, on)
        hit = self._cache.get(cache_key)
        if hit is None:
            rule = await statutory.get(self.tx, code, on=on, key=key, state=state)
            hit = RuleView.from_rule(rule, (await self.attestations()).get(str(rule.id)))
            self._cache[cache_key] = hit
        return hit

    async def default_tax_option(self, on: date) -> str:
        return str((await self.view(TDS_ELECTION, on=on)).req("default_option"))

    async def rule_set(self, *, on: date, state: str | None, tax_option: str, pf: bool = True, esi: bool = True,
                       pt: bool = True, lwf: bool = True, overtime: bool = False, settlement: bool = False,
                       leave_exemption: bool = False) -> RuleSet:
        """Rules needed for one employee on ``on``. Only what applies to the employee is required,
        so an inapplicable levy can never block a payslip — and an applicable one always can."""
        rules: dict[str, RuleView] = {
            "wages": await self.view(WAGES, on=on),
            "gratuity": await self.view(GRATUITY, on=on),
            "tds": await self.view(TDS_SLABS, on=on, key=tax_option),
        }
        if pf:
            rules["epf"] = await self.view(EPF, on=on)
        if esi:
            rules["esi"] = await self.view(ESI, on=on)
        if pt:
            rules["pt"] = await self.view(PT, on=on, state=state)
        if lwf:
            rules["lwf"] = await self.view(LWF, on=on, state=state)
        if overtime:
            rules["overtime"] = await self.view(OVERTIME, on=on)
        if settlement:
            rules["minimum_wage"] = await self.view(MINIMUM_WAGE, on=on, state=state)
            rules["exempt_gratuity"] = await self.view(TDS_EXEMPTION, on=on, key="gratuity")
            if leave_exemption:
                rules["exempt_leave"] = await self.view(TDS_EXEMPTION, on=on, key="leave_encashment")
        return RuleSet(on=on, state=state, rules=rules)


async def list_rules(tx: Tx, *, on: date, state: str | None) -> list[dict[str, Any]]:
    """Every payroll rule effective on ``on`` (state rows win over central), with provenance."""
    loader = RuleLoader(tx)
    attested = await loader.attestations()
    out: list[dict[str, Any]] = []
    for code in PAYROLL_RULE_CODES:
        for rule in await statutory.list_effective(tx, code, on=on, state=state):
            if rule.code != code:
                continue
            view = RuleView.from_rule(rule, attested.get(str(rule.id)))
            out.append({**view.citation(), "params": rule.params})
    return out
