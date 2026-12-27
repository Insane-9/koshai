# KoshAI engineering guide

How the backend is put together and the rules every module follows. Read this before
writing code in `apps/api`.

## 1. Shape of the system

```
apps/api/koshai/
  config.py            settings (env KOSHAI_*), refuses insecure config outside dev/test
  main.py              app factory, security middleware, error model, module discovery
  worker.py            durable jobs, event delivery, recurring schedules
  core/                shared kernel — db, deps (auth/permissions), errors, money, crypto,
                       security, statutory, storage, filesafety, registry, ratelimit, mailer
  ai/                  AIGateway interface, Sarvam + offline implementations
  db/migrations/       NNNN_name.sql, applied in order as role koshai_owner
  db/seeds/statutory/  reviewed, effective-dated statutory rule seed files (JSON)
  modules/<name>/      one vertical slice each: router.py, service.py, hooks.py, ...
apps/api/tests/        pytest against a real PostgreSQL 16 (pgserver), no Docker
```

Two planes, never mixed:

* **Untrusted data plane** — voice, OCR text, emails, PDFs, webhooks, anything a model
  produced. It is parsed into strict Pydantic schemas and becomes a *proposal*.
* **Deterministic control plane** — approval engine → ledger kernel in PostgreSQL. Only
  this plane changes financial state. Models never compute money, never write SQL, never
  approve anything.

## 2. Non-negotiable rules

1. **Money is `int` paise.** Use `koshai.core.money` (`to_minor`, `allocate`, `percent_of`,
   `round_to_rupee`, `convert`, `format_inr`). No `float` anywhere near an amount. Columns
   are `bigint` named `*_minor`. Rates are basis points (`*_bps`, 18% = 1800) or `*_e8`.
2. **No statutory number in code.** Rates, slabs, ceilings, thresholds, due dates come from
   `koshai.core.statutory.get(tx, code, on=date, key=..., state=...)`, which raises
   `RuleMissing` when nothing is on file. Add rules as JSON in `db/seeds/statutory/<module>.json`
   with `source_ref`, `effective_from`, and `verification_status` — `"unverified"` unless a
   qualified person has checked it. Surface `rule.citation()` to the UI.
3. **Nothing reaches the ledger except through approval.** Build a journal with
   `ledger.service.JournalBuilder`, submit via `approvals.engine.submit(...)`, and post inside
   an `@approvals.on_approved("<subject_type>")` handler using
   `ledger.service.post(tx, journal, approval_request_id=request["id"])`. In a solo workspace
   `submit` approves and runs the handler immediately, in the same transaction.
4. **Tenant isolation is structural.** Every tenant table has `org_id uuid NOT NULL REFERENCES
   organizations(id)`, `UNIQUE (org_id, id)`, composite FKs `(org_id, x_id) REFERENCES x (org_id, id)`,
   and `SELECT app.enable_tenant_rls('public.<table>')` (modes: `standard`, `append_only`,
   `read_only`, `private`). Inserts use `app.current_org()` for `org_id`. A lint test fails
   the build for any `org_id` table without forced RLS.
5. **All SQL is parameterised** (`%(name)s`). Never format user input into SQL. Identifiers
   are constants.
6. **Sensitive identifiers are encrypted** with the tenant cipher:
   `cipher = await c.keyring.cipher(tx)`; `cipher.encrypt("vendors.bank_account", value)` →
   `bytea` column named `*_enc`; `cipher.blind_index(field, value)` for equality lookups;
   `koshai.core.crypto.mask(value)` for display. Never store PAN/Aadhaar/bank numbers,
   card PAN or CVV in plaintext; never log them. Aadhaar numbers are not stored at all.
7. **Every mutation is audited**: `await tx.audit("module.thing_done", "subject_type", id, {...})`.
   Detail must not contain secrets or decrypted identifiers.
8. **Sensitive actions need step-up**: `Depends(require("perm", step_up=True))` — bank detail
   changes, payroll approval/lock, policy edits, key creation, anything that moves money.
9. **Uploads go through `koshai.core.storage.put`** (sandbox + encryption + SHA-256 index).
   Never write tenant bytes to disk yourself.
10. **Model output is data.** Validate with Pydantic; wrap untrusted text with
    `koshai.ai.gateway.wrap_untrusted` before prompting; every feature must work with
    `c.ai.available == False` (rule-based path). Never branch control flow on free-form model text.
11. **Honest failure.** If something cannot be determined (rule missing, low confidence,
    ambiguous account), stop and ask — return a clarification, not a guess.

## 3. Request anatomy

```python
from fastapi import APIRouter, Depends
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal, container, require, tenant_tx
from koshai.core.errors import Conflict, Invalid, NotFound

router = APIRouter(tags=["widgets"])

@router.post("/widgets", status_code=201)
async def create_widget(body: WidgetIn,
                        p: Principal = Depends(require("module.widgets.manage")),
                        tx: Tx = Depends(tenant_tx, scope="function"),
                        c: Container = Depends(container)) -> dict:
    row = await tx.fetch_one(
        "INSERT INTO widgets (org_id, name, created_by) VALUES (app.current_org(), %(n)s, %(u)s) RETURNING *",
        {"n": body.name, "u": p.user_id})
    await tx.audit("module.widget_created", "widget", row["id"], {"name": body.name})
    return row
```

* `require(*perms, step_up=False, allow_frozen=False)` authenticates (session cookie + CSRF, or
  API key), checks permissions (`koshai/core/permissions.py`), blocks writes by auditors and
  to frozen workspaces.
