"""Sarvam Dictate: a clip answers at once, a longer recording is a job that is paid once and then deleted."""

from __future__ import annotations

import json

import httpx
import pytest

from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import AIError
from koshai.ai.spend import cost_micro
from koshai.ai.usage import collect_usage
from tests.ai.conftest import KEY, field, multipart

WAV = pcm16_to_wav(b"\x00\x00" * 1600)
RESULT = {"text": "Paid ₹500 to Ramesh.", "transcript": "um paid 500 to Ramesh", "language_code": "en-IN",
          "output": {"text": '{"entries": []}', "degraded": None}, "usage": {"audio_duration_s": 12.5}}


async def test_a_clip_is_one_call(gw, api):
    route = api.post("/v2/dictate").respond(200, json=RESULT)
    with collect_usage() as used:
        got = await gw.dictate(WAV, mime="audio/webm;codecs=opus", seconds=12.5, output_rules="Return JSON", vocabulary=["Ramesh", "Ramesh"])
    request = route.calls.last.request
    assert request.headers["api-subscription-key"] == KEY
    assert set(multipart(request)) == {"file", "output_rules", "vocabulary"}
    assert json.loads(field(request, "vocabulary")) == [{"word": "Ramesh"}]
    assert got.output == '{"entries": []}' and got.transcript.startswith("um")
    assert cost_micro(used[0]) == 104_167  # 12.5 s of ₹0.50 a minute


async def test_a_long_recording_waits_and_is_deleted_at_sarvam(gw, api):
    created = api.post("/v2/dictate/jobs").respond(202, json={"job_id": "job_1", "job_state": "Accepted"})
    api.get("/v2/dictate/jobs/job_1").mock(side_effect=[
        httpx.Response(200, json={"job_state": "Running"}), httpx.Response(200, json={"job_state": "Completed", "result": RESULT})])
    gone = api.delete("/v2/dictate/jobs/job_1").respond(204)
    assert (await gw.dictate(WAV, mime="audio/webm", seconds=200)).text == "Paid ₹500 to Ramesh."
    assert created.call_count == 1 and gone.call_count == 1


async def test_failures_never_start_a_second_paid_job(gw, api, fake_time):
    busy = api.post("/v2/dictate/jobs").respond(503, json={"error": {"code": "service_overloaded"}})
    with pytest.raises(AIError):
        await gw.dictate(WAV, mime="audio/webm", seconds=200)
    assert busy.call_count == 1
    busy.respond(202, json={"job_id": "job_2"})
    api.delete("/v2/dictate/jobs/job_2").respond(204)
    state = api.get("/v2/dictate/jobs/job_2")
    state.respond(200, json={"job_state": "Failed", "error": {"code": "invalid_audio"}})
    with pytest.raises(AIError) as failed:
        await gw.dictate(WAV, mime="audio/webm", seconds=200)
    assert failed.value.code == "invalid_audio"
    state.respond(200, json={"job_state": "Running"})
    with pytest.raises(AIError) as slow:
        await gw.dictate(WAV, mime="audio/webm", seconds=200)
    assert slow.value.code == "timeout" and slow.value.retryable
    busy.respond(202, json={"job_id": "../../secrets"})
    with pytest.raises(AIError) as odd:
        await gw.dictate(WAV, mime="audio/webm", seconds=200)
    assert odd.value.code == "malformed_response"
