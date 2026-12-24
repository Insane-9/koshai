"""Continuous-audit detectors.

Each detector is a pure read over the ledger, the approval trail or the audit log. It returns
findings with a severity, a plain-language explanation, machine evidence (entry ids, figures,
the statistic) and a stable ``key`` — the engine stores a finding once per (detector, key) and
updates it on later runs.

Thresholds are tuning values, not statute: every detector declares its ``defaults`` here and a
workspace may override them (``audit_detector_settings``). Two kinds of finding exist:

* ``event``     — immutable facts ("these three entries look like one payment booked thrice").
                  A resolve / false-positive decision sticks.
* ``condition`` — a state ("suspense is not zero"). It clears by itself when the state goes
                  away and re-opens if it comes back.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.money import format_inr
from koshai.modules.audit import chainverify, stats
from koshai.modules.audit.common import ist_day_start
from koshai.modules.ledger import chain as ledger_chain
from koshai.modules.ledger import reports

MAX_FINDINGS_PER_DETECTOR = 200  # a flood is itself a signal; the run summary says it was capped
_EVIDENCE_ROWS = 25


@dataclass(slots=True)
class Finding:
    key: str
    severity: str
    title: str
    explanation: str
    evidence: dict[str, Any]
    party_id: uuid.UUID | None = None
    account_id: uuid.UUID | None = None
    subject_user_id: uuid.UUID | None = None
    entity_id: uuid.UUID | None = None
    amount_minor: int | None = None


@dataclass(slots=True)
class Result:
    findings: list[Finding] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)
    skipped: str | None = None  # why the detector could not form a view (not an error)


@dataclass(slots=True)
class Ctx:
    c: Container
    tx: Tx
    as_of: date
    params: dict[str, Any]

    def since(self, key: str = "window_days") -> date:
        return self.as_of - timedelta(days=int(self.params[key]))


@dataclass(frozen=True, slots=True)
class Detector:
    key: str
    title: str
    description: str
    kind: str  # 'event' | 'condition'
    defaults: dict[str, Any]
    run: Callable[[Ctx], Awaitable[Result]]


def _entry_ref(row: dict[str, Any]) -> dict[str, Any]:
    out = {"entry_id": str(row["id"]), "seq": row["seq"], "total_minor": int(row["total_minor"])}
    for key in ("entry_date", "narration", "created_by_name"):
        if row.get(key) is not None:
            out[key] = row[key].isoformat() if isinstance(row[key], date) else row[key]
    return out


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


# ---------------------------------------------------------------------------------------
# 1–2. Hash chains (database function AND the independent Python verifier)
# ---------------------------------------------------------------------------------------


async def _ledger_chain(ctx: Ctx) -> Result:
    db = await ctx.tx.fetch_one("SELECT * FROM app.verify_ledger_chain()")
    assert db is not None
    independent = await ledger_chain.verify(ctx.tx)
    result = Result(stats={"database": dict(db), "independent": independent.as_dict()})
    if bool(db["ok"]) and independent.ok:
        return result
    first_bad = independent.first_bad_seq or db["first_bad_seq"]
    result.findings.append(Finding(
        key="ledger", severity="critical",
        title="Ledger hash chain does not verify",
        explanation=(
            "The posted ledger no longer matches its SHA-256 hash chain"
            + (f" from entry #{first_bad}" if first_bad else "")
            + (f" ({independent.reason})" if independent.reason else "")
            + ". Posted entries can only change through a reversal, so this means rows were edited, removed or "
              "re-ordered outside the application. Treat the books as untrusted until this is investigated."),
        evidence={"chain": "ledger", "first_bad_seq": first_bad, "database": dict(db),
                  "independent": independent.as_dict()}))
    return result


async def _audit_chain(ctx: Ctx) -> Result:
    db = await ctx.tx.fetch_one("SELECT * FROM app.verify_audit_chain()")
    assert db is not None
    independent = await chainverify.verify(ctx.tx)
    result = Result(stats={"database": dict(db), "independent": independent.as_dict()})
    if bool(db["ok"]) and independent.ok:
        return result
    first_bad = independent.first_bad_seq or db["first_bad_seq"]
    result.findings.append(Finding(
        key="audit", severity="critical",
        title="Audit log hash chain does not verify",
        explanation=(
            "The audit trail no longer matches its SHA-256 hash chain"
            + (f" from record #{first_bad}" if first_bad else "")
            + (f" ({independent.reason})" if independent.reason else "")
            + ". Audit records are append-only, so a record was altered or removed outside the application."),
        evidence={"chain": "audit", "first_bad_seq": first_bad, "database": dict(db),
                  "independent": independent.as_dict()}))
    return result


# ---------------------------------------------------------------------------------------
# 3. Benford's law
# ---------------------------------------------------------------------------------------

# population -> (label, row condition, amount column). Constants only: these are spliced into SQL.
BENFORD_POPULATIONS: dict[str, tuple[str, str, str]] = {
    "expense_debits": ("Expense postings", "a.type = 'expense' AND l.debit_minor > 0", "l.debit_minor"),
    "income_credits": ("Income postings", "a.type = 'income' AND l.credit_minor > 0", "l.credit_minor"),
    "cash_payments": ("Payments out of cash and bank", "a.is_cash AND l.credit_minor > 0", "l.credit_minor"),
}

_BENFORD_FROM = (
    "FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
    "WHERE l.org_id = app.current_org() AND l.entry_date BETWEEN %(f)s AND %(t)s "
    "AND l.entry_type IN ('standard', 'adjustment') AND {cond} AND {amount} >= %(min)s "
    "AND NOT EXISTS (SELECT 1 FROM journal_entries r WHERE r.org_id = l.org_id AND r.reverses_entry_id = l.entry_id) "
)


async def benford_analysis(tx: Tx, population: str, date_from: date, date_to: date,
                           params: dict[str, Any]) -> dict[str, Any]:
    """First-digit analysis of one population. Returns the chartable distribution and a verdict:
    ``conforming`` | ``nonconforming`` | ``insufficient_sample`` (too few amounts to say anything)."""
    label, cond, amount = BENFORD_POPULATIONS[population]
    base = _BENFORD_FROM.format(cond=cond, amount=amount)
    args = {"f": date_from, "t": date_to, "min": int(params["min_amount_minor"])}
    rows = await tx.fetch_all(
        f"SELECT left({amount}::text, 1)::int AS digit, count(*) AS n {base} GROUP BY 1", args)
    outcome = stats.benford({int(r["digit"]): int(r["n"]) for r in rows})
    out: dict[str, Any] = {
        "population": population, "label": label, "date_from": date_from, "date_to": date_to,
        "sample_size": outcome.sample_size, "min_sample": int(params["min_sample"]),
        "digits": outcome.distribution(), "chi_square": outcome.chi_square, "mad": outcome.mad,
        "chi_square_threshold": float(params["chi_square_threshold"]), "mad_threshold": float(params["mad_threshold"]),
        "degrees_of_freedom": 8,
    }
    if outcome.sample_size < int(params["min_sample"]):
        out["verdict"] = "insufficient_sample"
        return out
    flagged = outcome.chi_square > float(params["chi_square_threshold"]) and outcome.mad > float(params["mad_threshold"])
    out["verdict"] = "nonconforming" if flagged else "conforming"
    if flagged:
        digit = outcome.most_over_represented()
        out["most_over_represented_digit"] = digit
        examples = await tx.fetch_all(
            f"SELECT l.entry_id, {amount} AS amount_minor, l.entry_date, a.code AS account_code {base} "
            f"AND left({amount}::text, 1) = %(d)s ORDER BY {amount} DESC, l.entry_id LIMIT %(n)s",
            {**args, "d": str(digit), "n": _EVIDENCE_ROWS})
        out["examples"] = [{"entry_id": str(r["entry_id"]), "amount_minor": int(r["amount_minor"]),
                            "entry_date": r["entry_date"].isoformat(), "account_code": r["account_code"]}
                           for r in examples]
    return out


async def _benford(ctx: Ctx) -> Result:
    result = Result()
    since = ctx.since()
    for population in BENFORD_POPULATIONS:
        analysis = await benford_analysis(ctx.tx, population, since, ctx.as_of, ctx.params)
        summary = {k: analysis[k] for k in ("verdict", "sample_size", "chi_square", "mad", "digits")}
        result.stats[population] = summary
        if analysis["verdict"] != "nonconforming":
            continue
        digit = analysis["most_over_represented_digit"]
        severe = analysis["mad"] > 2 * float(ctx.params["mad_threshold"])
        result.findings.append(Finding(
            key=f"{population}:{ctx.as_of:%Y-%m}", severity="high" if severe else "medium",
            title=f"{analysis['label']} do not follow Benford's law",
            explanation=(
                f"First digits of {analysis['sample_size']} amounts between {since.isoformat()} and "
                f"{ctx.as_of.isoformat()} deviate from the distribution natural accounting data follows "
                f"(chi-square {analysis['chi_square']:.1f}, mean absolute deviation {analysis['mad']:.4f}). "
                f"Amounts starting with {digit} are the most over-represented. That can be a pricing pattern or "
                "a bulk purchase — or invented or threshold-shaped amounts. Review the listed entries."),
            evidence={k: (v.isoformat() if isinstance(v, date) else v) for k, v in analysis.items()}))
    if all(s["verdict"] == "insufficient_sample" for s in result.stats.values()):
        result.skipped = "not enough amounts in the window for a first-digit test"
    return result


# ---------------------------------------------------------------------------------------
# 4. Split-threshold: several submissions just under an approval band that together exceed it
# ---------------------------------------------------------------------------------------


async def _approval_bands(tx: Tx, extra: list[int]) -> list[tuple[str, int]]:
    rows = await tx.fetch_all(
        "SELECT subject_type, conditions FROM approval_policies WHERE org_id = app.current_org() AND active")
    bands: set[tuple[str, int]] = set()
    for row in rows:
        cond = row["conditions"] or {}
        lo, hi = cond.get("min_amount_minor"), cond.get("max_amount_minor")
        if lo is not None and int(lo) > 0:
            bands.add((row["subject_type"], int(lo)))
        if hi is not None and int(hi) > 0:
            bands.add((row["subject_type"], int(hi) + 1))
    bands.update(("*", int(v)) for v in extra if int(v) > 0)
    return sorted(bands)


async def _request_parties(tx: Tx, requests: list[dict[str, Any]]) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Counterparties of each request: from its summary, its journal proposal, or its posted lines."""
    out: dict[uuid.UUID, set[uuid.UUID]] = {r["id"]: set() for r in requests}
    for request in requests:
        summary = request["summary"] or {}
        for key in ("party_id", "vendor_id", "customer_id"):
            party = _uuid(summary.get(key))
            if party:
                out[request["id"]].add(party)
    ids = list(out)
    if not ids:
        return out
    rows = await tx.fetch_all(
        "SELECT jp.approval_request_id AS request_id, line->>'party_id' AS party_id "
        "FROM journal_proposals jp CROSS JOIN LATERAL jsonb_array_elements("
        "  CASE WHEN jsonb_typeof(jp.payload->'lines') = 'array' THEN jp.payload->'lines' ELSE '[]'::jsonb END) line "
        "WHERE jp.org_id = app.current_org() AND jp.approval_request_id = ANY (%(ids)s) "
        "AND line->>'party_id' IS NOT NULL "
        "UNION "
        "SELECT e.approval_request_id, l.party_id::text FROM journal_entries e "
        "JOIN ledger_lines l ON l.org_id = e.org_id AND l.entry_id = e.id "
        "WHERE e.org_id = app.current_org() AND e.approval_request_id = ANY (%(ids)s) AND l.party_id IS NOT NULL",
        {"ids": ids})
    for row in rows:
        party = _uuid(row["party_id"])
        if party:
            out[row["request_id"]].add(party)
    return out


