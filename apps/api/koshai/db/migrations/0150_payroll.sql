-- =============================================================================
-- 0150 · Payroll: employees, pay structures, runs, payslips, full-and-final
-- -----------------------------------------------------------------------------
-- * No statutory number lives here or in code: rates, ceilings and slabs are rows
--   of statutory_rules (see db/seeds/statutory/payroll.json).
-- * PAN, UAN, bank account and IFSC are stored only as tenant-encrypted bytea
--   (*_enc) plus a last-4 hint for masking. Aadhaar numbers are never stored.
-- * The payroll lock is a storage rule: while a run (or settlement) that includes
--   an employee is between submission and payout, that employee's bank details
--   and salary cannot change — whatever the API does.
-- * Finalised payslips are immutable; arrears reference them, never rewrite them.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Workspace payroll conventions (company policy, not statute)
-- ---------------------------------------------------------------------------
CREATE TABLE payroll_settings (
  org_id                          uuid PRIMARY KEY REFERENCES organizations(id),
  leave_encashment_divisor_days   smallint NOT NULL DEFAULT 30 CHECK (leave_encashment_divisor_days BETWEEN 1 AND 31),
  notice_pay_divisor_days         smallint NOT NULL DEFAULT 30 CHECK (notice_pay_divisor_days BETWEEN 1 AND 31),
  notice_pay_basis                text NOT NULL DEFAULT 'gross' CHECK (notice_pay_basis IN ('gross', 'wage')),
  updated_by                      uuid REFERENCES users(id),
  updated_at                      timestamptz NOT NULL DEFAULT now()
);
SELECT app.enable_tenant_rls('public.payroll_settings');

-- ---------------------------------------------------------------------------
-- Pay components
-- ---------------------------------------------------------------------------
CREATE TABLE pay_components (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  code          text NOT NULL CHECK (code ~ '^[A-Z][A-Z0-9_]{1,31}$'),
  name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  kind          text NOT NULL CHECK (kind IN ('earning', 'deduction')),
  is_wage       boolean NOT NULL DEFAULT false,   -- part of "wages" for statutory purposes (basic, DA, retaining)
  counts_in_remuneration boolean NOT NULL DEFAULT true,  -- counted in "all remuneration" for the 50% test
  taxable       boolean NOT NULL DEFAULT true,
  prorated      boolean NOT NULL DEFAULT true,
  recurring     boolean NOT NULL DEFAULT true,
  cap_priority  integer NOT NULL DEFAULT 100 CHECK (cap_priority BETWEEN 1 AND 100000),
  ledger_account text,                             -- system_key or code; NULL = salaries expense
  is_system     boolean NOT NULL DEFAULT false,
  active        boolean NOT NULL DEFAULT true,
  created_by    uuid REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, code),
  CHECK (kind = 'earning' OR NOT is_wage)
);
CREATE TRIGGER pay_components_touch BEFORE UPDATE ON pay_components FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.pay_components');

