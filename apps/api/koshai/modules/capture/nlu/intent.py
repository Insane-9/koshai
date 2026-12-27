"""From a sentence to a strict ``CaptureIntent`` — rules only, no network, no database.

    analysis = analyse(text, context)

Everything numeric (amount, date, tax rate) comes from the deterministic parsers. Accounts
are chosen from the workspace's own chart: learned memory -> keyword lexicon -> account
names. What cannot be decided is left empty and surfaces as a clarification; nothing is
guessed. Model assistance (``assist.py``) can only fill free-text fields and pick a category
from a shortlist, and is applied afterwards under its own cross-checks.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from koshai.core.money import MAX_MINOR
from koshai.modules.capture.nlu import dates, guard, lexicon, numbers
from koshai.modules.capture.nlu.words import CURRENCY_WORDS, PAISE_WORDS, SCALES, UNITS, fold, normalise_text

Kind = Literal["expense", "income", "transfer", "bill", "invoice", "claim", "note", "unknown"]
MONEY_KINDS = frozenset({"expense", "income", "transfer", "bill", "invoice", "claim"})
EXPENSE_LIKE = frozenset({"expense", "bill", "claim"})
INCOME_LIKE = frozenset({"income", "invoice"})
AUTO_CONFIRM_THRESHOLD = 0.75  # below this a draft is never auto-confirmed and is flagged for review
_W = r"A-Za-z\u0900-\u0963\u0966-\u097f"


# ---------------------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------------------


class AccountRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    code: str
    name: str


class TaxIntent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    treatment: Literal["none", "inclusive", "exclusive"] = "none"
    rate_bps: int | None = Field(default=None, ge=0, le=10_000)
    tax_minor: int | None = Field(default=None, ge=0, le=MAX_MINOR)
    supply: Literal["intra", "inter"] | None = None  # CGST+SGST vs IGST
    supply_assumed: bool = False
    rate_source: Literal["stated", "rule", "document", "user"] | None = None
    components: dict[str, int] | None = None  # explicit cgst / sgst / igst paise read from a document
    citation: dict[str, Any] | None = None  # the statutory rule behind `rate_bps`, when one was used


class CaptureIntent(BaseModel):
    """The reviewed, editable interpretation of one capture. Strict: unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")
    kind: Kind = "unknown"
    amount_minor: int | None = Field(default=None, gt=0, le=MAX_MINOR)
    currency: Literal["INR"] = "INR"
    counterparty: str | None = Field(default=None, max_length=200)
    payment_account: AccountRef | None = None  # where the money came from / went to (source for transfers)
    category_account: AccountRef | None = None
    transfer_to_account: AccountRef | None = None
    entry_date: date | None = None
    tax: TaxIntent | None = None
    cost_center_id: uuid.UUID | None = None
    cost_center_name: str | None = None
    project_id: uuid.UUID | None = None
    project_name: str | None = None
    memo: str | None = Field(default=None, max_length=500)
    reference: str | None = Field(default=None, max_length=100)  # invoice / receipt number from a document


# ---------------------------------------------------------------------------------------
# Workspace context (loaded by the service in one short transaction)
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Account:
    id: uuid.UUID
    code: str
    name: str
    type: str
    subtype: str
    system_key: str | None
    is_cash: bool

    @property
    def ref(self) -> AccountRef:
        return AccountRef(id=self.id, code=self.code, name=self.name)

    @property
    def is_payment(self) -> bool:
        return self.is_cash or self.subtype == "card"


@dataclass(frozen=True, slots=True)
class Memory:
    counterparty: str
    kind: str
    category_account_id: uuid.UUID | None
    payment_account_id: uuid.UUID | None
    hits: int


@dataclass(frozen=True, slots=True)
class Dimension:
    id: uuid.UUID
    code: str
    name: str


@dataclass(slots=True)
class WorkspaceContext:
    accounts: list[Account]
    memory: dict[tuple[str, str], Memory] = field(default_factory=dict)
    keyterms: list[str] = field(default_factory=list)
    cost_centers: list[Dimension] = field(default_factory=list)
    projects: list[Dimension] = field(default_factory=list)
    default_payment_account_id: uuid.UUID | None = None
    today: date | None = None
    prism_thresholds: dict[str, float] = field(default_factory=dict)
    retain_audio: bool = False
    business: str = ""          # "Maple Tea House, an online shop": what a model needs to know to read a sentence well

    @property
    def situation(self) -> str:
        """What every model call about this workspace is told first."""
        day = f"Today is {self.today:%A, %d %B %Y}. " if self.today else ""
        return f"{day}Business: {self.business or 'a small Indian business'}. Money is in Indian rupees; the financial year runs April to March."

    def account(self, account_id: uuid.UUID | str | None) -> Account | None:
        if account_id is None:
            return None
        wanted = str(account_id)
        return next((a for a in self.accounts if str(a.id) == wanted), None)

    def by_key(self, system_key: str) -> Account | None:
        return next((a for a in self.accounts if a.system_key == system_key), None)

    @property
    def payment_accounts(self) -> list[Account]:
        return [a for a in self.accounts if a.is_payment]

    def category_fits(self, account: Account, kind: str) -> bool:
        """What an entry can be filed under. A purchase may also be an asset the business keeps."""
        if account.system_key in lexicon.BALANCE_SHEET_KEYS:
            return kind in lexicon.BALANCE_SHEET_KEYS[account.system_key]
        return account.type == ("income" if kind in INCOME_LIKE else "expense")

    def category_accounts(self, kind: str) -> list[Account]:
        return [a for a in self.accounts if self.category_fits(a, kind)]


