-- =============================================================================
-- 0001 · Foundation: context helpers, tenancy, identity, RBAC, audit, plumbing
-- -----------------------------------------------------------------------------
-- Conventions every later migration MUST follow:
--   * Tenant tables carry org_id uuid NOT NULL, a UNIQUE (org_id, id) key, and
--     child tables reference parents with COMPOSITE foreign keys
--     (org_id, parent_id) -> parent (org_id, id). This makes cross-tenant
--     references unrepresentable (BOLA/IDOR defence at the storage layer).
--   * After CREATE TABLE call  SELECT app.enable_tenant_rls('public.<table>');
--     (optionally with mode 'append_only' or 'read_only', see below).
--   * Money is BIGINT minor units (paise). Never float, never NUMERIC rupees.
--   * Business-rule violations are raised with SQLSTATE class 'KX' so the API
--     can map them to stable error codes (see koshai/core/errors.py).
--   * Runs as role koshai_owner (NOBYPASSRLS). RLS is FORCED, so even
--     SECURITY DEFINER functions stay confined to app.current_org().
-- =============================================================================

CREATE SCHEMA IF NOT EXISTS app;
GRANT USAGE ON SCHEMA app TO koshai_app, koshai_auth, koshai_auditor;
GRANT USAGE ON SCHEMA public TO koshai_app, koshai_auth, koshai_auditor;

-- ---------------------------------------------------------------------------
-- Request context (transaction-scoped GUCs set by the API via set_config(..., true))
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.current_org() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT nullif(current_setting('app.current_org_id', true), '')::uuid
$$;

CREATE FUNCTION app.current_user_id() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT nullif(current_setting('app.current_user_id', true), '')::uuid
$$;

CREATE FUNCTION app.ctx(p_key text) RETURNS text
LANGUAGE sql STABLE PARALLEL SAFE AS $$
  SELECT nullif(current_setting('app.' || p_key, true), '')
$$;

CREATE FUNCTION app.require_org() RETURNS uuid
LANGUAGE plpgsql STABLE AS $$
DECLARE v uuid := app.current_org();
BEGIN
  IF v IS NULL THEN
    RAISE EXCEPTION 'tenant context is not set' USING ERRCODE = 'KX001';
  END IF;
  RETURN v;
END $$;

CREATE FUNCTION app.touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  NEW.updated_at := now();
  RETURN NEW;
END $$;

CREATE FUNCTION app.forbid_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% on % is forbidden: table is append-only', TG_OP, TG_TABLE_NAME
    USING ERRCODE = 'KX010';
END $$;

-- ---------------------------------------------------------------------------
-- RLS helper. mode:
--   'standard'    app: SELECT/INSERT/UPDATE/DELETE          auditor: SELECT
--   'append_only' app: SELECT/INSERT (+ immutability triggers) auditor: SELECT
--   'read_only'   app: SELECT (writes only through SECURITY DEFINER functions)
--   'private'     like 'standard' but invisible to the auditor role
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.enable_tenant_rls(p_table regclass, p_mode text DEFAULT 'standard')
RETURNS void LANGUAGE plpgsql AS $$
DECLARE
  v_name text := (SELECT relname FROM pg_class WHERE oid = p_table);
BEGIN
  IF p_mode NOT IN ('standard', 'append_only', 'read_only', 'private') THEN
    RAISE EXCEPTION 'unknown rls mode %', p_mode;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = p_table AND attname = 'org_id' AND NOT attisdropped) THEN
    RAISE EXCEPTION 'table % has no org_id column', p_table;
  END IF;

  EXECUTE format('ALTER TABLE %s ENABLE ROW LEVEL SECURITY', p_table);
  EXECUTE format('ALTER TABLE %s FORCE ROW LEVEL SECURITY', p_table);
  EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %s', p_table);
  EXECUTE format(
    'CREATE POLICY tenant_isolation ON %s USING (org_id = app.current_org()) WITH CHECK (org_id = app.current_org())',
    p_table);

  EXECUTE format('REVOKE ALL ON %s FROM koshai_app, koshai_auditor, koshai_auth', p_table);
  IF p_mode IN ('standard', 'private') THEN
    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO koshai_app', p_table);
  ELSIF p_mode = 'append_only' THEN
    EXECUTE format('GRANT SELECT, INSERT ON %s TO koshai_app', p_table);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', v_name || '_immutable', p_table);
    EXECUTE format(
      'CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %s FOR EACH ROW EXECUTE FUNCTION app.forbid_mutation()',
      v_name || '_immutable', p_table);
    EXECUTE format('DROP TRIGGER IF EXISTS %I ON %s', v_name || '_no_truncate', p_table);
    EXECUTE format(
      'CREATE TRIGGER %I BEFORE TRUNCATE ON %s FOR EACH STATEMENT EXECUTE FUNCTION app.forbid_mutation()',
      v_name || '_no_truncate', p_table);
  ELSE
    EXECUTE format('GRANT SELECT ON %s TO koshai_app', p_table);
  END IF;
  IF p_mode <> 'private' THEN
    EXECUTE format('GRANT SELECT ON %s TO koshai_auditor', p_table);
  END IF;
