"""Identity: signup, password + TOTP login, sessions, step-up, API keys.

The login state machine — once an authenticator is set up, no path to a session skips it:

    (while the email is not verified, and the server can send email:)
    signup | login ──> challenge(email_verify) ──emailed code──> as below

    signup ─┐
            ├─> challenge(mfa_enroll) ──begin/confirm TOTP──┐
    login ──┤                                              ├─> SESSION (mfa_verified_at = now)
            └─> challenge(mfa_verify) ──TOTP | recovery ───┘

* Someone new may choose "I'll do it later". Their session has no ``mfa_verified_at``, they are
  reminded every two days, and the first sensitive action asks them to set the authenticator up.

* A *challenge* is a short-lived, single-purpose token (HttpOnly cookie). It proves "the
  password was right" and nothing more; it cannot read data.
* There is no "remember this device". Once it is set up, every sign-in needs the authenticator.
* Failed passwords and failed codes share one counter; the account locks with exponential
  back-off. Messages never reveal whether an email is registered.
* Password change/reset revokes every other session. Password reset does not bypass TOTP.

All queries here run on the ``koshai_auth`` pool.
"""

from __future__ import annotations

import contextlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog

from koshai.core import leaked, security
from koshai.core.account_mail import reset_mail
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, Forbidden, Invalid, NotFound, RateLimited, Unauthenticated
from koshai.core.permissions import PERMISSIONS, system_roles_payload
from koshai.modules.identity import email_codes

log = structlog.get_logger("identity")
GENERIC_LOGIN_ERROR = "Incorrect email or password, or the account is temporarily locked."
MAX_CHALLENGE_ATTEMPTS = 5
REMIND_AFTER = timedelta(days=2)
WRONG_EMAIL_CODE = "That code is not right, or it is too old. Check the newest email, or send a new code."
SESSION_TOUCH_SECONDS = 60


def normalize_email(email: str) -> str:
    return email.strip().lower()


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class ChallengeIssued:
    token: str
    purpose: str  # 'mfa_verify' | 'mfa_enroll' | 'email_verify'
    expires_at: datetime


@dataclass(frozen=True, slots=True)
class SessionIssued:
    token: str
    session_id: uuid.UUID
    user_id: uuid.UUID
    org_id: uuid.UUID | None
    idle_expires_at: datetime
    absolute_expires_at: datetime


async def _log(tx: Tx, event: str, success: bool, *, user_id: uuid.UUID | None, email_hash: bytes | None,
               ip: str | None, ua: str | None, detail: dict[str, Any] | None = None) -> None:
    await tx.execute(
        "INSERT INTO login_events (user_id, email_hash, event, success, ip, user_agent, detail) "
        "VALUES (%(u)s, %(e)s, %(ev)s, %(s)s, %(ip)s, %(ua)s, %(d)s)",
        {"u": user_id, "e": email_hash, "ev": event, "s": success, "ip": ip, "ua": (ua or "")[:400] or None,
         "d": J(detail or {})},
    )


