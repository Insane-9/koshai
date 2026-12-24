-- =============================================================================
-- 0180 · Mail intelligence (in-memory privacy gate, BEC protection) &
--        Connectors (inbound HMAC webhooks, checkpoints, Tally/JSON exports)
-- =============================================================================

CREATE TABLE mailboxes (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  provider        text NOT NULL CHECK (provider IN ('gmail', 'microsoft365', 'manual_relay')),
  email           text NOT NULL CHECK (length(email) BETWEEN 3 AND 254),
  status          text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'needs_reauth', 'paused')),
  oauth_token_enc bytea,
  dropped_non_financial bigint NOT NULL DEFAULT 0,
  last_synced_at  timestamptz,
  created_by      uuid REFERENCES users(id),
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, email)
);
SELECT app.enable_tenant_rls('public.mailboxes', 'private');

-- Only financial email metadata is persisted here. Non-financial mail is dropped in memory.
CREATE TABLE mail_messages (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  mailbox_id       uuid NOT NULL,
  message_id_hash  bytea NOT NULL CHECK (octet_length(message_id_hash) = 32),
  sender_domain    text NOT NULL CHECK (length(sender_domain) <= 253),
  sender_masked    text NOT NULL CHECK (length(sender_masked) <= 254),
  subject          text NOT NULL CHECK (length(subject) <= 300),
  received_at      timestamptz NOT NULL,
  classification   text NOT NULL CHECK (classification IN ('invoice', 'receipt', 'bank_alert', 'vendor_bank_change', 'statement')),
  auth_spf         text NOT NULL DEFAULT 'none',
  auth_dkim        text NOT NULL DEFAULT 'none',
  auth_dmarc       text NOT NULL DEFAULT 'none',
  spoof_reasons    jsonb NOT NULL DEFAULT '[]',
  bec_flagged      boolean NOT NULL DEFAULT false,
  capture_draft_id uuid,
  status           text NOT NULL DEFAULT 'processed' CHECK (status IN ('processed', 'quarantined_bec')),
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, mailbox_id, message_id_hash),
  FOREIGN KEY (org_id, mailbox_id) REFERENCES mailboxes (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, capture_draft_id) REFERENCES capture_drafts (org_id, id)
);
CREATE INDEX mail_messages_recent ON mail_messages (org_id, received_at DESC);
SELECT app.enable_tenant_rls('public.mail_messages');

CREATE TABLE connectors (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  provider           text NOT NULL CHECK (provider IN ('tally', 'zoho_books', 'razorpay', 'notion', 'custom_webhook')),
  display_name       text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 120),
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'needs_reauth', 'quarantined')),
  config             jsonb NOT NULL DEFAULT '{}',
  credentials_enc    bytea,
  webhook_secret_enc bytea,
  checkpoint         jsonb NOT NULL DEFAULT '{}',
  last_sync_at       timestamptz,
  created_by         uuid REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  updated_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE TRIGGER connectors_touch BEFORE UPDATE ON connectors
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.connectors', 'private');

CREATE TABLE inbound_webhook_events (
  id                uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id            uuid NOT NULL REFERENCES organizations(id),
  connector_id      uuid NOT NULL,
  external_event_id text NOT NULL CHECK (length(external_event_id) BETWEEN 1 AND 200),
  event_type        text NOT NULL CHECK (length(event_type) BETWEEN 1 AND 120),
  payload           jsonb NOT NULL DEFAULT '{}',
  capture_draft_id  uuid,
  received_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, connector_id, external_event_id),
  FOREIGN KEY (org_id, connector_id) REFERENCES connectors (org_id, id),
  FOREIGN KEY (org_id, capture_draft_id) REFERENCES capture_drafts (org_id, id)
);
SELECT app.enable_tenant_rls('public.inbound_webhook_events', 'append_only');

CREATE TABLE connector_sync_runs (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  connector_id     uuid NOT NULL,
  direction        text NOT NULL CHECK (direction IN ('import', 'export')),
  status           text NOT NULL CHECK (status IN ('running', 'completed', 'needs_reauth', 'failed')),
  items_processed  integer NOT NULL DEFAULT 0,
  checkpoint_after jsonb,
  error            text CHECK (error IS NULL OR length(error) <= 1000),
  started_at       timestamptz NOT NULL DEFAULT now(),
  finished_at      timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, connector_id) REFERENCES connectors (org_id, id)
);
SELECT app.enable_tenant_rls('public.connector_sync_runs');
