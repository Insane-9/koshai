"""Vocabulary for spoken Indian numbers: Hindi (Latin and Devanagari) and English.

Hindi has an irregular word for every number up to 99, and each has several common Latin
spellings once ASR or a thumb has transliterated it. Everything here is data; the grammar
lives in ``numbers.py``.
"""

from __future__ import annotations

import unicodedata
from decimal import Decimal
from typing import Any

# value -> (Devanagari forms, Latin spellings). The first Latin spelling is the canonical one.
_HINDI: dict[int, tuple[str, str]] = {
    0: ("शून्य", "shunya shoonya"),
    1: ("एक", "ek"),
    2: ("दो", "do"),
    3: ("तीन", "teen tin"),
    4: ("चार", "char chaar"),
    5: ("पांच पाँच", "paanch panch"),
    6: ("छह छः छे छै", "chhah chhe cheh che chah chhai"),
    7: ("सात", "saat"),
    8: ("आठ", "aath ath"),
    9: ("नौ", "nau"),
    10: ("दस", "das dus"),
    11: ("ग्यारह", "gyarah gyaarah gyara igyarah"),
    12: ("बारह", "barah baarah bara"),
    13: ("तेरह", "terah tera"),
    14: ("चौदह", "chaudah chauda chowdah"),
    15: ("पंद्रह पन्द्रह", "pandrah pandra pundrah pandhrah"),
    16: ("सोलह", "solah sola"),
    17: ("सत्रह", "satrah satra sattrah"),
    18: ("अठारह", "atharah athara attharah atthara"),
    19: ("उन्नीस", "unnis unnees unees"),
    20: ("बीस", "bees bis"),
    21: ("इक्कीस", "ikkis ikkees ekkis ikis"),
    22: ("बाईस", "bais baees baais bayis"),
    23: ("तेईस", "teis teees teyis tais"),
    24: ("चौबीस", "chaubis chaubees chobis chobees"),
    25: ("पच्चीस", "pachchis pachis pachees pacchis pachchees pachhis pachhees"),
    26: ("छब्बीस", "chhabbis chabbis chhabbees chabbees"),
    27: ("सत्ताईस", "sattais sattaees sattaais satais sataais"),
    28: ("अट्ठाईस", "atthais athais atthaees athaees atthaais"),
    29: ("उनतीस", "untis untees unatis unattis"),
    30: ("तीस", "tees tis"),
    31: ("इकतीस इकत्तीस", "ikattis iktis ikatis ikattees iktees ekattis"),
    32: ("बत्तीस", "battis battees batis"),
    33: ("तैंतीस", "taintis taintees tentis taitis"),
    34: ("चौंतीस", "chauntis chauntees chautis chontis"),
    35: ("पैंतीस", "paintis paintees pentis paitis"),
    36: ("छत्तीस", "chhattis chattis chhattees chattees"),
    37: ("सैंतीस", "saintis saintees sentis saitis"),
    38: ("अड़तीस", "adtis adtees artis artees adatis"),
    39: ("उनतालीस", "untalis untalees untaalis unchalis"),
    40: ("चालीस", "chalis chalees chaalis chaalees"),
    41: ("इकतालीस", "iktalis iktalees ektalis iktaalis ikatalis"),
    42: ("बयालीस", "bayalis bayalees byalis bayaalis"),
    43: ("तैंतालीस", "taintalis taintalees tentalis taitalis"),
    44: ("चौवालीस", "chauwalis chauvalis chavalis chawalis chauwalees"),
    45: ("पैंतालीस", "paintalis paintalees pentalis paitalis"),
    46: ("छियालीस", "chhiyalis chiyalis chhiyalees chhyalis chiyalees"),
    47: ("सैंतालीस", "saintalis saintalees sentalis saitalis"),
    48: ("अड़तालीस", "adtalis adtalees artalis adatalis artalees"),
    49: ("उनचास", "unchas unchaas unanchas"),
    50: ("पचास", "pachas pachaas"),
    51: ("इक्यावन", "ikyavan ikyawan ikkyavan ekyavan ikawan"),
    52: ("बावन", "bavan bawan baavan baawan"),
    53: ("तिरपन", "tirpan tirepan trepan"),
    54: ("चौवन", "chauvan chauwan chovan chavvan"),
    55: ("पचपन", "pachpan pachapan"),
    56: ("छप्पन", "chhappan chappan"),
    57: ("सत्तावन", "sattavan sattawan satavan satawan"),
    58: ("अट्ठावन", "atthavan atthawan athavan athawan"),
    59: ("उनसठ", "unsath unasath"),
    60: ("साठ", "saath sath"),
    61: ("इकसठ", "iksath ikasath eksath"),
    62: ("बासठ", "basath baasath"),
    63: ("तिरसठ", "tirsath tirasath tresath"),
    64: ("चौंसठ", "chaunsath chausath chosath"),
    65: ("पैंसठ", "painsath paisath pensath"),
    66: ("छियासठ", "chhiyasath chiyasath chhyasath"),
    67: ("सड़सठ", "sadsath sarsath sadasath"),
    68: ("अड़सठ", "adsath arsath adasath"),
    69: ("उनहत्तर", "unhattar unhatar unahattar"),
    70: ("सत्तर", "sattar satar"),
    71: ("इकहत्तर", "ikhattar ikhatar ikahattar ekhattar"),
    72: ("बहत्तर", "bahattar bahatar behattar bahettar"),
    73: ("तिहत्तर", "tihattar tihatar tehattar"),
    74: ("चौहत्तर", "chauhattar chauhatar chohattar"),
    75: ("पचहत्तर", "pachhattar pachhatar pachahattar pachattar pichattar"),
    76: ("छिहत्तर", "chhihattar chihattar chhihatar chhiyattar chiyattar"),
    77: ("सतहत्तर", "sathattar satahattar sathatar satattar"),
    78: ("अठहत्तर", "athhattar athattar athahattar atthattar"),
    79: ("उन्यासी", "unyasi unasi unnasi unyaasi unaasi"),
    80: ("अस्सी", "assi asi assee"),
    81: ("इक्यासी", "ikyasi ikkyasi ikasi ekyasi ikyaasi"),
    82: ("बयासी", "bayasi byasi bayaasi"),
    83: ("तिरासी", "tirasi tiraasi terasi"),
    84: ("चौरासी", "chaurasi chauraasi chorasi"),
    85: ("पचासी", "pachasi pachaasi pichasi"),
    86: ("छियासी", "chhiyasi chiyasi chhiyaasi chhyasi"),
    87: ("सत्तासी", "sattasi sataasi satasi sattaasi"),
    88: ("अट्ठासी", "atthasi athasi atthaasi athaasi"),
    89: ("नवासी", "navasi nawasi navaasi nawaasi"),
    90: ("नब्बे", "nabbe nabbey navve nabey nabbay"),
    91: ("इक्यानवे", "ikyanve ikyanave ikyanwe ikkyanve ekyanve ikyanbe"),
    92: ("बानवे", "banve baanve banave banwe baanwe"),
    93: ("तिरानवे", "tiranve tiranave tiranwe teranve"),
    94: ("चौरानवे", "chauranve chauranave chauranwe choranve"),
    95: ("पंचानवे", "panchanve panchanave pachanve panchanwe pachanave"),
    96: ("छियानवे", "chhiyanve chiyanve chhiyanave chhiyanwe chiyanwe"),
    97: ("सत्तानवे", "sattanve sattanave satanve sattanwe"),
    98: ("अट्ठानवे", "atthanve athanve atthanave athanave atthanwe"),
    99: ("निन्यानवे", "ninyanve ninyanave ninanve ninyanwe ninyaanve ninnanve"),
}

