"""Sign in with Google, Microsoft or Razorpay: the OAuth 2.0 authorization-code flow, once, for all three.

* ``authorize_url`` builds the address of the provider's own sign-in page. KoshAI never sees the password.
* ``exchange`` / ``refresh`` / ``revoke`` talk to the provider's token endpoint from the server.
* PKCE (S256) is sent to Google and Microsoft. Razorpay does not document it, so it is not sent there.

``Refused`` means the person has to sign in again. ``Unreachable`` means try later: nothing is wrong
with the sign-in.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from urllib.parse import urlencode

import httpx

from koshai.config import Settings
from koshai.core.errors import AppError

ProviderKey = Literal["google", "microsoft", "razorpay"]
CALLBACK_PATH = "/connect/callback"
TIMEOUT = httpx.Timeout(15.0, connect=6.0)

GMAIL_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
GRAPH_SCOPES = ("https://graph.microsoft.com/User.Read", "https://graph.microsoft.com/Mail.Read")

# Tests point this at the fake provider server; production uses the network.
transport: httpx.AsyncBaseTransport | None = None


class NotSetUp(AppError):
    status, code = 503, "provider_not_set_up"


class Refused(AppError):
    status, code = 409, "sign_in_refused"


class Unreachable(AppError):
    status, code = 502, "provider_unreachable"


@dataclass(frozen=True, slots=True)
class Provider:
    key: ProviderKey
    label: str
    client_id: str
    client_secret: str
    authorize: str
    token: str
    revoke: str | None
    scopes: tuple[str, ...]
    params: dict[str, str] = field(default_factory=dict)
    token_params: dict[str, str] = field(default_factory=dict)
    json_body: bool = False
    pkce: bool = True


@dataclass(slots=True)
class Tokens:
    access_token: str
    refresh_token: str | None
    expires_at: datetime
    scope: str = ""
    account_id: str | None = None

    def dump(self) -> dict[str, Any]:
        return {"access_token": self.access_token, "refresh_token": self.refresh_token,
                "expires_at": self.expires_at.isoformat(), "scope": self.scope}

    @classmethod
    def load(cls, blob: dict[str, Any]) -> Tokens:
        return cls(str(blob["access_token"]), blob.get("refresh_token"), datetime.fromisoformat(blob["expires_at"]),
                   str(blob.get("scope") or ""))

    def fresh_for(self, seconds: int) -> bool:
        return self.expires_at > datetime.now(UTC) + timedelta(seconds=seconds)


def _provider(s: Settings, key: ProviderKey) -> tuple[str, str, Provider]:
    if key == "google":
        secret = s.google_client_secret
        return s.google_client_id, secret.get_secret_value() if secret else "", Provider(
            "google", "Google", s.google_client_id, secret.get_secret_value() if secret else "",
            f"{s.google_auth_url}/o/oauth2/v2/auth", f"{s.google_token_url}/token", f"{s.google_token_url}/revoke",
            (GMAIL_SCOPE,), {"access_type": "offline", "prompt": "consent select_account"})
    if key == "microsoft":
        secret = s.microsoft_client_secret
        return s.microsoft_client_id, secret.get_secret_value() if secret else "", Provider(
            "microsoft", "Microsoft", s.microsoft_client_id, secret.get_secret_value() if secret else "",
            f"{s.microsoft_login_url}/common/oauth2/v2.0/authorize", f"{s.microsoft_login_url}/common/oauth2/v2.0/token",
            None, ("openid", "offline_access", *GRAPH_SCOPES), {"response_mode": "query", "prompt": "select_account"})
    secret = s.razorpay_client_secret
    return s.razorpay_client_id, secret.get_secret_value() if secret else "", Provider(
        "razorpay", "Razorpay", s.razorpay_client_id, secret.get_secret_value() if secret else "",
        f"{s.razorpay_auth_url}/authorize", f"{s.razorpay_auth_url}/token", f"{s.razorpay_auth_url}/revoke",
        ("read_only",), token_params={"mode": s.razorpay_mode}, json_body=True, pkce=False)


def is_set_up(settings: Settings, key: ProviderKey) -> bool:
    client_id, secret, _ = _provider(settings, key)
    return bool(client_id and secret)


def provider(settings: Settings, key: ProviderKey) -> Provider:
    client_id, secret, spec = _provider(settings, key)
    if not (client_id and secret):
        raise NotSetUp(f"{spec.label} sign-in needs a one-time setup by whoever runs this server.")
    return spec


def redirect_uri(settings: Settings) -> str:
    return settings.public_url + CALLBACK_PATH


def authorize_url(settings: Settings, spec: Provider, *, state: str, verifier: str, login_hint: str | None = None) -> str:
    query = {"client_id": spec.client_id, "response_type": "code", "redirect_uri": redirect_uri(settings),
             "scope": " ".join(spec.scopes), "state": state, **spec.params}
    if spec.pkce:
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        query |= {"code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(), "code_challenge_method": "S256"}
    if login_hint and spec.key != "razorpay":
        query["login_hint"] = login_hint
    return f"{spec.authorize}?{urlencode(query)}"


def admin_consent_url(settings: Settings) -> str:
    """The page where a company's Microsoft 365 administrator approves KoshAI once for everyone there."""
    spec = provider(settings, "microsoft")
    query = {"client_id": spec.client_id, "scope": " ".join(GRAPH_SCOPES), "redirect_uri": redirect_uri(settings),
             "state": "admin"}
    return f"{settings.microsoft_login_url}/organizations/v2.0/adminconsent?{urlencode(query)}"


