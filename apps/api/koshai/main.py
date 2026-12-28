"""ASGI application factory.

    uvicorn koshai.main:app            # production / dev (reads KOSHAI_* env)

Modules are discovered, not listed: any package under ``koshai.modules`` that exposes
``router`` (in ``router.py``) is mounted under ``/api/v1``; its optional ``hooks.py`` is
imported for side effects (job handlers, event subscribers, approval handlers).
"""

from __future__ import annotations

import asyncio
import importlib
import pkgutil
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

import psycopg
import structlog
from fastapi import FastAPI, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import koshai.modules
from koshai.config import Settings, get_settings
from koshai.core.container import Container, build_container
from koshai.core.crypto import DecryptionError
from koshai.core.deps import UNSAFE_METHODS, client_ip
from koshai.core.errors import AppError, from_db_error, is_rls_violation
from koshai.modules.support.reports import note_fault

log = structlog.get_logger("api")

API_PREFIX = "/api/v1"
# Machine-to-machine surfaces authenticate with signatures / API keys and carry no cookies.
_ORIGIN_EXEMPT_PREFIXES = (f"{API_PREFIX}/hooks/", f"{API_PREFIX}/mcp", f"{API_PREFIX}/inbound/")


def _error(status: int, code: str, message: str, request: Request, details: Any = None,
           headers: dict[str, str] | None = None) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details,
                      "request_id": getattr(request.state, "request_id", None)}}
    return JSONResponse(jsonable_encoder(body), status_code=status, headers=headers)


def discover_modules() -> list[str]:
    """All packages under koshai.modules, or the subset named in KOSHAI_MODULES (comma-separated)."""
    import os

    found = sorted(m.name for m in pkgutil.iter_modules(koshai.modules.__path__) if m.ispkg)
    only = {x.strip() for x in os.environ.get("KOSHAI_MODULES", "").split(",") if x.strip()}
    return [m for m in found if m in only] if only else found


def _mount_modules(app: FastAPI) -> None:
    for name in discover_modules():
        base = f"koshai.modules.{name}"
        for sub in ("hooks", "router"):
            try:
                module = importlib.import_module(f"{base}.{sub}")
            except ModuleNotFoundError as exc:
                if exc.name == f"{base}.{sub}":
                    continue
                raise
            if sub == "router":
                app.include_router(module.router, prefix=API_PREFIX)


