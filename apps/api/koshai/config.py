"""Runtime configuration.

Every setting is read from the environment (prefix ``KOSHAI_``) or a local ``.env``
file. Nothing secret has a usable default outside ``env=dev|test``: in production the
process refuses to boot with a missing or weak key rather than fall back silently.

Supports both:
  * Explicit 3-role production URLs (``KOSHAI_DATABASE_URL``, ``KOSHAI_AUTH_DATABASE_URL``,
    ``KOSHAI_OWNER_DATABASE_URL``) + KMS-injected ``KOSHAI_KEK_B64`` & ``KOSHAI_PEPPER``.
  * Single-URL PaaS hosting (Render, Railway, Fly, Neon): provide ``DATABASE_URL`` (or
    ``KOSHAI_OWNER_DATABASE_URL``) and ``KOSHAI_MASTER_SECRET``; the 3 database roles and
    derived keys are bootstrapped automatically while keeping the exact same RLS boundaries.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
from datetime import date
from functools import lru_cache
from typing import Literal
from urllib.parse import quote, urlsplit, urlunsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# A fixed, publicly-known key. It exists only so `env=dev|test` works out of the box
# and is rejected by the validator below everywhere else.
_DEV_KEK_B64 = base64.b64encode(b"koshai-dev-only-kek-not-a-secret").decode()
_DEV_PEPPER = "koshai-dev-only-pepper-not-a-secret"

PROVIDER_URLS = ("google_auth_url", "google_token_url", "google_api_url", "microsoft_login_url", "microsoft_graph_url",
                 "razorpay_auth_url", "razorpay_api_url")


def normalize_pg_url(url: str) -> str:
    """Normalize ``postgres://`` (emitted by Render/Heroku) to ``postgresql://``."""
    stripped = url.strip()
    if stripped.startswith("postgres://"):
        return "postgresql://" + stripped[len("postgres://") :]
    return stripped


def derive_role_password(pepper: str, role: str) -> str:
    """Derive a deterministic hex password for a least-privilege Postgres role."""
    return hmac.new(pepper.encode("utf-8"), f"db:{role}:v1".encode(), hashlib.sha256).hexdigest()[:32]


