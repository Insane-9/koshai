-- =============================================================================
-- 0201 · Trust console, incident response, containment and data lifecycle
-- -----------------------------------------------------------------------------
--   * every security event is mirrored to the outbox ('security.event_recorded') so
--     automated containment reacts within seconds, whichever plane recorded it;
--   * incidents carry ONE awareness timestamp, immutable once written — both Indian
--     reporting clocks are computed from it (windows live in statutory_rules, never here);
--   * the incident timeline and the containment log are append-only;
--   * offboarding is crypto-shredding: the wrapped tenant key is destroyed by a definer
--     function that re-checks owner, workspace name and the cooling-off period itself.
-- None of these tables is visible to the read-only auditor role.
-- =============================================================================

-- Composite key so trust tables can reference a security event without crossing tenants.
ALTER TABLE security_events ADD CONSTRAINT security_events_org_event_key UNIQUE (org_id, id);

CREATE FUNCTION app.security_event_outbox() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  INSERT INTO events (org_id, type, payload)
  VALUES (NEW.org_id, 'security.event_recorded',
          jsonb_build_object('security_event_id', NEW.id, 'kind', NEW.kind, 'severity', NEW.severity,
                             'user_id', NEW.user_id, 'at', NEW.at));
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION app.security_event_outbox() FROM PUBLIC;
CREATE TRIGGER security_events_outbox AFTER INSERT ON security_events
  FOR EACH ROW EXECUTE FUNCTION app.security_event_outbox();

CREATE TABLE security_event_resolutions (
  org_id      uuid NOT NULL REFERENCES organizations(id),
  event_id    bigint NOT NULL,
  note        text NOT NULL CHECK (length(trim(note)) BETWEEN 3 AND 2000),
  incident_id uuid,
  resolved_by uuid REFERENCES users(id),
  resolved_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, event_id),
  FOREIGN KEY (org_id, event_id) REFERENCES security_events (org_id, id)
);
SELECT app.enable_tenant_rls('public.security_event_resolutions', 'private');

-- ---------------------------------------------------------------------------
-- Incidents
-- ---------------------------------------------------------------------------
CREATE TABLE incidents (
  id                     uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                 uuid NOT NULL REFERENCES organizations(id),
  number                 integer NOT NULL CHECK (number >= 1),      -- INC-0001, per workspace
  title                  text NOT NULL CHECK (length(title) BETWEEN 3 AND 200),
  description            text CHECK (description IS NULL OR length(description) <= 8000),
  severity               text NOT NULL CHECK (severity IN ('SEV-1', 'SEV-2', 'SEV-3')),
  status                 text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'contained', 'reported', 'closed')),
  source                 text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'automated')),
  trigger_kind           text,                                      -- chain_mismatch | rls_violation_burst | ...
  dedupe_key             text,
  aware_at               timestamptz NOT NULL,                      -- THE awareness event; immutable
  occurred_at            timestamptz,
  response_due_at        timestamptz NOT NULL,
  contained_at           timestamptz,
  reported_at            timestamptz,
  closed_at              timestamptz,
  personal_data_affected boolean,                                   -- NULL = not yet assessed
  affected_data          jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(affected_data) = 'object'),
  filings                jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(filings) = 'object'),
  not_reportable_reason  text CHECK (not_reportable_reason IS NULL OR length(not_reportable_reason) <= 2000),
  lead_user_id           uuid REFERENCES users(id),
  created_by             uuid REFERENCES users(id),
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, number),
  CHECK (aware_at <= created_at + interval '5 minutes'),
  CHECK (occurred_at IS NULL OR occurred_at <= aware_at + interval '5 minutes')
);
-- One live incident per automated trigger: repeats add to its timeline instead of piling up.
CREATE UNIQUE INDEX incidents_live_dedupe ON incidents (org_id, dedupe_key)
  WHERE dedupe_key IS NOT NULL AND status <> 'closed';
CREATE INDEX incidents_status ON incidents (org_id, status, aware_at DESC);
CREATE TRIGGER incidents_touch BEFORE UPDATE ON incidents FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