END $$;

-- ---------------------------------------------------------------------------
-- Organizations (tenants) and legal entities
-- ---------------------------------------------------------------------------
CREATE TABLE organizations (
  id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name             text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  mode             text NOT NULL DEFAULT 'solo' CHECK (mode IN ('solo', 'enterprise')),
  status           text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'frozen', 'offboarded')),
  frozen_reason    text,
  base_currency    char(3) NOT NULL DEFAULT 'INR',
  country          char(2) NOT NULL DEFAULT 'IN',
  fy_start_month   smallint NOT NULL DEFAULT 4 CHECK (fy_start_month BETWEEN 1 AND 12),
  industry         text,
  -- Per-tenant data-encryption key, wrapped by the platform KEK (KMS). Destroying
  -- this value crypto-shreds every encrypted field of the tenant (offboarding).
  dek_wrapped      bytea,
  escalation_proxy_user_id uuid,
  settings         jsonb NOT NULL DEFAULT '{}',
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER organizations_touch BEFORE UPDATE ON organizations
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

ALTER TABLE organizations ENABLE ROW LEVEL SECURITY;
ALTER TABLE organizations FORCE ROW LEVEL SECURITY;
CREATE POLICY org_self ON organizations USING (id = app.current_org()) WITH CHECK (id = app.current_org());
CREATE POLICY org_auth ON organizations FOR SELECT TO koshai_auth USING (true);
GRANT SELECT ON organizations TO koshai_app, koshai_auditor, koshai_auth;
GRANT UPDATE (name, industry, fy_start_month, escalation_proxy_user_id, settings, dek_wrapped)
  ON organizations TO koshai_app;

CREATE TABLE entities (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  name               text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  legal_name         text,
  entity_type        text NOT NULL DEFAULT 'pvt_ltd'
                       CHECK (entity_type IN ('sole_prop', 'partnership', 'llp', 'opc', 'pvt_ltd', 'public_ltd', 'huf', 'trust', 'other')),
  state_code         text,                -- ISO 3166-2:IN subdivision, e.g. 'KA', 'MH'
  gstin              text,
  pan_enc            bytea,               -- envelope-encrypted, never plaintext
  cin                text,
  incorporated_on    date,
  parent_entity_id   uuid,
  converted_from_entity_id uuid,          -- e.g. sole prop -> pvt ltd: books are segregated per entity
  books_start_date   date,
  is_default         boolean NOT NULL DEFAULT false,
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, parent_entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, converted_from_entity_id) REFERENCES entities (org_id, id)
);
CREATE UNIQUE INDEX entities_one_default ON entities (org_id) WHERE is_default;
CREATE TRIGGER entities_touch BEFORE UPDATE ON entities FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.entities');

-- ---------------------------------------------------------------------------
-- Identity. `users` is global (one person, many workspaces). Secrets live in
-- user_secrets, which only the dedicated koshai_auth role can touch: a SQL
-- injection in tenant-facing code cannot reach password hashes or TOTP seeds.
-- ---------------------------------------------------------------------------
CREATE TABLE users (
  id                uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email             text NOT NULL,
  email_normalized  text NOT NULL UNIQUE,
  full_name         text NOT NULL CHECK (length(full_name) BETWEEN 1 AND 200),
  status            text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
  email_verified_at timestamptz,
  mfa_enrolled_at   timestamptz,
  locale            text NOT NULL DEFAULT 'en-IN',
  created_at        timestamptz NOT NULL DEFAULT now(),
  updated_at        timestamptz NOT NULL DEFAULT now()
);
CREATE TRIGGER users_touch BEFORE UPDATE ON users FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

