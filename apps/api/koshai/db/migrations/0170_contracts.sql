-- =============================================================================
-- 0170 · Contracts & e-sign
--   * custom templates (clones of the shipped, code-versioned templates) with
--     immutable versions, and counsel-review attestations
--   * contracts: draft -> ready -> sent -> viewed -> signed|declined|expired|withdrawn
--   * signing requests (hashed single-use tokens), hashed OTPs, signatures,
--     per-contract event trail, ESP callback idempotency
--   * app.resolve_signing_token(): the one cross-tenant lookup, hash -> ids only
-- employee_id is a plain uuid on purpose: the payroll module owns that table.
-- =============================================================================

CREATE TABLE contract_settings (
  org_id            uuid PRIMARY KEY REFERENCES organizations(id),
  notice_warn_days  integer NOT NULL DEFAULT 90 CHECK (notice_warn_days BETWEEN 15 AND 365),
  signing_link_days integer NOT NULL DEFAULT 7 CHECK (signing_link_days BETWEEN 1 AND 30),
  updated_by        uuid REFERENCES users(id),
  updated_at        timestamptz NOT NULL DEFAULT now()
);
SELECT app.enable_tenant_rls('public.contract_settings');

CREATE TABLE contract_templates (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  key          text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{2,60}$'),
  title        text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  category     text NOT NULL CHECK (category IN ('offer_letter', 'employment', 'fixed_term', 'salary_advance', 'cost_recovery', 'nda')),
  base_key     text NOT NULL,
  base_version integer NOT NULL CHECK (base_version > 0),
  created_by   uuid REFERENCES users(id),
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, key)
);
SELECT app.enable_tenant_rls('public.contract_templates');
REVOKE UPDATE, DELETE ON contract_templates FROM koshai_app;
GRANT UPDATE (title) ON contract_templates TO koshai_app;

CREATE TABLE contract_template_versions (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  template_id    uuid NOT NULL,
  version        integer NOT NULL CHECK (version > 0),
  clauses        jsonb NOT NULL CHECK (jsonb_typeof(clauses) = 'array'),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  locked_at      timestamptz,                 -- set once a contract uses it or counsel reviews it
  created_by     uuid REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, template_id, version),
  FOREIGN KEY (org_id, template_id) REFERENCES contract_templates (org_id, id)
);
SELECT app.enable_tenant_rls('public.contract_template_versions');

