# Sarvam AI integration contract (condensed from docs.sarvam.ai, read 2026-12-23)

Sources: the 13 pre-downloaded pages + `models.json`, plus these pages fetched from docs.sarvam.ai: token-factory `models/{sarvam-105b,clef,embeddinggemma-2}`, `token-factory/chat-completions`, `api-reference/chat/chat-completions-v2`, `api-reference/doc-ai/job/{parse,extract,status,results,download-url,upload}`, doc-ai `concepts`, `{parse,extract}/{configuration,response-format}`, `languages-formats-limits`, `resources/troubleshooting`, `speech-to-text/realtime-streaming`, `getting-started/errors-troubleshooting`, `developer-tools/build-with-ai`, `openapi/apis.json`.
"NOT DOCUMENTED" = the docs read are silent. Nothing here was verified against the live API.
Field names are verbatim from the docs. Examples in sections 1, 2, 4, 5 and the Extract result are copied from the docs (shortened); the WS frames, the chat response and the Doc AI status body are composites built from the documented schemas, so their *values* are illustrative.

## 0. Cross-cutting

- Base URL: `https://api.sarvam.ai` (WebSocket: `wss://api.sarvam.ai`). One key for everything; read it from `SARVAM_API_KEY`.
- **Auth header that works everywhere: `api-subscription-key: <key>`.** `Authorization: Bearer <key>` is accepted *only* by speech, text, translation and chat/Token-Factory (`/v2/*`) APIs. Docs say do **not** use Bearer for Document AI.
- **Bad/missing key: `403` (`invalid_api_key_error`) on speech, TTS, `/v2/*`; `401` on Document AI (`/doc-ai/v1`).** Realtime WS: `error` event `invalid_subscription_key` with `status_code` 401, close code `1003`.
- `402` = empty credit balance (`insufficient_quota_error`, "No credits available.") - never retry. `429` = back off (honour `Retry-After` when present); except `seat_budget_exhausted_error` (429, has `error.spend_limits`) where waiting does not help. `500/502/503` = retry with backoff.
- Odia is `od-IN` on STT REST, TTS, Document AI; **`or-IN` on the Realtime STT WebSocket**.
- `GET https://api.sarvam.ai/v2/models` (no key) lists Token Factory models (source of `models.json`).

Three different error bodies - branch on HTTP status and service before parsing:

| Service | Error body |
|---|---|
| STT REST, TTS | `{"error": {"request_id": str\|null, "message": str, "code": str}}`. `code` enum: `invalid_request_error`, `internal_server_error`, `unprocessable_entity_error`, `insufficient_quota_error`, `invalid_api_key_error`, `authentication_error`, `not_found_error`, `rate_limit_exceeded_error`, `model_call_error`, `gateway_timeout_error`, `billing_service_unavailable_error`, `INVALID_REQUEST`, `NOT_FOUND`, `INTERNAL_ERROR`, `VALIDATION_FAILED`, `TIER_LIMIT_REACHED` |
| `/v2/systemone`, `/v2/chat/completions`, `/v2/embeddings` | `{"error": {"message"?, "code"?, "request_id"?, "param"?: str\|null, "spend_limits"?: obj\|null}}` (V2ErrorObject; all fields optional). Extra codes: `model_call_failed` (502), `model_overloaded` (503), `model_rate_limit_exceeded_error` (429), `seat_budget_exhausted_error` (429) |
| Document AI | Flat problem-style object, **no reliable `error` wrapper**: `type`, `title`, `status`, `detail`, `instance`, `errors: [{location, message, value}]\|null`, `code` (e.g. `RESULTS_NOT_READY`), `message`, `request_id`, `retryable: bool`, `job_status` (on 409 from results), `error` (`true`, or on 402/some 403 an object `{code, message, request_id}`). All optional. A direct upload >~100 MiB returns `413` with **no JSON body** |

## 1. Decisions API - `POST https://api.sarvam.ai/v2/systemone`

Auth: `api-subscription-key` or `Authorization: Bearer`. `Content-Type: application/json`. Synchronous JSON, no streaming. Models (case-sensitive): `sarvam-prism` (text only), `clef` (text + images).

Request body:

| Field | Type | Req | Notes |
|---|---|---|---|
| `model` | string | yes | `sarvam-prism` \| `clef`. Missing -> `400`; unknown -> `404` |
| `state` | string \| object \| array | yes | Objects/arrays are rendered as compact JSON. `""` allowed; missing or `null` -> `422`. Never truncated |
| `questions` | object: your question ID -> question | yes | At least one; no cap on count. Answers come back under the same IDs |
| `images` | array of strings | no, **`clef` only** | Each a base64 **data URI**, e.g. `"data:image/jpeg;base64,/9j/4AAQ..."`. Top-level field, sibling of `state`. Remote `http(s)` URLs -> `400`. Not in the OpenAPI schema or the Python SDK signature (documented only on the Clef model page) |

Each question accepts **only** `type`, `instructions`, `criteria` - any other key (incl. typo `instruction`) -> `422`.

| `type` | `instructions` (string \| object \| array) | `criteria` | Limits |
|---|---|---|---|
| `noul` | required unless `criteria` given | optional `{"true": "...", "false": "..."}` (only those keys) | needs `instructions`, `criteria`, or both |
| `choice` | optional (recommended) | **required** object `{option_id: description}`; `null`/empty description = bare ID shown | prism 2-255 options; clef 1-255 |
| `score` | optional (recommended) | **required array** of level descriptions, lowest first (object -> `422` on clef) | prism 2-10 levels; clef 1-10 |

On clef: "Always send `instructions` (or `noul` criteria). The question ID is not used as the question."