CREATE FUNCTION app.incidents_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'incidents are never deleted' USING ERRCODE = 'KX010';
  END IF;
  IF (NEW.aware_at, NEW.number, NEW.source, NEW.created_at) IS DISTINCT FROM
     (OLD.aware_at, OLD.number, OLD.source, OLD.created_at) THEN
    RAISE EXCEPTION 'the awareness timestamp and identity of an incident are immutable' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER incidents_guard_trg BEFORE UPDATE OR DELETE ON incidents
  FOR EACH ROW EXECUTE FUNCTION app.incidents_guard();
SELECT app.enable_tenant_rls('public.incidents', 'private');

ALTER TABLE security_event_resolutions
  ADD FOREIGN KEY (org_id, incident_id) REFERENCES incidents (org_id, id);

CREATE TABLE incident_events (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  incident_id   uuid NOT NULL,
  at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  kind          text NOT NULL CHECK (kind IN ('opened', 'note', 'status', 'trigger', 'automated_action', 'containment',
                                             'assessment', 'filing', 'report_draft', 'review', 'reminder', 'severity')),
  actor_user_id uuid,
  actor_kind    text NOT NULL DEFAULT 'user',
  message       text NOT NULL CHECK (length(message) BETWEEN 1 AND 4000),
  detail        jsonb NOT NULL DEFAULT '{}',
  FOREIGN KEY (org_id, incident_id) REFERENCES incidents (org_id, id)
);
CREATE INDEX incident_events_incident ON incident_events (org_id, incident_id, id);
SELECT app.enable_tenant_rls('public.incident_events', 'append_only');
REVOKE ALL ON incident_events FROM koshai_auditor;

CREATE TABLE incident_reviews (
  org_id          uuid NOT NULL REFERENCES organizations(id),
  incident_id     uuid NOT NULL,
  summary         text NOT NULL CHECK (length(summary) BETWEEN 10 AND 8000),
  root_cause      text NOT NULL CHECK (length(root_cause) BETWEEN 3 AND 8000),
  impact          text CHECK (impact IS NULL OR length(impact) <= 8000),
  what_went_well  text CHECK (what_went_well IS NULL OR length(what_went_well) <= 8000),
  what_went_wrong text CHECK (what_went_wrong IS NULL OR length(what_went_wrong) <= 8000),
  action_items    jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(action_items) = 'array'),
  recorded_by     uuid REFERENCES users(id),
  recorded_at     timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, incident_id),
  FOREIGN KEY (org_id, incident_id) REFERENCES incidents (org_id, id)
);
CREATE TRIGGER incident_reviews_touch BEFORE UPDATE ON incident_reviews
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.incident_reviews', 'private');

-- ---------------------------------------------------------------------------
-- Containment log and forensic snapshots
-- ---------------------------------------------------------------------------
CREATE TABLE containment_actions (
  id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  action        text NOT NULL CHECK (action IN ('revoke_sessions', 'revoke_user_sessions', 'revoke_api_keys', 'freeze',
                                                'unfreeze', 'quarantine_connectors', 'release_connectors', 'snapshot')),
  incident_id   uuid,
  automated     boolean NOT NULL DEFAULT false,
  changed       boolean NOT NULL DEFAULT true,     -- false = already in that state (idempotent repeat)
  reason        text NOT NULL CHECK (length(reason) BETWEEN 3 AND 1000),
  result        jsonb NOT NULL DEFAULT '{}',
  actor_user_id uuid,
  at            timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (org_id, incident_id) REFERENCES incidents (org_id, id)
);
CREATE INDEX containment_actions_recent ON containment_actions (org_id, id DESC);
SELECT app.enable_tenant_rls('public.containment_actions', 'append_only');
REVOKE ALL ON containment_actions FROM koshai_auditor;

CREATE TABLE forensic_snapshots (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  incident_id  uuid,
  provider     text NOT NULL,
  status       text NOT NULL CHECK (status IN ('created', 'failed', 'not_configured')),
  reference    text,                                -- provider's branch / snapshot id
  label        text NOT NULL,
  reason       text NOT NULL,
  detail       jsonb NOT NULL DEFAULT '{}',
  requested_by uuid,
  requested_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, incident_id) REFERENCES incidents (org_id, id)
);
CREATE INDEX forensic_snapshots_incident ON forensic_snapshots (org_id, incident_id);
SELECT app.enable_tenant_rls('public.forensic_snapshots', 'private');

