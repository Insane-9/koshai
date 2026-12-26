"""Sarvam Content Studio dubbing: the same speaker, in another language.

A job is made, the sound is sent to an address that job gives, the job is started, and its files are read back a minute
or two later. The key goes only to Sarvam's own API, never to the upload or download addresses, which are other hosts.
https://docs.sarvam.ai/creative/api/dubbing/job-lifecycle.md, read 26 Dec 2026. Sarvam has no call to delete a job.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx

from koshai.ai.gateway import AIError
from koshai.config import Settings

LANGUAGES = frozenset("en-IN hi-IN bn-IN ta-IN te-IN mr-IN gu-IN kn-IN ml-IN pa-IN od-IN".split())
MAX_RESULT_BYTES = 12 * 1024 * 1024
_STORES = (".amazonaws.com", ".sarvam.ai", ".blob.core.windows.net")
_TIMING = re.compile(r"^\d+$|^\d\d:\d\d:\d\d[,.]\d+ --> ")


@dataclass(frozen=True, slots=True)
class Dub:
    state: Literal["working", "done", "failed"]
    audio: bytes = b""
    words: str = ""


def _code(language: str) -> str:
    return "or-IN" if language == "od-IN" else language  # dubbing has its own name for Odia


def _store(url: Any) -> str:
    """Files are passed through storage addresses. Only https, and only the hosts Sarvam uses."""
    parts = urlsplit(str(url or ""))
    if parts.scheme != "https" or not (parts.hostname or "").endswith(_STORES):
        raise AIError("The dubbing service gave an address we do not trust.", code="bad_address")
    return str(url)


async def _call(http: httpx.AsyncClient, settings: Settings, method: str, path: str, **kw: Any) -> dict[str, Any]:
    assert settings.sarvam_api_key is not None
    try:
        r = await http.request(method, f"{settings.sarvam_base_url.rstrip('/')}/dubbing/jobs{path}",
                               headers={"api-subscription-key": settings.sarvam_api_key.get_secret_value()}, **kw)
        body = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AIError("Dubbing did not answer.", retryable=True, code="network_error") from exc
    if not r.is_success or not isinstance(body.get("data"), dict):
        raise AIError("Dubbing refused the request.", retryable=r.status_code >= 500 or r.status_code == 429, status=r.status_code, code="dubbing_refused")
    return dict(body["data"])


async def start(settings: Settings, wav: bytes, *, spoken: str, target: str) -> str:
    async with httpx.AsyncClient(timeout=30) as http:
        job = await _call(http, settings, "POST", "", json={
            "src_lang": _code(spoken), "target_langs": [_code(target)], "export_options": ["audio_vocals", "srt"], "voice_cloning": True,
            "num_speakers": 1, "job_name": "voice-note"})
        try:
            sent = await http.put(_store(job.get("upload_url")), content=wav, headers={"x-ms-blob-type": "BlockBlob", "Content-Type": "audio/wav"})
        except httpx.HTTPError as exc:
            raise AIError("The recording could not be sent.", retryable=True, code="network_error") from exc
        if not sent.is_success:
            raise AIError("The recording could not be sent.", retryable=True, status=sent.status_code, code="upload_refused")
        job_id = str(job["job_id"])
        await _call(http, settings, "POST", f"/{job_id}/start")
    return job_id


async def result(settings: Settings, job_id: str) -> Dub:
    async with httpx.AsyncClient(timeout=12) as http:
        live = await _call(http, settings, "GET", f"/{job_id}/live-status")
        if live.get("status") in ("failed", "deleted", "partial_failure"):  # one language, so partly failed is failed
            return Dub("failed")
        if live.get("status") != "completed":
            return Dub("working")
        # Finished jobs may still be writing their files.
        exports = {e.get("export_type"): e for e in (await _call(http, settings, "GET", f"/{job_id}/export-status", params={"limit": 20})).get("exports") or []}
        sound, text = exports.get("audio_vocals") or {}, exports.get("srt") or {}
        if "failed" in (sound.get("status"), text.get("status")):
            return Dub("failed")
        if sound.get("status") != "completed" or text.get("status") != "completed":
            return Dub("working")
        audio, srt = await _fetch(http, sound.get("download_url")), await _fetch(http, text.get("download_url"))
    lines = (line.strip() for line in srt.decode("utf-8-sig", "replace").splitlines())
    return Dub("done", audio, " ".join(line for line in lines if line and not _TIMING.match(line)))


async def _fetch(http: httpx.AsyncClient, url: Any) -> bytes:
    try:
        async with http.stream("GET", _store(url)) as r:
            r.raise_for_status()
            data = bytearray()
            async for chunk in r.aiter_bytes():
                data += chunk
                if len(data) > MAX_RESULT_BYTES:
                    raise AIError("The dubbed sound is too large.", code="too_large")
    except httpx.HTTPError as exc:
        raise AIError("The dubbed sound could not be read.", retryable=True, code="network_error") from exc
    return bytes(data)