-- ---------------------------------------------------------------------------
-- Employees
-- ---------------------------------------------------------------------------
CREATE TABLE employees (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  entity_id        uuid NOT NULL,
  employee_code    text NOT NULL CHECK (employee_code ~ '^[A-Za-z0-9][A-Za-z0-9_./-]{0,31}$'),
  full_name        text NOT NULL CHECK (length(full_name) BETWEEN 1 AND 200),
  work_email       text,
  user_id          uuid REFERENCES users(id),      -- linked workspace member (self-service payslips)
  gender           text CHECK (gender IS NULL OR gender IN ('female', 'male', 'other')),
  designation      text,
  cost_center_id   uuid,
  employment_type  text NOT NULL CHECK (employment_type IN ('permanent', 'fixed_term', 'contract', 'intern')),
  joining_date     date NOT NULL,
  contract_end_date date,
  exit_date        date,                            -- last working day
  exit_reason      text CHECK (exit_reason IS NULL OR exit_reason IN
                     ('resignation', 'termination', 'retirement', 'death', 'disablement', 'contract_end')),
  work_state       text NOT NULL CHECK (work_state ~ '^[A-Z]{2}$'),   -- current state; history in employee_locations
  pf_applicable    boolean NOT NULL DEFAULT true,
  pf_wage_basis    text NOT NULL DEFAULT 'statutory_ceiling' CHECK (pf_wage_basis IN ('statutory_ceiling', 'actual')),
  eps_member       boolean NOT NULL DEFAULT true,
  vpf_rate_bps     integer NOT NULL DEFAULT 0 CHECK (vpf_rate_bps BETWEEN 0 AND 10000),
  vpf_fixed_minor  bigint NOT NULL DEFAULT 0 CHECK (vpf_fixed_minor >= 0),
  esi_applicable   boolean NOT NULL DEFAULT true,
  pt_applicable    boolean NOT NULL DEFAULT true,
  lwf_applicable   boolean NOT NULL DEFAULT true,
  -- Sensitive identifiers: ciphertext only (AES-256-GCM under the tenant DEK).
  pan_enc          bytea,
  pan_last4        text,
  uan_enc          bytea,
  uan_last4        text,
  bank_account_enc bytea,
  bank_account_last4 text,
  bank_account_bidx bytea,                          -- blind index: duplicate-account detection
  bank_ifsc_enc    bytea,
  bank_ifsc_last4  text,
  bank_name        text,
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'exited')),
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, employee_code),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  CHECK (exit_date IS NULL OR exit_date >= joining_date),
  CHECK (contract_end_date IS NULL OR contract_end_date >= joining_date),
  CHECK ((exit_date IS NULL) = (exit_reason IS NULL)),
  CHECK (vpf_rate_bps = 0 OR vpf_fixed_minor = 0)
);
CREATE UNIQUE INDEX employees_user ON employees (org_id, user_id) WHERE user_id IS NOT NULL;
CREATE INDEX employees_entity ON employees (org_id, entity_id, status);
CREATE INDEX employees_bank_bidx ON employees (org_id, bank_account_bidx) WHERE bank_account_bidx IS NOT NULL;
CREATE TRIGGER employees_touch BEFORE UPDATE ON employees FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.employees');

-- Effective-dated work location (drives professional tax and labour welfare fund jurisdiction).
CREATE TABLE employee_locations (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  employee_id    uuid NOT NULL,
  state_code     text NOT NULL CHECK (state_code ~ '^[A-Z]{2}$'),
  effective_from date NOT NULL,
  note           text CHECK (note IS NULL OR length(note) <= 500),
  created_by     uuid REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, employee_id, effective_from),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id)
);
SELECT app.enable_tenant_rls('public.employee_locations');

-- Tax-regime election, one per tax year (the year is the effective range of the slab rule).
CREATE TABLE employee_tax_elections (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  employee_id      uuid NOT NULL,
  tax_year_start   date NOT NULL,
  option           text NOT NULL CHECK (option ~ '^[a-z][a-z0-9_]{1,20}$'),
  declared_deductions_minor        bigint NOT NULL DEFAULT 0 CHECK (declared_deductions_minor >= 0),
  previous_employer_income_minor   bigint NOT NULL DEFAULT 0 CHECK (previous_employer_income_minor >= 0),
  previous_employer_tds_minor      bigint NOT NULL DEFAULT 0 CHECK (previous_employer_tds_minor >= 0),
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, employee_id, tax_year_start),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id)
);
CREATE TRIGGER employee_tax_elections_touch BEFORE UPDATE ON employee_tax_elections
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.employee_tax_elections');

-- Bank-detail change requests (maker-checker). New details are held encrypted until approved.
CREATE TABLE employee_bank_changes (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  employee_id        uuid NOT NULL,
  bank_account_enc   bytea NOT NULL,
  bank_account_last4 text NOT NULL,
  bank_account_bidx  bytea NOT NULL,
  bank_ifsc_enc      bytea NOT NULL,
  bank_ifsc_last4    text NOT NULL,
  bank_name          text,
  reason             text CHECK (reason IS NULL OR length(reason) <= 500),
  status             text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
  approval_request_id uuid,
  requested_by       uuid NOT NULL REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  resolved_at        timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id)
);
CREATE UNIQUE INDEX employee_bank_changes_one_pending ON employee_bank_changes (org_id, employee_id) WHERE status = 'pending';
SELECT app.enable_tenant_rls('public.employee_bank_changes');