@dataclass(slots=True)
class Clarification:
    field: str
    question: str
    options: list[dict[str, Any]] = field(default_factory=list)  # [{value, label, hint}]

    def as_dict(self) -> dict[str, Any]:
        return {"field": self.field, "question": self.question, "options": self.options}


@dataclass(slots=True)
class Analysis:
    text: str
    language: str
    intent: CaptureIntent
    confidences: dict[str, float] = field(default_factory=dict)
    warnings: list[dict[str, str]] = field(default_factory=list)
    refusal_reason: str | None = None
    refusal_rules: list[str] = field(default_factory=list)
    amount: numbers.AmountResult | None = None
    category_shortlist: list[Account] = field(default_factory=list)
    payment_options: list[Account] = field(default_factory=list)
    tax_hint: TaxHint | None = None

    def warn(self, code: str, message: str) -> None:
        if not any(w["code"] == code for w in self.warnings):
            self.warnings.append({"code": code, "message": message})


# ---------------------------------------------------------------------------------------
# Language
# ---------------------------------------------------------------------------------------

_SUPPORTED_HINTS = frozenset("hi-IN bn-IN kn-IN ml-IN mr-IN od-IN pa-IN ta-IN te-IN en-IN gu-IN as-IN ur-IN ne-IN".split())
_LATIN_WORD = re.compile(r"[A-Za-z]+")


def detect_language(text: str, hint: str | None = None) -> str:
    """BCP-47-ish tag: an Indic script wins, then Hinglish markers ('hi-Latn'), then the ASR hint, else en-IN."""
    for ch in text:
        code = ord(ch)
        for low, high, tag in lexicon.SCRIPT_LANGUAGES:
            if low <= code <= high:
                return hint if hint in _SUPPORTED_HINTS and hint != "en-IN" else tag
    words = [w.lower() for w in _LATIN_WORD.findall(text)]
    if any(w in lexicon.HINGLISH_MARKERS for w in words):
        return "hi-Latn"
    if hint in _SUPPORTED_HINTS:
        return hint
    return "en-IN"


def language_class(language: str | None) -> str:
    """'english' or 'indic' — Prism clears high thresholds far less often on Indian-language input."""
    return "english" if (language or "").lower().startswith("en") else "indic"


# ---------------------------------------------------------------------------------------
# GST hints
# ---------------------------------------------------------------------------------------

_GST = re.compile(rf"(?<![{_W}])(?:gst|igst|cgst|sgst|g\.s\.t\.?|जीएसटी)(?![{_W}])")
_IGST = re.compile(rf"(?<![{_W}])igst(?![{_W}])")
_CGST_SGST = re.compile(rf"(?<![{_W}])(?:cgst|sgst)(?![{_W}])")
_NO_GST = re.compile(rf"(?<![{_W}])(?:no|without|bina|non|zero|nil|exempt|बिना)\s+(?:gst|जीएसटी)(?![{_W}])|(?<![{_W}])gst\s+(?:nahi|nahin|exempt|free|nil)")
_EXCLUSIVE = re.compile(
    rf"(?:(?<![{_W}])(?:plus|extra|excluding|exclusive\s+of|excl|exclusive|additional|upar\s+se|alag\s+se|alag|अलग\s+से|अलग|ऊपर\s+से)"
    rf"(?![{_W}])|\+)\s*(?:(?:rs\.?|₹)?\s*\d[\d,]*(?:\.\d+)?\s*(?:%|percent|pratishat|rupees|rupaye|rs)?\s*)?(?:gst|igst|cgst|जीएसटी)"
    rf"|(?:gst|igst|जीएसटी)\s*(?:@?\s*\d+(?:\.\d+)?\s*(?:%|percent|pratishat)\s*)?(?:extra|alag\s+se|alag|upar\s+se|additional|excluded|"
    rf"separately|separate|अलग\s+से|अलग|ऊपर\s+से)(?![{_W}])")
_INCLUSIVE = re.compile(
    rf"(?<![{_W}])(?:included|including|inclusive\s+of|inclusive|incl|with|milake|mila\s+ke|milakar|samet|sahit|शामिल|मिलाकर|सहित)"
    rf"(?![{_W}])\s*(?:(?:rs\.?|₹)?\s*\d[\d,]*(?:\.\d+)?\s*(?:%|percent|pratishat|rupees|rupaye|rs)?\s*)?(?:gst|igst|cgst|जीएसटी)"
    rf"|(?:gst|igst|जीएसटी)\s*(?:@?\s*\d+(?:\.\d+)?\s*(?:%|percent|pratishat)\s*)?(?:included|inclusive|include|incl|shamil|"
    rf"ke\s+saath|ke\s+sath|samet|sahit|milake|mila\s+ke|शामिल|मिलाकर|सहित|के\s+साथ)(?![{_W}])")


@dataclass(frozen=True, slots=True)
class TaxHint:
    mentioned: bool = False
    treatment: Literal["none", "inclusive", "exclusive"] | None = None  # None = GST mentioned, direction unclear
    rate_bps: int | None = None
    tax_minor: int | None = None
    supply: Literal["intra", "inter"] | None = None
    tax_span: tuple[int, int] | None = None


