# KoshAI architecture

KoshAI is a voice-first financial operating system for Indian founders and finance teams.
This document explains how it is built and, more importantly, *why* — including where the
implementation deliberately departs from the original build specification
(`docs/spec/`). Day-to-day rules for contributors are in [ENGINEERING.md](ENGINEERING.md)
and [FRONTEND.md](FRONTEND.md); the threat model is in [SECURITY.md](SECURITY.md).

## 1. The one idea

> Models may **listen, read and suggest**. Only deterministic code may **decide, compute
> and record**.

```
        UNTRUSTED DATA PLANE                         DETERMINISTIC CONTROL PLANE
 voice · typed text · photos · PDFs                 PostgreSQL (the system of record)
 emails · webhooks · model output
            │                                                    ▲
            ▼                                                    │
   strict parsing into typed                         app.post_journal()  ← the only door
   proposals (Pydantic schemas;                      balance check · period lock · dual
   amounts re-derived by code,                       control · SHA-256 hash chain · audit
   never taken from a model)                                     ▲
            │                                                    │
            └────────►  approval engine  ────────────────────────┘
                 (solo self-approval, maker-checker,
                  quorum, delegation, step-up TOTP)
```

Everything in the product is an application of that split. A prompt-injected invoice, a
hallucinating model or a compromised integration can at worst produce a *bad draft* that a
human sees and rejects; it cannot move a paisa.

## 2. Components

| Layer | What | Notes |
|---|---|---|
| Web | Next.js 16, React 19, TypeScript, Tailwind v4 | Installable PWA. Same-origin `/api` proxy, nonce CSP, no third-party code. |
| API | FastAPI, Pydantic v2, psycopg 3 (async) | One transaction per request, pinned to a tenant. Modules are vertical slices under `koshai/modules`. |
| Worker | `python -m koshai.worker` | Durable jobs, outbox event delivery, recurring schedules — all on PostgreSQL (`FOR UPDATE SKIP LOCKED`). |
| Database | PostgreSQL 16 (Neon in production), pgvector | Ledger kernel, RLS, hash chains, statutory rules, job queue, outbox. |
| AI | Sarvam AI (India-hosted) behind `AIGateway` | Saaras v4 (speech), Bulbul v4 Flash (voice), Prism (calibrated decisions), Clef (pictures), Sarvam Vision (documents), Sarvam-105B (language). EmbeddingGemma 2 (search by meaning). Sarvam's own model is used wherever it has one; Clef and EmbeddingGemma cover the two jobs it has none for, on the same key (a test enforces this). An offline gateway keeps everything working without a key. |
| Optional | Redis, ClamAV | Shared rate-limit counters across replicas; attachment malware scanning. Neither is required for correctness. |

### Modules

`identity` (accounts, TOTP, sessions, API keys) · `org` (entities, hierarchy, members,
roles) · `approvals` (engine, policies, delegation) · `ledger` (kernel façade, statements) ·
`accounting` (cost & management accounting, close, FX) · `capture` (voice/text/document →
draft) · `commerce` (payables, receivables, cards) · `payroll` (statutory engine, runs,
payslips, F&F) · `people` (salary advances, expense claims) · `contracts` (templates,
clause linter, e-sign) · `mail` and `connectors` (email intake, webhooks, exports) ·
`copilot` (Personal CA: grounded Q&A, red flags, compliance calendar) · `audit` and `trust`
(continuous audit, auditor portal, incidents) · `platform` (workflows, plugins, MCP).

## 3. Tenancy and identity: three database roles

| Role | Used by | Can touch |
|---|---|---|
| `koshai_owner` | migrations only | owns every object; `NOBYPASSRLS` |
| `koshai_app` | API + worker, tenant plane | tenant tables through forced RLS; **no** INSERT/UPDATE/DELETE on ledger tables; cannot read identity secrets |
| `koshai_auth` | API, identity plane | users, password hashes, TOTP seeds, sessions, API keys — and nothing financial |
| `koshai_auditor` | assumed with `SET LOCAL ROLE` for auditor sessions | `SELECT` only |

* Every request sets `app.current_org_id` with `set_config(..., true)` — transaction-scoped,
  so pooled connections never carry a tenant between requests.
