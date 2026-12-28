"""Understanding one reply inside a conversation, without a model.

Pure functions. Given what Mira asked last, ``interpret`` turns "HDFC wala", "pehla", "bhool gaya",
"nahi, 6000 tha" or "rehne do" into one act. English, Hinglish and Devanagari. Costs no tokens.
When it returns ``unknown`` the service may ask a small cached classifier over the same options.
"""

from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass
from typing import Any, Literal

from koshai.core.money import format_inr
from koshai.modules.capture import review
from koshai.modules.capture.nlu import dates, lexicon, numbers
from koshai.modules.capture.nlu import intent as nlu
from koshai.modules.capture.nlu.intent import Account, WorkspaceContext
from koshai.modules.capture.nlu.words import fold, normalise_text
from koshai.modules.reminders import when

Act = Literal["answer", "narrow", "dont_know", "options", "yes", "no", "skip", "cancel", "repeat", "change", "unknown"]


def _any(*phrases: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\w)(?:" + "|".join(phrases) + r")(?!\w)", re.IGNORECASE)


# Matras are combining marks, so \w boundaries around Devanagari words are unreliable; search plainly.
def _hindi(*phrases: str) -> re.Pattern[str]:
    return re.compile("|".join(phrases))


# A greeting or a comma is needed: Mira is also a person's name, and "Mira ko 5000 diye" is a payment to her.
_NAME = r"(?:mira|meera|miraa|mirra|mirror|मीरा|मिरा)"
_WAKE = re.compile(rf"^\s*(?:(?:hey|hi|hello|ok|okay|hay|he|arre|suno|namaste|हे|हेय|हाय|हेलो|ओके|सुनो)[\s,]+{_NAME}(?!\w|['’])[\s,.!:-]*"
                   rf"|{_NAME}\s*(?:[,!:]\s*|$))", re.IGNORECASE)
_GREETING = re.compile(r"^\s*(?:hey|hi+|hello+|yo|namaste|namaskar|good\s+(?:morning|afternoon|evening)|नमस्ते|kaise\s+ho|"
                       r"how\s+are\s+you|sun(?:o|iye)?|hey\s+there)[\s,.!?]*$", re.IGNORECASE)
_THANKS = _any(r"thanks?(?:\s+you)?", r"shukriya", r"dhanyava?ad", r"thik\s+hai\s+bas", r"that'?s\s+all", r"bas\s+itna\s+hi")
_HELP = re.compile(
    r"\b(?:what\s+(?:all\s+)?can\s+you\s+do|what\s+do\s+you\s+do|who\s+are\s+you|what(?:'?s|\s+is)\s+your\s+name|who\s+is\s+mira|what\s+does\s+mira\s+(?:mean|stand\s+for)|help\s+me$|^help$|how\s+do\s+you\s+work|"
    r"tum\s+kya\s+kar\s+sakt[ei]|aap\s+kya\s+kar\s+sakt[ei]|kya\s+kar\s+sakt[ei]\s+ho|tum\s+kaun\s+ho|aap\s+kaun)\b", re.IGNORECASE)

_DONT_KNOW = _any(
    r"i\s+(?:don'?t|do\s+not|dont)\s+(?:know|remember|recall)", r"(?:i\s+)?(?:forgot|forget|have\s+forgotten)", r"not\s+sure",
    r"no\s+idea", r"can'?t\s+(?:remember|recall)", r"dunno", r"bhool\s+ga\w*", r"bhul\s+ga\w*", r"yaad\s+(?:nahi|nahin|nhi)\w*",
    r"pata\s+(?:nahi|nahin|nhi)", r"(?:nahi|nahin|nhi)\s+(?:pata|yaad|maloom)", r"maloom\s+nahi\w*")
_DONT_KNOW_HI = _hindi("भूल गय", "याद नहीं", "पता नहीं", "नहीं पता", "मालूम नहीं")
_OPTIONS = _any(
    r"options?", r"choices", r"what\s+are\s+(?:they|the\s+options|my\s+options)", r"walk\s+me\s+through", r"show\s+me\s+(?:them|all|the\s+(?:options|list|accounts))",
    r"list\s+them", r"vikalp", r"kya\s+kya\s+hai\w*", r"kaun\s*(?:se|si|sa)\s+(?:account|options?)", r"aur\s+batao", r"which\s+(?:ones|accounts)")
# Too common in ordinary sentences ("show me last 5 transactions") to mean the options unless they stand alone.
_OPTIONS_SHORT = _any(r"show\s+me", r"list", r"more", r"others?", r"batao", r"bata\s+do")
_OPTIONS_HI = _hindi("विकल्प", "ऑप्शन", "बताओ", "बताइए")
_YES = re.compile(
    r"^\W*(?:yes+|yeah|yep|yup|ya|ok(?:ay)?|sure|confirm(?:ed)?|correct|right|go\s+ahead|do\s+it|post(?:\s+it)?|save(?:\s+it)?|"
    r"(?:लिख|डाल|सेव|save|likh)\s*(?:कर\s+)?(?:दो|do|दीजिए|dijiye)|"
    r"please(?:\s+do)?|haa*n(?:\s*ji)?|han|haa|ji(?:\s+haa*n)?|sahi(?:\s+hai)?|bilkul|thee?k(?:\s+hai)?|kar\s+do|kardo|"
    r"daal\s+do|post\s+kar\s+do|confirm\s+kar(?:o|\s+do)|हाँ|हां|जी|ठीक है|सही है|कर दो|बिल्कुल)"
    r"(?:[\s,.!]+(?:yes|please|ji|haa*n|confirm|post|post\s+it|save|save\s+it|do\s+it|kar\s+do|kardo|sure|mira|meera|hai|it|that|go\s+ahead|sahi(?:\s+hai)?|thee?k(?:\s+hai)?|bilkul|kar\s+dijiye|हाँ|हां|जी|कर दो|कर दीजिए|ठीक है|सही है|बिल्कुल|(?:लिख|डाल|likh|daal)\s*(?:दो|do|दीजिए|dijiye)|save|सेव))*\W*$",
    re.IGNORECASE)
_NO = re.compile(
    r"^\W*(?:no+|nope|nah|not\s+now|don'?t(?:\s+(?:post|save|do)(?:\s+it)?)?|nahi+n?|nhi|na|mat\s+karo|galat(?:\s+hai)?|wrong|"
    r"incorrect|नहीं|गलत|मत करो)(?:[\s,.!]+(?:no|nahi|thanks?|thank\s+you|don'?t|please|it|that'?s\s+wrong|galat|hai|wrong))*\W*$",
    re.IGNORECASE)
_SKIP = _any(r"skip(?:\s+it|\s+this)?", r"later", r"baad\s+(?:mein|me)", r"not\s+now", r"abhi\s+nahi\w*", r"leave\s+it\s+(?:for\s+now|as\s+draft)",
             r"save\s+(?:it\s+)?as\s+(?:a\s+)?draft", r"finish\s+(?:it\s+)?later")
_SKIP_HI = _hindi("बाद में", "अभी नहीं")
_CANCEL = _any(r"cancel(?:\s+(?:it|this|that|karo|kar\s+do))?", r"discard(?:\s+it)?", r"never\s*mind", r"forget\s+(?:it|about\s+it)", r"delete\s+(?:it|this)",
               r"rehne\s+do", r"chhod(?:o|\s+do)", r"chod(?:o|\s+do)", r"mat\s+(?:save|record|log|post|likh\w*|daal\w*|rakh\w*)(?:\s+kar\w*)?", r"(?:save|record|log|post)\s+mat\s+kar\w*", r"hata\s+do", r"stop", r"abort", r"scrap\s+(?:it|this)")
