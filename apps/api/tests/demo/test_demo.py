"""A sample business: open it without an account, change it, and stay inside it."""

from __future__ import annotations

import time

from koshai.modules.demo import service
from tests.helpers import API, Actor


async def _visitor(world) -> Actor:
    guest = Actor(world, world.client(), "", "Guest")
    r = await guest.client.post(API + "/demo")
    assert r.status_code == 201, r.text
    await guest.refresh_session()
    return guest


async def test_a_visitor_gets_a_living_business(world, container) -> None:
    started = time.perf_counter()
    guest = await _visitor(world)
    print(f"made in {time.perf_counter() - started:.1f} s")
    me = await guest.ok("get", "/auth/session")
    assert me["is_demo"] and not me["is_operator"] and me["email_verified"] and not me["remind_second_lock"]
    assert me["workspace"]["name"] == "Filter & Bloom Coffee" and me["credits_left_micro"] == 5_000_000
    late = (await guest.ok("get", "/commerce/invoices"))["items"]
    assert {i["customer_name"] for i in late if i["outstanding_minor"]} == {"Meridian Cafés", "Lotus Stays"}, late
    assert next(i for i in late if i["customer_name"] == "Meridian Cafés")["outstanding_minor"] == 42_000_000
    dash = await guest.ok("get", "/reports/dashboard")
    print(dash["cash"], dash["runway"], [(t["month"], t["revenue_minor"], t["total_expense_minor"]) for t in dash["trend"]])
    assert dash["cash"]["total_minor"] > 0
    plan = await guest.ok("get", "/reports/cash-plan")
    print([(str(e["on"]), e["amount_minor"], e["what"]) for e in plan["events"]], plan["short_on"], plan["lowest_minor"])
    assert {"salary", "bill", "tax"} <= {e["kind"] for e in plan["events"]}
    calendar = await guest.ok("get", "/copilot/calendar")
    assert not [i for i in calendar["items"] if i["status"] == "overdue"]


async def test_an_expense_goes_into_the_books(world) -> None:
    guest = await _visitor(world)
    said = await guest.ok("post", "/assistant/turn", {"text": "paid 2500 to Ramesh for petrol in cash"})
    assert said["draft"] is not None, said
    done = await guest.ok("post", "/assistant/turn", {"text": "yes", "session_id": said["session_id"]})
    assert done["kind"] == "done", done


async def test_visitors_do_not_share_a_business_and_stay_inside(world) -> None:
    one, two = await _visitor(world), await _visitor(world)
    assert one.org_id != two.org_id
    for method, path in (("post", "/auth/api-keys"), ("post", "/onboarding/workspace"), ("post", "/org/invitations"), ("post", "/connectors"),
                         ("post", "/platform/assistant"), ("post", "/platform/plugins"), ("post", "/trust/exports"), ("post", "/auth/password/change")):
        r = await getattr(one, method)(path, {})
        assert (r.status_code, r.json()["error"]["code"]) == (403, "demo_only"), (path, r.text)
    assert (await one.get("/support/admin")).status_code == 404     # never an operator, not even on a developer's machine
    left = await one.post("/auth/logout")
    assert left.status_code == 204 and "clear-site-data" not in left.headers     # slow in some browsers, and nothing here is real
    assert (await one.get("/auth/session")).status_code == 401
    assert (await two.get("/auth/session")).status_code == 200


async def test_ready_ones_are_used_first_and_old_ones_are_closed(world, container, admin_conn) -> None:
    await service.make(container)
    ready = admin_conn.execute("SELECT org_id FROM demo_businesses WHERE taken_at IS NULL AND NOT closed ORDER BY made_at DESC LIMIT 1").fetchone()[0]
    guest = await _visitor(world)
    assert guest.org_id == ready
    active = [r[0] for r in admin_conn.execute("SELECT app.list_active_org_ids()").fetchall()]
    assert ready not in active      # no recurring jobs for it
    admin_conn.execute("UPDATE demo_businesses SET taken_at = now() - interval '25 hours' WHERE org_id = %s", (ready,))
    async with container.db.auth() as tx:
        assert await tx.fetch_val("SELECT app.demo_close_old()") >= 1
    assert (await guest.get("/auth/session")).status_code == 401


async def test_a_new_starting_amount_counts_for_ones_already_waiting(world, container) -> None:
    await service.make(container)       # waiting, with the amount of this moment
    try:
        async with container.db.system() as tx:
            await tx.execute("SELECT app.ai_welcome_set(10000000, 8000000, 50000000)")
        guest = await _visitor(world)
        assert (await guest.ok("get", "/auth/session"))["credits_left_micro"] == 8_000_000
    finally:
        async with container.db.system() as tx:
            await tx.execute("SELECT app.ai_welcome_set(10000000, 5000000, 50000000)")


async def test_a_real_account_never_gets_in_this_way(world, container) -> None:
    import pytest

    from koshai.core.errors import Forbidden
    from koshai.modules.identity import service as identity
    founder = await world.founder()
    with pytest.raises(Forbidden):
        await identity.start_demo_session(container, founder.user_id, ip=None, ua=None)


async def test_the_sentences_on_home_get_real_answers(world) -> None:
    guest = await _visitor(world)
    late = await guest.ok("post", "/assistant/turn", {"text": "Who is late to pay me?"})
    assert "1 overdue invoice" in late["reply"] and "Meridian" in str(late), late
    plan = await guest.ok("post", "/assistant/turn", {"text": "Will I have enough money for salaries?", "session_id": late["session_id"]})
    assert "4,20,000" in plan["reply"], plan