* `tenant_tx` is ONE transaction pinned to the caller's tenant: commit on return, rollback
  on exception. `tx.fetch_all / fetch_one / fetch_val / execute`, `tx.audit`, `tx.emit`
  (outbox event), `tx.enqueue` (background job), `tx.lock(name)` (advisory lock).
* Raise `AppError` subclasses (`Invalid` 422, `NotFound` 404, `Conflict` 409, `Forbidden`
  403). Database rule violations raise SQLSTATE `KX…` and are mapped in `core/errors.py`.
* Responses are plain dicts/lists (UUID, date, datetime, Decimal serialise). Do not return
  `bytea` columns — `encode(col, 'hex')` or drop them. List endpoints return
  `{"items": [...], "total": n}` and accept `limit`/`offset`.
* Route paths are mounted under `/api/v1`. Routers are auto-discovered from
  `modules/<name>/router.py` (`router` variable); `modules/<name>/hooks.py` is imported
  for side effects (job handlers, event subscribers, approval handlers, capture consumers).

## 4. Background work and events

```python
from koshai.core.registry import job, recurring, on_event, Event

@job("commerce.remind_overdue")
async def remind(c, tx, payload): ...            # runs in a tenant tx; raise to retry

@recurring("audit.nightly", every_minutes=1440)
async def nightly(c, tx, payload): ...           # enqueued once per tenant per interval

@on_event("ledger.entry_posted")
async def react(c, tx, event: Event): ...        # at-least-once; must be idempotent
```

Emit with `await tx.emit("bill.approved", {...})`. Event depth is capped at 8 by the
database (runaway workflow loops cannot happen).

## 5. Ledger cheat-sheet

```python
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission

jb = JournalBuilder(entry_date=d, narration="ACME inv 1042", source_type="bill", source_id=bill_id,
                    idempotency_key=f"bill:{bill_id}")
jb.debit("cloud_expense", 10_000_00, cost_center_id=cc)
jb.debit("gst_input_igst", 1_800_00)
jb.credit("accounts_payable", 11_800_00, party_type="vendor", party_id=vendor_id)
journal = jb.build()                                   # raises if unbalanced

request = await approvals.submit(tx, p, Submission(subject_type="bill", subject_id=bill_id,
    title="Bill ACME/1042", amount_minor=11_800_00, payload=bill_snapshot))

@approvals.on_approved("bill")
async def _post(tx, request, actor):                   # same transaction as the final approval
    ...; approvals.assert_unchanged(request, bill_snapshot_now)
    entry_id = await ledger.post(tx, journal, approval_request_id=request["id"])
```

Accounts are referenced by `system_key` (see `modules/ledger/coa.py`): `bank_primary`,
`accounts_receivable`, `accounts_payable`, `tds_receivable`, `tds_payable`,
`gst_input_cgst|sgst|igst`, `gst_output_cgst|sgst|igst`, `gst_rcm_payable`,
`credit_card_payable`, `employee_advances`, `salaries_payable`, `reimbursements_payable`,
`reimbursement_expense`, `pf_payable`, `esi_payable`, `pt_payable`, `lwf_payable`,
`tds_salary_payable`, `gratuity_provision`, `suspense`, `fx_gain_realized`, `fx_loss_realized`, …
Reversals: `ledger.reverse(tx, entry_id, on=..., reason=..., approval_request_id=...)`.
Reads: `modules/ledger/reports.py` (`trial_balance`, `profit_and_loss`, `balance_sheet`,
`cash_flow`, `general_ledger`, `account_balance`, `cash_position`).

## 6. Tests

```
cd apps/api
.venv/bin/python -m pytest tests/<your_module>/ -q
```

* `world` fixture (`tests/helpers.py`): `founder = await world.founder()` (signed-up user with
  TOTP + workspace + chart of accounts), `await world.member(founder, "finance_manager")`,
  `await actor.ok("post", "/path", {...}, status=201)`, `actor.step_up()`, `world.sql(...)`
  (superuser — assertions and attacker simulation only).
* Test the edge cases in the spec, not just the happy path: rounding, concurrency
  (`asyncio.gather`), idempotent retries, cross-tenant access, role denial, frozen/locked
  states. Mark tenant/authz tests `@pytest.mark.security`, injection/fraud evals
  `@pytest.mark.adversarial`.
* Never claim a test passed without running it.

Development switches (tests and local work only):
`KOSHAI_MODULES=identity,approvals,ledger,<yours>` loads a subset of modules;
`KOSHAI_MIGRATION_RANGES=1-99,130-149` applies a subset of migrations;
`KOSHAI_SEED_FILES=<stem>,...` loads a subset of statutory seed files.

## 7. Migration numbering

| Range | Owner |
|---|---|
| 0001–0099 | foundation (tenancy, identity, approvals, ledger kernel, platform) |
| 0100–0109 | org |
| 0110–0119 | ledger extensions (budgets, FX, close) |
| 0120–0129 | capture |
| 0130–0149 | commerce (payables, receivables, cards) |
| 0150–0169 | payroll |
| 0170–0179 | contracts & e-sign |
| 0180–0189 | mail & connectors |
| 0190–0199 | copilot |
| 0200–0209 | audit & trust |
| 0210–0219 | platform (workflows, plugins, MCP) |
| 0220, 0250 | assistant (Mira) and its history |
| 0230, 0270 | Sarvam spending and balance |
| 0240 | reminders |
| 0260 | connected accounts |
| 0280, 0300 | payment links, and voice notes on them |
| 0290 | a person's own assistant key (Sarvam Cowork) |
| 0310 | questions a Sarvam Managed Agent looked into |

A migration may only reference tables from lower-numbered files. Never edit an applied
migration in a shared environment; add a new one.
