"""Raw MIME -> a small, bounded, in-memory view of one email. Nothing here touches storage.

Untrusted input: every size is capped, malformed parts are skipped rather than fatal, HTML is
reduced to text (never rendered), and headers that the sender controls are never trusted for
authentication — only the ``Authentication-Results`` header added by the receiving server is.
"""

from __future__ import annotations

import contextlib
import email
import email.policy
import email.utils
import hashlib
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.message import EmailMessage
from html.parser import HTMLParser

from koshai.core.errors import Invalid

MAX_MIME_BYTES = 25 * 1024 * 1024
MAX_PARTS = 60
MAX_ATTACHMENTS = 10
MAX_BODY_CHARS = 50_000
MAX_SUBJECT_CHARS = 300


@dataclass(slots=True)
class Attachment:
    filename: str
    declared_type: str
    data: bytes


@dataclass(slots=True)
class AuthResults:
    spf: str = "none"
    dkim: str = "none"
    dmarc: str = "none"
    authserv_id: str | None = None
    dkim_domains: list[str] = field(default_factory=list)
    spf_domain: str | None = None
    headers_seen: int = 0


@dataclass(slots=True)
class ParsedMail:
    message_id: str
    from_address: str
    from_domain: str
    reply_to_domain: str | None
    subject: str
    body: str
    attachments: list[Attachment]
    skipped_attachments: int
    auth_header_values: list[str]
    list_unsubscribe: bool
    sent_at: datetime | None = None  # the sender's claim: for display and sorting only

    @property
    def message_hash(self) -> bytes:
        return hashlib.sha256(self.message_id.encode("utf-8", "replace")).digest()


def _sent_at(value: str | None) -> datetime | None:
    try:
        when = email.utils.parsedate_to_datetime(value or "")
        when = when if when.tzinfo else when.replace(tzinfo=UTC)
        return when if when.year >= 2000 else None
    except (ValueError, TypeError, OverflowError):
        return None


class _TextOnly(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "head"):
            self._skip += 1
        elif tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    parser = _TextOnly()
    try:
        parser.feed(html[: MAX_BODY_CHARS * 4])
        parser.close()
    except Exception:
        return re.sub(r"<[^>]*>", " ", html)
    return "".join(parser.parts)


def _domain(addr: str) -> str:
    _, _, dom = addr.rpartition("@")
    dom = dom.strip().strip(">").lower().rstrip(".")
    if dom and not dom.isascii():
        with contextlib.suppress(UnicodeError):  # left as-is on failure; the scorer flags non-ASCII
            dom = dom.encode("idna").decode("ascii")
    return dom[:253]


def _header(msg: EmailMessage, name: str) -> str:
    try:
        value = msg.get(name)
    except Exception:
        return ""
    return str(value or "")


def _text_of(part: EmailMessage) -> str:
    try:
        content = part.get_content()
    except Exception:
        payload = part.get_payload(decode=True) or b""
        content = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
    return content if isinstance(content, str) else ""


def parse(raw: bytes) -> ParsedMail:
    if not raw or not raw.strip():
        raise Invalid("The email is empty.", code="empty_email")
    if len(raw) > MAX_MIME_BYTES:
        raise Invalid("The email is too large.", code="email_too_large")
    try:
        msg = email.message_from_bytes(raw, policy=email.policy.default)
    except Exception as exc:
        raise Invalid("The email could not be read.", code="invalid_mime") from exc
    assert isinstance(msg, EmailMessage)

    _, from_addr = email.utils.parseaddr(_header(msg, "From"))
    from_addr = from_addr.strip().lower()[:254]
    if "@" not in from_addr:
        raise Invalid("The email has no usable From address.", code="invalid_mime")
    _, reply_to = email.utils.parseaddr(_header(msg, "Reply-To"))
    message_id = _header(msg, "Message-ID").strip()[:500]
    if not message_id:  # stable fallback so retries still de-duplicate
        message_id = "sha256:" + hashlib.sha256(raw).hexdigest()

    plain: list[str] = []
    html: list[str] = []
    attachments: list[Attachment] = []
    skipped = 0
    for count, part in enumerate(msg.walk()):
        if count >= MAX_PARTS:
            break
        if part.is_multipart():
            continue
        disposition = part.get_content_disposition()
        ctype = part.get_content_type()
        filename = part.get_filename()
        if disposition == "attachment" or (filename and disposition != "inline") or (
                disposition == "inline" and filename and not ctype.startswith("text/")):
            data = part.get_payload(decode=True)
            if not isinstance(data, bytes):
                skipped += 1
                continue
            if len(attachments) >= MAX_ATTACHMENTS:
                skipped += 1
                continue
            attachments.append(Attachment(filename=str(filename or "attachment")[:160], declared_type=ctype[:100],
                                          data=data))
        elif ctype == "text/plain":
            plain.append(_text_of(part))
        elif ctype == "text/html":
            html.append(_text_of(part))

    body = "\n".join(plain) if any(p.strip() for p in plain) else html_to_text("\n".join(html))
    body = re.sub(r"[ \t\r\f\v]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n\n", body).strip()[:MAX_BODY_CHARS]
    subject = re.sub(r"\s+", " ", _header(msg, "Subject")).strip()[:MAX_SUBJECT_CHARS]
    try:
        auth_values = [str(v) for v in (msg.get_all("Authentication-Results") or [])]
    except Exception:
        auth_values = []
    return ParsedMail(
        message_id=message_id, from_address=from_addr, from_domain=_domain(from_addr),
        reply_to_domain=_domain(reply_to) if "@" in reply_to else None, subject=subject, body=body,
        attachments=attachments, skipped_attachments=skipped, auth_header_values=auth_values,
        list_unsubscribe=bool(_header(msg, "List-Unsubscribe")), sent_at=_sent_at(_header(msg, "Date")))


