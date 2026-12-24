"""Workflow definitions: the strict document model and everything that can be decided
about a workflow without running it.

    {
      "trigger": {"event": "ledger.entry_posted", "where": "event.payload.total_minor > 5000000"},
      "steps": [
        {"id": "tell", "action": "notify", "with": {"to": [{"type": "owner"}], "title": "Large entry"}},
        {"id": "wait", "action": "delay", "with": {"seconds": 3600}, "needs": ["tell"]}
      ],
      "limits": {"step_timeout_seconds": 20, "run_budget_seconds": 120, "max_attempts": 3}
    }

:func:`analyse` is the single validator. The API, the natural-language drafter and the
executor all go through it, so a document that reaches the executor has: unique step ids, an
acyclic graph whose every step is reachable from the trigger, references that resolve to
outputs that will exist when the step runs, allow-listed actions with valid parameters, and
expressions that parse.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from koshai.core.money import format_inr
from koshai.core.permissions import PERMISSIONS
from koshai.modules.platform import expr
from koshai.modules.platform.catalogue import (
    ACTIONS,
    EVENT_NAME,
    EVENTS,
    RUN_FAILED_EVENT,
    SCHEDULE_EVENT,
    SCHEDULE_TRIGGER,
    UNSAFE_ACTION_MESSAGE,
    Condition,
    EventSpec,
)

MAX_STEPS = 25
MAX_DEFINITION_BYTES = 32_000
StepId = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


class _Doc(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Schedule(_Doc):
    preset: Literal["daily", "weekly", "monthly"]
    time: Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$", description="HH:MM, India Standard Time")]
    weekday: Annotated[int, Field(ge=0, le=6, description="0 = Monday (weekly)")] | None = None
    day: Annotated[int, Field(ge=1, le=28, description="Day of month (monthly)")] | None = None

    @model_validator(mode="after")
    def _shape(self) -> Schedule:
        if (self.preset == "weekly") != (self.weekday is not None):
            raise ValueError("'weekday' is required for weekly schedules and only for them")
        if (self.preset == "monthly") != (self.day is not None):
            raise ValueError("'day' is required for monthly schedules and only for them")
        return self


class Trigger(_Doc):
    event: Annotated[str, Field(min_length=3, max_length=120)]
    where: Condition | None = None
    schedule: Schedule | None = None

    @model_validator(mode="after")
    def _shape(self) -> Trigger:
        if self.event == SCHEDULE_TRIGGER:
            if self.schedule is None:
                raise ValueError("a schedule trigger needs 'schedule'")
            if self.where is not None:
                raise ValueError("a schedule trigger takes no 'where'")
            return self
        if self.schedule is not None:
            raise ValueError("'schedule' is only valid with event 'schedule'")
        if self.event == SCHEDULE_EVENT:
            raise ValueError("use event 'schedule' for time-based workflows")
        if not EVENT_NAME.fullmatch(self.event):
            raise ValueError("event must be an event type such as 'ledger.entry_posted'")
        return self


class Step(_Doc):
    model_config = ConfigDict(extra="forbid", strict=True, populate_by_name=False)

    id: StepId
    action: Annotated[str, Field(min_length=1, max_length=60)]
    params: dict[str, Any] = Field(default_factory=dict, alias="with")
    needs: Annotated[list[StepId], Field(max_length=10)] = Field(default_factory=list)
    when: Condition | None = None


class Limits(_Doc):
    step_timeout_seconds: Annotated[int, Field(ge=1, le=30)] = 20
    run_budget_seconds: Annotated[int, Field(ge=5, le=300)] = 120
    max_attempts: Annotated[int, Field(ge=1, le=5)] = 3


class WorkflowDefinition(_Doc):
    trigger: Trigger
    steps: Annotated[list[Step], Field(min_length=1, max_length=MAX_STEPS)]
    limits: Limits = Field(default_factory=Limits)

    def step(self, step_id: str) -> Step:
        return next(s for s in self.steps if s.id == step_id)

    def canonical(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


@dataclass(frozen=True, slots=True)
class Problem:
    code: str
    message: str
    step: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "step": self.step}


class DefinitionError(ValueError):
    def __init__(self, problems: list[Problem]) -> None:
        super().__init__("; ".join(p.message for p in problems[:5]))
        self.problems = problems

    @property
    def codes(self) -> set[str]:
        return {p.code for p in self.problems}


@dataclass(slots=True)
class Analysis:
    definition: WorkflowDefinition
    order: list[str]  # a topological order, stable with respect to the document
    params: dict[str, BaseModel]  # validated parameters per step
    ancestors: dict[str, set[str]]
    emits: set[str]
    human_gated_emits: set[str]
    permissions: set[str]
    warnings: list[str] = field(default_factory=list)

    @property
    def trigger_event(self) -> str:
        return self.definition.trigger.event

    @property
    def bus_event(self) -> str:
        """The outbox event type that actually starts this workflow."""
        return SCHEDULE_EVENT if self.trigger_event == SCHEDULE_TRIGGER else self.trigger_event


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []


def step_references(step: Step, params: BaseModel | None) -> list[tuple[str, ...]]:
    """Every path a step reads: its ``when``, its templates and (for ``branch``) its condition."""
    refs: list[tuple[str, ...]] = []
    if step.when:
        refs += expr.paths(expr.parse(step.when))
    dumped = params.model_dump(mode="json", by_alias=True) if params is not None else {}
    if step.action == "branch" and isinstance(dumped.get("if"), str):
        refs += expr.paths(expr.parse(dumped.pop("if")))
    for text in _strings(dumped):
        if expr.has_slots(text):
            refs += [slot.path for slot in expr.parse_template(text).slots]
    return refs


def _pydantic_problems(exc: ValidationError, step: str | None = None, prefix: str = "") -> list[Problem]:
    out = []
    for err in exc.errors()[:20]:
        where = ".".join(str(x) for x in err["loc"])
        out.append(Problem("invalid", f"{prefix}{where}: {err['msg']}" if where else f"{prefix}{err['msg']}", step))
    return out


def _topological(steps: list[Step]) -> tuple[list[str], list[str]]:
    """Kahn's algorithm. Returns (order, leftover) — leftover is non-empty iff there is a cycle."""
    remaining = {s.id: set(s.needs) for s in steps}
    order: list[str] = []
    while True:
        ready = [sid for sid, needs in remaining.items() if not needs]
        if not ready:
            break
        for sid in ready:
            order.append(sid)
            del remaining[sid]
        for needs in remaining.values():
            needs.difference_update(ready)
    return order, list(remaining)


