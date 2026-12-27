"""Sarvam Managed Agents: an agent that Sarvam runs and that asks this server for facts.

The agent is code: its instructions and functions live in this repository. It is made and deployed on first
use, under a name that carries a fingerprint of both, so a changed agent is a new agent and every server finds its own.
The agent gets no key to KoshAI and no built-in tools. When it needs a fact it names a function, the turn stops, our code
decides whether to answer, and the turn goes on. It hands in its answer the same way, as the arguments of one last function.
(The service's own ``output_schema`` writes the answer a second time: twice the time and cost, and Hindi came back as English.)
The session is deleted at the end of every run.
https://docs.sarvam.ai/managed-agents/overview.md and features/function-tools.md, read 27 Dec 2026.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

from koshai.ai.gateway import AIError
from koshai.ai.usage import Usage
from koshai.config import Settings

log = structlog.get_logger("ai.managed_agent")
MODEL = "sarvam-105b"  # the service's own default is another company's model
BUILT_IN = ("web_search", "sandbox", "code_mode", "todo", "schedules", "clarify", "subagents")  # all on unless switched off
MAX_ROUNDS = 6
MAX_CALLS = 16
MAX_RESULT_CHARS = 24_000
MAX_STREAM_BYTES = 2_000_000
_TYPICAL = Usage("look", MODEL, input_tokens=20_000, output_tokens=2_000)  # no usage is given for a turn that ends on a function call; this leans high


@dataclass(frozen=True, slots=True)
class Agent:
    name: str
    instructions: str
    functions: list[dict[str, Any]]
    hand_in: str  # the function whose arguments are the answer

    def settings(self) -> dict[str, Any]:
        return {"version": 1, "model": MODEL, "reasoning": "low", "temperature": 0.1, "max_output_tokens": 3000,
                "limits": {"max_turns": MAX_ROUNDS + 2, "max_tool_calls_per_turn": MAX_CALLS, "max_tokens_per_turn": 120_000},
                "builtin_tools": dict.fromkeys(BUILT_IN, False), "functions": self.functions, "function_timeout_seconds": 60}

    def full_name(self) -> str:
        mark = hashlib.sha256(json.dumps([self.instructions, self.settings()], sort_keys=True).encode()).hexdigest()[:10]
        return f"{self.name}-{mark}"


@dataclass(frozen=True, slots=True)
class Call:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class Run:
    output: dict[str, Any] | None = None
    problem: str | None = None
    used: list[Usage] = field(default_factory=list)


Answer = Callable[[list[Call]], Awaitable[list[tuple[str, bool]]]]  # one (text, is_error) for each call, in order
_ids: dict[tuple[str, str], str] = {}
_making = asyncio.Lock()


def _client(settings: Settings) -> httpx.AsyncClient:
    assert settings.sarvam_api_key is not None
    return httpx.AsyncClient(base_url=settings.sarvam_managed_agents_url.rstrip("/"), timeout=httpx.Timeout(45, connect=10), headers={
        "Authorization": f"Bearer {settings.sarvam_api_key.get_secret_value()}", "X-Panja-Origin": "managed_agents"})


def _refused(status: int, body: bytes) -> AIError:
    code = "agent_refused"
    try:
        error = json.loads(body).get("error") or {}
        code = str((error.get("details") or [{}])[0].get("reason") or error.get("code") or code)[:60]
    except (ValueError, AttributeError, TypeError, IndexError, KeyError):
        pass
    return AIError("The agent service refused the request.", retryable=status >= 500 or status == 429, status=status, code=code)


async def _call(http: httpx.AsyncClient, method: str, path: str, **kw: Any) -> dict[str, Any]:
    try:
        r = await http.request(method, path, **kw)
    except httpx.HTTPError as exc:
        raise AIError("The agent service did not answer.", retryable=True, code="network_error") from exc
    if not r.is_success:
        raise _refused(r.status_code, r.content)
    try:
        body = r.json() if r.content else {}
    except ValueError as exc:
        raise AIError("The agent service gave an answer we could not read.", code="bad_response") from exc
    return body if isinstance(body, dict) else {"items": body}


async def ensure(http: httpx.AsyncClient, agent: Agent) -> str:
    """The deployed agent's id. Looked up once for each server process, and made only if nobody has made it."""
    name = agent.full_name()
    where = (str(http.base_url), name)
    async with _making:
        if where in _ids:
            return _ids[where]
        found: str | None = None
        for page_number in range(10):
            page = await _call(http, "GET", "/v2/agents", params={"limit": 50, "offset": 50 * page_number})
            found = next((str(a["id"]) for a in page.get("data") or [] if a.get("name") == name), None)
            if found or not page.get("hasMore"):
                break
        if found is None:
            made = await _call(http, "POST", "/v2/agents", json={"name": name, "instructions": agent.instructions, "settings": agent.settings()})
            found = str(made["id"])
            await _call(http, "POST", f"/v2/agents/{found}/versions", json={"note": "Made by KoshAI"})
            log.info("managed_agent.made", name=name)
        await _call(http, "POST", f"/v2/agents/{found}/deploy", json={})
        _ids[where] = found
        return found


