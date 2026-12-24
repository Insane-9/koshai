-- =============================================================================
-- 0182 · Mail: signed relay + IMAP mailboxes, attachment sandbox records,
--        richer BEC metadata. Additive over 0180 so existing dev databases keep working.
--
-- Privacy rule: nothing about a NON-financial email is ever written here except the
-- per-mailbox counter `dropped_non_financial`. Rows exist only for financial mail.
-- =============================================================================

ALTER TABLE mailboxes DROP CONSTRAINT IF EXISTS mailboxes_provider_check;
ALTER TABLE mailboxes ADD CONSTRAINT mailboxes_provider_check
  CHECK (provider IN ('gmail', 'microsoft365', 'manual_relay', 'imap'));
ALTER TABLE mailboxes DROP CONSTRAINT IF EXISTS mailboxes_status_check;
ALTER TABLE mailboxes ADD CONSTRAINT mailboxes_status_check
  CHECK (status IN ('active', 'needs_reauth', 'paused', 'error'));

ALTER TABLE mailboxes
  ADD COLUMN inbound_secret_enc bytea,                 -- HMAC key for /inbound/email (tenant cipher)
  ADD COLUMN credentials_enc    bytea,                 -- IMAP login (tenant cipher, JSON)
  ADD COLUMN authserv_id        text CHECK (authserv_id IS NULL OR length(authserv_id) BETWEEN 1 AND 253),
  ADD COLUMN imap_uidvalidity   bigint,
  ADD COLUMN imap_last_uid      bigint NOT NULL DEFAULT 0 CHECK (imap_last_uid >= 0),
  ADD COLUMN financial_count    bigint NOT NULL DEFAULT 0 CHECK (financial_count >= 0),
  ADD COLUMN last_error         text CHECK (last_error IS NULL OR length(last_error) <= 500),
  ADD COLUMN updated_at         timestamptz NOT NULL DEFAULT now();
CREATE TRIGGER mailboxes_touch BEFORE UPDATE ON mailboxes
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

ALTER TABLE mail_messages DROP CONSTRAINT IF EXISTS mail_messages_classification_check;
ALTER TABLE mail_messages ADD CONSTRAINT mail_messages_classification_check
  CHECK (classification IN ('invoice', 'receipt', 'bank_alert', 'vendor_bank_change', 'statement', 'payment'));
ALTER TABLE mail_messages DROP CONSTRAINT IF EXISTS mail_messages_status_check;
ALTER TABLE mail_messages ADD CONSTRAINT mail_messages_status_check
  CHECK (status IN ('processing', 'processed', 'quarantined_bec', 'needs_review', 'reviewed'));

ALTER TABLE mail_messages
  ADD COLUMN source            text NOT NULL DEFAULT 'relay' CHECK (source IN ('relay', 'imap', 'manual', 'push')),
  ADD COLUMN classifier        text NOT NULL DEFAULT 'rules' CHECK (classifier IN ('rules', 'prism')),
  ADD COLUMN bank_change       boolean NOT NULL DEFAULT false,
  ADD COLUMN lookalike_of      text CHECK (lookalike_of IS NULL OR length(lookalike_of) <= 253),
  ADD COLUMN lookalike_score   smallint NOT NULL DEFAULT 0 CHECK (lookalike_score BETWEEN 0 AND 100),
  ADD COLUMN attachment_count  integer NOT NULL DEFAULT 0 CHECK (attachment_count >= 0),
  ADD COLUMN quarantined_count integer NOT NULL DEFAULT 0 CHECK (quarantined_count >= 0),
  ADD COLUMN reviewed_by       uuid REFERENCES users(id),
  ADD COLUMN reviewed_at       timestamptz,
  ADD COLUMN review_note       text CHECK (review_note IS NULL OR length(review_note) <= 1000),
  ADD COLUMN updated_at        timestamptz NOT NULL DEFAULT now();
CREATE TRIGGER mail_messages_touch BEFORE UPDATE ON mail_messages
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- One row per attachment of a FINANCIAL message: where its bytes went (or why they did not).
CREATE TABLE mail_attachments (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  message_id       uuid NOT NULL,
  position         smallint NOT NULL CHECK (position BETWEEN 0 AND 49),
  filename         text NOT NULL CHECK (length(filename) BETWEEN 1 AND 160),
  mime             text NOT NULL CHECK (length(mime) <= 100),
  size_bytes       bigint NOT NULL CHECK (size_bytes >= 0),
  sha256           bytea NOT NULL CHECK (octet_length(sha256) = 32),
  status           text NOT NULL CHECK (status IN ('stored', 'draft', 'quarantined', 'skipped')),
  reasons          jsonb NOT NULL DEFAULT '[]',
  object_id        uuid,
  capture_draft_id uuid,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, message_id, position),
  FOREIGN KEY (org_id, message_id) REFERENCES mail_messages (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id),
  FOREIGN KEY (org_id, capture_draft_id) REFERENCES capture_drafts (org_id, id)
);
SELECT app.enable_tenant_rls('public.mail_attachments');

-- Signed relay deliveries name a mailbox; resolve its tenant before entering a tenant transaction.
CREATE POLICY mailboxes_system_lookup ON public.mailboxes
  FOR SELECT TO koshai_owner USING (true);

CREATE FUNCTION app.mailbox_org(p_mailbox_id uuid)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT org_id FROM public.mailboxes WHERE id = p_mailbox_id;
$$;
REVOKE ALL ON FUNCTION app.mailbox_org(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.mailbox_org(uuid) TO koshai_app;
