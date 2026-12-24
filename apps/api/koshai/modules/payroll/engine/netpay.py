"""Net pay can never go negative: deductions are applied in priority order against what was earned."""

from __future__ import annotations

from typing import Any


def apply_deductions(available_minor: int, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Apply ``requests`` (already in priority order) against ``available_minor``.

    Each request gets ``amount_minor`` (what was actually deducted) and ``shortfall_minor``
    (what could not be, to be carried forward). The sum applied never exceeds what is available.
    """
    remaining = max(0, available_minor)
    out: list[dict[str, Any]] = []
    for request in requests:
        wanted = int(request["requested_minor"])
        applied = min(wanted, remaining)
        remaining -= applied
        out.append({**request, "amount_minor": applied, "shortfall_minor": wanted - applied})
    return out
