"""The owner's own voice on a payment link: nothing reaches the customer unheard, nothing is paid for twice."""

from __future__ import annotations

import io
import wave
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from koshai.ai import audio, dubbing
from koshai.ai.gateway import AIError
from koshai.config import Settings
from koshai.modules.commerce import voice_notes
from tests.capture.conftest import fake_ai  # noqa: F401 - fixture
from tests.commerce.test_payment_talks import code, start

pytestmark = pytest.mark.asyncio


def wav(seconds: float, *, width: int = 2, channels: int = 1, rate: int = 16000, level: int = 1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(bytes([level]) * int(seconds * rate) * width * channels)
    return out.getvalue()


async def record(owner: Any, talk: str, spoken: str, data: bytes) -> httpx.Response:
    return await owner.post(f"/commerce/talks/{talk}/voice", files={"audio": ("n.wav", data, "audio/wav")}, data={"spoken": spoken})


class Studio:
    """Stands in for Sarvam dubbing."""

    def __init__(self) -> None:
        self.started: list[tuple[str, str]] = []
        self.next = dubbing.Dub("working")
        self.fail = False

    async def start(self, _: Settings, data: bytes, *, spoken: str, target: str) -> str:
        if self.fail:
            raise AIError("no", code="dubbing_refused")
        self.started.append((spoken, target))
        return f"job-{len(self.started)}"

    async def result(self, _: Settings, job_id: str) -> dubbing.Dub:
        return self.next


@pytest.fixture
def studio(monkeypatch, container, fake_ai) -> Studio:  # noqa: F811
    s = Studio()
    monkeypatch.setattr(dubbing, "start", s.start)
    monkeypatch.setattr(dubbing, "result", s.result)
    monkeypatch.setattr(voice_notes, "can_dub", lambda c: True)

    async def always(*_: Any) -> tuple[bool, int]:
        return True, 0

    monkeypatch.setattr(container.limiter, "hit", always)
    return s


async def test_the_customer_hears_it_only_after_the_owner_has_checked_it(world, container, studio) -> None:
    owner, _, made, them = await start(world)
    before = container.spend.spent
    r = await record(owner, made["id"], "en-IN", wav(12))
    assert r.status_code == 201 and r.json()["note"]["status"] == "working" and studio.started == [("en-IN", "hi-IN")]
    assert container.spend.spent - before == 8_000_000, "12 seconds at ₹40 a minute"
    assert (await them.call("GET", "/session"))["voice_note"] is None
    studio.next = dubbing.Dub("done", wav(12, width=3, rate=24000, level=7), "पाँच हज़ार रुपये")
    ready = (await owner.ok("get", f"/commerce/talks/{made['id']}/voice"))["note"]
    assert ready["status"] == "ready" and ready["words"] == "पाँच हज़ार रुपये" and ready["words_english"]
    await them.call("GET", "/voice", status=404)
    heard = await owner.get(f"/commerce/talks/{made['id']}/voice/sound")
    assert heard.headers["content-type"] == "audio/wav" and audio.plain_wav(heard.content)[1] == 12
    await owner.ok("post", f"/commerce/talks/{made['id']}/voice/approve")
    seen = (await them.call("GET", "/session"))["voice_note"]
    assert seen == {"seconds": 12, "spoken": "en-IN", "language": "hi-IN", "words": "पाँच हज़ार रुपये"}
    dubbed = await them.http.get("/api/v1/talk/voice", headers=them.headers)
    original = await them.http.get("/api/v1/talk/voice?original=true", headers=them.headers)
    assert dubbed.status_code == original.status_code == 200 and dubbed.content != original.content
    assert (await owner.ok("get", f"/commerce/talks/{made['id']}/voice"))["note"]["heard_at"]
    await owner.ok("delete", f"/commerce/talks/{made['id']}/voice")
    assert (await them.call("GET", "/session"))["voice_note"] is None
    await them.call("GET", "/voice", status=404)


async def test_the_same_language_costs_nothing_and_is_ready_at_once(world, container, studio) -> None:
    owner, _, made, them = await start(world)
    before = container.spend.spent
    r = await record(owner, made["id"], "hi-IN", wav(5))
    assert r.json()["note"]["status"] == "approved" and studio.started == [] and container.spend.spent == before
    assert (await them.call("GET", "/session"))["voice_note"]["spoken"] == "hi-IN"


@pytest.mark.parametrize(("data", "why"), [(wav(1), "too_short"), (wav(40), "too_long"), (b"RIFFnope", "bad_recording"),
                                           (wav(5, channels=2), "bad_recording"), (b"<html>", "bad_recording")])
async def test_bad_recordings_are_refused_before_anything_is_paid(world, studio, data, why) -> None:
    owner, _, made, _ = await start(world)
    r = await record(owner, made["id"], "en-IN", data)
    assert r.status_code == 422 and code(r.json()) == why and studio.started == []


async def test_a_day_has_a_limit_and_a_failure_is_said(world, studio) -> None:
    owner, _, made, _ = await start(world)
    studio.fail = True
    r = await record(owner, made["id"], "en-IN", wav(5))
    assert r.status_code == 409 and code(r.json()) == "dub_failed"
    assert (await owner.ok("get", f"/commerce/talks/{made['id']}/voice"))["note"]["status"] == "failed"
    studio.fail = False
    for _ in range(voice_notes.DUBS_A_DAY - 1):
        assert (await record(owner, made["id"], "en-IN", wav(5))).status_code == 201
    assert code((await record(owner, made["id"], "en-IN", wav(5))).json()) == "dubs_used_up"
    studio.next = dubbing.Dub("failed")
    assert (await owner.ok("get", f"/commerce/talks/{made['id']}/voice"))["note"]["status"] == "failed"


@pytest.mark.security
async def test_only_the_right_people_and_an_open_link(world, studio) -> None:
    owner, _, made, them = await start(world)
    stranger, viewer = await world.founder(), await world.member(owner, "approver")
    assert (await record(stranger, made["id"], "en-IN", wav(5))).status_code == 404
    assert (await record(viewer, made["id"], "en-IN", wav(5))).status_code == 403
    assert (await stranger.get(f"/commerce/talks/{made['id']}/voice/sound")).status_code == 404
    await them.call("POST", "/answer", {"answer": "paid"})
    assert (await record(owner, made["id"], "en-IN", wav(5))).status_code == 409


async def test_the_sarvam_client_keeps_the_key_from_other_hosts(monkeypatch) -> None:
    seen: list[tuple[str, str, bool]] = []
    store, bad = "https://x.s3.amazonaws.com", "https://evil.example.com/a"
    upload = {"url": f"{store}/up"}

    def answer(r: httpx.Request) -> httpx.Response:
        seen.append((r.method, r.url.host + r.url.path, "api-subscription-key" in r.headers))
        path = r.url.path
        if r.url.host.endswith("amazonaws.com"):
            return httpx.Response(200, content=b"1\n00:00:00,059 --> 00:00:04,947\nOne\nTwo 5\n\n2\n00:00:05,000 --> 00:00:06,000\nThree\n" if path == "/srt" else b"RIFF")
        if path.endswith("/dubbing/jobs"):
            return httpx.Response(200, json={"data": {"job_id": "j", "upload_url": upload["url"]}})
        if path.endswith("live-status"):
            return httpx.Response(200, json={"data": {"status": "completed"}})
        return httpx.Response(200, json={"data": {"exports": [{"export_type": "audio_vocals", "status": "completed", "download_url": f"{store}/wav"},
                                                              {"export_type": "srt", "status": "completed", "download_url": f"{store}/srt"}]}})

    real = httpx.AsyncClient
    monkeypatch.setattr(dubbing.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(answer), **kw))
    s = Settings(env="test", sarvam_api_key=SecretStr("k"))
    assert await dubbing.start(s, b"RIFF", spoken="en-IN", target="od-IN") == "j"
    done = await dubbing.result(s, "j")
    assert done.state == "done" and done.words == "One Two 5 Three" and done.audio == b"RIFF"
    assert all(with_key is host.startswith("api.sarvam.ai") for _, host, with_key in seen)
    upload["url"] = bad
    with pytest.raises(AIError):
        await dubbing.start(s, b"RIFF", spoken="en-IN", target="hi-IN")