* Every tenant table has forced RLS and composite foreign keys `(org_id, id)`: a row in
  one tenant cannot even *reference* a row in another.
* A SQL injection in tenant-facing code runs as `koshai_app`: it cannot read password
  hashes or TOTP seeds, cannot write the ledger, and sees one tenant.
* External auditors are read-only **in the database**, not merely in the API.

*Departure from the spec:* the spec calls for one application role. Splitting the identity
plane off, and making auditor access a database role, shrinks the blast radius of the two
most damaging bug classes (injection and broken access control) at almost no cost.

## 4. The ledger kernel

Implemented in SQL (`db/migrations/0003_ledger_kernel.sql`) so that no application bug can
bypass it.

* **One door.** `koshai_app` has no write grants on `journal_entries` / `ledger_lines`.
  Posting happens only through `app.post_journal(jsonb)` and `app.reverse_journal(...)`.
* **Balance.** `SUM(debit) = SUM(credit) > 0`, checked in the function and again by a
  deferred constraint trigger at COMMIT.
* **Immutability.** UPDATE/DELETE/TRUNCATE raise for everyone, including the table owner.
  Corrections are mirror-image reversals built *by the database*; an entry can be reversed
  once and a reversal cannot be reversed.
* **Hash chain.** `entry_hash = SHA-256(prev_hash ‖ canonical(entry, lines))`, with a
  gapless per-tenant sequence and a chain-head row (which catches deletion of the newest
  entries). Verification runs twice: inside PostgreSQL and independently in Python
  (`modules/ledger/chain.py`) so that tampering with the database function is also caught.
* **Periods.** Posting into a locked period fails. Re-opening needs a written reason, a fresh
  TOTP check and an approved `period_reopen` request less than 24 hours old.
* **Dual control in storage.** Posting requires an approved approval request unless the
  actor is the *sole controlling member* of the workspace.
* **Money.** `BIGINT` paise. The two source documents disagree (`NUMERIC(20,4)` vs integer
  paise); integer paise wins because it makes rounding explicit and equality exact.
  Foreign currency keeps the transaction amount and the rate as an integer (×10⁸).
* **Idempotency.** `idempotency_key` is unique per tenant; a retried posting returns the
  original entry. Chain appends are serialised per tenant with a row lock.

*Departure from the spec:* Redis locks and Redis idempotency keys are replaced by
PostgreSQL row locks and a unique key inside the posting transaction. A lock that lives in
a different system from the data it protects can disagree with it; this one cannot.

## 5. Approvals: Solo and Enterprise on one schema

There is no "mode" switch and no migration when a company grows.

1. **Solo** — the submitter is the only controlling member → approved immediately, with an
   audit record marked `solo_self_approved`.
2. **Policy** — the first matching active policy (subject type, amount band, entity, cost
   centre) supplies sequential steps, each `any` / `all` / `quorum(n)`.
3. **Default dual control** — no policy matches → any *other* approver.

Segregation of duties, per-person approval limits, one-hop delegation with loop detection,
optimistic locking on every decision, escalation timeouts and re-routing when an approver
leaves are all enforced by the engine (`modules/approvals/engine.py`) and tested. The
approved-handler runs in the same transaction as the final decision.

## 6. Authentication

* Password (argon2id) **and** TOTP on every sign-in. There is no "remember this device".
  Enrolment is forced at sign-up; nothing is reachable with a password alone.
* Sessions are opaque, server-side, revocable instantly, with 30-minute idle and 12-hour
  absolute lifetimes; only SHA-256 digests are stored.
* Sensitive actions require a TOTP code from the last five minutes (step-up).
* Machine access uses scoped, hashed API keys that can never exceed their creator and can
  never administer security.

*Departure from the spec:* short-lived JWTs with refresh rotation are replaced by opaque
sessions. Every request already opens a database transaction, so a stateless token buys
nothing, while server-side sessions give immediate revocation — which the incident-response
plan depends on.

## 7. Statutory rules

