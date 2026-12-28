"""What the AI key has cost so far, and a hard stop before the credits run out.

Sarvam has no endpoint for the remaining balance, so this is an estimate: every call's billable units
times the published price. It leans high (failed calls count, unknown audio length counts as the
maximum). The exact balance is on Sarvam's own billing page;
someone can type it in the app (``set_balance``) and counting goes on from there.

Prices: https://docs.sarvam.ai/api/getting-started/pricing.md, read 24 Dec 2026, pay-as-you-go, without GST.
Money here is in micro-rupees (millionths of a rupee), whole numbers only.
"""

from __future__ import annotations

import hashlib
import uuid
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import structlog

from koshai.ai.gateway import AIUnavailable
from koshai.ai.models import CHAT_MODELS
from koshai.ai.usage import Usage
from koshai.config import Settings
from koshai.core.db import Database

log = structlog.get_logger("ai.spend")
MICRO = 1_000_000
SWITCHED_OFF = "Sarvam calls have been switched off in the admin settings. Please contact the admin."
NO_CREDITS = "You have no AI credits left. Ask the admin for more. You can still type simple entries."
DEMO_EMAIL = "@demo.koshai.invalid"  # visitors in a sample business
CREDIT = MICRO  # one credit is one rupee of this estimate


@dataclass(slots=True)
class Payer:
    """Whose credits the calls in this request use. ``left`` is None for whoever runs the server: they have no limit of their own."""

    user_id: uuid.UUID
    left: int | None


_payer: ContextVar[Payer | None] = ContextVar("koshai_ai_payer", default=None)

# Rupees per million tokens is the same number as micro-rupees per token: (input, cached input, output), in hundredths.
_TOKENS = {
    **{m.id: m.micro_per_100_tokens() for m in CHAT_MODELS.values()},
    "sarvam-prism": (400, 400, 0), "clef": (2000, 2000, 0), "embeddinggemma-2": (200, 200, 0),
}
_UNKNOWN_TOKENS = (20000, 20000, 95000)  # a model without a price here is charged like the dearest one
_STT_PER_MINUTE = 490_000
_DICTATE_PER_MINUTE = 500_000
_TTS_PER_CHARACTER = 2_000
_TRANSLATE_PER_CHARACTER = 2_000
_PAGE = {"parse_document": 500_000, "extract_document": 2_500_000}
_LONGEST_CLIP_MS = 30_000
_CALL_PER_MINUTE = 3_500_000  # Voice Agents, each started minute
_DUB_PER_MINUTE = 40_000_000  # Content Studio dubbing, by the second, for one language
_NEVER_SENT = frozenset({"switched_off", "no_credits", "credit_limit", "not_configured", "circuit_open", "insufficient_quota_error", "network_error"})


