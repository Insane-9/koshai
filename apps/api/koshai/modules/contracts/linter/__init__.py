"""Section 27 clause linter — public API.

    report = lint_document(kind, clauses, terms, config=LintConfig(...), missing=[...])
    report["status"]    -> "pass" | "warning" | "blocked"
    report["findings"]  -> [{rule_id, severity, title, clause_id, excerpt, explanation, legal_basis, remedy, source}]

A document with any ``block`` finding must never be sent for signature. There is no override
anywhere in the product: the only way to clear a finding is to change the document.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from koshai.modules.contracts.linter import rules as R
from koshai.modules.contracts.linter.normalize import normalize, sentences

LINTER_VERSION = "2026.12.1"
RECOVERABLE_CATEGORIES = frozenset({"relocation", "third_party_training"})
_CUSTOM_KINDS = frozenset({"custom", "additional"})


@dataclass(frozen=True, slots=True)
class ClauseText:
    id: str
    title: str
    text: str
    kind: str = "custom"  # locked | parameterised | custom | additional


@dataclass(frozen=True, slots=True)
class LintConfig:
    notice_warn_days: int = 90


@dataclass(slots=True)
class _Sent:
    clause_id: str
    group: int
    orig: str
    norm: str
    custom: bool


_DEF_MEANS = re.compile(r"[\"“']?([A-Z][A-Za-z ]{2,40}?)[\"”']?\s+(?:means|shall mean|refers to|is defined as|shall refer to)\b")
_DEF_PAREN = re.compile(r"\((?:the\s+|hereinafter\s+(?:referred to as\s+|called\s+)?(?:the\s+)?)?[\"“']([^\"”']{3,40})[\"”']\)")


def finding(rule_id: str, clause_id: str | None, excerpt: str, *, note: str | None = None,
            source: str = "deterministic") -> dict[str, Any]:
    rule = R.RULES[rule_id]
    explanation = rule.explanation + (f" {note}" if note else "")
    return {
        "rule_id": rule.id, "code": rule.id, "severity": rule.severity, "title": rule.title, "clause_id": clause_id,
        "excerpt": " ".join(excerpt.split())[:320], "explanation": explanation, "legal_basis": rule.legal_basis,
        "citation": rule.legal_basis, "remedy": rule.remedy, "source": source,
    }


def summarise(findings: list[dict[str, Any]]) -> dict[str, Any]:
    blocks = sum(1 for f in findings if f["severity"] == "block")
    warns = len(findings) - blocks
    return {"status": "blocked" if blocks else "warning" if warns else "pass", "blocks": blocks, "warns": warns,
            "findings": findings, "linter_version": LINTER_VERSION}


def _term_findings(kind: str, terms: dict[str, Any], config: LintConfig, missing: list[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if missing:
        out.append(finding("KSH-DOC-001", None, ", ".join(missing), note="Missing: " + ", ".join(missing) + "."))
    notice = terms.get("notice_period_days")
    if isinstance(notice, int) and not isinstance(notice, bool):
        out.extend(_notice(notice, None, f"notice_period_days = {notice}", config))
    if kind == "cost_recovery":
        documented, cap = terms.get("documented_amount_minor"), terms.get("recovery_cap_minor")
        months = terms.get("amortisation_months")
        if not isinstance(documented, int) or documented <= 0 or terms.get("cost_category") not in RECOVERABLE_CATEGORIES:
            out.append(finding("KSH-REC-013", None, f"cost_category = {terms.get('cost_category')!r}, documented amount = {documented!r}"))
        if isinstance(documented, int) and isinstance(cap, int) and cap > documented:
            out.append(finding("KSH-REC-010", None, f"cap {cap} paise > documented {documented} paise"))
        if not str(terms.get("supporting_document_ref") or "").strip():
            out.append(finding("KSH-REC-011", None, "supporting_document_ref is empty"))
        if not isinstance(months, int) or months < 1:
            out.append(finding("KSH-REC-012", None, "amortisation_months is empty"))
        elif months > 24:
            out.append(finding("KSH-REC-W06", None, f"amortisation_months = {months}"))
    if kind == "salary_advance":
        if terms.get("interest_rate_bps") or terms.get("fee_minor"):
            out.append(finding("KSH-ADV-001", None, "interest or fee set on the advance"))
        instalments = terms.get("instalments")
        if isinstance(instalments, int) and instalments > 3:
            out.append(finding("KSH-ADV-W05", None, f"instalments = {instalments}",
                               note="Advances are normally recovered within 1–3 months."))
    return out


def _notice(days: int, clause_id: str | None, excerpt: str, config: LintConfig) -> list[dict[str, Any]]:
    if days > R.NOTICE_BLOCK_DAYS:
        return [finding("KSH-NP-001", clause_id, excerpt)]
    if days > config.notice_warn_days:
        return [finding("KSH-NP-W01", clause_id, excerpt, note=f"Threshold: {config.notice_warn_days} days.")]
    return []


def lint_document(kind: str, clauses: list[ClauseText], terms: dict[str, Any] | None = None, *,
                  config: LintConfig | None = None, missing: list[str] | None = None) -> dict[str, Any]:
    config = config or LintConfig()
    findings = _term_findings(kind, terms or {}, config, list(missing or []))
    sents: list[_Sent] = []
    group = 0
    previous_custom = False
    for clause in clauses:
        custom = clause.kind in _CUSTOM_KINDS
        if not (custom and previous_custom):
            group += 1
        previous_custom = custom
        whole = normalize(f"{clause.title}\n{clause.text}")
        if whole.unsupported_script:
            findings.append(finding("KSH-DOC-002", clause.id, clause.text))
        if whole.obfuscated:
            findings.append(finding("KSH-OBF-W07", clause.id, clause.text))
        parts = ([clause.title] if custom and clause.title.strip() else []) + sentences(clause.text)
        sents.extend(_Sent(clause.id, group, part, normalize(part).text, custom) for part in parts)

    fired: dict[str, set[int]] = {}

    def emit(rule_id: str, indexes: list[int]) -> None:
        seen = fired.setdefault(rule_id, set())
        if seen.intersection(indexes):
            return
        seen.update(indexes)
        findings.append(finding(rule_id, sents[indexes[0]].clause_id, " ".join(sents[i].orig for i in indexes)))

    # 1. single sentences
    for i, s in enumerate(sents):
        for rule_id in R.check_unit(s.norm, kind=kind, window=False):
            emit(rule_id, [i])
        _, notice_days = R.neutralise_notice(s.norm)
        for days in notice_days[:1]:
            for f in _notice(days, s.clause_id, s.orig, config):
                if i not in fired.setdefault(f["rule_id"], set()):
                    fired[f["rule_id"]].add(i)
                    findings.append(f)

    # 2. windows of adjacent sentences (a clause split across sentences is still one clause)
    for size in (2, 3):
        for i in range(len(sents) - size + 1):
            idx = list(range(i, i + size))
            if len({sents[j].group for j in idx}) != 1:
                continue
            for rule_id in R.check_unit(" ".join(sents[j].norm for j in idx), kind=kind, window=True):
                if R.RULES[rule_id].severity == "block":
                    emit(rule_id, idx)

    # 3. defined terms introduced by custom text are expanded where they are used
    definitions: list[tuple[str, int]] = []
    for i, s in enumerate(sents):
        if s.custom:
            for m in list(_DEF_MEANS.finditer(s.orig)) + list(_DEF_PAREN.finditer(s.orig)):
                term = normalize(m.group(1)).text
                if len(term) >= 3:
                    definitions.append((term, i))
    for term, d in definitions:
        pattern = re.compile(rf"(?<!\S){re.escape(term)}(?!\S)")
        for i, s in enumerate(sents):
            if i != d and pattern.search(s.norm):
                for rule_id in R.check_unit(f"{s.norm} {sents[d].norm}", kind=kind, window=False):
                    if R.RULES[rule_id].severity == "block":
                        emit(rule_id, [i, d])
                if _non_compete(sents, i, extra=sents[d].norm):
                    emit("KSH-S27-003", [i, d])

    # 4. non-compete: needs neighbours for "this restriction continues after ..." follow-ons
    for i in range(len(sents)):
        if _non_compete(sents, i):
            emit("KSH-S27-003", [i])
    return summarise(findings)


def _non_compete(sents: list[_Sent], i: int, extra: str = "") -> bool:
    s = sents[i]
    text = f"{s.norm} {extra}".strip()
    is_nc, strict = R.nc_state(text)
    near = [sents[j] for j in (i - 1, i + 1, i + 2) if 0 <= j < len(sents) and sents[j].group == s.group]
    if is_nc:
        post, during = R.has_post(text), bool(R.DURING.search(text))
        for n in near:
            if R.NC_LINK.search(n.norm) and not R.CONFID.search(n.norm):
                post = post or R.has_post(n.norm)
                during = during or bool(R.DURING.search(n.norm))
        return (strict and (post or not during)) or (not strict and post)
    if s.custom and R.NC_STRICT.search(text):  # "Restricted Activity means working for a competitor." + a later restraint
        return any(R.RESTRAINT.search(n.norm) and (R.has_post(n.norm) or R.days_in(n.norm)) and not R.CONFID.search(n.norm)
                   for n in near)
    return False


def lint_text(text: str, *, kind: str = "custom", config: LintConfig | None = None) -> dict[str, Any]:
    """Lint free text as one custom clause (clause editor, and the legacy ``POST /contracts/lint``)."""
    return lint_document(kind, [ClauseText("text", "", text, "custom")], config=config)