Minimal request / response:
```json
{"model": "sarvam-prism",
 "state": "My Stripe integration stopped working and all checkout payments are failing.",
 "questions": {
   "urgent":     {"type": "noul",   "instructions": "Is this urgent and revenue-impacting?"},
   "department": {"type": "choice", "instructions": "Which team should handle this?",
                  "criteria": {"billing": "Payments or invoices", "sales": "New business enquiries", "technical": "Bugs or outages"}},
   "severity":   {"type": "score",  "instructions": "Rate the severity.",
                  "criteria": ["trivial", "minor", "moderate", "major", "critical"]}}}
```
```json
{"model": "sarvam-prism",
 "answers": {
   "urgent":     {"type": "noul", "noul": 0.9782},
   "department": {"type": "choice", "choice": "billing", "confidence": 0.7065,
                  "probabilities": {"billing": 0.8044, "sales": 0.0087, "technical": 0.1869}},
   "severity":   {"type": "score", "score": 3.8321, "confidence": 0.916,
                  "legend": {"0": "trivial", "1": "minor", "2": "moderate", "3": "major", "4": "critical"},
                  "probabilities": {"0": 0.0026, "1": 0.0033, "2": 0.0115, "3": 0.1245, "4": 0.8581}}},
 "usage": {"input_tokens": 153, "output_tokens": 0}}
```
Response fields (all required): `model`, `answers` (map by your question ID), `usage.input_tokens`, `usage.output_tokens` (always `0`).
- `noul`: `{type, noul}` - `noul` is P(yes), 0-1. There is no `probabilities` map for noul.
- `choice`: `{type, choice, confidence, probabilities}` - `choice` = top option ID; `probabilities` keyed by your option IDs verbatim, sums to 1; `confidence` = `(p_top - 1/n) / (1 - 1/n)` (not a probability).
- `score`: `{type, score, confidence, legend, probabilities}` - `score` = expected level (float, 0-based, sum of index x p); `probabilities` and `legend` keyed `"0"`, `"1"`, ... (strings) in your order.
- Threshold on the probability (`noul`, or `probabilities[choice]`), **not** on `confidence`; prism calibration figures refer to the probability.

Limits and behaviour:

| | `sarvam-prism` | `clef` |
|---|---|---|
| Token limit | 32,768 **per question** (state + that question + options) | 65,536 **per request** (state + all questions + options + images) |
| Over limit | `422`, whole request fails, names the question | `400 invalid_request_error` ("the prompt needs N tokens ... holds at most 65536") |
| `images` | refused: URL -> `400`, inline -> `422` | base64 data URIs; URL or unreadable image -> `400` |
| `temperature` | `422` | `422` |
| `max_tokens`, `stream` | `422` | accepted and ignored |
| Repeatability | probabilities vary slightly; top answer stable; choice order irrelevant | identical requests -> identical probabilities |
| Price | Rs 4 / 1M input tokens | Rs 20 / 1M input tokens |

- Timeout: 60 s per request, else `503 model_overloaded` -> split questions across requests before retrying.
- clef extras: `chat_template_kwargs` must be empty/absent (non-empty -> `400`); `videos` and unknown top-level fields are ignored. Image MIME types / count / size limits: NOT DOCUMENTED (only the token budget).
- State is counted once per request for billing however many questions.

Errors: `400` invalid JSON / body not an object / `model` missing or not a string / image URL; `402` `insufficient_quota_error`; `403` `invalid_api_key_error`; `404` `not_found_error` (unknown model); `422` `unprocessable_entity_error` (missing `state`/`questions`, empty `questions`, bad `type`/key, option/level counts, refused generation field, over-long question) with `param` = path such as `questions.urgent.noul.instruction`; `429` `rate_limit_exceeded_error`; `500` `internal_server_error`; `502` `model_call_failed`; `503` `model_overloaded`. Reference types the `402/403/429/502/503` bodies as `any` - parse defensively.

## 2. Speech to text REST - `POST https://api.sarvam.ai/speech-to-text`

Auth: `api-subscription-key` (reference lists only this; Bearer is said to be accepted on speech APIs). `Content-Type: multipart/form-data`. Synchronous. **Max audio 30 seconds** (longer needs Batch `POST /speech-to-text/job/v1`, up to 2 h/file, 20 files/job). Max file size in bytes and the error for >30 s: NOT DOCUMENTED.

| Form field | Type | Default | Values / notes |
|---|---|---|---|
| `file` | file | required | WAV, MP3, AAC, AIFF, OGG, OPUS, FLAC, MP4/M4A, AMR, WMA, WebM, PCM. Codec auto-detected. Best at 16 kHz; multi-channel is merged to mono |
| `model` | enum | `saaras:v4` | `saaras:v4` \| `saaras:v3` (legacy). Send explicitly |
| `mode` | enum | `transcribe` | `transcribe` (native script, normalized numbers) \| `translate` (to English) \| `verbatim` (no normalization, fillers kept) \| `translit` (Latin script) \| `codemix` (English words in Latin, Indic in native script) |
| `language_code` | enum | optional | `unknown` (auto-detect), `hi-IN`, `bn-IN`, `kn-IN`, `ml-IN`, `mr-IN`, `od-IN`, `pa-IN`, `ta-IN`, `te-IN`, `en-IN`, `gu-IN`, `as-IN`, `ur-IN`, `ne-IN`, `kok-IN`, `ks-IN`, `sd-IN`, `sa-IN`, `sat-IN`, `mni-IN`, `brx-IN`, `mai-IN`, `doi-IN` |
| `keyterms` | list of string | - | **Keyterm prompting.** One form field holding a **JSON-encoded array**: `keyterms=["Sarvam","New Delhi","Vistaar"]`. Max 50 terms, 64 chars each; a phrase is one item (no comma-separated string). `saaras:v4` only. Bias, not a guarantee. Do **not** use the older `keyterm` / `hotwords` fields |
| `timestamp_granularity` | enum | - | `word` (v4 only; modes transcribe/codemix/verbatim/translit; otherwise `400`) \| `segment` |
| `with_timestamps` | bool | - | Legacy; use `timestamp_granularity` |
| `input_audio_codec` | enum | - | Needed only for raw PCM: `pcm_s16le` (16 kHz, mono, 16-bit). `pcm_l16`/`pcm_raw` not supported on REST. Enum: `wav, x-wav, wave, mp3, mpeg, mpeg3, x-mp3, x-mpeg-3, aac, x-aac, aiff, x-aiff, ogg, opus, flac, x-flac, mp4, x-m4a, amr, x-ms-wma, webm, pcm_s16le, pcm_l16, pcm_raw` |

