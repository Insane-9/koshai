"""Opt-in contract checks against the real Sarvam API.

Skipped unless KOSHAI_SARVAM_API_KEY is set. They spend a few paise of credit and send only
synthetic content. The key is read from the environment and never printed.

    KOSHAI_SARVAM_API_KEY=... .venv/bin/python -m pytest tests/ai/test_live.py -m live -q
"""

from __future__ import annotations

import math

import pytest

from koshai.ai.gateway import EMBEDDING_DIM, ChatMessage, Question
from koshai.ai.sarvam import SarvamGateway
from koshai.config import Settings
from tests.ai.conftest import live_key

pytestmark = [pytest.mark.live, pytest.mark.skipif(live_key() is None, reason="KOSHAI_SARVAM_API_KEY is not set")]


@pytest.fixture
async def live():
    gateway = SarvamGateway(Settings(env="test", sarvam_api_key=live_key(), ai_provider="sarvam"))
    yield gateway
    await gateway.aclose()


async def test_live_catalogue_lists_the_models_we_depend_on(live):
    report = await live.health()
    assert report["reachable"], report.get("error")
    assert report["missing"] == [], f"model ids not live: {report['missing']}"


async def test_live_prism_choice_and_noul(live):
    out = await live.decide("Paid AWS 12,500 rupees for cloud hosting from the HDFC credit card.", {
        "is_expense": Question("noul", "Does this describe money being spent?"),
        "category": Question("choice", "Which expense account fits best?",
                             options={"cloud": "Cloud and hosting", "rent": "Office rent", "travel": "Travel"})})
    assert out["is_expense"].top == "true" and out["category"].top == "cloud"
    assert math.isclose(sum(out["category"].probabilities.values()), 1.0, abs_tol=0.02)


async def test_live_embeddings_are_768_unit_vectors(live):
    vectors = await live.embed(["GST input credit on cloud services"], kind="query")
    assert len(vectors[0]) == EMBEDDING_DIM
    assert math.isclose(math.sqrt(sum(x * x for x in vectors[0])), 1.0, abs_tol=0.01)


async def test_live_chat_structured_output_with_reasoning_off(live):
    schema = {"title": "answer", "type": "object", "additionalProperties": False, "required": ["capital"],
              "properties": {"capital": {"type": "string"}}}
    result = await live.chat([ChatMessage("user", "What is the capital of India? Answer as JSON.")],
                             json_schema=schema, max_tokens=200)
    assert "delhi" in result.parsed["capital"].lower()


async def test_live_speech_round_trip(live):
    audio = await live.speak("Expense of five hundred rupees to Uber.", language="en-IN")
    assert audio.audio[:4] == b"RIFF"
    transcript = await live.transcribe(audio.audio, mime="audio/wav", language="en-IN", keyterms=["Uber"])
    assert "uber" in transcript.text.lower()
