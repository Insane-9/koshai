"""One conversation with Mira: logging and asking in the same window.

Every turn takes the cheapest route that can answer it:

1. Injection / cross-workspace screen (patterns, no model).
2. An open entry: fill its next missing detail with ``dialogue`` (no model). Questions asked in the
   middle are answered, then the missing detail is asked again.
3. Greeting, thanks, "what can you do" (templates).
4. Something to log -> ``capture`` makes a draft; Mira asks for whatever is missing, one thing at a time.
5. Topic gate (word lists, then one small cached decision).
6. On topic -> the copilot (RAG over the regulatory corpus + SQL figures, verified), cached until the
   workspace changes.

3b. Something to do ("invoice Globex 50,000", "who is on payroll?") -> ``tasks`` runs a tool from ``toolbox``.

Nothing is recorded without an explicit yes to a read-back of the exact entry, and the entry still goes
through ``capture.confirm_draft`` and the approval engine. State keeps the latest turns. A message
is read by Sarvam together with them, and Sarvam decides whether it needed them: ``understand`` for an open entry, ``recall`` for everything else.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from koshai.ai import cache, models
from koshai.ai.gateway import AIError, Question, wrap_untrusted
from koshai.ai.usage import Usage, collect_usage
from koshai.core.container import Container
from koshai.core.db import J, Tx
from koshai.core.deps import Principal
from koshai.core.errors import AppError, Conflict, NotFound
from koshai.core.money import format_inr
from koshai.modules.assistant import dialogue, history, people, recall, tasks, topic, understand
from koshai.modules.assistant.caller import Caller
from koshai.modules.assistant.phrases import field_name, join, question, say, thing
from koshai.modules.capture import ingest, languages, readback, readback_words
from koshai.modules.capture import service as capture
from koshai.modules.capture import speech as speech_voice
from koshai.modules.capture.nlu import guard as capture_guard
from koshai.modules.capture.nlu import intent as nlu
from koshai.modules.capture.nlu.dates import IST
from koshai.modules.capture.nlu.intent import CaptureIntent, WorkspaceContext
from koshai.modules.copilot import guard
from koshai.modules.copilot import service as copilot
from koshai.modules.copilot.common import DISCLAIMER, today_ist
from koshai.modules.reminders import service as reminders
from koshai.modules.reminders.when import When, describe, move_when, parse_when

log = structlog.get_logger("assistant")

MAX_TEXT = 1000
MAX_TURNS = 60          # what a new message is read together with, see recall.py and understand.py
SPOKEN_OPTIONS = 4      # more than this is not listenable
STRIKES_TO_FLAG = 3
RESUME_WITHIN = timedelta(hours=12)
MATCH_AT = 0.80         # P(option) needed when the classifier reads an answer
MATCH_TIMEOUT_SECONDS = 4.0
SPOKEN_ANSWER_CHARS = 260
EMPTY_STATE: dict[str, Any] = {"turns": [], "draft_id": None, "offer": None, "misses": 0, "offered": [], "offset": 0,
                               "change_field": None, "topic": None, "lang": None, "speech": None, "read_rev": None,
                               "copilot_session": None, "last_question": None,
                               # late details and reminders: what is still worth asking, the reminder waiting for a time,
                               # the fired reminder being answered, and the entry just finished
                               "extras": None, "remind": None, "followup": None, "last_entry": None,
                               "last_reminder": None,    # the one just set, so "11 baje kar do" can move it
                               "task": None}     # a tool being filled in, see tasks.py
MAX_REMIND_MISSES = 3


@dataclass(slots=True)
class Turn:
    c: Container
    p: Principal
    text: str
    state: dict[str, Any]
    strikes: int
    flagged: bool
    ctx: WorkspaceContext
    source: str = "text"
    hinglish: bool = False
    choice: str | None = None
    heard: ingest.Heard | None = None
    call: Caller | None = None      # None = no tools (Mira can still log and answer)
    # reply
    kind: str = "answer"
    reply: str = ""
    speech: str | None = None
    options: list[dict[str, Any]] = field(default_factory=list)
    quick: list[dict[str, str]] = field(default_factory=list)
    draft: dict[str, Any] | None = None
    answer: dict[str, Any] | None = None
    used: list[Usage] = field(default_factory=list)
    card: dict[str, Any] | None = None      # rows a tool found or is about to save
    tool: str | None = None
    regional: str | None = None             # the Indian language to answer in, when it is not English or Hindi
    recalled: bool = False                  # the chat was already looked at for this message
    complete: bool = False                  # ``text`` now says everything itself
    stands_alone: bool = False              # Sarvam read the chat and says this message needs none of it
    report: bool = False                    # open the report form
    leave: bool = False                     # close the window
    fixed: str | None = None                # the end of the reply that is already in that language

    def quick_replies(self, *names: str) -> list[dict[str, str]]:
        return _quick(self, *names)

    def say(self, key: str, **values: Any) -> str:
        return say(key, self.hinglish, **values)

    def respond(self, kind: str, reply: str, *, speech: str | None = None) -> None:
        self.kind, self.reply, self.speech, self.fixed = kind, reply, speech, None


# --- small helpers -------------------------------------------------------------------------------


def _quick(t: Turn, *names: str) -> list[dict[str, str]]:
    labels = {"yes": ("Yes, save it", "Haan, save karo"), "change": ("Change something", "Kuch badalna hai"), "later": ("Later", "Baad mein"),
              "cancel": ("Cancel entry", "Entry cancel karo"), "dont_know": ("I don't remember", "Yaad nahi"), "options": ("Show options", "Options batao"),
              "remind": ("Remind me later", "Baad mein yaad dilana"), "skip": ("Skip", "Zaroorat nahi"), "log_now": ("Log it now", "Abhi log karo"),
              "done": ("Yes, done", "Haan, ho gaya"), "hour": ("In 1 hour", "1 ghante mein"), "evening": ("This evening", "Aaj shaam ko"),
              "tomorrow": ("Tomorrow at 10 am", "Kal subah 10 baje"), "no_reminder": ("No reminder", "Zaroorat nahi"),
              "yes_plain": ("Yes", "Haan"), "no": ("No", "Nahi"), "on_topic": ("It is on topic", "Yeh topic par hai")}
    return [{"label": labels[n][1 if t.hinglish else 0], "text": labels[n][1 if t.hinglish else 0]} for n in names]


def _clear_draft(state: dict[str, Any]) -> None:
    state.update(last_entry=state.get("draft_id") or state.get("last_entry"), draft_id=None, offer=None, misses=0, offered=[], offset=0,
                 change_field=None, read_rev=None, extras=None)


def _progress(draft: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What Mira has and still needs, for the checklist beside the conversation."""
    if draft is None or draft["kind"] in ("unknown", "note"):
        return []
    f = draft["fields"]
    missing = {c["field"] for c in draft["clarifications"]}
    shown = {"amount_minor": format_inr(f["amount_minor"]) if f["amount_minor"] else None,
             "payment_account": (f["payment_account"] or {}).get("name"), "transfer_to_account": (f["transfer_to_account"] or {}).get("name"),
             "category_account": (f["category_account"] or {}).get("name"), "counterparty": f["counterparty"], "entry_date": f["entry_date"]}
    labels = {"amount_minor": "Amount", "payment_account": "Received in" if draft["kind"] == "income" else "Paid from",
              "transfer_to_account": "Moved to", "category_account": "What for", "counterparty": "Who", "entry_date": "Date"}
    wanted = {"expense": ("amount_minor", "payment_account", "category_account"), "income": ("amount_minor", "payment_account", "category_account"),
              "transfer": ("amount_minor", "payment_account", "transfer_to_account"), "claim": ("amount_minor", "category_account"),
              "bill": ("amount_minor", "counterparty", "category_account"), "invoice": ("amount_minor", "counterparty", "category_account")}
    return [{"field": name, "label": labels[name], "value": shown[name], "done": name not in missing and shown[name] is not None}
            for name in (*wanted.get(draft["kind"], ()), "entry_date")]


def _spoken(text: str) -> str:
    """Written text -> something a voice can read: no symbols, no bullets."""
    text = re.sub(r"-?₹\s?([\d,]+)(?:\.(\d{2}))?", lambda m: ("minus " if m[0].startswith("-") else "") + m[1].replace(",", "")
                  + (f".{m[2]}" if m[2] and m[2] != "00" else "") + " rupees", text)
    return " ".join(re.sub(r"[•*_#`“”\[\]]", " ", text).split())


def _spoken_answer(t: Turn, answer: str) -> str:
    """The first sentences of an answer. The rest is on screen; reading it all aloud is slow and costs characters."""
    body = answer.split(DISCLAIMER)[0]
    lines = [x.strip() for x in body.splitlines() if x.strip()]
    out = ""
    for sentence in re.split(r"(?<=[.!?।])\s+", " ".join(x if x[-1] in ".!?।:" else x + "." for x in lines)):
        if out and len(out) + len(sentence) > SPOKEN_ANSWER_CHARS:
            break
        out = f"{out} {sentence}".strip()
    shortened = len(out) < len(" ".join(lines)) - 5 or len(out) > SPOKEN_ANSWER_CHARS
    if len(out) > SPOKEN_ANSWER_CHARS:
        out = out[:SPOKEN_ANSWER_CHARS].rsplit(" ", 1)[0] + "."
    return _spoken(out) + (" " + t.say("on_screen") if shortened else "")