def analyse(raw: Any) -> Analysis:
    """Validate a workflow document completely, or raise :class:`DefinitionError`."""
    if not isinstance(raw, dict):
        raise DefinitionError([Problem("invalid", "A workflow definition must be a JSON object.")])
    try:
        size = len(json.dumps(raw, default=str))
    except (TypeError, ValueError, RecursionError) as exc:
        raise DefinitionError([Problem("invalid", "The definition is not plain JSON.")]) from exc
    if size > MAX_DEFINITION_BYTES:
        raise DefinitionError([Problem("too_large", f"A definition is limited to {MAX_DEFINITION_BYTES} bytes.")])
    steps_raw = raw.get("steps")
    if isinstance(steps_raw, list) and len(steps_raw) > MAX_STEPS:
        raise DefinitionError([Problem("too_many_steps", f"A workflow is limited to {MAX_STEPS} steps.")])
    try:
        definition = WorkflowDefinition.model_validate(raw)
    except ValidationError as exc:
        raise DefinitionError(_pydantic_problems(exc)) from exc

    problems: list[Problem] = []
    warnings: list[str] = []
    ids = [s.id for s in definition.steps]
    for duplicate in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(Problem("duplicate_step", f"Step id '{duplicate}' is used more than once.", duplicate))
    known = set(ids)

    params: dict[str, BaseModel] = {}
    for step in definition.steps:
        spec = ACTIONS.get(step.action)
        if spec is None:
            problems.append(Problem("unknown_action",
                                    f"There is no action called '{step.action}'. {UNSAFE_ACTION_MESSAGE}", step.id))
            continue
        try:
            params[step.id] = spec.params.model_validate(step.params)
        except ValidationError as exc:
            problems += _pydantic_problems(exc, step.id, f"{step.id}.with.")
        for need in step.needs:
            if need == step.id:
                problems.append(Problem("cycle", f"Step '{step.id}' cannot need itself.", step.id))
            elif need not in known:
                problems.append(Problem("dangling_reference", f"Step '{step.id}' needs unknown step '{need}'.", step.id))
        if len(set(step.needs)) != len(step.needs):
            problems.append(Problem("invalid", f"Step '{step.id}' lists a dependency twice.", step.id))
    if problems:
        raise DefinitionError(problems)

    order, leftover = _topological(definition.steps)
    if leftover:
        raise DefinitionError([Problem(
            "cycle", "Steps depend on each other in a loop: " + ", ".join(sorted(leftover)) + ".", sorted(leftover)[0])])
    # Kept in document order where the graph allows it, so runs read the way they were written.
    position = {sid: i for i, sid in enumerate(ids)}
    order = _stable_order(definition.steps, position)

    ancestors: dict[str, set[str]] = {}
    for sid in order:
        step = definition.step(sid)
        ancestors[sid] = set(step.needs) | {a for need in step.needs for a in ancestors[need]}
    roots = [s.id for s in definition.steps if not s.needs]
    reachable = set(roots) | {sid for sid in ids if ancestors[sid] & set(roots)}
    if not roots or reachable != known:
        raise DefinitionError([Problem("disconnected", "Every step must be reachable from the trigger.")])

    if definition.trigger.where:
        for path in expr.paths(expr.parse(definition.trigger.where)):
            if path[0] != "event":
                problems.append(Problem("dangling_reference", "The trigger condition can only read the event."))
    for step in definition.steps:
        for path in step_references(step, params.get(step.id)):
            problem = _check_reference(path, step, definition, ancestors[step.id])
            if problem:
                problems.append(problem)
    if problems:
        raise DefinitionError(problems)

    event = definition.trigger.event
    if event != SCHEDULE_TRIGGER and event not in EVENTS:
        warnings.append(f"'{event}' is not in the event catalogue; the workflow only runs if a module emits it.")
    emits: set[str] = set()
    gated: set[str] = set()
    permissions = {"platform.workflows.manage"}
    for step in definition.steps:
        spec = ACTIONS[step.action]
        emits.update(spec.emits)
        gated.update(spec.human_gated_emits)
        permissions.add(spec.permission)
    if event != RUN_FAILED_EVENT:
        emits.add(RUN_FAILED_EVENT)
    if event in gated - emits:
        warnings.append(
            f"This workflow proposes something that, once a person approves it, raises '{event}' again. "
            "Add a condition to the trigger so it does not propose in response to its own proposals.")
    return Analysis(definition, order, params, ancestors, emits, gated, permissions, warnings)


