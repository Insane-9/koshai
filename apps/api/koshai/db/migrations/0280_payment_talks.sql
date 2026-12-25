-- =============================================================================
-- 0280 · "Talk to Mira" links: a customer says when they will pay
-- -----------------------------------------------------------------------------
-- The customer has no account. The link carries an unguessable token whose hash is stored here.
-- What they confirm on screen is recorded as their answer. It never touches the ledger: a
-- promise is not a payment.
-- =============================================================================

CREATE TABLE payment_talks (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  invoice_id     uuid NOT NULL,
  customer_id    uuid NOT NULL,
  token_hash     bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  language       text NOT NULL DEFAULT 'en-IN' CHECK (language ~ '^[a-z]{2,3}-IN$'),
  status         text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'withdrawn')),
  answer         text CHECK (answer IN ('promise', 'paid', 'question', 'stop')),
  promised_on    date,
  promised_minor bigint CHECK (promised_minor IS NULL OR promised_minor > 0),
  note           text CHECK (note IS NULL OR length(note) <= 500),
  answered_at    timestamptz,
  calls          smallint NOT NULL DEFAULT 0 CHECK (calls >= 0),
  opened_at      timestamptz,
  expires_at     timestamptz NOT NULL,
  created_by     uuid NOT NULL,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, invoice_id) REFERENCES invoices (org_id, id),
  FOREIGN KEY (org_id, customer_id) REFERENCES parties (org_id, id),
  CHECK ((status = 'answered') = (answer IS NOT NULL AND answered_at IS NOT NULL)),
  CHECK (coalesce(answer = 'promise', false) = (promised_on IS NOT NULL AND promised_minor IS NOT NULL))
);
CREATE UNIQUE INDEX payment_talks_one_open ON payment_talks (org_id, invoice_id) WHERE status = 'open';
CREATE INDEX payment_talks_invoice ON payment_talks (org_id, invoice_id, created_at DESC);
CREATE INDEX payment_talks_customer ON payment_talks (org_id, customer_id) WHERE answer = 'stop';
SELECT app.enable_tenant_rls('public.payment_talks');
REVOKE DELETE ON payment_talks FROM koshai_app;

-- The only cross-tenant lookup: SHA-256 of the token -> (org, talk). Everything else runs inside the tenant.
CREATE POLICY payment_talks_resolver ON payment_talks FOR SELECT TO koshai_owner USING (true);
CREATE FUNCTION app.resolve_talk_token(p_token_hash bytea) RETURNS TABLE (org_id uuid, talk_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT t.org_id, t.id FROM payment_talks t WHERE t.token_hash = p_token_hash
$$;
REVOKE ALL ON FUNCTION app.resolve_talk_token(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.resolve_talk_token(bytea) TO koshai_app;
