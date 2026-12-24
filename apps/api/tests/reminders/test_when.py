"""Every way someone might say when. Now is Thursday 24 December 2026, 14:50 IST."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from koshai.modules.capture.nlu.dates import IST
from koshai.modules.reminders.when import describe, parse_when, without

NOW = datetime(2026, 12, 24, 14, 50, tzinfo=IST)


@pytest.mark.parametrize(("said", "minutes"), [
    ("50 min", 50), ("after 50 minutes", 50), ("50min", 50), ("50 mins baad", 50), ("in 5.5 hr", 330), ("after 5.5 hrs", 330), ("5.5 hours", 330),
    ("5 and a half hours", 330), ("an hour and a half", 90), ("half an hour", 30), ("half hour", 30), ("an hour", 60), ("1 hour", 60), ("1h30m", 90),
    ("2h", 120), ("45m", 45), ("1 hour 30 minutes", 90), ("1 hour and 15 min", 75), ("1 hour 30", 90), ("1:30 hours", 90), ("90 minutes", 90),
    ("dedh ghante baad", 90), ("dhai ghante", 150), ("sava ghanta", 75), ("sadhe teen ghante", 210), ("paune do ghante", 105), ("aadhe ghante mein", 30),
    ("ek ghante baad yaad dilana", 60), ("do ghante", 120), ("pandrah minute", 15), ("पचास मिनट बाद", 50), ("एक घंटे बाद", 60), ("a couple of hours", 120),
    ("fifty minutes", 50), ("forty five minutes", 45), ("1 day", 1440), ("1.5 days", 2160), ("2 din baad", 2880), ("a week", 10080), ("two weeks", 20160),
    ("remind me after 1 minute", 1), ("quarter of an hour", 15), ("1 hr", 60), ("maybe 20 min or so", 20),
])
def test_durations(said: str, minutes: int) -> None:
    got = parse_when(said, NOW)
    assert got.at == NOW + timedelta(minutes=minutes), (said, got)


@pytest.mark.parametrize(("said", "expected"), [
    ("tomorrow", "2026-12-25 10:00"), ("tomorrow at 5pm", "2026-12-25 17:00"), ("tomorrow at 5", "2026-12-25 17:00"), ("kal subah 10 baje", "2026-12-25 10:00"),
    ("kal shaam ko", "2026-12-25 18:00"), ("kal", "2026-12-25 10:00"), ("कल सुबह 9 बजे", "2026-12-25 09:00"), ("day after tomorrow", "2026-12-26 10:00"),
    ("parso dopahar 2 baje", "2026-12-26 14:00"), ("today at 6", "2026-12-24 18:00"), ("at 5", "2026-12-24 17:00"), ("5 baje", "2026-12-24 17:00"),
    ("at 9", "2026-12-24 21:00"), ("at 2", "2026-12-25 14:00"), ("6:30 pm", "2026-12-24 18:30"), ("17:30", "2026-12-24 17:30"), ("5.30pm", "2026-12-24 17:30"),
    ("sadhe paanch baje", "2026-12-24 17:30"), ("this evening", "2026-12-24 18:00"), ("tonight", "2026-12-24 20:00"), ("raat 9 baje", "2026-12-24 21:00"),
    ("tomorrow morning", "2026-12-25 10:00"), ("end of day", "2026-12-24 18:00"), ("monday", "2026-12-28 10:00"), ("next friday at 4 pm", "2026-12-25 16:00"),
    ("somvaar ko 11 baje", "2026-12-28 11:00"), ("next week", "2026-12-31 10:00"), ("next month", "2027-01-01 10:00"), ("month end", "2026-12-31 10:00"),
    ("28 December", "2026-12-28 10:00"), ("5 January 4pm", "2027-01-05 16:00"), ("on the 30th", "2026-12-30 10:00"), ("2026-12-27T09:15", "2026-12-27 09:15"),
    ("2 din baad subah 9 baje", "2026-12-26 09:00"), ("in 2 days at 5pm", "2026-12-26 17:00"), ("one month", "2027-01-24 14:50"), ("anytime", "2026-12-25 10:00"),
    ("11 am", "2026-12-25 11:00"), ("midnight", "2026-12-25 00:00"), ("10 March", "2027-03-10 10:00"), ("weekend", "2026-12-26 10:00"),
])
def test_clock_times_and_days(said: str, expected: str) -> None:
    got = parse_when(said, NOW)
    assert got.at and got.at.strftime("%Y-%m-%d %H:%M") == expected, (said, got)


@pytest.mark.parametrize(("said", "problem"), [
    ("50", "unit"), ("after 5.5", "unit"), ("pachas", "unit"), ("", "none"), ("later", "none"), ("blorp", "none"), ("today", "none"), ("25:00", "none"),
    ("yesterday at 5 pm", "past"), ("yesterday", "past"), ("last monday at 9 am", "past"), ("last week", "past"),
    ("5 minutes ago", "past"), ("-5 minutes", "past"), ("today at 9 am", "past"), ("1 January 2020", "past"), ("0 minutes", "soon"), ("10 seconds", "soon"),
    ("999999999 hours", "far"), ("5 years", "far"), ("400 days", "far"), ("every day at 5", "repeat"), ("har mahine", "repeat"), ("daily", "repeat"),
    ("the serial number is 5CG123", "none"),
])
def test_what_it_will_not_guess(said: str, problem: str) -> None:
    got = parse_when(said, NOW)
    assert got.at is None and got.problem == problem, (said, got)


def test_the_time_can_be_lifted_out_of_a_sentence() -> None:
    said = "pay the office rent tomorrow at 5 pm"
    assert without(said, parse_when(said, NOW).spans) == "pay the office rent"
    said = "after 2 hours call the CA"
    assert without(said, parse_when(said, NOW).spans) == "call the CA"


def test_it_is_always_said_back_exactly() -> None:
    assert describe(NOW + timedelta(minutes=50), NOW) == "today at 3:40 PM (in 50 minutes)"
    assert describe(NOW + timedelta(minutes=330), NOW) == "today at 8:20 PM (in 5 hours 30 minutes)"
    assert describe(datetime(2026, 12, 25, 10, 0, tzinfo=IST), NOW) == "tomorrow at 10:00 AM"
    assert describe(datetime(2027, 1, 5, 16, 0, tzinfo=IST), NOW) == "on 5 January 2027 at 4:00 PM"
    assert describe(NOW + timedelta(minutes=50), NOW, hinglish=True) == "aaj 3:40 PM par (50 minute mein)"


@pytest.mark.parametrize(("text", "hours"), [("about yesterday's bill in 2 hours", 2), ("check last month's GST in 3 hours", 3)])
def test_what_it_is_about_may_be_in_the_past(text: str, hours: int) -> None:
    now = datetime(2026, 12, 24, 11, 0, tzinfo=IST)
    assert parse_when(text, now).at == now + timedelta(hours=hours)
    assert parse_when(text.split(" in ")[0] + " tomorrow at 10 am", now).at == datetime(2026, 12, 25, 10, 0, tzinfo=IST)