def _stable_order(steps: list[Step], position: dict[str, int]) -> list[str]:
    done: list[str] = []
    pending = sorted(steps, key=lambda s: position[s.id])
    while pending:
        for step in pending:
            if all(n in done for n in step.needs):
                done.append(step.id)
                pending.remove(step)
                break
    return done


def _check_reference(path: tuple[str, ...], step: Step, definition: WorkflowDefinition,
                     ancestors: set[str]) -> Problem | None:
    dotted = ".".join(path)
    if path[0] == "event":
        return None
    if len(path) < 3:
        return Problem("dangling_reference", f"'{dotted}' is incomplete; use steps.<id>.output.<field>.", step.id)
    target = path[1]
    if target not in {s.id for s in definition.steps}:
        return Problem("dangling_reference", f"Step '{step.id}' refers to unknown step '{target}'.", step.id)
    if target not in ancestors:
        return Problem("dangling_reference",
                       f"Step '{step.id}' reads '{dotted}' but does not run after '{target}'. Add it to 'needs'.",
                       step.id)
    if path[2] == "status" and len(path) == 3:
        return None
    outputs = ACTIONS[definition.step(target).action].outputs
    if path[2] != "output" or len(path) != 4 or path[3] not in outputs:
        return Problem("dangling_reference",
                       f"'{dotted}' is not an output of step '{target}' (available: {', '.join(sorted(outputs))}).",
                       step.id)
    return None


# ---------------------------------------------------------------------------------------
# Cross-workflow loop detection
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GraphNode:
    """A workflow as the loop detector sees it: what starts it and what it can put on the bus."""

    id: str
    name: str
    trigger: str  # bus event type
    emits: frozenset[str]


