-- =============================================================================
-- 0160 · People: salary advances (company interest-free + RBI NBFC boundary)
--        and employee expense claims / reimbursements
-- =============================================================================

CREATE TABLE salary_advances (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  entity_id           uuid NOT NULL,
  employee_id         uuid NOT NULL,
  funding_source      text NOT NULL DEFAULT 'company_interest_free'
                        CHECK (funding_source IN ('company_interest_free', 'external_nbfc')),
  interest_bps        integer NOT NULL DEFAULT 0 CHECK (interest_bps >= 0),
  amount_minor        bigint NOT NULL CHECK (amount_minor > 0),
  instalment_minor    bigint NOT NULL CHECK (instalment_minor > 0 AND instalment_minor <= amount_minor),
  recovered_minor     bigint NOT NULL DEFAULT 0 CHECK (recovered_minor >= 0 AND recovered_minor <= amount_minor),
  bank_account_id     uuid NOT NULL,
  disbursed_on        date NOT NULL,
  reason              text NOT NULL CHECK (length(reason) BETWEEN 3 AND 1000),
  status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'submitted', 'disbursed', 'settled', 'shortfall', 'rejected',
                                          'cancelled', 'recovery_due', 'written_off')),
  approval_request_id uuid,
  posted_entry_id     uuid,
  close_reason        text CHECK (close_reason IS NULL OR length(close_reason) <= 1000),
  no_show_at          timestamptz,              -- the employee never joined / left before recovery
  written_off_minor   bigint NOT NULL DEFAULT 0 CHECK (written_off_minor >= 0),
  writeoff_entry_id   uuid,
  created_by          uuid REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, bank_account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, writeoff_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK ((status IN ('disbursed', 'settled', 'shortfall', 'recovery_due', 'written_off')) = (posted_entry_id IS NOT NULL)),
  CHECK ((status = 'written_off') = (writeoff_entry_id IS NOT NULL)),
  CHECK (written_off_minor <= amount_minor)
);
CREATE INDEX salary_advances_emp ON salary_advances (org_id, employee_id, status);
CREATE TRIGGER salary_advances_touch BEFORE UPDATE ON salary_advances
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.salary_advances');

CREATE TABLE advance_recoveries (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  advance_id   uuid NOT NULL,
  payslip_id   uuid,
  amount_minor bigint NOT NULL CHECK (amount_minor > 0),
  recovered_on date NOT NULL,
  source       text NOT NULL CHECK (source IN ('payroll', 'fnf', 'direct')),
  entry_id     uuid,                            -- the journal for a direct (cash/bank) recovery
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, advance_id) REFERENCES salary_advances (org_id, id),
  FOREIGN KEY (org_id, payslip_id) REFERENCES payslips (org_id, id),
  FOREIGN KEY (org_id, entry_id) REFERENCES journal_entries (org_id, id),
  CHECK ((source = 'direct') = (entry_id IS NOT NULL))
);
CREATE INDEX advance_recoveries_adv ON advance_recoveries (org_id, advance_id);
SELECT app.enable_tenant_rls('public.advance_recoveries', 'append_only');

CREATE TABLE expense_claims (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  entity_id           uuid NOT NULL,
  employee_id         uuid,
  claimant_user_id    uuid NOT NULL REFERENCES users(id),
  title               text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  claim_date          date NOT NULL,
  settlement_mode     text NOT NULL DEFAULT 'direct' CHECK (settlement_mode IN ('direct', 'payroll')),
  total_minor         bigint NOT NULL CHECK (total_minor > 0),       -- INR, at the booking rate
  currency            char(3) NOT NULL DEFAULT 'INR',
  fx_rate_e8          bigint CHECK (fx_rate_e8 IS NULL OR fx_rate_e8 > 0),  -- booking rate (INR per unit x 10^8)
  txn_total_minor     bigint CHECK (txn_total_minor IS NULL OR txn_total_minor > 0),  -- in the claim currency
  payout_fx_rate_e8   bigint CHECK (payout_fx_rate_e8 IS NULL OR payout_fx_rate_e8 > 0),
  payout_minor        bigint CHECK (payout_minor IS NULL OR payout_minor > 0),          -- INR actually paid
  flags               jsonb NOT NULL DEFAULT '[]',  -- policy and duplicate findings shown to approvers
  receipt_object_id   uuid,
  status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'submitted', 'posted', 'paid', 'rejected')),
  approval_request_id uuid,
  posted_entry_id     uuid,
  payout_approval_id  uuid,
  payout_entry_id     uuid,
  paid_on             date,
  notes               text CHECK (notes IS NULL OR length(notes) <= 2000),
  created_by          uuid REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, employee_id) REFERENCES employees (org_id, id),
  FOREIGN KEY (org_id, receipt_object_id) REFERENCES stored_objects (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, payout_approval_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, payout_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK ((status IN ('posted', 'paid')) = (posted_entry_id IS NOT NULL)),
  CHECK ((status = 'paid') = (payout_entry_id IS NOT NULL OR settlement_mode = 'payroll')),
  CHECK ((currency = 'INR') = (fx_rate_e8 IS NULL AND txn_total_minor IS NULL))
);
CREATE INDEX expense_claims_emp ON expense_claims (org_id, claimant_user_id, created_at DESC);
CREATE TRIGGER expense_claims_touch BEFORE UPDATE ON expense_claims
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.expense_claims');

CREATE TABLE expense_claim_lines (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  claim_id       uuid NOT NULL,
  line_no        integer NOT NULL CHECK (line_no >= 1),
  description    text NOT NULL CHECK (length(description) BETWEEN 1 AND 500),
  expense_date   date NOT NULL,
  account_id     uuid NOT NULL,
  amount_minor   bigint NOT NULL CHECK (amount_minor > 0),   -- INR
  txn_amount_minor bigint CHECK (txn_amount_minor IS NULL OR txn_amount_minor > 0),  -- claim currency
  cost_center_id uuid,
  project_id     uuid,
  UNIQUE (org_id, id),
  UNIQUE (claim_id, line_no),
  FOREIGN KEY (org_id, claim_id) REFERENCES expense_claims (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES dimension_values (org_id, id)
);
SELECT app.enable_tenant_rls('public.expense_claim_lines');

-- Claim policy: per-line limits and when a receipt is mandatory. A NULL account means "any line".
-- Over-limit lines are flagged to the approver; a missing mandatory receipt blocks submission.
CREATE TABLE expense_policy_rules (
  id                          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                      uuid NOT NULL REFERENCES organizations(id),
  account_id                  uuid,
  max_per_line_minor          bigint CHECK (max_per_line_minor IS NULL OR max_per_line_minor > 0),
  receipt_required_above_minor bigint CHECK (receipt_required_above_minor IS NULL OR receipt_required_above_minor >= 0),
  note                        text CHECK (note IS NULL OR length(note) <= 500),
  updated_by                  uuid REFERENCES users(id),
  updated_at                  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id)
);
CREATE UNIQUE INDEX expense_policy_rules_account
  ON expense_policy_rules (org_id, coalesce(account_id, '00000000-0000-0000-0000-000000000000'::uuid));
SELECT app.enable_tenant_rls('public.expense_policy_rules');
