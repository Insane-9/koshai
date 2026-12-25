"""Request shape and response parsing for every Sarvam endpoint, asserted against
docs/spec/sarvam-api-contract.md (headers, field names, model ids)."""

from __future__ import annotations

import base64
import io
import json
import wave

import httpx
import pytest

from koshai.ai import spend
from koshai.ai.audio import pcm16_to_wav
from koshai.ai.gateway import EMBEDDING_DIM, AIError, AIUnavailable, ChatMessage, ExtractionResult, Question
from koshai.ai.sarvam import DOCUMENT_PREFIX, EMBED_BATCH, QUERY_PREFIX, SarvamGateway
from koshai.ai.usage import collect_usage
from koshai.config import Settings
from tests.ai.conftest import KEY, field, multipart

WAV_2S = pcm16_to_wav(b"\x01\x00" * 32_000)  # 2 seconds of 16 kHz mono


def _wav(seconds: float = 0.1) -> bytes:
    return pcm16_to_wav(b"\x00\x00" * int(16_000 * seconds))


def _b64wav(seconds: float = 0.1) -> str:
    return base64.b64encode(_wav(seconds)).decode()


# --- speech to text ------------------------------------------------------------------------


async def test_transcribe_request_matches_the_contract(gw, api):
    route = api.post("/speech-to-text").respond(200, json={
        "request_id": "20250101_abc", "transcript": " AWS ko बारह हज़ार पाँच सौ दिए ", "language_code": "hi-IN",
        "language_probability": 0.93})
    with collect_usage() as used:
        result = await gw.transcribe(WAV_2S, mime="audio/wav", language="hi-IN", keyterms=["AWS", "HDFC Bank", "AWS"])
    request = route.calls.last.request
    assert request.headers["api-subscription-key"] == KEY
    assert "authorization" not in request.headers  # never Bearer: Document AI rejects it, so we use one header everywhere
    assert request.headers["content-type"].startswith("multipart/form-data")
    parts = multipart(request)
    assert set(parts) == {"file", "model", "mode", "language_code", "keyterms"}
    assert field(request, "model") == "saaras:v4"
    assert field(request, "mode") == "codemix"
    assert field(request, "language_code") == "hi-IN"
    assert json.loads(field(request, "keyterms")) == ["AWS", "HDFC Bank"]  # ONE field, JSON array, de-duplicated
    filename, content_type, payload = parts["file"][0]
    assert (filename, content_type, payload) == ("audio.wav", "audio/wav", WAV_2S)

    assert result.text == "AWS ko बारह हज़ार पाँच सौ दिए" and result.language == "hi-IN"
    assert result.language_probability == 0.93 and result.request_id == "20250101_abc"
    assert len(used) == 1
    usage = used[0]
    assert (usage.capability, usage.model, usage.audio_ms, usage.ok, usage.attempts) == ("transcribe", "saaras:v4", 2000, True, 1)


async def test_transcribe_keyterms_are_capped_at_50_terms_of_64_chars(gw, api):
    route = api.post("/speech-to-text").respond(200, json={"request_id": None, "transcript": "ok", "language_code": None})
    terms = [f"term {i} " + "x" * 100 for i in range(80)] + ["", "   "]
    await gw.transcribe(_wav(), mime="audio/wav", keyterms=terms)
    sent = json.loads(field(route.calls.last.request, "keyterms"))
    assert len(sent) == 50 and all(1 <= len(t) <= 64 for t in sent)
    assert field(route.calls.last.request, "language_code") == "unknown"  # REST auto-detect is 'unknown', not 'auto'


async def test_transcribe_maps_odia_and_raw_pcm_and_unknown_languages(gw, api):
    route = api.post("/speech-to-text").respond(200, json={"request_id": "r", "transcript": "x", "language_code": "od-IN"})
    await gw.transcribe(b"\x00\x00" * 1600, mime="audio/pcm", language="or-IN", mode="transcribe")
    request = route.calls.last.request
    assert field(request, "language_code") == "od-IN"  # 'or-IN' exists only on the realtime socket
    assert field(request, "input_audio_codec") == "pcm_s16le"
    assert field(request, "mode") == "transcribe"
    await gw.transcribe(_wav(), mime="audio/wav", language="xx-YY")
    assert field(route.calls.last.request, "language_code") == "unknown"
    assert "keyterms" not in multipart(route.calls.last.request)


