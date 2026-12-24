-- =============================================================================
-- 0200 · Continuous auditing and the external-auditor workspace
-- -----------------------------------------------------------------------------
--   * audit_runs / audit_findings      nightly and on-demand detector output. A finding
--                                      is identified by (detector, dedupe_key), so a re-run
--                                      updates what it already said instead of repeating it.
--   * audit_suppressions               scoped, expiring "this pattern is legitimate" rules
--                                      created from a false-positive decision.
--   * audit_detector_settings          per-tenant thresholds (tuning values, not statute).
--   * audit_engagements (+ members)    time-boxed external audit engagements. The auditor's
--                                      membership expiry is the control; the engagement is
--                                      the record of why that access exists and when it ends.
-- Auditors are read-only at the database: everything they need here is a SELECT plus
-- app.audit() (data-access trail) and app.audit_flag_mass_export() (exfiltration signal).
-- =============================================================================

CREATE TABLE audit_runs (
  id                uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id            uuid NOT NULL REFERENCES organizations(id),
  trigger_kind      text NOT NULL CHECK (trigger_kind IN ('scheduled', 'manual')),
  status            text NOT NULL DEFAULT 'running'
                      CHECK (status IN ('running', 'completed', 'completed_with_errors')),
  as_of             date NOT NULL,
  started_by        uuid REFERENCES users(id),
  started_at        timestamptz NOT NULL DEFAULT now(),
  finished_at       timestamptz,
  detectors         jsonb NOT NULL DEFAULT '{}',   -- per detector: status, counts, statistics, error
  findings_new      integer NOT NULL DEFAULT 0,
  findings_updated  integer NOT NULL DEFAULT 0,
  findings_reopened integer NOT NULL DEFAULT 0,
  findings_cleared  integer NOT NULL DEFAULT 0,
  suppressed        integer NOT NULL DEFAULT 0,
  UNIQUE (org_id, id)
);
CREATE INDEX audit_runs_recent ON audit_runs (org_id, started_at DESC);
SELECT app.enable_tenant_rls('public.audit_runs');

CREATE TABLE audit_findings (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  detector         text NOT NULL CHECK (detector ~ '^[a-z][a-z0-9_]{1,40}$'),
  dedupe_key       text NOT NULL CHECK (length(dedupe_key) BETWEEN 1 AND 300),
  -- 'event'     describes immutable facts (these entries look like duplicates): a decision sticks.
  -- 'condition' describes a state (suspense is not zero): it clears and can come back.
  kind             text NOT NULL DEFAULT 'event' CHECK (kind IN ('event', 'condition')),
  severity         text NOT NULL CHECK (severity IN ('info', 'low', 'medium', 'high', 'critical')),
  title            text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
  explanation      text NOT NULL,
  evidence         jsonb NOT NULL DEFAULT '{}',
  status           text NOT NULL DEFAULT 'open'
                     CHECK (status IN ('open', 'acknowledged', 'resolved', 'false_positive')),
  -- scope, used to match suppression rules
  party_id         uuid,
  account_id       uuid,
  subject_user_id  uuid,
  entity_id        uuid,
  amount_minor     bigint,
  first_seen_at    timestamptz NOT NULL DEFAULT now(),
  last_seen_at     timestamptz NOT NULL DEFAULT now(),
  seen_count       integer NOT NULL DEFAULT 1 CHECK (seen_count >= 1),
  cleared_at       timestamptz,                    -- condition findings: last run that no longer saw it
  alerted_at       timestamptz,                    -- last time owners / the trust console were alerted
  first_run_id     uuid,
  last_run_id      uuid,
  acknowledged_by  uuid REFERENCES users(id),
  acknowledged_at  timestamptz,
  resolved_by      uuid REFERENCES users(id),
  resolved_at      timestamptz,
  resolution_note  text CHECK (resolution_note IS NULL OR length(resolution_note) <= 2000),
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, detector, dedupe_key),
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, first_run_id) REFERENCES audit_runs (org_id, id),
  FOREIGN KEY (org_id, last_run_id) REFERENCES audit_runs (org_id, id),
  CHECK (status NOT IN ('resolved', 'false_positive') OR resolved_at IS NOT NULL),
  -- a false-positive decision always says why
  CHECK (status <> 'false_positive' OR length(trim(coalesce(resolution_note, ''))) >= 3)
);
CREATE INDEX audit_findings_status ON audit_findings (org_id, status, severity, last_seen_at DESC);
CREATE TRIGGER audit_findings_touch BEFORE UPDATE ON audit_findings
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.audit_findings');