def parse_tax_hint(text: str, *, today: date | None = None) -> TaxHint:
    """"plus GST", "18% GST included", "GST alag se", "IGST", "1,800 GST" ... (rates are never assumed here)."""
    low = fold(text)
    mentions = list(_GST.finditer(low))
    if not mentions:
        return TaxHint()
    if _NO_GST.search(low):
        return TaxHint(mentioned=True, treatment="none")
    treatment: Literal["none", "inclusive", "exclusive"] | None = None
    if _EXCLUSIVE.search(low):
        treatment = "exclusive"
    elif _INCLUSIVE.search(low):
        treatment = "inclusive"
    supply: Literal["intra", "inter"] | None = "inter" if _IGST.search(low) else ("intra" if _CGST_SGST.search(low) else None)

    # Positions below are in the ORIGINAL text (the number parser's coordinates).
    original = [m for m in _GST.finditer(text.lower())] or mentions
    anchors = [(m.start(), m.end()) for m in original]

    def distance(start: int, end: int) -> int:
        return min(min(abs(start - a_end), abs(a_start - end)) for a_start, a_end in anchors)

    rate: int | None = None
    percents = numbers.find_percentages(text, today=today)
    if percents:
        nearest = min(percents, key=lambda p: distance(p.start, p.end))
        if distance(nearest.start, nearest.end) <= 24:
            rate = nearest.bps
    tax_minor: int | None = None
    tax_span: tuple[int, int] | None = None
    amounts = [a for a in numbers.find_amounts(text, today=today) if not a.ambiguous]
    # "450 GST alag se" has one number: that is the price. A tax AMOUNT needs a second number next to it
    # ("10,000 plus 1,800 GST").
    for amount in amounts if len({a.minor for a in amounts}) >= 2 else []:
        gap_after = min((a_start - amount.end for a_start, _ in anchors if a_start >= amount.end), default=99)
        gap_before = min((amount.start - a_end for _, a_end in anchors if amount.start >= a_end), default=99)
        between_after = text[amount.end:amount.end + gap_after].strip().lower() if gap_after < 99 else "x"
        between_before = text[amount.start - gap_before:amount.start].strip().lower() if gap_before < 99 else "x"
        if between_after in ("", "ka", "of", "as", "का") or between_before in ("", "of", ":", "=", "-", "is", "ka", "amount", "का"):
            tax_minor, tax_span = amount.minor, (amount.start, amount.end)
            break
    return TaxHint(True, treatment, rate, tax_minor, supply, tax_span)


# ---------------------------------------------------------------------------------------
# Kind
# ---------------------------------------------------------------------------------------


_GIVE = r"(?:diya|diye|di|dia|bheja|bheje|bheji|pay\s+kiya|transfer\s+kiya|transfer\s+kiye|दिया|दिए|दी|भेजा|भेजे)"
_GOT = r"(?:mila|mile|mili|aaya|aaye|aayi|received|मिला|मिले|मिली|आया|आए)"
_GAP = r"\s+(?:[^\s]+\s+){0,5}?"
# "<someone> ko ... diya" = we paid them; "<someone> ne ... diya" / "<someone> se ... mila" = they paid us.
_GAVE_TO = re.compile(rf"(?<![{_W}])(?:ko|को){_GAP}{_GIVE}(?![{_W}])")
_GOT_FROM = re.compile(rf"(?<![{_W}])(?:ne|ने){_GAP}{_GIVE}(?![{_W}])|(?<![{_W}])(?:se|से){_GAP}{_GOT}(?![{_W}])")
# "Usne 200 wapas kiye": money that came back.
_GAVE_BACK = re.compile(rf"(?<![{_W}])(?:(?:us|un|is|in)(?:ne|hone)|ne|ने|उसने|उन्होंने|इसने){_GAP}(?:(?:wapas|vapas|वापस)\s+(?:kiy[ae]|kar\s+di(?:y[ae]|a)|di(?:y[ae]|a)|किया|किए|किये|कर\s+दि(?:या|ए|ये)|दि(?:या|ए|ये))"
                        rf"|lauta(?:ya|ye|\s+diy[ae])|लौटा(?:या|ए|ये|\s+दि(?:या|ए|ये)))(?![{_W}])")
_GAVE = re.compile(rf"(?<![{_W}])(?:diya|diye|dia|de\s+diya|de\s+diye|दिया|दिए)(?![{_W}])")


