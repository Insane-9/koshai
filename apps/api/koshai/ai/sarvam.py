"""Sarvam AI gateway — the production implementation of ``AIGateway``.

Written against ``docs/spec/sarvam-api-contract.md``. Every endpoint, field name and model
id below comes from that contract; where it says NOT DOCUMENTED this code is defensive
(lenient parsing, conservative batch sizes, explicit parameters instead of server defaults).

Behaviour shared by every call:

* one pooled ``httpx.AsyncClient``; auth header ``api-subscription-key`` (the only header
  accepted by every Sarvam service — Bearer is refused by Document AI);
* an explicit timeout per capability;
* retries with exponential back-off + jitter on 429 / 5xx / transport errors, honouring
  ``Retry-After``. Never retried: 402 (no credits), ``seat_budget_exhausted_error``, and
  every other 4xx;
* a circuit breaker per capability: repeated service failures open it and callers get
  ``AIUnavailable`` immediately (they fall back to rules / typed input) until a probe succeeds;
* the three different error bodies are normalised to ``AIError(message, retryable, status, code)``;
* a ``Usage`` record per call (raw units — tokens, audio ms, characters, pages — and latency).

The API key is never logged, never put in an exception message and never returned.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import gzip
import json
import math
import random
import re
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

import httpx

from koshai.ai import models
from koshai.ai import schema as schema_check
from koshai.ai.audio import join_wavs, probe_duration
from koshai.ai.gateway import (
    EMBEDDING_DIM,
    AIError,
    AIUnavailable,
    ChatMessage,
    ChatResult,
    Decision,
    Dictation,
    ExtractionResult,
    ParsedDocument,
    Question,
    SpeechAudio,
    Transcript,
)
from koshai.ai.realtime import RealtimeTranscriber
from koshai.ai.resilience import CircuitBreaker, RetryPolicy, parse_retry_after
from koshai.ai.spend import SpendMeter
from koshai.ai.usage import Usage, record_usage
from koshai.config import Settings

# --- model ids (case-sensitive, verbatim from the contract) --------------------------------
MODEL_STT = "saaras:v4"
MODEL_DICTATE = "dictate-v1"
MODEL_TTS = "bulbul:v4-flash"
DEFAULT_SPEAKER = "simran_en_customer"  # Mira is a woman; Sarvam's own default is a man's voice for adverts
MODEL_DECIDE_TEXT = "sarvam-prism"
MODEL_DECIDE_VISION = "clef"
MODEL_EMBED = "embeddinggemma-2"
MODEL_CHAT = "sarvam-105b"
MODEL_TRANSLATE = "mayura:v1"
MODEL_CHAT_CONVERSATIONS = "sarvam-105b-conversations"
MODEL_DOCUMENT = "sarvam-vision-v1"
# What GET /v2/models is expected to list (speech and document models are not Token Factory models).
EXPECTED_CATALOG_MODELS = (MODEL_DECIDE_TEXT, MODEL_DECIDE_VISION, MODEL_EMBED, MODEL_CHAT, MODEL_CHAT_CONVERSATIONS)

STT_LANGUAGES = frozenset(
    "unknown hi-IN bn-IN kn-IN ml-IN mr-IN od-IN pa-IN ta-IN te-IN en-IN gu-IN as-IN ur-IN ne-IN kok-IN ks-IN "
    "sd-IN sa-IN sat-IN mni-IN brx-IN mai-IN doi-IN".split())
TTS_LANGUAGES = frozenset("bn-IN en-IN gu-IN hi-IN kn-IN ml-IN mr-IN od-IN pa-IN ta-IN te-IN".split())
STT_MODES = frozenset({"transcribe", "translate", "verbatim", "translit", "codemix"})

MAX_AUDIO_SECONDS = 30.0  # REST speech-to-text limit
MAX_KEYTERMS = 50
MAX_KEYTERM_CHARS = 64
MAX_TTS_CHARS = 2500
EMBED_BATCH = 32  # the per-request maximum is not documented: stay small
EMBED_MAX_WORDS = 5000  # the API rejects ~6,500+ English words (estimate-based); leave headroom
EMBED_MAX_CHARS = 20_000  # Indic estimate behaviour is not documented: cap characters too
QUERY_PREFIX = "task: search result | query: "
DOCUMENT_PREFIX = "title: none | text: "
DOC_TERMINAL = frozenset({"completed", "partially_completed", "failed", "rejected"})
DOC_INPUT_TYPES = frozenset({
    "application/pdf", "image/jpeg", "image/png", "image/tiff", "application/zip",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"})
IMAGE_TYPES = frozenset({"image/jpeg", "image/png", "image/webp"})

_EXTENSIONS = {
    "audio/wav": "wav", "audio/x-wav": "wav", "audio/wave": "wav", "audio/mpeg": "mp3", "audio/mp3": "mp3",
    "audio/ogg": "ogg", "audio/opus": "opus", "audio/flac": "flac", "audio/x-flac": "flac", "audio/mp4": "m4a",
    "audio/x-m4a": "m4a", "audio/aac": "aac", "audio/webm": "webm", "audio/amr": "amr", "audio/aiff": "aiff",
    "audio/pcm": "pcm", "audio/l16": "pcm",
}
_PCM_TYPES = frozenset({"audio/pcm", "audio/l16", "audio/x-pcm"})
_DEFAULT_CODES = {
    400: "invalid_request_error", 401: "authentication_error", 402: "insufficient_quota_error", 403: "forbidden",
    404: "not_found_error", 408: "gateway_timeout_error", 413: "payload_too_large", 422: "unprocessable_entity_error",
    429: "rate_limit_exceeded_error", 500: "internal_server_error", 502: "model_call_failed", 503: "model_overloaded",
    504: "gateway_timeout_error",
}
_NO_RETRY_CODES = frozenset({"seat_budget_exhausted_error", "insufficient_quota_error", "TIER_LIMIT_REACHED"})
_RETRY_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_SCHEMA_NAME = re.compile(r"[^A-Za-z0-9_-]+")
_SPEAKER = re.compile(r"^[a-z][a-z0-9]*(?:_[a-z0-9]+)+$")
_SENTENCE_END = re.compile(r"(?<=[.!?।])\s+")

Service = Literal["speech", "v2", "docai"]
Sleep = Callable[[float], Awaitable[None]]


def normalise_keyterms(terms: list[str] | None) -> list[str]:
    """At most 50 unique terms of at most 64 characters each, in the caller's order."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in terms or []:
        term = " ".join(str(raw).split())[:MAX_KEYTERM_CHARS].strip()
        if not term or term.casefold() in seen:
            continue
        seen.add(term.casefold())
        out.append(term)
        if len(out) == MAX_KEYTERMS:
            break
    return out


