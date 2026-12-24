"""The two allow-lists that define what automation can see and do.

* **Events** — what can trigger a workflow or be delivered to a plugin. Any outbox event type
  may be used by name; the ones listed here are documented (title, payload fields) so the
  builder UI and the drafter can reason about them.
* **Actions** — the complete set of things a workflow step can do. Each has a strict
  parameter schema, declared outputs, the permission the workflow owner must still hold when
  the step runs, and the event types it can emit (used for cross-workflow loop detection).

There is deliberately no action that approves, posts to the ledger, pays, changes bank
details, edits master data or touches permissions. ``propose_journal`` creates a *proposal*
that waits for a human; ``create_capture_draft`` creates a *draft* a human reviews. An
unsafe workflow is not merely rejected — it cannot be expressed.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from koshai.core.money import MAX_MINOR
from koshai.core.permissions import PERMISSIONS
from koshai.modules.platform import expr

MAX_EVENT_DEPTH = 8  # mirrors CHECK (depth <= 8) on the events table
SCHEDULE_TRIGGER = "schedule"
SCHEDULE_EVENT = "platform.schedule_fired"  # internal carrier for schedule triggers
RUN_FAILED_EVENT = "platform.workflow_run_failed"
QUARANTINE_EVENT = "trust.connectors_quarantined"

EVENT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,30}(\.[a-z][a-z0-9_]{0,40}){1,3}$")

# ---------------------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EventSpec:
    type: str
    title: str
    phrase: str  # completes "When ..." in the plain-English rendering
    module: str
    payload: dict[str, tuple[str, str]] = field(default_factory=dict)  # field -> (type, description)
    amount_field: str | None = None
    noun: str | None = None  # "journal entry" — used by the rendering: "a journal entry above ₹x"
    verb: str | None = None  # "is posted"


def _e(type_: str, title: str, phrase: str, module: str, payload: dict[str, tuple[str, str]] | None = None, *,
       amount_field: str | None = None, noun: str | None = None, verb: str | None = None) -> EventSpec:
    return EventSpec(type_, title, phrase, module, payload or {}, amount_field, noun, verb)


_ID = ("uuid", "Identifier")
_WF = {"workflow_id": ("uuid", "Workflow that produced this event"), "run_id": ("uuid", "Workflow run")}

EVENTS: dict[str, EventSpec] = {e.type: e for e in [
    _e("ledger.entry_posted", "Journal entry posted", "a journal entry is posted", "ledger", {
        "entry_id": ("uuid", "The posted journal entry"),
        "seq": ("integer", "Position in the ledger hash chain"),
        "total_minor": ("integer", "Entry total in paise"),
        "entry_type": ("string", "standard | opening | adjustment | closing | payroll | accrual | ..."),
        "entry_date": ("date", "Accounting date"),
        "source_type": ("string", "What produced it: bill, invoice, manual, payroll_run, ..."),
        "source_id": ("uuid", "Identifier of the source record"),
    }, amount_field="total_minor", noun="journal entry", verb="is posted"),
    _e("approval.submitted", "Approval requested", "an approval is requested", "approvals", {
        "request_id": ("uuid", "The approval request"),
        "subject_type": ("string", "What needs approval: journal, bill, payroll_run, ..."),
        "subject_id": ("uuid", "Identifier of the subject"),
        "amount_minor": ("integer", "Amount awaiting approval, in paise"),
    }, amount_field="amount_minor", noun="approval request", verb="is submitted"),
    _e("approval.approved", "Approval granted", "an approval request is approved", "approvals", {
        "request_id": ("uuid", "The approval request"),
        "subject_type": ("string", "What was approved"),
        "subject_id": ("uuid", "Identifier of the subject"),
    }, noun="approval request", verb="is approved"),
    _e("approval.rejected", "Approval rejected", "an approval request is rejected", "approvals", {
        "request_id": ("uuid", "The approval request"),
        "subject_type": ("string", "What was rejected"),
        "subject_id": ("uuid", "Identifier of the subject"),
    }, noun="approval request", verb="is rejected"),
    # --- emitted by this module ------------------------------------------------------------
    _e("platform.notification_sent", "Workflow sent a notification", "a workflow sends a notification", "platform",
       {**_WF, "step_id": ("string", "Step"), "recipients": ("integer", "People notified")}),
    _e("platform.email_sent", "Workflow sent an email", "a workflow sends an email", "platform",
       {**_WF, "step_id": ("string", "Step"), "recipients": ("integer", "Members emailed")}),
    _e("platform.tag_added", "Workflow tagged a record", "a workflow tags a record", "platform",
       {**_WF, "subject_type": ("string", "Kind of record"), "subject_id": ("string", "Record identifier"),
        "tag": ("string", "The tag")}),
    _e("platform.metadata_set", "Workflow set metadata", "a workflow sets metadata on a record", "platform",
       {**_WF, "subject_type": ("string", "Kind of record"), "subject_id": ("string", "Record identifier"),
        "key": ("string", "Metadata key")}),
    _e("platform.approval_reminder_sent", "Approval reminder sent", "a workflow reminds approvers", "platform",
       {**_WF, "request_id": ("uuid", "The approval request"), "recipients": ("integer", "Approvers reminded")}),
    _e("platform.proposal_parked", "Journal proposal awaiting confirmation",
       "a workflow's journal proposal is waiting for confirmation", "platform",
       {**_WF, "proposal_id": _ID, "amount_minor": ("integer", "Proposed total in paise")},
       amount_field="amount_minor", noun="workflow journal proposal", verb="is waiting for confirmation"),
    _e("platform.proposal_confirmed", "Journal proposal confirmed", "a person confirms a workflow's journal proposal",
       "platform", {"proposal_id": _ID, "approval_request_id": ("uuid", "The approval request it became"),
                    "amount_minor": ("integer", "Total in paise")}, amount_field="amount_minor"),
    _e("platform.proposal_declined", "Journal proposal declined", "a person declines a workflow's journal proposal",
       "platform", {"proposal_id": _ID}),
    _e(RUN_FAILED_EVENT, "Workflow run failed", "a workflow run fails or times out", "platform",
       {**_WF, "status": ("string", "failed | timed_out"), "error_code": ("string", "Stable reason code")}),
    _e("platform.plugin_suspended", "Plugin suspended", "a plugin is suspended", "platform",
       {"plugin_id": _ID, "reason": ("string", "manual | delivery_failures | connectors_quarantined")}),
    # --- well-known events of other modules (usable by name whether or not they are listed) --
    _e("capture.draft_created", "Capture draft created", "a capture draft is created", "capture",
       {"draft_id": _ID, "source": ("string", "voice | text | document | email | sync")}),
    _e("payroll.run_posted", "Payroll run posted", "a payroll run is posted", "payroll",
       {"run_id": _ID, "journal_entry_id": ("uuid", "Ledger entry")}),
    _e("payroll.run_paid", "Payroll run paid", "a payroll run is marked paid", "payroll",
       {"run_id": _ID, "net_minor": ("integer", "Net pay in paise")}, amount_field="net_minor"),
    _e("card.expense_posted", "Card expense posted", "a card expense is posted", "commerce",
       {"transaction_id": _ID, "card_id": _ID}),
    _e("card.limit_alert", "Card limit alert", "a card nears its limit", "commerce", {"alert_id": _ID, "card_id": _ID}),
    _e("card.anomaly", "Card anomaly", "an unusual card transaction is detected", "commerce",
       {"alert_id": _ID, "card_id": _ID}),
    _e("org.member_joined", "Member joined", "a member joins the workspace", "org",
       {"user_id": _ID, "role": ("string", "Role key")}),
]}

# Which read permission a plugin needs before an event type may be delivered to it. Event
# families that are not listed are never delivered to plugins (security and membership
# administration in particular).
_PLUGIN_EVENT_SCOPES: dict[str, str] = {
    "ledger": "ledger.read", "accounting": "ledger.read",
    "approval": "approvals.read",
    "capture": "capture.read",
    "bill": "commerce.read", "invoice": "commerce.read", "vendor": "commerce.read", "customer": "commerce.read",
    "payment": "commerce.read", "card": "commerce.read", "commerce": "commerce.read", "po": "commerce.read",
    "payroll": "payroll.read",
    "platform": "platform.workflows.read",
    "statutory": "payroll.read",
    "audit": "audit.read",
    "mail": "mail.read",
    "connectors": "connectors.read",
}
_PLUGIN_INTERNAL_EVENTS = frozenset({SCHEDULE_EVENT})


def plugin_scope_for_event(event_type: str) -> str | None:
    """The scope a plugin must hold to receive ``event_type``; ``None`` = never deliverable."""
    if event_type in _PLUGIN_INTERNAL_EVENTS:
        return None
    scope = _PLUGIN_EVENT_SCOPES.get(event_type.split(".", 1)[0])
    return scope if scope in PERMISSIONS else None


# Scopes a plugin may be granted. Read access (never the security console) plus the single
# human-reviewed write path. A plugin key that could create bills or decide approvals would be
# automation that posts — in a solo workspace the approval engine self-approves its maker.
# Decrypted identifiers (PAN, Aadhaar-linked data, bank accounts) never leave through a plugin.
PLUGIN_NEVER_READ = frozenset({"payroll.pii.read"})
PLUGIN_GRANTABLE_SCOPES: frozenset[str] = frozenset(
    {p for p in PERMISSIONS if p.endswith(".read") and not p.startswith("trust.") and p not in PLUGIN_NEVER_READ}
    | {"capture.create", "ledger.export"}
) & frozenset(PERMISSIONS)
PLUGIN_FORBIDDEN_PREFIXES = ("trust.", "org.members", "org.roles")


# ---------------------------------------------------------------------------------------
# Parameter building blocks
# ---------------------------------------------------------------------------------------


def _check_template(value: str) -> str:
    try:
        expr.parse_template(value)
    except expr.ExprError as exc:
        raise ValueError(str(exc)) from exc
    return value


def _check_plain(value: str) -> str:
    if "{{" in value or "}}" in value:
        raise ValueError("templates are not allowed in this field")
    return value


def _check_expr(value: str) -> str:
    try:
        expr.parse(value)
    except expr.ExprError as exc:
        raise ValueError(str(exc)) from exc
    return value


def _check_single_slot(value: str) -> str:
    try:
        template = expr.parse_template(value)
    except expr.ExprError as exc:
        raise ValueError(str(exc)) from exc
    if not template.is_single_slot:
        raise ValueError("must be a literal value or exactly one {{ path }}")
    return value


TemplateText = Annotated[str, AfterValidator(_check_template)]
PlainText = Annotated[str, AfterValidator(_check_plain)]
Condition = Annotated[str, Field(min_length=1, max_length=expr.MAX_SOURCE_CHARS), AfterValidator(_check_expr)]
SlotRef = Annotated[str, Field(min_length=5, max_length=200), AfterValidator(_check_single_slot)]
Ident = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=False)


class Recipient(_Params):
    """Who hears about it. Only ever people inside the workspace."""

    type: Literal["owner", "user", "role", "permission"]
    ref: Annotated[str, Field(max_length=80)] | None = None

    @model_validator(mode="after")
    def _shape(self) -> Recipient:
        if self.type == "owner":
            if self.ref is not None:
                raise ValueError("'owner' takes no ref")
        elif not self.ref:
            raise ValueError(f"'{self.type}' needs a ref")
        elif self.type == "user":
            try:
                uuid.UUID(self.ref)
            except ValueError as exc:
                raise ValueError("user ref must be a member's id") from exc
        elif self.type == "role":
            if not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", self.ref):
                raise ValueError("role ref must be a role key such as 'finance_manager'")
        elif self.ref not in PERMISSIONS:
            raise ValueError("permission ref must be a permission from the catalogue")
        return self


Recipients = Annotated[list[Recipient], Field(min_length=1, max_length=5)]


class NotifyParams(_Params):
    to: Recipients
    title: Annotated[TemplateText, Field(min_length=1, max_length=140)]
    body: Annotated[TemplateText, Field(max_length=1000)] | None = None
    severity: Literal["info", "success", "warning", "critical"] = "info"
    link: Annotated[TemplateText, Field(max_length=200, pattern=r"^/")] | None = None  # in-app path only


class EmailParams(_Params):
    to: Recipients
    subject: Annotated[TemplateText, Field(min_length=1, max_length=150)]
    body: Annotated[TemplateText, Field(min_length=1, max_length=4000)]


WebhookScalar = Annotated[int, Field(ge=-MAX_MINOR, le=MAX_MINOR)] | bool | Annotated[TemplateText, Field(max_length=200)]


class WebhookParams(_Params):
    plugin_id: uuid.UUID
    data: Annotated[dict[Ident, WebhookScalar], Field(max_length=20)] = Field(default_factory=dict)

    model_config = ConfigDict(extra="forbid", strict=False)  # plugin_id arrives as a JSON string


class CaptureDraftParams(_Params):
    text: Annotated[TemplateText, Field(min_length=1, max_length=4000)]


Amount = Annotated[int, Field(gt=0, le=MAX_MINOR)] | SlotRef


class JournalLineParams(_Params):
    account: Annotated[PlainText, Field(pattern=r"^[A-Za-z0-9_\-]{1,60}$",
                                        description="Account system_key or code")]
    debit_minor: Amount | None = None
    credit_minor: Amount | None = None
    memo: Annotated[TemplateText, Field(max_length=200)] | None = None

    @model_validator(mode="after")
    def _one_side(self) -> JournalLineParams:
        if (self.debit_minor is None) == (self.credit_minor is None):
            raise ValueError("each line carries either debit_minor or credit_minor")
        return self


class ProposeJournalParams(_Params):
    narration: Annotated[TemplateText, Field(min_length=1, max_length=300)]
    lines: Annotated[list[JournalLineParams], Field(min_length=2, max_length=20)]
    entry_date: Literal["today"] | SlotRef = "today"

    @model_validator(mode="after")
    def _literal_lines_balance(self) -> ProposeJournalParams:
        amounts = [(line.debit_minor, line.credit_minor) for line in self.lines]
        if all(isinstance(d if d is not None else c, int) for d, c in amounts):
            debit = sum(d for d, _ in amounts if isinstance(d, int))
            credit = sum(c for _, c in amounts if isinstance(c, int))
            if debit != credit:
                raise ValueError(f"the proposed entry does not balance: debits {debit} ≠ credits {credit} (paise)")
        return self


class ApprovalReminderParams(_Params):
    request_id: SlotRef
    message: Annotated[TemplateText, Field(max_length=300)] | None = None


_SUBJECT_ID = Annotated[TemplateText, Field(min_length=1, max_length=100)]
_TAG = Annotated[PlainText, Field(pattern=r"^[a-z0-9][a-z0-9_\-:]{0,39}$")]


class AddTagParams(_Params):
    subject_type: Ident
    subject_id: _SUBJECT_ID
    tag: _TAG


class SetMetadataParams(_Params):
    subject_type: Ident
    subject_id: _SUBJECT_ID
    key: Ident
    value: Annotated[int, Field(ge=-MAX_MINOR, le=MAX_MINOR)] | bool | Annotated[TemplateText, Field(max_length=500)]


MAX_DELAY_SECONDS = 72 * 3600


class DelayParams(_Params):
    seconds: Annotated[int, Field(ge=1, le=MAX_DELAY_SECONDS)]


class BranchParams(_Params):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=False)

    condition: Condition = Field(alias="if")


# ---------------------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ActionSpec:
    name: str
    title: str
    description: str
    params: type[BaseModel]
    outputs: dict[str, str]
    permission: str  # the workflow owner must hold this when the step runs
    emits: tuple[str, ...] = ()  # event types the step itself can put on the bus
    human_gated_emits: tuple[str, ...] = ()  # what may follow only after a person decides


ACTIONS: dict[str, ActionSpec] = {a.name: a for a in [
    ActionSpec(
        "notify", "Notify", "Send an in-app notification to members of this workspace.",
        NotifyParams, {"recipients": "Number of people notified"},
        "platform.workflows.manage", emits=("platform.notification_sent",)),
    ActionSpec(
        "email", "Email members", "Email active members of this workspace. External addresses are not possible.",
        EmailParams, {"recipients": "Number of members emailed"},
        "platform.workflows.manage", emits=("platform.email_sent",)),
    ActionSpec(
        "webhook", "Call a plugin", "Queue a signed POST to an installed plugin's registered endpoint.",
        WebhookParams, {"delivery_id": "Webhook delivery identifier"},
        "platform.plugins.manage"),
    ActionSpec(
        "create_capture_draft", "Create a capture draft",
        "Hand text to capture, which turns it into a draft that a person reviews before anything is posted.",
        CaptureDraftParams, {"draft_id": "Capture draft identifier", "status": "Draft status"},
        "capture.create", emits=("capture.draft_created",)),
    ActionSpec(
        "propose_journal", "Propose a journal",
        "Create a journal proposal. It always waits for a person: an approver in a team, or the owner's explicit "
        "confirmation in a solo workspace. It is never posted by the workflow.",
        ProposeJournalParams,
        {"proposal_id": "Proposal identifier", "status": "awaiting_confirmation | pending_approval",
         "approval_request_id": "Approval request (team workspaces)", "amount_minor": "Proposed total in paise"},
        "ledger.journal.create", emits=("approval.submitted", "platform.proposal_parked"),
        human_gated_emits=("approval.approved", "approval.rejected", "ledger.entry_posted",
                           "platform.proposal_confirmed", "platform.proposal_declined")),
    ActionSpec(
        "request_approval_reminder", "Remind approvers",
        "Nudge the people a pending approval request is waiting on. Does nothing if it is already decided.",
        ApprovalReminderParams, {"reminded": "Number of approvers reminded", "status": "Request status"},
        "approvals.read", emits=("platform.approval_reminder_sent",)),
    ActionSpec(
        "add_tag", "Add a tag", "Attach a tag to a record in the platform annotation overlay.",
        AddTagParams, {"annotation_id": "Annotation identifier"},
        "platform.workflows.manage", emits=("platform.tag_added",)),
    ActionSpec(
        "set_metadata", "Set metadata", "Attach a key/value note to a record in the platform annotation overlay.",
        SetMetadataParams, {"annotation_id": "Annotation identifier"},
        "platform.workflows.manage", emits=("platform.metadata_set",)),
    ActionSpec(
        "delay", "Wait", "Pause the run for a bounded time (at most 72 hours).",
        DelayParams, {"waited_seconds": "How long the run paused"},
        "platform.workflows.manage"),
    ActionSpec(
        "branch", "Branch", "Evaluate a condition; later steps use `when: steps.<id>.output.result == true`.",
        BranchParams, {"result": "true or false"},
        "platform.workflows.manage"),
]}

UNSAFE_ACTION_MESSAGE = (
    "Workflows can notify, draft and propose. They cannot approve, post to the ledger, pay, change bank "
    "details, edit master data or change permissions — those always need a person."
)


def action_catalogue() -> list[dict[str, Any]]:
    return [{
        "name": a.name, "title": a.title, "description": a.description,
        "params_schema": a.params.model_json_schema(by_alias=True),
        "outputs": a.outputs, "required_permission": a.permission,
        "emits": list(a.emits), "human_gated_emits": list(a.human_gated_emits),
    } for a in ACTIONS.values()]


def event_entry(spec: EventSpec, *, observed: bool = False) -> dict[str, Any]:
    return {
        "type": spec.type, "title": spec.title, "description": f"When {spec.phrase}.", "module": spec.module,
        "payload": [{"field": name, "type": typ, "description": text} for name, (typ, text) in spec.payload.items()],
        "amount_field": spec.amount_field, "documented": True, "observed": observed,
        "plugin_scope": plugin_scope_for_event(spec.type),
    }
