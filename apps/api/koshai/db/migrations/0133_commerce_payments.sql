-- =============================================================================
-- 0133 · Commerce: vendor payments, customer receipts, allocations
-- -----------------------------------------------------------------------------
-- * `amount_minor` is what the counterparty paid / was paid, in the payment currency.
--   `base_amount_minor` is the INR that actually moved (settlement-date rate).
-- * An allocation relieves `base_relieved_minor` of the document's INR carrying amount
--   (document-date rate); the difference to the INR that moved is realised FX.
-- * TDS withheld is settlement without cash: settled = amount + tds.
-- * `idempotency_key` makes gateway webhooks safe to deliver twice or out of order.
-- =============================================================================

CREATE TABLE payments (
  id                     uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                 uuid NOT NULL REFERENCES organizations(id),
  entity_id              uuid NOT NULL,
  direction              text NOT NULL CHECK (direction IN ('outbound', 'inbound')),
  party_id               uuid NOT NULL,
  payment_date           date NOT NULL,
  currency               char(3) NOT NULL DEFAULT 'INR',
  fx_rate_e8             bigint CHECK (fx_rate_e8 IS NULL OR fx_rate_e8 > 0),
  amount_minor           bigint NOT NULL CHECK (amount_minor > 0),
  base_amount_minor      bigint NOT NULL CHECK (base_amount_minor > 0),
  fee_minor              bigint NOT NULL DEFAULT 0 CHECK (fee_minor >= 0),       -- INR, deducted by the gateway
  tds_minor              bigint NOT NULL DEFAULT 0 CHECK (tds_minor >= 0),       -- INR, sum over allocations
  unallocated_minor      bigint NOT NULL DEFAULT 0 CHECK (unallocated_minor >= 0),
  base_unallocated_minor bigint NOT NULL DEFAULT 0 CHECK (base_unallocated_minor >= 0),
  account_id             uuid NOT NULL,                                          -- bank / cash / clearing / card account
  method                 text NOT NULL DEFAULT 'bank_transfer'
                           CHECK (method IN ('bank_transfer', 'upi', 'cheque', 'cash', 'card', 'gateway', 'other')),
  reference              text CHECK (reference IS NULL OR length(reference) <= 140),
  idempotency_key        text CHECK (idempotency_key IS NULL OR length(idempotency_key) BETWEEN 8 AND 200),
  source                 text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'gateway', 'import', 'card')),
  status                 text NOT NULL DEFAULT 'submitted'
                           CHECK (status IN ('pending_submission', 'submitted', 'posted', 'rejected', 'reversed')),
  notes                  text CHECK (notes IS NULL OR length(notes) <= 2000),
  payload_snapshot       jsonb NOT NULL DEFAULT '{}',
  approval_request_id    uuid,
  posted_entry_id        uuid,
  posted_at              timestamptz,
  reversal_entry_id      uuid,
  reversed_on            date,
  created_by             uuid,
  created_at             timestamptz NOT NULL DEFAULT now(),
  updated_at             timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, party_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, reversal_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK ((currency = 'INR') = (fx_rate_e8 IS NULL)),
  CHECK (unallocated_minor <= amount_minor),
  CHECK (fee_minor < base_amount_minor),
  CHECK ((status IN ('posted', 'reversed')) = (posted_entry_id IS NOT NULL))
);
CREATE UNIQUE INDEX payments_idempotency ON payments (org_id, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX payments_party_date ON payments (org_id, party_id, payment_date DESC);
CREATE INDEX payments_status ON payments (org_id, status, payment_date DESC);
CREATE TRIGGER payments_touch BEFORE UPDATE ON payments FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.payments');
REVOKE DELETE ON payments FROM koshai_app;

CREATE FUNCTION app.payments_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.entity_id, NEW.direction, NEW.party_id, NEW.payment_date, NEW.currency, NEW.fx_rate_e8, NEW.amount_minor,
      NEW.base_amount_minor, NEW.fee_minor, NEW.account_id, NEW.idempotency_key)
     IS DISTINCT FROM
     (OLD.entity_id, OLD.direction, OLD.party_id, OLD.payment_date, OLD.currency, OLD.fx_rate_e8, OLD.amount_minor,
      OLD.base_amount_minor, OLD.fee_minor, OLD.account_id, OLD.idempotency_key) THEN
    RAISE EXCEPTION 'a recorded payment is frozen; reverse it and record a new one' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('rejected', 'reversed') AND NEW.status <> OLD.status THEN
    RAISE EXCEPTION 'a rejected or reversed payment cannot change state' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status = 'posted' AND NEW.status NOT IN ('posted', 'reversed') THEN
    RAISE EXCEPTION 'a posted payment can only be reversed' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payments_frozen BEFORE UPDATE ON payments FOR EACH ROW EXECUTE FUNCTION app.payments_guard();

CREATE TABLE payment_allocations (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  payment_id           uuid NOT NULL,
  kind                 text NOT NULL DEFAULT 'settlement' CHECK (kind IN ('settlement', 'advance_application')),
  bill_id              uuid,
  invoice_id           uuid,
  amount_minor         bigint NOT NULL CHECK (amount_minor >= 0),        -- cash applied, document currency
  tds_minor            bigint NOT NULL DEFAULT 0 CHECK (tds_minor >= 0),
  settled_minor        bigint NOT NULL CHECK (settled_minor > 0),        -- amount + tds
  base_relieved_minor  bigint NOT NULL DEFAULT 0 CHECK (base_relieved_minor >= 0),
  fx_diff_minor        bigint NOT NULL DEFAULT 0,                        -- INR; positive = realised gain
  applied_on           date NOT NULL,
  status               text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'posted', 'cancelled', 'reversed')),
  entry_id             uuid,
  approval_request_id  uuid,
  reversed_on          date,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, payment_id) REFERENCES payments (org_id, id),
  FOREIGN KEY (org_id, bill_id) REFERENCES bills (org_id, id),
  FOREIGN KEY (org_id, invoice_id) REFERENCES invoices (org_id, id),
  FOREIGN KEY (org_id, entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  CHECK ((bill_id IS NULL) <> (invoice_id IS NULL)),
  CHECK (settled_minor = amount_minor + tds_minor),
  CHECK ((status IN ('posted', 'reversed')) = (entry_id IS NOT NULL))
);
CREATE INDEX payment_allocations_payment ON payment_allocations (org_id, payment_id);
CREATE INDEX payment_allocations_bill ON payment_allocations (org_id, bill_id) WHERE bill_id IS NOT NULL;
CREATE INDEX payment_allocations_invoice ON payment_allocations (org_id, invoice_id) WHERE invoice_id IS NOT NULL;
SELECT app.enable_tenant_rls('public.payment_allocations');
REVOKE DELETE ON payment_allocations FROM koshai_app;