_ENGLISH_UNITS = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                  "sixteen seventeen eighteen nineteen").split()
_ENGLISH_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fourty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
                 "eighty": 80, "ninety": 90}

# Units 0..99 by word.
UNITS: dict[str, int] = {}
for _value, (_deva, _latin) in _HINDI.items():
    for _word in _deva.split() + _latin.split():
        UNITS[_word] = _value
for _value, _word in enumerate(_ENGLISH_UNITS):
    UNITS[_word] = _value
UNITS.update(_ENGLISH_TENS)

ENGLISH_TENS = frozenset(_ENGLISH_TENS)
ENGLISH_ONES = frozenset(_ENGLISH_UNITS[1:10])
ENGLISH_NUMBER_WORDS = frozenset(_ENGLISH_UNITS) | ENGLISH_TENS

# Latin spellings that are also ordinary words or names ("do it", "Mr Das", "ke saath" = with,
# "tera" = yours, "ek" = a/an, "teen" = teenager, "bees", "tin", "char", "bara" = big ...). On
# their own they are NOT read as numbers; they count only inside a phrase with a scale word, a
# fraction word, a currency marker or another number word.
WEAK_WORDS = frozenset("ek do das dus tera saath sath saat char tin teen bees bis bara sola chauda che chah ath "
                       "tees tis asi one "
                       # Speech recognition writes "an agent" as "एक agent" and "give" as "दो"; it writes money in digits.
                       "एक दो तीन चार छह".split())

