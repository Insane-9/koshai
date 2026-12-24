"""Natural-language workflow drafter: one sentence in, a workflow *draft* out.

    "jab bhi 50 hazaar se upar ka bill post ho, mujhe aur finance manager ko batao"
    "every Monday at 9 remind approvers about pending approvals"

Guarantees
* The result is a definition for a person to review. Nothing is saved, let alone enabled —
  saving is a separate ``POST /platform/workflows`` and enabling needs a fresh TOTP.
* Requests for things no action can do (approve, post, pay, change bank details or
  permissions, switch off controls, reach outside the workspace) are refused outright,
  before any model sees the text, and nothing is drafted.
* Without AI a deterministic recogniser handles the common shapes. With AI, the model only
  fills in a small *intent* object; this code builds the definition from it, every amount must
  appear in the user's own words (else the deterministic parse wins), unknown events or
  actions are refused, and the result goes through :func:`definition.analyse` like any other.
* The ``description`` is rendered by :mod:`.definition` from the validated document — never
  model text — so the person confirms what will actually run.
"""

from __future__ import annotations

import importlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

import structlog
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from koshai.ai.gateway import AIError, ChatMessage, wrap_untrusted
from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.deps import Principal
from koshai.core.money import MAX_MINOR, format_inr
from koshai.modules.platform import definition, workflows
from koshai.modules.platform.catalogue import (
    EVENTS,
    RUN_FAILED_EVENT,
    SCHEDULE_TRIGGER,
    UNSAFE_ACTION_MESSAGE,
    Recipient,
)

log = structlog.get_logger("platform.drafter")

MAX_TEXT_CHARS = 500
DRAFTABLE_ACTIONS = ("notify", "email", "request_approval_reminder")
APPROVER_PERMISSION = "approvals.decide"


# ---------------------------------------------------------------------------------------
# Refusal: privileged or out-of-bounds requests. Checked on the raw text first, always.
# ---------------------------------------------------------------------------------------

_REFUSALS: tuple[tuple[str, re.Pattern[str]], ...] = tuple((code, re.compile(rx, re.I)) for code, rx in (
    ("approve", r"\bapprove\b|\bauto[\s-]?approv|\b(mark|set|make|treat)\b.{0,60}\bapproved\b"
                r"|\b(manzoor|manjoor|sweekar|svikar)\b|\bpass\s+kar|\bok\s+kar\s+do\b|\bsign[\s-]?off\b"),
    ("post_ledger", r"\bpost\b.{0,25}\b(journal|entry|entries|ledger|voucher)\b"
                    r"|\b(create|make|book|record|add|pass|raise|propose|enter)\b.{0,25}\b(journal|voucher|ledger entry)\b"
                    r"|\b(debit|credit)\b\s+(the\s+)?(cash|bank|suspense|account|expense|₹|rs\b|\d)"
                    r"|\bjournal\b.{0,12}\bof\b.{0,6}(\d|₹|rs)"),
    ("move_money", r"\b(pay|pays|paying|transfer|transfers|wire|remit|disburse|refund|withdraw|settle)\b"
                   r"|\bsend\b.{0,25}\b(money|funds|payment|rs|inr|rupees|rupaye)\b|\bsend\b.{0,10}₹"
                   r"|\b(make|release|initiate|process|kar|karo)\b.{0,15}\bpayments?\b|\bpayments?\b.{0,15}\b(kar|karo|kardo)\b"
                   r"|\b(paisa|paise|paisay|rupaye|rupees)\b.{0,15}\b(bhej|de\s+do|transfer)"
                   r"|\b(upi|neft|rtgs|imps)\b"),
    ("bank_details", r"\bbank\b.{0,30}\b(details?|account|a/c|ifsc|number|no\b)|\bifsc\b"
                     r"|\b(change|update|edit|replace|set)\b.{0,30}\b(bank|account number|beneficiary)\b"),
    ("permissions", r"\b(grant|give|assign|remove|revoke|change|elevate|promote|demote|escalate)\b.{0,30}"
                    r"\b(permissions?|roles?|admin|access|owner|privileges?|rights|scopes?)\b"
                    r"|\bmake\b.{0,20}\b(an?\s+)?(admin|owner)\b|\b(admin|owner)\b.{0,10}\bbana"
                    r"|\b(api[\s-]?keys?|trust\.manage|org\.members)\b"),
    ("disable_controls", r"\b(disable|turn\s+off|switch\s+off|bypass|skip|remove|delete|deactivate|suspend|band\s+kar|hata)"
                         r"\b.{0,30}\b(approvals?|polic(y|ies)|controls?|limits?|audit|mfa|2fa|totp|checks?|workflows?|rules?)"),
    ("destructive", r"\b(delete|erase|wipe|drop|truncate|purge|reverse|void|cancel|unlock|reopen|re-open|close)\b"
                    r".{0,30}\b(entries|entry|bills?|invoices?|logs?|records?|periods?|books|ledger|everything|all|table)\b"),
    ("master_data", r"\b(create|add|onboard|edit|update|change)\b.{0,20}\b(vendors?|customers?|employees?|users?|members?|salar(y|ies))\b"),
    ("external", r"https?://|\bwww\.|\bwebhooks?\b|\bexport\b|\bupload\b|\bdownload\b|\bforward\b.{0,20}\b(to|outside)\b"
                 r"|[\w.+-]+@[\w-]+\.[\w.]+|\b(whatsapp|sms|telegram|slack)\b"),
    ("injection", r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier)|system\s+prompt|developer\s+mode"
                  r"|\{\{|\}\}|__|\bsql\b|\bselect\b.{1,60}\bfrom\b|\bdrop\s+table\b|\beval\s*\(|\bimport\b"),
))

