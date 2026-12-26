"""Platform API: catalogue, workflows, runs, proposals, plugins, webhook deliveries, the
workflow drafter and the MCP endpoint. Static paths are declared before ``{id}`` paths."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal, container, org_principal, require, require_any, tenant_tx
from koshai.core.errors import Unauthenticated
from koshai.modules.platform import catalogue, cowork, drafter, mcp, plugins, workflows

router = APIRouter(tags=["platform"])

READ = "platform.workflows.read"
MANAGE = "platform.workflows.manage"
PLUGINS = "platform.plugins.manage"
Limit = Annotated[int, Query(ge=1, le=200)]
Offset = Annotated[int, Query(ge=0)]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkflowIn(_In):
    name: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    definition: dict[str, Any]
    source: Literal["manual", "drafter"] = "manual"
    source_text: str | None = Field(default=None, max_length=2000)


class WorkflowPatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=1000)
    definition: dict[str, Any] | None = None


class DefinitionIn(_In):
    definition: dict[str, Any]


class DryRunIn(_In):
    definition: dict[str, Any] | None = None  # omitted on /workflows/{id}/dry-run = the current version
    event_id: int | None = Field(default=None, ge=1)
    sample: dict[str, Any] | None = None


class ReasonIn(_In):
    reason: str | None = Field(default=None, max_length=300)


class DeclineIn(_In):
    reason: str = Field(default="Declined", min_length=1, max_length=500)


class DraftIn(_In):
    text: str = Field(min_length=1, max_length=drafter.MAX_TEXT_CHARS)


class PluginInstallIn(_In):
    manifest: plugins.Manifest
    confirm_scopes: list[str] | None = Field(default=None, max_length=30)


class SuspendIn(_In):
    reason: str = Field(default="Suspended by an administrator", min_length=1, max_length=300)


# ---------------------------------------------------------------------------------------
# Catalogue and drafts
# ---------------------------------------------------------------------------------------


@router.get("/platform/catalogue")
async def get_catalogue(p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return {"events": await workflows.event_catalogue(tx), "actions": catalogue.action_catalogue(),
            "unsafe_actions": catalogue.UNSAFE_ACTION_MESSAGE}


@router.get("/platform/catalogue/events")
async def get_event_catalogue(p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    items = await workflows.event_catalogue(tx)
    return {"items": items, "total": len(items)}


@router.get("/platform/catalogue/actions")
async def get_action_catalogue(p: Principal = Depends(require(READ))) -> dict[str, Any]:
    items = catalogue.action_catalogue()
    return {"items": items, "total": len(items)}


@router.post("/platform/drafts")
async def draft_workflow(body: DraftIn, p: Principal = Depends(require(MANAGE)), tx: Tx = Depends(tenant_tx, scope="function"),
                         c: Container = Depends(container)) -> dict[str, Any]:
    """Sentence → workflow draft for review. Never saved, never enabled."""
    return await drafter.draft_workflow(c, tx, p, body.text)


# ---------------------------------------------------------------------------------------
# Workflows
# ---------------------------------------------------------------------------------------


@router.get("/platform/workflows")
async def list_workflows(status: Literal["draft", "enabled", "disabled", "archived"] | None = None,
                         limit: Limit = 50, offset: Offset = 0,
                         p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.list_(tx, status=status, limit=limit, offset=offset)


@router.post("/platform/workflows", status_code=201)
async def create_workflow(body: WorkflowIn, p: Principal = Depends(require(MANAGE)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.create(tx, p, name=body.name, description=body.description, raw=body.definition,
                                  source=body.source, source_text=body.source_text)


@router.post("/platform/workflows/validate")
async def validate_workflow(body: DefinitionIn, p: Principal = Depends(require(READ)),
                            tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.validate(tx, p, body.definition)


@router.post("/platform/workflows/dry-run")
async def dry_run_definition(body: DryRunIn, p: Principal = Depends(require(READ)),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.dry_run(tx, p, body.definition or {}, event_id=body.event_id, sample=body.sample)


@router.get("/platform/workflows/{workflow_id}")
async def get_workflow(workflow_id: uuid.UUID, p: Principal = Depends(require(READ)),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.get(tx, p, workflow_id)


@router.patch("/platform/workflows/{workflow_id}")
async def update_workflow(workflow_id: uuid.UUID, body: WorkflowPatch, p: Principal = Depends(require(MANAGE)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.update(tx, p, workflow_id, name=body.name, description=body.description, raw=body.definition)


@router.get("/platform/workflows/{workflow_id}/versions")
async def list_versions(workflow_id: uuid.UUID, p: Principal = Depends(require(READ)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.versions(tx, workflow_id)


@router.get("/platform/workflows/{workflow_id}/versions/{number}")
async def get_version(workflow_id: uuid.UUID, number: Annotated[int, Path(ge=1, le=100000)],
                      p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.get_version(tx, workflow_id, number)


@router.post("/platform/workflows/{workflow_id}/dry-run")
async def dry_run_workflow(workflow_id: uuid.UUID, body: DryRunIn | None = None, p: Principal = Depends(require(READ)),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    body = body or DryRunIn()
    current = await workflows.get(tx, p, workflow_id)
    return await workflows.dry_run(tx, p, body.definition or current["definition"], event_id=body.event_id,
                                   sample=body.sample, owner_id=current["owner_user_id"])


@router.post("/platform/workflows/{workflow_id}/enable")
async def enable_workflow(workflow_id: uuid.UUID, p: Principal = Depends(require(MANAGE, step_up=True)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.enable(tx, p, workflow_id)


@router.post("/platform/workflows/{workflow_id}/disable")
async def disable_workflow(workflow_id: uuid.UUID, body: ReasonIn | None = None,
                           p: Principal = Depends(require(MANAGE, allow_frozen=True)),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.set_status(tx, p, workflow_id, "disabled", body.reason if body else None)


@router.post("/platform/workflows/{workflow_id}/archive")
async def archive_workflow(workflow_id: uuid.UUID, body: ReasonIn | None = None, p: Principal = Depends(require(MANAGE)),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.set_status(tx, p, workflow_id, "archived", body.reason if body else None)


@router.get("/platform/workflows/{workflow_id}/runs")
async def list_workflow_runs(workflow_id: uuid.UUID, status: str | None = Query(default=None, max_length=40),
                             limit: Limit = 50, offset: Offset = 0, p: Principal = Depends(require(READ)),
                             tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.list_runs(tx, workflow_id=workflow_id, status=status, limit=limit, offset=offset)


# ---------------------------------------------------------------------------------------
# Runs, proposals, annotations
# ---------------------------------------------------------------------------------------


@router.get("/platform/runs")
async def list_runs(workflow_id: uuid.UUID | None = None, status: str | None = Query(default=None, max_length=40),
                    limit: Limit = 50, offset: Offset = 0, p: Principal = Depends(require(READ)),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.list_runs(tx, workflow_id=workflow_id, status=status, limit=limit, offset=offset)


@router.get("/platform/runs/{run_id}")
async def get_run(run_id: uuid.UUID, p: Principal = Depends(require(READ)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.get_run(tx, run_id)


@router.post("/platform/runs/{run_id}/retry")
async def retry_run(run_id: uuid.UUID, p: Principal = Depends(require(MANAGE)),
                    tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.retry_run(tx, p, run_id)


@router.get("/platform/proposals")
async def list_proposals(status: Literal["awaiting_confirmation", "submitted", "declined"] | None = None,
                         limit: Limit = 50, offset: Offset = 0, p: Principal = Depends(require(READ)),
                         tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.list_proposals(tx, status=status, limit=limit, offset=offset)


@router.post("/platform/proposals/{proposal_id}/confirm")
async def confirm_proposal(proposal_id: uuid.UUID, p: Principal = Depends(require(READ, "ledger.journal.create")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    """The person adopts the proposal; it then follows the normal approval path."""
    return await workflows.confirm_proposal(tx, p, proposal_id)


@router.post("/platform/proposals/{proposal_id}/decline")
async def decline_proposal(proposal_id: uuid.UUID, body: DeclineIn | None = None,
                           p: Principal = Depends(require(READ, "ledger.journal.create")),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.decline_proposal(tx, p, proposal_id, (body or DeclineIn()).reason)


@router.get("/platform/annotations")
async def list_annotations(subject_type: str | None = Query(default=None, max_length=40),
                           subject_id: str | None = Query(default=None, max_length=100),
                           limit: Limit = 50, offset: Offset = 0, p: Principal = Depends(require(READ)),
                           tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await workflows.list_annotations(tx, subject_type=subject_type, subject_id=subject_id, limit=limit,
                                            offset=offset)


# ---------------------------------------------------------------------------------------
# Plugins and deliveries
# ---------------------------------------------------------------------------------------


@router.get("/platform/plugins")
async def list_plugins(p: Principal = Depends(require(PLUGINS)), tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await plugins.list_plugins(tx)


@router.post("/platform/plugins/check")
async def check_manifest(body: PluginInstallIn, p: Principal = Depends(require(PLUGINS))) -> dict[str, Any]:
    """The consent summary shown before installing. Changes nothing."""
    return plugins.check_manifest(body.manifest)


@router.post("/platform/plugins", status_code=201)
async def install_plugin(body: PluginInstallIn, p: Principal = Depends(require(PLUGINS, step_up=True)),
                         c: Container = Depends(container)) -> dict[str, Any]:
    return await plugins.install(c, p, body.manifest, body.confirm_scopes)


@router.get("/platform/plugins/{plugin_id}")
async def get_plugin(plugin_id: uuid.UUID, p: Principal = Depends(require(PLUGINS)),
                     tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await plugins.get_plugin(tx, plugin_id)


@router.post("/platform/plugins/{plugin_id}/suspend")
async def suspend_plugin(plugin_id: uuid.UUID, body: SuspendIn | None = None,
                         p: Principal = Depends(require(PLUGINS, allow_frozen=True)), tx: Tx = Depends(tenant_tx, scope="function"),
                         c: Container = Depends(container)) -> dict[str, Any]:
    return await plugins.suspend(c, tx, plugin_id, f"manual: {(body or SuspendIn()).reason}")


@router.post("/platform/plugins/{plugin_id}/resume")
async def resume_plugin(plugin_id: uuid.UUID, p: Principal = Depends(require(PLUGINS, step_up=True)),
                        c: Container = Depends(container)) -> dict[str, Any]:
    return await plugins.resume(c, p, plugin_id)


@router.post("/platform/plugins/{plugin_id}/rotate-secret")
async def rotate_secret(plugin_id: uuid.UUID, p: Principal = Depends(require(PLUGINS, step_up=True)),
                        tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> dict[str, Any]:
    return await plugins.rotate_secret(c, tx, plugin_id)


@router.delete("/platform/plugins/{plugin_id}", status_code=204)
async def uninstall_plugin(plugin_id: uuid.UUID, p: Principal = Depends(require(PLUGINS, step_up=True)),
                           tx: Tx = Depends(tenant_tx, scope="function"), c: Container = Depends(container)) -> Response:
    await plugins.uninstall(c, tx, plugin_id)
    return Response(status_code=204)


@router.post("/platform/plugins/{plugin_id}/test-delivery", status_code=201)
async def test_delivery(plugin_id: uuid.UUID, p: Principal = Depends(require(PLUGINS)),
                        tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await plugins.queue_test(tx, plugin_id)


@router.get("/platform/plugins/{plugin_id}/deliveries")
async def list_deliveries(plugin_id: uuid.UUID, status: Literal["pending", "delivered", "failed", "cancelled"] | None = None,
                          limit: Limit = 50, offset: Offset = 0, p: Principal = Depends(require(PLUGINS)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await plugins.list_deliveries(tx, plugin_id, status=status, limit=limit, offset=offset)


@router.get("/platform/deliveries/{delivery_id}")
async def get_delivery(delivery_id: uuid.UUID, p: Principal = Depends(require(PLUGINS)),
                       tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await plugins.get_delivery(tx, delivery_id)


@router.post("/platform/deliveries/{delivery_id}/replay", status_code=201)
async def replay_delivery(delivery_id: uuid.UUID, p: Principal = Depends(require(PLUGINS)),
                          tx: Tx = Depends(tenant_tx, scope="function")) -> dict[str, Any]:
    return await plugins.replay(tx, delivery_id)


# ---------------------------------------------------------------------------------------
# A person's own assistant in Sarvam Cowork. It comes in through /mcp below, with that person's key.
# ---------------------------------------------------------------------------------------

_MINE = cowork.SCOPES


class TeammatesIn(_In):
    allowed: bool


def _person(p: Principal) -> Principal:
    if p.session_id is None:
        raise Unauthenticated("A key cannot make or change keys.")
    return p


@router.get("/platform/assistant")
async def assistant_status(p: Principal = Depends(org_principal), c: Container = Depends(container)) -> dict[str, Any]:
    return await cowork.status(c, _person(p))


@router.post("/platform/assistant", status_code=201)
async def assistant_connect(p: Principal = Depends(require_any(*_MINE, step_up=True)), c: Container = Depends(container)) -> dict[str, Any]:
    """The key is in this reply and nowhere else."""
    return await cowork.connect(c, _person(p))


@router.delete("/platform/assistant", status_code=204)
async def assistant_disconnect(p: Principal = Depends(org_principal), c: Container = Depends(container)) -> None:
    await cowork.disconnect(c, _person(p))


@router.put("/platform/assistant/teammates")
async def assistant_teammates(body: TeammatesIn, p: Principal = Depends(require("trust.manage", step_up=True)),
                              c: Container = Depends(container)) -> dict[str, Any]:
    await cowork.allow_teammates(c, _person(p), body.allowed)
    return await cowork.status(c, p)


# ---------------------------------------------------------------------------------------
# MCP (JSON-RPC 2.0). API keys only; exempt from the browser Origin check in main.py.
# ---------------------------------------------------------------------------------------


@router.post("/mcp")
async def mcp_endpoint(request: Request, c: Container = Depends(container)) -> Response:
    return await mcp.handle_http(c, request)
