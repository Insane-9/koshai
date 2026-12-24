-- =============================================================================
-- 0130 · Commerce: settings, parties (vendors & customers), vendor bank details
--        under change control, payment holds, export LUTs
-- -----------------------------------------------------------------------------
-- * Bank identifiers (account number, IFSC, UPI id) and PAN exist only as
--   envelope-encrypted bytea (`*_enc`) plus a masked display string and a keyed
--   blind index for duplicate detection. No plaintext column exists.
-- * `party_bank_accounts` is the ONLY place live payment details are read from,
--   and it is written exclusively by the approved bank-change path.
-- * A vendor is payable only when verified AND carrying no active hold.
-- =============================================================================

CREATE TABLE commerce_settings (
  org_id                          uuid PRIMARY KEY REFERENCES organizations(id),
  match_qty_tolerance_bps         integer NOT NULL DEFAULT 0 CHECK (match_qty_tolerance_bps BETWEEN 0 AND 5000),
  match_price_tolerance_bps       integer NOT NULL DEFAULT 0 CHECK (match_price_tolerance_bps BETWEEN 0 AND 5000),
  bank_change_cooling_hours_solo  integer NOT NULL DEFAULT 24 CHECK (bank_change_cooling_hours_solo BETWEEN 1 AND 720),
  bank_change_cooling_hours_team  integer NOT NULL DEFAULT 0 CHECK (bank_change_cooling_hours_team BETWEEN 0 AND 720),
  near_duplicate_days             integer NOT NULL DEFAULT 7 CHECK (near_duplicate_days BETWEEN 0 AND 90),
  card_match_window_days          integer NOT NULL DEFAULT 5 CHECK (card_match_window_days BETWEEN 0 AND 45),
  card_limit_alert_bps            integer NOT NULL DEFAULT 8000 CHECK (card_limit_alert_bps BETWEEN 1000 AND 10000),
  invoice_prefix                  text NOT NULL DEFAULT 'INV' CHECK (invoice_prefix ~ '^[A-Z0-9]{1,4}$'),
  credit_note_prefix              text NOT NULL DEFAULT 'CN' CHECK (credit_note_prefix ~ '^[A-Z0-9]{1,4}$'),
  debit_note_prefix               text NOT NULL DEFAULT 'DN' CHECK (debit_note_prefix ~ '^[A-Z0-9]{1,4}$'),
  updated_by                      uuid,
  updated_at                      timestamptz NOT NULL DEFAULT now()
);
SELECT app.enable_tenant_rls('public.commerce_settings');

-- Letters of Undertaking for zero-rated exports, per legal entity and validity window.
CREATE TABLE export_luts (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  entity_id   uuid NOT NULL,
  lut_number  text NOT NULL CHECK (length(lut_number) BETWEEN 4 AND 40),
  valid_from  date NOT NULL,
  valid_to    date NOT NULL,
  revoked_at  timestamptz,
  created_by  uuid,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, entity_id, lut_number),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  CHECK (valid_to >= valid_from)
);
CREATE INDEX export_luts_entity ON export_luts (org_id, entity_id, valid_from, valid_to);
SELECT app.enable_tenant_rls('public.export_luts');

-- Facts about a legal entity that drive GST thresholds (never a rate or a threshold itself).
CREATE TABLE commerce_entity_profiles (
  org_id                    uuid NOT NULL REFERENCES organizations(id),
  entity_id                 uuid NOT NULL,
  aggregate_turnover_minor  bigint CHECK (aggregate_turnover_minor IS NULL OR aggregate_turnover_minor >= 0),
  turnover_as_of            date,
  supplies                  text NOT NULL DEFAULT 'services' CHECK (supplies IN ('services', 'goods', 'mixed')),
  updated_by                uuid,
  updated_at                timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (org_id, entity_id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id)
);
SELECT app.enable_tenant_rls('public.commerce_entity_profiles');