CREATE TABLE contract_template_reviews (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  template_key     text NOT NULL,
  template_version integer NOT NULL,
  content_sha256   text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  status           text NOT NULL DEFAULT 'reviewed' CHECK (status IN ('reviewed', 'withdrawn')),
  reviewer_name    text NOT NULL CHECK (length(reviewer_name) BETWEEN 2 AND 200),
  reviewer_enrolment_no text,
  reviewed_on      date NOT NULL CHECK (reviewed_on <= current_date + 1),
  note             text CHECK (note IS NULL OR length(note) <= 4000),
  recorded_by      uuid NOT NULL REFERENCES users(id),
  recorded_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX contract_template_reviews_lookup ON contract_template_reviews (org_id, template_key, template_version, recorded_at DESC);
SELECT app.enable_tenant_rls('public.contract_template_reviews', 'append_only');

CREATE TABLE contracts (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  reference           text NOT NULL,
  title               text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  category            text NOT NULL CHECK (category IN ('offer_letter', 'employment', 'fixed_term', 'salary_advance', 'cost_recovery', 'nda')),
  template_key        text NOT NULL,
  template_version    integer NOT NULL,
  template_version_id uuid,                    -- set for custom templates
  template_sha256     text NOT NULL,
  counterparty_name   text NOT NULL CHECK (length(counterparty_name) BETWEEN 1 AND 200),
  counterparty_email  text CHECK (counterparty_email IS NULL OR length(counterparty_email) BETWEEN 3 AND 254),
  employee_id         uuid,                    -- no FK: owned by the payroll module
  variables           jsonb NOT NULL DEFAULT '{}',
  additional_clauses  jsonb NOT NULL DEFAULT '[]',
  status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'ready', 'sent', 'viewed', 'signed', 'declined', 'expired', 'withdrawn')),
  linter_status       text NOT NULL CHECK (linter_status IN ('pass', 'warning', 'blocked')),
  lint_block_count    integer NOT NULL CHECK (lint_block_count >= 0),
  linter_findings     jsonb NOT NULL DEFAULT '[]',
  linter_version      text NOT NULL,
  verification_status text NOT NULL DEFAULT 'unverified' CHECK (verification_status IN ('unverified', 'counsel_reviewed')),
  rendered            jsonb,
  rendered_sha256     text,
  pdf_object_id       uuid,
  pdf_sha256          bytea CHECK (pdf_sha256 IS NULL OR octet_length(pdf_sha256) = 32),
  generated_at        timestamptz,
  esign_provider      text CHECK (esign_provider IN ('internal_otp', 'aadhaar_esp')),
  sent_at             timestamptz,
  sent_by             uuid REFERENCES users(id),
  expires_at          timestamptz,
  viewed_at           timestamptz,
  signed_at           timestamptz,
  closed_at           timestamptz,             -- declined / expired / withdrawn
  close_reason        text CHECK (close_reason IS NULL OR length(close_reason) <= 1000),
  certificate_id      text,
  certificate_object_id uuid,
  certificate_sha256  bytea CHECK (certificate_sha256 IS NULL OR octet_length(certificate_sha256) = 32),
  created_by          uuid REFERENCES users(id),
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, template_version_id) REFERENCES contract_template_versions (org_id, id),
  FOREIGN KEY (org_id, pdf_object_id) REFERENCES stored_objects (org_id, id),
  FOREIGN KEY (org_id, certificate_object_id) REFERENCES stored_objects (org_id, id),
  -- The legal guardrail, structurally: nothing with a block finding, and nothing without a
  -- hashed final PDF, can be ready, sent or signed — whatever code path tries.
  CONSTRAINT contracts_clean_before_signature CHECK (
    status IN ('draft', 'withdrawn') OR
    (lint_block_count = 0 AND linter_status <> 'blocked' AND pdf_sha256 IS NOT NULL AND pdf_object_id IS NOT NULL
     AND rendered_sha256 IS NOT NULL)),
  CONSTRAINT contracts_sent_has_recipient CHECK (
    status IN ('draft', 'ready', 'withdrawn') OR (counterparty_email IS NOT NULL AND esign_provider IS NOT NULL AND sent_at IS NOT NULL)),
  CONSTRAINT contracts_signed_has_certificate CHECK (
    status <> 'signed' OR (signed_at IS NOT NULL AND certificate_sha256 IS NOT NULL AND certificate_id IS NOT NULL))
);
CREATE INDEX contracts_status ON contracts (org_id, status, created_at DESC);
CREATE INDEX contracts_pdf_sha ON contracts (org_id, pdf_sha256);
CREATE INDEX contracts_cert_sha ON contracts (org_id, certificate_sha256);
CREATE INDEX contracts_due ON contracts (org_id, expires_at) WHERE status IN ('sent', 'viewed');
SELECT app.enable_tenant_rls('public.contracts');
REVOKE DELETE ON contracts FROM koshai_app;

