-- =============================================================================
-- 0110 · Accounting: cost accounting, management accounting, close, FX, consolidation
-- -----------------------------------------------------------------------------
-- Nothing here can write to the ledger. Every table below either holds
-- reference data (allocation rules, forecast items, intercompany links) or a
-- *proposal* (accounting_runs) that reaches the ledger only through the approval
-- engine and app.post_journal(). The ledger kernel (0003) stays the single door.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Reporting indexes on the ledger (read paths added by this module)
-- ---------------------------------------------------------------------------
CREATE INDEX ledger_lines_org_date ON ledger_lines (org_id, entry_date);
CREATE INDEX ledger_lines_job ON ledger_lines (org_id, job_id) WHERE job_id IS NOT NULL;
CREATE INDEX ledger_lines_fx ON ledger_lines (org_id, txn_currency, account_id) WHERE txn_currency IS NOT NULL;

-- ---------------------------------------------------------------------------
-- Accounting runs: system-prepared journals awaiting (or past) approval.
--   opening_balance · cost_allocation · fy_close · fx_revaluation · ic_elimination
-- `payload` is the exact, deterministic proposal (journals + the figures they were
-- derived from). Its hash is pinned on the approval request; the approved-handler
-- recomputes the proposal from the ledger and refuses to post if the books moved.
-- `dedupe_key` allows one pending proposal per subject at a time; a second posting of the
-- same thing is impossible because each proposal is a *delta against the ledger* (what is
-- still in the pool, what is not yet revalued / eliminated, a year that is still open).
-- ---------------------------------------------------------------------------
CREATE TABLE accounting_runs (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  kind                text NOT NULL CHECK (kind IN ('opening_balance', 'cost_allocation', 'fy_close',
                                                    'fx_revaluation', 'ic_elimination')),
  entity_id           uuid,                    -- NULL = spans entities (one entry per entity)
  ref_id              uuid,                    -- allocation rule / fiscal year, by kind
  period_start        date,
  period_end          date,
  entry_date          date NOT NULL,
  dedupe_key          text NOT NULL CHECK (length(dedupe_key) BETWEEN 3 AND 200),
  title               text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
  amount_minor        bigint NOT NULL DEFAULT 0 CHECK (amount_minor >= 0),
  payload             jsonb NOT NULL,
  status              text NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'posted', 'rejected', 'cancelled')),
  approval_request_id uuid,
  created_by          uuid NOT NULL REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  posted_at           timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  CHECK (period_start IS NULL OR period_end IS NULL OR period_end >= period_start)
);
CREATE UNIQUE INDEX accounting_runs_live ON accounting_runs (org_id, dedupe_key) WHERE status = 'pending';
CREATE INDEX accounting_runs_list ON accounting_runs (org_id, kind, created_at DESC);
CREATE INDEX accounting_runs_pending ON accounting_runs (org_id, entry_date) WHERE status = 'pending';
CREATE TRIGGER accounting_runs_touch BEFORE UPDATE ON accounting_runs
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.accounting_runs');

-- What a run posted. role: 'entry' (the journal) | 'reversal' (its automatic reversal).
CREATE TABLE accounting_run_entries (
  org_id    uuid NOT NULL REFERENCES organizations(id),
  run_id    uuid NOT NULL,
  entry_id  uuid NOT NULL,
  role      text NOT NULL DEFAULT 'entry' CHECK (role IN ('entry', 'reversal')),
  entity_id uuid NOT NULL,
  PRIMARY KEY (run_id, entry_id),
  FOREIGN KEY (org_id, run_id) REFERENCES accounting_runs (org_id, id),
  FOREIGN KEY (org_id, entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id)
);
CREATE INDEX accounting_run_entries_entry ON accounting_run_entries (org_id, entry_id);
SELECT app.enable_tenant_rls('public.accounting_run_entries', 'append_only');