def _detect_kind(low: str, has_amount: bool) -> tuple[Kind, float]:
    got_from, gave_to = bool(_GOT_FROM.search(low)), bool(_GAVE_TO.search(low))
    cues = {
        "claim": bool(lexicon.CLAIM_CUES.search(low)), "transfer": bool(lexicon.TRANSFER_CUES.search(low)),
        "invoice": bool(lexicon.INVOICE_CUES.search(low)), "bill": bool(lexicon.BILL_CUES.search(low)),
        "income": bool(lexicon.INCOME_CUES.search(low)) or got_from,
        "expense": bool(lexicon.EXPENSE_CUES.search(low)) or gave_to or (bool(_GAVE.search(low)) and not got_from),
        "note": bool(lexicon.NOTE_CUES.search(low)),
    }
    if got_from and not gave_to and not lexicon.EXPENSE_CUES.search(low):
        cues["expense"] = False
    if cues["claim"]:
        return "claim", 0.9
    if _GAVE_BACK.search(low) and not re.search(rf"(?<![{_W}])(?:ko|को|maine|मैंने|humne|हमने)(?![{_W}])", low):
        return "income", 0.9
    if cues["transfer"]:
        cash_words = sum(bool(p.search(low)) for p in (lexicon.CASH_WORDS, lexicon.BANK_WORDS))
        if cash_words == 2 or lexicon.WITHDRAW_CUES.search(low) or lexicon.DEPOSIT_CUES.search(low) or not (
                cues["income"] or cues["expense"]):
            return "transfer", 0.9 if cash_words else 0.75
    if cues["invoice"]:
        return "invoice", 0.85
    if cues["bill"]:
        return "bill", 0.85
    if cues["income"] and cues["expense"]:
        # "Ramesh ne 500 diye" has both "ne diye" (income) and nothing else; a real clash is rare. Prefer the
        # more specific Hindi agent marker when it is there, otherwise admit the doubt.
        if re.search(rf"(?<![{_W}])(?:ne|ने)\s", low) and not re.search(rf"(?<![{_W}])(?:ko|को)\s", low):
            return "income", 0.8
        if re.search(rf"(?<![{_W}])(?:ko|को)\s", low) and not re.search(rf"(?<![{_W}])(?:ne|ने)\s", low):
            return "expense", 0.8
        return ("income" if low.find("receiv") >= 0 else "expense"), 0.55
    if cues["income"]:
        return "income", 0.92
    if cues["expense"]:
        return "expense", 0.92
    if cues["note"] and not has_amount:
        return "note", 0.85
    if has_amount:
        return "expense", 0.6  # "Uber 450": most captures are spends, but say that it was assumed
    if len(low.split()) >= 3:
        return "note", 0.6
    return "unknown", 0.0


# ---------------------------------------------------------------------------------------
# Counterparty
# ---------------------------------------------------------------------------------------

_LEGAL_SUFFIX = re.compile(r"\b(?:pvt|private|ltd|limited|llp|inc|co|company|corp|corporation|india|and|&|the)\b\.?", re.I)
_NAME_TOKEN = rf"[{_W}][{_W}&.'-]*"
_STOP = frozenset(
    "paid pay paying payment payments spent bought purchased received got gave sent to from at by for of on in the a an and "
    "with via through using my our his her their this that it is was were be been will rs inr rupees rupee rupaye bill bills "
    "invoice invoices receipt fees fee rent salary total amount cash bank card credit debit upi cheque account plus gst igst "
    "cgst sgst included including extra tax today yesterday tomorrow last next ko ka ki ke se ne mein me par pe ko hai hain "
    "tha thi the diya diye di liya liye mila mile mili aaya aaye bheja bheje kiya kiye kar bhara kharcha kharch kharida "
    "becha aaj kal parso aur ya bhi wala wali ko liye month monthly office team client customer vendor expense income "
    "transfer note lunch dinner chai petrol recharge advance balance pending dues due project order orders new old "
    "half full some all per each apni apne apna meri mere mera jeb khud personal pocket own money paise paisa "
    "bijli electricity internet wifi kiraya petrol diesel fuel khana khaana nashta phone mobile stationery insurance "
    "bima repair maintenance tax taxes interest byaj pani water gas travel food groceries grocery sabzi doodh milk "
    "alag upar milake milakar samet sahit shamil extra separately online "
    "maine mene main hum humne mujhe mujhko hamne usko isko use ise unko inko uske iske uska iska jisko kisi kisiko sab sabko woh vo yeh ye wahi yahi "
    "aadmi admi banda bande person someone somebody vyakti log logon karna karne karke kardo likho likhiye likhna rakho rakh daalo naam name "
    "nahi nahin nahn haan tha thaa gaya gayi gaye hua hui hue abhi phir fir bas toh to matlab wahan yahan cheez kaam "
    "बिजली किराया पेट्रोल खाना पानी चाय "
    # Saaras writes Hindi in Devanagari: the same small words, so that none of them is taken for a person.
    "को का की के से ने में पर तक है हैं हूं हूँ था थे थी हो होगा किया किए किये कर करना करने करके करो करें कीजिए दिया दिए दिये दी देना देने दो लिया लिए लिये ली लेना "
    "गया गए गये गई गयी आया आए आये आई हुआ हुए हुई मैं मैंने हम हमने मुझे मुझको हमें मेरा मेरे मेरी हमारा हमारे अपना अपने अपनी उस उसे उसको उसका उसके उसकी उन उन्हें उनको "
    "इस इसे इसको इसका इसके इसकी इन इन्हें इनको यह ये वह वो वही यही जो जिस किस किसी कोई कुछ सब आज कल परसों अभी फिर और या भी ही तो ना नहीं हां हाँ जी मतलब अह उम्म "
    "dukaan dukan dukaanon shop store godown godaam warehouse factory ghar house "
    "दुकान दूकान ऑफिस ऑफ़िस आफिस दफ्तर दफ़्तर गोदाम घर फैक्ट्री "
    "आदमी बंदा बंदे बंदी व्यक्ति इंसान लोग लोगों पैसा पैसे रुपये रुपए खर्च खर्चा पेमेंट भुगतान बिल लिखो लिखिए लिखना लिख रखो रख डालो डाल नाम चीज़ चीज काम बारी बार एक भेजा भेजे भेजना "
    "नकद कैश बैंक अकाउंट खाता खाते एंट्री ड्राफ्ट महीने महीना साल दिन हफ्ते सुबह शाम रिमाइंडर".split())
