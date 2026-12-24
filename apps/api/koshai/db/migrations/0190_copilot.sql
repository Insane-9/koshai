-- =============================================================================
-- 0190 · Copilot: Personal CA agent
--   · versioned regulatory corpus (global, tenant READ-ONLY, pgvector)
--   · per-workspace attestations and private notes
--   · conversations, compliance calendar state, CA review briefs
--
-- The shared corpus has no org_id and no write grant for koshai_app: a tenant (or
-- an injection in tenant-facing code) cannot poison what other tenants are told.
-- It is written only by the owner role from reviewed seed files
-- (koshai/db/seeds/corpus/*.json, see koshai.modules.copilot.corpus).
-- =============================================================================

CREATE TABLE regulatory_documents (
  id           uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  slug         text NOT NULL UNIQUE CHECK (slug ~ '^[a-z0-9][a-z0-9_.-]{1,80}$'),
  title        text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
  authority    text NOT NULL CHECK (length(authority) BETWEEN 1 AND 200),
  regime       text NOT NULL,
  act_or_rule  text NOT NULL CHECK (length(act_or_rule) BETWEEN 1 AND 200),
  source_url   text,
  version      integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  loaded_at    timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON regulatory_documents TO koshai_app, koshai_auditor;

-- One row per (chunk_key, version). A corrected chunk ships as a version bump: the old
-- row stays (is_current = false) so that answers already given keep a resolvable citation.
CREATE TABLE regulatory_chunks (
  id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id         uuid NOT NULL REFERENCES regulatory_documents(id),
  chunk_key           text NOT NULL CHECK (chunk_key ~ '^[a-z0-9][a-z0-9_.-]{1,120}$'),
  version             integer NOT NULL DEFAULT 1 CHECK (version >= 1),
  is_current          boolean NOT NULL DEFAULT true,
  topic               text NOT NULL CHECK (topic ~ '^[a-z0-9][a-z0-9_.-]{1,80}$'),
  authority           text NOT NULL CHECK (length(authority) BETWEEN 1 AND 200),
  -- ITA_1961 (tax years up to FY 2025-26) | ITA_2025 (from 1 Apr 2026) | GST | LABOUR_CODES
  -- (from 21 Nov 2025) | LEGACY_LABOUR | STATE_LABOUR | COMPANIES_ACT | LLP_ACT | FEMA | DPIIT | ACCOUNTING
  regime              text NOT NULL CHECK (regime IN ('ITA_1961', 'ITA_2025', 'GST', 'LABOUR_CODES', 'LEGACY_LABOUR',
                                                      'STATE_LABOUR', 'COMPANIES_ACT', 'LLP_ACT', 'FEMA', 'DPIIT',
                                                      'ACCOUNTING')),
  act_or_rule         text NOT NULL CHECK (length(act_or_rule) BETWEEN 1 AND 200),
  section_ref         text NOT NULL CHECK (length(section_ref) BETWEEN 1 AND 200),
  title               text NOT NULL CHECK (length(title) BETWEEN 1 AND 300),
  content             text NOT NULL CHECK (length(content) BETWEEN 10 AND 20000),
  keywords            text NOT NULL DEFAULT '',
  notes               text,
  jurisdiction_state  text NOT NULL DEFAULT 'IN' CHECK (jurisdiction_state ~ '^IN(-[A-Z]{2})?$'),
  effective_from      date NOT NULL,
  effective_to        date,
  source_ref          text NOT NULL CHECK (length(source_ref) BETWEEN 1 AND 500),
  source_url          text,
  verification_status text NOT NULL DEFAULT 'unverified'
                        CHECK (verification_status IN ('unverified', 'verified', 'stale', 'superseded')),
  verified_by         text,
  verified_at         timestamptz,
  conflicting_rulings boolean NOT NULL DEFAULT false,
  embedding           vector(768),
  embedding_provider  text,
  search              tsvector GENERATED ALWAYS AS (
                        setweight(to_tsvector('english', title || ' ' || section_ref || ' ' || keywords), 'A') ||
                        setweight(to_tsvector('english', act_or_rule || ' ' || content), 'B')) STORED,
  created_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (chunk_key, version),
  CHECK (effective_to IS NULL OR effective_to >= effective_from)
);
CREATE UNIQUE INDEX regulatory_chunks_current ON regulatory_chunks (chunk_key) WHERE is_current;
CREATE INDEX regulatory_chunks_regime ON regulatory_chunks (regime, effective_from) WHERE is_current;
CREATE INDEX regulatory_chunks_topic ON regulatory_chunks (topic, jurisdiction_state) WHERE is_current;
CREATE INDEX regulatory_chunks_search ON regulatory_chunks USING gin (search);
CREATE INDEX regulatory_chunks_embedding ON regulatory_chunks USING hnsw (embedding vector_cosine_ops);
GRANT SELECT ON regulatory_chunks TO koshai_app, koshai_auditor;

-- What was loaded, from which seed fingerprint, embedded by which provider.
CREATE TABLE regulatory_corpus_state (
  singleton          boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  fingerprint        text NOT NULL,
  embedding_provider text NOT NULL,
  chunk_count        integer NOT NULL,
  loaded_at          timestamptz NOT NULL DEFAULT now()
);
GRANT SELECT ON regulatory_corpus_state TO koshai_app, koshai_auditor;

-- A workspace's own CA confirms or disputes a chunk. This never changes the shared row;
-- it only changes the grounding badge shown inside that workspace, for that chunk version.
CREATE TABLE copilot_chunk_attestations (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  chunk_id           uuid NOT NULL REFERENCES regulatory_chunks(id),
  chunk_key          text NOT NULL,
  chunk_version      integer NOT NULL,
  status             text NOT NULL CHECK (status IN ('confirmed', 'disputed')),
  reviewer_name      text NOT NULL CHECK (length(reviewer_name) BETWEEN 2 AND 160),
  icai_membership_no text NOT NULL CHECK (icai_membership_no ~ '^[0-9]{5,6}$'),
  note               text CHECK (note IS NULL OR length(note) <= 2000),
  attested_by        uuid NOT NULL REFERENCES users(id),
  created_at         timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX copilot_chunk_attestations_chunk ON copilot_chunk_attestations (org_id, chunk_key, created_at DESC);
SELECT app.enable_tenant_rls('public.copilot_chunk_attestations', 'append_only');

-- Tenant-private notes (e.g. "our CA's position on X"). Shown as workspace notes, never as law.
CREATE TABLE copilot_notes (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  title       text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  content     text NOT NULL CHECK (length(content) BETWEEN 1 AND 8000),
  topic       text CHECK (topic IS NULL OR length(topic) <= 80),
  search      tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || content)) STORED,
  created_by  uuid NOT NULL REFERENCES users(id),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX copilot_notes_search ON copilot_notes USING gin (search);
CREATE TRIGGER copilot_notes_touch BEFORE UPDATE ON copilot_notes
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.copilot_notes');

-- Conversations are personal: scoped to the tenant by RLS and to the user by every query,
-- and invisible to the external-auditor role.
CREATE TABLE copilot_sessions (
  id         uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id     uuid NOT NULL REFERENCES organizations(id),
  user_id    uuid NOT NULL REFERENCES users(id),
  title      text NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX copilot_sessions_user ON copilot_sessions (org_id, user_id, updated_at DESC);
CREATE TRIGGER copilot_sessions_touch BEFORE UPDATE ON copilot_sessions
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.copilot_sessions', 'private');

CREATE TABLE copilot_messages (
  id                             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                         uuid NOT NULL REFERENCES organizations(id),
  session_id                     uuid NOT NULL,
  role                           text NOT NULL CHECK (role IN ('user', 'assistant')),
  content                        text NOT NULL CHECK (length(content) <= 40000),
  citations                      jsonb NOT NULL DEFAULT '[]',
  sql_facts                      jsonb NOT NULL DEFAULT '{}',
  figures                        jsonb NOT NULL DEFAULT '[]',
  tool_calls                     jsonb NOT NULL DEFAULT '[]',
  ca_checklist                   jsonb NOT NULL DEFAULT '[]',
  grounding                      jsonb NOT NULL DEFAULT '{}',
  grounding_badge                text CHECK (grounding_badge IS NULL OR grounding_badge IN
                                   ('verified_corpus', 'unverified_or_stale', 'general_principle', 'no_grounding')),
  generation                     text CHECK (generation IS NULL OR generation IN
                                   ('template', 'model', 'template_after_rejection', 'refusal')),
  verifier                       jsonb NOT NULL DEFAULT '{}',
  refused                        boolean NOT NULL DEFAULT false,
  refusal_category               text,
  grounding_verified             boolean NOT NULL DEFAULT true,
  needs_professional_judgement   boolean NOT NULL DEFAULT false,
  has_unverified_rules           boolean NOT NULL DEFAULT true,
  created_at                     timestamptz NOT NULL DEFAULT clock_timestamp(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, session_id) REFERENCES copilot_sessions (org_id, id) ON DELETE CASCADE
);
CREATE INDEX copilot_messages_session ON copilot_messages (org_id, session_id, created_at);
SELECT app.enable_tenant_rls('public.copilot_messages', 'private');

-- Facts the compliance calendar cannot read from the books. NULL = derive from data.
CREATE TABLE compliance_profiles (
  org_id                 uuid PRIMARY KEY REFERENCES organizations(id),
  gst_registered         boolean,
  gst_filing             text CHECK (gst_filing IS NULL OR gst_filing IN ('monthly', 'qrmp', 'composition')),
  tds_deductor           boolean,
  pf_registered          boolean,
  esi_registered         boolean,
  pt_registered          boolean,
  annual_turnover_minor  bigint CHECK (annual_turnover_minor IS NULL OR annual_turnover_minor >= 0),
  headcount              integer CHECK (headcount IS NULL OR headcount >= 0),
  updated_by             uuid REFERENCES users(id),
  updated_at             timestamptz NOT NULL DEFAULT now()
);
SELECT app.enable_tenant_rls('public.compliance_profiles');

CREATE TABLE compliance_completions (
  id             uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id         uuid NOT NULL REFERENCES organizations(id),
  occurrence_key text NOT NULL CHECK (length(occurrence_key) BETWEEN 3 AND 200),
  due_date       date NOT NULL,
  completed_on   date NOT NULL,
  evidence_note  text NOT NULL CHECK (length(evidence_note) BETWEEN 3 AND 2000),
  reference      text CHECK (reference IS NULL OR length(reference) <= 120),
  completed_by   uuid NOT NULL REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, occurrence_key)
);
SELECT app.enable_tenant_rls('public.compliance_completions');

-- CA review briefs: immutable once generated; the PDF lives in encrypted object storage.
CREATE TABLE pre_audit_briefs (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  as_of                date NOT NULL,
  period_from          date,
  fiscal_year_label    text NOT NULL,
  entity_id            uuid,
  summary              jsonb NOT NULL DEFAULT '{}',
  open_findings_count  integer NOT NULL DEFAULT 0,
  red_flags_count      integer NOT NULL DEFAULT 0,
  unverified_rules_cnt integer NOT NULL DEFAULT 0,
  object_id            uuid,
  sha256               text CHECK (sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'),
  size_bytes           integer,
  generated_by         uuid REFERENCES users(id),
  created_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id)
);
CREATE INDEX pre_audit_briefs_recent ON pre_audit_briefs (org_id, created_at DESC);
SELECT app.enable_tenant_rls('public.pre_audit_briefs', 'append_only');