There is no `prompt` field on REST (only on the realtime WS). No diarization on REST.

```python
r = await client.post("https://api.sarvam.ai/speech-to-text",
    headers={"api-subscription-key": KEY},
    files={"file": ("audio.wav", audio_bytes, "audio/wav")},
    data={"model": "saaras:v4", "mode": "transcribe", "language_code": "hi-IN",
          "keyterms": json.dumps(["Sarvam", "New Delhi"])})
```
Response 200:
```json
{"request_id": "20250101_0a1b2c3d-...", "transcript": "नमस्ते, आप कैसे हैं?", "language_code": "hi-IN",
 "words": [{"text": "नमस्ते,", "start": 0.018, "end": 0.667}]}
```
| Field | Type | Notes |
|---|---|---|
| `request_id` | string\|null | required |
| `transcript` | string | required |
| `language_code` | string\|null | BCP-47 of the predominant language; `null` if none detected |
| `language_probability` | float\|null, optional | 0-1; present only when `language_code` was omitted or `unknown` |
| `words` | optional list of `{text, start, end}` | only with `timestamp_granularity=word`; `start`/`end` seconds (3 dp) or `null` |
| `segments` | optional list of `{text, start, end}` | only with `timestamp_granularity=segment`; usually one segment on REST |
| `timestamps` | optional `{words[], start_time_seconds[], end_time_seconds[]}` | legacy, only with `with_timestamps=true` |

Errors: `400` (all validation errors - **STT returns 400, not 422**), `402`, `403`, `429`, `500`, `503`. Body = STT/TTS shape in section 0. (The central errors page also lists a `429 audio_duration_busy_error` "gateway is busy reading audio duration" - retry after a short backoff.)

## 3. Speech to text realtime - `wss://api.sarvam.ai/speech-to-text-realtime/ws`

(Legacy `GET /speech-to-text/ws` exists with a different frame format - do not mix them up.)
Auth: header `Api-Subscription-Key: <key>`; browsers use WebSocket subprotocol `api-subscription-key.<key>` (server echoes it). No Bearer documented.

Query parameters (all values are strings on the URL):

| Param | Default | Values / notes |
|---|---|---|
| `language_code` | **required** | `auto`, `en-IN`, `hi-IN`, `bn-IN`, `kn-IN`, `ml-IN`, `mr-IN`, **`or-IN`**, `pa-IN`, `ta-IN`, `te-IN`, `gu-IN`, `as-IN`, `ur-IN`, `ne-IN`, `kok-IN`, `ks-IN`, `sd-IN`, `sa-IN`, `sat-IN`, `mni-IN`, `brx-IN`, `mai-IN`, `doi-IN`. Note `auto` here vs `unknown` on REST |
| `model` | `saaras:v4` | `saaras:v4` \| `saaras:v3-realtime` (legacy) |
| `stream_type` | `balanced` | `fast` (lowest-latency partials) \| `balanced` \| `simulated` (no partials) |
| `mode` | `transcribe` | same 5 modes; applies to the **final** transcript only - partials are always plain transcription |
| `endpointing` | `vad` | `vad` \| `manual` |
| `encoding` | `linear16` | `linear16` \| `linear32` \| `mulaw` \| `alaw`. **Raw PCM, mono only** - no WAV/MP3/Opus containers |
| `sample_rate` | `16000` | `8000` \| `16000` only; anything else closes with `4000` |
| `threshold` | `0.3` | VAD sensitivity 0.0-1.0 (vad only) |
| `silence_duration_ms` | `1000` | end-of-turn silence (vad only) |
| `prefix_padding_ms` | `300` | audio kept before speech start (vad only) |
| `min_speech_duration_ms` | `250` | (vad only) |
| `return_timestamps` | `false` | `true` adds `start_s`/`end_s` per utterance to `transcript.final` |
| `timestamp_granularity` | none | only `word`; v4 only, not with `mode=translate`; connect-time only |
| `prompt` | none | terminology hint for the final transcript |
| `keyterms` | none | JSON-encoded array string, up to 50 terms x 64 chars; v4 only |

