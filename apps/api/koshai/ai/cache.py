"""Small in-process caches that stop us paying twice for the same model work.

* Keys are SHA-256 digests of the inputs, always salted with the workspace id, so one tenant's
  cached answer, decision or audio can never be served to another.
* Bounded by entry count AND total bytes, with a time-to-live, least-recently-used eviction.
* Only deterministic requests are cached (temperature 0 decisions, template speech, answers keyed
  by the ledger's current head so new postings invalidate them).

Per process by design: a cache miss costs one model call, never a wrong answer. Use Redis only
if several replicas should share hits.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any


def key(*parts: Any) -> str:
    h = hashlib.sha256()
    for part in parts:
        h.update(str(part).encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


@dataclass(slots=True)
class _Entry:
    value: Any
    size: int
    expires: float


class TTLCache:
    def __init__(self, name: str, *, max_entries: int, max_bytes: int, ttl_seconds: float) -> None:
        self.name = name
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl = ttl_seconds
        self._data: OrderedDict[str, _Entry] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, k: str) -> Any | None:
        now = time.monotonic()
        with self._lock:
            entry = self._data.get(k)
            if entry is None or entry.expires < now:
                if entry is not None:
                    self._drop(k)
                self.misses += 1
                return None
            self._data.move_to_end(k)
            self.hits += 1
            return entry.value

    def put(self, k: str, value: Any, *, size: int = 1) -> None:
        if size > self.max_bytes:
            return
        with self._lock:
            if k in self._data:
                self._drop(k)
            self._data[k] = _Entry(value, size, time.monotonic() + self.ttl)
            self._bytes += size
            while len(self._data) > self.max_entries or self._bytes > self.max_bytes:
                oldest = next(iter(self._data))
                self._drop(oldest)

    def _drop(self, k: str) -> None:
        entry = self._data.pop(k)
        self._bytes -= entry.size

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
            self._bytes = 0

    def stats(self) -> dict[str, Any]:
        return {"name": self.name, "entries": len(self._data), "bytes": self._bytes, "hits": self.hits, "misses": self.misses}


# Spoken replies repeat constantly ("Which account was this paid from?"); audio is the costly part.
SPEECH = TTLCache("speech", max_entries=512, max_bytes=48 * 1024 * 1024, ttl_seconds=24 * 3600)
# Topic / answer-matching decisions over the same text and options.
DECISIONS = TTLCache("decisions", max_entries=4096, max_bytes=8 * 1024 * 1024, ttl_seconds=6 * 3600)
# The same few questions are translated again and again.
TRANSLATIONS = TTLCache("translations", max_entries=4096, max_bytes=8 * 1024 * 1024, ttl_seconds=24 * 3600)
# Copilot answers, keyed by the books' current state, so a new posting is a miss.
ANSWERS = TTLCache("answers", max_entries=1024, max_bytes=16 * 1024 * 1024, ttl_seconds=3600)
