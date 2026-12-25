"""Whose address is it? Only the website, with the shared key, may say so."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import SecretStr
from starlette.requests import Request

from koshai.core.deps import client_ip
from koshai.modules.audit.telemetry import edge_country

KEY = "shared-key"


def _request(key: str | None, **headers: str) -> Request:
    settings = SimpleNamespace(trusted_proxy_hops=2, visitor_key=SecretStr(key) if key else None)
    app = SimpleNamespace(state=SimpleNamespace(container=SimpleNamespace(settings=settings)))
    raw = [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]
    return Request({"type": "http", "app": app, "headers": raw, "client": ("10.0.0.1", 1)})


def _both(request: Request) -> tuple[str | None, str | None]:
    return client_ip(request), edge_country(request.app.state.container, request)


EDGE = {"x_forwarded_for": "198.51.100.7, 10.0.0.1", "cf_ipcountry": "SG"}
SAID = {"x_kosh_visitor_ip": "203.0.113.9", "x_kosh_visitor_country": "IN"}


def test_the_website_names_the_visitor() -> None:
    assert _both(_request(KEY, **EDGE, **SAID, x_kosh_visitor_key=KEY)) == ("203.0.113.9", "IN")


@pytest.mark.parametrize("configured, sent", [(KEY, {"x_kosh_visitor_key": "guess"}), (KEY, {}), (None, {"x_kosh_visitor_key": ""})])
def test_nobody_else_can(configured: str | None, sent: dict[str, str]) -> None:
    assert _both(_request(configured, **EDGE, **SAID, **sent)) == ("198.51.100.7", "SG")


def test_a_named_visitor_must_be_an_address() -> None:
    said = {**SAID, "x_kosh_visitor_ip": "not an address"}
    assert client_ip(_request(KEY, **EDGE, **said, x_kosh_visitor_key=KEY)) == "198.51.100.7"
