"""Data lifecycle: the workspace export is stored through core.storage; offboarding is a
crypto-shred (owner, step-up, typed workspace name) that leaves this tenant's ciphertext
unreadable and every other tenant untouched."""

from __future__ import annotations

import io
import json
import zipfile

import pytest

from koshai.core import storage
from koshai.core.crypto import DecryptionError
from koshai.modules.audit import lifecycle
from tests.audit.util import drain, expense, expire_step_up, live_sessions

pytestmark = pytest.mark.security


async def _seal(world, actor, value: str) -> bytes:
    async with world.container.db.tenant(actor.org_id, actor.user_id) as tx:
        cipher = await world.container.keyring.cipher(tx)
        return bytes(cipher.encrypt("vendors.bank_account", value))


async def _open(world, actor, blob: bytes) -> str:
    async with world.container.db.tenant(actor.org_id, actor.user_id) as tx:
        cipher = await world.container.keyring.cipher(tx)
        return str(cipher.decrypt("vendors.bank_account", blob))


async def test_workspace_export_is_stored_encrypted_and_downloadable_by_the_owner(world) -> None:
    founder = await world.founder("Export Pvt Ltd")
    admin = await world.member(founder, "admin", name="Asha Admin")
    await expense(founder, 1_234)
    assert (await admin.post("/trust/exports", {})).status_code == 403  # owner only
    queued = await founder.ok("post", "/trust/exports", {}, status=201)
    assert (await founder.post("/trust/exports", {})).status_code == 409
    await drain(world)
    [ready] = (await founder.ok("get", "/trust/exports"))["items"]
    assert ready["id"] == queued["id"] and ready["status"] == "ready" and ready["sha256"]
    blob = world.sql("SELECT object_id FROM data_exports WHERE id = %s", (queued["id"],))[0][0]
    assert world.sql("SELECT purpose FROM stored_objects WHERE id = %s", (blob,))[0][0] == "workspace_export"

    response = await founder.get(f"/trust/exports/{queued['id']}/download")
    assert response.status_code == 200
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    manifest = json.loads(archive.read("manifest.json"))
    assert manifest["workspace"]["id"] == str(founder.org_id) and "audit_log" in manifest["tables"]
    assert b"dek_wrapped" not in archive.read("organization.json")
    assert manifest["tables"]["audit_log"]["rows"] >= 1
    other = await world.founder("Export Other LLP")
    assert (await other.get(f"/trust/exports/{queued['id']}/download")).status_code == 404
    assert world.sql("SELECT count(*) FROM security_events WHERE org_id = %s AND kind = 'workspace_export'",
                     (founder.org_id,))[0][0] == 1


async def test_offboarding_crypto_shreds_this_tenant_only(world) -> None:
    founder = await world.founder("Shred Me Pvt Ltd")
    teammate = await world.member(founder, "admin", name="Rahul Admin")
    neighbour = await world.founder("Neighbour LLP")
    sealed = await _seal(world, founder, "50100012345678")
    neighbour_sealed = await _seal(world, neighbour, "99990000111122")
    assert await _open(world, founder, sealed) == "50100012345678"
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        stored = await storage.put(world.container, tx, b"%PDF-1.4\n%%EOF\n", filename="deed.pdf",
                                   purpose="attachment", uploaded_by=founder.user_id)

    key = await founder.ok("post", "/auth/api-keys", {"name": "CI export", "scopes": ["ledger.read"]}, status=201)
    assert (await founder.client.get("/api/v1/ledger/accounts",
                                     headers={"Authorization": f"Bearer {key['key']}"})).status_code == 200

    # Guard rails: the owner, a fresh code, and the workspace name typed exactly.
    r = await teammate.post("/trust/offboarding", {"workspace_name": "Shred Me Pvt Ltd"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "owner_required"
    r = await founder.post("/trust/offboarding", {"workspace_name": "Shred Me Ltd"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "workspace_name_mismatch"
    expire_step_up(world, founder)
    r = await founder.post("/trust/offboarding", {"workspace_name": "Shred Me Pvt Ltd"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "step_up_required"
    await founder.step_up()
    requested = await founder.ok("post", "/trust/offboarding", {"workspace_name": "Shred Me Pvt Ltd"}, status=201)
    request_id = requested["pending"]["id"]
    body = {"workspace_name": "Shred Me Pvt Ltd", "acknowledgement": lifecycle.OFFBOARD_ACKNOWLEDGEMENT}
    r = await founder.post(f"/trust/offboarding/{request_id}/confirm", body)
    assert r.status_code == 409 and r.json()["error"]["code"] == "cooling_off"

    # The cooling-off period passes.
    world.sql("UPDATE offboarding_requests SET requested_at = now() - interval '4 days', "
              "confirm_after = now() - interval '1 hour' WHERE id = %s", (request_id,))
    r = await founder.post(f"/trust/offboarding/{request_id}/confirm", {**body, "workspace_name": "shred me pvt ltd"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "workspace_name_mismatch"
    r = await founder.post(f"/trust/offboarding/{request_id}/confirm", {**body, "acknowledgement": "yes"})
    assert r.status_code == 422
    done = await founder.ok("post", f"/trust/offboarding/{request_id}/confirm", body)
    assert done["key_destroyed"] is True and done["sessions_revoked"] >= 2

    status, wrapped = world.sql("SELECT status, dek_wrapped FROM organizations WHERE id = %s", (founder.org_id,))[0]
    assert status == "offboarded" and wrapped is None
    with pytest.raises(DecryptionError):
        await _open(world, founder, sealed)
    with pytest.raises(DecryptionError):
        async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
            await storage.get(world.container, tx, stored["id"])
    assert live_sessions(world, founder.user_id) == 0 and live_sessions(world, teammate.user_id) == 0
    assert (await founder.get("/audit/log")).status_code == 401
    assert world.sql("SELECT count(*) FROM api_keys WHERE org_id = %s AND revoked_at IS NULL", (founder.org_id,))[0][0] == 0
    assert done["api_keys_revoked"] == 1
    assert (await founder.client.get("/api/v1/ledger/accounts",
                                     headers={"Authorization": f"Bearer {key['key']}"})).status_code == 401
    with pytest.raises(Exception, match="offboarded"):  # the tombstone cannot be revived
        world.sql("UPDATE organizations SET status = 'active' WHERE id = %s", (founder.org_id,))

    # The neighbour is untouched.
    assert await _open(world, neighbour, neighbour_sealed) == "99990000111122"
    assert world.sql("SELECT status, dek_wrapped IS NOT NULL FROM organizations WHERE id = %s",
                     (neighbour.org_id,))[0] == ("active", True)
    assert (await neighbour.get("/audit/log")).status_code == 200
    assert live_sessions(world, neighbour.user_id) >= 1