-- ---------------------------------------------------------------------------
-- Overhead allocation rules
--   pool   : an account (optionally only the part tagged to a pool cost centre), or
--            every expense account tagged to a pool cost centre
--   driver : fixed weights · equal · headcount (occupied positions) · revenue
-- ---------------------------------------------------------------------------
CREATE TABLE allocation_rules (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  entity_id           uuid NOT NULL,
  name                text NOT NULL CHECK (length(name) BETWEEN 1 AND 160),
  description         text CHECK (description IS NULL OR length(description) <= 500),
  pool_account_id     uuid,
  pool_cost_center_id uuid,
  driver              text NOT NULL DEFAULT 'weights' CHECK (driver IN ('weights', 'equal', 'headcount', 'revenue')),
  status              text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  created_by          uuid REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, pool_account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, pool_cost_center_id) REFERENCES org_nodes (org_id, id),
  CHECK (pool_account_id IS NOT NULL OR pool_cost_center_id IS NOT NULL)
);
CREATE UNIQUE INDEX allocation_rules_name ON allocation_rules (org_id, lower(name)) WHERE status = 'active';
CREATE TRIGGER allocation_rules_touch BEFORE UPDATE ON allocation_rules
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.allocation_rules');

CREATE TABLE allocation_rule_targets (
  org_id         uuid NOT NULL REFERENCES organizations(id),
  rule_id        uuid NOT NULL,
  cost_center_id uuid NOT NULL,
  sort_order     integer NOT NULL CHECK (sort_order >= 1), -- stable order: decides who gets the odd paisa
  weight         bigint NOT NULL DEFAULT 1 CHECK (weight >= 0),
  PRIMARY KEY (rule_id, cost_center_id),
  UNIQUE (rule_id, sort_order),
  FOREIGN KEY (org_id, rule_id) REFERENCES allocation_rules (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id)
);
SELECT app.enable_tenant_rls('public.allocation_rule_targets');

-- ---------------------------------------------------------------------------
-- Planned volumes for standard costing (volume variance needs a plan to compare with)
-- ---------------------------------------------------------------------------
CREATE TABLE cost_volume_plans (
  org_id                 uuid NOT NULL REFERENCES organizations(id),
  dimension_id           uuid NOT NULL,
  month                  date NOT NULL CHECK (extract(day FROM month) = 1),
  planned_quantity_milli bigint NOT NULL CHECK (planned_quantity_milli >= 0),
  updated_by             uuid,
  updated_at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, dimension_id, month),
  FOREIGN KEY (org_id, dimension_id) REFERENCES dimension_values (org_id, id)
);
SELECT app.enable_tenant_rls('public.cost_volume_plans');

-- ---------------------------------------------------------------------------
-- Known future items layered on the forecast baseline (a hire, a new retainer, an EMI)
-- ---------------------------------------------------------------------------
CREATE TABLE forecast_items (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  name         text NOT NULL CHECK (length(name) BETWEEN 1 AND 160),
  kind         text NOT NULL CHECK (kind IN ('revenue', 'expense', 'cash_in', 'cash_out')),
  section      text CHECK (section IS NULL OR section IN ('cogs', 'payroll', 'opex', 'depreciation', 'interest', 'other_expense')),
  amount_minor bigint NOT NULL CHECK (amount_minor > 0),
  recurrence   text NOT NULL DEFAULT 'monthly' CHECK (recurrence IN ('monthly', 'once')),
  start_month  date NOT NULL CHECK (extract(day FROM start_month) = 1),
  end_month    date CHECK (end_month IS NULL OR extract(day FROM end_month) = 1),
  note         text CHECK (note IS NULL OR length(note) <= 500),
  status       text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  created_by   uuid REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  CHECK (end_month IS NULL OR end_month >= start_month),
  CHECK ((kind = 'expense') = (section IS NOT NULL))
);
CREATE INDEX forecast_items_active ON forecast_items (org_id, start_month) WHERE status = 'active';
CREATE TRIGGER forecast_items_touch BEFORE UPDATE ON forecast_items
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.forecast_items');

-- ---------------------------------------------------------------------------
-- Close packs: the checklist exactly as it stood when a period or year was closed
-- ---------------------------------------------------------------------------
CREATE TABLE close_checklists (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  scope          text NOT NULL CHECK (scope IN ('period', 'fiscal_year')),
  period_id      uuid,
  fiscal_year_id uuid,
  outcome        text NOT NULL,                 -- 'soft_closed' | 'locked' | 'submitted' | 'closed'
  ready          boolean NOT NULL,
  checklist      jsonb NOT NULL,
  run_id         uuid,
  recorded_by    uuid,
  recorded_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, period_id) REFERENCES fiscal_periods (org_id, id),
  FOREIGN KEY (org_id, fiscal_year_id) REFERENCES fiscal_years (org_id, id),
  FOREIGN KEY (org_id, run_id) REFERENCES accounting_runs (org_id, id),
  CHECK ((scope = 'period') = (period_id IS NOT NULL)),
  CHECK ((scope = 'fiscal_year') = (fiscal_year_id IS NOT NULL))
);
CREATE INDEX close_checklists_period ON close_checklists (org_id, period_id, recorded_at DESC);
CREATE INDEX close_checklists_fy ON close_checklists (org_id, fiscal_year_id, recorded_at DESC);
SELECT app.enable_tenant_rls('public.close_checklists', 'append_only');

