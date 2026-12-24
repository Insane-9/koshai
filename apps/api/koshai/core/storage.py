"""Object storage for tenant files.

    obj = await storage.put(c, tx, data, filename="aws-march.pdf", purpose="bill", uploaded_by=p.user_id)
    data = await storage.get(c, tx, obj["id"])

* Every upload passes the attachment sandbox first (``filesafety.inspect``); quarantined
  files raise ``UnsafeUpload`` and are recorded as a security event, bytes discarded.
* Bytes are encrypted with the tenant's DEK (AES-256-GCM) before they touch disk, so
  crypto-shredding the tenant key also destroys every file.
* The plaintext SHA-256 is indexed: ``duplicates()`` finds the same receipt submitted twice,
  by anyone in the workspace.
* The local-disk backend is a stand-in for S3-compatible storage in ap-south-1; only
  ``_write`` / ``_read`` change.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
import uuid
from pathlib import Path
from typing import Any

from koshai.core import filesafety
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.errors import AppError, NotFound


class UnsafeUpload(AppError):
    status, code = 422, "unsafe_upload"


_SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]+")


def clean_filename(name: str | None) -> str:
    base = (name or "upload").replace("\\", "/").split("/")[-1]
    return (_SAFE_NAME.sub("_", base).strip(" .") or "upload")[:160]


def _path(c: Container, key: str) -> Path:
    root = c.storage_root.resolve()
    path = (root / key).resolve()
    if root not in path.parents:
        raise RuntimeError("storage key escapes the storage root")
    return path


async def put(c: Container, tx: Tx, data: bytes, *, filename: str | None, purpose: str,
              uploaded_by: uuid.UUID | None = None, allowed: frozenset[str] | None = None,
              max_bytes: int | None = None) -> dict[str, Any]:
    limit = max_bytes or c.settings.max_upload_mb * 1024 * 1024
    verdict = await filesafety.inspect(data, max_bytes=limit, allowed=allowed, clamd_socket=c.settings.clamd_socket)
    name = clean_filename(filename)
    digest = hashlib.sha256(data).digest()
    if not verdict.ok:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, user_id, detail) "
            "VALUES (app.current_org(), 'upload_quarantined', 'medium', %(u)s, %(d)s)",
            {"u": uploaded_by, "d": J({"filename": name, "reasons": verdict.reasons, "mime": verdict.mime,
                                       "sha256": digest.hex(), "purpose": purpose})})
        raise UnsafeUpload("That file was not accepted: " + "; ".join(verdict.reasons) + ".",
                           details={"reasons": verdict.reasons})
    cipher = await c.keyring.cipher(tx)
    object_id = uuid.uuid4()
    key = f"{tx.ctx.org_id}/{object_id.hex[:2]}/{object_id.hex}"
    blob = cipher.encrypt_bytes(f"object:{object_id}", data)
    row = await tx.fetch_one(
        "INSERT INTO stored_objects (id, org_id, sha256, size_bytes, mime, filename, purpose, storage_key, scan_status, "
        " scan_detail, uploaded_by) VALUES (%(i)s, app.current_org(), %(h)s, %(s)s, %(m)s, %(f)s, %(p)s, %(k)s, %(ss)s, %(sd)s, %(u)s) "
        "RETURNING id, encode(sha256, 'hex') AS sha256, size_bytes, mime, filename, purpose, scan_status, scan_detail, created_at",
        {"i": object_id, "h": digest, "s": len(data), "m": verdict.mime, "f": name, "p": purpose, "k": key,
         "ss": verdict.status, "sd": J({"encrypted": verdict.encrypted, **verdict.detail}), "u": uploaded_by})
    if c.settings.storage_backend == "db":
        await tx.execute(
            "INSERT INTO stored_object_blobs (object_id, org_id, ciphertext) VALUES (%(i)s, app.current_org(), %(b)s)",
            {"i": object_id, "b": blob},
        )
    else:
        path = _path(c, key)
        await asyncio.to_thread(_write, path, blob)
    assert row is not None
    return row


def _write(path: Path, blob: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(blob)
    tmp.replace(path)


async def meta(tx: Tx, object_id: uuid.UUID) -> dict[str, Any]:
    row = await tx.fetch_one(
        "SELECT id, encode(sha256, 'hex') AS sha256, size_bytes, mime, filename, purpose, storage_key, scan_status, "
        "scan_detail, uploaded_by, created_at FROM stored_objects WHERE org_id = app.current_org() AND id = %(i)s",
        {"i": object_id})
    if row is None:
        raise NotFound("File not found.")
    return row


async def get(c: Container, tx: Tx, object_id: uuid.UUID) -> tuple[bytes, dict[str, Any]]:
    row = await meta(tx, object_id)
    if row["scan_status"] == "quarantined":
        raise UnsafeUpload("This file is quarantined.")
    cipher = await c.keyring.cipher(tx)
    blob: bytes | None = None
    if c.settings.storage_backend == "db":
        raw_blob = await tx.fetch_val(
            "SELECT ciphertext FROM stored_object_blobs WHERE org_id = app.current_org() AND object_id = %(i)s",
            {"i": object_id},
        )
        if raw_blob is not None:
            blob = bytes(raw_blob)
    if blob is None:
        path = _path(c, row["storage_key"])
        if path.exists():
            blob = await asyncio.to_thread(path.read_bytes)
        elif c.settings.storage_backend != "db":
            raw_blob = await tx.fetch_val(
                "SELECT ciphertext FROM stored_object_blobs WHERE org_id = app.current_org() AND object_id = %(i)s",
                {"i": object_id},
            )
            if raw_blob is not None:
                blob = bytes(raw_blob)
    if blob is None:
        raise NotFound("File contents are not available.")
    data = cipher.decrypt_bytes(f"object:{object_id}", blob)
    if hashlib.sha256(data).hexdigest() != row["sha256"]:
        raise AppError("Stored file failed its integrity check.", code="integrity_error", status=500)
    return data, row


async def duplicates(tx: Tx, sha256_hex: str, *, exclude_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """Earlier uploads of byte-identical content in this workspace (any uploader)."""
    return await tx.fetch_all(
        "SELECT o.id, o.filename, o.purpose, o.created_at, o.uploaded_by, u.full_name AS uploaded_by_name "
        "FROM stored_objects o LEFT JOIN users u ON u.id = o.uploaded_by "
        "WHERE o.org_id = app.current_org() AND o.sha256 = decode(%(h)s, 'hex') AND o.id IS DISTINCT FROM %(x)s "
        "ORDER BY o.created_at", {"h": sha256_hex, "x": exclude_id})
