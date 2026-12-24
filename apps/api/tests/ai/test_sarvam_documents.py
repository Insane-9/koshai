"""Document AI job flow: submit -> poll -> results (gzip), early 409, failures, deadline."""

from __future__ import annotations

import gzip
import json

import httpx
import pytest

from koshai.ai.gateway import AIError, ExtractionResult
from koshai.ai.usage import collect_usage
from tests.ai.conftest import KEY, field, multipart

PDF = b"%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF"
JOB = "019ff577-aaaa-bbbb-cccc-000000000001"
SCHEMA = {"type": "object", "properties": {
    "invoice_number": {"type": "string", "description": "Invoice number"},
    "total_amount": {"type": "number", "description": "Grand total"},
    "line_items": {"type": "array", "items": {"type": "object", "properties": {
        "description": {"type": "string"}, "amount": {"type": "number"}}}}}}
SUBMITTED = {"job_id": JOB, "status": "pending", "run_id": "019ff578-run"}
USAGE = {"pages_total": 2, "pages_processed": 2, "pages_succeeded": 2, "pages_failed": 0}


def _status(state: str, **extra: object) -> dict:
    return {"job_id": JOB, "status": state, "pipeline": "extract", "created_at": "2026-12-23T10:00:00Z",
            "updated_at": "2026-12-23T10:00:05Z", "usage": USAGE, **extra}


EXTRACT_RESULT = {
    "job_id": JOB, "type": "extract", "status": "completed", "version": 1, "usage": USAGE,
    "result": {"invoice_number": "INV-1042", "total_amount": 11800.0, "line_items": [{"description": "Hosting", "amount": 10000}]},
    "annotations": {"invoice_number": {"confidence": 0.98, "sources": [{"page_num": 1, "bbox_norm": [0.2, 0.06, 0.29, 0.1]}]},
                    "total_amount": {"confidence": "0.71", "sources": []},
                    "line_items": [{"description": {"confidence": 0.9}, "amount": {"confidence": 0.4}}]},
    "documents": [{"filename": "invoice.pdf", "page_count": 2, "status": "completed", "language": "en-IN"}],
}


def _gz(payload: dict) -> httpx.Response:
    # Sarvam answers gzip-compressed even without Accept-Encoding.
    return httpx.Response(200, content=gzip.compress(json.dumps(payload).encode()),
                          headers={"Content-Encoding": "gzip", "Content-Type": "application/json"})


async def test_extract_submits_polls_and_fetches_gzip_results(gw, api, fake_time):
    submit = api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    status = api.get(f"/doc-ai/v1/job/{JOB}/status").mock(side_effect=[
        httpx.Response(200, json=_status("pending")), httpx.Response(200, json=_status("running")),
        httpx.Response(200, json=_status("completed"))])
    results = api.get(f"/doc-ai/v1/job/{JOB}/results").mock(return_value=_gz(EXTRACT_RESULT))
    with collect_usage() as used:
        out = await gw.extract_document(PDF, mime="application/pdf", filename="../../etc/inv oice?.pdf", schema=SCHEMA,
                                        language="hi-IN", instructions="Indian tax invoice", mode="advanced")

    request = submit.calls.last.request
    assert request.headers["api-subscription-key"] == KEY and "authorization" not in request.headers  # no Bearer on Doc AI
    assert len(request.headers["idempotency-key"]) == 32
    parts = multipart(request)
    assert set(parts) == {"file", "schema", "language", "mode", "output_format", "model", "instructions"}
    assert "language_code" not in parts  # silently ignored by the API: the field is `language`
    assert json.loads(field(request, "schema")) == SCHEMA  # a JSON *string* form field
    assert field(request, "language") == "hi-IN" and field(request, "mode") == "advanced"
    assert field(request, "output_format") == "json" and field(request, "model") == "sarvam-vision-v1"
    filename, content_type, payload = parts["file"][0]
    assert filename == "inv oice_.pdf" and content_type == "application/pdf" and payload == PDF

    assert status.call_count == 3 and results.call_count == 1
    assert results.calls.last.request.url.params["format"] == "json"
    assert status.calls.last.request.headers["api-subscription-key"] == KEY
    assert fake_time.sleeps == [1.0, 1.5]  # polling backs off

    assert isinstance(out, ExtractionResult) and isinstance(out, dict)
    assert out == {"invoice_number": "INV-1042", "total_amount": 11800.0, "line_items": [{"description": "Hosting", "amount": 10000}]}
    assert out.confidence("invoice_number") == 0.98 and out.confidence("total_amount") == 0.71  # numeric strings tolerated
    assert out.confidence("line_items", 0, "amount") == 0.4 and out.confidence("nope") is None
    assert (out.pages, out.status, out.job_id) == (2, "completed", JOB)
    usage = used[0]
    assert (usage.capability, usage.model, usage.pages, usage.ok, usage.request_id) == ("extract_document", "sarvam-vision-v1", 2, True, JOB)
    assert usage.attempts == 5  # submit + 3 status polls + results


