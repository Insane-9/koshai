"""Chat models a workspace can choose for written answers. Only models made by Sarvam are offered.

Only models whose reasoning can be off are offered: hidden reasoning is billed and would use up the short
answers KoshAI asks for. Prices are rupees per million tokens (GET https://api.sarvam.ai/v2/models, 24 Dec 2026).
The choice changes wording only. Amounts, postings and approvals never come from a chat model.
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import asdict, dataclass
from decimal import Decimal
from typing import Any, Literal


@dataclass(frozen=True, slots=True)
class ChatModel:
    id: str
    name: str
    note: str
    input_inr: str
    cached_inr: str
    output_inr: str
    # What to send to keep reasoning off: the word "none", or nothing because it is already off.
    reasoning_off: Literal["none", "omit"]

    def micro_per_100_tokens(self) -> tuple[int, int, int]:
        """Rupees per million tokens is micro-rupees per token; hundredths keep it a whole number."""
        return tuple(int(Decimal(x) * 100) for x in (self.input_inr, self.cached_inr, self.output_inr))  # type: ignore[return-value]


DEFAULT = "sarvam-105b"
CHAT_MODELS: dict[str, ChatModel] = {m.id: m for m in (
    ChatModel("sarvam-105b", "Sarvam 105B", "Best for Indian languages and tax questions. The cheapest.", "10", "0.25", "25", "none"),
    ChatModel("sarvam-105b-conversations", "Sarvam 105B Conversations", "Same price. Tuned for quick, casual replies.", "10", "0.25", "25", "omit"),
)}

# The signed-in workspace's choice, set once per request from its settings.
_chosen: ContextVar[str] = ContextVar("koshai_chat_model", default=DEFAULT)


def choose(model: str | None) -> None:
    _chosen.set(model if model in CHAT_MODELS else DEFAULT)


def chosen() -> str:
    return _chosen.get()


def catalogue() -> list[dict[str, Any]]:
    return [{k: v for k, v in asdict(m).items() if k not in ("reasoning_off", "cached_inr")} for m in CHAT_MODELS.values()]
