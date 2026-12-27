"""Transactional mail (password reset, e-sign links, auditor invites).

``ConsoleMailer`` (dev/test) records messages instead of sending them. ``SmtpMailer`` talks
to any SMTP relay over STARTTLS. Message bodies are plain text and never include secrets
other than single-use, expiring links.
"""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol

import structlog

log = structlog.get_logger("mailer")


@dataclass(slots=True)
class Mail:
    to: str
    subject: str
    body: str
    html: str | None = None


class Mailer(Protocol):
    async def send(self, mail: Mail) -> None: ...


@dataclass
class ConsoleMailer:
    outbox: list[Mail] = field(default_factory=list)
    delivers: bool = False  # True only in dev and tests, where someone reads the codes from the log

    async def send(self, mail: Mail) -> None:
        self.outbox.append(mail)
        if len(self.outbox) > 200:
            del self.outbox[:100]
        log.info("mail.console", to=mail.to, subject=mail.subject, body=mail.body)


@dataclass
class SmtpMailer:
    host: str
    port: int
    username: str
    password: str
    sender: str

    async def send(self, mail: Mail) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = self.sender, mail.to, mail.subject
        message.set_content(mail.body)

        def _send() -> None:
            with smtplib.SMTP(self.host, self.port, timeout=15) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(self.username, self.password)
                smtp.send_message(message)

        await asyncio.to_thread(_send)