-- ---------------------------------------------------------------------------
-- Sign-in telemetry: country as asserted by the trusted edge, per session
-- ---------------------------------------------------------------------------
CREATE TABLE sign_in_observations (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  user_id     uuid NOT NULL REFERENCES users(id),
  session_id  uuid,
  country     text NOT NULL CHECK (country ~ '^[A-Z]{2}$'),
  ip          inet,
  observed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX sign_in_observations_user ON sign_in_observations (org_id, user_id, observed_at DESC);
SELECT app.enable_tenant_rls('public.sign_in_observations', 'private');
REVOKE UPDATE, DELETE ON sign_in_observations FROM koshai_app;

-- ---------------------------------------------------------------------------
-- Data lifecycle: workspace export and offboarding
-- ---------------------------------------------------------------------------
CREATE TABLE data_exports (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  status       text NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'ready', 'failed')),
  object_id    uuid,
  manifest     jsonb NOT NULL DEFAULT '{}',
  size_bytes   bigint,
  sha256       text,
  error        text,
  requested_by uuid NOT NULL REFERENCES users(id),
  requested_at timestamptz NOT NULL DEFAULT now(),
  finished_at  timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id)
);
CREATE INDEX data_exports_recent ON data_exports (org_id, requested_at DESC);
SELECT app.enable_tenant_rls('public.data_exports', 'private');

CREATE TABLE offboarding_requests (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  status        text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'cancelled', 'executed')),
  requested_by  uuid NOT NULL REFERENCES users(id),
  requested_at  timestamptz NOT NULL DEFAULT now(),
  confirm_after timestamptz NOT NULL,              -- end of the cooling-off period
  expires_at    timestamptz NOT NULL,              -- an unconfirmed request lapses
  cancelled_by  uuid REFERENCES users(id),
  cancelled_at  timestamptz,
  executed_by   uuid REFERENCES users(id),
  executed_at   timestamptz,
  UNIQUE (org_id, id),
  CHECK (confirm_after > requested_at AND expires_at > confirm_after)
);
CREATE UNIQUE INDEX offboarding_requests_one_pending ON offboarding_requests (org_id) WHERE status = 'pending';
-- Written only by the definer functions below: an injected statement running as the app
-- role cannot plant a back-dated request and skip the cooling-off period.
SELECT app.enable_tenant_rls('public.offboarding_requests', 'read_only');
REVOKE ALL ON offboarding_requests FROM koshai_auditor;