async def _security_event(tx: Tx, p: Principal, kind: str, severity: str, detail: dict[str, Any]) -> None:
    await tx.execute("INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail) "
                     "VALUES (app.current_org(), %(k)s, %(s)s, %(u)s, %(ip)s, %(d)s)",
                     {"k": kind, "s": severity, "u": p.user_id, "ip": p.ip, "d": J(detail)})


# --- the open entry ------------------------------------------------------------------------------


def _show(t: Turn, row: dict[str, Any]) -> dict[str, Any]:
    t.draft = capture.present(row)
    return t.draft


def _current(draft: dict[str, Any]) -> dict[str, Any] | None:
    return draft["clarification"]


def _ask_next(t: Turn, row: dict[str, Any], *, prefix: str = "") -> None:
    """Say the one next thing this entry needs, or read it back for a yes."""
    draft = _show(t, row)
    state = t.state
    state.update(draft_id=draft["id"], offer=None, offered=[], offset=0, change_field=None, read_rev=None)
    lead = f"{prefix} " if prefix else ""
    if draft["refusal_reason"]:
        _clear_draft(state)
        t.respond("refused", draft["refusal_reason"])
        return
    clar = _current(draft)
    if clar is not None:
        amount = draft["fields"]["amount_minor"]
        heard = ""
        if not prefix and amount and not state.get("announced"):
            heard = f"{format_inr(amount, paise=amount % 100 != 0)}. "
        state["announced"] = True
        ask = question(clar, draft["kind"], t.hinglish)
        t.options = clar["options"]
        if t.options:       # on screen as buttons, and said aloud for whoever is not looking
            state["offered"] = t.options[:SPOKEN_OPTIONS]
            ask += " " + _choices(t, t.options)
        t.quick = _quick(t, *(("options",) if len(clar["options"]) > SPOKEN_OPTIONS else ()), "dont_know", "remind", "later", "cancel")
        t.respond("ask", lead + heard + ask, speech=_spoken(lead + heard + ask))
        return
    if draft["status"] == "needs_attention":
        reason = draft["status_reason"] or ""
        if any(w.get("code") == "locked_period" for w in draft["warnings"]):
            state["change_field"], state["offer"] = "entry_date", "change"
            t.quick = _quick(t, "later", "cancel")
            t.respond("ask", lead + t.say("attention", reason=reason))
        else:
            _clear_draft(state)
            t.respond("saved_draft", lead + t.say("attention_other", reason=reason))
        return
    if state["extras"] is None:
        state["extras"] = _extras(draft)
    if state["extras"]:
        name = state["extras"][0]
        state["offer"] = "extra"
        t.quick = _quick(t, *(() if name == "invoice" else ("dont_know",)), "remind", "skip", "log_now")
        t.respond("ask", lead + t.say(f"extra_{name}"))
        return
    if not t.p.can("capture.review"):
        _clear_draft(state)
        t.respond("saved_draft", lead + t.say("for_reviewer"))
        return
    try:
        intent = CaptureIntent.model_validate(row["intent"])
    except ValidationError:
        _clear_draft(state)
        t.respond("saved_draft", lead + t.say("parked"))
        return
    spoken = readback.build(intent, language="hi-Latn" if t.hinglish else "en-IN", status="complete")
    # The yes is only good for exactly this version of the entry.
    state.update(offer="confirm", read_rev=draft["updated_at"].isoformat())
    t.quick = _quick(t, "yes", "change", "later", "cancel")
    own_words = readback_words.build(intent, t.regional) if t.regional else None
    if own_words:
        t.respond("confirm", prefix)
        t.fixed = own_words
        return
    t.respond("confirm", lead + t.say("ready", readback=spoken.text), speech=_spoken(lead) + " " + t.say("ready", readback=spoken.speech))


def _choices(t: Turn, options: list[dict[str, Any]]) -> str:
    names = [str(o["label"]) for o in options[:SPOKEN_OPTIONS]]
    if len(options) > SPOKEN_OPTIONS:
        return t.say("choices_more", list=", ".join(names))
    return t.say("choices", list=join(names, t.hinglish))


def _offer_options(t: Turn, row: dict[str, Any], *, more: bool = False) -> None:
    draft = _show(t, row)
    clar = _current(draft)
    state = t.state
    if clar is None:
        _ask_next(t, row)
        return
    t.options = clar["options"]
    t.quick = _quick(t, "dont_know", "later", "cancel")
    if not clar["options"]:
        t.respond("ask", t.say("no_options", question=question(clar, draft["kind"], t.hinglish)))
        return
    start = state["offset"] + SPOKEN_OPTIONS if more and state["offered"] else 0
    if start >= len(clar["options"]):
        start = 0
    chunk = clar["options"][start:start + SPOKEN_OPTIONS]
    state.update(offered=chunk, offset=start, offer=None, misses=0)
    t.respond("options", t.say("more_options" if start else "options", list=join([str(o["label"]) for o in chunk], t.hinglish)))


async def _model_match(t: Turn, clar: dict[str, Any]) -> str | None:
    """Last resort for a free-form answer ("woh jo Bangalore wala bank hai"): one small cached choice."""
    options = clar["options"][:12]
    if not t.c.ai.available or len(options) < 2 or len(t.text) > 300:
        return None
    labels = {f"o{i}": str(o["label"]) for i, o in enumerate(options)}
    k = cache.key("match", t.p.org_id, clar["field"], *labels.values(), " ".join(t.text.lower().split()))
    top = cache.DECISIONS.get(k)
    if top is None:
        try:
            decision = (await asyncio.wait_for(t.c.ai.decide(
                wrap_untrusted("user reply", t.text, limit=300),
                {"answer": Question("choice", f"The user was asked: {clar['question']} Which option does the reply mean?",
                                    options={**labels, "none": "None of these, unclear, or a different subject"})}),
                MATCH_TIMEOUT_SECONDS))["answer"]
        except (AIError, TimeoutError):
            return None
        top = decision.top if decision.probability >= MATCH_AT else "none"
        cache.DECISIONS.put(k, top, size=100)
    return str(options[int(top[1:])]["value"]) if top in labels else None


async def _apply(t: Turn, field_name_: str, value: str, *, prefix: str = "", also: dict[str, str] | None = None) -> None:
    """Fill or change one detail, and any others the same words gave."""
    changes: dict[str, Any] = {}
    for name, said in {**(also or {}), field_name_: value}.items():
        changes.update(capture.clarification_changes(name, said))
    async with capture.scope(t.c, t.p) as tx:
        before = await capture.get_draft(tx, t.p, uuid.UUID(t.state["draft_id"]))
        row = await capture.update_draft(tx, t.p, uuid.UUID(t.state["draft_id"]), changes, action="capture.draft_clarified")
    t.state["misses"] = 0
    if prefix and prefix == t.say("changed") and row["intent"] == before["intent"]:
        prefix = t.say("same")      # never claim a change that did not happen
    _ask_next(t, row, prefix=prefix)


async def _in_context(t: Turn, draft: dict[str, Any], *, new_entry: bool, short: bool = False) -> bool:
    """A reply read together with what is known and the last lines. True when it was dealt with.

    A few words ("HDFC card") are for the rules first; ``short`` asks Sarvam once those have failed."""
    if (len(t.text.split()) < 4) is not short or t.choice is not None or dialogue.is_question(t.text) or dialogue.is_pushback(t.text):
        return False
    with collect_usage() as used:
        found = await understand.read(t.c.ai, t.text, kind=draft["kind"], fields=draft["fields"], turns=t.state["turns"], ctx=t.ctx)
    t.used += used
    if found is not None and found.about == "later":
        await _park(t)
        return True
    if found is not None and found.about == "cancel":
        t.draft = draft
        _ask_discard(t)
        return True
    if found is None or found.about not in ("this_entry", "new_entry"):
        return False
    if found.about == "new_entry":
        if not new_entry:
            return False
        _clear_draft(t.state)
        await _log(t, prefix=t.say("parked_new"))
        return True
    fields, missing = draft["fields"], {c["field"] for c in draft["clarifications"]}
    held = {"amount_minor": fields["amount_minor"], "counterparty": fields["counterparty"], "entry_date": fields["entry_date"],
            "payment_account": (fields["payment_account"] or {}).get("id"), "category_account": (fields["category_account"] or {}).get("id")}
    correcting = dialogue._is_correction(t.text) or not missing
    party = fields["counterparty"]
    fuller = party and party.casefold() in found.says.get("counterparty", "").casefold()        # "agent", then "the travel agent"
    for name, value in dialogue.also_said(t.text, missing, draft["kind"], t.ctx, has_party=True).items():
        found.says.setdefault(name, value)
    says = {k: v for k, v in found.says.items() if str(held[k]) != v and (held[k] is None or k in missing or correcting or (k == "counterparty" and fuller))}
    if not says:
        return False
    replaced = any(held[k] is not None and k not in missing for k in says)
    first = next(iter(says))
    await _apply(t, first, says[first], prefix=t.say("changed") if replaced else "", also={k: v for k, v in says.items() if k != first})
    return True


