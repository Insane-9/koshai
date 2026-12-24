-- =============================================================================
-- 0003 · Immutable double-entry ledger kernel
-- -----------------------------------------------------------------------------
-- Invariants enforced HERE, in the database, independent of any API code:
--   1. The application role cannot INSERT/UPDATE/DELETE ledger rows. The only
--      way in is app.post_journal() / app.reverse_journal().
--   2. Every entry balances: SUM(debits) = SUM(credits) > 0, re-checked by a
--      deferred constraint trigger at COMMIT.
--   3. Posted rows never change. Corrections are reversal entries. An entry can
--      be reversed once; a reversal cannot itself be reversed.
--   4. Entries form a per-tenant SHA-256 hash chain (seq, prev_hash, entry_hash).
--      Any out-of-band edit, deletion or reordering breaks verification.
--   5. No posting into a locked period. Re-opening needs an approved request.
--   6. Posting requires an APPROVED approval request unless the actor is the sole
--      controlling member of the workspace (dual control is a storage-level rule).
-- Amounts: BIGINT paise in the base currency. Foreign-currency lines also keep
-- the transaction amount and the rate as an integer (rate x 10^8).
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Chart of accounts
-- ---------------------------------------------------------------------------
CREATE TABLE accounts (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  code          text NOT NULL CHECK (code ~ '^[0-9A-Za-z][0-9A-Za-z.-]{0,19}$'),
  name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 160),
  type          text NOT NULL CHECK (type IN ('asset', 'liability', 'equity', 'income', 'expense')),
  subtype       text NOT NULL,
  parent_id     uuid,
  is_postable   boolean NOT NULL DEFAULT true,      -- false = grouping header
  is_active     boolean NOT NULL DEFAULT true,
  is_cash       boolean NOT NULL DEFAULT false,     -- cash & bank: drives the cash-flow statement
  is_contra     boolean NOT NULL DEFAULT false,
  currency      char(3) NOT NULL DEFAULT 'INR',
  system_key    text,                               -- stable handle for automated postings ('accounts_payable', ...)
  schedule_iii_head text,                           -- Companies Act 2013, Schedule III line
  cash_flow_category text NOT NULL DEFAULT 'operating'
                  CHECK (cash_flow_category IN ('operating', 'investing', 'financing')),
  description   text,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, code),
  FOREIGN KEY (org_id, parent_id) REFERENCES accounts (org_id, id)
);
CREATE UNIQUE INDEX accounts_system_key ON accounts (org_id, system_key) WHERE system_key IS NOT NULL;
CREATE TRIGGER accounts_touch BEFORE UPDATE ON accounts FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- Once an account has postings its accounting nature is frozen.
CREATE FUNCTION app.accounts_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF EXISTS (SELECT 1 FROM ledger_lines l WHERE l.org_id = OLD.org_id AND l.account_id = OLD.id) THEN
      RAISE EXCEPTION 'account % has postings and cannot be deleted; deactivate it instead', OLD.code
        USING ERRCODE = 'KX032';
    END IF;
    RETURN OLD;
  END IF;
  IF (NEW.type, NEW.currency, NEW.is_cash) IS DISTINCT FROM (OLD.type, OLD.currency, OLD.is_cash)
     AND EXISTS (SELECT 1 FROM ledger_lines l WHERE l.org_id = OLD.org_id AND l.account_id = OLD.id) THEN
    RAISE EXCEPTION 'account % has postings: type, currency and cash flag are frozen', OLD.code
      USING ERRCODE = 'KX032';
  END IF;
  RETURN NEW;
END $$;
SELECT app.enable_tenant_rls('public.accounts');

-- ---------------------------------------------------------------------------
-- Cost-accounting dimensions beyond cost centres (which are org_nodes)
-- ---------------------------------------------------------------------------
CREATE TABLE dimension_values (
  id         uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id     uuid NOT NULL REFERENCES organizations(id),
  kind       text NOT NULL CHECK (kind IN ('project', 'sku', 'job')),
  code       text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,39}$'),
  name       text NOT NULL,
  standard_cost_minor bigint,          -- per unit, for standard-vs-actual variance (SKUs / jobs)
  status     text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, kind, code)
);
SELECT app.enable_tenant_rls('public.dimension_values');

-- ---------------------------------------------------------------------------
-- Fiscal calendar. Status changes go through app.set_period_status().
-- ---------------------------------------------------------------------------
CREATE TABLE fiscal_years (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  label            text NOT NULL,                 -- 'FY 2026-27'
  start_date       date NOT NULL,
  end_date         date NOT NULL,
  status           text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'closed')),
  closing_entry_id uuid,
  closed_at        timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, start_date),
  CHECK (end_date > start_date)
  -- Years never overlap: start dates are derived from organizations.fy_start_month.
);

CREATE TABLE fiscal_periods (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  fiscal_year_id uuid NOT NULL,
  name           text NOT NULL,                   -- 'Apr 2026'
  start_date     date NOT NULL,
  end_date       date NOT NULL,
  status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'soft_closed', 'locked')),
  status_changed_at timestamptz,
  status_changed_by uuid,
  UNIQUE (org_id, id),
  UNIQUE (org_id, start_date),
  FOREIGN KEY (org_id, fiscal_year_id) REFERENCES fiscal_years (org_id, id),
  CHECK (end_date >= start_date)
);
CREATE INDEX fiscal_periods_range ON fiscal_periods (org_id, start_date, end_date);

SELECT app.enable_tenant_rls('public.fiscal_years', 'read_only');
SELECT app.enable_tenant_rls('public.fiscal_periods', 'read_only');

