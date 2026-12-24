"""Statutory rule lookup — the only way payroll, tax and compliance code may obtain a rate,
slab, ceiling, threshold or due date.

    rule = await statutory.get(tx, "epf.contribution", on=pay_date)
    rate_bps = rule.int("employee_rate_bps")

* State-specific rules ('IN-KA') win over central ('IN').
* If nothing is effective on the date, ``RuleMissing`` is raised. There is no default,
  ever — a wrong statutory number is worse than a refusal.
* ``rule.verified`` drives the "Unverified — confirm with your CA" badges in the product.

Seed files in ``koshai/db/seeds/statutory/*.json`` are the reviewed source; each entry is
    {"code", "key"?, "jurisdiction"?, "effective_from", "effective_to"?, "regime"?, "title",
     "params", "source_ref", "source_url"?, "verification_status"?, "notes"?, "version"?}
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import psycopg

from koshai.core.db import Tx
from koshai.core.errors import AppError

SEED_DIR = Path(__file__).resolve().parent.parent / "db" / "seeds" / "statutory"


class RuleMissing(AppError):
    status, code = 422, "statutory_rule_missing"


@dataclass(frozen=True, slots=True)
class Rule:
    id: Any
    code: str
    key: str
    jurisdiction: str
    effective_from: date
    effective_to: date | None
    regime: str | None
    title: str
    params: dict[str, Any]
    source_ref: str
    source_url: str | None
    verification_status: str

    @property
    def verified(self) -> bool:
        return self.verification_status == "verified"

    def int(self, name: str) -> int:
        value = self.params.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise RuleMissing(f"Statutory rule {self.code} has no integer parameter '{name}'.")
        return value

    def get(self, name: str, default: Any = None) -> Any:
        return self.params.get(name, default)

    def citation(self) -> dict[str, Any]:
        return {
            "rule_id": str(self.id), "code": self.code, "key": self.key, "title": self.title,
            "jurisdiction": self.jurisdiction, "effective_from": self.effective_from.isoformat(),
            "effective_to": self.effective_to.isoformat() if self.effective_to else None,
            "regime": self.regime, "source_ref": self.source_ref, "source_url": self.source_url,
            "verification_status": self.verification_status,
        }


_COLUMNS = ("id, code, key, jurisdiction, effective_from, effective_to, regime, title, params, "
            "source_ref, source_url, verification_status")


def _rule(row: dict[str, Any]) -> Rule:
    return Rule(**{k: row[k] for k in Rule.__slots__})


def _jurisdictions(state: str | None) -> list[str]:
    if state:
        code = state.upper()
        return [code if code.startswith("IN-") else f"IN-{code}", "IN"]
    return ["IN"]


async def find(tx: Tx, code: str, *, on: date, key: str = "", state: str | None = None) -> Rule | None:
    row = await tx.fetch_one(
        f"SELECT {_COLUMNS} FROM statutory_rules "  # noqa: S608 - constant column list
        "WHERE code = %(c)s AND key = %(k)s AND jurisdiction = ANY(%(j)s) "
        "AND effective_from <= %(d)s AND (effective_to IS NULL OR effective_to >= %(d)s) "
        "AND verification_status <> 'superseded' "
        "ORDER BY (jurisdiction <> 'IN') DESC, effective_from DESC LIMIT 1",
        {"c": code, "k": key, "j": _jurisdictions(state), "d": on},
    )
    return _rule(row) if row else None


async def get(tx: Tx, code: str, *, on: date, key: str = "", state: str | None = None) -> Rule:
    rule = await find(tx, code, on=on, key=key, state=state)
    if rule is None:
        where = f" in {state}" if state else ""
        suffix = f" [{key}]" if key else ""
        raise RuleMissing(
            f"No statutory rule '{code}'{suffix} is on file for {on.isoformat()}{where}. "
            "KoshAI will not guess a statutory value — add the rule (with its source) or ask your CA.",
            details={"code": code, "key": key, "on": on.isoformat(), "state": state},
        )
    return rule


async def list_effective(tx: Tx, code_prefix: str, *, on: date, state: str | None = None) -> list[Rule]:
    rows = await tx.fetch_all(
        f"SELECT DISTINCT ON (code, key) {_COLUMNS} FROM statutory_rules "  # noqa: S608
        "WHERE code LIKE %(p)s AND jurisdiction = ANY(%(j)s) "
        "AND effective_from <= %(d)s AND (effective_to IS NULL OR effective_to >= %(d)s) "
        "AND verification_status <> 'superseded' "
        "ORDER BY code, key, (jurisdiction <> 'IN') DESC, effective_from DESC",
        {"p": code_prefix.replace("%", "") + "%", "j": _jurisdictions(state), "d": on},
    )
    return [_rule(r) for r in rows]


def load_seeds(conn: psycopg.Connection) -> int:
    """Upsert reviewed seed files (run by `koshai migrate` as koshai_owner). Idempotent.

    A stored rule is only overwritten by a seed with a higher ``version``, so a correction
    ships as an explicit version bump and never silently.
    """
    count = 0
    if not SEED_DIR.exists():
        return 0
    only = {x.strip() for x in os.environ.get("KOSHAI_SEED_FILES", "").split(",") if x.strip()}
    for path in sorted(SEED_DIR.glob("*.json")):
        if only and path.stem not in only:
            continue
        for entry in json.loads(path.read_text(encoding="utf-8")):
            conn.execute(
                "INSERT INTO statutory_rules (code, key, jurisdiction, effective_from, effective_to, regime, title, "
                " params, source_ref, source_url, verification_status, notes, version) "
                "VALUES (%(code)s, %(key)s, %(jurisdiction)s, %(effective_from)s, %(effective_to)s, %(regime)s, "
                " %(title)s, %(params)s::jsonb, %(source_ref)s, %(source_url)s, %(verification_status)s, %(notes)s, %(version)s) "
                "ON CONFLICT (code, key, jurisdiction, effective_from) DO UPDATE SET "
                " effective_to = EXCLUDED.effective_to, regime = EXCLUDED.regime, title = EXCLUDED.title, "
                " params = EXCLUDED.params, source_ref = EXCLUDED.source_ref, source_url = EXCLUDED.source_url, "
                " verification_status = EXCLUDED.verification_status, notes = EXCLUDED.notes, "
                " version = EXCLUDED.version, updated_at = now() "
                "WHERE statutory_rules.version < EXCLUDED.version",
                {
                    "code": entry["code"], "key": entry.get("key", ""),
                    "jurisdiction": entry.get("jurisdiction", "IN"),
                    "effective_from": entry["effective_from"], "effective_to": entry.get("effective_to"),
                    "regime": entry.get("regime"), "title": entry["title"],
                    "params": json.dumps(entry["params"]), "source_ref": entry["source_ref"],
                    "source_url": entry.get("source_url"),
                    "verification_status": entry.get("verification_status", "unverified"),
                    "notes": entry.get("notes"), "version": entry.get("version", 1),
                },
            )
            count += 1
    return count
