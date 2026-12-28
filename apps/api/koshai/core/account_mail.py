"""Emails about a person's own account: verification codes and password links.

They go out through the Gmail API, over HTTPS, from the operator's own Gmail: free servers such as
Render's block the ports that ordinary mail (SMTP) needs. The permission we hold can only send; it
cannot read the mailbox. Other mail (invitations, reminders) does not go this way, so that a
stranger can never make this Gmail account write to people of their choice. Setup: docs/EMAIL.md.
"""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr
from html import escape

import httpx

from koshai.core.mailer import Mail

# Tests point this at a stand-in.
transport: httpx.AsyncBaseTransport | None = None
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
FOOTER = "This is an automated email sent on behalf of KoshAI. Please do not reply."


class MailFailed(OSError):
    """The email did not go out."""


@dataclass
class GmailMailer:
    client_id: str
    client_secret: str
    refresh_token: str
    sender: str
    token_url: str
    api_url: str
    delivers: bool = True
    _access: str = field(default="", repr=False)
    _until: float = 0.0

    async def send(self, mail: Mail) -> None:
        message = EmailMessage()
        message["From"], message["To"], message["Subject"] = formataddr(("KoshAI", self.sender)), mail.to, mail.subject
        message.set_content(mail.body)
        if mail.html:
            message.add_alternative(mail.html, subtype="html")
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        try:
            async with httpx.AsyncClient(timeout=20, transport=transport) as client:
                if time.monotonic() >= self._until:
                    await self._sign_in(client)
                response = await client.post(f"{self.api_url}/gmail/v1/users/me/messages/send", json={"raw": raw},
                                             headers={"Authorization": f"Bearer {self._access}"})
        except httpx.HTTPError as exc:
            raise MailFailed("Gmail could not be reached.") from exc
        if response.status_code != 200:
            self._until = 0.0
            raise MailFailed(f"Gmail refused the email ({response.status_code}).")

    async def _sign_in(self, client: httpx.AsyncClient) -> None:
        reply = await client.post(f"{self.token_url}/token", data={
            "client_id": self.client_id, "client_secret": self.client_secret, "refresh_token": self.refresh_token,
            "grant_type": "refresh_token"})
        if reply.status_code != 200:
            raise MailFailed(f"Google refused the sending permission ({reply.status_code}). Make a new one: docs/EMAIL.md.")
        body = reply.json()
        self._access, self._until = str(body["access_token"]), time.monotonic() + float(body.get("expires_in", 3600)) - 120


def _page(public_url: str, heading: str, inner: str, after: str) -> str:
    return f"""<!doctype html>
<html lang="en"><body style="margin:0;padding:0;background:#f4f1ea">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f4f1ea;padding:32px 12px"><tr><td align="center">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:480px;background:#ffffff;border:1px solid #e6e0d4;border-radius:16px;font-family:-apple-system,'Segoe UI',Roboto,Arial,sans-serif;color:#16130e">
<tr><td style="background:#16130e;border-radius:15px 15px 0 0;padding:18px 28px">
<img src="{escape(public_url)}/icon-192.png" width="32" height="32" alt="" style="vertical-align:middle;border:0;border-radius:9px">
<span style="vertical-align:middle;margin-left:8px;font-size:20px;font-weight:600;color:#fbfaf7">Kosh<span style="color:#ff8a3d">AI</span></span></td></tr>
<tr><td style="padding:28px">
<h1 style="margin:0 0 12px;font-size:20px;line-height:1.35">{escape(heading)}</h1>
{inner}
<p style="margin:20px 0 0;font-size:14px;line-height:1.6;color:#5d564a">{escape(after)}</p>
</td></tr>
<tr><td style="border-top:1px solid #e6e0d4;padding:16px 28px;font-size:12px;line-height:1.6;color:#7a7265">{escape(FOOTER)}</td></tr>
</table></td></tr></table></body></html>"""


