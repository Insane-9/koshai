-- =============================================================================
-- 0120 · Capture ("whisper-to-ledger"): reviewed drafts from voice, text and
--        documents; per-workspace ASR keyterms; learned counterparty -> account
--        memory; raw AI usage for cost visibility.
--
-- A draft is a PROPOSAL. Nothing in this file can touch the ledger: confirmation
-- hands the draft to the approval engine (or to the module that claimed its kind).
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Capture drafts
-- ---------------------------------------------------------------------------
CREATE TABLE capture_drafts (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  created_by          uuid NOT NULL REFERENCES users(id),
  source              text NOT NULL CHECK (source IN ('voice', 'text', 'document', 'email', 'sync')),
  kind                text NOT NULL DEFAULT 'unknown'
                        CHECK (kind IN ('expense', 'income', 'transfer', 'bill', 'invoice', 'claim', 'note', 'unknown')),
  status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'needs_clarification', 'confirmed', 'posted', 'discarded',
                                          'rejected', 'needs_attention')),
  status_reason       text CHECK (status_reason IS NULL OR length(status_reason) <= 1000),
  refusal_reason      text CHECK (refusal_reason IS NULL OR length(refusal_reason) <= 1000),

  -- What was said / typed / read. Untrusted data, stored verbatim for the reviewer.
  transcript          text CHECK (transcript IS NULL OR length(transcript) <= 8000),
  language            text CHECK (language IS NULL OR length(language) <= 16),
  -- Audio is kept only when the workspace opted in (settings.capture.retain_audio); the
  -- SHA-256 is always kept so a replayed clip is recognisable.
  audio_object_id     uuid,
  audio_sha256        bytea CHECK (audio_sha256 IS NULL OR octet_length(audio_sha256) = 32),
  document_object_id  uuid,
  document_sha256     bytea CHECK (document_sha256 IS NULL OR octet_length(document_sha256) = 32),

  -- The deterministic interpretation and what would be posted.
  intent              jsonb NOT NULL DEFAULT '{}',
  proposed_journal    jsonb,
  confidences         jsonb NOT NULL DEFAULT '{}',      -- field -> 0..1
  confidence_bps      integer NOT NULL DEFAULT 0 CHECK (confidence_bps BETWEEN 0 AND 10000),
  clarifications      jsonb NOT NULL DEFAULT '[]',      -- open questions, most important first
  warnings            jsonb NOT NULL DEFAULT '[]',
  extracted           jsonb,                            -- validated document extraction (documents only)
  sensitive_enc       bytea,                            -- tenant-encrypted identifiers (e.g. supplier PAN)

  -- Denormalised for lists and filters; always derived from `intent`.
  amount_minor        bigint CHECK (amount_minor IS NULL OR amount_minor > 0),
  currency            char(3) NOT NULL DEFAULT 'INR',
  entry_date          date,
  counterparty        text CHECK (counterparty IS NULL OR length(counterparty) <= 200),

  -- Offline idempotency: the device's id for this capture and when it happened there.
  client_id           text CHECK (client_id IS NULL OR client_id ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{7,99}$'),
  captured_at         timestamptz NOT NULL DEFAULT now(),
  latency             jsonb NOT NULL DEFAULT '{}',      -- {asr_ms, nlu_ms, extract_ms, total_ms}

  -- Outcome links.
  journal_proposal_id uuid,
  approval_request_id uuid,
  posted_entry_id     uuid,
  consumer_result     jsonb,                            -- {"type": "bill", "id": ...} from the claiming module
  reviewed_by         uuid REFERENCES users(id),
  confirmed_at        timestamptz,
  discarded_at        timestamptz,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),

  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, audio_object_id) REFERENCES stored_objects (org_id, id),
  FOREIGN KEY (org_id, document_object_id) REFERENCES stored_objects (org_id, id),
  FOREIGN KEY (org_id, journal_proposal_id) REFERENCES journal_proposals (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  -- A refused capture can never carry something postable.
  CHECK (refusal_reason IS NULL OR (proposed_journal IS NULL AND kind IN ('unknown', 'note'))),
  CHECK (status <> 'posted' OR posted_entry_id IS NOT NULL OR consumer_result IS NOT NULL)
);
CREATE UNIQUE INDEX capture_drafts_client_id ON capture_drafts (org_id, client_id) WHERE client_id IS NOT NULL;
CREATE INDEX capture_drafts_status ON capture_drafts (org_id, status, created_at DESC);
CREATE INDEX capture_drafts_creator ON capture_drafts (org_id, created_by, created_at DESC);
CREATE INDEX capture_drafts_document ON capture_drafts (org_id, document_sha256) WHERE document_sha256 IS NOT NULL;
CREATE INDEX capture_drafts_proposal ON capture_drafts (org_id, journal_proposal_id) WHERE journal_proposal_id IS NOT NULL;
CREATE TRIGGER capture_drafts_touch BEFORE UPDATE ON capture_drafts
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

