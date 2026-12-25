"""Keep a free host awake through the working day.

Render's free services sleep after 15 minutes without a visit, so while the API runs it visits the addresses in
KOSHAI_KEEP_AWAKE_URLS (the website and itself). Only in the hours given: a free workspace shares 750 hours a month,
and two services all day and night would use 1,488. For a few days that matter, KOSHAI_KEEP_AWAKE_ALL_DAY_UNTIL
covers the nights too, up to and including that date. It cannot wake itself; the first visitor or an
outside timer does that in the morning (docs/DEPLOYMENT.md).
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import httpx
import structlog

log = structlog.get_logger("keep_awake")
IST = ZoneInfo("Asia/Kolkata")
START, END = time(9, 30), time(19, 30)
EVERY_SECONDS = 600  # two in a row have to fail before a service sleeps


def awake_hours(now: datetime, all_day_until: date | None = None) -> bool:
    here = now.astimezone(IST)
    return (all_day_until is not None and here.date() <= all_day_until) or START <= here.time() < END


async def visit(client: httpx.AsyncClient, url: str) -> None:
    """Never raises. A service that is down is the platform's to restart."""
    try:
        response = await client.get(url)
        if response.is_error:
            log.warning("keep_awake.unwell", url=url, status=response.status_code)
    except httpx.HTTPError as exc:
        log.warning("keep_awake.no_answer", url=url, reason=type(exc).__name__)


async def keep_awake(urls: list[str], all_day_until: date | None = None) -> None:
    async with httpx.AsyncClient(timeout=100, headers={"User-Agent": "koshai-keep-awake"}) as client:
        while True:
            if awake_hours(datetime.now(IST), all_day_until):
                await asyncio.gather(*(visit(client, url) for url in urls))
            await asyncio.sleep(EVERY_SECONDS)