def http() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, transport=transport, follow_redirects=False)


async def _call(spec: Provider, url: str, body: dict[str, str]) -> dict[str, Any]:
    try:
        async with http() as client:
            response = await (client.post(url, json=body) if spec.json_body else client.post(url, data=body))
    except httpx.HTTPError as exc:
        raise Unreachable(f"{spec.label} could not be reached. Try again in a minute.") from exc
    if response.status_code == 429 or response.status_code >= 500:
        raise Unreachable(f"{spec.label} is busy right now. Try again in a minute.")
    try:
        data = response.json() if response.content else {}
    except ValueError:
        data = {}
    if response.status_code >= 400:
        reason = data.get("error") if isinstance(data, dict) else None
        if reason in ("invalid_client", "unauthorized_client"):
            # Our registration is wrong, not the person's sign-in: never mark their account as signed out for it.
            raise Unreachable(f"{spec.label} did not accept this server's client ID and secret. Check the setup.",
                              code="provider_setup_wrong", status=503)
        raise Refused(f"{spec.label} did not accept the sign-in. Please sign in again.")
    return data if isinstance(data, dict) else {}


def _tokens(spec: Provider, data: dict[str, Any], *, keep_refresh: str | None = None) -> Tokens:
    access = data.get("access_token")
    if not isinstance(access, str) or not access:
        raise Refused(f"{spec.label} did not return an access token. Please sign in again.")
    seconds = data.get("expires_in")
    lifetime = int(seconds) if isinstance(seconds, int | float | str) and str(seconds).split(".")[0].isdigit() else 3600
    return Tokens(access, data.get("refresh_token") or keep_refresh, datetime.now(UTC) + timedelta(seconds=lifetime),
                  str(data.get("scope") or ""), data.get("razorpay_account_id"))


async def exchange(settings: Settings, spec: Provider, *, code: str, verifier: str) -> Tokens:
    body = {"grant_type": "authorization_code", "code": code, "client_id": spec.client_id,
            "client_secret": spec.client_secret, "redirect_uri": redirect_uri(settings), **spec.token_params}
    if spec.pkce:
        body["code_verifier"] = verifier
    return _tokens(spec, await _call(spec, spec.token, body))


async def refresh(spec: Provider, tokens: Tokens) -> Tokens:
    if not tokens.refresh_token:
        raise Refused(f"The {spec.label} sign-in has ended. Please sign in again.")
    data = await _call(spec, spec.token, {"grant_type": "refresh_token", "refresh_token": tokens.refresh_token,
                                          "client_id": spec.client_id, "client_secret": spec.client_secret})
    out = _tokens(spec, data, keep_refresh=tokens.refresh_token)
    out.scope = out.scope or tokens.scope
    return out


async def revoke(spec: Provider, tokens: Tokens) -> bool:
    """Tell the provider to forget the sign-in. False when it has no such endpoint or did not answer."""
    if spec.revoke is None:
        return False
    token = tokens.refresh_token or tokens.access_token
    body = {"token": token}
    if spec.key == "razorpay":
        kind = "refresh_token" if tokens.refresh_token else "access_token"
        body |= {"client_id": spec.client_id, "client_secret": spec.client_secret, "token_type_hint": kind}
    try:
        await _call(spec, spec.revoke, body)
    except AppError:
        return False
    return True