CREATE TABLE parties (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  kind                text NOT NULL CHECK (kind IN ('vendor', 'customer')),
  name                text NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
  name_norm           text NOT NULL,
  legal_name          text CHECK (legal_name IS NULL OR length(legal_name) <= 200),
  gstin               text CHECK (gstin IS NULL OR gstin ~ '^[0-9]{2}[A-Z0-9]{13}$'),
  pan_enc             bytea,
  pan_masked          text,
  pan_bidx            bytea,
  registration        text NOT NULL DEFAULT 'unregistered'
                        CHECK (registration IN ('registered', 'unregistered', 'composition', 'overseas')),
  state_code          text CHECK (state_code IS NULL OR state_code ~ '^[A-Z]{2}$'),
  country             char(2) NOT NULL DEFAULT 'IN',
  email               text CHECK (email IS NULL OR length(email) <= 254),
  email_domains       text[] NOT NULL DEFAULT '{}',
  phone               text CHECK (phone IS NULL OR length(phone) <= 32),
  address             text CHECK (address IS NULL OR length(address) <= 1000),
  payment_terms_days  integer NOT NULL DEFAULT 30 CHECK (payment_terms_days BETWEEN 0 AND 365),
  default_account_id  uuid,
  default_tds_key     text CHECK (default_tds_key IS NULL OR default_tds_key ~ '^[a-z][a-z0-9_]{1,40}$'),
  tds_payee_type      text NOT NULL DEFAULT 'other' CHECK (tds_payee_type IN ('individual_huf', 'other')),
  default_rcm_category text CHECK (default_rcm_category IS NULL OR default_rcm_category ~ '^[a-z][a-z0-9_]{1,40}$'),
  is_msme             boolean NOT NULL DEFAULT false,
  msme_udyam          text CHECK (msme_udyam IS NULL OR length(msme_udyam) <= 32),
  currency            char(3) NOT NULL DEFAULT 'INR',
  verification_status text NOT NULL DEFAULT 'verified' CHECK (verification_status IN ('unverified', 'verified')),
  verified_by         uuid,
  verified_at         timestamptz,
  source              text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'capture', 'import', 'mail')),
  status              text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  notes               text CHECK (notes IS NULL OR length(notes) <= 2000),
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, default_account_id) REFERENCES accounts (org_id, id),
  CHECK ((pan_enc IS NULL) = (pan_masked IS NULL))
);
CREATE UNIQUE INDEX parties_gstin ON parties (org_id, kind, gstin) WHERE gstin IS NOT NULL AND status = 'active';
CREATE INDEX parties_name ON parties (org_id, kind, name_norm);
CREATE INDEX parties_domains ON parties USING gin (email_domains);
CREATE TRIGGER parties_touch BEFORE UPDATE ON parties FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.parties');

-- ---------------------------------------------------------------------------
-- Bank-detail change requests. The requested (not yet live) details are held
-- encrypted here; they become live only when the request is applied.
-- ---------------------------------------------------------------------------
CREATE TABLE vendor_bank_changes (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  party_id             uuid NOT NULL,
  source               text NOT NULL CHECK (source IN ('manual', 'email', 'import')),
  status               text NOT NULL DEFAULT 'awaiting_confirmation'
                         CHECK (status IN ('awaiting_confirmation', 'pending_approval', 'cooling_off',
                                           'applied', 'rejected', 'cancelled')),
  old_account_masked   text,
  old_ifsc_masked      text,
  old_upi_masked       text,
  new_account_enc      bytea,
  new_ifsc_enc         bytea,
  new_upi_enc          bytea,
  new_account_masked   text,
  new_ifsc_masked      text,
  new_upi_masked       text,
  new_account_bidx     bytea,
  new_upi_bidx         bytea,
  new_holder_name      text CHECK (new_holder_name IS NULL OR length(new_holder_name) <= 200),
  shared_with_party_ids uuid[] NOT NULL DEFAULT '{}',   -- other vendors already paid into the same account
  reason               text CHECK (reason IS NULL OR length(reason) <= 1000),
  evidence             jsonb NOT NULL DEFAULT '{}',
  requested_by         uuid,
  confirmed_by         uuid,
  approval_request_id  uuid,
  approved_by          uuid,
  approved_at          timestamptz,
  effective_at         timestamptz,
  applied_at           timestamptz,
  closed_reason        text,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, party_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  CHECK (new_account_enc IS NOT NULL OR new_upi_enc IS NOT NULL),
  CHECK ((new_account_enc IS NULL) = (new_ifsc_enc IS NULL))
);
CREATE UNIQUE INDEX vendor_bank_changes_one_open ON vendor_bank_changes (org_id, party_id)
  WHERE status IN ('awaiting_confirmation', 'pending_approval', 'cooling_off');
