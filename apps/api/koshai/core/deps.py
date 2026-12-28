"""Request-scoped dependencies: who is calling, what may they do, and their transaction.

Typical route:

    @router.post("/things")
    async def create_thing(
        body: ThingIn,
        p: Principal = Depends(require("module.things.manage")),
        tx: Tx = Depends(tenant_tx, scope="function"),
    ): ...

* ``require(...)`` authenticates (session cookie + CSRF, or API key), checks the permission,
  refuses writes to frozen workspaces and, with ``step_up=True``, demands a fresh TOTP check.
* ``tenant_tx`` opens ONE transaction pinned to the caller's tenant; it commits when the
  handler returns and rolls back on any exception. Auditors get the read-only DB role.
"""

from __future__ import annotations

import hmac
import ipaddress
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Depends, Request

from koshai.ai import models
from koshai.core import security
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.errors import Forbidden, StepUpRequired, Unauthenticated
from koshai.core.permissions import AUDITOR_ROLE_KEY, PERMISSIONS, has_permission

UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})


@dataclass(frozen=True, slots=True)
class Principal:
    user_id: uuid.UUID
    email: str
    full_name: str
    org_id: uuid.UUID | None
    org_name: str | None = None
    org_mode: str | None = None
    org_status: str | None = None
    role_key: str | None = None
    permissions: frozenset[str] = field(default_factory=frozenset)
    entity_scope: tuple[uuid.UUID, ...] | None = None  # None = all entities
    approval_limit_minor: int | None = None
    session_id: uuid.UUID | None = None
    api_key_id: uuid.UUID | None = None
    mfa_verified_at: datetime | None = None  # None: signed in with the password only
    email_verified: bool = True
    second_lock_on: bool = True
    second_lock_asked_at: datetime | None = None
    step_up_at: datetime | None = None
    request_id: str | None = None
    ip: str | None = None
    chat_model: str | None = None  # the workspace's choice; None = the default
    is_demo: bool = False          # a visitor in a sample business, without an account
    credits_left_micro: int | None = None

    @property
    def actor_kind(self) -> str:
        if self.api_key_id:
            return "api_key"
        return "auditor" if self.is_auditor else "user"

    @property
    def is_auditor(self) -> bool:
        return self.role_key == AUDITOR_ROLE_KEY

    def can(self, permission: str) -> bool:
        return has_permission(self.permissions, permission)

    def can_see_entity(self, entity_id: uuid.UUID | None) -> bool:
        return self.entity_scope is None or entity_id is None or entity_id in self.entity_scope

    def has_fresh_step_up(self, minutes: int) -> bool:
        if self.api_key_id is not None:
            return False  # machine credentials can never satisfy a human-presence check
        if self.is_demo:
            return True  # nothing in a sample business is real, and a visitor has no authenticator for it
        stamps = [t for t in (self.step_up_at, self.mfa_verified_at) if t is not None]
        return bool(stamps) and max(stamps) > datetime.now(UTC) - timedelta(minutes=minutes)


def container(request: Request) -> Container:
    return request.app.state.container  # type: ignore[no-any-return]


def told_by_website(request: Request) -> bool:
    """True when our own website sent this request and vouches for its X-Kosh-Visitor-* headers."""
    c: Container = request.app.state.container
    key = c.settings.visitor_key
    given = request.headers.get("x-kosh-visitor-key", "")
    return bool(key and given) and hmac.compare_digest(  # nosemgrep: nan-injection - a truth test, not a number
        given.encode(), key.get_secret_value().encode())


def client_ip(request: Request) -> str | None:
    c: Container = request.app.state.container
    if told_by_website(request):
        try:
            return str(ipaddress.ip_address(request.headers.get("x-kosh-visitor-ip", "")))
        except ValueError:
            pass
    hops = c.settings.trusted_proxy_hops
    if hops > 0:
        forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
        if len(forwarded) >= hops:
            return forwarded[-hops]
    return request.client.host if request.client else None


def session_cookie_name(secure: bool) -> str:
    return "__Host-kosh_sid" if secure else "kosh_sid"


def challenge_cookie_name(secure: bool) -> str:
    return "__Host-kosh_chal" if secure else "kosh_chal"


# What reaches outside the sample business, or belongs to a real account. Everything else in it works.
_NOT_IN_DEMO = re.compile(r"/api/v1/(auth/(?!logout$)|onboarding/|connectors|invitations|org/(invitations|leave|members)|platform/(assistant|plugins|deliveries)|trust/)")
_DEMO_UPLOAD_BYTES = 3 * 1024 * 1024


def _keep_demo_inside(request: Request) -> None:
    if _NOT_IN_DEMO.match(request.url.path):
        raise Forbidden("This is a sample business, so that part is off. Create a free account to use it.", code="demo_only")
    size = request.headers.get("content-length", "")
    if size.isdigit() and int(size) > _DEMO_UPLOAD_BYTES:
        raise Forbidden("Files up to 3 MB work in the sample business. Create a free account for larger ones.", code="demo_only")