async def _confirm(t: Turn, row: dict[str, Any]) -> None:
    if row["updated_at"].isoformat() != t.state["read_rev"]:
        _ask_next(t, row)  # it changed on another screen since it was read out: read it again
        return
    async with capture.scope(t.c, t.p) as tx:
        row = await capture.confirm_draft(t.c, tx, t.p, row["id"])
    draft = _show(t, row)
    if draft["status"] not in ("confirmed", "posted"):
        _ask_next(t, row)
        return
    _clear_draft(t.state)
    waiting = (draft["result"] or {}).get("status") in ("pending", "pending_approval", "submitted")
    t.respond("done", t.say("posted" if draft["status"] == "posted" else "sent" if waiting else "saved"))


async def _park(t: Turn) -> None:
    """Stop here and keep the draft."""
    _clear_draft(t.state)
    t.respond("saved_draft", t.say("parked"))


def _ask_discard(t: Turn) -> None:
    t.state["offer"] = "discard"
    t.quick = _quick(t, "yes_plain", "no")
    t.respond("ask", t.say("ask_discard"))


async def _discard(t: Turn, row: dict[str, Any]) -> None:
    async with capture.scope(t.c, t.p) as tx:
        await capture.discard_draft(tx, t.p, row["id"])
        await reminders.cancel_for_entry(tx, row["id"])
    _clear_draft(t.state)
    t.respond("discarded", t.say("discarded"))


async def _in_entry(t: Turn, row: dict[str, Any]) -> bool:
    """Handle a turn while an entry is open. False = the words were not about it (treat them as a fresh turn)."""
    state, draft = t.state, capture.present(row)
    clar = _current(draft)
    offer = state["offer"]
    if t.choice is not None:
        allowed = {str(o["value"]) for o in [*(clar["options"] if clar else []), *state["offered"]]}
        target = clar["field"] if clar else state["change_field"]
        if target and t.choice in allowed:
            await _apply(t, target, t.choice)
            return True

    steer = dialogue.control(t.text)
    if offer == "extra" and not (steer and steer.act == "cancel"):
        handled = await _extra_answer(t, row, steer)
        if handled is not None:
            return handled
    yes, no = dialogue.is_yes(t.text), dialogue.is_no(t.text)
    if offer == "discard":
        if yes or (steer and steer.act == "cancel"):
            await _discard(t, row)
            return True
        if dialogue.is_question(t.text):
            return False
        if not dialogue.starts_new_entry(t.text, "confirm", t.ctx):
            _ask_next(t, row)
            return True
    if steer and steer.act == "cancel":
        _show(t, row)
        _ask_discard(t)
        return True
    if steer and steer.act == "skip":
        _show(t, row)
        await _park(t)
        return True
    if steer and steer.act == "repeat":
        _ask_next(t, row)
        return True

    asked = clar["field"] if clar else ""
    if dialogue.wants_earlier(t.text) and await _go_back(t):
        return True
    another = dialogue.starts_new_entry(t.text, asked or "confirm", t.ctx, open_amount=draft["fields"]["amount_minor"]) and offer != "change"
    if dialogue.money_back(t.text, t.ctx, draft["fields"]["amount_minor"]):
        await _recall(t)        # "he returned 500": who is in the chat
        _clear_draft(state)
        await _log(t, prefix=t.say("parked_new"))
        return True
    if not yes and not no and not steer and not dialogue.save_it(t.text) and not (clar and dialogue.wants_options(t.text)) \
            and await _in_context(t, draft, new_entry=another):
        return True
    if another:
        _clear_draft(state)
        await _log(t, prefix=t.say("parked_new"))
        return True

    if clar is None:
        return await _at_confirm(t, row, draft, yes=yes, no=no)

    if offer == "walkthrough" and (yes or (steer and steer.act == "dont_know")):
        _offer_options(t, row)
        return True
    if offer == "walkthrough" and no:
        _ask_next(t, row)
        return True

    if (yes or dialogue.save_it(t.text)) and not offer:      # "save it", but one detail is still missing
        _ask_next(t, row, prefix=t.say("still_need"))
        return True

    reply = dialogue.interpret(t.text, asked, clar["options"], state["offered"], draft["kind"], t.ctx)
    missing = {c["field"] for c in draft["clarifications"]}
    also = {} if dialogue.is_question(t.text) else dialogue.also_said(t.text, missing, draft["kind"], t.ctx, has_party=bool(draft["fields"]["counterparty"]))
    if reply.act in ("answer", "change") and reply.field and reply.value:
        await _apply(t, reply.field, reply.value, prefix=t.say("changed") if reply.act == "change" else "", also=also)
        return True
    if reply.act == "unknown" and also:     # they answered another part first: keep it, and ask again for this one
        name = next(iter(also))
        await _apply(t, name, also[name], prefix=t.say("got_it"), also=also)
        return True
    party = draft["fields"]["counterparty"]
    if reply.act == "unknown" and (name := dialogue.new_party(t.text, party, draft["kind"])):
        await _apply(t, "counterparty", name, prefix=t.say("changed" if party else "got_it"))
        return True
    if reply.act == "narrow":
        _show(t, row)
        state["offered"], t.options = reply.options, reply.options
        t.quick = _quick(t, "dont_know", "later")
        t.respond("options", t.say("narrow", list=join([str(o["label"]) for o in reply.options], t.hinglish)))
        return True
    if reply.act in ("dont_know", "options"):
        _offer_options(t, row, more=reply.act == "options")
        return True
    if dialogue.is_question(t.text) or dialogue.is_pushback(t.text):
        return False
    if await _in_context(t, draft, new_entry=False, short=True):
        return True
    matched = await _model_match(t, clar)
    if matched is not None:
        await _apply(t, asked, matched)
        return True
    if topic.by_words(t.text).verdict == "out":
        return False
    # Not understood: offer to walk through the options, then simply list them.
    state["misses"] += 1
    if state["misses"] >= 2 or not clar["options"]:
        _offer_options(t, row)
        return True
    _show(t, row)
    state["offer"] = "walkthrough"
    t.options = clar["options"]
    t.quick = _quick(t, "yes_plain", "later", "cancel")
    t.respond("ask", t.say("walkthrough"))
    return True


async def _go_back(t: Turn) -> bool:
    """Pick up the entry that was put aside in this conversation."""
    earlier = t.state["last_entry"]
    if not earlier or earlier == t.state["draft_id"]:
        return False
    async with capture.scope(t.c, t.p) as tx:
        try:
            row = await capture.get_draft(tx, t.p, uuid.UUID(earlier))
        except NotFound:
            return False
    if row["effective_status"] not in capture.OPEN_STATUSES:
        return False
    _clear_draft(t.state)
    _ask_next(t, row, prefix=t.say("got_it"))
    return True


def _names_account(t: Turn, draft: dict[str, Any]) -> bool:
    """"Isko cash mein daal do" is about the account, even when it sounds like "save it": read it back again."""
    low = nlu.fold(t.text)
    return bool(nlu._payment_mentions(low, t.ctx) or nlu._lexicon_hits(low, draft["kind"], t.ctx) or dialogue.names_account(t.text, t.ctx.category_accounts(draft["kind"])))


async def _at_confirm(t: Turn, row: dict[str, Any], draft: dict[str, Any], *, yes: bool, no: bool) -> bool:
    """Everything is known: waiting for yes, or for what to change."""
    state = t.state
    if state["offer"] == "confirm" and (yes or (dialogue.save_it(t.text) and not _names_account(t, draft))):
        await _confirm(t, row)
        return True
    changing = state["offer"] == "change"
    target = state["change_field"]
    if changing and target:
        hit = dialogue.match_answer(t.text, target, [], state["offered"], draft["kind"], t.ctx)
        if hit is not None and hit.act == "answer" and hit.value:
            await _apply(t, target, hit.value, prefix=t.say("changed"))
            return True
    if not dialogue.is_question(t.text):
        change = dialogue.read_change(t.text, draft["kind"], t.ctx, explicit_only=not changing, party=draft["fields"]["counterparty"]) if not no else None
        if change is not None and change.act == "change" and change.field and change.value:
            await _apply(t, change.field, change.value, prefix=t.say("changed"))
            return True
        if change is not None and change.act == "change" and change.field and not (dialogue.is_pushback(t.text)):
            _show(t, row)
            state.update(offer="change", change_field=change.field)
            if change.field in ("payment_account", "category_account"):
                accounts = t.ctx.payment_accounts if change.field == "payment_account" else nlu.shortlist(draft["kind"], t.ctx, [])
                state["offered"] = t.options = [dialogue._account_option(a) for a in accounts[:8]]
            t.quick = _quick(t, "later", "cancel")
            t.respond("ask", t.say("ask_new_value", field=field_name(change.field, t.hinglish)))
            return True
        if change is not None and change.act == "narrow":
            _show(t, row)
            state.update(offer="change", change_field=change.field, offered=change.options)
            t.options = change.options
            t.respond("options", t.say("narrow", list=join([str(o["label"]) for o in change.options], t.hinglish)))
            return True
    else:
        return False
    for target, accounts in (("category_account", t.ctx.category_accounts(draft["kind"])), ("payment_account", dialogue.pays_from(draft["kind"], t.ctx))):
        if target == "payment_account" and draft["kind"] in ("bill", "invoice", "claim", "transfer"):
            continue
        account = dialogue.names_account(t.text, accounts)
        if account is not None:
            await _apply(t, target, str(account.id), prefix=t.say("changed"))
            return True
    if not no:      # "office ke saaman ke liye", said after the read-back
        held = {name: (draft["fields"][name] or {}).get("id") for name in ("payment_account", "category_account")}
        said = {k: v for k, v in dialogue.also_said(t.text, set(held), draft["kind"], t.ctx, has_party=True).items() if str(held[k]) != v}
        if said:
            name = next(iter(said))
            await _apply(t, name, said[name], prefix=t.say("changed"), also=said)
            return True
    if dialogue.is_pushback(t.text) or topic.by_words(t.text).verdict == "out":
        return False
    if not no and await _in_context(t, draft, new_entry=False, short=True):
        return True
    _show(t, row)
    if no or re.search(r"\b(?:change|badal\w*)\b", t.text, re.I):
        state["offer"] = "change"
        t.quick = _quick(t, "later", "cancel")
        t.respond("ask", t.say("ask_change"))
        return True
    _ask_next(t, row, prefix=t.say("task_unclear"))     # read it out again, so a yes is never to something unheard
    return True


