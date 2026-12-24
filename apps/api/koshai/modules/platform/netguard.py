"""SSRF-safe outbound HTTP for webhooks.

Every outbound request goes through :func:`post`:

1. the URL must be ``https://`` with a hostname, no credentials, port 443 or 8443;
2. the host is resolved once and **every** address it resolves to must be public — private,
   loopback, link-local (incl. the 169.254.169.254 metadata address), CGNAT, multicast,
   reserved, unique-local and IPv4-in-IPv6 forms of all of those are refused;
3. the connection is made to the vetted IP itself (the URL carries the IP; TLS SNI and
   certificate verification still use the hostname), so DNS cannot change its answer between
   the check and the use;
4. redirects are never followed, the response body is capped, timeouts are short and
   proxy environment variables are ignored.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

ALLOWED_PORTS = frozenset({443, 8443})
MAX_RESPONSE_BYTES = 16_384
CONNECT_TIMEOUT = 3.0
READ_TIMEOUT = 5.0
TOTAL_TIMEOUT = 10.0

_BLOCKED_NETS = tuple(ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.88.99.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
    "::/128", "::1/128", "64:ff9b:1::/48", "100::/64", "2001:db8::/32", "fc00::/7", "fe80::/10", "fec0::/10",
    "ff00::/8",
))
_BLOCKED_HOST_SUFFIXES = (".local", ".internal", ".localhost", ".lan", ".home.arpa", ".intranet", ".corp")

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class BlockedDestination(ValueError):
    """The URL or the address it resolves to is not an allowed webhook destination."""


@dataclass(frozen=True, slots=True)
class Target:
    host: str
    port: int
    path: str
    ip: str


@dataclass(frozen=True, slots=True)
class Result:
    ok: bool
    outcome: str  # delivered | http_error | network_error | blocked | timeout
    status_code: int | None
    error: str | None
    duration_ms: int
    ip: str | None


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    packed = ip.packed
    if packed[:12] == bytes.fromhex("0064ff9b0000000000000000") or packed[:12] == bytes(12):
        return ipaddress.IPv4Address(packed[12:])  # NAT64 and IPv4-compatible forms
    return None


def is_public_ip(value: str | IPAddress) -> bool:
    try:
        ip = ipaddress.ip_address(value) if isinstance(value, str) else value
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_v4(ip)
        if inner is not None:
            return is_public_ip(inner)
    if any(ip in net for net in _BLOCKED_NETS if net.version == ip.version):
        return False
    return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved
                or ip.is_unspecified or not ip.is_global)


def parse_url(url: str) -> tuple[str, int, str]:
    """Static checks only (no DNS). Returns (host, port, path+query)."""
    if not isinstance(url, str) or len(url) > 500 or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise BlockedDestination("The endpoint must be a plain https:// URL.")
    try:
        parts = urlsplit(url)
        port = parts.port or 443
    except ValueError as exc:
        raise BlockedDestination("The endpoint URL is malformed.") from exc
    if parts.scheme != "https":
        raise BlockedDestination("Webhook endpoints must use https://.")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise BlockedDestination("Webhook endpoints may not embed credentials.")
    if parts.fragment:
        raise BlockedDestination("Webhook endpoints may not contain a fragment.")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise BlockedDestination("The endpoint needs a hostname.")
    if port not in ALLOWED_PORTS:
        raise BlockedDestination("Webhook endpoints must listen on port 443 or 8443.")
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        raise BlockedDestination("Webhook endpoints may not point at local or internal hosts.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        try:
            host.encode("idna")
        except UnicodeError as exc:
            raise BlockedDestination("The endpoint hostname is not valid.") from exc
        if "." not in host or host.replace(".", "").isdigit() or host.startswith("0x"):
            raise BlockedDestination("The endpoint needs a public, fully qualified hostname.") from None
    else:
        if not is_public_ip(literal):
            raise BlockedDestination("Webhook endpoints may not point at private or reserved addresses.")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return host, port, path


async def resolve_host(host: str, port: int) -> list[str]:
    """DNS resolution. A module-level seam so tests can substitute a deterministic resolver."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(info[4][0] for info in infos))


async def vet(url: str) -> Target:
    """Full check including DNS. Raises :class:`BlockedDestination`."""
    host, port, path = parse_url(url)
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            async with asyncio.timeout(CONNECT_TIMEOUT):
                addresses = await resolve_host(host, port)
        except (OSError, TimeoutError) as exc:
            raise BlockedDestination("The endpoint hostname could not be resolved.") from exc
    if not addresses:
        raise BlockedDestination("The endpoint hostname could not be resolved.")
    if not all(is_public_ip(a) for a in addresses):
        raise BlockedDestination("The endpoint resolves to a private or reserved address.")
    return Target(host, port, path, addresses[0])


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        follow_redirects=False, trust_env=False, verify=True, http2=False,
        timeout=httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT), limits=httpx.Limits(max_connections=1))


async def post(url: str, body: bytes, headers: dict[str, str]) -> Result:
    started = time.perf_counter()

    def done(ok: bool, outcome: str, status: int | None, error: str | None, ip: str | None) -> Result:
        return Result(ok, outcome, status, error, int((time.perf_counter() - started) * 1000), ip)

    try:
        target = await vet(url)
    except BlockedDestination as exc:
        return done(False, "blocked", None, str(exc), None)
    literal = f"[{target.ip}]" if ":" in target.ip else target.ip
    pinned = f"https://{literal}:{target.port}{target.path}"
    host_header = target.host if target.port == 443 else f"{target.host}:{target.port}"
    try:
        async with asyncio.timeout(TOTAL_TIMEOUT), _client() as client, client.stream(
                "POST", pinned, content=body, headers={**headers, "Host": host_header},
                extensions={"sni_hostname": target.host}) as response:
            received = 0
            async for chunk in response.aiter_bytes():
                received += len(chunk)
                if received > MAX_RESPONSE_BYTES:
                    break  # we only need the status; never buffer what a hostile endpoint sends
            status = response.status_code
    except TimeoutError:
        return done(False, "timeout", None, "The endpoint did not answer in time.", target.ip)
    except httpx.TimeoutException:
        return done(False, "timeout", None, "The endpoint did not answer in time.", target.ip)
    except httpx.HTTPError as exc:
        return done(False, "network_error", None, type(exc).__name__, target.ip)
    if 200 <= status < 300:
        return done(True, "delivered", status, None, target.ip)
    if 300 <= status < 400:
        return done(False, "http_error", status, "Redirects are not followed.", target.ip)
    return done(False, "http_error", status, f"The endpoint answered HTTP {status}.", target.ip)
