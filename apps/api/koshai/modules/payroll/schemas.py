"""Request bodies. Strict: unknown fields are rejected, so nobody can smuggle in a column
(mass assignment) or an identifier we refuse to hold (there is no Aadhaar field, by design)."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Note = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=1000)]
State = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z]{2}$"), AfterValidator(str.upper)]
EmployeeCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_./-]{0,31}$")]
ComponentCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z][A-Za-z0-9_]{1,31}$"),
                         AfterValidator(str.upper)]
Pan = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z]{5}[0-9]{4}[A-Za-z]$"), AfterValidator(str.upper)]
Uan = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{12}$")]
BankAccount = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9A-Za-z]{6,20}$")]
Ifsc = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z]{4}0[A-Za-z0-9]{6}$"), AfterValidator(str.upper)]
TaxOption = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Za-z][A-Za-z0-9_]{1,20}$"), AfterValidator(str.lower)]
Money = Annotated[int, Field(ge=0, le=9_000_000_000_000)]
EmploymentType = Literal["permanent", "fixed_term", "contract", "intern"]
ExitReason = Literal["resignation", "termination", "retirement", "death", "disablement", "contract_end"]
Days = Annotated[Decimal, Field(ge=0, le=366, max_digits=5, decimal_places=2)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ComponentIn(Strict):
    code: ComponentCode
    name: Short
    kind: Literal["earning", "deduction"] = "earning"
    is_wage: bool = False
    counts_in_remuneration: bool = True
    taxable: bool = True
    prorated: bool = True
    recurring: bool = True
    cap_priority: int = Field(default=100, ge=1, le=100_000)
    ledger_account: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] | None = None

    @model_validator(mode="after")
    def _shape(self) -> ComponentIn:
        if self.kind == "deduction" and (self.is_wage or self.recurring):
            raise ValueError("a deduction component cannot be a wage component or recurring")
        return self


class ComponentPatch(Strict):
    name: Short | None = None
    is_wage: bool | None = None
    counts_in_remuneration: bool | None = None
    taxable: bool | None = None
    prorated: bool | None = None
    cap_priority: int | None = Field(default=None, ge=1, le=100_000)
    ledger_account: Annotated[str, StringConstraints(strip_whitespace=True, max_length=60)] | None = None
    active: bool | None = None


class EmployeeIn(Strict):
    employee_code: EmployeeCode
    full_name: Name
    entity_id: uuid.UUID | None = None
    work_email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")] | None = None
    user_id: uuid.UUID | None = None
    gender: Literal["female", "male", "other"] | None = None
    designation: Short | None = None
    cost_center_id: uuid.UUID | None = None
    employment_type: EmploymentType
    joining_date: date
    contract_end_date: date | None = None
    work_state: State
    pf_applicable: bool = True
    pf_wage_basis: Literal["statutory_ceiling", "actual"] = "statutory_ceiling"
    eps_member: bool = True
    vpf_rate_bps: int = Field(default=0, ge=0, le=10_000)
    vpf_fixed_minor: Money = 0
    esi_applicable: bool = True
    pt_applicable: bool = True
    lwf_applicable: bool = True
    pan: Pan | None = None
    uan: Uan | None = None

    @model_validator(mode="after")
    def _consistent(self) -> EmployeeIn:
        if self.contract_end_date and self.contract_end_date < self.joining_date:
            raise ValueError("contract end date is before the joining date")
        if self.employment_type == "fixed_term" and self.contract_end_date is None:
            raise ValueError("a fixed-term employee needs a contract end date")
        if self.vpf_rate_bps and self.vpf_fixed_minor:
            raise ValueError("choose a voluntary PF rate or a fixed amount, not both")
        return self


class EmployeePatch(Strict):
    full_name: Name | None = None
    work_email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+$")] | None = None
    user_id: uuid.UUID | None = None
    gender: Literal["female", "male", "other"] | None = None
    designation: Short | None = None
    cost_center_id: uuid.UUID | None = None
    employment_type: EmploymentType | None = None
    contract_end_date: date | None = None
    exit_date: date | None = None
    exit_reason: ExitReason | None = None
    pf_applicable: bool | None = None
    pf_wage_basis: Literal["statutory_ceiling", "actual"] | None = None
    eps_member: bool | None = None
    vpf_rate_bps: int | None = Field(default=None, ge=0, le=10_000)
    vpf_fixed_minor: Money | None = None
    esi_applicable: bool | None = None
    pt_applicable: bool | None = None
    lwf_applicable: bool | None = None
    pan: Pan | None = None
    uan: Uan | None = None


class BankChangeIn(Strict):
    account_number: BankAccount
    ifsc: Ifsc
    bank_name: Short | None = None
    reason: Note | None = None


class LocationIn(Strict):
    state_code: State
    effective_from: date
    note: Note | None = None


class TaxElectionIn(Strict):
    on: date = Field(description="Any day of the tax year the election is for")
    option: TaxOption
    declared_deductions_minor: Money = 0
    previous_employer_income_minor: Money = 0
    previous_employer_tds_minor: Money = 0


class SalaryLineIn(Strict):
    component_code: ComponentCode
    monthly_minor: Money


class SalaryIn(Strict):
    effective_from: date
    lines: list[SalaryLineIn] = Field(min_length=1, max_length=40)
    annual_ctc_minor: Money = 0
    reason: Note | None = None

    @field_validator("lines")
    @classmethod
    def _unique(cls, lines: list[SalaryLineIn]) -> list[SalaryLineIn]:
        codes = [x.component_code for x in lines]
        if len(set(codes)) != len(codes):
            raise ValueError("a component may appear only once in a salary structure")
        return lines


class ProposedLineIn(Strict):
    code: ComponentCode
    label: Short | None = None
    monthly_minor: Money
    is_wage: bool | None = None
    counts_in_remuneration: bool | None = None
    taxable: bool | None = None


class CtcModelIn(Strict):
    lines: list[ProposedLineIn] = Field(min_length=1, max_length=40)
    on: date | None = None
    compare_on: date | None = None
    state: State
    employment_type: EmploymentType = "permanent"
    gender: Literal["female", "male", "other"] | None = None
    pf_applicable: bool = True
    pf_wage_basis: Literal["statutory_ceiling", "actual"] = "statutory_ceiling"
    eps_member: bool = True
    vpf_rate_bps: int = Field(default=0, ge=0, le=10_000)
    esi_applicable: bool = True
    pt_applicable: bool = True
    lwf_applicable: bool = True
    tax_option: TaxOption | None = None
    declared_deductions_minor: Money = 0


class RunIn(Strict):
    period: date = Field(description="Any day of the pay month")
    entity_id: uuid.UUID | None = None
    kind: Literal["regular", "off_cycle"] = "regular"
    pay_date: date | None = None
    title: Short | None = None


class OneTimeIn(Strict):
    component_code: ComponentCode
    amount_minor: Annotated[int, Field(gt=0, le=9_000_000_000_000)]
    note: Note | None = None


class RunInputIn(Strict):
    employee_id: uuid.UUID
    lop_days: Days = Decimal(0)
    overtime_hours: Annotated[Decimal, Field(ge=0, le=744, max_digits=6, decimal_places=2)] = Decimal(0)
    one_time: list[OneTimeIn] = Field(default_factory=list, max_length=40)


class RunInputsIn(Strict):
    items: list[RunInputIn] = Field(min_length=1, max_length=2000)


class PayIn(Strict):
    paid_on: date | None = None
    bank_account: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)] = "bank_primary"


class CancelIn(Strict):
    reason: Reason


class FnfIn(Strict):
    employee_id: uuid.UUID
    last_working_day: date
    exit_reason: ExitReason
    lop_days: Days = Decimal(0)
    leave_encashment_days: Days = Decimal(0)
    leave_exempt_minor: Money = 0
    notice_pay_days: Days = Decimal(0)
    notice_recovery_days: Days = Decimal(0)
    gratuity_forfeited: bool = False
    forfeiture_reason: Note | None = None
    one_time: list[OneTimeIn] = Field(default_factory=list, max_length=40)

    @model_validator(mode="after")
    def _consistent(self) -> FnfIn:
        if self.notice_pay_days and self.notice_recovery_days:
            raise ValueError("notice is either paid in lieu or recovered, not both")
        if self.gratuity_forfeited and not self.forfeiture_reason:
            raise ValueError("say why gratuity is being forfeited")
        return self


class HoldIn(Strict):
    reason: Reason


class AttestIn(Strict):
    status: Literal["confirmed", "disputed"]
    reviewer_name: Name
    reviewer_membership_no: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None
    note: Note | None = None


class SettingsIn(Strict):
    leave_encashment_divisor_days: int = Field(ge=1, le=31)
    notice_pay_divisor_days: int = Field(ge=1, le=31)
    notice_pay_basis: Literal["gross", "wage"]
