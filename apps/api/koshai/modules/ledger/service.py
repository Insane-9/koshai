"""Ledger service: the Python face of the kernel.

Other modules never write SQL against ledger tables. They build a balanced ``JournalIn``
(usually with ``JournalBuilder``) and hand it to the approval engine; the approved-handler
calls :func:`post`, which calls ``app.post_journal`` — the only door into the ledger.

    jb = JournalBuilder(entry_date=bill_date, narration="ACME invoice 1042", source_type="bill", source_id=bill_id)
    jb.debit("cloud_expense", 10_000_00, cost_center_id=cc)
    jb.debit("gst_input_igst", 1_800_00)
    jb.credit("accounts_payable", 11_800_00, party_type="vendor", party_id=vendor_id)
    entry_id = await ledger.post(tx, jb.build(), approval_request_id=request["id"])

Account references accept an account id, a ``system_key`` ('accounts_payable') or a code ('2000').
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, NotFound
from koshai.core.money import convert
from koshai.modules.approvals import engine as approvals
from koshai.modules.approvals.engine import Submission

EntryType = Literal["standard", "opening", "adjustment", "closing", "payroll", "fx_revaluation", "elimination", "accrual"]
Narration = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class LineIn(BaseModel):
    account: str = Field(description="Account id, system_key or code")
    debit_minor: int = Field(default=0, ge=0)
    credit_minor: int = Field(default=0, ge=0)
    txn_currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] | None = None
    txn_amount_minor: int | None = Field(default=None, ge=0)
    fx_rate_e8: int | None = Field(default=None, gt=0)
    cost_center_id: uuid.UUID | None = None
    project_id: uuid.UUID | None = None
    sku_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    quantity_milli: int | None = None
    party_type: Literal["vendor", "customer", "employee", "other"] | None = None
    party_id: uuid.UUID | None = None
    memo: Annotated[str, StringConstraints(max_length=500)] | None = None

    @model_validator(mode="after")
    def _one_side(self) -> LineIn:
        if (self.debit_minor > 0) == (self.credit_minor > 0):
            raise ValueError("each line carries either a debit or a credit, not both and not neither")
        fx = (self.txn_currency, self.txn_amount_minor, self.fx_rate_e8)
        if any(v is not None for v in fx) and not all(v is not None for v in fx):
            raise ValueError("foreign-currency lines need txn_currency, txn_amount_minor and fx_rate_e8 together")
        return self


class JournalIn(BaseModel):
    entry_date: date
    narration: Narration
    lines: list[LineIn] = Field(min_length=2, max_length=2000)
    entity_id: uuid.UUID | None = None  # default entity when omitted
    entry_type: EntryType = "standard"
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")] = "INR"
    source_type: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,40}$")] | None = None
    source_id: uuid.UUID | None = None
    idempotency_key: Annotated[str, StringConstraints(min_length=8, max_length=200)] | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _balanced(self) -> JournalIn:
        debit = sum(line.debit_minor for line in self.lines)
        credit = sum(line.credit_minor for line in self.lines)
        if debit != credit:
            raise ValueError(f"entry does not balance: debits {debit} ≠ credits {credit} (paise)")
        return self

    @property
    def total_minor(self) -> int:
        return sum(line.debit_minor for line in self.lines)


class JournalBuilder:
    """Fluent, typo-proof way to assemble a journal. ``build()`` refuses anything unbalanced."""

    def __init__(self, *, entry_date: date, narration: str, entity_id: uuid.UUID | None = None,
                 entry_type: EntryType = "standard", source_type: str | None = None,
                 source_id: uuid.UUID | None = None, idempotency_key: str | None = None,
                 metadata: dict[str, Any] | None = None, currency: str = "INR") -> None:
        self._head: dict[str, Any] = {
            "entry_date": entry_date, "narration": narration, "entity_id": entity_id, "entry_type": entry_type,
            "source_type": source_type, "source_id": source_id, "idempotency_key": idempotency_key,
            "metadata": metadata or {}, "currency": currency,
        }
        self._lines: list[LineIn] = []

    def debit(self, account: str | uuid.UUID, amount_minor: int, **dims: Any) -> JournalBuilder:
        if amount_minor > 0:
            self._lines.append(LineIn(account=str(account), debit_minor=amount_minor, **dims))
        elif amount_minor < 0:
            self._lines.append(LineIn(account=str(account), credit_minor=-amount_minor, **dims))
        return self

    def credit(self, account: str | uuid.UUID, amount_minor: int, **dims: Any) -> JournalBuilder:
        return self.debit(account, -amount_minor, **dims)

    def debit_fx(self, account: str | uuid.UUID, txn_minor: int, currency: str, rate_e8: int, **dims: Any) -> JournalBuilder:
        return self.debit(account, convert(txn_minor, rate_e8), txn_currency=currency, txn_amount_minor=txn_minor,
                          fx_rate_e8=rate_e8, **dims)

    def credit_fx(self, account: str | uuid.UUID, txn_minor: int, currency: str, rate_e8: int, **dims: Any) -> JournalBuilder:
        return self.credit(account, convert(txn_minor, rate_e8), txn_currency=currency, txn_amount_minor=txn_minor,
                           fx_rate_e8=rate_e8, **dims)

    @property
    def imbalance_minor(self) -> int:
        """Debits minus credits so far (positive = more debits)."""
        return sum(x.debit_minor for x in self._lines) - sum(x.credit_minor for x in self._lines)

    def balance_to(self, account: str | uuid.UUID, **dims: Any) -> JournalBuilder:
        """Post whatever is needed to balance to ``account`` (rounding, FX difference...)."""
        return self.credit(account, self.imbalance_minor, **dims)

    def build(self) -> JournalIn:
        return JournalIn(lines=self._lines, **self._head)


# ---------------------------------------------------------------------------------------
# Account resolution
# ---------------------------------------------------------------------------------------


async def resolve_accounts(tx: Tx, refs: set[str]) -> dict[str, uuid.UUID]:
    """Map each reference (id | system_key | code) to an account id of the current tenant."""
    out: dict[str, uuid.UUID] = {}
    ids: list[uuid.UUID] = []
    names: list[str] = []
    for ref in refs:
        try:
            ids.append(uuid.UUID(ref))
        except ValueError:
            names.append(ref)
    if ids:
        for row in await tx.fetch_all("SELECT id FROM accounts WHERE org_id = app.current_org() AND id = ANY (%(i)s)",
                                      {"i": ids}):
            out[str(row["id"])] = row["id"]
    if names:
        rows = await tx.fetch_all(
            "SELECT id, system_key, code FROM accounts WHERE org_id = app.current_org() "
            "AND (system_key = ANY (%(n)s) OR code = ANY (%(n)s))", {"n": names})
        for row in rows:  # system_key wins over a colliding code
            if row["code"] in names:
                out.setdefault(row["code"], row["id"])
        for row in rows:
            if row["system_key"] in names:
                out[row["system_key"]] = row["id"]
    missing = sorted(r for r in refs if r not in out)
    if missing:
        raise Invalid("Unknown account(s): " + ", ".join(missing), code="unknown_account", details={"accounts": missing})
    return out


async def account_id(tx: Tx, ref: str) -> uuid.UUID:
    return (await resolve_accounts(tx, {ref}))[ref]


async def default_entity_id(tx: Tx) -> uuid.UUID:
    entity = await tx.fetch_val(
        "SELECT id FROM entities WHERE org_id = app.current_org() AND status = 'active' "
        "ORDER BY is_default DESC, created_at LIMIT 1")
    if entity is None:
        raise Invalid("This workspace has no active legal entity.")
    return entity  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------------------
# Posting
# ---------------------------------------------------------------------------------------


async def post(tx: Tx, journal: JournalIn, *, approval_request_id: uuid.UUID | None,
               allow_soft_closed: bool = False) -> uuid.UUID:
    """Post a balanced journal through the kernel. Returns the entry id (idempotent on idempotency_key)."""
    accounts = await resolve_accounts(tx, {line.account for line in journal.lines})
    entity_id = journal.entity_id or await default_entity_id(tx)

    # A bill may arrive for a cost centre that has since been locked or archived. The money is
    # still real: post it untagged ("unassigned") and tell finance, rather than bounce it.
    centers = {line.cost_center_id for line in journal.lines if line.cost_center_id}
    inactive: set[uuid.UUID] = set()
    if centers:
        rows = await tx.fetch_all(
            "SELECT id, status FROM org_nodes WHERE org_id = app.current_org() AND id = ANY (%(i)s)",
            {"i": list(centers)})
        known = {r["id"]: r["status"] for r in rows}
        unknown = centers - set(known)
        if unknown:
            raise Invalid("Unknown cost centre.", code="unknown_cost_center")
        inactive = {i for i, status in known.items() if status != "active"}

    metadata = dict(journal.metadata)
    if inactive:
        metadata["rerouted_cost_centers"] = sorted(str(i) for i in inactive)
    lines: list[dict[str, Any]] = []
    for line in journal.lines:
        data = line.model_dump(mode="json", exclude={"account"}, exclude_none=True)
        data["account_id"] = str(accounts[line.account])
        if line.cost_center_id in inactive:
            data.pop("cost_center_id", None)
        lines.append(data)

    payload = {
        "entity_id": str(entity_id), "entry_date": journal.entry_date.isoformat(), "entry_type": journal.entry_type,
        "narration": journal.narration, "source_type": journal.source_type,
        "source_id": str(journal.source_id) if journal.source_id else None, "currency": journal.currency,
        "idempotency_key": journal.idempotency_key,
        "approval_request_id": str(approval_request_id) if approval_request_id else None,
        "allow_soft_closed": allow_soft_closed, "metadata": metadata, "lines": lines,
    }
    entry_id: uuid.UUID = await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": J(payload)})
    if inactive:
        await tx.execute(
            "INSERT INTO notifications (org_id, audience_permission, kind, severity, title, body, link) "
            "VALUES (app.current_org(), 'ledger.accounts.manage', 'ledger.cost_center_rerouted', 'warning', "
            " 'Posting landed on a closed cost centre', %(b)s, %(l)s)",
            {"b": f"“{journal.narration[:120]}” referenced a locked or archived cost centre and was posted unassigned.",
             "l": f"/ledger/journals/{entry_id}"})
    return entry_id


async def reverse(tx: Tx, entry_id: uuid.UUID, *, on: date, reason: str, approval_request_id: uuid.UUID | None,
                  idempotency_key: str | None = None, allow_soft_closed: bool = False) -> uuid.UUID:
    return await tx.fetch_val(  # type: ignore[no-any-return]
        "SELECT app.reverse_journal(%(e)s, %(d)s, %(r)s, %(k)s, %(a)s, %(s)s)",
        {"e": entry_id, "d": on, "r": reason, "k": idempotency_key, "a": approval_request_id, "s": allow_soft_closed})


# ---------------------------------------------------------------------------------------
# Manual journals & reversals: proposal -> approval -> ledger
# ---------------------------------------------------------------------------------------


async def propose_journal(tx: Tx, p: Principal, journal: JournalIn) -> dict[str, Any]:
    """Create a proposal and submit it for approval. In solo mode it is posted before this returns."""
    await resolve_accounts(tx, {line.account for line in journal.lines})  # fail fast on bad accounts
    payload = journal.model_dump(mode="json")
    proposal = await tx.fetch_one(
        "INSERT INTO journal_proposals (org_id, kind, payload, created_by) "
        "VALUES (app.current_org(), 'journal', %(p)s, %(u)s) RETURNING id", {"p": J(payload), "u": p.user_id})
    assert proposal is not None
    cost_centers = {line.cost_center_id for line in journal.lines if line.cost_center_id}
    request = await approvals.submit(tx, p, Submission(
        subject_type="journal", subject_id=proposal["id"],
        title=f"Journal · {journal.narration[:120]}",
        amount_minor=journal.total_minor, entity_id=journal.entity_id,
        cost_center_id=next(iter(cost_centers)) if len(cost_centers) == 1 else None,
        summary={"entry_date": journal.entry_date.isoformat(), "lines": len(journal.lines),
                 "entry_type": journal.entry_type},
        payload=payload,
    ))
    await tx.execute("UPDATE journal_proposals SET approval_request_id = %(r)s WHERE id = %(i)s",
                     {"r": request["id"], "i": proposal["id"]})
    return await get_proposal(tx, proposal["id"])


async def propose_reversal(tx: Tx, p: Principal, entry_id: uuid.UUID, *, on: date, reason: str) -> dict[str, Any]:
    entry = await tx.fetch_one(
        "SELECT id, seq, total_minor, entity_id, entry_type, narration FROM journal_entries "
        "WHERE org_id = app.current_org() AND id = %(i)s", {"i": entry_id})
    if entry is None:
        raise NotFound("Journal entry not found.")
    payload = {"entry_id": str(entry_id), "on": on.isoformat(), "reason": reason}
    proposal = await tx.fetch_one(
        "INSERT INTO journal_proposals (org_id, kind, payload, created_by) "
        "VALUES (app.current_org(), 'reversal', %(p)s, %(u)s) RETURNING id", {"p": J(payload), "u": p.user_id})
    assert proposal is not None
    request = await approvals.submit(tx, p, Submission(
        subject_type="journal_reversal", subject_id=proposal["id"],
        title=f"Reverse entry #{entry['seq']} · {reason[:100]}",
        amount_minor=entry["total_minor"], entity_id=entry["entity_id"],
        summary={"entry_id": str(entry_id), "seq": entry["seq"], "on": on.isoformat(), "reason": reason},
        payload=payload,
    ))
    await tx.execute("UPDATE journal_proposals SET approval_request_id = %(r)s WHERE id = %(i)s",
                     {"r": request["id"], "i": proposal["id"]})
    return await get_proposal(tx, proposal["id"])


async def get_proposal(tx: Tx, proposal_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT jp.*, ar.status AS approval_status, ar.resolution, ar.version AS approval_version "
        "FROM journal_proposals jp LEFT JOIN approval_requests ar ON ar.id = jp.approval_request_id "
        "WHERE jp.org_id = app.current_org() AND jp.id = %(i)s", {"i": proposal_id})
    if row is None:
        raise NotFound("Journal proposal not found.")
    return row


async def _load_pending(tx: Tx, request: dict[str, Any], kind: str) -> dict[str, Any]:
    proposal = await tx.fetch_one(
        "SELECT * FROM journal_proposals WHERE org_id = app.current_org() AND id = %(i)s AND kind = %(k)s FOR UPDATE",
        {"i": request["subject_id"], "k": kind})
    if proposal is None or proposal["status"] != "pending":
        raise Invalid("The journal proposal is no longer pending.", code="proposal_not_pending", status=409)
    approvals.assert_unchanged(request, proposal["payload"])
    return proposal


@approvals.on_approved("journal")
async def _post_approved_journal(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    proposal = await _load_pending(tx, request, "journal")
    journal = JournalIn.model_validate(proposal["payload"])
    if journal.source_type is None:
        journal = journal.model_copy(update={"source_type": "manual", "source_id": proposal["id"]})
    if journal.idempotency_key is None:
        journal = journal.model_copy(update={"idempotency_key": f"proposal:{proposal['id']}"})
    entry_id = await post(tx, journal, approval_request_id=request["id"],
                          allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute("UPDATE journal_proposals SET status = 'posted', posted_entry_id = %(e)s WHERE id = %(i)s",
                     {"e": entry_id, "i": proposal["id"]})


@approvals.on_approved("journal_reversal")
async def _post_approved_reversal(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    proposal = await _load_pending(tx, request, "reversal")
    data = proposal["payload"]
    entry_id = await reverse(
        tx, uuid.UUID(data["entry_id"]), on=date.fromisoformat(data["on"]), reason=data["reason"],
        approval_request_id=request["id"], idempotency_key=f"proposal:{proposal['id']}",
        allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    await tx.execute("UPDATE journal_proposals SET status = 'posted', posted_entry_id = %(e)s WHERE id = %(i)s",
                     {"e": entry_id, "i": proposal["id"]})


async def _mark_rejected(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    status = "cancelled" if request["status"] == "cancelled" else "rejected"
    await tx.execute(
        "UPDATE journal_proposals SET status = %(s)s WHERE org_id = app.current_org() AND id = %(i)s AND status = 'pending'",
        {"s": status, "i": request["subject_id"]})


approvals.on_rejected("journal")(_mark_rejected)
approvals.on_rejected("journal_reversal")(_mark_rejected)


@approvals.on_approved("period_reopen")
async def _reopen_period(tx: Tx, request: dict[str, Any], actor: Principal | None) -> None:
    reason = (request["summary"] or {}).get("reason") or "approved re-open"
    await tx.execute("SELECT app.set_period_status(%(p)s, 'open', %(r)s, %(a)s)",
                     {"p": request["subject_id"], "r": reason, "a": request["id"]})


# ---------------------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------------------


async def get_entry(tx: Tx, entry_id: uuid.UUID) -> dict[str, Any]:
    entry = await tx.fetch_one(
        "SELECT e.*, encode(e.entry_hash, 'hex') AS entry_hash_hex, encode(e.prev_hash, 'hex') AS prev_hash_hex, "
        "       en.name AS entity_name, u.full_name AS created_by_name, fp.name AS period_name, "
        "       (SELECT r.id FROM journal_entries r WHERE r.org_id = e.org_id AND r.reverses_entry_id = e.id) AS reversed_by_id, "
        "       (SELECT o.seq FROM journal_entries o WHERE o.org_id = e.org_id AND o.id = e.reverses_entry_id) AS reverses_seq "
        "FROM journal_entries e JOIN entities en ON en.id = e.entity_id "
        "LEFT JOIN users u ON u.id = e.created_by JOIN fiscal_periods fp ON fp.id = e.period_id "
        "WHERE e.org_id = app.current_org() AND e.id = %(i)s", {"i": entry_id})
    if entry is None:
        raise NotFound("Journal entry not found.")
    entry.pop("entry_hash", None)
    entry.pop("prev_hash", None)
    entry["lines"] = await tx.fetch_all(
        "SELECT l.id, l.line_no, l.account_id, a.code AS account_code, a.name AS account_name, a.type AS account_type, "
        "       l.debit_minor, l.credit_minor, l.txn_currency, l.txn_amount_minor, l.fx_rate_e8, "
        "       l.cost_center_id, n.name AS cost_center_name, l.project_id, l.sku_id, l.job_id, l.quantity_milli, "
        "       l.party_type, l.party_id, l.memo "
        "FROM ledger_lines l JOIN accounts a ON a.id = l.account_id "
        "LEFT JOIN org_nodes n ON n.id = l.cost_center_id "
        "WHERE l.org_id = app.current_org() AND l.entry_id = %(i)s ORDER BY l.line_no", {"i": entry_id})
    return entry


async def list_entries(tx: Tx, *, date_from: date | None, date_to: date | None, account_id_: uuid.UUID | None,
                       entry_type: str | None, source_type: str | None, q: str | None, entity_id: uuid.UUID | None,
                       limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT e.id, e.seq, e.entry_date, e.posted_at, e.entry_type, e.narration, e.source_type, e.source_id, "
        "       e.total_minor, e.currency, e.entity_id, e.reverses_entry_id, u.full_name AS created_by_name, "
        "       EXISTS (SELECT 1 FROM journal_entries r WHERE r.org_id = e.org_id AND r.reverses_entry_id = e.id) AS is_reversed, "
        "       count(*) OVER () AS total "
        "FROM journal_entries e LEFT JOIN users u ON u.id = e.created_by "
        "WHERE e.org_id = app.current_org() "
        "AND (%(df)s::date IS NULL OR e.entry_date >= %(df)s) AND (%(dt)s::date IS NULL OR e.entry_date <= %(dt)s) "
        "AND (%(et)s::text IS NULL OR e.entry_type = %(et)s) AND (%(st)s::text IS NULL OR e.source_type = %(st)s) "
        "AND (%(en)s::uuid IS NULL OR e.entity_id = %(en)s) "
        "AND (%(q)s::text IS NULL OR e.narration ILIKE '%%' || %(q)s || '%%') "
        "AND (%(acc)s::uuid IS NULL OR EXISTS (SELECT 1 FROM ledger_lines l WHERE l.org_id = e.org_id "
        "     AND l.entry_id = e.id AND l.account_id = %(acc)s)) "
        "ORDER BY e.seq DESC LIMIT %(l)s OFFSET %(o)s",
        {"df": date_from, "dt": date_to, "et": entry_type, "st": source_type, "en": entity_id,
         "q": (q or "").replace("%", "").replace("_", " ").strip() or None, "acc": account_id_,
         "l": max(1, min(limit, 200)), "o": max(0, offset)})
    total = rows[0]["total"] if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}