-- ---------------------------------------------------------------------------
-- Salary assignments (effective-dated CTC breakdown; the list is the revision history)
-- ---------------------------------------------------------------------------
CREATE TABLE salary_assignments (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  employee_id      uuid NOT NULL,
  effective_from   date NOT NULL,
  annual_ctc_minor bigint NOT NULL DEFAULT 0 CHECK (annual_ctc_minor >= 0),
  monthly_gross_minor bigint NOT NULL CHECK (monthly_gross_minor >= 0),
  reason           text CHECK (reason IS NULL OR length(reason) <= 500),
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, employee_id, effective_from),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id)
);
CREATE TABLE salary_assignment_lines (
  org_id         uuid NOT NULL REFERENCES organizations(id),
  assignment_id  uuid NOT NULL,
  component_id   uuid NOT NULL,
  monthly_minor  bigint NOT NULL CHECK (monthly_minor >= 0),
  position       smallint NOT NULL DEFAULT 0,
  PRIMARY KEY (assignment_id, component_id),
  FOREIGN KEY (org_id, assignment_id) REFERENCES salary_assignments (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, component_id) REFERENCES pay_components (org_id, id)
);
SELECT app.enable_tenant_rls('public.salary_assignments');
SELECT app.enable_tenant_rls('public.salary_assignment_lines');
-- History is never rewritten: a correction is a new assignment (a later one for the same day is refused).
REVOKE UPDATE ON salary_assignments, salary_assignment_lines FROM koshai_app;

-- ---------------------------------------------------------------------------
-- Payroll runs
-- ---------------------------------------------------------------------------
CREATE TABLE payroll_runs (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  entity_id     uuid NOT NULL,
  kind          text NOT NULL DEFAULT 'regular' CHECK (kind IN ('regular', 'off_cycle')),
  seq           integer NOT NULL DEFAULT 0,          -- 0 for the regular run; 1.. for off-cycle runs of the month
  period_start  date NOT NULL,
  period_end    date NOT NULL,
  pay_date      date NOT NULL,
  title         text,
  status        text NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'computed', 'submitted', 'approved', 'posted', 'paid', 'cancelled')),
  employee_count integer NOT NULL DEFAULT 0,
  gross_minor    bigint NOT NULL DEFAULT 0,
  total_earnings_minor bigint NOT NULL DEFAULT 0,
  total_deductions_minor bigint NOT NULL DEFAULT 0,
  net_minor      bigint NOT NULL DEFAULT 0 CHECK (net_minor >= 0),
  employer_contributions_minor bigint NOT NULL DEFAULT 0,
  totals         jsonb NOT NULL DEFAULT '{}',
  establishment_charges jsonb NOT NULL DEFAULT '[]',
  rules_snapshot jsonb NOT NULL DEFAULT '[]',        -- citations of every rule version used
  unverified_rules boolean NOT NULL DEFAULT false,
  warnings       jsonb NOT NULL DEFAULT '[]',
  facts_hash     bytea,                              -- fingerprint of employee data at compute time
  approval_request_id uuid,
  journal_entry_id    uuid,
  payment_entry_id    uuid,
  bank_file_object_id uuid,
  cancel_reason  text,
  created_by     uuid REFERENCES users(id),
  computed_by    uuid REFERENCES users(id),
  submitted_by   uuid REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  computed_at    timestamptz,
  submitted_at   timestamptz,
  approved_at    timestamptz,
  posted_at      timestamptz,
  paid_at        timestamptz,
  cancelled_at   timestamptz,
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, journal_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, payment_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, bank_file_object_id) REFERENCES stored_objects (org_id, id),
  CHECK (period_start = date_trunc('month', period_start)::date),
  CHECK (period_end = (date_trunc('month', period_start) + interval '1 month' - interval '1 day')::date),
  CHECK (pay_date >= period_start),
  CHECK ((kind = 'regular') = (seq = 0))
);
-- One live regular run per entity per month; off-cycle runs are numbered.
CREATE UNIQUE INDEX payroll_runs_one_regular ON payroll_runs (org_id, entity_id, period_start)
  WHERE kind = 'regular' AND status <> 'cancelled';
