"""Payment channels of any name, Razorpay by sign-in and by key, and recording what they report."""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import httpx
import pytest

from koshai import worker

from .practice import Practice, server, sign_in
from .support import razorpay_event, razorpay_headers, rows_containing

ACCOUNT = "acc_PracticeMenon01"


@pytest.fixture
def practice(world, monkeypatch) -> Practice:
    return Practice(monkeypatch, world.container.settings)


async def _items(actor, **query) -> list[dict]:
    return (await actor.ok("get", "/connectors/transactions", params=query))["items"]


async def _upload(actor, connector_id: str, text: str, mapping: dict | None = None) -> httpx.Response:
    return await actor.client.post(f"/api/v1/connectors/{connector_id}/statements", headers=actor._headers(),
                                   files={"file": ("statement.csv", text.encode(), "text/csv")},
                                   data={"mapping": json.dumps(mapping)} if mapping else {})


async def _channel(actor, name: str, **kw) -> dict:
    await actor.step_up()
    return await actor.ok("post", "/connectors/channels", {"name": name, **kw}, status=201)


async def _balance(actor, code: str) -> int:
    rows = (await actor.ok("get", "/ledger/accounts", params={"with_balances": True}))["items"]
    return next(a["balance_minor"] for a in rows if a["system_key"] == code or a["code"] == code)


# --- Razorpay -----------------------------------------------------------------------------------
async def test_razorpay_by_sign_in_imports_everything_once(world, practice) -> None:
    founder = await world.founder()
    done = await sign_in(founder, practice, "razorpay", ACCOUNT, label="Razorpay main")
    assert done["kind"] == "channel" and done["name"] == "Razorpay main"
    await worker.drain(world.container)
    items = {i["external_id"]: i for i in await _items(founder)}
    assert len(items) == 7
    first = items["pay_Practice0001"]
    assert first["state"] == "to_review" and first["settlement_ref"] == "setl_Practice0001" and first["fee_minor"] == 13924
    assert items["pay_Practice0003"]["state"] == items["pay_Practice0004"]["state"] == "not_final"
    assert items["rfnd_Practice0001"]["parent_ref"] == "pay_Practice0005"
    assert rows_containing(world.admin_url, "payer@private.example") == []

    run = await founder.ok("post", f"/connectors/{done['id']}/sync")
    assert run["status"] == "completed" and run["items_processed"] == 0
    practice.world.payments[2]["status"] = "captured"  # the authorised payment is captured later
    await founder.ok("post", f"/connectors/{done['id']}/sync")
    assert {i["external_id"]: i for i in await _items(founder)}["pay_Practice0003"]["state"] == "to_review"


async def test_razorpay_by_api_key_and_a_wrong_key(world, practice) -> None:
    founder = await world.founder()
    await founder.step_up()
    wrong = await founder.post("/connectors/razorpay/key", {"key_id": server.RAZORPAY_KEY, "key_secret": "not-the-secret"})
    assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "key_refused"
    made = await founder.ok("post", "/connectors/razorpay/key",
                            {"key_id": server.RAZORPAY_KEY, "key_secret": server.RAZORPAY_SECRET}, status=201)
    assert made["auth_kind"] == "api_key" and made["webhook_secret"].startswith("whin_")
    assert rows_containing(world.admin_url, server.RAZORPAY_SECRET) == []
    await worker.drain(world.container)
    assert len(await _items(founder)) == 7
    # Adding the same key again renews the connection instead of duplicating it.
    again = await founder.ok("post", "/connectors/razorpay/key",
                             {"key_id": server.RAZORPAY_KEY, "key_secret": server.RAZORPAY_SECRET}, status=201)
    assert again["id"] == made["id"]


async def test_one_razorpay_account_connected_twice_lists_its_money_once(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "razorpay", ACCOUNT)
    await worker.drain(world.container)
    await founder.step_up()
    await founder.ok("post", "/connectors/razorpay/key",
                     {"key_id": server.RAZORPAY_KEY, "key_secret": server.RAZORPAY_SECRET}, status=201)
    practice.world.payments[2]["status"] = "captured"
    await worker.drain(world.container)
    items = await _items(founder)
    assert len(items) == 7
    # News from the second connection still moves the shared item forward.
    assert {i["external_id"]: i for i in items}["pay_Practice0003"]["state"] == "to_review"


async def test_payment_to_invoice_then_settlement_to_bank_balances_the_clearing_account(world, practice) -> None:
    founder = await world.founder()
    customer = await founder.ok("post", "/commerce/customers", {"name": "Northwind", "state_code": "KA", "registration": "unregistered"}, status=201)
    await sign_in(founder, practice, "razorpay", ACCOUNT)
    await worker.drain(world.container)
    items = {i["external_id"]: i for i in await _items(founder)}
    for ref in ("pay_Practice0001", "pay_Practice0002"):
        done = await founder.ok("post", f"/connectors/transactions/{items[ref]['id']}/record", {"customer_id": customer["id"]})
        assert done["state"] == "recorded" and done["payment_id"]
    settlement = items["setl_Practice0001"]
    done = await founder.ok("post", f"/connectors/transactions/{settlement['id']}/record", {"account": "bank_primary"})
    assert done["state"] == "recorded"
    assert await _balance(founder, "gateway_clearing") == 0
    assert await _balance(founder, "bank_primary") == settlement["amount_minor"]
    assert await _balance(founder, "gateway_fees") == 708000 - settlement["amount_minor"]
    twice = await founder.post(f"/connectors/transactions/{settlement['id']}/record", {"account": "bank_primary"})
    assert twice.status_code == 409