CREATE TABLE audit_suppressions (
  id                uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id            uuid NOT NULL REFERENCES organizations(id),
  detector          text NOT NULL CHECK (detector ~ '^[a-z][a-z0-9_]{1,40}$'),
  -- every non-null scope column must match the finding; all null = the whole detector
  party_id          uuid,
  account_id        uuid,
  subject_user_id   uuid,
  reason            text NOT NULL CHECK (length(trim(reason)) BETWEEN 3 AND 2000),
  expires_at        timestamptz NOT NULL,
  source_finding_id uuid,
  created_by        uuid NOT NULL REFERENCES users(id),
  created_at        timestamptz NOT NULL DEFAULT now(),
  revoked_at        timestamptz,
  revoked_by        uuid REFERENCES users(id),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, source_finding_id) REFERENCES audit_findings (org_id, id),
  -- a suppression is never open-ended: the pattern gets looked at again
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '367 days')
);
CREATE INDEX audit_suppressions_active ON audit_suppressions (org_id, detector, expires_at) WHERE revoked_at IS NULL;
SELECT app.enable_tenant_rls('public.audit_suppressions');

CREATE TABLE audit_detector_settings (
  org_id     uuid NOT NULL REFERENCES organizations(id),
  detector   text NOT NULL CHECK (detector ~ '^[a-z][a-z0-9_]{1,40}$'),
  enabled    boolean NOT NULL DEFAULT true,
  params     jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(params) = 'object'),
  updated_by uuid REFERENCES users(id),
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, detector)
);
SELECT app.enable_tenant_rls('public.audit_detector_settings');

-- ---------------------------------------------------------------------------
-- External audit engagements
-- ---------------------------------------------------------------------------
CREATE TABLE audit_engagements (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  firm_name          text NOT NULL CHECK (length(firm_name) BETWEEN 1 AND 200),
  lead_auditor_name  text NOT NULL CHECK (length(lead_auditor_name) BETWEEN 1 AND 200),
  lead_auditor_email text CHECK (lead_auditor_email IS NULL OR length(lead_auditor_email) <= 254),
  entity_ids         uuid[],                       -- NULL = every entity of the workspace
  period_from        date NOT NULL,
  period_to          date NOT NULL,
  starts_on          date NOT NULL,
  ends_on            date NOT NULL,                -- access runs to the end of this day (IST)
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'ended')),
  scope_note         text CHECK (scope_note IS NULL OR length(scope_note) <= 2000),
  created_by         uuid NOT NULL REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  ended_at           timestamptz,
  ended_by           uuid REFERENCES users(id),
  ended_reason       text,
  expiry_notice_at   timestamptz,                  -- "ends in a week" notice sent
  UNIQUE (org_id, id),
  CHECK (period_to >= period_from),
  CHECK (ends_on >= starts_on),
  CHECK ((status = 'ended') = (ended_at IS NOT NULL))
);
CREATE INDEX audit_engagements_active ON audit_engagements (org_id, ends_on) WHERE status = 'active';
CREATE TRIGGER audit_engagements_touch BEFORE UPDATE ON audit_engagements
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.audit_engagements');

-- Which auditor memberships exist because of which engagement.
CREATE TABLE audit_engagement_members (
  org_id        uuid NOT NULL REFERENCES organizations(id),
  engagement_id uuid NOT NULL,
  user_id       uuid NOT NULL,
  added_by      uuid REFERENCES users(id),
  added_at      timestamptz NOT NULL DEFAULT now(),
  removed_at    timestamptz,
  PRIMARY KEY (engagement_id, user_id),
  FOREIGN KEY (org_id, engagement_id) REFERENCES audit_engagements (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, user_id) REFERENCES memberships (org_id, user_id)
);
CREATE INDEX audit_engagement_members_user ON audit_engagement_members (org_id, user_id) WHERE removed_at IS NULL;
SELECT app.enable_tenant_rls('public.audit_engagement_members');

-- ---------------------------------------------------------------------------
-- A large audit-log export is an exfiltration signal. Read-only auditor sessions cannot
-- INSERT anywhere, so the trace is left through this narrow definer function.
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.audit_flag_mass_export(p_export text, p_rows bigint, p_detail jsonb DEFAULT '{}')
RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org uuid := app.require_org();
  v_id  bigint;
BEGIN
  IF p_rows IS NULL OR p_rows < 0 OR coalesce(length(p_export), 0) NOT BETWEEN 1 AND 80 THEN
    RAISE EXCEPTION 'invalid export description' USING ERRCODE = 'KX012';
  END IF;
  INSERT INTO security_events (org_id, kind, severity, user_id, ip, detail)
  VALUES (v_org, 'mass_export', 'medium', app.current_user_id(), nullif(app.ctx('request_ip'), '')::inet,
          coalesce(p_detail, '{}'::jsonb) || jsonb_build_object(
            'export', p_export, 'rows', p_rows, 'actor_kind', coalesce(app.ctx('actor_kind'), 'system')))
  RETURNING id INTO v_id;
  RETURN v_id;
END $$;
REVOKE ALL ON FUNCTION app.audit_flag_mass_export(text, bigint, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.audit_flag_mass_export(text, bigint, jsonb) TO koshai_app, koshai_auditor;
