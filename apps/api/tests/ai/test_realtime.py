"""Realtime STT client against a local WebSocket server that speaks the documented protocol."""

from __future__ import annotations

import base64
import json
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from websockets.asyncio.server import ServerConnection, serve

from koshai.ai.gateway import AIError, AIUnavailable
from koshai.ai.realtime import RealtimeTranscriber, realtime_language
from koshai.ai.sarvam import SarvamGateway
from koshai.ai.usage import collect_usage
from koshai.config import Settings
from tests.ai.conftest import KEY

Handler = Callable[[ServerConnection, dict[str, Any]], Awaitable[None]]


@asynccontextmanager
async def sarvam_ws(handler: Handler):
    """A fake Sarvam realtime endpoint. Yields (base_url, seen) where ``seen`` records the handshake."""
    seen: dict[str, Any] = {"frames": [], "closed_by_client": False}

    async def on_connect(conn: ServerConnection) -> None:
        url = urlsplit(conn.request.path)
        seen["path"] = url.path
        seen["query"] = {k: v[0] for k, v in parse_qs(url.query).items()}
        seen["key_header"] = conn.request.headers.get("Api-Subscription-Key")
        seen["authorization"] = conn.request.headers.get("Authorization")
        await handler(conn, seen)
        try:
            await conn.wait_closed()
            seen["closed_by_client"] = True
        except Exception:  # pragma: no cover
            pass

    async with serve(on_connect, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}", seen


async def _standard_session(conn: ServerConnection, seen: dict[str, Any]) -> None:
    await conn.send(json.dumps({"event": "session.begin", "request_id": "rt_1",
                                "config": {"model": "saaras:v4", "turn_detection": "vad", "sample_rate": 16000}}))
    async for raw in conn:
        frame = json.loads(raw)
        seen["frames"].append(frame)
        if frame["event"] == "audio_input" and len(seen["frames"]) == 1:
            await conn.send(json.dumps({"event": "vad.speech_start", "utterance_idx": 0, "confidence": "0.9"}))
            await conn.send(json.dumps({"event": "transcript.partial", "utterance_idx": 0, "text": "AWS ko", "language": "hi-IN"}))
        if frame["event"] == "end":
            await conn.send(json.dumps({"event": "pong"}))
            await conn.send(json.dumps({"event": "transcript.final", "utterance_idx": "0", "text": " AWS ko 12,500 diye ",
                                        "language": "hi-IN", "language_confidence": "0.98"}))
            await conn.send(json.dumps({"event": "some.future.event", "x": 1}))
            await conn.send(json.dumps({"event": "session.end", "request_id": "rt_1", "total_duration_s": 2.4,
                                        "total_utterances": 1, "audio_duration_s": "1.5"}))
            return  # the server does NOT close the socket: the client must


async def test_connect_url_auth_frames_and_end_of_stream_follow_the_contract():
    async with sarvam_ws(_standard_session) as (base_url, seen):
        reports: list[tuple] = []
        stream = RealtimeTranscriber(api_key=KEY, base_url=base_url, language="unknown", keyterms=["AWS", "HDFC"],
                                     on_finished=lambda *a: reports.append(a))
        events = []
        async with stream:
            await stream.send_audio(b"\x01\x02" * 8000 + b"\x03")  # 16,001 bytes: 0.5 s plus a dangling half-sample
            await stream.send_audio(b"\x04")  # completes the sample
            await stream.finish()
            await stream.finish()  # idempotent
            async for event in stream:
                events.append(event)
        import asyncio
        await asyncio.sleep(0.05)

    assert seen["path"] == "/speech-to-text-realtime/ws"
    assert seen["key_header"] == KEY and seen["authorization"] is None
    assert seen["query"] == {
        "language_code": "auto",  # 'unknown' is the REST spelling; the socket wants 'auto'
        "model": "saaras:v4", "mode": "codemix", "stream_type": "balanced", "endpointing": "vad",
        "encoding": "linear16", "sample_rate": "16000", "keyterms": '["AWS", "HDFC"]'}
    assert KEY not in stream.url

    audio_frames = [f for f in seen["frames"] if f["event"] == "audio_input"]
    assert all(set(f) == {"event", "audio"} for f in audio_frames)
    chunks = [base64.b64decode(f["audio"]) for f in audio_frames]
    assert all(len(c) % 2 == 0 and len(c) <= 6400 for c in chunks)  # whole samples, ≤ 200 ms each
    assert b"".join(chunks) == b"\x01\x02" * 8000 + b"\x03\x04"
    assert seen["frames"][-1] == {"event": "end"} and [f["event"] for f in seen["frames"]].count("end") == 1
    assert seen["closed_by_client"] is True

    assert [e.type for e in events] == ["speech_start", "partial", "final", "end"]
    assert events[1].text == "AWS ko" and events[1].language == "hi-IN"
    final = events[2]
    assert (final.text, final.utterance, final.language_confidence) == ("AWS ko 12,500 diye", 0, 0.98)  # lenient numbers
    assert events[3].audio_seconds == 1.5 and stream.request_id == "rt_1"
    assert reports == [(1.5, True, None, "rt_1")]


