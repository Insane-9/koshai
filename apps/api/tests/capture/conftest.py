"""Capture test fixtures: a scripted AI gateway and an in-process WebSocket client."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import (
    AIError,
    ChatResult,
    Decision,
    Dictation,
    ExtractionResult,
    SpeechAudio,
    Transcript,
    TranscriptEvent,
)
from koshai.ai.usage import Usage, record_usage


class FakeStream:
    def __init__(self, gateway: FakeGateway) -> None:
        self.gateway = gateway
        self.audio = bytearray()
        self.finished = asyncio.Event()
        self._events: list[TranscriptEvent] | None = None

    async def __aenter__(self) -> FakeStream:
        if self.gateway.stream_error:
            raise self.gateway.stream_error
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.gateway.stream_closed += 1

    async def send_audio(self, pcm: bytes) -> None:
        self.audio.extend(pcm)
        self.gateway.stream_audio = bytes(self.audio)

    async def finish(self) -> None:
        self.finished.set()

    def __aiter__(self) -> FakeStream:
        return self

    async def __anext__(self) -> TranscriptEvent:
        if self._events is None:
            await self.finished.wait()
            self._events = list(self.gateway.stream_events)
        if not self._events:
            raise StopAsyncIteration
        return self._events.pop(0)


class FakeGateway:
    """Stands in for Sarvam. Every answer is scripted by the test; every call is recorded."""

    provider = "fake"
    available = True

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.transcript: Transcript | AIError = Transcript("Paid AWS 12,500 from HDFC card", "en-IN", 0.97, "req_1")
        self.dictation: Dictation | AIError = Dictation("", "")
        self.decision: Decision | AIError | None = None
        self.chat_output: dict[str, Any] | AIError | None = None
        self.extraction: dict[str, Any] | AIError | None = None
        self.annotations: dict[str, Any] = {}
        self.translations: dict[str, str] = {}
        self.stream_events: list[TranscriptEvent] = []
        self.stream_error: AIError | None = None
        self.stream_audio = b""
        self.stream_closed = 0
        self.stream_args: dict[str, Any] = {}

    def _use(self, capability: str, model: str, **units: Any) -> None:
        record_usage(Usage(capability=capability, model=model, provider="fake", latency_ms=7, **units))

    async def transcribe(self, audio: bytes, *, mime: str, language: str = "unknown", mode: str = "codemix",
                         keyterms: list[str] | None = None) -> Transcript:
        self.calls.append(("transcribe", {"bytes": len(audio), "mime": mime, "language": language, "mode": mode,
                                          "keyterms": keyterms}))
        self._use("transcribe", "saaras:v4", audio_ms=1000)
        if isinstance(self.transcript, AIError):
            raise self.transcript
        return self.transcript

    async def dictate(self, audio: bytes, *, mime: str, seconds: float, output_rules: str | None = None,
                      vocabulary: list[str] | None = None) -> Dictation:
        self.calls.append(("dictate", {"seconds": seconds, "mime": mime, "rules": output_rules, "vocabulary": vocabulary}))
        self._use("dictate", "dictate-v1", audio_ms=int(seconds * 1000))
        if isinstance(self.dictation, AIError):
            raise self.dictation
        return self.dictation

    async def translate(self, text: str, *, target: str, source: str = "en-IN") -> str:
        self.calls.append(("translate_out", {"text": text, "to": target}))
        self._use("translate", "mayura:v1", characters=len(text))
        return self.translations.get("out", f"«{target}» {text}")

    async def speak(self, text: str, *, language: str = "en-IN", voice: str | None = None) -> SpeechAudio:
        self.calls.append(("speak", {"text": text, "language": language}))
        self._use("speak", "bulbul:v4-flash", characters=len(text))
        return SpeechAudio(pcm16_to_wav(b"\x00\x00" * 160))

    async def decide(self, state: str, questions: dict[str, Any], *, images: Any = None) -> dict[str, Decision]:
        self.calls.append(("decide", {"state": state, "questions": questions}))
        self._use("decide", "sarvam-prism", input_tokens=120)
        if isinstance(self.decision, AIError):
            raise self.decision
        if self.decision is None:
            raise AIError("not scripted", code="unscripted")
        return dict.fromkeys(questions, self.decision)

    async def embed(self, texts: list[str], *, kind: str) -> list[list[float]]:
        return [[0.0] * 768 for _ in texts]

    async def chat(self, messages: list[Any], *, json_schema: dict[str, Any] | None = None, max_tokens: int = 2048,
                   temperature: float = 0.0, conversational: bool = False) -> ChatResult:
        if json_schema and json_schema.get("title") == "translation":
            return self._translation(messages)
        self.calls.append(("chat", {"messages": messages, "schema": json_schema}))
        self._use("chat", "sarvam-105b", input_tokens=200, output_tokens=30)
        if isinstance(self.chat_output, AIError):
            raise self.chat_output
        if self.chat_output is None:
            raise AIError("not scripted", code="unscripted")
        return ChatResult(text=json.dumps(self.chat_output), parsed=self.chat_output, model="sarvam-105b")

    def _translation(self, messages: list[Any]) -> ChatResult:
        """A scripted sentence, or for Mira's replies the same words with a marker in front."""
        text = messages[1].content.split(">>>", 1)[1].rsplit("<<<", 1)[0].strip()
        reply = next((n for n in ("Bengali", "Tamil", "Telugu", "Marathi", "Gujarati", "Kannada", "Malayalam", "Punjabi", "Odia") if f"spoken {n}" in messages[0].content), None)
        self.calls.append(("translate", {"text": text, "to": reply or "English"}))
        self._use("chat", "sarvam-105b", input_tokens=100, output_tokens=20)
        out = self.translations.get(text) or (f"«{reply[:2].lower()}» {text}" if reply else None)
        if out is None:
            raise AIError("not scripted", code="unscripted")
        return ChatResult(text=out, parsed={"text": out}, model="sarvam-105b")

    async def parse_document(self, data: bytes, **kw: Any) -> Any:
        raise AIError("not scripted", code="unscripted")

    async def extract_document(self, data: bytes, *, mime: str, filename: str, schema: dict[str, Any],
                               language: str = "en-IN") -> dict[str, Any]:
        self.calls.append(("extract_document", {"bytes": len(data), "mime": mime, "filename": filename, "schema": schema,
                                                "language": language}))
        self._use("extract_document", "sarvam-vision-v1", pages=1)
        if isinstance(self.extraction, AIError):
            raise self.extraction
        if self.extraction is None:
            raise AIError("not scripted", code="unscripted")
        return ExtractionResult(self.extraction, annotations=self.annotations, pages=1)

    def transcribe_stream(self, *, language: str = "unknown", mode: str = "codemix", keyterms: list[str] | None = None,
                          sample_rate: int = 16_000) -> FakeStream:
        self.stream_args = {"language": language, "mode": mode, "keyterms": keyterms, "sample_rate": sample_rate}
        return FakeStream(self)

    async def health(self) -> dict[str, Any]:
        return {"provider": "fake", "available": True}

    async def aclose(self) -> None:
        return None

    def count(self, capability: str) -> int:
        return sum(1 for name, _ in self.calls if name == capability)


