"""Personal reminders and the details that arrive late.

A reminder never posts, pays or changes an entry. It can only ask its owner again: at ``due_at`` a job
marks it due and puts it in their notifications. If the missing thing has been supplied by then, it
closes itself without a word.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from koshai.core import storage
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import Conflict, Forbidden, Invalid, NotFound
from koshai.core.money import format_inr
from koshai.modules.capture import config
from koshai.modules.capture import service as capture
from koshai.modules.capture.nlu.dates import IST
from koshai.modules.org.common import notify
from koshai.modules.reminders.when import When, parse_when

MAX_OPEN = 100
OPEN = ("pending", "due")
FIELD_LABELS = {"brand": "Brand and model", "serial": "Serial number", "warranty": "Warranty", "invoice": "Invoice"}
PROBLEMS = {
    "none": "I couldn't read that time. Try “50 minutes”, “5.5 hours” or “tomorrow at 10 am”.",
    "unit": "Is that minutes, hours or days?",
    "past": "That time has already passed. Pick a later one.",
    "soon": "The soonest I can remind you is in one minute.",
    "far": "I can remind you up to one year ahead.",
    "repeat": "I can only do one-time reminders for now. Tell me one date and time.",
}
_SELECT = (
    "SELECT r.id, r.kind, r.draft_id, r.field, r.title, r.due_at, r.status, r.snoozes, r.fired_at, r.closed_at, r.created_at, "
    "       d.status AS draft_status FROM reminders r "
    "LEFT JOIN capture_drafts d ON d.org_id = r.org_id AND d.id = r.draft_id "
    "WHERE r.org_id = app.current_org() AND r.user_id = %(u)s ")


def when_or_error(text: str, now: datetime | None = None) -> datetime:
    got: When = parse_when(text, now)
    if got.at is None:
        raise Invalid(PROBLEMS[got.problem or "none"], code=f"when_{got.problem or 'none'}")
    return got.at


async def _schedule(tx: Tx, reminder_id: uuid.UUID, due_at: datetime) -> None:
    delay = max(0, int((due_at - datetime.now(IST)).total_seconds() + 0.999))
    await tx.enqueue("reminders.fire", {"reminder_id": str(reminder_id), "due_at": due_at.isoformat()}, delay_seconds=delay)


async def create(tx: Tx, p: Principal, *, title: str, due_at: datetime, kind: str = "general", draft_id: uuid.UUID | None = None,
                 field: str | None = None) -> dict[str, Any]:
    title = " ".join(title.split())[:200]
    title = title[:1].upper() + title[1:]
    if not title:
        raise Invalid("What should I remind you about?", code="empty_reminder")
    if draft_id is not None:
        await capture.get_draft(tx, p, draft_id)  # only about an entry this person can see
        same = await tx.fetch_one(
            _SELECT + "AND r.draft_id = %(d)s AND r.kind = %(k)s AND r.field IS NOT DISTINCT FROM %(f)s AND r.status = ANY (%(s)s)",
            {"u": p.user_id, "d": draft_id, "k": kind, "f": field, "s": list(OPEN)})
        if same is not None:
            return await snooze(tx, p, same["id"], due_at)
    count = await tx.fetch_val("SELECT count(*) FROM reminders WHERE org_id = app.current_org() AND user_id = %(u)s AND status = ANY (%(s)s)",
                               {"u": p.user_id, "s": list(OPEN)})
    if int(count or 0) >= MAX_OPEN:
        raise Conflict(f"You already have {MAX_OPEN} open reminders. Finish or remove some first.", code="too_many_reminders")
    row = await tx.fetch_one(
        "INSERT INTO reminders (org_id, user_id, kind, draft_id, field, title, due_at) "
        "VALUES (app.current_org(), %(u)s, %(k)s, %(d)s, %(f)s, %(t)s, %(at)s) RETURNING id",
        {"u": p.user_id, "k": kind, "d": draft_id, "f": field, "t": title, "at": due_at})
    assert row is not None
    await _schedule(tx, row["id"], due_at)
    await tx.audit("assistant.reminder_set", "reminder", row["id"], {"kind": kind, "field": field, "due_at": due_at.isoformat()})
    return await get(tx, p, row["id"])


async def get(tx: Tx, p: Principal, reminder_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(_SELECT + "AND r.id = %(i)s", {"u": p.user_id, "i": reminder_id})
    if row is None:
        raise NotFound("Reminder not found.")
    return row


async def list_mine(tx: Tx, p: Principal) -> dict[str, Any]:
    rows = await tx.fetch_all(_SELECT + "AND r.status = ANY (%(s)s) ORDER BY r.due_at LIMIT %(n)s", {"u": p.user_id, "s": list(OPEN), "n": MAX_OPEN})
    closed = await tx.fetch_all(_SELECT + "AND r.status IN ('done', 'cancelled') ORDER BY r.closed_at DESC LIMIT 20", {"u": p.user_id})
    return {"items": rows, "closed": closed, "due": sum(1 for r in rows if r["status"] == "due")}


async def snooze(tx: Tx, p: Principal, reminder_id: uuid.UUID, due_at: datetime) -> dict[str, Any]:
    changed = await tx.execute(
        "UPDATE reminders SET due_at = %(at)s, status = 'pending', fired_at = NULL, snoozes = snoozes + 1 "
        "WHERE org_id = app.current_org() AND id = %(i)s AND user_id = %(u)s AND status = ANY (%(s)s)",
        {"at": due_at, "i": reminder_id, "u": p.user_id, "s": list(OPEN)})
    if not changed:
        await get(tx, p, reminder_id)
        raise Conflict("That reminder is already closed.", code="reminder_closed")
    await _schedule(tx, reminder_id, due_at)
    return await get(tx, p, reminder_id)


async def close(tx: Tx, p: Principal, reminder_id: uuid.UUID, status: str = "done") -> dict[str, Any]:
    await tx.execute("UPDATE reminders SET status = %(st)s, closed_at = now() WHERE org_id = app.current_org() AND id = %(i)s "
                     "AND user_id = %(u)s AND status = ANY (%(s)s)", {"st": status, "i": reminder_id, "u": p.user_id, "s": list(OPEN)})
    return await get(tx, p, reminder_id)


async def _settle(tx: Tx, draft_id: uuid.UUID, *, field: str | None = None, status: str = "done") -> None:
    """Close open reminders about this entry: one missing detail, or (field None) all of them."""
    await tx.execute(
        "UPDATE reminders SET status = %(st)s, closed_at = now() WHERE org_id = app.current_org() AND draft_id = %(d)s "
        "AND status = ANY (%(s)s) AND (%(f)s::text IS NULL OR field = %(f)s)", {"st": status, "d": draft_id, "f": field, "s": list(OPEN)})


async def cancel_for_entry(tx: Tx, draft_id: uuid.UUID) -> None:
    await _settle(tx, draft_id, status="cancelled")


async def fire(tx: Tx, reminder_id: uuid.UUID, due_at: datetime) -> None:
    """Runs at ``due_at``. Does nothing when the reminder was moved, finished or is no longer needed."""
    row = await tx.fetch_one("SELECT * FROM reminders WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE", {"i": reminder_id})
    if row is None or row["status"] != "pending" or row["due_at"] != due_at:
        return
    member = await tx.fetch_val("SELECT 1 FROM memberships WHERE org_id = app.current_org() AND user_id = %(u)s AND status = 'active'", {"u": row["user_id"]})
    outcome = "due" if member else "cancelled"
    if member and row["draft_id"] is not None:
        draft = await capture.fetch(tx, row["draft_id"])
        if draft["effective_status"] in ("discarded", "rejected"):
            outcome = "cancelled"
        elif (row["kind"] == "entry" and draft["effective_status"] not in capture.OPEN_STATUSES) or (row["field"] and any(d["field"] == row["field"] for d in draft["details"] or [])):
            outcome = "done"
    await tx.execute("UPDATE reminders SET status = %(s)s, fired_at = CASE WHEN %(s)s = 'due' THEN now() END, "
                     "closed_at = CASE WHEN %(s)s <> 'due' THEN now() END WHERE org_id = app.current_org() AND id = %(i)s",
                     {"s": outcome, "i": reminder_id})
    if outcome == "due":
        await notify(tx, kind="reminder.due", title=f"Reminder: {row['title']}", link="/reminders", user_id=row["user_id"])


# --- details that arrive late --------------------------------------------------------------------


def entry_label(draft: dict[str, Any], item: str | None = None) -> str:
    """A short name for an entry: "laptop, ₹1,00,000"."""
    f = draft["fields"]
    name = item or f["counterparty"] or (f["category_account"] or {}).get("name") or draft["kind"]
    amount = f["amount_minor"]
    return f"{name}, {format_inr(amount, paise=amount % 100 != 0)}"[:120] if amount else str(name)[:120]


async def _put_detail(tx: Tx, p: Principal, draft_id: uuid.UUID, field: str, value: str, object_id: uuid.UUID | None) -> None:
    row = await capture.get_draft(tx, p, draft_id)
    if not capture.can_edit(p, row):
        raise Forbidden("Only a reviewer or the person who captured this can add to it.")
    if row["effective_status"] == "discarded":
        raise Conflict("That entry was discarded.", code="draft_closed")
    await tx.execute(
        "INSERT INTO entry_details (org_id, draft_id, field, value, object_id, updated_by) "
        "VALUES (app.current_org(), %(d)s, %(f)s, %(v)s, %(o)s, %(u)s) "
        "ON CONFLICT (org_id, draft_id, field) DO UPDATE SET value = excluded.value, object_id = excluded.object_id, updated_by = excluded.updated_by",
        {"d": draft_id, "f": field, "v": value[:200], "o": object_id, "u": p.user_id})
    await tx.audit("capture.detail_added", "capture_draft", draft_id, {"field": field, "status": row["effective_status"]})
    await _settle(tx, draft_id, field=field)


async def save_detail(tx: Tx, p: Principal, draft_id: uuid.UUID, field: str, value: str) -> None:
    value = " ".join(value.split())
    if field not in FIELD_LABELS or field == "invoice" or not value:
        raise Invalid("That detail can't be saved.", code="invalid_detail")
    await _put_detail(tx, p, draft_id, field, value, None)


async def attach_invoice(c: Container, p: Principal, draft_id: uuid.UUID, data: bytes, filename: str | None) -> str:
    """Store a bill beside an entry that was already logged. It is not read by a model, so it costs nothing."""
    if not data:
        raise Invalid("The uploaded file is empty.", code="empty_file")
    rejected: storage.UnsafeUpload | None = None
    name = ""
    async with capture.scope(c, p) as tx:
        if not capture.can_edit(p, await capture.get_draft(tx, p, draft_id)):
            raise Forbidden("Only a reviewer or the person who captured this can add to it.")
        try:
            obj = await storage.put(c, tx, data, filename=filename, purpose="capture_document", uploaded_by=p.user_id, allowed=config.DOCUMENT_TYPES)
        except storage.UnsafeUpload as exc:
            rejected = exc  # leave the block normally so the quarantine event is committed
        else:
            name = str(obj["filename"])
            await _put_detail(tx, p, draft_id, "invoice", name, obj["id"])
    if rejected is not None:
        raise rejected
    return name