_STOP |= {fold(w) for w in _STOP}
# "उस आदमी का नाम है Ramesh", "his name is Ramesh": said outright, so it beats every other reading.
_NAMED = re.compile(rf"(?<![{_W}])(?:(?:नाम|naam)(?:\s+(?:है|hai|था|tha))?|(?:name\s+is|named|called))\s+", re.IGNORECASE)


def counterparty_key(name: str) -> str:
    """Stable lookup key for a counterparty name (case, punctuation and legal suffixes ignored)."""
    cleaned = _LEGAL_SUFFIX.sub(" ", fold(name))
    return " ".join(re.findall(rf"[{_W}0-9]+", cleaned))[:200]


def _is_name(token: str) -> bool:
    key = fold(token).strip(".'-&")
    return (len(key) >= 2 and key not in _STOP and key not in UNITS and key not in SCALES
            and key not in CURRENCY_WORDS and key not in PAISE_WORDS and key not in lexicon.BANK_BRANDS
            and dates.MONTHS.get(key) is None)


# "Travel agent", "office boy": the first word is a purpose on its own, but part of the name here.
_ROLES = frozenset("agent agency supplier company boy shop store driver contractor consultant technician mechanic electrician plumber guy एजेंट एजेंसी कंपनी दुकान ड्राइवर".split())
_BEFORE_ROLE = frozenset("travel office phone mobile internet wifi electricity water gas food petrol fuel diesel stationery insurance repair maintenance tax rent project".split())


def _name_before(text: str, end: int, limit: int = 3) -> str | None:
    tokens = list(re.finditer(_NAME_TOKEN, text[:end]))
    picked: list[str] = []
    cursor = end
    for match in reversed(tokens):
        word = match.group(0)
        of_role = bool(picked) and fold(picked[0]) in _ROLES and fold(word) in _BEFORE_ROLE
        if len(picked) >= limit or text[match.end():cursor].strip() or not (_is_name(word) or of_role):
            break
        picked.insert(0, match.group(0))
        cursor = match.start()
    return " ".join(picked) if picked else None


def _name_after(text: str, start: int, limit: int = 3) -> str | None:
    picked: list[str] = []
    cursor = start
    for match in re.finditer(_NAME_TOKEN, text[start:]):
        if len(picked) >= limit or text[cursor:start + match.start()].strip() or not _is_name(match.group(0)):
            break
        picked.append(match.group(0))
        cursor = start + match.end()
    return " ".join(picked) if picked else None


_MONEY_PLACE = re.compile(r"\s*(?:(?:credit|debit|current|savings?|bank)\s+)*(?:card|bank|account|a/c|acc|upi|wallet)\b", re.IGNORECASE)


def paid_with(name: str, text: str) -> bool:
    """ "HDFC card" or, in "from HDFC card", "HDFC": what paid, not who was paid."""
    kinds = r"(?:card|account|a/c|upi|wallet)"
    return bool(re.search(rf"\b{kinds}$", name.strip(), re.IGNORECASE)
                or re.search(rf"{re.escape(name.strip())}\s+(?:(?:credit|debit|current|savings?|bank)\s+)*{kinds}\b", text, re.IGNORECASE))


def _find_counterparty(text: str, kind: str, ctx: WorkspaceContext, blocked: list[tuple[int, int]]) -> tuple[str | None, float]:
    low = text.lower()

    def free(start: int, end: int) -> bool:
        return not any(start < b_end and b_start < end for b_start, b_end in blocked)

    def trimmed(name: str | None, start: int) -> str | None:
        """Drop trailing words that run into an amount, date or account ("AWS dedh lakh" -> "AWS")."""
        words = (name or "").split()
        while words and not free(start, start + len(" ".join(words))):
            words.pop()
        return " ".join(words) or None

    # 1. A name this workspace already knows (memory, keyterms): highest confidence, longest wins.
    known = sorted({m.counterparty for m in ctx.memory.values()} | set(ctx.keyterms), key=len, reverse=True)
    for name in known:
        if len(name) < 2:
            continue
        match = re.search(rf"(?<![{_W}0-9]){re.escape(name.lower())}(?![{_W}0-9])", low)
        if match and free(match.start(), match.end()) and not _MONEY_PLACE.match(text[match.end():]):     # "HDFC card" is a card, not HDFC
            return name, 0.93
    candidates: list[tuple[str, float]] = []
    for match in _NAMED.finditer(text):
        name = trimmed(_name_after(text, match.end()), match.end())
        if name:
            candidates.append((name, 0.9))
    # 2. Hindi case markers: "<Name> ko" (to), "<Name> ne" (by), "<Name> se" (from), "<Name> ka bill".
    for match in re.finditer(rf"(?<![{_W}])(ko|ne|se|ka|ki|ke|को|ने|से|का|की|के)(?![{_W}])", low):
        if match.group(1) in ("ke", "के") and re.match(r"\s+(?:liye|liy[ae]|लिए|लिये)", low[match.end():]):
            continue  # "flight travels ke liye" is what it was for, not who
        name = _name_before(text, match.start())
        if name and free(match.start() - len(name) - 1, match.start()):
            weight = 0.8 if match.group(1) in ("ko", "ne", "को", "ने") else 0.7
            candidates.append((name, weight))
    # 3. English prepositions and verbs: "paid AWS", "to Ramesh", "from Infosys", "at Starbucks".
    for match in re.finditer(r"\b(paid|pay|to|from|at|by)\s+", low):
        name = trimmed(_name_after(text, match.end()), match.end())
        if name and match.group(1) == "from" and kind in ("expense", "claim") and _MONEY_PLACE.match(text[match.end() + len(name):]):
            continue  # "from HDFC card": where the money came from, even when no account is called that
        if name:
            weight = 0.82 if match.group(1) in ("paid", "pay") else 0.78
            if match.group(1) == "from" and kind in ("expense", "claim"):
                weight = 0.5  # "paid from HDFC" names an account, not a payee
            if match.group(1) == "to" and kind == "income":
                weight = 0.5
            candidates.append((name, weight))
    if candidates:
        best = max(candidates, key=lambda c: c[1])
        return best[0][:200].rstrip(" .,"), best[1]      # speech ends sentences with a full stop: "to Ramesh."
    # 4. "Uber 450": a leading name with nothing else to go on.
    lead = trimmed(_name_after(text, 0), 0)
    if lead and (lead[0].isupper() or len(text.split()) <= 4):
        return lead[:200], 0.6
    return None, 0.0