Rates, slabs, ceilings, thresholds and due dates live in `statutory_rules`: versioned,
effective-dated, jurisdiction-aware, each with a source reference and a verification
status. Code asks "what applied on this date in this state?" and **refuses to compute**
when nothing is on file. Seed data ships as `unverified`; the product shows that status
wherever a rule's number appears until a qualified reviewer attests it. Both tax regimes
(Income-tax Act 1961 up to FY 2025–26, Income-tax Act 2025 from 1 April 2026) and both
labour regimes (before / after 21 November 2025) are modelled by date, never by `if`.

## 8. AI integration

* One interface (`koshai/ai/gateway.py`); Sarvam and offline implementations.
* Endpoint contracts were verified against Sarvam's published documentation and live
  model catalogue (`docs/spec/sarvam-api-contract.md`).
* Classification thresholds apply to calibrated **probabilities** and are tuned per
  language (Indian-language inputs clear 0.9 far less often than English).
* Amounts and dates are parsed by deterministic code from the transcript; a number
  supplied by a model that does not literally occur in the source is discarded.
* Every AI-assisted feature has a rule-based path, so the product degrades to "typed
  input, rule-based parsing" instead of failing.

## 9. Decisions on the specification's open questions

The build spec asks the implementer to settle these with the founder. They are settled
here so they can be reviewed and, if needed, changed in one place.

| Question | Decision |
|---|---|
| Delegation inheritance / sub-delegation | One hop only. Delegated authority cannot be re-delegated; loops are rejected by a database trigger; a delegate can never approve the delegator's own submission. |
| Approver seat becomes vacant mid-workflow | The step falls through to the workspace's escalation proxy, then to the owners. Suspending or removing a member re-routes their live approvals in the same transaction. |
| Solo → team: retro dual approval on open drafts? | Posted entries stand (they carry the solo marker). Anything not yet posted is evaluated at confirmation time, so dual control applies from the moment a second approver exists. |
| Separate realised / unrealised FX accounts? | Yes — `fx_gain_realized` / `fx_loss_realized` and `fx_gain_unrealized` / `fx_loss_unrealized`. Revaluations auto-reverse at the start of the next period. |
| Emergency re-open of a locked period | Written reason (≥ 10 characters) + fresh TOTP + an approved `period_reopen` request not older than 24 hours; recorded in `period_events` and the audit chain. Periods of a closed fiscal year never re-open. |
| Background speech during recording | Push-to-talk only (no always-on listening), browser noise suppression, a 30-second ceiling, and a mandatory review card. Low-confidence fields are flagged, never auto-confirmed. |
| Intent confidence below 75% | The draft is created but cannot be one-tap confirmed without the user touching the flagged fields; ambiguous accounts produce a clarification question with concrete options. |
| Mid-year tax-regime switch | Whether and when a switch is allowed is a statutory rule (data). The engine re-projects annual tax under the elected regime for the remaining months. |
| Candidate takes an advance and resigns in month 1 | Outstanding balance is recovered in full-and-final settlement up to available dues; any shortfall becomes a receivable with a recovery workflow and a bad-debt provision proposal. No forced-retention clause is ever generated. |
| Partial customer payments with TDS | Allocation is per invoice: cash + TDS receivable settle the receivable together; unallocated amounts sit on account. |
| Connector OAuth token expires mid-sync | The run stops at the last committed checkpoint, the connector is marked `needs_reauth`, the owner is notified, and the next run resumes idempotently. |
| Conflicts between circulars and court rulings | The copilot never resolves them. Both sources are cited, the answer is marked "needs professional judgement", and a CA checklist is generated. |
| Books vs 26AS variance threshold | A workspace setting (default: any non-zero variance is listed; a red banner above a configurable amount). |

## 10. Scale and operations

* Stateless API and workers; scale horizontally. The per-tenant chain lock serialises
  postings *within* a tenant only.
* Neon: pooled endpoint for the API (`KOSHAI_DB_PGBOUNCER=true` disables prepared
  statements), direct endpoint for migrations; branches for preview environments and
  forensic snapshots; PITR for recovery drills.
* Observability: structured JSON logs with request ids and no PII; `/healthz`, `/readyz`.
* Local development and CI need no Docker: `pgserver` provides a real PostgreSQL 16 with
  pgvector, so tests exercise the same RLS, grants and triggers as production.
