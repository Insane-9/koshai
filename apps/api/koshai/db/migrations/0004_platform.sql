-- =============================================================================
-- 0004 · Shared platform tables: invitations, files, notifications,
--        effective-dated statutory rules, recurring-job marks
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Invitations (identity plane). The emailed token is single-use and hashed.
-- ---------------------------------------------------------------------------
CREATE TABLE invitations (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id        uuid NOT NULL REFERENCES organizations(id),
  email_normalized text NOT NULL,
  role_id       uuid NOT NULL,
  entity_scope  uuid[],
  membership_expires_at timestamptz,          -- for time-boxed auditors
  token_hash    bytea NOT NULL UNIQUE,
  invited_by    uuid NOT NULL REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  accepted_at   timestamptz,
  revoked_at    timestamptz,
  FOREIGN KEY (org_id, role_id) REFERENCES roles (org_id, id)
);
CREATE INDEX invitations_org ON invitations (org_id, created_at DESC);
CREATE INDEX invitations_email ON invitations (email_normalized) WHERE accepted_at IS NULL AND revoked_at IS NULL;
GRANT SELECT, INSERT, UPDATE ON invitations TO koshai_auth;

-- Accepting an invitation / changing membership is an identity-plane write.
CREATE POLICY memberships_auth_write ON memberships FOR INSERT TO koshai_auth WITH CHECK (true);
CREATE POLICY memberships_auth_update ON memberships FOR UPDATE TO koshai_auth USING (true) WITH CHECK (true);
GRANT INSERT, UPDATE ON memberships TO koshai_auth;

-- ---------------------------------------------------------------------------
-- Stored objects (receipts, invoices, statements, contracts, generated PDFs).
-- Bytes live in object storage encrypted under the tenant DEK; this is the index.
-- ---------------------------------------------------------------------------
CREATE TABLE stored_objects (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  sha256       bytea NOT NULL,                 -- of the plaintext: duplicate / tamper detection
  size_bytes   bigint NOT NULL CHECK (size_bytes >= 0),
  mime         text NOT NULL,
  filename     text NOT NULL,
  purpose      text NOT NULL,                  -- 'receipt' | 'bill' | 'statement' | 'contract' | 'audio' | 'export' | ...
  storage_key  text NOT NULL,
  scan_status  text NOT NULL DEFAULT 'clean' CHECK (scan_status IN ('clean', 'unscanned', 'quarantined')),
  scan_detail  jsonb NOT NULL DEFAULT '{}',
  uploaded_by  uuid,
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX stored_objects_sha ON stored_objects (org_id, sha256);
SELECT app.enable_tenant_rls('public.stored_objects');
REVOKE UPDATE ON stored_objects FROM koshai_app;
GRANT UPDATE (scan_status, scan_detail) ON stored_objects TO koshai_app;

-- ---------------------------------------------------------------------------
-- In-app notifications
-- ---------------------------------------------------------------------------
CREATE TABLE notifications (
  id         uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id     uuid NOT NULL REFERENCES organizations(id),
  user_id    uuid,                             -- NULL = everyone holding `audience_permission`
  audience_permission text,
  kind       text NOT NULL,                    -- 'approval.pending' | 'security.alert' | 'compliance.due' | ...
  severity   text NOT NULL DEFAULT 'info' CHECK (severity IN ('info', 'success', 'warning', 'critical')),
  title      text NOT NULL,
  body       text,
  link       text,
  read_at    timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX notifications_user ON notifications (org_id, user_id, created_at DESC);
SELECT app.enable_tenant_rls('public.notifications', 'private');

-- ---------------------------------------------------------------------------
-- Statutory rules: versioned, effective-dated, jurisdiction-aware, with provenance.
-- Application code contains NO rates, slabs, ceilings or due dates. It asks this table
-- "what applied on <date> in <state>?" and refuses to compute when nothing matches.
-- Global reference data: maintained through reviewed seed files, read-only to tenants.
-- ---------------------------------------------------------------------------
CREATE TABLE statutory_rules (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  code           text NOT NULL,               -- 'epf.contribution', 'pt.slabs', 'tds.section', 'gst.rate', ...
  key            text NOT NULL DEFAULT '',    -- sub-key, e.g. section number
  jurisdiction   text NOT NULL DEFAULT 'IN',  -- 'IN' (central) or 'IN-KA', 'IN-MH', ...
  effective_from date NOT NULL,
  effective_to   date,
  regime         text,                        -- 'ITA_1961' | 'ITA_2025' | 'LABOUR_CODES' | 'LEGACY_LABOUR' | 'GST' | ...
  title          text NOT NULL,
  params         jsonb NOT NULL,
  source_ref     text NOT NULL,               -- Act / section / notification number
  source_url     text,
  verification_status text NOT NULL DEFAULT 'unverified'
                   CHECK (verification_status IN ('verified', 'unverified', 'stale', 'superseded')),
  verified_by    text,
  verified_at    timestamptz,
  notes          text,
  version        integer NOT NULL DEFAULT 1,
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (code, key, jurisdiction, effective_from),
  CHECK (effective_to IS NULL OR effective_to >= effective_from)
);
CREATE INDEX statutory_rules_lookup ON statutory_rules (code, key, jurisdiction, effective_from DESC);
GRANT SELECT ON statutory_rules TO koshai_app, koshai_auditor;

-- A tenant's own CA can record that they have checked a rule (or dispute it).
CREATE TABLE statutory_attestations (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  rule_id     uuid NOT NULL REFERENCES statutory_rules(id),
  status      text NOT NULL CHECK (status IN ('confirmed', 'disputed')),
  reviewer_name text NOT NULL,
  reviewer_membership_no text,                -- ICAI membership number, if a CA
  note        text,
  attested_by uuid NOT NULL REFERENCES users(id),
  attested_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX statutory_attestations_rule ON statutory_attestations (org_id, rule_id, attested_at DESC);
SELECT app.enable_tenant_rls('public.statutory_attestations', 'append_only');

-- ---------------------------------------------------------------------------
-- Recurring jobs: one row per (tenant, kind, time bucket) => exactly-once scheduling
-- ---------------------------------------------------------------------------
CREATE TABLE job_schedule_marks (
  org_id uuid NOT NULL REFERENCES organizations(id),
  kind   text NOT NULL,
  bucket bigint NOT NULL,
  PRIMARY KEY (org_id, kind, bucket)
);
SELECT app.enable_tenant_rls('public.job_schedule_marks', 'private');

-- The scheduler needs to know which tenants exist; it learns ids and nothing else.
CREATE FUNCTION app.list_active_org_ids() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT o.id FROM organizations o WHERE o.status = 'active'
$$;
CREATE POLICY org_owner_list ON organizations FOR SELECT TO koshai_owner USING (true);
REVOKE ALL ON FUNCTION app.list_active_org_ids() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.list_active_org_ids() TO koshai_app;

-- Containment switch (incident response): freeze / unfreeze the current tenant.
CREATE FUNCTION app.set_org_status(p_status text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE v_org uuid := app.require_org();
BEGIN
  IF p_status NOT IN ('active', 'frozen') THEN
    RAISE EXCEPTION 'invalid workspace status' USING ERRCODE = 'KX012';
  END IF;
  UPDATE organizations SET status = p_status, frozen_reason = CASE WHEN p_status = 'frozen' THEN p_reason END
   WHERE id = v_org AND status IN ('active', 'frozen');
  PERFORM app.audit('org.' || p_status, 'organization', v_org::text, jsonb_build_object('reason', p_reason));
END $$;
REVOKE ALL ON FUNCTION app.set_org_status(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.set_org_status(text, text) TO koshai_app;