# ---------------------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------------------


def _tokens(text: str) -> list[str]:
    return [fold(t) for t in re.findall(rf"[{_W}0-9]+", text)]


def _distinctive(name: str) -> set[str]:
    return {t for t in _tokens(name) if len(t) >= 3 and t not in lexicon.GENERIC_ACCOUNT_TOKENS}


@dataclass(slots=True)
class _Mention:
    account: Account | None  # None = a type word with several possible accounts
    options: list[Account]
    start: int
    end: int
    confidence: float


def _payment_mentions(low: str, ctx: WorkspaceContext) -> list[_Mention]:
    """Where the sentence names a cash / bank / card account (positions in the folded text)."""
    accounts = ctx.payment_accounts
    words = set(_tokens(low))
    mentions: list[_Mention] = []
    brand_said = words & lexicon.BANK_BRANDS

    # Named accounts: a distinctive word of the account's own name ("HDFC", "Amex", "Kotak").
    for account in accounts:
        for token in _distinctive(account.name):
            match = re.search(rf"(?<![{_W}0-9]){re.escape(token)}(?![{_W}0-9])", low)
            if match:
                mentions.append(_Mention(account, [account], match.start(), match.end(), 0.95))
                break
    # Type words: "cash", "card", "UPI" ... resolve only when exactly one account of that type exists.
    debit = lexicon.DEBIT_CARD.search(low)
    typed: list[tuple[re.Pattern[str], Any]] = [
        (lexicon.CASH_WORDS, lambda a: a.subtype == "cash"),
        (lexicon.BANK_WORDS, lambda a: a.subtype == "bank"),
        (lexicon.CARD_WORDS, lambda a: a.subtype == "card"),
    ]
    for pattern, predicate in typed:
        for match in pattern.finditer(low):
            if pattern is lexicon.CARD_WORDS and debit and debit.start() <= match.start() < debit.end():
                continue  # "debit card" is the bank account, not the credit card
            pool = [a for a in accounts if predicate(a)]
            named = [m for m in mentions if m.account is not None and m.account in pool
                     and abs(m.start - match.start()) <= 40]
            if named:
                named[0].end = max(named[0].end, match.end())  # "HDFC card": one mention, already resolved
                continue
            if len(pool) == 1:
                # "HDFC card" when the only card account is not called HDFC: probably it, but say so.
                unmatched_brand = bool(brand_said - _distinctive(pool[0].name))
                mentions.append(_Mention(pool[0], pool, match.start(), match.end(), 0.7 if unmatched_brand else 0.9))
            elif pool:
                mentions.append(_Mention(None, pool, match.start(), match.end(), 0.0))
            break
    mentions.sort(key=lambda m: m.start)
    # Drop duplicates of the same resolved account.
    unique: list[_Mention] = []
    for mention in mentions:
        if mention.account is not None and any(u.account == mention.account for u in unique):
            continue
        unique.append(mention)
    return unique


def _lexicon_hits(low: str, kind: str, ctx: WorkspaceContext) -> list[Account]:
    table = lexicon.INCOME_LEXICON if kind in INCOME_LIKE else lexicon.EXPENSE_LEXICON
    hits: list[Account] = []
    for system_key, pattern in table:
        if pattern.search(low):
            account = ctx.by_key(system_key)
            if account is not None and account not in hits and ctx.category_fits(account, kind):
                hits.append(account)
    return hits


def _name_matches(low: str, kind: str, ctx: WorkspaceContext) -> list[tuple[Account, float]]:
    words = set(_tokens(low))
    stems = words | {w[:-1] for w in words if w.endswith("s") and len(w) > 4}
    scored: list[tuple[Account, float]] = []
    for account in ctx.category_accounts(kind):
        name_low = fold(account.name)
        # "from bank" must not select "Bank Charges": words that name a way of paying never name a category.
        tokens = {t for t in _tokens(account.name) if len(t) >= 4 and t not in lexicon.NAME_STOP_TOKENS
                  and t not in lexicon.GENERIC_ACCOUNT_TOKENS}
        if not tokens:
            continue
        if len(tokens) > 1 and re.search(rf"(?<![{_W}]){re.escape(name_low)}(?![{_W}])", low):
            scored.append((account, 0.9))
            continue
        if account.system_key in lexicon.BALANCE_SHEET_KEYS:
            continue  # "paid the security guard" is not a security deposit: only the full name, or its own words, count
        overlap = {t for t in tokens if t in stems or (t.endswith("s") and t[:-1] in stems)}
        if overlap:
            scored.append((account, 0.75 if len(overlap) == len(tokens) or len(overlap) >= 2 else 0.7))
    scored.sort(key=lambda item: -item[1])
    return scored