Client -> server (JSON text frames, discriminated by `event`):
```json
{"event": "audio_input", "audio": "<base64 raw PCM>"}
{"event": "speech_start"}
{"event": "speech_end"}
{"event": "flush"}
{"event": "config.update", "language_code": "...", "prompt": "...", "mode": "...", "stream_type": "fast|balanced", "endpointing": "vad|manual", "threshold": 0.3, "silence_duration_ms": 1000, "min_speech_duration_ms": 250}
{"event": "end"}
{"event": "ping"}
```
- Audio may also be sent as **binary WebSocket frames** of raw audio bytes (stated in the guide; the AsyncAPI spec only lists the JSON form).
- Chunk ~100 ms (3,200 bytes at 16 kHz/16-bit mono). Per-frame cap: 500 ms = 16,000 bytes at 16 kHz mono on `stream_type=fast` -> non-fatal `chunk_too_large`. Cap on other stream types: NOT DOCUMENTED.
- `speech_start` / `speech_end` / `flush` are **`endpointing=manual` only**. `flush` force-finalizes buffered audio without `speech_end`.
- **End of stream:** send `{"event":"end"}`; server finalizes any pending utterance, sends remaining transcripts, then `session.end`. **The server does not close the socket** - keep reading until `session.end`, then close from the client.
- Keepalive: no audio for 60 s -> fatal `inactivity_timeout` (close `1008`). Send audio or `ping`.
- `config.update`: `language_code`, `mode`, `prompt`, `stream_type`, `endpointing` apply at the next utterance boundary; VAD knobs apply immediately. `encoding`, `sample_rate`, `return_timestamps`, `timestamp_granularity` are connection-only. Switching `stream_type` to/from `simulated` is rejected. Values in `config.update` are **not** range-checked.

Server -> client (JSON, discriminated by `event`):
```json
{"event": "session.begin", "request_id": "...", "config": {"model": "...", "language_code": "...", "encoding": "...", "sample_rate": 16000, "stream_type": "...", "mode": "...", "prompt": "...", "turn_detection": "vad", "threshold": 0.3, "prefix_padding_ms": 300, "silence_duration_ms": 1000, "min_speech_duration_ms": 250, "return_timestamps": false, "timestamp_granularity": "word"}}
{"event": "vad.speech_start", "utterance_idx": 0, "confidence": 0.9}
{"event": "vad.speech_end", "utterance_idx": 0, "confidence": 0.9}
{"event": "transcript.partial", "utterance_idx": 0, "text": "...", "language": "hi-IN"}
{"event": "transcript.final", "utterance_idx": 0, "text": "...", "language": "gu-IN", "language_confidence": 0.98, "start_s": 0.0, "end_s": 2.1, "words": [{"text": "...", "start": 0.061, "end": 0.583}]}
{"event": "config.updated", "applied": ["mode=verbatim"], "config": {}}
{"event": "pong"}
{"event": "session.end", "request_id": "...", "total_duration_s": 12.3, "total_utterances": 2, "audio_duration_s": 10.1}
{"event": "error", "code": "...", "is_fatal": true, "message": "...", "status_code": 400}
```
- Required: `session.begin` {event, request_id}; vad events {event, utterance_idx}; partial/final {event, utterance_idx, text}; `config.updated` {event, applied}; `session.end` {event, request_id}; `error` {event, code, is_fatal, message}. Everything else is optional.
- `session.begin.config` echoes endpointing as **`turn_detection`**, not `endpointing`. `timestamp_granularity` is absent unless word timestamps are on.
- `language` (and `language_confidence` on final) appear only with `language_code=auto`. No `confidence` on transcripts. `start_s`/`end_s` only with `return_timestamps=true`; `words` only with `timestamp_granularity=word` (seconds from stream start, may be `null`).
- No partials on `simulated`. `session.end.audio_duration_s` is the billed quantity. Max session duration: mentioned as a close reason, value NOT DOCUMENTED.
- The AsyncAPI spec types float fields (`confidence`, `threshold`, `start_s`, `end_s`, `language_confidence`, durations, word `start`/`end`) as `string` titled `float`; guide examples show JSON numbers. Parse leniently (accept number or numeric string).

Errors: `error` event, then for fatal errors a close frame.
| `error.code` | Fatal | Meaning |
|---|---|---|
| `invalid_request` | yes | missing/invalid connect param (no `language_code`, bad `sample_rate`/`encoding`, out-of-range `threshold`/`keyterms`, `keyterms` on v3-realtime, bad `timestamp_granularity` combo); `status_code` 400, sent **instead of** `session.begin`, close `4000` |
| `invalid_model` | yes | close `4000` |
| `invalid_subscription_key` | yes | `status_code` 401, close `1003` |
| `inactivity_timeout` | yes | `status_code` 408, close `1008` |
| `invalid_config` | no | rejected `config.update`; previous config kept |
| `chunk_too_large` | no | frame over cap; session stays open |

Close codes: `1003` invalid key / rate limit / quota; `1008` inactivity; `1011` internal error (retry with backoff); `4000` application rejection (bad model/param, account not enabled, backend unavailable). Close reason is capped at 123 bytes - read `status_code` from the `error` event (`401, 403, 503, 400, 408, 413, 500`).

## 4. Text to speech REST - `POST https://api.sarvam.ai/text-to-speech`

Auth: `api-subscription-key`. `Content-Type: application/json`. Synchronous; response is JSON with base64 audio.
**Field names are `text` (a single string) and `language_code`** - there is no `inputs` array or `target_language_code` in the current reference/OpenAPI.