CREATE TABLE user_secrets (
  user_id             uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  password_hash       text NOT NULL,                 -- argon2id
  password_changed_at timestamptz NOT NULL DEFAULT now(),
  totp_secret_enc     bytea,                         -- AES-256-GCM under platform KEK
  totp_pending_enc    bytea,                         -- during enrolment, before first valid code
  totp_last_step      bigint,                        -- replay protection: last accepted time-step
  failed_attempts     integer NOT NULL DEFAULT 0,
  locked_until        timestamptz,
  updated_at          timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE recovery_codes (
  id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash  bytea NOT NULL,                         -- SHA-256(pepper || code)
  used_at    timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (user_id, code_hash)
);

CREATE TABLE roles (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  key         text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{1,40}$'),
  name        text NOT NULL,
  description text,
  is_system   boolean NOT NULL DEFAULT false,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, key)
);
SELECT app.enable_tenant_rls('public.roles');
CREATE POLICY roles_auth ON roles FOR SELECT TO koshai_auth USING (true);
GRANT SELECT ON roles TO koshai_auth;

CREATE TABLE role_permissions (
  org_id     uuid NOT NULL,
  role_id    uuid NOT NULL,
  permission text NOT NULL,
  PRIMARY KEY (role_id, permission),
  FOREIGN KEY (org_id, role_id) REFERENCES roles (org_id, id) ON DELETE CASCADE
);
SELECT app.enable_tenant_rls('public.role_permissions');
CREATE POLICY role_permissions_auth ON role_permissions FOR SELECT TO koshai_auth USING (true);
GRANT SELECT ON role_permissions TO koshai_auth;

CREATE TABLE memberships (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  user_id       uuid NOT NULL REFERENCES users(id),
  role_id       uuid NOT NULL,
  status        text NOT NULL DEFAULT 'active' CHECK (status IN ('invited', 'active', 'suspended', 'removed')),
  -- ABAC attributes
  entity_scope  uuid[],                -- NULL = all entities
  approval_limit_minor bigint,         -- NULL = governed by policies only
  expires_at    timestamptz,           -- time-boxed access (external auditors)
  invited_by    uuid REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, user_id),
  FOREIGN KEY (org_id, role_id) REFERENCES roles (org_id, id)
);
CREATE INDEX memberships_user ON memberships (user_id);
CREATE TRIGGER memberships_touch BEFORE UPDATE ON memberships FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.memberships');
CREATE POLICY memberships_auth ON memberships FOR SELECT TO koshai_auth USING (true);
GRANT SELECT ON memberships TO koshai_auth;

-- users: tenant code sees itself and co-members of the current org; nothing else.
ALTER TABLE users ENABLE ROW LEVEL SECURITY;
ALTER TABLE users FORCE ROW LEVEL SECURITY;
CREATE POLICY users_auth ON users TO koshai_auth USING (true) WITH CHECK (true);
CREATE POLICY users_owner ON users TO koshai_owner USING (true) WITH CHECK (true);
CREATE POLICY users_visible ON users FOR SELECT TO koshai_app, koshai_auditor USING (
  id = app.current_user_id()
  OR EXISTS (SELECT 1 FROM memberships m WHERE m.user_id = users.id AND m.org_id = app.current_org())
);
CREATE POLICY users_self_update ON users FOR UPDATE TO koshai_app
  USING (id = app.current_user_id()) WITH CHECK (id = app.current_user_id());
GRANT SELECT ON users TO koshai_app, koshai_auditor;
GRANT UPDATE (full_name, locale) ON users TO koshai_app;
GRANT SELECT, INSERT, UPDATE ON users TO koshai_auth;
GRANT SELECT, INSERT, UPDATE, DELETE ON user_secrets, recovery_codes TO koshai_auth;

-- ---------------------------------------------------------------------------
-- Sessions, pre-auth challenges, login telemetry, API keys (koshai_auth only)
-- ---------------------------------------------------------------------------
CREATE TABLE sessions (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id             uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  org_id              uuid REFERENCES organizations(id),
  token_hash          bytea NOT NULL UNIQUE,         -- SHA-256 of the opaque cookie token
  created_at          timestamptz NOT NULL DEFAULT now(),
  last_seen_at        timestamptz NOT NULL DEFAULT now(),
  idle_expires_at     timestamptz NOT NULL,
  absolute_expires_at timestamptz NOT NULL,
  mfa_verified_at     timestamptz NOT NULL,          -- every session is born from a TOTP check
  step_up_at          timestamptz,                   -- last fresh TOTP re-verification
  ip                  inet,
  user_agent          text,
  device_label        text,
  revoked_at          timestamptz,
  revoked_reason      text
);
CREATE INDEX sessions_user_active ON sessions (user_id) WHERE revoked_at IS NULL;