async def test_gateway_stream_records_usage_and_maps_odia():
    assert realtime_language("od-IN") == "or-IN" and realtime_language(None) == "auto"
    assert realtime_language("hi-IN") == "hi-IN" and realtime_language("xx-XX") == "auto"
    async with sarvam_ws(_standard_session) as (base_url, seen):
        gateway = SarvamGateway(Settings(env="test", sarvam_api_key=KEY, sarvam_base_url=base_url))
        with collect_usage() as used:
            async with gateway.transcribe_stream(language="od-IN", mode="transcribe") as stream:
                await stream.send_audio(b"\x00\x00" * 1600)
                await stream.finish()
                finals = [e.text async for e in stream if e.type == "final"]
        assert finals == ["AWS ko 12,500 diye"]
        assert seen["query"]["language_code"] == "or-IN" and seen["query"]["mode"] == "transcribe"
        assert "keyterms" not in seen["query"]
        assert len(used) == 1
        assert (used[0].capability, used[0].model, used[0].audio_ms, used[0].ok) == ("transcribe_stream", "saaras:v4", 1500, True)
        assert gateway.breaker("transcribe_stream").state == "closed"


async def test_fatal_error_instead_of_session_begin_raises():
    async def reject(conn: ServerConnection, seen: dict[str, Any]) -> None:
        await conn.send(json.dumps({"event": "error", "code": "invalid_subscription_key", "is_fatal": True,
                                    "message": "Invalid subscription key", "status_code": 401}))
        await conn.close(code=1003, reason="invalid key")

    async with sarvam_ws(reject) as (base_url, _):
        reports: list[tuple] = []
        with pytest.raises(AIError) as exc:
            async with RealtimeTranscriber(api_key="wrong", base_url=base_url, on_finished=lambda *a: reports.append(a)):
                pytest.fail("must not enter")
    assert (exc.value.code, exc.value.status, exc.value.retryable) == ("invalid_subscription_key", 401, False)
    assert "wrong" not in str(exc.value) and reports == [(None, False, "invalid_subscription_key", None)]


async def test_non_fatal_errors_are_events_and_fatal_ones_raise_mid_stream():
    async def session(conn: ServerConnection, seen: dict[str, Any]) -> None:
        await conn.send(json.dumps({"event": "session.begin", "request_id": "rt_2"}))
        await conn.recv()
        await conn.send(json.dumps({"event": "error", "code": "chunk_too_large", "is_fatal": False, "message": "frame over cap"}))
        await conn.send(json.dumps({"event": "error", "code": "inactivity_timeout", "is_fatal": True,
                                    "message": "no audio", "status_code": "408"}))
        await conn.close(code=1008)

    async with sarvam_ws(session) as (base_url, _):
        events = []
        with pytest.raises(AIError) as exc:
            async with RealtimeTranscriber(api_key=KEY, base_url=base_url) as stream:
                await stream.send_audio(b"\x00\x00" * 160)
                async for event in stream:
                    events.append(event)
    assert [(e.type, e.code, e.fatal) for e in events] == [("error", "chunk_too_large", False)]
    assert exc.value.code == "inactivity_timeout" and exc.value.retryable and exc.value.status == 408


async def test_unexpected_close_and_silence_become_retryable_errors():
    async def drop(conn: ServerConnection, seen: dict[str, Any]) -> None:
        await conn.send(json.dumps({"event": "session.begin", "request_id": "rt_3"}))
        await conn.close(code=1011, reason="internal error")

    async with sarvam_ws(drop) as (base_url, _):
        with pytest.raises(AIError) as exc:
            async with RealtimeTranscriber(api_key=KEY, base_url=base_url) as stream:
                async for _ in stream:
                    pass
    assert exc.value.code == "closed_1011" and exc.value.retryable

    async def silent(conn: ServerConnection, seen: dict[str, Any]) -> None:
        await conn.send(json.dumps({"event": "session.begin", "request_id": "rt_4"}))
        async for _ in conn:
            pass  # never answers the end-of-stream

    async with sarvam_ws(silent) as (base_url, _):
        with pytest.raises(AIError) as exc:
            async with RealtimeTranscriber(api_key=KEY, base_url=base_url, finish_timeout=0.2) as stream:
                await stream.finish()
                async for _ in stream:
                    pass
    assert exc.value.code == "timeout" and exc.value.retryable


async def test_unreachable_endpoint_and_bad_parameters():
    with pytest.raises(AIError) as exc:
        async with RealtimeTranscriber(api_key=KEY, base_url="http://127.0.0.1:9", open_timeout=1.0):
            pass
    assert exc.value.code == "network_error" and exc.value.retryable
    with pytest.raises(AIError):
        RealtimeTranscriber(api_key=KEY, sample_rate=44_100)  # only 8 kHz / 16 kHz exist; anything else closes 4000
    with pytest.raises(AIError):
        RealtimeTranscriber(api_key=KEY, mode="summarise")
    with pytest.raises(AIError) as exc:
        async with RealtimeTranscriber(api_key=""):
            pass
    assert exc.value.code == "not_configured"


async def test_stream_breaker_opens_after_repeated_upstream_failures():
    async def broken(conn: ServerConnection, seen: dict[str, Any]) -> None:
        await conn.close(code=1011)

    async with sarvam_ws(broken) as (base_url, _):
        gateway = SarvamGateway(Settings(env="test", sarvam_api_key=KEY, sarvam_base_url=base_url), breaker_threshold=2)
        for _ in range(2):
            with pytest.raises(AIError):
                async with gateway.transcribe_stream():
                    pass
        with pytest.raises(AIUnavailable) as exc:
            async with gateway.transcribe_stream():
                pass
        assert exc.value.code == "circuit_open"