CREATE TABLE period_events (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  period_id   uuid NOT NULL,
  from_status text NOT NULL,
  to_status   text NOT NULL,
  reason      text,
  approval_request_id uuid,
  actor_user_id uuid,
  at          timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, period_id) REFERENCES fiscal_periods (org_id, id)
);
SELECT app.enable_tenant_rls('public.period_events', 'append_only');
REVOKE INSERT ON period_events FROM koshai_app;

-- ---------------------------------------------------------------------------
-- Journal entries and lines
-- ---------------------------------------------------------------------------
CREATE TABLE journal_entries (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  seq                 bigint NOT NULL,
  entity_id           uuid NOT NULL,
  entry_date          date NOT NULL,
  posted_at           timestamptz NOT NULL DEFAULT clock_timestamp(),
  period_id           uuid NOT NULL,
  entry_type          text NOT NULL DEFAULT 'standard'
                        CHECK (entry_type IN ('standard', 'opening', 'adjustment', 'reversal', 'closing',
                                              'payroll', 'fx_revaluation', 'elimination', 'accrual')),
  narration           text NOT NULL CHECK (length(narration) BETWEEN 1 AND 1000),
  source_type         text,            -- 'manual' | 'voice' | 'bill' | 'invoice' | 'payment' | 'payroll_run' | ...
  source_id           uuid,
  reverses_entry_id   uuid,
  currency            char(3) NOT NULL DEFAULT 'INR',
  total_minor         bigint NOT NULL CHECK (total_minor > 0),
  created_by          uuid,
  approval_request_id uuid,
  idempotency_key     text,
  metadata            jsonb NOT NULL DEFAULT '{}',
  prev_hash           bytea NOT NULL,
  entry_hash          bytea,           -- NULL only between INSERT and seal inside app.post_journal()
  UNIQUE (org_id, id),
  UNIQUE (org_id, seq),
  UNIQUE (org_id, idempotency_key),
  UNIQUE (org_id, reverses_entry_id),                       -- an entry is reversed at most once
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, period_id) REFERENCES fiscal_periods (org_id, id),
  FOREIGN KEY (org_id, reverses_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  CHECK ((entry_type = 'reversal') = (reverses_entry_id IS NOT NULL))
);
CREATE INDEX journal_entries_date ON journal_entries (org_id, entry_date DESC, seq DESC);
CREATE INDEX journal_entries_source ON journal_entries (org_id, source_type, source_id);

CREATE TABLE ledger_lines (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  entry_id         uuid NOT NULL,
  line_no          integer NOT NULL CHECK (line_no >= 1),
  account_id       uuid NOT NULL,
  debit_minor      bigint NOT NULL DEFAULT 0 CHECK (debit_minor >= 0),
  credit_minor     bigint NOT NULL DEFAULT 0 CHECK (credit_minor >= 0),
  -- foreign-currency memo (base amounts above are authoritative)
  txn_currency     char(3),
  txn_amount_minor bigint CHECK (txn_amount_minor IS NULL OR txn_amount_minor >= 0),
  fx_rate_e8       bigint CHECK (fx_rate_e8 IS NULL OR fx_rate_e8 > 0),
  -- dimensions
  cost_center_id   uuid,
  project_id       uuid,
  sku_id           uuid,
  job_id           uuid,
  quantity_milli   bigint,
  party_type       text CHECK (party_type IS NULL OR party_type IN ('vendor', 'customer', 'employee', 'other')),
  party_id         uuid,
  memo             text CHECK (memo IS NULL OR length(memo) <= 500),
  -- denormalised from the entry (immutable, so always consistent): fast reporting
  entity_id        uuid NOT NULL,
  entry_date       date NOT NULL,
  entry_type       text NOT NULL,
  UNIQUE (org_id, id),
  UNIQUE (entry_id, line_no),
  FOREIGN KEY (org_id, entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES dimension_values (org_id, id),
  FOREIGN KEY (org_id, sku_id) REFERENCES dimension_values (org_id, id),
  FOREIGN KEY (org_id, job_id) REFERENCES dimension_values (org_id, id),
  CHECK ((debit_minor > 0) <> (credit_minor > 0)),          -- exactly one side, never both, never zero
  CHECK ((txn_currency IS NULL) = (txn_amount_minor IS NULL) AND (txn_currency IS NULL) = (fx_rate_e8 IS NULL))
);
CREATE INDEX ledger_lines_account_date ON ledger_lines (org_id, account_id, entry_date);
CREATE INDEX ledger_lines_entry ON ledger_lines (org_id, entry_id);
CREATE INDEX ledger_lines_cost_center ON ledger_lines (org_id, cost_center_id, entry_date) WHERE cost_center_id IS NOT NULL;
CREATE INDEX ledger_lines_party ON ledger_lines (org_id, party_type, party_id) WHERE party_id IS NOT NULL;
CREATE INDEX ledger_lines_project ON ledger_lines (org_id, project_id) WHERE project_id IS NOT NULL;
CREATE INDEX ledger_lines_sku ON ledger_lines (org_id, sku_id) WHERE sku_id IS NOT NULL;

SELECT app.enable_tenant_rls('public.journal_entries', 'read_only');
SELECT app.enable_tenant_rls('public.ledger_lines', 'read_only');

CREATE TRIGGER accounts_guard_trg BEFORE UPDATE OR DELETE ON accounts
  FOR EACH ROW EXECUTE FUNCTION app.accounts_guard();

-- --- Immutability ----------------------------------------------------------
CREATE FUNCTION app.journal_entries_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'UPDATE'
     AND OLD.entry_hash IS NULL AND NEW.entry_hash IS NOT NULL
     AND (to_jsonb(NEW) - 'entry_hash') = (to_jsonb(OLD) - 'entry_hash') THEN
    RETURN NEW;                                    -- the one permitted transition: sealing
  END IF;
  RAISE EXCEPTION 'posted journal entries are immutable; post a reversal instead' USING ERRCODE = 'KX010';
END $$;
CREATE TRIGGER journal_entries_immutable BEFORE UPDATE OR DELETE ON journal_entries
  FOR EACH ROW EXECUTE FUNCTION app.journal_entries_guard();
CREATE TRIGGER journal_entries_no_truncate BEFORE TRUNCATE ON journal_entries
  FOR EACH STATEMENT EXECUTE FUNCTION app.forbid_mutation();

CREATE TRIGGER ledger_lines_immutable BEFORE UPDATE OR DELETE ON ledger_lines
  FOR EACH ROW EXECUTE FUNCTION app.forbid_mutation();
CREATE TRIGGER ledger_lines_no_truncate BEFORE TRUNCATE ON ledger_lines
  FOR EACH STATEMENT EXECUTE FUNCTION app.forbid_mutation();

CREATE FUNCTION app.ledger_lines_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM journal_entries e
              WHERE e.org_id = NEW.org_id AND e.id = NEW.entry_id AND e.entry_hash IS NOT NULL) THEN
    RAISE EXCEPTION 'cannot add lines to a sealed journal entry' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER ledger_lines_sealed BEFORE INSERT ON ledger_lines
  FOR EACH ROW EXECUTE FUNCTION app.ledger_lines_guard();