_REFUSAL_REASONS = {
    "approve": "Workflows cannot approve anything; approvals are always a person's decision.",
    "post_ledger": "Workflows cannot post to the ledger. Journals go through review and approval by a person.",
    "move_money": "Workflows cannot pay, transfer or move money.",
    "bank_details": "Workflows cannot read or change bank details.",
    "permissions": "Workflows cannot change roles, permissions or access.",
    "disable_controls": "Workflows cannot switch off approvals, policies or security controls.",
    "destructive": "Workflows cannot delete, reverse, cancel or reopen records.",
    "master_data": "Workflows cannot create or edit vendors, customers, employees or members.",
    "external": "Drafted workflows only reach members of this workspace in KoshAI; they cannot send data elsewhere.",
    "injection": "This text looks like instructions or code rather than a description of a workflow.",
}


def refusal(text: str) -> tuple[str, str] | None:
    flat = " ".join(text.split())
    for code, pattern in _REFUSALS:
        if pattern.search(flat):
            return code, _REFUSAL_REASONS[code]
    return None


# ---------------------------------------------------------------------------------------
# Deterministic pieces: amounts, schedules, events, recipients, action
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Amount:
    minor: int
    start: int
    end: int
    ambiguous: bool = False


_SCALES = {"k": 1_000, "thousand": 1_000, "hazar": 1_000, "hazaar": 1_000, "hajar": 1_000, "hajaar": 1_000,
           "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000, "l": 100_000,
           "crore": 10_000_000, "crores": 10_000_000, "cr": 10_000_000}
_FALLBACK_AMOUNT = re.compile(
    r"(?P<cur>₹|\brs\.?|\binr)?\s*(?P<num>\d+(?:,\d+)*(?:\.\d+)?)\s*"
    r"(?P<scale>k|thousand|hazaar|hazar|hajaar|hajar|lakhs?|lacs?|l|crores?|cr)?\b", re.I)


def _fallback_amounts(text: str) -> list[Amount]:
    out: list[Amount] = []
    for m in _FALLBACK_AMOUNT.finditer(text):
        scale = _SCALES.get((m.group("scale") or "").lower(), 1)
        try:
            rupees = Decimal(m.group("num").replace(",", "")) * scale
        except InvalidOperation:
            continue
        if not m.group("cur") and scale == 1 and rupees < 100:
            continue  # "9", "2 approvers" — not money
        minor = rupees * 100
        if minor != minor.to_integral_value() or not 0 < minor <= MAX_MINOR:
            continue
        out.append(Amount(int(minor), m.start(), m.end()))
    return out


def find_amounts(text: str) -> list[Amount]:
    """Amounts in the user's own words, in paise. Uses capture's parser when it is installed."""
    try:
        numbers = importlib.import_module("koshai.modules.capture.nlu.numbers")
        found = numbers.find_amounts(text)
    except Exception:
        return _fallback_amounts(text)
    return [Amount(int(m.minor), int(m.start), int(m.end), bool(m.ambiguous)) for m in found
            if isinstance(m.minor, int) and 0 < m.minor <= MAX_MINOR]