async def test_transcribe_refuses_clips_over_30_seconds_without_calling_sarvam(gw, api):
    route = api.post("/speech-to-text").respond(200, json={"transcript": "never"})
    with pytest.raises(AIError) as exc:
        await gw.transcribe(pcm16_to_wav(b"\x00\x00" * 16_000 * 31), mime="audio/wav")
    assert exc.value.code == "audio_too_long" and not exc.value.retryable and route.call_count == 0
    with pytest.raises(AIError) as exc:
        await gw.transcribe(b"", mime="audio/wav")
    assert exc.value.code == "empty_audio"
    with pytest.raises(AIError):
        await gw.transcribe(_wav(), mime="audio/wav", mode="summarise")  # type: ignore[arg-type]


async def test_transcribe_rejects_a_malformed_success_body(gw, api):
    api.post("/speech-to-text").respond(200, json={"request_id": "r"})
    with pytest.raises(AIError) as exc:
        await gw.transcribe(_wav(), mime="audio/wav")
    assert exc.value.code == "malformed_response" and not exc.value.retryable


# --- translation ----------------------------------------------------------------------------


async def test_translate_asks_for_plain_digits(gw, api):
    route = api.post("/translate").respond(200, json={"request_id": "t1", "translated_text": " ₹5,000 बाकी है ", "source_language_code": "en-IN"})
    with collect_usage() as used:
        assert await gw.translate("₹5,000 is due", target="hi-IN") == "₹5,000 बाकी है"
    body = json.loads(route.calls.last.request.content)
    assert body == {"input": "₹5,000 is due", "source_language_code": "en-IN", "target_language_code": "hi-IN", "model": "mayura:v1",
                    "mode": "formal", "numerals_format": "international"}
    assert used[0].capability == "translate" and used[0].characters == 13
    assert spend.cost_micro(used[0]) == 26_000
    for text, target in (("x" * 1001, "hi-IN"), ("  ", "hi-IN"), ("hello", "en-IN"), ("hello", "fr-FR")):
        with pytest.raises(AIError):
            await gw.translate(text, target=target)
    assert route.call_count == 1


# --- text to speech ------------------------------------------------------------------------


async def test_speak_uses_text_and_language_code_fields_and_v4_flash(gw, api):
    route = api.post("/text-to-speech").respond(200, json={"request_id": "tts_1", "audios": [_b64wav()]})
    with collect_usage() as used:
        audio = await gw.speak("Expense of 12,500 rupees to AWS.", language="en-IN")
    body = json.loads(route.calls.last.request.content)
    assert route.calls.last.request.headers["api-subscription-key"] == KEY
    assert body["text"] == "Expense of 12,500 rupees to AWS." and body["language_code"] == "en-IN"
    assert body["model"] == "bulbul:v4-flash"  # omitted => bulbul:v3, so it is always explicit
    assert "inputs" not in body and "target_language_code" not in body  # the older request shape
    assert "speaker" not in body  # no voice asked for => the model's documented default persona
    assert audio.mime == "audio/wav" and audio.audio[:4] == b"RIFF"
    assert used[0].capability == "speak" and used[0].model == "bulbul:v4-flash"
    assert used[0].characters == len("Expense of 12,500 rupees to AWS.")


async def test_speak_speaker_rules(gw, api):
    route = api.post("/text-to-speech").respond(200, json={"request_id": "x", "audios": [_b64wav()]})
    await gw.speak("नमस्ते", language="hi-IN", voice="Ishita_HI_Ads")
    assert json.loads(route.calls.last.request.content)["speaker"] == "ishita_hi_ads"  # ids are lowercase
    calls = route.call_count
    for bad in ("shubh", "ritu", "Shubh", "a b", "x_"):  # bulbul:v3 short names are a 400 on v4-flash
        with pytest.raises(AIError) as exc:
            await gw.speak("hello", voice=bad)
        assert exc.value.code == "invalid_speaker" and not exc.value.retryable
    with pytest.raises(AIError) as exc:
        await gw.speak("hello", language="fr-FR")
    assert exc.value.code == "unsupported_language"
    with pytest.raises(AIError) as exc:
        await gw.speak("   ")
    assert exc.value.code == "empty_text"
    assert route.call_count == calls  # none of the invalid requests left the process


