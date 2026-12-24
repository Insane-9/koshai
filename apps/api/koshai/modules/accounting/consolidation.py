"""Multi-entity consolidation and intercompany eliminations.

Approach (documented because the alternatives all change single-entity books)
  * Every journal entry belongs to exactly one legal entity, and each entity's books balance
    on their own. Consolidated statements are built as a worksheet: one column per selected
    entity (each produced by the ledger's own statement code), one column for eliminations,
    and their sum. Because every column balances, the consolidated statements tie out.
  * Eliminations are real, approved journal entries of entry_type ``elimination`` — but they
    are posted ONLY to a designated *elimination entity* (created on first use, entity_type
    'other', recorded in ``consolidation_settings``). That entity holds nothing else, so the
    books of every operating entity are untouched: an entity-filtered report never sees an
    elimination. The unfiltered ("all entities") ledger view is the consolidated view.
  * Eliminations are group-level. They are included when a consolidated report covers every
    operating entity, and left out (with the reason stated) for a partial selection.
  * Each run posts the DELTA between what should be eliminated as at the chosen date and what
    the elimination entity already carries. Re-running is therefore safe: with unchanged books
    the delta is zero and there is nothing to post; when intercompany balances are settled the
    next run unwinds the elimination automatically.

What gets eliminated
  account pair : the debit balance of account A across the group against the credit balance
                 of account B across the group ("Due from group companies" vs "Due to group
                 companies", or intercompany charges vs intercompany revenue). The matched
                 amount — the smaller of the two — is eliminated; any difference is reported
                 as unreconciled and stays visible. Nothing is plugged.
  party link   : a customer/vendor record in one entity's books that is another entity of the
                 group. Receivable-type balances with that party in entity X are matched
                 against payable-type balances with the mirror party in entity Y.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field, StringConstraints, model_validator

from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Invalid, NotFound
from koshai.core.money import allocate
from koshai.modules.accounting import common, runs
from koshai.modules.accounting.common import account_ref
from koshai.modules.ledger import reports as ledger_reports
from koshai.modules.ledger import service as ledger
from koshai.modules.ledger.service import JournalBuilder

ELIMINATION_ENTITY_NAME = "Consolidation eliminations"
_PNL_TYPES = ("income", "expense")


# ---------------------------------------------------------------------------------------
# Settings and the elimination entity
# ---------------------------------------------------------------------------------------


async def elimination_entity_id(tx: Tx) -> uuid.UUID | None:
    return await tx.fetch_val(  # type: ignore[no-any-return]
        "SELECT elimination_entity_id FROM consolidation_settings WHERE org_id = app.current_org()")


async def _entities(tx: Tx) -> list[dict[str, Any]]:
    return await tx.fetch_all(
        "SELECT id, name, entity_type, status, is_default, parent_entity_id FROM entities "
        "WHERE org_id = app.current_org() ORDER BY is_default DESC, name, id")


async def settings(tx: Tx, p: Principal) -> dict[str, Any]:
    elim = await elimination_entity_id(tx)
    entities = [e for e in await _entities(tx) if p.can_see_entity(e["id"])]
    return {"elimination_entity_id": elim,
            "operating_entities": [e for e in entities if e["id"] != elim],
            "elimination_entity": next((e for e in entities if e["id"] == elim), None),
            "approach": "Eliminations are posted to a dedicated elimination entity; operating entities' books are "
                        "never touched. Consolidated = Σ operating entities + eliminations."}


async def ensure_elimination_entity(tx: Tx, p: Principal) -> uuid.UUID:
    await tx.lock("consolidation:elimination_entity")
    existing = await elimination_entity_id(tx)
    if existing is not None:
        return existing
    row = await tx.fetch_one(
        "INSERT INTO entities (org_id, name, legal_name, entity_type, is_default) "
        "VALUES (app.current_org(), %(n)s, %(n)s, 'other', false) RETURNING id", {"n": ELIMINATION_ENTITY_NAME})
    assert row is not None
    await tx.execute(
        "INSERT INTO consolidation_settings (org_id, elimination_entity_id, created_by) VALUES (app.current_org(), %(e)s, %(u)s)",
        {"e": row["id"], "u": p.user_id})
    await tx.audit("accounting.elimination_entity_created", "entity", row["id"], {"name": ELIMINATION_ENTITY_NAME})
    return row["id"]  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------------------
# Intercompany links
# ---------------------------------------------------------------------------------------


class IntercompanyLinkIn(BaseModel):
    kind: Literal["account_pair", "party"]
    label: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    account_a: str | None = Field(default=None, description="Debit-side account (receivable / expense): id, system_key or code")
    account_b: str | None = Field(default=None, description="Credit-side account (payable / income)")
    entity_id: uuid.UUID | None = None
    party_type: Literal["vendor", "customer", "employee", "other"] | None = None
    party_id: uuid.UUID | None = None
    counterparty_entity_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _shape(self) -> IntercompanyLinkIn:
        pair = (self.account_a, self.account_b)
        party = (self.entity_id, self.party_type, self.party_id, self.counterparty_entity_id)
        if self.kind == "account_pair":
            if any(v is None for v in pair) or any(v is not None for v in party):
                raise ValueError("an account pair needs account_a and account_b, and nothing else")
        else:
            if any(v is None for v in party) or any(v is not None for v in pair):
                raise ValueError("a party link needs entity_id, party_type, party_id and counterparty_entity_id, and nothing else")
            if self.entity_id == self.counterparty_entity_id:
                raise ValueError("a party cannot be intercompany with its own entity")
        return self


async def list_links(tx: Tx, *, include_archived: bool = False) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT k.id, k.kind, k.label, k.status, k.created_at, "
        "       k.account_a_id, a.code AS account_a_code, a.name AS account_a_name, "
        "       k.account_b_id, b.code AS account_b_code, b.name AS account_b_name, "
        "       k.entity_id, e.name AS entity_name, k.party_type, k.party_id, "
        "       k.counterparty_entity_id, c.name AS counterparty_entity_name "
        "FROM intercompany_links k "
        "LEFT JOIN accounts a ON a.org_id = k.org_id AND a.id = k.account_a_id "
        "LEFT JOIN accounts b ON b.org_id = k.org_id AND b.id = k.account_b_id "
        "LEFT JOIN entities e ON e.org_id = k.org_id AND e.id = k.entity_id "
        "LEFT JOIN entities c ON c.org_id = k.org_id AND c.id = k.counterparty_entity_id "
        "WHERE k.org_id = app.current_org() AND (%(all)s OR k.status = 'active') ORDER BY k.kind, lower(k.label), k.id",
        {"all": include_archived})
    return {"items": rows, "total": len(rows)}


async def create_link(tx: Tx, p: Principal, body: IntercompanyLinkIn) -> dict[str, Any]:
    params: dict[str, Any] = {"kind": body.kind, "label": body.label, "a": None, "b": None, "e": body.entity_id,
                              "pt": body.party_type, "pi": body.party_id, "c": body.counterparty_entity_id,
                              "u": p.user_id}
    if body.kind == "account_pair":
        assert body.account_a is not None and body.account_b is not None
        refs = await ledger.resolve_accounts(tx, {body.account_a, body.account_b})
        accounts = await common.load_accounts(tx)
        a, b = accounts[refs[body.account_a]], accounts[refs[body.account_b]]
        if a["id"] == b["id"]:
            raise Invalid("An intercompany pair needs two different accounts.", code="same_account")
        if (a["type"] in _PNL_TYPES) != (b["type"] in _PNL_TYPES):
            raise Invalid("Pair a balance-sheet account with a balance-sheet account, or an income account with an "
                          "expense account — not one of each.", code="mixed_pair")
        used = await tx.fetch_val(
            "SELECT 1 FROM intercompany_links WHERE org_id = app.current_org() AND kind = 'account_pair' "
            "AND status = 'active' AND (account_a_id = ANY (%(i)s) OR account_b_id = ANY (%(i)s))",
            {"i": [a["id"], b["id"]]})
        if used:
            raise Conflict("One of these accounts is already part of an intercompany pair.", code="account_already_paired")
        params.update(a=a["id"], b=b["id"])
    else:
        elim = await elimination_entity_id(tx)
        known = {e["id"] for e in await _entities(tx)}
        for entity in (body.entity_id, body.counterparty_entity_id):
            if entity not in known or entity == elim or not p.can_see_entity(entity):
                raise Invalid("Unknown entity.", code="unknown_entity")
    row = await tx.fetch_one(
        "INSERT INTO intercompany_links (org_id, kind, label, account_a_id, account_b_id, entity_id, party_type, "
        " party_id, counterparty_entity_id, created_by) "
        "VALUES (app.current_org(), %(kind)s, %(label)s, %(a)s, %(b)s, %(e)s, %(pt)s, %(pi)s, %(c)s, %(u)s) RETURNING id",
        params)
    assert row is not None
    await tx.audit("accounting.intercompany_link_created", "intercompany_link", row["id"],
                   {"kind": body.kind, "label": body.label})
    created: dict[str, Any] = next(link for link in (await list_links(tx))["items"] if link["id"] == row["id"])
    return created


async def archive_link(tx: Tx, link_id: uuid.UUID) -> None:
    changed = await tx.execute(
        "UPDATE intercompany_links SET status = 'archived' WHERE org_id = app.current_org() AND id = %(i)s "
        "AND status = 'active'", {"i": link_id})
    if not changed:
        raise NotFound("Intercompany link not found.")
    await tx.audit("accounting.intercompany_link_archived", "intercompany_link", link_id)


# ---------------------------------------------------------------------------------------
# Consolidated statements (worksheet: entity columns + eliminations = consolidated)
# ---------------------------------------------------------------------------------------


async def _selection(tx: Tx, p: Principal, entity_ids: list[uuid.UUID] | None,
                     include_eliminations: bool | None) -> dict[str, Any]:
    elim = await elimination_entity_id(tx)
    everything = await _entities(tx)
    operating = [e for e in everything if e["id"] != elim]
    visible = [e for e in operating if p.can_see_entity(e["id"])]
    if entity_ids:
        wanted = set(entity_ids)
        selected = [e for e in visible if e["id"] in wanted]
        if len(selected) != len(wanted):
            raise NotFound("One of the selected entities was not found.", code="unknown_entity")
    else:
        selected = visible
    if not selected:
        raise Invalid("Select at least one entity.", code="no_entities")
    whole_group = {e["id"] for e in selected} == {e["id"] for e in operating}
    if include_eliminations and not whole_group:
        raise Invalid("Eliminations are computed for the whole group. Select every entity, or leave eliminations out.",
                      code="eliminations_need_whole_group")
    included = bool(elim) and whole_group and include_eliminations is not False
    if included:
        reason = None
    elif elim is None:
        reason = "no eliminations have been posted"
    elif not whole_group:
        reason = "partial selection: eliminations apply to the whole group only"
    else:
        reason = "left out on request"
    return {"entities": [{"id": e["id"], "name": e["name"]} for e in selected],
            "elimination_entity_id": elim if included else None,
            "eliminations": {"included": included, "entity_id": elim, "reason": reason}}


def _columns(sel: dict[str, Any]) -> list[tuple[str, uuid.UUID]]:
    cols = [(str(e["id"]), e["id"]) for e in sel["entities"]]
    if sel["elimination_entity_id"]:
        cols.append(("eliminations", sel["elimination_entity_id"]))
    return cols


def _blank(cols: list[tuple[str, uuid.UUID]]) -> dict[str, int]:
    return {key: 0 for key, _ in cols}


async def trial_balance(tx: Tx, p: Principal, *, as_of: date, entity_ids: list[uuid.UUID] | None,
                        include_eliminations: bool | None) -> dict[str, Any]:
    sel = await _selection(tx, p, entity_ids, include_eliminations)
    cols = _columns(sel)
    rows: dict[uuid.UUID, dict[str, Any]] = {}
    for key, entity in cols:
        for line in (await ledger_reports.trial_balance(tx, as_of=as_of, entity_id=entity))["rows"]:
            row = rows.setdefault(line["account_id"], {
                "account_id": line["account_id"], "code": line["code"], "name": line["name"], "type": line["type"],
                "columns": _blank(cols)})
            row["columns"][key] += line["debit_minor"] - line["credit_minor"]
    total_debit = total_credit = 0
    out = []
    for row in sorted(rows.values(), key=lambda r: r["code"]):
        net = sum(row["columns"].values())
        row["debit_minor"], row["credit_minor"] = (net, 0) if net >= 0 else (0, -net)
        total_debit += row["debit_minor"]
        total_credit += row["credit_minor"]
        out.append(row)
    return {"as_of": as_of, **{k: sel[k] for k in ("entities", "eliminations")}, "column_keys": [k for k, _ in cols],
            "column_sign": "debit-positive net balance per column", "rows": out,
            "total_debit_minor": total_debit, "total_credit_minor": total_credit,
            "checks": {"balanced": total_debit == total_credit, "difference_minor": total_debit - total_credit}}


async def profit_and_loss(tx: Tx, p: Principal, *, date_from: date, date_to: date,
                          entity_ids: list[uuid.UUID] | None, include_eliminations: bool | None) -> dict[str, Any]:
    sel = await _selection(tx, p, entity_ids, include_eliminations)
    cols = _columns(sel)
    sections: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    summary: dict[str, int] = {}
    summary_by_column: dict[str, dict[str, int]] = {}
    for key, entity in cols:
        pnl = await ledger_reports.profit_and_loss(tx, date_from=date_from, date_to=date_to, entity_id=entity)
        summary_by_column[key] = pnl["summary"]
        for name, value in pnl["summary"].items():
            summary[name] = summary.get(name, 0) + value
        for section in pnl["sections"]:
            if section["key"] not in sections:
                order.append(section["key"])
                sections[section["key"]] = {"key": section["key"], "label": section["label"], "lines": {},
                                            "columns": _blank(cols), "total_minor": 0}
            bucket = sections[section["key"]]
            bucket["columns"][key] += section["total_minor"]
            bucket["total_minor"] += section["total_minor"]
            for line in section["lines"]:
                row = bucket["lines"].setdefault(line["account_id"], {
                    "account_id": line["account_id"], "code": line["code"], "name": line["name"],
                    "columns": _blank(cols), "amount_minor": 0})
                row["columns"][key] += line["amount_minor"]
                row["amount_minor"] += line["amount_minor"]
    out_sections = []
    for name in order:
        bucket = sections[name]
        bucket["lines"] = sorted(bucket["lines"].values(), key=lambda r: r["code"])
        out_sections.append(bucket)
    return {"date_from": date_from, "date_to": date_to, **{k: sel[k] for k in ("entities", "eliminations")},
            "column_keys": [k for k, _ in cols], "sections": out_sections, "summary": summary,
            "summary_by_column": summary_by_column}


async def balance_sheet(tx: Tx, p: Principal, *, as_of: date, entity_ids: list[uuid.UUID] | None,
                        include_eliminations: bool | None) -> dict[str, Any]:
    sel = await _selection(tx, p, entity_ids, include_eliminations)
    cols = _columns(sel)
    groups: dict[str, dict[Any, dict[str, Any]]] = {}
    order: list[str] = []
    for key, entity in cols:
        sheet = await ledger_reports.balance_sheet(tx, as_of=as_of, entity_id=entity)
        for group, lines in sheet["groups"].items():
            if group not in groups:
                order.append(group)
                groups[group] = {}
            for line in lines:
                row = groups[group].setdefault(line["account_id"] or "earnings", {
                    "account_id": line["account_id"], "code": line["code"], "name": line["name"],
                    "schedule_iii_head": line["schedule_iii_head"], "columns": _blank(cols), "amount_minor": 0})
                row["columns"][key] += line["amount_minor"]
                row["amount_minor"] += line["amount_minor"]
    out_groups: dict[str, list[dict[str, Any]]] = {}
    totals: dict[str, int] = {}
    for group in order:
        lines = sorted((r for r in groups[group].values() if r["amount_minor"] != 0 or any(r["columns"].values())),
                       key=lambda r: (r["account_id"] is None, r["code"]))
        out_groups[group] = lines
        totals[group] = sum(line["amount_minor"] for line in lines)
    assets = totals.get("current_assets", 0) + totals.get("non_current_assets", 0)
    liabilities = totals.get("current_liabilities", 0) + totals.get("non_current_liabilities", 0)
    equity = totals.get("equity", 0)
    return {"as_of": as_of, **{k: sel[k] for k in ("entities", "eliminations")}, "column_keys": [k for k, _ in cols],
            "groups": out_groups, "totals": totals, "total_assets_minor": assets,
            "total_liabilities_minor": liabilities, "total_equity_minor": equity,
            "checks": {"balanced": assets == liabilities + equity, "difference_minor": assets - liabilities - equity}}


# ---------------------------------------------------------------------------------------
# Elimination proposal
# ---------------------------------------------------------------------------------------


class EliminationIn(BaseModel):
    as_of: date


def _matched(debit_side: int, credit_side: int) -> int:
    """How much of two mirrored balances cancels out: the smaller one, when they point the same way."""
    if debit_side > 0 and credit_side > 0:
        return min(debit_side, credit_side)
    if debit_side < 0 and credit_side < 0:
        return max(debit_side, credit_side)
    return 0


def _spread(total: int, weights: dict[uuid.UUID, int]) -> dict[uuid.UUID, int]:
    """Split a matched amount across the accounts that carry it, in proportion to their balances."""
    ids = sorted(weights, key=str)
    positive = [max(weights[i] if total >= 0 else -weights[i], 0) for i in ids]
    if not ids or sum(positive) == 0:
        return {}
    return dict(zip(ids, allocate(total, positive), strict=True))


async def compute_elimination(tx: Tx, *, as_of: date) -> dict[str, Any]:
    """The elimination journal as at ``as_of`` (pure read): target eliminations minus what is already posted."""
    elim = await elimination_entity_id(tx)
    accounts = await common.load_accounts(tx)
    entities = {e["id"]: e for e in await _entities(tx)}
    links = (await list_links(tx))["items"]
    pair_links = [k for k in links if k["kind"] == "account_pair"]
    party_links = [k for k in links if k["kind"] == "party"]
    paired_accounts = {k["account_a_id"] for k in pair_links} | {k["account_b_id"] for k in pair_links}
    target: dict[uuid.UUID, int] = {}  # debit-positive balance the elimination entity SHOULD carry, per account

    pairs: list[dict[str, Any]] = []
    if pair_links:
        rows = await tx.fetch_all(
            "SELECT l.entity_id, l.account_id, sum(l.debit_minor - l.credit_minor)::bigint AS net FROM ledger_lines l "
            "WHERE l.org_id = app.current_org() AND l.entry_date <= %(d)s AND l.account_id = ANY (%(a)s) "
            "AND (%(x)s::uuid IS NULL OR l.entity_id <> %(x)s) GROUP BY l.entity_id, l.account_id",
            {"d": as_of, "a": list(paired_accounts), "x": elim})
        nets: dict[uuid.UUID, dict[uuid.UUID, int]] = {}
        for row in rows:
            nets.setdefault(row["account_id"], {})[row["entity_id"]] = int(row["net"])
        for link in pair_links:
            a, b = accounts[link["account_a_id"]], accounts[link["account_b_id"]]
            a_total = sum(nets.get(a["id"], {}).values())
            b_total = -sum(nets.get(b["id"], {}).values())
            matched = _matched(a_total, b_total)
            if matched:
                target[a["id"]] = target.get(a["id"], 0) - matched
                target[b["id"]] = target.get(b["id"], 0) + matched
            pairs.append({
                "link_id": link["id"], "label": link["label"],
                "account_a": {**account_ref(a, a_total), "by_entity": {str(e): v for e, v in sorted(
                    nets.get(a["id"], {}).items(), key=lambda kv: str(kv[0]))}},
                "account_b": {**account_ref(b, b_total), "by_entity": {str(e): -v for e, v in sorted(
                    nets.get(b["id"], {}).items(), key=lambda kv: str(kv[0]))}},
                "matched_minor": matched, "unreconciled_minor": a_total - b_total})

    party_pairs: list[dict[str, Any]] = []
    if party_links:
        rows = await tx.fetch_all(
            "SELECT k.entity_id, k.counterparty_entity_id, l.account_id, a.subtype, "
            "       sum(l.debit_minor - l.credit_minor)::bigint AS net "
            "FROM intercompany_links k "
            "JOIN ledger_lines l ON l.org_id = k.org_id AND l.entity_id = k.entity_id AND l.party_type = k.party_type "
            "                   AND l.party_id = k.party_id "
            "JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id "
            "WHERE k.org_id = app.current_org() AND k.kind = 'party' AND k.status = 'active' "
            "AND a.subtype IN ('receivable', 'payable') AND l.entry_date <= %(d)s "
            "GROUP BY k.entity_id, k.counterparty_entity_id, l.account_id, a.subtype", {"d": as_of})
        receivable: dict[tuple[uuid.UUID, uuid.UUID], dict[uuid.UUID, int]] = {}
        payable: dict[tuple[uuid.UUID, uuid.UUID], dict[uuid.UUID, int]] = {}
        for row in rows:
            if row["account_id"] in paired_accounts:
                continue  # that balance is already handled by an account pair
            key = (row["entity_id"], row["counterparty_entity_id"])
            if row["subtype"] == "receivable":
                receivable.setdefault(key, {})[row["account_id"]] = int(row["net"])
            else:
                payable.setdefault(key, {})[row["account_id"]] = -int(row["net"])
        for holder, debtor in sorted(set(receivable) | {(y, x) for x, y in payable}, key=lambda k: (str(k[0]), str(k[1]))):
            owed = receivable.get((holder, debtor), {})          # holder's books: due from debtor
            owing = payable.get((debtor, holder), {})            # debtor's books: due to holder
            r_total, p_total = sum(owed.values()), sum(owing.values())
            matched = _matched(r_total, p_total)
            for account_id, part in _spread(matched, owed).items():
                target[account_id] = target.get(account_id, 0) - part
            for account_id, part in _spread(matched, owing).items():
                target[account_id] = target.get(account_id, 0) + part
            party_pairs.append({
                "receivable_entity_id": holder, "receivable_entity": entities[holder]["name"],
                "payable_entity_id": debtor, "payable_entity": entities[debtor]["name"],
                "receivable_minor": r_total, "payable_minor": p_total, "matched_minor": matched,
                "unreconciled_minor": r_total - p_total})

    current: dict[uuid.UUID, int] = {}
    if elim is not None:
        for row in await tx.fetch_all(
                "SELECT l.account_id, sum(l.debit_minor - l.credit_minor)::bigint AS net FROM ledger_lines l "
                "WHERE l.org_id = app.current_org() AND l.entity_id = %(x)s AND l.entry_date <= %(d)s "
                "GROUP BY l.account_id HAVING sum(l.debit_minor - l.credit_minor) <> 0", {"x": elim, "d": as_of}):
            current[row["account_id"]] = int(row["net"])

    deltas = {account_id: target.get(account_id, 0) - current.get(account_id, 0)
              for account_id in set(target) | set(current)}
    deltas = {k: v for k, v in deltas.items() if v != 0}
    journal: dict[str, Any] | None = None
    if deltas:
        jb = JournalBuilder(
            entry_date=as_of, entity_id=elim, entry_type="elimination", source_type="ic_elimination",
            narration=f"Intercompany elimination as at {as_of.isoformat()}", metadata={"as_of": as_of.isoformat()})
        for account_id in sorted(deltas, key=lambda i: accounts[i]["code"]):
            jb.debit(account_id, deltas[account_id], memo="Intercompany elimination")
        journal = jb.build().model_dump(mode="json")
    lines = [{**account_ref(accounts[i], deltas[i]), "target_minor": target.get(i, 0), "posted_minor": current.get(i, 0)}
             for i in sorted(deltas, key=lambda i: accounts[i]["code"])]
    proposal: dict[str, Any] = runs.jsonable({
        "as_of": as_of, "elimination_entity_id": elim, "pairs": pairs, "party_pairs": party_pairs,
        "adjustments": lines, "journal": journal,
        "unreconciled_minor": sum(abs(x["unreconciled_minor"]) for x in pairs + party_pairs),
        "checks": {"balanced": sum(deltas.values()) == 0, "targets_balanced": sum(target.values()) == 0},
        "sign": "adjustments are debit-positive amounts posted to the elimination entity",
    })
    return proposal


async def preview_elimination(tx: Tx, p: Principal, *, as_of: date) -> dict[str, Any]:
    common.require_all_entities(p, "An intercompany elimination")
    return await compute_elimination(tx, as_of=as_of)


async def run_elimination(tx: Tx, p: Principal, body: EliminationIn) -> dict[str, Any]:
    common.require_all_entities(p, "An intercompany elimination")
    elim = await ensure_elimination_entity(tx, p)
    proposal = await compute_elimination(tx, as_of=body.as_of)
    if proposal["journal"] is None:
        raise Invalid("Nothing to eliminate: intercompany balances are already eliminated as at this date.",
                      code="nothing_to_eliminate")
    total = sum(line["debit_minor"] for line in proposal["journal"]["lines"])
    return await runs.submit(
        tx, p, kind="ic_elimination", entity_id=elim, entry_date=body.as_of,
        title=f"Intercompany elimination as at {body.as_of.isoformat()}", period_end=body.as_of,
        dedupe_key=f"ic_elimination:{body.as_of.isoformat()}", amount_minor=total,
        summary={"as_of": body.as_of, "eliminated_minor": total, "unreconciled_minor": proposal["unreconciled_minor"],
                 "pairs": len(proposal["pairs"]) + len(proposal["party_pairs"])},
        payload={"proposal": proposal})


@runs.poster("ic_elimination")
async def _post_elimination(tx: Tx, run: dict[str, Any], request: dict[str, Any], actor: Principal | None) -> None:
    proposal = run["payload"]["proposal"]
    fresh = await compute_elimination(tx, as_of=date.fromisoformat(proposal["as_of"]))
    if fresh["journal"] != proposal["journal"] or not proposal["journal"].get("entity_id"):
        raise runs.books_changed()
    journal = {**proposal["journal"], "source_id": str(run["id"]), "idempotency_key": f"ic_elimination:{run['id']}"}
    await runs.post_journal(tx, run, request, journal,
                            allow_soft_closed=bool(actor and actor.can("ledger.periods.manage")))
    # Post-condition, checked while this transaction holds the ledger's append lock.
    if (await compute_elimination(tx, as_of=date.fromisoformat(proposal["as_of"])))["journal"] is not None:
        raise runs.books_changed()
