"""Retry policy and circuit breaker shared by the Sarvam clients.

* ``RetryPolicy``     — exponential back-off with full jitter, honouring ``Retry-After``.
* ``CircuitBreaker``  — one per capability. Opens after N consecutive *service* failures
  (5xx, timeouts, transport errors, rate limiting), rejects calls while open, lets exactly
  one probe through after the cool-down (half-open) and closes again on its success.

Both take their clock / sleep / randomness as parameters so tests run in microseconds.
"""

from __future__ import annotations

import math
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Literal

from koshai.ai.gateway import AIUnavailable

BreakerState = Literal["closed", "open", "half_open"]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_attempts: int = 3
    base_delay: float = 0.5
    max_delay: float = 8.0
    max_retry_after: float = 30.0  # a longer server-requested wait is surfaced to the caller instead

    def delay(self, attempt: int, *, retry_after: float | None = None, rng: Callable[[], float] = random.random) -> float:
        """Seconds to wait before attempt ``attempt + 1`` (``attempt`` counts from 1)."""
        ceiling = min(self.max_delay, self.base_delay * (2 ** (attempt - 1)))
        jittered = ceiling * (0.5 + 0.5 * rng())  # "equal jitter": never below half the ceiling
        if retry_after is not None:
            return max(jittered, retry_after)
        return jittered


def parse_retry_after(value: str | None, *, now: datetime | None = None) -> float | None:
    """``Retry-After`` is either delta-seconds or an HTTP date. Returns seconds, or None."""
    if not value:
        return None
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        try:
            when = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    if math.isnan(seconds) or seconds < 0:  # unusable, or already in the past
        return 0.0
    return seconds


class CircuitBreaker:
    def __init__(self, name: str, *, failure_threshold: int = 5, cooldown_seconds: float = 30.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._probing = False

    @property
    def state(self) -> BreakerState:
        if self._opened_at is None:
            return "closed"
        if self._clock() - self._opened_at >= self.cooldown_seconds:
            return "half_open"
        return "open"

    def before_call(self) -> None:
        """Raise ``AIUnavailable`` when the call must not be attempted."""
        state = self.state
        if state == "closed":
            return
        if state == "half_open" and not self._probing:
            self._probing = True  # exactly one probe; concurrent callers keep failing fast
            return
        wait = 0.0 if self._opened_at is None else max(0.0, self.cooldown_seconds - (self._clock() - self._opened_at))
        raise AIUnavailable(
            f"Sarvam {self.name} is temporarily unavailable (circuit open). Falling back to manual entry.",
            retryable=True, code="circuit_open", retry_after=round(wait, 1))

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._probing = False

    def record_failure(self) -> None:
        if self._probing:  # the half-open probe failed: straight back to open, full cool-down
            self._probing = False
            self._opened_at = self._clock()
            return
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._opened_at = self._clock()

    def release_probe(self) -> None:
        """The probe ended without telling us anything about service health (e.g. a 4xx)."""
        self._probing = False

    def snapshot(self) -> dict[str, object]:
        return {"state": self.state, "consecutive_failures": self._failures}
