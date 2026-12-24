"""Credential primitives: passwords, opaque tokens, TOTP, recovery codes, CSRF.

Design notes
* Passwords: argon2id (memory-hard). Unknown-user logins still burn one hash so response
  time does not reveal whether an email exists.
* Sessions / challenges / API keys: 256-bit random opaque tokens. Only SHA-256 digests are
  stored, so a database leak yields nothing replayable.
* TOTP (RFC 6238, SHA-1/6 digits/30 s — what Google Authenticator, Authy, 1Password and
  Microsoft Authenticator all implement). A code is accepted once: the matched time-step is
  remembered and anything at or before it is refused (replay protection).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time
from dataclasses import dataclass
from urllib.parse import quote

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# OWASP 2024 guidance for argon2id: m=19 MiB,t=2,p=1 minimum. We go higher.
_hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=2, hash_len=32, salt_len=16)
_DUMMY_HASH = _hasher.hash("koshai-timing-equaliser")

TOTP_PERIOD = 30
TOTP_DIGITS = 6
TOTP_WINDOW = 1  # accept the adjacent step either side (clock drift)

# Words that make a password guessable no matter how many digits or symbols decorate them.
_COMMON_BASES = frozenset(
    """password passwd passw pass qwerty qwertyuiop asdfgh asdfghjkl zxcvbn letmein welcome iloveyou admin
    administrator login master dragon monkey sunshine princess football cricket india bharat mumbai delhi
    bangalore bengaluru hyderabad chennai kolkata changeme secret test testing demo guest user root default
    abcdef abcdefgh abcdefghijkl koshai kosh ledger accounts finance money rupee""".split()
)
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})


def _is_sequence(text: str) -> bool:
    """'123456789012', 'abcdefghijkl', '987654321098' — one long keyboard or counting run."""
    if len(text) < 6:
        return False
    steps = {(ord(b) - ord(a)) % 10 if a.isdigit() and b.isdigit() else ord(b) - ord(a)
             for a, b in zip(text, text[1:], strict=False)}
    return steps in ({1}, {-1}, {9})


class WeakPassword(ValueError):
    pass


def validate_password(password: str, *, min_length: int, email: str = "", name: str = "") -> None:
    """Length-first policy (NIST SP 800-63B): long, not trivially guessable, no composition theatre."""
    if len(password) < min_length:
        raise WeakPassword(f"Use at least {min_length} characters. A short sentence works well.")
    if len(password) > 256:
        raise WeakPassword("Passwords are limited to 256 characters.")
    lowered = password.lower()
    # Strip decoration ("Password@2024!" -> "password"), then undo common letter swaps.
    core = re.sub(r"^[\d\W_]+|[\d\W_]+$", "", lowered)
    letters = re.sub(r"[^a-z]", "", core.translate(_LEET))
    if len(set(lowered)) < 5 or letters in _COMMON_BASES or _is_sequence(lowered) \
            or _is_sequence(re.sub(r"\D", "", lowered) if lowered.isdigit() else "x"):
        raise WeakPassword("That password is too easy to guess.")
    if any(len(base) >= 5 and letters.replace(base, "") == "" for base in _COMMON_BASES):
        raise WeakPassword("That password is too easy to guess.")
    if re.fullmatch(r"(.{1,4})\1+", lowered):
        raise WeakPassword("That password is a repeated pattern.")
    local = email.split("@")[0].lower()
    if len(local) >= 4 and local in lowered:
        raise WeakPassword("Do not base your password on your email address.")
    for part in name.lower().split():
        if len(part) >= 4 and part in lowered and len(lowered) < len(part) + 8:
            raise WeakPassword("Do not base your password on your name.")


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(stored_hash: str | None, password: str) -> bool:
    """Constant-work verification. Pass ``None`` for unknown users."""
    try:
        return _hasher.verify(stored_hash or _DUMMY_HASH, password) and stored_hash is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored_hash: str) -> bool:
    return _hasher.check_needs_rehash(stored_hash)


# --- opaque tokens -------------------------------------------------------------------


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def keyed_digest(pepper: str, purpose: str, value: str) -> bytes:
    return hmac.new(pepper.encode(), f"{purpose}:{value}".encode(), hashlib.sha256).digest()


def csrf_token(pepper: str, session_token: str) -> str:
    """Stateless per-session CSRF token: HMAC of the session token. Sent as X-CSRF-Token."""
    mac = hmac.new(pepper.encode(), b"csrf:" + token_digest(session_token), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).decode().rstrip("=")


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


def digest_equal(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)


# --- TOTP ----------------------------------------------------------------------------


def new_totp_secret() -> str:
    return pyotp.random_base32(32)  # 160 bits


def totp_uri(secret: str, account: str, issuer: str) -> str:
    return (
        f"otpauth://totp/{quote(issuer)}:{quote(account)}?secret={secret}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_PERIOD}"
    )


_CODE = re.compile(r"^\d{6}$")


def verify_totp(secret: str, code: str, *, last_step: int | None, now: float | None = None) -> int | None:
    """Return the matched time-step if ``code`` is valid and not replayed, else ``None``."""
    code = code.replace(" ", "").strip()
    if not _CODE.fullmatch(code):
        return None
    current = int((now if now is not None else time.time()) // TOTP_PERIOD)
    totp = pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_PERIOD)
    matched: int | None = None
    for step in range(current - TOTP_WINDOW, current + TOTP_WINDOW + 1):
        candidate = totp.at(step * TOTP_PERIOD)
        if hmac.compare_digest(candidate, code) and matched is None:
            matched = step
    if matched is None:
        return None
    if last_step is not None and matched <= last_step:
        return None  # replay of an already-used (or older) code
    return matched


def current_totp(secret: str, now: float | None = None) -> str:
    """For tests and tooling only."""
    return pyotp.TOTP(secret, digits=TOTP_DIGITS, interval=TOTP_PERIOD).at(now if now is not None else time.time())


# --- recovery codes ------------------------------------------------------------------

_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def new_recovery_codes(count: int = 10) -> list[str]:
    def one() -> str:
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
        return f"{raw[:4]}-{raw[4:8]}-{raw[8:]}"

    return [one() for _ in range(count)]


def normalize_recovery_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", code.upper())


def looks_like_recovery_code(code: str) -> bool:
    return len(normalize_recovery_code(code)) == 12 and not code.strip().isdigit()


# --- API keys ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class NewApiKey:
    prefix: str
    secret: str

    @property
    def display(self) -> str:
        return f"ksk_{self.prefix}_{self.secret}"


def new_api_key() -> NewApiKey:
    return NewApiKey(prefix=secrets.token_hex(6), secret=secrets.token_urlsafe(32))


def parse_api_key(value: str) -> tuple[str, str] | None:
    match = re.fullmatch(r"ksk_([0-9a-f]{12})_([A-Za-z0-9_-]{20,})", value)
    return (match.group(1), match.group(2)) if match else None