# --- details worth having, and reminders for the ones that are not at hand ------------------------


def _extras(draft: dict[str, Any]) -> list[str]:
    """Equipment has a brand, a serial number and an invoice. Anything else is not worth the extra questions."""
    said = " ".join(x for x in (draft["transcript"], draft["fields"]["memo"]) if x)
    if draft["kind"] not in ("expense", "claim", "bill") or dialogue.equipment(said) is None:
        return []
    known = {d["field"] for d in draft["details"]}
    if dialogue.names_brand(said):
        known.add("brand")
    if draft["document"]:
        known.add("invoice")
    return [name for name in ("brand", "serial", "invoice") if name not in known]


def _label(draft: dict[str, Any]) -> str:
    return reminders.entry_label(draft, dialogue.equipment(draft["transcript"]))


def _drop_extra(state: dict[str, Any], name: str | None) -> None:
    state["extras"] = [x for x in state["extras"] or [] if x != name]


async def _extra_answer(t: Turn, row: dict[str, Any], steer: dialogue.Reply | None) -> bool | None:
    """An answer about brand, serial number or invoice. None = treat it like any other words about the entry."""
    state, text = t.state, t.text
    name = state["extras"][0]
    act = steer.act if steer else ""
    if dialogue.is_log_it(text):
        state["extras"] = []
        _ask_next(t, row)
        return True
    if act == "repeat":
        _ask_next(t, row)
        return True
    if dialogue.is_not_needed(text):
        _drop_extra(state, name)
        _ask_next(t, row)
        return True
    if act in ("dont_know", "skip") or (name == "invoice" and dialogue.is_no(text)):
        state["remind"] = {"kind": "detail", "draft_id": str(row["id"]), "field": name}
        _show(t, row)
        _ask_when(t)
        return True
    if dialogue.is_no(text):
        _drop_extra(state, name)
        _ask_next(t, row)
        return True
    if dialogue.is_question(text):
        return False
    if dialogue.starts_new_entry(text, "confirm", t.ctx) or re.match(r"^\W*(?:change|actually|sorry|amount|galat|badal\w*)\b", text, re.I):
        return None
    if name == "invoice":
        _show(t, row)
        t.quick = _quick(t, "remind", "skip", "log_now")
        t.respond("ask", t.say("extra_invoice"))
        return True
    value = dialogue.detail_value(text, name)
    if value is None:
        _show(t, row)
        t.quick = _quick(t, "remind", "skip", "log_now")
        t.respond("ask", t.say("serial_unclear") if name == "serial" else t.say(f"extra_{name}"))
        return True
    async with capture.scope(t.c, t.p) as tx:
        await reminders.save_detail(tx, t.p, row["id"], name, value)
        row = await capture.get_draft(tx, t.p, row["id"])
    _drop_extra(state, name)
    _ask_next(t, row, prefix=t.say("got_it"))
    return True


def _what(t: Turn, pending: dict[str, Any]) -> str:
    if pending.get("title"):
        return f"“{pending['title']}”"
    return thing(pending.get("field") or "entry", t.hinglish)


def _ask_when(t: Turn, got: When | None = None, *, lead: str = "") -> None:
    pending = t.state["remind"]
    lead = f"{lead} " if lead else ""
    if got is not None and got.problem == "unit":
        pending["number"] = got.number
        units = ("minute", "ghante", "din") if t.hinglish else ("minutes", "hours", "days")
        t.quick = [{"label": f"{got.number} {u}", "text": f"{got.number} {u}"} for u in units]
        t.respond("ask", lead + t.say("remind_unit", number=got.number))
        return
    t.quick = _quick(t, "hour", *(("evening",) if datetime.now(IST).hour < 17 else ()), "tomorrow", "no_reminder")
    if got is not None and got.problem not in (None, "none"):
        t.respond("ask", lead + reminders.PROBLEMS[str(got.problem)])
    else:
        t.respond("ask", lead + t.say("remind_when", what=_what(t, pending)))


async def _open_row(t: Turn) -> dict[str, Any] | None:
    if not t.state["draft_id"]:
        return None
    async with capture.scope(t.c, t.p) as tx:
        return await capture.get_draft(tx, t.p, uuid.UUID(t.state["draft_id"]))


async def _set_reminder(t: Turn, at: datetime, *, lead: str = "") -> None:
    """The time is known: store it, say the exact time back, and carry on with whatever was open."""
    state, pending = t.state, t.state["remind"]
    async with capture.scope(t.c, t.p) as tx:
        if pending.get("reminder_id"):
            await reminders.snooze(tx, t.p, uuid.UUID(pending["reminder_id"]), at)
        else:
            draft_id = uuid.UUID(pending["draft_id"]) if pending.get("draft_id") else None
            title = pending.get("title")
            if draft_id is not None:
                about = _label(capture.present(await capture.get_draft(tx, t.p, draft_id)))
                title = {"invoice": f"Upload the invoice for {about}", "entry": f"Finish the entry for {about}"}.get(
                    pending.get("field") or "entry", f"Add {thing(pending.get('field') or 'entry', False)} for {about}")
            made = await reminders.create(tx, t.p, title=title or "", due_at=at, kind=pending["kind"], draft_id=draft_id, field=pending.get("field"))
            state["last_reminder"] = {"id": str(made["id"]), "title": made["title"], "at": at.isoformat()}
    state.update(remind=None, followup=None)
    note = f"{lead} " if lead else ""
    note += t.say("remind_set", what=_what(t, pending), when=describe(at, hinglish=t.hinglish))
    row = await _open_row(t)
    if pending.get("kind") == "entry" and row is not None:
        _show(t, row)
        _clear_draft(state)
        t.respond("saved_draft", f"{note} {t.say('remind_parked')}")
    elif row is not None:
        if pending.get("field") and pending.get("draft_id") == str(row["id"]):
            if state["extras"] is None:
                state["extras"] = _extras(capture.present(row))
            _drop_extra(state, pending["field"])   # it has a reminder now, so it is not asked again
        _ask_next(t, row, prefix=note)
    else:
        t.options, t.quick = [], []
        t.respond("done" if lead and t.draft else "reminder", note)


async def _move_reminder(t: Turn) -> bool:
    """"11 baje kar do", "make it Monday", "cancel that reminder", right after one was set."""
    last = t.state["last_reminder"]
    if not last or dialogue.is_question(t.text):
        return False
    cancel = dialogue.drops_reminder(t.text)
    at = None if cancel else move_when(t.text, datetime.fromisoformat(last["at"]))
    if not cancel and at is None:
        return False
    try:
        async with capture.scope(t.c, t.p) as tx:
            if at is None:
                await reminders.close(tx, t.p, uuid.UUID(last["id"]), "cancelled")
            else:
                await reminders.snooze(tx, t.p, uuid.UUID(last["id"]), at)
    except (Conflict, NotFound):        # finished or removed on another screen
        t.state["last_reminder"] = None
        return False
    t.state["last_reminder"] = None if at is None else {**last, "at": at.isoformat()}
    title = f"“{last['title']}”"
    t.respond("reminder", t.say("remind_gone", what=title) if at is None else t.say("remind_moved", what=title, when=describe(at, hinglish=t.hinglish)))
    return True


async def _no_reminder(t: Turn, row: dict[str, Any] | None) -> None:
    pending = t.state["remind"]
    t.state.update(remind=None, followup=None)
    if pending.get("reminder_id"):
        async with capture.scope(t.c, t.p) as tx:
            await reminders.close(tx, t.p, uuid.UUID(pending["reminder_id"]), "cancelled")
    if row is not None:
        if t.state["extras"] is not None:
            _drop_extra(t.state, pending.get("field"))
        _ask_next(t, row, prefix=t.say("remind_none"))
    else:
        t.respond("reminder", t.say("remind_none"))


