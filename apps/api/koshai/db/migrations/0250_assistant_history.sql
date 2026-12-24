-- =============================================================================
-- 0250 · Past conversations with Mira
-- -----------------------------------------------------------------------------
-- assistant_sessions.state keeps only the last few turns. This table keeps every
-- line, for its owner to read again; it is never replayed to a model.
-- Deleting a conversation removes its lines for good. The session row stays,
-- emptied and hidden, so strikes and security flags cannot be wiped that way.
-- =============================================================================

ALTER TABLE assistant_sessions
  ADD COLUMN title     text CHECK (title IS NULL OR length(title) BETWEEN 1 AND 120),
  ADD COLUMN hidden_at timestamptz;

CREATE TABLE assistant_messages (
  seq         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  session_id  uuid NOT NULL,
  user_id     uuid NOT NULL REFERENCES users(id),
  role        text NOT NULL CHECK (role IN ('user', 'kosh')),
  text        text NOT NULL CHECK (length(text) BETWEEN 1 AND 12000),
  kind        text,                                   -- how Mira replied: ask, answer, done, …
  spoken      boolean NOT NULL DEFAULT false,
  answer      jsonb,                                  -- citations and badges shown under an answer
  created_at  timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, session_id) REFERENCES assistant_sessions (org_id, id)
);
CREATE INDEX assistant_messages_session ON assistant_messages (org_id, session_id, seq);
SELECT app.enable_tenant_rls('public.assistant_messages', 'private');
REVOKE UPDATE ON assistant_messages FROM koshai_app;

-- Conversations from before this migration: keep the turns that were remembered. The owner is subject to
-- row security too, so it is lifted for these statements only (the migration is one transaction).
ALTER TABLE assistant_sessions NO FORCE ROW LEVEL SECURITY;
ALTER TABLE assistant_messages NO FORCE ROW LEVEL SECURITY;
ALTER TABLE assistant_sessions DISABLE TRIGGER assistant_sessions_touch;
INSERT INTO assistant_messages (org_id, session_id, user_id, role, text, created_at)
SELECT s.org_id, s.id, s.user_id, t.value->>'role', left(t.value->>'text', 12000), s.updated_at
  FROM assistant_sessions s, jsonb_array_elements(coalesce(s.state->'turns', '[]')) WITH ORDINALITY AS t(value, n)
 WHERE t.value->>'role' IN ('user', 'kosh') AND coalesce(t.value->>'text', '') <> ''
 ORDER BY s.updated_at, s.id, t.n;
UPDATE assistant_sessions s SET title = m.title
  FROM (SELECT DISTINCT ON (session_id) session_id, left(text, 120) AS title FROM assistant_messages
         ORDER BY session_id, (role = 'user') DESC, seq) m
 WHERE m.session_id = s.id;
ALTER TABLE assistant_sessions ENABLE TRIGGER assistant_sessions_touch;
ALTER TABLE assistant_sessions FORCE ROW LEVEL SECURITY;
ALTER TABLE assistant_messages FORCE ROW LEVEL SECURITY;