CREATE UNIQUE INDEX payroll_runs_off_cycle ON payroll_runs (org_id, entity_id, period_start, seq) WHERE kind = 'off_cycle';
CREATE INDEX payroll_runs_period ON payroll_runs (org_id, period_start DESC);
CREATE TRIGGER payroll_runs_touch BEFORE UPDATE ON payroll_runs FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- The run state machine, enforced where it cannot be bypassed.
CREATE FUNCTION app.payroll_runs_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.status NOT IN ('draft', 'computed', 'cancelled') OR OLD.journal_entry_id IS NOT NULL THEN
      RAISE EXCEPTION 'a payroll run that has been submitted cannot be deleted' USING ERRCODE = 'KX010';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status = 'draft'     AND NEW.status IN ('computed', 'cancelled'))
    OR (OLD.status = 'computed'  AND NEW.status IN ('draft', 'computed', 'submitted', 'cancelled'))
    OR (OLD.status = 'submitted' AND NEW.status IN ('approved', 'computed', 'cancelled'))
    OR (OLD.status = 'approved'  AND NEW.status = 'posted')
    OR (OLD.status = 'posted'    AND NEW.status = 'paid')) THEN
    RAISE EXCEPTION 'payroll run cannot move from % to %', OLD.status, NEW.status USING ERRCODE = 'KX033';
  END IF;
  IF OLD.status IN ('approved', 'posted', 'paid', 'cancelled') AND (
       NEW.entity_id IS DISTINCT FROM OLD.entity_id OR NEW.period_start IS DISTINCT FROM OLD.period_start
    OR NEW.gross_minor IS DISTINCT FROM OLD.gross_minor OR NEW.net_minor IS DISTINCT FROM OLD.net_minor
    OR NEW.total_earnings_minor IS DISTINCT FROM OLD.total_earnings_minor
    OR NEW.total_deductions_minor IS DISTINCT FROM OLD.total_deductions_minor
    OR NEW.employer_contributions_minor IS DISTINCT FROM OLD.employer_contributions_minor
    OR NEW.totals IS DISTINCT FROM OLD.totals OR NEW.establishment_charges IS DISTINCT FROM OLD.establishment_charges
    OR NEW.rules_snapshot IS DISTINCT FROM OLD.rules_snapshot
    OR (OLD.journal_entry_id IS NOT NULL AND NEW.journal_entry_id IS DISTINCT FROM OLD.journal_entry_id)
    OR (OLD.payment_entry_id IS NOT NULL AND NEW.payment_entry_id IS DISTINCT FROM OLD.payment_entry_id)) THEN
    RAISE EXCEPTION 'an approved payroll run is locked' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payroll_runs_guard_trg BEFORE UPDATE OR DELETE ON payroll_runs
  FOR EACH ROW EXECUTE FUNCTION app.payroll_runs_guard();
SELECT app.enable_tenant_rls('public.payroll_runs');

-- Per-employee inputs of a run: loss of pay, overtime and one-time lines.
CREATE TABLE payroll_run_inputs (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  run_id         uuid NOT NULL,
  employee_id    uuid NOT NULL,
  lop_days       numeric(5,2) NOT NULL DEFAULT 0 CHECK (lop_days >= 0 AND lop_days <= 31),
  overtime_hours numeric(6,2) NOT NULL DEFAULT 0 CHECK (overtime_hours >= 0 AND overtime_hours <= 744),
  one_time       jsonb NOT NULL DEFAULT '[]',        -- [{component_code, amount_minor, note}]
  updated_by     uuid REFERENCES users(id),
  updated_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (org_id, id),
  UNIQUE (run_id, employee_id),
  FOREIGN KEY (org_id, run_id) REFERENCES payroll_runs (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id)
);
SELECT app.enable_tenant_rls('public.payroll_run_inputs');