async def test_the_webhook_and_the_import_never_record_the_same_payment_twice(world, practice) -> None:
    founder = await world.founder()
    customer = await founder.ok("post", "/commerce/customers", {"name": "Northwind", "state_code": "KA", "registration": "unregistered"}, status=201)
    done = await sign_in(founder, practice, "razorpay", ACCOUNT)
    await worker.drain(world.container)
    item = next(i for i in await _items(founder) if i["external_id"] == "pay_Practice0002")
    await founder.ok("post", f"/connectors/transactions/{item['id']}/record", {"account": "4000"})
    body = json.loads(razorpay_event("payment.captured", "pay_Practice0002", amount=118000, notes={"koshai_customer_id": customer["id"]}))
    raw = json.dumps({**body, "account_id": ACCOUNT}).encode()
    r = await founder.client.post("/api/v1/hooks/razorpay-app", content=raw, headers=razorpay_headers(server.WEBHOOK_SECRET, raw, "evt_1"))
    assert r.status_code == 200 and r.json()["delivered"] >= 1, r.text
    assert world.sql("SELECT count(*) FROM payments WHERE org_id = %s", (founder.org_id,))[0][0] == 0
    bad = await founder.client.post("/api/v1/hooks/razorpay-app", content=raw, headers=razorpay_headers("wrong", raw, "evt_2"))
    assert bad.status_code == 403

    gone = json.dumps({"event": "account.app.authorization_revoked", "account_id": ACCOUNT, "created_at": int(time.time())}).encode()
    await founder.client.post("/api/v1/hooks/razorpay-app", content=gone, headers=razorpay_headers(server.WEBHOOK_SECRET, gone, "evt_3"))
    assert (await founder.ok("get", f"/connectors/{done['id']}"))["status"] == "needs_reauth"


async def test_razorpay_sign_in_near_expiry_is_renewed_and_the_new_token_kept(world, practice, monkeypatch) -> None:
    from koshai.modules.connectors import razorpay

    founder = await world.founder()
    done = await sign_in(founder, practice, "razorpay", ACCOUNT)
    await worker.drain(world.container)
    monkeypatch.setattr(razorpay, "RENEW_BEFORE_SECONDS", 100 * 86400)
    for _ in range(2):  # a refresh token works once, so the second run proves the new one was saved
        assert (await founder.ok("post", f"/connectors/{done['id']}/sync"))["status"] == "completed"
    await practice.act(f"end/razorpay/{ACCOUNT}")
    assert (await founder.ok("post", f"/connectors/{done['id']}/sync"))["status"] == "needs_reauth"


async def test_disconnect_razorpay_keeps_the_transactions(world, practice) -> None:
    founder = await world.founder()
    done = await sign_in(founder, practice, "razorpay", ACCOUNT)
    await worker.drain(world.container)
    out = await founder.ok("post", f"/connectors/{done['id']}/disconnect")
    assert out["status"] == "disabled" and out["revoked"] is True and out["has_credentials"] is False
    assert len(await _items(founder)) == 7
    assert (await sign_in(founder, practice, "razorpay", ACCOUNT))["id"] == done["id"]


# --- any channel, by name -----------------------------------------------------------------------
async def test_any_channel_can_be_added_and_fed_by_statement(world) -> None:
    founder = await world.founder()
    made = await _channel(founder, "PhonePe Business")
    csv = "Date,Description,Amount\n01/12/2026,Order 1001,1180.00\n02/12/2026,Order 1002,590.50\n02/12/2026,Order 1002,590.50\n03/12/2026,Refund 1001,-1180.00\n"
    first = await _upload(founder, made["id"], csv)
    assert first.status_code == 201 and first.json()["new"] == 4, first.text
    assert (await _upload(founder, made["id"], csv)).json()["new"] == 0
    more = await _upload(founder, made["id"], csv + "04/12/2026,Order 1003,20.00\n")
    assert more.json()["new"] == 1
    items = await _items(founder, connector_id=made["id"])
    assert sorted((i["kind"], i["amount_minor"]) for i in items) == [
        ("debit", 118000), ("payment", 2000), ("payment", 59050), ("payment", 59050), ("payment", 118000)]
    same = await founder.post("/connectors/channels", {"name": "phonepe business"})
    assert same.status_code == 409


