-- =============================================================================
-- 0260 · Connected accounts: sign in with Google / Microsoft for mail, and
--        connect Razorpay (OAuth or the merchant's own API key),
--        and one transaction list for every payment channel a person adds.
-- =============================================================================

-- One row per trip to a provider's sign-in page. Single use, ten minutes, tied to the person who started it.
CREATE TABLE oauth_handshakes (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  user_id       uuid NOT NULL REFERENCES users(id),
  provider      text NOT NULL CHECK (provider IN ('google', 'microsoft', 'razorpay')),
  state_hash    bytea NOT NULL UNIQUE CHECK (octet_length(state_hash) = 32),
  verifier_enc  bytea NOT NULL,                        -- PKCE verifier (tenant cipher)
  mailbox_id    uuid,                                  -- set when an existing mailbox signs in again
  connector_id  uuid,
  options       jsonb NOT NULL DEFAULT '{}',
  created_at    timestamptz NOT NULL DEFAULT now(),
  expires_at    timestamptz NOT NULL,
  used_at       timestamptz,
  FOREIGN KEY (org_id, mailbox_id) REFERENCES mailboxes (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, connector_id) REFERENCES connectors (org_id, id) ON DELETE CASCADE
);
CREATE INDEX oauth_handshakes_age ON oauth_handshakes (org_id, expires_at);
SELECT app.enable_tenant_rls('public.oauth_handshakes', 'private');

ALTER TABLE mailboxes DROP CONSTRAINT IF EXISTS mailboxes_status_check;
ALTER TABLE mailboxes ADD CONSTRAINT mailboxes_status_check
  CHECK (status IN ('active', 'needs_reauth', 'paused', 'error', 'disconnected'));
ALTER TABLE mailboxes
  ADD COLUMN label       text CHECK (label IS NULL OR length(label) BETWEEN 1 AND 80),  -- "Our company", "Client: Abc Inc"
  ADD COLUMN sync_cursor jsonb;                                                         -- where the last sync stopped

ALTER TABLE mail_messages DROP CONSTRAINT IF EXISTS mail_messages_source_check;
ALTER TABLE mail_messages ADD CONSTRAINT mail_messages_source_check
  CHECK (source IN ('relay', 'imap', 'manual', 'push', 'sync'));

-- 'channel': any payment gateway, UPI app, wallet or bank a person adds by name, without new code.
ALTER TABLE connectors DROP CONSTRAINT IF EXISTS connectors_provider_check;
ALTER TABLE connectors ADD CONSTRAINT connectors_provider_check
  CHECK (provider IN ('tally', 'zoho_books', 'razorpay', 'stripe', 'notion', 'custom_webhook', 'channel'));
ALTER TABLE connectors
  ADD COLUMN auth_kind   text CHECK (auth_kind IN ('oauth', 'api_key')),
  ADD COLUMN account_ref text CHECK (account_ref IS NULL OR length(account_ref) BETWEEN 1 AND 120),  -- the provider's id for the account
  ADD COLUMN account_id  uuid,                                    -- where its money sits in the books; NULL = gateway clearing
  ADD COLUMN csv_mapping jsonb;                                   -- remembered statement columns
ALTER TABLE connectors ADD FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id);
CREATE UNIQUE INDEX connectors_account ON connectors (org_id, provider, account_ref) WHERE account_ref IS NOT NULL;
CREATE INDEX connectors_account_lookup ON connectors (provider, account_ref) WHERE account_ref IS NOT NULL;

-- Every transaction any channel reports, in one list. Nothing here is in the books until a person records it
-- (or a payment names its KoshAI invoice). Never the payer's email, phone or card.
CREATE TABLE channel_items (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  connector_id   uuid NOT NULL,
  kind           text NOT NULL CHECK (kind IN ('payment', 'debit', 'refund', 'settlement')),
  external_id    text NOT NULL CHECK (length(external_id) BETWEEN 1 AND 200),
  source         text NOT NULL CHECK (source IN ('api', 'webhook', 'statement')),
  status         text NOT NULL CHECK (length(status) BETWEEN 1 AND 40),
  final          boolean NOT NULL DEFAULT false,                     -- the money has moved
  amount_minor   bigint NOT NULL CHECK (amount_minor >= 0),
  fee_minor      bigint NOT NULL DEFAULT 0 CHECK (fee_minor >= 0),   -- includes the GST below
  tax_minor      bigint NOT NULL DEFAULT 0 CHECK (tax_minor >= 0),
  currency       char(3) NOT NULL DEFAULT 'INR',
  method         text CHECK (method IS NULL OR length(method) <= 40),
  reference      text CHECK (reference IS NULL OR length(reference) <= 300),
  parent_ref     text CHECK (parent_ref IS NULL OR length(parent_ref) <= 200),      -- a refund's payment
  settlement_ref text CHECK (settlement_ref IS NULL OR length(settlement_ref) <= 200),
  utr            text CHECK (utr IS NULL OR length(utr) <= 60),
  occurred_at    timestamptz NOT NULL,
  payment_id     uuid,                                               -- recorded as a customer receipt
  proposal_id    uuid,                                               -- recorded as a journal
  ignored_at     timestamptz,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, connector_id, kind, external_id),
  FOREIGN KEY (org_id, connector_id) REFERENCES connectors (org_id, id),
  FOREIGN KEY (org_id, payment_id) REFERENCES payments (org_id, id),
  FOREIGN KEY (org_id, proposal_id) REFERENCES journal_proposals (org_id, id)
);
CREATE INDEX channel_items_recent ON channel_items (org_id, occurred_at DESC);
CREATE TRIGGER channel_items_touch BEFORE UPDATE ON channel_items
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.channel_items');

-- Razorpay sends one webhook per app and names the merchant account; find the workspaces it is connected to.
CREATE FUNCTION app.connectors_for_account(p_provider text, p_account text)
RETURNS TABLE (org_id uuid, connector_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT c.org_id, c.id FROM public.connectors c
   WHERE c.provider = p_provider AND c.account_ref = p_account AND c.auth_kind = 'oauth';
$$;
REVOKE ALL ON FUNCTION app.connectors_for_account(text, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.connectors_for_account(text, text) TO koshai_app;
