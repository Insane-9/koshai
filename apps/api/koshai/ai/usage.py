"""Usage accounting for model calls.

Every gateway call produces one ``Usage`` record with the raw billable units the provider
reported (tokens, audio milliseconds, characters, pages) plus latency and the number of HTTP
attempts. Prices are deliberately NOT here: tariffs change and differ per plan, so cost is
computed wherever the price list lives, from these raw units.

Callers that want the records (capture persists them to ``ai_usage``) wrap their calls:

    with collect_usage() as used:
        transcript = await c.ai.transcribe(...)
    for record in used: ...

Collection is task-local (a ``ContextVar``), so concurrent requests never see each other's
records. Outside a collector the record is still kept in the gateway's bounded
``recent_usage`` ring for diagnostics.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any

Capability = str  # transcribe | transcribe_stream | speak | decide | embed | chat | parse_document | extract_document


@dataclass(frozen=True, slots=True)
class Usage:
    capability: Capability
    model: str
    provider: str = "sarvam"
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    audio_ms: int | None = None  # audio duration when it can be known (billing unit for speech)
    characters: int = 0  # text-to-speech input characters
    pages: int = 0  # Document AI pages processed
    images: int = 0
    latency_ms: int = 0
    attempts: int = 1
    ok: bool = True
    error_code: str | None = None
    request_id: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


_collector: ContextVar[list[Usage] | None] = ContextVar("koshai_ai_usage", default=None)


@contextmanager
def collect_usage() -> Iterator[list[Usage]]:
    """Collect the ``Usage`` of every gateway call made inside the block (this task only)."""
    records: list[Usage] = []
    token = _collector.set(records)
    try:
        yield records
    finally:
        _collector.reset(token)


def record_usage(usage: Usage) -> None:
    """Called by gateways. A no-op outside ``collect_usage()``."""
    records = _collector.get()
    if records is not None:
        records.append(usage)
