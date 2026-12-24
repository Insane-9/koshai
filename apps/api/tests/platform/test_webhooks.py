"""Signed outbound webhooks: signature, SSRF guard, failure suspension, replay."""

from __future__ import annotations

import time

import httpx
import pytest
import respx

from koshai.modules.platform import netguard, plugins
from tests.platform.conftest import PUBLIC_IP
from tests.platform.support import emit, run_all


def test_signature_verifies_with_the_documented_algorithm() -> None:
    import hashlib
    import hmac

    secret, body, ts = "whsec_test_secret_value_123456", b'{"id":"d1","type":"ledger.entry_posted"}', int(time.time())
    header = plugins.sign(secret, ts, body)
    # Documented: t=<unix>,v1=hex(HMAC-SHA256(secret, f"{t}.{body}"))
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    assert header == f"t={ts},v1={expected}"
    assert plugins.verify_signature(secret, header, body)
    assert not plugins.verify_signature(secret, header, body + b" ")  # tampered body
    assert not plugins.verify_signature(secret, header, body.replace(b"d1", b"d2"))
    assert not plugins.verify_signature("whsec_other_secret_value_00000", header, body)
    assert not plugins.verify_signature(secret, plugins.sign(secret, ts - 3600, body), body)  # replayed later
    assert not plugins.verify_signature(secret, "garbage", body)


@pytest.mark.security
@pytest.mark.parametrize("url", [
    "https://127.0.0.1/hook", "https://10.0.0.5/hook", "https://169.254.169.254/latest/meta-data",
    "https://[::1]/hook", "https://[::ffff:127.0.0.1]/hook", "https://192.168.1.10/hook", "https://100.64.0.1/hook",
    "http://hooks.example.com/hook", "https://localhost/hook", "https://metadata.internal/hook",
    "https://user:pass@hooks.example.com/hook", "https://hooks.example.com:22/hook", "ftp://hooks.example.com/x",
    "https://2130706433/hook",
])
async def test_ssrf_targets_are_refused(dns, url: str) -> None:
    with pytest.raises(netguard.BlockedDestination):
        await netguard.vet(url)


@pytest.mark.security
async def test_a_hostname_that_resolves_privately_is_refused(dns) -> None:
    dns["sneaky.example.com"] = ["10.1.2.3"]
    dns["mixed.example.com"] = [PUBLIC_IP, "169.254.169.254"]
    for host in ("sneaky.example.com", "mixed.example.com"):
        with pytest.raises(netguard.BlockedDestination):
            await netguard.vet(f"https://{host}/hook")
    assert (await netguard.vet("https://hooks.example.com/hook")).ip == PUBLIC_IP


