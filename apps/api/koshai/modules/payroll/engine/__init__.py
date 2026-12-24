"""The statutory engine. Everything in this package is a pure function of its inputs and a
:class:`RuleSet`; nothing here reads a database, a clock or a constant rate.

    result = compute_payslip(PayslipInput(...), rules)      # dict: lines, totals, trace, citations
    model  = model_ctc(CtcProposal(...), rules)             # hiring simulator / CTC modeller
"""

from koshai.modules.payroll.engine.base import (
    Component,
    ComputationBlocked,
    RuleSet,
    RuleView,
    Segment,
    StructureLine,
    Trace,
)
from koshai.modules.payroll.engine.ctc import CtcProposal, ProposedLine, model_ctc
from koshai.modules.payroll.engine.payslip import (
    AdjustmentLine,
    ArrearMonth,
    CarryForward,
    EmployeeFacts,
    OneTime,
    PayslipInput,
    TaxContext,
    compute_payslip,
)

__all__ = [
    "AdjustmentLine", "ArrearMonth", "CarryForward", "Component", "ComputationBlocked", "CtcProposal",
    "EmployeeFacts", "OneTime", "PayslipInput", "ProposedLine", "RuleSet", "RuleView", "Segment",
    "StructureLine", "TaxContext", "Trace", "compute_payslip", "model_ctc",
]