def _security_headers(response: Response, settings: Settings, path: str) -> None:
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("Cross-Origin-Resource-Policy", "same-origin")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), geolocation=(), payment=(), usb=()")
    if path.startswith(API_PREFIX):
        h.setdefault("Cache-Control", "no-store")
        h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    if settings.secure_cookies:
        h.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains; preload")


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    c = container or build_container(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_db = container is None
        if owns_db:
            await c.db.open()
        if c.ai.available:
            await c.spend.load()
        background: list[asyncio.Task[None]] = []
        if settings.run_worker_in_process:
            from koshai.worker import run_worker

            background.append(asyncio.create_task(run_worker(c), name="koshai-worker"))
        demos = settings.demo_ready if settings.demo_ready is not None else 5 if settings.is_prod_like else 0
        if demos:
            from koshai.modules.demo.service import keep_ready

            background.append(asyncio.create_task(keep_ready(c, demos), name="koshai-demos"))
        if settings.keep_awake_urls:
            from koshai.keep_awake import keep_awake

            background.append(asyncio.create_task(keep_awake(settings.keep_awake_urls, settings.keep_awake_all_day_until), name="koshai-keep-awake"))
        try:
            yield
        finally:
            for task in background:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            if owns_db:
                await c.db.close()

    app = FastAPI(
        title="KoshAI API",
        version="0.1.0",
        description="Sovereign, voice-first financial OS — deterministic ledger control plane.",
        lifespan=lifespan,
        docs_url=None if settings.is_prod_like else "/docs",
        redoc_url=None,
        openapi_url=None if settings.is_prod_like else "/openapi.json",
    )
    app.state.container = c
    app.state.settings = settings
    _mount_modules(app)

    max_body = (settings.max_upload_mb + 1) * 1024 * 1024

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        request_id = uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        path = request.url.path
        ip = client_ip(request) or "unknown"
        response: Response

        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > max_body:
            response = _error(413, "payload_too_large", f"Uploads are limited to {settings.max_upload_mb} MB.", request)
        elif (
            request.method in UNSAFE_METHODS
            and not path.startswith(_ORIGIN_EXEMPT_PREFIXES)
            and not request.headers.get("authorization", "").lower().startswith("bearer ")
            and (
                request.headers.get("sec-fetch-site") == "cross-site"
                or (request.headers.get("origin") and request.headers["origin"] not in settings.allowed_origins)
            )
        ):
            # Browsers always attach Origin to cross-site writes; refusing foreign origins closes
            # CSRF (including login-CSRF) before any handler or cookie is considered.
            response = _error(403, "origin_not_allowed", "Cross-site requests are not allowed.", request)
        else:
            allowed, retry = await c.limiter.hit(f"ip:{ip}", settings.rate_limit_per_minute, 60)
            if not allowed:
                response = _error(429, "rate_limited", "Too many requests.", request, {"retry_after": retry},
                                  {"Retry-After": str(retry)})
            else:
                response = await call_next(request)

        response.headers["X-Request-ID"] = request_id
        _security_headers(response, settings, path)
        if path != "/healthz":
            principal = getattr(request.state, "principal", None)
            log.info(
                "http", method=request.method, path=path, status=response.status_code,
                ms=round((time.perf_counter() - started) * 1000, 1), request_id=request_id,
                org=str(principal.org_id) if principal and principal.org_id else None,
                user=str(principal.user_id) if principal else None,
            )
        return response

    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        headers = None
        if exc.status == 429 and isinstance(exc.details, dict) and "retry_after" in exc.details:
            headers = {"Retry-After": str(exc.details["retry_after"])}
        return _error(exc.status, exc.code, exc.message, request, exc.details, headers)

    @app.exception_handler(psycopg.Error)
    async def db_error(request: Request, exc: psycopg.Error) -> JSONResponse:
        mapped = from_db_error(exc)
        principal = getattr(request.state, "principal", None)
        if is_rls_violation(exc) and principal is not None and principal.org_id is not None:
            # A tenant-boundary violation is a security signal, not just an error.
            with suppress(Exception):
                async with c.db.tenant(principal.org_id, principal.user_id, actor_kind="system") as tx:
                    await tx.execute(
                        "INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
                        "VALUES (app.current_org(), 'rls_violation', 'high', %(u)s, %(ip)s, %(d)s)",
                        {"u": principal.user_id, "ip": principal.ip,
                         "d": psycopg.types.json.Jsonb({"path": request.url.path, "method": request.method})},
                    )
        if mapped.status >= 500:
            log.error("db.error", sqlstate=getattr(exc, "sqlstate", None), error=str(exc)[:500],
                      request_id=getattr(request.state, "request_id", None))
            await note_fault(c, request, exc)
        return _error(mapped.status, mapped.code, mapped.message, request, mapped.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        problems = [
            {"field": ".".join(str(p) for p in e["loc"] if p not in ("body", "query", "path")), "message": e["msg"]}
            for e in exc.errors()
        ]
        return _error(422, "invalid", "Some fields need attention.", request, {"fields": problems})

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed", 413: "payload_too_large"}.get(exc.status_code, "error")
        return _error(exc.status_code, code, str(exc.detail), request)

    @app.exception_handler(DecryptionError)
    async def decryption_error(request: Request, exc: DecryptionError) -> JSONResponse:
        log.error("crypto.decryption_failed", request_id=getattr(request.state, "request_id", None))
        await note_fault(c, request, exc)
        return _error(500, "internal", "Something went wrong on our side.", request)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled", request_id=getattr(request.state, "request_id", None))
        await note_fault(c, request, exc)
        return _error(500, "internal", "Something went wrong on our side.", request)

    @app.api_route("/healthz", methods=["GET", "HEAD"], include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.api_route("/readyz", methods=["GET", "HEAD"], include_in_schema=False)
    async def readyz() -> dict[str, Any]:
        async with c.db.system() as tx:
            await tx.fetch_val("SELECT 1")
        return {"status": "ready", "ai_provider": c.ai.provider, "modules": discover_modules()}

    @app.get("/.well-known/security.txt", include_in_schema=False)
    async def security_txt() -> PlainTextResponse:
        base = settings.public_url.rstrip("/")
        return PlainTextResponse(
            "Contact: mailto:security@koshai.example\n"
            f"Policy: {base}/security/disclosure\n"
            f"Canonical: {base}/.well-known/security.txt\n"
            "Preferred-Languages: en, hi\n"
            "Expires: 2027-12-31T00:00:00.000Z\n"
        )

    return app


def __getattr__(name: str) -> Any:
    # `uvicorn koshai.main:app` builds the app lazily, so importing this module has no side effects.
    if name == "app":
        return create_app()
    raise AttributeError(name)