def _clusters(items: list[dict[str, Any]], *, window: timedelta, min_count: int, threshold: int) -> list[list[dict[str, Any]]]:
    """Greedy, deterministic grouping of time-ordered requests into windows that reach ``threshold``."""
    found: list[list[dict[str, Any]]] = []
    i = 0
    while i < len(items):
        j = i
        while j < len(items) and items[j]["created_at"] - items[i]["created_at"] <= window:
            j += 1
        members = items[i:j]
        if len(members) >= min_count and sum(m["amount_minor"] for m in members) >= threshold:
            found.append(members)
            i = j
        else:
            i += 1
    return found


async def _split_threshold(ctx: Ctx) -> Result:
    p = ctx.params
    bands = await _approval_bands(ctx.tx, list(p["extra_thresholds_minor"]))
    if not bands:
        return Result(skipped="no approval policy defines an amount band, so there is no threshold to split under")
    requests = await ctx.tx.fetch_all(
        "SELECT r.id, r.subject_type, r.subject_id, r.title, r.amount_minor, r.submitted_by, r.created_at, r.status, "
        "       r.summary, u.full_name AS submitted_by_name "
        "FROM approval_requests r JOIN users u ON u.id = r.submitted_by "
        "WHERE r.org_id = app.current_org() AND r.status IN ('pending', 'approved') AND r.amount_minor > 0 "
        "AND r.created_at >= %(since)s ORDER BY r.created_at, r.id",
        {"since": ist_day_start(ctx.since())})
    parties = await _request_parties(ctx.tx, requests)
    window = timedelta(days=int(p["within_days"]))
    result = Result(stats={"bands": [{"subject_type": s, "threshold_minor": t} for s, t in bands],
                           "requests_examined": len(requests)})
    seen: dict[tuple[int, frozenset[uuid.UUID]], Finding] = {}
    for subject_type, threshold in bands:
        floor = threshold * int(p["min_fraction_pct"]) // 100
        near = [r for r in requests if (subject_type in ("*", r["subject_type"]))
                and floor <= r["amount_minor"] < threshold]
        groups: dict[tuple[str, uuid.UUID], list[dict[str, Any]]] = {}
        for request in near:
            groups.setdefault(("user", request["submitted_by"]), []).append(request)
            for party in parties[request["id"]]:
                groups.setdefault(("party", party), []).append(request)
        for (group_kind, group_id), items in sorted(groups.items(), key=lambda kv: (kv[0][0], str(kv[0][1]))):
            for members in _clusters(items, window=window, min_count=int(p["min_count"]), threshold=threshold):
                ids = frozenset(m["id"] for m in members)
                total = sum(m["amount_minor"] for m in members)
                existing = seen.get((threshold, ids))
                if existing is not None:  # the same submissions seen through the other lens
                    if group_kind == "party":
                        existing.party_id = group_id
                        existing.evidence["party_id"] = str(group_id)
                    continue
                submitters = {m["submitted_by"] for m in members}
                who = (f"by {members[0]['submitted_by_name']}" if group_kind == "user"
                       else "to the same party")
                finding = Finding(
                    key=f"{threshold}:{group_kind}:{group_id}:{members[0]['id']}",
                    severity="high" if len(members) >= 3 else "medium",
                    title=f"{len(members)} submissions just under the {format_inr(threshold)} approval band",
                    explanation=(
                        f"{len(members)} submissions {who} within {int(p['within_days'])} days are each below the "
                        f"{format_inr(threshold)} approval band but add up to {format_inr(total)}. Splitting one "
                        "purchase into smaller pieces is a common way to stay under an approver's limit. If these "
                        "are genuinely separate purchases, mark the finding as a false positive."),
                    evidence={
                        "threshold_minor": threshold, "band_subject_type": subject_type, "total_minor": total,
                        "within_days": int(p["within_days"]), "grouped_by": group_kind,
                        "party_id": str(group_id) if group_kind == "party" else None,
                        "submitted_by": sorted(str(s) for s in submitters),
                        "requests": [{"request_id": str(m["id"]), "subject_type": m["subject_type"],
                                      "subject_id": str(m["subject_id"]), "title": m["title"],
                                      "amount_minor": m["amount_minor"], "status": m["status"],
                                      "submitted_by": str(m["submitted_by"]),
                                      "submitted_by_name": m["submitted_by_name"],
                                      "created_at": m["created_at"].isoformat()} for m in members]},
                    party_id=group_id if group_kind == "party" else None,
                    subject_user_id=next(iter(submitters)) if len(submitters) == 1 else None,
                    amount_minor=total)
                seen[(threshold, ids)] = finding
                result.findings.append(finding)
    return result