@pytest.fixture
def fake_ai(container):
    """Swap the container's (offline) gateway for a scripted one for the duration of a test."""
    original = container.ai
    gateway = FakeGateway()
    container.ai = gateway
    yield gateway
    container.ai = original


class WSClient:
    """Drives a WebSocket route of the ASGI app in-process (same event loop as the database pool)."""

    def __init__(self, app: Any, path: str, *, origin: str | None = "http://localhost:3000", cookie: str | None = None) -> None:
        headers = [(b"host", b"testserver")]
        if origin:
            headers.append((b"origin", origin.encode()))
        if cookie:
            headers.append((b"cookie", cookie.encode()))
        self.scope = {"type": "websocket", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "ws",
                      "path": path, "raw_path": path.encode(), "query_string": b"", "root_path": "", "headers": headers,
                      "client": ("127.0.0.1", 50000), "server": ("testserver", 80), "subprotocols": [], "state": {}}
        self._app = app
        self._to_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._from_app: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None

    async def connect(self) -> dict[str, Any]:
        """Returns the server's answer to the handshake: websocket.accept or websocket.close (refused)."""
        self._task = asyncio.create_task(self._app(self.scope, self._to_app.get, self._from_app.put))
        await self._to_app.put({"type": "websocket.connect"})
        return await self.receive()

    async def receive(self, wait: float = 10.0) -> dict[str, Any]:
        return await asyncio.wait_for(self._from_app.get(), wait)

    async def receive_json(self) -> dict[str, Any]:
        message = await self.receive()
        assert message["type"] == "websocket.send", message
        return json.loads(message["text"])

    async def send_json(self, payload: dict[str, Any]) -> None:
        await self._to_app.put({"type": "websocket.receive", "text": json.dumps(payload)})

    async def send_bytes(self, data: bytes) -> None:
        await self._to_app.put({"type": "websocket.receive", "bytes": data})

    async def disconnect(self) -> None:
        await self._to_app.put({"type": "websocket.disconnect", "code": 1001})

    async def aclose(self) -> None:
        if self._task is not None:
            if not self._task.done():
                await self.disconnect()
            try:
                await asyncio.wait_for(self._task, 5)
            except Exception:
                self._task.cancel()


async def account_ids(actor: Any) -> dict[str, str]:
    """system_key (or code) -> id for an actor's chart of accounts."""
    items = (await actor.ok("get", "/ledger/accounts"))["items"]
    return {(a["system_key"] or a["code"]): a["id"] for a in items}


async def add_hdfc_card(actor: Any) -> str:
    row = await actor.ok("post", "/ledger/accounts", {"code": "2011", "name": "HDFC Credit Card", "type": "liability",
                                                      "subtype": "card"}, status=201)
    return row["id"]


def counts(world: Any, org_id: Any) -> dict[str, int]:
    """Everything that would betray a state change beyond 'a draft was stored'."""
    tables = ("journal_entries", "ledger_lines", "journal_proposals", "approval_requests", "memberships", "accounts",
              "capture_account_memory", "capture_keyterms")
    out = {t: world.sql(f"SELECT count(*) FROM {t} WHERE org_id = %s", (org_id,))[0][0] for t in tables}
    out["settings"] = hash(str(world.sql("SELECT settings, status, mode FROM organizations WHERE id = %s", (org_id,))[0]))
    return out