-- Lifecycle guard (defence in depth behind the service layer):
--   * who captured it, from what, and the original words never change;
--   * a refusal is permanent: a refused draft can only be discarded;
--   * posted and discarded drafts are closed for good.
CREATE FUNCTION app.capture_drafts_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.org_id, NEW.created_by, NEW.source, NEW.created_at)
       IS DISTINCT FROM (OLD.org_id, OLD.created_by, OLD.source, OLD.created_at)
     OR NEW.client_id IS DISTINCT FROM OLD.client_id
     OR NEW.transcript IS DISTINCT FROM OLD.transcript
     OR NEW.audio_sha256 IS DISTINCT FROM OLD.audio_sha256
     OR NEW.document_sha256 IS DISTINCT FROM OLD.document_sha256 THEN
    RAISE EXCEPTION 'the origin of a capture draft is immutable' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.refusal_reason IS NOT NULL
     AND (NEW.refusal_reason IS DISTINCT FROM OLD.refusal_reason
          OR NEW.status NOT IN ('rejected', 'discarded')
          OR NEW.kind IS DISTINCT FROM OLD.kind
          OR NEW.intent IS DISTINCT FROM OLD.intent) THEN
    RAISE EXCEPTION 'a refused capture cannot be edited or confirmed' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('posted', 'discarded')
     AND (NEW.status, NEW.kind, NEW.amount_minor, NEW.entry_date, NEW.posted_entry_id, NEW.journal_proposal_id)
           IS DISTINCT FROM
         (OLD.status, OLD.kind, OLD.amount_minor, OLD.entry_date, OLD.posted_entry_id, OLD.journal_proposal_id) THEN
    RAISE EXCEPTION 'this capture draft is closed (%)', OLD.status USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('posted', 'discarded') AND (NEW.intent IS DISTINCT FROM OLD.intent
                                                OR NEW.proposed_journal IS DISTINCT FROM OLD.proposed_journal) THEN
    RAISE EXCEPTION 'this capture draft is closed (%)', OLD.status USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER capture_drafts_guard BEFORE UPDATE ON capture_drafts
  FOR EACH ROW EXECUTE FUNCTION app.capture_drafts_guard();

SELECT app.enable_tenant_rls('public.capture_drafts');
REVOKE DELETE ON capture_drafts FROM koshai_app;          -- drafts are discarded, never erased

-- ---------------------------------------------------------------------------
-- Keyterms: vendor / product / project names fed to Saaras keyterm prompting.
-- The API accepts at most 50 terms of 64 characters; the limit is enforced here too.
-- ---------------------------------------------------------------------------
CREATE TABLE capture_keyterms (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  term            text NOT NULL CHECK (length(term) BETWEEN 1 AND 64 AND term !~ '[[:cntrl:]]'),
  term_normalized text NOT NULL,
  kind            text NOT NULL DEFAULT 'other'
                    CHECK (kind IN ('vendor', 'customer', 'account', 'project', 'cost_center', 'product', 'person', 'other')),
  created_by      uuid REFERENCES users(id),
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, term_normalized)
);