_CANCEL_HI = _hindi("रहने दो", "छोड़ो", "छोड़ दो", "रद्द", "हटा दो", r"मत\s+(?:लिख|डाल|रख|सेव|रिकॉर्ड)", r"(?:सेव|रिकॉर्ड)\s+मत")
_REPEAT = _any(r"repeat(?:\s+(?:it|that))?", r"say\s+(?:it\s+|that\s+)?again", r"what\s+did\s+you\s+(?:say|ask)", r"pardon", r"phir\s+se\s+(?:bolo|batao)",
               r"dobara(?:\s+(?:bolo|batao))?", r"kya\s+(?:bola|kaha|poocha)", r"come\s+again")
_CORRECT = _any(r"change", r"correct(?:ion)?", r"actually", r"instead", r"wrong", r"galat", r"badlo", r"badal\s+do", r"sorry", r"no", r"nahi+n?",
                r"not", r"should\s+be", r"edit", r"fix", r"update", r"make\s+it", r"it\s+was", r"tha", r"nhi")
_CORRECT_HI = _hindi("बदल", "गलत", "नहीं")
_FIELD_WORDS: list[tuple[str, re.Pattern[str]]] = [
    ("amount_minor", _any(r"amount", r"rakam", r"price", r"figure", r"kitna", r"राशि", r"रकम")),
    ("payment_account", _any(r"payment\s+account", r"paid\s+from", r"bank(?:\s+account)?", r"account", r"khata", r"payment\s+method")),
    ("category_account", _any(r"category", r"head", r"purpose", r"kis\s*liye", r"what\s+it\s+was\s+for", r"expense\s+type")),
    ("entry_date", _any(r"date", r"tarikh", r"din", r"day")),
    ("counterparty", _any(r"vendor", r"customer", r"party", r"name", r"naam", r"supplier")),
]
_ORDINALS: list[tuple[int, re.Pattern[str]]] = [
    (0, _any(r"first(?:\s+one)?", r"1st", r"pehl[aei]", r"pahl[aei]", r"option\s+(?:1|one|a)", r"number\s+(?:1|one)")),
    (1, _any(r"second(?:\s+one)?", r"2nd", r"do+sr[aei]", r"option\s+(?:2|two|b)", r"number\s+(?:2|two)")),
    (2, _any(r"third(?:\s+one)?", r"3rd", r"tee?sr[aei]", r"option\s+(?:3|three|c)", r"number\s+(?:3|three)")),
    (3, _any(r"fourth(?:\s+one)?", r"4th", r"chauth[aei]", r"option\s+(?:4|four|d)", r"number\s+(?:4|four)")),
    (-1, _any(r"last(?:\s+one)?", r"aakhri", r"akhri")),
]
_PERSONAL = _any(r"personal(?:ly)?", r"my\s+(?:own\s+)?(?:pocket|money|card|account)", r"own\s+(?:pocket|money)", r"apn[ei]\s+(?:jeb|paise?|card)\w*",
                 r"khud\s+(?:se|ne|ke)", r"jeb\s+se", r"reimburs\w*", r"out\s+of\s+(?:my\s+)?pocket")
_KIND_WORDS: list[tuple[str, re.Pattern[str]]] = [
    ("transfer", _any(r"transfer\w*", r"moved?", r"between\s+(?:my\s+)?accounts")),
    ("income", _any(r"received?", r"income", r"sale", r"mil[ae]", r"aay[ae]", r"got", r"money\s+in", r"came\s+in", r"credit(?:ed)?")),
    ("expense", _any(r"spent", r"spend", r"expense", r"paid", r"pay(?:ment)?", r"kharch\w*", r"diy[ae]", r"de\s+d[oi]\w*", r"gave", r"money\s+out", r"went\s+out", r"debit(?:ed)?")),
    ("note", _any(r"note", r"reminder")),
]

_QUESTION_START = re.compile(
    r"^\W*(?:(?:and|aur|ok(?:ay)?|so|acha+|accha|hey|please|pls|well|toh?)[\s,]+)*"
    r"(?:what|what'?s|whats|how|why|when|where|who|which|is|are|was|were|do|does|did|am|should|shall|has|have|had|will|would|could|may|might|"
    r"explain|tell\s+me|show|compare|define|calculate|summari[sz]e|list|kya|kaise|kab|kahan|kaun|kyu|kyun|kyon|kitn[aei]|batao|samjhao|"
    r"mujhe\s+batao|do\s+you\s+know)(?!\w)", re.IGNORECASE)
_QUESTION_START_HI = re.compile(r"^\W*(?:क्या|कैसे|कब|कहाँ|कहां|कौन|क्यों|कितन|बताओ|समझाओ)")
_QUESTION_ANY = _any(r"kitn[aei]", r"kya\s+hai", r"kya\s+hota", r"kaise", r"kab\s+tak", r"batao", r"bataiye", r"how\s+much", r"how\s+many", r"do\s+you\s+know",
                     r"tell\s+me", r"can\s+i", r"can\s+you\s+(?:tell|explain|show)", r"kyu+n?", r"kyon")
_QUESTION_ANY_HI = _hindi("कितन", "क्या है", "क्या होता", "कैसे", "बताओ", "बताइए", "क्यों")
_COMMAND = re.compile(
    r"\b(?:log|record|add|enter|note\s+down|book|save|capture|likh\s*(?:o|lo|do|na)|daal\s*(?:o|do)|chadha\s*(?:o|do)|entry\s+(?:karo|kar\s+do|banao))\b",
    re.IGNORECASE)
_ENTRY_NOUN = _any(r"entr(?:y|ies)", r"expenses?", r"transactions?", r"payments?", r"income", r"receipts?", r"bills?", r"kharch[ae]?", r"spend\w*")
_HOW = re.compile(r"^\W*(?:how|kaise|why|when|what|should|kya|is|does|do\s+you|कैसे|क्या)\b", re.IGNORECASE)
_PUSHBACK = _any(
    r"(?:i\s*a?'?m|it\s*i?'?s|this\s+is|that\s+is|that'?s|its|im)\s+(?:very\s+much\s+|totally\s+|actually\s+|still\s+)?(?:in|on)[\s-]*(?:the\s+)?topic",
    r"(?:is|was)\s+(?:related|relevant)", r"it'?s\s+(?:related|relevant)", r"not\s+(?:off|out\s+of)[\s-]*topic", r"related\s+to\s+(?:my|our|the)\s+(?:business|company|work|books)",
    r"(?:it'?s|this\s+is|it\s+is|that'?s)\s+(?:for|about)\s+(?:my|our|the)\s+(?:business|company|work|office|client|startup)", r"topic\s+(?:se|ka|mein|me)\s+(?:hi\s+)?hai",
    r"business\s+(?:se|ka|ke)\s+(?:hi\s+)?(?:related|liye|hai)", r"in\s+topic", r"on\s+topic")
