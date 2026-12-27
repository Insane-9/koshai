-- =============================================================================
-- 0310 · "Look into it": questions a Sarvam Managed Agent worked through
-- -----------------------------------------------------------------------------
-- One row for each question. The row is private to the person who asked. 'steps' says what was read, not the figures.
-- =============================================================================

CREATE TABLE agent_looks (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  created_by  uuid NOT NULL,
  question    text NOT NULL CHECK (length(question) BETWEEN 1 AND 500),
  status      text NOT NULL DEFAULT 'working' CHECK (status IN ('working', 'done', 'failed')),
  steps       jsonb NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(steps) = 'array'),
  answer      jsonb,
  problem     text CHECK (length(problem) <= 60),
  created_at  timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (org_id, id),
  CHECK ((status = 'done') = (answer IS NOT NULL)),
  CHECK ((status = 'working') = (finished_at IS NULL))
);
CREATE INDEX agent_looks_mine ON agent_looks (org_id, created_by, created_at DESC);
SELECT app.enable_tenant_rls('public.agent_looks', 'private');
