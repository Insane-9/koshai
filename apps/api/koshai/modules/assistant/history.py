"""Past conversations: every line kept for the person who had them, and for nobody else.

Row security confines the rows to the workspace; every query here also filters by user, so an owner
cannot read a colleague's conversations. Nothing here is ever sent to a model.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi.encoders import jsonable_encoder

from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import NotFound

MAX_LINES = 400
PAGE = 30


def title(text: str) -> str | None:
    text = " ".join(text.split())
    if not any(ch.isalnum() for ch in text):
        return None  # "😀" names nothing: the next message gets to
    return (text if len(text) <= 80 else text[:80].rsplit(" ", 1)[0] + "…")[:120] or None


async def keep(tx: Tx, p: Principal, session_id: uuid.UUID, *, said: str, spoken: bool, reply: str, kind: str, answer: dict[str, Any] | None) -> None:
    sql = ("INSERT INTO assistant_messages (org_id, session_id, user_id, role, text, kind, spoken, answer) "
           "VALUES (app.current_org(), %(s)s, %(u)s, %(r)s, %(t)s, %(k)s, %(v)s, %(a)s)")
    base = {"s": session_id, "u": p.user_id}
    if said:
        await tx.execute(sql, {**base, "r": "user", "t": said[:12000], "k": None, "v": spoken, "a": None})
    if reply:
        await tx.execute(sql, {**base, "r": "kosh", "t": reply[:12000], "k": kind, "v": False, "a": J(jsonable_encoder(answer)) if answer else None})


async def lines(tx: Tx, p: Principal, session_id: uuid.UUID) -> tuple[list[dict[str, Any]], bool]:
    """The newest lines, oldest first, and whether there are more before them."""
    rows = await tx.fetch_all(
        "SELECT role, text, kind, spoken, answer, created_at FROM assistant_messages "
        "WHERE org_id = app.current_org() AND session_id = %(s)s AND user_id = %(u)s ORDER BY seq DESC LIMIT %(n)s",
        {"s": session_id, "u": p.user_id, "n": MAX_LINES + 1})
    return list(reversed(rows[:MAX_LINES])), len(rows) > MAX_LINES


async def listing(tx: Tx, p: Principal, *, q: str | None, before: datetime | None) -> dict[str, Any]:
    needle = None
    if q and q.strip():
        needle = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = await tx.fetch_all(
        "SELECT s.id, s.title, s.created_at, s.updated_at, d.status AS draft_status, "
        "       (SELECT count(*) FROM assistant_messages m WHERE m.org_id = s.org_id AND m.session_id = s.id) AS messages, "
        "       (SELECT left(m.text, 160) FROM assistant_messages m WHERE m.org_id = s.org_id AND m.session_id = s.id "
        "          AND (%(q)s::text IS NULL OR m.text ILIKE %(q)s) ORDER BY m.seq DESC LIMIT 1) AS preview "
        "FROM assistant_sessions s LEFT JOIN capture_drafts d ON d.org_id = s.org_id AND d.id = nullif(s.state->>'draft_id', '')::uuid "
        "WHERE s.org_id = app.current_org() AND s.user_id = %(u)s AND s.hidden_at IS NULL "
        "  AND (%(b)s::timestamptz IS NULL OR s.updated_at < %(b)s) "
        "  AND EXISTS (SELECT 1 FROM assistant_messages m WHERE m.org_id = s.org_id AND m.session_id = s.id "
        "              AND (%(q)s::text IS NULL OR m.text ILIKE %(q)s)) "
        "ORDER BY s.updated_at DESC LIMIT %(n)s", {"u": p.user_id, "q": needle, "b": before, "n": PAGE + 1})
    items = [{"id": r["id"], "title": r["title"] or "Conversation", "preview": r["preview"], "messages": r["messages"],
              "created_at": r["created_at"], "updated_at": r["updated_at"],
              "unfinished": r["draft_status"] in ("draft", "needs_clarification", "needs_attention")} for r in rows[:PAGE]]
    return {"items": items, "has_more": len(rows) > PAGE}


async def delete(tx: Tx, p: Principal, session_id: uuid.UUID) -> None:
    """The words go for good. Drafts, entries and reminders made in it stay where they are."""
    args = {"i": session_id, "u": p.user_id}
    hidden = await tx.execute(
        "UPDATE assistant_sessions SET hidden_at = now(), state = '{}', title = NULL, version = version + 1 "
        "WHERE org_id = app.current_org() AND id = %(i)s AND user_id = %(u)s AND hidden_at IS NULL", args)
    if not hidden:
        raise NotFound("Conversation not found.")
    await tx.execute("DELETE FROM assistant_messages WHERE org_id = app.current_org() AND session_id = %(i)s AND user_id = %(u)s", args)