def find_cycle(candidate: GraphNode, enabled: list[GraphNode]) -> list[GraphNode] | None:
    """Would enabling ``candidate`` close a loop? Returns the loop (starting at the candidate) or ``None``.

    Edge A → B exists when an action of A can emit the event type that triggers B. The graph is
    conservative: it ignores conditions, because a condition is data-dependent and a loop that is
    possible will eventually happen.
    """
    nodes = [n for n in enabled if n.id != candidate.id] + [candidate]
    by_trigger: dict[str, list[GraphNode]] = {}
    for node in nodes:
        by_trigger.setdefault(node.trigger, []).append(node)

    def successors(node: GraphNode) -> list[GraphNode]:
        return [nxt for event in sorted(node.emits) for nxt in by_trigger.get(event, [])]

    stack: list[tuple[GraphNode, list[GraphNode]]] = [(candidate, [candidate])]
    seen: set[str] = set()
    while stack:
        node, path = stack.pop()
        for nxt in successors(node):
            if nxt.id == candidate.id:
                return path
            if nxt.id not in seen:
                seen.add(nxt.id)
                stack.append((nxt, [*path, nxt]))
    return None


# ---------------------------------------------------------------------------------------
# Deterministic plain-English rendering. Generated from the validated document only —
# never from anything a model said — so the person confirms what will actually run.
# ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class RenderContext:
    owner_label: str = "you"
    roles: dict[str, str] = field(default_factory=dict)  # key -> display name
    users: dict[str, str] = field(default_factory=dict)  # id -> full name
    plugins: dict[str, str] = field(default_factory=dict)  # id -> name


_OP_WORDS = {"==": "is", "!=": "is not", ">": "above", ">=": "at least", "<": "below", "<=": "at most",
             "in": "is one of", "not_in": "is not one of"}
_AMOUNT_WORDS = {">": "above", ">=": "of at least", "<": "below", "<=": "of at most", "==": "of exactly"}


def _label(path: tuple[str, ...]) -> str:
    if path[0] == "steps" and len(path) >= 2:
        tail = path[3] if len(path) > 3 else path[-1]
        return f"{tail.replace('_', ' ')} of step '{path[1]}'"
    name = path[-1]
    if name.endswith("_minor"):
        name = name[: -len("_minor")]
    return name.replace("_", " ")


def _value(value: Any, *, money: bool) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "empty"
    if money and isinstance(value, int):
        return format_inr(value)
    if isinstance(value, str):
        return f"“{value}”"
    return str(value)


def describe_condition(node: expr.Node) -> str:
    kind = node[0]
    if kind == "lit":
        return _value(node[1], money=False)
    if kind == "list":
        return ", ".join(_value(v, money=False) for v in node[1])
    if kind == "path":
        return _label(node[1])
    if kind == "not":
        return f"not ({describe_condition(node[1])})"
    if kind in ("and", "or"):
        parts = []
        for child in (node[1], node[2]):
            text = describe_condition(child)
            parts.append(f"({text})" if child[0] in ("and", "or") and child[0] != kind else text)
        return f" {kind} ".join(parts)
    op, left, right = node[1], node[2], node[3]
    money = left[0] == "path" and left[1][-1].endswith("_minor")
    if right[0] == "lit":
        rhs = _value(right[1], money=money)
    elif right[0] == "list":
        rhs = ", ".join(_value(v, money=money) for v in right[1])
    else:
        rhs = describe_condition(right)
    return f"{describe_condition(left)} {_OP_WORDS[op]} {rhs}"


def _article(noun: str) -> str:
    return "an" if noun[:1].lower() in "aeiou" else "a"


def _is_payload(node: expr.Node, name: str) -> bool:
    return node[0] == "path" and node[1] == ("event", "payload", name)