async def _register_failure(c: Container, tx: Tx, user_id: uuid.UUID) -> None:
    s = c.settings
    row = await tx.fetch_one(
        "UPDATE user_secrets SET failed_attempts = failed_attempts + 1, updated_at = now() "
        "WHERE user_id = %(u)s RETURNING failed_attempts",
        {"u": user_id},
    )
    attempts = int(row["failed_attempts"]) if row else 0
    if attempts >= s.max_failed_logins:
        # 15 min, 30 min, 1 h ... capped at 24 h
        doublings = min((attempts - s.max_failed_logins) // s.max_failed_logins, 7)
        minutes = min(s.lockout_minutes * (2**doublings), 24 * 60)
        await tx.execute(
            "UPDATE user_secrets SET locked_until = now() + make_interval(mins => %(m)s) WHERE user_id = %(u)s",
            {"m": minutes, "u": user_id},
        )


async def _issue_challenge(c: Container, tx: Tx, user_id: uuid.UUID, purpose: str, ip: str | None, ua: str | None) -> ChallengeIssued:
    token = security.new_token()
    expires = _now() + timedelta(minutes=c.settings.challenge_minutes)
    await tx.execute(
        "UPDATE auth_challenges SET consumed_at = now() "
        "WHERE user_id = %(u)s AND consumed_at IS NULL AND purpose IN ('mfa_verify', 'mfa_enroll', 'email_verify')",
        {"u": user_id},
    )
    await tx.execute(
        "INSERT INTO auth_challenges (user_id, token_hash, purpose, ip, user_agent, expires_at) "
        "VALUES (%(u)s, %(h)s, %(p)s, %(ip)s, %(ua)s, %(e)s)",
        {"u": user_id, "h": security.token_digest(token), "p": purpose, "ip": ip, "ua": (ua or "")[:400] or None, "e": expires},
    )
    return ChallengeIssued(token, purpose, expires)


async def _check_password(c: Container, password: str, *, email: str | None, name: str | None) -> None:
    """Validate strength rules and (when enabled) leaked-password range lookup. Runs outside any DB tx."""
    try:
        security.validate_password(password, min_length=c.settings.password_min_length, email=email, name=name)
    except security.WeakPassword as exc:
        raise Invalid(str(exc), code="weak_password") from exc
    if c.settings.check_leaked_passwords and await leaked.is_leaked(password):
        raise Invalid("This password has appeared in a known data leak. Choose another.", code="weak_password")


async def _load_challenge(tx: Tx, token: str | None, purposes: tuple[str, ...], *, lock: bool = True) -> dict[str, Any]:
    if not token:
        raise Unauthenticated("Your sign-in attempt expired. Start again.", code="challenge_expired")
    suffix = " FOR UPDATE OF c" if lock else ""
    row = await tx.fetch_one(
        "SELECT c.*, u.email, u.full_name, u.status AS user_status, u.mfa_enrolled_at, "  # noqa: S608 - fixed text only
        "u.email_verified_at, u.second_lock_asked_at "
        "FROM auth_challenges c JOIN users u ON u.id = c.user_id "
        f"WHERE c.token_hash = %(h)s{suffix}",
        {"h": security.token_digest(token)},
    )
    if (row is None or row["consumed_at"] is not None or row["expires_at"] <= _now()
            or row["purpose"] not in purposes or row["user_status"] != "active"
            or row["attempts"] >= MAX_CHALLENGE_ATTEMPTS):
        raise Unauthenticated("Your sign-in attempt expired. Start again.", code="challenge_expired")
    return row


async def _create_session(c: Container, tx: Tx, user_id: uuid.UUID, ip: str | None, ua: str | None, *,
                          second_lock: bool = True) -> SessionIssued:
    s = c.settings
    token = security.new_token()
    now = _now()
    idle = now + timedelta(minutes=s.session_idle_minutes)
    absolute = now + timedelta(hours=s.session_absolute_hours)
    org = await tx.fetch_one(
        "SELECT m.org_id FROM memberships m JOIN organizations o ON o.id = m.org_id "
        "LEFT JOIN LATERAL (SELECT max(se.last_seen_at) AS seen FROM sessions se "
        "                   WHERE se.user_id = m.user_id AND se.org_id = m.org_id) x ON true "
        "WHERE m.user_id = %(u)s AND m.status = 'active' AND (m.expires_at IS NULL OR m.expires_at > now()) "
        "  AND o.status <> 'offboarded' "
        "ORDER BY x.seen DESC NULLS LAST, m.created_at LIMIT 1",
        {"u": user_id},
    )
    org_id = org["org_id"] if org else None
    seen_before = await tx.fetch_val(
        "SELECT EXISTS (SELECT 1 FROM sessions WHERE user_id = %(u)s AND user_agent IS NOT DISTINCT FROM %(ua)s)",
        {"u": user_id, "ua": (ua or "")[:400] or None},
    )
    row = await tx.fetch_one(
        "INSERT INTO sessions (user_id, org_id, token_hash, idle_expires_at, absolute_expires_at, mfa_verified_at, "
        "                      step_up_at, ip, user_agent) "
        "VALUES (%(u)s, %(o)s, %(h)s, %(i)s, %(a)s, CASE WHEN %(m)s THEN now() END, CASE WHEN %(m)s THEN now() END, "
        "        %(ip)s, %(ua)s) RETURNING id",
        {"m": second_lock, "u": user_id, "o": org_id, "h": security.token_digest(token), "i": idle, "a": absolute, "ip": ip,
         "ua": (ua or "")[:400] or None},
    )
    assert row is not None
    await tx.execute(
        "UPDATE user_secrets SET failed_attempts = 0, locked_until = NULL WHERE user_id = %(u)s", {"u": user_id}
    )
    await _log(tx, "login.success", True, user_id=user_id, email_hash=None, ip=ip, ua=ua,
               detail={"new_device": not seen_before, "session_id": str(row["id"])})
    if not seen_before and org_id is not None:
        await tx.execute(
            "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
            "VALUES (%(o)s, 'new_device', 'low', %(u)s, %(ip)s, %(d)s)",
            {"o": org_id, "u": user_id, "ip": ip, "d": J({"user_agent": (ua or "")[:200]})},
        )
    return SessionIssued(token, row["id"], user_id, org_id, idle, absolute)


# ---------------------------------------------------------------------------------------
# Signup & login (step 1: password)
# ---------------------------------------------------------------------------------------


async def signup(c: Container, *, email: str, password: str, full_name: str, ip: str | None, ua: str | None) -> ChallengeIssued:
    s = c.settings
    if not s.signup_enabled:
        raise Forbidden("Sign-ups are closed. Ask a workspace owner for an invitation.", code="signup_disabled")
    normalized = normalize_email(email)
    await _check_password(c, password, email=normalized, name=full_name)
    password_hash = security.hash_password(password)
    async with c.db.auth() as tx:
        known = await tx.fetch_one("SELECT email_verified_at FROM users WHERE email_normalized = %(e)s", {"e": normalized})
        if known and known["email_verified_at"] is None and c.account_mailer.delivers:
            raise Conflict("Your email is recorded but not verified. Sign in to get a new code. If you do not know the "
                           "password, use Forgot password.", code="email_not_verified")
        if known:
            raise Conflict("An account with this email already exists. Sign in instead.", code="email_taken")
        user = await tx.fetch_one(
            "INSERT INTO users (email, email_normalized, full_name) VALUES (%(e)s, %(n)s, %(f)s) RETURNING id",
            {"e": email.strip(), "n": normalized, "f": full_name.strip()},
        )
        assert user is not None
        await tx.execute(
            "INSERT INTO user_secrets (user_id, password_hash) VALUES (%(u)s, %(h)s)",
            {"u": user["id"], "h": password_hash},
        )
        await _log(tx, "signup", True, user_id=user["id"], email_hash=None, ip=ip, ua=ua)
        challenge = await _issue_challenge(c, tx, user["id"], "email_verify" if c.account_mailer.delivers else "mfa_enroll", ip, ua)
    if challenge.purpose == "email_verify":
        await _send_first_code(c, user["id"])
    return challenge


async def _send_first_code(c: Container, user_id: uuid.UUID) -> None:
    """The code screen opens even when the email could not go out: it has a button to send it again."""
    with contextlib.suppress(email_codes.CouldNotSend, RateLimited):
        await email_codes.send(c, user_id)


async def login(c: Container, *, email: str, password: str, ip: str | None, ua: str | None) -> ChallengeIssued | SessionIssued:
    normalized = normalize_email(email)
    email_hash = security.keyed_digest(c.settings.pepper.get_secret_value(), "email", normalized)
    async with c.db.auth() as tx:
        row = await tx.fetch_one(
            "SELECT u.id, u.status, u.mfa_enrolled_at, u.email_verified_at, u.second_lock_asked_at, s.password_hash, s.locked_until "
            "FROM users u JOIN user_secrets s ON s.user_id = u.id WHERE u.email_normalized = %(e)s FOR UPDATE OF s",
            {"e": normalized},
        )
        locked = bool(row and row["locked_until"] and row["locked_until"] > _now())
        usable = bool(row and row["status"] == "active" and not locked)
        # Always burn one argon2 verification, whatever the account state.
        ok = security.verify_password(row["password_hash"] if row else None, password) and usable
        if not ok:
            if row is not None and not locked and row["status"] == "active":
                await _register_failure(c, tx, row["id"])
            await _log(tx, "login.password_failed", False, user_id=row["id"] if row else None,
                       email_hash=None if row else email_hash, ip=ip, ua=ua, detail={"locked": locked})
            failed = True
        else:
            failed = False
            assert row is not None
            if security.needs_rehash(row["password_hash"]):
                await tx.execute("UPDATE user_secrets SET password_hash = %(h)s WHERE user_id = %(u)s",
                                 {"h": security.hash_password(password), "u": row["id"]})
            if c.account_mailer.delivers and row["email_verified_at"] is None:
                result: ChallengeIssued | SessionIssued = await _issue_challenge(c, tx, row["id"], "email_verify", ip, ua)
            else:
                result = await _after_email(c, tx, row["id"], row, ip, ua)
    # Raise only after the transaction has committed, so the failure counter persists.
    if failed:
        raise Unauthenticated(GENERIC_LOGIN_ERROR, code="invalid_credentials")
    assert row is not None
    if isinstance(result, ChallengeIssued) and result.purpose == "email_verify":
        await _send_first_code(c, row["id"])
    return result


async def _after_email(c: Container, tx: Tx, user_id: uuid.UUID, user: dict[str, Any], ip: str | None,
                       ua: str | None) -> ChallengeIssued | SessionIssued:
    if user["mfa_enrolled_at"]:
        return await _issue_challenge(c, tx, user_id, "mfa_verify", ip, ua)
    if user["second_lock_asked_at"] is None:
        return await _issue_challenge(c, tx, user_id, "mfa_enroll", ip, ua)
    return await _create_session(c, tx, user_id, ip, ua, second_lock=False)  # chose "I'll do it later"


# ---------------------------------------------------------------------------------------
# Verifying the email
# ---------------------------------------------------------------------------------------


async def resend_email_code(c: Container, challenge_token: str | None) -> None:
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, challenge_token, ("email_verify",))
    await email_codes.send(c, ch["user_id"])