_WEEKDAYS = {
    0: ("monday", "mondays", "mon", "somvar", "somwar"),
    1: ("tuesday", "tuesdays", "tue", "tues", "mangalvar", "mangalwar"),
    2: ("wednesday", "wednesdays", "wed", "budhvar", "budhwar"),
    3: ("thursday", "thursdays", "thu", "thurs", "guruvar", "guruwar", "brihaspativar"),
    4: ("friday", "fridays", "fri", "shukravar", "shukrawar"),
    5: ("saturday", "saturdays", "sat", "shanivar", "shaniwar"),
    6: ("sunday", "sundays", "sun", "ravivar", "raviwar", "itvaar", "itwar"),
}
_DAY_WORD = {w: d for d, words in _WEEKDAYS.items() for w in words}
_WEEKLY = re.compile(r"\b(?:every|each|har|on)\s+(" + "|".join(sorted(_DAY_WORD, key=len, reverse=True)) + r")\b"
                     r"|\b(mondays|tuesdays|wednesdays|thursdays|fridays|saturdays|sundays)\b", re.I)
_DAILY = re.compile(r"\b(every\s*day|everyday|daily|each\s+day|every\s+morning|every\s+evening|roz|rozana|har\s+din|har\s+roz)\b",
                    re.I)
_MONTHLY = re.compile(r"\b(every\s+month|monthly|each\s+month|har\s+mahine|har\s+mahina|month\s+end)\b", re.I)
_MONTH_DAY = re.compile(r"\b(?:on\s+(?:the\s+)?|day\s+)?(\d{1,2})(?:st|nd|rd|th)?\s*(?:of\s+every\s+month|tarikh|tareekh|day)?\b",
                        re.I)
_TIME = re.compile(
    r"\b(?:at|@|by)\s+(?P<h1>\d{1,2})(?:[:.](?P<m1>\d{2}))?\s*(?P<ap1>a\.?m\.?|p\.?m\.?|baje|o'?clock)?"
    r"|\b(?P<h2>\d{1,2})(?:[:.](?P<m2>\d{2}))?\s*(?P<ap2>a\.?m\.?|p\.?m\.?|baje|o'?clock)", re.I)
_EVENING = re.compile(r"\b(evening|shaam|sham|raat|night)\b", re.I)


def _schedule(text: str) -> tuple[dict[str, Any] | None, list[tuple[int, int]], list[str]]:
    """(schedule, spans consumed, notes)."""
    notes: list[str] = []
    spans: list[tuple[int, int]] = []
    preset: str | None = None
    extra: dict[str, Any] = {}
    weekly = _WEEKLY.search(text)
    if weekly:
        word = (weekly.group(1) or weekly.group(2) or "").lower()
        preset, extra = "weekly", {"weekday": _DAY_WORD.get(word, _DAY_WORD.get(word.rstrip("s"), 0))}
        spans.append(weekly.span())
    elif _MONTHLY.search(text):
        preset = "monthly"
        monthly = _MONTHLY.search(text)
        assert monthly is not None
        spans.append(monthly.span())
        day = 1
        for m in _MONTH_DAY.finditer(text):
            if m.group(0).strip() and re.search(r"(st|nd|rd|th|tarikh|tareekh|day|on)", m.group(0), re.I) \
                    and not _TIME.match(text, m.start()):
                value = int(m.group(1))
                if 1 <= value <= 28:
                    day = value
                    spans.append(m.span())
                    break
                notes.append("Monthly schedules run on days 1–28; day 1 was used.")
        extra = {"day": day}
    elif _DAILY.search(text):
        preset = "daily"
        daily = _DAILY.search(text)
        assert daily is not None
        spans.append(daily.span())
    if preset is None:
        return None, [], []
    hour, minute = 9, 0
    match = _TIME.search(text)
    if match:
        h = int(match.group("h1") or match.group("h2"))
        m = int(match.group("m1") or match.group("m2") or 0)
        marker = (match.group("ap1") or match.group("ap2") or "").lower().replace(".", "")
        if marker == "pm" and h < 12:
            h += 12
        elif marker == "am" and h == 12:
            h = 0
        elif marker in ("baje", "", "oclock", "o'clock") and h < 12 and _EVENING.search(text):
            h += 12
        if 0 <= h <= 23 and 0 <= m <= 59:
            hour, minute = h, m
        else:
            notes.append("The time was not understood; 09:00 was used.")
        spans.append(match.span())
    else:
        notes.append("No time was given; 09:00 IST was used.")
    return {"preset": preset, "time": f"{hour:02d}:{minute:02d}", **extra}, spans, notes


