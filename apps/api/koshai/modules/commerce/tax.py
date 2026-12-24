"""GST and TDS arithmetic for commerce documents.

Every rate, split, threshold and applicability test in this file is read from
``koshai.core.statutory`` for the document date (and state where relevant). There is no
fallback constant: if a rule is not on file the lookup raises ``RuleMissing`` and the
document is refused. Each result carries ``rule.citation()`` so the UI can show the source
and its verification status ("unverified — confirm with your CA").

All arithmetic is integer paise via ``koshai.core.money``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Any

from koshai.core import statutory
from koshai.core.db import Tx
from koshai.core.errors import Invalid
from koshai.core.money import allocate, round_half_up, round_to_rupee
from koshai.core.statutory import Rule, RuleMissing

GST_TAXES = ("cgst", "sgst", "igst")


def line_amount(quantity_milli: int, rate_minor: int) -> int:
    """quantity (thousandths) × unit rate, half-up to the paisa."""
    return round_half_up(Decimal(quantity_milli) * rate_minor / 1000)


def spread_discount(discount_minor: int, amounts: list[int]) -> list[int]:
    """Split a document-level discount across lines in proportion to their amounts; parts sum exactly."""
    if discount_minor == 0:
        return [0] * len(amounts)
    total = sum(amounts)
    if discount_minor > total:
        raise Invalid("The discount is larger than the document.", code="discount_too_large")
    return allocate(discount_minor, amounts)


# ---------------------------------------------------------------------------------------
# GST
# ---------------------------------------------------------------------------------------
@dataclass(slots=True)
class GstContext:
    """Everything needed to tax the lines of one document, resolved once from statutory rules."""

    supply_type: str                       # intra_state | inter_state | import | export | none
    components: list[tuple[str, int]]      # [(tax, share_bps)] — empty when no tax is charged
    allowed_rates: frozenset[int]
    citations: list[dict[str, Any]] = field(default_factory=list)

    def tax_line(self, taxable_minor: int, rate_bps: int) -> dict[str, int]:
        out = dict.fromkeys(GST_TAXES, 0)
        if rate_bps == 0 or not self.components:
            return out
        for tax, share_bps in self.components:
            # Each component is computed from its own rate (CGST 9% and SGST 9%, not 18% halved), so the
            # two halves are always equal, as the law requires.
            out[tax] += round_half_up(Decimal(taxable_minor) * rate_bps * share_bps / Decimal(10_000 * 10_000))
        return out


async def allowed_rates(tx: Tx, on: date) -> tuple[frozenset[int], Rule]:
    rule = await statutory.get(tx, "gst.rate_slabs", on=on)
    rates = rule.get("rates_bps")
    if not isinstance(rates, list) or not all(isinstance(r, int) and not isinstance(r, bool) for r in rates):
        raise RuleMissing("Statutory rule gst.rate_slabs has no usable 'rates_bps' list.")
    return frozenset(rates), rule


async def split_rule(tx: Tx, on: date, supply_type: str, state: str | None) -> tuple[list[tuple[str, int]], Rule]:
    rule = await statutory.get(tx, "gst.tax_split", on=on, key=supply_type, state=state)
    raw = rule.get("components")
    components: list[tuple[str, int]] = []
    if isinstance(raw, list):
        for item in raw:
            tax, share = (item or {}).get("tax"), (item or {}).get("share_bps")
            if tax in GST_TAXES and isinstance(share, int) and not isinstance(share, bool) and share > 0:
                components.append((tax, share))
    if not components or sum(share for _, share in components) != 10_000:
        raise RuleMissing(f"Statutory rule gst.tax_split [{supply_type}] does not describe a complete split.")
    return components, rule


def supply_type_for(*, supplier_state: str | None, place_of_supply: str | None, cross_border: str | None) -> str | None:
    """'import' / 'export' for cross-border supplies, otherwise intra- vs inter-state; None if a state is unknown."""
    if cross_border:
        return cross_border
    if not supplier_state or not place_of_supply:
        return None
    return "intra_state" if supplier_state == place_of_supply else "inter_state"


async def gst_context(tx: Tx, *, on: date, supply_type: str | None, rates_bps: set[int], state: str | None,
                      charge_tax: bool) -> GstContext:
    """Resolve slabs and split for a document. ``charge_tax=False`` (unregistered supplier without reverse
    charge, zero-rated export) returns a context that taxes nothing."""
    slabs, slab_rule = await allowed_rates(tx, on)
    off_slab = sorted(r for r in rates_bps if r not in slabs)
    if off_slab:
        raise Invalid(
            "GST rate(s) " + ", ".join(f"{Decimal(r) / 100}%" for r in off_slab) + f" are not on file for {on.isoformat()}.",
            code="gst_rate_not_on_file",
            details={"rates_bps": off_slab, "allowed_bps": sorted(slabs), "rule": slab_rule.citation()})
    citations = [slab_rule.citation()]
    taxed = charge_tax and any(r > 0 for r in rates_bps)
    if not taxed:
        return GstContext(supply_type or "none", [], slabs, citations)
    if supply_type is None:
        raise Invalid("The state of supply is needed to decide between CGST+SGST and IGST. "
                      "Set the party's state or the place of supply.", code="place_of_supply_required")
    components, rule = await split_rule(tx, on, supply_type, state)
    citations.append(rule.citation())
    return GstContext(supply_type, components, slabs, citations)


@dataclass(slots=True)
class ReverseCharge:
    applies: bool
    category: str
    citation: dict[str, Any]
    description: str | None = None


async def reverse_charge(tx: Tx, *, on: date, category: str, vendor_registration: str,
                         state: str | None) -> ReverseCharge:
    """Does the recipient owe the GST on this purchase? Decided only by the rule on file for ``category``."""
    rule = await statutory.get(tx, "gst.reverse_charge", on=on, key=category, state=state)
    applies = rule.get("applies")
    supplier = rule.get("supplier")
    if not isinstance(applies, bool) or supplier not in ("any", "unregistered", "overseas"):
        raise RuleMissing(f"Statutory rule gst.reverse_charge [{category}] is incomplete (applies / supplier).")
    if applies and supplier == "unregistered" and vendor_registration not in ("unregistered", "composition"):
        applies = False
    if applies and supplier == "overseas" and vendor_registration != "overseas":
        applies = False
    return ReverseCharge(applies, category, rule.citation(), rule.get("description"))


async def export_treatment(tx: Tx, *, on: date) -> tuple[bool, str, Rule]:
    """(lut_required_for_zero_rating, treatment_without_lut, rule)."""
    rule = await statutory.get(tx, "gst.zero_rating", on=on, key="export")
    requires, without = rule.get("requires_lut"), rule.get("without_lut")
    if not isinstance(requires, bool) or without not in ("igst_payable",):
        raise RuleMissing("Statutory rule gst.zero_rating [export] is incomplete (requires_lut / without_lut).")
    return requires, without, rule


async def threshold(tx: Tx, code: str, *, on: date, key: str = "", state: str | None = None) -> tuple[int, Rule]:
    rule = await statutory.get(tx, code, on=on, key=key, state=state)
    return rule.int("aggregate_turnover_minor"), rule


# ---------------------------------------------------------------------------------------
# TDS on vendor bills
# ---------------------------------------------------------------------------------------
@dataclass(slots=True)
class TdsResult:
    key: str | None = None
    applicable: bool = False
    rate_bps: int = 0
    base_minor: int = 0
    tds_minor: int = 0
    detail: dict[str, Any] = field(default_factory=dict)


def tds_period(on: date, period: str, year_start_month: int) -> tuple[date, date]:
    """The window over which payments to one vendor are aggregated for the threshold test."""
    if period == "month":
        start = on.replace(day=1)
        end = date(on.year + (on.month == 12), on.month % 12 + 1, 1)
    elif period == "financial_year":
        start = date(on.year - (1 if on.month < year_start_month else 0), year_start_month, 1)
        end = date(start.year + 1, year_start_month, 1)
    else:
        raise RuleMissing(f"Unknown TDS aggregation period '{period}' in the statutory rule.")
    return start, end


def _opt_int(rule: Rule, name: str) -> int | None:
    value = rule.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise RuleMissing(f"Statutory rule {rule.code} [{rule.key}] has an invalid '{name}'.")
    return value


async def tds_for_bill(tx: Tx, *, key: str | None, on: date, vendor: dict[str, Any], taxable_minor: int,
                       total_minor: int, exclude_bill_id: uuid.UUID | None) -> TdsResult:
    """TDS to withhold from one bill, given what has already been billed by the vendor in the period.

    * below both thresholds                    -> nothing;
    * this bill alone above the single limit   -> rate × this bill;
    * aggregate above the period limit         -> per the rule's ``on_crossing``:
        cumulative  : rate × everything billed in the period, less TDS already determined
        prospective : rate × this bill
        excess_only : rate × the part of the aggregate above the limit not yet taxed
    """
    if not key:
        return TdsResult()
    rule = await statutory.get(tx, "tds.section", on=on, key=key, state=vendor.get("state_code"))
    rates = rule.get("rates_bps")
    payee = vendor.get("tds_payee_type") or "other"
    if not isinstance(rates, dict) or not isinstance(rates.get(payee), int) or isinstance(rates.get(payee), bool):
        raise RuleMissing(f"Statutory rule tds.section [{key}] has no rate for payee type '{payee}'.")
    rate_bps: int = rates[payee]
    no_pan_rate = _opt_int(rule, "no_pan_rate_bps")
    pan_missing = not vendor.get("has_pan")
    if pan_missing and no_pan_rate is not None:
        rate_bps = max(rate_bps, no_pan_rate)
    base_kind = rule.get("base")
    if base_kind == "taxable_value":
        base = taxable_minor
    elif base_kind == "gross":
        base = total_minor
    else:
        raise RuleMissing(f"Statutory rule tds.section [{key}] does not say what the deduction is computed on.")
    rounding = rule.get("rounding")
    if rounding not in ("rupee", "paisa"):
        raise RuleMissing(f"Statutory rule tds.section [{key}] does not say how the deduction is rounded.")
    crossing = rule.get("on_crossing")
    if crossing not in ("cumulative", "prospective", "excess_only"):
        raise RuleMissing(f"Statutory rule tds.section [{key}] does not say what happens when the threshold is crossed.")
    single = _opt_int(rule, "single_threshold_minor")
    aggregate = _opt_int(rule, "aggregate_threshold_minor")
    start, end = tds_period(on, str(rule.get("aggregate_period")), rule.int("year_start_month"))

    prior = await tx.fetch_one(
        "SELECT coalesce(sum(tds_base_minor), 0) AS base, coalesce(sum(tds_minor), 0) AS tds FROM bills "
        "WHERE org_id = app.current_org() AND vendor_id = %(v)s AND tds_key = %(k)s "
        "AND status IN ('submitted', 'posted') AND bill_date >= %(s)s AND bill_date < %(e)s "
        "AND id IS DISTINCT FROM %(x)s",
        {"v": vendor["id"], "k": key, "s": start, "e": end, "x": exclude_bill_id})
    assert prior is not None
    prior_base, prior_tds = int(prior["base"]), int(prior["tds"])
    after = prior_base + base

    def rate_on(amount: int) -> int:
        raw = round_half_up(Decimal(amount) * rate_bps / Decimal(10_000))
        return round_to_rupee(raw) if rounding == "rupee" else raw

    over_single = single is not None and base > single
    over_aggregate = aggregate is not None and after > aggregate
    no_thresholds = single is None and aggregate is None
    if over_aggregate:
        assert aggregate is not None
        if crossing == "cumulative":
            tds = max(0, rate_on(after) - prior_tds)
        elif crossing == "excess_only":
            tds = max(0, rate_on(after - aggregate) - prior_tds)
        else:
            tds = rate_on(base)
        reason = "aggregate_threshold_exceeded"
    elif over_single or no_thresholds:
        tds = rate_on(base)
        reason = "single_threshold_exceeded" if over_single else "no_threshold"
    else:
        tds = 0
        reason = "below_threshold"
    capped = tds > total_minor
    tds = min(tds, total_minor)
    detail = {
        "key": key, "section": rule.get("section"), "regime": rule.regime, "payee_type": payee,
        "rate_bps": rate_bps, "pan_missing": pan_missing, "base": base_kind, "base_minor": base,
        "period_start": start.isoformat(), "period_end_exclusive": end.isoformat(),
        "aggregate_before_minor": prior_base, "aggregate_after_minor": after,
        "single_threshold_minor": single, "aggregate_threshold_minor": aggregate, "on_crossing": crossing,
        "tds_already_determined_minor": prior_tds, "tds_minor": tds, "reason": reason,
        "capped_at_bill_total": capped, "rule": rule.citation(),
    }
    return TdsResult(key=key, applicable=tds > 0, rate_bps=rate_bps, base_minor=base, tds_minor=tds, detail=detail)