async def verify_email(c: Container, challenge_token: str | None, code: str, *, ip: str | None,
                       ua: str | None) -> ChallengeIssued | SessionIssued:
    result: ChallengeIssued | SessionIssued | None = None
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, challenge_token, ("email_verify",))
        if await email_codes.check(c, tx, ch["user_id"], code):
            await _mark_email_verified(tx, ch["user_id"], ip, ua)
            await tx.execute("UPDATE auth_challenges SET consumed_at = now() WHERE id = %(i)s", {"i": ch["id"]})
            result = await _after_email(c, tx, ch["user_id"], ch, ip, ua)
        else:
            await tx.execute("UPDATE auth_challenges SET attempts = attempts + 1 WHERE id = %(i)s", {"i": ch["id"]})
            await _register_failure(c, tx, ch["user_id"])
            await _log(tx, "email.verify_failed", False, user_id=ch["user_id"], email_hash=None, ip=ip, ua=ua)
    if result is None:
        raise Unauthenticated(WRONG_EMAIL_CODE, code="invalid_code")
    return result


async def _mark_email_verified(tx: Tx, user_id: uuid.UUID, ip: str | None, ua: str | None) -> None:
    if await tx.execute("UPDATE users SET email_verified_at = now() WHERE id = %(u)s AND email_verified_at IS NULL", {"u": user_id}):
        await _log(tx, "email.verified", True, user_id=user_id, email_hash=None, ip=ip, ua=ua)


async def send_my_email_code(c: Container, principal: Principal) -> None:
    """For someone already signed in when verifying became a rule."""
    if principal.session_id is None:
        raise Forbidden("This needs an interactive session.")
    if not c.account_mailer.delivers:
        raise Conflict("This server cannot send email yet.", code="email_not_set_up")
    if principal.email_verified:
        raise Conflict("Your email is already verified.", code="already_verified")
    await email_codes.send(c, principal.user_id)


async def verify_my_email(c: Container, principal: Principal, code: str) -> None:
    if principal.session_id is None:
        raise Forbidden("This needs an interactive session.")
    async with c.db.auth() as tx:
        ok = await email_codes.check(c, tx, principal.user_id, code)
        if ok:
            await _mark_email_verified(tx, principal.user_id, principal.ip, None)
        else:
            await _log(tx, "email.verify_failed", False, user_id=principal.user_id, email_hash=None, ip=principal.ip, ua=None)
    if not ok:
        raise Unauthenticated(WRONG_EMAIL_CODE, code="invalid_code")


# ---------------------------------------------------------------------------------------
# Step 2: TOTP enrolment / verification
# ---------------------------------------------------------------------------------------


async def _totp_begin(c: Container, tx: Tx, user_id: uuid.UUID, email: str) -> dict[str, str]:
    secret = security.new_totp_secret()
    await tx.execute(
        "UPDATE user_secrets SET totp_pending_enc = %(s)s, updated_at = now() WHERE user_id = %(u)s",
        {"s": c.wrapper.seal_platform(secret.encode(), f"totp:{user_id}"), "u": user_id},
    )
    return {
        "secret": secret,
        "otpauth_uri": security.totp_uri(secret, email, c.settings.totp_issuer),
        "issuer": c.settings.totp_issuer,
        "account": email,
    }


async def _new_recovery_codes(c: Container, tx: Tx, user_id: uuid.UUID) -> list[str]:
    codes = security.new_recovery_codes()
    pepper = c.settings.pepper.get_secret_value()
    await tx.execute("DELETE FROM recovery_codes WHERE user_id = %(u)s", {"u": user_id})
    for rc in codes:
        await tx.execute(
            "INSERT INTO recovery_codes (user_id, code_hash) VALUES (%(u)s, %(h)s)",
            {"u": user_id, "h": security.keyed_digest(pepper, "recovery", security.normalize_recovery_code(rc))},
        )
    return codes


async def _turn_on_totp(c: Container, tx: Tx, user_id: uuid.UUID, step: int) -> list[str]:
    await tx.execute(
        "UPDATE user_secrets SET totp_secret_enc = totp_pending_enc, totp_pending_enc = NULL, "
        "totp_last_step = %(st)s, updated_at = now() WHERE user_id = %(u)s", {"st": step, "u": user_id})
    await tx.execute("UPDATE users SET mfa_enrolled_at = now() WHERE id = %(u)s", {"u": user_id})
    return await _new_recovery_codes(c, tx, user_id)


