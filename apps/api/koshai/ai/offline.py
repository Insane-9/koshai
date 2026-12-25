"""Deterministic, network-free gateway.

* ``embed``  — feature-hashed bag of words/bigrams, L2-normalised to 768 dims. Good enough
  for lexical retrieval over the regulatory corpus in dev/CI; identical input -> identical vector.
* ``decide`` — transparent keyword overlap between the state and each option. It exists so
  pipelines run end to end; probabilities are deliberately modest so nothing auto-approves on it.
* Speech, vision and generation raise ``AIUnavailable``: callers fall back to typed input and
  rule-based extraction.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Any, Literal

from koshai.ai.gateway import (
    EMBEDDING_DIM,
    AIUnavailable,
    ChatMessage,
    ChatResult,
    Decision,
    Dictation,
    ParsedDocument,
    Question,
    SpeechAudio,
    Transcript,
)

_WORD = re.compile(r"[a-z0-9\u0900-\u0dff]+")
_STOP = frozenset(
    "the a an of to in on for and or is are was were be been it this that with as by at from "
    "any all not no yes if than then".split()
)


def _tokens(text: str) -> list[str]:
    return [t for t in _WORD.findall(text.lower()) if t not in _STOP and len(t) > 1]


def hashed_embedding(text: str, dim: int = EMBEDDING_DIM) -> list[float]:
    vec = [0.0] * dim
    toks = _tokens(text)
    feats = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:], strict=False)]
    for feat in feats:
        digest = hashlib.blake2b(feat.encode(), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm == 0:
        vec[0] = 1.0
        return vec
    return [v / norm for v in vec]


def _overlap(state_tokens: set[str], description: str) -> float:
    desc = set(_tokens(description))
    if not desc:
        return 0.0
    return len(state_tokens & desc) / len(desc)


class OfflineGateway:
    provider = "offline"
    available = False

    async def transcribe(self, audio: bytes, *, mime: str, language: str = "unknown",
                         mode: str = "codemix", keyterms: list[str] | None = None) -> Transcript:
        raise AIUnavailable("Speech recognition needs a Sarvam API key (KOSHAI_SARVAM_API_KEY). Type the entry instead.")

    async def dictate(self, audio: bytes, *, mime: str, seconds: float, output_rules: str | None = None,
                      vocabulary: list[str] | None = None) -> Dictation:
        raise AIUnavailable("Listening to a longer recording needs a Sarvam API key. Type the entries instead.")

    async def translate(self, text: str, *, target: str, source: str = "en-IN") -> str:
        raise AIUnavailable("Translation needs a Sarvam API key.")

    async def speak(self, text: str, *, language: str = "en-IN", voice: str | None = None) -> SpeechAudio:
        raise AIUnavailable("Speech synthesis needs a Sarvam API key.")

    async def decide(self, state: str, questions: dict[str, Question], *,
                     images: list[tuple[bytes, str]] | None = None) -> dict[str, Decision]:
        state_tokens = set(_tokens(state))
        out: dict[str, Decision] = {}
        for qid, q in questions.items():
            if q.type == "noul":
                p = min(0.7, 0.3 + 0.4 * _overlap(state_tokens, q.instructions))
                out[qid] = Decision("noul", "true" if p >= 0.5 else "false", max(p, 1 - p), {"true": p, "false": 1 - p})
            elif q.type == "choice":
                options = q.options or {}
                raw = {k: 0.05 + _overlap(state_tokens, f"{k.replace('_', ' ')} {v}") for k, v in options.items()}
                total = sum(raw.values()) or 1.0
                probs = {k: v / total for k, v in raw.items()}
                top = max(probs, key=lambda k: (probs[k], k)) if probs else ""
                out[qid] = Decision("choice", top, probs.get(top, 0.0), probs)
            else:
                levels = q.levels or []
                n = max(1, len(levels))
                probs = {str(i): 1.0 / n for i in range(n)}
                out[qid] = Decision("score", str((n - 1) // 2), 1.0 / n, probs, score=(n - 1) / 2)
        return out

    async def embed(self, texts: list[str], *, kind: Literal["query", "document"]) -> list[list[float]]:
        return [hashed_embedding(t) for t in texts]

    async def chat(self, messages: list[ChatMessage], *, json_schema: dict[str, Any] | None = None,
                   max_tokens: int = 2048, temperature: float = 0.0, conversational: bool = False) -> ChatResult:
        raise AIUnavailable("Language generation needs a Sarvam API key.")

    async def parse_document(self, data: bytes, *, mime: str, filename: str, language: str = "en-IN") -> ParsedDocument:
        raise AIUnavailable("Document OCR needs a Sarvam API key. Enter the bill manually.")

    async def extract_document(self, data: bytes, *, mime: str, filename: str, schema: dict[str, Any],
                               language: str = "en-IN") -> dict[str, Any]:
        raise AIUnavailable("Document extraction needs a Sarvam API key. Enter the bill manually.")

    def transcribe_stream(self, *, language: str = "unknown", mode: str = "codemix",
                          keyterms: list[str] | None = None, sample_rate: int = 16_000) -> Any:
        raise AIUnavailable("Live transcription needs a Sarvam API key. Type the entry instead.")

    async def health(self) -> dict[str, Any]:
        return {"provider": "offline", "available": False}

    async def aclose(self) -> None:
        return None