# Scale words. `k`, `l`, `cr`, `m` only count directly after digits ("2.5k", "5 L", "1.2 cr").
SCALES: dict[str, int] = {}
for _words, _scale in (
    ("sau so sou sao hundred hundreds सौ", 100),
    ("hazar hazaar hajar hajaar hazzar hzr thousand thousands grand हज़ार हजार", 1_000),
    ("lakh lakhs lac lacs laakh lakhh लाख", 100_000),
    ("crore crores karod karor caror करोड़ करोड", 10_000_000),
    ("million millions mn", 1_000_000),
    ("billion billions bn", 1_000_000_000),
):
    for _word in _words.split():
        SCALES[_word] = _scale
del SCALES["so"]  # "so" is far more often the English word than सौ
DIGIT_SUFFIX_SCALES = {"k": 1_000, "l": 100_000, "cr": 10_000_000, "crs": 10_000_000, "m": 1_000_000}

# Standalone fractional quantities.
FRACTION_VALUES: dict[str, Decimal] = {}
for _words, _fraction in (
    ("dedh derh dedha डेढ़ डेढ", Decimal("1.5")),
    ("dhai adhai dhaai adhaai ढाई अढ़ाई अढाई", Decimal("2.5")),
    ("aadha adha aadhe half आधा आधे", Decimal("0.5")),
    ("pauna paun pona पौना पौन", Decimal("0.75")),
):
    for _word in _words.split():
        FRACTION_VALUES[_word] = _fraction

# Modifiers applied to the NEXT number: saade teen = 3.5, paune do = 1.75, sawa do = 2.25.
# "sawa" with no number after it is 1.25 ("sawa lakh").
FRACTION_MODIFIERS: dict[str, Decimal] = {}
for _words, _delta in (
    ("saade sadhe saadhe sade साढ़े साढे", Decimal("0.5")),
    ("paune pone पौने", Decimal("-0.25")),
    ("sawa sava savaa sawaa सवा", Decimal("0.25")),
):
    for _word in _words.split():
        FRACTION_MODIFIERS[_word] = _delta
SAWA = frozenset("sawa sava savaa sawaa सवा".split())

CURRENCY_WORDS = frozenset(
    "rs rs. inr rupee rupees rupaye rupay rupaya rupiya rupai rupaiya rupaiye rupye rupya bucks "
    "रुपये रुपए रुपया रुपय रुपे रु रू ₹".split())
PAISE_WORDS = frozenset("paise paisa paisey पैसे पैसा".split())
PERCENT_WORDS = frozenset("percent pratishat percentage % प्रतिशत फीसदी fisadi feesadi".split())

DEVANAGARI_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_NUKTA = "\u093c"
_FOLD = str.maketrans({"\u0901": "\u0902"})  # chandrabindu -> anusvara (पाँच / पांच)


def fold(word: str) -> str:
    """Lookup key for a word: lower-case, NFC, nukta dropped (हज़ार = हजार), chandrabindu folded."""
    return unicodedata.normalize("NFC", word).replace(_NUKTA, "").translate(_FOLD).lower()


def _refold(table: dict[str, Any]) -> None:
    for key in list(table):
        table.setdefault(fold(key), table[key])


for _table in (UNITS, SCALES, FRACTION_VALUES, FRACTION_MODIFIERS):
    _refold(_table)
SAWA = frozenset(fold(w) for w in SAWA)
CURRENCY_WORDS = frozenset(fold(w) for w in CURRENCY_WORDS)
PAISE_WORDS = frozenset(fold(w) for w in PAISE_WORDS)
PERCENT_WORDS = frozenset(fold(w) for w in PERCENT_WORDS)


def small_number(word: str) -> int | None:
    """0..99 for a single number word in any supported spelling (weak words included)."""
    return UNITS.get(fold(word))


def lower_same_length(text: str) -> str:
    """Lower-case and map Devanagari digits to ASCII without moving any character offset."""
    out = []
    for ch in text:
        low = ch.lower()
        out.append(low if len(low) == 1 else ch)
    return "".join(out).translate(DEVANAGARI_DIGITS)


_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"))


def normalise_text(text: str, limit: int = 4000) -> str:
    """Canonical form of a transcript: NFC, invisible characters removed, whitespace collapsed.

    Every span the parsers report refers to this form, so it is what gets stored.
    """
    cleaned = unicodedata.normalize("NFC", text).translate(_INVISIBLE)
    cleaned = "".join(ch if ch.isprintable() or ch in "\n\t" else " " for ch in cleaned)
    return " ".join(cleaned.split())[:limit].strip()