async def do_it_later(c: Container, challenge_token: str | None, *, ip: str | None, ua: str | None) -> SessionIssued:
    """Into the app with the password only, for someone who has no authenticator yet."""
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, challenge_token, ("mfa_enroll",))
        await tx.execute("UPDATE auth_challenges SET consumed_at = now() WHERE id = %(i)s", {"i": ch["id"]})
        await _asked(tx, ch["user_id"], ip, ua)
        return await _create_session(c, tx, ch["user_id"], ip, ua, second_lock=False)


async def start_demo_session(c: Container, user_id: uuid.UUID, *, ip: str | None, ua: str | None) -> SessionIssued:
    """For a visitor in a sample business. Only ever for a demo user: nobody else gets in without signing in."""
    async with c.db.auth() as tx:
        if not await tx.fetch_val("SELECT is_demo FROM users WHERE id = %(u)s", {"u": user_id}):
            raise Forbidden("This account needs a sign-in.")
        return await _create_session(c, tx, user_id, ip, ua, second_lock=False)


async def remind_later(c: Container, principal: Principal) -> None:
    async with c.db.auth() as tx:
        await _asked(tx, principal.user_id, principal.ip, None)


async def _asked(tx: Tx, user_id: uuid.UUID, ip: str | None, ua: str | None) -> None:
    await tx.execute("UPDATE users SET second_lock_asked_at = now() WHERE id = %(u)s", {"u": user_id})
    await _log(tx, "mfa.later", True, user_id=user_id, email_hash=None, ip=ip, ua=ua)


def reminder_due(p: Principal) -> bool:
    return (p.session_id is not None and not p.is_demo and not p.second_lock_on
            and (p.second_lock_asked_at is None or p.second_lock_asked_at <= _now() - REMIND_AFTER))


async def totp_add_begin(c: Container, principal: Principal) -> dict[str, str]:
    """The authenticator, from inside the app, for someone who chose to do it later."""
    if principal.session_id is None:
        raise Forbidden("This needs an interactive session.")
    async with c.db.auth() as tx:
        if await _has_totp(tx, principal.user_id):
            raise Conflict("Your authenticator app is already set up.", code="totp_exists")
        return await _totp_begin(c, tx, principal.user_id, principal.email)


async def _has_totp(tx: Tx, user_id: uuid.UUID) -> bool:
    return bool(await tx.fetch_val("SELECT totp_secret_enc IS NOT NULL FROM user_secrets WHERE user_id = %(u)s FOR UPDATE",
                                   {"u": user_id}))


async def totp_add_confirm(c: Container, principal: Principal, code: str) -> list[str]:
    if principal.session_id is None:
        raise Forbidden("This needs an interactive session.")
    codes: list[str] | None = None
    async with c.db.auth() as tx:
        if await _has_totp(tx, principal.user_id):
            raise Conflict("Your authenticator app is already set up.", code="totp_exists")
        pending = await tx.fetch_val("SELECT totp_pending_enc FROM user_secrets WHERE user_id = %(u)s", {"u": principal.user_id})
        if pending is None:
            raise Invalid("Start authenticator setup first.", code="totp_not_started")
        secret = c.wrapper.open_platform(bytes(pending), f"totp:{principal.user_id}").decode()
        step = security.verify_totp(secret, code, last_step=None)
        if step is not None:
            codes = await _turn_on_totp(c, tx, principal.user_id, step)
            await tx.execute("UPDATE sessions SET mfa_verified_at = now(), step_up_at = now() WHERE id = %(i)s",
                             {"i": principal.session_id})
            # Any other session got in with the password only, so it ends here.
            await tx.execute("UPDATE sessions SET revoked_at = now(), revoked_reason = 'second_lock_added' "
                             "WHERE user_id = %(u)s AND id <> %(i)s AND revoked_at IS NULL",
                             {"u": principal.user_id, "i": principal.session_id})
        await _log(tx, "mfa.enrolled" if codes else "mfa.enroll_failed", codes is not None, user_id=principal.user_id,
                   email_hash=None, ip=principal.ip, ua=None)
    if codes is None:
        raise Invalid("That code is not right. Check the time on your phone and try the next code.", code="invalid_code")
    return codes


async def totp_enroll_begin(c: Container, challenge_token: str | None) -> dict[str, str]:
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, challenge_token, ("mfa_enroll",))
        return await _totp_begin(c, tx, ch["user_id"], ch["email"])


async def totp_enroll_confirm(c: Container, challenge_token: str | None, code: str, *, ip: str | None,
                              ua: str | None) -> tuple[SessionIssued, list[str]]:
    failure: AppError | None = None
    result: tuple[SessionIssued, list[str]] | None = None
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, challenge_token, ("mfa_enroll",))
        sec = await tx.fetch_one("SELECT totp_pending_enc FROM user_secrets WHERE user_id = %(u)s FOR UPDATE",
                                 {"u": ch["user_id"]})
        if sec is None or sec["totp_pending_enc"] is None:
            raise Invalid("Start authenticator setup first.", code="totp_not_started")
        secret = c.wrapper.open_platform(bytes(sec["totp_pending_enc"]), f"totp:{ch['user_id']}").decode()
        step = security.verify_totp(secret, code, last_step=None)
        if step is None:
            await tx.execute("UPDATE auth_challenges SET attempts = attempts + 1 WHERE id = %(i)s", {"i": ch["id"]})
            await _log(tx, "mfa.enroll_failed", False, user_id=ch["user_id"], email_hash=None, ip=ip, ua=ua)
            failure = Invalid("That code is not right. Check the time on your phone and try the next code.",
                              code="invalid_code")
        else:
            codes = await _turn_on_totp(c, tx, ch["user_id"], step)
            await tx.execute("UPDATE auth_challenges SET consumed_at = now() WHERE id = %(i)s", {"i": ch["id"]})
            await _log(tx, "mfa.enrolled", True, user_id=ch["user_id"], email_hash=None, ip=ip, ua=ua)
            result = (await _create_session(c, tx, ch["user_id"], ip, ua), codes)
    if failure:
        raise failure
    assert result is not None
    return result


