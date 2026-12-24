-- =============================================================================
-- 0210 · Platform: event-driven workflows
-- -----------------------------------------------------------------------------
-- Workflows notify, draft and propose. Nothing in these tables can change
-- financial state: a journal a workflow wants is a row in platform_proposals
-- (or a pending approval request) until a person decides.
-- Table names carry the platform_ prefix so they cannot collide with the
-- connectors module's own webhook tables.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Causation for events emitted *indirectly* while a workflow step runs
-- (e.g. approval.submitted raised by the approval engine on the step's behalf).
-- The executor sets two transaction-local settings; this trigger stamps them
-- onto any event that does not already carry a cause. Outside a workflow step
-- the settings are empty and the trigger does nothing. Together with the
-- CHECK (depth <= 8) on events this bounds every automation chain.
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.events_inherit_causation() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_cause text := nullif(current_setting('app.causation_event_id', true), '');
BEGIN
  IF v_cause IS NOT NULL AND NEW.causation_id IS NULL THEN
    NEW.causation_id := v_cause::bigint;
    NEW.depth := greatest(NEW.depth,
                          coalesce(nullif(current_setting('app.causation_depth', true), '')::integer, 0) + 1);
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER events_inherit_causation BEFORE INSERT ON events
  FOR EACH ROW EXECUTE FUNCTION app.events_inherit_causation();

-- ---------------------------------------------------------------------------
-- Workflows and their immutable versions
-- ---------------------------------------------------------------------------
CREATE TABLE platform_workflows (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  name            text NOT NULL CHECK (length(name) BETWEEN 1 AND 120),
  description     text CHECK (description IS NULL OR length(description) <= 1000),
  status          text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'enabled', 'disabled', 'archived')),
  status_reason   text CHECK (status_reason IS NULL OR length(status_reason) <= 300),
  -- Runs execute with this person's *current* permissions. Set to whoever enabled it.
  owner_user_id   uuid NOT NULL REFERENCES users(id),
  current_version integer NOT NULL DEFAULT 1 CHECK (current_version >= 1),
  trigger_event   text NOT NULL,                 -- bus event type of the current version
  emits           text[] NOT NULL DEFAULT '{}',  -- event types its actions can emit (loop detection)
  source          text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'drafter')),
  source_text     text CHECK (source_text IS NULL OR length(source_text) <= 2000),
  enabled_at      timestamptz,
  enabled_by      uuid REFERENCES users(id),
  created_by      uuid NOT NULL REFERENCES users(id),
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX platform_workflows_trigger ON platform_workflows (org_id, trigger_event) WHERE status = 'enabled';
CREATE UNIQUE INDEX platform_workflows_name ON platform_workflows (org_id, lower(name)) WHERE status <> 'archived';
CREATE TRIGGER platform_workflows_touch BEFORE UPDATE ON platform_workflows
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.platform_workflows');

CREATE TABLE platform_workflow_versions (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  workflow_id uuid NOT NULL,
  version     integer NOT NULL CHECK (version >= 1),
  definition  jsonb NOT NULL,
  summary     text NOT NULL,                     -- deterministic rendering at save time
  created_by  uuid NOT NULL REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, workflow_id, version),
  FOREIGN KEY (org_id, workflow_id) REFERENCES platform_workflows (org_id, id)
);
SELECT app.enable_tenant_rls('public.platform_workflow_versions', 'append_only');

-- ---------------------------------------------------------------------------
-- Runs: one per (workflow, triggering event). Manual retries add attempt_no.
-- ---------------------------------------------------------------------------
CREATE TABLE platform_workflow_runs (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  workflow_id        uuid NOT NULL,
  version            integer NOT NULL,
  trigger_event_id   bigint NOT NULL,
  trigger_event_type text NOT NULL,
  trigger_payload    jsonb NOT NULL DEFAULT '{}',
  event_depth        integer NOT NULL DEFAULT 0 CHECK (event_depth >= 0),
  attempt_no         integer NOT NULL DEFAULT 1 CHECK (attempt_no >= 1),
  retry_of           uuid,
  requested_by       uuid REFERENCES users(id),
  status             text NOT NULL DEFAULT 'queued'
                       CHECK (status IN ('queued', 'running', 'waiting', 'deferred', 'succeeded', 'failed',
                                         'timed_out', 'awaiting_confirmation', 'stopped')),
  error_code         text,
  error              text CHECK (error IS NULL OR length(error) <= 2000),
  elapsed_ms         integer NOT NULL DEFAULT 0 CHECK (elapsed_ms >= 0),
  wakeups            integer NOT NULL DEFAULT 0,
  next_wake_at       timestamptz,
  created_at         timestamptz NOT NULL DEFAULT now(),
  started_at         timestamptz,
  finished_at        timestamptz,
  UNIQUE (org_id, id),
  UNIQUE (org_id, workflow_id, trigger_event_id, attempt_no),
  FOREIGN KEY (org_id, workflow_id) REFERENCES platform_workflows (org_id, id),
  FOREIGN KEY (org_id, workflow_id, version) REFERENCES platform_workflow_versions (org_id, workflow_id, version),
  FOREIGN KEY (org_id, retry_of) REFERENCES platform_workflow_runs (org_id, id)
);
CREATE INDEX platform_workflow_runs_recent ON platform_workflow_runs (org_id, workflow_id, created_at DESC);
CREATE INDEX platform_workflow_runs_open ON platform_workflow_runs (org_id, status)
  WHERE status IN ('queued', 'running', 'waiting', 'deferred');
