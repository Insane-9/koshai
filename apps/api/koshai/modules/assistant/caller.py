"""Mira's hands: she uses KoshAI's own API, as the person she is talking to.

Every tool goes through the same routes as the buttons, with the same session. So permissions, validation,
approvals, limits, the authenticator step and the audit log all apply, and Mira can never do more than the
person could do themselves. Nothing here opens a database connection or skips a check.
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import Request

from koshai.core.errors import AppError, StepUpRequired

PREFIX = "/api/v1"
_PASS_ON = ("cookie", "x-csrf-token", "origin", "authorization", "user-agent", "x-forwarded-for",
            "x-kosh-visitor-ip", "x-kosh-visitor-country", "x-kosh-visitor-key")


class Caller:
    def __init__(self, request: Request) -> None:
        self._app = request.app
        self._headers = {k: v for k in _PASS_ON if (v := request.headers.get(k))}
        self._client = (request.client.host, request.client.port) if request.client else ("127.0.0.1", 0)

    async def _send(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: Any = None) -> Any:
        transport = httpx.ASGITransport(app=self._app, client=self._client, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://mira.internal", headers=self._headers, timeout=60) as client:
            response = await client.request(method, PREFIX + path, params={k: v for k, v in (params or {}).items() if v is not None},
                                            **({"json": body} if body is not None else {}))
        if response.is_success:
            return response.json() if response.content else {}
        try:
            error = response.json()["error"]
        except (ValueError, KeyError, TypeError):
            error = {"code": "error", "message": "That did not work."}
        if error["code"] == "step_up_required":
            # Raised to the browser, which asks for the authenticator code and repeats this very turn.
            raise StepUpRequired(error["message"])
        raise AppError(_plain(error), code=error["code"], status=response.status_code, details=error.get("details"))

    async def get(self, path: str, **params: Any) -> Any:
        return await self._send("GET", path, params=params)

    async def items(self, path: str, **params: Any) -> list[dict[str, Any]]:
        found = await self.get(path, **params)
        return found if isinstance(found, list) else found.get("items", [])

    async def post(self, path: str, body: Any = None) -> Any:
        return await self._send("POST", path, body=body)

    async def put(self, path: str, body: Any) -> Any:
        return await self._send("PUT", path, body=body)

    async def patch(self, path: str, body: Any) -> Any:
        return await self._send("PATCH", path, body=body)


def _plain(error: dict[str, Any]) -> str:
    details = error.get("details")
    problems = details.get("fields") if isinstance(details, dict) else None
    if error["code"] == "invalid" and isinstance(problems, list) and problems:
        first = problems[0]
        name = str(first.get("field", "")).split(".")[-1].replace("_minor", "").replace("_", " ")
        return f"{name.capitalize()}: {str(first.get('message', '')).removeprefix('Value error, ')}"
    return str(error["message"])