async def test_speak_splits_long_text_and_joins_wav_parts(gw, api):
    route = api.post("/text-to-speech").respond(200, json={"request_id": "x", "audios": [_b64wav(0.1), _b64wav(0.1)]})
    text = " ".join(f"Sentence number {i} is here." for i in range(200))  # ~5,600 characters
    audio = await gw.speak(text)
    sent = [json.loads(c.request.content)["text"] for c in route.calls]
    assert len(sent) == 3 and all(len(t) <= 2500 for t in sent)
    assert " ".join(sent) == text
    with wave.open(io.BytesIO(audio.audio)) as joined:
        assert joined.getframerate() == 16_000 and joined.getnframes() == 6 * 1600  # 3 requests x 2 audios x 0.1 s


async def test_speak_rejects_garbage_audio(gw, api):
    api.post("/text-to-speech").respond(200, json={"request_id": "x", "audios": ["%%% not base64 %%%"]})
    with pytest.raises(AIError) as exc:
        await gw.speak("hello")
    assert exc.value.code == "malformed_response"
    api.post("/text-to-speech").respond(200, json={"request_id": "x", "audios": []})
    with pytest.raises(AIError):
        await gw.speak("hello")


# --- decisions -----------------------------------------------------------------------------

QUESTIONS = {
    "urgent": Question("noul", "Is this urgent and revenue-impacting?"),
    "department": Question("choice", "Which team should handle this?",
                           options={"billing": "Payments or invoices", "sales": "New business", "technical": "Bugs"}),
    "severity": Question("score", "Rate the severity.", levels=["trivial", "minor", "moderate", "major", "critical"]),
}
ANSWERS = {
    "model": "sarvam-prism",
    "answers": {
        "urgent": {"type": "noul", "noul": 0.9782},
        "department": {"type": "choice", "choice": "billing", "confidence": 0.7065,
                       "probabilities": {"billing": 0.8044, "sales": 0.0087, "technical": 0.1869}},
        "severity": {"type": "score", "score": 3.8321, "confidence": 0.916,
                     "legend": {"0": "trivial", "1": "minor", "2": "moderate", "3": "major", "4": "critical"},
                     "probabilities": {"0": 0.0026, "1": 0.0033, "2": 0.0115, "3": 0.1245, "4": 0.8581}}},
    "usage": {"input_tokens": 153, "output_tokens": 0},
}


async def test_decide_text_uses_prism_and_maps_noul_choice_score(gw, api):
    route = api.post("/v2/systemone").respond(200, json=ANSWERS)
    with collect_usage() as used:
        out = await gw.decide("My Stripe integration stopped working.", QUESTIONS)
    request = route.calls.last.request
    body = json.loads(request.content)
    assert request.headers["api-subscription-key"] == KEY and request.headers["content-type"] == "application/json"
    assert set(body) == {"model", "state", "questions"} and body["model"] == "sarvam-prism"
    assert body["state"] == "My Stripe integration stopped working."
    assert body["questions"]["urgent"] == {"type": "noul", "instructions": "Is this urgent and revenue-impacting?"}
    assert body["questions"]["department"] == {
        "type": "choice", "instructions": "Which team should handle this?",
        "criteria": {"billing": "Payments or invoices", "sales": "New business", "technical": "Bugs"}}
    assert body["questions"]["severity"]["criteria"] == ["trivial", "minor", "moderate", "major", "critical"]  # array
    for question in body["questions"].values():  # any other key (even 'instruction') is a 422
        assert set(question) <= {"type", "instructions", "criteria"}
    for forbidden in ("temperature", "max_tokens", "stream", "images"):
        assert forbidden not in body

    urgent, department, severity = out["urgent"], out["department"], out["severity"]
    assert (urgent.type, urgent.top) == ("noul", "true") and urgent.yes == pytest.approx(0.9782)
    assert urgent.probability == pytest.approx(0.9782) and urgent.probabilities["false"] == pytest.approx(0.0218)
    # Thresholding stays on the PROBABILITY of the top option (0.8044), never on `confidence` (0.7065).
    assert (department.top, department.probability) == ("billing", pytest.approx(0.8044))
    assert department.probabilities == {"billing": 0.8044, "sales": 0.0087, "technical": 0.1869}
    assert (severity.top, severity.probability, severity.score) == ("4", pytest.approx(0.8581), pytest.approx(3.8321))
    assert (used[0].capability, used[0].model, used[0].input_tokens, used[0].output_tokens) == ("decide", "sarvam-prism", 153, 0)