# ---------------------------------------------------------------------------------------
# 5. Duplicates: same amount and party (or narration) within N days
# ---------------------------------------------------------------------------------------


async def _duplicates(ctx: Ctx) -> Result:
    p = ctx.params
    groups = await ctx.tx.fetch_all(
        "WITH base AS ("
        "  SELECT e.id, e.seq, e.entity_id, e.entry_date, e.total_minor, e.narration, e.created_by, "
        # A bill and the payment that settles it share a party and an amount: only like is compared with like.
        "         coalesce(e.source_type, '') IN ('payment', 'expense_claim_payout', 'card_payment') AS settles, "
        "         (SELECT min(l.party_id::text) FROM ledger_lines l "
        "           WHERE l.org_id = e.org_id AND l.entry_id = e.id AND l.party_id IS NOT NULL) AS party_id "
        "    FROM journal_entries e "
        "   WHERE e.org_id = app.current_org() AND e.entry_date BETWEEN %(f)s AND %(t)s "
        "     AND e.entry_type IN ('standard', 'adjustment') AND e.total_minor >= %(min)s "
        "     AND NOT EXISTS (SELECT 1 FROM journal_entries r WHERE r.org_id = e.org_id AND r.reverses_entry_id = e.id)) "
        "SELECT entity_id, total_minor, party_id, settles, "
        "       CASE WHEN party_id IS NULL THEN lower(regexp_replace(trim(narration), '\\s+', ' ', 'g')) END AS narration_key, "
        "       jsonb_agg(jsonb_build_object('id', id, 'seq', seq, 'entry_date', entry_date, 'narration', narration, "
        "                                    'created_by', created_by) ORDER BY entry_date, seq) AS entries "
        "FROM base GROUP BY 1, 2, 3, 4, 5 HAVING count(*) > 1 ORDER BY total_minor DESC LIMIT 2000",
        {"f": ctx.since(), "t": ctx.as_of, "min": int(p["min_amount_minor"])})
    result = Result(stats={"candidate_groups": len(groups)})
    within = int(p["within_days"])
    for group in groups:
        run: list[dict[str, Any]] = []
        entries = list(group["entries"]) + [None]
        for entry in entries:
            if entry is not None and (not run or (date.fromisoformat(entry["entry_date"])
                                                  - date.fromisoformat(run[-1]["entry_date"])).days <= within):
                run.append(entry)
                continue
            if len(run) >= 2:
                total = int(group["total_minor"])
                basis = "the same party" if group["party_id"] else "the same narration"
                result.findings.append(Finding(
                    key=f"{run[0]['id']}",
                    severity="high" if total >= int(p["high_amount_minor"]) else "medium",
                    title=f"{len(run)} entries of {format_inr(total)} look like duplicates",
                    explanation=(
                        f"{len(run)} entries for exactly {format_inr(total)} with {basis} were dated within "
                        f"{within} days of each other. The same bill may have been booked or paid more than once. "
                        "If they are separate transactions, mark the finding as a false positive."),
                    evidence={"total_minor": total, "match": "party" if group["party_id"] else "narration",
                              "party_id": group["party_id"], "within_days": within,
                              "entries": [{"entry_id": e["id"], "seq": e["seq"], "entry_date": e["entry_date"],
                                           "narration": e["narration"], "created_by": e["created_by"]} for e in run]},
                    party_id=_uuid(group["party_id"]), entity_id=group["entity_id"],
                    amount_minor=total * (len(run) - 1)))
            run = [entry] if entry is not None else []
    return result


