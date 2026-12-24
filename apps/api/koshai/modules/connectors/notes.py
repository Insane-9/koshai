"""Notes import: action items from Obsidian markdown uploads and from Notion.

Only the action items are kept (text, optional due date and amount) — never the note itself.
Items wait for a person to accept (→ capture draft) or dismiss them. Parsing is forgiving: any
markdown, however broken, yields zero or more items and never an exception.
"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, NotFound

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES = 20
MAX_LINES = 20_000
MAX_ITEMS_PER_FILE = 500
NOTION_API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
NOTION_MAX_PAGES = 25

_TASK = re.compile(r"^\s{0,12}(?:[-*+]|\d{1,3}[.)])\s+\[( |x|X|/|-)\]\s+(.+)$")
_PREFIXED = re.compile(r"^\s{0,12}(?:[-*+]\s+)?(?:\*\*)?(?:TODO|Action(?:\s+item)?|AI|Follow[- ]up)(?:\*\*)?\s*[:\-]\s*(.+)$",
                       re.IGNORECASE)
_WIKI = re.compile(r"\[\[([^\]|]{0,200})(?:\|([^\]]{0,200}))?\]\]")
_LINK = re.compile(r"\[([^\]]{0,300})\]\([^)]{0,500}\)")
_EMPH = re.compile(r"(\*\*|__|~~|`)")
_DUE = re.compile(r"(?:[📅⏳]\s*|\bdue[:\s]+|\bby\s+)(\d{4}-\d{2}-\d{2})", re.IGNORECASE)
_AMOUNT = re.compile(r"(?:₹|\brs\.?|\binr)\s?(\d[\d,]{0,15}(?:\.\d{1,2})?)", re.IGNORECASE)


class NotionAuthError(AppError):
    status, code = 409, "connector_needs_reauth"


class NotionUnavailable(AppError):
    status, code = 502, "connector_unavailable"


# Tests point this at an httpx.MockTransport; production uses the network.
notion_transport: httpx.AsyncBaseTransport | None = None


@dataclass(slots=True)
class Item:
    source_ref: str
    line_no: int | None
    text: str
    due_on: date | None
    amount_minor: int | None


def _clean(text: str) -> str:
    text = _WIKI.sub(lambda m: m.group(2) or m.group(1), text)
    text = _LINK.sub(lambda m: m.group(1), text)
    text = _EMPH.sub("", text)
    return re.sub(r"\s+", " ", text).strip()


def _due(text: str) -> date | None:
    match = _DUE.search(text)
    if not match:
        return None
    try:
        return date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _amount(text: str) -> int | None:
    match = _AMOUNT.search(text)
    if not match:
        return None
    try:
        value = Decimal(match.group(1).replace(",", ""))
    except InvalidOperation:
        return None
    minor = int(value * 100)
    return minor if 0 < minor < 10**15 else None


def _item(ref: str, line_no: int | None, raw: str) -> Item | None:
    text = _clean(raw)[:500]
    if len(text) < 2:
        return None
    return Item(ref[:200], line_no, text, _due(raw), _amount(raw))


def extract_markdown(data: bytes | str, *, source_ref: str) -> list[Item]:
    """Open action items in an Obsidian note. Checked tasks and fenced code are ignored."""
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    text = text.replace("\x00", "")
    lines = text.splitlines()[:MAX_LINES]
    items: list[Item] = []
    in_fence = False
    in_front = bool(lines) and lines[0].strip() == "---"
    for number, line in enumerate(lines, 1):
        stripped = line.strip()
        if in_front:
            if number > 1 and stripped in ("---", "..."):
                in_front = False
            continue
        if stripped.startswith(("```", "~~~")):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        task = _TASK.match(line)
        found: Item | None = None
        if task:
            if task.group(1) == " ":
                found = _item(source_ref, number, task.group(2))
        else:
            prefixed = _PREFIXED.match(line)
            if prefixed:
                found = _item(source_ref, number, prefixed.group(1))
        if found:
            items.append(found)
            if len(items) >= MAX_ITEMS_PER_FILE:
                break
    return items


def fingerprint(source: str, item: Item) -> bytes:
    key = f"{source}|{item.source_ref.lower()}|{re.sub(r'[^a-z0-9]+', ' ', item.text.lower()).strip()}"
    return hashlib.sha256(key.encode("utf-8")).digest()


async def store_items(tx: Tx, p: Principal | None, items: list[Item], *, source: str,
                      connector_id: uuid.UUID | None = None) -> int:
    created = 0
    for item in items:
        row = await tx.fetch_one(
            "INSERT INTO note_action_items (org_id, source, connector_id, source_ref, line_no, fingerprint, text, due_on, "
            " amount_minor, created_by) VALUES (app.current_org(), %(s)s, %(c)s, %(r)s, %(l)s, %(f)s, %(t)s, %(d)s, %(a)s, "
            " %(u)s) ON CONFLICT (org_id, fingerprint) DO NOTHING RETURNING id",
            {"s": source, "c": connector_id, "r": item.source_ref, "l": item.line_no, "f": fingerprint(source, item),
             "t": item.text, "d": item.due_on, "a": item.amount_minor, "u": p.user_id if p else None})
        created += row is not None
    await tx.audit("connectors.notes_imported", "note_import", source,
                   {"source": source, "found": len(items), "created": created,
                    "connector_id": str(connector_id) if connector_id else None})
    return created


async def import_obsidian(tx: Tx, p: Principal, files: list[tuple[str, bytes]]) -> dict[str, Any]:
    from koshai.core import filesafety

    results: list[dict[str, Any]] = []
    everything: list[Item] = []
    for name, data in files:
        ref = re.sub(r"[^\w .()-]+", "_", (name or "note.md").replace("\\", "/").split("/")[-1])[:160] or "note.md"
        verdict = await filesafety.inspect(data, max_bytes=MAX_FILE_BYTES, allowed=filesafety.TEXT_TYPES)
        if not verdict.ok:
            results.append({"file": ref, "items": 0, "rejected": verdict.reasons})
            continue
        found = extract_markdown(data, source_ref=ref)
        everything.extend(found)
        results.append({"file": ref, "items": len(found), "rejected": []})
    created = await store_items(tx, p, everything, source="obsidian")
    return {"files": results, "found": len(everything), "created": created}


async def list_items(tx: Tx, *, status: str | None, limit: int, offset: int) -> dict[str, Any]:
    rows = await tx.fetch_all(
        "SELECT id, source, connector_id, source_ref, line_no, text, due_on, amount_minor, status, capture_draft_id, "
        " created_at, reviewed_at, count(*) OVER () AS total FROM note_action_items WHERE org_id = app.current_org() "
        "AND (%(s)s::text IS NULL OR status = %(s)s) ORDER BY created_at DESC, line_no LIMIT %(l)s OFFSET %(o)s",
        {"s": status, "l": max(1, min(limit, 200)), "o": max(0, offset)})
    total = int(rows[0]["total"]) if rows else 0
    for row in rows:
        row.pop("total", None)
    return {"items": rows, "total": total}


async def _pending(tx: Tx, item_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one("SELECT * FROM note_action_items WHERE org_id = app.current_org() AND id = %(i)s FOR UPDATE",
                             {"i": item_id})
    if row is None:
        raise NotFound("Action item not found.")
    if row["status"] != "pending_review":
        raise Conflict("This action item was already reviewed.", code="already_reviewed")
    return row


async def dismiss(tx: Tx, p: Principal, item_id: uuid.UUID) -> dict[str, Any]:
    await _pending(tx, item_id)
    row = await tx.fetch_one(
        "UPDATE note_action_items SET status = 'dismissed', reviewed_by = %(u)s, reviewed_at = now() "
        "WHERE org_id = app.current_org() AND id = %(i)s RETURNING id, status", {"u": p.user_id, "i": item_id})
    await tx.audit("connectors.action_item_dismissed", "note_action_item", item_id, {})
    assert row is not None
    return row


async def accept(c: Container, p: Principal, item_id: uuid.UUID) -> dict[str, Any]:
    """Accept an item: it becomes a capture draft (reviewed there like any other capture)."""
    assert p.org_id is not None
    async with c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind) as tx:
        row = await _pending(tx, item_id)
    draft_id = None
    try:
        from koshai.modules.capture import ingest
    except ImportError:
        ingest = None  # type: ignore[assignment]
    if ingest is not None:
        draft, _ = await ingest.ingest_text(c, p, row["text"][:2000], client_id=f"note-{bytes(row['fingerprint']).hex()[:24]}")
        draft_id = draft["id"]
    async with c.db.tenant(p.org_id, p.user_id, actor_kind=p.actor_kind) as tx:
        await _pending(tx, item_id)
        out = await tx.fetch_one(
            "UPDATE note_action_items SET status = 'accepted', capture_draft_id = %(d)s, reviewed_by = %(u)s, "
            "reviewed_at = now() WHERE org_id = app.current_org() AND id = %(i)s RETURNING id, status, capture_draft_id",
            {"d": draft_id, "u": p.user_id, "i": item_id})
        await tx.audit("connectors.action_item_accepted", "note_action_item", item_id,
                       {"capture_draft_id": str(draft_id) if draft_id else None})
    assert out is not None
    return out


# ---------------------------------------------------------------------------------------
# Notion (token-based)
# ---------------------------------------------------------------------------------------
def _plain(rich: Any) -> str:
    if not isinstance(rich, list):
        return ""
    return "".join(str(part.get("plain_text") or "") for part in rich if isinstance(part, dict))


def _title(page: dict[str, Any]) -> str:
    props = page.get("properties") if isinstance(page.get("properties"), dict) else {}
    for prop in props.values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            return _plain(prop.get("title"))[:160] or "Untitled"
    return "Untitled"


async def notion_items(token: str) -> list[Item]:
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION, "Content-Type": "application/json"}
    items: list[Item] = []
    try:
        async with httpx.AsyncClient(base_url=NOTION_API, headers=headers, timeout=10.0, transport=notion_transport,
                                     follow_redirects=False) as client:
            search = await client.post("/search", json={"filter": {"property": "object", "value": "page"},
                                                        "page_size": NOTION_MAX_PAGES})
            if search.status_code in (401, 403):
                raise NotionAuthError("Notion refused the token.")
            if search.status_code >= 400:
                raise NotionUnavailable(f"Notion search failed ({search.status_code}).")
            pages = [r for r in (search.json().get("results") or []) if isinstance(r, dict)][:NOTION_MAX_PAGES]
            for page in pages:
                page_id = str(page.get("id") or "")
                if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", page_id):
                    continue
                ref = f"notion:{_title(page)}"[:200]
                blocks = await client.get(f"/blocks/{page_id}/children", params={"page_size": 100})
                if blocks.status_code in (401, 403):
                    raise NotionAuthError("Notion refused the token.")
                if blocks.status_code >= 400:
                    continue
                for block in blocks.json().get("results") or []:
                    if not isinstance(block, dict) or block.get("type") != "to_do":
                        continue
                    todo = block.get("to_do") if isinstance(block.get("to_do"), dict) else {}
                    if todo.get("checked"):
                        continue
                    found = _item(ref, None, _plain(todo.get("rich_text")))
                    if found:
                        items.append(found)
    except httpx.HTTPError as exc:
        raise NotionUnavailable(f"Notion could not be reached ({type(exc).__name__}).") from exc
    except ValueError as exc:
        raise NotionUnavailable("Notion returned an unreadable response.") from exc
    return items