CREATE FUNCTION app.contracts_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  v_doc_changed boolean;
BEGIN
  IF OLD.status IN ('signed', 'declined', 'expired', 'withdrawn') THEN
    RAISE EXCEPTION 'a % contract can no longer be changed', OLD.status USING ERRCODE = 'KX010';
  END IF;
  IF NEW.status <> OLD.status AND NOT (
       (OLD.status = 'draft'  AND NEW.status IN ('ready', 'withdrawn'))
    OR (OLD.status = 'ready'  AND NEW.status IN ('draft', 'sent', 'withdrawn'))
    OR (OLD.status = 'sent'   AND NEW.status IN ('viewed', 'signed', 'declined', 'expired', 'withdrawn'))
    OR (OLD.status = 'viewed' AND NEW.status IN ('signed', 'declined', 'expired', 'withdrawn'))) THEN
    RAISE EXCEPTION 'a contract cannot move from % to %', OLD.status, NEW.status USING ERRCODE = 'KX050';
  END IF;
  v_doc_changed := (NEW.variables, NEW.additional_clauses, NEW.template_key, NEW.template_version, NEW.template_sha256,
                    NEW.counterparty_name, NEW.counterparty_email, NEW.title, NEW.rendered_sha256, NEW.pdf_sha256,
                    NEW.pdf_object_id, NEW.org_id, NEW.reference)
                   IS DISTINCT FROM
                   (OLD.variables, OLD.additional_clauses, OLD.template_key, OLD.template_version, OLD.template_sha256,
                    OLD.counterparty_name, OLD.counterparty_email, OLD.title, OLD.rendered_sha256, OLD.pdf_sha256,
                    OLD.pdf_object_id, OLD.org_id, OLD.reference);
  IF v_doc_changed AND (OLD.status IN ('sent', 'viewed') OR (OLD.status = 'ready' AND NEW.status <> 'draft')) THEN
    RAISE EXCEPTION 'the document is frozen once it is ready or sent; return it to draft or withdraw it' USING ERRCODE = 'KX010';
  END IF;
  NEW.updated_at := now();
  RETURN NEW;
END $$;
CREATE TRIGGER contracts_guard BEFORE UPDATE ON contracts FOR EACH ROW EXECUTE FUNCTION app.contracts_guard();

-- A template version is immutable once a contract uses it or it has been locked.
CREATE FUNCTION app.contract_template_version_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.locked_at IS NOT NULL
     OR EXISTS (SELECT 1 FROM contracts c WHERE c.org_id = OLD.org_id AND c.template_version_id = OLD.id) THEN
    RAISE EXCEPTION 'template version % is in use and immutable; create a new version', OLD.version USING ERRCODE = 'KX010';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER contract_template_versions_guard BEFORE UPDATE OR DELETE ON contract_template_versions
  FOR EACH ROW EXECUTE FUNCTION app.contract_template_version_guard();

-- Per-contract trail (feeds the completion certificate). Append-only.
CREATE TABLE contract_events (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  contract_id uuid NOT NULL,
  at          timestamptz NOT NULL DEFAULT clock_timestamp(),
  kind        text NOT NULL,
  actor_kind  text NOT NULL,
  actor_user_id uuid,
  ip          inet,
  user_agent  text,
  detail      jsonb NOT NULL DEFAULT '{}',
  FOREIGN KEY (org_id, contract_id) REFERENCES contracts (org_id, id)
);
CREATE INDEX contract_events_contract ON contract_events (org_id, contract_id, id);
SELECT app.enable_tenant_rls('public.contract_events', 'append_only');

-- One row per "send". The emailed token (or the reference handed to an ESP) is stored only as SHA-256.
CREATE TABLE contract_signing_requests (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  contract_id        uuid NOT NULL,
  provider           text NOT NULL CHECK (provider IN ('internal_otp', 'aadhaar_esp')),
  token_hash         bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
  document_sha256    bytea NOT NULL CHECK (octet_length(document_sha256) = 32),
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'completed', 'declined', 'cancelled', 'expired', 'locked')),
  expires_at         timestamptz NOT NULL,
  otp_sent_count     integer NOT NULL DEFAULT 0,
  mismatch_count     integer NOT NULL DEFAULT 0,
  grant_hash         bytea,                    -- short-lived proof that the OTP was verified by this client
  grant_expires_at   timestamptz,
  otp_verified_at    timestamptz,
  provider_ref       text,
  created_by         uuid REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  closed_at          timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, contract_id) REFERENCES contracts (org_id, id)
);
CREATE UNIQUE INDEX contract_signing_requests_one_active ON contract_signing_requests (org_id, contract_id) WHERE status = 'active';
SELECT app.enable_tenant_rls('public.contract_signing_requests', 'private');
REVOKE DELETE ON contract_signing_requests FROM koshai_app;