_FOLLOW_UP = re.compile(r"^\W*(?:and|what\s+about|how\s+about|aur|same\s+for|और)\b"
                        r"|^\W*(?:(?:last|this|previous|pichh?l[ea]|iss?)\s+(?:month|week|year|quarter|mahin[ae]|haft[ae]|saal)|(?:पिछले|इस)\s+(?:महीने|हफ्ते|साल))\W*$", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class Reply:
    act: Act
    field: str | None = None
    value: str | None = None
    options: list[dict[str, Any]] = dataclasses.field(default_factory=list)  # for ``narrow``


def strip_wake(text: str) -> tuple[str, bool]:
    """Remove a leading "Hey Mira". Returns ``(rest, was_addressed)``."""
    rest = _WAKE.sub("", text, count=1).strip()
    return rest, rest != text.strip()


# Words that are Hinglish markers for capture but ordinary English in conversation ("what can you do", "the").
_ALSO_ENGLISH = frozenset("do the to me main hi are is in on at a i so bill din par char das sat tin of or and not no be we he she it an as "
                          "have has can what how who you us log".split())


_HINGLISH_TALK = frozenset("bhool bhul gaya gayi yaad pata maloom haan han ji nahin nhi theek thik sahi galat batao bataiye baad rehne chhodo kya kaise "
                           "kab kahan kaun kitna kitni kitne kyu kyun mera meri mere aap tum mujhe apni apne pehla doosra dusra teesra bolo accha acha "
                           "namaste shukriya dhanyavad khud jeb nakad".split())


# Small words that an account name can hold: "Cash in hand" does not mean the person has changed to English.
_NOT_A_SWITCH = frozenset("in on at of to a an and or for by".split())


def is_hinglish(text: str, hint: str | None, previous: str | None) -> bool:
    """Which language to reply in: Hinglish when the words are, English when they are; short replies keep the last one."""
    if re.search(r"[\u0900-\u097F]", text):
        return True
    words = [w.lower() for w in re.findall(r"[A-Za-z]+", text)]
    if any((w in lexicon.HINGLISH_MARKERS or w in _HINGLISH_TALK) and w not in _ALSO_ENGLISH for w in words):
        return True
    if len(words) <= 4 and previous and not any(w in _ALSO_ENGLISH and w not in _NOT_A_SWITCH for w in words):
        return previous.startswith("hi")
    return False if words else (hint or previous or "").startswith("hi")


def is_greeting(text: str) -> bool:
    return bool(_GREETING.match(text))


def is_thanks(text: str) -> bool:
    return bool(_THANKS.search(text)) and len(text.split()) <= 6


def is_help(text: str) -> bool:
    return bool(_HELP.search(text))


def is_pushback(text: str) -> bool:
    return bool(_PUSHBACK.search(text))


def pushback_reason(text: str) -> str:
    """What is left of "no, it is on topic because ..." once the claim itself is removed."""
    rest = re.sub(r"\b(?:no+|nahi+n?|yes|but|because|kyunki|bro|bhai|mira|meera|please|i\s+said)\b", " ", _PUSHBACK.sub(" ", text), flags=re.I)
    return " ".join(re.sub(r"[^\w\s₹%&.-]", " ", rest).split())


def is_follow_up(text: str) -> bool:
    return bool(_FOLLOW_UP.match(text)) and len(text.split()) <= 8


def is_yes(text: str) -> bool:
    return bool(_YES.match(text))


def is_no(text: str) -> bool:
    return bool(_NO.match(text))


def is_question(text: str) -> bool:
    """A question must never become a transaction ("how much did I pay AWS?"); a request to log may be phrased as one."""
    if _COMMAND.search(text) and not _HOW.match(text):
        return False
    return text.rstrip().endswith("?") or any(p.search(text) for p in (
        _QUESTION_START, _QUESTION_START_HI, _QUESTION_ANY, _QUESTION_ANY_HI))


def wants_logging(text: str, ctx: WorkspaceContext) -> bool:
    """Is this something to put in the books? (Call only for text that is not a question.)"""
    clean = normalise_text(text)
    amount = numbers.parse_amount(clean, today=ctx.today)
    has_amount = amount.minor is not None or amount.ambiguous
    if _COMMAND.search(clean) and (has_amount or _ENTRY_NOUN.search(clean)):
        return True
    kind, confidence = nlu._detect_kind(fold(clean), has_amount)
    if kind == "note":
        return bool(re.match(r"^\W*(?:note|yaad\s+rakh|remember\s+(?:to|that)|remind)", clean, re.IGNORECASE))
    if has_amount:
        return True
    return kind != "unknown" and confidence >= 0.85


_BACK = re.compile(r"^\W*(?:(?:haa*n|yes|no|nahi+n?|are|arre|हाँ|हां|नहीं|अरे|जी)[\s,.]+)*(?:ye+h?|wo+h?|vo+h?|wahi|yahi|isko|ise|isse|usko|use|usse|iska|uska|iske|uske|isme(?:in)?|usme(?:in)?|"
                   r"that|this|it|ये|यह|वो|वह|वही|यही|इसे|इसको|उसे|उसको|इसका|उसका|इसके|उसके|इसमें|उसमें)(?=[\s,.]|$)", re.IGNORECASE)


def points_back(text: str) -> bool:
    """"Ye maine travel ke liye diye the", "isko cash mein daal do": about the payment being discussed."""
    return bool(_BACK.match(text))


def starts_new_entry(text: str, asked: str, ctx: WorkspaceContext, *, open_amount: int | None = None) -> bool:
    """While one entry is open: "paid 500 for chai, cash" is a second entry, not an answer to "which account?"."""
    clean = normalise_text(text)
    if asked == "amount_minor" or is_question(clean) or len(clean.split()) < 3 or points_back(clean):
        return False
    amount = numbers.parse_amount(clean, today=ctx.today)
    if amount.minor is None or amount.minor == open_amount or _is_correction(clean):
        return False
    if amount.confidence < 0.6:
        return False        # "for 2 people" is not two rupees
    return nlu._detect_kind(fold(clean), True)[1] >= 0.75


def _amounts(text: str, ctx: WorkspaceContext) -> list[numbers.AmountMatch]:
    """Clear amounts in a correction. A leading "no" is a refusal here, not "No. 6000"."""
    return [m for m in numbers.find_amounts(re.sub(r"^\W*no+[\s,.]+", "", text, flags=re.IGNORECASE), today=ctx.today) if not m.ambiguous]


def _is_correction(text: str) -> bool:
    return bool(_CORRECT.search(text) or _CORRECT_HI.search(text))


def _tokens(text: str) -> set[str]:
    return {t for t in nlu._tokens(text) if len(t) >= 2}


_NOISE = {"account", "bank", "the", "wala", "wali", "wale", "se", "from", "it", "was", "is", "my", "of", "and", "expense", "expenses", "to",
          "ka", "ki", "ke", "mein", "me", "for", "hai", "tha", "thi", "one", "on", "in", "at", "please"}


# "the second one please" picks an option; "delete my last entry" does not.
_CHOOSING = {"please", "pls", "option", "options", "number", "choose", "select", "pick", "use", "take", "go", "with", "want", "think", "ll", "yes",
             "haan", "ji", "karo", "kar", "do", "rakho", "lo", "hi", "that", "would", "be", "let", "in", "on"}


def names_account(text: str, accounts: list[Account]) -> Account | None:
    """The one account whose name these few words are: "fixed assets", said at the read-back."""
    said = _tokens(text) - _NOISE - _CHOOSING
    if not said or len(text.split()) > 6:
        return None
    found = []
    for account in accounts:
        words = _tokens(account.name)
        if said <= words | {w[:-1] for w in words if w.endswith("s")} | {w + "s" for w in words}:
            found.append(account)
    return found[0] if len(found) == 1 else None


def _match_options(text: str, options: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Options whose own words were said. The best overlap wins; ties are returned together."""
    said = _tokens(text) - _NOISE
    codes = {t for t in re.findall(r"\d{3,6}", text)}
    best: list[dict[str, Any]] = []
    top = 0
    for option in options:
        words = _tokens(str(option.get("label", ""))) - _NOISE
        score = len({w for w in words if w in said or (w.endswith("s") and w[:-1] in said) or w + "s" in said})
        if codes & set(re.findall(r"\d{3,6}", str(option.get("hint") or ""))):
            score += 5
        if score > top:
            best, top = [option], score
        elif score and score == top:
            best.append(option)
    return best


def _account_option(account: Account) -> dict[str, Any]:
    return review._account_option(account)


def _pick(field_name: str, found: list[Account]) -> Reply | None:
    unique = list(dict.fromkeys(found))
    if len(unique) == 1:
        return Reply("answer", field_name, str(unique[0].id))
    if unique:
        return Reply("narrow", field_name, options=[_account_option(a) for a in unique[:4]])
    return None


_DENIED = re.compile(r"(?:(?<!\w)(?:not|no|except)\s+(?:from\s+|the\s+)?[^\s,.]+(?:\s+card)?|[^\s,.।]+\s+(?:(?:card|bank|account)\s+)?(?:se\s+|mein\s+|से\s+|में\s+)?(?:nahi+n?(?!\w)|नहीं))", re.IGNORECASE)


def _without_denied(text: str) -> str:
    """"Not cash, bank" -> "bank": what was ruled out is not the answer. Unchanged when nothing else was said."""
    rest = _DENIED.sub(" ", text).strip(" ,.।")
    return rest if _tokens(rest) - _CHOOSING - {"account", "the", "se", "from", "hai", "tha"} else text


def match_answer(text: str, asked: str, options: list[dict[str, Any]], offered: list[dict[str, Any]], kind: str,
                 ctx: WorkspaceContext) -> Reply | None:
    """Read ``text`` as the answer to the question about ``asked``. ``offered`` is what was read out (for "the second one")."""
    if asked in ("payment_account", "transfer_to_account", "category_account"):
        text = _without_denied(text)
    low = fold(text)
    if asked in ("payment_account", "transfer_to_account", "category_account", "kind", "tax_rate_bps", "amount_minor"):
        pool = offered or options
        if pool and len(text.split()) <= 5:
            for index, pattern in _ORDINALS:
                if pattern.search(text) and not _tokens(pattern.sub(" ", text)) - _NOISE - _CHOOSING and (index == -1 or index < len(pool)):
                    return Reply("answer", asked, str(pool[index]["value"]))
            digit = re.fullmatch(r"\W*([1-9])\W*", text)
            if digit and asked not in ("amount_minor", "tax_rate_bps") and int(digit[1]) <= len(pool):
                return Reply("answer", asked, str(pool[int(digit[1]) - 1]["value"]))
    if asked == "kind":
        for value, pattern in _KIND_WORDS:
            if pattern.search(text):
                return Reply("answer", asked, value)
    elif asked == "amount_minor":
        amount = numbers.parse_amount(text, today=ctx.today)
        if amount.minor:
            return Reply("answer", asked, str(amount.minor))
        if amount.options:
            return Reply("narrow", asked, options=[o for o in options if o["value"] in {str(v) for v in amount.options}] or options)
    elif asked == "entry_date":
        when = dates.parse_date(text, today=ctx.today)
        if when.explicit:
            return Reply("answer", asked, when.value.isoformat())
    elif asked == "tax_rate_bps":
        found = re.search(r"(\d{1,2}(?:\.\d+)?)", text)
        if found:
            bps = round(float(found[1]) * 100)
            if any(str(bps) == str(o["value"]) for o in options) or not options:
                return Reply("answer", asked, str(bps))
    elif asked in ("payment_account", "transfer_to_account"):
        if asked == "payment_account" and _PERSONAL.search(text) and any(o["value"] == review.PERSONAL_OPTION for o in options):
            return Reply("answer", asked, review.PERSONAL_OPTION)
        mentions = nlu._payment_mentions(low, ctx)
        allowed = {str(o["value"]) for o in options}
        found_accounts = [a for m in mentions for a in ([m.account] if m.account else m.options)
                          if not allowed or str(a.id) in allowed or kind == "expense"]
        picked = _pick(asked, found_accounts)
        if picked:
            return picked
        hits = _match_options(text, options)
        if len(hits) == 1:
            return Reply("answer", asked, str(hits[0]["value"]))
        if hits:
            return Reply("narrow", asked, options=hits[:4])
    elif asked == "category_account":
        hits = _match_options(text, options)
        if len(hits) == 1:
            return Reply("answer", asked, str(hits[0]["value"]))
        lexicon = nlu._lexicon_hits(low, kind, ctx)
        if len(lexicon) == 1:
            return Reply("answer", asked, str(lexicon[0].id))
        named = nlu._name_matches(low, kind, ctx)
        strongest = [a for a, score in named if score == named[0][1]] if named else []
        picked = _pick(asked, lexicon or strongest)
        if picked:
            return picked
        if hits:
            return Reply("narrow", asked, options=hits[:4])
    elif asked == "counterparty":
        name = re.sub(r"^\W*(?:it\s+(?:was|is)|it'?s|to|from|vendor|customer|name\s+is|naam|the\s+(?:vendor|customer)\s+(?:is|was))\s+", "", text,
                      flags=re.IGNORECASE).strip(" .!,")
        name = re.sub(r"\s+(?:ko|se|ka|hai|tha)$", "", name, flags=re.IGNORECASE)
        if 1 <= len(name.split()) <= 6 and len(name) >= 2 and not is_question(text):
            return Reply("answer", asked, name[:200])
    return None


_WRITE = _any(r"likh\w*", r"write", r"put", r"name", r"naam", r"rakh\w*", r"kar\s+do", r"bol\w*", r"meant")
_WRITE_HI = _hindi("लिख", "नाम", "कर दो", "रखो", "रखिए", "बोल")
_NOT_THIS = re.compile(r"(?<!\w)(?:not|nahi+n?|nhi)(?!\w)|नहीं", re.IGNORECASE)


_SWAP = re.compile(r"^\W*([^\W\d_][^\s,]*)\s+(?:nahi+n?|nhi|नहीं)[\s,]+([^\W\d_][^\s,]*(?:\s+[^\W\d_][^\s,]*)?)\W*$", re.IGNORECASE)


def new_party(text: str, current: str | None, kind: str = "expense") -> str | None:
    """"Rajesh ko nahi, travel agent ko", "write it to Anita": the name that should be there instead."""
    if not (_NOT_THIS.search(text) or _WRITE.search(text) or _WRITE_HI.search(text)):
        return None
    marks = [m.start() for m in re.finditer(r"(?<!\w)(?:ko|se|को|से)(?!\w)", text, re.IGNORECASE)]
    names = [(at, name) for at in marks if (name := nlu._name_before(text, at))]
    names += [(m.end(), name) for m in re.finditer(r"\b(?:to|from)\s+", text, re.IGNORECASE) if (name := nlu._name_after(text, m.end()))]
    if (swap := _SWAP.match(text)) and all(nlu._is_name(w) for part in swap.groups() for w in part.split()) and current and fold(swap[1]) in fold(current):
        return swap[2]
    names += [(m.end(), name) for m in nlu._NAMED.finditer(text) if (name := nlu._name_after(text, m.end()))]
    old = fold(current or "")
    fresh = [(at, name) for at, name in sorted(names) if fold(name) not in old]
    denied = _NOT_THIS.search(text)
    after = [name for at, name in fresh if denied and at > denied.start()]
    return (after or [name for _, name in fresh] or [None])[0]


def pays_from(kind: str, ctx: WorkspaceContext) -> list[Account]:
    """Where the money can come from. Money cannot arrive on a credit card."""
    return [a for a in ctx.payment_accounts if a.is_cash or kind not in ("income", "transfer")]


def also_said(text: str, missing: set[str], kind: str, ctx: WorkspaceContext, *, has_party: bool) -> dict[str, str]:
    """Other details of the open entry that the same words give: only ones it still lacks, and only clear ones."""
    out: dict[str, str] = {}
    low = fold(text)
    if "payment_account" in missing:
        said = [m.account for m in nlu._payment_mentions(low, ctx) if m.account in pays_from(kind, ctx) and m.confidence >= 0.8]
        if len(said) == 1:
            out["payment_account"] = str(said[0].id)
    if "category_account" in missing:
        hits = nlu._lexicon_hits(low, kind, ctx)
        if len(hits) == 1:
            out["category_account"] = str(hits[0].id)
    if not has_party and kind != "transfer" and len(text.split()) >= 4:
        blocked = [(m.start, m.end) for m in nlu._payment_mentions(low, ctx)]
        name, sure = nlu._find_counterparty(text, kind, ctx, blocked)
        if name and sure >= 0.8:
            out["counterparty"] = name
    return out


_RESUME = re.compile(r"(?<!\w)(?:pehl[ie]|pahl[ie]|pichh?l[ie]|purani|earlier|previous|first|old|parked)\s+(?:wal[ie]\s+)?(?:entry|draft|one|wal[ie])(?!\w)|(?:पहली|पिछली|पुरानी)\s+(?:वाली\s*)?(?:entry|एंट्री|draft|ड्राफ्ट|वाली)", re.IGNORECASE)


def wants_earlier(text: str) -> bool:
    """"Pehli wali entry poori karo": go back to the one that was put aside."""
    return bool(_RESUME.search(text)) and len(text.split()) <= 10 and not is_question(text) and not asks_undo(text)


def read_change(text: str, kind: str, ctx: WorkspaceContext, *, explicit_only: bool, party: str | None = None) -> Reply | None:
    """A correction to a field already filled: "amount 6000", "nahi, HDFC se", "date kal ki thi".

    With ``explicit_only`` a correcting word or the field's name must be present.
    """
    named = next((name for name, pattern in _FIELD_WORDS if pattern.search(text)), None)
    said_name = new_party(text, party, kind) if named in (None, "counterparty") else None
    if explicit_only and not (_is_correction(text) or named or said_name):
        return None
    amounts = _amounts(text, ctx)
    if amounts and named in (None, "amount_minor", "payment_account", "category_account"):
        # "5000 nahi 6000": the last amount said is the correction.
        return Reply("change", "amount_minor", str(amounts[-1].minor))
    when = dates.parse_date(text, today=ctx.today)
    if when.explicit:
        return Reply("change", "entry_date", when.value.isoformat())
    if said_name and kind != "transfer":
        return Reply("change", "counterparty", said_name)
    order = [named] if named in ("payment_account", "category_account", "counterparty") else ["payment_account", "category_account"]
    for target in order:
        assert target is not None
        if kind in ("bill", "invoice", "claim") and target == "payment_account":
            continue
        if target == "counterparty":
            found = re.search(r"(?:vendor|customer|party|name|naam|supplier)\s+(?:is|was|to|should\s+be|hai|:)?\s*(.{2,80})$", text, re.IGNORECASE)
            if found:
                return Reply("change", "counterparty", found[1].strip(" .!,"))
            continue
        options = [_account_option(a) for a in (pays_from(kind, ctx) if target == "payment_account" else ctx.category_accounts(kind))]
        hit = match_answer(text, target, options, [], kind, ctx)
        if hit is not None and hit.act == "answer":
            return Reply("change", target, hit.value)
        if hit is not None and hit.act == "narrow" and named == target:
            return hit
    return Reply("change", named) if named else None


# "No, for now, just stop. I'll tell you later", "keep it in draft": however long, it means stop and keep it.
_PARK = re.compile(r"\bjust\s+stop\b|\bstop\s+(?:it|this|for\s+now|here)\b|\b(?:keep|leave|save|put|rakh\w*)\b.{0,20}\b(?:in|as|to|ko)?\s*(?:a\s+|the\s+)?drafts?\b|\bdrafts?\s+(?:mein|me|main)\s+(?:rakh|rehne|daal|chhod)\w*|"
                   r"\b(?:i'?ll|i\s+will|let\s+me)\s+(?:tell|do|finish|decide|complete)\b.{0,25}\blater\b|ड्राफ्ट\s+में\s+(?:रख|रहने|डाल|छोड़)|খসড়া(?:য়|তে)?\s+রা(?:খ|খো)", re.IGNORECASE)
_REPORT = re.compile(r"^\W*(?:please\s+|i\s+want\s+to\s+|can\s+i\s+|how\s+(?:do|can)\s+i\s+)?report\s+(?:(?:this|the|an?|that)\s+)?(?:issue|problem|bug|error|mistake|it|this|reply|answer|chat|conversation|response)\W*$|"
                     r"^\W*(?:(?:isko|ise|yeh?|is\s+\w+\s+ko|इसको|इसे|यह|ये)\s+)?(?:report|रिपोर्ट)\s+(?:karo|kar\s+do|karna\s+hai|karni\s+hai|करो|कर\s+दो|करना\s+है|করো|করুন)\W*$|^\W*(?:এটা\s+)?রিপোর্ট\s+(?:করো|করুন|করতে\s+চাই)\W*$", re.IGNORECASE)


def wants_report(text: str) -> bool:
    return bool(_REPORT.match(text))


# Every word must be one of these, so "close the March books" and "band kaise karun" are not a goodbye.
_LEAVE = frozenset("exit quit close closed bye goodbye byebye band alvida बंद बन्द एग्जिट एक्जिट एग्ज़िट एक्ज़िट क्लोज क्लोज़ बाय अलविदा".split())
_LEAVE_WITH = frozenset(
    "yes yeah ok okay no now right just please and then so it this that mira meera the chat window conversation session can could you u i want to me my for thank thanks good "
    "haan han haa ji abhi ab ise isko yeh ye bas chalo karo kar do kardo de dijiye kijiye karna hai hain theek thik shukriya dhanyavad "
    "हाँ हां जी अभी अब इसे इसको यह ये बस चलो करो कर दो दे दीजिए कीजिए करना है हैं ठीक शुक्रिया धन्यवाद मीरा चैट विंडो को प्लीज और तो नहीं".split())


_DONE_TALKING = re.compile(
    r"^\W*(?:(?:ok(?:ay)?|no|nahi|thanks?|thank\s+you|theek\s+hai|thik\s+hai|haan?|bas|and|mira|meera)[\s,.!]+)*"
    r"(?:i\s*a?'?m\s+(?:all\s+)?done(?:\s+(?:now|for\s+(?:now|today)|talking))?|(?:that(?:'?s|\s+is)\s+(?:all|it)|that\s+will\s+be\s+all)(?:\s+for\s+(?:now|today))?|nothing\s+else|"
    r"stop\s+(?:listening|the\s+conversation)|(?:sunna|suna?na)\s+band\s+kar\w*(?:\s+do)?|bas\s+(?:itna|itni)\s+h[iy](?:\s+(?:tha|hai))?|aur\s+kuch\s+nahi|"
    r"बस\s+इतना\s+ही(?:\s+(?:था|है))?|और\s+कुछ\s+नहीं|सुनना\s+बंद\s+कर(?:ो|\s+दो)?)"
    r"(?:[\s,.!]+(?:thanks?|thank\s+you|mira|meera|shukriya|dhanyavad|शुक्रिया|धन्यवाद))*\W*$", re.IGNORECASE)


def done_talking(text: str) -> bool:
    """"I'm done", "bas itna hi": the end of the conversation, unless she has just asked whether something was done."""
    return bool(_DONE_TALKING.match(text))


def wants_to_leave(text: str) -> bool:
    """"Exit kar do, band karo ise": close Mira's window. The whole message must say it."""
    words = re.sub(r"[^\w\s\u0900-\u0963]", " ", text.lower().replace("-", "")).replace("।", " ").split()
    return 0 < len(words) <= 16 and any(w in _LEAVE for w in words) and all(w in _LEAVE or w in _LEAVE_WITH for w in words)


def control(text: str) -> Reply | None:
    """Words that steer the conversation, whatever was asked."""
    short = len(text.split()) <= 8
    if _DONT_KNOW.search(text) or _DONT_KNOW_HI.search(text):
        return Reply("dont_know")
    if short and (_CANCEL.search(text) or _CANCEL_HI.search(text)):
        return Reply("cancel")
    if len(text.split()) <= 20 and _PARK.search(text) and not re.search(r"\d", text):
        return Reply("skip")
    if short and (_SKIP.search(text) or _SKIP_HI.search(text)):
        return Reply("skip")
    if short and _REPEAT.search(text):
        return Reply("repeat")
    return None


def wants_options(text: str) -> bool:
    words = len(text.split())
    return (words <= 9 and bool(_OPTIONS.search(text) or _OPTIONS_HI.search(text))) or (words <= 3 and bool(_OPTIONS_SHORT.search(text)))


def interpret(text: str, asked: str, options: list[dict[str, Any]], offered: list[dict[str, Any]], kind: str,
              ctx: WorkspaceContext) -> Reply:
    clean = normalise_text(text)
    steer = control(clean)
    if steer is not None:
        return steer
    if wants_options(clean) and not _match_options(clean, options):
        return Reply("options")
    if is_yes(clean):
        return Reply("yes")
    if is_no(clean):
        return Reply("no")
    if asked != "amount_minor" and _is_correction(clean):
        amounts = _amounts(clean, ctx)
        if amounts:
            return Reply("change", "amount_minor", str(amounts[-1].minor))
    if not is_question(clean):
        answer = match_answer(clean, asked, options, offered, kind, ctx)
        if answer is not None:
            return answer
    return Reply("unknown")


# --- reminders and late details ------------------------------------------------------------------

_REMIND = re.compile(r"(?<!\w)(?:remind\s+(?:me|us)(?:\s+again)?|(?:set|add|create|put|keep|make)\s+(?:me\s+)?(?:a\s+|the\s+)?reminder|reminder\s+(?:set|laga|daal)\w*(?:\s+(?:karo|kar\s+do|do|dena))?|"
                     r"reminder\s+(?=for|to|in|at|about|after)|ask\s+me\s+(?:again|later))(?!\w)", re.IGNORECASE)
_REMIND_HI = re.compile(r"(?<!\w)(?:mujhe\s+)?yaad\s+(?:dil[aw]\w*|kar[wv]?a\w*)(?:\s+(?:dena|do|dijiye|dijiyega))?(?!\w)|(?:मुझे\s+)?याद\s+(?:दिला|करा)\S*(?:\s+(?:देना|दो|दीजिए))?", re.IGNORECASE)
# "Kal Ramesh ko 5000 dene ka reminder lagao": everything before the word is what to remind about, not an entry.
_REMIND_LAST = re.compile(r"\s+(?:ka|ki|ke\s+liye|का|की|के\s+(?:लिए|लिये))\s+(?:ek\s+|एक\s+)?(?:reminder|रिमाइंडर)\s+(?:set|laga|daal|bana|rakh|kar|सेट|लगा|डाल|बना|रख|कर)\S*(?:\s+(?:karo|kar|do|dena|dijiye|कर\S*|दो|देना|दीजिए))*\W*$", re.IGNORECASE)
_LATER_DOC = re.compile(r"\b(?:(?:upload|attach|add|send|share|give|provide)\w*\b.{0,40}\b(?:invoice|bill|receipt|serial\s+number)\b.{0,20}\b(?:later|baad\s+me(?:in)?|afterwards|tomorrow|kal)|"
                        r"(?:invoice|bill|receipt|rasee?d|serial\s+number)\b.{0,20}\b(?:later|baad\s+me(?:in)?|kal)\b.{0,20}\b(?:upload|attach|add|send|dunga|dungi|doonga|doongi|de\s+dunga|karunga|karungi))\b", re.IGNORECASE)
_MY_REMINDERS = re.compile(r"^\W*(?:(?:what|show|list|any|which|see|open|tell\s+me|do\s+i\s+have|mere|mera)\b.*\breminders?\b.*|reminders?\s*(?:dikhao|batao)?)\W*$"
                           r"|^\W*(?:(?:मेरे|मेरा|सारे|सब)\s+)*(?:reminders?|रिमाइंडर\S*)\s*(?:दिखा\S*|बता\S*|dikha\w*|bata\w*)?\W*$", re.IGNORECASE)
_ANY_REMINDERS = re.compile(r"\b(?:is|are)\s+there\s+(?:any\s+)?reminders?\b|\bany\s+reminders?\s+(?:for\s+(?:me|us|today|tomorrow)|today|due|left|pending)\b|\bwhat\s+are\s+my\s+reminders?\b|\bdo\s+i\s+have\s+(?:any\s+)?reminders?\b", re.IGNORECASE)
_JOIN = re.compile(r"(?:[\s,.;:-]|(?<!\w)(?:and|but|so|please|kindly|pls|plz|aur|par|lekin|phir|then|can\s+you|could\s+you|will\s+you|also|just|or|toh?|you)(?!\w))+$", re.IGNORECASE)
_NOT_HANDY = re.compile(r"[,.;\s]*(?:(?:because\s+|as\s+|since\s+)?i\s+(?:don'?t|do\s+not|dont)\s+have\s+(?:it|that|them)\b.*|(?:abhi\s+)?(?:mere\s+paas\s+)?(?:nahi|nahin)\s+hai\b.*|it'?s\s+not\s+(?:handy|with\s+me)\b.*)$", re.IGNORECASE)
_SUBJECT_LEAD = re.compile(r"^(?:[\s,.;:।-]|(?:to|about|that|of|for|regarding|ki|ke|ka|ko|mujhe|मुझे|कि|की|के|का|को)(?![\w\u0900-\u0963]))+", re.IGNORECASE)
_SUBJECT_TAIL = re.compile(r"(?:[\s,.;:-]|(?<!\w)(?:later(?:\s+on)?|baad\s+me(?:in)?|afterwards|please|kindly|thanks?|again|then|ke\s+liye|ka|ki|ke|ko|hai)(?!\w))+$", re.IGNORECASE)
_FIELDS: list[tuple[str, re.Pattern[str]]] = [
    ("serial", _any(r"serial(?:\s+(?:no|number))?", r"s\.?\s?no", r"imei")), ("brand", _any(r"brand", r"model")), ("warranty", _any(r"warranty", r"guarantee")),
    ("invoice", _any(r"invoice", r"bill", r"receipt", r"rasee?d", r"document", r"रसीद", r"बिल"))]
_PAYING = _any(r"pay(?:ing)?", r"clear", r"settle", r"bhar\w*", r"chuka\w*", r"raise", r"issue", r"create", r"call", r"collect")
_LOG_IT = re.compile(r"^\W*(?:(?:yes|ok(?:ay)?|haa*n|just|please|theek\s+hai|abhi|for\s+now)[\s,]+)*(?:log|save|post|record|book|add|enter|submit)\s*(?:it|this|that|the\s+entry|entry|karo|kar\s+(?:do|lo))?"
                     r"(?:[\s,]+(?:for\s+now|right\s+now|now|anyway|then|as\s+it\s+is|please|abhi))*\W*$", re.IGNORECASE)
_NOT_NEEDED = re.compile(r"^\W*(?:skip(?:\s+(?:it|this))?|no\s+need|not\s+(?:needed|required|necessary|applicable)|n/?a|none|leave\s+it|don'?t\s+(?:need|ask)(?:\s+\w+)?|"
                         r"(?:it\s+)?(?:does\s*n'?t|does\s+not)\s+have(?:\s+(?:one|it|a\s+\w+(?:\s+\w+)?))?|zaroorat\s+nahi|nahi\s+chahiye|no\s+(?:warranty|invoice|serial\s+number|brand|reminder)(?:\s+needed)?|"
                         r"(?:please\s+)?don'?t\s+remind(?:\s+me)?|mat\s+(?:yaad\s+)?dilana|yaad\s+mat\s+dil\w+)\W*$", re.IGNORECASE)
_FINISHED = re.compile(r"^\W*(?:(?:yes|haa*n|it'?s|already|all)[\s,]+)*(?:done|finished|completed?|did\s+it|ho\s+gaya|kar\s+diya|paid|sent|हो\s*गया)(?:\s+(?:it|already|hai))?\W*$", re.IGNORECASE)
_HAVE_IT = re.compile(r"^\W*(?:yes|haa*n|i\s+have(?:\s+(?:it|one|the\s+invoice))?|i\s+do|hai|attach(?:ing)?|upload(?:ing)?|let\s+me\s+(?:attach|upload))\b", re.IGNORECASE)
_BRANDS = _any(r"dell", r"hp", r"lenovo", r"apple", r"mac\s?books?(?:\s+(?:air|pro))?", r"iphones?", r"ipads?", r"asus", r"acer", r"samsung", r"lg", r"sony", r"canon", r"epson", r"brother", r"oneplus",
               r"xiaomi", r"redmi", r"realme", r"vivo", r"oppo", r"nokia", r"motorola", r"msi", r"thinkpad", r"nikon", r"daikin", r"voltas", r"whirlpool", r"tp-?link")
_VALUE_LEAD = re.compile(r"^\W*(?:(?:it'?s|it\s+is|its|the|that'?s|is|hai|yes|haa*n|brand|make|model|serial|imei|warranty|number|no\.?(?=\s*[:#\d])|s\.?no\.?|name|and\s+model)(?!\w)[\s:,.#-]*)+", re.IGNORECASE)


# "Ek reminder set karna": what stands before the word is not an entry.
_ONLY_WORDS = re.compile(r"^(?:[\s,.।]|(?:ek|a|an|one|mera|mere|mujhe|please|zara|haa*n|ok(?:ay)?|achha|aur|एक|मेरा|मुझे|ज़रा|प्लीज़|हाँ|हां|अच्छा|और)(?![\w\u0900-\u0963]))*$", re.IGNORECASE)
_DUE = re.compile(r"(?<!\w)(?:pay|dena|dene|deni|bhejna|send|transfer|bharna|bharni|chukana)(?!\w)|देना|देने|देनी|भेजना|भरना|चुकाना", re.IGNORECASE)
_WHAT_FOR = re.compile(r"((?:[^\s,.।]+\s+){0,1}[^\s,.।]+)\s+(?:ke\s+liye|के\s+लिए|के\s+लिये)", re.IGNORECASE)


def payment_due(subject: str, ctx: WorkspaceContext) -> str | None:
    """A short name for a reminder to pay someone, when a long spoken one gives the amount and the person."""
    if not _DUE.search(subject) or len(subject.split()) < 6:
        return None
    amount = numbers.parse_amount(subject, today=ctx.today)
    name, sure = nlu._find_counterparty(subject, "expense", ctx, [(m.start, m.end) for m in amount.candidates])
    if not amount.minor or not name or sure < 0.8:
        return None
    purpose = _WHAT_FOR.search(subject)
    words = [w for w in purpose[1].split() if nlu._is_name(w)] if purpose else []
    return f"Pay {name} {format_inr(amount.minor, paise=amount.minor % 100 != 0)}" + (f" for {' '.join(words)}" if words else "")


_DROP_REMINDER = re.compile(r"\b(?:cancel|remove|delete|drop|hata|hatao|cancel\s+kar)\b.{0,20}\b(?:reminder|it|that|usko|isko|use|ise)\b|"
                            r"\b(?:reminder|usko|isko|use|ise)\b.{0,20}\b(?:cancel|hata|hatao|delete|remove)\b|\breminder\b.{0,12}\b(?:nahi+n?\s+chahiye|mat)\b|"
                            r"(?:रिमाइंडर|उसे|इसे|उसको|इसको|reminder).{0,20}(?:हटा|कैंसल|cancel)", re.IGNORECASE)


_PAST_REMINDER = re.compile(r"\b(?:tha|thi|lagaya|lagayi|did)\b|था|थी|थे|लगाया", re.IGNORECASE)


def asks_about_reminder(text: str) -> bool:
    """"Kiske liye reminder lagaya tha?" asks about one that exists; "can you remind me tomorrow?" makes one."""
    return is_question(text) and bool(re.search(r"\breminders?\b|रिमाइंडर", text, re.IGNORECASE)) and bool(_PAST_REMINDER.search(text))


def drops_reminder(text: str) -> bool:
    """"Cancel that reminder", "usko hata do". (Call only right after one was set.)"""
    return bool(_DROP_REMINDER.search(text)) and len(text.split()) <= 7


def split_reminder(text: str, *, in_entry: bool) -> tuple[str, str] | None:
    """"log it for now, remind me to upload the invoice later" -> ("log it for now", "to upload the invoice later")."""
    if (found := _REMIND.search(text)) and not _REMIND_LAST.search(text):
        before, said = _JOIN.sub("", text[:found.start()]).strip(), text[found.end():].strip()
        if _ONLY_WORDS.match(before):
            before = ""
        if before:
            timed = when.parse_when(before)
            if timed.at and len(when.without(before, timed.spans).split()) <= 1:  # "tomorrow morning remind me to ..."
                return "", f"{said} {before}"
        return before, said
    marker = _REMIND_HI.search(text) or _REMIND_LAST.search(text) or _LATER_DOC.search(text)
    if marker is None:
        return None
    spoken = _REMIND_HI.search(text) or _REMIND_LAST.search(text)
    if spoken is None and not (in_entry or re.search(r"\d|lakh|hazaar|thousand|crore", text, re.IGNORECASE)):
        return None                                            # "send the invoice later" on its own is not addressed to Mira
    clauses = re.split(r"(?<=[,;।.])\s+", text)
    at, index = 0, 0
    for index, clause in enumerate(clauses):  # noqa: B007 - the index is used after the loop
        at += len(clause) + 1
        if at > marker.start():
            break
    before, said = " ".join(clauses[:index]), " ".join(clauses[index:])
    if not before and (cut := re.search(r"\s+(?:aur|and|but|par|lekin)\s+", said, re.IGNORECASE)) and len(said[:cut.start()].split()) >= 3:
        before, said = said[:cut.start()], said[cut.end():]
    said = _REMIND_LAST.sub(" ", _REMIND_HI.sub(" ", said))
    if spoken is not None and not before and is_dont_know(said):
        return "", ""
    return _JOIN.sub("", before).strip(), " ".join(said.split())


def reminder_field(said: str) -> str | None:
    """Which late detail a reminder is about. "pay the electricity bill" is not one."""
    return None if _PAYING.search(said) else next((name for name, pattern in _FIELDS if pattern.search(said)), None)


def reminder_subject(said: str, spans: list[tuple[int, int]]) -> str:
    text = _NOT_HANDY.sub("", when.without(said, spans))
    text = _SUBJECT_TAIL.sub("", _SUBJECT_LEAD.sub("", text)).strip(" .,!?;:")
    return "" if fold(text) in {"", "it", "this", "that", "same", "it later", "yeh", "ye", "iska", "ise", "me", "some time", "sometime"} else text[:200]


_UNDO = re.compile(r"\b(?:delete|remove|undo|reverse|erase|hata\w*|mita\w*)\b.{0,30}\b(?:last|latest|previous|posted|recent|pichhl\w+|pichl\w+|aakhri|akhri|yesterday'?s?)\b.{0,30}"
                   r"\b(?:entr(?:y|ies)|transactions?|expenses?|payments?|receipts?|one)\b", re.IGNORECASE)
# "Usko delete karo", said right after an entry was saved.
_UNDO_IT = re.compile(r"^\W*(?:(?:please|haa*n|nahi+n?|arre|हाँ|नहीं|अरे)[\s,]+)*(?:(?:usko|use|isko|ise|wo+h?|ye+h?|उसको|उसे|इसको|इसे|वो|ये)(?:\s+(?:wali\s+|वाली\s+)?(?:entry|एंट्री))?\s+(?:delete|remove|cancel|undo|hata\w*|mita\w*|डिलीट|कैंसल|हटा\S*|मिटा\S*)"
                      r"|(?:delete|remove|undo|cancel)\s+(?:it|that|this)(?:\s+entry)?)(?:\s+(?:kar\w*|do|dena|please|कर\S*|दो|देना))*\W*$", re.IGNORECASE)


_DO_NOT = re.compile(r"\b(?:mat|don'?t|do\s+not|never)\b|(?<![\u0900-\u097f])मत(?![\u0900-\u097f])", re.IGNORECASE)
_WRONG = re.compile(r"\b(?:galti|ghalti|galat|ghalat|mistake|wrong|incorrect|not\s+right)\b|गलती|गलत|ग़लत", re.IGNORECASE)
_MONEY_BACK = re.compile(r"\b(?:returned|refund(?:ed)?|(?:gave|paid|sent|given)\s+(?:me\s+|us\s+)?(?:it\s+)?back|(?:wapas|vapas|waapas|vaapas|wapis)(?!\s+(?:kar(?:ega|egi|enge|na)|dega|degi|denge|aayega|milega))|lauta(?:ya|ye|yi|\s+di\w+))\b"
                         r"|वापस(?!\s+(?:करेग|करेंग|देग|देंग|आएग|मिलेग|करना))|लौटा(?!एग|ना)", re.IGNORECASE)


def corrects_saved(text: str) -> bool:
    """"Isme galti hai, 22000 tha", said when nothing is open: about the entry just saved, never a second one."""
    return bool(_WRONG.search(text)) and len(text.split()) <= 16


def money_back(text: str, ctx: WorkspaceContext, open_amount: int | None) -> bool:
    """"He returned 500 in cash" is money of its own, not a new amount for the open entry."""
    amount = numbers.parse_amount(normalise_text(text), today=ctx.today)
    return bool(_MONEY_BACK.search(text)) and not is_question(text) and amount.minor is not None and amount.minor != open_amount


_PUT_DOWN = re.compile(r"(?:\b(?:account|entry|hisaab|note|log|record|save)|अकाउंट|हिसाब|नोट|सेव)\s+(?:kar(?:ke|o)?|कर(?:के|ो)?|mein|में)\s*(?:(?:rakh|daal|likh|रख|डाल|लिख)\w*\s*)?(?:do|dijiye|lo|दो|दीजिए|लो)(?!\w)", re.IGNORECASE)


def save_it(text: str) -> bool:
    """"Isko save karo": a request about an entry, wherever it is."""
    if _NOT_THIS.search(text) or _DO_NOT.search(text):
        return False
    return is_log_it(text) or (len(text.split()) <= 12 and bool(_PUT_DOWN.search(text)) and not re.search(r"\d|नहीं|\bnahi", text)) or (points_back(text) and len(text.split()) <= 5 and bool(_COMMAND.search(text)))


def undo_it(text: str) -> bool:
    return bool(_UNDO_IT.match(text))


def asks_undo(text: str) -> bool:
    return bool(_UNDO.search(text))


_SALARY_ADVANCE = re.compile(r"\b(?:salary|wages?|vetan|tankhwah)\s+(?:ka\s+|ki\s+)?advance\b|\badvance\s+(?:salary|vetan|tankhwah)\b", re.IGNORECASE)


def gives_salary_advance(text: str) -> bool:
    """Money given to an employee ahead of payday, which payroll recovers later: not an expense to log here."""
    return bool(_SALARY_ADVANCE.search(text) and re.search(r"\d|\b(?:lakh|hazaa?r|thousand)\b", text, re.IGNORECASE) and "?" not in text)


def asks_reminders(text: str) -> bool:
    return bool(_MY_REMINDERS.match(text) or _ANY_REMINDERS.search(text))


def is_dont_know(text: str) -> bool:
    return bool(_DONT_KNOW.search(text) or _DONT_KNOW_HI.search(text))


def is_log_it(text: str) -> bool:
    return bool(_LOG_IT.match(text))


def is_not_needed(text: str) -> bool:
    return bool(_NOT_NEEDED.match(text))


def is_finished(text: str) -> bool:
    return bool(_FINISHED.match(text))


def has_it(text: str) -> bool:
    return bool(_HAVE_IT.match(text))


def equipment(text: str | None) -> str | None:
    return lexicon.equipment(text)


def names_brand(text: str | None) -> bool:
    return bool(_BRANDS.search(text or ""))


def detail_value(text: str, name: str) -> str | None:
    """The answer to "what's the serial number?". None when it cannot be one."""
    value = _VALUE_LEAD.sub("", text).strip(" .,!\"'“”")
    value = re.sub(r"\s+(?:hai|है)$", "", value, flags=re.IGNORECASE)[:200].strip()
    if not value or (name == "serial" and (not re.search(r"\d", value) or len(value.split()) > 6)) or len(value.split()) > 14:
        return None
    return value