async def test_results_409_not_ready_right_after_completion_keeps_polling(gw, api, fake_time):
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    status = api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status("completed"))
    results = api.get(f"/doc-ai/v1/job/{JOB}/results").mock(side_effect=[
        httpx.Response(409, json={"type": "about:blank", "title": "Conflict", "status": 409, "code": "RESULTS_NOT_READY",
                                  "message": "Results are not ready", "job_status": "running", "retryable": True}),
        _gz(EXTRACT_RESULT)])
    out = await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert out["invoice_number"] == "INV-1042"
    assert results.call_count == 2 and status.call_count == 2 and fake_time.sleeps == [1.0]
    assert gw.breaker("document").state == "closed"  # an early 409 is normal, not a failure


async def test_results_are_decoded_even_when_the_gzip_header_is_missing(gw, api):
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status("completed"))
    api.get(f"/doc-ai/v1/job/{JOB}/results").respond(200, content=gzip.compress(json.dumps(EXTRACT_RESULT).encode()))
    out = await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert out["total_amount"] == 11800.0


async def test_a_job_that_never_finishes_hits_the_overall_deadline(gw, api, fake_time):
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    status = api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status("running"))
    results = api.get(f"/doc-ai/v1/job/{JOB}/results").respond(200, json=EXTRACT_RESULT)
    gw.document_deadline_seconds = 20.0
    started = fake_time.now
    with collect_usage() as used, pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert exc.value.code == "document_timeout" and exc.value.retryable
    assert fake_time.now - started <= 20.0 and results.call_count == 0
    assert status.call_count == len(fake_time.sleeps) + 1 and max(fake_time.sleeps) <= 5.0
    assert used[0].ok is False and used[0].error_code == "document_timeout"


async def test_an_unknown_status_value_is_treated_as_still_running(gw, api, fake_time):
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    api.get(f"/doc-ai/v1/job/{JOB}/status").mock(side_effect=[
        httpx.Response(200, json=_status("queued_for_gpu")), httpx.Response(200, json=_status("partially_completed"))])
    api.get(f"/doc-ai/v1/job/{JOB}/results").mock(return_value=_gz({**EXTRACT_RESULT, "status": "partially_completed"}))
    out = await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert out.status == "partially_completed"


@pytest.mark.parametrize(("state", "error", "code", "retryable"), [
    ("failed", {"code": "DOCUMENT_UNREADABLE", "message": "Could not read the file", "retryable": False}, "DOCUMENT_UNREADABLE", False),
    ("failed", {"code": "PROCESSING_TIMEOUT", "message": "Timed out", "retryable": True}, "PROCESSING_TIMEOUT", True),
    ("rejected", {"code": "DOCUMENT_TOO_LARGE", "message": "Too many pages", "retryable": True}, "DOCUMENT_TOO_LARGE", False),
])
async def test_failed_and_rejected_jobs_raise_with_the_provider_code(gw, api, state, error, code, retryable):
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status(state, documents=[{"status": state, "error": error}]))
    results = api.get(f"/doc-ai/v1/job/{JOB}/results").respond(200, json=EXTRACT_RESULT)
    with pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert (exc.value.code, exc.value.retryable) == (code, retryable) and results.call_count == 0


async def test_results_of_a_failed_job_still_arrive_as_200_and_are_treated_as_failure(gw, api):
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status("completed"))
    api.get(f"/doc-ai/v1/job/{JOB}/results").mock(return_value=_gz({
        "job_id": JOB, "type": "extract", "status": "failed", "usage": USAGE,
        "documents": [{"filename": "invoice.pdf", "status": "failed", "error": {"code": "EXTRACTION_FAILED", "message": "x"}}]}))
    with pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert exc.value.code == "EXTRACTION_FAILED"


async def test_submit_errors_use_the_document_ai_error_shape(gw, api, fake_time):
    route = api.post("/doc-ai/v1/job/extract").respond(401, json={"title": "Unauthorized", "status": 401, "detail": "Invalid key"})
    with pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert (exc.value.status, exc.value.code, exc.value.retryable) == (401, "authentication_error", False)
    assert route.call_count == 1

    keys: list[str] = []

    def flaky(request: httpx.Request) -> httpx.Response:
        keys.append(request.headers["idempotency-key"])
        if len(keys) < 3:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={"code": "RATE_LIMITED", "retryable": True})
        return httpx.Response(201, json=SUBMITTED)

    api.post("/doc-ai/v1/job/extract").mock(side_effect=flaky)
    api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status("completed"))
    api.get(f"/doc-ai/v1/job/{JOB}/results").mock(return_value=_gz(EXTRACT_RESULT))
    await gw.extract_document(PDF, mime="application/pdf", filename="invoice.pdf", schema=SCHEMA)
    assert len(keys) == 3 and len(set(keys)) == 1  # retries reuse the key: a retried POST cannot start a second job
    assert fake_time.sleeps[:2] == [2.0, 2.0]


