"""Signing in with Google and Microsoft: several mailboxes, sync, renewal, refusal, disconnecting."""

from __future__ import annotations

import pytest

from koshai import worker
from koshai.core import oauth

from .practice import Practice, sign_in
from .support import rows_containing

OURS, SECOND = "asha@menonmachines.example", "accounts@menonmachines.example"
CLIENT, LOCKED = "asha.menon@northwind-client.example", "asha@contoso-locked.example"


@pytest.fixture
def practice(world, monkeypatch) -> Practice:
    return Practice(monkeypatch, world.container.settings)


async def _mailbox(actor, email: str) -> dict:
    return next(m for m in (await actor.ok("get", "/mail/mailboxes"))["items"] if m["email"] == email)


async def _subjects(actor) -> set[str]:
    return {m["subject"] for m in (await actor.ok("get", "/mail/messages"))["items"]}


async def test_one_person_connects_three_mailboxes_across_google_and_microsoft(world, practice) -> None:
    founder = await world.founder()
    for provider, account, label in (("google", OURS, "Our company"), ("google", SECOND, "Our company"),
                                     ("microsoft", CLIENT, "Client: Northwind")):
        done = await sign_in(founder, practice, provider, account, label=label)
        assert done["kind"] == "mailbox" and done["name"] == account and done["renewed"] is False
    await worker.drain(world.container)

    boxes = {m["email"]: m for m in (await founder.ok("get", "/mail/mailboxes"))["items"]}
    assert set(boxes) == {OURS, SECOND, CLIENT}
    assert boxes[CLIENT]["label"] == "Client: Northwind" and boxes[CLIENT]["provider"] == "microsoft365"
    assert all(b["status"] == "active" and b["signed_in"] and b["last_synced_at"] for b in boxes.values())
    subjects = await _subjects(founder)
    assert {"Invoice CH-2291 from CloudHost", "Tax invoice PM-778", "Remittance advice for invoice INV-104"} <= subjects
    assert "Invoice OV-1" not in subjects  # older than the first 30 days
    # 14 newsletters came over two pages and were counted, not stored.
    assert boxes[SECOND]["dropped_non_financial"] == 14 and boxes[SECOND]["financial_count"] == 1
    assert rows_containing(world.admin_url, "Trek photos") == [] and rows_containing(world.admin_url, "Weekly digest") == []
    # The look-alike bank-change mail is held, not turned into a draft.
    held = [m for m in (await founder.ok("get", "/mail/messages"))["items"] if m["status"] == "quarantined_bec"]
    assert [m["subject"] for m in held] == ["Change of bank account details"]


async def test_tokens_are_encrypted_and_never_returned(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "google", OURS)
    listed = await founder.get("/mail/mailboxes")
    for token in [*practice.world.access, *practice.world.refresh]:
        assert token not in listed.text and rows_containing(world.admin_url, token) == []


async def test_new_mail_arrives_by_change_and_nothing_is_read_twice(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "google", OURS)
    await sign_in(founder, practice, "microsoft", CLIENT)
    await worker.drain(world.container)
    before = {e: (await _mailbox(founder, e)) for e in (OURS, CLIENT)}
    for provider, email in (("google", OURS), ("microsoft", CLIENT)):
        await practice.act("mail", {"provider": provider, "email": email, "sender": "bills@power.example",
                                    "subject": f"Electricity bill for {provider}", "body": "Invoice amount due: INR 4,200.00"})
    await practice.act("mail", {"provider": "google", "email": OURS, "sender": OURS, "subject": "My own invoice",
                                "body": "Invoice amount due: INR 1.00", "labels": ["SENT"]})
    for box in before.values():
        await founder.ok("post", f"/mail/mailboxes/{box['id']}/poll", status=202)
    await worker.drain(world.container)
    for email, old in before.items():
        now = await _mailbox(founder, email)
        assert now["financial_count"] == old["financial_count"] + 1
        assert now["dropped_non_financial"] == old["dropped_non_financial"]
    assert "My own invoice" not in await _subjects(founder)


