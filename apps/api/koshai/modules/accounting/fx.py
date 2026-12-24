"""Foreign exchange: reference rates, realised differences on settlement, unrealised revaluation.

Realised and unrealised differences never share an account:

    realised   -> fx_gain_realized  / fx_loss_realized     (cash has moved; permanent)
    unrealised -> fx_gain_unrealized / fx_loss_unrealized  (period-end estimate; reversed next day)

Rates are integers: INR per 1 unit of foreign currency × 10^8 (``rate_e8``). Conversion is
``koshai.core.money.convert`` — half-up to the paisa.

How open foreign balances are tracked
  Every foreign-currency line carries ``txn_currency``, ``txn_amount_minor`` and ``fx_rate_e8``.
  For a receivable/payable (or a bank account held in that currency) the open foreign amount
  is Σ signed txn amounts and its carrying value is Σ (debit − credit) of the same lines.
  Settlements relieve both (see :func:`realised_fx`), so "net of settlements" falls out of the
  sums. Revaluation adjustments are posted on the same account with the currency tag and a
  transaction amount of ZERO: they move the carrying value without touching the foreign
  balance, which makes a second revaluation of the same date a no-op by construction.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, NotFound
from koshai.core.money import FX_SCALE, MAX_MINOR, convert, rate_to_e8, round_half_up
from koshai.modules.accounting import common, runs
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder, LineIn

Currency = Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]

# Monetary items revalued from their line-level currency tags. Cash and bank accounts are
# revalued only when the ACCOUNT itself is held in that currency (an INR bank account that
# received a converted USD remittance holds rupees, not dollars).
MONETARY_SUBTYPES = ("receivable", "payable", "card", "loan_long", "director_loan")
STALE_RATE_DAYS = 7
MAX_RATE_E8 = 10**15  # 1 unit = ₹1,00,00,000 — far beyond any real currency, guards typos


# ---------------------------------------------------------------------------------------
# Reference rates
# ---------------------------------------------------------------------------------------


class FxRateIn(BaseModel):
    currency: Currency
    rate_date: date
    rate_e8: int | None = Field(default=None, gt=0, le=MAX_RATE_E8, description="INR per 1 unit × 10^8")
    rate: str | None = Field(default=None, max_length=24, description="Decimal alternative to rate_e8, e.g. '83.4575'")
    source: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] = "manual"

    @model_validator(mode="after")
    def _one_rate(self) -> FxRateIn:
        if (self.rate_e8 is None) == (self.rate is None):
            raise ValueError("give exactly one of rate_e8 or rate")
        if self.rate is not None:
            try:
                self.rate_e8 = rate_to_e8(Decimal(self.rate))
            except (InvalidOperation, ValueError, OverflowError) as exc:
                raise ValueError("rate must be a positive decimal with at most 8 decimal places") from exc
            if self.rate_e8 > MAX_RATE_E8:
                raise ValueError("rate is out of range")
        return self


class FxRatesIn(BaseModel):
    rates: list[FxRateIn] = Field(min_length=1, max_length=1000)


def _rate_out(row: dict[str, Any]) -> dict[str, Any]:
    return {"currency": row["currency"], "rate_date": row["rate_date"], "rate_e8": int(row["rate_e8"]),
            "rate": format_rate(int(row["rate_e8"])), "source": row["source"], "created_at": row.get("created_at")}


def format_rate(rate_e8: int) -> str:
    whole, frac = divmod(rate_e8, FX_SCALE)
    text = f"{frac:08d}".rstrip("0")
    return f"{whole}.{text.ljust(2, '0')}"


async def base_currency(tx: Tx) -> str:
    return str(await tx.fetch_val("SELECT base_currency FROM organizations WHERE id = app.current_org()") or "INR")


async def list_rates(tx: Tx, *, currency: str | None, date_from: date | None, date_to: date | None,
                     limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT currency, rate_date, rate_e8, source, created_at, count(*) OVER () AS total FROM fx_rates "
        "WHERE org_id = app.current_org() AND (%(c)s::text IS NULL OR currency = %(c)s) "
        "AND (%(f)s::date IS NULL OR rate_date >= %(f)s) AND (%(t)s::date IS NULL OR rate_date <= %(t)s) "
        "ORDER BY rate_date DESC, currency LIMIT %(l)s OFFSET %(o)s",
        {"c": currency, "f": date_from, "t": date_to, "l": max(1, min(limit, 500)), "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    return {"items": [_rate_out(r) for r in rows], "total": total}


async def rate_on(tx: Tx, currency: str, on: date) -> dict[str, Any] | None:
    """Latest rate for ``currency`` dated on or before ``on`` (``None`` when nothing is on file)."""
    row = await tx.fetch_one(
        "SELECT currency, rate_date, rate_e8, source, created_at FROM fx_rates "
        "WHERE org_id = app.current_org() AND currency = %(c)s AND rate_date <= %(d)s ORDER BY rate_date DESC LIMIT 1",
        {"c": currency, "d": on})
    return _rate_out(row) if row else None


async def require_rate(tx: Tx, currency: str, on: date) -> dict[str, Any]:
    found = await rate_on(tx, currency, on)
    if found is None:
        raise NotFound(f"No {currency} rate is on file on or before {on.isoformat()}.", code="fx_rate_missing")
    return found


async def upsert_rates(tx: Tx, body: FxRatesIn) -> dict[str, Any]:
    base = await base_currency(tx)
    today = common.today_ist()
    seen: set[tuple[str, date]] = set()
    for index, item in enumerate(body.rates):
        if item.currency == base:
            raise Invalid(f"{base} is the base currency; it has no exchange rate.", code="base_currency_rate",
                          details={"rate": index})
        if item.rate_date > today:
            raise Invalid("Exchange rates cannot be dated in the future.", code="future_rate", details={"rate": index})
        if (item.currency, item.rate_date) in seen:
            raise Invalid("The same currency and date appears twice in this request.", code="duplicate_rate",
                          details={"rate": index})
        seen.add((item.currency, item.rate_date))
    before = {(r["currency"], r["rate_date"]): int(r["rate_e8"]) for r in await tx.fetch_all(
        "SELECT f.currency, f.rate_date, f.rate_e8 FROM fx_rates f "
        "JOIN unnest(%(c)s::text[], %(d)s::date[]) AS t(c, d) ON f.currency = t.c AND f.rate_date = t.d "
        "WHERE f.org_id = app.current_org()",
        {"c": [r.currency for r in body.rates], "d": [r.rate_date for r in body.rates]})}
    rows = await tx.fetch_all(
        "INSERT INTO fx_rates (org_id, currency, rate_date, rate_e8, source) "
        "SELECT app.current_org(), t.c, t.d, t.r, t.s "
        "FROM unnest(%(c)s::text[], %(d)s::date[], %(r)s::bigint[], %(s)s::text[]) AS t(c, d, r, s) "
        "ON CONFLICT (org_id, currency, rate_date) DO UPDATE SET rate_e8 = EXCLUDED.rate_e8, source = EXCLUDED.source "
        "RETURNING currency, rate_date, rate_e8, source, created_at",
        {"c": [r.currency for r in body.rates], "d": [r.rate_date for r in body.rates],
         "r": [r.rate_e8 for r in body.rates], "s": [r.source for r in body.rates]})
    changes = [{"currency": r["currency"], "rate_date": r["rate_date"].isoformat(), "rate_e8": int(r["rate_e8"]),
                "previous_rate_e8": before.get((r["currency"], r["rate_date"]))} for r in rows]
    await tx.audit("accounting.fx_rates_updated", "fx_rate", None,
                   {"count": len(rows), "currencies": sorted({r["currency"] for r in rows}),
                    "changes": sorted(changes, key=lambda c: (c["rate_date"], c["currency"]))[:50]})
    return {"items": [_rate_out(r) for r in sorted(rows, key=lambda r: (r["rate_date"], r["currency"]))],
            "total": len(rows), "created": sum(1 for c in changes if c["previous_rate_e8"] is None),
            "updated": sum(1 for c in changes if c["previous_rate_e8"] is not None)}


async def delete_rate(tx: Tx, currency: str, rate_date: date) -> None:
    row = await tx.fetch_one(
        "DELETE FROM fx_rates WHERE org_id = app.current_org() AND currency = %(c)s AND rate_date = %(d)s "
        "RETURNING rate_e8", {"c": currency, "d": rate_date})
    if row is None:
        raise NotFound("Exchange rate not found.")
    await tx.audit("accounting.fx_rate_deleted", "fx_rate", None,
                   {"currency": currency, "rate_date": rate_date.isoformat(), "rate_e8": int(row["rate_e8"])})


# ---------------------------------------------------------------------------------------
# Realised FX on settlement (pure)
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class RealisedFx:
    lines: list[LineIn]            # balanced; drop them into a JournalIn
    carrying_minor: int            # base value relieved from the receivable/payable (at the booking rate)
    settlement_minor: int          # base value that went through the settlement account
    gain_minor: int                # credited to fx_gain_realized (0 if none)
    loss_minor: int                # debited to fx_loss_realized (0 if none)
    remaining_txn_minor: int       # foreign amount still open after this settlement
    remaining_base_minor: int      # its carrying value

    def as_dict(self) -> dict[str, Any]:
        return {"lines": [line.model_dump(mode="json", exclude_none=True) for line in self.lines],
                "carrying_minor": self.carrying_minor, "settlement_minor": self.settlement_minor,
                "gain_minor": self.gain_minor, "loss_minor": self.loss_minor,
                "remaining_txn_minor": self.remaining_txn_minor, "remaining_base_minor": self.remaining_base_minor,
                "balanced": sum(x.debit_minor for x in self.lines) == sum(x.credit_minor for x in self.lines)}


def _relieved(base_total: int, txn_total: int, txn_through: int) -> int:
    """Carrying value relieved once ``txn_through`` of ``txn_total`` has been settled (half-up).
    Cumulative on purpose: when everything is settled the result is exactly ``base_total``."""
    return round_half_up(Decimal(base_total) * txn_through / txn_total)


def realised_fx(*, kind: Literal["receivable", "payable"], currency: str, original_txn_minor: int,
                booking_rate_e8: int, settled_txn_minor: int, settlement_rate_e8: int,
                already_settled_txn_minor: int = 0, original_base_minor: int | None = None,
                control_account: str | None = None, settlement_account: str = "bank_primary",
                settlement_account_currency: str | None = None,
                party_type: str | None = None, party_id: uuid.UUID | None = None) -> RealisedFx:
    """Journal lines that settle (part of) a foreign-currency receivable or payable.

    The receivable/payable is relieved at its booking value; the bank moves at the settlement
    rate; the difference is the realised exchange gain or loss:

        receivable, rate rose   Dr Bank            Cr Receivable   Cr FX gain (realised)
        receivable, rate fell   Dr Bank  Dr FX loss (realised)     Cr Receivable
        payable,    rate rose   Dr Payable  Dr FX loss (realised)  Cr Bank
        payable,    rate fell   Dr Payable         Cr Bank         Cr FX gain (realised)

    Partial settlements: the booking value relieved is computed cumulatively
    (``round(base × settled_so_far ÷ total)`` minus what earlier settlements relieved), so any
    sequence of part payments relieves exactly the original booking value — no paisa is stranded.
    Pass ``original_base_minor`` when the booked rupee value is known (it wins over the rate).
    A part payment so small that it relieves less than half a paisa moves no rupees off the
    receivable/payable (a ledger line cannot be zero); the value is relieved by a later payment.
    Set ``settlement_account_currency`` to ``currency`` only when the money lands in an account
    held in that currency; the line is then tagged so period-end revaluation picks it up.
    """
    if kind not in ("receivable", "payable"):
        raise ValueError("kind must be 'receivable' or 'payable'")
    if len(currency) != 3 or not currency.isalpha() or not currency.isupper():
        raise ValueError("currency must be a 3-letter ISO code")
    if original_txn_minor <= 0 or settled_txn_minor <= 0 or already_settled_txn_minor < 0:
        raise ValueError("amounts must be positive")
    if max(original_txn_minor, settled_txn_minor, already_settled_txn_minor) > MAX_MINOR:
        raise ValueError("amount out of range")
    if booking_rate_e8 <= 0 or settlement_rate_e8 <= 0:
        raise ValueError("fx rates must be positive")
    if already_settled_txn_minor + settled_txn_minor > original_txn_minor:
        raise ValueError("settlement exceeds the open foreign-currency amount")
    base_total = convert(original_txn_minor, booking_rate_e8) if original_base_minor is None else original_base_minor
    if base_total <= 0:
        raise ValueError("the original base amount must be positive")

    through = already_settled_txn_minor + settled_txn_minor
    relieved_before = _relieved(base_total, original_txn_minor, already_settled_txn_minor)
    carrying = _relieved(base_total, original_txn_minor, through) - relieved_before
    settlement = convert(settled_txn_minor, settlement_rate_e8)
    difference = settlement - carrying  # receivable: > 0 is a gain · payable: > 0 is a loss
    gain = max(difference, 0) if kind == "receivable" else max(-difference, 0)
    loss = max(-difference, 0) if kind == "receivable" else max(difference, 0)

    control = control_account or ("accounts_receivable" if kind == "receivable" else "accounts_payable")
    party: dict[str, Any] = {"party_type": party_type, "party_id": party_id} if party_type and party_id else {}
    control_fx: dict[str, Any] = {"txn_currency": currency, "txn_amount_minor": settled_txn_minor,
                                  "fx_rate_e8": booking_rate_e8}
    bank_fx: dict[str, Any] = {}
    if settlement_account_currency == currency:
        bank_fx = {"txn_currency": currency, "txn_amount_minor": settled_txn_minor, "fx_rate_e8": settlement_rate_e8}
    memo = f"{currency} settlement @ {format_rate(settlement_rate_e8)} (booked @ {format_rate(booking_rate_e8)})"

    lines: list[LineIn] = []

    def add(account: str, debit: int = 0, credit: int = 0, **extra: Any) -> None:
        if debit or credit:
            lines.append(LineIn(account=account, debit_minor=debit, credit_minor=credit, **extra))

    if kind == "receivable":
        add(settlement_account, debit=settlement, **bank_fx)
        add("fx_loss_realized", debit=loss, memo=memo)
        add(control, credit=carrying, **control_fx, **party)
        add("fx_gain_realized", credit=gain, memo=memo)
    else:
        add(control, debit=carrying, **control_fx, **party)
        add("fx_loss_realized", debit=loss, memo=memo)
        add(settlement_account, credit=settlement, **bank_fx)
        add("fx_gain_realized", credit=gain, memo=memo)
    assert sum(x.debit_minor for x in lines) == sum(x.credit_minor for x in lines)
    return RealisedFx(lines=lines, carrying_minor=carrying, settlement_minor=settlement, gain_minor=gain,
                      loss_minor=loss, remaining_txn_minor=original_txn_minor - through,
                      remaining_base_minor=base_total - relieved_before - carrying)


# ---------------------------------------------------------------------------------------
# Unrealised revaluation at period end
# ---------------------------------------------------------------------------------------


class RevaluationIn(BaseModel):
    as_of: date = Field(description="A fiscal period's last day")
    entity_id: uuid.UUID | None = None


async def _period_ending(tx: Tx, as_of: date) -> dict[str, Any] | None:
    return await tx.fetch_one(
        "SELECT id, name, status, start_date, end_date FROM fiscal_periods "
        "WHERE org_id = app.current_org() AND end_date = %(d)s", {"d": as_of})


async def compute_revaluation(tx: Tx, *, as_of: date, entities: list[uuid.UUID] | None) -> dict[str, Any]:
    """Unrealised gain/loss on open foreign-currency monetary balances as at ``as_of`` (pure read)."""
    base = await base_currency(tx)
    accounts = await common.load_accounts(tx)
    rows = await tx.fetch_all(
        "SELECT l.entity_id, l.account_id, l.txn_currency AS currency, l.party_type, l.party_id, "
        "       sum(CASE WHEN l.debit_minor > 0 THEN l.txn_amount_minor ELSE -l.txn_amount_minor END)::bigint AS open_txn, "
        "       sum(l.debit_minor - l.credit_minor)::bigint AS carrying "
        "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "WHERE l.org_id = app.current_org() AND l.txn_currency IS NOT NULL AND l.txn_currency <> %(base)s "
        "AND l.entry_date <= %(d)s AND (%(e)s::uuid[] IS NULL OR l.entity_id = ANY (%(e)s)) "
        "AND (a.subtype = ANY (%(monetary)s) OR (a.subtype IN ('cash', 'bank') AND a.currency = l.txn_currency)) "
        "GROUP BY l.entity_id, l.account_id, l.txn_currency, l.party_type, l.party_id "
        "HAVING sum(CASE WHEN l.debit_minor > 0 THEN l.txn_amount_minor ELSE -l.txn_amount_minor END) <> 0 "
        "    OR sum(l.debit_minor - l.credit_minor) <> 0",
        {"base": base, "d": as_of, "e": entities, "monetary": list(MONETARY_SUBTYPES)})
    rows.sort(key=lambda r: (str(r["entity_id"]), accounts[r["account_id"]]["code"], r["currency"],
                             r["party_type"] or "", str(r["party_id"] or "")))

    rates: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    warnings: list[dict[str, Any]] = []
    for currency in sorted({r["currency"] for r in rows if int(r["open_txn"]) != 0}):
        found = await rate_on(tx, currency, as_of)
        if found is None:
            missing.append(currency)
            continue
        rates[currency] = {"rate_e8": found["rate_e8"], "rate": found["rate"], "rate_date": found["rate_date"],
                           "source": found["source"]}
        age = (as_of - found["rate_date"]).days
        if age > STALE_RATE_DAYS:
            warnings.append({"code": "stale_rate", "currency": currency, "rate_date": found["rate_date"], "age_days": age})

    positions: list[dict[str, Any]] = []
    residuals: list[dict[str, Any]] = []
    builders: dict[uuid.UUID, JournalBuilder] = {}
    pnl: dict[uuid.UUID, dict[str, dict[str, int]]] = {}
    reversal_date = as_of + timedelta(days=1)
    for row in rows:
        account = accounts[row["account_id"]]
        open_txn, carrying = int(row["open_txn"]), int(row["carrying"])
        where = {"entity_id": row["entity_id"], "account_id": account["id"], "code": account["code"],
                 "name": account["name"], "currency": row["currency"], "party_type": row["party_type"],
                 "party_id": row["party_id"]}
        if open_txn == 0:
            # Fully settled in foreign currency but rupees remain: that is a REALISED difference
            # someone still has to book. Revaluation must not paper over it.
            residuals.append({**where, "carrying_minor": carrying})
            continue
        rate = rates.get(row["currency"])
        if rate is None:
            positions.append({**where, "open_txn_minor": open_txn, "carrying_minor": carrying, "rate_e8": None,
                              "revalued_minor": None, "adjustment_minor": None})
            continue
        revalued = convert(abs(open_txn), rate["rate_e8"]) * (1 if open_txn > 0 else -1)
        adjustment = revalued - carrying  # > 0: asset worth more / liability worth less = gain
        positions.append({**where, "open_txn_minor": open_txn, "carrying_minor": carrying, "rate_e8": rate["rate_e8"],
                          "revalued_minor": revalued, "adjustment_minor": adjustment})
        if adjustment == 0:
            continue
        jb = builders.get(row["entity_id"])
        if jb is None:
            jb = builders[row["entity_id"]] = JournalBuilder(
                entry_date=as_of, entity_id=row["entity_id"], entry_type="fx_revaluation", source_type="fx_revaluation",
                narration=f"Unrealised FX revaluation as at {as_of.isoformat()} (reverses {reversal_date.isoformat()})",
                metadata={"as_of": as_of.isoformat(), "reversal_date": reversal_date.isoformat()})
        dims: dict[str, Any] = {"txn_currency": row["currency"], "txn_amount_minor": 0, "fx_rate_e8": rate["rate_e8"],
                                "memo": f"Revalue {row['currency']} {abs(open_txn)} minor @ {rate['rate']}"}
        if row["party_type"] and row["party_id"]:
            dims.update(party_type=row["party_type"], party_id=row["party_id"])
        jb.debit(account["id"], adjustment, **dims)
        side = pnl.setdefault(row["entity_id"], {}).setdefault(row["currency"], {"gain": 0, "loss": 0})
        side["gain" if adjustment > 0 else "loss"] += abs(adjustment)

    journals: list[dict[str, Any]] = []
    gain_total = loss_total = 0
    for entity_id in sorted(builders, key=str):
        jb = builders[entity_id]
        for currency in sorted(pnl[entity_id]):
            side = pnl[entity_id][currency]
            jb.credit("fx_gain_unrealized", side["gain"], memo=f"Unrealised gain · {currency}")
            jb.debit("fx_loss_unrealized", side["loss"], memo=f"Unrealised loss · {currency}")
            gain_total += side["gain"]
            loss_total += side["loss"]
        journals.append(jb.build().model_dump(mode="json"))

    period = await _period_ending(tx, as_of)
    proposal: dict[str, Any] = runs.jsonable({
        "as_of": as_of, "reversal_date": reversal_date, "base_currency": base, "entities": entities,
        "is_period_end": period is not None, "period": period, "rates": rates, "missing_rates": missing,
        "positions": positions, "residuals": residuals, "warnings": warnings, "journals": journals,
        "totals": {"gain_minor": gain_total, "loss_minor": loss_total, "net_minor": gain_total - loss_total},
        "ready": period is not None and not missing and bool(journals),
    })
    return proposal


async def preview_revaluation(tx: Tx, p: Principal, *, as_of: date, entity_id: uuid.UUID | None) -> dict[str, Any]:
    return await compute_revaluation(tx, as_of=as_of, entities=common.entity_filter(p, entity_id))


async def run_revaluation(tx: Tx, p: Principal, body: RevaluationIn) -> dict[str, Any]:
    entities = common.entity_filter(p, body.entity_id)
    proposal = await compute_revaluation(tx, as_of=body.as_of, entities=entities)
    if not proposal["is_period_end"]:
        raise Invalid("Revaluation is a period-end entry: choose the last day of a fiscal period.",
                      code="not_a_period_end")
    if proposal["missing_rates"]:
        raise Invalid("No exchange rate on file for: " + ", ".join(proposal["missing_rates"]) + ".",
                      code="fx_rate_missing", details={"currencies": proposal["missing_rates"]})
    if not proposal["journals"]:
        raise Invalid("Nothing to revalue: open foreign-currency balances already sit at the closing rate.",
                      code="nothing_to_revalue")
    scope = ",".join(sorted(str(e) for e in entities)) if entities else "all"
    total = sum(sum(line["debit_minor"] for line in j["lines"]) for j in proposal["journals"])
    return await runs.submit(
        tx, p, kind="fx_revaluation", entity_id=entities[0] if entities and len(entities) == 1 else None,
        title=f"FX revaluation as at {body.as_of.isoformat()}", entry_date=body.as_of,
        period_start=date.fromisoformat(proposal["period"]["start_date"]), period_end=body.as_of,
        dedupe_key=f"fx_revaluation:{body.as_of.isoformat()}:{scope}"[:200], amount_minor=total,
        also_posts_on=(date.fromisoformat(proposal["reversal_date"]),),
        summary={"as_of": body.as_of, "reversal_date": proposal["reversal_date"], "totals": proposal["totals"],
                 "rates": {c: r["rate"] for c, r in proposal["rates"].items()}, "entries": len(proposal["journals"])},
        payload={"proposal": proposal})


@runs.poster("fx_revaluation")
async def _post_revaluation(tx: Tx, run: dict[str, Any], request: dict[str, Any], actor: Principal | None) -> None:
    proposal = run["payload"]["proposal"]
    as_of = date.fromisoformat(proposal["as_of"])
    entities = [uuid.UUID(e) for e in proposal["entities"]] if proposal["entities"] else None
    fresh = await compute_revaluation(tx, as_of=as_of, entities=entities)
    if fresh["journals"] != proposal["journals"] or fresh["rates"] != proposal["rates"]:
        raise runs.books_changed()
    allow = bool(actor and actor.can("ledger.periods.manage"))
    reversal_date = date.fromisoformat(proposal["reversal_date"])
    posted: list[tuple[uuid.UUID, str]] = []
    for journal in proposal["journals"]:
        entity = journal["entity_id"]
        posted.append((await runs.post_journal(
            tx, run, request, {**journal, "source_id": str(run["id"]),
                               "idempotency_key": f"fx_revaluation:{run['id']}:{entity}"}, allow_soft_closed=allow), entity))
    # Post-condition, checked while this transaction holds the ledger's append lock: every open
    # balance now sits exactly at the closing rate (nothing slipped in between compute and post).
    if (await compute_revaluation(tx, as_of=as_of, entities=entities))["journals"]:
        raise runs.books_changed()
    for entry_id, entity in posted:
        reversal_id = await ledger.reverse(
            tx, entry_id, on=reversal_date, reason=f"Automatic reversal of FX revaluation as at {as_of.isoformat()}",
            approval_request_id=request["id"], idempotency_key=f"fx_revaluation_reversal:{run['id']}:{entity}",
            allow_soft_closed=allow)
        await runs.record_entry(tx, run["id"], reversal_id, role="reversal")


__all__ = ["RealisedFx", "compute_revaluation", "format_rate", "rate_on", "realised_fx", "require_rate"]