CREATE INDEX vendor_bank_changes_due ON vendor_bank_changes (org_id, effective_at) WHERE status = 'cooling_off';
CREATE TRIGGER vendor_bank_changes_touch BEFORE UPDATE ON vendor_bank_changes
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.vendor_bank_changes');

CREATE TABLE party_bank_accounts (
  id                 uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id             uuid NOT NULL REFERENCES organizations(id),
  party_id           uuid NOT NULL,
  account_number_enc bytea,
  ifsc_enc           bytea,
  upi_enc            bytea,
  account_masked     text,
  ifsc_masked        text,
  upi_masked         text,
  account_bidx       bytea,
  upi_bidx           bytea,
  holder_name        text,
  status             text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'superseded')),
  change_id          uuid NOT NULL,
  effective_from     timestamptz NOT NULL DEFAULT now(),
  superseded_at      timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, party_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, change_id) REFERENCES vendor_bank_changes (org_id, id),
  CHECK (account_number_enc IS NOT NULL OR upi_enc IS NOT NULL)
);
CREATE UNIQUE INDEX party_bank_accounts_one_active ON party_bank_accounts (org_id, party_id) WHERE status = 'active';
CREATE INDEX party_bank_accounts_bidx ON party_bank_accounts (org_id, account_bidx) WHERE status = 'active';
CREATE INDEX party_bank_accounts_upi ON party_bank_accounts (org_id, upi_bidx) WHERE status = 'active';
SELECT app.enable_tenant_rls('public.party_bank_accounts');

-- Live details may only come from an approved change request of the same vendor. This holds
-- even if application code is bypassed with raw SQL as the app role.
CREATE FUNCTION app.party_bank_accounts_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_change vendor_bank_changes%ROWTYPE;
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'vendor bank details are never deleted; they are superseded' USING ERRCODE = 'KX010';
  END IF;
  IF TG_OP = 'UPDATE' THEN
    IF (to_jsonb(NEW) - 'status' - 'superseded_at') IS DISTINCT FROM (to_jsonb(OLD) - 'status' - 'superseded_at')
       OR NOT (OLD.status = 'active' AND NEW.status = 'superseded') THEN
      RAISE EXCEPTION 'vendor bank details are immutable; submit a bank-detail change request' USING ERRCODE = 'KX010';
    END IF;
    RETURN NEW;
  END IF;
  SELECT * INTO v_change FROM vendor_bank_changes c WHERE c.org_id = NEW.org_id AND c.id = NEW.change_id;
  IF v_change.id IS NULL OR v_change.party_id <> NEW.party_id OR v_change.status <> 'applied'
     OR v_change.approval_request_id IS NULL
     OR NOT EXISTS (SELECT 1 FROM approval_requests a
                     WHERE a.org_id = NEW.org_id AND a.id = v_change.approval_request_id
                       AND a.status = 'approved' AND a.subject_type = 'vendor_bank_change'
                       AND a.subject_id = v_change.id) THEN
    RAISE EXCEPTION 'vendor bank details can only be set by an approved bank-detail change' USING ERRCODE = 'KX040';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER party_bank_accounts_guard_trg BEFORE INSERT OR UPDATE OR DELETE ON party_bank_accounts
  FOR EACH ROW EXECUTE FUNCTION app.party_bank_accounts_guard();

-- Payment holds ("freezes"). A vendor with any unreleased hold cannot be paid.
CREATE TABLE vendor_holds (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  party_id        uuid NOT NULL,
  kind            text NOT NULL CHECK (kind IN ('bank_change', 'bank_change_detected', 'manual')),
  reason          text NOT NULL CHECK (length(reason) BETWEEN 1 AND 1000),
  evidence        jsonb NOT NULL DEFAULT '{}',
  bank_change_id  uuid,
  source_event_id bigint,
  created_by      uuid,
  created_at      timestamptz NOT NULL DEFAULT now(),
  released_at     timestamptz,
  released_by     uuid,
  release_reason  text CHECK (release_reason IS NULL OR length(release_reason) <= 1000),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, party_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, bank_change_id) REFERENCES vendor_bank_changes (org_id, id)
);
CREATE INDEX vendor_holds_active ON vendor_holds (org_id, party_id) WHERE released_at IS NULL;
CREATE UNIQUE INDEX vendor_holds_event ON vendor_holds (org_id, source_event_id) WHERE source_event_id IS NOT NULL;
SELECT app.enable_tenant_rls('public.vendor_holds');
REVOKE DELETE ON vendor_holds FROM koshai_app;
