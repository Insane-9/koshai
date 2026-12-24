"""Hermetic fixtures for the Sarvam gateway tests: respx for HTTP, a fake clock for time."""

from __future__ import annotations

import os
from email.parser import BytesParser
from email.policy import HTTP

import httpx
import pytest
import respx

from koshai.ai.sarvam import SarvamGateway
from koshai.config import Settings

BASE = "https://api.sarvam.ai"
KEY = "sk_test_never_real_0123456789"


class FakeTime:
    """A clock that only moves when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def fake_time() -> FakeTime:
    return FakeTime()


@pytest.fixture
def api():
    with respx.mock(base_url=BASE, assert_all_called=False, assert_all_mocked=True) as router:
        yield router


@pytest.fixture
async def gw(fake_time: FakeTime):
    settings = Settings(env="test", sarvam_api_key=KEY, sarvam_base_url=BASE, ai_provider="sarvam")
    gateway = SarvamGateway(settings, sleep=fake_time.sleep, clock=fake_time.clock, rng=lambda: 1.0,
                            breaker_threshold=3, breaker_cooldown_seconds=30.0)
    yield gateway
    await gateway.aclose()


def multipart(request: httpx.Request) -> dict[str, list[tuple[str | None, str | None, bytes]]]:
    """Parse a multipart/form-data request body -> {field: [(filename, content_type, bytes), ...]}."""
    raw = b"Content-Type: " + request.headers["content-type"].encode() + b"\r\n\r\n" + request.content
    message = BytesParser(policy=HTTP).parsebytes(raw)
    out: dict[str, list[tuple[str | None, str | None, bytes]]] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        out.setdefault(str(name), []).append(
            (part.get_filename(), part.get_content_type(), part.get_payload(decode=True) or b""))
    return out


def field(request: httpx.Request, name: str) -> str:
    return multipart(request)[name][0][2].decode()


def live_key() -> str | None:
    return os.environ.get("KOSHAI_SARVAM_API_KEY") or None
