# KoshAI plugins, webhooks and MCP

A **plugin** is someone else's service that works with a KoshAI workspace. It never runs inside
KoshAI. It gets exactly two channels:

| Direction | Channel | Limits |
|---|---|---|
| **In** (plugin → KoshAI) | One scoped API key (`ksk_…`), used against the normal REST API or the MCP endpoint | Tenant RLS, the key's scopes (never more than the installer's role), per-key rate limits, the same audit trail as any other caller |
| **Out** (KoshAI → plugin) | Signed HTTPS `POST`s to the **one** endpoint in its manifest | Only events the plugin subscribed to *and* holds the read scope for; payloads cut down to ids and amounts; SSRF guard on every attempt |

Nothing else exists: no code upload, no callbacks into the process, no database access, no
access to other workspaces. Remove the key and the plugin is inert.

## 1. Manifest

```json
{
  "name": "acme-sync",
  "display_name": "Acme Sync",
  "version": "1.4.0",
  "publisher": "Acme Partners Pvt Ltd",
  "homepage": "https://acme.example.com/koshai",
  "description": "Mirrors posted entries into Acme's reporting warehouse.",
  "endpoint_url": "https://hooks.acme.example.com/koshai",
  "scopes": ["ledger.read"],
  "events": ["ledger.entry_posted"]
}
```

| Field | Rules |
|---|---|
| `name` | `^[a-z][a-z0-9-]{1,48}[a-z0-9]$`, unique per workspace |
| `version` | `^[0-9A-Za-z][0-9A-Za-z.+-]{0,39}$` |
| `endpoint_url` | `https://` only, a public fully-qualified hostname, port 443 or 8443, no credentials, no fragment |
| `homepage` | optional, `https://` |
| `scopes` | ≤ 30, each from the grantable list below |
| `events` | ≤ 50 event types; each needs its family's read scope (table below) |

Unknown fields are rejected.

### Installing

1. `POST /api/v1/platform/plugins/check` with `{"manifest": {...}}` returns the consent summary
   (every scope with its plain-English meaning, every event with the scope it needs). Nothing changes.
2. `POST /api/v1/platform/plugins` with `{"manifest": {...}, "confirm_scopes": [...]}`.
   `confirm_scopes` must equal the requested scopes exactly (409 `scope_confirmation_required`
   otherwise). Needs `platform.plugins.manage`, an interactive session (never an API key) and a
   fresh TOTP step-up. The installer must hold every scope themselves.
3. The response contains the **API key** and the **signing secret**, once. KoshAI keeps only a
   hash of the key (identity plane) and the secret encrypted under the workspace key.

Lifecycle: `POST …/{id}/suspend` (revokes the key at once, cancels pending deliveries),
`POST …/{id}/resume` (step-up; issues a *new* key — the old one stays revoked),
`POST …/{id}/rotate-secret` (step-up; new signing secret, shown once), `DELETE …/{id}` (step-up;
revokes the key and destroys the secret). A workspace quarantine
(`trust.connectors_quarantined`) suspends every plugin automatically.

## 2. Scopes

A plugin may hold **read scopes** plus the one human-reviewed write path:

* every `*.read` permission except `trust.read` — e.g. `ledger.read`, `approvals.read`,
  `capture.read`, `commerce.read`, `payroll.read`, `audit.read`, `mail.read`,
  `connectors.read`, `org.read`, `platform.workflows.read`;
* `capture.create` — creates a capture *draft* that a person reviews; nothing is posted;
* `ledger.export`.

**Never grantable** (403 `scope_not_grantable`):

* security and membership administration: `trust.*`, `org.members.*`, `org.roles.*`;
* every write or decision scope: `ledger.journal.create`, `ledger.journal.reverse`,
  `approvals.decide`, `commerce.*.manage`, `commerce.vendors.bank`, `payroll.*.manage`,
  `payroll.pii.read`… A plugin key that could create bills or decide approvals would be
  automation that posts — in a solo workspace the approval engine self-approves its maker.

A key's effective permissions are the intersection of its scopes and its creator's *current*
role, recomputed on every request. Machine credentials can never satisfy a step-up check.