async def test_expired_access_is_renewed_silently(world, practice) -> None:
    founder = await world.founder()
    for provider, email in (("google", OURS), ("microsoft", CLIENT)):
        await sign_in(founder, practice, provider, email)
        await worker.drain(world.container)
        await practice.act(f"expire/{provider}/{email}")
        await founder.ok("post", f"/mail/mailboxes/{(await _mailbox(founder, email))['id']}/poll", status=202)
        await worker.drain(world.container)
        box = await _mailbox(founder, email)
        assert box["status"] == "active" and box["last_error"] is None


async def test_when_the_provider_forgets_our_place_the_sync_starts_again_without_doubling(world, practice) -> None:
    founder = await world.founder()
    for provider, email in (("google", OURS), ("microsoft", CLIENT)):
        await sign_in(founder, practice, provider, email)
        await worker.drain(world.container)
        stored = (await _mailbox(founder, email))["financial_count"]
        await practice.act(f"forget/{provider}/{email}")
        await practice.act("mail", {"provider": provider, "email": email, "sender": "bills@power.example",
                                    "subject": f"Late bill {provider}", "body": "Invoice amount due: INR 900.00"})
        await founder.ok("post", f"/mail/mailboxes/{(await _mailbox(founder, email))['id']}/poll", status=202)
        await worker.drain(world.container)
        box = await _mailbox(founder, email)
        assert box["status"] == "active" and box["financial_count"] == stored + 1, box


async def test_a_busy_provider_is_not_mistaken_for_a_lost_sign_in(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "google", OURS)
    await worker.drain(world.container)
    await practice.act(f"busy/google/{OURS}")
    box = await _mailbox(founder, OURS)
    await founder.ok("post", f"/mail/mailboxes/{box['id']}/poll", status=202)
    await worker.drain(world.container)
    box = await _mailbox(founder, OURS)
    assert box["status"] == "active" and "busy" in box["last_error"]


async def test_removing_koshai_at_google_asks_to_sign_in_again_and_that_repairs_it(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "google", OURS, label="Our company")
    await worker.drain(world.container)
    box = await _mailbox(founder, OURS)
    await practice.act(f"end/google/{OURS}")
    await founder.ok("post", f"/mail/mailboxes/{box['id']}/poll", status=202)
    await worker.drain(world.container)
    assert (await _mailbox(founder, OURS))["status"] == "needs_reauth"
    assert any("Sign in again" in r[0] for r in world.sql("SELECT title FROM notifications WHERE org_id = %s", (founder.org_id,)))

    wrong = await sign_in(founder, practice, "google", SECOND, status=409, mailbox_id=box["id"])
    assert wrong["error"]["code"] == "wrong_account" and OURS in wrong["error"]["message"]
    again = await sign_in(founder, practice, "google", OURS, mailbox_id=box["id"])
    assert again["renewed"] is True and str(again["id"]) == box["id"]
    fresh = await _mailbox(founder, OURS)
    assert fresh["status"] == "active" and fresh["label"] == "Our company"
    assert len((await founder.ok("get", "/mail/mailboxes"))["items"]) == 1


async def test_disconnect_forgets_the_sign_in_and_keeps_the_bills(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "google", OURS)
    await worker.drain(world.container)
    box = await _mailbox(founder, OURS)
    kept = await _subjects(founder)
    out = await founder.ok("post", f"/mail/mailboxes/{box['id']}/disconnect")
    assert out["status"] == "disconnected" and out["revoked"] is True
    assert not practice.world.refresh and not practice.world.access  # Google forgot it as well
    assert world.sql("SELECT oauth_token_enc FROM mailboxes WHERE id = %s", (box["id"],)) == [(None,)]
    assert await _subjects(founder) == kept
    refused = await founder.post(f"/mail/mailboxes/{box['id']}/poll")
    assert refused.status_code == 409


# --- the handshake ----------------------------------------------------------------------------
async def test_a_company_that_requires_admin_approval_gets_a_link_to_send(world, practice) -> None:
    founder = await world.founder()
    refused = await sign_in(founder, practice, "microsoft", LOCKED, status=409)
    assert refused["error"]["code"] == "admin_approval_needed"
    link = refused["error"]["details"]["admin_url"]
    assert "/organizations/v2.0/adminconsent" in link and "Mail.Read" in link
    async with practice.client() as http:
        assert "admin_consent=True" in (await http.get(link)).headers["location"]
    assert (await sign_in(founder, practice, "microsoft", LOCKED))["name"] == LOCKED