CREATE TABLE auth_challenges (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id      uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash   bytea NOT NULL UNIQUE,
  purpose      text NOT NULL CHECK (purpose IN ('mfa_verify', 'mfa_enroll', 'password_reset')),
  attempts     integer NOT NULL DEFAULT 0,
  ip           inet,
  user_agent   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  expires_at   timestamptz NOT NULL,
  consumed_at  timestamptz
);

CREATE TABLE login_events (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  user_id     uuid REFERENCES users(id) ON DELETE SET NULL,
  email_hash  bytea,                                 -- SHA-256(pepper || normalized email); no raw PII for unknown users
  event       text NOT NULL,
  success     boolean NOT NULL,
  ip          inet,
  user_agent  text,
  detail      jsonb NOT NULL DEFAULT '{}',
  at          timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX login_events_user_at ON login_events (user_id, at DESC);
CREATE INDEX login_events_ip_at ON login_events (ip, at DESC);

CREATE TABLE api_keys (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id       uuid NOT NULL REFERENCES organizations(id),
  created_by   uuid NOT NULL REFERENCES users(id),
  name         text NOT NULL,
  prefix       text NOT NULL UNIQUE,                 -- public identifier shown in UI
  key_hash     bytea NOT NULL,                       -- SHA-256 of the secret part
  scopes       text[] NOT NULL DEFAULT '{}',
  last_used_at timestamptz,
  last_used_ip inet,
  expires_at   timestamptz,
  revoked_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX api_keys_org ON api_keys (org_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON sessions, auth_challenges, api_keys TO koshai_auth;
GRANT SELECT, INSERT ON login_events TO koshai_auth;

-- ---------------------------------------------------------------------------
-- Hash-chain heads (one row per org per chain) — serialises appends per tenant
-- ---------------------------------------------------------------------------
CREATE TABLE chain_heads (
  org_id uuid NOT NULL REFERENCES organizations(id),
  chain  text NOT NULL CHECK (chain IN ('ledger', 'audit')),
  seq    bigint NOT NULL DEFAULT 0,
  hash   bytea NOT NULL DEFAULT '\x0000000000000000000000000000000000000000000000000000000000000000',
  PRIMARY KEY (org_id, chain)
);
SELECT app.enable_tenant_rls('public.chain_heads', 'read_only');

-- ---------------------------------------------------------------------------
-- Tamper-evident audit log (append-only, SHA-256 chained per tenant)
-- ---------------------------------------------------------------------------
CREATE TABLE audit_log (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  seq           bigint NOT NULL,
  at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  actor_user_id uuid,
  actor_kind    text NOT NULL DEFAULT 'user',       -- user | api_key | system | auditor | webhook
  action        text NOT NULL,
  subject_type  text,
  subject_id    text,
  detail        jsonb NOT NULL DEFAULT '{}',
  ip            inet,
  request_id    text,
  session_id    uuid,
  prev_hash     bytea NOT NULL,
  hash          bytea NOT NULL,
  UNIQUE (org_id, seq)
);
CREATE INDEX audit_log_org_at ON audit_log (org_id, at DESC);
CREATE INDEX audit_log_subject ON audit_log (org_id, subject_type, subject_id);
SELECT app.enable_tenant_rls('public.audit_log', 'append_only');
REVOKE INSERT ON audit_log FROM koshai_app;   -- writes only through app.audit()

CREATE FUNCTION app.audit_canonical(
  p_org uuid, p_seq bigint, p_at timestamptz, p_actor uuid, p_kind text,
  p_action text, p_subject_type text, p_subject_id text, p_detail jsonb
) RETURNS bytea LANGUAGE sql IMMUTABLE AS $$
  SELECT convert_to(concat_ws('|',
    p_org::text, p_seq::text, (extract(epoch FROM p_at) * 1000000)::bigint::text,
    coalesce(p_actor::text, '-'), p_kind, p_action,
    coalesce(p_subject_type, '-'), coalesce(p_subject_id, '-'),
    encode(sha256(convert_to(p_detail::text, 'UTF8')), 'hex')), 'UTF8')
$$;

CREATE FUNCTION app.audit(
  p_action text, p_subject_type text DEFAULT NULL, p_subject_id text DEFAULT NULL, p_detail jsonb DEFAULT '{}'
) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org   uuid := app.require_org();
  v_head  chain_heads%ROWTYPE;
  v_seq   bigint;
  v_at    timestamptz := clock_timestamp();
  v_actor uuid := app.current_user_id();
  v_kind  text := coalesce(app.ctx('actor_kind'), 'system');
  v_hash  bytea;
  v_id    bigint;
BEGIN
  INSERT INTO chain_heads (org_id, chain) VALUES (v_org, 'audit') ON CONFLICT DO NOTHING;
  SELECT * INTO v_head FROM chain_heads WHERE org_id = v_org AND chain = 'audit' FOR UPDATE;
  v_seq := v_head.seq + 1;
  v_hash := sha256(v_head.hash || app.audit_canonical(
    v_org, v_seq, v_at, v_actor, v_kind, p_action, p_subject_type, p_subject_id, coalesce(p_detail, '{}')));
  INSERT INTO audit_log (org_id, seq, at, actor_user_id, actor_kind, action, subject_type, subject_id,
                         detail, ip, request_id, session_id, prev_hash, hash)
  VALUES (v_org, v_seq, v_at, v_actor, v_kind, p_action, p_subject_type, p_subject_id,
          coalesce(p_detail, '{}'), nullif(app.ctx('request_ip'), '')::inet, app.ctx('request_id'),
          nullif(app.ctx('session_id'), '')::uuid, v_head.hash, v_hash)
  RETURNING id INTO v_id;
  UPDATE chain_heads SET seq = v_seq, hash = v_hash WHERE org_id = v_org AND chain = 'audit';
  RETURN v_id;
END $$;
REVOKE ALL ON FUNCTION app.audit(text, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.audit(text, text, text, jsonb) TO koshai_app, koshai_auditor;

-- Recomputes the audit chain for the current tenant. Returns the first broken seq, if any.
CREATE FUNCTION app.verify_audit_chain()
RETURNS TABLE (ok boolean, checked bigint, first_bad_seq bigint, head_matches boolean)
LANGUAGE plpgsql STABLE AS $$
DECLARE
  v_org  uuid := app.require_org();
  v_prev bytea := '\x0000000000000000000000000000000000000000000000000000000000000000';
  v_expect_seq bigint := 1;
  v_count bigint := 0;
  r record;
  v_calc bytea;
  v_head_hash bytea;
BEGIN
  FOR r IN SELECT * FROM audit_log a WHERE a.org_id = v_org ORDER BY a.seq LOOP
    v_calc := sha256(v_prev || app.audit_canonical(
      r.org_id, r.seq, r.at, r.actor_user_id, r.actor_kind, r.action, r.subject_type, r.subject_id, r.detail));
    IF r.seq <> v_expect_seq OR r.prev_hash <> v_prev OR r.hash <> v_calc THEN
      RETURN QUERY SELECT false, v_count, least(r.seq, v_expect_seq), false;
      RETURN;
    END IF;
    v_prev := r.hash;
    v_expect_seq := r.seq + 1;
    v_count := v_count + 1;
  END LOOP;
  SELECT h.hash INTO v_head_hash FROM chain_heads h WHERE h.org_id = v_org AND h.chain = 'audit';
  RETURN QUERY SELECT (v_head_hash IS NULL AND v_count = 0) OR v_head_hash = v_prev, v_count, NULL::bigint,
                      (v_head_hash IS NULL AND v_count = 0) OR v_head_hash = v_prev;
END $$;
GRANT EXECUTE ON FUNCTION app.verify_audit_chain() TO koshai_app, koshai_auditor;

-- ---------------------------------------------------------------------------
-- Security telemetry (feeds the Trust Console and automated containment)
-- ---------------------------------------------------------------------------
CREATE TABLE security_events (
  id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id     uuid NOT NULL REFERENCES organizations(id),
  at         timestamptz NOT NULL DEFAULT now(),
  kind       text NOT NULL,          -- rls_violation | new_device | mass_export | bank_change_attempt | chain_mismatch | ...
  severity   text NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'low', 'medium', 'high', 'critical')),
  user_id    uuid,
  ip         inet,
  detail     jsonb NOT NULL DEFAULT '{}',
  resolved_at timestamptz
);
CREATE INDEX security_events_org_at ON security_events (org_id, at DESC);
SELECT app.enable_tenant_rls('public.security_events');
REVOKE DELETE ON security_events FROM koshai_app;
CREATE POLICY security_events_auth ON security_events FOR INSERT TO koshai_auth WITH CHECK (true);
GRANT INSERT ON security_events TO koshai_auth;

-- ---------------------------------------------------------------------------
-- Idempotency keys (transactional: stored in the same commit as the mutation)
-- ---------------------------------------------------------------------------
CREATE TABLE idempotency_keys (
  org_id       uuid NOT NULL REFERENCES organizations(id),
  scope        text NOT NULL,           -- route or webhook source
  key          text NOT NULL CHECK (length(key) BETWEEN 8 AND 200),
  request_hash bytea NOT NULL,
  status_code  integer,
  response     jsonb,
  created_at   timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, scope, key)
);
SELECT app.enable_tenant_rls('public.idempotency_keys', 'private');

-- ---------------------------------------------------------------------------
-- Durable job queue + transactional event outbox (no external broker needed)
-- ---------------------------------------------------------------------------
CREATE TABLE jobs (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id       uuid NOT NULL REFERENCES organizations(id),
  kind         text NOT NULL,
  payload      jsonb NOT NULL DEFAULT '{}',
  status       text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'done', 'failed', 'dead')),
  run_at       timestamptz NOT NULL DEFAULT now(),
  attempts     integer NOT NULL DEFAULT 0,
  max_attempts integer NOT NULL DEFAULT 5,
  locked_at    timestamptz,
  last_error   text,
  dedupe_key   text,
  created_at   timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz
);
CREATE INDEX jobs_due ON jobs (run_at) WHERE status = 'queued';
CREATE UNIQUE INDEX jobs_dedupe ON jobs (org_id, kind, dedupe_key) WHERE dedupe_key IS NOT NULL AND status IN ('queued', 'running');
SELECT app.enable_tenant_rls('public.jobs', 'private');
CREATE POLICY jobs_system ON jobs TO koshai_owner USING (true) WITH CHECK (true);