-- ---------------------------------------------------------------------------
-- Full-and-final settlements
-- ---------------------------------------------------------------------------
CREATE TABLE fnf_settlements (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  entity_id        uuid NOT NULL,
  employee_id      uuid NOT NULL,
  last_working_day date NOT NULL,
  exit_reason      text NOT NULL CHECK (exit_reason IN
                     ('resignation', 'termination', 'retirement', 'death', 'disablement', 'contract_end')),
  period_start     date NOT NULL,
  status           text NOT NULL DEFAULT 'computed'
                     CHECK (status IN ('computed', 'submitted', 'approved', 'paid', 'cancelled')),
  on_hold          boolean NOT NULL DEFAULT false,
  hold_reason      text CHECK (hold_reason IS NULL OR length(hold_reason) <= 1000),
  held_by          uuid REFERENCES users(id),
  held_at          timestamptz,
  inputs           jsonb NOT NULL DEFAULT '{}',
  result           jsonb NOT NULL DEFAULT '{}',
  gross_minor      bigint NOT NULL DEFAULT 0,
  total_earnings_minor bigint NOT NULL DEFAULT 0,
  total_deductions_minor bigint NOT NULL DEFAULT 0,
  net_minor        bigint NOT NULL DEFAULT 0 CHECK (net_minor >= 0),
  gratuity_minor   bigint NOT NULL DEFAULT 0 CHECK (gratuity_minor >= 0),
  recoverable_minor bigint NOT NULL DEFAULT 0 CHECK (recoverable_minor >= 0),
  unverified_rules boolean NOT NULL DEFAULT false,
  approval_request_id uuid,
  journal_entry_id    uuid,
  payment_entry_id    uuid,
  created_by       uuid REFERENCES users(id),
  submitted_by     uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  computed_at      timestamptz NOT NULL DEFAULT now(),
  submitted_at     timestamptz,
  approved_at      timestamptz,
  paid_at          timestamptz,
  cancelled_at     timestamptz,
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, journal_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, payment_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK (period_start <= last_working_day)
);
CREATE UNIQUE INDEX fnf_settlements_one_live ON fnf_settlements (org_id, employee_id) WHERE status <> 'cancelled';
CREATE TRIGGER fnf_settlements_touch BEFORE UPDATE ON fnf_settlements FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

CREATE FUNCTION app.fnf_settlements_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'settlements are cancelled, never deleted' USING ERRCODE = 'KX010';
  END IF;
  IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
       (OLD.status = 'computed'  AND NEW.status IN ('submitted', 'cancelled'))
    OR (OLD.status = 'submitted' AND NEW.status IN ('approved', 'computed', 'cancelled'))
    OR (OLD.status = 'approved'  AND NEW.status = 'paid')) THEN
    RAISE EXCEPTION 'settlement cannot move from % to %', OLD.status, NEW.status USING ERRCODE = 'KX033';
  END IF;
  -- A dispute hold blocks every step towards payout.
  IF OLD.on_hold AND NEW.on_hold AND NEW.status IS DISTINCT FROM OLD.status AND NEW.status IN ('submitted', 'approved', 'paid') THEN
    RAISE EXCEPTION 'settlement is on hold pending a dispute' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('approved', 'paid', 'cancelled') AND (
       NEW.result IS DISTINCT FROM OLD.result OR NEW.inputs IS DISTINCT FROM OLD.inputs
    OR NEW.net_minor IS DISTINCT FROM OLD.net_minor OR NEW.gross_minor IS DISTINCT FROM OLD.gross_minor
    OR NEW.gratuity_minor IS DISTINCT FROM OLD.gratuity_minor
    OR NEW.last_working_day IS DISTINCT FROM OLD.last_working_day
    OR (OLD.journal_entry_id IS NOT NULL AND NEW.journal_entry_id IS DISTINCT FROM OLD.journal_entry_id)) THEN
    RAISE EXCEPTION 'an approved settlement is locked' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER fnf_settlements_guard_trg BEFORE UPDATE OR DELETE ON fnf_settlements
  FOR EACH ROW EXECUTE FUNCTION app.fnf_settlements_guard();
SELECT app.enable_tenant_rls('public.fnf_settlements');