async def test_local_validation_of_schema_and_file_type(gw, api):
    route = api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    bad_schemas = [
        {"type": "array", "items": {"type": "string"}},
        {"type": "object", "properties": {}},
        {"type": "object", "properties": {"a": {"description": "no type"}}},
        {"type": "object", "properties": {"a": {"type": "array"}}},
        {"type": "object", "properties": {"a": {"type": "object"}}},
        {"type": "object", "properties": {"a": {"type": "date"}}},
    ]
    for schema in bad_schemas:
        with pytest.raises(AIError) as exc:
            await gw.extract_document(PDF, mime="application/pdf", filename="x.pdf", schema=schema)
        assert exc.value.code == "invalid_schema" and not exc.value.retryable
    with pytest.raises(AIError) as exc:
        await gw.extract_document(b"GIF89a", mime="image/gif", filename="x.gif", schema=SCHEMA)
    assert exc.value.code == "INPUT_TYPE_UNSUPPORTED"
    with pytest.raises(AIError) as exc:
        await gw.extract_document(b"", mime="application/pdf", filename="x.pdf", schema=SCHEMA)
    assert exc.value.code == "INPUT_INVALID"
    assert route.call_count == 0


async def test_parse_document_request_and_reading_order(gw, api):
    submit = api.post("/doc-ai/v1/job/parse").respond(201, json=SUBMITTED)
    api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json={**_status("completed"), "pipeline": "digitise"})
    api.get(f"/doc-ai/v1/job/{JOB}/results").mock(return_value=_gz({
        "job_id": JOB, "type": "digitise", "status": "completed", "usage": {**USAGE, "pages_total": 2, "pages_processed": 2},
        "documents": [{"filename": "notice.pdf", "page_count": 2, "status": "completed", "pages": [
            {"page_num": 2, "status": "completed", "blocks": [
                {"block_id": "p2-b1", "text": "Second page text", "layout_tag": "paragraph", "reading_order": 1}]},
            {"page_num": 1, "status": "completed", "blocks": [
                {"block_id": "p1-b2", "text": "Body paragraph", "layout_tag": "paragraph", "reading_order": 2},
                {"block_id": "p1-b1", "text": "GST Notice", "layout_tag": "section-title", "reading_order": 1},
                {"block_id": "p1-b3", "text": "<table><tr><td>Tax</td><td>1,800</td></tr></table>", "layout_tag": "table", "reading_order": 3},
                {"block_id": "p1-b4", "text": "   ", "layout_tag": "paragraph", "reading_order": 4}]}]}]}))
    with collect_usage() as used:
        doc = await gw.parse_document(PDF, mime="application/pdf", filename="notice.pdf")
    request = submit.calls.last.request
    parts = multipart(request)
    assert set(parts) == {"file", "language", "output_format", "content_type", "model"}
    assert field(request, "output_format") == "md"  # 'markdown' is a 400
    assert field(request, "content_type") == "printed"  # the text kind, not a MIME type
    assert field(request, "language") == "en-IN" and field(request, "model") == "sarvam-vision-v1"
    assert doc.markdown == ("## GST Notice\n\nBody paragraph\n\n<table><tr><td>Tax</td><td>1,800</td></tr></table>"
                            "\n\nSecond page text")
    assert doc.pages == 2 and used[0].capability == "parse_document" and used[0].pages == 2


async def test_malformed_job_and_result_bodies(gw, api):
    api.post("/doc-ai/v1/job/extract").respond(201, json={"status": "pending"})  # no job id
    with pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="x.pdf", schema=SCHEMA)
    assert exc.value.code == "malformed_response"
    api.post("/doc-ai/v1/job/extract").respond(201, json={"job_id": "../../admin"})  # never interpolate that into a path
    with pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="x.pdf", schema=SCHEMA)
    assert exc.value.code == "malformed_response"
    api.post("/doc-ai/v1/job/extract").respond(201, json=SUBMITTED)
    api.get(f"/doc-ai/v1/job/{JOB}/status").respond(200, json=_status("completed"))
    api.get(f"/doc-ai/v1/job/{JOB}/results").respond(200, json={"job_id": JOB, "status": "completed", "result": "not an object"})
    with pytest.raises(AIError) as exc:
        await gw.extract_document(PDF, mime="application/pdf", filename="x.pdf", schema=SCHEMA)
    assert exc.value.code == "malformed_response"
