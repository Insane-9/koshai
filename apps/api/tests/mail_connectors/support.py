"""Builders shared by the mail / connectors tests."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from email.message import EmailMessage
from typing import Any

import psycopg

EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
TINY_PDF = (b"%PDF-1.4\n1 0 obj<< /Type /Catalog /Pages 2 0 R >>endobj\n2 0 obj<< /Type /Pages /Kids [] /Count 0 >>"
            b"endobj\ntrailer<< /Root 1 0 R >>\n%%EOF\n")


def build_mail(*, sender: str, subject: str, body: str, auth: str | None = "mx.koshai.example; spf=pass "
               "smtp.mailfrom={dom}; dkim=pass header.d={dom}; dmarc=pass header.from={dom}",
               attachments: list[tuple[str, str, bytes]] | None = None, message_id: str | None = None,
               extra_headers: dict[str, str] | None = None, html: str | None = None) -> bytes:
    msg = EmailMessage()
    dom = sender.rsplit("@", 1)[1]
    if auth is not None:
        msg["Authentication-Results"] = auth.format(dom=dom)
    for key, value in (extra_headers or {}).items():
        msg[key] = value
    msg["From"] = f"Sender <{sender}>"
    msg["To"] = "ap@acme.example.com"
    msg["Subject"] = subject
    msg["Message-ID"] = message_id or f"<{uuid.uuid4().hex}@{dom}>"
    msg.set_content(body)
    if html is not None:
        msg.add_alternative(html, subtype="html")
    for filename, ctype, data in attachments or []:
        main, _, sub = ctype.partition("/")
        msg.add_attachment(data, maintype=main, subtype=sub, filename=filename)
    return msg.as_bytes()


def relay_headers(mailbox_id: Any, secret: str, raw: bytes, *, ts: int | None = None,
                  signature: str | None = None) -> dict[str, str]:
    stamp = str(ts if ts is not None else int(time.time()))
    sig = signature or hmac.new(secret.encode(), f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
    return {"Content-Type": "message/rfc822", "X-Kosh-Mailbox": str(mailbox_id), "X-Kosh-Timestamp": stamp,
            "X-Kosh-Signature": f"sha256={sig}"}


async def relay_mailbox(actor: Any, email: str = "ap@acme.example.com") -> dict[str, Any]:
    await actor.step_up()
    return await actor.ok("post", "/mail/mailboxes", {"provider": "manual_relay", "email": email}, status=201)


async def send_relay(actor: Any, mailbox: dict[str, Any], raw: bytes, **kw: Any) -> Any:
    headers = relay_headers(mailbox["id"], mailbox["inbound_secret"], raw, **kw)
    return await actor.client.post("/api/v1/inbound/email", content=raw, headers=headers)


def razorpay_headers(secret: str, raw: bytes, event_id: str, signature: str | None = None) -> dict[str, str]:
    sig = signature or hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return {"Content-Type": "application/json", "X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": event_id}


def razorpay_event(event: str, payment_id: str, *, amount: int = 118_000, created_at: int | None = None,
                   notes: Any = None, fee: int = 2_360) -> bytes:
    stamp = created_at if created_at is not None else int(time.time())
    entity = {"id": payment_id, "entity": "payment", "amount": amount, "currency": "INR",
              "status": event.split(".")[-1], "order_id": "order_X", "email": "payer@example.com",
              "contact": "+919999999999", "notes": notes if notes is not None else [], "fee": fee, "tax": 360,
              "created_at": stamp}
    body = {"entity": "event", "account_id": "acc_test", "event": event, "contains": ["payment"],
            "payload": {"payment": {"entity": entity}}, "created_at": stamp}
    return json.dumps(body).encode()


def stripe_headers(secret: str, raw: bytes, *, ts: int | None = None, extra_bad: bool = False,
                   signature: str | None = None) -> dict[str, str]:
    stamp = ts if ts is not None else int(time.time())
    sig = signature or hmac.new(secret.encode(), f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
    parts = [f"t={stamp}"] + (["v1=" + "0" * 64] if extra_bad else []) + [f"v1={sig}"]
    return {"Content-Type": "application/json", "Stripe-Signature": ",".join(parts)}


def stripe_event(event_id: str, kind: str, pi: str, *, amount: int = 50_000, metadata: dict[str, str] | None = None,
                 created: int | None = None) -> bytes:
    obj = {"id": pi, "object": "payment_intent", "amount": amount, "amount_received": amount, "currency": "inr",
           "metadata": metadata or {}, "receipt_email": "payer@example.com"}
    return json.dumps({"id": event_id, "object": "event", "type": kind, "created": created or int(time.time()),
                       "livemode": False, "data": {"object": obj}}).encode()


def rows_containing(admin_url: str, needle: str) -> list[str]:
    """Every table.column in the public schema whose value contains ``needle`` (text, or raw bytes for bytea)."""
    hits: list[str] = []
    with psycopg.connect(admin_url, autocommit=True) as conn:
        cols = conn.execute(
            "SELECT c.table_name, c.column_name, c.data_type FROM information_schema.columns c "
            "JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
            "WHERE c.table_schema = 'public' AND t.table_type = 'BASE TABLE' "
            "AND c.data_type IN ('text', 'jsonb', 'json', 'character varying', 'character', 'ARRAY', 'bytea')").fetchall()
        for table, column, dtype in cols:
            if dtype == "bytea":
                sql = f'SELECT count(*) FROM public."{table}" WHERE position(%s IN "{column}") > 0'
                param: Any = needle.encode()
            else:
                sql = f'SELECT count(*) FROM public."{table}" WHERE "{column}"::text LIKE %s'
                param = f"%{needle}%"
            found = conn.execute(sql, (param,)).fetchone()
            if found and found[0]:
                hits.append(f"{table}.{column}")
    return hits