CREATE FUNCTION app.capture_keyterms_limit() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  -- Serialise inserts per tenant so two concurrent requests cannot both squeeze past the limit.
  PERFORM pg_advisory_xact_lock(hashtextextended('capture_keyterms:' || NEW.org_id::text, 0));
  IF (SELECT count(*) FROM capture_keyterms k WHERE k.org_id = NEW.org_id) >= 50 THEN
    RAISE EXCEPTION 'a workspace can have at most 50 keyterms' USING ERRCODE = 'KX012';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER capture_keyterms_limit BEFORE INSERT ON capture_keyterms
  FOR EACH ROW EXECUTE FUNCTION app.capture_keyterms_limit();
SELECT app.enable_tenant_rls('public.capture_keyterms');

-- ---------------------------------------------------------------------------
-- Account memory: what this workspace confirmed last time for a counterparty.
-- Learned only from confirmed drafts — never from a model, never from another tenant.
-- ---------------------------------------------------------------------------
CREATE TABLE capture_account_memory (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  counterparty_key    text NOT NULL CHECK (length(counterparty_key) BETWEEN 1 AND 200),
  counterparty        text NOT NULL CHECK (length(counterparty) BETWEEN 1 AND 200),
  kind                text NOT NULL CHECK (kind IN ('expense', 'income', 'bill', 'invoice', 'claim')),
  category_account_id uuid,
  payment_account_id  uuid,
  hits                integer NOT NULL DEFAULT 1 CHECK (hits > 0),
  last_draft_id       uuid,
  last_used_at        timestamptz NOT NULL DEFAULT now(),
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, counterparty_key, kind),
  FOREIGN KEY (org_id, category_account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, payment_account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, last_draft_id) REFERENCES capture_drafts (org_id, id)
);
SELECT app.enable_tenant_rls('public.capture_account_memory');

-- ---------------------------------------------------------------------------
-- AI usage: one row per model call, raw units only (no prices — tariffs change).
-- ---------------------------------------------------------------------------
CREATE TABLE ai_usage (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  user_id          uuid,
  module           text NOT NULL DEFAULT 'capture' CHECK (module ~ '^[a-z][a-z0-9_]{1,30}$'),
  draft_id         uuid,
  capability       text NOT NULL,          -- transcribe | transcribe_stream | speak | decide | embed | chat | ...
  provider         text NOT NULL,
  model            text NOT NULL,
  input_tokens     bigint NOT NULL DEFAULT 0 CHECK (input_tokens >= 0),
  output_tokens    bigint NOT NULL DEFAULT 0 CHECK (output_tokens >= 0),
  reasoning_tokens bigint NOT NULL DEFAULT 0 CHECK (reasoning_tokens >= 0),
  cached_tokens    bigint NOT NULL DEFAULT 0 CHECK (cached_tokens >= 0),
  audio_ms         bigint CHECK (audio_ms IS NULL OR audio_ms >= 0),
  characters       integer NOT NULL DEFAULT 0 CHECK (characters >= 0),
  pages            integer NOT NULL DEFAULT 0 CHECK (pages >= 0),
  images           integer NOT NULL DEFAULT 0 CHECK (images >= 0),
  latency_ms       integer NOT NULL DEFAULT 0 CHECK (latency_ms >= 0),
  attempts         integer NOT NULL DEFAULT 1 CHECK (attempts >= 1),
  ok               boolean NOT NULL DEFAULT true,
  error_code       text,
  request_id       text,
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, draft_id) REFERENCES capture_drafts (org_id, id)
);
CREATE INDEX ai_usage_org_at ON ai_usage (org_id, created_at DESC);
CREATE INDEX ai_usage_draft ON ai_usage (org_id, draft_id) WHERE draft_id IS NOT NULL;
SELECT app.enable_tenant_rls('public.ai_usage', 'append_only');