async def test_decide_with_images_uses_clef_and_base64_data_uris(gw, api):
    route = api.post("/v2/systemone").respond(200, json={
        "model": "clef", "answers": {"tampered": {"type": "noul", "noul": 0.12}}, "usage": {"input_tokens": 900, "output_tokens": 0}})
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
    with collect_usage() as used:
        out = await gw.decide({"vendor": "ACME"}, {"tampered": Question("noul", "Does the invoice look altered?")},  # type: ignore[arg-type]
                              images=[(png, "image/png")])
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "clef"
    assert body["images"] == ["data:image/png;base64," + base64.b64encode(png).decode()]  # top-level, sibling of state
    assert body["state"] == {"vendor": "ACME"}
    assert out["tampered"].top == "false" and out["tampered"].probability == pytest.approx(0.88)
    assert (used[0].model, used[0].images) == ("clef", 1)
    with pytest.raises(AIError):  # remote URLs / non-images are a 400 upstream: refuse locally
        await gw.decide("s", {"q": Question("noul", "x?")}, images=[(b"%PDF-1.7", "application/pdf")])


async def test_decide_validates_option_and_level_counts_before_sending(gw, api):
    route = api.post("/v2/systemone").respond(200, json=ANSWERS)
    bad = [
        {},
        {"q": Question("choice", "pick", options={"only": "one"})},  # prism needs 2..255 options
        {"q": Question("choice", "pick", options={str(i): "x" for i in range(256)})},
        {"q": Question("score", "rate", levels=["one"])},  # prism needs 2..10 levels
        {"q": Question("score", "rate", levels=[str(i) for i in range(11)])},
        {"q": Question("noul", "  ")},
    ]
    for questions in bad:
        with pytest.raises(AIError) as exc:
            await gw.decide("state", questions)
        assert exc.value.code == "invalid_request_error" and not exc.value.retryable
    assert route.call_count == 0


@pytest.mark.parametrize("answers", [
    {"q": {"type": "choice", "choice": "ghost", "probabilities": {"a": 0.5, "b": 0.5}}},  # an option we never offered
    {"q": {"type": "choice", "choice": "a"}},  # no probabilities
    {},  # our question id is missing
    {"q": "billing"},
])
async def test_decide_rejects_answers_that_do_not_match_the_question(gw, api, answers):
    api.post("/v2/systemone").respond(200, json={"model": "sarvam-prism", "answers": answers, "usage": {}})
    with pytest.raises(AIError) as exc:
        await gw.decide("s", {"q": Question("choice", "pick", options={"a": "A", "b": "B"})})
    assert exc.value.code == "malformed_response" and not exc.value.retryable


async def test_decide_splits_questions_when_the_model_is_overloaded(gw, api):
    def handler(request: httpx.Request) -> httpx.Response:
        asked = json.loads(request.content)["questions"]
        if len(asked) > 1:
            return httpx.Response(503, json={"error": {"code": "model_overloaded", "message": "timed out"}})
        qid = next(iter(asked))
        return httpx.Response(200, json={"model": "sarvam-prism", "answers": {qid: {"type": "noul", "noul": 0.7}},
                                         "usage": {"input_tokens": 10, "output_tokens": 0}})

    route = api.post("/v2/systemone").mock(side_effect=handler)
    with collect_usage() as used:
        out = await gw.decide("state", {"a": Question("noul", "A?"), "b": Question("noul", "B?")})
    assert set(out) == {"a", "b"}
    assert route.call_count == 5  # 3 attempts for the pair (503 each), then one request per question
    assert used[0].input_tokens == 20 and used[0].attempts == 5


# --- embeddings ----------------------------------------------------------------------------


def _vector(seed: float) -> list[float]:
    return [seed] * EMBEDDING_DIM