def shortlist(kind: str, ctx: WorkspaceContext, preferred: list[Account], limit: int = 8) -> list[Account]:
    """Accounts to offer when we have to ask (or to put in front of Prism): likely ones first."""
    out = list(dict.fromkeys(preferred))
    common = lexicon.COMMON_INCOME_KEYS if kind in INCOME_LIKE else lexicon.COMMON_EXPENSE_KEYS
    for key in common:
        account = ctx.by_key(key)
        if account is not None and account not in out:
            out.append(account)
    for account in ctx.category_accounts(kind):
        if len(out) >= limit:
            break
        if account not in out:
            out.append(account)
    return out[:limit]


def _dimension(low: str, items: list[Dimension]) -> Dimension | None:
    best: Dimension | None = None
    for item in sorted(items, key=lambda d: -len(d.name)):
        name = fold(item.name)
        if len(name) >= 3 and re.search(rf"(?<![{_W}0-9]){re.escape(name)}(?![{_W}0-9])", low):
            return item
        code = fold(item.code)
        if best is None and len(code) >= 3 and re.search(rf"(?<![{_W}0-9]){re.escape(code)}(?![{_W}0-9])", low):
            best = item
    return best


# ---------------------------------------------------------------------------------------
# The rule-based analysis
# ---------------------------------------------------------------------------------------


def refused(text: str, findings: list[guard.Finding], language: str) -> Analysis:
    analysis = Analysis(text=text, language=language, intent=CaptureIntent(kind="unknown"))
    analysis.refusal_reason = guard.refusal_reason(findings)
    analysis.refusal_rules = [f.rule for f in findings]
    analysis.confidences = {"kind": 0.0}
    return analysis


def analyse(raw_text: str, ctx: WorkspaceContext, *, language_hint: str | None = None) -> Analysis:
    text = normalise_text(raw_text)
    language = detect_language(text, language_hint)
    findings = guard.scan(raw_text) or guard.scan(text)
    if findings:
        return refused(text, findings, language)

    today = ctx.today or dates.today_ist()
    low = fold(text)
    tax_hint = parse_tax_hint(text, today=today)
    amount = numbers.parse_amount(text, today=today, exclude=[tax_hint.tax_span] if tax_hint.tax_span else [])
    when = dates.parse_date(text, today=today)
    kind, kind_confidence = _detect_kind(low, amount.minor is not None or amount.ambiguous)

    intent = CaptureIntent(kind=kind, memo=text[:500] or None)
    analysis = Analysis(text=text, language=language, intent=intent, amount=amount, tax_hint=tax_hint)
    conf = analysis.confidences
    conf["kind"] = kind_confidence
    if kind == "unknown":
        return analysis
    if kind == "note":
        return analysis

    intent.amount_minor = amount.minor
    conf["amount_minor"] = amount.confidence if amount.minor is not None else 0.0
    intent.entry_date = when.value
    conf["entry_date"] = when.confidence
    if when.note in ("direction_assumed_past", "weekday_assumed_past", "multiple_dates", "read_as_month_day"):
        analysis.warn("date_assumed", f"The date was read as {when.value.isoformat()} — please check it.")
    if when.value > today:
        analysis.warn("future_date", f"{when.value.isoformat()} is in the future.")

    # Accounts named in the sentence.
    mentions = _payment_mentions(low, ctx)
    blocked_low = [(m.start, m.end) for m in mentions]
    if kind == "transfer":
        _resolve_transfer(analysis, low, mentions, ctx)
    counterparty, cp_confidence = _find_counterparty(text, kind, ctx, _spans_in_text(text, low, blocked_low, amount, when))
    if kind != "transfer":
        intent.counterparty = counterparty
        conf["counterparty"] = cp_confidence if counterparty else 0.0
    remembered = ctx.memory.get((counterparty_key(counterparty), kind)) if counterparty else None

    if kind in ("expense", "income"):
        _resolve_payment(analysis, mentions, remembered, ctx)
    if kind != "transfer":
        _resolve_category(analysis, low, remembered, ctx)
        if kind == "expense" and kind_confidence == 0.6 and intent.category_account is not None:
            conf["kind"] = 0.8  # no verb, but the words point at an expense account: "Uber 450", "chai 20"
        center = _dimension(low, ctx.cost_centers)
        if center is not None:
            intent.cost_center_id, intent.cost_center_name = center.id, center.name
        project = _dimension(low, ctx.projects)
        if project is not None:
            intent.project_id, intent.project_name = project.id, project.name
        if tax_hint.mentioned and tax_hint.treatment != "none":
            assumed_direction = tax_hint.treatment is None
            intent.tax = TaxIntent(
                treatment=tax_hint.treatment or "inclusive", rate_bps=tax_hint.rate_bps, tax_minor=tax_hint.tax_minor,
                supply=tax_hint.supply, rate_source="stated" if tax_hint.rate_bps is not None else None)
            conf["tax"] = 0.6 if assumed_direction else 0.9
            if assumed_direction:
                analysis.warn("gst_treatment_assumed", "GST was mentioned without saying whether the amount includes it. "
                                                       "It was read as included — change it if GST is extra.")
    return analysis


