"""Pure statistics for the audit engine: Benford's law and reproducible audit sampling.

Nothing here touches the database or money arithmetic. Floats appear only in the test
statistics (shares, chi-square, deviation) — never in an amount.
"""

from __future__ import annotations

import hashlib
import math
import uuid
from dataclasses import dataclass
from typing import Any

DIGITS = tuple(range(1, 10))
# Benford's law: P(first digit = d) = log10(1 + 1/d)
BENFORD_EXPECTED: tuple[float, ...] = tuple(math.log10(1 + 1 / d) for d in DIGITS)


def first_digit(amount_minor: int) -> int | None:
    """Leading significant digit of an amount. Paise and rupees share it (₹123.45 -> 12345 -> 1)."""
    value = abs(int(amount_minor))
    if value == 0:
        return None
    return int(str(value)[0])


@dataclass(frozen=True, slots=True)
class BenfordResult:
    sample_size: int
    counts: tuple[int, ...]  # index 0 = digit 1
    chi_square: float  # 8 degrees of freedom
    mad: float  # mean absolute deviation of observed vs expected shares

    @property
    def observed(self) -> tuple[float, ...]:
        n = self.sample_size or 1
        return tuple(c / n for c in self.counts)

    def distribution(self) -> list[dict[str, Any]]:
        """Per-digit rows, ready to chart."""
        observed = self.observed
        return [{"digit": d, "count": self.counts[i], "observed_pct": round(observed[i] * 100, 2),
                 "expected_pct": round(BENFORD_EXPECTED[i] * 100, 2),
                 "deviation_pct": round((observed[i] - BENFORD_EXPECTED[i]) * 100, 2)} for i, d in enumerate(DIGITS)]

    def most_over_represented(self) -> int:
        observed = self.observed
        return max(DIGITS, key=lambda d: observed[d - 1] - BENFORD_EXPECTED[d - 1])


def benford(counts_by_digit: dict[int, int]) -> BenfordResult:
    """Chi-square goodness of fit and MAD of first-digit counts against Benford's distribution."""
    counts = tuple(int(counts_by_digit.get(d, 0)) for d in DIGITS)
    n = sum(counts)
    if n == 0:
        return BenfordResult(0, counts, 0.0, 0.0)
    chi = 0.0
    deviation = 0.0
    for i in range(9):
        expected = n * BENFORD_EXPECTED[i]
        chi += (counts[i] - expected) ** 2 / expected
        deviation += abs(counts[i] / n - BENFORD_EXPECTED[i])
    return BenfordResult(n, counts, round(chi, 4), round(deviation / 9, 6))


def benford_counts(amounts_minor: list[int]) -> dict[int, int]:
    out: dict[int, int] = {}
    for amount in amounts_minor:
        digit = first_digit(amount)
        if digit is not None:
            out[digit] = out.get(digit, 0) + 1
    return out


# ---------------------------------------------------------------------------------------
# Audit sampling. Both methods are deterministic functions of (population, size, seed):
# the auditor records the seed in the working papers and anyone can re-draw the sample.
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SampleItem:
    id: uuid.UUID
    seq: int
    amount_minor: int


def _rank(seed: str, item_id: uuid.UUID) -> bytes:
    return hashlib.sha256(f"{seed}:{item_id}".encode()).digest()


def random_sample(population: list[SampleItem], size: int, seed: str) -> list[SampleItem]:
    """Simple random sample without replacement: order by a seeded hash, take the first ``size``."""
    if size <= 0:
        return []
    chosen = sorted(population, key=lambda item: _rank(seed, item.id))[:size]
    return sorted(chosen, key=lambda item: item.seq)


def monetary_unit_sample(population: list[SampleItem], size: int, seed: str) -> tuple[list[SampleItem], dict[str, int]]:
    """Systematic monetary-unit sampling (probability proportional to size).

    Every paisa of the population is a sampling unit. With total T and sample size n the
    interval is T // n; the first hit is a seeded offset inside the first interval and each
    later hit is one interval further. The entry that contains a hit is selected, so entries
    at least one interval large are always selected.
    """
    ordered = sorted(population, key=lambda item: item.seq)
    total = sum(item.amount_minor for item in ordered)
    if size <= 0 or total <= 0:
        return [], {"interval_minor": 0, "start_minor": 0, "total_minor": total}
    interval = max(1, total // size)
    start = int.from_bytes(hashlib.sha256(f"{seed}:start".encode()).digest()[:8], "big") % interval
    selected: list[SampleItem] = []
    hit = start
    cumulative = 0
    for item in ordered:
        upper = cumulative + item.amount_minor
        if hit < upper:
            selected.append(item)
            while hit < upper:
                hit += interval
        cumulative = upper
    return selected, {"interval_minor": interval, "start_minor": start, "total_minor": total}


def selection_digest(items: list[SampleItem]) -> str:
    """Fingerprint of a drawn sample, recorded in the audit trail next to the seed."""
    return hashlib.sha256(",".join(str(item.id) for item in items).encode()).hexdigest()