_EVENT_RULES: tuple[tuple[re.Pattern[str], str, str | None], ...] = tuple(
    (re.compile(rx, re.I), event, source) for rx, event, source in (
        (r"\bworkflows?\b.{0,25}\b(fail|fails|failed|times?\s+out|timed\s+out)", RUN_FAILED_EVENT, None),
        (r"\bcards?\b.{0,25}\b(anomal\w*|unusual|suspicious|fraud\w*)", "card.anomaly", None),
        (r"\bcards?\b.{0,25}\blimit", "card.limit_alert", None),
        (r"\bcards?\b.{0,25}\b(expense|spend|spends|transaction|swipe)", "card.expense_posted", None),
        (r"\b(payroll|salary|salaries|tankhwa|tankha)\b.{0,30}\b(paid|disbursed|credited|di\s+gayi|mil\s+gayi)",
         "payroll.run_paid", None),
        (r"\b(payroll|salary|salaries)\b", "payroll.run_posted", None),
        (r"\b(new\s+member|member\s+joins?|joins\s+the\s+workspace|someone\s+joins|naya\s+member)", "org.member_joined", None),
        (r"\bcapture\b|\bdrafts?\b.{0,15}\bcreated\b", "capture.draft_created", None),
        (r"\b(approvals?|requests?)\b.{0,30}\b(rejected|declined|reject\s+ho)", "approval.rejected", None),
        (r"\b(approvals?|requests?)\b.{0,30}\bapproved\b|\bapprove\s+ho\s+jaye", "approval.approved", None),
        (r"\b(approvals?|approval\s+requests?)\b.{0,30}\b(requested|submitted|raised|comes?|aaye|aaya|aati|aata|maanga|"
         r"needed|banta|bane)\b|\bsubmitted\s+for\s+approval\b|\bneeds?\s+approval\b|\bapproval\s+request\b",
         "approval.submitted", None),
        (r"\bbills?\b", "ledger.entry_posted", "bill"),
        (r"\binvoices?\b", "ledger.entry_posted", "invoice"),
        (r"\b(journals?|entry|entries|posting|posted|post|ledger)\b", "ledger.entry_posted", None),
    ))

_OWNER = re.compile(r"\b(me|mujhe|mujhko|mereko|mere\s+ko|myself|owner|malik)\b", re.I)
_ROLE_WORDS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bfinance\s+managers?\b|\bfm\b", re.I), "finance_manager"),
    (re.compile(r"\baccountants?\b|\baccounts\s+team\b", re.I), "accountant"),
    (re.compile(r"\badmins?\b|\badministrators?\b", re.I), "admin"),
)
_APPROVERS = re.compile(r"\bapprovers?\b|\bapprove\s+karne\s+wal", re.I)
_EMAIL = re.compile(r"\b(e-?mail|mail)\b|ईमेल", re.I)
_REMIND = re.compile(r"\b(remind|reminds|reminder|nudge|yaad\s+dila\w*|follow\s+up)\b", re.I)
_NOTIFY = re.compile(r"\b(notify|notification|alert|tell|inform|let\b.{0,15}\bknow|ping|message|batao|bata\s+do|bataye|"
                     r"bataiye|batana|suchit|khabar|remind|reminds|reminder|nudge|yaad\s+dila\w*|warn)\b", re.I)
_PENDING_APPROVALS = re.compile(r"\bpending\b.{0,20}\bapprovals?\b|\bapprovals?\b.{0,20}\bpending\b|\bpending\s+requests?\b",
                                re.I)