-- ---------------------------------------------------------------------------
-- Payslips (one per employee per run, or one per settlement)
-- ---------------------------------------------------------------------------
CREATE TABLE payslips (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  run_id         uuid,
  fnf_settlement_id uuid,
  kind           text NOT NULL CHECK (kind IN ('regular', 'off_cycle', 'fnf')),
  employee_id    uuid NOT NULL,
  entity_id      uuid NOT NULL,
  number         text NOT NULL,
  period_start   date NOT NULL,
  period_end     date NOT NULL,
  pay_date       date NOT NULL,
  cost_center_id uuid,
  work_state     text NOT NULL,
  tax_regime     text,
  tax_option     text,
  tax_year_start date,
  gross_minor            bigint NOT NULL CHECK (gross_minor >= 0),
  adjustment_earnings_minor bigint NOT NULL DEFAULT 0 CHECK (adjustment_earnings_minor >= 0),
  total_earnings_minor   bigint NOT NULL CHECK (total_earnings_minor >= 0),
  statutory_deductions_minor bigint NOT NULL DEFAULT 0 CHECK (statutory_deductions_minor >= 0),
  other_deductions_minor bigint NOT NULL DEFAULT 0 CHECK (other_deductions_minor >= 0),
  total_deductions_minor bigint NOT NULL DEFAULT 0 CHECK (total_deductions_minor >= 0),
  net_minor              bigint NOT NULL CHECK (net_minor >= 0),          -- negative net pay is unrepresentable
  employer_contributions_minor bigint NOT NULL DEFAULT 0 CHECK (employer_contributions_minor >= 0),
  taxable_minor          bigint NOT NULL DEFAULT 0,
  statutory_wages_minor  bigint NOT NULL DEFAULT 0,
  epf_employee_minor     bigint NOT NULL DEFAULT 0,
  vpf_minor              bigint NOT NULL DEFAULT 0,
  epf_employer_minor     bigint NOT NULL DEFAULT 0,
  eps_minor              bigint NOT NULL DEFAULT 0,
  edli_minor             bigint NOT NULL DEFAULT 0,
  epf_admin_minor        bigint NOT NULL DEFAULT 0,
  esi_employee_minor     bigint NOT NULL DEFAULT 0,
  esi_employer_minor     bigint NOT NULL DEFAULT 0,
  esi_covered            boolean NOT NULL DEFAULT false,
  pt_minor               bigint NOT NULL DEFAULT 0,
  lwf_employee_minor     bigint NOT NULL DEFAULT 0,
  lwf_employer_minor     bigint NOT NULL DEFAULT 0,
  tds_minor              bigint NOT NULL DEFAULT 0,
  gratuity_accrual_minor bigint NOT NULL DEFAULT 0,
  shortfall_minor        bigint NOT NULL DEFAULT 0 CHECK (shortfall_minor >= 0),  -- deductions carried forward
  snapshot       jsonb NOT NULL DEFAULT '{}',        -- employee data and inputs as computed (no decrypted identifiers)
  lines          jsonb NOT NULL DEFAULT '{}',        -- earnings, deductions, employer contributions
  trace          jsonb NOT NULL DEFAULT '[]',        -- every figure: inputs, formula, rule
  citations      jsonb NOT NULL DEFAULT '[]',
  unverified_rules boolean NOT NULL DEFAULT false,
  finalised_at   timestamptz,
  created_at     timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, run_id) REFERENCES payroll_runs (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, fnf_settlement_id) REFERENCES fnf_settlements (org_id, id),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  CHECK ((run_id IS NULL) <> (fnf_settlement_id IS NULL)),
  CHECK (total_earnings_minor = gross_minor + adjustment_earnings_minor),
  CHECK (total_deductions_minor = statutory_deductions_minor + other_deductions_minor),
  CHECK (net_minor = total_earnings_minor - total_deductions_minor)
);
CREATE UNIQUE INDEX payslips_run_employee ON payslips (run_id, employee_id) WHERE run_id IS NOT NULL;
CREATE UNIQUE INDEX payslips_fnf ON payslips (fnf_settlement_id) WHERE fnf_settlement_id IS NOT NULL;
CREATE INDEX payslips_employee_period ON payslips (org_id, employee_id, period_start);

CREATE FUNCTION app.payslips_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.finalised_at IS NOT NULL THEN
    RAISE EXCEPTION 'a finalised payslip is immutable; corrections are paid as arrears' USING ERRCODE = 'KX010';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payslips_guard_trg BEFORE UPDATE OR DELETE ON payslips
  FOR EACH ROW EXECUTE FUNCTION app.payslips_guard();
SELECT app.enable_tenant_rls('public.payslips');

-- Provider adjustments applied to a payslip (advances, reimbursements, ...), with the amount actually applied.
CREATE TABLE payslip_adjustments (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  payslip_id       uuid NOT NULL,
  provider         text NOT NULL,
  kind             text NOT NULL CHECK (kind IN ('earning', 'deduction')),
  code             text NOT NULL,
  label            text NOT NULL,
  requested_minor  bigint NOT NULL CHECK (requested_minor > 0),
  applied_minor    bigint NOT NULL CHECK (applied_minor >= 0),
  carried_forward_minor bigint NOT NULL DEFAULT 0 CHECK (carried_forward_minor >= 0),
  taxable          boolean NOT NULL DEFAULT false,
  cap_priority     integer NOT NULL DEFAULT 100,
  reference_type   text NOT NULL,
  reference_id     text NOT NULL,
  ledger_account   text,
  notified_at      timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, payslip_id) REFERENCES payslips (org_id, id) ON DELETE CASCADE,
  CHECK (applied_minor + carried_forward_minor = requested_minor)
);
CREATE INDEX payslip_adjustments_payslip ON payslip_adjustments (org_id, payslip_id);
CREATE INDEX payslip_adjustments_reference ON payslip_adjustments (org_id, reference_type, reference_id);
SELECT app.enable_tenant_rls('public.payslip_adjustments');

