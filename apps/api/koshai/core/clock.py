"""Today's date in India. Servers run on UTC, where the date is still yesterday until 5:30 in the morning, Indian time."""

from __future__ import annotations

from datetime import date, datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def today_ist() -> date:
    return datetime.now(IST).date()
