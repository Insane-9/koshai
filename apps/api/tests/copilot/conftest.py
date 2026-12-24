"""Copilot test fixtures: a scripted AI gateway and small ledger helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import date
from typing import Any

import pytest

from koshai.ai.gateway import AIError, ChatResult, Decision
from koshai.modules.copilot.common import india_fy_start


class CopilotFakeGateway:
    """Stands in for Sarvam in copilot tests.

    ``answer`` builds the model's JSON reply from the prompt the copilot sent, so a test can echo,
    alter or invent figures and citations. ``embed`` fails, so the corpus keeps its offline vectors
    (the corpus is shared by the whole test session).
    """

    provider = "fake-copilot"
    available = True

    def __init__(self) -> None:
        self.answer: Callable[[str], dict[str, Any]] | None = None
        self.decision: Decision | None = None
        self.prompts: list[str] = []

    async def embed(self, texts: list[str], *, kind: str) -> list[list[float]]:
        raise AIError("embeddings not scripted", code="unscripted")

    async def decide(self, state: str, questions: dict[str, Any], *, images: Any = None) -> dict[str, Decision]:
        if self.decision is None:
            raise AIError("not scripted", code="unscripted")
        return dict.fromkeys(questions, self.decision)

    async def chat(self, messages: list[Any], *, json_schema: dict[str, Any] | None = None, max_tokens: int = 2048,
                   temperature: float = 0.0, conversational: bool = False) -> ChatResult:
        prompt = messages[-1].content
        self.prompts.append(prompt)
        if self.answer is None:
            raise AIError("not scripted", code="unscripted")
        parsed = self.answer(prompt)
        return ChatResult(text=str(parsed), parsed=parsed, model="sarvam-105b")

    async def health(self) -> dict[str, Any]:
        return {"provider": self.provider, "available": True}

    async def aclose(self) -> None:
        return None


@pytest.fixture
def fake_ai(container) -> Iterator[CopilotFakeGateway]:
    original = container.ai
    gateway = CopilotFakeGateway()
    container.ai = gateway
    yield gateway
    container.ai = original


def today() -> date:
    return date.today()


def fy_start() -> date:
    return india_fy_start(date.today())