def parse_error(service: Service, status: int, headers: httpx.Headers, body: bytes) -> AIError:
    """Normalise the three Sarvam error-body shapes (contract §0) into an ``AIError``."""
    payload: Any = None
    if body:
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            payload = None  # e.g. a 413 from the edge with an HTML or empty body
    code: str | None = None
    message: str | None = None
    request_id: str | None = None
    explicit_retryable: bool | None = None
    spend_limited = False

    if isinstance(payload, dict):
        wrapped = payload.get("error")
        if isinstance(wrapped, dict):  # speech / V2 shape, and Document AI's 402/403 object form
            code = _text(wrapped.get("code"))
            message = _text(wrapped.get("message"))
            request_id = _text(wrapped.get("request_id"))
            spend_limited = bool(wrapped.get("spend_limits"))
        # Flat problem-style fields (Document AI). Also read on other services: harmless when absent.
        code = code or _text(payload.get("code"))
        message = message or _text(payload.get("message")) or _text(payload.get("detail")) or _text(payload.get("title"))
        request_id = request_id or _text(payload.get("request_id"))
        if isinstance(payload.get("retryable"), bool):
            explicit_retryable = payload["retryable"]
        if not message and isinstance(payload.get("errors"), list):
            parts = [_text(e.get("message")) for e in payload["errors"] if isinstance(e, dict)]
            message = "; ".join(p for p in parts if p) or None

    code = code or _DEFAULT_CODES.get(status, f"http_{status}")
    if status in (401, 403) and not message:
        message = "The Sarvam API key was rejected or lacks access."
    retryable = status in _RETRY_STATUS
    if status == 402 or code in _NO_RETRY_CODES or spend_limited:
        retryable = False  # waiting cannot fix an empty balance or an exhausted seat budget
    elif explicit_retryable is False and service == "docai":
        retryable = False
    retry_after = parse_retry_after(headers.get("retry-after")) if retryable else None
    text = (message or "no error detail was returned")[:300]
    return AIError(f"Sarvam request failed ({status} {code}): {text}", retryable=retryable, status=status, code=code,
                   request_id=request_id, retry_after=retry_after)


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _number(value: Any) -> float | None:
    """Sarvam types some floats as strings; accept either."""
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


def _int(value: Any) -> int:
    number = _number(value)
    return int(number) if number is not None and number >= 0 else 0


def _malformed(what: str) -> AIError:
    return AIError(f"Sarvam returned an unexpected {what} response.", retryable=False, code="malformed_response")


def _dictation(body: Any) -> Dictation:
    if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not isinstance(body.get("transcript"), str):
        raise _malformed("dictate")
    output = body.get("output") if isinstance(body.get("output"), dict) else {}
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return Dictation(text=body["text"].strip(), transcript=body["transcript"].strip(), output=_text(output.get("text")),
                     language=_text(body.get("language_code")), seconds=_number(usage.get("audio_duration_s")))


@dataclass(slots=True)
class _Meter:
    capability: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    reasoning_tokens: int = 0
    cached_tokens: int = 0
    audio_ms: int | None = None
    characters: int = 0
    pages: int = 0
    images: int = 0
    attempts: int = 0
    request_id: str | None = None