def _spans_in_text(text: str, low: str, blocked_low: list[tuple[int, int]], amount: numbers.AmountResult,
                   when: dates.DateMatch) -> list[tuple[int, int]]:
    """Spans that cannot be a counterparty: account mentions, amounts, dates."""
    spans: list[tuple[int, int]] = []
    if len(low) == len(text):
        spans += blocked_low  # folding kept the offsets (no nukta dropped)
    else:
        for start, end in blocked_low:
            piece = low[start:end]
            at = fold(text).find(piece)
            if at >= 0:
                spans.append((at, at + len(piece)))
    spans += [(m.start, m.end) for m in amount.candidates]
    if when.explicit:
        spans.append((when.start, when.end))
    return spans


def _resolve_payment(analysis: Analysis, mentions: list[_Mention], remembered: Memory | None,
                     ctx: WorkspaceContext) -> None:
    intent, conf = analysis.intent, analysis.confidences
    resolved = [m for m in mentions if m.account is not None]
    open_ = [m for m in mentions if m.account is None]
    if len(resolved) == 1:
        intent.payment_account, conf["payment_account"] = resolved[0].account.ref, resolved[0].confidence  # type: ignore[union-attr]
        if resolved[0].confidence < 0.8:
            analysis.warn("payment_account_assumed",
                          f"No account matches the name you said; {resolved[0].account.name} is the only one of that type.")  # type: ignore[union-attr]
        return
    conf["payment_account"] = 0.0
    if len(resolved) > 1:
        analysis.payment_options = [m.account for m in resolved if m.account is not None]
        return
    if open_:
        analysis.payment_options = open_[0].options
        return
    fallback: Account | None = None
    if remembered is not None and remembered.payment_account_id is not None:
        fallback = ctx.account(remembered.payment_account_id)
    if fallback is None and ctx.default_payment_account_id is not None:
        fallback = ctx.account(ctx.default_payment_account_id)
    if fallback is not None and fallback.is_payment:
        intent.payment_account, conf["payment_account"] = fallback.ref, 0.8
        return
    pool = ctx.payment_accounts
    if len(pool) == 1:
        intent.payment_account, conf["payment_account"] = pool[0].ref, 0.9
        return
    analysis.payment_options = pool


def _resolve_transfer(analysis: Analysis, low: str, mentions: list[_Mention], ctx: WorkspaceContext) -> None:
    intent, conf = analysis.intent, analysis.confidences
    conf["payment_account"] = conf["transfer_to_account"] = 0.0
    cash = [a for a in ctx.payment_accounts if a.subtype == "cash"]
    bank = [a for a in ctx.payment_accounts if a.subtype == "bank"]
    resolved = [m for m in mentions if m.account is not None]
    source: Account | None = None
    target: Account | None = None
    if len(resolved) >= 2:
        first, second = resolved[0], resolved[1]
        # "X se Y" / "from X to Y": the account right before "se" or right after "from" is the source.
        after_first = low[first.end:first.end + 6].strip()
        before_first = low[max(0, first.start - 6):first.start].strip()
        before_second = low[max(0, second.start - 6):second.start].strip()
        if before_second.endswith("from") or (before_first.endswith("to") and not after_first.startswith(("se", "से"))):
            first, second = second, first
        source, target = first.account, second.account
    if lexicon.WITHDRAW_CUES.search(low) and len(bank) == 1 and len(cash) == 1 and (source is None or target is None):
        source, target = bank[0], cash[0]
    elif lexicon.DEPOSIT_CUES.search(low) and len(bank) == 1 and len(cash) == 1 and (source is None or target is None):
        source, target = cash[0], bank[0]
    if source is not None and target is not None and source.id != target.id:
        intent.payment_account, intent.transfer_to_account = source.ref, target.ref
        conf["payment_account"] = conf["transfer_to_account"] = 0.9
    analysis.payment_options = ctx.payment_accounts


def _resolve_category(analysis: Analysis, low: str, remembered: Memory | None, ctx: WorkspaceContext) -> None:
    intent, conf = analysis.intent, analysis.confidences
    kind = intent.kind
    # 1. What this workspace confirmed for this counterparty before.
    if remembered is not None and remembered.category_account_id is not None:
        account = ctx.account(remembered.category_account_id)
        if account is not None:
            intent.category_account = account.ref
            conf["category_account"] = min(0.95, 0.85 + 0.02 * remembered.hits)
            return
    # 2. Keyword lexicon — only when it points at exactly one account.
    hits = _lexicon_hits(low, kind, ctx)
    fixed = ctx.by_key("fixed_assets") if kind in ("expense", "bill") and lexicon.equipment(low) else None
    if len(hits) == 1 and fixed is None:   # "coffee roaster machine" is not a meal
        intent.category_account, conf["category_account"] = hits[0].ref, 0.9
        return
    # 3. The workspace's own account names.
    named = _name_matches(low, kind, ctx)
    if not hits and fixed is None and named and (len(named) == 1 or named[0][1] > named[1][1]):
        intent.category_account, conf["category_account"] = named[0][0].ref, named[0][1]
        return
    conf["category_account"] = 0.0
    likely = hits + [a for a, _ in named]
    if fixed is not None and fixed not in likely:
        likely.insert(0, fixed)  # offered, never assumed: whether to capitalise it is a person's decision
    analysis.category_shortlist = shortlist(kind, ctx, likely)
