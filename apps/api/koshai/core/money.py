"""Money. Integers only.

All amounts are ``int`` minor units (paise). Conversions from human input go through
``Decimal``; ``float`` never touches a rupee. Splits use the largest-remainder method so
the parts always sum to the whole — "₹100 across three accounts" is 3334 + 3333 + 3333.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MINOR_PER_MAJOR = 100
FX_SCALE = 10**8
MAX_MINOR = 9_000_000_000_000_000  # ~₹90 lakh crore; far below int64, guards absurd inputs


def to_minor(amount: str | int | Decimal) -> int:
    """'1,23,456.78' | Decimal('123456.78') | 123456 (rupees) -> paise. Rejects sub-paise precision."""
    if isinstance(amount, bool):
        raise ValueError("not a monetary amount")
    if isinstance(amount, float):
        raise TypeError("floats are not accepted for money; pass str, int or Decimal")
    if isinstance(amount, str):
        cleaned = amount.replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip()
        try:
            dec = Decimal(cleaned)
        except InvalidOperation as exc:
            raise ValueError(f"not a monetary amount: {amount!r}") from exc
    else:
        dec = Decimal(amount)
    if not dec.is_finite():
        raise ValueError("not a finite amount")
    minor = dec * MINOR_PER_MAJOR
    if minor != minor.to_integral_value():
        raise ValueError("amounts cannot be more precise than one paisa")
    value = int(minor)
    if abs(value) > MAX_MINOR:
        raise ValueError("amount out of range")
    return value


def from_minor(minor: int) -> Decimal:
    return (Decimal(minor) / MINOR_PER_MAJOR).quantize(Decimal("0.01"))


def round_half_up(value: Decimal) -> int:
    """Round a Decimal number of paise to an integer paisa, halves away from zero."""
    return int(value.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def round_to_rupee(minor: int) -> int:
    """Round paise to the nearest whole rupee (statutory amounts such as PF/ESI/TDS)."""
    return round_half_up(Decimal(minor) / MINOR_PER_MAJOR) * MINOR_PER_MAJOR


def percent_of(minor: int, rate_bps: int) -> int:
    """rate in basis points (1% = 100 bps), half-up to the paisa. 18% GST = 1800."""
    return round_half_up(Decimal(minor) * rate_bps / Decimal(10_000))


def allocate(total_minor: int, weights: Sequence[int | Decimal]) -> list[int]:
    """Split ``total_minor`` in proportion to ``weights``; parts sum exactly to the total.

    Largest-remainder (Hamilton) method; ties go to the earliest part, so the result is
    deterministic. Works for negative totals (credits) as well.
    """
    if not weights:
        raise ValueError("at least one weight is required")
    dec_weights = [Decimal(w) for w in weights]
    if any(w < 0 for w in dec_weights):
        raise ValueError("weights must be non-negative")
    weight_sum = sum(dec_weights)
    if weight_sum == 0:
        raise ValueError("weights must not all be zero")
    sign = -1 if total_minor < 0 else 1
    total = abs(total_minor)
    exact = [Decimal(total) * w / weight_sum for w in dec_weights]
    floors = [int(x) for x in exact]
    remainder = total - sum(floors)
    order = sorted(range(len(exact)), key=lambda i: (-(exact[i] - floors[i]), i))
    for i in order[:remainder]:
        floors[i] += 1
    return [sign * f for f in floors]


def split_equal(total_minor: int, parts: int) -> list[int]:
    if parts < 1:
        raise ValueError("parts must be >= 1")
    return allocate(total_minor, [1] * parts)


def convert(txn_minor: int, rate_e8: int) -> int:
    """Foreign minor units -> base paise at ``rate_e8`` (base per 1 foreign unit × 10^8)."""
    if rate_e8 <= 0:
        raise ValueError("fx rate must be positive")
    return round_half_up(Decimal(txn_minor) * rate_e8 / FX_SCALE)


def rate_to_e8(rate: str | Decimal) -> int:
    dec = Decimal(str(rate)) * FX_SCALE
    if dec != dec.to_integral_value() or dec <= 0:
        raise ValueError("fx rate must be positive with at most 8 decimal places")
    return int(dec)


def format_inr(minor: int, *, symbol: bool = True, paise: bool = True) -> str:
    """Indian digit grouping: 12345678.90 -> ₹1,23,45,678.90"""
    sign = "-" if minor < 0 else ""
    rupees, p = divmod(abs(minor), MINOR_PER_MAJOR)
    digits = str(rupees)
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        digits = ",".join([*groups, tail])
    out = f"{sign}{'₹' if symbol else ''}{digits}"
    return f"{out}.{p:02d}" if paise else out
