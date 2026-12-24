"""Error mapping (three body shapes), retries with back-off, Retry-After and the circuit breaker."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import AIError, AIUnavailable, ChatMessage, Question
from koshai.ai.resilience import CircuitBreaker, RetryPolicy, parse_retry_after
from koshai.ai.sarvam import parse_error
from koshai.ai.usage import collect_usage

Q = {"q": Question("noul", "Is it?")}
OK = {"model": "sarvam-prism", "answers": {"q": {"type": "noul", "noul": 0.9}}, "usage": {"input_tokens": 5, "output_tokens": 0}}
WAV = pcm16_to_wav(b"\x00\x00" * 1600)
PDF = b"%PDF-1.7 fake"


# --- the three error-body shapes ----------------------------------------------------------------


def test_speech_error_shape():
    err = parse_error("speech", 400, httpx.Headers(), b'{"error": {"request_id": "req_1", "message": "Unsupported audio", "code": "invalid_request_error"}}')
    assert (err.status, err.code, err.retryable, err.request_id) == (400, "invalid_request_error", False, "req_1")
    assert "Unsupported audio" in str(err)


def test_v2_error_shape_with_all_fields_optional():
    err = parse_error("v2", 422, httpx.Headers(), b'{"error": {"message": "bad key", "code": "unprocessable_entity_error", "param": "questions.urgent.noul.instruction"}}')
    assert (err.status, err.code, err.retryable) == (422, "unprocessable_entity_error", False)
    bare = parse_error("v2", 502, httpx.Headers(), b'{"error": {}}')
    assert (bare.code, bare.retryable) == ("model_call_failed", True)
    untyped = parse_error("v2", 503, httpx.Headers(), b'"anything at all"')  # reference types these bodies as `any`
    assert (untyped.code, untyped.retryable) == ("model_overloaded", True)


def test_document_ai_flat_problem_shape_and_its_variants():
    flat = parse_error("docai", 409, httpx.Headers(), b'{"type": "about:blank", "title": "Conflict", "status": 409, "code": "RESULTS_NOT_READY", "message": "Job is running", "job_status": "running", "retryable": true, "error": true}')
    assert (flat.status, flat.code, flat.retryable) == (409, "RESULTS_NOT_READY", False)
    assert "Job is running" in str(flat)
    billing = parse_error("docai", 402, httpx.Headers(), b'{"error": {"code": "insufficient_quota_error", "message": "No credits available.", "request_id": "r9"}}')
    assert (billing.code, billing.retryable, billing.request_id) == ("insufficient_quota_error", False, "r9")
    unauthorised = parse_error("docai", 401, httpx.Headers(), b'{"title": "Unauthorized", "status": 401}')
    assert (unauthorised.status, unauthorised.code, unauthorised.retryable) == (401, "authentication_error", False)
    validation = parse_error("docai", 400, httpx.Headers(), b'{"errors": [{"location": "body.schema", "message": "schema is required", "value": null}]}')
    assert "schema is required" in str(validation)
    too_big = parse_error("docai", 413, httpx.Headers(), b"<html>Request Entity Too Large</html>")  # no JSON body at all
    assert (too_big.status, too_big.code, too_big.retryable) == (413, "payload_too_large", False)
    not_retryable = parse_error("docai", 503, httpx.Headers(), b'{"code": "SERVICE_UNAVAILABLE", "retryable": false}')
    assert not_retryable.retryable is False
    throttled = parse_error("docai", 429, httpx.Headers({"Retry-After": "7"}), b'{"code": "RATE_LIMITED", "retryable": true}')
    assert throttled.retryable and throttled.retry_after == 7.0


@pytest.mark.parametrize(("status", "body", "code", "retryable"), [
    (402, {"error": {"code": "insufficient_quota_error", "message": "No credits available."}}, "insufficient_quota_error", False),
    (403, {"error": {"code": "invalid_api_key_error", "message": "Invalid API key"}}, "invalid_api_key_error", False),
    (404, {"error": {"code": "not_found_error", "message": "unknown model"}}, "not_found_error", False),
    (429, {"error": {"code": "rate_limit_exceeded_error"}}, "rate_limit_exceeded_error", True),
    (429, {"error": {"code": "model_rate_limit_exceeded_error"}}, "model_rate_limit_exceeded_error", True),
    (429, {"error": {"code": "seat_budget_exhausted_error", "spend_limits": {"monthly": 100}}}, "seat_budget_exhausted_error", False),
    (429, {"error": {"spend_limits": {"monthly": 100}}}, "rate_limit_exceeded_error", False),  # code missing, limits present
    (500, {"error": {"code": "internal_server_error"}}, "internal_server_error", True),
    (502, {"error": {"code": "model_call_failed"}}, "model_call_failed", True),
    (503, {"error": {"code": "model_overloaded"}}, "model_overloaded", True),
])
async def test_each_error_class_maps_to_code_and_retryability(gw, api, fake_time, status, body, code, retryable):
    route = api.post("/v2/systemone").respond(status, json=body)
    with collect_usage() as used, pytest.raises(AIError) as exc:
        await gw.decide("s", Q)
    assert (exc.value.status, exc.value.code, exc.value.retryable) == (status, code, retryable)
    assert route.call_count == (3 if retryable else 1)  # 402 and seat-budget errors are never retried
    assert used[0].ok is False and used[0].error_code == code and used[0].attempts == route.call_count


# --- retries ---------------------------------------------------------------------------------


async def test_retries_use_exponential_backoff_and_then_succeed(gw, api, fake_time):
    route = api.post("/v2/systemone").mock(side_effect=[
        httpx.Response(500, json={"error": {"code": "internal_server_error"}}),
        httpx.Response(503, json={"error": {"code": "model_overloaded"}}),
        httpx.Response(200, json=OK)])
    with collect_usage() as used:
        out = await gw.decide("s", {"q": Q["q"]})
    assert out["q"].top == "true" and route.call_count == 3
    assert fake_time.sleeps == [0.5, 1.0]  # base 0.5 s doubling; rng=1.0 pins the jitter to its ceiling
    assert used[0].attempts == 3 and used[0].ok
    assert gw.breaker("decide").state == "closed"


def test_backoff_is_jittered_and_capped():
    policy = RetryPolicy(max_attempts=5, base_delay=0.5, max_delay=4.0)
    assert [policy.delay(n, rng=lambda: 1.0) for n in (1, 2, 3, 4, 5)] == [0.5, 1.0, 2.0, 4.0, 4.0]
    assert [policy.delay(n, rng=lambda: 0.0) for n in (1, 2, 3)] == [0.25, 0.5, 1.0]  # never below half the ceiling
    assert policy.delay(1, retry_after=6.0, rng=lambda: 0.0) == 6.0  # the server's wish wins when it is longer


async def test_retry_after_seconds_is_honoured(gw, api, fake_time):
    api.post("/v2/systemone").mock(side_effect=[
        httpx.Response(429, headers={"Retry-After": "4"}, json={"error": {"code": "rate_limit_exceeded_error"}}),
        httpx.Response(200, json=OK)])
    await gw.decide("s", Q)
    assert fake_time.sleeps == [4.0]


async def test_a_retry_after_longer_than_we_are_willing_to_wait_is_surfaced_at_once(gw, api, fake_time):
    route = api.post("/v2/systemone").respond(429, headers={"Retry-After": "600"},
                                              json={"error": {"code": "rate_limit_exceeded_error"}})
    with pytest.raises(AIError) as exc:
        await gw.decide("s", Q)
    assert route.call_count == 1 and fake_time.sleeps == []
    assert exc.value.retryable and exc.value.retry_after == 600.0


def test_retry_after_parsing():
    now = datetime(2026, 12, 23, 10, 0, 0, tzinfo=UTC)
    assert parse_retry_after("12") == 12.0 and parse_retry_after(" 1.5 ") == 1.5
    assert parse_retry_after(format_datetime(now + timedelta(seconds=90), usegmt=True), now=now) == 90.0
    assert parse_retry_after(format_datetime(now - timedelta(seconds=90), usegmt=True), now=now) == 0.0
    assert parse_retry_after("-3") == 0.0 and parse_retry_after("nan") == 0.0
    assert parse_retry_after(None) is None and parse_retry_after("soon") is None and parse_retry_after("") is None


async def test_timeouts_and_network_errors_are_retried_then_reported(gw, api, fake_time):
    route = api.post("/speech-to-text").mock(side_effect=[httpx.ReadTimeout("slow"), httpx.ConnectError("refused"),
                                                           httpx.ReadTimeout("slow")])
    with pytest.raises(AIError) as exc:
        await gw.transcribe(WAV, mime="audio/wav")
    assert route.call_count == 3 and exc.value.retryable and exc.value.code == "timeout" and exc.value.status is None
    assert "slow" not in str(exc.value)


async def test_validation_errors_are_not_retried(gw, api, fake_time):
    route = api.post("/speech-to-text").respond(400, json={"error": {"request_id": "r", "message": "Audio too long", "code": "invalid_request_error"}})
    with pytest.raises(AIError) as exc:
        await gw.transcribe(WAV, mime="audio/wav")  # STT reports validation problems as 400, not 422
    assert route.call_count == 1 and not exc.value.retryable and fake_time.sleeps == []
    busy = api.post("/text-to-speech").mock(side_effect=[
        httpx.Response(429, json={"error": {"code": "rate_limit_exceeded_error", "message": "busy", "request_id": None}}),
        httpx.Response(200, json={"request_id": "x", "audios": [__import__("base64").b64encode(WAV).decode()]})])
    assert (await gw.speak("hello")).audio[:4] == b"RIFF" and busy.call_count == 2


async def test_chat_gets_fewer_attempts_because_it_is_expensive(gw, api, fake_time):
    route = api.post("/v2/chat/completions").respond(503, json={"error": {"code": "model_overloaded"}})
    with pytest.raises(AIError):
        await gw.chat([ChatMessage("user", "x")])
    assert route.call_count == 2 and fake_time.sleeps == [1.0]


# --- circuit breaker -----------------------------------------------------------------------------


async def test_breaker_opens_after_consecutive_failures_and_fails_fast(gw, api, fake_time):
    route = api.post("/v2/systemone").respond(500, json={"error": {"code": "internal_server_error"}})
    for _ in range(3):  # threshold is 3 in this fixture; each logical call burns its 3 attempts
        with pytest.raises(AIError) as exc:
            await gw.decide("s", Q)
        assert not isinstance(exc.value, AIUnavailable)
    assert route.call_count == 9 and gw.breaker("decide").state == "open"

    with pytest.raises(AIUnavailable) as unavailable:
        await gw.decide("s", Q)
    assert unavailable.value.code == "circuit_open" and unavailable.value.retryable
    assert route.call_count == 9  # nothing was sent
    # Breakers are per capability: speech is unaffected by a broken decisions endpoint.
    api.post("/speech-to-text").respond(200, json={"request_id": "r", "transcript": "ok", "language_code": "en-IN"})
    assert (await gw.transcribe(WAV, mime="audio/wav")).text == "ok"


async def test_breaker_half_opens_after_the_cooldown_and_closes_on_success(gw, api, fake_time):
    failing = api.post("/v2/systemone").respond(503, json={"error": {"code": "model_overloaded"}})
    for _ in range(3):
        with pytest.raises(AIError):
            await gw.decide("s", Q)
    assert gw.breaker("decide").state == "open"
    fake_time.now += 29
    with pytest.raises(AIUnavailable):
        await gw.decide("s", Q)
    fake_time.now += 2
    assert gw.breaker("decide").state == "half_open"

    # The probe fails: straight back to open for a full cool-down.
    before = failing.call_count
    with pytest.raises(AIError) as exc:
        await gw.decide("s", Q)
    assert not isinstance(exc.value, AIUnavailable) and failing.call_count == before + 3
    assert gw.breaker("decide").state == "open"
    with pytest.raises(AIUnavailable):
        await gw.decide("s", Q)

    fake_time.now += 31
    api.post("/v2/systemone").respond(200, json=OK)
    assert (await gw.decide("s", Q))["q"].top == "true"  # the probe succeeds
    assert gw.breaker("decide").state == "closed"
    assert (await gw.decide("s", Q))["q"].top == "true"


async def test_client_errors_do_not_open_the_breaker(gw, api):
    api.post("/v2/systemone").respond(422, json={"error": {"code": "unprocessable_entity_error", "message": "bad"}})
    for _ in range(10):
        with pytest.raises(AIError):
            await gw.decide("s", Q)
    assert gw.breaker("decide").state == "closed"  # a 4xx proves the service is up
    api.post("/v2/systemone").respond(402, json={"error": {"code": "insufficient_quota_error"}})
    for _ in range(10):
        with pytest.raises(AIError) as exc:
            await gw.decide("s", Q)
        assert exc.value.status == 402
    assert gw.breaker("decide").state == "closed"


def test_breaker_allows_exactly_one_probe_when_half_open():
    now = [0.0]
    breaker = CircuitBreaker("x", failure_threshold=2, cooldown_seconds=10, clock=lambda: now[0])
    breaker.record_failure()
    breaker.record_success()  # a success in between resets the count: failures must be consecutive
    breaker.record_failure()
    assert breaker.state == "closed"
    breaker.record_failure()
    assert breaker.state == "open"
    now[0] = 10.0
    breaker.before_call()  # the probe
    with pytest.raises(AIUnavailable):
        breaker.before_call()  # a concurrent caller must not pile on
    breaker.release_probe()
    breaker.before_call()
    breaker.record_success()
    assert breaker.state == "closed" and breaker.snapshot() == {"state": "closed", "consecutive_failures": 0}