SELECT app.enable_tenant_rls('public.platform_workflow_runs');

CREATE TABLE platform_workflow_steps (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  run_id       uuid NOT NULL,
  step_id      text NOT NULL,
  action       text NOT NULL,
  position     integer NOT NULL,
  status       text NOT NULL DEFAULT 'pending'
                 CHECK (status IN ('pending', 'running', 'retrying', 'waiting', 'succeeded', 'failed', 'timed_out',
                                   'skipped', 'awaiting_confirmation')),
  attempts     integer NOT NULL DEFAULT 0,
  input        jsonb,                            -- rendered parameters, secrets redacted
  output       jsonb,
  error_code   text,
  error        text CHECK (error IS NULL OR length(error) <= 2000),
  resume_at    timestamptz,
  carried_from uuid,                             -- manual retry: result reused from an earlier run
  started_at   timestamptz,
  finished_at  timestamptz,
  duration_ms  integer,
  UNIQUE (org_id, id),
  UNIQUE (org_id, run_id, step_id),
  FOREIGN KEY (org_id, run_id) REFERENCES platform_workflow_runs (org_id, id) ON DELETE CASCADE
);
SELECT app.enable_tenant_rls('public.platform_workflow_steps');

-- ---------------------------------------------------------------------------
-- Journal proposals made by workflows. 'awaiting_confirmation' rows are parked
-- here precisely because the approval engine would self-approve them (solo
-- workspace); they reach the engine only when a person confirms.
-- ---------------------------------------------------------------------------
CREATE TABLE platform_proposals (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  workflow_id         uuid NOT NULL,
  run_id              uuid NOT NULL,
  step_id             text NOT NULL,
  owner_user_id       uuid NOT NULL REFERENCES users(id),
  journal             jsonb NOT NULL,            -- validated JournalIn
  amount_minor        bigint NOT NULL CHECK (amount_minor > 0),
  narration           text NOT NULL,
  status              text NOT NULL DEFAULT 'awaiting_confirmation'
                        CHECK (status IN ('awaiting_confirmation', 'submitted', 'declined')),
  journal_proposal_id uuid,
  approval_request_id uuid,
  decided_by          uuid REFERENCES users(id),
  decided_at          timestamptz,
  decline_reason      text CHECK (decline_reason IS NULL OR length(decline_reason) <= 500),
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, run_id, step_id),
  FOREIGN KEY (org_id, workflow_id) REFERENCES platform_workflows (org_id, id),
  FOREIGN KEY (org_id, run_id) REFERENCES platform_workflow_runs (org_id, id),
  FOREIGN KEY (org_id, journal_proposal_id) REFERENCES journal_proposals (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id)
);
CREATE INDEX platform_proposals_status ON platform_proposals (org_id, status, created_at DESC);
SELECT app.enable_tenant_rls('public.platform_proposals');

-- ---------------------------------------------------------------------------
-- Annotation overlay: tags and metadata that workflows attach to records.
-- Other modules' rows are never modified; this is a side table owned here.
-- ---------------------------------------------------------------------------
CREATE TABLE platform_annotations (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  subject_type text NOT NULL CHECK (subject_type ~ '^[a-z][a-z0-9_]{0,39}$'),
  subject_id   text NOT NULL CHECK (length(subject_id) BETWEEN 1 AND 100),
  kind         text NOT NULL CHECK (kind IN ('tag', 'metadata')),
  key          text NOT NULL CHECK (length(key) BETWEEN 1 AND 40),
  value        jsonb NOT NULL DEFAULT 'null',
  workflow_id  uuid,
  run_id       uuid,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, subject_type, subject_id, kind, key),
  FOREIGN KEY (org_id, workflow_id) REFERENCES platform_workflows (org_id, id),
  FOREIGN KEY (org_id, run_id) REFERENCES platform_workflow_runs (org_id, id)
);
CREATE TRIGGER platform_annotations_touch BEFORE UPDATE ON platform_annotations
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.platform_annotations');

-- Exactly-once firing of schedule triggers: one row per (workflow, occurrence).
CREATE TABLE platform_schedule_marks (
  org_id        uuid NOT NULL REFERENCES organizations(id),
  workflow_id   uuid NOT NULL,
  scheduled_for timestamptz NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, workflow_id, scheduled_for),
  FOREIGN KEY (org_id, workflow_id) REFERENCES platform_workflows (org_id, id)
);
SELECT app.enable_tenant_rls('public.platform_schedule_marks', 'private');
