"""One error model for the whole API.

Every failure leaves the service as ``{"error": {"code", "message", "details", "request_id"}}``.
Business rules enforced inside PostgreSQL raise SQLSTATE class ``KX``; they are translated
here so the database stays the source of truth and clients still get stable codes.
"""

from __future__ import annotations

from typing import Any

import psycopg


class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None, details: Any = None) -> None:
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status
        self.details = details


class NotFound(AppError):
    status, code = 404, "not_found"


class Unauthenticated(AppError):
    status, code = 401, "unauthenticated"


class Forbidden(AppError):
    status, code = 403, "forbidden"


class StepUpRequired(AppError):
    """The action is sensitive: a fresh authenticator code is required."""

    status, code = 403, "step_up_required"


class Conflict(AppError):
    status, code = 409, "conflict"


class Invalid(AppError):
    status, code = 422, "invalid"


class RateLimited(AppError):
    status, code = 429, "rate_limited"


class Unavailable(AppError):
    status, code = 503, "unavailable"


# SQLSTATE -> (http status, stable code)
_KX: dict[str, tuple[int, str]] = {
    "KX001": (500, "tenant_context_missing"),
    "KX002": (400, "unknown_user"),
    "KX003": (423, "workspace_frozen"),
    "KX010": (409, "immutable_record"),
    "KX011": (422, "unbalanced_entry"),
    "KX012": (422, "invalid_entry"),
    "KX013": (422, "account_not_postable"),
    "KX014": (422, "cost_center_unavailable"),
    "KX015": (409, "already_reversed"),
    "KX016": (422, "outside_entity_books"),
    "KX020": (422, "org_cycle"),
    "KX021": (422, "reporting_cycle"),
    "KX022": (422, "delegation_loop"),
    "KX023": (409, "last_owner"),
    "KX030": (422, "no_fiscal_period"),
    "KX031": (409, "period_locked"),
    "KX032": (409, "account_frozen"),
    "KX033": (409, "invalid_period_transition"),
    "KX034": (403, "reopen_requires_approval"),
    "KX040": (403, "dual_control_required"),
    "KX050": (409, "invalid_state"),
    "KX070": (403, "owner_required"),
    "KX071": (422, "workspace_name_mismatch"),
    "KX072": (409, "offboarding_pending"),
    "KX073": (409, "cooling_off"),
    "KX404": (404, "not_found"),
}

_PG: dict[str, tuple[int, str, str]] = {
    "23505": (409, "conflict", "That record already exists."),
    "23503": (422, "invalid_reference", "A referenced record does not exist in this workspace."),
    "23514": (422, "invalid", "A value is outside the allowed range."),
    "23502": (422, "invalid", "A required value is missing."),
    "22P02": (422, "invalid", "A value has the wrong format."),
    "22003": (422, "invalid", "A number is out of range."),
    "40001": (409, "retry", "The operation conflicted with another change. Please retry."),
    "40P01": (409, "retry", "The operation conflicted with another change. Please retry."),
    "55P03": (409, "retry", "The record is busy. Please retry."),
    "57014": (504, "timeout", "The operation took too long and was cancelled."),
}


def is_rls_violation(exc: psycopg.Error) -> bool:
    # 42501 = insufficient_privilege: an RLS WITH CHECK failure or a missing grant.
    return getattr(exc, "sqlstate", None) == "42501"


def from_db_error(exc: psycopg.Error) -> AppError:
    state = getattr(exc, "sqlstate", None) or ""
    primary = getattr(getattr(exc, "diag", None), "message_primary", None) or "database error"
    if state in _KX:
        status, code = _KX[state]
        if status >= 500:
            return AppError("Internal error.", code=code, status=status)
        return AppError(primary, code=code, status=status)
    if state.startswith("KX"):
        return AppError(primary, code="rule_violation", status=422)
    if is_rls_violation(exc):
        return Forbidden("You do not have access to do that.", code="forbidden")
    if state in _PG:
        status, code, message = _PG[state]
        constraint = getattr(getattr(exc, "diag", None), "constraint_name", None)
        return AppError(message, code=code, status=status, details={"constraint": constraint} if constraint else None)
    return AppError("Internal error.", code="internal", status=500)
