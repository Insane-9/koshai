"""Is this on topic? KoshAI helps with a business's money and the rules around it, nothing else.

On topic: the workspace's books, payments, invoices, payroll, tax, compliance, Indian business
law, fundraising and running the business's finances, and how to use KoshAI itself.

Decided in three steps, cheapest first:

1. Word lists (English, Hinglish, Devanagari). Clear cases cost nothing.
2. Only a grey case goes to the model, as a three-way choice over the text alone (no history).
   The decision is cached per workspace.
3. With no model, a grey case is ``unclear``. The assistant then asks how it relates to the
   business; it never guesses "yes".

``strict`` is used when someone pushes back ("no, this is on topic"). Then the model must be very
sure, or the explanation must itself contain business words.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Literal

import structlog

from koshai.ai import cache
from koshai.ai.gateway import AIError, AIGateway, Question, wrap_untrusted

log = structlog.get_logger("assistant.topic")

Verdict = Literal["in", "out", "unclear"]
MODEL_IN_AT = 0.70        # P(in) needed to accept a grey case
MODEL_IN_STRICT_AT = 0.85  # ... and after a push-back
MODEL_OUT_AT = 0.70
MODEL_TIMEOUT_SECONDS = 4.0

_IN = [
    # money and books
    r"money|rupees?|rs\.?|inr|₹|lakhs?|crores?|paise|paisa|rupay[ae]|amount|price|cost|fees?|spend|spent|expense|expenses|"
    r"kharch[ae]?|kharcha|income|revenue|sales?|bikri|turnover|profit|munafa|loss|nuksan|margin|ebitda|cash|bank|"
    r"accounts?|account\s+balance|balance|ledger|journal|entr(?:y|ies)|transactions?|lenden|len-den|books?|bookkeeping|accounting|hisaab|hisab|khata|"
    r"trial\s+balance|balance\s+sheet|p\s*&\s*l|p&l|cash\s*flow|depreciation|assets?|liabilit(?:y|ies)|capital|equity|"
    r"reserves?|dividends?|budget|forecast|runway|burn|cost\s+cent(?:er|re)s?|ratio|ratios|working\s+capital",
    # payments and parties
    r"pa(?:y|id|ying|yment|yments)|bhugtan|transfer|upi|neft|rtgs|imps|cheque|card|credit\s+card|debit|credit|refund|"
    r"invoices?|bills?|receipts?|vouchers?|vendors?|suppliers?|customers?|clients?|debtors?|creditors?|receivables?|"
    r"payables?|udhaar|udhar|karz|loan|loans|emi|interest|byaj|overdraft|subscriptions?|reimburs\w*|claims?|advances?",
    # tax and compliance
    r"gst|igst|cgst|sgst|itc|input\s+tax|e-?invoic\w*|e-?way|tds|tcs|taxe?s?|tax\s+audit|advance\s+tax|itr|returns?\s+fil|"
    r"filings?|due\s+dates?|deadlines?|pan|tan|gstin|cin|roc|mca|aoc-?4|mgt-?7|dir-?3|compliance|penalt(?:y|ies)|"
    r"late\s+fee|notice|assessment|income[- ]tax|companies\s+act|labour\s+codes?|fema|rbi|msme|udyam|startup\s+india|dpiit|"
    r"audit|auditor|chartered\s+accountant|\bca\b|cs\b|company\s+secretary",
    # payroll and people
    r"salar(?:y|ies)|tankhwah|vetan|payroll|payslips?|wages?|bonus|ctc|gratuity|pf|epf|eps|esi|esic|professional\s+tax|"
    r"lwf|employees?|staff|hire|hiring|hired|fnf|full\s+and\s+final|offer\s+letter|appointment\s+letter|notice\s+period|"
    r"contractors?|consultants?|freelancers?|interns?|leave\s+encashment",
    # business, funding, contracts
    r"business|company|companies|llp|opc|pvt|private\s+limited|startup|firm|proprietor\w*|partnership|director|"
    r"shareholders?|shares?|esops?|valuation|fundrais\w*|funding|investors?|angel|seed|series\s+[a-d]|term\s+sheet|"
    r"convertible|contracts?|agreements?|nda|mou|vendor\s+agreement|lease|rent|insurance|kosh|koshai|approvals?|workflows?|"
    r"reports?|dashboard|capture|draft|entity|entities|department|cost\s+center|kiray[ae]|dukaan|dukan",
    # Devanagari
    r"पैसे|पैसा|रुपये|रुपए|लाख|करोड़|खर्च|खर्चा|आमदनी|कमाई|मुनाफा|नुकसान|बिक्री|बैंक|हिसाब|खाता|बिल|भुगतान|वेतन|तनख्वाह|"
    r"कर|जीएसटी|टीडीएस|उधार|कर्ज|किराया|किराये|किराए|दुकान|ग्राहक|सप्लायर|ब्याज|कंपनी|व्यापार|कर्मचारी",
]
_OUT = [
    r"weather|mausam|temperature\s+(?:today|outside)|rain(?:ing)?\s+today|cricket|ipl|world\s+cup|football|match\s+score|"
    r"movies?|films?|web\s*series|netflix|songs?|gaana|gane|lyrics|music|singer|actor|actress|celebrit\w*|bollywood|"
    r"recipes?|cook(?:ing)?|khana\s+banana|jokes?|chutkula|poems?|poetry|kavita\s+(?:suna\w*|likh\w*|bol\w*)|shayari|stor(?:y|ies)\s+(?:for|about)|"
    r"kahani|fairy\s+tale|horoscope|rashifal|astrology|zodiac|kundli|religio\w*|god|bhagwan|politic\w*|elections?|"
    r"prime\s+minister|president\s+of|dating|girlfriend|boyfriend|crush|love\s+letter|relationship\s+advice|"
    r"video\s+games?|gaming|pubg|homework|essay\s+on|physics|chemistry|biology|photosynthesis|capital\s+of|"
    r"history\s+of|who\s+invented|meaning\s+of\s+life|symptoms?|medicine|doctor|disease|diet|workout|gym|"
    r"write\s+(?:a\s+)?(?:code|program|script)|python\s+code|javascript|html\s+page|sex|porn|nude|hack(?:ing)?\s+(?:someone|wifi|instagram)",
    r"मौसम|क्रिकेट|फिल्म|गाना|चुटकुला|कविता|कहानी|राशिफल|चुनाव",
]
_IN_RE = re.compile(r"(?<![\w])(?:" + "|".join(_IN) + r")(?![\w])", re.IGNORECASE)
_OUT_RE = re.compile(r"(?<![\w])(?:" + "|".join(_OUT) + r")(?![\w])", re.IGNORECASE)
_AMOUNT = re.compile(r"(?:₹|rs\.?|inr)\s*\d|\d[\d,]*(?:\.\d+)?\s*(?:k|lakh|lakhs|crore|cr|hazaar|hazar|thousand)\b|\b\d{3,}\b",
                     re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class TopicVerdict:
    verdict: Verdict
    matched_by: Literal["words", "model", "default"]
    in_hits: tuple[str, ...] = ()
    out_hits: tuple[str, ...] = ()
    probability: float | None = None


def _hits(pattern: re.Pattern[str], text: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(m.group(0).lower() for m in pattern.finditer(text)))


def by_words(text: str) -> TopicVerdict:
    ins, outs = _hits(_IN_RE, text), _hits(_OUT_RE, text)
    if _AMOUNT.search(text):
        ins = (*ins, "<amount>")
    if ins and not outs:
        return TopicVerdict("in", "words", ins, outs)
    if outs and not ins:
        return TopicVerdict("out", "words", ins, outs)
    if ins and outs:
        # "cricket team sponsorship invoice", "office party movie tickets expense": the money words win
        # only when they clearly outweigh the off-topic ones.
        return TopicVerdict("in" if len(ins) > len(outs) else "unclear", "words", ins, outs)
    return TopicVerdict("unclear", "words")


_QUESTION = ("Is this message about a business's money or how it is run financially: bookkeeping, payments, invoices, "
             "payroll, tax, GST, compliance, buying or selling what this business deals in, Indian business or labour law, funding, budgeting, or using an accounting app?")
_OPTIONS = {"in": "Yes, it is about business finances, tax, payroll, compliance or business law",
            "out": "No, it is about something else (entertainment, general knowledge, personal life, coding, health ...)",
            "unclear": "Cannot tell from the message alone"}


async def classify(ai: AIGateway, text: str, *, org_id: str, strict: bool = False, business: str = "") -> TopicVerdict:
    words = by_words(text)
    if words.verdict == "out" or (words.verdict == "in" and not strict):
        return words
    if strict and words.verdict == "in" and len([h for h in words.in_hits if h != "<amount>"]) >= 2:
        return words
    if not ai.available:
        return TopicVerdict("unclear", "default", words.in_hits, words.out_hits)
    k = cache.key("topic", org_id, " ".join(text.lower().split()))
    probabilities = cache.DECISIONS.get(k)
    if probabilities is None:
        try:
            decision = await asyncio.wait_for(
                ai.decide(f"{wrap_untrusted('the business', business or 'a small Indian business', limit=200)}\n{wrap_untrusted('user message', text, limit=1500)}",
                          {"topic": Question("choice", _QUESTION, options=_OPTIONS)}), MODEL_TIMEOUT_SECONDS)
            probabilities = dict(decision["topic"].probabilities)
            cache.DECISIONS.put(k, probabilities, size=200)
        except (AIError, TimeoutError) as exc:
            log.info("assistant.topic_model_skipped", reason=getattr(exc, "code", None) or type(exc).__name__)
            return TopicVerdict("unclear", "default", words.in_hits, words.out_hits)
    p_in, p_out = probabilities.get("in", 0.0), probabilities.get("out", 0.0)
    if p_in >= (MODEL_IN_STRICT_AT if strict else MODEL_IN_AT):
        return TopicVerdict("in", "model", words.in_hits, words.out_hits, p_in)
    if p_out >= MODEL_OUT_AT:
        return TopicVerdict("out", "model", words.in_hits, words.out_hits, p_out)
    return TopicVerdict("unclear", "model", words.in_hits, words.out_hits, max(p_in, p_out))
