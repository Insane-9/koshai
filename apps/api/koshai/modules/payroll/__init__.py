"""Payroll: employees, pay structures, the effective-dated statutory engine, runs, payslips,
gratuity and full-and-final settlement.

Layout
  engine/        pure functions: inputs + rule set -> result + trace. No I/O, no statutory constants.
  rules.py       loads effective-dated rules (koshai.core.statutory) into the engine's RuleSet.
  adjustments.py extension point for other modules (salary advances, expense claims).
  employees.py, structures.py, runs.py, payslips.py, fnf.py, compliance.py   services
  router.py      HTTP surface;  hooks.py  approval handlers.
"""