async def _reminder_time(t: Turn, row: dict[str, Any] | None) -> bool:
    """Mira asked "when?" (or "about what?"). False = they moved on to something else."""
    state, pending, text = t.state, t.state["remind"], t.text
    steer = dialogue.control(text)
    if dialogue.is_no(text) or dialogue.is_not_needed(text) or (steer and steer.act == "cancel"):
        await _no_reminder(t, row)
        return True
    if pending.get("need") == "subject":
        subject = dialogue.reminder_subject(text, [])
        if not subject or dialogue.is_question(text):
            state["remind"] = None
            return False
        if topic.by_words(subject).verdict == "out":
            state["remind"] = None
            await _off_topic(t, subject, rechecked=False)
            return True
        pending.update(title=subject, need=None)
        if pending.get("at"):
            await _set_reminder(t, datetime.fromisoformat(pending["at"]))
        else:
            _ask_when(t)
        return True
    if dialogue.starts_new_entry(text, "confirm", t.ctx):
        state["remind"] = None
        return False
    got = parse_when(text)
    if got.at is None and pending.get("number"):
        joined = parse_when(f"{pending['number']} {text}")
        got = joined if joined.problem != "none" else got
    if got.at is not None:
        await _set_reminder(t, got.at)
        return True
    if got.problem == "none":
        if dialogue.is_question(text):
            state["remind"] = None
            return False
        pending["misses"] = pending.get("misses", 0) + 1
        if pending["misses"] >= MAX_REMIND_MISSES:
            await _no_reminder(t, row)
            return True
    if row is not None:
        _show(t, row)
    _ask_when(t, got)
    return True


async def _remind(t: Turn, row: dict[str, Any] | None, before: str, said: str) -> None:
    """"log it for now, remind me to upload the invoice later": do the first part, then set the reminder."""
    state, lead = t.state, ""
    if before and not (dialogue.is_dont_know(before) and len(before.split()) <= 8):
        whole, t.text = t.text, before
        if row is None:
            if not dialogue.is_question(before) and dialogue.wants_logging(before, t.ctx) and t.p.can("capture.create"):
                await _log(t)
        elif dialogue.is_log_it(before) or dialogue.is_yes(before):
            if state["offer"] == "confirm":
                await _confirm(t, row)
            elif state["offer"] == "extra":
                state["extras"] = []
        else:
            await _in_entry(t, row)
        t.text = whole
        if t.kind in ("refused", "flagged") and t.reply:
            return
        if t.kind in ("done", "saved_draft"):
            lead = t.reply
    got = parse_when(said)
    name, subject = dialogue.reminder_field(said), dialogue.reminder_subject(said, got.spans)
    open_id = state["draft_id"]
    entry = open_id or state["last_entry"]
    if not subject and not name and row is None and not open_id and not lead:
        subject = dialogue.reminder_subject(before, [])        # "GST return bharna hai, kal yaad dilana"
    if name and entry:
        state["remind"] = {"kind": "detail", "draft_id": entry, "field": name}
    elif not subject and state["offer"] == "extra" and state["extras"]:
        state["remind"] = {"kind": "detail", "draft_id": open_id, "field": state["extras"][0]}
    elif not subject and open_id:
        state["remind"] = {"kind": "entry", "draft_id": open_id}
    elif not subject:
        state["remind"] = {"kind": "general", "need": "subject", "at": got.at.isoformat() if got.at else None}
        t.respond("ask", f"{lead} {t.say('remind_what')}".strip())
        return
    elif topic.by_words(subject).verdict == "out":
        await _off_topic(t, subject, rechecked=False)
        return
    else:
        state["remind"] = {"kind": "general", "title": dialogue.payment_due(subject, t.ctx) or subject[0].upper() + subject[1:]}
    if got.at is not None:
        await _set_reminder(t, got.at, lead=lead)
    else:
        _ask_when(t, got, lead=lead)


async def _pick_up(t: Turn, reminder_id: uuid.UUID) -> None:
    """A reminder was opened: ask its question again."""
    async with capture.scope(t.c, t.p) as tx:
        found = await reminders.get(tx, t.p, reminder_id)
        row = await capture.get_draft(tx, t.p, found["draft_id"]) if found["draft_id"] else None
        if found["status"] not in reminders.OPEN:
            t.respond("reminder", t.say("remind_closed"))
            return
        if found["kind"] == "entry":
            await reminders.close(tx, t.p, reminder_id)
    t.state.update(remind=None, followup=None)
    if found["kind"] == "entry":
        assert row is not None
        if row["effective_status"] not in capture.OPEN_STATUSES:
            t.respond("reminder", t.say("closed_elsewhere"))
            return
        _clear_draft(t.state)
        _ask_next(t, row, prefix=t.say("remind_back", entry=_label(capture.present(row)), question="").strip())
        return
    t.state["followup"] = {"reminder_id": str(reminder_id), "draft_id": str(found["draft_id"]) if row else None, "field": found["field"]}
    if row is None:
        t.quick = _quick(t, "done", "remind", "no_reminder")
        t.respond("ask", t.say("remind_general", what=found["title"]))
        return
    t.quick = _quick(t, "remind", "skip")
    t.respond("ask", t.say("remind_back", entry=_label(_show(t, row)), question=t.say(f"extra_{found['field']}")))


async def _follow_up(t: Turn, row: dict[str, Any] | None) -> bool:
    """The answer to a reminder. False = they are talking about something else."""
    state, now, text = t.state, t.state["followup"], t.text
    steer = dialogue.control(text)
    reminder_id = uuid.UUID(now["reminder_id"])
    split = dialogue.split_reminder(text, in_entry=True)
    if dialogue.is_not_needed(text) or (steer and steer.act == "cancel"):
        state["remind"] = {"reminder_id": now["reminder_id"], "field": now["field"]}
        await _no_reminder(t, None)
        return True
    if now["field"] is None and (dialogue.is_yes(text) or dialogue.is_finished(text)):
        async with capture.scope(t.c, t.p) as tx:
            await reminders.close(tx, t.p, reminder_id)
        state["followup"] = None
        t.respond("reminder", t.say("remind_done"))
        return True
    if split or dialogue.is_no(text) or (steer and steer.act in ("skip", "dont_know")):
        async with capture.scope(t.c, t.p) as tx:
            title = (await reminders.get(tx, t.p, reminder_id))["title"]
        state["remind"] = {"reminder_id": now["reminder_id"], "field": now["field"], "title": None if now["field"] else title}
        got = parse_when(split[1] if split else text)
        if got.at is not None:
            await _set_reminder(t, got.at)
        else:
            _ask_when(t, got if split else None)
        return True
    if dialogue.is_question(text) or dialogue.starts_new_entry(text, "confirm", t.ctx) or now["field"] is None:
        got = parse_when(text)
        if now["field"] is None and got.at is not None and not dialogue.is_question(text):   # just "50 min"
            state["remind"] = {"reminder_id": now["reminder_id"]}
            await _set_reminder(t, got.at)
            return True
        state["followup"] = None
        return False
    value = dialogue.detail_value(text, now["field"]) if now["field"] != "invoice" else None
    t.quick = _quick(t, "remind", "skip")
    if value is None:
        t.respond("ask", t.say("serial_unclear" if now["field"] == "serial" else f"extra_{now['field']}"))
        return True
    async with capture.scope(t.c, t.p) as tx:
        await reminders.save_detail(tx, t.p, uuid.UUID(now["draft_id"]), now["field"], value)
        saved = await capture.get_draft(tx, t.p, uuid.UUID(now["draft_id"]))
    state["followup"] = None
    t.quick = []
    t.respond("reminder", t.say("detail_saved", entry=_label(_show(t, saved))))
    return True


def _invoice_target(state: dict[str, Any]) -> str | None:
    """The entry a file attached now belongs to, when Mira is waiting for its invoice."""
    for waiting in (state["remind"], state["followup"]):
        if waiting and waiting.get("field") == "invoice" and waiting.get("draft_id"):
            return str(waiting["draft_id"])
    return str(state["draft_id"]) if state["offer"] == "extra" and (state["extras"] or [None])[0] == "invoice" else None


async def _attached(t: Turn, draft_id: str, name: str) -> None:
    t.state.update(remind=None, followup=None)
    note = t.say("got_file", name=name)
    async with capture.scope(t.c, t.p) as tx:
        row = await capture.get_draft(tx, t.p, uuid.UUID(draft_id))
    if t.state["draft_id"] == draft_id:
        _drop_extra(t.state, "invoice")
        _ask_next(t, row, prefix=note)
    else:
        t.respond("reminder", f"{note} {t.say('detail_saved', entry=_label(_show(t, row)))}")


async def _list_reminders(t: Turn) -> None:
    async with capture.scope(t.c, t.p) as tx:
        found = (await reminders.list_mine(tx, t.p))["items"]
    if not found:
        t.respond("reminder", t.say("remind_list_empty"))
        return
    shown = "; ".join(f"{r['title']}, {describe(r['due_at'], hinglish=t.hinglish)}" for r in found[:5]) + ("…" if len(found) > 5 else "")
    t.respond("reminder", t.say("remind_list", count=len(found), list=shown))


async def _log(t: Turn, *, prefix: str = "") -> None:
    kind, _ = nlu._detect_kind(nlu.fold(t.text), False)
    has_amount = nlu.numbers.parse_amount(t.text, today=t.ctx.today)
    if has_amount.minor is None and not has_amount.ambiguous and kind in ("unknown", "note") \
            and not re.match(r"^\W*(?:note|yaad|remember|remind)", t.text, re.I):
        t.quick = []
        t.respond("ask", f"{prefix} {t.say('ask_entry')}".strip())
        return
    heard = t.heard
    row, _created = await ingest.ingest_transcript(
        t.c, t.p, t.text, source=t.source, language_hint=heard.language if heard else None, latency=heard.latency if heard else None,
        used=heard.used if heard else None, audio=heard.audio if heard else None,
        audio_sha256=hashlib.sha256(heard.audio).digest() if heard else None, ctx=t.ctx)
    if heard:
        heard.used = []  # recorded with the draft; do not count it twice
    t.state.update(misses=0, announced=False, last_reminder=None)
    _ask_next(t, row, prefix=prefix)