async def optional_principal(request: Request) -> Principal | None:
    """Resolve the caller once per request (cached on request.state)."""
    if hasattr(request.state, "principal"):
        return request.state.principal  # type: ignore[no-any-return]
    from koshai.modules.identity import service as identity

    c: Container = request.app.state.container
    principal: Principal | None = None
    request_id = getattr(request.state, "request_id", None)
    ip = client_ip(request)

    authorization = request.headers.get("authorization", "")
    if authorization.lower().startswith("bearer "):
        principal = await identity.authenticate_api_key(c, authorization[7:].strip(), ip=ip, request_id=request_id)
        if principal is None:
            raise Unauthenticated("Invalid or revoked API key.")
    else:
        token = request.cookies.get(session_cookie_name(c.settings.secure_cookies))
        if token:
            principal = await identity.authenticate_session(c, token, ip=ip, request_id=request_id)
            if principal is not None and request.method in UNSAFE_METHODS:
                sent = request.headers.get("x-csrf-token", "")
                expected = security.csrf_token(c.settings.pepper.get_secret_value(), token)
                if not sent or not security.constant_time_equal(sent, expected):
                    raise Forbidden("Missing or invalid CSRF token.", code="csrf_failed")
    if principal is not None and principal.is_demo and request.method in UNSAFE_METHODS:
        _keep_demo_inside(request)
    request.state.principal = principal
    models.choose(principal.chat_model if principal else None)
    if principal is not None:
        c.spend.bill_to(principal.user_id, principal.email, principal.credits_left_micro)
    return principal


async def current_principal(principal: Principal | None = Depends(optional_principal)) -> Principal:
    if principal is None:
        raise Unauthenticated("Sign in to continue.")
    return principal


async def org_principal(principal: Principal = Depends(current_principal)) -> Principal:
    if principal.org_id is None:
        raise Forbidden("Create or join a workspace first.", code="no_workspace")
    return principal


def require(
    *permissions: str, step_up: bool = False, allow_frozen: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """Dependency factory: authenticated, in a workspace, holding ALL ``permissions``.

    For "any one of these" (e.g. a manager permission OR ``payroll.self`` for one's own records) use
    :func:`require_any` — and then scope the data to the caller inside the handler.
    """
    return _requirement(permissions, mode="all", step_up=step_up, allow_frozen=allow_frozen)


def require_any(
    *permissions: str, step_up: bool = False, allow_frozen: bool = False
) -> Callable[..., Awaitable[Principal]]:
    """Like :func:`require`, but holding ANY ONE of ``permissions`` is enough."""
    if len(permissions) < 2:
        raise RuntimeError("require_any() needs at least two permissions; use require()")
    return _requirement(permissions, mode="any", step_up=step_up, allow_frozen=allow_frozen)


def _requirement(permissions: tuple[str, ...], *, mode: str, step_up: bool,
                 allow_frozen: bool) -> Callable[..., Awaitable[Principal]]:
    for perm in permissions:
        if perm not in PERMISSIONS:
            raise RuntimeError(f"unknown permission in require(): {perm}")

    async def dependency(request: Request, principal: Principal = Depends(org_principal)) -> Principal:
        c: Container = request.app.state.container
        missing = [p for p in permissions if not principal.can(p)]
        if (mode == "all" and missing) or (mode == "any" and len(missing) == len(permissions)):
            raise Forbidden("Your role does not allow this.", details={"missing": missing})
        if request.method in UNSAFE_METHODS:
            if principal.is_auditor:
                raise Forbidden("Auditor access is read-only.", code="read_only")
            if principal.org_status != "active" and not allow_frozen:
                raise Forbidden(
                    "This workspace is frozen pending a security review. Reads still work.",
                    code="workspace_frozen",
                    status=423,
                )
        if step_up and not principal.has_fresh_step_up(c.settings.step_up_minutes):
            raise StepUpRequired("Confirm with your authenticator app to continue.")
        return principal

    return dependency


async def tenant_tx(request: Request, principal: Principal = Depends(org_principal)) -> AsyncIterator[Tx]:
    """One transaction per request. Always ``Depends(tenant_tx, scope="function")``: FastAPI's default ends it after
    the reply is sent, so "saved" would be said before the commit, and even when the commit then fails."""
    c: Container = request.app.state.container
    assert principal.org_id is not None
    async with c.db.tenant(
        principal.org_id,
        principal.user_id,
        actor_kind=principal.actor_kind,
        db_role="auditor" if principal.is_auditor else "app",
        request_id=principal.request_id,
        request_ip=principal.ip,
        session_id=principal.session_id,
    ) as tx:
        yield tx


def page_params(limit: int = 50, offset: int = 0) -> dict[str, Any]:
    return {"limit": max(1, min(limit, 200)), "offset": max(0, offset)}