# ---------------------------------------------------------------------------------------
# 6. Round-amount bias
# ---------------------------------------------------------------------------------------


async def _round_amounts(ctx: Ctx) -> Result:
    p = ctx.params
    args = {"f": ctx.since(), "t": ctx.as_of, "min": int(p["min_amount_minor"]), "unit": int(p["round_unit_minor"])}
    rows = await ctx.tx.fetch_all(
        "SELECT e.created_by, u.full_name, count(*) AS n, "
        "       count(*) FILTER (WHERE mod(e.total_minor, %(unit)s) = 0) AS round_n, "
        "       coalesce(sum(e.total_minor) FILTER (WHERE mod(e.total_minor, %(unit)s) = 0), 0) AS round_minor "
        "FROM journal_entries e LEFT JOIN users u ON u.id = e.created_by "
        "WHERE e.org_id = app.current_org() AND e.entry_date BETWEEN %(f)s AND %(t)s "
        "AND e.entry_type IN ('standard', 'adjustment') AND e.total_minor >= %(min)s "
        "GROUP BY 1, 2", args)
    result = Result(stats={"people": len(rows)})
    for row in rows:
        n, round_n = int(row["n"]), int(row["round_n"])
        if n < int(p["min_sample"]) or round_n * 100 < int(p["max_share_pct"]) * n:
            continue
        examples = await ctx.tx.fetch_all(
            "SELECT e.id, e.seq, e.entry_date, e.narration, e.total_minor FROM journal_entries e "
            "WHERE e.org_id = app.current_org() AND e.entry_date BETWEEN %(f)s AND %(t)s "
            "AND e.entry_type IN ('standard', 'adjustment') AND e.total_minor >= %(min)s "
            "AND mod(e.total_minor, %(unit)s) = 0 AND e.created_by IS NOT DISTINCT FROM %(u)s "
            "ORDER BY e.total_minor DESC, e.seq LIMIT %(n)s", {**args, "u": row["created_by"], "n": _EVIDENCE_ROWS})
        who = row["full_name"] or "system postings"
        share = round(round_n * 100 / n, 1)
        result.findings.append(Finding(
            key=f"{row['created_by'] or 'system'}:{ctx.as_of:%Y-%m}", severity="low",
            title=f"{share}% of entries by {who} are round amounts",
            explanation=(
                f"{round_n} of {n} entries by {who} since {ctx.since().isoformat()} are exact multiples of "
                f"{format_inr(int(p['round_unit_minor']))}. Real invoices carry tax and odd amounts; a high share "
                "of round figures suggests estimates, placeholders or invented entries."),
            evidence={"entries": n, "round_entries": round_n, "share_pct": share, "round_minor": int(row["round_minor"]),
                      "round_unit_minor": int(p["round_unit_minor"]), "examples": [_entry_ref(e) for e in examples]},
            subject_user_id=row["created_by"], amount_minor=int(row["round_minor"])))
    return result


# ---------------------------------------------------------------------------------------
# 7. Weekend / after-hours postings (IST)
# ---------------------------------------------------------------------------------------