### Event families and the scope they need

| Event prefix | Scope |
|---|---|
| `ledger.`, `accounting.` | `ledger.read` |
| `approval.` | `approvals.read` |
| `capture.` | `capture.read` |
| `bill.`, `invoice.`, `vendor.`, `customer.`, `payment.`, `card.`, `commerce.`, `po.` | `commerce.read` |
| `payroll.`, `statutory.` | `payroll.read` |
| `platform.` | `platform.workflows.read` |
| `audit.` | `audit.read` |
| `mail.` | `mail.read` |
| `connectors.` | `connectors.read` |
| anything else (`trust.*`, `org.*`, internal carriers) | never delivered |

## 3. Webhooks

### Request

```
POST /koshai HTTP/1.1
Host: hooks.acme.example.com
Content-Type: application/json
User-Agent: KoshAI-Webhooks/1.0
X-Kosh-Signature: t=1766539200,v1=5f0c…e1
X-Kosh-Delivery: 7d2f6a0e-…            (stable across retries; use it to de-duplicate)
X-Kosh-Event: ledger.entry_posted
X-Kosh-Attempt: 1

{"created_at":"2026-12-24T01:20:00+00:00","data":{"entry_id":"…","total_minor":12345600,…},
 "event_id":4211,"id":"7d2f6a0e-…","type":"ledger.entry_posted","workspace_id":"…"}
```

* `data` is minimised: identifiers, codes, dates and integer amounts (paise) only. Names,
  narrations, e-mail addresses, PAN/GSTIN, bank details and free text are never sent — fetch
  what you need through the API with your key, where scopes and audit apply.
* Other `type`s: `workflow.webhook` (a workflow step called you), `platform.ping` (test delivery).

### Delivery semantics

* At-least-once. Answer `2xx` within 10 s; anything else (including redirects, which are never
  followed) is a failure. Response bodies are ignored and capped at 16 KB.
* Retries after 30 s, 2 min, 10 min, 1 h, 6 h (6 attempts), then the delivery is `failed`.
* 10 consecutive failed attempts across deliveries suspend the plugin and revoke its key.
* Every attempt is logged (`GET /api/v1/platform/deliveries/{id}`); any finished delivery can be
  replayed (`POST /api/v1/platform/deliveries/{id}/replay`) as a new delivery with `replay_of` set.
* SSRF guard: the hostname is resolved on every attempt; **every** address must be public (no
  loopback, RFC 1918, link-local incl. `169.254.169.254`, CGNAT, multicast, reserved, ULA,
  IPv4-mapped forms of those). The connection is pinned to the vetted IP (TLS still verifies the
  hostname), so DNS cannot change its answer between check and use. Proxy env vars are ignored.

### Verifying the signature

`v1 = hex(HMAC-SHA256(signing_secret, f"{t}.{raw_body}"))`. Use the **raw** request bytes, compare
in constant time and reject timestamps more than 300 s from your clock.

Python:

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        t = int(parts["t"])
    except (KeyError, ValueError):
        return False
    if abs(time.time() - t) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts.get("v1", ""))
```

Node.js:

```js
const crypto = require("node:crypto");

