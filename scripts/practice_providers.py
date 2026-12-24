"""A practice Google, Microsoft and Razorpay, for testing sign-in without any real account.

It speaks the same OAuth and API dialect as the real ones (single-use codes, PKCE, client secrets, rotating
refresh tokens, history ids, delta links, paging, admin approval) over invented people, mail and payments.
Its pages say plainly that they are not the real thing. Nothing leaves this computer.

    python scripts/dev.py --practice-logins       # starts it on port 9400 and points KoshAI at it

``POST /_practice/...`` lets a test add mail, end a sign-in or make a provider forget KoshAI's place.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from typing import Any
from urllib.parse import parse_qs, unquote, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

CLIENT_ID, CLIENT_SECRET = "practice-client", "practice-secret-not-real"
WEBHOOK_SECRET = "practice-webhook-secret-not-real"  # noqa: S105
RAZORPAY_KEY, RAZORPAY_SECRET = "rzp_test_Practice0001", "practice-key-secret"
PAGE = 10


def mail(sender: str, subject: str, body: str, *, to: str, when: datetime, server: str = "mx.google.com",
         auth: str = "pass") -> bytes:
    msg = EmailMessage()
    dom = sender.rsplit("@", 1)[1]
    checks = f"spf={auth} smtp.mailfrom={dom}; dkim={auth} header.d={dom}; dmarc={auth} header.from={dom}"
    msg["Authentication-Results"] = f"{server}; {checks}" if server else checks
    msg["From"], msg["To"], msg["Subject"] = f"{dom.split('.')[0].title()} <{sender}>", to, subject
    msg["Date"] = when.strftime("%a, %d %b %Y %H:%M:%S +0000")
    msg["Message-ID"] = f"<{hashlib.sha256((to + sender + subject + body).encode()).hexdigest()[:24]}@{dom}>"
    msg.set_content(body)
    return msg.as_bytes()


@dataclass
class Stored:
    id: str
    raw: bytes
    when: datetime
    seq: int
    labels: list[str] = field(default_factory=lambda: ["INBOX"])


@dataclass
class Box:
    email: str
    name: str
    needs_admin: bool = False
    messages: list[Stored] = field(default_factory=list)
    seq: int = 1000
    forgets_before: int = 0  # history older than this is "lost"

    def add(self, raw: bytes, when: datetime, labels: list[str] | None = None) -> Stored:
        self.seq += 1
        item = Stored(hashlib.sha256(f"{self.email}{self.seq}".encode()).hexdigest()[:16], raw, when, self.seq, labels or ["INBOX"])
        self.messages.append(item)
        return item


class World:
    def __init__(self) -> None:
        self.codes: dict[str, dict[str, Any]] = {}
        self.access: dict[str, dict[str, Any]] = {}
        self.refresh: dict[str, dict[str, Any]] = {}
        self.approved_tenants: set[str] = set()
        self.busy = 0  # answer this many API calls with "try later"
        self.boxes: dict[str, dict[str, Box]] = {"google": {}, "microsoft": {}}
        self.payments: list[dict[str, Any]] = []
        self.refunds: list[dict[str, Any]] = []
        self.settlements: list[dict[str, Any]] = []
        self.recon: list[dict[str, Any]] = []
        self._seed()

    def _seed(self) -> None:
        now = datetime.now(UTC)
        ours = Box("asha@menonmachines.example", "Asha Menon")
        second = Box("accounts@menonmachines.example", "Menon Accounts")
        client = Box("asha.menon@northwind-client.example", "Asha Menon (Northwind)")
        locked = Box("asha@contoso-locked.example", "Asha Menon (Contoso)", needs_admin=True)
        self.boxes["google"] = {b.email: b for b in (ours, second)}
        self.boxes["microsoft"] = {b.email: b for b in (client, locked)}

        def put(box: Box, days: float, sender: str, subject: str, body: str, **kw: Any) -> None:
            when = now - timedelta(days=days)
            server = "mx.google.com" if box.email in self.boxes["google"] else ""
            box.add(mail(sender, subject, body, to=box.email, when=when, server=server, **kw), when)

        put(ours, 20, "billing@cloudhost.example", "Invoice CH-2291 from CloudHost",
            "Hello,\nPlease find invoice CH-2291 for cloud hosting.\nAmount due: INR 11,800.00 including GST of INR 1,800.00.\nDue date: 15 January 2027.\n")
        put(ours, 12, "ravi@friends.example", "Trek photos", "The photos from Sunday are up. Same place next month?\n")
        put(ours, 9, "alerts@hdfcbank.example", "Payment received in your account",
            "Dear customer, INR 59,000.00 has been credited to your account ending 4321 by NEFT.\n")
        put(ours, 5, "accounts@cl0udhost.example", "Change of bank account details",
            "Our bank account details have changed. Please update your records and pay all invoices to the new account.\n",
            auth="fail")
        put(ours, 40, "billing@oldvendor.example", "Invoice OV-1", "Invoice OV-1. Amount due: INR 500.00\n")
        for n in range(14):
            put(second, 3 + n / 10, "noreply@newsletter.example", f"Weekly digest {n + 1}", "Ten stories you may have missed.\n")
        put(second, 2, "ar@papermart.example", "Tax invoice PM-778",
            "Tax invoice PM-778 for office stationery.\nTotal amount: INR 2,360.00 including GST.\n")
        put(client, 6, "ap@northwind-client.example", "Remittance advice for invoice INV-104",
            "We have paid invoice INV-104. Payment amount: USD 1,200.00 by wire transfer.\n")
        put(client, 4, "events@northwind-client.example", "Holiday party", "Join us on Friday at six.\n")
        self._seed_razorpay(now)

    def _seed_razorpay(self, now: datetime) -> None:
        def stamp(days: float) -> int:
            return int((now - timedelta(days=days)).timestamp())

        def pay(n: int, days: float, amount: int, status: str, text: str, method: str = "upi", settled: str | None = None) -> None:
            fee = amount * 236 // 10000 if status in ("captured", "refunded") else 0
            self.payments.append({
                "id": f"pay_Practice{n:04d}", "entity": "payment", "amount": amount, "currency": "INR", "status": status,
                "method": method, "description": text, "email": "payer@private.example", "contact": "+919999999999",
                "notes": [], "fee": fee, "tax": fee * 18 // 118, "created_at": stamp(days)})
            if settled:
                self.recon.append({"entity_id": f"pay_Practice{n:04d}", "type": "payment", "settlement_id": settled,
                                   "settlement_utr": "UTRPRACTICE0001", "credit": amount - fee, "debit": 0, "day": stamp(8)})

        pay(1, 10, 590000, "captured", "Website design, invoice INV-0001", settled="setl_Practice0001")
        pay(2, 10, 118000, "captured", "Monthly support", "card", settled="setl_Practice0001")
        pay(3, 4, 250000, "authorized", "Workshop seat")
        pay(4, 3, 75000, "failed", "Workshop seat")
        pay(5, 2, 354000, "refunded", "Annual plan", "netbanking")
        self.refunds.append({"id": "rfnd_Practice0001", "entity": "refund", "amount": 354000, "currency": "INR",
                             "payment_id": "pay_Practice0005", "status": "processed", "created_at": stamp(1)})
        fees = sum(p["fee"] for p in self.payments[:2])
        self.settlements.append({"id": "setl_Practice0001", "entity": "settlement", "amount": 708000 - fees, "status": "processed",
                                 "fees": 0, "tax": 0, "utr": "UTRPRACTICE0001", "created_at": stamp(8)})

    # --- tokens
    def grant(self, provider: str, account: str, scope: str, challenge: str | None, redirect: str) -> str:
        code = secrets.token_urlsafe(16)
        self.codes[code] = {"provider": provider, "account": account, "scope": scope, "challenge": challenge,
                            "redirect": redirect, "until": time.time() + 300}
        return code

    def tokens(self, provider: str, account: str, scope: str) -> dict[str, Any]:
        access, refresh = f"at_{secrets.token_urlsafe(18)}", f"rt_{secrets.token_urlsafe(18)}"
        life = 7862400 if provider == "razorpay" else 3599
        who = {"provider": provider, "account": account, "scope": scope}
        self.access[access] = {**who, "until": time.time() + life}
        self.refresh[refresh] = who
        out = {"access_token": access, "refresh_token": refresh, "expires_in": life, "token_type": "Bearer", "scope": scope}
        return out | ({"razorpay_account_id": account, "public_token": "rzp_test_oauth_practice"} if provider == "razorpay" else {})


def _page(provider: str, title: str, inner: str) -> HTMLResponse:
    return HTMLResponse(f"""<!doctype html><html lang="en"><meta name="viewport" content="width=device-width"><title>Practice {provider} sign-in</title>