class SarvamGateway:
    provider = "sarvam"

    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Sleep = asyncio.sleep, clock: Callable[[], float] = time.monotonic,
                 rng: Callable[[], float] = random.random, breaker_threshold: int = 5,
                 breaker_cooldown_seconds: float = 30.0, spend: SpendMeter | None = None) -> None:
        self._spend = spend
        self._background: set[asyncio.Task[None]] = set()
        key = settings.sarvam_api_key.get_secret_value().strip() if settings.sarvam_api_key else ""
        self._key = key
        self._base_url = settings.sarvam_base_url.rstrip("/")
        self._transport = transport
        self._client: httpx.AsyncClient | None = None
        self._sleep = sleep
        self._clock = clock
        self._rng = rng
        interactive = max(5.0, float(settings.ai_timeout_seconds))
        self._timeouts: dict[str, httpx.Timeout] = {
            name: httpx.Timeout(read, connect=5.0, pool=5.0)
            for name, read in {
                "transcribe": interactive * 1.5,  # 30 s of audio is uploaded and decoded server-side
                "dictate": 60.0,  # an upload of a few minutes of speech
                "speak": interactive,
                "decide": 65.0,  # the service gives up at 60 s and answers 503 model_overloaded
                "embed": interactive,
                "chat": interactive * 4,
                "document_submit": interactive * 2,
                "document_poll": 15.0,
                "document_results": interactive,
                "health": 10.0,
            }.items()
        }
        self._retry = {
            "default": RetryPolicy(max_attempts=3, base_delay=0.5, max_delay=8.0),
            "once": RetryPolicy(max_attempts=1, base_delay=0.5, max_delay=1.0),  # each try would start another paid job
            "chat": RetryPolicy(max_attempts=2, base_delay=1.0, max_delay=8.0),
            "document_poll": RetryPolicy(max_attempts=4, base_delay=0.5, max_delay=5.0),
        }
        self._breakers: dict[str, CircuitBreaker] = {
            name: CircuitBreaker(name, failure_threshold=breaker_threshold, cooldown_seconds=breaker_cooldown_seconds,
                                 clock=clock)
            for name in ("transcribe", "transcribe_stream", "dictate", "translate", "speak", "decide", "embed", "chat", "document")
        }
        self.recent_usage: deque[Usage] = deque(maxlen=200)
        self._reasoning_off: str | None = "none"  # see _chat_request(): how to switch 105b reasoning off
        self.document_deadline_seconds = 120.0
        self.dictate_deadline_seconds = 75.0  # the browser waits for this answer

    @property
    def available(self) -> bool:
        """False without a key, while an operator has Sarvam switched off, and for someone with no credits left: every feature
        then does what it can without it."""
        return bool(self._key) and not (self._spend is not None and self._spend.refusal is not None)

    def __repr__(self) -> str:  # never include the key
        return f"SarvamGateway(base_url={self._base_url!r}, available={self.available})"

    # ------------------------------------------------------------------ plumbing --------

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url, transport=self._transport, follow_redirects=False,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
                headers={"User-Agent": "koshai-api", "Accept": "application/json"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    def _require_key(self) -> None:
        if not self._key:
            raise AIUnavailable("Sarvam AI is not configured (KOSHAI_SARVAM_API_KEY).", code="not_configured")
        if self._spend is not None:
            self._spend.check()

    def breaker(self, capability: str) -> CircuitBreaker:
        return self._breakers[capability]

    @asynccontextmanager
    async def _track(self, capability: str, model: str) -> AsyncIterator[_Meter]:
        meter = _Meter(capability, model)
        started = self._clock()
        ok, error_code = True, None
        try:
            yield meter
        except AIError as exc:
            ok, error_code = False, exc.code or "error"
            raise
        except BaseException:
            ok, error_code = False, "internal"
            raise
        finally:
            usage = Usage(
                capability=capability, model=model, provider=self.provider, input_tokens=meter.input_tokens,
                output_tokens=meter.output_tokens, reasoning_tokens=meter.reasoning_tokens,
                cached_tokens=meter.cached_tokens, audio_ms=meter.audio_ms, characters=meter.characters,
                pages=meter.pages, images=meter.images, latency_ms=int((self._clock() - started) * 1000),
                attempts=max(1, meter.attempts), ok=ok, error_code=error_code, request_id=meter.request_id)
            self.recent_usage.append(usage)
            record_usage(usage)
            if self._spend is not None:
                await self._spend.record(usage)

    async def _send(self, meter: _Meter, breaker_name: str, method: str, path: str, *, service: Service,
                    budget: str, policy: str = "default", accept: frozenset[int] = frozenset(),
                    **kwargs: Any) -> httpx.Response:
        """One logical call: breaker check, attempts with back-off, error normalisation.

        Statuses in ``accept`` are returned to the caller as-is (used for Document AI's
        409 RESULTS_NOT_READY, which is a normal part of polling).
        """
        self._require_key()
        breaker = self._breakers[breaker_name]
        breaker.before_call()
        retry = self._retry[policy]
        headers = dict(kwargs.pop("headers", None) or {})
        headers["api-subscription-key"] = self._key
        client = self._http()
        attempt = 0
        while True:
            attempt += 1
            meter.attempts += 1
            error: AIError
            try:
                response = await client.request(method, path, headers=headers, timeout=self._timeouts[budget], **kwargs)
            except httpx.TimeoutException:
                error = AIError(f"Sarvam {meter.capability} timed out.", retryable=True, code="timeout")
            except httpx.TransportError as exc:
                error = AIError(f"Could not reach Sarvam ({type(exc).__name__}).", retryable=True, code="network_error")
            except asyncio.CancelledError:
                breaker.release_probe()
                raise
            else:
                if response.is_success or response.status_code in accept:
                    breaker.record_success()
                    return response
                error = parse_error(service, response.status_code, response.headers, response.content)
            wait_ok = error.retry_after is None or error.retry_after <= retry.max_retry_after
            if error.retryable and attempt < retry.max_attempts and wait_ok:
                await self._sleep(retry.delay(attempt, retry_after=error.retry_after, rng=self._rng))
                continue
            # A 4xx proves the service is up; only service-side trouble counts against the breaker.
            if error.status is None or error.status in _RETRY_STATUS:
                breaker.record_failure()
            else:
                breaker.record_success()
            raise error

    @staticmethod
    def _json(response: httpx.Response, what: str) -> dict[str, Any]:
        try:
            data = response.json()
        except (ValueError, UnicodeDecodeError) as exc:
            raise _malformed(what) from exc
        if not isinstance(data, dict):
            raise _malformed(what)
        return data

    # ------------------------------------------------------------------ speech ----------

    async def transcribe(self, audio: bytes, *, mime: str, language: str = "unknown",
                         mode: Literal["transcribe", "translate", "verbatim", "translit", "codemix"] = "codemix",
                         keyterms: list[str] | None = None) -> Transcript:
        """REST speech-to-text (``saaras:v4``). Clips are limited to 30 seconds."""
        if not audio:
            raise AIError("There is no audio to transcribe.", retryable=False, code="empty_audio")
        if mode not in STT_MODES:
            raise AIError(f"Unknown transcription mode '{mode}'.", retryable=False, code="invalid_request_error")
        kind = (mime or "").split(";")[0].strip().lower()
        language_code = "od-IN" if language == "or-IN" else language  # REST spells Odia 'od-IN'
        if language_code not in STT_LANGUAGES:
            language_code = "unknown"  # let Saaras detect rather than fail on an unsupported hint
        # pcm_s16le on REST is 16 kHz mono 16-bit: 32,000 bytes per second.
        seconds = len(audio) / 32_000 if kind in _PCM_TYPES else probe_duration(audio, kind)
        if seconds is not None and seconds > MAX_AUDIO_SECONDS + 0.5:
            raise AIError(f"The recording is {seconds:.0f} seconds long; the limit is {MAX_AUDIO_SECONDS:.0f} seconds.",
                          retryable=False, code="audio_too_long")
        data: dict[str, str] = {"model": MODEL_STT, "mode": mode, "language_code": language_code}
        terms = normalise_keyterms(keyterms)
        if terms:
            data["keyterms"] = json.dumps(terms, ensure_ascii=False)  # ONE field holding a JSON array
        if kind in _PCM_TYPES:
            data["input_audio_codec"] = "pcm_s16le"
        filename = f"audio.{_EXTENSIONS.get(kind, 'bin')}"
        async with self._track("transcribe", MODEL_STT) as meter:
            meter.audio_ms = None if seconds is None else int(seconds * 1000)
            response = await self._send(
                meter, "transcribe", "POST", "/speech-to-text", service="speech", budget="transcribe",
                files={"file": (filename, audio, kind or "application/octet-stream")}, data=data)
            body = self._json(response, "speech-to-text")
            text = body.get("transcript")
            if not isinstance(text, str):
                raise _malformed("speech-to-text")
            meter.request_id = _text(body.get("request_id"))
            return Transcript(text=text.strip(), language=_text(body.get("language_code")),
                              language_probability=_number(body.get("language_probability")),
                              request_id=meter.request_id)

    def transcribe_stream(self, *, language: str = "unknown",
                          mode: Literal["transcribe", "translate", "verbatim", "translit", "codemix"] = "codemix",
                          keyterms: list[str] | None = None, sample_rate: int = 16_000) -> RealtimeTranscriber:
        """Realtime speech-to-text. Use as ``async with gateway.transcribe_stream(...) as stream``."""
        self._require_key()
        breaker = self._breakers["transcribe_stream"]
        started = self._clock()

        def finished(audio_seconds: float | None, ok: bool, code: str | None, request_id: str | None) -> None:
            if ok:
                breaker.record_success()
            elif code in ("invalid_request", "invalid_model", "invalid_subscription_key", "client_error"):
                breaker.release_probe()  # our request was wrong; says nothing about service health
            else:
                breaker.record_failure()
            usage = Usage(capability="transcribe_stream", model=MODEL_STT, provider=self.provider,
                          audio_ms=None if audio_seconds is None else int(audio_seconds * 1000),
                          latency_ms=int((self._clock() - started) * 1000), ok=ok, error_code=code,
                          request_id=request_id)
            self.recent_usage.append(usage)
            record_usage(usage)
            if self._spend is not None:
                task = asyncio.create_task(self._spend.record(usage))
                self._background.add(task)
                task.add_done_callback(self._background.discard)

        return RealtimeTranscriber(
            api_key=self._key, base_url=self._base_url, language=language, mode=mode,
            keyterms=normalise_keyterms(keyterms), sample_rate=sample_rate, model=MODEL_STT,
            before_connect=breaker.before_call, on_finished=finished)

    async def dictate(self, audio: bytes, *, mime: str, seconds: float, output_rules: str | None = None,
                      vocabulary: list[str] | None = None) -> Dictation:
        """Finished text from a recording: a clip up to 30 seconds, else a job we wait for and then delete at Sarvam."""
        kind = (mime or "").split(";")[0].strip().lower()
        data: dict[str, str] = {}
        if output_rules:
            data["output_rules"] = output_rules
        names = normalise_keyterms(vocabulary)
        if names:
            data["vocabulary"] = json.dumps([{"word": name} for name in names], ensure_ascii=False)
        files = {"file": (f"audio.{_EXTENSIONS.get(kind, 'bin')}", audio, kind or "application/octet-stream")}
        async with self._track("dictate", MODEL_DICTATE) as meter:
            meter.audio_ms = int(seconds * 1000)
            if seconds <= MAX_AUDIO_SECONDS - 1:
                response = await self._send(meter, "dictate", "POST", "/v2/dictate", service="v2", budget="dictate",
                                            policy="once", files=files, data=data)
                return _dictation(self._json(response, "dictate"))
            response = await self._send(meter, "dictate", "POST", "/v2/dictate/jobs", service="v2", budget="dictate",
                                        policy="once", files=files, data=data)
            job_id = _text(self._json(response, "dictate job").get("job_id"))
            if not job_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id):
                raise _malformed("dictate job")
            meter.request_id = job_id
            deadline = self._clock() + self.dictate_deadline_seconds
            while True:
                await self._sleep(5.0)
                response = await self._send(meter, "dictate", "GET", f"/v2/dictate/jobs/{job_id}", service="v2",
                                            budget="document_poll", policy="document_poll")
                job = self._json(response, "dictate job")
                state = job.get("job_state")
                if state in ("Completed", "Failed"):
                    # Sarvam would keep the recording's text for 7 days; we do not need it there.
                    with contextlib.suppress(AIError):
                        await self._send(meter, "dictate", "DELETE", f"/v2/dictate/jobs/{job_id}", service="v2", budget="document_poll")
                if state == "Completed":
                    return _dictation(job.get("result"))
                if state == "Failed":
                    reason = job.get("error") if isinstance(job.get("error"), dict) else {}
                    raise AIError("Sarvam could not read this recording.", retryable=False, code=_text(reason.get("code")) or "job_failed")
                if self._clock() > deadline:
                    raise AIError("The recording is taking too long to read.", retryable=True, code="timeout")

    async def translate(self, text: str, *, target: str, source: str = "en-IN") -> str:
        """Mayura. Its limit is 1,000 characters."""
        if target not in TTS_LANGUAGES or target == source or source not in {*TTS_LANGUAGES, "auto"}:
            raise AIError(f"Translation does not support '{target}'.", retryable=False, code="unsupported_language")
        if not text.strip() or len(text) > 1000:
            raise AIError("This text cannot be translated in one piece.", retryable=False, code="text_length")
        async with self._track("translate", MODEL_TRANSLATE) as meter:
            meter.characters = len(text)
            response = await self._send(meter, "translate", "POST", "/translate", service="speech", budget="speak", json={
                "input": text, "source_language_code": source, "target_language_code": target, "model": MODEL_TRANSLATE,
                "mode": "formal", "numerals_format": "international"})
            out = _text(self._json(response, "translate").get("translated_text"))
            if not out or not out.strip():
                raise _malformed("translate")
            return out.strip()

    async def speak(self, text: str, *, language: str = "en-IN", voice: str | None = None) -> SpeechAudio:
        """Text-to-speech (``bulbul:v4-flash``). Returns WAV bytes."""
        content = " ".join((text or "").split())
        if not content:
            raise AIError("There is nothing to read out.", retryable=False, code="empty_text")
        if language not in TTS_LANGUAGES:
            raise AIError(f"Speech synthesis does not support '{language}'.", retryable=False, code="unsupported_language")
        speaker: str | None = None
        if voice:
            speaker = voice.strip().lower()
            # v4-flash personas are '<name>_<language>_<style>'; bare v3 names ('shubh') are rejected with 400.
            if not _SPEAKER.fullmatch(speaker):
                raise AIError(f"'{voice}' is not a {MODEL_TTS} voice (expected a persona id like 'simran_en_customer').",
                              retryable=False, code="invalid_speaker")
        chunks = _split_for_speech(content)
        async with self._track("speak", MODEL_TTS) as meter:
            meter.characters = sum(len(c) for c in chunks)
            parts: list[bytes] = []
            for chunk in chunks:
                payload: dict[str, Any] = {
                    "text": chunk, "language_code": language, "model": MODEL_TTS,
                    "output_audio_codec": "wav", "enable_preprocessing": True,
                    "speaker": speaker or DEFAULT_SPEAKER,
                }
                response = await self._send(meter, "speak", "POST", "/text-to-speech", service="speech",
                                            budget="speak", json=payload)
                body = self._json(response, "text-to-speech")
                meter.request_id = _text(body.get("request_id")) or meter.request_id
                audios = body.get("audios")
                if not isinstance(audios, list) or not audios or not all(isinstance(a, str) and a for a in audios):
                    raise _malformed("text-to-speech")
                try:
                    parts.extend(base64.b64decode(a, validate=True) for a in audios)
                except (binascii.Error, ValueError) as exc:
                    raise _malformed("text-to-speech") from exc
            try:
                audio = join_wavs(parts)
            except Exception as exc:  # wave.Error / EOFError / ValueError: not WAV after all
                raise _malformed("text-to-speech") from exc
            return SpeechAudio(audio=audio, mime="audio/wav")

    # ------------------------------------------------------------------ decisions -------

    async def decide(self, state: str, questions: dict[str, Question], *,
                     images: list[tuple[bytes, str]] | None = None) -> dict[str, Decision]:
        """Calibrated classification: ``sarvam-prism`` for text, ``clef`` when images are attached."""
        if not questions:
            raise AIError("At least one question is required.", retryable=False, code="invalid_request_error")
        model = MODEL_DECIDE_VISION if images else MODEL_DECIDE_TEXT
        wire = {qid: _question_payload(qid, q, model) for qid, q in questions.items()}
        uris = [_data_uri(data, mime) for data, mime in images or []]
        async with self._track("decide", model) as meter:
            meter.images = len(uris)
            answers = await self._decide(meter, model, state, wire, uris)
            return {qid: _decision(qid, questions[qid], answers.get(qid)) for qid in questions}

    async def _decide(self, meter: _Meter, model: str, state: str, wire: dict[str, dict[str, Any]],
                      uris: list[str]) -> dict[str, Any]:
        payload: dict[str, Any] = {"model": model, "state": state, "questions": wire}
        if uris:
            payload["images"] = uris  # top-level sibling of `state`; base64 data URIs only (clef)
        try:
            response = await self._send(meter, "decide", "POST", "/v2/systemone", service="v2", budget="decide",
                                        json=payload)
        except AIError as exc:
            # 503 model_overloaded = the 60 s budget ran out. The contract's advice: split the
            # questions across requests before retrying.
            if exc.status == 503 and len(wire) > 1 and self._breakers["decide"].state == "closed":
                ids = list(wire)
                half = len(ids) // 2
                first = await self._decide(meter, model, state, {i: wire[i] for i in ids[:half]}, uris)
                second = await self._decide(meter, model, state, {i: wire[i] for i in ids[half:]}, uris)
                return {**first, **second}
            raise
        body = self._json(response, "decision")
        answers = body.get("answers")
        if not isinstance(answers, dict):
            raise _malformed("decision")
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        meter.input_tokens += _int(usage.get("input_tokens"))
        meter.output_tokens += _int(usage.get("output_tokens"))
        return answers

    # ------------------------------------------------------------------ embeddings ------

    async def embed(self, texts: list[str], *, kind: Literal["query", "document"]) -> list[list[float]]:
        """768-dimension unit vectors from ``embeddinggemma-2``. Task prefixes are added here."""
        if kind not in ("query", "document"):
            raise AIError("Embedding kind must be 'query' or 'document'.", retryable=False, code="invalid_request_error")
        if not texts:
            return []
        prefix = QUERY_PREFIX if kind == "query" else DOCUMENT_PREFIX
        prepared = [prefix + _clip_for_embedding(t) for t in texts]
        out: list[list[float]] = []
        async with self._track("embed", MODEL_EMBED) as meter:
            for start in range(0, len(prepared), EMBED_BATCH):
                batch = prepared[start:start + EMBED_BATCH]
                response = await self._send(meter, "embed", "POST", "/v2/embeddings", service="v2", budget="embed",
                                            json={"model": MODEL_EMBED, "input": batch, "encoding_format": "float"})
                body = self._json(response, "embeddings")
                rows = body.get("data")
                if not isinstance(rows, list) or len(rows) != len(batch):
                    raise _malformed("embeddings")
                vectors: list[list[float] | None] = [None] * len(batch)
                for position, row in enumerate(rows):
                    if not isinstance(row, dict):
                        raise _malformed("embeddings")
                    index = row.get("index", position)
                    vector = row.get("embedding")
                    if (not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(batch)
                            or vectors[index] is not None or not isinstance(vector, list)
                            or len(vector) != EMBEDDING_DIM
                            or not all(isinstance(x, int | float) and not isinstance(x, bool) for x in vector)):
                        raise _malformed("embeddings")
                    vectors[index] = [float(x) for x in vector]
                out.extend(v for v in vectors if v is not None)
                usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
                meter.input_tokens += _int(usage.get("prompt_tokens"))
            if len(out) != len(texts):
                raise _malformed("embeddings")
        return out

    # ------------------------------------------------------------------ chat ------------

    async def chat(self, messages: list[ChatMessage], *, json_schema: dict[str, Any] | None = None,
                   max_tokens: int = 2048, temperature: float = 0.0, conversational: bool = False,
                   reasoning: Literal["none", "low", "medium", "high"] = "none") -> ChatResult:
        """Chat completion on the workspace's chosen model (``sarvam-105b`` unless changed).

        ``max_tokens``, ``temperature`` and the reasoning setting are always sent: the docs
        disagree about every one of those defaults. Reasoning is OFF unless asked for, because
        reasoning tokens are spent from ``max_tokens`` and can starve a short JSON answer.
        With ``json_schema`` the reply is parsed and validated into ``ChatResult.parsed``;
        anything unparseable raises a non-retryable ``AIError``.
        """
        if not messages:
            raise AIError("At least one message is required.", retryable=False, code="invalid_request_error")
        model = MODEL_CHAT_CONVERSATIONS if conversational else models.chosen()
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": m.role, "content": m.content} for m in messages],
            "max_tokens": max(1, int(max_tokens)),
            "temperature": min(2.0, max(0.0, float(temperature))),
            "stream": False,
            "n": 1,
        }
        if json_schema is not None:
            name = _SCHEMA_NAME.sub("_", str(json_schema.get("title") or "koshai_output"))[:64] or "koshai_output"
            payload["response_format"] = {"type": "json_schema",
                                          "json_schema": {"name": name, "schema": json_schema, "strict": True}}
        async with self._track("chat", model) as meter:
            body = await self._chat_request(meter, payload, reasoning=reasoning)
            usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
            meter.input_tokens = _int(usage.get("prompt_tokens"))
            meter.output_tokens = _int(usage.get("completion_tokens"))
            details = usage.get("completion_tokens_details")
            meter.reasoning_tokens = _int(details.get("reasoning_tokens")) if isinstance(details, dict) else 0
            cached = usage.get("prompt_tokens_details")  # null on a cache miss
            meter.cached_tokens = _int(cached.get("cached_tokens")) if isinstance(cached, dict) else 0
            meter.request_id = _text(body.get("id"))

            choices = body.get("choices")
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise _malformed("chat")
            choice = choices[0]
            message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
            finish = choice.get("finish_reason")
            if _text(message.get("refusal")):
                raise AIError("The model declined to answer.", retryable=False, code="refusal")
            if finish == "content_filter":
                raise AIError("The model's answer was withheld by a content filter.", retryable=False, code="content_filter")
            content = message.get("content")
            text = content.strip() if isinstance(content, str) else ""
            if not text:
                if finish == "length":
                    raise AIError("The model ran out of output budget before answering (raise max_tokens).",
                                  retryable=False, code="output_truncated")
                raise AIError("The model returned no content.", retryable=False, code="empty_output")
            parsed: Any = None
            if json_schema is not None:
                if finish == "length":
                    raise AIError("The model's JSON answer was cut off (raise max_tokens).", retryable=False,
                                  code="output_truncated")
                parsed = _parse_structured(text, json_schema)
            return ChatResult(text=text, parsed=parsed, input_tokens=meter.input_tokens,
                              output_tokens=meter.output_tokens, model=_text(body.get("model")) or model)

    async def _chat_request(self, meter: _Meter, payload: dict[str, Any], *,
                            reasoning: str) -> dict[str, Any]:
        """POST the completion. Handles the documented ambiguity about switching reasoning off.

        The model catalogue says ``reasoning_effort: "none"``; the guides say ``null``. We send
        "none" and, if the API rejects that parameter, retry once with ``null`` and remember
        which spelling worked. For models with reasoning already off nothing is sent.
        """
        if models.CHAT_MODELS[payload["model"]].reasoning_off != "omit":
            payload["reasoning_effort"] = self._reasoning_off if reasoning == "none" else reasoning
        try:
            response = await self._send(meter, "chat", "POST", "/v2/chat/completions", service="v2", budget="chat",
                                        policy="chat", json=payload)
        except AIError as exc:
            rejected_none = (exc.status in (400, 422) and "reasoning" in str(exc).lower()
                             and payload.get("reasoning_effort") == "none")
            if not rejected_none:
                raise
            self._reasoning_off = None
            payload["reasoning_effort"] = None
            response = await self._send(meter, "chat", "POST", "/v2/chat/completions", service="v2", budget="chat",
                                        policy="chat", json=payload)
        return self._json(response, "chat")

    # ------------------------------------------------------------------ documents -------

    async def parse_document(self, data: bytes, *, mime: str, filename: str, language: str = "en-IN",
                             content_type: Literal["printed", "handwritten", "mixed"] = "printed") -> ParsedDocument:
        """OCR a document into Markdown-ish text (Document AI Parse, ``sarvam-vision-v1``, ≤ 20 pages)."""
        # NB: the form field is `language` (`language_code` is silently ignored) and `content_type`
        # here is the kind of text, not a MIME type. `output_format` must be 'md', never 'markdown'.
        fields = {"language": language, "output_format": "md", "content_type": content_type, "model": MODEL_DOCUMENT}
        async with self._track("parse_document", MODEL_DOCUMENT) as meter:
            results = await self._document_job(meter, "parse", data, mime, filename, fields)
            documents = results.get("documents")
            if not isinstance(documents, list):
                raise _malformed("document parse")
            blocks: list[tuple[int, int, int, str]] = []
            pages = 0
            for doc_index, document in enumerate(documents):
                if not isinstance(document, dict):
                    continue
                for page in document.get("pages") or []:
                    if not isinstance(page, dict):
                        continue
                    pages += 1
                    page_num = _int(page.get("page_num")) or pages
                    for order, block in enumerate(page.get("blocks") or []):
                        if not isinstance(block, dict) or not isinstance(block.get("text"), str):
                            continue
                        text = block["text"].strip()
                        if not text:
                            continue
                        if block.get("layout_tag") == "section-title":
                            text = f"## {text}"
                        blocks.append((doc_index, page_num, _int(block.get("reading_order")) or order + 1, text))
            blocks.sort(key=lambda b: (b[0], b[1], b[2]))
            meter.pages = meter.pages or pages
            return ParsedDocument(markdown="\n\n".join(b[3] for b in blocks), pages=max(1, meter.pages))

    async def extract_document(self, data: bytes, *, mime: str, filename: str, schema: dict[str, Any],
                               language: str = "en-IN", instructions: str | None = None,
                               mode: Literal["basic", "advanced"] = "basic") -> ExtractionResult:
        """Schema-guided extraction (Document AI Extract). Returns the fields plus per-field confidence."""
        problems = schema_check.check_extraction_schema(schema)
        if problems:
            raise AIError("Invalid extraction schema: " + "; ".join(problems[:3]), retryable=False, code="invalid_schema")
        fields = {
            "schema": json.dumps(schema, ensure_ascii=False),  # a JSON *string*, not an object
            "language": language, "mode": mode, "output_format": "json", "model": MODEL_DOCUMENT,
        }
        if instructions:
            fields["instructions"] = instructions[:8000]
        async with self._track("extract_document", MODEL_DOCUMENT) as meter:
            results = await self._document_job(meter, "extract", data, mime, filename, fields)
            result = results.get("result")
            if not isinstance(result, dict):
                raise _malformed("document extraction")
            annotations = results.get("annotations") if isinstance(results.get("annotations"), dict) else {}
            return ExtractionResult(result, annotations=annotations, pages=meter.pages,
                                    status=str(results.get("status") or "completed"),
                                    job_id=_text(results.get("job_id")))

    async def _document_job(self, meter: _Meter, kind: Literal["parse", "extract"], data: bytes, mime: str,
                            filename: str, fields: dict[str, str]) -> dict[str, Any]:
        """submit (creates and starts the job) -> poll status with back-off -> fetch results.

        One overall deadline covers the whole flow; hitting it raises a retryable ``AIError``.
        """
        content_type = (mime or "").split(";")[0].strip().lower()
        if not data:
            raise AIError("The document is empty.", retryable=False, code="INPUT_INVALID")
        if content_type not in DOC_INPUT_TYPES:
            raise AIError(f"Document AI does not accept {content_type or 'this file type'} (use PDF, JPEG, PNG or TIFF).",
                          retryable=False, code="INPUT_TYPE_UNSUPPORTED")
        deadline = self._clock() + self.document_deadline_seconds
        safe_name = re.sub(r"[^A-Za-z0-9._ -]+", "_", (filename or "document").replace("\\", "/").split("/")[-1])[:120]
        response = await self._send(
            meter, "document", "POST", f"/doc-ai/v1/job/{kind}", service="docai", budget="document_submit",
            # The same key on every retry of this submission: a retried POST can never start a second job.
            headers={"Idempotency-Key": uuid.uuid4().hex},
            files={"file": (safe_name or "document", data, content_type)}, data=fields)
        job_id = _text(self._json(response, "document job").get("job_id"))
        if not job_id or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", job_id):
            raise _malformed("document job")
        meter.request_id = job_id

        delay = 1.0
        while True:
            response = await self._send(meter, "document", "GET", f"/doc-ai/v1/job/{job_id}/status", service="docai",
                                        budget="document_poll", policy="document_poll")
            status_body = self._json(response, "document status")
            state = str(status_body.get("status") or "").lower()
            if state in DOC_TERMINAL:
                usage = status_body.get("usage") if isinstance(status_body.get("usage"), dict) else {}
                meter.pages = _int(usage.get("pages_processed")) or _int(usage.get("pages_total"))
                if state in ("failed", "rejected"):
                    raise _document_failure(status_body, state)
                response = await self._send(meter, "document", "GET", f"/doc-ai/v1/job/{job_id}/results",
                                            service="docai", budget="document_results", policy="document_poll",
                                            accept=frozenset({409}), params={"format": "json"})
                if response.status_code != 409:
                    results = _decode_results(response)
                    final = str(results.get("status") or state).lower()
                    if final in ("failed", "rejected"):
                        raise _document_failure(results, final)
                    usage = results.get("usage") if isinstance(results.get("usage"), dict) else {}
                    meter.pages = _int(usage.get("pages_processed")) or _int(usage.get("pages_total")) or meter.pages
                    return results
                # 409 RESULTS_NOT_READY although status said terminal: the two views are briefly out of
                # step. Keep polling under the same deadline.
            if self._clock() + delay > deadline:
                raise AIError("Reading the document is taking too long. It was not processed; try again shortly.",
                              retryable=True, code="document_timeout")
            await self._sleep(delay)
            delay = min(delay * 1.5, 5.0)

    # ------------------------------------------------------------------ health ----------

    async def health(self) -> dict[str, Any]:
        """Reachability and model catalogue (public ``GET /v2/models``; sends no key). Never raises."""
        report: dict[str, Any] = {
            "provider": self.provider, "available": self.available, "reachable": False,
            "models": dict.fromkeys(EXPECTED_CATALOG_MODELS, False), "missing": list(EXPECTED_CATALOG_MODELS),
            "breakers": {name: b.snapshot() for name, b in self._breakers.items()},
            "note": "Speech (saaras, bulbul) and Document AI models are not listed by /v2/models.",
        }
        if self._spend is not None and self._spend.off:
            report["error"] = "switched_off"
            return report
        started = self._clock()
        try:
            response = await self._http().get("/v2/models", timeout=self._timeouts["health"])
            report["latency_ms"] = int((self._clock() - started) * 1000)
            if not response.is_success:
                report["error"] = f"http_{response.status_code}"
                return report
            live = _model_ids(response.json())
        except (httpx.HTTPError, ValueError) as exc:
            report["error"] = type(exc).__name__
            return report
        report["reachable"] = True
        report["models"] = {m: m in live for m in EXPECTED_CATALOG_MODELS}
        report["missing"] = [m for m in EXPECTED_CATALOG_MODELS if m not in live]
        return report


