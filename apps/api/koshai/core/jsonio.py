"""JSON as bytes: compact, UTF-8, with dates and ids written the way our stored hashes expect.

Python's own ``json`` behind the few options we use. It replaced orjson, whose releases up to 3.13.0 can write outside
their memory on crafted text (PYSEC-2026-4404, -4406). The bytes are the same as orjson's for everything we hash,
because approvals and payroll records are checked against hashes made before the change. (They would differ only for a
decimal below 0.0001 or from 10^16 up, and those records hold whole paise and whole basis points.)
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from datetime import date, datetime
from enum import Enum
from typing import Any


def dumps(value: Any, *, sort_keys: bool = False, indent: bool = False, default: Callable[[Any], Any] | None = None) -> bytes:
    def other(item: Any) -> Any:
        if isinstance(item, datetime | date):
            return item.isoformat()
        if isinstance(item, uuid.UUID):
            return str(item)
        if isinstance(item, Enum):
            return item.value
        if default is None:
            raise TypeError(f"{type(item).__name__} cannot be written as JSON")
        return default(item)

    return json.dumps(value, sort_keys=sort_keys, default=other, ensure_ascii=False, allow_nan=False,
                      indent=2 if indent else None, separators=(",", ": ") if indent else (",", ":")).encode()


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def loads(raw: bytes | str) -> Any:
    """Raises ValueError for anything that is not JSON, including nesting deeper than Python can follow."""
    try:
        return json.loads(raw, parse_constant=_no_constant)
    except RecursionError:
        raise ValueError("This JSON is nested too deeply.") from None