| Field | Type | Default | Range / values |
|---|---|---|---|
| `text` | string | required | 1-2,500 characters. Code-mixed OK; write Indic words in native script |
| `language_code` | enum | required | `bn-IN, en-IN, gu-IN, hi-IN, kn-IN, ml-IN, mr-IN, od-IN, pa-IN, ta-IN, te-IN` |
| `model` | enum | **`bulbul:v3` when omitted** | `bulbul:v4-flash` \| `bulbul:v3` - always send explicitly |
| `speaker` | string | v4-flash: `shubh_enhi_ads`; v3: `shubh` | Case-sensitive, lowercase, must belong to the chosen model, else `400` listing valid speakers |
| `pace` | float | 1.0 | 0.5-2.0 (out of range -> `400`) |
| `pitch` | float | 0.0 | -0.5-0.5 (`400` outside) |
| `loudness` | float | 1.0 | 0.1-2.5 (`400` outside) |
| `temperature` | float | 0.6 | 0.01-1.0 |
| `speech_sample_rate` | int | 22050 | 8000, 16000, 22050, 24000, 32000, 44100, 48000 |
| `output_audio_codec` | enum | `wav` | `mp3, linear16, mulaw, alaw, opus, flac, aac, wav`. `opus` only at 8000/16000/24000/48000 Hz - at the default 22050 it returns `400` |
| `enable_preprocessing` | bool | false | normalizes English words, numbers, dates |
| `dict_id` | string | - | pronunciation dictionary, `p_` + 8 hex; unknown -> `404` |
| `enable_cached_responses` | bool | false | beta, not guaranteed |

Voice rules for `bulbul:v4-flash`: 200+ persona IDs, mostly `<name>_<language>_<style>` (e.g. `simran_en_customer`, `ishita_hi_ads`, `shubh_hi_devotional`); middle token is `hi|en|bn|gu|kn|mr|pa|ta|te` or `enhi` (English-Hindi code-mixed). v3 short names (`shubh`, `ritu`, ...) are **not valid** on v4-flash and vice versa. Persona catalog covers Hindi, English, Bengali, Gujarati, Kannada, Marathi, Punjabi, Tamil, Telugu - **no Malayalam or Odia personas**, although the endpoint accepts all 11 `language_code` values on both models. The full ID list is the `speaker` enum in `sdocs/api-reference_text-to-speech_convert.md`. Whether a persona's language tag must match `language_code`: NOT DOCUMENTED.

```json
{"text": "नमस्ते, सर्वम AI में आपका स्वागत है।", "language_code": "hi-IN", "model": "bulbul:v4-flash", "speaker": "ishita_hi_ads"}
```
Response 200: `{"request_id": "20250101_0a1b...", "audios": ["UklGRiQAAABXQVZF..."]}`
- `request_id` string|null; `audios` list of base64 strings in the `output_audio_codec` format (WAV by default). Decode before use; docs samples use `audios[0]` (cURL) and `audios.join("")` (TS). Number of items for one `text`: NOT DOCUMENTED (examples show one).
- Errors: `400`, `402`, `403`, `422`, `429`, `500` (STT/TTS error shape). Streaming variants (`POST /text-to-speech/stream`, WS) accept only 8000/16000/22050/24000 Hz - not covered here.

## 5. Embeddings - `POST https://api.sarvam.ai/v2/embeddings`

OpenAI-compatible. Auth: `api-subscription-key` (cURL examples), or the OpenAI SDK with `base_url="https://api.sarvam.ai/v2"` and `api_key=<key>` (i.e. Bearer). Model: `embeddinggemma-2`. **No API-reference page and no path in `openapi/apis.json`** - everything below is from the two guide pages and `models.json`.

| Field | Req | Notes |
|---|---|---|
| `model` | yes | `embeddinggemma-2` |
| `input` | yes | string, or list of strings. Empty list -> `400`. Each string <= 8,192 tokens |
| `encoding_format` | no | `float` (default) or `base64` (base64 of 768 little-endian float32) |
| `dimensions` | - | **not supported; any value -> `400`**. Truncate to first N and re-normalize client-side |

**Task prefixes are required and are NOT added by the API** (retrieval quality drops without them). Prepend to every string:
- Query: `task: search result | query: ` + text
- Document: `title: none | text: ` + text (or `title: {title} | text: `)
- Others: `task: question answering | query: `, `task: fact checking | query: `, `task: classification | query: `, `task: clustering | query: `, `task: sentence similarity | query: `, `task: code retrieval | query: `

```json
{"model": "embeddinggemma-2", "input": ["task: search result | query: how do I reset my password", "title: none | text: To reset your password, open Settings > Security."]}
```
```json
{"object": "list", "model": "embeddinggemma-2",
 "data": [{"object": "embedding", "index": 0, "embedding": [0.0061, 0.0338]}, {"object": "embedding", "index": 1, "embedding": [0.0139, 0.0393]}],
 "usage": {"prompt_tokens": 33, "total_tokens": 33, "completion_tokens": 0}}
```
- 768 dims, unit length (dot product = cosine). Order matches `input`; `data[i].index` gives the position. Text only.
- The 8,192-token limit is checked against an **estimate** (~1.25 tokens per English word) *before* tokenizing: keep each string under ~6,500 English words. One over-long string fails the **whole request** (`400`: "Estimated tokens (...) exceed the context window of 8192"). Estimate behaviour for Indic scripts: NOT DOCUMENTED.
- **Max strings per request / max total tokens per request: NOT DOCUMENTED.**
- Errors: `400 invalid_request_error` (too long, empty list, `dimensions`), `400`/`404` wrong model-endpoint pairing, `403 invalid_api_key_error`, `429 rate_limit_exceeded_error`. Error body shape not shown; assume the V2 shape. Price Rs 2 / 1M input tokens.

## 6. Chat completions - `POST https://api.sarvam.ai/v2/chat/completions` (`sarvam-105b`)

OpenAI-compatible. Auth: `api-subscription-key` **or** `Authorization: Bearer <key>` (OpenAI SDK works with `base_url="https://api.sarvam.ai/v2"`). Legacy `POST /v1/chat/completions` also serves the model - use V2. `sarvam-105b`: 128K context, text only, tools supported. (`sarvam-105b-conversations`: 32K, reasoning always off.)