# ------------------------------------------------------------------------- helpers ------


def _split_for_speech(text: str) -> list[str]:
    """Bulbul accepts 2,500 characters per request: split longer text at sentence boundaries."""
    if len(text) <= MAX_TTS_CHARS:
        return [text]
    chunks: list[str] = []
    current = ""
    for part in _SENTENCE_END.split(text):
        sentence = part
        while len(sentence) > MAX_TTS_CHARS:  # a single enormous "sentence": hard split on a space
            cut = sentence.rfind(" ", 0, MAX_TTS_CHARS)
            cut = cut if cut > 0 else MAX_TTS_CHARS
            if current:
                chunks.append(current)
                current = ""
            chunks.append(sentence[:cut].strip())
            sentence = sentence[cut:].strip()
        if len(current) + len(sentence) + 1 > MAX_TTS_CHARS:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return [c for c in chunks if c]


def _clip_for_embedding(text: str) -> str:
    words = text.split()
    clipped = " ".join(words[:EMBED_MAX_WORDS]) if len(words) > EMBED_MAX_WORDS else text.strip()
    return clipped[:EMBED_MAX_CHARS]


def _question_payload(qid: str, q: Question, model: str) -> dict[str, Any]:
    """Only ``type``, ``instructions`` and ``criteria`` are accepted per question (anything else is a 422)."""
    clef = model == MODEL_DECIDE_VISION
    instructions = (q.instructions or "").strip()
    if q.type == "noul":
        if not instructions:
            raise AIError(f"Question '{qid}' needs instructions.", retryable=False, code="invalid_request_error")
        return {"type": "noul", "instructions": instructions}
    if q.type == "choice":
        options = q.options or {}
        if not (1 if clef else 2) <= len(options) <= 255:
            raise AIError(f"Question '{qid}' needs between {1 if clef else 2} and 255 options.", retryable=False,
                          code="invalid_request_error")
        body: dict[str, Any] = {"type": "choice", "criteria": {str(k): (v or None) for k, v in options.items()}}
    elif q.type == "score":
        levels = list(q.levels or [])
        if not (1 if clef else 2) <= len(levels) <= 10:
            raise AIError(f"Question '{qid}' needs between {1 if clef else 2} and 10 levels.", retryable=False,
                          code="invalid_request_error")
        body = {"type": "score", "criteria": levels}  # an ARRAY, lowest level first
    else:
        raise AIError(f"Question '{qid}' has an unknown type.", retryable=False, code="invalid_request_error")
    if instructions:
        body["instructions"] = instructions
    elif clef:
        raise AIError(f"Question '{qid}' needs instructions (clef does not use the question id).", retryable=False,
                      code="invalid_request_error")
    return body