async def test_embed_adds_the_mandatory_task_prefixes(gw, api):
    route = api.post("/v2/embeddings").respond(200, json={
        "object": "list", "model": "embeddinggemma-2",
        "data": [{"object": "embedding", "index": 1, "embedding": _vector(0.2)},
                 {"object": "embedding", "index": 0, "embedding": _vector(0.1)}],
        "usage": {"prompt_tokens": 33, "total_tokens": 33, "completion_tokens": 0}})
    with collect_usage() as used:
        vectors = await gw.embed(["how do I reset my password", "GST on cloud services"], kind="query")
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "embeddinggemma-2"
    assert body["input"] == [QUERY_PREFIX + "how do I reset my password", QUERY_PREFIX + "GST on cloud services"]
    assert QUERY_PREFIX == "task: search result | query: "
    assert "dimensions" not in body  # any value is a 400
    assert vectors[0][0] == 0.1 and vectors[1][0] == 0.2  # re-ordered by `index`
    assert all(len(v) == 768 for v in vectors)
    assert (used[0].capability, used[0].model, used[0].input_tokens) == ("embed", "embeddinggemma-2", 33)

    route = api.post("/v2/embeddings").respond(200, json={"data": [{"index": 0, "embedding": _vector(0.3)}], "usage": {}})
    await gw.embed(["To reset your password, open Settings."], kind="document")
    sent = json.loads(route.calls.last.request.content)["input"]
    assert sent == [DOCUMENT_PREFIX + "To reset your password, open Settings."] and DOCUMENT_PREFIX == "title: none | text: "
    with pytest.raises(AIError):
        await gw.embed(["x"], kind="passage")  # type: ignore[arg-type]


async def test_embed_batches_and_preserves_order(gw, api):
    def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        data = [{"index": i, "embedding": _vector(float(text.rsplit(" ", 1)[1]))} for i, text in enumerate(inputs)]
        return httpx.Response(200, json={"data": data, "usage": {"prompt_tokens": len(inputs)}})

    route = api.post("/v2/embeddings").mock(side_effect=handler)
    count = EMBED_BATCH * 2 + 5
    with collect_usage() as used:
        vectors = await gw.embed([f"doc {i}" for i in range(count)], kind="document")
    assert route.call_count == 3
    assert [len(json.loads(c.request.content)["input"]) for c in route.calls] == [EMBED_BATCH, EMBED_BATCH, 5]
    assert [v[0] for v in vectors] == [float(i) for i in range(count)]
    assert used[0].input_tokens == count and used[0].attempts == 3
    assert await gw.embed([], kind="query") == [] and route.call_count == 3


@pytest.mark.parametrize("data", [
    [{"index": 0, "embedding": [0.1] * 767}],  # wrong dimension
    [{"index": 0, "embedding": [0.1] * 768}, {"index": 0, "embedding": [0.1] * 768}],  # wrong count / duplicate index
    [{"index": 5, "embedding": [0.1] * 768}],  # index out of range
    [{"index": 0, "embedding": ["a"] * 768}],  # not numbers
    "nope",
])
async def test_embed_validates_dimension_count_and_indices(gw, api, data):
    api.post("/v2/embeddings").respond(200, json={"data": data})
    with pytest.raises(AIError) as exc:
        await gw.embed(["one"], kind="query")
    assert exc.value.code == "malformed_response"


async def test_embed_clips_over_long_inputs_so_one_string_cannot_fail_the_batch(gw, api):
    route = api.post("/v2/embeddings").respond(200, json={"data": [{"index": 0, "embedding": _vector(0.1)}]})
    await gw.embed(["word " * 9000], kind="document")
    sent = json.loads(route.calls.last.request.content)["input"][0]
    assert len(sent.split()) < 6500


# --- chat ----------------------------------------------------------------------------------

SCHEMA = {"title": "capture assist", "type": "object", "additionalProperties": False,
          "properties": {"counterparty": {"type": ["string", "null"]}, "memo": {"type": ["string", "null"]}},
          "required": ["counterparty", "memo"]}


def _completion(content: str | None, finish: str = "stop", **message: object) -> dict:
    return {"id": "chatcmpl-abc123", "object": "chat.completion", "model": "sarvam-105b",
            "choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": content, **message}}],
            "usage": {"prompt_tokens": 15, "completion_tokens": 25, "total_tokens": 40,
                      "completion_tokens_details": {"reasoning_tokens": 3}, "prompt_tokens_details": None}}