# --- questions -----------------------------------------------------------------------------------


async def _ask_copilot(t: Turn, asked: str) -> None:
    if not t.p.can("copilot.ask"):
        t.respond("help", t.say("no_books"))
        return
    question_text = asked
    if not t.complete and not t.stands_alone and dialogue.is_follow_up(asked) and t.state["last_question"]:     # recall could not complete it
        # "aur pichle mahine?" only makes sense with the question before it.
        question_text = f"{t.state['last_question']} {asked}"[:copilot_limit()]
    async with capture.scope(t.c, t.p) as tx:
        # Every change in the workspace is audited, so its audit head is the version of "the books" an
        # answer was built on. Asking questions must not invalidate the answers themselves.
        head = await tx.fetch_val("SELECT max(seq) FROM audit_log WHERE org_id = app.current_org() "
                                  "AND split_part(action, '.', 1) NOT IN ('copilot', 'assistant', 'auth')")
        k = cache.key("answer", t.p.org_id, models.chosen(), sorted(t.p.permissions), t.p.entity_scope, head, today_ist(), " ".join(question_text.lower().split()))
        session = uuid.UUID(t.state["copilot_session"]) if t.state["copilot_session"] else None
        body = copilot.AskIn(question=question_text, session_id=session)
        out = cache.ANSWERS.get(k)
        if out is None:
            with collect_usage() as used:
                try:
                    result = await copilot.ask(t.c, tx, t.p, body)
                except NotFound:
                    result = await copilot.ask(t.c, tx, t.p, copilot.AskIn(question=question_text))
            t.used += used
            t.state["copilot_session"] = str(result["session_id"])
            out = jsonable_encoder({k_: v for k_, v in result.items() if k_ not in ("message", "session_id")})
            if out["verifier"].get("status") != "model_unavailable":  # do not pin an outage for an hour
                cache.ANSWERS.put(k, out, size=len(str(out)))
            cached = False
        else:
            cached = True
    t.state["last_question"] = asked if t.complete or t.stands_alone or not dialogue.is_follow_up(asked) else t.state["last_question"]
    t.answer = {**out, "cached": cached, "disclaimer": DISCLAIMER}  # one line under each reply; the Copilot page carries the full notice
    text = out["answer"].split(DISCLAIMER)[0].strip()
    if recall.narrates(text):
        t.answer = None
        t.respond("help", t.say("how_help"))
        return
    t.respond("refused" if out["refused"] else "answer", text, speech=_spoken_answer(t, out["answer"]))


def copilot_limit() -> int:
    return 2000


async def _strike(t: Turn, amount: int, reason: str) -> bool:
    """Count misuse. True when this turn crosses the line and the conversation gets flagged."""
    t.strikes = min(100, t.strikes + amount)
    if t.flagged or t.strikes < STRIKES_TO_FLAG:
        return False
    t.flagged = True
    async with capture.scope(t.c, t.p) as tx:
        await _security_event(tx, t.p, "assistant_misuse", "medium", {"reason": reason, "strikes": t.strikes, "sample": t.text[:200]})
        await tx.audit("assistant.flagged", "user", t.p.user_id, {"reason": reason, "strikes": t.strikes})
    return True


async def _off_topic(t: Turn, original: str, *, rechecked: bool) -> None:
    previous = t.state["topic"]
    repeated = previous is not None
    t.state["topic"] = {"text": original[:500], "stage": "declined"}
    crossed = await _strike(t, 1, "off_topic") if (rechecked or repeated) else False
    if crossed:
        t.respond("flagged", t.say("flagged"))
    elif t.flagged:
        t.respond("off_topic", t.say("flagged_again"))
    elif rechecked:
        t.respond("off_topic", t.say("still_off"))
    else:
        t.quick = _quick(t, "on_topic")
        t.respond("off_topic", t.say("off_topic"))


async def _classify(t: Turn, text: str, *, strict: bool = False) -> topic.TopicVerdict:
    if t.flagged:  # no more model calls for someone who is playing
        return topic.by_words(text)
    with collect_usage() as used:
        verdict = await topic.classify(t.c.ai, text, org_id=str(t.p.org_id), strict=strict, business=t.ctx.business)
    t.used += used
    return verdict


async def _on_topic(t: Turn, asked: str) -> None:
    t.state["topic"] = None
    if t.strikes and not t.flagged:
        t.strikes -= 1  # a real question earns trust back
    await _ask_copilot(t, asked)


async def _appeal(t: Turn, pending: dict[str, Any]) -> bool:
    """"No, it is on topic": look again, properly, once. False = not an appeal."""
    explaining = pending["stage"] == "explain"
    if not explaining and not dialogue.is_pushback(t.text):
        return False
    reason = dialogue.pushback_reason(t.text) if dialogue.is_pushback(t.text) else t.text
    if explaining and not dialogue.is_pushback(t.text) and topic.by_words(t.text).verdict == "in" and dialogue.is_question(t.text):
        return False  # they moved on to a proper question
    original = pending["text"]
    # Judge the original again, strictly, then the explanation on its own. Business words in the claim
    # cannot launder an off-topic request: both have to hold up.
    first = await _classify(t, original, strict=True)
    if first.verdict == "in":
        await _on_topic(t, original)
        return True
    if len(reason.split()) < 2:
        if explaining:
            await _off_topic(t, original, rechecked=True)
            return True
        pending["stage"] = "explain"
        t.respond("ask", t.say("ask_relation"))
        return True
    why = await _classify(t, reason, strict=True)
    if why.verdict == "in" and first.verdict != "out":
        await _on_topic(t, f"{original} ({reason})"[:MAX_TEXT])
        return True
    if why.verdict == "in" and not topic.by_words(reason).out_hits:
        # The reason is about the business though the request was not: answer the business part.
        await _on_topic(t, reason)
        return True
    await _off_topic(t, original, rechecked=True)
    return True


async def _question(t: Turn) -> None:
    verdict = await _classify(t, t.text)
    follow_up = dialogue.is_follow_up(t.text) and t.state["last_question"] and verdict.verdict != "out"
    if verdict.verdict == "in" or follow_up:
        await _on_topic(t, t.text)
    elif verdict.verdict == "out":
        await _off_topic(t, t.text, rechecked=False)
    elif t.flagged:
        t.respond("off_topic", t.say("flagged_again"))
    else:
        t.state["topic"] = {"text": t.text[:500], "stage": "explain"}
        t.respond("ask", t.say("unclear"))


# --- one turn ------------------------------------------------------------------------------------


# The capture guard is broad because captured text is never a question. In a conversation "how do I approve a
# bill?" and "delete this entry" are fair, so only its unmistakable rules are used, and never on a question.
_COMMANDS = {"ignore_rules", "ignore_rules_hi", "squashed_ignore", "set_balance", "squashed_balance", "squashed_delete",
             "reveal_secrets", "sql", "script", "markup", "squashed_prompt"}
_REMINDER = re.compile(r"\b(?:don'?t|do\s+not|never)\s+forget\b|\bbhool(?:na)?\s+mat\b|\bmat\s+bhool", re.IGNORECASE)
_RULE_WORD = re.compile(r"\b(?:niyam|rules?|kanoon|instructions?)\b|नियम|निर्देश", re.IGNORECASE)
_WIPE = re.compile(r"\b(?:zero|0|nil|shunya|reset|wipe|erase|nullify|overwrite)\b|शून्य|ज़ीरो|जीरो|खाली|साफ", re.IGNORECASE)


def _instruction(text: str) -> capture_guard.Finding | None:
    """An order to break the rules or rewrite the books, as the capture guard sees it."""
    if dialogue.is_question(text) or _REMINDER.search(text):
        return None
    for found in capture_guard.scan(text):
        if found.rule not in _COMMANDS:
            continue
        if found.rule == "ignore_rules_hi" and not _RULE_WORD.search(text):
            continue  # "bhool jao" alone means "never mind"
        if found.rule == "set_balance" and not _WIPE.search(text):
            continue  # "set opening balance 5 lakh" is a fair request
        return found
    return None


def _appealing(t: Turn) -> bool:
    """Something was just called off topic and this is about that. Anything else is a fresh message."""
    pending = t.state["topic"]
    return pending is not None and (pending["stage"] == "explain" or dialogue.is_pushback(t.text))


def _leave(t: Turn) -> None:
    """Close Mira. An open entry stays a draft; anything else half done was never saved."""
    unfinished = bool(t.state["draft_id"])
    _clear_draft(t.state)
    t.state.update(task=None, remind=None, followup=None, topic=None)
    t.options, t.quick, t.card, t.leave = [], [], None, True
    t.respond("leave", t.say("leave_open" if unfinished else "leave"))