async def test_cancelling_connects_nothing(world, practice) -> None:
    founder = await world.founder()
    refused = await sign_in(founder, practice, "google", "", status=409)
    assert refused["error"]["code"] == "sign_in_declined"
    assert (await founder.ok("get", "/mail/mailboxes"))["items"] == []


async def test_a_callback_works_once_and_only_for_the_person_who_started_it(world, practice) -> None:
    founder, stranger = await world.founder(), await world.founder("Other Co")
    await founder.step_up()
    start = await founder.ok("post", "/connectors/sign-in/start", {"provider": "google"})
    back = await practice.choose(start["url"], OURS)
    stolen = await stranger.post("/connectors/sign-in/complete", back)
    assert stolen.status_code == 409 and stolen.json()["error"]["code"] == "sign_in_expired"
    assert (await founder.post("/connectors/sign-in/complete", back)).status_code == 200
    again = await founder.post("/connectors/sign-in/complete", back)
    assert again.status_code == 409 and again.json()["error"]["code"] == "sign_in_expired"
    assert (await stranger.ok("get", "/mail/mailboxes"))["items"] == []


async def test_an_old_handshake_and_a_teammates_handshake_are_refused(world, practice) -> None:
    founder = await world.founder()
    colleague = await world.member(founder, "admin")
    await founder.step_up()
    back = await practice.choose((await founder.ok("post", "/connectors/sign-in/start", {"provider": "google"}))["url"], OURS)
    assert (await colleague.post("/connectors/sign-in/complete", back)).status_code in (403, 409)
    world.sql("UPDATE oauth_handshakes SET expires_at = now() - interval '1 second' WHERE org_id = %s", (founder.org_id,))
    assert (await founder.post("/connectors/sign-in/complete", back)).status_code == 409


async def test_starting_needs_a_fresh_code_and_the_right_role(world, practice) -> None:
    founder = await world.founder()
    world.sql("UPDATE sessions SET mfa_verified_at = now() - interval '1 hour', step_up_at = NULL WHERE user_id = %s", (founder.user_id,))
    r = await founder.post("/connectors/sign-in/start", {"provider": "google"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required"


async def test_without_setup_the_screen_knows_and_the_api_says_so(world) -> None:
    founder = await world.founder()
    items = {i["key"]: i for i in (await founder.ok("get", "/connectors/catalogue"))["items"]}
    assert items["gmail"]["state"] == items["outlook"]["state"] == items["razorpay_login"]["state"] == "needs_setup"
    assert items["any_channel"]["state"] == items["imap"]["state"] == "ready" and items["bank_feed"]["state"] == "coming_soon"
    await founder.step_up()
    r = await founder.post("/connectors/sign-in/start", {"provider": "google"})
    assert r.status_code == 503 and r.json()["error"]["code"] == "provider_not_set_up"


async def test_a_wrong_client_secret_blames_the_setup_not_the_person(world, practice, monkeypatch) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "google", OURS)
    await worker.drain(world.container)
    monkeypatch.setattr(world.container.settings, "google_client_secret", practice._secret("wrong"))
    await practice.act(f"expire/google/{OURS}")
    box = await _mailbox(founder, OURS)
    await founder.ok("post", f"/mail/mailboxes/{box['id']}/poll", status=202)
    await worker.drain(world.container)
    box = await _mailbox(founder, OURS)
    assert box["status"] == "active" and "client ID and secret" in box["last_error"]


def test_addresses_carry_pkce_state_and_read_only_scopes(world, practice) -> None:
    s = world.container.settings
    for key in ("google", "microsoft"):
        url = oauth.authorize_url(s, oauth.provider(s, key), state="s" * 30, verifier="v" * 50)
        assert "code_challenge_method=S256" in url and "send" not in url.lower() and "write" not in url.lower()
    assert "scope=read_only" in oauth.authorize_url(s, oauth.provider(s, "razorpay"), state="s" * 30, verifier="v" * 50)