CREATE TABLE contract_signing_otps (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  request_id  uuid NOT NULL,
  code_hash   bytea NOT NULL CHECK (octet_length(code_hash) = 32),   -- HMAC(pepper, request id, code)
  attempts    integer NOT NULL DEFAULT 0,
  expires_at  timestamptz NOT NULL,
  consumed_at timestamptz,
  ip          inet,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, request_id) REFERENCES contract_signing_requests (org_id, id)
);
CREATE INDEX contract_signing_otps_request ON contract_signing_otps (org_id, request_id, created_at DESC);
SELECT app.enable_tenant_rls('public.contract_signing_otps', 'private');
REVOKE DELETE ON contract_signing_otps FROM koshai_app;

CREATE TABLE contract_signatures (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  contract_id     uuid NOT NULL,
  request_id      uuid NOT NULL,
  provider        text NOT NULL CHECK (provider IN ('internal_otp', 'aadhaar_esp')),
  signer_name     text NOT NULL,
  signer_email    text NOT NULL,
  consent_text    text NOT NULL,
  document_sha256 bytea NOT NULL CHECK (octet_length(document_sha256) = 32),
  signed_at       timestamptz NOT NULL DEFAULT now(),
  ip              inet,
  user_agent      text,
  evidence        jsonb NOT NULL DEFAULT '{}',
  UNIQUE (org_id, id),
  UNIQUE (org_id, contract_id),
  FOREIGN KEY (org_id, contract_id) REFERENCES contracts (org_id, id),
  FOREIGN KEY (org_id, request_id) REFERENCES contract_signing_requests (org_id, id)
);
SELECT app.enable_tenant_rls('public.contract_signatures', 'append_only');

-- A signature can only be recorded against a contract that is out for signature, and only
-- over the exact document that was sent.
CREATE FUNCTION app.contract_signature_guard() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  v_status text;
  v_sha bytea;
BEGIN
  SELECT c.status, c.pdf_sha256 INTO v_status, v_sha FROM contracts c
   WHERE c.org_id = NEW.org_id AND c.id = NEW.contract_id FOR UPDATE;
  IF v_status IS NULL OR v_status NOT IN ('sent', 'viewed') THEN
    RAISE EXCEPTION 'this contract is not awaiting signature' USING ERRCODE = 'KX050';
  END IF;
  IF v_sha IS DISTINCT FROM NEW.document_sha256 THEN
    RAISE EXCEPTION 'the signature does not cover the current document' USING ERRCODE = 'KX050';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER contract_signatures_guard BEFORE INSERT ON contract_signatures
  FOR EACH ROW EXECUTE FUNCTION app.contract_signature_guard();

-- ESP callbacks: one row per provider event id => duplicate deliveries are harmless.
CREATE TABLE contract_esign_callbacks (
  org_id         uuid NOT NULL REFERENCES organizations(id),
  provider       text NOT NULL,
  event_id       text NOT NULL CHECK (length(event_id) BETWEEN 8 AND 128),
  request_id     uuid NOT NULL,
  payload_sha256 bytea NOT NULL,
  outcome        text NOT NULL,
  received_at    timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, provider, event_id),
  FOREIGN KEY (org_id, request_id) REFERENCES contract_signing_requests (org_id, id)
);
SELECT app.enable_tenant_rls('public.contract_esign_callbacks', 'private');
REVOKE UPDATE, DELETE ON contract_esign_callbacks FROM koshai_app;

-- ---------------------------------------------------------------------------
-- Signers have no session and no tenant. This is the ONLY cross-tenant lookup:
-- SHA-256 of an unguessable 256-bit token -> (org_id, contract_id), nothing else.
-- All further work happens in an ordinary RLS-confined tenant transaction.
-- ---------------------------------------------------------------------------
CREATE POLICY contract_signing_requests_resolver ON contract_signing_requests
  FOR SELECT TO koshai_owner USING (true);

CREATE FUNCTION app.resolve_signing_token(p_token_hash bytea)
RETURNS TABLE (org_id uuid, contract_id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT r.org_id, r.contract_id FROM contract_signing_requests r WHERE r.token_hash = p_token_hash
$$;
REVOKE ALL ON FUNCTION app.resolve_signing_token(bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.resolve_signing_token(bytea) TO koshai_app;