async def test_chat_sends_explicit_budget_temperature_reasoning_and_json_schema(gw, api):
    route = api.post("/v2/chat/completions").respond(200, json=_completion('{"counterparty": "AWS", "memo": null}'))
    with collect_usage() as used:
        result = await gw.chat([ChatMessage("system", "Extract."), ChatMessage("user", "Paid AWS")],
                               json_schema=SCHEMA, max_tokens=300)
    request = route.calls.last.request
    body = json.loads(request.content)
    assert request.headers["api-subscription-key"] == KEY
    assert body["model"] == "sarvam-105b"
    assert body["messages"] == [{"role": "system", "content": "Extract."}, {"role": "user", "content": "Paid AWS"}]
    assert body["max_tokens"] == 300 and body["temperature"] == 0.0  # defaults are disputed in the docs: always sent
    assert body["reasoning_effort"] == "none" and body["n"] == 1 and body["stream"] is False
    assert body["response_format"] == {"type": "json_schema", "json_schema": {
        "name": "capture_assist", "schema": SCHEMA, "strict": True}}  # name is alnum/_/- only
    assert "functions" not in body and "function_call" not in body
    assert result.parsed == {"counterparty": "AWS", "memo": None} and result.model == "sarvam-105b"
    assert (result.input_tokens, result.output_tokens) == (15, 25)
    usage = used[0]
    assert (usage.capability, usage.model, usage.input_tokens, usage.output_tokens, usage.reasoning_tokens,
            usage.cached_tokens, usage.request_id) == ("chat", "sarvam-105b", 15, 25, 3, 0, "chatcmpl-abc123")


async def test_chat_conversational_model_never_sends_reasoning(gw, api):
    route = api.post("/v2/chat/completions").respond(200, json=_completion("Namaste!"))
    result = await gw.chat([ChatMessage("user", "hi")], conversational=True, temperature=0.4, max_tokens=64)
    body = json.loads(route.calls.last.request.content)
    assert body["model"] == "sarvam-105b-conversations" and "reasoning_effort" not in body
    assert "response_format" not in body and body["temperature"] == 0.4
    assert result.text == "Namaste!" and result.parsed is None
    await gw.chat([ChatMessage("user", "think")], reasoning="medium")
    assert json.loads(route.calls.last.request.content)["reasoning_effort"] == "medium"


