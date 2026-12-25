"""Tell Mira your whole day: one longer recording becomes a list of separate entries.

Sarvam Dictate writes each payment or receipt as its own short sentence. Nothing is saved here. The person sees what was
heard, fixes or drops any line, and each kept line then goes through the ordinary text capture and its own confirmation.
An amount that was not really heard is marked, because a model wrote these sentences.
"""

from __future__ import annotations

import json
import re
from typing import Any

from koshai.ai import audio as audio_util
from koshai.ai.gateway import AIError
from koshai.ai.usage import collect_usage
from koshai.core import filesafety, storage
from koshai.core.container import Container
from koshai.core.deps import Principal
from koshai.core.errors import Invalid, RateLimited, Unavailable
from koshai.modules.capture import config, ingest, service
from koshai.modules.capture.nlu import dates, numbers

MAX_SECONDS = 300
MAX_ENTRIES = 30
RECORDINGS_PER_HOUR = 12
RULES = """Write every value in English, in Latin letters. Return only one JSON object with exactly this key, and no other text:
{"entries": [string]}
Each string is one short sentence about one money event that was said: a payment, a purchase, money received, a transfer,
or a bill or invoice. Keep the order they were said in. Every sentence must stand alone: repeat the person or business,
what it was for, how it was paid and the day (such as "yesterday" or "on 5 December") if they were said, even if they
were said only once for several events. Write money as the ₹ sign and digits with Indian grouping, for example ₹1,25,000.
Never add an amount, a name or a day that was not said. Leave out everything that is not about money.
If no money event was said, return {"entries": []}."""


def read_entries(output: str | None, text: str) -> list[str]:
    """The sentences Dictate wrote; without a usable answer, the finished text cut at sentence ends."""
    raw: Any = None
    if output:
        try:
            raw = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", output.strip()))
        except ValueError:
            raw = None
    lines = raw.get("entries") if isinstance(raw, dict) else None
    if not isinstance(lines, list):
        lines = [s for s in re.split(r"(?<=[.!?।])\s+|\n+", text) if numbers.find_amounts(s)]
    clean = [" ".join(x.split())[:config.MAX_TEXT_CHARS] for x in lines if isinstance(x, str) and x.strip()]
    return clean[:MAX_ENTRIES]


def check_amounts(entries: list[str], heard: str) -> list[dict[str, Any]]:
    """``sure`` is false when a sentence has no amount, or one that is nowhere in what was heard."""
    known: set[int] = set()
    for match in numbers.find_amounts(heard):
        known.update((match.minor, *match.alternatives))
    out = []
    for entry in entries:
        amounts = [m.minor for m in numbers.find_amounts(entry)]
        out.append({"text": entry, "sure": bool(amounts) and all(a in known for a in amounts)})
    return out


async def listen(c: Container, p: Principal, data: bytes) -> dict[str, Any]:
    verdict = await filesafety.inspect(data, max_bytes=config.MAX_AUDIO_BYTES, allowed=filesafety.AUDIO_TYPES,
                                       clamd_socket=c.settings.clamd_socket)
    if not verdict.ok:
        raise storage.UnsafeUpload("That recording was not accepted: " + "; ".join(verdict.reasons) + ".",
                                   details={"reasons": verdict.reasons})
    seconds = audio_util.probe_duration(data, verdict.mime)
    if seconds is None:  # its cost cannot be known, so it is not sent
        raise Invalid("The length of this recording could not be read. Please record it again.", code="audio_unreadable")
    if seconds > MAX_SECONDS + 5:
        raise Invalid(f"Recordings are limited to {MAX_SECONDS // 60} minutes.", code="audio_too_long")
    if not c.ai.available:
        raise Unavailable("Listening is not configured. Type the entries instead.", code="ai_unavailable")
    allowed, retry = await c.limiter.hit(f"capture:day:{p.org_id}", RECORDINGS_PER_HOUR, 3600)
    if not allowed:
        raise RateLimited("That is a lot of long recordings. Please try again later.", details={"retry_after": retry})
    async with service.scope(c, p) as tx:
        ctx = await service.load_context(tx, today=dates.today_ist())
    with collect_usage() as used:
        try:
            said = await c.ai.dictate(data, mime=verdict.mime, seconds=seconds, output_rules=RULES, vocabulary=ctx.keyterms)
        except AIError as exc:
            async with service.scope(c, p) as tx:
                await service.record_usage(tx, p, used)
            raise ingest._ai_error(exc, "Listening") from exc
    async with service.scope(c, p) as tx:
        await service.record_usage(tx, p, used)
    if not said.transcript:
        raise Invalid("No speech was heard. Try again closer to the microphone.", code="empty_transcript")
    return {"transcript": said.transcript, "entries": check_amounts(read_entries(said.output, said.text), f"{said.transcript}\n{said.text}")}
