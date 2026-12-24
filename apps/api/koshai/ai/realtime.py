"""Realtime speech-to-text client for Sarvam Saaras (contract §3).

    wss://api.sarvam.ai/speech-to-text-realtime/ws?language_code=..&model=saaras:v4&...
    header  Api-Subscription-Key: <key>

Client frames are JSON text discriminated by ``event``; audio goes up as
``{"event": "audio_input", "audio": "<base64 raw PCM>"}`` in ~100–200 ms chunks. End of
stream is ``{"event": "end"}``: the server flushes, sends the remaining transcripts and
``session.end`` — and does NOT close the socket, so we read until ``session.end`` and close
from our side.

Usage:

    async with RealtimeTranscriber(api_key=..., base_url=..., language="hi-IN") as stream:
        await stream.send_audio(pcm)
        await stream.finish()
        async for event in stream:
            ...   # TranscriptEvent: partial / final / speech_start / speech_end / end / error(non-fatal)

Fatal upstream errors raise ``AIError``; the capture WebSocket endpoint bridges a browser to
this class.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import time
from collections.abc import Callable
from types import TracebackType
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

from websockets.asyncio.client import connect as ws_connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus

from koshai.ai.gateway import AIError, TranscriptEvent

REALTIME_PATH = "/speech-to-text-realtime/ws"
REALTIME_LANGUAGES = frozenset(
    "auto en-IN hi-IN bn-IN kn-IN ml-IN mr-IN or-IN pa-IN ta-IN te-IN gu-IN as-IN ur-IN ne-IN kok-IN ks-IN sd-IN "
    "sa-IN sat-IN mni-IN brx-IN mai-IN doi-IN".split())
SAMPLE_RATES = frozenset({8000, 16000})
MODES = frozenset({"transcribe", "translate", "verbatim", "translit", "codemix"})
STREAM_TYPES = frozenset({"fast", "balanced", "simulated"})
CHUNK_MS = 200  # under the documented 500 ms per-frame cap on stream_type=fast
PING_AFTER_SECONDS = 20.0  # the server drops a session after 60 s without audio or ping

_FATAL_RETRYABLE = frozenset({"inactivity_timeout", "internal_error", "backend_unavailable", "rate_limit_exceeded"})
_CLOSE_RETRYABLE = frozenset({1006, 1011, 1012, 1013})

Finished = Callable[[float | None, bool, str | None, str | None], None]


def realtime_language(language: str | None) -> str:
    """REST calls it 'unknown' and 'od-IN'; the realtime socket wants 'auto' and 'or-IN'."""
    if not language or language == "unknown":
        return "auto"
    if language == "od-IN":
        return "or-IN"
    return language if language in REALTIME_LANGUAGES else "auto"


def _float(value: Any) -> float | None:
    # The AsyncAPI spec types floats as strings; the guide shows numbers. Accept both.
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _index(value: Any) -> int | None:
    number = _float(value)
    return int(number) if number is not None else None


class RealtimeTranscriber:
    def __init__(self, *, api_key: str, base_url: str = "https://api.sarvam.ai", language: str = "unknown",
                 mode: str = "codemix", keyterms: list[str] | None = None, sample_rate: int = 16_000,
                 model: str = "saaras:v4", stream_type: str = "balanced", open_timeout: float = 10.0,
                 receive_timeout: float = 65.0, finish_timeout: float = 20.0,
                 before_connect: Callable[[], None] | None = None, on_finished: Finished | None = None,
                 connect: Callable[..., Any] = ws_connect, clock: Callable[[], float] = time.monotonic) -> None:
        if sample_rate not in SAMPLE_RATES:
            raise AIError("Realtime transcription supports 8 kHz or 16 kHz audio only.", retryable=False,
                          code="invalid_request")
        if mode not in MODES or stream_type not in STREAM_TYPES:
            raise AIError("Unknown realtime transcription mode.", retryable=False, code="invalid_request")
        self._key = api_key
        self._base_url = base_url
        self.params: dict[str, str] = {
            "language_code": realtime_language(language), "model": model, "mode": mode, "stream_type": stream_type,
            "endpointing": "vad", "encoding": "linear16", "sample_rate": str(sample_rate),
        }
        if keyterms:
            self.params["keyterms"] = json.dumps(keyterms[:50], ensure_ascii=False)  # JSON-encoded array string
        self._chunk_bytes = sample_rate * 2 * CHUNK_MS // 1000
        self._open_timeout = open_timeout
        self._receive_timeout = receive_timeout
        self._finish_timeout = finish_timeout
        self._before_connect = before_connect
        self._on_finished = on_finished
        self._connect = connect
        self._clock = clock
        self._ws: Any = None
        self._ended = False  # we sent {"event": "end"}
        self._done = False  # session.end received (or the stream failed)
        self._reported = False
        self._last_send = 0.0
        self._keepalive: asyncio.Task[None] | None = None
        self._pending = b""
        self.request_id: str | None = None
        self.audio_seconds: float | None = None
        self.config: dict[str, Any] = {}

    @property
    def url(self) -> str:
        """The connect URL. The key is never part of it."""
        parts = urlsplit(self._base_url)
        scheme = "wss" if parts.scheme in ("https", "wss") else "ws"
        return urlunsplit((scheme, parts.netloc, parts.path.rstrip("/") + REALTIME_PATH, urlencode(self.params), ""))

    # ------------------------------------------------------------------ lifecycle -------

    async def __aenter__(self) -> RealtimeTranscriber:
        if not self._key:
            raise AIError("Sarvam AI is not configured.", retryable=False, code="not_configured")
        if self._before_connect is not None:
            self._before_connect()  # circuit breaker: may raise AIUnavailable
        try:
            self._ws = await self._connect(
                self.url, additional_headers={"Api-Subscription-Key": self._key}, open_timeout=self._open_timeout,
                max_size=1_048_576, ping_interval=None, close_timeout=2.0)
        except InvalidStatus as exc:
            status = exc.response.status_code
            self._report(False, "invalid_subscription_key" if status in (401, 403) else "connect_failed")
            raise AIError(f"Sarvam refused the realtime connection ({status}).", retryable=status >= 500 or status == 429,
                          status=status, code="invalid_subscription_key" if status in (401, 403) else "connect_failed",
                          ) from None
        except (OSError, TimeoutError, InvalidHandshake) as exc:
            self._report(False, "network_error")
            raise AIError(f"Could not reach Sarvam realtime transcription ({type(exc).__name__}).", retryable=True,
                          code="network_error") from None
        try:
            first = await self._read(self._open_timeout)
        except AIError:
            await self._close()
            raise
        if first.get("event") != "session.begin":
            await self._close()
            self._report(False, "malformed_response")
            raise AIError("Sarvam realtime transcription did not start a session.", retryable=True,
                          code="malformed_response")
        self.request_id = first.get("request_id") if isinstance(first.get("request_id"), str) else None
        self.config = first.get("config") if isinstance(first.get("config"), dict) else {}
        self._last_send = self._clock()
        self._keepalive = asyncio.create_task(self._ping_when_idle(), name="sarvam-realtime-keepalive")
        return self

    async def __aexit__(self, exc_type: type[BaseException] | None, exc: BaseException | None,
                        tb: TracebackType | None) -> None:
        await self._close()
        if not self._reported:
            # Leaving early (client hung up) is not a service failure.
            self._report(True, None)

    async def _close(self) -> None:
        if self._keepalive is not None:
            self._keepalive.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._keepalive
            self._keepalive = None
        if self._ws is not None:
            with contextlib.suppress(Exception):
                await self._ws.close(code=1000)
            self._ws = None

    def _report(self, ok: bool, code: str | None) -> None:
        if self._reported:
            return
        self._reported = True
        if self._on_finished is not None:
            self._on_finished(self.audio_seconds, ok, code, self.request_id)

    async def _ping_when_idle(self) -> None:
        while True:
            await asyncio.sleep(PING_AFTER_SECONDS / 4)
            if self._ws is None or self._done:
                return
            if self._clock() - self._last_send >= PING_AFTER_SECONDS:
                with contextlib.suppress(Exception):
                    await self._ws.send(json.dumps({"event": "ping"}))
                self._last_send = self._clock()

    # ------------------------------------------------------------------ sending ---------

    async def send_audio(self, pcm: bytes) -> None:
        """Queue raw PCM (signed 16-bit little-endian mono). Re-chunked to whole samples of ≤ 200 ms."""
        if self._ws is None or self._ended:
            raise AIError("The realtime session is not accepting audio.", retryable=False, code="client_error")
        buffer = self._pending + pcm
        usable = len(buffer) - (len(buffer) % 2)  # never split a 16-bit sample across frames
        self._pending = buffer[usable:]
        whole = buffer[:usable]
        for start in range(0, usable, self._chunk_bytes):
            await self._send({"event": "audio_input",
                              "audio": base64.b64encode(whole[start:start + self._chunk_bytes]).decode("ascii")})

    async def finish(self) -> None:
        """No more audio: ask the server to finalise. Keep iterating until the 'end' event."""
        if self._ws is None or self._ended:
            return
        self._ended = True
        self._pending = b""
        await self._send({"event": "end"})

    async def _send(self, frame: dict[str, Any]) -> None:
        try:
            await self._ws.send(json.dumps(frame))
        except ConnectionClosed as exc:
            raise self._closed_error(exc) from None
        self._last_send = self._clock()

    # ------------------------------------------------------------------ receiving -------

    def __aiter__(self) -> RealtimeTranscriber:
        return self

    async def __anext__(self) -> TranscriptEvent:
        while True:
            if self._done or self._ws is None:
                raise StopAsyncIteration
            frame = await self._read(self._finish_timeout if self._ended else self._receive_timeout)
            event = self._event(frame)
            if event is not None:
                return event

    async def _read(self, wait: float) -> dict[str, Any]:
        """Next JSON frame. Raises ``AIError`` on fatal upstream errors, closure or silence."""
        while True:
            try:
                raw = await asyncio.wait_for(self._ws.recv(), wait)
            except TimeoutError:
                self._done = True
                self._report(False, "timeout")
                raise AIError("Sarvam realtime transcription stopped responding.", retryable=True, code="timeout") from None
            except ConnectionClosed as exc:
                raise self._closed_error(exc) from None
            if not isinstance(raw, str):
                continue
            try:
                frame = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(frame, dict):
                continue
            if frame.get("event") == "error" and frame.get("is_fatal") in (True, "true", 1):
                code = str(frame.get("code") or "error")
                status = _index(frame.get("status_code"))
                self._done = True
                self._report(False, code)
                raise AIError(f"Sarvam realtime transcription failed ({code}): {str(frame.get('message') or '')[:200]}",
                              retryable=code in _FATAL_RETRYABLE or (status is not None and status >= 500),
                              status=status, code=code, request_id=self.request_id)
            return frame

    def _closed_error(self, exc: ConnectionClosed) -> AIError:
        self._done = True
        code = exc.rcvd.code if exc.rcvd is not None else 1006
        self._report(False, f"closed_{code}")
        return AIError(f"The realtime transcription connection closed unexpectedly ({code}).",
                       retryable=code in _CLOSE_RETRYABLE, code=f"closed_{code}", request_id=self.request_id)

    def _event(self, frame: dict[str, Any]) -> TranscriptEvent | None:
        kind = frame.get("event")
        utterance = _index(frame.get("utterance_idx"))
        if kind in ("transcript.partial", "transcript.final"):
            text = frame.get("text")
            if not isinstance(text, str):
                return None
            language = frame.get("language") if isinstance(frame.get("language"), str) else None
            return TranscriptEvent(type="partial" if kind == "transcript.partial" else "final", text=text.strip(),
                                   utterance=utterance, language=language,
                                   language_confidence=_float(frame.get("language_confidence")),
                                   request_id=self.request_id)
        if kind == "vad.speech_start":
            return TranscriptEvent(type="speech_start", utterance=utterance, request_id=self.request_id)
        if kind == "vad.speech_end":
            return TranscriptEvent(type="speech_end", utterance=utterance, request_id=self.request_id)
        if kind == "session.end":
            self._done = True
            # `audio_duration_s` is the billed quantity.
            self.audio_seconds = _float(frame.get("audio_duration_s"))
            self._report(True, None)
            return TranscriptEvent(type="end", audio_seconds=self.audio_seconds, request_id=self.request_id)
        if kind == "error":  # non-fatal (chunk_too_large, invalid_config): the session stays open
            return TranscriptEvent(type="error", text=str(frame.get("message") or "")[:200],
                                   code=str(frame.get("code") or "error"), fatal=False, request_id=self.request_id)
        return None  # session.begin echoes, pong, config.updated, anything new: ignore