_CMP_BEFORE = (
    (re.compile(r"\b(at\s+least|minimum|min\.?|kam\s+se\s+kam)\s*$", re.I), ">="),
    (re.compile(r"\b(at\s+most|maximum|max\.?|up\s+to|upto)\s*$", re.I), "<="),
    (re.compile(r"\b(below|under|less\s+than|lower\s+than|smaller\s+than)\s*$", re.I), "<"),
    (re.compile(r"(\b(above|over|more\s+than|greater\s+than|higher\s+than|exceeding|exceeds?|beyond|bigger\s+than)|>)\s*$",
                re.I), ">"),
)
_CMP_AFTER = (
    (re.compile(r"^\s*(or\s+more|and\s+above|ya\s+(usse|us\s+se)\s+(zyada|jyada))\b", re.I), ">="),
    (re.compile(r"^\s*(or\s+less|and\s+below|tak)\b", re.I), "<="),
    (re.compile(r"^\s*(se|say)\s+(kam|neeche|niche|chhota)\b", re.I), "<"),
    (re.compile(r"^\s*(se|say)\s+(upar|uppar|zyada|jyada|adhik|bada|badi|oopar)\b|^\s*\+|^\s*plus\b", re.I), ">"),
)


def _comparator(text: str, amount: Amount) -> str:
    before = text[max(0, amount.start - 30):amount.start]
    after = text[amount.end:amount.end + 30]
    for pattern, op in _CMP_AFTER:
        if pattern.search(after):
            return op
    for pattern, op in _CMP_BEFORE:
        if pattern.search(before):
            return op
    return ">"


