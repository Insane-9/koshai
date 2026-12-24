"""Small shared helpers: redaction, time in IST, JSON-safe values."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

_SECRET_KEY = re.compile(r"secret|token|password|passwd|authorization|signature|api[_-]?key|credential|cookie", re.I)
_SECRET_VALUE = re.compile(
    r"ksk_[0-9a-f]{12}_[A-Za-z0-9_-]{20,}"  # KoshAI API keys
    r"|whsec_[A-Za-z0-9_-]{16,}"  # webhook signing secrets
    r"|(?i:bearer)\s+[A-Za-z0-9._~+/=-]{16,}"
    r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"  # JWTs
)
REDACTED = "[redacted]"
_MAX_TEXT = 2000


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def redact_text(text: str, *, limit: int = _MAX_TEXT) -> str:
    cleaned = _SECRET_VALUE.sub(REDACTED, text)
    return cleaned if len(cleaned) <= limit else cleaned[: limit - 1] + "…"


def redact(value: Any, *, _depth: int = 0) -> Any:
    """A JSON-safe copy with anything secret-shaped removed. Used before step inputs, outputs
    and error messages are stored or shown."""
    if _depth > 6:
        return "[nested]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in list(value.items())[:100]:
            name = str(key)
            out[name] = REDACTED if _SECRET_KEY.search(name) and item not in (None, "", False) \
                else redact(item, _depth=_depth + 1)
        return out
    if isinstance(value, list | tuple | set | frozenset):
        return [redact(item, _depth=_depth + 1) for item in list(value)[:100]]
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, bool) or value is None or isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, uuid.UUID | date | datetime):
        return value.isoformat() if not isinstance(value, uuid.UUID) else str(value)
    if isinstance(value, float):
        return None  # floats never carry money here
    return redact_text(str(value))


def clean_line(text: str, limit: int) -> str:
    """One line of display text: control characters removed, length capped."""
    flat = re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip()
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def clean_block(text: str, limit: int) -> str:
    flat = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]+", " ", text).strip()
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"