<style>body{{font:16px system-ui;background:#eef1f5;margin:0;display:grid;place-items:center;min-height:100vh;color:#1d2733}}
main{{background:#fff;border:1px solid #d5dbe3;border-radius:14px;padding:28px;width:min(420px,88vw)}}
.note{{background:#fff4d6;border:1px solid #ecd28a;border-radius:9px;padding:9px 12px;font-size:13.5px;margin-bottom:18px}}
h1{{font-size:21px;margin:0 0 6px}}p{{color:#54606e;font-size:14.5px;margin:0 0 16px}}
button{{display:block;width:100%;text-align:left;font:inherit;background:#fff;border:1px solid #cbd3dd;border-radius:10px;padding:12px 14px;margin-top:9px;cursor:pointer}}
button:hover{{background:#f4f7fa}}small{{display:block;color:#66717f}}.plain{{border:0;color:#54606e;text-align:center}}</style>
<main><div class="note"><b>Practice page.</b> This is not {provider}. The accounts are invented.</div><h1>{title}</h1>{inner}</main></html>""")


def create_app(world: World | None = None) -> FastAPI:
    app = FastAPI(title="Practice providers")
    w = world or World()
    app.state.world = w

    # --- sign-in pages ---------------------------------------------------------------
    def choose(provider: str, request: Request, people: list[tuple[str, str]]) -> Response:
        q = dict(request.query_params)
        if q.get("client_id") != CLIENT_ID or q.get("response_type") != "code" or not q.get("state"):
            return _page(provider, "This app is not registered", "<p>Unknown client or missing state.</p>")
        if provider != "Razorpay" and q.get("code_challenge_method") != "S256":
            return _page(provider, "Request refused", "<p>PKCE is missing.</p>")
        keep = "".join(f'<input type="hidden" name="{html.escape(k)}" value="{html.escape(v)}">' for k, v in q.items())
        hint = q.get("login_hint")
        people = sorted(people, key=lambda x: x[0] != hint)
        rows = "".join(f'<button name="account" value="{html.escape(a)}">{html.escape(n)}<small>{html.escape(a)}</small></button>'
                       for a, n in people)
        ask = "read your payments" if provider == "Razorpay" else "read your mail"
        return _page(provider, "Choose an account", f"<p>KoshAI wants to {ask}. It cannot change anything.</p>"
                     f'<form method="post">{keep}{rows}<button class="plain" name="account" value="">Cancel</button></form>')

    async def chosen(key: str, request: Request) -> Response:
        form = {k: v[0] for k, v in parse_qs((await request.body()).decode(), keep_blank_values=True).items()}
        back, state, account = form["redirect_uri"], form["state"], form.get("account", "")
        if not account:
            return RedirectResponse(f"{back}?{urlencode({'error': 'access_denied', 'state': state})}", 302)
        if key == "microsoft" and w.boxes[key][account].needs_admin and account not in w.approved_tenants:
            text = "AADSTS90094: The grant requires administrator permission."
            return RedirectResponse(f"{back}?{urlencode({'error': 'access_denied', 'error_description': text, 'state': state})}", 302)
        code = w.grant(key, account, form.get("scope", ""), form.get("code_challenge"), back)
        return RedirectResponse(f"{back}?{urlencode({'code': code, 'state': state})}", 302)

    @app.get("/google/o/oauth2/v2/auth")
    async def google_page(request: Request) -> Response:
        return choose("Google", request, [(b.email, b.name) for b in w.boxes["google"].values()])

    @app.post("/google/o/oauth2/v2/auth")
    async def google_chosen(request: Request) -> Response:
        return await chosen("google", request)

    @app.get("/microsoft/common/oauth2/v2.0/authorize")
    async def microsoft_page(request: Request) -> Response:
        return choose("Microsoft", request, [(b.email, b.name) for b in w.boxes["microsoft"].values()])

    @app.post("/microsoft/common/oauth2/v2.0/authorize")
    async def microsoft_chosen(request: Request) -> Response:
        return await chosen("microsoft", request)

    @app.get("/microsoft/organizations/v2.0/adminconsent")
    async def admin(request: Request) -> Response:
        w.approved_tenants |= {b.email for b in w.boxes["microsoft"].values() if b.needs_admin}
        q = {"admin_consent": "True", "tenant": "practice-tenant", "state": request.query_params.get("state", "")}
        return RedirectResponse(f"{request.query_params['redirect_uri']}?{urlencode(q)}", 302)

    @app.get("/razorpay/authorize")
    async def razorpay_page(request: Request) -> Response:
        return choose("Razorpay", request, [("acc_PracticeMenon01", "Menon Machines")])

    @app.post("/razorpay/authorize")
    async def razorpay_chosen(request: Request) -> Response:
        return await chosen("razorpay", request)

    # --- tokens ----------------------------------------------------------------------
    def token(key: str, body: dict[str, str]) -> Response:
        if body.get("client_id") != CLIENT_ID or body.get("client_secret") != CLIENT_SECRET:
            return JSONResponse({"error": "invalid_client"}, 401)
        bad = JSONResponse({"error": "invalid_grant"}, 400)
        if body.get("grant_type") == "authorization_code":
            grant = w.codes.pop(body.get("code", ""), None)  # single use
            if grant is None or grant["provider"] != key or grant["until"] < time.time() or grant["redirect"] != body.get("redirect_uri"):
                return bad
            if key != "razorpay":
                digest = hashlib.sha256(body.get("code_verifier", "").encode()).digest()
                if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != grant["challenge"]:
                    return bad
            return JSONResponse(w.tokens(key, grant["account"], grant["scope"]))
        if body.get("grant_type") == "refresh_token":
            who = w.refresh.get(body.get("refresh_token", ""))
            if who is None or who["provider"] != key:
                return bad
            fresh = w.tokens(key, who["account"], who["scope"])
            if key == "google":  # Google keeps the same refresh token and does not send it again
                w.refresh.pop(fresh.pop("refresh_token"))
            elif key == "razorpay":  # Razorpay's old one stops working at once
                w.refresh.pop(body["refresh_token"])
                fresh.pop("razorpay_account_id")
            return JSONResponse(fresh)
        return JSONResponse({"error": "unsupported_grant_type"}, 400)

    async def form(request: Request) -> dict[str, str]:
        return {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}

    @app.post("/google/token")
    async def google_token(request: Request) -> Response:
        return token("google", await form(request))

    @app.post("/google/revoke")
    async def google_revoke(request: Request) -> Response:
        who = w.refresh.pop((await form(request)).get("token", ""), None)
        if who is None:
            return JSONResponse({"error": "invalid_token"}, 400)
        end(who["provider"], who["account"])
        return JSONResponse({})

    @app.post("/microsoft/common/oauth2/v2.0/token")
    async def microsoft_token(request: Request) -> Response:
        return token("microsoft", await form(request))

    @app.post("/razorpay/token")
    async def razorpay_token(request: Request) -> Response:
        return token("razorpay", await request.json())

    @app.post("/razorpay/revoke")
    async def razorpay_revoke(request: Request) -> Response:
        who = w.refresh.pop((await request.json()).get("token", ""), None)
        if who:
            end(who["provider"], who["account"])
        return JSONResponse({"message": "Token Revoked"})

    def end(provider: str, account: str) -> None:
        for table in (w.access, w.refresh):
            for key in [k for k, v in table.items() if v["provider"] == provider and v["account"] == account]:
                del table[key]

    def caller(request: Request, provider: str) -> dict[str, Any] | Response:
        if w.busy > 0:
            w.busy -= 1
            return JSONResponse({"error": {"message": "rateLimitExceeded"}}, 429, headers={"Retry-After": "1"})
        who = w.access.get(request.headers.get("authorization", "").removeprefix("Bearer "))
        if who is None or who["provider"] != provider or who["until"] < time.time():
            return JSONResponse({"error": {"code": 401, "status": "UNAUTHENTICATED"}}, 401)
        return who

    # --- Gmail -----------------------------------------------------------------------
    @app.get("/google/gmail/v1/users/me/{path:path}")
    async def gmail(path: str, request: Request) -> Response:
        who = caller(request, "google")
        if isinstance(who, Response):
            return who
        if "gmail.readonly" not in who["scope"]:
            return JSONResponse({"error": {"code": 403, "message": "insufficientPermissions"}}, 403)
        box, q = w.boxes["google"][who["account"]], request.query_params
        size, start = min(int(q.get("maxResults", 100)), PAGE), int(q.get("pageToken", 0))
        if path == "profile":
            return JSONResponse({"emailAddress": box.email, "historyId": str(box.seq)})
        if path == "messages":
            since = next((int(x[6:]) for x in q.get("q", "").split() if x.startswith("after:")), 0)
            found = sorted((m for m in box.messages if m.when.timestamp() >= since), key=lambda m: m.when, reverse=True)
            out: dict[str, Any] = {"messages": [{"id": m.id} for m in found[start:start + size]]}
            return JSONResponse(out | ({"nextPageToken": str(start + size)} if start + size < len(found) else {}))
        if path == "history":
            begin = int(q["startHistoryId"])
            if begin < box.forgets_before:
                return JSONResponse({"error": {"code": 404}}, 404)
            fresh = [m for m in box.messages if m.seq > begin]
            records = [{"id": str(m.seq), "messagesAdded": [{"message": {"id": m.id, "labelIds": m.labels}}]}
                       for m in fresh[start:start + size]]
            out = {"historyId": str(box.seq)} | ({"history": records} if records else {})
            return JSONResponse(out | ({"nextPageToken": str(start + size)} if start + size < len(fresh) else {}))
        found_one = next((m for m in box.messages if path == f"messages/{m.id}"), None)
        if found_one is None:
            return JSONResponse({"error": {"code": 404}}, 404)
        return JSONResponse({"id": found_one.id, "raw": base64.urlsafe_b64encode(found_one.raw).decode().rstrip("=")})

    # --- Microsoft Graph -------------------------------------------------------------
    @app.get("/microsoft/v1.0/{path:path}")
    async def graph(path: str, request: Request) -> Response:
        who = caller(request, "microsoft")
        if isinstance(who, Response):
            return who
        box, q = w.boxes["microsoft"][who["account"]], request.query_params
        if path == "me":
            return JSONResponse({"mail": box.email, "userPrincipalName": box.email})
        if path == "me/mailFolders/inbox/messages/delta":
            here = str(request.url).split("?")[0]
            if "$deltatoken" in q:
                begin = int(q["$deltatoken"])
                if begin < box.forgets_before:
                    return JSONResponse({"error": {"code": "syncStateNotFound"}}, 410)
                fresh, tail = [m for m in box.messages if m.seq > begin], f"after{begin}"
            elif "$skiptoken" in q:
                offset, _, rule = q["$skiptoken"].partition("~")
                since = float(rule)
                return page(here, [m for m in box.messages if m.when.timestamp() >= since], int(offset), rule, box)
            else:
                since = datetime.fromisoformat(q["$filter"].split(" ge ")[1]).timestamp()
                return page(here, [m for m in box.messages if m.when.timestamp() >= since], 0, str(since), box)
            del tail
            return JSONResponse({"value": [{"id": m.id, "isDraft": False} for m in fresh],
                                 "@odata.deltaLink": f"{here}?$deltatoken={box.seq}"})
        parts = path.split("/")
        if len(parts) == 4 and parts[:2] == ["me", "messages"] and parts[3] == "$value":
            found = next((m for m in box.messages if m.id == unquote(parts[2])), None)
            if found:
                return Response(found.raw, media_type="text/plain")
        return JSONResponse({"error": {"code": "ErrorItemNotFound"}}, 404)

    def page(here: str, found: list[Stored], offset: int, rule: str, box: Box) -> Response:
        out: dict[str, Any] = {"value": [{"id": m.id, "isDraft": False} for m in found[offset:offset + PAGE]]}
        if offset + PAGE < len(found):
            out["@odata.nextLink"] = f"{here}?$skiptoken={offset + PAGE}~{rule}"
        else:
            out["@odata.deltaLink"] = f"{here}?$deltatoken={box.seq}"
        return JSONResponse(out)

    # --- Razorpay --------------------------------------------------------------------
    @app.get("/razorpay/v1/{path:path}")
    async def razorpay(path: str, request: Request) -> Response:
        auth = request.headers.get("authorization", "")
        if auth.startswith("Basic "):
            if base64.b64decode(auth[6:]).decode() != f"{RAZORPAY_KEY}:{RAZORPAY_SECRET}":
                return JSONResponse({"error": {"code": "BAD_REQUEST_ERROR", "description": "Authentication failed"}}, 401)
        else:
            who = caller(request, "razorpay")
            if isinstance(who, Response):
                return who
        q = request.query_params
        table = {"payments": w.payments, "refunds": w.refunds, "settlements/": w.settlements}.get(path)
        if path == "settlements/recon/combined":
            ist = timedelta(hours=5, minutes=30)
            want = (int(q["year"]), int(q["month"]), int(q["day"]))
            days = [(r, datetime.fromtimestamp(r["day"], UTC) + ist) for r in w.recon]
            found = [{k: v for k, v in r.items() if k != "day"} for r, d in days if (d.year, d.month, d.day) == want]
        elif table is None:
            return JSONResponse({"error": {"code": "NOT_FOUND"}}, 404)
        else:
            low, high = int(q.get("from", 0)), int(q.get("to", 2**40))
            found = sorted((x for x in table if low <= x["created_at"] <= high), key=lambda x: -x["created_at"])
        skip, count = int(q.get("skip", 0)), int(q.get("count", 10))
        return JSONResponse({"entity": "collection", "count": len(found[skip:skip + count]), "items": found[skip:skip + count]})

    # --- for tests -------------------------------------------------------------------
    @app.post("/_practice/mail")
    async def add_mail(request: Request) -> Response:
        b = await request.json()
        box = w.boxes[b["provider"]][b["email"]]
        now = datetime.now(UTC)
        raw = mail(b["sender"], b["subject"], b["body"], to=box.email, when=now,
                   server="mx.google.com" if b["provider"] == "google" else "", auth=b.get("auth", "pass"))
        return JSONResponse({"id": box.add(raw, now, b.get("labels")).id})

    @app.post("/_practice/{action}/{provider}/{account}")
    async def act(action: str, provider: str, account: str) -> Response:
        if action == "end":  # the person removed KoshAI in their Google / Microsoft / Razorpay settings
            end(provider, account)
        elif action == "expire":  # an hour passes
            for v in w.access.values():
                if v["provider"] == provider and v["account"] == account:
                    v["until"] = 0
        elif action == "forget":  # the provider dropped our place
            w.boxes[provider][account].forgets_before = w.boxes[provider][account].seq + 1
        elif action == "busy":
            w.busy = 1
        else:
            return JSONResponse({"error": "unknown"}, 404)
        return JSONResponse({"ok": True})

    @app.get("/")
    async def index() -> Response:
        return JSONResponse({"practice": True, "razorpay_key": RAZORPAY_KEY, "accounts": {k: list(v) for k, v in w.boxes.items()}})

    return app


def environment(base: str) -> dict[str, str]:
    """The settings that point KoshAI at this server."""
    out = {f"KOSHAI_{k}_CLIENT_ID": CLIENT_ID for k in ("GOOGLE", "MICROSOFT", "RAZORPAY")}
    out |= {f"KOSHAI_{k}_CLIENT_SECRET": CLIENT_SECRET for k in ("GOOGLE", "MICROSOFT", "RAZORPAY")}
    return out | {
        "KOSHAI_GOOGLE_AUTH_URL": f"{base}/google", "KOSHAI_GOOGLE_TOKEN_URL": f"{base}/google",
        "KOSHAI_GOOGLE_API_URL": f"{base}/google", "KOSHAI_MICROSOFT_LOGIN_URL": f"{base}/microsoft",
        "KOSHAI_MICROSOFT_GRAPH_URL": f"{base}/microsoft", "KOSHAI_RAZORPAY_AUTH_URL": f"{base}/razorpay",
        "KOSHAI_RAZORPAY_API_URL": f"{base}/razorpay", "KOSHAI_RAZORPAY_WEBHOOK_SECRET": WEBHOOK_SECRET}


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9400)
    args = parser.parse_args()
    print(json.dumps(environment(f"http://localhost:{args.port}"), indent=2))
    uvicorn.run(create_app(), host="127.0.0.1", port=args.port, log_level="warning")


def _stop_with_parent() -> None:
    """Started by dev.py: end when it ends, however it ended."""
    parent = os.getppid()

    def watch() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(0)

    threading.Thread(target=watch, daemon=True).start()


if __name__ == "__main__":
    _stop_with_parent()
    main()