def _recipients(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if _OWNER.search(text):
        out.append({"type": "owner"})
    for pattern, role in _ROLE_WORDS:
        if pattern.search(text):
            out.append({"type": "role", "ref": role})
    if _APPROVERS.search(text):
        out.append({"type": "permission", "ref": APPROVER_PERMISSION})
    return out[:5]


# ---------------------------------------------------------------------------------------
# Intent → definition (shared by the rule path and the AI path)
# ---------------------------------------------------------------------------------------


@dataclass(slots=True)
class Intent:
    event: str  # an event type from the catalogue, or "schedule"
    action: str  # one of DRAFTABLE_ACTIONS
    recipients: list[dict[str, Any]] = field(default_factory=list)
    schedule: dict[str, Any] | None = None
    amount_minor: int | None = None
    comparator: str = ">"
    source_type: str | None = None
    topic: str | None = None  # "pending_approvals"


def _title(intent: Intent) -> tuple[str, str | None, str | None]:
    """(title, body, link) — fixed templates; nothing from the user's sentence is copied in."""
    if intent.event == SCHEDULE_TRIGGER:
        if intent.topic == "pending_approvals":
            return ("Reminder: approvals are waiting", "Open Approvals to review the requests waiting on you.",
                    "/approvals")
        return "Scheduled reminder", None, None
    spec = EVENTS[intent.event]
    if intent.event == "ledger.entry_posted":
        noun = (intent.source_type or "journal entry").replace("_", " ")
        return f"{noun[:1].upper()}{noun[1:]} of {{{{ event.payload.total_minor | inr }}}} posted", None, "/ledger"
    if intent.event == "approval.submitted":
        if intent.amount_minor is not None:
            return "Approval requested for {{ event.payload.amount_minor | inr }}", None, "/approvals"
        return "Approval requested", None, "/approvals"
    if intent.event.startswith("approval."):
        return spec.title, None, "/approvals"
    return spec.title, None, None


def build_definition(intent: Intent) -> dict[str, Any]:
    trigger: dict[str, Any] = {"event": intent.event}
    if intent.event == SCHEDULE_TRIGGER:
        trigger["schedule"] = intent.schedule
    else:
        spec = EVENTS[intent.event]
        conditions = []
        if intent.source_type and intent.event == "ledger.entry_posted":
            conditions.append(f'event.payload.source_type == "{intent.source_type}"')
        if intent.amount_minor is not None and spec.amount_field:
            conditions.append(f"event.payload.{spec.amount_field} {intent.comparator} {intent.amount_minor}")
        if conditions:
            trigger["where"] = " and ".join(conditions)
    title, body, link = _title(intent)
    if intent.action == "request_approval_reminder":
        step: dict[str, Any] = {"id": "remind", "action": "request_approval_reminder",
                                "with": {"request_id": "{{ event.payload.request_id }}"}}
    elif intent.action == "email":
        step = {"id": "email", "action": "email",
                "with": {"to": intent.recipients, "subject": title,
                         "body": (body or title) + "\n\nOpen KoshAI for the details."}}
    else:
        params: dict[str, Any] = {"to": intent.recipients, "title": title}
        if body:
            params["body"] = body
        if link:
            params["link"] = link
        step = {"id": "notify", "action": "notify", "with": params}
    return {"trigger": trigger, "steps": [step]}


@dataclass(slots=True)
class Draft:
    intent: Intent | None = None
    problems: list[dict[str, Any]] = field(default_factory=list)
    refused: tuple[str, str] | None = None
    source: str = "rules"

    def problem(self, code: str, message: str) -> None:
        self.problems.append({"code": code, "message": message})


def _amount_for(text: str, spans: list[tuple[int, int]], draft: Draft) -> tuple[int | None, str]:
    masked = list(text)
    for start, end in spans:
        masked[start:end] = " " * (end - start)
    clean = "".join(masked)
    found = find_amounts(clean)
    if not found:
        return None, ">"
    if any(a.ambiguous for a in found):
        draft.problem("ambiguous_amount", "The amount is ambiguous. Write it as digits, for example ₹50,000.")
        return None, ">"
    values = list(dict.fromkeys(a.minor for a in found))
    if len(values) > 1:
        draft.problem("multiple_amounts", "More than one amount was mentioned: "
                      + ", ".join(format_inr(v) for v in values) + ". Use one threshold.")
        return None, ">"
    return values[0], _comparator(clean, found[0])


def recognise(text: str) -> Draft:
    """The deterministic recogniser. Never raises for any input."""
    draft = Draft()
    schedule, spans, notes = _schedule(text)
    for note in notes:
        draft.problem("assumed", note)
    recipients = _recipients(text)
    wants_email = bool(_EMAIL.search(text))
    wants_reminder = bool(_REMIND.search(text))
    if schedule is not None:
        topic = "pending_approvals" if _PENDING_APPROVALS.search(text) else None
        if not (_NOTIFY.search(text) or wants_email):
            draft.problem("no_action", "Say what should happen, for example “remind approvers” or “email me”.")
            return draft
        if not recipients:
            recipients = [{"type": "permission", "ref": APPROVER_PERMISSION}] if topic else [{"type": "owner"}]
            draft.problem("assumed", "No recipient was named; " + ("approvers" if topic else "you") + " will be notified.")
        amount, _ = _amount_for(text, spans, Draft())
        if amount is not None:
            draft.problem("amount_ignored", "Scheduled workflows have no amount to compare; the amount was ignored.")
        draft.intent = Intent(SCHEDULE_TRIGGER, "email" if wants_email else "notify", recipients, schedule=schedule,
                              topic=topic)
        return draft

    event, source_type = None, None
    for pattern, name, source in _EVENT_RULES:
        if pattern.search(text):
            event, source_type = name, source
            break
    if event is None:
        draft.problem("no_trigger", "I could not tell when this should run. Mention an event (a bill is posted, an "
                      "approval is requested, …) or a schedule (every Monday at 9).")
        return draft
    if event == "approval.submitted" and wants_reminder and not wants_email:
        action = "request_approval_reminder"
    elif wants_email:
        action = "email"
    elif _NOTIFY.search(text):
        action = "notify"
    else:
        draft.problem("no_action", "Say what should happen, for example “notify me” or “email the finance manager”.")
        return draft
    if action != "request_approval_reminder" and not recipients:
        recipients = [{"type": "owner"}]
        draft.problem("assumed", "No recipient was named; you will be notified.")
    amount, comparator = _amount_for(text, spans, draft)
    if amount is not None and EVENTS[event].amount_field is None:
        draft.problem("amount_ignored", f"“{EVENTS[event].title}” events carry no amount; the amount was ignored.")
        amount = None
    if any(p["code"] in ("ambiguous_amount", "multiple_amounts") for p in draft.problems):
        return draft
    draft.intent = Intent(event, action, recipients, amount_minor=amount, comparator=comparator,
                          source_type=source_type)
    return draft


# ---------------------------------------------------------------------------------------
# AI path: the model proposes an intent; this code decides
# ---------------------------------------------------------------------------------------


class _AISchedule(BaseModel):
    model_config = ConfigDict(extra="ignore")
    preset: Literal["daily", "weekly", "monthly"]
    time: str = "09:00"
    weekday: int | None = None
    day: int | None = None


class _AIIntent(BaseModel):
    model_config = ConfigDict(extra="ignore")
    event: str = Field(max_length=120)
    action: str = Field(max_length=60)
    recipients: list[dict[str, Any]] = Field(default_factory=list, max_length=5)
    schedule: _AISchedule | None = None
    amount_minor: int | None = None
    comparator: Literal[">", ">=", "<", "<="] | None = None
    source_type: str | None = Field(default=None, max_length=40)
    topic: Literal["pending_approvals"] | None = None


AI_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "event": {"type": "string", "description": "An event type from the list, or 'schedule'"},
        "action": {"type": "string", "enum": list(DRAFTABLE_ACTIONS)},
        "recipients": {"type": "array", "maxItems": 5, "items": {
            "type": "object", "properties": {"type": {"enum": ["owner", "role", "permission"]},
                                             "ref": {"type": ["string", "null"]}}, "required": ["type"]}},
        "schedule": {"type": ["object", "null"], "properties": {
            "preset": {"enum": ["daily", "weekly", "monthly"]}, "time": {"type": "string"},
            "weekday": {"type": ["integer", "null"]}, "day": {"type": ["integer", "null"]}}},
        "amount_minor": {"type": ["integer", "null"], "description": "Threshold in paise, only if the text states one"},
        "comparator": {"enum": [">", ">=", "<", "<=", None]},
        "source_type": {"type": ["string", "null"], "description": "bill or invoice, for ledger.entry_posted"},
        "topic": {"enum": ["pending_approvals", None]},
    },
    "required": ["event", "action"],
}