# ---------------------------------------------------------------------------------------
# Authentication-Results (RFC 8601)
# ---------------------------------------------------------------------------------------
_COMMENT = re.compile(r"\([^()]*\)")
_METHOD = re.compile(r"^\s*([a-z0-9_-]+)\s*=\s*([a-z]+)", re.IGNORECASE)
_PROP = re.compile(r"\b([a-z]+)\.([a-z_-]+)\s*=\s*\"?([^\s;\"]+)", re.IGNORECASE)
_RESULTS = {"pass", "fail", "softfail", "neutral", "none", "temperror", "permerror", "policy", "bestguesspass"}


def _strip_comments(value: str) -> str:
    previous = None
    while previous != value:
        previous, value = value, _COMMENT.sub(" ", value)
    return value


def parse_auth_results(values: list[str], *, authserv_id: str | None = None) -> AuthResults:
    """Read SPF/DKIM/DMARC verdicts from the header the receiving server added.

    With ``authserv_id`` configured, only a header from that server counts (anything else could
    have been written by the sender). Without it, the topmost header is used: the last hop
    prepends its own, so it is the one closest to us.
    """
    out = AuthResults(headers_seen=len(values))
    chosen: str | None = None
    for value in values:
        head = _strip_comments(value).split(";", 1)[0].strip().split()
        server = head[0].lower() if head else ""
        if authserv_id is None or server == authserv_id.lower():
            chosen = value
            out.authserv_id = server or None
            break
    if chosen is None:
        return out
    clauses = _strip_comments(chosen).split(";")
    if out.authserv_id and "=" in out.authserv_id:
        out.authserv_id = None  # Microsoft 365 leaves the server name out and starts with "spf=…"
    else:
        clauses = clauses[1:]
    for clause in clauses:
        match = _METHOD.match(clause)
        if not match:
            continue
        method, result = match.group(1).lower(), match.group(2).lower()
        if result not in _RESULTS:
            result = "permerror"
        props = {f"{m.group(1).lower()}.{m.group(2).lower()}": m.group(3).lower() for m in _PROP.finditer(clause)}
        if method == "spf" and out.spf == "none":
            out.spf = result
            mailfrom = props.get("smtp.mailfrom") or props.get("smtp.helo")
            if mailfrom:
                out.spf_domain = _domain(mailfrom) if "@" in mailfrom else mailfrom[:253]
        elif method == "dkim":
            if result == "pass":
                out.dkim = "pass"
                domain = props.get("header.d") or (_domain(props["header.i"]) if "header.i" in props else None)
                if domain:
                    out.dkim_domains.append(domain[:253])
            elif out.dkim == "none":
                out.dkim = result
        elif method == "dmarc" and out.dmarc == "none":
            out.dmarc = result
    return out


def aligned(domain: str | None, from_domain: str) -> bool:
    """Relaxed DMARC alignment: same domain or one is a subdomain of the other."""
    if not domain:
        return False
    a, b = domain.lower(), from_domain.lower()
    return a == b or a.endswith("." + b) or b.endswith("." + a)
