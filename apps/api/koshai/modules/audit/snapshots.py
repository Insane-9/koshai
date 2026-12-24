"""Forensic database snapshots.

During an incident the first thing to preserve is the database as it is right now. A
``SnapshotProvider`` asks the platform for a point-in-time copy; the Neon implementation
creates a copy-on-write branch. It calls nothing unless credentials are configured
(``KOSHAI_NEON_API_KEY`` and ``KOSHAI_NEON_PROJECT_ID``, optional ``KOSHAI_NEON_PARENT_BRANCH_ID``),
and it never sends tenant names or data — only an opaque label.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

NEON_API = "https://console.neon.tech/api/v2"


@dataclass(frozen=True, slots=True)
class SnapshotResult:
    status: str  # 'created' | 'failed' | 'not_configured'
    reference: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)


class SnapshotProvider(Protocol):
    name: str

    async def create(self, *, label: str) -> SnapshotResult: ...


class NeonBranchProvider:
    name = "neon"

    def __init__(self, api_key: str | None = None, project_id: str | None = None,
                 parent_branch_id: str | None = None, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._api_key = api_key if api_key is not None else os.environ.get("KOSHAI_NEON_API_KEY", "")
        self._project = project_id if project_id is not None else os.environ.get("KOSHAI_NEON_PROJECT_ID", "")
        self._parent = parent_branch_id if parent_branch_id is not None \
            else os.environ.get("KOSHAI_NEON_PARENT_BRANCH_ID", "")
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self._api_key and self._project)

    async def create(self, *, label: str) -> SnapshotResult:
        if not self.configured:
            return SnapshotResult("not_configured", detail={"reason": "no snapshot provider credentials are configured"})
        branch: dict[str, Any] = {"name": label}
        if self._parent:
            branch["parent_id"] = self._parent
        try:
            async with httpx.AsyncClient(timeout=20, transport=self._transport) as client:
                response = await client.post(
                    f"{NEON_API}/projects/{self._project}/branches", json={"branch": branch},
                    headers={"Authorization": f"Bearer {self._api_key}", "Accept": "application/json"})
        except httpx.HTTPError as exc:
            return SnapshotResult("failed", detail={"error": type(exc).__name__})
        if response.status_code >= 300:
            return SnapshotResult("failed", detail={"http_status": response.status_code})
        try:
            created = response.json().get("branch", {})
        except ValueError:
            created = {}
        return SnapshotResult("created", reference=created.get("id"), detail={"branch_name": created.get("name", label)})


@dataclass
class RecordingSnapshotProvider:
    """Test double: remembers what it was asked for and pretends it worked."""

    name: str = "recording"
    calls: list[str] = field(default_factory=list)

    async def create(self, *, label: str) -> SnapshotResult:
        self.calls.append(label)
        return SnapshotResult("created", reference=f"rec-{len(self.calls)}", detail={"branch_name": label})


_provider: SnapshotProvider | None = None


def get_provider() -> SnapshotProvider:
    return _provider if _provider is not None else NeonBranchProvider()


def set_provider(provider: SnapshotProvider | None) -> None:
    """Inject a provider (tests, or a different platform). ``None`` restores the default."""
    global _provider  # noqa: PLW0603 - deliberate process-wide seam
    _provider = provider