def cost_micro(u: Usage) -> int:
    if u.error_code in _NEVER_SENT:
        return 0
    if u.capability in ("transcribe", "transcribe_stream"):
        ms = _LONGEST_CLIP_MS if u.audio_ms is None else u.audio_ms
        return -(-ms * _STT_PER_MINUTE // 60_000)
    if u.capability == "dictate":
        return -(-(u.audio_ms or 0) * _DICTATE_PER_MINUTE // 60_000)
    if u.capability == "speak":
        return u.characters * _TTS_PER_CHARACTER
    if u.capability == "translate":
        return u.characters * _TRANSLATE_PER_CHARACTER
    if u.capability in _PAGE:
        return max(1, u.pages) * _PAGE[u.capability]
    fresh, cached, out = _TOKENS.get(u.model, _UNKNOWN_TOKENS)
    hit = min(u.cached_tokens, u.input_tokens)
    return -(-((u.input_tokens - hit) * fresh + hit * cached + u.output_tokens * out) // 100)


class SpendMeter:
    def __init__(self, settings: Settings, db: Database) -> None:
        self._db = db
        self._credit = _micro(settings.sarvam_credit_inr)
        # A share of the credits, so the limit rises with a top-up. Some is left over because the count is an estimate.
        # A percentage chosen in the app wins over the settings.
        self.stop_percent = self._default_percent = settings.sarvam_stop_at_percent
        self._before = _micro(settings.sarvam_spent_before_inr) or 0
        self._counted = 0
        key = settings.sarvam_api_key
        self._key_mark = hashlib.sha256(key.get_secret_value().encode()).hexdigest()[:16] if key else ""
        self._typed: dict[str, Any] | None = None  # the balance someone read off Sarvam's billing page; it wins over the settings
        self.off = False  # switched off by an operator, for the whole server
        self._local = settings.env in ("dev", "test")
        self._operators = {e.strip().lower() for e in settings.operator_emails}

    def is_operator(self, email: str) -> bool:
        """Whoever runs this server. On a developer's own machine that is anyone, until someone is named."""
        if email.endswith(DEMO_EMAIL):
            return False
        return (self._local and not self._operators) or email.strip().lower() in self._operators

    # --- one person's share ---------------------------------------------------------------------

    def bill_to(self, user_id: uuid.UUID, email: str, left: int | None) -> None:
        """Every call from here on in this request is taken off this person's credits."""
        _payer.set(Payer(user_id, None if self.is_operator(email) else left))

    async def bill_to_user(self, tx: Any, user_id: uuid.UUID) -> None:
        """The same for someone who is not here, such as the owner of a payment link that a customer opened."""
        row = await tx.fetch_one("SELECT email, left_micro FROM app.ai_credit_payer(%(u)s)", {"u": user_id})
        if row is not None:
            self.bill_to(user_id, row["email"], row["left_micro"])

    @property
    def refusal(self) -> tuple[str, str] | None:
        """Why this person cannot use Sarvam now, as (code, words for them), or None."""
        if self.off:
            return "switched_off", SWITCHED_OFF
        payer = _payer.get()
        if payer is not None and payer.left is not None and payer.left <= 0:
            return "no_credits", NO_CREDITS
        return None

    def editable_by(self, email: str) -> bool:
        """One key serves every workspace on the server, so on a hosted server only its operators set the limits."""
        return bool(self._key_mark) and self.is_operator(email)

    @property
    def credit(self) -> int | None:
        return self._typed["balance_micro"] if self._typed else self._credit

    @property
    def stop_at(self) -> int | None:
        return None if self.credit is None else self.credit * self.stop_percent // 100

    @property
    def spent(self) -> int:
        return self._counted - self._typed["counted_micro"] if self._typed else self._before + self._counted

    @property
    def paused(self) -> bool:
        return self.off or (self.stop_at is not None and self.spent >= self.stop_at)

    async def load(self) -> None:
        async with self._db.system() as tx:
            self._counted = int(await tx.fetch_val("SELECT app.ai_spend_total()"))
            await self._read_choices(tx)

    async def refresh(self) -> None:
        """The switch and the limits as they are now, for a process that did not set them itself."""
        async with self._db.system() as tx:
            await self._read_choices(tx)

    async def _read_choices(self, tx: Any) -> None:
        self._typed = await tx.fetch_one("SELECT balance_micro, counted_micro, set_at FROM app.ai_balance_get(%(k)s)", {"k": self._key_mark})
        self.off = bool(await tx.fetch_val("SELECT app.ai_switch_off()"))
        chosen = await tx.fetch_val("SELECT app.ai_limit_get()")
        self.stop_percent = self._default_percent if chosen is None else int(chosen)

    async def set_off(self, off: bool) -> None:
        async with self._db.system() as tx:
            await tx.execute("SELECT app.ai_switch_set(%(x)s)", {"x": off})
        self.off = off

    async def set_stop_percent(self, percent: int) -> None:
        async with self._db.system() as tx:
            await tx.execute("SELECT app.ai_limit_set(%(p)s::smallint)", {"p": percent})
        await self.load()

    async def set_balance(self, balance_micro: int) -> None:
        """What Sarvam's billing page says is left right now."""
        async with self._db.system() as tx:
            await tx.execute("SELECT app.ai_balance_set(%(k)s, %(b)s)", {"k": self._key_mark, "b": balance_micro})
        await self.load()

    def check(self) -> None:
        if refusal := self.refusal:
            raise AIUnavailable(refusal[1], code=refusal[0])
        if self.paused:
            raise AIUnavailable("The Sarvam spending limit for this workspace server is reached.", code="credit_limit")

    async def record_call(self, seconds: int) -> None:
        """One Voice Agent call, counted at its longest when it starts, since the browser holds the line."""
        await self._save("talk", "voice-agent", -(-seconds // 60) * _CALL_PER_MINUTE)

    async def record_dub(self, seconds: int) -> None:
        await self._save("dub", "content-studio", -(-seconds * _DUB_PER_MINUTE // 60))

    async def record(self, usage: Usage) -> None:
        """Never raises: a counting problem must not break the reply. The amount still counts in this process."""
        cost = cost_micro(usage)
        if cost:
            await self._save(usage.capability, usage.model, cost)

    async def _save(self, capability: str, model: str, cost: int) -> None:
        self._counted += cost
        payer = _payer.get()
        if payer is not None and payer.left is not None:
            payer.left -= cost      # at once, for the next call of this same request
        try:
            async with self._db.system() as tx:
                total = int(await tx.fetch_val("SELECT app.ai_spend_add(%(c)s, %(m)s, %(x)s)",
                                               {"c": capability, "m": model, "x": cost}))
                if payer is not None:
                    await tx.execute("SELECT app.ai_credit_spend(%(u)s, %(c)s, %(x)s)", {"u": payer.user_id, "c": capability, "x": cost})
            self._counted = max(self._counted, total)
        except Exception as exc:
            log.warning("ai.spend_not_saved", reason=type(exc).__name__)

    async def summary(self, email: str) -> dict[str, Any]:
        async with self._db.system() as tx:
            rows = await tx.fetch_all("SELECT capability, calls, cost_micro FROM app.ai_spend_by_capability()")
            who = await tx.fetch_one("SELECT demo_micro, account_micro FROM app.ai_spend_by_who()")
            await self._read_choices(tx)
        self._counted = max(self._counted, sum(int(r["cost_micro"]) for r in rows))
        return {"credit_micro": self.credit, "spent_micro": self.spent, "stop_at_micro": self.stop_at, "stop_percent": self.stop_percent,
                "spent_before_micro": 0 if self._typed else self._before, "editable": self.editable_by(email),
                "balance_set_at": self._typed["set_at"] if self._typed else None, "paused": self.paused, "switched_off": self.off, "items": rows, "who": who}


def _micro(rupees: float | None) -> int | None:
    return None if rupees is None else round(rupees * MICRO)