@pytest.mark.security
async def test_redirects_are_never_followed(dns) -> None:
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(host=PUBLIC_IP, path="/hook").mock(
            return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1/admin"}))
        internal = mock.route(host="127.0.0.1").mock(return_value=httpx.Response(200))
        result = await netguard.post("https://hooks.example.com/hook", b"{}", {})
    assert (result.ok, result.outcome, result.status_code) == (False, "http_error", 302)
    assert route.call_count == 1 and internal.call_count == 0


@pytest.mark.security
async def test_install_refuses_private_endpoints(world, install_plugin, dns):
    founder = await world.founder()
    dns["private.example.com"] = ["10.9.8.7"]
    for url in ("https://127.0.0.1/hook", "http://hooks.example.com/hook", "https://private.example.com/hook",
                "https://[::1]/hook", "https://169.254.169.254/hook"):
        r = await install_plugin(founder, ["ledger.read"], endpoint=url, status=422)
        assert r["error"]["code"] in ("ssrf_blocked", "validation_error"), r
    assert world.sql("SELECT count(*) FROM platform_plugins WHERE org_id = %s", (founder.org_id,))[0][0] == 0


async def test_event_delivery_is_signed_and_can_be_replayed(world, install_plugin):
    founder = await world.founder()
    plugin = await install_plugin(founder, ["ledger.read"], ["ledger.entry_posted"])
    secret = plugin["signing_secret"]
    await emit(world, founder.org_id, "ledger.entry_posted",
               {"entry_id": "00000000-0000-0000-0000-0000000000aa", "total_minor": 1_23_456_00, "narration": "secret memo"})
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(host=PUBLIC_IP, path="/koshai").mock(return_value=httpx.Response(200))
        await run_all(world)
        assert route.call_count == 1
        request = route.calls[-1].request
        assert request.headers["host"] == "hooks.example.com"
        assert plugins.verify_signature(secret, request.headers["x-kosh-signature"], request.content)
        assert b"secret memo" not in request.content  # payloads are minimised to ids and amounts
        assert b'"total_minor":12345600' in request.content

        deliveries = await founder.ok("get", f"/platform/plugins/{plugin['id']}/deliveries")
        [delivery] = deliveries["items"]
        assert delivery["status"] == "delivered" and delivery["attempts"] == 1
        replayed = await founder.ok("post", f"/platform/deliveries/{delivery['id']}/replay", status=201)
        assert replayed["replay_of"] == delivery["id"]
        await run_all(world)
        assert route.call_count == 2
        again = route.calls[-1].request
        assert plugins.verify_signature(secret, again.headers["x-kosh-signature"], again.content)
        assert again.headers["x-kosh-delivery"] == replayed["id"]
    detail = await founder.ok("get", f"/platform/deliveries/{replayed['id']}")
    assert detail["status"] == "delivered" and detail["attempt_log"][0]["resolved_ip"] == PUBLIC_IP


@pytest.mark.security
async def test_dns_rebinding_after_install_is_caught_at_delivery(world, install_plugin, dns):
    founder = await world.founder()
    plugin = await install_plugin(founder, ["ledger.read"])
    await founder.ok("post", f"/platform/plugins/{plugin['id']}/test-delivery", status=201)
    dns["hooks.example.com"] = ["127.0.0.1"]
    with respx.mock(assert_all_called=False) as mock:
        anything = mock.route().mock(return_value=httpx.Response(200))
        await run_all(world)
    assert anything.call_count == 0
    [delivery] = (await founder.ok("get", f"/platform/plugins/{plugin['id']}/deliveries"))["items"]
    detail = await founder.ok("get", f"/platform/deliveries/{delivery['id']}")
    assert detail["attempt_log"][0]["outcome"] == "blocked" and detail["status"] == "pending"
    # Do not leave a retry queued for a later test's worker run (it would use real DNS).
    world.sql("UPDATE platform_webhook_deliveries SET status = 'cancelled' WHERE plugin_id = %s", (plugin["id"],))


@pytest.mark.security
async def test_repeated_delivery_failures_suspend_the_plugin_and_revoke_its_key(world, install_plugin):
    founder = await world.founder()
    plugin = await install_plugin(founder, ["ledger.read"])
    for _ in range(plugins.SUSPEND_AFTER_FAILURES):
        await founder.ok("post", f"/platform/plugins/{plugin['id']}/test-delivery", status=201)
    with respx.mock(assert_all_called=False) as mock:
        route = mock.post(host=PUBLIC_IP, path="/koshai").mock(return_value=httpx.Response(500))
        await run_all(world)
    assert route.call_count == plugins.SUSPEND_AFTER_FAILURES
    current = await founder.ok("get", f"/platform/plugins/{plugin['id']}")
    assert current["status"] == "suspended" and current["suspended_reason"].startswith("delivery_failures")
    assert world.sql("SELECT revoked_at IS NOT NULL FROM api_keys WHERE id = %s", (plugin["api_key_id"],)) == [(True,)]
    r = await founder.client.post("/api/v1/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                                  headers={"Authorization": f"Bearer {plugin['api_key']}"})
    assert r.status_code == 401
    pending = world.sql("SELECT count(*) FROM platform_webhook_deliveries WHERE plugin_id = %s AND status = 'pending'",
                        (plugin["id"],))
    assert pending == [(0,)]
    # A person can bring it back: a brand-new key, the old one stays dead.
    resumed = await founder.ok("post", f"/platform/plugins/{plugin['id']}/resume")
    assert resumed["status"] == "active" and resumed["api_key"] != plugin["api_key"]
    assert world.sql("SELECT revoked_at IS NOT NULL FROM api_keys WHERE id = %s", (plugin["api_key_id"],)) == [(True,)]


@pytest.mark.security
async def test_quarantine_suspends_every_plugin(world, install_plugin):
    founder = await world.founder()
    plugin = await install_plugin(founder, ["ledger.read"])
    await emit(world, founder.org_id, "trust.connectors_quarantined", {"reason": "incident"})
    await run_all(world)
    current = await founder.ok("get", f"/platform/plugins/{plugin['id']}")
    assert current["status"] == "suspended" and current["suspended_reason"].startswith("connectors_quarantined")