def _data_uri(data: bytes, mime: str) -> str:
    kind = (mime or "").split(";")[0].strip().lower()
    if kind not in IMAGE_TYPES or not data:
        raise AIError("Images must be JPEG, PNG or WebP.", retryable=False, code="invalid_request_error")
    return f"data:{kind};base64,{base64.b64encode(data).decode('ascii')}"


def _probability(value: Any) -> float | None:
    number = _number(value)
    if number is None or math.isnan(number):
        return None
    return min(1.0, max(0.0, number))


def _decision(qid: str, question: Question, answer: Any) -> Decision:
    if not isinstance(answer, dict):
        raise _malformed(f"decision ('{qid}' missing)")
    if question.type == "noul":
        yes = _probability(answer.get("noul"))
        if yes is None:
            raise _malformed("decision")
        return Decision("noul", "true" if yes >= 0.5 else "false", max(yes, 1.0 - yes), {"true": yes, "false": 1.0 - yes})
    raw = answer.get("probabilities")
    if not isinstance(raw, dict) or not raw:
        raise _malformed("decision")
    probabilities = {str(k): p for k, v in raw.items() if (p := _probability(v)) is not None}
    if question.type == "choice":
        top = answer.get("choice")
        valid = set((question.options or {}).keys())
        if not isinstance(top, str) or top not in probabilities or top not in valid:
            raise _malformed("decision")
        # Threshold on the PROBABILITY of the top option — the response's `confidence` is a
        # normalised margin, not a probability, and is deliberately not exposed.
        return Decision("choice", top, probabilities[top], probabilities)
    score = _number(answer.get("score"))
    if score is None or not probabilities:
        raise _malformed("decision")
    top = max(probabilities, key=lambda k: (probabilities[k], -int(k) if k.isdigit() else 0))
    return Decision("score", top, probabilities[top], probabilities, score=score)