| Field | Notes for `sarvam-105b` |
|---|---|
| `model` | required, case-sensitive; unknown -> `404` |
| `messages` | required, non-empty. Roles `system`, `developer`, `user`, `assistant`, `tool`. Content string (or parts array; images not supported on this model) |
| `max_tokens` | **Set explicitly.** Sources conflict on the default (see open questions). Plan caps: Starter 4096 / Pro 16384 / Business 128000. Includes reasoning tokens |
| `reasoning_effort` | enum `none, low, medium, high, max`. On 105b reasoning is **on by default at `low`**; catalog lists `none, low, medium, high` and says disable with `"none"`; the guide says pass `null` |
| `temperature` | 0-2. Default 1.0 with reasoning on, 0.6 off (model page) - send explicitly |
| `top_p` | >0-1 (reference default 0.95) |
| `stream` | `true` -> SSE `data: {chat.completion.chunk}` lines ending `data: [DONE]` |
| `stream_options` | `{"include_usage": true}`, only with `stream: true` (else `400`), top-level only. Final usage chunk has `choices: []` - never index `choices[0]` blindly |
| `tools` | `[{"type": "function", "function": {"name", "description"?, "parameters"?: JSON Schema}}]` |
| `tool_choice` | `"auto"` (default with tools) \| `"none"` \| `"required"` \| `{"type":"function","function":{"name":"..."}}`. `required` with empty `tools`, or naming an unlisted function -> `400` |
| `parallel_tool_calls` | `false` = one tool call per turn |
| `response_format` | `{"type":"text"}` (default) \| `{"type":"json_object"}` (valid JSON, no schema) \| `{"type":"json_schema","json_schema":{"name": str (alnum/_/-), "schema": {...}, "strict"?: bool (default false), "description"?: str}}` |
| `stop` | string or array, up to 4 (more -> `400`) |
| `n` | `1` only; higher -> `400` (`'n' must be at most 1.`) |
| `seed`, `frequency_penalty`/`presence_penalty` (-2..2), `top_k` (>=1 or -1; 0 rejected), `repetition_penalty` (>0..2), `logprobs`/`top_logprobs` (supported on 105b) | optional |
| `extra_body` | merged; must not duplicate a documented top-level field (`400`) |
| `functions` / `function_call` | legacy - `400` on V2 |

```json
{"model": "sarvam-105b", "messages": [{"role": "user", "content": "What is the capital of India?"}], "max_tokens": 1024}
```
```json
{"id": "chatcmpl-abc123", "object": "chat.completion", "created": 1699000000, "model": "sarvam-105b",
 "choices": [{"index": 0, "finish_reason": "stop",
   "message": {"role": "assistant", "content": "...", "reasoning_content": "...",
     "tool_calls": [{"id": "call_abc123", "type": "function", "function": {"name": "get_weather", "arguments": "{\"city\": \"Mumbai\"}"}}]}}],
 "usage": {"prompt_tokens": 15, "completion_tokens": 25, "total_tokens": 40,
   "completion_tokens_details": {"reasoning_tokens": 0}, "prompt_tokens_details": {"cached_tokens": 0}}}
```
- `message.content` is `null` on tool calls; `function.arguments` is a **JSON string**; structured output also arrives as a JSON string in `content`. Optional: `message.refusal`, `message.reasoning_content`, `choices[].logprobs`, `service_tier`, `system_fingerprint`. `prompt_tokens_details` is `null` on a cache miss.
- `finish_reason`: `stop | length | tool_calls | content_filter | function_call`.
- **Reasoning eats `max_tokens`:** a small budget yields `finish_reason: "length"` with empty `content` and only `reasoning_content`. For short/JSON replies disable reasoning or budget generously. Streaming emits `delta.reasoning_content` first, then `delta.content`.
- Tool result turn: append the assistant message with `tool_calls`, then `{"role": "tool", "tool_call_id": "...", "content": "<string>"}`.
- Errors (V2 shape): `400 invalid_request_error` (bad types, unsupported params, context-window guard = prompt + requested completion budget over the limit), `402`, `403 invalid_api_key_error` (never 401 in practice), `404`, `413` (serialized body > 10,485,760 bytes), `429`, `502 model_call_failed`, `503 model_overloaded`.
- `x-session-affinity` header is accepted but ignored on 105b. Price Rs 10 input / Rs 0.25 cached input / Rs 25 output per 1M tokens.

## 7. Document AI (model `sarvam-vision-v1`) - base `https://api.sarvam.ai/doc-ai/v1`

Auth: **`api-subscription-key` only** (no Bearer); bad key -> **`401`**. **Always job-based/asynchronous.** Flow: submit (creates **and** starts the job in one call) -> poll status -> fetch results JSON and/or a download URL. There is no separate "start" call. A presigned pre-upload step exists but is optional. Parse and Extract share the status/results/download endpoints.

**(a) Optional pre-upload** - `POST /doc-ai/v1/job/upload` (JSON): `{"content_type"?: "application/pdf", "filename"?: str (<=255 chars)}` -> `201 {"upload_id", "method" (e.g. "PUT"), "url", "expires_at" (~1 h), "headers"?: {..}}`. Then send the bytes with that `method`/`url`/`headers` (no API key), and pass `upload_ids=<id>[,<id>...]` instead of `file`. An `upload_id` works once (reuse -> `404 UPLOAD_NOT_FOUND`; used before upload -> `400 UPLOAD_NOT_COMPLETED`). Needed only for files over ~100 MiB or split upload/submit; max 300 pending uploads per org.

**(b) Submit Parse** - `POST /doc-ai/v1/job/parse`, `multipart/form-data`, optional header `Idempotency-Key`.

