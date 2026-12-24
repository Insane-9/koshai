-- =============================================================================
-- 0220 · Kosh assistant: conversation state
-- -----------------------------------------------------------------------------
-- One row per conversation. ``state`` is the slot-filling memory (which draft is
-- open, what was asked last, a few short turns); it holds no figures of its own.
-- Money still lives only in capture_drafts and the ledger. 'private' hides the
-- rows from the auditor role; handlers also filter by user_id.
-- =============================================================================

CREATE TABLE assistant_sessions (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  user_id      uuid NOT NULL REFERENCES users(id),
  state        jsonb NOT NULL DEFAULT '{}' CHECK (pg_column_size(state) <= 65536),
  version      integer NOT NULL DEFAULT 0,          -- optimistic lock: one turn at a time
  strikes      integer NOT NULL DEFAULT 0 CHECK (strikes BETWEEN 0 AND 100),
  flagged_at   timestamptz,
  created_at   timestamptz NOT NULL DEFAULT now(),
  updated_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX assistant_sessions_user ON assistant_sessions (org_id, user_id, updated_at DESC);
CREATE TRIGGER assistant_sessions_touch BEFORE UPDATE ON assistant_sessions
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.assistant_sessions', 'private');