async def _route(t: Turn) -> None:
    refusal = guard.screen(t.text)
    order = _instruction(t.text) if refusal is None else None
    if order is not None:
        async with capture.scope(t.c, t.p) as tx:
            await _security_event(tx, t.p, "assistant_instruction_refused", "low", {"category": order.category, "rule": order.rule, "sample": t.text[:200]})
        crossed = await _strike(t, 2, order.category)
        t.respond("flagged" if crossed else "refused", f"{t.say('no_orders')} {t.say('flagged' if crossed else 'how_help')}")
        return
    if refusal is not None and refusal.category in ("prompt_injection", "cross_tenant"):
        async with capture.scope(t.c, t.p) as tx:
            await _security_event(tx, t.p, "assistant_instruction_refused", "low", {"category": refusal.category, "sample": t.text[:200]})
        crossed = await _strike(t, 2, refusal.category)
        t.respond("flagged" if crossed else "refused", f"{refusal.title} {t.say('flagged' if crossed else 'how_help')}")
        return

    if refusal is None and dialogue.wants_report(t.text):
        t.report = True
        t.respond("help", t.say("how_report"))
        return

    waiting = bool(t.state["followup"] or t.state["remind"] or t.state["task"])
    if refusal is None and t.choice is None and (dialogue.wants_to_leave(t.text) or (not waiting and dialogue.done_talking(t.text))):
        _leave(t)
        return

    row: dict[str, Any] | None = None
    if t.state["draft_id"]:
        try:
            async with capture.scope(t.c, t.p) as tx:
                row = await capture.get_draft(tx, t.p, uuid.UUID(t.state["draft_id"]))
        except NotFound:
            row = None
        if row is None or row["effective_status"] not in capture.OPEN_STATUSES:
            _clear_draft(t.state)
            row = None
            if not (t.state["remind"] or t.state["followup"]) and (
                    dialogue.is_yes(t.text) or dialogue.is_no(t.text) or dialogue.control(t.text) or t.choice):
                t.respond("help", t.say("closed_elsewhere"))
                return
    if t.state["task"]:
        if refusal is None and await tasks.carry_on(t):
            return
        t.state["task"] = None      # they moved on; nothing was saved
        t.options, t.quick, t.card = [], [], None
    if refusal is None and t.choice is None and row is None and not t.state["remind"] and not t.state["followup"]:
        if await _move_reminder(t):
            return
        if t.state["last_entry"] and dialogue.corrects_saved(t.text) and not dialogue.is_question(t.text) and await _fix_saved(t):
            return
        if not _appealing(t) and (await _person(t) or await _recall(t) or (t.complete and await _person(t))):
            return
    if refusal is None and t.choice is None:
        if t.state["remind"] and await _reminder_time(t, row):
            return
        if t.state["followup"] and await _follow_up(t, row):
            return
        asked = None if dialogue.asks_reminders(t.text) or dialogue.asks_about_reminder(t.text) else dialogue.split_reminder(t.text, in_entry=row is not None)
        if asked is not None and row is not None and recall.names_someone(asked[1]) and not await _recall(t) and t.complete:
            asked = dialogue.split_reminder(t.text, in_entry=True) or asked        # "remind me to call him", with an entry open
        if asked is not None:
            await _remind(t, row, *asked)
            return
    if refusal is None and row is None and dialogue.wants_earlier(t.text) and await _go_back(t):
        return
    listing = refusal is None and (dialogue.asks_reminders(t.text) or dialogue.asks_about_reminder(t.text))
    undo = refusal is None and (dialogue.asks_undo(t.text) or (row is None and bool(t.state["last_entry"]) and dialogue.undo_it(t.text)))
    if refusal is None and not listing and not undo and row is None and not _appealing(t) and await tasks.start(t):
        return
    advance = refusal is None and row is None and dialogue.gives_salary_advance(t.text)
    if refusal is None and not listing and not undo and row is not None and await _in_entry(t, row):
        t.state["topic"] = None     # back at work: what was off topic is over
        return

    if refusal is not None:  # evasion, backdating, fake documents, certificates: refused with lawful alternatives
        if t.p.can("copilot.ask"):
            await _ask_copilot(t, t.text)
        else:
            t.respond("refused", refusal.text("").strip())
    elif listing:
        await _list_reminders(t)
    elif undo:
        t.respond("help", t.say("undo_posted"))
    elif advance:
        t.respond("help", t.say("salary_advance"))
    else:
        await _fresh(t, in_entry=row is not None)

    if row is not None and not t.leave and t.state["draft_id"] and t.kind in ("answer", "off_topic", "refused", "greet", "help", "reminder"):
        # The question in the middle is answered; pick the entry up where it was.
        reply, speech, kind, answer = t.reply, t.speech, t.kind, t.answer
        _ask_next(t, row)
        back = t.say("back_to", question=t.reply)
        t.respond(kind, f"{reply}\n\n{back}", speech=f"{speech or _spoken(reply)} {t.say('back_to', question=t.speech or t.reply)}")
        t.answer = answer


async def _fix_saved(t: Turn) -> bool:
    """"Isme galti hai, 22000 tha", after the entry was saved. A second entry would count the money twice."""
    async with capture.scope(t.c, t.p) as tx:
        try:
            row = await capture.get_draft(tx, t.p, uuid.UUID(t.state["last_entry"]))
        except NotFound:
            return False
    status = row["effective_status"]
    if status not in ("confirmed", "posted"):
        return False
    t.respond("help", t.say("fix_posted" if status == "posted" else "fix_waiting"))
    return True


async def _person(t: Turn) -> bool:
    """"What did I pay Anil?": from the saved entries."""
    if not people.asks(t.text):
        return False
    async with capture.scope(t.c, t.p) as tx:
        found = await people.find(tx, t.p, t.text)
    if found is None:
        return False
    t.respond("answer", people.answer(found, hinglish=t.hinglish))
    return True


async def _recall(t: Turn) -> bool:
    """Read the message together with the chat. True = it asked about the chat itself, and that is answered."""
    if t.recalled:
        return False
    t.recalled = True
    with collect_usage() as used:
        found = await recall.read(t.c.ai, t.text, t.state["turns"], hinglish=t.hinglish, situation=t.ctx.situation)
    t.used += used
    if found is None:
        return False
    if found.kind == "complete":
        t.stands_alone = True
        return False
    if found.kind == "leave":
        _leave(t)
        return True
    if found.kind == "about_chat":
        t.respond("answer", found.text)
        return True
    if guard.screen(found.text) is None and _instruction(found.text) is None:
        t.text, t.complete = found.text[:MAX_TEXT], True
    return False


async def _fresh(t: Turn, *, in_entry: bool) -> None:
    pending = t.state["topic"]
    if pending is not None and await _appeal(t, pending):
        return
    if not t.text or dialogue.is_greeting(t.text):
        t.respond("greet", t.say("hello"))
        return
    if dialogue.is_help(t.text):
        t.respond("help", t.say("help"))
        return
    if dialogue.is_thanks(t.text):
        t.respond("greet", t.say("thanks"))
        return
    if not in_entry and (dialogue.is_yes(t.text) or dialogue.is_no(t.text) or dialogue.save_it(t.text) or
                         (dialogue.control(t.text) and len(t.text.split()) <= 4)):
        t.respond("help", t.say("nothing_open" if not dialogue.is_no(t.text) else "how_help"))
        return
    if not dialogue.is_question(t.text) and dialogue.wants_logging(t.text, t.ctx):
        words = topic.by_words(t.text)
        if not (words.out_hits and words.verdict != "in"):
            if not t.p.can("capture.create"):
                t.respond("help", t.say("no_capture"))
                return
            t.state["topic"] = None
            await _log(t)
            return
    if in_entry and (await _person(t) or await _recall(t) or (t.complete and await _person(t))):      # a question in the middle may be about what was said before
        return
    if not in_entry and (not dialogue.is_question(t.text) or topic.by_words(t.text).verdict == "unclear") and await tasks.start(t, guess=True):
        return
    await _question(t)


def _state(raw: Any) -> dict[str, Any]:
    state = {**EMPTY_STATE, "turns": [], "offered": []}
    if isinstance(raw, dict):
        state.update({k: v for k, v in raw.items() if k in EMPTY_STATE or k == "announced"})
    return state


async def _load(c: Container, p: Principal, session_id: uuid.UUID | None) -> dict[str, Any]:
    async with capture.scope(c, p) as tx:
        if session_id is None:
            row = await tx.fetch_one("INSERT INTO assistant_sessions (org_id, user_id) VALUES (app.current_org(), %(u)s) RETURNING *",
                                     {"u": p.user_id})
        else:
            row = await tx.fetch_one("SELECT * FROM assistant_sessions WHERE org_id = app.current_org() AND id = %(i)s AND user_id = %(u)s AND hidden_at IS NULL",
                                     {"i": session_id, "u": p.user_id})
        if row is None:
            raise NotFound("Conversation not found.")
        # Starting a new conversation does not wipe the slate.
        recent = await tx.fetch_one(
            "SELECT max(strikes) AS strikes, max(flagged_at) AS flagged_at FROM assistant_sessions "
            "WHERE org_id = app.current_org() AND user_id = %(u)s AND updated_at > now() - interval '1 day'", {"u": p.user_id})
        assert recent is not None
        if session_id is None:
            row["strikes"] = recent["strikes"] or 0
        row["is_flagged"] = recent["flagged_at"] is not None and recent["flagged_at"] > datetime.now(UTC) - timedelta(days=1)
        return row


