-- =============================================================================
-- 0240 · Reminders, and details that arrive after an entry was logged
-- -----------------------------------------------------------------------------
-- A reminder belongs to one person and never moves money: it can only point back
-- at a capture draft and say what is still missing. Firing is a durable job that
-- runs at due_at; a job whose due_at no longer matches (snoozed, done) does nothing.
--
-- entry_details holds what a posted entry cannot take any more (serial number,
-- brand, the invoice file). The ledger and the draft itself stay untouched.
-- =============================================================================

CREATE TABLE entry_details (
  org_id      uuid NOT NULL REFERENCES organizations(id),
  draft_id    uuid NOT NULL,
  field       text NOT NULL CHECK (field IN ('brand', 'serial', 'warranty', 'invoice')),
  value       text NOT NULL CHECK (length(value) BETWEEN 1 AND 200),
  object_id   uuid,                                  -- the uploaded file, for 'invoice'
  updated_by  uuid NOT NULL REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, draft_id, field),
  FOREIGN KEY (org_id, draft_id) REFERENCES capture_drafts (org_id, id),
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id),
  CHECK (field <> 'invoice' OR object_id IS NOT NULL)
);
CREATE TRIGGER entry_details_touch BEFORE UPDATE ON entry_details
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.entry_details');
REVOKE DELETE ON entry_details FROM koshai_app;

CREATE TABLE reminders (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  user_id     uuid NOT NULL REFERENCES users(id),
  kind        text NOT NULL CHECK (kind IN ('general', 'detail', 'entry')),   -- entry = finish a half-done draft
  draft_id    uuid,
  field       text CHECK (field IS NULL OR field IN ('brand', 'serial', 'warranty', 'invoice')),
  title       text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  due_at      timestamptz NOT NULL,
  status      text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'due', 'done', 'cancelled')),
  snoozes     integer NOT NULL DEFAULT 0,
  fired_at    timestamptz,
  closed_at   timestamptz,
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, draft_id) REFERENCES capture_drafts (org_id, id),
  CHECK ((kind = 'general') = (draft_id IS NULL)),
  CHECK ((kind = 'detail') = (field IS NOT NULL))
);
CREATE INDEX reminders_mine ON reminders (org_id, user_id, status, due_at);
-- One open reminder per missing thing: asking again moves the time instead of piling up.
CREATE UNIQUE INDEX reminders_one_open ON reminders (org_id, user_id, draft_id, kind, coalesce(field, ''))
  WHERE draft_id IS NOT NULL AND status IN ('pending', 'due');
CREATE TRIGGER reminders_touch BEFORE UPDATE ON reminders
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.reminders', 'private');
