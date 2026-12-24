"""CA Review Brief: a one-click PDF snapshot for the workspace's external Chartered Accountant.

The PDF goes through ``koshai.core.storage.put`` (encrypted, SHA-256 indexed); the brief row
records the object id, hash and size and is append-only. Downloading re-checks the hash.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import date
from typing import Any

from koshai.core import storage
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, NotFound
from koshai.modules.copilot import compliance, pdf, scan
from koshai.modules.copilot.common import (
    ADVISORY_NOTICE,
    DISCLAIMER,
    JS,
    entity_profile,
    fiscal_label,
    resolve_entity,
    table_exists,
    today_ist,
)
from koshai.modules.ledger import reports

CALENDAR_DAYS = 60
PDF_ONLY = frozenset({"application/pdf"})
_COLUMNS = ("id, as_of, period_from, fiscal_year_label, entity_id, summary, open_findings_count, red_flags_count, "
            "unverified_rules_cnt, object_id, sha256, size_bytes, generated_by, created_at")


async def generate(c: Container, tx: Tx, p: Principal, *, as_of: date | None = None,
                   entity_id: uuid.UUID | None = None) -> dict[str, Any]:
    ref = as_of or today_ist()
    scope = await resolve_entity(tx, p, entity_id)
    entity = await entity_profile(tx, scope)
    fy_start = await reports.fiscal_year_start(tx, ref)
    fy_label = fiscal_label(fy_start)
    tb = await reports.trial_balance(tx, as_of=ref, entity_id=scope)
    pnl = await reports.profit_and_loss(tx, date_from=fy_start, date_to=ref, entity_id=scope)
    bs = await reports.balance_sheet(tx, as_of=ref, entity_id=scope)
    cash = await reports.cash_position(tx, ref, scope)
    flags = await scan.red_flags(c, tx, as_of=ref, entity_id=scope, state=entity.get("state_code"))
    cal = await compliance.calendar(tx, as_of=ref, entity_id=scope, horizon_days=CALENDAR_DAYS)
    open_findings = 0
    if await table_exists(tx, "audit_findings"):
        open_findings = int(await tx.fetch_val(
            "SELECT count(*) FROM audit_findings WHERE org_id = app.current_org() AND status = 'open'") or 0)
    org_name = await tx.fetch_val("SELECT name FROM organizations WHERE id = app.current_org()")
    s = pnl["summary"]
    period = f"{fy_start:%d %b %Y} – {ref:%d %b %Y}"
    figures = [
        {"label": "Cash and bank", "amount_minor": cash, "source": f"ledger cash accounts on {ref:%d %b %Y}"},
        {"label": "Revenue", "amount_minor": s["revenue_minor"], "source": f"profit and loss {period}"},
        {"label": "Total expenses", "amount_minor": s["total_expense_minor"], "source": f"profit and loss {period}"},
        {"label": "Net profit", "amount_minor": s["net_profit_minor"], "source": f"profit and loss {period}"},
        {"label": "Total assets", "amount_minor": bs["total_assets_minor"], "source": f"balance sheet {ref:%d %b %Y}"},
        {"label": "Total liabilities", "amount_minor": bs["total_liabilities_minor"], "source": f"balance sheet {ref:%d %b %Y}"},
        {"label": "Total equity", "amount_minor": bs["total_equity_minor"], "source": f"balance sheet {ref:%d %b %Y}"},
    ]
    checklist = [
        "Review each red flag and the evidence lines listed in KoshAI before finalising the accounts.",
        "Confirm the statutory due dates and rates used (all are marked unverified).",
        "Reconcile GST input credit with GSTR-2B and TDS credit with Form 26AS / AIS.",
        "Confirm provisions (gratuity, bonus, expenses payable) and depreciation before closing the year.",
    ]
    summary = {
        "organization": org_name, "entity_id": str(scope) if scope else None, "entity_name": entity.get("name"),
        "entity_type": entity.get("entity_type"), "figures": figures,
        "trial_balance_balanced": bool(tb["checks"]["balanced"]),
        "red_flags": [{"severity": f["severity"], "code": f["code"], "title": f["title"], "detail": f["detail"]}
                      for f in flags["items"]],
        "upcoming": [{"key": i["key"], "title": i["title"], "period": i["period"], "due_date": i["due_date"],
                      "status": i["status"], "verification_status": i["verification_status"]} for i in cal["items"]],
        "calendar_days": CALENDAR_DAYS, "checklist": checklist, "open_findings_count": open_findings,
        "unverified_rules_count": flags["unverified_rules_count"], "disclaimer": f"{DISCLAIMER} {ADVISORY_NOTICE}",
        "advisory_notice": ADVISORY_NOTICE,
    }
    draft = {"as_of": ref, "fiscal_year_label": fy_label, "summary": summary}
    data = await asyncio.to_thread(pdf.brief_pdf, draft)
    obj = await storage.put(c, tx, data, filename=f"ca-review-brief-{ref.isoformat()}.pdf", purpose="ca_brief",
                            uploaded_by=p.user_id, allowed=PDF_ONLY)
    row = await tx.fetch_one(
        "INSERT INTO pre_audit_briefs (org_id, as_of, period_from, fiscal_year_label, entity_id, summary, "  # noqa: S608
        " open_findings_count, red_flags_count, unverified_rules_cnt, object_id, sha256, size_bytes, generated_by) "
        "VALUES (app.current_org(), %(ao)s, %(pf)s, %(fy)s, %(e)s, %(sum)s, %(of)s, %(rf)s, %(ur)s, %(o)s, %(h)s, %(sz)s, %(u)s) "
        f"RETURNING {_COLUMNS}",
        {"ao": ref, "pf": fy_start, "fy": fy_label, "e": scope, "sum": JS(summary), "of": open_findings,
         "rf": len(flags["items"]), "ur": flags["unverified_rules_count"], "o": obj["id"], "h": obj["sha256"],
         "sz": obj["size_bytes"], "u": p.user_id})
    assert row is not None
    await tx.audit("copilot.brief_generated", "pre_audit_brief", row["id"],
                   {"fy": fy_label, "sha256": obj["sha256"], "object_id": str(obj["id"])})
    return row


async def list_briefs(tx: Tx) -> dict[str, Any]:
    rows = await tx.fetch_all(
        f"SELECT {_COLUMNS} FROM pre_audit_briefs WHERE org_id = app.current_org() ORDER BY created_at DESC LIMIT 20")  # noqa: S608
    return {"items": rows, "total": len(rows)}


async def get_brief(tx: Tx, brief_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        f"SELECT {_COLUMNS} FROM pre_audit_briefs WHERE org_id = app.current_org() AND id = %(i)s",  # noqa: S608
        {"i": brief_id})
    if row is None:
        raise NotFound("Brief not found.")
    return row


async def brief_file(c: Container, tx: Tx, brief_id: uuid.UUID) -> tuple[bytes, str]:
    row = await get_brief(tx, brief_id)
    if row["object_id"] is None:
        raise NotFound("This brief has no PDF.")
    data, meta = await storage.get(c, tx, row["object_id"])
    if meta["sha256"] != row["sha256"]:
        raise AppError("The stored brief does not match the hash recorded when it was generated.",
                       code="integrity_error", status=500)
    return data, f"ca-review-brief-{row['as_of'].isoformat()}.pdf"