async def test_chat_falls_back_to_null_when_reasoning_none_is_rejected(gw, api):
    def handler(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("reasoning_effort") == "none":
            return httpx.Response(400, json={"error": {"code": "invalid_request_error", "param": "reasoning_effort",
                                                       "message": "Invalid value for reasoning_effort"}})
        return httpx.Response(200, json=_completion("ok"))

    route = api.post("/v2/chat/completions").mock(side_effect=handler)
    assert (await gw.chat([ChatMessage("user", "x")])).text == "ok"
    assert [json.loads(c.request.content)["reasoning_effort"] for c in route.calls] == ["none", None]
    await gw.chat([ChatMessage("user", "y")])  # remembered: no second wasted round-trip
    assert route.call_count == 3 and json.loads(route.calls.last.request.content)["reasoning_effort"] is None


@pytest.mark.parametrize(("content", "finish", "code"), [
    ("Sure! The vendor is AWS.", "stop", "invalid_json"),
    ('{"counterparty": 42, "memo": null}', "stop", "schema_mismatch"),
    ('{"counterparty": "AWS", "memo": null, "amount": 999999}', "stop", "schema_mismatch"),  # extra field
    ('{"counterparty": "AWS"}', "stop", "schema_mismatch"),  # missing required
    ('{"counterparty": "AW', "length", "output_truncated"),
    (None, "length", "output_truncated"),  # reasoning ate the whole budget
    ("", "stop", "empty_output"),
    ("blocked", "content_filter", "content_filter"),
])
async def test_chat_unparseable_or_invalid_output_is_a_non_retryable_error(gw, api, content, finish, code):
    route = api.post("/v2/chat/completions").respond(200, json=_completion(content, finish))
    with collect_usage() as used, pytest.raises(AIError) as exc:
        await gw.chat([ChatMessage("user", "x")], json_schema=SCHEMA)
    assert exc.value.code == code and exc.value.retryable is False
    assert route.call_count == 1 and used[0].ok is False and used[0].error_code == code


async def test_chat_accepts_fenced_json_and_reports_refusals(gw, api):
    api.post("/v2/chat/completions").respond(200, json=_completion('```json\n{"counterparty": null, "memo": "tea"}\n```'))
    assert (await gw.chat([ChatMessage("user", "x")], json_schema=SCHEMA)).parsed == {"counterparty": None, "memo": "tea"}
    api.post("/v2/chat/completions").respond(200, json=_completion(None, refusal="I cannot help with that."))
    with pytest.raises(AIError) as exc:
        await gw.chat([ChatMessage("user", "x")])
    assert exc.value.code == "refusal"
    api.post("/v2/chat/completions").respond(200, json={"choices": [], "usage": {}})  # e.g. a usage-only chunk shape
    with pytest.raises(AIError) as exc:
        await gw.chat([ChatMessage("user", "x")])
    assert exc.value.code == "malformed_response"


# --- health, configuration, key hygiene ---------------------------------------------------------


async def test_health_reports_which_expected_models_are_live_without_sending_the_key(gw, api):
    route = api.get("/v2/models").respond(200, json={"object": "list", "data": [
        {"id": "sarvam-prism"}, {"id": "clef"}, {"id": "sarvam-105b"}, {"id": "embeddinggemma-2"}, {"id": "glm5.3"}]})
    report = await gw.health()
    assert "api-subscription-key" not in route.calls.last.request.headers  # public endpoint: no key needed
    assert report["provider"] == "sarvam" and report["available"] and report["reachable"]
    assert report["models"] == {"sarvam-prism": True, "clef": True, "embeddinggemma-2": True, "sarvam-105b": True,
                                "sarvam-105b-conversations": False}
    assert report["missing"] == ["sarvam-105b-conversations"]
    assert report["breakers"]["decide"]["state"] == "closed"
    assert KEY not in json.dumps(report)


@pytest.mark.parametrize("payload", [
    ["sarvam-prism", "clef"], {"models": [{"name": "sarvam-prism"}, {"model": "clef"}]},
    {"sarvam-prism": {"context": 32768}, "clef": {}}])
async def test_health_tolerates_undocumented_catalogue_shapes(gw, api, payload):
    api.get("/v2/models").respond(200, json=payload)
    report = await gw.health()
    assert report["models"]["sarvam-prism"] and report["models"]["clef"] and not report["models"]["sarvam-105b"]


async def test_health_never_raises(gw, api):
    api.get("/v2/models").mock(side_effect=httpx.ConnectError("dns"))
    report = await gw.health()
    assert report["reachable"] is False and report["error"] == "ConnectError" and len(report["missing"]) == 5
    api.get("/v2/models").respond(503, text="down")
    assert (await gw.health())["error"] == "http_503"


async def test_without_a_key_nothing_is_sent_and_callers_get_ai_unavailable(api):
    gateway = SarvamGateway(Settings(env="test", ai_provider="sarvam"))
    assert gateway.available is False and gateway.provider == "sarvam"
    route = api.route().respond(200, json={})
    with pytest.raises(AIUnavailable):
        await gateway.decide("s", {"q": Question("noul", "x?")})
    with pytest.raises(AIUnavailable):
        await gateway.transcribe(_wav(), mime="audio/wav")
    with pytest.raises(AIUnavailable):
        gateway.transcribe_stream()
    assert route.call_count == 0
    await gateway.aclose()


async def test_the_api_key_never_appears_in_repr_errors_or_usage(gw, api):
    api.post("/v2/systemone").respond(403, json={"error": {"code": "invalid_api_key_error", "message": "Invalid API key"}})
    with collect_usage() as used, pytest.raises(AIError) as exc:
        await gw.decide("s", {"q": Question("noul", "x?")})
    for text in (repr(gw), str(exc.value), repr(exc.value), repr(used), repr(vars(gw.breaker("decide")))):
        assert KEY not in text
    assert isinstance(ExtractionResult({"a": 1}), dict)
