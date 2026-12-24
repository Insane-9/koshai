"""Personal CA Copilot tests: SQL grounding, regime date filtering, briefs and isolation."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_copilot_ask_calendar_red_flags_and_brief(world) -> None:
    founder = await world.founder("founder-ca@example.com")

    # Ask about FY 2026-27 (should not mix repealed IT Act 1961)
    ans = await founder.ok(
        "post",
        "/copilot/ask",
        {"question": "What is my cash position and which income tax act applies now?", "as_of": "2026-12-23"},
    )
    msg = ans["message"]
    assert msg["grounding_verified"] is True
    assert msg["has_unverified_rules"] is True
    assert "Chartered Accountants Act, 1949" in msg["content"]
    assert all(c["regime"] != "IT_ACT_1961" for c in msg["citations"])

    # Compliance calendar & red flags
    cal = await founder.ok("get", "/copilot/calendar")
    assert len(cal["items"]) >= 4
    rf = await founder.ok("get", "/copilot/red-flags")
    assert "items" in rf

    # Pre-Audit Brief
    brief = await founder.ok("post", "/copilot/briefs", status=201)
    assert brief["fiscal_year_label"]

    # Corpus is read-only to tenants (koshai_app has SELECT only)
    assert world.sql("SELECT has_table_privilege('koshai_app', 'public.regulatory_chunks', 'INSERT')")[0][0] is False