| Field | Default | Notes |
|---|---|---|
| `file` | - | repeat the part for several files (<=10). Send exactly one of `file`, `upload_ids`, `source_url` |
| `upload_ids` | - | comma-separated |
| `source_url` | - | public `https` URL, repeatable up to 10. Errors `400 SOURCE_URL_INVALID` / `SOURCE_URL_FORBIDDEN` / `SOURCE_URL_EXCLUSIVE`, `502 SOURCE_URL_UNREACHABLE` |
| `language` | `indic` (Indic OCR) | BCP-47 (`hi-IN`, `en-IN`, ... Odia = `od-IN`). **The field is `language`; `language_code` is silently ignored.** Send `en-IN` for English |
| `output_format` | `html` | `html` \| `md` \| `json`. **`markdown` -> `400`** |
| `content_type` | `printed` | `printed` \| `handwritten` \| `mixed` (else `400`). This is the text kind, not a MIME type |
| `model` | `sarvam-vision-v1` | only that value; anything else incl. `sarvam-vision` -> `400 MODEL_INVALID` |
| `config_id` | - | saved Parse config; an unknown ID is silently ignored |
| `digital_text` / `text_layout` / `anchoring` | false | `text_layout` needs `digital_text=true` (`400 TEXT_LAYOUT_REQUIRES_DIGITAL_TEXT`) |
| `auto_orient` | true | |
| `webhook_url`, `webhook_secret` | - | https public URL (<=2048 bytes; bad -> `422 WEBHOOK_URL_INVALID`); secret 32-512 bytes signs `Akshar-Signature: v1=<hex>` (HMAC-SHA256); dedupe on `Akshar-Event-Id`; at-least-once, retried 72 h |

**(c) Submit Extract** - `POST /doc-ai/v1/job/extract`, `multipart/form-data`, optional `Idempotency-Key`.

| Field | Default | Notes |
|---|---|---|
| `file` / `upload_ids` | - | exactly one of them (no `source_url` documented for Extract). Several files are read together -> **one merged result** |
| `schema` | - | **JSON string** (not an object). Exactly one of `schema` / `config_id`. (Reference adds: with neither, send `instructions` and a schema is generated and returned as `generated_schema`; the configuration page says neither -> `400`.) |
| `config_id` | - | saved Extract config; unknown -> `404`. Does not store `mode` |
| `instructions` | - | <= 8,000 chars (`400 INSTRUCTIONS_TOO_LONG`) |
| `language` | `indic` | as Parse |
| `mode` | `basic` | `basic` \| `advanced` (second whole-document pass; slower, dearer) |
| `output_format` | `json` | `json` \| `csv` \| `xlsx` |
| `model` | `sarvam-vision-v1` | as Parse |
| `auto_orient` | true | |
| `classification` | false | `true` -> `400 CLASSIFICATION_NOT_SUPPORTED` |

Extraction schema format (JSON-Schema subset): root `{"type": "object", "properties": {...non-empty...}}`; every field needs `type` in `string | number | integer | boolean | object | array`; `object` needs `properties`, `array` needs `items`; `description` recommended; optional `enum`. Max nesting 12, max 1 MiB. Anything else -> `400`. A field not found returns `null`.
```bash
curl -X POST https://api.sarvam.ai/doc-ai/v1/job/extract -H "api-subscription-key: $SARVAM_API_KEY" \
  -F file=@./invoice.pdf -F language="hi-IN" -F output_format="json" \
  -F schema='{"type":"object","properties":{"invoice_number":{"type":"string","description":"Invoice number"}}}'
```
Submit response (both), **`201`**: `{"job_id": "019ff577-...", "status": "pending", "run_id": "019ff578-..."}`

**(d) Poll** - `GET /doc-ai/v1/job/{job_id}/status` -> `200`:
```json
{"job_id": "...", "status": "running", "pipeline": "digitise", "created_at": "...", "updated_at": "...", "run_id": "...", "results_url": "...",
 "usage": {"pages_total": 1, "pages_processed": 0, "pages_succeeded": 0, "pages_failed": 0},
 "documents": [{"status": "...", "filename": "...", "language": "...", "error": {"code": "...", "message": "...", "retryable": true, "doc_url": "..."}}],
 "error": {"code": "...", "message": "...", "retryable": true, "doc_url": "..."}}
```
Required: `job_id`, `status`, `usage`, `created_at`, `updated_at`. States (lowercase): `pending` -> `running` -> terminal `completed | partially_completed | failed | rejected`. `pipeline` is `digitise` for Parse, `extract` for Extract. Failure codes: `DOCUMENT_UNREADABLE`, `DOCUMENT_TOO_LARGE`, `OCR_FAILED`, `EXTRACTION_FAILED`, `PROCESSING_TIMEOUT`, `SERVICE_UNAVAILABLE`, `PROCESSING_FAILED`. Poll every few seconds (docs use 5 s). Errors `400` malformed id, `401`, `404`.