-- --- Commit-time proof: sealed and balanced --------------------------------
CREATE FUNCTION app.assert_entry_sound() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_debit bigint; v_credit bigint; v_count integer; v_sealed boolean;
BEGIN
  SELECT coalesce(sum(l.debit_minor), 0), coalesce(sum(l.credit_minor), 0), count(*)
    INTO v_debit, v_credit, v_count
    FROM ledger_lines l WHERE l.org_id = NEW.org_id AND l.entry_id = NEW.id;
  SELECT e.entry_hash IS NOT NULL INTO v_sealed FROM journal_entries e WHERE e.id = NEW.id;
  IF v_count < 2 OR v_debit <> v_credit OR v_debit <= 0 OR v_debit <> NEW.total_minor THEN
    RAISE EXCEPTION 'journal entry % is not balanced (debits %, credits %, lines %)', NEW.id, v_debit, v_credit, v_count
      USING ERRCODE = 'KX011';
  END IF;
  IF NOT coalesce(v_sealed, false) THEN
    RAISE EXCEPTION 'journal entry % was committed without a hash seal', NEW.id USING ERRCODE = 'KX011';
  END IF;
  RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER journal_entries_sound AFTER INSERT ON journal_entries
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION app.assert_entry_sound();

-- ---------------------------------------------------------------------------
-- Hash chain
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.hex256(p text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT encode(sha256(convert_to(coalesce(p, ''), 'UTF8')), 'hex')
$$;

-- Canonical byte representation of a stored entry. Integers, UUIDs, ISO dates and
-- hex digests only — trivially reproducible outside PostgreSQL
-- (see koshai/modules/ledger/chain.py for the independent Python verifier).
CREATE FUNCTION app.ledger_canonical(p_org uuid, p_entry uuid) RETURNS bytea
LANGUAGE sql STABLE AS $$
  SELECT convert_to(
    concat_ws('|', 'v1', e.org_id::text, e.seq::text, e.entity_id::text, to_char(e.entry_date, 'YYYY-MM-DD'),
              (extract(epoch FROM e.posted_at) * 1000000)::bigint::text,
              e.entry_type, app.hex256(e.narration), coalesce(e.source_type, '-'), coalesce(e.source_id::text, '-'),
              coalesce(e.reverses_entry_id::text, '-'), e.currency::text, e.total_minor::text,
              coalesce(e.created_by::text, '-'), coalesce(e.approval_request_id::text, '-'))
    || E'\n'
    || coalesce((
      SELECT string_agg(
        concat_ws('|', l.line_no::text, l.account_id::text, l.debit_minor::text, l.credit_minor::text,
                  coalesce(l.txn_currency::text, '-'), coalesce(l.txn_amount_minor::text, '-'),
                  coalesce(l.fx_rate_e8::text, '-'), coalesce(l.cost_center_id::text, '-'),
                  coalesce(l.project_id::text, '-'), coalesce(l.sku_id::text, '-'), coalesce(l.job_id::text, '-'),
                  coalesce(l.quantity_milli::text, '-'), coalesce(l.party_type, '-'),
                  coalesce(l.party_id::text, '-'), app.hex256(l.memo)),
        E'\n' ORDER BY l.line_no)
      FROM ledger_lines l WHERE l.org_id = p_org AND l.entry_id = p_entry), ''),
    'UTF8')
  FROM journal_entries e WHERE e.org_id = p_org AND e.id = p_entry
$$;
GRANT EXECUTE ON FUNCTION app.ledger_canonical(uuid, uuid) TO koshai_app, koshai_auditor;

CREATE FUNCTION app.verify_ledger_chain()
RETURNS TABLE (ok boolean, checked bigint, first_bad_seq bigint, head_matches boolean)
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_org  uuid := app.require_org();
  v_prev bytea := '\x0000000000000000000000000000000000000000000000000000000000000000';
  v_expect bigint := 1;
  v_count bigint := 0;
  v_head chain_heads%ROWTYPE;
  r record;
BEGIN
  FOR r IN SELECT e.id, e.seq, e.prev_hash, e.entry_hash FROM journal_entries e WHERE e.org_id = v_org ORDER BY e.seq LOOP
    IF r.seq <> v_expect OR r.prev_hash <> v_prev OR r.entry_hash IS NULL
       OR r.entry_hash <> sha256(v_prev || app.ledger_canonical(v_org, r.id)) THEN
      RETURN QUERY SELECT false, v_count, least(r.seq, v_expect), false;
      RETURN;
    END IF;
    v_prev := r.entry_hash;
    v_expect := r.seq + 1;
    v_count := v_count + 1;
  END LOOP;
  SELECT * INTO v_head FROM chain_heads h WHERE h.org_id = v_org AND h.chain = 'ledger';
  -- A deleted tail is invisible to the walk above; the head row catches it.
  IF v_head.org_id IS NULL THEN
    RETURN QUERY SELECT v_count = 0, v_count, NULL::bigint, v_count = 0;
  ELSE
    RETURN QUERY SELECT v_head.seq = v_count AND v_head.hash = v_prev, v_count,
                        CASE WHEN v_head.seq = v_count AND v_head.hash = v_prev THEN NULL ELSE v_count + 1 END,
                        v_head.seq = v_count AND v_head.hash = v_prev;
  END IF;
END $$;
GRANT EXECUTE ON FUNCTION app.verify_ledger_chain() TO koshai_app, koshai_auditor;

-- ---------------------------------------------------------------------------
-- Fiscal calendar helpers
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.create_fiscal_year(p_any_date date) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org   uuid := app.require_org();
  v_month smallint;
  v_start date;
  v_end   date;
  v_fy    uuid;
  v_label text;
  i       integer;
  v_ps    date;
BEGIN
  SELECT o.fy_start_month INTO v_month FROM organizations o WHERE o.id = v_org;
  v_start := make_date(
    extract(year FROM p_any_date)::int - CASE WHEN extract(month FROM p_any_date)::int < v_month THEN 1 ELSE 0 END,
    v_month, 1);
  v_end := (v_start + interval '1 year' - interval '1 day')::date;
  SELECT f.id INTO v_fy FROM fiscal_years f WHERE f.org_id = v_org AND f.start_date = v_start;
  IF v_fy IS NOT NULL THEN RETURN v_fy; END IF;

  v_label := CASE WHEN v_month = 1 THEN 'FY ' || extract(year FROM v_start)::int
                  ELSE 'FY ' || extract(year FROM v_start)::int || '-' || lpad((extract(year FROM v_end)::int % 100)::text, 2, '0') END;
  INSERT INTO fiscal_years (org_id, label, start_date, end_date) VALUES (v_org, v_label, v_start, v_end)
  RETURNING id INTO v_fy;
  FOR i IN 0..11 LOOP
    v_ps := (v_start + make_interval(months => i))::date;
    INSERT INTO fiscal_periods (org_id, fiscal_year_id, name, start_date, end_date)
    VALUES (v_org, v_fy, to_char(v_ps, 'Mon YYYY'), v_ps, (v_ps + interval '1 month' - interval '1 day')::date);
  END LOOP;
  PERFORM app.audit('ledger.fiscal_year_created', 'fiscal_year', v_fy::text, jsonb_build_object('label', v_label));
  RETURN v_fy;
END $$;
REVOKE ALL ON FUNCTION app.create_fiscal_year(date) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.create_fiscal_year(date) TO koshai_app;

-- Period state machine: open <-> soft_closed -> locked. locked -> open needs an APPROVED
-- 'period_reopen' request for that very period (the "audited emergency re-open").
CREATE FUNCTION app.set_period_status(p_period uuid, p_status text, p_reason text DEFAULT NULL, p_approval uuid DEFAULT NULL)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org uuid := app.require_org();
  v_cur fiscal_periods%ROWTYPE;
  v_fy_status text;
BEGIN
  SELECT * INTO v_cur FROM fiscal_periods p WHERE p.org_id = v_org AND p.id = p_period FOR UPDATE;
  IF v_cur.id IS NULL THEN
    RAISE EXCEPTION 'fiscal period not found' USING ERRCODE = 'KX404';
  END IF;
  IF p_status NOT IN ('open', 'soft_closed', 'locked') THEN
    RAISE EXCEPTION 'invalid period status %', p_status USING ERRCODE = 'KX033';
  END IF;
  IF v_cur.status = p_status THEN RETURN; END IF;
  SELECT f.status INTO v_fy_status FROM fiscal_years f WHERE f.org_id = v_org AND f.id = v_cur.fiscal_year_id;

  IF v_cur.status = 'locked' THEN
    IF v_fy_status = 'closed' THEN
      RAISE EXCEPTION 'the fiscal year is closed; its periods cannot be re-opened' USING ERRCODE = 'KX033';
    END IF;
    IF coalesce(length(trim(p_reason)), 0) < 10 THEN
      RAISE EXCEPTION 're-opening a locked period requires a written reason' USING ERRCODE = 'KX033';
    END IF;
    IF NOT EXISTS (
      SELECT 1 FROM approval_requests a
       WHERE a.org_id = v_org AND a.id = p_approval AND a.status = 'approved'
         AND a.subject_type = 'period_reopen' AND a.subject_id = p_period
         AND a.resolved_at > now() - interval '24 hours') THEN
      RAISE EXCEPTION 're-opening a locked period requires a fresh approved period_reopen request'
        USING ERRCODE = 'KX034';
    END IF;
  END IF;

  UPDATE fiscal_periods SET status = p_status, status_changed_at = now(), status_changed_by = app.current_user_id()
   WHERE org_id = v_org AND id = p_period;
  INSERT INTO period_events (org_id, period_id, from_status, to_status, reason, approval_request_id, actor_user_id)
  VALUES (v_org, p_period, v_cur.status, p_status, p_reason, p_approval, app.current_user_id());
  PERFORM app.audit('ledger.period_' || p_status, 'fiscal_period', p_period::text,
                    jsonb_build_object('from', v_cur.status, 'reason', p_reason, 'approval_request_id', p_approval));
END $$;
REVOKE ALL ON FUNCTION app.set_period_status(uuid, text, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.set_period_status(uuid, text, text, uuid) TO koshai_app;

-- ---------------------------------------------------------------------------
-- THE gate. Everything that reaches the ledger passes through here.
-- p: { entity_id, entry_date, entry_type?, narration, source_type?, source_id?, currency?,
--      idempotency_key?, approval_request_id?, allow_soft_closed?, metadata?,
--      lines: [{ account_id, debit_minor?, credit_minor?, txn_currency?, txn_amount_minor?, fx_rate_e8?,
--                cost_center_id?, project_id?, sku_id?, job_id?, quantity_milli?, party_type?, party_id?, memo? }] }
-- ---------------------------------------------------------------------------
CREATE FUNCTION app._post_journal(p jsonb, p_reverses uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org     uuid := app.require_org();
  v_actor   uuid := app.current_user_id();
  v_status  text;
  v_head    chain_heads%ROWTYPE;
  v_id      uuid := gen_random_uuid();
  v_entity  uuid := (p->>'entity_id')::uuid;
  v_date    date := (p->>'entry_date')::date;
  v_type    text := coalesce(p->>'entry_type', 'standard');
  v_idem    text := nullif(p->>'idempotency_key', '');
  v_appr    uuid := nullif(p->>'approval_request_id', '')::uuid;
  v_period  fiscal_periods%ROWTYPE;
  v_existing uuid;
  v_lines   jsonb := p->'lines';
  v_line    jsonb;
  v_no      integer := 0;
  v_debit   bigint := 0;
  v_credit  bigint := 0;
  v_d       bigint;
  v_c       bigint;
  v_acct    accounts%ROWTYPE;
  v_seq     bigint;
  v_hash    bytea;
  v_latest  date;
  v_earliest date;
BEGIN
  SELECT o.status INTO v_status FROM organizations o WHERE o.id = v_org;
  IF v_status IS DISTINCT FROM 'active' THEN
    RAISE EXCEPTION 'workspace is % — the ledger is read-only', coalesce(v_status, 'unknown') USING ERRCODE = 'KX003';
  END IF;

  -- Serialise appends for this tenant. Everything below sees a stable chain head.
  INSERT INTO chain_heads (org_id, chain) VALUES (v_org, 'ledger') ON CONFLICT DO NOTHING;
  SELECT * INTO v_head FROM chain_heads h WHERE h.org_id = v_org AND h.chain = 'ledger' FOR UPDATE;

  -- Idempotent replays return the original entry (network retries can never double-post).
  IF v_idem IS NOT NULL THEN
    SELECT e.id INTO v_existing FROM journal_entries e WHERE e.org_id = v_org AND e.idempotency_key = v_idem;
    IF v_existing IS NOT NULL THEN RETURN v_existing; END IF;
  END IF;

  IF v_entity IS NULL OR v_date IS NULL OR coalesce(length(trim(p->>'narration')), 0) = 0 THEN
    RAISE EXCEPTION 'entity_id, entry_date and narration are required' USING ERRCODE = 'KX012';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM entities en WHERE en.org_id = v_org AND en.id = v_entity AND en.status = 'active') THEN
    RAISE EXCEPTION 'unknown or archived entity' USING ERRCODE = 'KX012';
  END IF;
  -- Books are segregated per legal entity across a conversion (e.g. sole proprietorship ->
  -- private limited): nothing before an entity's books start, nothing on a predecessor once its
  -- successor's books have started.
  IF EXISTS (SELECT 1 FROM entities en WHERE en.org_id = v_org AND en.id = v_entity
              AND en.books_start_date IS NOT NULL AND v_date < en.books_start_date) THEN
    RAISE EXCEPTION 'entry is dated before this entity''s books began' USING ERRCODE = 'KX016';
  END IF;
  IF EXISTS (SELECT 1 FROM entities su WHERE su.org_id = v_org AND su.converted_from_entity_id = v_entity
              AND su.books_start_date IS NOT NULL AND v_date >= su.books_start_date) THEN
    RAISE EXCEPTION 'this entity was converted; entries from that date belong to its successor' USING ERRCODE = 'KX016';
  END IF;
  IF (v_type = 'reversal') <> (p_reverses IS NOT NULL) THEN
    RAISE EXCEPTION 'reversals must be created with app.reverse_journal()' USING ERRCODE = 'KX012';
  END IF;
  IF v_date > (now() AT TIME ZONE 'Asia/Kolkata')::date + 366 THEN
    RAISE EXCEPTION 'entry date is more than a year in the future' USING ERRCODE = 'KX012';
  END IF;

  -- Dual control is a storage rule, not an API courtesy.
  IF v_appr IS NOT NULL THEN
    IF NOT EXISTS (SELECT 1 FROM approval_requests a
                    WHERE a.org_id = v_org AND a.id = v_appr AND a.status = 'approved') THEN
      RAISE EXCEPTION 'approval request is missing or not approved' USING ERRCODE = 'KX040';
    END IF;
  ELSIF app.controlling_member_count() > 1
        OR (v_actor IS NOT NULL AND NOT app.is_controlling_member(v_actor)) THEN
    -- Unapproved postings are only possible for the sole controlling member of a solo
    -- workspace (or its own system jobs). A preparer can never post their own work.
    RAISE EXCEPTION 'dual control: posting requires an approved approval request' USING ERRCODE = 'KX040';
  END IF;

  -- Fiscal period: create forward years on demand, never silently open the past.
  SELECT * INTO v_period FROM fiscal_periods fp
   WHERE fp.org_id = v_org AND v_date BETWEEN fp.start_date AND fp.end_date;
  IF v_period.id IS NULL THEN
    SELECT max(f.end_date), min(f.start_date) INTO v_latest, v_earliest FROM fiscal_years f WHERE f.org_id = v_org;
    IF v_latest IS NULL OR v_date > v_latest THEN
      PERFORM app.create_fiscal_year(v_date);
      SELECT * INTO v_period FROM fiscal_periods fp
       WHERE fp.org_id = v_org AND v_date BETWEEN fp.start_date AND fp.end_date;
    END IF;
    IF v_period.id IS NULL THEN
      RAISE EXCEPTION 'no fiscal period covers %; create the fiscal year first', v_date USING ERRCODE = 'KX030';
    END IF;
  END IF;
  IF v_period.status = 'locked' THEN
    RAISE EXCEPTION 'period % is locked; backdated postings need an audited re-open', v_period.name
      USING ERRCODE = 'KX031';
  ELSIF v_period.status = 'soft_closed' AND NOT coalesce((p->>'allow_soft_closed')::boolean, false) THEN
    RAISE EXCEPTION 'period % is soft-closed; only period managers may post adjustments', v_period.name
      USING ERRCODE = 'KX031';
  END IF;

  IF v_lines IS NULL OR jsonb_typeof(v_lines) <> 'array' OR jsonb_array_length(v_lines) < 2 THEN
    RAISE EXCEPTION 'a journal entry needs at least two lines' USING ERRCODE = 'KX011';
  END IF;
  IF jsonb_array_length(v_lines) > 2000 THEN
    RAISE EXCEPTION 'a journal entry may not exceed 2000 lines' USING ERRCODE = 'KX012';
  END IF;

  v_seq := v_head.seq + 1;
  INSERT INTO journal_entries (id, org_id, seq, entity_id, entry_date, period_id, entry_type, narration,
                               source_type, source_id, reverses_entry_id, currency, total_minor, created_by,
                               approval_request_id, idempotency_key, metadata, prev_hash)
  VALUES (v_id, v_org, v_seq, v_entity, v_date, v_period.id, v_type, trim(p->>'narration'),
          nullif(p->>'source_type', ''), nullif(p->>'source_id', '')::uuid, p_reverses,
          coalesce(nullif(p->>'currency', ''), 'INR'),
          (SELECT coalesce(sum(coalesce((x->>'debit_minor')::bigint, 0)), 0) FROM jsonb_array_elements(v_lines) x),
          v_actor, v_appr, v_idem, coalesce(p->'metadata', '{}'::jsonb), v_head.hash);

  FOR v_line IN SELECT * FROM jsonb_array_elements(v_lines) LOOP
    v_no := v_no + 1;
    v_d := coalesce((v_line->>'debit_minor')::bigint, 0);
    v_c := coalesce((v_line->>'credit_minor')::bigint, 0);
    SELECT * INTO v_acct FROM accounts a WHERE a.org_id = v_org AND a.id = (v_line->>'account_id')::uuid;
    IF v_acct.id IS NULL THEN
      RAISE EXCEPTION 'line %: unknown account', v_no USING ERRCODE = 'KX013';
    END IF;
    IF NOT v_acct.is_postable OR NOT v_acct.is_active THEN
      RAISE EXCEPTION 'line %: account % is not open for posting', v_no, v_acct.code USING ERRCODE = 'KX013';
    END IF;
    IF v_line->>'cost_center_id' IS NOT NULL AND NOT EXISTS (
         SELECT 1 FROM org_nodes n WHERE n.org_id = v_org AND n.id = (v_line->>'cost_center_id')::uuid AND n.status = 'active') THEN
      RAISE EXCEPTION 'line %: cost centre is locked, archived or unknown', v_no USING ERRCODE = 'KX014';
    END IF;
    INSERT INTO ledger_lines (org_id, entry_id, line_no, account_id, debit_minor, credit_minor,
                              txn_currency, txn_amount_minor, fx_rate_e8,
                              cost_center_id, project_id, sku_id, job_id, quantity_milli,
                              party_type, party_id, memo, entity_id, entry_date, entry_type)
    VALUES (v_org, v_id, v_no, v_acct.id, v_d, v_c,
            nullif(v_line->>'txn_currency', ''), (v_line->>'txn_amount_minor')::bigint, (v_line->>'fx_rate_e8')::bigint,
            (v_line->>'cost_center_id')::uuid, (v_line->>'project_id')::uuid, (v_line->>'sku_id')::uuid,
            (v_line->>'job_id')::uuid, (v_line->>'quantity_milli')::bigint,
            nullif(v_line->>'party_type', ''), (v_line->>'party_id')::uuid, nullif(v_line->>'memo', ''),
            v_entity, v_date, v_type);
    v_debit := v_debit + v_d;
    v_credit := v_credit + v_c;
  END LOOP;

  IF v_debit <> v_credit OR v_debit <= 0 THEN
    RAISE EXCEPTION 'entry does not balance: debits % ≠ credits % (paise)', v_debit, v_credit USING ERRCODE = 'KX011';
  END IF;

  v_hash := sha256(v_head.hash || app.ledger_canonical(v_org, v_id));
  UPDATE journal_entries SET entry_hash = v_hash WHERE org_id = v_org AND id = v_id;
  UPDATE chain_heads SET seq = v_seq, hash = v_hash WHERE org_id = v_org AND chain = 'ledger';

  PERFORM app.audit('ledger.entry_posted', 'journal_entry', v_id::text,
                    jsonb_build_object('seq', v_seq, 'total_minor', v_debit, 'entry_type', v_type,
                                       'entry_date', v_date, 'source_type', p->>'source_type',
                                       'hash', encode(v_hash, 'hex')));
  INSERT INTO events (org_id, type, payload)
  VALUES (v_org, 'ledger.entry_posted',
          jsonb_build_object('entry_id', v_id, 'seq', v_seq, 'total_minor', v_debit, 'entry_type', v_type,
                             'entry_date', v_date, 'source_type', p->>'source_type', 'source_id', p->>'source_id'));
  RETURN v_id;
END $$;
REVOKE ALL ON FUNCTION app._post_journal(jsonb, uuid) FROM PUBLIC;

CREATE FUNCTION app.post_journal(p jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  RETURN app._post_journal(p, NULL);
END $$;
REVOKE ALL ON FUNCTION app.post_journal(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.post_journal(jsonb) TO koshai_app;

-- Mirror-image reversal. The database builds the lines; callers cannot "almost" reverse.
CREATE FUNCTION app.reverse_journal(
  p_entry uuid, p_date date, p_reason text, p_idempotency_key text DEFAULT NULL,
  p_approval uuid DEFAULT NULL, p_allow_soft_closed boolean DEFAULT false
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org  uuid := app.require_org();
  v_orig journal_entries%ROWTYPE;
  v_existing uuid;
  v_payload jsonb;
BEGIN
  SELECT * INTO v_orig FROM journal_entries e WHERE e.org_id = v_org AND e.id = p_entry;
  IF v_orig.id IS NULL THEN
    RAISE EXCEPTION 'journal entry not found' USING ERRCODE = 'KX404';
  END IF;
  IF p_idempotency_key IS NOT NULL THEN
    SELECT e.id INTO v_existing FROM journal_entries e WHERE e.org_id = v_org AND e.idempotency_key = p_idempotency_key;
    IF v_existing IS NOT NULL THEN RETURN v_existing; END IF;
  END IF;
  IF v_orig.entry_type = 'reversal' THEN
    RAISE EXCEPTION 'a reversal cannot be reversed; re-post the original entry instead' USING ERRCODE = 'KX015';
  END IF;
  IF EXISTS (SELECT 1 FROM journal_entries e WHERE e.org_id = v_org AND e.reverses_entry_id = p_entry) THEN
    RAISE EXCEPTION 'entry has already been reversed' USING ERRCODE = 'KX015';
  END IF;
  IF coalesce(length(trim(p_reason)), 0) < 3 THEN
    RAISE EXCEPTION 'a reversal needs a reason' USING ERRCODE = 'KX012';
  END IF;
  IF p_date < v_orig.entry_date THEN
    RAISE EXCEPTION 'a reversal cannot be dated before the entry it reverses' USING ERRCODE = 'KX012';
  END IF;

  v_payload := jsonb_build_object(
    'entity_id', v_orig.entity_id, 'entry_date', p_date, 'entry_type', 'reversal',
    'narration', left('Reversal of #' || v_orig.seq || ': ' || trim(p_reason), 1000),
    'source_type', v_orig.source_type, 'source_id', v_orig.source_id, 'currency', v_orig.currency,
    'idempotency_key', p_idempotency_key, 'approval_request_id', p_approval,
    'allow_soft_closed', p_allow_soft_closed,
    'metadata', jsonb_build_object('reverses_seq', v_orig.seq, 'reason', trim(p_reason)),
    'lines', (
      SELECT jsonb_agg(jsonb_strip_nulls(jsonb_build_object(
               'account_id', l.account_id, 'debit_minor', l.credit_minor, 'credit_minor', l.debit_minor,
               'txn_currency', l.txn_currency, 'txn_amount_minor', l.txn_amount_minor, 'fx_rate_e8', l.fx_rate_e8,
               'cost_center_id', CASE WHEN n.status = 'active' THEN l.cost_center_id END,
               'project_id', l.project_id, 'sku_id', l.sku_id, 'job_id', l.job_id,
               'quantity_milli', -l.quantity_milli, 'party_type', l.party_type, 'party_id', l.party_id,
               'memo', l.memo)) ORDER BY l.line_no)
        FROM ledger_lines l
        LEFT JOIN org_nodes n ON n.org_id = l.org_id AND n.id = l.cost_center_id
       WHERE l.org_id = v_org AND l.entry_id = p_entry));
  RETURN app._post_journal(v_payload, p_entry);
END $$;
REVOKE ALL ON FUNCTION app.reverse_journal(uuid, date, text, text, uuid, boolean) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.reverse_journal(uuid, date, text, text, uuid, boolean) TO koshai_app;

-- Marks a fiscal year closed once its closing entry is posted and every period is locked.
CREATE FUNCTION app.mark_fiscal_year_closed(p_fy uuid, p_closing_entry uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org uuid := app.require_org();
BEGIN
  IF EXISTS (SELECT 1 FROM fiscal_periods p WHERE p.org_id = v_org AND p.fiscal_year_id = p_fy AND p.status <> 'locked') THEN
    RAISE EXCEPTION 'every period must be locked before the year can be closed' USING ERRCODE = 'KX033';
  END IF;
  IF p_closing_entry IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM journal_entries e WHERE e.org_id = v_org AND e.id = p_closing_entry AND e.entry_type = 'closing') THEN
    RAISE EXCEPTION 'closing entry not found' USING ERRCODE = 'KX404';
  END IF;
  UPDATE fiscal_years SET status = 'closed', closing_entry_id = p_closing_entry, closed_at = now()
   WHERE org_id = v_org AND id = p_fy AND status = 'open';
  IF NOT FOUND THEN
    RAISE EXCEPTION 'fiscal year not found or already closed' USING ERRCODE = 'KX033';
  END IF;
  PERFORM app.audit('ledger.fiscal_year_closed', 'fiscal_year', p_fy::text,
                    jsonb_build_object('closing_entry_id', p_closing_entry));
END $$;
REVOKE ALL ON FUNCTION app.mark_fiscal_year_closed(uuid, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.mark_fiscal_year_closed(uuid, uuid) TO koshai_app;

-- ---------------------------------------------------------------------------
-- Deterministic reporting primitives (SECURITY INVOKER: RLS applies to callers)
-- ---------------------------------------------------------------------------
-- Net movement per account in [p_from, p_to]. p_from NULL = since inception.
CREATE FUNCTION app.account_movements(
  p_from date, p_to date, p_entity uuid DEFAULT NULL, p_cost_center uuid DEFAULT NULL,
  p_exclude_closing boolean DEFAULT false, p_project uuid DEFAULT NULL, p_sku uuid DEFAULT NULL
) RETURNS TABLE (account_id uuid, debit_minor bigint, credit_minor bigint, line_count bigint)
LANGUAGE sql STABLE AS $$
  SELECT l.account_id, sum(l.debit_minor)::bigint, sum(l.credit_minor)::bigint, count(*)
    FROM ledger_lines l
   WHERE l.org_id = app.current_org()
     AND (p_from IS NULL OR l.entry_date >= p_from)
     AND l.entry_date <= p_to
     AND (p_entity IS NULL OR l.entity_id = p_entity)
     AND (p_cost_center IS NULL OR l.cost_center_id = p_cost_center)
     AND (p_project IS NULL OR l.project_id = p_project)
     AND (p_sku IS NULL OR l.sku_id = p_sku)
     AND (NOT p_exclude_closing OR l.entry_type <> 'closing')
   GROUP BY l.account_id
$$;
GRANT EXECUTE ON FUNCTION app.account_movements(date, date, uuid, uuid, boolean, uuid, uuid) TO koshai_app, koshai_auditor;

-- Direct-method cash flow: for every entry that moves cash, each non-cash line explains part of
-- the movement and is bucketed by its account. Transfers between cash accounts net to nothing.
CREATE FUNCTION app.cash_flow_lines(p_from date, p_to date, p_entity uuid DEFAULT NULL)
RETURNS TABLE (cash_flow_category text, account_id uuid, inflow_minor bigint, outflow_minor bigint)
LANGUAGE sql STABLE AS $$
  WITH cash_entries AS (
    SELECT DISTINCT l.entry_id
      FROM ledger_lines l JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id
     WHERE l.org_id = app.current_org() AND a.is_cash
       AND l.entry_date BETWEEN p_from AND p_to
       AND (p_entity IS NULL OR l.entity_id = p_entity)
  )
  SELECT a.cash_flow_category, l.account_id,
         sum(l.credit_minor)::bigint AS inflow_minor,     -- counterpart credit = cash came in
         sum(l.debit_minor)::bigint  AS outflow_minor     -- counterpart debit  = cash went out
    FROM ledger_lines l
    JOIN cash_entries c ON c.entry_id = l.entry_id
    JOIN accounts a ON a.org_id = l.org_id AND a.id = l.account_id
   WHERE l.org_id = app.current_org() AND NOT a.is_cash
   GROUP BY a.cash_flow_category, l.account_id
$$;
GRANT EXECUTE ON FUNCTION app.cash_flow_lines(date, date, uuid) TO koshai_app, koshai_auditor;

-- ---------------------------------------------------------------------------
-- Management accounting: budgets and FX reference rates
-- ---------------------------------------------------------------------------
CREATE TABLE budgets (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  account_id     uuid NOT NULL,
  cost_center_id uuid,
  month          date NOT NULL CHECK (extract(day FROM month) = 1),
  amount_minor   bigint NOT NULL,
  note           text,
  updated_by     uuid,
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id)
);
CREATE UNIQUE INDEX budgets_cell ON budgets (org_id, account_id, coalesce(cost_center_id, '00000000-0000-0000-0000-000000000000'::uuid), month);
SELECT app.enable_tenant_rls('public.budgets');

CREATE TABLE fx_rates (
  org_id     uuid NOT NULL REFERENCES organizations(id),
  currency   char(3) NOT NULL,
  rate_date  date NOT NULL,
  rate_e8    bigint NOT NULL CHECK (rate_e8 > 0),   -- INR per 1 unit of currency, x 10^8
  source     text NOT NULL DEFAULT 'manual',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, currency, rate_date)
);
SELECT app.enable_tenant_rls('public.fx_rates');

-- Draft journals awaiting approval. Only these are editable; the ledger never is.
CREATE TABLE journal_proposals (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  kind                text NOT NULL DEFAULT 'journal' CHECK (kind IN ('journal', 'reversal')),
  payload             jsonb NOT NULL,          -- validated JournalInput (or reversal request)
  status              text NOT NULL DEFAULT 'pending'
                        CHECK (status IN ('pending', 'posted', 'rejected', 'cancelled', 'failed')),
  approval_request_id uuid,
  posted_entry_id     uuid,
  created_by          uuid NOT NULL REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id)
);
CREATE INDEX journal_proposals_status ON journal_proposals (org_id, status, created_at DESC);
CREATE TRIGGER journal_proposals_touch BEFORE UPDATE ON journal_proposals
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.journal_proposals');