CREATE FUNCTION app._is_owner(p_org uuid, p_user uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT p_user IS NOT NULL AND EXISTS (
    SELECT 1 FROM memberships m JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id
     WHERE m.org_id = p_org AND m.user_id = p_user AND m.status = 'active'
       AND (m.expires_at IS NULL OR m.expires_at > now()) AND r.key = 'owner')
$$;
REVOKE ALL ON FUNCTION app._is_owner(uuid, uuid) FROM PUBLIC;

-- Step 1: an owner types the workspace name. Nothing is destroyed; a cooling-off period starts.
-- The periods are deliberately fixed here, out of reach of request parameters.
CREATE FUNCTION app.request_offboarding(p_workspace_name text) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org   uuid := app.require_org();
  v_user  uuid := app.current_user_id();
  v_name  text;
  v_status text;
  v_id    uuid;
  c_cooling_off CONSTANT interval := interval '72 hours';
  c_confirm_window CONSTANT interval := interval '14 days';
BEGIN
  SELECT o.name, o.status INTO v_name, v_status FROM organizations o WHERE o.id = v_org FOR UPDATE;
  IF v_status IS DISTINCT FROM 'active' THEN
    RAISE EXCEPTION 'only an active workspace can be offboarded (current state: %)', coalesce(v_status, 'unknown')
      USING ERRCODE = 'KX003';
  END IF;
  IF NOT app._is_owner(v_org, v_user) THEN
    RAISE EXCEPTION 'only a workspace owner can offboard the workspace' USING ERRCODE = 'KX070';
  END IF;
  IF p_workspace_name IS NULL OR trim(p_workspace_name) <> v_name THEN
    RAISE EXCEPTION 'the workspace name does not match' USING ERRCODE = 'KX071';
  END IF;
  UPDATE offboarding_requests SET status = 'cancelled', cancelled_at = now()
   WHERE org_id = v_org AND status = 'pending' AND expires_at <= now();
  IF EXISTS (SELECT 1 FROM offboarding_requests r WHERE r.org_id = v_org AND r.status = 'pending') THEN
    RAISE EXCEPTION 'an offboarding request is already pending' USING ERRCODE = 'KX072';
  END IF;
  INSERT INTO offboarding_requests (org_id, requested_by, confirm_after, expires_at)
  VALUES (v_org, v_user, now() + c_cooling_off, now() + c_cooling_off + c_confirm_window)
  RETURNING id INTO v_id;
  PERFORM app.audit('org.offboarding_requested', 'organization', v_org::text,
                    jsonb_build_object('request_id', v_id, 'confirm_after', now() + c_cooling_off));
  RETURN v_id;
END $$;
REVOKE ALL ON FUNCTION app.request_offboarding(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.request_offboarding(text) TO koshai_app;

CREATE FUNCTION app.cancel_offboarding(p_request uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org uuid := app.require_org();
BEGIN
  UPDATE offboarding_requests SET status = 'cancelled', cancelled_at = now(), cancelled_by = app.current_user_id()
   WHERE org_id = v_org AND id = p_request AND status = 'pending';
  IF NOT FOUND THEN
    RETURN false;
  END IF;
  PERFORM app.audit('org.offboarding_cancelled', 'organization', v_org::text, jsonb_build_object('request_id', p_request));
  RETURN true;
END $$;
REVOKE ALL ON FUNCTION app.cancel_offboarding(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.cancel_offboarding(uuid) TO koshai_app;

-- Step 2, after the cooling-off period: crypto-shred. Destroys the wrapped data-encryption
-- key of the CURRENT tenant only and tombstones the workspace. There is no undo: every
-- *_enc column and every stored file of this tenant becomes undecryptable.
CREATE FUNCTION app.offboard_org(p_request uuid, p_workspace_name text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org    uuid := app.require_org();
  v_user   uuid := app.current_user_id();
  v_name   text;
  v_status text;
  v_req    offboarding_requests%ROWTYPE;
BEGIN
  SELECT o.name, o.status INTO v_name, v_status FROM organizations o WHERE o.id = v_org FOR UPDATE;
  IF v_status IS DISTINCT FROM 'active' THEN
    RAISE EXCEPTION 'only an active workspace can be offboarded (current state: %)', coalesce(v_status, 'unknown')
      USING ERRCODE = 'KX003';
  END IF;
  IF NOT app._is_owner(v_org, v_user) THEN
    RAISE EXCEPTION 'only a workspace owner can offboard the workspace' USING ERRCODE = 'KX070';
  END IF;
  IF p_workspace_name IS NULL OR trim(p_workspace_name) <> v_name THEN
    RAISE EXCEPTION 'the workspace name does not match' USING ERRCODE = 'KX071';
  END IF;
  SELECT * INTO v_req FROM offboarding_requests r
   WHERE r.org_id = v_org AND r.id = p_request AND r.status = 'pending' FOR UPDATE;
  IF v_req.id IS NULL OR v_req.expires_at <= now() THEN
    RAISE EXCEPTION 'no pending offboarding request; start again' USING ERRCODE = 'KX072';
  END IF;
  IF v_req.confirm_after > now() THEN
    RAISE EXCEPTION 'the cooling-off period has not ended' USING ERRCODE = 'KX073';
  END IF;

  PERFORM app.audit('org.offboarded', 'organization', v_org::text,
                    jsonb_build_object('request_id', p_request, 'requested_by', v_req.requested_by,
                                       'requested_at', v_req.requested_at, 'key_destroyed', true));
  UPDATE offboarding_requests SET status = 'executed', executed_at = now(), executed_by = v_user
   WHERE org_id = v_org AND id = p_request;
  UPDATE organizations SET dek_wrapped = NULL, status = 'offboarded', frozen_reason = NULL WHERE id = v_org;
END $$;
REVOKE ALL ON FUNCTION app.offboard_org(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.offboard_org(uuid, text) TO koshai_app;

-- A shredded workspace stays shredded: nothing may quietly mint a fresh key for it or
-- bring it back to life.
CREATE FUNCTION app.organizations_tombstone() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'workspace has been offboarded' USING ERRCODE = 'KX003';
END $$;
CREATE TRIGGER organizations_tombstone_trg BEFORE UPDATE ON organizations
  FOR EACH ROW WHEN (OLD.status = 'offboarded') EXECUTE FUNCTION app.organizations_tombstone();
