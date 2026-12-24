"""Attachment sandbox: decide whether bytes from the outside world may be stored or parsed.

Nothing here executes or renders content. Checks, cheapest first:
  1. size ceiling;
  2. type by magic bytes (the client's Content-Type and file extension are never trusted);
  3. known-malware probe (EICAR) and, when configured, ClamAV over the INSTREAM protocol;
  4. archive bombs: entry count, nesting, absolute and relative expansion limits — computed
     from the central directory, without extracting anything;
  5. password-protected PDFs/archives are flagged ``encrypted`` (cannot be scanned or OCR'd).

Verdict ``quarantined`` means: keep the metadata for the audit trail, never hand the bytes
to OCR/LLM pipelines, alert a human.
"""

from __future__ import annotations

import asyncio
import io
import struct
import zipfile
from dataclasses import dataclass, field
from typing import Any

EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"

MAX_ARCHIVE_ENTRIES = 200
MAX_ARCHIVE_TOTAL = 200 * 1024 * 1024
MAX_ARCHIVE_RATIO = 100

_MAGIC: list[tuple[bytes, int, str]] = [
    (b"%PDF-", 0, "application/pdf"),
    (b"\x89PNG\r\n\x1a\n", 0, "image/png"),
    (b"\xff\xd8\xff", 0, "image/jpeg"),
    (b"GIF87a", 0, "image/gif"),
    (b"GIF89a", 0, "image/gif"),
    (b"PK\x03\x04", 0, "application/zip"),
    (b"PK\x05\x06", 0, "application/zip"),
    (b"RIFF", 0, "audio/wav"),  # refined below (WAVE / WEBP)
    (b"OggS", 0, "audio/ogg"),
    (b"fLaC", 0, "audio/flac"),
    (b"ID3", 0, "audio/mpeg"),
    (b"\x1a\x45\xdf\xa3", 0, "audio/webm"),
    (b"ftyp", 4, "audio/mp4"),
    (b"MZ", 0, "application/x-dosexec"),
    (b"\x7fELF", 0, "application/x-executable"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", 0, "application/x-ole-storage"),
    (b"Rar!\x1a\x07", 0, "application/x-rar"),
    (b"7z\xbc\xaf\x27\x1c", 0, "application/x-7z-compressed"),
    (b"\x1f\x8b", 0, "application/gzip"),
]

DOCUMENT_TYPES = frozenset({"application/pdf", "image/png", "image/jpeg", "image/webp"})
AUDIO_TYPES = frozenset({"audio/wav", "audio/ogg", "audio/flac", "audio/mpeg", "audio/webm", "audio/mp4"})
TEXT_TYPES = frozenset({"text/plain", "text/csv", "text/markdown"})
NEVER = frozenset({"application/x-dosexec", "application/x-executable", "application/x-ole-storage"})


def sniff(data: bytes) -> str:
    """Best-effort content type from the bytes themselves."""
    head = data[:16]
    for magic, offset, mime in _MAGIC:
        if head[offset : offset + len(magic)] == magic:
            if mime == "audio/wav":
                kind = data[8:12]
                return "image/webp" if kind == b"WEBP" else "audio/wav" if kind == b"WAVE" else "application/octet-stream"
            if mime == "application/zip" and b"[Content_Types].xml" in data[:4000]:
                return "application/vnd.openxmlformats"
            return mime
    if data[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "audio/mpeg"
    try:
        data[:4096].decode("utf-8")
    except UnicodeDecodeError:
        return "application/octet-stream"
    return "text/plain"


@dataclass(slots=True)
class Verdict:
    status: str  # 'clean' | 'unscanned' | 'quarantined'
    mime: str
    reasons: list[str] = field(default_factory=list)
    encrypted: bool = False
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.status != "quarantined"


def _inspect_zip(data: bytes, depth: int = 0) -> tuple[list[str], bool]:
    reasons: list[str] = []
    encrypted = False
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > MAX_ARCHIVE_ENTRIES:
                reasons.append(f"archive has {len(infos)} entries (limit {MAX_ARCHIVE_ENTRIES})")
            total = sum(i.file_size for i in infos)
            packed = sum(i.compress_size for i in infos) or 1
            if total > MAX_ARCHIVE_TOTAL:
                reasons.append("archive expands beyond the allowed size")
            if total / packed > MAX_ARCHIVE_RATIO and total > 10 * 1024 * 1024:
                reasons.append(f"suspicious compression ratio ({total // packed}:1) — possible zip bomb")
            for info in infos:
                if info.flag_bits & 0x1:
                    encrypted = True
                name = info.filename.lower()
                if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/"):
                    reasons.append("archive entry tries to escape its folder")
                if name.endswith((".exe", ".scr", ".js", ".vbs", ".bat", ".cmd", ".ps1", ".jar", ".msi", ".lnk", ".hta")):
                    reasons.append(f"archive contains an executable ({info.filename[:60]})")
                if name.endswith(".zip"):
                    if depth >= 1:
                        reasons.append("nested archives are not accepted")
                    elif not (info.flag_bits & 0x1) and info.file_size <= 20 * 1024 * 1024:
                        inner, inner_enc = _inspect_zip(archive.read(info), depth + 1)
                        reasons.extend(inner)
                        encrypted = encrypted or inner_enc
    except (zipfile.BadZipFile, struct.error, OSError, RuntimeError, NotImplementedError):
        reasons.append("archive is corrupt or uses an unsupported format")
    return reasons, encrypted


def _pdf_encrypted(data: bytes) -> bool:
    tail = data[-4096:] if len(data) > 4096 else data
    return b"/Encrypt" in tail or b"/Encrypt" in data[:4096] or (b"/Encrypt" in data and b"trailer" in data)


async def _clamd(socket: str, data: bytes) -> str | None:
    """Return a signature name if ClamAV flags the stream, ``None`` if clean. Raises on transport errors."""
    if socket.startswith("tcp://"):
        host, _, port = socket[6:].partition(":")
        reader, writer = await asyncio.open_connection(host, int(port or 3310))
    else:
        reader, writer = await asyncio.open_unix_connection(socket)
    try:
        writer.write(b"zINSTREAM\0")
        for start in range(0, len(data), 64 * 1024):
            chunk = data[start : start + 64 * 1024]
            writer.write(struct.pack("!I", len(chunk)) + chunk)
        writer.write(struct.pack("!I", 0))
        await writer.drain()
        reply = (await asyncio.wait_for(reader.read(4096), timeout=30)).decode(errors="replace").strip("\0\n ")
    finally:
        writer.close()
    if reply.endswith("FOUND"):
        return reply.split(":", 1)[-1].replace("FOUND", "").strip()
    return None


async def inspect(data: bytes, *, max_bytes: int, allowed: frozenset[str] | None = None,
                  clamd_socket: str | None = None) -> Verdict:
    mime = sniff(data)
    verdict = Verdict("clean" if clamd_socket else "unscanned", mime)
    if len(data) == 0:
        verdict.status, verdict.reasons = "quarantined", ["file is empty"]
        return verdict
    if len(data) > max_bytes:
        verdict.status = "quarantined"
        verdict.reasons.append(f"file is larger than {max_bytes // (1024 * 1024)} MB")
        return verdict
    if EICAR in data[:1024 * 1024]:
        verdict.status = "quarantined"
        verdict.reasons.append("matches the EICAR anti-malware test signature")
        return verdict
    if mime in NEVER:
        verdict.status = "quarantined"
        verdict.reasons.append("executables and legacy Office binaries are not accepted")
        return verdict
    if allowed is not None and mime not in allowed:
        verdict.status = "quarantined"
        verdict.reasons.append(f"file type {mime} is not accepted here")
        return verdict
    if mime == "application/zip":
        reasons, encrypted = _inspect_zip(data)
        verdict.encrypted = encrypted
        if reasons:
            verdict.status = "quarantined"
            verdict.reasons.extend(dict.fromkeys(reasons))
            return verdict
    if mime == "application/pdf":
        verdict.encrypted = _pdf_encrypted(data)
        if b"/JavaScript" in data or b"/Launch" in data:
            verdict.detail["active_content"] = True  # stored, but never rendered; surfaced to reviewers
    if clamd_socket:
        try:
            signature = await _clamd(clamd_socket, data)
        except (OSError, TimeoutError) as exc:
            verdict.status = "unscanned"
            verdict.detail["scanner_error"] = str(exc)[:200]
        else:
            if signature:
                verdict.status = "quarantined"
                verdict.reasons.append(f"malware detected: {signature}")
    return verdict