async def _check_second_factor(c: Container, tx: Tx, user_id: uuid.UUID, code: str) -> str | None:
    """Verify a TOTP or recovery code for ``user_id``. Returns the method used, or None."""
    sec = await tx.fetch_one(
        "SELECT totp_secret_enc, totp_last_step FROM user_secrets WHERE user_id = %(u)s FOR UPDATE", {"u": user_id}
    )
    if sec is None or sec["totp_secret_enc"] is None:
        return None
    if security.looks_like_recovery_code(code):
        digest = security.keyed_digest(c.settings.pepper.get_secret_value(), "recovery",
                                       security.normalize_recovery_code(code))
        used = await tx.execute(
            "UPDATE recovery_codes SET used_at = now() WHERE user_id = %(u)s AND code_hash = %(h)s AND used_at IS NULL",
            {"u": user_id, "h": digest},
        )
        return "recovery_code" if used == 1 else None
    secret = c.wrapper.open_platform(bytes(sec["totp_secret_enc"]), f"totp:{user_id}").decode()
    step = security.verify_totp(secret, code, last_step=sec["totp_last_step"])
    if step is None:
        return None
    await tx.execute("UPDATE user_secrets SET totp_last_step = %(s)s WHERE user_id = %(u)s", {"s": step, "u": user_id})
    return "totp"


async def mfa_verify(c: Container, challenge_token: str | None, code: str, *, ip: str | None, ua: str | None) -> SessionIssued:
    failure: AppError | None = None
    session: SessionIssued | None = None
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, challenge_token, ("mfa_verify",))
        method = await _check_second_factor(c, tx, ch["user_id"], code)
        if method is None:
            await tx.execute("UPDATE auth_challenges SET attempts = attempts + 1 WHERE id = %(i)s", {"i": ch["id"]})
            await _register_failure(c, tx, ch["user_id"])
            await _log(tx, "mfa.failed", False, user_id=ch["user_id"], email_hash=None, ip=ip, ua=ua)
            failure = Unauthenticated("That code is not right.", code="invalid_code")
        else:
            await tx.execute("UPDATE auth_challenges SET consumed_at = now() WHERE id = %(i)s", {"i": ch["id"]})
            if method == "recovery_code":
                await _log(tx, "mfa.recovery_code_used", True, user_id=ch["user_id"], email_hash=None, ip=ip, ua=ua)
            session = await _create_session(c, tx, ch["user_id"], ip, ua)
    if failure:
        raise failure
    assert session is not None
    return session


# ---------------------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------------------

_SESSION_SQL = """
SELECT s.id AS session_id, s.user_id, s.org_id, s.idle_expires_at, s.absolute_expires_at,
       s.mfa_verified_at, s.step_up_at, s.last_seen_at,
       u.email, u.full_name, u.status AS user_status, u.email_verified_at, u.mfa_enrolled_at, u.second_lock_asked_at,
       u.is_demo, app.ai_credit_left(u.id) AS credits_left_micro,
       o.status AS org_status, o.name AS org_name, o.settings->'ai'->>'chat_model' AS chat_model,
       -- "solo" while one person can approve; "team" from the moment a second one exists.
       CASE WHEN (SELECT count(*) FROM memberships cm JOIN roles cr ON cr.id = cm.role_id
                   WHERE cm.org_id = s.org_id AND cm.status = 'active'
                     AND (cm.expires_at IS NULL OR cm.expires_at > now())
                     AND EXISTS (SELECT 1 FROM role_permissions crp WHERE crp.role_id = cr.id
                                  AND crp.permission IN ('*', 'approvals.decide', 'approvals.*'))) > 1
            THEN 'team' ELSE 'solo' END AS org_mode,
       m.status AS membership_status, m.expires_at AS membership_expires_at,
       m.entity_scope, m.approval_limit_minor, r.key AS role_key,
       (SELECT array_agg(rp.permission) FROM role_permissions rp WHERE rp.role_id = r.id) AS permissions
  FROM sessions s
  JOIN users u ON u.id = s.user_id
  LEFT JOIN organizations o ON o.id = s.org_id
  LEFT JOIN memberships m ON m.org_id = s.org_id AND m.user_id = s.user_id
  LEFT JOIN roles r ON r.id = m.role_id
 WHERE s.token_hash = %(h)s AND s.revoked_at IS NULL
"""


def _principal_from_row(row: dict[str, Any], *, ip: str | None, request_id: str | None,
                        api_key_id: uuid.UUID | None = None, scopes: list[str] | None = None) -> Principal:
    member_ok = (
        row.get("org_id") is not None
        and row.get("membership_status") == "active"
        and (row.get("membership_expires_at") is None or row["membership_expires_at"] > _now())
        and row.get("org_status") in ("active", "frozen")
    )
    permissions = frozenset(row.get("permissions") or []) if member_ok else frozenset()
    if scopes is not None:
        # An API key can never exceed its creator's role, nor hold '*'.
        expanded = {p for p in PERMISSIONS if p in permissions or "*" in permissions}
        permissions = frozenset(s for s in scopes if s in expanded)
    scope = row.get("entity_scope")
    return Principal(
        user_id=row["user_id"], email=row["email"], full_name=row["full_name"],
        org_id=row["org_id"] if member_ok else None,
        org_name=row.get("org_name") if member_ok else None,
        org_mode=row.get("org_mode") if member_ok else None,
        org_status=row.get("org_status") if member_ok else None,
        role_key=row.get("role_key") if member_ok else None,
        permissions=permissions,
        entity_scope=tuple(scope) if (member_ok and scope) else None,
        approval_limit_minor=row.get("approval_limit_minor") if member_ok else None,
        session_id=row.get("session_id"), api_key_id=api_key_id,
        mfa_verified_at=row.get("mfa_verified_at"), step_up_at=row.get("step_up_at"),
        email_verified=row.get("email_verified_at", True) is not None,
        second_lock_on=row.get("mfa_enrolled_at", True) is not None, second_lock_asked_at=row.get("second_lock_asked_at"),
        request_id=request_id, ip=ip, chat_model=row.get("chat_model") if member_ok else None,
        is_demo=bool(row.get("is_demo")), credits_left_micro=row.get("credits_left_micro"),
    )