def code_mail(public_url: str, *, to: str, name: str, code: str, minutes: int) -> Mail:
    why = "Use this code to verify your email and open your KoshAI account."
    after = (f"The code works once, for {minutes} minutes. Never share it: KoshAI will not ask you for it. "
             "If you did not sign up, ignore this email.")
    inner = (f'<p style="margin:0;font-size:15px;line-height:1.6">Hello {escape(name)},<br>{escape(why)}</p>'
             '<p style="margin:20px 0 0;padding:16px;background:#fdeede;border:1px solid #f6c9a4;border-radius:12px;'
             f'text-align:center;font-size:32px;font-weight:700;letter-spacing:8px">{escape(code)}</p>')
    return Mail(to=to, subject=f"{code} is your KoshAI code", html=_page(public_url, "Verify your email", inner, after),
                body=f"Hello {name},\n\n{why}\n\n{code}\n\n{after}\n\n{FOOTER}")


def _button(link: str, label: str) -> str:
    return (f'<a href="{escape(link)}" style="display:inline-block;margin-top:20px;background:#d9540b;color:#ffffff;text-decoration:none;'
            f'font-size:15px;font-weight:600;padding:12px 22px;border-radius:10px">{escape(label)}</a>')


def credits_asked_mail(public_url: str, *, to: str, who: str, demo: bool, used: str) -> Mail:
    """To whoever runs the server."""
    link = f"{public_url}/settings?tab=admin"
    why = (f"A visitor trying the sample business has used {used} AI credits and asks for more." if demo
           else f"{who} has used {used} AI credits and asks for more.")
    after = "They can keep typing entries while they wait. You will also see this when you open KoshAI."
    inner = f'<p style="margin:0;font-size:15px;line-height:1.6">{escape(why)}</p>' + _button(link, "Open the request")
    return Mail(to=to, subject="A demo visitor asks for more AI credits" if demo else f"{_one_line(who)} asks for more AI credits",
                html=_page(public_url, "More credits asked for", inner, after), body=f"{why}\n\nOpen the request:\n{link}\n\n{after}\n\n{FOOTER}")


def credits_added_mail(public_url: str, *, to: str, name: str, left: str) -> Mail:
    """To the person who got them."""
    link = f"{public_url}/home"
    why = f"Your AI credits have been topped up. You now have {left} credits."
    after = "Mira can listen, speak and answer again. Credits go down only when KoshAI uses AI for you; typing simple entries stays free."
    inner = f'<p style="margin:0;font-size:15px;line-height:1.6">Hello {escape(name)},<br>{escape(why)}</p>' + _button(link, "Open KoshAI")
    return Mail(to=to, subject=f"You have {left} AI credits in KoshAI", html=_page(public_url, "Your credits are here", inner, after),
                body=f"Hello {name},\n\n{why}\n\nOpen KoshAI:\n{link}\n\n{after}\n\n{FOOTER}")


def _one_line(text: str) -> str:
    return " ".join(text.split())[:80]


def reset_mail(public_url: str, *, to: str, link: str) -> Mail:
    after = ("The link works once, for 30 minutes. If you use an authenticator app, you will "
             "still need its code to sign in. If you did not ask for this, ignore this email.")
    why = "Someone asked to reset the password for this KoshAI account."
    inner = (f'<p style="margin:0 0 20px;font-size:15px;line-height:1.6">{why}</p>'
             f'<a href="{escape(link)}" style="display:inline-block;background:#d9540b;color:#ffffff;text-decoration:none;'
             'font-size:15px;font-weight:600;padding:12px 22px;border-radius:10px">Choose a new password</a>'
             f'<p style="margin:16px 0 0;font-size:12px;line-height:1.5;color:#7a7265;word-break:break-all">{escape(link)}</p>')
    return Mail(to=to, subject="Reset your KoshAI password", html=_page(public_url, "Reset your password", inner, after),
                body=f"{why}\n\nOpen this link to choose a new one:\n{link}\n\n{after}\n\n{FOOTER}")