async def _off_hours(ctx: Ctx) -> Result:
    p = ctx.params
    rows = await ctx.tx.fetch_all(
        "SELECT e.id, e.seq, e.total_minor, e.narration, e.entry_date, e.created_by, u.full_name AS created_by_name, "
        "       (e.posted_at AT TIME ZONE 'Asia/Kolkata') AS local_ts "
        "FROM journal_entries e JOIN users u ON u.id = e.created_by "
        "WHERE e.org_id = app.current_org() AND e.posted_at >= %(since)s AND e.total_minor >= %(min)s "
        "AND e.entry_type IN ('standard', 'adjustment', 'reversal') "
        "AND (extract(isodow FROM e.posted_at AT TIME ZONE 'Asia/Kolkata')::int = ANY (%(weekend)s) "
        "     OR extract(hour FROM e.posted_at AT TIME ZONE 'Asia/Kolkata') < %(start)s "
        "     OR extract(hour FROM e.posted_at AT TIME ZONE 'Asia/Kolkata') >= %(end)s) "
        "ORDER BY e.posted_at LIMIT 5000",
        {"since": ist_day_start(ctx.since()), "min": int(p["min_amount_minor"]),
         "weekend": [int(d) for d in p["weekend_isodow"]], "start": int(p["work_start_hour"]),
         "end": int(p["work_end_hour"])})
    by_day: dict[tuple[uuid.UUID, date], list[dict[str, Any]]] = {}
    for row in rows:
        by_day.setdefault((row["created_by"], row["local_ts"].date()), []).append(row)
    result = Result(stats={"entries": len(rows)})
    for (user_id, day), entries in by_day.items():
        total = sum(int(e["total_minor"]) for e in entries)
        weekend = day.isoweekday() in [int(d) for d in p["weekend_isodow"]]
        result.findings.append(Finding(
            key=f"{user_id}:{day.isoformat()}",
            severity="medium" if total >= int(p["high_amount_minor"]) else "low",
            title=f"{len(entries)} posting{'' if len(entries) == 1 else 's'} outside working hours on {day:%d %b %Y}",
            explanation=(
                f"{entries[0]['created_by_name']} posted {len(entries)} entr{'y' if len(entries) == 1 else 'ies'} "
                f"worth {format_inr(total)} " + ("on a weekend" if weekend else "outside working hours")
                + " (India time). Late postings are often legitimate catch-up work; they are also when "
                  "unsupervised entries are made."),
            evidence={"date": day.isoformat(), "weekend": weekend, "total_minor": total,
                      "work_hours": [int(p["work_start_hour"]), int(p["work_end_hour"])],
                      "entries": [{**_entry_ref(e), "posted_local": e["local_ts"].isoformat(timespec="seconds")}
                                  for e in entries[:_EVIDENCE_ROWS]]},
            subject_user_id=user_id, amount_minor=total))
    return result


# ---------------------------------------------------------------------------------------
# 8. Heavily back-dated entries
# ---------------------------------------------------------------------------------------


