"""Rephrase a dashboard request the browser's own rules did not understand.

The answer is a few plain layout commands ("hide Net burn"). It is only a suggestion: the browser runs
them through the same rules and guardrails as typed text. Nothing here reads or writes workspace data;
the model sees the request and the widget names, no figures.
"""

from __future__ import annotations

import asyncio
from typing import Any

import structlog

from koshai.ai import cache, models
from koshai.ai.gateway import AIError, ChatMessage, wrap_untrusted
from koshai.ai.usage import collect_usage
from koshai.core.container import Container
from koshai.core.deps import Principal
from koshai.core.errors import AppError
from koshai.modules.assistant.service import _instruction
from koshai.modules.capture import service as capture

log = structlog.get_logger("assistant.layout")
MAX_COMMANDS = 5
TIMEOUT_SECONDS = 12.0
_SCHEMA = {"title": "layout_commands", "type": "object", "additionalProperties": False, "required": ["commands"],
           "properties": {"commands": {"type": "array", "maxItems": MAX_COMMANDS, "items": {"type": "string", "maxLength": 240}}}}
# Fixed text first, so repeat calls hit the provider's prompt cache.
_SYSTEM = """You turn a request about a dashboard's look into commands. Use only these forms. NAME stands for a widget name copied exactly from the list; never write the word NAME itself:
move NAME to the top | move NAME to the bottom | move NAME up | move NAME down | put NAME before NAME | put NAME after NAME | swap NAME and NAME
hide NAME | show NAME | show only NAME, NAME and NAME | make NAME bigger | make NAME smaller
make NAME full | make NAME half | make NAME third | make NAME quarter
highlight NAME | highlight NAME in green | highlight NAME in blue | highlight NAME in amber | make NAME plain
rename NAME to "New title" | make it compact | make it comfortable | reset
The request may be in English, Hindi or Hinglish. Each widget is listed with what it shows in brackets; write only its name.
Choose the fewest commands: usually one to three, never more than five. Do only what they asked and leave every other widget alone.
If they want only one thing, keep every widget that shows it: "show only NAME and NAME" hides the rest.
A vague wish still deserves a sensible arrangement. Too crowded or busy: only hide two or three of the least important widgets, never the cash balance or the chart.
Prefers pictures to numbers: move the widget that draws a chart to the top and make it full; hide nothing.
Wants to show or watch a topic (growth, sales, spending): move the one or two closest widgets to the top, most important first, and highlight the first.
Never hide a widget that shows what they asked about. Highlight only with the forms above; there is no red.
If it is not about arranging this dashboard, or needs new data, numbers, code or settings, return an empty list.
Reply as JSON: {"commands": ["..."]}"""


async def suggest(c: Container, p: Principal, request: str, widgets: list[str]) -> dict[str, Any]:
    empty: dict[str, Any] = {"commands": []}
    if not c.ai.available or _instruction(request) is not None:
        return empty
    allowed, retry = await c.limiter.hit(f"layout:{p.user_id}", 10, 60)
    if not allowed:
        raise AppError("You're going a little fast. Try again in a moment.", code="rate_limited", status=429, details={"retry_after": retry})
    k = cache.key("layout", p.org_id, models.chosen(), " ".join(request.lower().split()), *widgets)
    hit = cache.DECISIONS.get(k)
    if hit is not None:
        return {"commands": list(hit)}
    commands: list[str] = []
    with collect_usage() as used:
        try:
            result = await asyncio.wait_for(c.ai.chat(
                [ChatMessage("system", _SYSTEM),
                 ChatMessage("user", "Widgets: " + "; ".join(widgets) + "\n" + wrap_untrusted("request", request, limit=500))],
                json_schema=_SCHEMA, max_tokens=250), TIMEOUT_SECONDS)
            commands = [" ".join(x.split()) for x in result.parsed["commands"] if x.strip()][:MAX_COMMANDS]
            cache.DECISIONS.put(k, commands, size=1000)
        except (AIError, TimeoutError) as exc:
            log.info("assistant.layout_skipped", reason=getattr(exc, "code", None) or type(exc).__name__)
    if used:
        async with capture.scope(c, p) as tx:
            await capture.record_usage(tx, p, used, module="dashboard")
    return {"commands": commands}