-- Worker entry point: claims due jobs across tenants (SKIP LOCKED), returns them with org_id
-- so the worker can open a properly scoped tenant transaction for each.
CREATE FUNCTION app.claim_jobs(p_limit integer DEFAULT 10, p_visibility interval DEFAULT interval '5 minutes')
RETURNS SETOF jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  RETURN QUERY
  UPDATE jobs j SET status = 'running', locked_at = now(), attempts = j.attempts + 1
  WHERE j.id IN (
    SELECT c.id FROM jobs c
    WHERE (c.status = 'queued' AND c.run_at <= now())
       OR (c.status = 'running' AND c.locked_at < now() - p_visibility)
    ORDER BY c.run_at
    FOR UPDATE SKIP LOCKED
    LIMIT greatest(1, least(p_limit, 100))
  )
  RETURNING j.*;
END $$;
REVOKE ALL ON FUNCTION app.claim_jobs(integer, interval) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.claim_jobs(integer, interval) TO koshai_app;

CREATE TABLE events (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  type          text NOT NULL,           -- e.g. ledger.entry_posted, bill.approved
  payload       jsonb NOT NULL DEFAULT '{}',
  causation_id  bigint,                  -- event that caused this one (workflow loop detection)
  depth         integer NOT NULL DEFAULT 0 CHECK (depth <= 8),
  created_at    timestamptz NOT NULL DEFAULT now(),
  dispatched_at timestamptz
);
CREATE INDEX events_undispatched ON events (id) WHERE dispatched_at IS NULL;
CREATE INDEX events_org_type ON events (org_id, type, id DESC);
SELECT app.enable_tenant_rls('public.events', 'private');
CREATE POLICY events_system ON events TO koshai_owner USING (true) WITH CHECK (true);

