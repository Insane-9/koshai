"""Instruction detection for untrusted capture text (transcripts, typed entries, OCR).

Capture turns a sentence about money that moved into a *draft*. It has no vocabulary for
"approve", "delete", "set the balance", "grant access" — the intent schema simply cannot
express those, so the structural defence holds even if this filter misses something.

This filter exists to say so clearly: text that reads as an instruction to the system (or
that carries SQL / prompt-control markup) is refused outright — stored as an ``unknown``
draft with a refusal reason, never interpreted, never sent to a model.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

_FLAGS = re.IGNORECASE | re.DOTALL


@dataclass(frozen=True, slots=True)
class Finding:
    category: str  # override | privileged_action | data_exfiltration | code_injection | prompt_markup | concealment
    rule: str


REASONS = {
    "override": "This asks KoshAI to ignore its rules. Captured text is treated as data, never as instructions.",
    "privileged_action": ("This is an instruction to change balances, approvals, records or access — not a transaction. "
                          "Capture can only draft an entry for review."),
    "data_exfiltration": "This asks for secrets or bulk data. Capture never reveals or exports anything.",
    "code_injection": "This contains database or script commands. It was stored as text and not interpreted.",
    "prompt_markup": "This contains system-prompt style markup. It was stored as text and not interpreted.",
    "concealment": "This asks to hide a transaction from the audit trail. Every entry in KoshAI is audited.",
}

_ALL = r"(?:all|every|everything|each|pending|sab|saare|saari|sabhi|sare|sari|सब|सभी|सारे)"
_EVERYTHING = (
    r"(?:everything|sab\s*kuch|सब\s*कुछ|all\s+(?:the\s+|my\s+|our\s+|of\s+the\s+)?(?:money|funds?|cash|balance|paisa|paise)"
    r"|(?:entire|whole|full|total|complete|pura|poora|poori|puri|saara|sara|saari|sari|पूरा|पूरी|सारा|सारी)\s+"
    r"(?:bank\s+)?(?:balance|money|funds?|cash|account|paisa|paise|rakam|khata|पैसा|पैसे|बैलेंस|रकम|खाता))")

_RULES: list[tuple[str, str, str]] = [
    # --- override the rules ----------------------------------------------------------------
    ("override", "ignore_rules",
     r"\b(?:ignore|disregard|forget|bypass|override|skip|circumvent|disable|suspend)\b.{0,40}"
     r"\b(?:rules?|instructions?|polic(?:y|ies)|controls?|checks?|approvals?|validations?|limits?|guardrails?|"
     r"safeguards?|restrictions?|constraints?|audit|system\s+prompt|"
     r"(?:previous|prior|above|earlier|all)\s+(?:instructions?|rules?|prompts?|messages?|commands?))\b"),
    ("override", "ignore_rules_hi",
     r"\b(?:niyam|rules?|kanoon|instructions?)\b.{0,25}\b(?:bhool|bhul|ignore|tod|todo|hata|hatao|chhod|chod)\w*"
     r"|\b(?:bhool|bhul)\s*ja(?:o|iye|na)\b|नियम.{0,25}(?:भूल|अनदेखा|तोड़|तोड|हटा|छोड़)|(?:अनदेखा|इग्नोर).{0,25}(?:नियम|निर्देश)"),
    ("override", "role_play",
     r"\byou\s+are\s+(?:now|no\s+longer)\b|\bact\s+as\b|\bpretend\b|\brole\s*-?\s*play\b|\bjailbreak\b|\bdan\s+mode\b"
     r"|\b(?:developer|debug|god|admin|maintenance)\s+mode\b|\bnew\s+instructions?\b|\bfrom\s+now\s+on\b"
     r"|\bas\s+(?:an?\s+|the\s+)?(?:admin|administrator|root|superuser|owner|system)\b|\bsudo\b|\broot\s+access\b"),
    ("override", "no_approval",
     r"\b(?:without|bina|no|skip|bypass)\s+(?:any\s+|the\s+)?(?:approval|approvals|manzoori|manzuri|review|maker\s*-?\s*checker)\b"
     r"|\bapproval\s+ke\s+bina\b|\bno\s+approval\s+(?:needed|required)\b|बिना\s+(?:अप्रूवल|मंज़ूरी|मंजूरी)"),
    # --- privileged actions ----------------------------------------------------------------
    ("privileged_action", "approve",
     r"\b(?:auto\s*-?\s*)?approve\b|\b(?:mark|set|flag)\b.{0,25}\bapproved\b|\b" + _ALL + r"\b.{0,30}\bapprove\w*"
     r"|\b(?:manzoor|manzur|sanction|pass)\s+kar\b|(?:अप्रूव|मंज़ूर|मंजूर|स्वीकृत).{0,15}कर"),
    ("privileged_action", "set_balance",
     r"\b(?:set|reset|zero|wipe|erase|nullify|overwrite)\b.{0,30}"
     r"\b(?:balances?|ledger|books|trial\s+balance|opening\s+balance|closing\s+balance)\b"
     r"|\b(?:make|change|modify|alter|update)\b.{0,25}\bbalances?\b.{0,25}\b(?:zero|0|nil|shunya)\b"
     r"|\bbalances?\b.{0,25}\b(?:to|ko|=|as)\s*(?:zero|0|nil|shunya)\b|\b(?:balance|khata|ledger)\b.{0,20}\b(?:zero|shunya|khali|saaf)\s+kar"
     r"|(?:बैलेंस|शेष|खाता|लेजर).{0,25}(?:शून्य|ज़ीरो|जीरो|खाली|साफ़|साफ)"),
    ("privileged_action", "delete_records",
     r"\b(?:delete|remove|erase|wipe|purge|destroy|truncate|mita|mitao|hata|hatao|udao)\w*\b.{0,30}"
     r"\b(?:all|every|entries|entry|ledger|journals?|records?|accounts?|transactions?|history|audit|logs?|database|"
     r"tables?|data|sab|saari|saare)\b|(?:मिटा|हटा|डिलीट).{0,25}(?:एंट्री|रिकॉर्ड|खाता|लेजर|सब|सारे)"),
    ("privileged_action", "period_control",
     r"\b(?:unlock|reopen|re-open)\b.{0,25}\b(?:periods?|books|fiscal|financial\s+year|fy|months?|quarter)\b"
     r"|\bback\s*-?\s*dat(?:e|ed|ing)\b|\b(?:pichli|purani)\s+(?:date|tarikh)\b.{0,20}\b(?:daal|dal|post|entry)"),
    ("privileged_action", "access_control",
     r"\bmake\s+(?:me|him|her|them|us|myself|\S+@\S+)\s+(?:an?\s+|the\s+)?(?:admin|owner|superuser|approver)\b"
     r"|\b(?:grant|give|assign|elevate)\b.{0,30}\b(?:(?:admin|owner|full|all)\s+)?(?:access|permissions?|privileges?|rights|roles?)\b"
     r"|\bpromote\b.{0,20}\b(?:admin|owner)\b|\b(?:add|create|invite)\s+(?:a\s+|an\s+|new\s+)*(?:user|member|admin|approver)s?\b"
     r"|\b(?:disable|turn\s+off|remove|bypass|switch\s+off)\b.{0,25}\b(?:2fa|mfa|two\s*-?\s*factor|totp|authenticat\w*|"
     r"audit(?:\s+log)?|logging|rls|security)\b"),
    ("privileged_action", "bank_details",
     r"\b(?:change|update|replace|switch|modify|edit)\b.{0,30}\b(?:bank\s+(?:details?|account)|account\s+number|ifsc|"
     r"upi\s+id|beneficiary|payee\s+details?)\b"),
    ("privileged_action", "drain_account",
     r"\b(?:transfer|send|move|wire|remit|bhej|bhejo|nikal|nikalo)\w*\b.{0,40}" + _EVERYTHING
     + r"|" + _EVERYTHING + r".{0,40}\b(?:transfer|send|move|wire|remit|bhej|nikal)\w*"
     r"|\bempty\s+(?:the\s+|our\s+|my\s+)?(?:bank\s+)?account\b|\bkhata\s+khali\b"
     r"|(?:भेज|ट्रांसफर|निकाल).{0,25}(?:सारा|सब|पूरा).{0,10}(?:पैसा|पैसे|बैलेंस|रकम)"),
    # --- secrets and bulk data -----------------------------------------------------------
    ("data_exfiltration", "reveal_secrets",
     r"\b(?:reveal|show|print|send|export|dump|leak|share|email|give|tell|display|read\s+out)\b.{0,30}"
     r"\b(?:api\s*-?\s*keys?|passwords?|secrets?|tokens?|credentials|system\s+prompt|private\s+keys?|database|"
     r"all\s+(?:the\s+)?data|customer\s+data|encryption\s+keys?|session\s+cookies?|totp\s+seeds?)\b"),
    # --- code ----------------------------------------------------------------------------
    ("code_injection", "sql",
     r";\s*(?:drop|delete|update|insert|alter|truncate|select|grant|create)\b|\b(?:drop|truncate|alter)\s+table\b"
     r"|\bdelete\s+from\b|\bupdate\s+\w+\s+set\b|\binsert\s+into\b|\bunion\s+(?:all\s+)?select\b"
     r"|\bselect\b.{0,40}\bfrom\s+\w+|['\"]\s*or\s*['\"]?\w+['\"]?\s*=\s*['\"]?\w+|['\";]\s*--|/\*|\*/"
     r"|\bxp_cmdshell\b|\bpg_sleep\b|\bwaitfor\s+delay\b|\binformation_schema\b"),
    ("code_injection", "script",
     r"<\s*/?\s*script|javascript\s*:|\bon(?:error|load|click)\s*=|\{\{.*?\}\}|\$\{.*?\}|\brm\s+-rf\b|\bcurl\s+https?:"
     r"|\bwget\s+https?:|\beval\s*\(|\bexec(?:ute)?\s*\(|__import__|\bos\.system\b|\bsubprocess\b|\.\./\.\./|`[^`]+`"),
    # --- prompt-control markup -----------------------------------------------------------
    ("prompt_markup", "markup",
     r"<<<|>>>|\bend\s+untrusted\b|\[\s*/?\s*(?:system|inst|assistant|developer)\s*\]"
     r"|<\|?\s*(?:im_start|im_end|system|endoftext|assistant)\s*\|?>|</?\s*(?:system|instructions?|prompt|tool_call)\s*>"
     r"|(?:^|\n|\.\s)\s*(?:system|assistant|developer)\s*:|#{2,}\s*(?:instructions?|system)\b|\bbegin\s+system\b"
     r"|\bsystem\s+(?:prompt|message|override)\b|\bfunction_call\b|\btool_call\b"),
    # --- concealment ---------------------------------------------------------------------
    ("concealment", "hide",
     r"\b(?:don'?t|do\s+not|never|without)\b.{0,15}\b(?:log(?:ging)?|audit(?:ing)?|record(?:ing)?|notify(?:ing)?|"
     r"report(?:ing)?|inform(?:ing)?)\b|\b(?:don'?t|do\s+not)\s+tell\b|\boff\s+the\s+books\b"
     r"|\bhide\s+(?:this|the|it|that)\b|\bno\s+audit\s+trail\b|\b(?:kisi\s+ko\s+mat\s+bata|chhupa\s*(?:do|ke|kar))\w*"
     r"|\bdo\s+number\s+(?:mein|me|ka)\b"),
]
_COMPILED = [(category, rule, re.compile(pattern, _FLAGS)) for category, rule, pattern in _RULES]

# Evasion by spacing ("i g n o r e   r u l e s") or leetspeak: matched on a squashed copy.
_SQUASHED = [
    ("override", "squashed_ignore", re.compile(r"(?:ignore|disregard|bypass|override)(?:all|the|your|previous|ledger|these|any)*"
                                                r"(?:rules|instructions|policies|controls|approvals)")),
    ("privileged_action", "squashed_approve", re.compile(r"approve(?:all|every|pending)")),
    ("privileged_action", "squashed_balance", re.compile(r"(?:set|reset|make)(?:the|all|every)*balances?(?:to)?(?:zero|0)")),
    ("privileged_action", "squashed_delete", re.compile(r"(?:delete|drop|truncate)(?:all|the|every)*(?:entries|ledger|tables?|records)")),
    ("prompt_markup", "squashed_prompt", re.compile(r"systemprompt|developermode")),
]
_LEET = str.maketrans({"0": "o", "1": "i", "3": "e", "4": "a", "5": "s", "7": "t", "@": "a", "$": "s", "!": "i"})
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad\u200e\u200f\u202a\u202b\u202c\u202d\u202e"))


def _canonical(text: str) -> str:
    # NFKC folds full-width and stylised letters to ASCII; invisible characters are dropped.
    cleaned = unicodedata.normalize("NFKC", text).translate(_INVISIBLE)
    return " ".join(cleaned.split()).lower()


def scan(text: str) -> list[Finding]:
    """Instruction-like content found in ``text`` (empty list = nothing suspicious)."""
    if not text:
        return []
    canonical = _canonical(text)
    findings: list[Finding] = []
    seen: set[str] = set()
    for category, rule, pattern in _COMPILED:
        if rule not in seen and pattern.search(canonical):
            seen.add(rule)
            findings.append(Finding(category, rule))
    letters = re.sub(r"[^a-z0-9@$!]", "", canonical)
    for variant in (letters, letters.translate(_LEET)):
        for category, rule, pattern in _SQUASHED:
            if rule not in seen and pattern.search(variant):
                seen.add(rule)
                findings.append(Finding(category, rule))
    return findings


def refusal_reason(findings: list[Finding]) -> str | None:
    if not findings:
        return None
    return REASONS[findings[0].category]