def describe_trigger(trigger: Trigger) -> str:
    if trigger.schedule is not None:
        s = trigger.schedule
        if s.preset == "daily":
            return f"Every day at {s.time} IST"
        if s.preset == "weekly":
            return f"Every {WEEKDAYS[s.weekday or 0]} at {s.time} IST"
        return f"On day {s.day} of every month at {s.time} IST"
    spec: EventSpec | None = EVENTS.get(trigger.event)
    rest = expr.conjuncts(expr.parse(trigger.where)) if trigger.where else []
    if spec is None:
        head = f"When the event “{trigger.event}” occurs"
    elif spec.noun and spec.verb:
        noun, amount = spec.noun, ""
        for kind_field in ("source_type", "subject_type"):
            for node in list(rest):
                if node[0] == "cmp" and node[1] == "==" and _is_payload(node[2], kind_field) \
                        and node[3][0] == "lit" and isinstance(node[3][1], str) \
                        and re.fullmatch(r"[a-z][a-z0-9_]{0,40}", node[3][1]):
                    word = node[3][1].replace("_", " ")
                    noun = word if kind_field == "source_type" else f"{word} {spec.noun}"
                    rest.remove(node)
                    break
        if spec.amount_field:
            for node in list(rest):
                if node[0] == "cmp" and node[1] in _AMOUNT_WORDS and _is_payload(node[2], spec.amount_field) \
                        and node[3][0] == "lit" and isinstance(node[3][1], int) and not isinstance(node[3][1], bool):
                    amount = f" {_AMOUNT_WORDS[node[1]]} {format_inr(node[3][1])}"
                    rest.remove(node)
                    break
        head = f"When {_article(noun)} {noun}{amount} {spec.verb}"
    else:
        head = f"When {spec.phrase}"
    if rest:
        head += " and " + " and ".join(
            f"({describe_condition(n)})" if n[0] == "or" else describe_condition(n) for n in rest)
    return head


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def describe_recipients(recipients: list[Any], ctx: RenderContext) -> str:
    parts: list[str] = []
    for r in recipients:
        if r.type == "owner":
            parts.append(ctx.owner_label)
        elif r.type == "role":
            name = ctx.roles.get(r.ref or "")
            parts.append(f"members with role {name}" if name else f"members with role “{r.ref}” (no such role yet)")
        elif r.type == "permission":
            parts.append(f"everyone who can {PERMISSIONS.get(r.ref or '', r.ref or '').lower()}")
        else:
            parts.append(ctx.users.get(r.ref or "", "one member"))
    return _join(parts)


def _duration(seconds: int) -> str:
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds % size == 0 and seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'' if n == 1 else 's'}"
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def describe_step(step: Step, params: Any, ctx: RenderContext) -> str:
    action = step.action
    if action == "notify":
        text = f"notify {describe_recipients(params.to, ctx)}"
    elif action == "email":
        text = f"email {describe_recipients(params.to, ctx)}"
    elif action == "webhook":
        name = ctx.plugins.get(str(params.plugin_id))
        text = f"send a signed webhook to the plugin {name}" if name else "send a signed webhook to a plugin"
    elif action == "create_capture_draft":
        text = "create a capture draft for a person to review"
    elif action == "propose_journal":
        debits = [line.debit_minor for line in params.lines if line.debit_minor is not None]
        amount = format_inr(sum(debits)) if all(isinstance(d, int) for d in debits) else "an amount taken from the event"
        text = f"propose a journal of {amount} (it waits for a person to approve; nothing is posted)"
    elif action == "request_approval_reminder":
        text = "remind the approvers if the request is still pending"
    elif action == "add_tag":
        text = f"tag the {params.subject_type.replace('_', ' ')} “{params.tag}”"
    elif action == "set_metadata":
        text = f"set “{params.key}” on the {params.subject_type.replace('_', ' ')}"
    elif action == "delay":
        text = f"wait {_duration(params.seconds)}"
    elif action == "branch":
        text = f"check whether {describe_condition(expr.parse(params.condition))}"
    else:  # pragma: no cover - analyse() rejects unknown actions before rendering
        text = action
    if step.when:
        text += f" (only if {describe_condition(expr.parse(step.when))})"
    return text


def render(analysis: Analysis, ctx: RenderContext | None = None) -> dict[str, Any]:
    ctx = ctx or RenderContext()
    trigger = describe_trigger(analysis.definition.trigger)
    steps = []
    for sid in analysis.order:
        step = analysis.definition.step(sid)
        steps.append({"id": sid, "action": step.action, "text": describe_step(step, analysis.params[sid], ctx),
                      "after": list(step.needs)})
    return {"summary": " → ".join([trigger, *[s["text"] for s in steps]]), "trigger": trigger, "steps": steps}


def referenced_ids(analysis: Analysis) -> tuple[set[str], set[str], set[uuid.UUID]]:
    """(role keys, user ids, plugin ids) named by the document — resolved against the workspace on save."""
    roles: set[str] = set()
    users: set[str] = set()
    plugins: set[uuid.UUID] = set()
    for sid, params in analysis.params.items():
        for recipient in getattr(params, "to", []) or []:
            if recipient.type == "role":
                roles.add(recipient.ref)
            elif recipient.type == "user":
                users.add(recipient.ref)
        if analysis.definition.step(sid).action == "webhook":
            plugins.add(params.plugin_id)
    return roles, users, plugins