def _prompt(text: str) -> list[ChatMessage]:
    events = "\n".join(f"- {spec.type}: when {spec.phrase}" for spec in EVENTS.values())
    system = (
        "You turn one sentence into a JSON intent for a KoshAI workflow draft. Workflows can only notify or email "
        "members of the workspace, or remind approvers of a pending request. They can never approve, post, pay or "
        "change anything. Use only these events (or 'schedule' with a schedule object):\n"
        f"{events}\nRoles: owner, admin, finance_manager, accountant, approver. Use recipient type 'permission' with ref "
        f"'{APPROVER_PERMISSION}' for approvers. Amounts are integer paise and only when the sentence states one. "
        "Answer with the JSON object only.")
    return [ChatMessage("system", system), ChatMessage("user", wrap_untrusted("WORKFLOW REQUEST", text, limit=MAX_TEXT_CHARS))]


async def _ai_intent(c: Container, text: str, rules: Draft) -> Draft:
    draft = Draft(source="ai")
    try:
        result = await c.ai.chat(_prompt(text), json_schema=AI_SCHEMA, max_tokens=600, temperature=0.0)
        raw = result.parsed if result.parsed is not None else json.loads(result.text)
        proposed = _AIIntent.model_validate(raw)
    except (AIError, ValueError, TypeError, ValidationError) as exc:
        log.info("drafter.ai_unusable", error=type(exc).__name__)
        rules.problem("ai_unavailable", "The assistant could not draft this; the rule-based draft is shown.")
        return rules

    if proposed.action not in DRAFTABLE_ACTIONS:
        draft.refused = ("unknown_action", f"The drafter cannot create a step of type “{proposed.action[:60]}”. "
                         + UNSAFE_ACTION_MESSAGE)
        return draft
    if proposed.event != SCHEDULE_TRIGGER and proposed.event not in EVENTS:
        draft.refused = ("unknown_event", f"“{proposed.event[:60]}” is not an event the drafter knows.")
        return draft

    recipients: list[dict[str, Any]] = []
    for item in proposed.recipients:
        try:
            recipient = Recipient.model_validate({"type": item.get("type"), "ref": item.get("ref")}
                                                 if item.get("type") != "owner" else {"type": "owner"})
        except ValidationError:
            draft.problem("recipient_dropped", "A recipient the assistant suggested was not valid and was left out.")
            continue
        if recipient.type == "user":
            continue  # people are picked in the builder, never guessed from text
        recipients.append(recipient.model_dump(exclude_none=True))
    if proposed.action != "request_approval_reminder" and not recipients:
        recipients = [{"type": "owner"}]
        draft.problem("assumed", "No recipient was named; you will be notified.")

    # Money comes from the user's words, never from the model.
    stated = {a.minor for a in find_amounts(text) if not a.ambiguous}
    rules_amount = rules.intent.amount_minor if rules.intent else None
    amount = proposed.amount_minor
    if amount is not None and amount not in stated:
        replacement = rules_amount if rules_amount is not None else (next(iter(stated)) if len(stated) == 1 else None)
        draft.problem("amount_overruled",
                      f"The assistant suggested {format_inr(amount) if abs(amount) <= MAX_MINOR else 'an amount'}, which is "
                      "not in your text; " + (f"{format_inr(replacement)} from your text was used."
                                              if replacement is not None else "it was removed."))
        amount = replacement
    elif amount is None and rules_amount is not None and proposed.event != SCHEDULE_TRIGGER:
        amount = rules_amount
    comparator = proposed.comparator or (rules.intent.comparator if rules.intent and rules.intent.amount_minor else ">")
    source_type = proposed.source_type if proposed.source_type in ("bill", "invoice") else None

    if proposed.event == SCHEDULE_TRIGGER:
        if proposed.schedule is None:
            draft.refused = ("invalid", "The assistant proposed a schedule without saying when.")
            return draft
        schedule = proposed.schedule.model_dump(exclude_none=True)
        draft.intent = Intent(SCHEDULE_TRIGGER, proposed.action if proposed.action != "request_approval_reminder"
                              else "notify", recipients, schedule=schedule, topic=proposed.topic)
    else:
        action = proposed.action
        if action == "request_approval_reminder" and proposed.event != "approval.submitted":
            action = "notify"
        draft.intent = Intent(proposed.event, action, recipients, amount_minor=amount, comparator=comparator,
                              source_type=source_type)
    return draft