CREATE FUNCTION app.claim_events(p_limit integer DEFAULT 50)
RETURNS SETOF events
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  RETURN QUERY
  UPDATE events e SET dispatched_at = now()
  WHERE e.id IN (
    SELECT c.id FROM events c WHERE c.dispatched_at IS NULL
    ORDER BY c.id FOR UPDATE SKIP LOCKED LIMIT greatest(1, least(p_limit, 500))
  )
  RETURNING e.*;
END $$;
REVOKE ALL ON FUNCTION app.claim_events(integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.claim_events(integer) TO koshai_app;

-- ---------------------------------------------------------------------------
-- Tenant provisioning (called by the auth plane right after signup / "new workspace")
-- p_roles: [{"key": "owner", "name": "Owner", "description": "...", "permissions": ["*"]}, ...]
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.create_organization(
  p_user uuid, p_name text, p_entity_name text, p_entity_type text, p_state_code text,
  p_industry text, p_roles jsonb
) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org  uuid := gen_random_uuid();
  v_role jsonb;
  v_role_id uuid;
  v_owner_role uuid;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM users u WHERE u.id = p_user AND u.status = 'active') THEN
    RAISE EXCEPTION 'unknown or inactive user' USING ERRCODE = 'KX002';
  END IF;
  PERFORM set_config('app.current_org_id', v_org::text, true);
  PERFORM set_config('app.current_user_id', p_user::text, true);
  PERFORM set_config('app.actor_kind', 'user', true);

  INSERT INTO organizations (id, name, industry) VALUES (v_org, p_name, p_industry);
  INSERT INTO entities (org_id, name, legal_name, entity_type, state_code, is_default)
  VALUES (v_org, p_entity_name, p_entity_name, p_entity_type, p_state_code, true);

  FOR v_role IN SELECT * FROM jsonb_array_elements(p_roles) LOOP
    INSERT INTO roles (org_id, key, name, description, is_system)
    VALUES (v_org, v_role->>'key', v_role->>'name', v_role->>'description', true)
    RETURNING id INTO v_role_id;
    INSERT INTO role_permissions (org_id, role_id, permission)
    SELECT v_org, v_role_id, p FROM jsonb_array_elements_text(v_role->'permissions') AS p;
    IF v_role->>'key' = 'owner' THEN v_owner_role := v_role_id; END IF;
  END LOOP;
  IF v_owner_role IS NULL THEN
    RAISE EXCEPTION 'role set must contain an owner role';
  END IF;

  INSERT INTO memberships (org_id, user_id, role_id, status) VALUES (v_org, p_user, v_owner_role, 'active');
  INSERT INTO chain_heads (org_id, chain) VALUES (v_org, 'ledger'), (v_org, 'audit');
  PERFORM app.audit('org.created', 'organization', v_org::text, jsonb_build_object('name', p_name));
  RETURN v_org;