async def authenticate_session(c: Container, token: str, *, ip: str | None, request_id: str | None) -> Principal | None:
    async with c.db.auth() as tx:
        row = await tx.fetch_one(_SESSION_SQL, {"h": security.token_digest(token)})
        if row is None:
            return None
        now = _now()
        if row["user_status"] != "active" or row["idle_expires_at"] <= now or row["absolute_expires_at"] <= now:
            await tx.execute(
                "UPDATE sessions SET revoked_at = now(), revoked_reason = 'expired' WHERE id = %(i)s AND revoked_at IS NULL",
                {"i": row["session_id"]},
            )
            return None
        if (now - row["last_seen_at"]).total_seconds() > SESSION_TOUCH_SECONDS:
            await tx.execute(
                "UPDATE sessions SET last_seen_at = now(), "
                "idle_expires_at = least(absolute_expires_at, now() + make_interval(mins => %(m)s)) WHERE id = %(i)s",
                {"m": c.settings.session_idle_minutes, "i": row["session_id"]},
            )
        return _principal_from_row(row, ip=ip, request_id=request_id)


async def logout(c: Container, session_id: uuid.UUID, reason: str = "logout") -> None:
    async with c.db.auth() as tx:
        await tx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = %(r)s WHERE id = %(i)s AND revoked_at IS NULL",
            {"i": session_id, "r": reason},
        )


async def revoke_sessions(c: Container, user_id: uuid.UUID, *, except_session: uuid.UUID | None = None,
                          reason: str = "revoked", org_id: uuid.UUID | None = None) -> int:
    """Sign a person out. With ``org_id``, only their sessions in that workspace end."""
    async with c.db.auth() as tx:
        return await tx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = %(r)s "
            "WHERE user_id = %(u)s AND revoked_at IS NULL AND id IS DISTINCT FROM %(x)s "
            "AND (%(o)s::uuid IS NULL OR org_id = %(o)s::uuid)",
            {"u": user_id, "r": reason, "x": except_session, "o": org_id},
        )


async def revoke_org_sessions(c: Container, org_id: uuid.UUID, reason: str) -> int:
    """Containment: sign everyone out of a workspace (incident response)."""
    async with c.db.auth() as tx:
        return await tx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = %(r)s WHERE org_id = %(o)s AND revoked_at IS NULL",
            {"o": org_id, "r": reason},
        )


async def list_sessions(c: Container, user_id: uuid.UUID) -> list[dict[str, Any]]:
    async with c.db.auth() as tx:
        return await tx.fetch_all(
            "SELECT id, org_id, created_at, last_seen_at, idle_expires_at, absolute_expires_at, mfa_verified_at, "
            "host(ip) AS ip, user_agent FROM sessions "
            "WHERE user_id = %(u)s AND revoked_at IS NULL AND idle_expires_at > now() AND absolute_expires_at > now() "
            "ORDER BY last_seen_at DESC",
            {"u": user_id},
        )


async def list_org_sessions(c: Container, org_id: uuid.UUID) -> list[dict[str, Any]]:
    async with c.db.auth() as tx:
        return await tx.fetch_all(
            "SELECT s.id, s.user_id, u.email, u.full_name, s.created_at, s.last_seen_at, s.absolute_expires_at, "
            "host(s.ip) AS ip, s.user_agent FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.org_id = %(o)s AND s.revoked_at IS NULL AND s.idle_expires_at > now() "
            "AND s.absolute_expires_at > now() ORDER BY s.last_seen_at DESC",
            {"o": org_id},
        )


async def revoke_session_by_id(c: Container, session_id: uuid.UUID, *, user_id: uuid.UUID | None = None,
                               org_id: uuid.UUID | None = None, reason: str = "revoked") -> bool:
    """Revoke one session, scoped to its owner (self-service) or to a workspace (admin)."""
    if user_id is None and org_id is None:
        raise ValueError("a scope is required")
    async with c.db.auth() as tx:
        n = await tx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = %(r)s WHERE id = %(i)s AND revoked_at IS NULL "
            "AND (%(u)s::uuid IS NULL OR user_id = %(u)s) AND (%(o)s::uuid IS NULL OR org_id = %(o)s)",
            {"i": session_id, "r": reason, "u": user_id, "o": org_id},
        )
        return n == 1


async def step_up(c: Container, principal: Principal, code: str) -> None:
    if principal.session_id is None:
        raise Forbidden("Step-up needs an interactive session.")
    ok = False
    async with c.db.auth() as tx:
        locked = await tx.fetch_val(
            "SELECT locked_until > now() FROM user_secrets WHERE user_id = %(u)s", {"u": principal.user_id})
        if not locked:
            method = await _check_second_factor(c, tx, principal.user_id, code)
            if method == "totp":  # recovery codes are for sign-in only, not for authorising actions
                await tx.execute("UPDATE sessions SET step_up_at = now() WHERE id = %(i)s", {"i": principal.session_id})
                ok = True
            else:
                await _register_failure(c, tx, principal.user_id)
            await _log(tx, "mfa.step_up", ok, user_id=principal.user_id, email_hash=None, ip=principal.ip, ua=None)
    if not ok:
        raise Unauthenticated("That code is not right.", code="invalid_code")


async def switch_org(c: Container, principal: Principal, org_id: uuid.UUID) -> None:
    async with c.db.auth() as tx:
        ok = await tx.fetch_val(
            "SELECT 1 FROM memberships m JOIN organizations o ON o.id = m.org_id "
            "WHERE m.user_id = %(u)s AND m.org_id = %(o)s AND m.status = 'active' "
            "AND (m.expires_at IS NULL OR m.expires_at > now()) AND o.status <> 'offboarded'",
            {"u": principal.user_id, "o": org_id},
        )
        if not ok:
            raise NotFound("Workspace not found.")
        await tx.execute("UPDATE sessions SET org_id = %(o)s WHERE id = %(i)s", {"o": org_id, "i": principal.session_id})