def _strip_fence(text: str) -> str:
    match = re.fullmatch(r"\s*```(?:json|JSON)?\s*\n?(.*?)\n?\s*```\s*", text, re.DOTALL)
    return match.group(1) if match else text


def _parse_structured(text: str, json_schema: dict[str, Any]) -> Any:
    try:
        parsed = json.loads(_strip_fence(text))
    except ValueError as exc:
        raise AIError("The model did not return valid JSON.", retryable=False, code="invalid_json") from exc
    problems = schema_check.validate(parsed, json_schema)
    if problems:
        raise AIError("The model's JSON did not match the requested schema: " + "; ".join(problems[:3])[:300],
                      retryable=False, code="schema_mismatch")
    return parsed


def _decode_results(response: httpx.Response) -> dict[str, Any]:
    """Results arrive gzip-compressed; httpx decodes when Content-Encoding says so — cope when it doesn't."""
    raw = response.content
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError) as exc:
            raise _malformed("document results") from exc
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError) as exc:
        raise _malformed("document results") from exc
    if not isinstance(data, dict):
        raise _malformed("document results")
    return data


def _document_failure(body: dict[str, Any], state: str) -> AIError:
    candidates: list[Any] = [body.get("error")]
    candidates += [d.get("error") for d in body.get("documents") or [] if isinstance(d, dict)]
    for error in candidates:
        if isinstance(error, dict):
            code = _text(error.get("code")) or "PROCESSING_FAILED"
            message = _text(error.get("message")) or "the document could not be processed"
            return AIError(f"Document {state} ({code}): {message[:300]}", code=code,
                           retryable=bool(error.get("retryable")) and state != "rejected")
    return AIError(f"The document job was {state}.", retryable=False, code="PROCESSING_FAILED")


def _model_ids(payload: Any) -> set[str]:
    """The catalogue's exact shape is not documented: accept a list, or a list under data/models."""
    items: Any = payload
    if isinstance(payload, dict):
        items = next((payload[k] for k in ("data", "models", "items") if isinstance(payload.get(k), list)), None)
        if items is None:
            return {str(k) for k in payload if isinstance(payload[k], dict)}
    ids: set[str] = set()
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            ids.add(item)
        elif isinstance(item, dict):
            for key in ("id", "model", "name", "model_id"):
                if isinstance(item.get(key), str):
                    ids.add(item[key])
                    break
    return ids
