"""The free host is kept awake by day, and left to sleep at night so the month's free hours last."""

from __future__ import annotations

import asyncio
from datetime import date, datetime

import httpx
import pytest

from koshai import keep_awake as ka


@pytest.mark.parametrize("clock, awake", [("09:29", False), ("09:30", True), ("19:29", True), ("19:30", False), ("02:00", False)])
def test_only_through_the_indian_working_day(clock: str, awake: bool) -> None:
    assert ka.awake_hours(datetime.fromisoformat(f"2026-12-25T{clock}:00+05:30")) is awake
    assert ka.awake_hours(datetime.fromisoformat("2026-12-25T04:00:00+00:00")) is True  # 9:30 am in India


def test_nights_too_until_the_date_given() -> None:
    until = date(2026, 12, 31)
    assert ka.awake_hours(datetime.fromisoformat("2026-12-31T23:59:00+05:30"), until) is True
    assert ka.awake_hours(datetime.fromisoformat("2027-01-01T00:00:00+05:30"), until) is False
    assert ka.awake_hours(datetime.fromisoformat("2027-01-01T10:00:00+05:30"), until) is True


def test_a_month_fits_in_the_free_hours() -> None:
    hours = (ka.END.hour * 60 + ka.END.minute - ka.START.hour * 60 - ka.START.minute) / 60 + 0.25  # awake a little after the last visit
    assert 2 * 31 * hours < 750 - 75


async def test_one_dead_address_does_not_stop_the_round(monkeypatch) -> None:
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.host)
        if request.url.host == "down.example":
            raise httpx.ConnectError("no")
        return httpx.Response(200)

    real = httpx.AsyncClient
    monkeypatch.setattr(ka.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer)))
    monkeypatch.setattr(ka, "awake_hours", lambda now, until: True)
    monkeypatch.setattr(ka, "EVERY_SECONDS", 0.01)
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(ka.keep_awake(["https://down.example", "https://up.example"]), 0.2)
    assert seen.count("up.example") > 1 and seen.count("down.example") > 1
