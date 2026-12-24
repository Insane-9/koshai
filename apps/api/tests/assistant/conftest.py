"""Assistant fixtures: the scripted gateway from the capture tests, and clean caches."""

from __future__ import annotations

import pytest

from koshai.ai import cache
from tests.capture.conftest import fake_ai  # noqa: F401 - re-exported fixture


@pytest.fixture(autouse=True)
def _clean_caches():
    for c in (cache.SPEECH, cache.DECISIONS, cache.ANSWERS):
        c.clear()
    yield


class Chat:
    """Talks to Mira the way the window does: one session, one message at a time."""

    def __init__(self, actor) -> None:
        self.actor = actor
        self.session: str | None = None
        self.last: dict = {}

    async def __call__(self, text: str = "", **extra) -> dict:
        body = {"text": text, **extra}
        if self.session:
            body["session_id"] = self.session
        self.last = await self.actor.ok("post", "/assistant/turn", body, status=200)
        self.session = self.last["session_id"]
        return self.last


@pytest.fixture
def chat():
    return Chat
