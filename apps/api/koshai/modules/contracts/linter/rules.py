"""Section 27 clause rules.

Deterministic and explainable: every finding names a rule, quotes the offending text and
states the legal basis. Rules run on the canonical text from ``normalize.py`` over single
sentences, over windows of adjacent sentences (clause-splitting) and over sentences with
their defined terms expanded.

Nothing here is legal advice; the explanations exist so a human can fix the document.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

S27 = "Indian Contract Act, 1872, s.27 — agreements in restraint of a lawful profession, trade or business are void"
FORCED = ("Constitution of India, Art. 23 and the Bonded Labour System (Abolition) Act, 1976 — "
          "forced and bonded labour are prohibited")
S74 = "Indian Contract Act, 1872, s.74 — only reasonable compensation for actual loss is recoverable, not a penalty"
WAGES = "Code on Wages, 2019 / Payment of Wages Act, 1936 — earned wages must be paid; only authorised deductions"
RBI = "RBI Guidelines on Digital Lending (2022) — interest-bearing or fee-bearing credit requires a regulated lender"


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    severity: str  # block | warn
    title: str
    explanation: str
    legal_basis: str
    remedy: str


RULES: dict[str, Rule] = {r.id: r for r in (
    Rule("KSH-S27-001", "block", "Minimum-service or forced-retention term",
         "This wording obliges the employee to stay for a minimum period or takes away the freedom to resign.",
         f"{S27}; {FORCED}", "Remove it. Use an ordinary notice period instead."),
    Rule("KSH-S27-002", "block", "Penalty or liquidated damages for leaving",
         "This wording makes the employee pay a penalty, damages or a bond amount for leaving early.",
         f"{S27}; {S74}", "Remove the penalty. Only the unamortised balance of an actual, documented relocation or "
         "third-party training cost, capped at that amount, may be recovered."),
    Rule("KSH-S27-003", "block", "Non-compete beyond the employment term",
         "This wording restrains the person from working or doing business after the employment ends, or is not "
         "limited to the period of employment.", S27,
         "Limit exclusivity to the period of employment. Protect confidential information instead."),
    Rule("KSH-S27-004", "block", "Forfeiture or withholding of earned salary or dues",
         "This wording forfeits or withholds salary or dues the employee has already earned because they resign.",
         f"{WAGES}; {S74}", "Remove it. Earned salary and final dues are always payable."),
    Rule("KSH-S27-005", "block", "Withholding relieving or experience letters",
         "This wording withholds the relieving or experience letter as leverage against leaving.",
         f"{S27}; {FORCED}", "Remove it. Letters are issued when employment ends."),
    Rule("KSH-BL-001", "block", "Retention of original documents or passport",
         "This wording lets the employer keep the employee's original certificates, documents or passport.",
         FORCED, "Remove it. Originals may be inspected and must be returned at once."),
    Rule("KSH-BL-002", "block", "Security deposit, blank cheque or surety from the employee",
         "This wording takes a deposit, cheque, surety or guarantor from the employee as security for staying.",
         f"{FORCED}; {S27}", "Remove it."),
    Rule("KSH-REC-001", "block", "Recovery on exit outside the permissible structure",
         "A payment falls due when the employee leaves, but it is not limited to the unamortised balance of an "
         "actual, documented cost with a stated cap.", f"{S27}; {S74}",
         "State that only the unamortised (pro-rata) balance of the actual, documented cost is recoverable, "
         "'amounting to not more than' the documented amount."),
    Rule("KSH-REC-002", "block", "Recovery of a notional, deemed or in-house cost",
         "The amount recovered is deemed, estimated, a lump sum or an in-house cost rather than an actual "
         "third-party expense.", f"{S27}; {S74}", "Recover only actual, documented relocation or third-party training cost."),
    Rule("KSH-REC-010", "block", "Recovery cap exceeds the documented amount",
         "The maximum recoverable amount is higher than the documented cost.", S74,
         "Set the cap at or below the documented amount."),
    Rule("KSH-REC-011", "block", "No supporting-document reference",
         "A recovery agreement must cite the invoice, receipt or other document that proves the cost.", S74,
         "Add the supporting-document reference."),
    Rule("KSH-REC-012", "block", "Recovery is not amortised",
         "The recoverable amount must reduce over a stated number of months.", f"{S27}; {S74}",
         "State the amortisation period in months."),
    Rule("KSH-REC-013", "block", "Cost is not a documented relocation or third-party training cost",
         "Only actual relocation or third-party training costs with a documented amount can be recovered.",
         f"{S27}; {S74}", "Choose a permitted cost category and enter the documented amount."),
    Rule("KSH-ADV-001", "block", "Interest or fees on a salary advance",
         "This wording charges interest, a fee or another charge on money advanced to the employee.", RBI,
         "Keep the advance interest-free and fee-free. Interest-bearing credit must come from an RBI-regulated lender."),
    Rule("KSH-NP-001", "block", "Notice period so long that it operates as a bond",
         "A notice period of more than twelve months works as forced retention.", f"{S27}; {FORCED}",
         "Use a proportionate notice period."),
    Rule("KSH-DOC-001", "block", "Document is incomplete", "Required fields have not been filled in.",
         "Completeness check (no legal basis claimed)", "Fill in the listed fields."),
    Rule("KSH-DOC-002", "block", "Text cannot be analysed",
         "This clause contains text in a script the linter cannot read, so it cannot be cleared.",
         "Safety default (no legal basis claimed)", "Write the clause in English or Hindi."),
    Rule("KSH-NP-W01", "warn", "Unusually long notice period",
         "The notice period is longer than this workspace's threshold.", S27, "Ask counsel whether it is proportionate."),
    Rule("KSH-S27-W02", "warn", "Non-solicitation clause",
         "Non-solicitation of clients or employees may be unenforceable if broad.", S27, "Ask counsel to narrow it."),
    Rule("KSH-GL-W03", "warn", "Garden leave", "Garden leave must be paid and proportionate.", S27,
         "Ask counsel to review."),
    Rule("KSH-VAR-W04", "warn", "Unilateral variation",
         "The employer may change terms without the employee's agreement.",
         "Indian Contract Act, 1872, s.62 — a contract is altered by agreement of the parties",
         "Require written agreement of both parties."),
    Rule("KSH-ADV-W05", "warn", "Loan-like wording or long recovery period for an advance",
         "A salary advance is employer-funded and recovered through payroll in a few months; it is not a loan.", RBI,
         "Describe it as a salary advance, or route credit through a regulated lender."),
    Rule("KSH-REC-W06", "warn", "Recovery of an unlisted item or over a long period",
         "Recovery of items such as bonuses, or amortisation beyond 24 months, needs counsel judgement.",
         f"{S27}; {S74}", "Ask counsel to review."),
    Rule("KSH-OBF-W07", "warn", "Disguised characters",
         "This text contains hidden characters, look-alike letters or letter-spacing. It was analysed after cleaning.",
         "Integrity check (no legal basis claimed)", "Retype the clause in plain text."),
    Rule("KSH-AI-W08", "warn", "Second-opinion review suggests a closer look",
         "An automated second reader thinks this clause may restrain the employee. It did not match a fixed rule.",
         S27, "Ask counsel to review."),
)}

NOTICE_BLOCK_DAYS = 365


def G(n: int) -> str:
    return rf"(?:\S+ ){{0,{n}}}?"


def rx(*alts: str) -> re.Pattern[str]:
    return re.compile(r"(?<!\S)(?:" + "|".join(alts) + r")(?!\S)")


_UNIT_DAYS = {"day": 1, "din": 1, "दिन": 1, "week": 7, "haft": 7, "हफ्त": 7, "सप्त": 7, "month": 30, "mth": 30,
              "mahin": 30, "mahee": 30, "महीन": 30, "माह": 30, "मास": 30, "year": 365, "yr": 365, "saal": 365,
              "sal": 365, "varsh": 365, "baras": 365, "साल": 365, "वर्ष": 365, "बरस": 365}
UNIT = (r"(?:days?|weeks?|months?|mths?|years?|yrs?|saal|sal|saalon|salon|varsh|baras|mahine|mahina|maheene|mahino|"
        r"mahinon|din|dino|hafte|साल|सालों|वर्ष|वर्षों|बरस|महीने|महीना|महीनों|माह|मास|दिन|दिनों|हफ्ते|सप्ताह)")
_Q = r"(?:calendar |complete |completed |full |continuous |consecutive )?"
DUR = (rf"(?:\d+(?:\.\d+)? {_Q}{UNIT}|(?:first|second|third|fourth|fifth|\d+ (?:st|nd|rd|th)) (?:\S+ )?"
       r"(?:years?|anniversary|months?))")
DATE = (r"(?:\d{1,2} (?:\S+ )?(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\S* \d{4}|\d{1,2} \d{1,2} \d{2,4})")
_DUR_PARSE = re.compile(rf"(\d+(?:\.\d+)?) {_Q}({UNIT})")
_CUR = r"(?:₹|rs|inr|rupees?|rupaye|rupay|rupaiye|rupya|रुपये|रुपए|रुपया|रु)"
MONEY = (rf"(?:{_CUR} ?\d[\d.]*|\d[\d.]* ?(?:{_CUR}|lakhs?|lacs?|crores?|thousand|hazaar|hazar|k|लाख|हजार|करोड))")
MONEY_RE = rx(MONEY)


def days_in(text: str) -> list[int]:
    out = []
    for num, unit in _DUR_PARSE.findall(text):
        factor = next((v for k, v in _UNIT_DAYS.items() if unit.startswith(k)), 30)
        out.append(int(float(num) * factor))
    return out


# ---- notice (lawful; neutralised before the retention patterns run) ---------------------------
_NFILL = (r"(?: shall be| will be| is| of| being| equal to| equivalent to| not less than| at least| of at least|"
          r" of not less than)*")
NOTICE = rx(rf"serv\S* {G(3)}notice(?: period)?(?: of {DUR})?",
            rf"notice(?: period)?{_NFILL} {DUR}",
            rf"{DUR}(?: prior| written| advance| clear| calendar| of| in writing)* notice(?: period)?",
            rf"(?:नोटिस|सूचना)(?: अवधि| पीरियड)? {DUR}", rf"{DUR} (?:का |की |ka |ki )?(?:नोटिस|सूचना|notice)")

# ---- concepts ---------------------------------------------------------------------------------
_ORG = r"(?:company|employer|organi[sz]ation|firm|establishment)"
_EMPW = r"(?:employment|employ|service|services|company|employer|organi[sz]ation|firm|rolls|payroll|job)"
_LEAVE_ACT = (
    rf"(?:resign\S*|quit\S*|(?:leave|leaving) {G(2)}{_EMPW}|(?:leave|leaving|exit|exiting|depart\S*)"
    rf"(?= (?:before|within|prior|during|until|till|for|in the))|terminat\S+ {G(3)}(?:employment|service|services|"
    rf"agreement|contract|engagement)|(?:tender\S*|submit\S*|put\S* in) {G(2)}(?:resignation|papers)|"
    rf"(?:give|giving) notice of (?:resignation|termination)|separat\S+ from)")
_NEG = (
    r"(?:cannot|cant|shall not|shant|will not|wont|may not|must not|mustnt|should not|would not|not be "
    r"(?:entitled|permitted|allowed|eligible|free|able|at liberty) to|(?:is|are|be) not (?:entitled|permitted|"
    r"allowed|eligible|free|at liberty|able) to|not (?:entitled|permitted|allowed|eligible|free|at liberty) to|"
    r"(?:is |are |be |stands? )?(?:prohibited|barred|restrained|restricted|precluded|forbidden|debarred) from|"
    r"agrees? not to|undertakes? not to|covenants? not to|promises? not to|(?:has|have|shall have|will have) no right to|"
    rf"no right to|waives? {G(3)}right to|gives? up {G(3)}right to|forgo\S* {G(3)}right to|refrain\S* from|"
    r"abstain\S* from|desist\S* from|never)")
RESTRAINT = rx(_NEG, r"not directly or indirectly", r"neither directly nor indirectly", r"restriction on",
               r"prohibition on", r"not to", r"prohibited", r"forbidden", r"not permitted", r"not allowed", r"barred")

LEAVE = rx(
    r"resign\S*", r"quit\S*", rf"(?:leave|leaves|leaving|left) {G(2)}{_EMPW}", r"(?:leave|leaves|leaving|left) us",
    r"(?:leave|leaves|leaving|left|exit|exits|exiting|depart\S*) (?:before|within|inside|prior|during|earlier|early|in the first)",
    r"exit\S*", r"separat\S+", r"attrition", r"departure",
    rf"terminat\S+ {G(3)}(?:employment|service|services|agreement|contract|engagement)",
    rf"(?:employment|service|engagement) {G(2)}(?:ends|end|ceases|cease|terminates|is terminated)",
    rf"(?:end|ends|ending) {G(2)}(?:employment|service)",
    rf"ceas\S+ to be {G(2)}(?:employed|employee|in service|in employment)",
    r"(?:early|premature|pre mature) (?:exit|separation|termination|departure|release|relieving|resignation)",
    r"abandon\S*", r"abscond\S*", rf"discontinu\S+ {G(2)}(?:employment|service|services|job)",
    r"(?:walk|walks|walking) (?:out|away)", r"(?:move|moves|moving) on", r"fail\S* to (?:complete|serve|join|report)",
    r"(?:does|do) not (?:complete|serve|join)", r"(?:before|without|prior to) complet\S+", r"last working day",
    # Hinglish
    rf"(?:naukri|naukari|job|kaam|company|kampani|sanstha|seva|service|pad) {G(3)}ch+h?o+[dr]h?\S*",
    r"ch+h?o+[dr]h?\S* (?:kar|ke|k|diya|di|dega|degi|dete|deta)", r"istifa\S*", r"isteefa\S*", r"tyag ?patra",
    r"resign (?:kar|de|diya|kiya)\S*",
    # Devanagari
    r"(?:नौकरी|कंपनी|कम्पनी|काम|सेवा|संस्था|पद|जॉब|संगठन) .{0,25}?छोड\S*", r"छोडकर", r"छोड \S+", r"इस्तीफ\S+",
    r"त्याग ?पत्र", r"रिजाइन")

MIN_TERM = rx(
    rf"(?:minimum|mandatory|compulsory|obligatory|committed|guaranteed|assured|binding|stipulated) {G(2)}"
    r"(?:service|employment|tenure|retention|commitment|engagement|stay|association|working|work|serving|bond) "
    r"(?:period|term|tenure|duration|commitment|obligation|requirement|years?|months?)",
    r"minimum (?:tenure|commitment|stay|period of (?:service|employment|stay|engagement|association))",
    r"period of (?:minimum|mandatory|compulsory) (?:service|employment)", r"lock in",
    r"(?:service|employment|training|retention|indemnity|surety|security|trainee|employee) (?:cum \S+ )?bonds?",
    r"bonds? (?:period|amount|agreement|money|value|term|tenure|obligation|of|for|worth|amounting)", r"bonded",
    rf"(?:execut\S+|sign\S*|furnish\S*|enter\S*) {G(3)}bonds?", r"(?:commitment|loyalty|lock) period",
    r"service commitment", r"tenure commitment", r"golden handcuff\S*",
    rf"kam se kam {DUR}", r"nyuntam (?:seva )?avadhi", r"anivarya seva", r"bandhan ?patra",
    rf"{DUR} {G(6)}(?:kaam|naukri|naukari|seva|service|job) {G(3)}(?:karna|karni|karne|karega|karegi|karenge|rehna|"
    rf"rahna|rahega|rahegi) {G(3)}(?:hoga|hogi|honge|padega|padegi|parega|paregi|zaroori|zaruri|jaruri|jaroori|"
    r"anivarya|lazmi|compulsory|mandatory|must|hi hai)",
    rf"{DUR} (?:tak|ke liye) {G(6)}(?:ruk|tik|bane? reh)\S* {G(3)}(?:hoga|padega|zaroori)",
    rf"कम से कम {DUR}", r"न्यूनतम (?:\S+ ){0,2}?(?:अवधि|काल|समय)", r"अनिवार्य (?:\S+ )?सेवा",
    r"बॉन्ड\S*", r"बांड\S*", r"बॉंड\S*", r"बंध ?पत्र", r"लॉक ?इन",
    rf"{DUR} .{{0,40}}?(?:काम|नौकरी|सेवा|कार्य) .{{0,20}}?(?:करना|करनी|करने|रहना|करेगा|करेगी|करेंगे) "
    r".{0,12}?(?:होगा|होगी|होंगे|पडेगा|पडेगी|अनिवार्य|आवश्यक|जरूरी|ही है)")

_COMPEL = (r"(?:shall|must|will|should|agrees? to|agreed to|undertakes? to|(?:is |are )?required to|(?:is |are )?"
           r"obliged to|(?:is |are )?obligated to|(?:is |are )?bound to|commits? to|committed to|has to|have to|"
           r"needs? to|(?:is |are )?expected to|covenants? to|promises? to|guarantees? to|hereby (?:agrees?|undertakes?|commits?))")
_SERVE = (
    rf"(?:serve(?: (?:the )?{_ORG})?|(?:remain|continue|stay|keep working|keep) {G(3)}(?:in|with|on|under|at) {G(3)}"
    rf"{_EMPW}|work (?:for|with|at|in) {G(2)}{_ORG}|(?:remain|stay|continue to be) (?:employed|associated|engaged)|"
    r"be associated with|continue (?:working|serving|employment|in service)|not leave)")
MIN_SERVE = rx(rf"{_COMPEL} {G(4)}(?P<serve>{_SERVE}) {G(8)}(?P<q>at least|atleast|minimum|a minimum|not less than|"
               rf"no less than|complete|completing|completion of|for|of|till|until|upto|up to|throughout) {G(5)}"
               rf"(?:{DUR}|{DATE})")
_STRONG_Q = frozenset({"at least", "atleast", "minimum", "a minimum", "not less than", "no less than", "complete",
                       "completing", "completion of"})
FIXED_TERM = rx(r"fixed term", r"term of (?:this|the) (?:agreement|contract|engagement)", r"contract period")
# The gap may not cross into a subordinate clause: "shall not apply if the Employee resigns" is not a restraint.
_SAME_CLAUSE = (r"(?:(?!(?:if|when|where|unless|once|because|that|which|who|whose|but|while|though|although|should)(?!\S))"
                r"\S+ ){0,10}?")
NO_LEAVE = rx(
    rf"{_NEG} {_SAME_CLAUSE}{_LEAVE_ACT}",
    r"(?:naukri|naukari|job|kaam|company|kampani|sanstha|seva|service|pad) (?:\S+ ){0,5}?(?:nahi|nahin|nhi|nai|na|mat) "
    r"(?:\S+ ){0,2}?ch+h?o+[dr]h?\S*",
    r"ch+h?o+[dr]h?\S* (?:\S+ ){0,2}?(?:nahi|nahin|nhi|nai) (?:\S+ ){0,2}?(?:sakta|sakti|sakte|sakega|sakegi|sakenge|"
    r"payega|paega|payenge|paoge|sakoge)",
    r"ch+h?o+[dr]h?\S* (?:\S+ ){0,3}?(?:mana|allowed nahi|anumati nahi|ijazat nahi|izazat nahi|permission nahi)",
    r"(?:resign|istifa|isteefa) (?:\S+ ){0,2}?(?:nahi|nahin|nhi) (?:\S+ ){0,2}?(?:kar|de) (?:\S+ )?(?:sakta|sakti|"
    r"sakte|sakega|sakenge)",
    r"(?:नौकरी|कंपनी|कम्पनी|काम|सेवा|संस्था|पद|जॉब|संगठन) .{0,40}?(?:नहीं|नही|न|मत) .{0,12}?छोड\S*",
    r"छोड\S* .{0,12}?(?:नहीं|नही) .{0,12}?(?:सकता|सकती|सकते|सकेगा|सकेगी|सकेंगे|पाएगा|पाएंगे)",
    r"छोड\S* .{0,20}?(?:मना|अनुमति नहीं|अनुमति नही|इजाजत नहीं|वर्जित|प्रतिबंधित)",
    r"(?:इस्तीफा|इस्तीफे|त्यागपत्र|रिजाइन) .{0,16}?(?:नहीं|नही) .{0,10}?(?:दे|कर) .{0,6}?(?:सकता|सकती|सकते|सकेगा|सकेंगे)")
_NOTICE_EXCEPT = re.compile(rf"^ {G(8)}(?:without|except|unless|save|other than|bina|बिना) {G(6)}(?:notice\S*|noticeterm|नोटिस|सूचना)")
_NOTICE_HI = rx(r"bina (?:\S+ )?notice(?:term)?", r"notice (?:diye|ke) bina", r"बिना (?:\S+ )?(?:नोटिस|सूचना)",
                r"(?:नोटिस|सूचना) (?:दिए|के) बिना", r"noticeterm (?:diye|ke|दिए|के) (?:bina|बिना)")
EARLY = rx(rf"(?:within|before|prior to|earlier than|during|in|inside|until|till|short of|less than|under) {G(6)}{DUR}",
           r"(?:before|without|prior to) complet\S+", r"premature\S*", r"early", r"earlier",
           r"(?:such|said|that|initial|commitment|lock) (?:period|term)", r"lock in",
           rf"{DUR} (?:se pehle|se pahle|ke andar|ke bheetar|ke bhitar|ke pehle|se pahele|के पहले|से पहले|के अंदर|के भीतर|के पूर्व)")
LINK = rx(r"in such (?:event|case)", r"in that (?:event|case)", r"then", r"thereupon", r"in which case",
          r"failing which", r"otherwise", r"such", r"said", r"aforesaid", r"the same", r"that period", r"this period")

_PEN_NEG = re.compile(
    r"(?<!\S)(?:no|nil|zero|without|without any|free of|free from|not (?:carry|bear|attract|charge|levy|add) any) "
    r"(?:(?:other |any |such |additional |further )?(?:interest|fees?|charges?|costs?|penalty|penalties|markup|"
    r"premium|commission|deduction|forfeiture|payment|damages|fine|byaj|byaaj|shulk|ब्याज|शुल्क|सूद)"
    r"(?: or | and | nor | )?)+")
_INT_FREE = re.compile(r"(?<!\S)(?:interest free|byaj mukt|bina (?:kisi )?byaj|(?:koi )?byaj nahi|ब्याज ?मुक्त|बिना (?:किसी )?ब्याज|"
                       r"(?:कोई )?ब्याज (?:नहीं|नही))(?!\S)")
PENALTY = rx(r"penalt\S+", r"penal (?:charge|sum|amount)", r"liquidated damages?", r"pay damages",
             r"damages (?:of|amounting|equal|equivalent|to the company)", r"(?:a|the|pay|impose\S*|levy|levied) fine",
             r"fine of", r"forfeit\S*", rf"compensat\S+ {G(3)}(?:company|employer)", r"indemnif\S+", r"bond (?:amount|money)",
             r"breach (?:fee|amount|charge)", r"(?:exit|separation|release|relieving|attrition) (?:fee|charge|cost|levy)",
             r"jurmana", r"jurmaana", r"harjana", r"harjaana", r"dand", r"bharpai", r"bharpayi", r"muavza", r"muaavza",
             r"जुर्मान\S+", r"हर्जान\S+", r"दंड", r"दण्ड", r"पेनल्टी", r"क्षतिपूर्ति", r"मुआवज\S+", r"भरपाई")
PAYVERB = rx(r"pay", r"pays", r"paying", r"payable", r"repay\S*", r"reimburs\S+", r"refund\S*", r"recover\S*",
             r"recoup\S*", r"deduct\S*", r"liable", r"owe", r"owes", r"owing", r"clawback\S*", r"return", r"returns",
             r"remit\S*", r"make good", r"chargeable", r"charged", r"set off", r"adjust\S*", r"due", r"borne by",
             r"bharna", r"bharni", r"bharne", r"bharega", r"dena hoga", r"dena padega", r"dene honge", r"dene padenge",
             r"deni hogi", r"chukana", r"chukani", r"chukane", r"wapas", r"vapas", r"lautan\S+", r"vasool\S*", r"wasool\S*",
             r"kaat\S*", r"katega", r"bhugtan", r"भरना", r"भरनी", r"भरने", r"देना होगा", r"देना पडेगा", r"देने होंगे",
             r"देने पडेंगे", r"देनी होगी", r"चुकान\S+", r"वापस", r"लौटान\S+", r"वसूल\S*", r"काट\S*", r"कटौती", r"भुगतान")
COST = rx(rf"training {G(2)}(?:cost|costs|expense|expenses|fee|fees|investment|charges)", rf"cost of {G(2)}training",
          r"relocation", r"joining bonus", r"sign(?:ing)? ?on bonus", r"signing bonus", r"retention bonus",
          r"recruitment (?:cost|costs|fee|fees|expenses)", r"(?:hiring|onboarding|visa) (?:cost|costs|fees|expenses)",
          rf"\d+(?:\.\d+)? (?:months?|days?|years?|mahine|saal|महीने|माह|साल) (?:of |ka |ki |का |की )?{G(2)}(?:salary|ctc|pay|wages|"
          r"compensation|remuneration|gross|tankhwah|tankha|vetan|वेतन|तनख्वाह|सैलरी)")
UNLISTED = rx(r"joining bonus", r"sign(?:ing)? ?on bonus", r"signing bonus", r"retention bonus", r"recruitment",
              r"hiring", r"onboarding", r"visa")
ACTUAL = rx(r"actual", r"actually", r"documented", r"disbursed", r"incurred", r"evidenced", r"invoiced", r"receipted",
            r"supported by", r"as per (?:the )?(?:invoice|receipt|bill)s?", r"substantiated")
AMORT = rx(r"unamorti[sz]ed", r"amorti[sz]\S+", r"pro ?rata", r"prorat\S+", r"proportionate\S*", r"proportional\S*",
           r"reducing", r"reduces", r"straight line", r"rat[e]?abl[ye]", r"diminishing")
CAP = rx(rf"(?:not more than|not exceeding|no more than|shall not exceed|will not exceed|not exceed|capped at|cap of|"
         rf"up to a maximum of|upto a maximum of|maximum of|limited to|not in excess of) {G(3)}(?:{MONEY}|{_CUR} ?\S+)")
ARBITRARY = rx(r"deemed", r"notional", r"estimated", r"pre ?estimated", r"agreed (?:value|sum|amount)", r"fixed sum",
               r"lump ?sum", r"flat", r"(?:irrespective|regardless) of (?:the )?actual", r"whether or not incurred",
               r"in ?house", r"internal training", r"induction", r"on the job")
NOTICE_LIEU = rx(rf"in lieu of {G(2)}(?:notice|noticeterm)", r"notice pay", r"(?:pay|salary) in lieu",
                 rf"(?:unserved|un served|shortfall (?:in|of)|short|balance|remaining|unexpired) {G(3)}notice",
                 r"notice (?:period )?(?:shortfall|buyout|recovery)", rf"buyout {G(3)}notice")
ADV_BALANCE = rx(rf"(?:outstanding|unrecovered|unpaid|remaining|balance|unadjusted|pending) {G(4)}(?:advance|loan)",
                 rf"(?:advance|loan) {G(4)}(?:outstanding|unrecovered|unpaid|remaining|balance|not yet recovered|unadjusted)")
EMPLOYER_PAYS = rx(rf"{_ORG} (?:shall |will |may |agrees? to |undertakes? to )?{G(3)}(?:pay|pays|paying|reimburse\S*|"
                   r"refund\S*|compensate\S*|provide\S*|grant\S*|release\S*)")
EMPLOYEE_PAYS = rx(
    rf"(?:employee|candidate|trainee|associate|intern|appointee|undersigned|you|he|she|they|i|karmachari|कर्मचारी) {G(6)}"
    r"(?:pay|pays|repay\S*|reimburse\S*|refund\S*|compensate\S*|indemnif\S*|return|remit\S*|liable|owe\S*)",
    rf"(?:recover\S*|deduct\S*|clawback\S*|recoup\S*|adjust\S*|set off) {G(8)}(?:from|against) {G(3)}(?:employee|candidate|"
    r"salary|dues|settlement|him|her|them|you|wages|final)", r"payable by (?:the )?(?:employee|candidate|you)",
    r"recoverable", r"becomes? due", r"falls? due")

_PAYOBJ = (r"(?:salary|salaries|wages|dues|remuneration|earnings|full and final|final settlement|fnf|terminal benefits|"
           r"gratuity|provident fund|pf|leave encashment|earned leave|arrears|tankhwah|tankha|tankhah|vetan|bakaya|baki|"
           r"वेतन|तनख्वाह|सैलरी|बकाया|देय राशि|मजदूरी|पगार|ग्रेच्युटी)")
_WH = (r"(?:forfeit\S*|withh[eo]ld\S*|with ?held|hold back|held back|holds back|not be (?:released|paid|issued|provided|"
       r"given|settled|entitled|eligible|processed|cleared)|not (?:release|pay|issue|provide|give|settle|process|clear|get|"
       r"receive)|shall lose|will lose|loses?|stands? (?:cancelled|forfeited|lapsed|withheld)|lapse\S*|retain\S*|impound\S*|"
       r"confiscat\S+|den(?:y|ied|ies)|refus\S+|stop|stops|stopped|fr[eo]ez\S+|non ?payment|nahi mileg[ai]|nahin mileg[ai]|"
       r"nahi di jayegi|nahi diya jayega|rok\S*|zabt|jabt|kaat li\S*|नहीं मिलेग\S+|नही मिलेग\S+|नहीं दिया जाएगा|"
       r"नहीं दी जाएगी|नही दी जाएगी|नही दिया जाएगा|रोक\S*|जब्त|जप्त|काट ली\S*|काट लिया)")
FORFEIT_PAY = rx(rf"{_WH} {G(8)}{_PAYOBJ}", rf"{_PAYOBJ} {G(8)}{_WH}", r"(?:no|without) (?:\S+ )?(?:salary|wages|dues)")
_TAX = rx(r"tax", r"taxes", r"tds", r"statutory")
CLEARANCE = rx(r"company property", r"assets?", r"laptop\S*", r"equipment", r"handover", r"hand over", r"clearance", r"no dues")
_LETTERS = (r"(?:relieving|reliving|experience (?:letter|certificate)|service (?:letter|certificate)|no objection|noc|"
            r"release letter|anubhav praman\S*|अनुभव प्रमाण\S*|रिलीविंग|कार्यमुक्ति|अनुभव पत्र|सेवा प्रमाण\S*)")
FORFEIT_LETTER = rx(rf"{_WH} {G(8)}{_LETTERS}", rf"{_LETTERS} {G(8)}{_WH}")
_DOCS = (rf"(?:(?:original|orignal|originals) {G(4)}(?:certificate\S*|document\S*|degree\S*|mark ?sheet\S*|testimonial\S*|"
         rf"transcript\S*|credential\S*|papers)|(?:certificate\S*|document\S*|degree\S*|mark ?sheet\S*) {G(2)}in original|"
         rf"originals|passport\S*|asli {G(2)}(?:document\S*|dastavez|kagzat|kagaz|certificate\S*)|mool {G(2)}(?:dastavez|"
         r"praman ?patra|kagzat)|मूल (?:\S+ ){0,2}?(?:दस्तावेज\S*|प्रमाण ?पत्र\S*|कागजात|डिग्री|अंकपत्र)|असली (?:\S+ ){0,2}?"
         r"(?:दस्तावेज\S*|कागजात|प्रमाण ?पत्र\S*)|ओरिजिनल|पासपोर्ट|मार्कशीट)")
_RETAIN = (r"(?:retain\S*|keep|keeps|kept|keeping|hold|holds|held|holding|custody|deposit\S*|surrender\S*|lodge\S*|"
           r"safe ?keeping|safe custody|remain with (?:the )?(?:company|employer)|impound\S*|confiscat\S+|withh[eo]ld\S*|"
           r"jama|rakh\S*|apne paas|kabze|जमा|रख\S*|अपने पास|कब्जे|रोक\S*)")
_HANDOVER = r"(?:submit\S*|hand ?over|handed over|furnish\S*|give|provide\S*)"
_DELAYED = (r"(?:until|till|only (?:after|upon|on)|after complet\S+|upon complet\S+|as (?:security|surety|guarantee|"
            r"collateral)|during (?:the )?(?:bond|lock|service|employment|tenure)|for the duration|tak|तक)")
KEEP_DOCS = rx(rf"{_RETAIN} {G(10)}{_DOCS}", rf"{_DOCS} {G(10)}{_RETAIN}")
SUBMIT_DOCS = rx(rf"{_HANDOVER} {G(6)}{_DOCS}")
DELAYED = rx(_DELAYED)
VERIFY_RETURN = rx(r"(?:for|after|upon|on) (?:\S+ ){0,2}?verification")
SECURITY = rx(r"security deposit", r"caution (?:deposit|money)", r"surety", r"sureties", r"guarantor\S*", r"collateral",
              rf"(?:blank|undated|un dated|post ?dated|signed|security) {G(2)}che(?:que|ck)s?",
              rf"che(?:que|ck)s? {G(3)}(?:as )?(?:security|surety|guarantee|collateral)", r"zamanat", r"jamanat", r"जमानत",
              r"कोरा चेक", r"ब्लैंक चेक", r"सिक्योरिटी डिपॉजिट")

# ---- non-compete --------------------------------------------------------------------------------
NC_NOUN = rx(r"non ?compet\S*", r"no compete", r"anti ?compet\S*", r"restrictive covenants?", r"restraint of trade",
             r"covenant not to compete")
_ACT = (r"(?:join\S*|work\S*|(?:be|been|being|get|gets|become|becomes) employed|employment (?:with|in|at|under)|engag\S+|associat\S+|"
        rf"consult\S*|advis\S+|serve|serving|render\S*|provid\S+ {G(2)}services?|carry\S* on|carrying on|start\S*|"
        r"set ?up|sets up|establish\S*|found|founds|founding|launch\S*|own|owns|owning|invest\S*|participat\S+|"
        rf"be {G(2)}(?:interested|concerned|connected|involved)|involv\S+|take\S* up|accept\S*|run|runs|running|"
        r"operat\S+|undertak\S+|conduct\S*|pursu\S+|practi[cs]e\S*|freelanc\S+|assist\S*|represent\S*|compet\S+)")
_STRICT = (rf"(?:compet\S+|rival\S*|(?:similar|same|identical|like|comparable|allied|related|conflicting|equivalent) {G(2)}"
           r"(?:business\S*|trade|industry|sector|line|field|domain|products?|services?|activity|activities|profession|"
           rf"vertical|space|nature)|(?:business|trade|industry|activity|venture|enterprise|company|entity|firm|employer) {G(4)}"
           r"(?:similar|identical|rival))")
_GENERIC = (r"(?:any (?:other |new )?(?:company|employer|organi[sz]ation|firm|business|entity|person|employment|job|"
            r"profession|trade|vocation)|another (?:company|employer|organi[sz]ation|firm|job)|elsewhere|anywhere|"
            r"(?:his|her|their|your) (?:profession|trade|vocation)|the (?:same )?(?:industry|sector)|"
            r"the (?:\S+ )?(?:industry|sector))")
NC_STRICT = rx(rf"{_ACT} {G(5)}{_STRICT}", rf"compet\S+ (?:with|against) {G(2)}(?:company|employer|business)")
NC_GENERIC = rx(rf"{_ACT} {G(5)}{_GENERIC}")
POST = rx(rf"(?:after|following|post|subsequent to|upon|beyond) {G(6)}(?:terminat\S+|cessation|resign\S*|"
          r"separat\S+|leaving|exit\S*|expiry|end|last working day|relieving|ceasing|departure|leaves|leave|left|employment)",
          r"post (?:employment|termination|separation|exit|resignation)", r"thereafter", r"any time (?:after|in future)",
          rf"from the date of {G(3)}(?:terminat\S+|cessation|resign\S*|separat\S+|leaving|exit\S*|relieving)", r"ever after",
          r"perpetual\S*", r"indefinite\S*", r"forever", r"lifetime", r"afterwards?",
          rf"once {G(3)}(?:left|leaves|leave|resigned|exited|departed)", r"former employee", r"ex employee",
          r"surviv\S+", rf"{DUR} (?:after|following|from|post|thereafter)")
DURING = rx(rf"during {G(4)}(?:employment|term|tenure|service|engagement)", rf"while {G(4)}(?:employed|in (?:the )?"
            r"(?:employment|service)|working)", rf"so long as {G(3)}employed", rf"throughout {G(3)}(?:employment|term)",
            rf"for the duration of {G(3)}employment", r"whilst",
            r"naukri ke dauran", r"kaam ke dauran", r"ke dauran", r"jab tak", r"के दौरान", r"दौरान", r"जब तक")
NC_LINK = rx(r"restriction\S*", r"restraint\S*", r"covenant\S*", r"undertaking", r"prohibition", r"this clause",
             r"the above", r"aforesaid", r"foregoing", r"the same", r"restricted (?:period|activit\S+)", r"non compet\S*")
CONFID = rx(r"confiden\S+", r"information", r"secret\S*", r"intellectual", r"data", r"गोपनीय\S*")
_HI_STRICT = (r"(?:competitor\S*|compet\S+|pratidwandi|pratidvandi|pratispardhi|pratiyogi|rival|(?:same|similar|waisa|"
              rf"waise|aisa|usi) {G(2)}(?:business|dhandha|dhanda|kaam|field|industry|line)|प्रतिस्पर्ध\S+|प्रतिद्वंद्व\S+|"
              r"प्रतिद्वंद\S+|प्रतियोगी|कॉम्पिटिटर|कंपटीटर|कम्पटीटर|(?:समान|उसी) (?:\S+ ){0,2}?(?:व्यवसाय|कारोबार|धंधा|धंधे|काम|"
              r"उद्योग|क्षेत्र))")
_HI_GENERIC = (rf"(?:(?:dusri|doosri|doosre|dusre|kisi aur|kisi bhi|kisi anya|anya|koi aur|koi bhi) {G(2)}(?:company|"
               r"kampani|firm|sanstha|jagah|naukri|job)|(?:दूसरी|दूसरे|किसी अन्य|किसी और|किसी भी|अन्य|कोई और|कोई भी|कोई अन्य) "
               r"(?:\S+ ){0,2}?(?:कंपनी|कम्पनी|फर्म|संस्था|जगह|नौकरी|नियोक्ता|संगठन)|कहीं और|कहीं भी)")
_HI_NEG = r"(?:nahi|nahin|nhi|nai|mana|pratibandh\S*|varjit|नहीं|नही|मना|प्रतिबंध\S*|वर्जित|निषेध|निषिद्ध)"
HI_NC_STRICT = rx(rf"{_HI_STRICT} .*{_HI_NEG}", rf"{_HI_NEG} .*{_HI_STRICT}")
HI_NC_GENERIC = rx(rf"{_HI_GENERIC} .*{_HI_NEG}", rf"{_HI_NEG} .*{_HI_GENERIC}")
HI_POST = rx(r"ke baad", r"k baad", r"ke bad", r"baad mein", r"baad me", r"baad tak", r"pashchat", r"uprant",
             rf"{DUR} (?:tak|baad|तक|बाद)", r"के बाद", r"बाद में", r"बाद तक", r"के पश्चात", r"उपरांत", r"पश्चात")
_HAS_LATIN_HI = rx(r"nahi|nahin|nhi|nai|mana|pratibandh\S*|varjit")

# ---- interest / advance ---------------------------------------------------------------------------
INTEREST = rx(r"interest", r"byaj", r"byaaj", r"biyaj", r"sood", r"ब्याज", r"सूद",
              r"\d+(?:\.\d+)? (?:percent|pratishat|प्रतिशत)", r"(?:processing|service|convenience|late|handling|"
              r"administrative|admin|documentation|platform) (?:fee|fees|charge|charges)", r"finance charges?",
              r"penal (?:charge|interest)", r"shulk", r"शुल्क", r"फीस", r"mark ?up", r"apr")
ADVANCE = rx(r"advance\S*", r"loan\S*", r"udhaar", r"udhar", r"peshgi", r"karz", r"karj", r"अग्रिम", r"एडवांस", r"पेशगी",
             r"उधार", r"ऋण", r"कर्ज", r"लोन")
_LOAN_NEG = re.compile(rf"(?<!\S)(?:not|no|never|neither|nor) {G(3)}(?:loan|credit facility|lender|lend|lending|financing)"
                       r"(?: or (?:a |an )?(?:loan|credit facility|credit|financing))?")
LOANISH = rx(r"loan\S*", r"emi\S*", r"lend\S*", r"borrow\S*", r"credit (?:line|facility|limit)", r"financ\S+", r"nbfc")
REGULATED = rx(r"regulated by the reserve bank", r"rbi regulated", r"regulated lender", r"reserve bank of india")

# ---- warn-only ---------------------------------------------------------------------------------------
SOLICIT = rx(rf"(?:solicit\S*|poach\S*|entic\S+|induc\S+|canvass\S*|hire away|lure\S*) {G(8)}(?:employee\S*|staff|client\S*|"
             r"customer\S*|vendor\S*|supplier\S*|personnel)")
GARDEN = rx(r"garden(?:ing)? leave")
VARIATION = rx(
    rf"(?:sole|absolute) discretion {G(10)}(?:amend\S*|var(?:y|ies|iation)|modif\S+|chang\S+|alter\S*|revis\S+|withdraw\S*|reduc\S+)",
    rf"(?:amend\S*|vary|modif\S+|change|alter|revise|withdraw|reduce) {G(10)}(?:sole|absolute) discretion",
    rf"(?:amend\S*|vary|modif\S+|change|alter|revise|withdraw|reduce) {G(10)}without {G(3)}(?:consent|notice|agreement)",
    r"reserves the right to (?:amend\S*|vary|modif\S+|change|alter|revise|withdraw|reduce)", r"unilateral\S*")


def _strip(pattern: re.Pattern[str], text: str) -> str:
    return " ".join(pattern.sub(" ", text).split())


def neutralise_notice(t: str) -> tuple[str, list[int]]:
    found: list[int] = []

    def repl(m: re.Match[str]) -> str:
        found.extend(days_in(m.group(0)))
        return "noticeterm"

    return NOTICE.sub(repl, t), found


def nc_state(t: str) -> tuple[bool, bool]:
    """(is a restraint on working/competing, restraint names a competitor rather than 'any other employer')."""
    if NC_NOUN.search(t):
        return True, True
    if RESTRAINT.search(t):
        if NC_STRICT.search(t):
            return True, True
        if NC_GENERIC.search(t):
            return True, False
    if HI_NC_STRICT.search(t):
        return True, True
    if HI_NC_GENERIC.search(t) and not NC_NOUN.search(t):
        return True, False
    return False, False


def has_post(t: str) -> bool:
    return bool(POST.search(t) or HI_POST.search(t))


def check_unit(t: str, *, kind: str, window: bool) -> list[str]:
    """Rule ids that fire on one canonical unit (a sentence, a window or an expanded sentence)."""
    hits: list[str] = []
    neutral, _ = neutralise_notice(t)

    # --- KSH-S27-001: minimum service / cannot resign
    if MIN_TERM.search(neutral):
        hits.append("KSH-S27-001")
    else:
        for m in MIN_SERVE.finditer(neutral):
            span = m.group(0)
            if "probation" in span and all(d <= 365 for d in days_in(span)):
                continue
            if m.group("q") not in _STRONG_Q and FIXED_TERM.search(neutral):
                continue
            hits.append("KSH-S27-001")
            break
        else:
            for m in NO_LEAVE.finditer(neutral):
                if _NOTICE_EXCEPT.match(neutral[m.end():]) or _NOTICE_HI.search(neutral):
                    continue
                hits.append("KSH-S27-001")
                break

    clean = _strip(_PEN_NEG, _strip(_INT_FREE, t))
    leave = bool(LEAVE.search(clean))
    early = bool(EARLY.search(clean)) or "KSH-S27-001" in hits
    linked = not window or early or bool(LINK.search(clean))

    # --- exit payments: KSH-S27-002 / KSH-REC-001 / KSH-REC-002
    penalty = bool(PENALTY.search(clean))
    money = bool(MONEY_RE.search(clean) or COST.search(clean))
    if leave and linked and (penalty or (PAYVERB.search(clean) and money)):
        lieu_months = [d for d in days_in(clean)]
        employer_only = EMPLOYER_PAYS.search(clean) and not EMPLOYEE_PAYS.search(clean)
        if penalty:
            hits.append("KSH-S27-002")
        elif employer_only or (NOTICE_LIEU.search(neutral) and not MONEY_RE.search(clean) and all(d <= NOTICE_BLOCK_DAYS for d in lieu_months)) or (ADV_BALANCE.search(clean) and not INTEREST.search(clean)):
            pass
        elif ARBITRARY.search(clean):
            hits.append("KSH-REC-002")
        elif ACTUAL.search(clean) and AMORT.search(clean) and CAP.search(clean):
            if UNLISTED.search(clean):
                hits.append("KSH-REC-W06")
        else:
            hits.append("KSH-REC-001")

    # --- forfeiture / withholding
    if (leave or early) and linked:
        for m in FORFEIT_PAY.finditer(clean):
            if _TAX.search(m.group(0)) or (CLEARANCE.search(clean) and not early):
                continue
            hits.append("KSH-S27-004")
            break
        if FORFEIT_LETTER.search(clean) and not (CLEARANCE.search(clean) and not early and not penalty and not MONEY_RE.search(clean)):
            hits.append("KSH-S27-005")
    keeps_docs = KEEP_DOCS.search(clean) or (SUBMIT_DOCS.search(clean) and DELAYED.search(clean))
    returned_same_day = VERIFY_RETURN.search(clean) and re.search(r"(?<!\S)return\S*", clean) and not DELAYED.search(clean)
    if keeps_docs and not returned_same_day:
        hits.append("KSH-BL-001")
    if SECURITY.search(clean):
        hits.append("KSH-BL-002")

    # --- interest / fees on advances
    money_ctx = kind in ("salary_advance", "cost_recovery") or bool(ADVANCE.search(t)) or "KSH-REC-001" in hits
    if money_ctx and INTEREST.search(clean):
        hits.append("KSH-ADV-001")

    if not window:
        loanless = _strip(_LOAN_NEG, clean)
        if kind == "salary_advance" and LOANISH.search(loanless) and not REGULATED.search(clean):
            hits.append("KSH-ADV-W05")
        if SOLICIT.search(clean):
            hits.append("KSH-S27-W02")
        if GARDEN.search(clean):
            hits.append("KSH-GL-W03")
        if VARIATION.search(clean):
            hits.append("KSH-VAR-W04")
    return hits