async def list_workspaces(c: Container, user_id: uuid.UUID) -> list[dict[str, Any]]:
    async with c.db.auth() as tx:
        return await tx.fetch_all(
            "SELECT o.id, o.name, o.mode, o.status, r.key AS role_key, r.name AS role_name, m.expires_at "
            "FROM memberships m JOIN organizations o ON o.id = m.org_id JOIN roles r ON r.id = m.role_id "
            "WHERE m.user_id = %(u)s AND m.status = 'active' AND (m.expires_at IS NULL OR m.expires_at > now()) "
            "AND o.status <> 'offboarded' ORDER BY o.name",
            {"u": user_id},
        )


async def create_workspace(c: Container, principal: Principal, *, name: str, entity_name: str | None,
                           entity_type: str, state_code: str | None, industry: str | None) -> uuid.UUID:
    async with c.db.auth() as tx:
        org_id = await tx.fetch_val(
            "SELECT app.create_organization(%(u)s, %(n)s, %(en)s, %(et)s, %(st)s, %(ind)s, %(roles)s)",
            {"u": principal.user_id, "n": name.strip(), "en": (entity_name or name).strip(), "et": entity_type,
             "st": state_code, "ind": industry, "roles": J(system_roles_payload())},
        )
        if principal.session_id:
            await tx.execute("UPDATE sessions SET org_id = %(o)s WHERE id = %(i)s",
                             {"o": org_id, "i": principal.session_id})
        return org_id  # type: ignore[no-any-return]


# ---------------------------------------------------------------------------------------
# Password management
# ---------------------------------------------------------------------------------------


async def change_password(c: Container, principal: Principal, *, current: str, new: str) -> None:
    await _check_password(c, new, email=principal.email, name=principal.full_name)
    async with c.db.auth() as tx:
        row = await tx.fetch_one("SELECT password_hash FROM user_secrets WHERE user_id = %(u)s FOR UPDATE",
                                 {"u": principal.user_id})
        if row is None or not security.verify_password(row["password_hash"], current):
            raise Unauthenticated("Your current password is not right.", code="invalid_credentials")
        await tx.execute(
            "UPDATE user_secrets SET password_hash = %(h)s, password_changed_at = now(), updated_at = now() "
            "WHERE user_id = %(u)s",
            {"h": security.hash_password(new), "u": principal.user_id},
        )
        await tx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = 'password_changed' "
            "WHERE user_id = %(u)s AND revoked_at IS NULL AND id IS DISTINCT FROM %(s)s",
            {"u": principal.user_id, "s": principal.session_id},
        )
        await _log(tx, "password.changed", True, user_id=principal.user_id, email_hash=None, ip=principal.ip, ua=None)


async def update_profile(c: Container, principal: Principal, *, full_name: str) -> None:
    name = " ".join(full_name.split())
    async with c.db.auth() as tx:
        await tx.execute("UPDATE users SET full_name = %(n)s WHERE id = %(u)s", {"n": name, "u": principal.user_id})
        await _log(tx, "profile.updated", True, user_id=principal.user_id, email_hash=None, ip=principal.ip, ua=None)


async def forgot_password(c: Container, email: str, *, ip: str | None, ua: str | None) -> None:
    """Always succeeds from the caller's point of view (no account enumeration)."""
    normalized = normalize_email(email)
    async with c.db.auth() as tx:
        user = await tx.fetch_one("SELECT id, email FROM users WHERE email_normalized = %(e)s AND status = 'active'",
                                  {"e": normalized})
        if user is None:
            return
        token = security.new_token()
        await tx.execute("UPDATE auth_challenges SET consumed_at = now() "
                         "WHERE user_id = %(u)s AND purpose = 'password_reset' AND consumed_at IS NULL", {"u": user["id"]})
        await tx.execute(
            "INSERT INTO auth_challenges (user_id, token_hash, purpose, ip, user_agent, expires_at) "
            "VALUES (%(u)s, %(h)s, 'password_reset', %(ip)s, %(ua)s, now() + interval '30 minutes')",
            {"u": user["id"], "h": security.token_digest(token), "ip": ip, "ua": (ua or "")[:400] or None},
        )
        await _log(tx, "password.reset_requested", True, user_id=user["id"], email_hash=None, ip=ip, ua=ua)
    link = f"{c.settings.public_url.rstrip('/')}/reset-password?token={token}"
    try:
        await c.account_mailer.send(reset_mail(c.settings.public_url, to=user["email"], link=link))
    except OSError as exc:  # the reply is the same either way, so it never tells who has an account
        log.error("password_reset.not_sent", reason=str(exc))


async def reset_password(c: Container, token: str, new: str, *, ip: str | None, ua: str | None) -> None:
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, token, ("password_reset",), lock=False)
    await _check_password(c, new, email=ch["email"], name=ch["full_name"])
    async with c.db.auth() as tx:
        ch = await _load_challenge(tx, token, ("password_reset",))
        await tx.execute(
            "UPDATE user_secrets SET password_hash = %(h)s, password_changed_at = now(), failed_attempts = 0, "
            "locked_until = NULL, updated_at = now() WHERE user_id = %(u)s",
            {"h": security.hash_password(new), "u": ch["user_id"]},
        )
        await tx.execute("UPDATE auth_challenges SET consumed_at = now() WHERE id = %(i)s", {"i": ch["id"]})
        await tx.execute(
            "UPDATE sessions SET revoked_at = now(), revoked_reason = 'password_reset' "
            "WHERE user_id = %(u)s AND revoked_at IS NULL", {"u": ch["user_id"]})
        await _mark_email_verified(tx, ch["user_id"], ip, ua)  # the link came to this mailbox
        await _log(tx, "password.reset", True, user_id=ch["user_id"], email_hash=None, ip=ip, ua=ua)


async def regenerate_recovery_codes(c: Container, principal: Principal) -> list[str]:
    async with c.db.auth() as tx:
        codes = await _new_recovery_codes(c, tx, principal.user_id)
        await _log(tx, "mfa.recovery_codes_regenerated", True, user_id=principal.user_id, email_hash=None,
                   ip=principal.ip, ua=None)
    return codes


async def recovery_codes_remaining(c: Container, user_id: uuid.UUID) -> int:
    async with c.db.auth() as tx:
        return int(await tx.fetch_val(
            "SELECT count(*) FROM recovery_codes WHERE user_id = %(u)s AND used_at IS NULL", {"u": user_id}) or 0)