def with_role_credentials(base_url: str, role: str, password: str) -> str:
    """Rewrite userinfo in a Postgres URL so the API connects as ``role`` instead of owner.

    Supabase's pooler tells projects apart by the user name, ``role.project``, so the project part is kept.
    """
    parts = urlsplit(normalize_pg_url(base_url))
    host = parts.hostname or "localhost"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parts.port}" if parts.port else ""
    if host.endswith(".pooler.supabase.com") and "." in (parts.username or ""):
        role = f"{role}.{(parts.username or '').split('.', 1)[1]}"
    netloc = f"{quote(role, safe='')}:{quote(password, safe='')}@{host}{port}"
    return urlunsplit((parts.scheme or "postgresql", netloc, parts.path, parts.query, parts.fragment))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KOSHAI_", env_file=".env", extra="ignore")

    env: Literal["dev", "test", "staging", "prod"] = "dev"
    public_url: str = "http://localhost:3000"
    allowed_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])
    trusted_proxy_hops: int = 0  # how many X-Forwarded-For hops to trust (0 = use socket peer)
    visitor_key: SecretStr | None = None  # shared with the website, which then says who is visiting (KOSHAI_VISITOR_KEY)

    # --- Database: three roles, three blast radii -------------------------------------
    database_url: str = ""  # koshai_app   — tenant plane, NOBYPASSRLS
    auth_database_url: str = ""  # koshai_auth  — identity plane only
    owner_database_url: str = ""  # admin/owner  — migrations only, never used by the API
    app_db_password: SecretStr | None = None
    auth_db_password: SecretStr | None = None
    auto_migrate: bool = False  # used by `python -m koshai.boot` on single-service PaaS deploys
    db_pool_min: int = 1
    db_pool_max: int = 10
    db_statement_timeout_ms: int = 15_000
    db_pgbouncer: bool = False  # True on Neon pooled endpoints: disables prepared statements

    # --- Cryptography ------------------------------------------------------------------
    master_secret: SecretStr | None = None  # optional PaaS root secret (>=32 chars); derives KEK + pepper if unset
    kek_b64: SecretStr = SecretStr(_DEV_KEK_B64)  # 32-byte key-encryption key (KMS-injected in prod)
    pepper: SecretStr = SecretStr(_DEV_PEPPER)  # HMAC pepper for recovery codes / email hashes

    # --- Sessions & authentication -----------------------------------------------------
    cookie_secure: bool | None = None  # None => secure everywhere except dev/test
    session_idle_minutes: int = 30
    session_absolute_hours: int = 12
    step_up_minutes: int = 5  # freshness window for sensitive operations
    challenge_minutes: int = 10
    max_failed_logins: int = 5
    lockout_minutes: int = 15
    password_min_length: int = 12
    check_leaked_passwords: bool = True
    totp_issuer: str = "KoshAI"
    # Verification codes and password links by email, through the Gmail API (docs/EMAIL.md). Uses the Google app below.
    # With both set, an email must be verified before the account opens.
    gmail_sender: str = ""  # the Gmail address they come from
    gmail_sender_token: SecretStr | None = None  # may send, cannot read
    mail_to_log: bool = False  # dev and tests: ask for the codes, and write them to the log
    signup_enabled: bool = True

    # --- Rate limiting -----------------------------------------------------------------
    redis_url: str | None = None  # optional; in-memory sliding window when unset
    # Per internet address. Indian mobile networks and offices put many people behind one; one person opening pages quickly makes about 300.
    rate_limit_per_minute: int = 1500
    auth_rate_limit_per_minute: int = 10
    mcp_rate_limit_per_minute: int = 120  # per API key, on POST /api/v1/mcp

    # --- Sarvam AI ---------------------------------------------------------------------
    sarvam_api_key: SecretStr | None = None
    sarvam_base_url: str = "https://api.sarvam.ai"
    ai_provider: Literal["auto", "sarvam", "offline"] = "auto"
    sarvam_credit_inr: float | None = Field(default=None, ge=0)  # all credits ever bought on the key; unset = no viewer and no stop
    # The Voice Agent that asks customers when they will pay (Sarvam dashboard > Voice Agents). Empty = pick a date instead of talking.
    sarvam_managed_agents_url: str = "https://chat.sarvamclaw.sarvam.ai"
    sarvam_agents_url: str = "https://apps.sarvam.ai/api/app-runtime"
    sarvam_talk_org: str = ""
    sarvam_talk_workspace: str = ""
    sarvam_talk_agent: str = ""
    sarvam_talk_key: SecretStr | None = None  # Voice Agents has its own key and refuses the one above
    sarvam_stop_at_percent: int = Field(default=80, ge=1, le=100)  # stop calling Sarvam at this share of the credits
    demo_ready: int | None = Field(default=None, ge=0, le=10)  # sample businesses kept ready for visitors: 5 on a public server, none elsewhere; 0 = made when someone asks, which takes longer
    operator_emails: list[str] = Field(default_factory=list)  # who may change the credits on a hosted server: ["you@example.in"]
    sarvam_spent_before_inr: float = Field(default=0, ge=0)  # used elsewhere on the same key
    ai_timeout_seconds: float = 30.0

    # --- Connected accounts (docs/CONNECT.md) ------------------------------------------
    # Register one app with each provider; its redirect address is <public_url>/connect/callback.
    google_client_id: str = ""
    google_client_secret: SecretStr | None = None
    microsoft_client_id: str = ""
    microsoft_client_secret: SecretStr | None = None
    razorpay_client_id: str = ""
    razorpay_client_secret: SecretStr | None = None
    razorpay_webhook_secret: SecretStr | None = None  # the app-wide webhook secret from the partner dashboard
    razorpay_mode: Literal["live", "test"] = "live"
    # Where the providers live. Only the practice server (scripts/dev.py --practice-logins) changes these.
    google_auth_url: str = "https://accounts.google.com"
    google_token_url: str = "https://oauth2.googleapis.com"  # noqa: S105 - an address
    google_api_url: str = "https://gmail.googleapis.com"
    microsoft_login_url: str = "https://login.microsoftonline.com"
    microsoft_graph_url: str = "https://graph.microsoft.com"
    razorpay_auth_url: str = "https://auth.razorpay.com"
    razorpay_api_url: str = "https://api.razorpay.com"

    # --- Uploads -----------------------------------------------------------------------
    max_upload_mb: int = 15
    max_audio_seconds: int = 30
    clamd_socket: str | None = None  # e.g. /var/run/clamav/clamd.ctl or tcp://clamav:3310
    storage_backend: Literal["local", "db"] = "local"  # 'db' survives ephemeral PaaS restarts
    storage_dir: str = ".data/objects"

    # --- Background work ---------------------------------------------------------------
    run_worker_in_process: bool = True
    keep_awake_urls: list[str] = Field(default_factory=list)  # visited by day, on free hosts that sleep (koshai/keep_awake.py)
    keep_awake_all_day_until: date | None = None  # nights too, up to and including this date

    @property
    def is_prod_like(self) -> bool:
        return self.env in ("staging", "prod")

    @property
    def secure_cookies(self) -> bool:
        return self.is_prod_like if self.cookie_secure is None else self.cookie_secure

    @property
    def kek(self) -> bytes:
        return base64.b64decode(self.kek_b64.get_secret_value())

    @property
    def resolved_ai_provider(self) -> Literal["sarvam", "offline"]:
        if self.ai_provider == "auto":
            return "sarvam" if self.sarvam_api_key else "offline"
        return self.ai_provider

    def resolved_role_password(self, role: Literal["koshai_app", "koshai_auth"]) -> str:
        explicit = self.app_db_password if role == "koshai_app" else self.auth_db_password
        if explicit is not None and explicit.get_secret_value():
            return explicit.get_secret_value()
        return derive_role_password(self.pepper.get_secret_value(), role)

    @model_validator(mode="after")
    def _harden(self) -> Settings:
        if self.public_url == "http://localhost:3000" and os.environ.get("RENDER_EXTERNAL_URL"):
            self.public_url = os.environ["RENDER_EXTERNAL_URL"].strip().rstrip("/")
        elif "://" not in self.public_url and self.public_url.strip():
            scheme = "https" if self.is_prod_like else "http"
            self.public_url = f"{scheme}://{self.public_url.strip().rstrip('/')}"
        else:
            self.public_url = self.public_url.strip().rstrip("/")

        if self.allowed_origins == ["http://localhost:3000"] and self.public_url != "http://localhost:3000":
            self.allowed_origins = [self.public_url]

        if self.master_secret is not None:
            ms = self.master_secret.get_secret_value()
            if len(ms) < 32:
                raise ValueError("KOSHAI_MASTER_SECRET must be at least 32 characters")
            if self.kek_b64.get_secret_value() == _DEV_KEK_B64:
                derived_kek = hashlib.sha256(b"koshai:kek:v1:" + ms.encode("utf-8")).digest()
                self.kek_b64 = SecretStr(base64.b64encode(derived_kek).decode("ascii"))
            if self.pepper.get_secret_value() == _DEV_PEPPER:
                derived_pepper = hmac.new(ms.encode("utf-8"), b"koshai:pepper:v1", hashlib.sha256).hexdigest()
                self.pepper = SecretStr(derived_pepper)

        if not self.owner_database_url and os.environ.get("DATABASE_URL"):
            self.owner_database_url = os.environ["DATABASE_URL"]
        self.owner_database_url = normalize_pg_url(self.owner_database_url) if self.owner_database_url else ""
        self.database_url = normalize_pg_url(self.database_url) if self.database_url else ""
        self.auth_database_url = normalize_pg_url(self.auth_database_url) if self.auth_database_url else ""

        if self.owner_database_url and self.pepper.get_secret_value() != _DEV_PEPPER:
            if not self.database_url:
                self.database_url = with_role_credentials(
                    self.owner_database_url, "koshai_app", self.resolved_role_password("koshai_app")
                )
            if not self.auth_database_url:
                self.auth_database_url = with_role_credentials(
                    self.owner_database_url, "koshai_auth", self.resolved_role_password("koshai_auth")
                )

        try:
            kek = base64.b64decode(self.kek_b64.get_secret_value(), validate=True)
        except Exception as exc:  # pragma: no cover - defensive
            raise ValueError("KOSHAI_KEK_B64 must be valid base64") from exc
        if len(kek) != 32:
            raise ValueError("KOSHAI_KEK_B64 must decode to exactly 32 bytes")
        if self.env == "test" and "check_leaked_passwords" not in self.model_fields_set:
            self.check_leaked_passwords = False
        if self.is_prod_like:
            problems = []
            if self.kek_b64.get_secret_value() == _DEV_KEK_B64:
                problems.append("KOSHAI_KEK_B64 is the public development key (or set KOSHAI_MASTER_SECRET)")
            if self.pepper.get_secret_value() == _DEV_PEPPER or len(self.pepper.get_secret_value()) < 32:
                problems.append("KOSHAI_PEPPER must be a unique secret of at least 32 characters")
            if not self.secure_cookies:
                problems.append("cookies must be Secure outside dev/test")
            if self.mail_to_log:
                problems.append("mail_to_log writes sign-in codes to the log: dev and test only")
            if any(o.startswith("http://") for o in self.allowed_origins) or self.public_url.startswith("http://"):
                problems.append("public_url / allowed_origins must be https outside dev/test")
            if any(not str(getattr(self, name)).startswith("https://") for name in PROVIDER_URLS):
                problems.append("provider addresses (Google, Microsoft, Razorpay) must be https")
            if not (self.database_url and self.auth_database_url):
                problems.append("KOSHAI_DATABASE_URL and KOSHAI_AUTH_DATABASE_URL are required")
            if self.database_url and self.database_url == self.owner_database_url:
                problems.append("the API must not run with the owner/migration database role")
            if problems:
                raise ValueError("refusing to start with insecure configuration: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
