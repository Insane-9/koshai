-- =============================================================================
-- 0183 · Connectors: Stripe, webhook outcomes, out-of-order object state,
--        notes action items. Additive over 0180/0181.
-- =============================================================================

ALTER TABLE connectors DROP CONSTRAINT IF EXISTS connectors_provider_check;
ALTER TABLE connectors ADD CONSTRAINT connectors_provider_check
  CHECK (provider IN ('tally', 'zoho_books', 'razorpay', 'stripe', 'notion', 'custom_webhook'));
ALTER TABLE connectors DROP CONSTRAINT IF EXISTS connectors_status_check;
ALTER TABLE connectors ADD CONSTRAINT connectors_status_check
  CHECK (status IN ('active', 'needs_reauth', 'quarantined', 'disabled'));
ALTER TABLE connectors
  ADD COLUMN last_error text CHECK (last_error IS NULL OR length(last_error) <= 500);

ALTER TABLE connector_sync_runs DROP CONSTRAINT IF EXISTS connector_sync_runs_status_check;
ALTER TABLE connector_sync_runs ADD CONSTRAINT connector_sync_runs_status_check
  CHECK (status IN ('running', 'completed', 'needs_reauth', 'failed', 'not_configured'));

-- Outcome of each verified delivery, written in the SAME transaction as its effect.
-- `payload` holds a minimal summary (ids, amounts, states) — never payer contact details.
ALTER TABLE inbound_webhook_events
  ADD COLUMN status           text NOT NULL DEFAULT 'processed'
                                CHECK (status IN ('processed', 'ignored', 'unmatched', 'stale', 'needs_review', 'failed')),
  ADD COLUMN object_type      text CHECK (object_type IS NULL OR length(object_type) <= 40),
  ADD COLUMN object_id        text CHECK (object_id IS NULL OR length(object_id) <= 200),
  ADD COLUMN event_created_at timestamptz,
  ADD COLUMN payment_id       uuid,
  ADD COLUMN result           jsonb NOT NULL DEFAULT '{}';
CREATE INDEX inbound_webhook_events_recent ON inbound_webhook_events (org_id, connector_id, received_at DESC);

-- Latest known state of a provider object (payment, refund). State only moves forward,
-- so a late, older event can never undo a newer one.
CREATE TABLE connector_objects (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  connector_id  uuid NOT NULL,
  object_type   text NOT NULL CHECK (length(object_type) BETWEEN 1 AND 40),
  external_id   text NOT NULL CHECK (length(external_id) BETWEEN 1 AND 200),
  state         text NOT NULL CHECK (length(state) BETWEEN 1 AND 40),
  state_rank    smallint NOT NULL,
  state_at      timestamptz,
  last_event_id text CHECK (last_event_id IS NULL OR length(last_event_id) <= 200),
  amount_minor  bigint CHECK (amount_minor IS NULL OR amount_minor >= 0),
  currency      char(3),
  payment_id    uuid,
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, connector_id, object_type, external_id),
  FOREIGN KEY (org_id, connector_id) REFERENCES connectors (org_id, id)
);
CREATE TRIGGER connector_objects_touch BEFORE UPDATE ON connector_objects
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.connector_objects');

-- Action items found in imported notes (Obsidian upload, Notion). Only the item is kept, never the note.
CREATE TABLE note_action_items (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  source           text NOT NULL CHECK (source IN ('obsidian', 'notion')),
  connector_id     uuid,
  source_ref       text NOT NULL CHECK (length(source_ref) BETWEEN 1 AND 200),
  line_no          integer CHECK (line_no IS NULL OR line_no >= 1),
  fingerprint      bytea NOT NULL CHECK (octet_length(fingerprint) = 32),
  text             text NOT NULL CHECK (length(text) BETWEEN 1 AND 500),
  due_on           date,
  amount_minor     bigint CHECK (amount_minor IS NULL OR amount_minor >= 0),
  status           text NOT NULL DEFAULT 'pending_review' CHECK (status IN ('pending_review', 'accepted', 'dismissed')),
  capture_draft_id uuid,
  created_by       uuid REFERENCES users(id),
  reviewed_by      uuid REFERENCES users(id),
  reviewed_at      timestamptz,
  created_at       timestamptz NOT NULL DEFAULT now(),
  updated_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, fingerprint),
  FOREIGN KEY (org_id, connector_id) REFERENCES connectors (org_id, id),
  FOREIGN KEY (org_id, capture_draft_id) REFERENCES capture_drafts (org_id, id)
);
CREATE INDEX note_action_items_review ON note_action_items (org_id, status, created_at DESC);
CREATE TRIGGER note_action_items_touch BEFORE UPDATE ON note_action_items
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.note_action_items');