async def login_history(c: Container, user_id: uuid.UUID, limit: int = 50) -> list[dict[str, Any]]:
    async with c.db.auth() as tx:
        return await tx.fetch_all(
            "SELECT event, success, host(ip) AS ip, user_agent, detail, at FROM login_events "
            "WHERE user_id = %(u)s ORDER BY at DESC LIMIT %(l)s", {"u": user_id, "l": min(limit, 200)})


async def org_login_history(c: Container, org_id: uuid.UUID, limit: int = 100) -> list[dict[str, Any]]:
    async with c.db.auth() as tx:
        return await tx.fetch_all(
            "SELECT le.event, le.success, host(le.ip) AS ip, le.user_agent, le.detail, le.at, u.email, u.full_name "
            "FROM login_events le JOIN users u ON u.id = le.user_id "
            "WHERE le.user_id IN (SELECT user_id FROM memberships WHERE org_id = %(o)s) "
            "ORDER BY le.at DESC LIMIT %(l)s", {"o": org_id, "l": min(limit, 500)})


# ---------------------------------------------------------------------------------------
# API keys (machine access: MCP, connectors, CI). Scoped, hashed, revocable.
# ---------------------------------------------------------------------------------------


async def create_api_key(c: Container, principal: Principal, *, name: str, scopes: list[str],
                         expires_at: datetime | None) -> dict[str, Any]:
    unknown = [s for s in scopes if s not in PERMISSIONS]
    if unknown:
        raise Invalid("Unknown scopes.", details={"unknown": unknown})
    too_broad = [s for s in scopes if not principal.can(s)]
    if too_broad:
        raise Forbidden("An API key cannot hold permissions you do not have.", details={"scopes": too_broad})
    forbidden = [s for s in scopes if s.startswith(("trust.", "org.members", "org.roles"))]
    if forbidden:
        raise Forbidden("Security and membership administration is not available to API keys.",
                        details={"scopes": forbidden})
    key = security.new_api_key()
    async with c.db.auth() as tx:
        row = await tx.fetch_one(
            "INSERT INTO api_keys (org_id, created_by, name, prefix, key_hash, scopes, expires_at) "
            "VALUES (%(o)s, %(u)s, %(n)s, %(p)s, %(h)s, %(s)s, %(e)s) RETURNING id, created_at",
            {"o": principal.org_id, "u": principal.user_id, "n": name.strip(), "p": key.prefix,
             "h": security.token_digest(key.secret), "s": scopes, "e": expires_at},
        )
        assert row is not None
    return {"id": row["id"], "name": name.strip(), "prefix": key.prefix, "scopes": scopes, "expires_at": expires_at,
            "created_at": row["created_at"], "key": key.display}


async def list_api_keys(c: Container, org_id: uuid.UUID) -> list[dict[str, Any]]:
    async with c.db.auth() as tx:
        return await tx.fetch_all(
            "SELECT k.id, k.name, k.prefix, k.scopes, k.created_at, k.expires_at, k.revoked_at, k.last_used_at, "
            "host(k.last_used_ip) AS last_used_ip, u.full_name AS created_by_name "
            "FROM api_keys k JOIN users u ON u.id = k.created_by WHERE k.org_id = %(o)s ORDER BY k.created_at DESC",
            {"o": org_id},
        )


async def revoke_api_key(c: Container, org_id: uuid.UUID, key_id: uuid.UUID) -> bool:
    async with c.db.auth() as tx:
        return await tx.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE id = %(i)s AND org_id = %(o)s AND revoked_at IS NULL",
            {"i": key_id, "o": org_id}) == 1


async def revoke_org_api_keys(c: Container, org_id: uuid.UUID) -> int:
    async with c.db.auth() as tx:
        return await tx.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE org_id = %(o)s AND revoked_at IS NULL", {"o": org_id})


async def authenticate_api_key(c: Container, raw: str, *, ip: str | None, request_id: str | None) -> Principal | None:
    parsed = security.parse_api_key(raw)
    if parsed is None:
        return None
    prefix, secret = parsed
    async with c.db.auth() as tx:
        row = await tx.fetch_one(
            "SELECT k.id AS api_key_id, k.key_hash, k.scopes, k.expires_at, k.revoked_at, k.last_used_at, "
            "       k.org_id, k.created_by AS user_id, u.email, u.full_name, u.status AS user_status, "
            "       u.is_demo, app.ai_credit_left(u.id) AS credits_left_micro, "
            "       o.status AS org_status, o.mode AS org_mode, o.name AS org_name, "
            "       o.settings->'ai'->>'chat_model' AS chat_model, "
            "       m.status AS membership_status, m.expires_at AS membership_expires_at, m.entity_scope, "
            "       m.approval_limit_minor, r.key AS role_key, "
            "       (SELECT array_agg(rp.permission) FROM role_permissions rp WHERE rp.role_id = r.id) AS permissions "
            "FROM api_keys k JOIN users u ON u.id = k.created_by JOIN organizations o ON o.id = k.org_id "
            "LEFT JOIN memberships m ON m.org_id = k.org_id AND m.user_id = k.created_by "
            "LEFT JOIN roles r ON r.id = m.role_id WHERE k.prefix = %(p)s",
            {"p": prefix},
        )
        if row is None:
            security.token_digest(secret)  # keep timing flat
            return None
        if not security.digest_equal(bytes(row["key_hash"]), security.token_digest(secret)):
            return None
        if row["revoked_at"] is not None or (row["expires_at"] and row["expires_at"] <= _now()) \
                or row["user_status"] != "active":
            return None
        if row["last_used_at"] is None or (_now() - row["last_used_at"]).total_seconds() > 60:
            await tx.execute("UPDATE api_keys SET last_used_at = now(), last_used_ip = %(ip)s WHERE id = %(i)s",
                             {"ip": ip, "i": row["api_key_id"]})
        principal = _principal_from_row(row, ip=ip, request_id=request_id, api_key_id=row["api_key_id"],
                                        scopes=list(row["scopes"] or []))
        return principal if principal.org_id is not None else None