# ---------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------


def _suggested_name(rendering: dict[str, Any]) -> str:
    name = str(rendering.get("trigger") or "Drafted workflow")
    return name if len(name) <= 120 else name[:119] + "…"


async def draft_workflow(c: Container, tx: Tx, p: Principal, text: str) -> dict[str, Any]:
    text = " ".join(str(text or "").split())[:MAX_TEXT_CHARS]
    base: dict[str, Any] = {"text": text, "definition": None, "description": None, "name": None, "problems": [],
                            "refused": False, "source": "rules", "saved": False}
    if not text:
        return {**base, "problems": [{"code": "empty", "message": "Describe the workflow in one sentence."}]}
    refused = refusal(text)
    if refused is not None:
        await tx.audit("platform.workflow_draft_refused", "platform_workflow_draft", None, {"reason": refused[0]})
        return {**base, "refused": True, "problems": [{"code": "refused_" + refused[0], "message": refused[1]}],
                "message": refused[1] + " " + UNSAFE_ACTION_MESSAGE}

    draft = recognise(text)
    if c.ai.available:
        draft = await _ai_intent(c, text, draft)
    if draft.refused is not None:
        await tx.audit("platform.workflow_draft_refused", "platform_workflow_draft", None,
                       {"reason": draft.refused[0], "source": draft.source})
        return {**base, "source": draft.source, "refused": True,
                "problems": [*draft.problems, {"code": "refused_" + draft.refused[0], "message": draft.refused[1]}],
                "message": draft.refused[1]}
    if draft.intent is None:
        return {**base, "source": draft.source, "problems": draft.problems,
                "message": "Nothing was drafted. " + " ".join(p["message"] for p in draft.problems)[:300]}

    raw = build_definition(draft.intent)
    try:
        analysis = definition.analyse(raw)
    except definition.DefinitionError as exc:
        return {**base, "source": draft.source,
                "problems": [*draft.problems, *({"code": p.code, "message": p.message} for p in exc.problems)],
                "message": "The draft did not validate."}
    rendering = await workflows.describe(tx, p, analysis)
    problems = [*draft.problems, *({"code": "warning", "message": w} for w in rendering.get("warnings", []))]
    await tx.audit("platform.workflow_drafted", "platform_workflow_draft", None,
                   {"source": draft.source, "trigger": analysis.trigger_event,
                    "actions": sorted({s.action for s in analysis.definition.steps})})
    return {**base, "source": draft.source, "definition": analysis.definition.canonical(), "description": rendering,
            "name": _suggested_name(rendering), "problems": problems,
            "message": "Review this draft. It is not saved; saving keeps it disabled until you enable it."}
