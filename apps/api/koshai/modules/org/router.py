"""Org module: workspace, legal entities, org tree, positions, members, invitations, roles,
notifications and the statutory-rules browser. Mounted under ``/api/v1``."""

from __future__ import annotations

from fastapi import APIRouter

from koshai.modules.org import (
    entities,
    invitations,
    members,
    notifications,
    positions,
    roles,
    statutory,
    structure,
    workspace,
)

router = APIRouter()
for _part in (workspace, entities, structure, positions, members, invitations, roles, notifications, statutory):
    router.include_router(_part.router)
