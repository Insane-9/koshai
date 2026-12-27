"""Application services, built once at startup and shared by requests, jobs and tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from koshai.ai.gateway import AIGateway
from koshai.ai.spend import SpendMeter
from koshai.config import Settings
from koshai.core.account_mail import GmailMailer
from koshai.core.crypto import LocalKeyWrapper, TenantKeyring
from koshai.core.db import Database
from koshai.core.mailer import ConsoleMailer, Mailer
from koshai.core.ratelimit import RateLimiter, build_rate_limiter


@dataclass
class Container:
    settings: Settings
    db: Database
    limiter: RateLimiter
    wrapper: LocalKeyWrapper
    keyring: TenantKeyring
    mailer: Mailer
    account_mailer: GmailMailer | ConsoleMailer
    ai: AIGateway
    spend: SpendMeter

    @property
    def storage_root(self) -> Path:
        root = Path(self.settings.storage_dir)
        root.mkdir(parents=True, exist_ok=True)
        return root


_current: Container | None = None


def _account_mailer(s: Settings) -> GmailMailer | ConsoleMailer:
    if s.gmail_sender and s.gmail_sender_token and s.google_client_id and s.google_client_secret:
        return GmailMailer(s.google_client_id, s.google_client_secret.get_secret_value(), s.gmail_sender_token.get_secret_value(),
                           s.gmail_sender, s.google_token_url, s.google_api_url)
    return ConsoleMailer(delivers=s.mail_to_log)


def build_container(settings: Settings, db: Database | None = None) -> Container:
    global _current  # noqa: PLW0603 - deliberate process-wide singleton
    wrapper = LocalKeyWrapper(settings.kek)
    db = db or Database(settings)
    spend = SpendMeter(settings, db)
    if settings.resolved_ai_provider == "sarvam":
        from koshai.ai.sarvam import SarvamGateway

        ai: AIGateway = SarvamGateway(settings, spend=spend)
    else:
        from koshai.ai.offline import OfflineGateway

        ai = OfflineGateway()
    _current = Container(
        settings=settings,
        db=db,
        limiter=build_rate_limiter(settings.redis_url),
        wrapper=wrapper,
        keyring=TenantKeyring(wrapper),
        mailer=ConsoleMailer(),
        account_mailer=_account_mailer(settings),
        ai=ai,
        spend=spend,
    )
    return _current


def get_container() -> Container:
    if _current is None:
        raise RuntimeError("container has not been built")
    return _current
