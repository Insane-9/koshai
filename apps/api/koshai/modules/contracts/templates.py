"""Contract templates: locked clauses, typed variables, deterministic rendering.

* A template version is an ordered list of clauses. ``locked`` clauses are fixed legal wording;
  ``parameterised`` clauses are fixed wording with ``{{variable}}`` slots. Neither can be edited
  through the product: every clause carries the SHA-256 of its text and is re-verified on use.
* Rendering is plain substitution of validated, typed values. No model writes clause text.
* Shipped templates were NOT written or reviewed by a lawyer. Each is ``unverified`` until a
  workspace records a review by qualified counsel for that exact version and content hash.
* Published versions are immutable: to change wording, add a new version number.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from koshai.core.errors import Invalid
from koshai.core.money import MAX_MINOR, allocate, format_inr

REVIEW_BANNER = "UNVERIFIED TEMPLATE — requires review by qualified counsel before use."
PLACEHOLDER = re.compile(r"\{\{\s*([a-z][a-z0-9_]*)\s*\}\}")
_MONTHS = ("January February March April May June July August September October November December").split()
_NAME_OK = re.compile(r"^[^\W\d_](?:[^\W\d_]|[\u0900-\u097f\u0300-\u036f .'’-])*$")
_DOC_REF = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ./#:_-]{2,119}$")
_AADHAAR = re.compile(r"(?<!\d)[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?!\d)")
_VERHOEFF_D = [[(i + j) % 5 + (5 if i >= 5 else 0) if j < 5 else ((i + j) % 5 if i >= 5 else (i + j) % 5 + 5)
                for j in range(10)] for i in range(10)]


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- Aadhaar guard: Aadhaar numbers are never accepted or stored --------------------------------
_D = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5], [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
      [3, 4, 0, 1, 2, 8, 9, 5, 6, 7], [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
      [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3], [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
      [9, 8, 7, 6, 5, 4, 3, 2, 1, 0]]
_P = [[0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4], [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
      [8, 9, 1, 6, 0, 4, 3, 5, 2, 7], [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
      [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8]]


def _verhoeff_ok(digits: str) -> bool:
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def contains_aadhaar(text: str) -> bool:
    """True if ``text`` holds something that validates as an Aadhaar number (12 digits, Verhoeff check)."""
    return any(_verhoeff_ok(re.sub(r"\D", "", m.group(0))) for m in _AADHAAR.finditer(text))


def refuse_aadhaar(*values: Any) -> None:
    for value in values:
        if isinstance(value, str) and contains_aadhaar(value):
            raise Invalid("Aadhaar numbers cannot be entered or stored here. Remove the number and try again.",
                          code="aadhaar_not_accepted")


# ---- amounts in words ------------------------------------------------------------------------------
_ONES = ("Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen "
         "Seventeen Eighteen Nineteen").split()
_TENS = "x x Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_thousand(n: int) -> str:
    parts = []
    if n >= 100:
        parts.append(f"{_ONES[n // 100]} Hundred")
        n %= 100
    if n >= 20:
        parts.append(_TENS[n // 10] + (f"-{_ONES[n % 10]}" if n % 10 else ""))
    elif n or not parts:
        parts.append(_ONES[n])
    return " ".join(parts)


def rupees_in_words(minor: int) -> str:
    rupees, paise = divmod(abs(minor), 100)
    parts = []
    for size, label in ((10_000_000, "Crore"), (100_000, "Lakh"), (1000, "Thousand")):
        if rupees >= size:
            head, rupees = divmod(rupees, size)
            parts.append(f"{_below_thousand(head) if head < 1000 else rupees_in_words(head * 100)[7:-5]} {label}")
    if rupees or not parts:
        parts.append(_below_thousand(rupees))
    words = "Rupees " + " ".join(parts)
    if paise:
        words += f" and {_below_thousand(paise)} Paise"
    return words + " only"


def money_text(minor: int) -> str:
    return f"{format_inr(minor, paise=minor % 100 != 0)} ({rupees_in_words(minor)})"


def date_text(value: date) -> str:
    return f"{value.day} {_MONTHS[value.month - 1]} {value.year}"


# ---- variables ----------------------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class Var:
    name: str
    type: str  # person_name | text | date | month | money | integer | choice | doc_ref
    label: str
    required: bool = True
    min: int | None = None
    max: int | None = None
    max_len: int = 160
    choices: tuple[tuple[str, str], ...] = ()

    def spec(self) -> dict[str, Any]:
        return {"name": self.name, "type": self.type, "label": self.label, "required": self.required, "min": self.min,
                "max": self.max, "max_len": self.max_len if self.type in ("text", "person_name", "doc_ref") else None,
                "choices": [{"value": v, "label": lab} for v, lab in self.choices] or None}

    def clean(self, raw: Any) -> Any:
        """Validate one value into its stored (JSON) form. Raises ValueError with a human message."""
        if self.type in ("person_name", "text", "doc_ref"):
            if not isinstance(raw, str):
                raise ValueError("must be text")
            value = " ".join(unicodedata.normalize("NFC", raw).split())
            if not value:
                raise ValueError("must not be empty")
            if len(value) > (120 if self.type != "text" else self.max_len):
                raise ValueError("is too long")
            if any(unicodedata.category(ch)[0] == "C" for ch in value) or "{{" in value or "}}" in value:
                raise ValueError("contains characters that are not allowed")
            if self.type == "person_name" and (len(value) < 2 or not _NAME_OK.match(value)):
                raise ValueError("must be a person's name (letters, spaces, . ' -)")
            if self.type == "doc_ref" and not _DOC_REF.match(value):
                raise ValueError("must be a document reference such as an invoice or receipt number")
            return value
        if self.type in ("date", "month"):
            try:
                value_d = raw if isinstance(raw, date) else date.fromisoformat(str(raw))
            except ValueError as exc:
                raise ValueError("must be a date (YYYY-MM-DD)") from exc
            if not 2000 <= value_d.year <= 2100:
                raise ValueError("is outside the supported range")
            return value_d.isoformat()
        if self.type in ("money", "integer"):
            if isinstance(raw, bool) or not isinstance(raw, int):
                raise ValueError("must be a whole number" + (" of paise" if self.type == "money" else ""))
            low = self.min if self.min is not None else 0
            high = self.max if self.max is not None else (MAX_MINOR if self.type == "money" else 10_000)
            if not low <= raw <= high:
                raise ValueError(f"must be between {low} and {high}")
            return raw
        if self.type == "choice":
            if raw not in {v for v, _ in self.choices}:
                raise ValueError("is not one of the allowed options")
            return raw
        raise ValueError("has an unknown type")

    def render(self, value: Any) -> str:
        if self.type == "date":
            return date_text(date.fromisoformat(value))
        if self.type == "month":
            d = date.fromisoformat(value)
            return f"{_MONTHS[d.month - 1]} {d.year}"
        if self.type == "money":
            return money_text(value)
        if self.type == "choice":
            return dict(self.choices)[value]
        return str(value)


@dataclass(frozen=True, slots=True)
class Clause:
    id: str
    title: str
    text: str
    when: str | None = None  # include only if this variable is set and non-zero

    @property
    def locked(self) -> bool:
        return not PLACEHOLDER.search(self.text)

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "text": self.text, "kind": "locked" if self.locked else "parameterised",
                "locked": True, "sha256": sha256_hex(self.text), "when": self.when}


Derived = Callable[[dict[str, Any]], dict[str, str]]
Check = Callable[[dict[str, Any]], str | None]


@dataclass(frozen=True, slots=True)
class Template:
    key: str
    version: int
    category: str  # offer_letter | employment | fixed_term | salary_advance | cost_recovery | nda
    title: str
    description: str
    counterparty_var: str
    variables: tuple[Var, ...]
    clauses: tuple[Clause, ...]
    derived: tuple[Derived, ...] = field(default=())
    checks: tuple[Check, ...] = field(default=())

    def var(self, name: str) -> Var | None:
        return next((v for v in self.variables if v.name == name), None)

    def clause_dicts(self) -> list[dict[str, Any]]:
        return [c.as_dict() for c in self.clauses]


def content_sha256(key: str, version: int, clauses: list[dict[str, Any]]) -> str:
    canonical = json.dumps({"key": key, "version": version,
                            "clauses": [[c["id"], c["title"], c["kind"], c["text"], c.get("when")] for c in clauses]},
                           ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return sha256_hex(canonical)


def clean_variables(template: Template, raw: dict[str, Any]) -> dict[str, Any]:
    """Validate supplied values (drafts may be incomplete; unknown names and bad values are refused)."""
    problems: list[dict[str, str]] = []
    clean: dict[str, Any] = {}
    for name, value in raw.items():
        var = template.var(name)
        if var is None:
            problems.append({"field": f"variables.{name}", "message": "is not a field of this template"})
            continue
        if value is None or value == "":
            continue
        try:
            clean[name] = var.clean(value)
        except ValueError as exc:
            problems.append({"field": f"variables.{name}", "message": f"{var.label} {exc}"})
    if problems:
        raise Invalid("Some fields need attention.", details={"fields": problems})
    refuse_aadhaar(*clean.values())
    for check in template.checks:
        message = check(clean)
        if message:
            raise Invalid(message, details={"fields": [{"field": "variables", "message": message}]})
    return clean


def missing_variables(template: Template, values: dict[str, Any], clauses: list[dict[str, Any]]) -> list[str]:
    used = {n for c in clauses if _included(c, values) for n in PLACEHOLDER.findall(c["text"])}
    derived = _derive(template, values)
    return [v.label for v in template.variables
            if v.required and v.name not in values and (v.name in used or not used.isdisjoint(_feeds(template, v.name, derived)))]


def _feeds(template: Template, name: str, derived: dict[str, str]) -> set[str]:
    return set(DERIVED_INPUTS.get(template.key, {}).get(name, ()))


def _included(clause: dict[str, Any], values: dict[str, Any]) -> bool:
    return not clause.get("when") or bool(values.get(clause["when"]))


def _derive(template: Template, values: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for fn in template.derived:
        out.update(fn(values))
    return out


def render(template: Template, clauses: list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    """Deterministic substitution. Unfilled slots render as a visible marker (and block finalisation)."""
    shown = {name: var.render(values[name]) for name in values if (var := template.var(name))}
    shown.update(_derive(template, values))

    def slot(m: re.Match[str]) -> str:
        name = m.group(1)
        if name in shown:
            return shown[name]
        var = template.var(name)
        return f"[{var.label if var else name} — to be completed]"

    out = []
    for clause in clauses:
        if not _included(clause, values):
            continue
        text = clause["text"] if clause["kind"] in ("custom", "additional") else PLACEHOLDER.sub(slot, clause["text"])
        out.append({"id": clause["id"], "title": clause["title"], "text": text, "kind": clause["kind"]})
    return out


def rendered_sha256(rendered: list[dict[str, Any]]) -> str:
    return sha256_hex(json.dumps([[c["id"], c["title"], c["text"]] for c in rendered], ensure_ascii=False,
                                 separators=(",", ":")))


# =========================================================================================================
# Shipped catalogue (version 1). NOT reviewed by counsel — see REVIEW_BANNER.
# =========================================================================================================
_EMPLOYER = Var("employer_name", "text", "Employer's legal name", max_len=200)
_ADDRESS = Var("employer_address", "text", "Employer's address", max_len=300)
_EMPLOYEE = Var("employee_name", "person_name", "Employee's full name")
_DESIGNATION = Var("designation", "text", "Designation", max_len=120)
_LOCATION = Var("work_location", "text", "Place of work", max_len=160)
_JOINING = Var("joining_date", "date", "Date of joining")
_CTC = Var("ctc_annual_minor", "money", "Annual CTC (paise)", min=1)
_PROBATION = Var("probation_months", "integer", "Probation (months)", required=False, min=0, max=12)
_NOTICE = Var("notice_period_days", "integer", "Notice period (days)", min=0, max=1095)
_CITY = Var("jurisdiction_city", "text", "City whose courts have jurisdiction", max_len=80)

_SIGNATURE = Clause("signature", "Signature",
                    "This document is signed electronically. The completion certificate issued with the signed copy records "
                    "the signature, its date and time, and the SHA-256 fingerprint of this document.")
_FREEDOM = ("This {doc} does not tie the {who} to the Company for any fixed or minimum length of time. The {who} is free to "
            "resign at any time by giving the agreed notice, and resignation does not by itself make any sum payable to "
            "the Company.")
_LAW = Clause("governing_law", "Governing law",
              "This document is governed by the laws of India. The courts at {{jurisdiction_city}} have jurisdiction, "
              "subject to any forum that the law makes mandatory.")


def _ctc(values: dict[str, Any]) -> dict[str, str]:
    minor = values.get("ctc_annual_minor")
    return {"ctc_annual": money_text(minor)} if isinstance(minor, int) else {}


def _advance(values: dict[str, Any]) -> dict[str, str]:
    amount, n = values.get("advance_amount_minor"), values.get("instalments")
    out: dict[str, str] = {}
    if isinstance(amount, int):
        out["advance_amount"] = money_text(amount)
    if isinstance(amount, int) and isinstance(n, int) and n >= 1:
        parts = allocate(amount, [1] * n)
        if n == 1:
            out["instalment_plan"] = f"one instalment of {format_inr(parts[0])}"
        elif len(set(parts)) == 1:
            out["instalment_plan"] = f"{n} equal monthly instalments of {format_inr(parts[0])} each"
        else:
            out["instalment_plan"] = (f"{n} monthly instalments: {n - 1} of {format_inr(parts[0])} and a final "
                                      f"instalment of {format_inr(parts[-1])}") if len(set(parts[:-1])) == 1 else (
                f"{n} monthly instalments of " + ", ".join(format_inr(p) for p in parts))
    return out


def _recovery(values: dict[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for src, dst in (("documented_amount_minor", "documented_amount"), ("recovery_cap_minor", "recovery_cap")):
        if isinstance(values.get(src), int):
            out[dst] = money_text(values[src])
    return out


def _ends_after_start(values: dict[str, Any]) -> str | None:
    start, end = values.get("joining_date"), values.get("end_date")
    return "The end date must be after the date of joining." if start and end and end <= start else None


# variable -> derived placeholders it feeds (so "missing" is reported against the real input)
DERIVED_INPUTS: dict[str, dict[str, tuple[str, ...]]] = {
    "offer_letter": {"ctc_annual_minor": ("ctc_annual",)},
    "employment_contract_permanent": {"ctc_annual_minor": ("ctc_annual",)},
    "employment_contract_fixed_term": {"ctc_annual_minor": ("ctc_annual",)},
    "salary_advance_addendum": {"advance_amount_minor": ("advance_amount", "instalment_plan"), "instalments": ("instalment_plan",)},
    "cost_recovery_agreement": {"documented_amount_minor": ("documented_amount",), "recovery_cap_minor": ("recovery_cap",)},
}

_OFFER = Template(
    "offer_letter", 1, "offer_letter", "Offer letter", "Offer of employment with CTC, probation and notice.",
    "candidate_name",
    (_EMPLOYER, Var("candidate_name", "person_name", "Candidate's full name"), _DESIGNATION, _LOCATION, _JOINING, _CTC,
     _PROBATION, _NOTICE, Var("offer_valid_until", "date", "Offer valid until")),
    (
        Clause("offer", "Offer", "{{employer_name}} (the Company) is pleased to offer {{candidate_name}} the position of "
               "{{designation}}, based at {{work_location}}, with a proposed date of joining of {{joining_date}}."),
        Clause("compensation", "Compensation", "The annual cost to company (CTC) for this position is {{ctc_annual}}. The "
               "detailed salary structure, including statutory contributions and deductions required by law, will be set "
               "out in the employment agreement and in each monthly payslip."),
        Clause("probation", "Probation", "The first {{probation_months}} months of employment are a probation period. The "
               "Company will confirm the appointment in writing when probation is completed satisfactorily.",
               when="probation_months"),
        Clause("notice", "Notice", "After joining, either party may end the employment by giving {{notice_period_days}} "
               "days' written notice, as set out in the employment agreement."),
        Clause("freedom", "Freedom to leave", _FREEDOM.format(doc="offer", who="candidate")),
        Clause("documents", "Joining formalities", "On or before joining, the candidate will be asked to show original "
               "educational and identity documents so that copies can be verified. The originals stay with the candidate."),
        Clause("conditions", "Conditions", "This offer is conditional on satisfactory verification of the information the "
               "candidate has provided and on the candidate being legally entitled to work in India."),
        Clause("validity", "Validity", "This offer remains open for acceptance until {{offer_valid_until}}."),
        Clause("acceptance", "Acceptance", "By signing this letter electronically, the candidate accepts the offer on the "
               "terms above. A detailed employment agreement consistent with this letter will be issued on joining."),
    ), derived=(_ctc,))

_COMMON_EMPLOYMENT = (
    Clause("compensation", "Compensation", "The Employee's annual cost to company (CTC) is {{ctc_annual}}, paid in monthly "
           "instalments after the deductions required by law, including income tax deducted at source and statutory "
           "social-security contributions as applicable. A component-wise salary structure is provided separately and "
           "forms part of this Agreement."),
    Clause("probation", "Probation", "The first {{probation_months}} months of employment are a probation period. The "
           "Company will confirm the appointment in writing when probation is completed satisfactorily.",
           when="probation_months"),
    Clause("duties", "Duties and exclusivity during employment", "The Employee will perform the duties of the role diligently "
           "and follow the Company's lawful policies. During the term of employment, the Employee will not, without the "
           "Company's written consent, work for or hold an interest in any business that competes with the Company. This "
           "restriction applies only while the Employee is employed by the Company and ends when the employment ends."),
    Clause("confidentiality", "Confidentiality", "During employment and at all times afterwards, the Employee will keep the "
           "Company's confidential information secret, will use it only for the Company's business, and will not disclose "
           "it to anyone outside the Company except as required by law. Confidential information means non-public "
           "business, technical, financial, customer and personnel information that the Employee learns because of the "
           "employment. Nothing in this clause limits the Employee's freedom to use general skills and knowledge in any "
           "later work."),
    Clause("ip", "Intellectual property", "Work products created by the Employee in the course of employment belong to the "
           "Company to the extent permitted by law, and the Employee will sign documents reasonably needed to record that "
           "ownership."),
    Clause("benefits", "Leave and benefits", "The Employee is entitled to leave, holidays and statutory benefits in "
           "accordance with the Company's policies and the laws that apply to the establishment. Where a policy and the "
           "law differ, the law prevails."),
    Clause("notice", "Notice", "Either party may end the employment by giving the other {{notice_period_days}} days' written "
           "notice. The Company may pay salary in lieu of notice. If the Employee leaves without serving the full notice "
           "period, the Company may recover salary for the unserved part of the notice period, and nothing more, from the "
           "final settlement."),
    Clause("freedom", "Freedom to resign", _FREEDOM.format(doc="Agreement", who="Employee")),
    Clause("settlement", "Final settlement", "When the employment ends, the Company will pay all earned salary and other "
           "amounts due to the Employee, and will issue a relieving letter and service certificate, within the time "
           "required by law."),
    Clause("property", "Company property", "On leaving, the Employee will return all Company property, documents and data in "
           "the Employee's possession."),
    Clause("misconduct", "Termination for cause", "The Company may end the employment without notice for serious misconduct "
           "established after a fair inquiry, in line with applicable law and the Company's standing orders or policies."),
    Clause("data", "Personal data", "The Company processes the Employee's personal data only for employment, payroll and "
           "legal compliance purposes, and protects it in accordance with applicable data-protection law."),
    _LAW,
    Clause("entire", "Entire agreement and changes", "This Agreement, together with the offer letter and the salary "
           "structure, is the whole agreement between the parties about the employment. Any change must be agreed in "
           "writing by both parties."),
    _SIGNATURE,
)
_PARTIES = Clause("parties", "Parties", "This Employment Agreement is made between {{employer_name}}, having its office at "
                  "{{employer_address}} (the Company), and {{employee_name}} (the Employee).")
_EMP_VARS = (_EMPLOYER, _ADDRESS, _EMPLOYEE, _DESIGNATION, _LOCATION, _JOINING, _CTC, _PROBATION, _NOTICE, _CITY)

_PERMANENT = Template(
    "employment_contract_permanent", 1, "employment", "Employment agreement — permanent",
    "Permanent employment with in-employment exclusivity, confidentiality and ordinary notice. No bond.",
    "employee_name", _EMP_VARS,
    (_PARTIES,
     Clause("appointment", "Appointment", "The Company appoints the Employee as {{designation}} with effect from "
            "{{joining_date}}. The Employee's normal place of work is {{work_location}}. The employment is permanent and "
            "may be ended by either party under the Notice clause."),
     *_COMMON_EMPLOYMENT), derived=(_ctc,))

_FIXED = Template(
    "employment_contract_fixed_term", 1, "fixed_term", "Employment agreement — fixed term",
    "Fixed-term employment with parity of conditions; either party may end it earlier by notice.",
    "employee_name", (*_EMP_VARS, Var("end_date", "date", "Last day of the fixed term")),
    (_PARTIES,
     Clause("appointment", "Appointment and term", "The Company engages the Employee as {{designation}} for a fixed term that "
            "begins on {{joining_date}} and ends on {{end_date}}, when the employment ends automatically unless both "
            "parties agree in writing to renew it. The Employee's normal place of work is {{work_location}}. Either party "
            "may end the employment earlier under the Notice clause."),
     Clause("parity", "Parity of conditions", "The Employee receives the same working hours, wages, allowances and other "
            "benefits as a permanent employee doing equivalent work, and statutory benefits in proportion to the period of "
            "service, as required by law."),
     *_COMMON_EMPLOYMENT), derived=(_ctc,), checks=(_ends_after_start,))

_ADVANCE = Template(
    "salary_advance_addendum", 1, "salary_advance", "Salary advance acknowledgement addendum",
    "Employer-funded, interest-free salary advance repaid by payroll deduction. Not a loan product.",
    "employee_name",
    (_EMPLOYER, _EMPLOYEE, Var("advance_amount_minor", "money", "Advance amount (paise)", min=1),
     Var("disbursement_date", "date", "Date the advance is paid"),
     Var("instalments", "integer", "Number of monthly instalments", min=1, max=12),
     Var("first_deduction_month", "month", "Month of the first deduction")),
    (
        Clause("parties", "Parties", "This Addendum is made between {{employer_name}} (the Company) and {{employee_name}} "
               "(the Employee) and forms part of the Employee's terms of employment."),
        Clause("advance", "The Advance", "At the Employee's request, the Company will give the Employee a salary advance of "
               "{{advance_amount}} on or about {{disbursement_date}} (the Advance), from the Company's own funds."),
        Clause("nature", "Nature of the Advance", "The Advance is an advance of salary by the employer. It is not a loan or "
               "a credit facility, and the Company does not lend money. The Advance is interest-free: no interest, fee or "
               "charge of any kind is or will be payable on it."),
        Clause("repayment", "Recovery through payroll", "The Advance will be recovered through payroll in "
               "{{instalment_plan}}, beginning with the salary for {{first_deduction_month}}. Each deduction is shown on "
               "the payslip. No deduction will take the Employee's pay below any floor that the law sets; an amount that "
               "cannot be deducted in a month is carried forward to the next month with nothing added."),
        Clause("early_end", "If employment ends first", "If the employment ends before the Advance has been fully recovered, "
               "the outstanding balance of the Advance may be deducted from the final settlement to the extent the law "
               "permits. Only the amount actually advanced and not yet recovered can be claimed."),
        Clause("third_party_credit", "Credit from third parties", "Borrowing of any other kind, including credit that carries "
               "a cost, can only be arranged separately with a bank or a lender regulated by the Reserve Bank of India. It "
               "forms no part of this Addendum and the Company is not a party to it."),
        Clause("tax", "Tax", "If the law treats any part of this arrangement as a taxable benefit, the Company will apply the "
               "tax treatment that the law requires and show it on the payslip and annual tax statement."),
        Clause("acknowledgement", "Acknowledgement", "By signing electronically, the Employee acknowledges the terms of the "
               "Advance and authorises the payroll deductions described above."),
    ), derived=(_advance,))

_RECOVERY = Template(
    "cost_recovery_agreement", 1, "cost_recovery", "Cost-recovery agreement",
    "Recovery of the unamortised balance of an actual, documented relocation or third-party training cost only.",
    "employee_name",
    (_EMPLOYER, _EMPLOYEE,
     Var("cost_category", "choice", "Cost category", choices=(("relocation", "relocation"),
                                                              ("third_party_training", "third-party training"))),
     Var("cost_description", "text", "What was paid for", max_len=200),
     Var("documented_amount_minor", "money", "Documented amount paid (paise)", min=1),
     Var("supporting_document_ref", "doc_ref", "Supporting-document reference"),
     Var("recovery_cap_minor", "money", "Maximum recoverable amount (paise)", min=1),
     Var("amortisation_months", "integer", "Amortisation period (months)", min=1, max=36),
     Var("disbursement_date", "date", "Date the cost was paid")),
    (
        Clause("parties", "Parties", "This Agreement is made between {{employer_name}} (the Company) and {{employee_name}} "
               "(the Employee)."),
        Clause("cost", "The documented cost", "On or about {{disbursement_date}} the Company met the following "
               "{{cost_category}} cost for the Employee: {{cost_description}}. The actual amount is {{documented_amount}}, "
               "as evidenced by {{supporting_document_ref}} (the Documented Cost). A copy of the supporting document is "
               "available to the Employee on request."),
        Clause("recovery", "Recovery on resignation", "If the Employee resigns within {{amortisation_months}} months of "
               "{{disbursement_date}}, the Employee shall reimburse the unamortised balance of the actual, documented cost "
               "described above, amounting to not more than {{recovery_cap}}. The recoverable balance reduces in equal "
               "monthly proportions over {{amortisation_months}} months, so that nothing is recoverable after that period. "
               "This clause is subject to the notice provisions of the Employee's terms of employment."),
        Clause("limits", "Limits", "The Employee never owes more than the unamortised balance of the Documented Cost. No "
               "interest, penalty or other charge is added. Nothing is recoverable if the Company ends the employment for "
               "a reason other than the Employee's misconduct."),
        Clause("freedom", "No obligation to stay", "This Agreement does not oblige the Employee to remain in employment for "
               "any length of time. It only allocates a documented cost fairly if the Employee chooses to resign soon "
               "after the Company has met it."),
        Clause("method", "Method of recovery", "Any amount recoverable under this Agreement may be deducted from the final "
               "settlement to the extent the law permits, and the Company will give the Employee a written statement "
               "showing how it was calculated."),
        _SIGNATURE,
    ), derived=(_recovery,))

_NDA = Template(
    "nda", 1, "nda", "Non-disclosure agreement", "One-way confidentiality agreement. Contains no restraint on work.",
    "recipient_name",
    (_EMPLOYER, Var("recipient_name", "person_name", "Recipient's full name"),
     Var("purpose", "text", "Purpose of disclosure", max_len=240), Var("effective_date", "date", "Effective date"),
     Var("confidentiality_years", "integer", "Years of confidentiality after last disclosure", min=1, max=10), _CITY),
    (
        Clause("parties", "Parties", "This Non-Disclosure Agreement is made on {{effective_date}} between {{employer_name}} "
               "(the Company) and {{recipient_name}} (the Recipient)."),
        Clause("purpose", "Purpose", "The Company will share confidential information with the Recipient for this purpose: "
               "{{purpose}} (the Purpose)."),
        Clause("definition", "Confidential information", "Confidential information means non-public business, technical, "
               "financial, customer and personnel information disclosed by the Company, in any form. It does not include "
               "information that is or becomes public without breach of this Agreement, that the Recipient already lawfully "
               "knew, that the Recipient independently develops, or that the Recipient lawfully receives from someone else."),
        Clause("obligations", "Obligations", "The Recipient will keep the confidential information secret, use it only for "
               "the Purpose, protect it with reasonable care, and share it only with people who need it for the Purpose "
               "and are bound by equivalent duties."),
        Clause("duration", "Duration", "These obligations apply from the date of this Agreement and continue for "
               "{{confidentiality_years}} years after the Recipient last receives confidential information."),
        Clause("legal_disclosure", "Disclosure required by law", "The Recipient may disclose confidential information when "
               "the law, a court or a regulator requires it."),
        Clause("return", "Return of information", "On request, the Recipient will hand back or delete confidential "
               "information and any copies, except copies the law requires the Recipient to preserve."),
        Clause("no_restraint", "No restraint on work", "This Agreement protects confidential information only. It places no "
               "limit on whom the Recipient may work for or what business the Recipient may carry on."),
        Clause("remedies", "Remedies", "The Company may seek any remedy the law provides for a breach of this Agreement."),
        _LAW, _SIGNATURE,
    ))

CATALOG: dict[str, dict[int, Template]] = {}
for _t in (_OFFER, _PERMANENT, _FIXED, _ADVANCE, _RECOVERY, _NDA):
    CATALOG.setdefault(_t.key, {})[_t.version] = _t

# Legacy category names used by the first version of the API -> current template keys.
CATEGORY_DEFAULT_TEMPLATE = {"offer_letter": "offer_letter", "employment": "employment_contract_permanent",
                             "fixed_term": "employment_contract_fixed_term", "nda": "nda",
                             "salary_advance": "salary_advance_addendum", "advance_recovery": "salary_advance_addendum",
                             "cost_recovery": "cost_recovery_agreement"}


def system_template(key: str, version: int | None = None) -> Template | None:
    versions = CATALOG.get(key)
    if not versions:
        return None
    return versions.get(version if version is not None else max(versions))
