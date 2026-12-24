"""Envelope encryption for sensitive fields (PAN, UAN, bank accounts, OAuth tokens, TOTP seeds).

    KEK  (platform key, lives in KMS / env, never in the database)
     └── wraps DEK (one per tenant, stored wrapped in organizations.dek_wrapped)
          └── encrypts fields with AES-256-GCM

* Every ciphertext is bound (AAD) to its tenant and field name, so a value copied into
  another row, column or tenant fails authentication instead of decrypting.
* Deleting a tenant's wrapped DEK crypto-shreds all of its encrypted data at once.
* ``KeyWrapper`` is the seam for a real KMS (AWS KMS ap-south-1 / Cloud KMS): implement
  ``wrap``/``unwrap`` with Encrypt/Decrypt calls and inject it in ``build_app``.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import time
import uuid
from typing import Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from koshai.core.db import Tx

_VERSION = b"\x01"
_NONCE = 12


class DecryptionError(Exception):
    pass


def _seal(key: bytes, plaintext: bytes, aad: bytes) -> bytes:
    nonce = os.urandom(_NONCE)
    return _VERSION + nonce + AESGCM(key).encrypt(nonce, plaintext, aad)


def _open(key: bytes, blob: bytes, aad: bytes) -> bytes:
    if len(blob) < 1 + _NONCE + 16 or blob[:1] != _VERSION:
        raise DecryptionError("unrecognised ciphertext")
    try:
        return AESGCM(key).decrypt(blob[1 : 1 + _NONCE], blob[1 + _NONCE :], aad)
    except InvalidTag as exc:
        raise DecryptionError("ciphertext failed authentication") from exc


class KeyWrapper(Protocol):
    def wrap(self, dek: bytes, context: bytes) -> bytes: ...
    def unwrap(self, wrapped: bytes, context: bytes) -> bytes: ...


class LocalKeyWrapper:
    """Wraps DEKs with a 32-byte KEK held in process memory (KMS-injected env var)."""

    def __init__(self, kek: bytes) -> None:
        if len(kek) != 32:
            raise ValueError("KEK must be 32 bytes")
        self._kek = kek

    def wrap(self, dek: bytes, context: bytes) -> bytes:
        return _seal(self._kek, dek, b"koshai:dek:" + context)

    def unwrap(self, wrapped: bytes, context: bytes) -> bytes:
        return _open(self._kek, wrapped, b"koshai:dek:" + context)

    # Platform-scoped secrets (not tenant data), e.g. TOTP seeds bound to a user id.
    def seal_platform(self, plaintext: bytes, context: str) -> bytes:
        return _seal(self._kek, plaintext, b"koshai:platform:" + context.encode())

    def open_platform(self, blob: bytes, context: str) -> bytes:
        return _open(self._kek, blob, b"koshai:platform:" + context.encode())


class FieldCipher:
    """Encrypts and decrypts fields of ONE tenant."""

    def __init__(self, org_id: uuid.UUID, dek: bytes) -> None:
        self._org = str(org_id).encode()
        self._dek = dek

    def _aad(self, field: str) -> bytes:
        return b"koshai:field:" + self._org + b":" + field.encode()

    def encrypt(self, field: str, value: str) -> bytes:
        return _seal(self._dek, value.encode("utf-8"), self._aad(field))

    def decrypt(self, field: str, blob: bytes | memoryview | None) -> str | None:
        if blob is None:
            return None
        return _open(self._dek, bytes(blob), self._aad(field)).decode("utf-8")

    def encrypt_bytes(self, field: str, value: bytes) -> bytes:
        return _seal(self._dek, value, self._aad(field))

    def decrypt_bytes(self, field: str, blob: bytes | memoryview) -> bytes:
        return _open(self._dek, bytes(blob), self._aad(field))

    def blind_index(self, field: str, value: str) -> bytes:
        """Deterministic keyed digest for equality lookups on encrypted fields (e.g. duplicate bank account)."""
        return hmac.new(self._dek, self._aad(field) + b":" + value.strip().upper().encode(), hashlib.sha256).digest()


class TenantKeyring:
    """Loads (or lazily creates) per-tenant DEKs; unwrapped keys are cached briefly in memory."""

    def __init__(self, wrapper: KeyWrapper, ttl_seconds: int = 300) -> None:
        self._wrapper = wrapper
        self._ttl = ttl_seconds
        self._cache: dict[uuid.UUID, tuple[float, bytes]] = {}

    async def cipher(self, tx: Tx) -> FieldCipher:
        org_id = tx.ctx.org_id
        if org_id is None:
            raise RuntimeError("tenant context required for field encryption")
        hit = self._cache.get(org_id)
        now = time.monotonic()
        if hit and hit[0] > now:
            return FieldCipher(org_id, hit[1])
        # A plain read first: it works under the read-only auditor role too. Only the very first
        # use in a tenant's life writes (and only a writing role can perform it).
        row = await tx.fetch_one("SELECT dek_wrapped, status FROM organizations WHERE id = app.current_org()")
        if row is None:
            raise RuntimeError("organization not visible in this transaction")
        context = str(org_id).encode()
        if row["dek_wrapped"] is None:
            if row["status"] == "offboarded":
                raise DecryptionError("this workspace was offboarded; its encryption key has been destroyed")
            candidate = AESGCM.generate_key(bit_length=256)
            await tx.execute(
                "UPDATE organizations SET dek_wrapped = %(w)s WHERE id = app.current_org() AND dek_wrapped IS NULL",
                {"w": self._wrapper.wrap(candidate, context)},
            )
            # Re-read: if a concurrent transaction created the key first, theirs wins.
            stored = await tx.fetch_val("SELECT dek_wrapped FROM organizations WHERE id = app.current_org()")
            dek = self._wrapper.unwrap(bytes(stored), context)
        else:
            dek = self._wrapper.unwrap(bytes(row["dek_wrapped"]), context)
        self._cache[org_id] = (now + self._ttl, dek)
        return FieldCipher(org_id, dek)

    def forget(self, org_id: uuid.UUID) -> None:
        self._cache.pop(org_id, None)


def mask(value: str | None, visible: int = 4) -> str | None:
    """'50100123456789' -> '••••••••••6789'. For display of decrypted identifiers."""
    if not value:
        return value
    if len(value) <= visible:
        return "•" * len(value)
    return "•" * (len(value) - visible) + value[-visible:]
