"""Text normalisation for the clause linter.

The rules in ``rules.py`` match on a canonical form so that cosmetic tricks do not change
the verdict: case, punctuation, whitespace, zero-width and look-alike characters, leetspeak,
l e t t e r - s p a c i n g, numbers written as words (English, Hinglish, Devanagari) and
Devanagari digits / nukta variants all collapse to the same token stream.

Canonical form: lower-case tokens separated by single spaces; only letters, combining
marks, digits, ``₹`` and decimal points survive.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_ZERO_WIDTH = "\u200b\u200c\u200d\u2060\ufeff\u00ad\u180e\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2061\u2062\u2063\u2064\u034f"
_ZW_RE = re.compile(f"[{_ZERO_WIDTH}]")
_ZW_IN_LATIN = re.compile(f"[A-Za-z][{_ZERO_WIDTH}]+[A-Za-z]")

# Look-alike letters from other scripts -> Latin (lower-case forms).
_CONFUSABLES = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "һ": "h", "ԁ": "d", "ӏ": "l", "ԛ": "q", "ԝ": "w", "м": "m", "т": "t", "н": "h", "к": "k", "в": "b",
    "ο": "o", "α": "a", "ι": "i", "κ": "k", "ρ": "p", "τ": "t", "υ": "u", "ε": "e", "ν": "v", "β": "b",
    "ı": "i", "ɡ": "g", "ⅼ": "l", "ո": "n", "ս": "u",
})
_DEVANAGARI = str.maketrans({**{chr(0x0966 + i): str(i) for i in range(10)}, "\u093c": None, "\u0901": "\u0902"})
_QUOTES = str.maketrans({c: None for c in "'’‘ʼ`´"})
_LEET_I = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i", "|": "l"})
_LEET_L = str.maketrans({"0": "o", "1": "l", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "l", "|": "i"})
_LEET_TOKEN = re.compile(r"(?<![a-z0-9@$!|])(?=[a-z0-9@$!|]*[a-z])(?=[a-z0-9@$!|]*[0-9@$!|])[a-z0-9@$!|]{3,}(?![a-z0-9@$|])")
_SPACED = re.compile(r"(?<![a-z0-9])(?:[a-z0-9][ .\-_*·•|/+]){2,}[a-z0-9](?![a-z0-9])")
_DECIMAL = "\ue000"

# Words a letter-spaced or leet-spelled run may resolve to. Deliberately small: only words
# that matter to the rules plus the glue words needed to segment a squashed phrase.
VOCAB = frozenset("""
a an the of for to in on at by with from and or not no nor any all is are be will shall must may can cannot
employee employer company candidate staff trainee he she they you his her their your
serve service services remain stay continue work working employed employment job tenure period term minimum
mandatory compulsory months month years year days day weeks week before within after during until till least
leave leaves leaving resign resigns resignation quit exit terminate termination separation join joining
bond bonded lock lockin penalty penalties damages liquidated fine forfeit forfeited forfeiture withhold withheld
salary wages dues pay paid payable repay reimburse refund recover recovery deduct compensation amount sum
rupees lakh lakhs crore thousand non noncompete compete competes competing competitor competitors competition
rival business similar interest fee fees charge charges percent advance loan training cost costs relieving
letter experience certificate certificates original originals passport documents deposit security cheque
solicit clients customers notice
""".split())


@dataclass(frozen=True, slots=True)
class Normalized:
    text: str
    obfuscated: bool = False
    unsupported_script: bool = False


def _fold_latin(text: str) -> str:
    out = []
    for ch in text:
        folded = ch
        if ord(ch) > 0x7F:
            base = unicodedata.normalize("NFKD", ch)[0]
            if "a" <= base <= "z":
                folded = base
        out.append(folded)
    return "".join(out)


def _segment(blob: str) -> list[str] | None:
    """Split a squashed run ('servefor24months') into vocabulary words and digit groups."""
    n = len(blob)
    best: list[list[str] | None] = [None] * (n + 1)
    best[0] = []
    for i in range(n):
        if best[i] is None:
            continue
        if blob[i].isdigit():
            j = i
            while j < n and blob[j].isdigit():
                j += 1
            if best[j] is None:
                best[j] = [*best[i], blob[i:j]]
            continue
        for j in range(min(n, i + 14), i, -1):
            if blob[i:j] in VOCAB and (j - i > 1 or blob[i] == "a") and best[j] is None:
                best[j] = [*best[i], blob[i:j]]
    return best[n]


_ONES = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen".split())}
_TENS = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())}
_SCALES = {"hundred": 100, "thousand": 1000, "lakh": 100_000, "lakhs": 100_000, "lac": 100_000, "lacs": 100_000,
           "crore": 10_000_000, "crores": 10_000_000, "million": 1_000_000}
_HI = {"ek": "1", "do": "2", "teen": "3", "tin": "3", "char": "4", "chaar": "4", "paanch": "5", "panch": "5",
       "chhe": "6", "chhah": "6", "cheh": "6", "che": "6", "chah": "6", "saat": "7", "aath": "8", "nau": "9",
       "das": "10", "gyarah": "11", "barah": "12", "baarah": "12", "pandrah": "15", "atharah": "18", "athara": "18",
       "bees": "20", "bis": "20", "chaubis": "24", "chaubees": "24", "tees": "30", "chhattis": "36", "chattis": "36",
       "chalis": "40", "adtalis": "48", "pachas": "50", "saath": "60", "dedh": "1.5", "dhai": "2.5", "adhai": "2.5",
       "एक": "1", "दो": "2", "तीन": "3", "चार": "4", "पांच": "5", "छह": "6", "छः": "6", "छ": "6", "सात": "7",
       "आठ": "8", "नौ": "9", "दस": "10", "ग्यारह": "11", "बारह": "12", "पंद्रह": "15", "पन्द्रह": "15",
       "अठारह": "18", "बीस": "20", "चौबीस": "24", "तीस": "30", "छत्तीस": "36", "चालीस": "40", "अडतालीस": "48",
       "पचास": "50", "साठ": "60", "डेढ": "1.5", "ढाई": "2.5"}
_HI_UNITS = frozenset("saal sal saalon salon varsh baras mahine mahina maheene mahino mahinon din dino hafte month "
                      "months year years साल सालों वर्ष वर्षों बरस महीने महीना महीनों माह मास दिन दिनों हफ्ते सप्ताह "
                      "lakh hazaar hazar लाख हजार".split())


def _number_words(tokens: list[str]) -> list[str]:
    out: list[str] = []
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in _HI and i + 1 < n and tokens[i + 1] in _HI_UNITS:
            out.append(_HI[tok])
            i += 1
            continue
        if tok in _ONES or tok in _TENS:
            total, current, j = 0, 0, i
            while j < n:
                t = tokens[j]
                if t in _ONES:
                    current += _ONES[t]
                elif t in _TENS:
                    current += _TENS[t]
                elif t == "hundred" and current:
                    current *= 100
                elif t in _SCALES and current:
                    total += current * _SCALES[t]
                    current = 0
                elif t == "and" and j + 1 < n and (tokens[j + 1] in _ONES or tokens[j + 1] in _TENS) and (current or total):
                    pass
                else:
                    break
                j += 1
            out.append(str(total + current))
            i = j
            continue
        out.append(tok)
        i += 1
    return out


_CANON = [
    (re.compile(r"(?<!\S)can not(?!\S)"), "cannot"), (re.compile(r"(?<!\S)per cent(?!\S)"), "percent"),
    (re.compile(r"(?<!\S)lockin(?!\S)"), "lock in"), (re.compile(r"(?<!\S)noncompet"), "non compet"),
    (re.compile(r"(?<!\S)buy out(?!\S)"), "buyout"), (re.compile(r"(?<!\S)claw back"), "clawback"),
    (re.compile(r"(?<!\S)un amorti"), "unamorti"), (re.compile(r"(?<!\S)f and f(?!\S)"), "fnf"),
    (re.compile(r"(?<!\S)(\d+) and (?:a |1 )?half (years?|months?)"), r"\1.5 \2"),
    (re.compile(r"(?<!\S)half (?:a |1 )?year(?!\S)"), "6 months"),
    (re.compile(r"(?<!\S)(?:a|an) (year|month|week)(?!\S)"), r"1 \1"),
    (re.compile(r"(?<!\S)(?:a )?(?:couple of|few|several|many) (years|months)(?!\S)"), r"2 \1"),
    (re.compile(r"(?<!\S)(\d+) \1 (months?|years?|days?)(?!\S)"), r"\1 \2"),  # "eighteen (18) months"
]


def normalize(text: str) -> Normalized:
    t = unicodedata.normalize("NFKC", text)
    obfuscated = bool(_ZW_IN_LATIN.search(t))
    t = _ZW_RE.sub("", t).lower()
    mapped = t.translate(_CONFUSABLES)
    obfuscated = obfuscated or mapped != t
    t = _fold_latin(mapped).translate(_DEVANAGARI).translate(_QUOTES)
    unsupported = sum(
        1 for ch in t if ch.isalpha() and not unicodedata.name(ch, "").startswith(("LATIN", "DEVANAGARI"))) >= 3

    def leet(m: re.Match[str]) -> str:
        nonlocal obfuscated
        for table in (_LEET_I, _LEET_L):
            cand = m.group(0).translate(table)
            if cand in VOCAB and len(cand) > 3:
                obfuscated = True
                return cand
        return m.group(0)

    def spaced(m: re.Match[str]) -> str:
        nonlocal obfuscated
        blob = re.sub(r"[^a-z0-9]", "", m.group(0))
        if sum(ch.isalpha() for ch in blob) < 3:
            return m.group(0)
        words = _segment(blob)
        if words is None:
            return m.group(0)
        obfuscated = True
        return " ".join(words)

    t = _LEET_TOKEN.sub(leet, t)
    t = _SPACED.sub(spaced, t)
    t = t.replace("&", " and ").replace("%", " percent ").replace("₹", " ₹ ")
    t = re.sub(r"(?<=\d),(?=\d)", "", t)
    t = re.sub(r"(?<=\d)\.(?=\d)", _DECIMAL, t)
    t = "".join(ch if (unicodedata.category(ch)[0] in "LMN" or ch in "₹" + _DECIMAL) else " " for ch in t)
    t = t.replace(_DECIMAL, ".")
    t = re.sub(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)", " ", t)
    t = " ".join(_number_words(t.split()))
    for pattern, repl in _CANON:
        t = pattern.sub(repl, t)
    return Normalized(" ".join(t.split()), obfuscated, unsupported)


_ABBR = re.compile(r"\b(rs|no|nos|pvt|ltd|mr|mrs|ms|dr|inc|co|viz|vs|etc|sec|cl|art|approx|i\.e|e\.g|p\.a|p\.m)\.", re.I)
_SPLIT = re.compile(r"(?<=[.!?;।॥])\s+|\n+")


def sentences(text: str) -> list[str]:
    protected = _ABBR.sub(lambda m: m.group(0).replace(".", "\ue001"), text)
    return [s.replace("\ue001", ".").strip() for s in _SPLIT.split(protected) if s and s.strip(" .;!?।॥\t")]