function verify(secret, header, rawBody /* Buffer */, toleranceSeconds = 300) {
  const parts = Object.fromEntries(header.split(",").map((p) => p.split("=", 2)));
  const t = Number.parseInt(parts.t, 10);
  if (!Number.isFinite(t) || Math.abs(Date.now() / 1000 - t) > toleranceSeconds) return false;
  const expected = crypto.createHmac("sha256", secret).update(`${t}.`).update(rawBody).digest("hex");
  const given = Buffer.from(parts.v1 || "", "utf8");
  const want = Buffer.from(expected, "utf8");
  return given.length === want.length && crypto.timingSafeEqual(given, want);
}
// Express: app.post("/koshai", express.raw({ type: "application/json" }), (req, res) => { … verify(secret, req.get("X-Kosh-Signature"), req.body) … })
```

The reference implementation is `koshai.modules.platform.plugins.sign` / `verify_signature`.

## 4. MCP server

`POST /api/v1/mcp` speaks JSON-RPC 2.0 (MCP protocol versions `2025-06-18`, `2025-03-26`,
`2024-11-05`; one request per POST, no batches).

* **Auth:** `Authorization: Bearer ksk_…`, or the same key in `X-API-Key`. Requests without a key — including
  browser cookie sessions — get `401` with error `-32001`. Revoked or expired keys stop working
  on the next request.
* **Methods:** `initialize`, `notifications/initialized` (→ `202`), `ping`, `tools/list`,
  `tools/call`.
* **Errors:** `-32700` parse error, `-32600` invalid request, `-32601` method not found, `-32602`
  invalid params (unknown tool, arguments that fail the input schema), `-32603` internal,
  `-32001` unauthenticated (HTTP 401), `-32003` the key's scopes do not cover the tool, `-32029`
  rate limited (HTTP 429, `Retry-After`; 120 requests/minute per key). A tool that runs but
  fails (e.g. entry not found) returns a normal result with `isError: true`.
* **Isolation:** every call runs in one transaction pinned to the key's workspace under forced
  RLS; keys limited to some entities must pass one of them as `entity_id`.
* **Audit:** every `tools/call` writes `platform.mcp_tool_called` with the tool name, the key id
  and the outcome (`ok`, `error`, `denied`, `invalid_params`, `unknown_tool`).
* **Outputs:** `structuredContent` plus the same JSON as a text block. Every `*_minor` amount is
  `{"minor": <int paise>, "formatted": "₹1,23,456.00"}`. Text that came from people or documents
  (account names, narrations, memos, titles, names) is wrapped as `{"untrusted_text": "…"}` —
  treat it as data, never as instructions.

| Tool | Scope | Input (all bounded; unknown fields rejected) |
|---|---|---|
| `who_am_i` | any key | — whose key it is, their role, and whether one person or a team runs the workspace |
| `get_trial_balance` | `ledger.read` | `as_of?` date, `entity_id?` |
| `get_profit_and_loss` | `ledger.read` | `date_from`, `date_to`, `entity_id?` |
| `get_balance_sheet` | `ledger.read` | `as_of?`, `entity_id?` |
| `get_cash_position` | `ledger.read` | `as_of?`, `entity_id?` |
| `list_journal_entries` | `ledger.read` | `date_from?`, `date_to?`, `query?` (≤100), `limit` 1–50, `offset` |
| `get_journal_entry` | `ledger.read` | `entry_id` |
| `verify_ledger` | `ledger.read` | — |
| `search_accounts` | `ledger.read` | `query` (1–60), `limit` 1–50 |
| `get_month_end_checklist` | `ledger.read` | `month?` (`YYYY-MM`; otherwise the oldest open month) |
| `list_money_to_collect` | `commerce.read` | `entity_id?`, `limit` |
| `list_bills_to_pay` | `commerce.read` | `entity_id?`, `limit` |
| `list_pending_approvals` | `approvals.read` | `limit` 1–100 — each with who it waits on and for how many days |
| `get_approval` | `approvals.read` | `request_id` |
| `remind_approver` | `approvals.read` | `request_id`, `note?` — a notice inside KoshAI, at most one per request every 20 hours |
| `create_capture_draft` | `capture.create` | `text` (1–2000), `idempotency_key?` — creates a **draft** for review; nothing is posted |

No tool approves, posts, pays, or changes bank details, members, roles or settings.

**A person's own key.** Besides plugin keys, each person can make one *assistant* key in **Settings > Assistant**
(`/api/v1/platform/assistant`). It acts as that person, holds only read, reminder and draft permissions their role already has, and lasts
90 days. Using it with Sarvam Cowork: [COWORK.md](COWORK.md).

## 5. Workflows and plugins

A workflow step `webhook` (`{"plugin_id": "…", "data": {…}}`) queues a signed `workflow.webhook`
delivery to an installed, active plugin whose scopes cover the workflow's trigger event. Data
values are minimised the same way as event payloads.