async def _backdated(ctx: Ctx) -> Result:
    p = ctx.params
    rows = await ctx.tx.fetch_all(
        "SELECT e.id, e.seq, e.entry_date, e.total_minor, e.narration, e.created_by, u.full_name AS created_by_name, "
        "       (e.posted_at AT TIME ZONE 'Asia/Kolkata')::date AS posted_on, "
        "       (e.posted_at AT TIME ZONE 'Asia/Kolkata')::date - e.entry_date AS lag_days "
        "FROM journal_entries e LEFT JOIN users u ON u.id = e.created_by "
        "WHERE e.org_id = app.current_org() AND e.posted_at >= %(since)s AND e.total_minor >= %(min)s "
        "AND e.entry_type IN ('standard', 'adjustment', 'accrual') "
        "AND (e.posted_at AT TIME ZONE 'Asia/Kolkata')::date - e.entry_date > %(lag)s "
        "ORDER BY e.posted_at LIMIT 5000",
        {"since": ist_day_start(ctx.since()), "min": int(p["min_amount_minor"]), "lag": int(p["max_lag_days"])})
    grouped: dict[tuple[uuid.UUID | None, date], list[dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault((row["created_by"], row["posted_on"]), []).append(row)
    result = Result(stats={"entries": len(rows)})
    for (user_id, posted_on), entries in grouped.items():
        total = sum(int(e["total_minor"]) for e in entries)
        worst = max(int(e["lag_days"]) for e in entries)
        who = entries[0]["created_by_name"] or "A system posting"
        result.findings.append(Finding(
            key=f"{user_id or 'system'}:{posted_on.isoformat()}",
            severity="high" if worst > int(p["high_lag_days"]) else "medium",
            title=f"{len(entries)} entr{'y' if len(entries) == 1 else 'ies'} back-dated by up to {worst} days",
            explanation=(
                f"{who} posted {len(entries)} entr{'y' if len(entries) == 1 else 'ies'} on {posted_on:%d %b %Y} "
                f"dated up to {worst} days earlier ({format_inr(total)} in total). Back-dating moves income or "
                "expense into a period that may already have been reported. Late vendor bills are a normal cause; "
                "check the supporting document dates."),
            evidence={"posted_on": posted_on.isoformat(), "max_lag_days": worst, "total_minor": total,
                      "threshold_days": int(p["max_lag_days"]),
                      "entries": [{**_entry_ref(e), "lag_days": int(e["lag_days"])} for e in entries[:_EVIDENCE_ROWS]]},
            subject_user_id=user_id, amount_minor=total))
    return result


# ---------------------------------------------------------------------------------------
# 9. Unusually high reversal rate
# ---------------------------------------------------------------------------------------


async def _reversal_rate(ctx: Ctx) -> Result:
    p = ctx.params
    since = ist_day_start(ctx.since())
    totals = await ctx.tx.fetch_one(
        "SELECT count(*) FILTER (WHERE entry_type IN ('standard', 'adjustment')) AS entries, "
        "       count(*) FILTER (WHERE entry_type = 'reversal') AS reversals, "
        "       coalesce(sum(total_minor) FILTER (WHERE entry_type = 'reversal'), 0) AS reversed_minor "
        "FROM journal_entries WHERE org_id = app.current_org() AND posted_at >= %(s)s", {"s": since})
    assert totals is not None
    entries, reversals = int(totals["entries"]), int(totals["reversals"])
    rate = round(reversals * 100 / entries, 1) if entries else 0.0
    result = Result(stats={"entries": entries, "reversals": reversals, "rate_pct": rate})
    if entries < int(p["min_sample"]):
        result.skipped = "too few entries in the window to judge a reversal rate"
        return result
    if reversals < int(p["min_reversals"]) or reversals * 100 < int(p["max_rate_pct"]) * entries:
        return result
    by_person = await ctx.tx.fetch_all(
        "SELECT o.created_by, u.full_name, count(*) AS reversals, sum(o.total_minor) AS reversed_minor "
        "FROM journal_entries r JOIN journal_entries o ON o.org_id = r.org_id AND o.id = r.reverses_entry_id "
        "LEFT JOIN users u ON u.id = o.created_by "
        "WHERE r.org_id = app.current_org() AND r.posted_at >= %(s)s GROUP BY 1, 2 ORDER BY 3 DESC", {"s": since})
    examples = await ctx.tx.fetch_all(
        "SELECT r.id, r.seq, r.entry_date, r.narration, r.total_minor FROM journal_entries r "
        "WHERE r.org_id = app.current_org() AND r.entry_type = 'reversal' AND r.posted_at >= %(s)s "
        "ORDER BY r.total_minor DESC, r.seq LIMIT %(n)s", {"s": since, "n": _EVIDENCE_ROWS})
    result.findings.append(Finding(
        key=f"{ctx.as_of:%Y-%m}", severity="medium",
        title=f"{rate}% of entries were reversed",
        explanation=(
            f"{reversals} of {entries} entries posted since {ctx.since().isoformat()} were later reversed "
            f"({format_inr(int(totals['reversed_minor']))}). A high reversal rate points at weak review before "
            "posting — or at entries being posted and withdrawn around a reporting date."),
        evidence={"entries": entries, "reversals": reversals, "rate_pct": rate,
                  "reversed_minor": int(totals["reversed_minor"]), "threshold_pct": int(p["max_rate_pct"]),
                  "by_person": [{"user_id": str(r["created_by"]) if r["created_by"] else None, "name": r["full_name"],
                                 "reversals": int(r["reversals"]), "reversed_minor": int(r["reversed_minor"])}
                                for r in by_person],
                  "examples": [_entry_ref(e) for e in examples]},
        amount_minor=int(totals["reversed_minor"])))
    return result


# ---------------------------------------------------------------------------------------
# 10. Non-zero suspense balance  ·  11. Negative cash
# ---------------------------------------------------------------------------------------


async def _suspense_balance(ctx: Ctx) -> Result:
    p = ctx.params
    rows = await ctx.tx.fetch_all(
        "SELECT a.id, a.code, a.name, coalesce(sum(l.debit_minor - l.credit_minor), 0) AS balance_minor, "
        "       max(l.entry_date) AS last_posting, count(l.id) AS lines "
        "FROM accounts a LEFT JOIN ledger_lines l ON l.org_id = a.org_id AND l.account_id = a.id AND l.entry_date <= %(t)s "
        "WHERE a.org_id = app.current_org() AND (a.subtype = 'suspense' OR a.system_key = 'suspense') "
        "GROUP BY a.id, a.code, a.name HAVING abs(coalesce(sum(l.debit_minor - l.credit_minor), 0)) > %(tol)s",
        {"t": ctx.as_of, "tol": int(p["tolerance_minor"])})
    result = Result(stats={"accounts": len(rows)})
    for row in rows:
        balance = int(row["balance_minor"])
        age = (ctx.as_of - row["last_posting"]).days if row["last_posting"] else 0
        severity = "high" if abs(balance) >= int(p["high_amount_minor"]) else \
            "medium" if age > int(p["grace_days"]) else "low"
        recent = await ctx.tx.fetch_all(
            "SELECT e.id, e.seq, e.entry_date, e.narration, e.total_minor FROM ledger_lines l "
            "JOIN journal_entries e ON e.org_id = l.org_id AND e.id = l.entry_id "
            "WHERE l.org_id = app.current_org() AND l.account_id = %(a)s AND l.entry_date <= %(t)s "
            "ORDER BY l.entry_date DESC, e.seq DESC LIMIT %(n)s", {"a": row["id"], "t": ctx.as_of, "n": _EVIDENCE_ROWS})
        result.findings.append(Finding(
            key=str(row["id"]), severity=severity,
            title=f"Suspense account {row['code']} is not zero",
            explanation=(
                f"{row['name']} ({row['code']}) carries {format_inr(abs(balance))} "
                f"({'debit' if balance > 0 else 'credit'}); the last posting was {age} day(s) ago. Suspense is a "
                "parking place: every item in it is a transaction nobody has classified yet, and it must be "
                "cleared before the books are closed."),
            evidence={"account_id": str(row["id"]), "account_code": row["code"], "balance_minor": balance,
                      "days_since_last_posting": age, "lines": int(row["lines"]),
                      "recent_entries": [_entry_ref(e) for e in recent]},
            account_id=row["id"], amount_minor=abs(balance)))
    return result


async def _negative_cash(ctx: Ctx) -> Result:
    rows = await ctx.tx.fetch_all(
        "WITH daily AS ("
        "  SELECT l.account_id, l.entry_date, sum(l.debit_minor - l.credit_minor) AS net "
        "    FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
        "   WHERE l.org_id = app.current_org() AND a.is_cash AND l.entry_date <= %(t)s GROUP BY 1, 2), "
        "running AS ("
        "  SELECT account_id, entry_date, sum(net) OVER (PARTITION BY account_id ORDER BY entry_date) AS balance FROM daily) "
        "SELECT r.account_id, a.code, a.name, "
        "       (array_agg(r.balance ORDER BY r.entry_date DESC))[1] AS current_minor, "
        "       min(r.balance) FILTER (WHERE r.entry_date >= %(f)s) AS lowest_minor, "
        "       (array_agg(r.entry_date ORDER BY r.balance, r.entry_date) FILTER (WHERE r.entry_date >= %(f)s))[1] AS lowest_on "
        "FROM running r JOIN accounts a ON a.org_id = app.current_org() AND a.id = r.account_id "
        "GROUP BY r.account_id, a.code, a.name "
        "HAVING (array_agg(r.balance ORDER BY r.entry_date DESC))[1] < 0 "
        "    OR min(r.balance) FILTER (WHERE r.entry_date >= %(f)s) < 0",
        {"t": ctx.as_of, "f": ctx.since()})
    result = Result(stats={"accounts": len(rows)})
    for row in rows:
        current = int(row["current_minor"])
        lowest = int(row["lowest_minor"]) if row["lowest_minor"] is not None else current
        now_negative = current < 0
        result.findings.append(Finding(
            key=str(row["account_id"]), severity="high" if now_negative else "medium",
            title=f"{row['name']} ({row['code']}) " + ("is overdrawn in the books" if now_negative else "went negative"),
            explanation=(
                (f"The book balance is {format_inr(current)}. " if now_negative else
                 f"The book balance dropped to {format_inr(lowest)} on {row['lowest_on'].isoformat()} and has since "
                 f"recovered to {format_inr(current)}. ")
                + "A cash or bank account cannot hold less than nothing unless it is an overdraft facility: usually "
                  "a receipt is missing, a payment was booked twice, or entries are dated in the wrong order."),
            evidence={"account_id": str(row["account_id"]), "account_code": row["code"], "current_minor": current,
                      "lowest_minor": lowest, "lowest_on": row["lowest_on"].isoformat() if row["lowest_on"] else None},
            account_id=row["account_id"], amount_minor=abs(min(current, lowest))))
    return result


# ---------------------------------------------------------------------------------------
# 12. Dormant accounts suddenly active
# ---------------------------------------------------------------------------------------


async def _dormant_reactivated(ctx: Ctx) -> Result:
    p = ctx.params
    rows = await ctx.tx.fetch_all(
        "WITH recent AS ("
        "  SELECT l.account_id, min(l.entry_date) AS first_recent, count(*) AS lines, "
        "         sum(l.debit_minor + l.credit_minor) AS turnover_minor "
        "    FROM ledger_lines l "
        "   WHERE l.org_id = app.current_org() AND l.entry_date > %(cut)s AND l.entry_date <= %(t)s "
        "     AND l.entry_type NOT IN ('opening', 'closing') GROUP BY 1) "
        "SELECT r.account_id, a.code, a.name, r.first_recent, r.lines, r.turnover_minor, "
        "       (SELECT max(o.entry_date) FROM ledger_lines o WHERE o.org_id = app.current_org() "
        "          AND o.account_id = r.account_id AND o.entry_date <= %(cut)s) AS last_before "
        "FROM recent r JOIN accounts a ON a.org_id = app.current_org() AND a.id = r.account_id",
        {"cut": ctx.as_of - timedelta(days=int(p["recent_days"])), "t": ctx.as_of})
    result = Result(stats={"accounts_active_recently": len(rows)})
    for row in rows:
        if row["last_before"] is None:
            continue  # a new account is not a dormant one
        gap = (row["first_recent"] - row["last_before"]).days
        if gap < int(p["dormant_days"]) or int(row["turnover_minor"]) < int(p["min_amount_minor"]):
            continue
        turnover = int(row["turnover_minor"])
        result.findings.append(Finding(
            key=f"{row['account_id']}:{row['first_recent'].isoformat()}",
            severity="medium" if turnover >= int(p["high_amount_minor"]) else "low",
            title=f"Dormant account {row['code']} is active again",
            explanation=(
                f"{row['name']} ({row['code']}) had no postings for {gap} days (last on "
                f"{row['last_before'].isoformat()}) and then received {int(row['lines'])} posting(s) worth "
                f"{format_inr(turnover)} from {row['first_recent'].isoformat()}. Forgotten accounts are a "
                "favourite place to hide entries nobody reviews."),
            evidence={"account_id": str(row["account_id"]), "account_code": row["code"], "dormant_days": gap,
                      "last_posting_before": row["last_before"].isoformat(),
                      "reactivated_on": row["first_recent"].isoformat(), "lines": int(row["lines"]),
                      "turnover_minor": turnover},
            account_id=row["account_id"], amount_minor=turnover))
    return result


# ---------------------------------------------------------------------------------------
# 13. One person preparing AND approving an unusual share by value
# ---------------------------------------------------------------------------------------


async def _self_approval(ctx: Ctx) -> Result:
    p = ctx.params
    since = ist_day_start(ctx.since())
    rows = await ctx.tx.fetch_all(
        "WITH approved AS ("
        "  SELECT r.submitted_by, r.amount_minor, "
        "         (r.resolution = 'solo_self_approved' OR EXISTS ("
        "            SELECT 1 FROM approval_decisions d WHERE d.org_id = r.org_id AND d.request_id = r.id "
        "               AND d.decision = 'approve' AND d.decided_by = r.submitted_by)) AS self_approved "
        "    FROM approval_requests r "
        "   WHERE r.org_id = app.current_org() AND r.status = 'approved' AND r.amount_minor > 0 "
        "     AND r.resolved_at >= %(s)s) "
        "SELECT a.submitted_by, u.full_name, count(*) FILTER (WHERE a.self_approved) AS self_count, "
        "       coalesce(sum(a.amount_minor) FILTER (WHERE a.self_approved), 0) AS self_minor, "
        "       count(*) AS requests, sum(a.amount_minor) AS total_minor "
        "FROM approved a JOIN users u ON u.id = a.submitted_by GROUP BY 1, 2", {"s": since})
    people = int(await ctx.tx.fetch_val(
        "SELECT count(*) FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id "
        "WHERE m.org_id = app.current_org() AND m.status = 'active' AND r.key <> 'auditor' "
        "AND (m.expires_at IS NULL OR m.expires_at > now())") or 0)
    total = sum(int(r["total_minor"]) for r in rows)
    checked_by_others = sum(int(r["requests"]) - int(r["self_count"]) for r in rows)
    result = Result(stats={"approved_minor": total, "members": people, "checked_by_another_person": checked_by_others})
    if people < 2 and checked_by_others == 0:
        # A one-person workspace approves its own work by design, and says so on every entry.
        result.skipped = "solo workspace: self-approval is the expected, audited mode"
        return result
    for row in rows:
        self_minor, self_count = int(row["self_minor"]), int(row["self_count"])
        if self_count < int(p["min_count"]) or total == 0 or self_minor * 100 < int(p["max_share_pct"]) * total:
            continue
        share = round(self_minor * 100 / total, 1)
        result.findings.append(Finding(
            key=f"{row['submitted_by']}:{ctx.as_of:%Y-%m}", severity="high",
            title=f"{row['full_name']} prepared and approved {share}% of approved value",
            explanation=(
                f"Since {ctx.since().isoformat()}, {row['full_name']} both submitted and approved {self_count} "
                f"item(s) worth {format_inr(self_minor)} — {share}% of everything approved — in a workspace with "
                f"{people} people. Nobody else checked that work. Add a second approver, or review those items."),
            evidence={"user_id": str(row["submitted_by"]), "self_approved_count": self_count,
                      "self_approved_minor": self_minor, "approved_minor": total, "share_pct": share,
                      "members": people, "threshold_pct": int(p["max_share_pct"])},
            subject_user_id=row["submitted_by"], amount_minor=self_minor))
    return result


# ---------------------------------------------------------------------------------------
# 14. Statements tie out (the `checks` every ledger report carries)
# ---------------------------------------------------------------------------------------


async def _statement_integrity(ctx: Ctx) -> Result:
    tb = await reports.trial_balance(ctx.tx, as_of=ctx.as_of)
    bs = await reports.balance_sheet(ctx.tx, as_of=ctx.as_of)
    fy_start = await reports.fiscal_year_start(ctx.tx, ctx.as_of)
    cf = await reports.cash_flow(ctx.tx, date_from=fy_start, date_to=ctx.as_of)
    result = Result(stats={"trial_balance": tb["checks"], "balance_sheet": bs["checks"], "cash_flow": cf["checks"]})
    problems = [
        ("trial_balance", not tb["checks"]["balanced"], "Trial balance does not balance",
         "Total debits and total credits differ", tb["checks"]),
        ("balance_sheet", not bs["checks"]["balanced"], "Balance sheet does not balance",
         "Assets differ from liabilities plus equity", bs["checks"]),
        ("cash_flow", not cf["checks"]["reconciles"], "Cash flow statement does not reconcile",
         "Opening cash plus net cash flow differs from closing cash", cf["checks"]),
    ]
    for key, failed, title, what, checks in problems:
        if failed:
            difference = int(checks["difference_minor"])
            result.findings.append(Finding(
                key=key, severity="critical", title=title,
                explanation=(f"{what} by {format_inr(abs(difference))} as of {ctx.as_of.isoformat()}. Every posted "
                             "entry balances, so this should be impossible: it means ledger rows were changed "
                             "outside the application. Run the hash-chain verification."),
                evidence={"statement": key, "as_of": ctx.as_of.isoformat(), "checks": checks},
                amount_minor=abs(difference)))
    return result


# ---------------------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------------------

DETECTORS: dict[str, Detector] = {d.key: d for d in (
    Detector("ledger_chain", "Ledger hash chain", "Recomputes the ledger hash chain in PostgreSQL and independently "
             "in Python.", "condition", {}, _ledger_chain),
    Detector("audit_chain", "Audit log hash chain", "Recomputes the audit-log hash chain in PostgreSQL and "
             "independently in Python.", "condition", {}, _audit_chain),
    Detector("statement_integrity", "Statements tie out", "Trial balance, balance sheet and cash flow must satisfy "
             "their own checks.", "condition", {}, _statement_integrity),
    Detector("benford", "Benford's law", "First-digit distribution of posted amounts, per population.", "event",
             {"window_days": 365, "min_sample": 200, "min_amount_minor": 1_000,
              "chi_square_threshold": 20.09,  # p = 0.01 at 8 degrees of freedom
              "mad_threshold": 0.015},  # Nigrini's first-digit non-conformity boundary
             _benford),
    Detector("split_threshold", "Split under an approval band", "Several submissions by one person or to one party, "
             "each under an approval band, that together reach it.", "event",
             {"window_days": 90, "within_days": 7, "min_count": 2, "min_fraction_pct": 40,
              "extra_thresholds_minor": []}, _split_threshold),
    Detector("duplicates", "Possible duplicates", "Same amount and party (or narration) within a few days.", "event",
             {"window_days": 90, "within_days": 7, "min_amount_minor": 100_000, "high_amount_minor": 10_000_000},
             _duplicates),
    Detector("round_amounts", "Round-amount bias", "A person whose entries are mostly round figures.", "event",
             {"window_days": 90, "min_sample": 30, "max_share_pct": 60, "round_unit_minor": 100_000,
              "min_amount_minor": 500_000}, _round_amounts),
    Detector("off_hours", "Weekend and after-hours postings", "Entries posted by people outside working hours "
             "(India time).", "event",
             {"window_days": 30, "min_amount_minor": 10_000_000, "high_amount_minor": 100_000_000,
              "work_start_hour": 7, "work_end_hour": 22, "weekend_isodow": [7]}, _off_hours),
    Detector("backdated", "Back-dated entries", "Entries dated long before they were posted.", "event",
             {"window_days": 30, "max_lag_days": 45, "high_lag_days": 180, "min_amount_minor": 0}, _backdated),
    Detector("reversal_rate", "Reversal rate", "An unusually high share of entries being reversed.", "event",
             {"window_days": 90, "min_sample": 30, "min_reversals": 5, "max_rate_pct": 10}, _reversal_rate),
    Detector("suspense_balance", "Suspense not cleared", "Suspense accounts carrying a balance.", "condition",
             {"tolerance_minor": 0, "grace_days": 7, "high_amount_minor": 10_000_000}, _suspense_balance),
    Detector("negative_cash", "Negative cash", "Cash or bank accounts below zero in the books.", "condition",
             {"window_days": 30}, _negative_cash),
    Detector("dormant_reactivated", "Dormant account reactivated", "Accounts untouched for months that suddenly "
             "receive postings.", "event",
             {"dormant_days": 180, "recent_days": 30, "min_amount_minor": 0, "high_amount_minor": 10_000_000},
             _dormant_reactivated),
    Detector("self_approval", "Maker is also checker", "One person submitting and approving an unusual share of "
             "approved value.", "event",
             {"window_days": 90, "max_share_pct": 50, "min_count": 3}, _self_approval),
)}