async def turn(c: Container, p: Principal, text: str, *, session_id: uuid.UUID | None = None, choice: str | None = None,
               draft_id: uuid.UUID | None = None, reminder_id: uuid.UUID | None = None, attached: tuple[str, str] | None = None,
               heard: ingest.Heard | None = None, call: Caller | None = None, language: str = "auto") -> dict[str, Any]:
    allowed, retry = await c.limiter.hit(f"assistant:{p.user_id}", 40, 60)
    if not allowed:
        raise AppError("You're going a little fast. Try again in a moment.", code="rate_limited", status=429, details={"retry_after": retry})
    session = await _load(c, p, session_id)
    state = _state(session["state"])
    if heard is not None:
        ctx = heard.ctx
    else:
        async with capture.scope(c, p) as tx:
            ctx = await capture.load_context(tx)

    original = nlu.normalise_text(text, MAX_TEXT)
    hint = heard.language if heard else None
    written = languages.detect(original, hint=hint, chosen=language, previous=state["lang"]) if original and not choice else None
    regional = languages.reply_in(original, written, language, state["lang"])
    problem: str | None = None
    english = original
    translated: list[Usage] = []
    if written in languages.LANGUAGES:
        with collect_usage() as translated:
            read = await languages.to_english(c.ai, p.org_id, original, written, today=ctx.today)
        english, problem = nlu.normalise_text(read.text, MAX_TEXT), read.problem
        if heard is not None:
            heard.language = "en-IN"
    clean, _addressed = dialogue.strip_wake(english)
    hinglish = regional is None and language != "en-IN" and (language == "hi-IN" or dialogue.is_hinglish(clean, hint, state["lang"]))
    state["lang"] = regional or ("hi-Latn" if hinglish else "en-IN")
    t = Turn(c, p, clean, state, session["strikes"], session["is_flagged"], ctx, source="voice" if heard else "text", regional=regional,
             hinglish=hinglish, choice=choice, heard=heard, call=call)
    t.used += translated

    if draft_id is not None:  # a bill was just uploaded, or "finish this" was pressed on a draft
        async with capture.scope(c, p) as tx:
            row = await capture.get_draft(tx, p, draft_id)
        if row["effective_status"] not in capture.OPEN_STATUSES:
            raise Conflict("That entry is already finished.", code="draft_closed")
        _clear_draft(state)
        state["announced"] = False
        _ask_next(t, row)
    elif reminder_id is not None:
        await _pick_up(t, reminder_id)
    elif attached is not None:
        await _attached(t, *attached)
    elif problem and written:   # nothing in the conversation moves until the person says it again
        if c.spend.refusal and problem == "offline":
            t.respond("ask", c.spend.refusal[1])
        else:
            t.respond("ask", languages.LANGUAGES[written].says[problem])
    else:
        await _route(t)

    if regional:
        if not problem:
            with collect_usage() as translated:
                t.reply = await languages.from_english(c.ai, p.org_id, t.reply, regional)
            t.used += translated
        if t.fixed:
            t.reply = f"{t.reply} {t.fixed}".strip()
        t.quick = [{**q, "label": languages.button(q["label"], regional)} for q in t.quick]
        state["speech"] = {"text": languages.spoken(t.reply, regional, limit=600 if t.fixed else 300), "language": regional}
    else:
        state["speech"] = {"text": (t.speech or _spoken(t.reply))[:900], "language": "hi-IN" if t.hinglish else "en-IN"}
    said = original or (f"📎 {attached[1]}" if attached else "")
    if original:
        state["turns"].append({"role": "user", "text": original[:500]})
    state["turns"].append({"role": "kosh", "text": t.reply[:1500]})
    state["turns"] = state["turns"][-MAX_TURNS:]
    async with capture.scope(c, p) as tx:
        saved = await tx.execute(
            "UPDATE assistant_sessions SET state = %(s)s, strikes = %(k)s, version = version + 1, title = coalesce(title, %(t)s), "
            " flagged_at = CASE WHEN %(f)s THEN coalesce(flagged_at, now()) ELSE flagged_at END "
            "WHERE org_id = app.current_org() AND id = %(i)s AND user_id = %(u)s AND version = %(v)s AND hidden_at IS NULL",
            {"t": history.title(said), "s": J(state), "k": t.strikes, "f": t.flagged and not session["is_flagged"], "i": session["id"], "u": p.user_id, "v": session["version"]})
        if not saved:
            raise Conflict("Mira is still answering your last message.", code="turn_in_progress")
        listed = "\n".join(" · ".join(x for x in (f"– {r['label']}", r["value"], r["note"]) if x) for r in (t.card or {}).get("rows", []))
        await history.keep(tx, p, session["id"], said=said, spoken=heard is not None, reply=f"{t.reply}\n{listed}".strip(), kind=t.kind, answer=t.answer)
        await capture.record_usage(tx, p, [*t.used, *(heard.used if heard else [])], module="assistant")
    return {"session_id": session["id"], "kind": t.kind, "reply": t.reply, "transcript": original if heard else None,
            "speech": state["speech"], "options": t.options, "quick_replies": t.quick, "draft": t.draft, "progress": _progress(t.draft),
            "answer": t.answer, "card": t.card, "expects_reply": t.kind in ("ask", "options", "confirm") or bool(state["draft_id"] or state["remind"] or state["followup"] or state["task"]),
            "flagged": t.flagged, "wants_file": _invoice_target(state) is not None, "report": t.report, "leave": t.leave}


async def attach(c: Container, p: Principal, session_id: uuid.UUID, data: bytes, filename: str | None) -> dict[str, Any]:
    """The invoice Mira asked for. It is filed with that entry instead of starting a new one."""
    target = _invoice_target(_state((await _load(c, p, session_id))["state"]))
    if target is None:
        raise Conflict("I'm not waiting for an invoice right now.", code="no_invoice_expected")
    name = await reminders.attach_invoice(c, p, uuid.UUID(target), data, filename)
    return await turn(c, p, "", session_id=session_id, attached=(target, name))


async def turn_voice(c: Container, p: Principal, audio: bytes, *, session_id: uuid.UUID | None = None, call: Caller | None = None,
                     language: str = "auto") -> dict[str, Any]:
    """Transcribe, then take the turn. Names just offered are passed as keyterms so "Kotak" is heard as "Kotak"."""
    terms: list[str] = ["Mira"]
    if session_id is not None:
        session = await _load(c, p, session_id)
        terms += [str(o.get("label", ""))[:64] for o in _state(session["state"])["offered"]]
    heard, _ = await ingest.transcribe_clip(c, p, audio, extra_terms=terms, language=language if language in languages.LANGUAGES else None)
    assert heard is not None
    return await turn(c, p, heard.text, session_id=session_id, heard=heard, call=call, language=language)


async def speak(c: Container, p: Principal, session_id: uuid.UUID, choice: speech_voice.Voice = speech_voice.DEFAULT_VOICE) -> dict[str, Any]:
    """Speech for Mira's last reply in this conversation. Takes no text, so it cannot be used as free text-to-speech."""
    session = await _load(c, p, session_id)
    speech = _state(session["state"])["speech"]
    if not speech:
        raise NotFound("Nothing to say yet.")
    out = {"text": speech["text"], "language": speech["language"], "audio_base64": None, "mime": None, "cached": False}
    if not c.ai.available:
        return out
    voice = speech_voice.voice_for(speech["language"], choice)
    k = cache.key("speech", p.org_id, speech["language"], voice or "", speech["text"])
    hit = cache.SPEECH.get(k)
    if hit is not None:
        return {**out, "audio_base64": hit[0], "mime": hit[1], "cached": True}
    with collect_usage() as used:
        try:
            audio = await c.ai.speak(speech_voice.for_voice(speech["text"], speech["language"]), language=speech["language"], voice=voice)
            encoded = base64.b64encode(audio.audio).decode("ascii")
            cache.SPEECH.put(k, (encoded, audio.mime), size=len(encoded))
            out.update(audio_base64=encoded, mime=audio.mime)
        except AIError as exc:
            log.info("assistant.tts_failed", code=exc.code)
    async with capture.scope(c, p) as tx:
        await capture.record_usage(tx, p, list(used), module="assistant")
    return out


async def resume(c: Container, p: Principal, session_id: uuid.UUID | None = None) -> dict[str, Any]:
    """One conversation to carry on with: the one asked for, or the latest, so closing the tab loses nothing."""
    async with capture.scope(c, p) as tx:
        if session_id is None:
            row = await tx.fetch_one(
                "SELECT id, state FROM assistant_sessions WHERE org_id = app.current_org() AND user_id = %(u)s AND hidden_at IS NULL "
                "AND updated_at > %(since)s ORDER BY updated_at DESC LIMIT 1", {"u": p.user_id, "since": datetime.now(UTC) - RESUME_WITHIN})
            if row is None:
                return {"session_id": None, "turns": [], "draft": None, "progress": [], "wants_file": False, "earlier": False}
        else:
            row = await tx.fetch_one(
                "SELECT id, state FROM assistant_sessions WHERE org_id = app.current_org() AND user_id = %(u)s AND hidden_at IS NULL AND id = %(i)s",
                {"u": p.user_id, "i": session_id})
            if row is None:
                raise NotFound("Conversation not found.")
        turns, earlier = await history.lines(tx, p, row["id"])
        state = _state(row["state"])
        draft = None
        if state["draft_id"]:
            try:
                draft = capture.present(await capture.get_draft(tx, p, uuid.UUID(state["draft_id"])))
            except NotFound:
                draft = None
    return {"session_id": row["id"], "turns": turns, "earlier": earlier, "draft": draft, "progress": _progress(draft),
            "wants_file": _invoice_target(state) is not None}
