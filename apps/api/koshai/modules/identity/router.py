"""Authentication and session endpoints. See service.py for the login state machine."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, EmailStr, Field, StringConstraints

from koshai.core import security
from koshai.core.container import Container
from koshai.core.deps import (
    Principal,
    challenge_cookie_name,
    client_ip,
    container,
    current_principal,
    optional_principal,
    org_principal,
    require,
    session_cookie_name,
)
from koshai.core.errors import Forbidden, Invalid, NotFound, RateLimited, Unauthenticated
from koshai.modules.identity import service

router = APIRouter(tags=["auth"])

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Code = Annotated[str, StringConstraints(strip_whitespace=True, min_length=6, max_length=20)]
Password = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class SignupIn(BaseModel):
    email: EmailStr
    password: Password
    full_name: Name


class LoginIn(BaseModel):
    email: EmailStr
    password: Password


class CodeIn(BaseModel):
    code: Code


class NextStep(BaseModel):
    next: Literal["mfa_enroll", "mfa_verify", "email_verify", "signed_in"]
    expires_at: datetime


class TotpSetup(BaseModel):
    secret: str
    otpauth_uri: str
    issuer: str
    account: str


class SessionOut(BaseModel):
    user: dict[str, Any]
    workspace: dict[str, Any] | None
    role: str | None
    permissions: list[str]
    csrf_token: str | None
    step_up_fresh: bool
    step_up_window_minutes: int
    email_verified: bool = True
    second_lock_on: bool = True         # the authenticator app is set up
    remind_second_lock: bool = False    # it is not, and two days have passed since we last asked
    ai_provider: str
    ai_off: bool = False        # the operator switched Sarvam off
    is_operator: bool = False   # may open the admin page
    is_demo: bool = False       # a visitor in a sample business
    credits_left_micro: int | None = None   # None: no limit of their own


class EnrollConfirmOut(BaseModel):
    recovery_codes: list[str]
    session: SessionOut


class PasswordChangeIn(BaseModel):
    current_password: Password
    new_password: Password


class ForgotIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    token: Annotated[str, StringConstraints(min_length=20, max_length=200)]
    new_password: Password


class SwitchIn(BaseModel):
    org_id: uuid.UUID


class WorkspaceIn(BaseModel):
    name: Name
    entity_name: Name | None = None
    entity_type: Literal["sole_prop", "partnership", "llp", "opc", "pvt_ltd", "public_ltd", "huf", "trust", "other"] = "pvt_ltd"
    state_code: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")] | None = None
    industry: Literal["saas", "agency", "manufacturing", "d2c", "other"] = "saas"


async def _throttle(c: Container, request: Request, *keys: str) -> None:
    ip = client_ip(request) or "unknown"
    checks = [(f"auth:ip:{ip}", c.settings.auth_rate_limit_per_minute * 3, 60)]
    checks += [(f"auth:{k}", c.settings.auth_rate_limit_per_minute, 300) for k in keys]
    for key, limit, window in checks:
        allowed, retry = await c.limiter.hit(key, limit, window)
        if not allowed:
            raise RateLimited("Too many attempts. Please wait a moment.", details={"retry_after": retry})


def _set_challenge(response: Response, c: Container, challenge: service.ChallengeIssued) -> None:
    secure = c.settings.secure_cookies
    response.set_cookie(
        challenge_cookie_name(secure), challenge.token, max_age=c.settings.challenge_minutes * 60,
        httponly=True, secure=secure, samesite="strict", path="/",
    )


def _set_session(response: Response, c: Container, issued: service.SessionIssued) -> None:
    secure = c.settings.secure_cookies
    response.set_cookie(
        session_cookie_name(secure), issued.token, max_age=c.settings.session_absolute_hours * 3600,
        httponly=True, secure=secure, samesite="lax", path="/",
    )
    response.delete_cookie(challenge_cookie_name(secure), path="/", secure=secure, httponly=True, samesite="strict")


def _clear_cookies(response: Response, c: Container) -> None:
    secure = c.settings.secure_cookies
    response.delete_cookie(session_cookie_name(secure), path="/", secure=secure, httponly=True, samesite="lax")
    response.delete_cookie(challenge_cookie_name(secure), path="/", secure=secure, httponly=True, samesite="strict")


def _session_out(c: Container, p: Principal, token: str | None) -> SessionOut:
    return SessionOut(
        user={"id": str(p.user_id), "email": p.email, "full_name": p.full_name},
        workspace=(
            {"id": str(p.org_id), "name": p.org_name, "mode": p.org_mode, "status": p.org_status}
            if p.org_id else None
        ),
        role=p.role_key,
        permissions=sorted(p.permissions),
        csrf_token=security.csrf_token(c.settings.pepper.get_secret_value(), token) if token else None,
        step_up_fresh=p.has_fresh_step_up(c.settings.step_up_minutes),
        step_up_window_minutes=c.settings.step_up_minutes,
        email_verified=p.email_verified or p.is_demo or not c.account_mailer.delivers,
        second_lock_on=p.second_lock_on,
        remind_second_lock=service.reminder_due(p),
        ai_provider=c.ai.provider,
        ai_off=c.spend.off,
        is_operator=c.spend.is_operator(p.email),
        is_demo=p.is_demo,
        credits_left_micro=None if c.spend.is_operator(p.email) else p.credits_left_micro,
    )


async def new_session(c: Container, request: Request, response: Response, issued: service.SessionIssued) -> SessionOut:
    """Hands a session that was just made to the browser."""
    _set_session(response, c, issued)
    principal = await service.authenticate_session(c, issued.token, ip=client_ip(request), request_id=None)
    assert principal is not None
    return _session_out(c, principal, issued.token)


def _challenge_token(request: Request, c: Container) -> str | None:
    return request.cookies.get(challenge_cookie_name(c.settings.secure_cookies))


def _next(response: Response, c: Container, outcome: service.ChallengeIssued | service.SessionIssued) -> NextStep:
    if isinstance(outcome, service.SessionIssued):
        _set_session(response, c, outcome)
        return NextStep(next="signed_in", expires_at=outcome.absolute_expires_at)
    _set_challenge(response, c, outcome)
    return NextStep(next=outcome.purpose, expires_at=outcome.expires_at)  # type: ignore[arg-type]


async def _limit_mail(c: Container, request: Request) -> None:
    """The mail allowance is small and shared, so one address cannot use it all."""
    allowed, retry = await c.limiter.hit(f"mail:ip:{client_ip(request) or 'unknown'}", c.settings.auth_rate_limit_per_minute * 3, 3600)
    if not allowed:
        raise RateLimited("Too many emails were asked for from here. Try again later.", details={"retry_after": retry})


@router.post("/auth/signup", response_model=NextStep, status_code=201)
async def signup(body: SignupIn, request: Request, response: Response, c: Container = Depends(container)) -> NextStep:
    await _throttle(c, request, f"signup:{client_ip(request)}")
    challenge = await service.signup(
        c, email=body.email, password=body.password, full_name=body.full_name,
        ip=client_ip(request), ua=request.headers.get("user-agent"),
    )
    return _next(response, c, challenge)


@router.post("/auth/login", response_model=NextStep)
async def login(body: LoginIn, request: Request, response: Response, c: Container = Depends(container)) -> NextStep:
    await _throttle(c, request, f"login:{service.normalize_email(body.email)}")
    challenge = await service.login(
        c, email=body.email, password=body.password, ip=client_ip(request), ua=request.headers.get("user-agent"),
    )
    return _next(response, c, challenge)


@router.post("/auth/email/verify", response_model=NextStep)
async def verify_email(body: CodeIn, request: Request, response: Response, c: Container = Depends(container)) -> NextStep:
    await _throttle(c, request)
    return _next(response, c, await service.verify_email(
        c, _challenge_token(request, c), body.code, ip=client_ip(request), ua=request.headers.get("user-agent")))


@router.post("/auth/email/resend", status_code=204)
async def resend_email_code(request: Request, c: Container = Depends(container)) -> None:
    await _throttle(c, request)
    await _limit_mail(c, request)
    await service.resend_email_code(c, _challenge_token(request, c))


# The same, for someone who is already signed in.


@router.post("/auth/email/mine/send", status_code=204)
async def send_my_email_code(request: Request, c: Container = Depends(container),
                             p: Principal = Depends(current_principal)) -> None:
    await _throttle(c, request, f"emailcode:{p.user_id}")
    await service.send_my_email_code(c, p)


@router.post("/auth/email/mine/verify", status_code=204)
async def verify_my_email(body: CodeIn, request: Request, c: Container = Depends(container),
                          p: Principal = Depends(current_principal)) -> None:
    await _throttle(c, request, f"emailverify:{p.user_id}")
    await service.verify_my_email(c, p, body.code)


@router.post("/auth/mfa/totp/begin", response_model=TotpSetup)
async def totp_begin(request: Request, c: Container = Depends(container)) -> TotpSetup:
    await _throttle(c, request)
    return TotpSetup(**await service.totp_enroll_begin(c, _challenge_token(request, c)))


@router.post("/auth/mfa/totp/confirm", response_model=EnrollConfirmOut)
async def totp_confirm(body: CodeIn, request: Request, response: Response, c: Container = Depends(container)) -> EnrollConfirmOut:
    await _throttle(c, request)
    issued, codes = await service.totp_enroll_confirm(
        c, _challenge_token(request, c), body.code, ip=client_ip(request), ua=request.headers.get("user-agent"),
    )
    _set_session(response, c, issued)
    principal = await service.authenticate_session(c, issued.token, ip=client_ip(request), request_id=None)
    assert principal is not None
    return EnrollConfirmOut(recovery_codes=codes, session=_session_out(c, principal, issued.token))


@router.post("/auth/mfa/later", response_model=SessionOut)
async def do_it_later(request: Request, response: Response, c: Container = Depends(container)) -> SessionOut:
    await _throttle(c, request)
    issued = await service.do_it_later(c, _challenge_token(request, c), ip=client_ip(request),
                                       ua=request.headers.get("user-agent"))
    return await new_session(c, request, response, issued)


# The same setup from inside the app, for someone who chose to do it later.


@router.post("/auth/second-lock/later", status_code=204)
async def remind_later(c: Container = Depends(container), p: Principal = Depends(current_principal)) -> None:
    await service.remind_later(c, p)


@router.post("/auth/second-lock/begin", response_model=TotpSetup)
async def second_lock_begin(request: Request, c: Container = Depends(container),
                            p: Principal = Depends(current_principal)) -> TotpSetup:
    await _throttle(c, request)
    return TotpSetup(**await service.totp_add_begin(c, p))


@router.post("/auth/second-lock/confirm", response_model=EnrollConfirmOut)
async def second_lock_confirm(body: CodeIn, request: Request, c: Container = Depends(container),
                              p: Principal = Depends(current_principal)) -> EnrollConfirmOut:
    await _throttle(c, request, f"secondlock:{p.user_id}")
    codes = await service.totp_add_confirm(c, p, body.code)
    token = request.cookies.get(session_cookie_name(c.settings.secure_cookies))
    refreshed = await service.authenticate_session(c, token, ip=client_ip(request), request_id=None) if token else None
    return EnrollConfirmOut(recovery_codes=codes, session=_session_out(c, refreshed or p, token))


@router.post("/auth/mfa/verify", response_model=SessionOut)
async def mfa_verify(body: CodeIn, request: Request, response: Response, c: Container = Depends(container)) -> SessionOut:
    await _throttle(c, request)
    issued = await service.mfa_verify(
        c, _challenge_token(request, c), body.code, ip=client_ip(request), ua=request.headers.get("user-agent"),
    )
    return await new_session(c, request, response, issued)


@router.get("/auth/session", response_model=SessionOut)
async def session(request: Request, c: Container = Depends(container),
                  p: Principal = Depends(current_principal)) -> SessionOut:
    return _session_out(c, p, request.cookies.get(session_cookie_name(c.settings.secure_cookies)))


class ProfileIn(BaseModel):
    full_name: Name


@router.patch("/auth/profile", response_model=SessionOut)
async def update_profile(body: ProfileIn, request: Request, c: Container = Depends(container),
                         p: Principal = Depends(current_principal)) -> SessionOut:
    """Change your own display name. Email changes are deliberately not self-service."""
    if p.session_id is None:
        raise Forbidden("Profiles are edited from an interactive session.")
    await service.update_profile(c, p, full_name=body.full_name)
    token = request.cookies.get(session_cookie_name(c.settings.secure_cookies))
    refreshed = await service.authenticate_session(c, token, ip=client_ip(request), request_id=None) if token else None
    return _session_out(c, refreshed or p, token)


@router.post("/auth/logout", status_code=204)
async def logout(response: Response, c: Container = Depends(container),
                 p: Principal | None = Depends(optional_principal)) -> None:
    if p is not None and p.session_id is not None:
        await service.logout(c, p.session_id)
    _clear_cookies(response, c)
    if p is None or not p.is_demo:      # a demo holds nothing real, and a browser can take many seconds over this
        response.headers["Clear-Site-Data"] = '"cache", "storage"'


@router.post("/auth/logout-all", status_code=204)
async def logout_all(response: Response, c: Container = Depends(container),
                     p: Principal = Depends(current_principal)) -> None:
    await service.revoke_sessions(c, p.user_id, reason="logout_all")
    _clear_cookies(response, c)
    response.headers["Clear-Site-Data"] = '"cache", "storage"'


@router.post("/auth/step-up", status_code=204)
async def step_up(body: CodeIn, request: Request, c: Container = Depends(container),
                  p: Principal = Depends(current_principal)) -> None:
    await _throttle(c, request, f"stepup:{p.user_id}")
    await service.step_up(c, p, body.code)


@router.post("/auth/password/change", status_code=204)
async def change_password(body: PasswordChangeIn, request: Request, c: Container = Depends(container),
                          p: Principal = Depends(current_principal)) -> None:
    await _throttle(c, request, f"pwchange:{p.user_id}")
    if p.session_id is None:
        raise Forbidden("Passwords can only be changed from an interactive session.")
    if not p.has_fresh_step_up(c.settings.step_up_minutes):
        from koshai.core.errors import StepUpRequired

        raise StepUpRequired("Confirm with your authenticator app to change your password.")
    await service.change_password(c, p, current=body.current_password, new=body.new_password)


@router.post("/auth/password/forgot", status_code=202)
async def forgot_password(body: ForgotIn, request: Request, c: Container = Depends(container)) -> dict[str, str]:
    await _throttle(c, request, f"forgot:{service.normalize_email(body.email)}")
    await _limit_mail(c, request)
    await service.forgot_password(c, body.email, ip=client_ip(request), ua=request.headers.get("user-agent"))
    return {"status": "If that account exists, a reset link has been sent."}


@router.post("/auth/password/reset", status_code=204)
async def reset_password(body: ResetIn, request: Request, c: Container = Depends(container)) -> None:
    await _throttle(c, request)
    await service.reset_password(c, body.token, body.new_password, ip=client_ip(request),
                                 ua=request.headers.get("user-agent"))


@router.get("/auth/sessions")
async def my_sessions(c: Container = Depends(container), p: Principal = Depends(current_principal)) -> dict[str, Any]:
    rows = await service.list_sessions(c, p.user_id)
    for row in rows:
        row["current"] = row["id"] == p.session_id
    return {"items": rows}


@router.delete("/auth/sessions/{session_id}", status_code=204)
async def revoke_my_session(session_id: uuid.UUID, c: Container = Depends(container),
                            p: Principal = Depends(current_principal)) -> None:
    if not await service.revoke_session_by_id(c, session_id, user_id=p.user_id, reason="revoked_by_user"):
        raise NotFound("Session not found.")


@router.get("/auth/security")
async def my_security(c: Container = Depends(container), p: Principal = Depends(current_principal)) -> dict[str, Any]:
    return {
        "recovery_codes_remaining": await service.recovery_codes_remaining(c, p.user_id),
        "login_history": await service.login_history(c, p.user_id, 30),
        "mfa": {"method": "totp", "verified_at": p.mfa_verified_at},
    }


@router.post("/auth/recovery-codes/regenerate")
async def regenerate_recovery_codes(c: Container = Depends(container),
                                    p: Principal = Depends(current_principal)) -> dict[str, list[str]]:
    if not p.has_fresh_step_up(c.settings.step_up_minutes):
        from koshai.core.errors import StepUpRequired

        raise StepUpRequired("Confirm with your authenticator app to generate new recovery codes.")
    return {"recovery_codes": await service.regenerate_recovery_codes(c, p)}


@router.get("/auth/workspaces")
async def workspaces(c: Container = Depends(container), p: Principal = Depends(current_principal)) -> dict[str, Any]:
    return {"items": await service.list_workspaces(c, p.user_id), "current": str(p.org_id) if p.org_id else None}


@router.post("/auth/workspaces/switch", status_code=204)
async def switch_workspace(body: SwitchIn, c: Container = Depends(container),
                           p: Principal = Depends(current_principal)) -> None:
    if p.session_id is None:
        raise Forbidden("API keys are bound to one workspace.")
    await service.switch_org(c, p, body.org_id)


@router.post("/onboarding/workspace", status_code=201)
async def create_workspace(body: WorkspaceIn, c: Container = Depends(container),
                           p: Principal = Depends(current_principal)) -> dict[str, Any]:
    """Sixty-second setup: workspace + default entity + chart of accounts + current fiscal year."""
    if p.session_id is None:
        raise Forbidden("Workspaces are created from an interactive session.")
    existing = await service.list_workspaces(c, p.user_id)
    if len(existing) >= 20:
        raise Invalid("Workspace limit reached.")
    org_id = await service.create_workspace(
        c, p, name=body.name, entity_name=body.entity_name, entity_type=body.entity_type,
        state_code=body.state_code, industry=body.industry,
    )
    from koshai.modules.ledger import coa

    async with c.db.tenant(org_id, p.user_id, actor_kind="user", request_id=p.request_id, request_ip=p.ip,
                           session_id=p.session_id) as tx:
        accounts = await coa.seed_chart_of_accounts(tx, body.industry)
        await tx.fetch_val("SELECT app.create_fiscal_year((now() AT TIME ZONE 'Asia/Kolkata')::date)")
        await tx.audit("onboarding.completed", "organization", org_id, {"template": body.industry, "accounts": accounts})
    return {"id": str(org_id), "name": body.name, "accounts_created": accounts}


# --- API keys (Trust Console) --------------------------------------------------------------


class ApiKeyIn(BaseModel):
    name: Name
    scopes: list[str] = Field(min_length=1, max_length=40)
    expires_at: datetime | None = None


@router.get("/auth/api-keys")
async def list_api_keys(c: Container = Depends(container), p: Principal = Depends(require("trust.read"))) -> dict[str, Any]:
    assert p.org_id is not None
    return {"items": await service.list_api_keys(c, p.org_id)}


@router.post("/auth/api-keys", status_code=201)
async def create_api_key(body: ApiKeyIn, c: Container = Depends(container),
                         p: Principal = Depends(require("trust.manage", step_up=True))) -> dict[str, Any]:
    if p.session_id is None:
        raise Unauthenticated("API keys cannot mint API keys.")
    created = await service.create_api_key(c, p, name=body.name, scopes=body.scopes, expires_at=body.expires_at)
    async with c.db.tenant(p.org_id, p.user_id, actor_kind="user", request_id=p.request_id, request_ip=p.ip,  # type: ignore[arg-type]
                           session_id=p.session_id) as tx:
        await tx.audit("trust.api_key_created", "api_key", created["id"],
                       {"name": created["name"], "scopes": created["scopes"], "prefix": created["prefix"]})
    return created


@router.delete("/auth/api-keys/{key_id}", status_code=204)
async def revoke_api_key(key_id: uuid.UUID, c: Container = Depends(container),
                         p: Principal = Depends(require("trust.manage", allow_frozen=True))) -> None:
    assert p.org_id is not None
    if not await service.revoke_api_key(c, p.org_id, key_id):
        raise NotFound("API key not found.")
    async with c.db.tenant(p.org_id, p.user_id, actor_kind="user", request_id=p.request_id, request_ip=p.ip,
                           session_id=p.session_id) as tx:
        await tx.audit("trust.api_key_revoked", "api_key", key_id)


@router.get("/auth/org-sessions")
async def org_sessions(c: Container = Depends(container), p: Principal = Depends(require("trust.read"))) -> dict[str, Any]:
    assert p.org_id is not None
    return {"items": await service.list_org_sessions(c, p.org_id),
            "login_history": await service.org_login_history(c, p.org_id)}


@router.delete("/auth/org-sessions/{session_id}", status_code=204)
async def revoke_org_session(session_id: uuid.UUID, c: Container = Depends(container),
                             p: Principal = Depends(require("trust.manage", allow_frozen=True))) -> None:
    assert p.org_id is not None
    if not await service.revoke_session_by_id(c, session_id, org_id=p.org_id, reason="revoked_by_admin"):
        raise NotFound("Session not found.")
    async with c.db.tenant(p.org_id, p.user_id, actor_kind="user", request_id=p.request_id, request_ip=p.ip,
                           session_id=p.session_id) as tx:
        await tx.audit("trust.session_revoked", "session", session_id)


_ = org_principal  # re-exported for modules that only need "a member of some workspace"
