-- =============================================================================
-- 0300 · The owner's own voice on a payment link, in the customer's language
-- -----------------------------------------------------------------------------
-- The owner records a short note. Sarvam Content Studio dubs it, keeping their voice. The customer hears it only
-- after the owner has listened and agreed ('approved').
-- =============================================================================

CREATE TABLE talk_voice_notes (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  talk_id       uuid NOT NULL,
  spoken        text NOT NULL CHECK (spoken ~ '^[a-z]{2,3}-IN$'),
  language      text NOT NULL CHECK (language ~ '^[a-z]{2,3}-IN$'),
  seconds       smallint NOT NULL CHECK (seconds BETWEEN 1 AND 60),
  status        text NOT NULL CHECK (status IN ('working', 'ready', 'approved', 'failed', 'removed')),
  source_id     uuid NOT NULL,
  dubbed_id     uuid,
  job_id        text,
  words         text CHECK (length(words) <= 4000),
  words_english text CHECK (length(words_english) <= 4000),
  approved_at   timestamptz,
  heard_at      timestamptz,
  created_by    uuid NOT NULL,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, talk_id) REFERENCES payment_talks (org_id, id),
  FOREIGN KEY (org_id, source_id) REFERENCES stored_objects (org_id, id),
  FOREIGN KEY (org_id, dubbed_id) REFERENCES stored_objects (org_id, id),
  CHECK (spoken = language OR status NOT IN ('ready', 'approved') OR dubbed_id IS NOT NULL),
  CHECK (status <> 'approved' OR approved_at IS NOT NULL)
);
CREATE UNIQUE INDEX talk_voice_notes_one_live ON talk_voice_notes (org_id, talk_id) WHERE status IN ('working', 'ready', 'approved');
SELECT app.enable_tenant_rls('public.talk_voice_notes');
REVOKE DELETE ON talk_voice_notes FROM koshai_app;