async def _events(http: httpx.AsyncClient, path: str, body: dict[str, Any], headers: dict[str, str]) -> AsyncIterator[dict[str, Any]]:
    size = 0
    try:
        async with http.stream("POST", path, json=body, headers=headers) as r:
            if not r.is_success:
                raise _refused(r.status_code, await r.aread())
            async for line in r.aiter_lines():
                size += len(line)
                if size > MAX_STREAM_BYTES:
                    raise AIError("The agent said far too much.", code="too_large")
                if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                    continue
                try:
                    event = json.loads(line[5:])
                except ValueError:
                    continue
                if isinstance(event, dict):
                    yield event
    except httpx.HTTPError as exc:
        raise AIError("The agent service did not answer.", retryable=True, code="network_error") from exc


def _tokens(meta: Any) -> Usage | None:
    u = meta.get("usage") if isinstance(meta, dict) else None
    if not isinstance(u, dict):
        return None
    return Usage("look", MODEL, input_tokens=int(u.get("inputTokens") or 0), output_tokens=int(u.get("outputTokens") or 0),
                 cached_tokens=int(u.get("cachedInputTokens") or 0))


async def run(settings: Settings, agent: Agent, message: str, answer: Answer) -> Run:
    """One question, from start to end. Raises ``AIError`` only when nothing was started; after that the outcome is in ``Run``."""
    async with _client(settings) as http:
        agent_id = await ensure(http, agent)
        try:
            session = str((await _call(http, "POST", "/v1/conversations", json={"agentId": agent_id}))["id"])
        except AIError as exc:
            if exc.status not in (404, 409):
                raise
            _ids.pop((str(http.base_url), agent.full_name()), None)  # deleted or paused by someone in Sarvam's dashboard
            agent_id = await ensure(http, agent)
            session = str((await _call(http, "POST", "/v1/conversations", json={"agentId": agent_id}))["id"])
        out = Run()
        try:
            await _converse(http, agent, agent_id, session, message, answer, out)
        except AIError as exc:
            out.problem = exc.code or "agent_failed"
        finally:
            if not out.used:
                out.used.append(_TYPICAL)
            await asyncio.shield(_forget(http, session))
        return out


def _turn(session: str, agent_id: str, text: str) -> dict[str, Any]:
    return {"id": session, "agentId": agent_id, "message": {"id": str(uuid.uuid4()), "role": "user", "parts": [{"type": "text", "text": text}]}}


async def _converse(http: httpx.AsyncClient, agent: Agent, agent_id: str, session: str, message: str, answer: Answer, out: Run) -> None:
    path = "/v1/responses"
    headers: dict[str, str] = {}
    body = _turn(session, agent_id, message)
    reminded = False
    calls_so_far = 0
    for _ in range(MAX_ROUNDS):
        asked: dict[str, Any] | None = None
        text = ""
        async for event in _events(http, path, body, headers):
            kind, data = event.get("type"), event.get("data")
            if kind == "data-function-call-request" and isinstance(data, dict):
                asked = data
            elif kind == "text-delta":
                text += str(event.get("delta") or "")
            elif kind == "data-turn-limit":
                out.problem = "turn_limit"
            elif kind == "error":
                out.problem = "agent_failed"
            elif kind == "finish" and (used := _tokens(event.get("messageMetadata"))):
                out.used.append(used)
        if asked is None:
            if out.problem or reminded or not text.strip():
                out.problem = out.problem or "no_answer"
                return
            # It answered in loose words, which may hold remarks to itself. They are never shown: it is asked once to hand in.
            reminded, path, headers = True, "/v1/responses", {}
            body = _turn(session, agent_id, f"Call {agent.hand_in} now with that answer. Write nothing else.")
            continue
        calls = [Call(str(c.get("toolCallId")), str(c.get("name")), c["arguments"] if isinstance(c.get("arguments"), dict) else {})
                 for c in asked.get("calls") or []]
        out.output = next((c.arguments for c in calls if c.name == agent.hand_in), None)
        if out.output is not None:
            out.used.append(_TYPICAL)
            return
        calls_so_far += len(calls)
        if calls_so_far > MAX_CALLS:
            break
        results = await answer(calls)
        request = str(asked.get("requestId"))
        path, headers = f"/v1/conversations/{session}/tool-results", {"Idempotency-Key": request}
        body = {"requestId": request, "results": [{"toolCallId": c.id, "output": text[:MAX_RESULT_CHARS], "isError": bad}
                                                  for c, (text, bad) in zip(calls, results, strict=True)]}
    out.problem = "turn_limit"


async def _forget(http: httpx.AsyncClient, session: str) -> None:
    """The conversation held the workspace's figures. It is not left lying with Sarvam."""
    try:
        await _call(http, "DELETE", f"/v1/conversations/{session}")
    except AIError as exc:
        log.warning("managed_agent.session_not_deleted", reason=exc.code)