**(e) Results** - `GET /doc-ai/v1/job/{job_id}/results` (query `format`: `json` default \| `md` \| `html` \| `zip` \| `csv` \| `xlsx`; `include`: `details|words|boxes|sources`). **Responds gzip-compressed even without `Accept-Encoding`** (httpx decodes it). Before a terminal state -> `409 RESULTS_NOT_READY` (body has `job_status`). On a `failed` job it still returns `200` with the error in `documents[].error`.
- Extract (`type: "extract"`):
```json
{"job_id": "...", "type": "extract", "status": "completed", "version": 1,
 "usage": {"pages_total": 2, "pages_processed": 2, "pages_succeeded": 2, "pages_failed": 0},
 "result": {"policy_number": "ABC-1234", "sum_insured": 500000},
 "annotations": {"policy_number": {"confidence": 0.98, "sources": [{"page_num": 1, "document_id": "019fb7da-...", "filename": "policy.pdf", "bbox_norm": [0.2052, 0.0664, 0.2975, 0.1008]}]}},
 "source_map": {"019fb7da-...:1": {"document_id": "019fb7da-...", "filename": "policy.pdf"}},
 "documents": [{"filename": "policy.pdf", "page_count": 2, "status": "completed", "language": "en-IN"}]}
```
  `annotations` mirrors `result` with each leaf replaced by `{confidence (0-1), sources[]}`; not-found = `null` value, `confidence` 0, no sources. Some sources carry `region_norm` instead of `bbox_norm`. `version` is the result version, not the config version.
- Parse (`type: "digitise"`): `{job_id, type, status, usage, documents: [{filename, page_count, language, status, partial, warnings, pages: [{page_num (from 1), status, image_width, image_height, blocks: [{block_id: "p1-b1", text, layout_tag: "section-title"|"paragraph"|"table"|"header"|..., reading_order (from 1), coordinates: {x1,y1,x2,y2} (pixels), bbox_norm: [x1,y1,x2,y2] (0-1)}]}]}]}`. Tables come back in `text` as an HTML `<table>`. Rebuild text by sorting on `page_num`, then `reading_order`. This JSON is returned whatever `output_format` was.

**(f) Download** - `GET /doc-ai/v1/job/{job_id}/download-url` -> `200 {"method": "GET", "url": "https://...", "expires_at": "...", "headers"?: {..}}`. Fetch `url` with **no API key** before `expires_at`. Parse: ZIP with `manifest.json` + `<uploaded-name>/<name>.md|.html` + `metadata/page_NNN.json` (for `json` output: just the `.json` + manifest). Extract: the CSV/XLSX file, or for JSON output a ZIP with `extraction.json`. `409` if not terminal or the job `failed`/`rejected`.

Limits: Parse **20 pages/request**; Extract **500 pages/request**; 10 files/request; 100 MiB (104,857,600 bytes) per file and ~100 MiB per direct-`file` request; formats PDF, JPEG, PNG, TIFF, `.docx`, ZIP (flat archive of JPG/PNG only); GIF rejected (`400 INPUT_TYPE_UNSUPPORTED`); damaged file `400 INPUT_INVALID`; `413 FILE_TOO_LARGE`. Job submissions/min: Parse 200/300/400/400, Extract 30/50/60/60 (PAYG/Pro/Growth/Business). Status+results+download calls: 6,000/min per org. `429` carries `Retry-After` and `retryable: true`. Retention 8 days. `Idempotency-Key`: same key + same request returns the original job; same key + changed request -> `409 IDEMPOTENCY_KEY_REUSED`. Other errors: `402`/`403` billing or entitlement, `404` unknown job/upload/config, `503` billing service unavailable (retry).

## Open questions / ambiguities

1. **105b `max_tokens` default** - V2 reference says `2048`; the guide says omitting it on V2 (except `glm5.3`) generates until the context limit; `models.json` says `16384`. Always send it.
2. **105b default `temperature`** - reference `1`; model page 1.0 (reasoning on) / 0.6 (off); `models.json` `0.5`. Always send it.
3. **Disabling 105b reasoning** - `models.json` says `{"reasoning_effort": "none"}`; guides say `reasoning_effort: null`; the V2 reference lists `none` as turning thinking off only for other models. Needs a live check. `max` is in the enum but not in 105b's catalog efforts.
4. **105b feature matrix** - the V2 feature-support table (streaming / tools / `response_format`) lost its tick icons in the markdown export; support is asserted in prose and `supports_tools: true`, not by the table. Whether `response_format` works with reasoning on for 105b is NOT DOCUMENTED (for `qwen38-27b` the JSON lands in the reasoning trace unless thinking is off).
5. **clef images** - documented only on the Clef model page; absent from the OpenAPI `SystemOneRequest` and from `models.json` (`supports_image_input: false`, `input_media: {}`). Allowed MIME types, image count and size are NOT DOCUMENTED.
6. **Embeddings** - no reference page or OpenAPI entry; batch size limit, error body shape and Indic token-estimate behaviour are NOT DOCUMENTED.
7. **STT REST** - max file bytes, and the status/code returned for audio over 30 s, are NOT DOCUMENTED. Bearer is claimed for "speech APIs" in the agent notes but the endpoint reference lists only `api-subscription-key`.
8. **Realtime WS** - numeric fields typed as strings in the AsyncAPI spec vs numbers in examples; binary audio frames and `keyterms` in `config.update` are in the guide but not the spec; `with_diarization` is mentioned in passing but is not a listed query param; max session duration and frame cap on `balanced`/`simulated` are NOT DOCUMENTED.
9. **TTS** - older `inputs[]` / `target_language_code` request shape is not in the current reference (whether still accepted: NOT DOCUMENTED); number of `audios` items per request and persona-vs-`language_code` mismatch behaviour are NOT DOCUMENTED.
10. **Extract with neither `schema` nor `config_id`** - API reference says a schema is generated from `instructions` (`generated_schema`); the configuration page says exactly one is required (`400`).
11. **Doc AI error body** - `error` is sometimes `true`, sometimes an object, sometimes absent; a 413 can have no JSON body. Parse `code`/`message`/`retryable` from the top level and tolerate non-JSON.
12. **`sarvam-vision-v1`** is only a default/validation value of the `model` form field; it does not appear in `GET /v2/models`.