async def test_a_bank_statement_with_debit_and_credit_columns_posts_to_its_own_account(world) -> None:
    founder = await world.founder()
    account = await founder.ok("post", "/ledger/accounts", {"code": "1015", "name": "ICICI Current", "type": "asset", "subtype": "bank"}, status=201)
    made = await _channel(founder, "ICICI Current", type="bank", account=account["id"])
    unknown = await _upload(founder, made["id"], "When,What,Out,In\n05/12/2026,Rent December,25000.00,\n06/12/2026,NEFT Northwind,,50000.00\n")
    assert unknown.status_code == 422 and unknown.json()["error"]["code"] == "statement_mapping_required"
    ok = await _upload(founder, made["id"], "When,What,Out,In\n05/12/2026,Rent December,25000.00,\n06/12/2026,NEFT Northwind,,50000.00\n",
                       {"date": "When", "description": "What", "debit": "Out", "credit": "In"})
    assert ok.status_code == 201, ok.text
    for item in await _items(founder, connector_id=made["id"]):
        target = "6210" if item["kind"] == "debit" else "4000"
        assert (await founder.ok("post", f"/connectors/transactions/{item['id']}/record", {"account": target}))["state"] == "recorded"
    assert await _balance(founder, "1015") == 2500000
    totals = await founder.ok("get", "/connectors/transactions/totals")
    assert totals["to_review"] == 0


async def test_the_same_transfer_seen_by_gateway_and_bank_is_recorded_once(world, practice) -> None:
    founder = await world.founder()
    await sign_in(founder, practice, "razorpay", ACCOUNT)
    await worker.drain(world.container)
    settlement = next(i for i in await _items(founder) if i["kind"] == "settlement")
    await founder.ok("post", f"/connectors/transactions/{settlement['id']}/record", {"account": "bank_primary"})
    bank = await _channel(founder, "HDFC Current", type="bank")
    rupees = f"{settlement['amount_minor'] / 100:.2f}"
    await _upload(founder, bank["id"], f"Date,Narration,Debit,Credit\n10/12/2026,NEFT RAZORPAY {settlement['utr']},,{rupees}\n")
    line = (await _items(founder, connector_id=bank["id"]))[0]
    r = await founder.post(f"/connectors/transactions/{line['id']}/record", {"account": "4000"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "same_transfer"
    assert (await founder.ok("patch", f"/connectors/transactions/{line['id']}", {"ignored": True}))["state"] == "ignored"


async def test_any_system_can_send_transactions_through_the_signed_webhook(world) -> None:
    founder = await world.founder()
    made = await _channel(founder, "Cashfree")
    assert made["webhook_path"] == f"/api/v1/inbound/{made['id']}"

    async def send(payload: dict, secret: str = made["webhook_secret"]) -> httpx.Response:
        raw, ts = json.dumps(payload).encode(), str(int(time.time()))
        sig = hmac.new(secret.encode(), f"{ts}.".encode() + raw, hashlib.sha256).hexdigest()
        return await founder.client.post(made["webhook_path"], content=raw, headers={
            "Content-Type": "application/json", "X-Kosh-Timestamp": ts, "X-Kosh-Signature": f"sha256={sig}"})

    txn = {"id": "cf_1", "kind": "payment", "amount_minor": 125000, "reference": "Order 7", "status": "pending"}
    assert (await send({"id": "e1", "transaction": txn})).status_code == 200
    assert (await _items(founder))[0]["state"] == "not_final"
    assert (await send({"id": "e2", "transaction": {**txn, "status": "settled"}})).status_code == 200
    await send({"id": "e3", "transaction": {**txn, "status": "pending"}})  # old news arriving late
    items = await _items(founder)
    assert len(items) == 1 and items[0]["state"] == "to_review"
    assert (await send({"id": "e4", "transaction": {"id": "x", "amount_minor": -5}})).status_code == 422
    assert (await send({"id": "e5", "transaction": txn}, secret="whin_wrong")).status_code == 403


async def test_in_a_team_a_recorded_transaction_waits_for_approval(world) -> None:
    founder = await world.founder()
    await world.member(founder, "finance_manager")
    made = await _channel(founder, "Paytm")
    await _upload(founder, made["id"], "Date,Description,Amount\n01/12/2026,Order 1,100.00\n")
    item = (await _items(founder))[0]
    done = await founder.ok("post", f"/connectors/transactions/{item['id']}/record", {"account": "4000"})
    assert done["state"] == "awaiting_approval"


async def test_channels_stay_inside_their_workspace(world) -> None:
    founder, other = await world.founder(), await world.founder("Other Co")
    made = await _channel(founder, "PayU")
    await _upload(founder, made["id"], "Date,Description,Amount\n01/12/2026,Order 1,100.00\n")
    item = (await _items(founder))[0]
    assert await _items(other) == []
    assert (await other.post(f"/connectors/transactions/{item['id']}/record", {"account": "4000"})).status_code == 404
    assert (await _upload(other, made["id"], "Date,Description,Amount\n01/12/2026,Order 1,100.00\n")).status_code == 404