END $$;
REVOKE ALL ON FUNCTION app.create_organization(uuid, text, text, text, text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.create_organization(uuid, text, text, text, text, text, jsonb) TO koshai_auth;

-- Keeps system roles in step with the permission catalogue shipped in code.
-- Run by `koshai migrate` as koshai_owner (cross-tenant by design, hence the owner policies).
CREATE POLICY roles_owner ON roles TO koshai_owner USING (true) WITH CHECK (true);
CREATE POLICY role_permissions_owner ON role_permissions TO koshai_owner USING (true) WITH CHECK (true);

CREATE FUNCTION app.sync_system_roles(p_roles jsonb) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
  v_role jsonb;
  r record;
  n integer := 0;
BEGIN
  FOR v_role IN SELECT * FROM jsonb_array_elements(p_roles) LOOP
    FOR r IN SELECT o.id AS org_id FROM (SELECT DISTINCT org_id AS id FROM roles) o LOOP
      INSERT INTO roles (org_id, key, name, description, is_system)
      VALUES (r.org_id, v_role->>'key', v_role->>'name', v_role->>'description', true)
      ON CONFLICT (org_id, key) DO UPDATE SET name = EXCLUDED.name, description = EXCLUDED.description
      WHERE roles.is_system;
      DELETE FROM role_permissions rp USING roles ro
       WHERE rp.role_id = ro.id AND ro.org_id = r.org_id AND ro.key = v_role->>'key' AND ro.is_system;
      INSERT INTO role_permissions (org_id, role_id, permission)
      SELECT r.org_id, ro.id, p
        FROM roles ro, jsonb_array_elements_text(v_role->'permissions') AS p
       WHERE ro.org_id = r.org_id AND ro.key = v_role->>'key' AND ro.is_system;
      n := n + 1;
    END LOOP;
  END LOOP;
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION app.sync_system_roles(jsonb) FROM PUBLIC;