-- ---------------------------------------------------------------------------
-- Consolidation. Eliminations are posted to ONE designated entity that holds nothing
-- else, so every operating entity's own books are untouched and
--   consolidated = Σ operating entities + elimination entity.
-- ---------------------------------------------------------------------------
CREATE TABLE consolidation_settings (
  org_id                uuid PRIMARY KEY REFERENCES organizations(id),
  elimination_entity_id uuid NOT NULL,
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, elimination_entity_id) REFERENCES entities (org_id, id)
);
SELECT app.enable_tenant_rls('public.consolidation_settings');
REVOKE UPDATE, DELETE ON consolidation_settings FROM koshai_app;   -- designate once; never repoint history

-- Intercompany markers.
--   account_pair : balances on account_a (debit side) mirror balances on account_b (credit side)
--                  across the group, e.g. "Due from group cos" <-> "Due to group cos",
--                  or "Intercompany revenue" (b) <-> "Intercompany charges" (a).
--   party        : a customer/vendor record in `entity_id`'s books that IS `counterparty_entity_id`.
CREATE TABLE intercompany_links (
  id                     uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                 uuid NOT NULL REFERENCES organizations(id),
  kind                   text NOT NULL CHECK (kind IN ('account_pair', 'party')),
  label                  text NOT NULL CHECK (length(label) BETWEEN 1 AND 160),
  account_a_id           uuid,
  account_b_id           uuid,
  entity_id              uuid,
  party_type             text CHECK (party_type IS NULL OR party_type IN ('vendor', 'customer', 'employee', 'other')),
  party_id               uuid,
  counterparty_entity_id uuid,
  status                 text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  created_by             uuid REFERENCES users(id),
  created_at             timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, account_a_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, account_b_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, counterparty_entity_id) REFERENCES entities (org_id, id),
  CHECK ((kind = 'account_pair') = (account_a_id IS NOT NULL AND account_b_id IS NOT NULL)),
  CHECK ((kind = 'party') = (entity_id IS NOT NULL AND party_type IS NOT NULL AND party_id IS NOT NULL
                             AND counterparty_entity_id IS NOT NULL)),
  CHECK (kind <> 'account_pair' OR account_a_id <> account_b_id),
  CHECK (kind <> 'party' OR entity_id <> counterparty_entity_id)
);
CREATE UNIQUE INDEX intercompany_links_pair ON intercompany_links (org_id, account_a_id, account_b_id)
  WHERE kind = 'account_pair' AND status = 'active';
CREATE UNIQUE INDEX intercompany_links_party ON intercompany_links (org_id, entity_id, party_type, party_id)
  WHERE kind = 'party' AND status = 'active';
SELECT app.enable_tenant_rls('public.intercompany_links');

-- ---------------------------------------------------------------------------
-- Large exports are a data-exfiltration signal. Recorded through a narrow definer
-- function so that read-only auditor sessions (which cannot INSERT anywhere) still
-- leave the trace.
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.record_mass_export(p_export text, p_rows bigint, p_detail jsonb DEFAULT '{}')
RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org uuid := app.require_org();
  v_id  bigint;
BEGIN
  INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail)
  VALUES (v_org, 'mass_export', 'medium', app.current_user_id(), nullif(app.ctx('request_ip'), '')::inet,
          coalesce(p_detail, '{}'::jsonb) || jsonb_build_object('export', p_export, 'rows', p_rows,
                                                                 'actor_kind', coalesce(app.ctx('actor_kind'), 'system')))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;
REVOKE ALL ON FUNCTION app.record_mass_export(text, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.record_mass_export(text, bigint, jsonb) TO koshai_app, koshai_auditor;
