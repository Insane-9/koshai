"""Imported for side effects at startup: registers payroll's approval handlers
(``employee_bank_change``, ``payroll_run``, ``fnf_settlement``)."""

from koshai.modules.payroll import employees, fnf, runs  # noqa: F401