-- Deductions that could not be recovered in full (net pay would have gone negative).
CREATE TABLE payroll_carry_forwards (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  employee_id         uuid NOT NULL,
  code                text NOT NULL,
  label               text NOT NULL,
  amount_minor        bigint NOT NULL CHECK (amount_minor > 0),
  cap_priority        integer NOT NULL DEFAULT 100,
  ledger_account      text,
  source_payslip_id   uuid NOT NULL,
  recovered_payslip_id uuid,
  status              text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'open', 'recovered', 'written_off')),
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, source_payslip_id) REFERENCES payslips (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, recovered_payslip_id) REFERENCES payslips (org_id, id)
);
CREATE INDEX payroll_carry_forwards_open ON payroll_carry_forwards (org_id, employee_id) WHERE status = 'open';
SELECT app.enable_tenant_rls('public.payroll_carry_forwards');

-- Arrears paid for an earlier month after a retroactive revision. The original payslip is referenced, not edited.
CREATE TABLE payroll_arrears (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  employee_id         uuid NOT NULL,
  for_period_start    date NOT NULL,
  original_payslip_id uuid NOT NULL,
  paid_payslip_id     uuid NOT NULL,
  gross_minor         bigint NOT NULL,
  detail              jsonb NOT NULL DEFAULT '{}',   -- component and statutory differences
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (paid_payslip_id, for_period_start),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, original_payslip_id) REFERENCES payslips (org_id, id),
  FOREIGN KEY (org_id, paid_payslip_id) REFERENCES payslips (org_id, id) ON DELETE CASCADE
);
CREATE INDEX payroll_arrears_employee ON payroll_arrears (org_id, employee_id, for_period_start);
SELECT app.enable_tenant_rls('public.payroll_arrears');

-- ---------------------------------------------------------------------------
-- The payroll lock (attack surface 9: salary edits and bank swaps before payout)
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.employee_payroll_locked(p_employee uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (
           SELECT 1 FROM payslips s JOIN payroll_runs r ON r.org_id = s.org_id AND r.id = s.run_id
            WHERE s.org_id = app.current_org() AND s.employee_id = p_employee
              AND r.status IN ('submitted', 'approved', 'posted'))
      OR EXISTS (
           SELECT 1 FROM fnf_settlements f
            WHERE f.org_id = app.current_org() AND f.employee_id = p_employee
              AND f.status IN ('submitted', 'approved'))
$$;
GRANT EXECUTE ON FUNCTION app.employee_payroll_locked(uuid) TO koshai_app, koshai_auditor;

CREATE FUNCTION app.employees_lock_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.bank_account_enc IS DISTINCT FROM OLD.bank_account_enc OR NEW.bank_ifsc_enc IS DISTINCT FROM OLD.bank_ifsc_enc
      OR NEW.bank_account_bidx IS DISTINCT FROM OLD.bank_account_bidx)
     AND app.employee_payroll_locked(OLD.id) THEN
    RAISE EXCEPTION 'bank details are frozen while a payroll run including this employee awaits payout'
      USING ERRCODE = 'KX050';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER employees_lock_guard_trg BEFORE UPDATE ON employees
  FOR EACH ROW EXECUTE FUNCTION app.employees_lock_guard();

CREATE FUNCTION app.salary_lock_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE v_employee uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.employee_id ELSE NEW.employee_id END;
BEGIN
  IF app.employee_payroll_locked(v_employee) THEN
    RAISE EXCEPTION 'salary is frozen while a payroll run including this employee awaits payout'
      USING ERRCODE = 'KX050';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER salary_lock_guard_trg BEFORE INSERT OR DELETE ON salary_assignments
  FOR EACH ROW EXECUTE FUNCTION app.salary_lock_guard();
