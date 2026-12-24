-- =============================================================================
-- 0132 · Commerce: invoices, credit notes, debit notes, gapless numbering,
--        AR reminder drafts
-- -----------------------------------------------------------------------------
-- Numbering is gapless per (entity, fiscal year, document type): a number is
-- taken inside the SAME transaction that posts the document, under a row lock
-- on the sequence. A rolled-back posting returns its number; two concurrent
-- postings queue on the lock and can never share or skip one.
-- =============================================================================

CREATE TABLE invoice_sequences (
  org_id            uuid NOT NULL REFERENCES organizations(id),
  entity_id         uuid NOT NULL,
  fiscal_year_start date NOT NULL,
  doc_type          text NOT NULL CHECK (doc_type IN ('invoice', 'credit_note', 'debit_note')),
  last_number       integer NOT NULL DEFAULT 0 CHECK (last_number >= 0),
  PRIMARY KEY (org_id, entity_id, fiscal_year_start, doc_type),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id)
);
SELECT app.enable_tenant_rls('public.invoice_sequences', 'read_only');

CREATE TABLE invoices (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  entity_id            uuid NOT NULL,
  customer_id          uuid NOT NULL,
  doc_type             text NOT NULL DEFAULT 'invoice' CHECK (doc_type IN ('invoice', 'credit_note', 'debit_note')),
  original_invoice_id  uuid,
  number               text,
  fiscal_year_start    date,
  seq_no               integer CHECK (seq_no IS NULL OR seq_no >= 1),
  invoice_date         date NOT NULL,
  due_date             date NOT NULL,
  currency             char(3) NOT NULL DEFAULT 'INR',
  fx_rate_e8           bigint CHECK (fx_rate_e8 IS NULL OR fx_rate_e8 > 0),
  place_of_supply      text CHECK (place_of_supply IS NULL OR place_of_supply ~ '^[A-Z]{2}$'),
  supply_type          text NOT NULL DEFAULT 'none' CHECK (supply_type IN ('intra_state', 'inter_state', 'export', 'none')),
  export_kind          text CHECK (export_kind IS NULL OR export_kind IN ('goods', 'services')),
  lut_id               uuid,
  lut_number           text,
  flags                text[] NOT NULL DEFAULT '{}',
  subtotal_minor       bigint NOT NULL DEFAULT 0 CHECK (subtotal_minor >= 0),
  discount_minor       bigint NOT NULL DEFAULT 0 CHECK (discount_minor >= 0),
  taxable_minor        bigint NOT NULL DEFAULT 0 CHECK (taxable_minor >= 0),
  cgst_minor           bigint NOT NULL DEFAULT 0 CHECK (cgst_minor >= 0),
  sgst_minor           bigint NOT NULL DEFAULT 0 CHECK (sgst_minor >= 0),
  igst_minor           bigint NOT NULL DEFAULT 0 CHECK (igst_minor >= 0),
  round_off_minor      bigint NOT NULL DEFAULT 0 CHECK (round_off_minor BETWEEN -99 AND 99),
  total_minor          bigint NOT NULL DEFAULT 0 CHECK (total_minor >= 0),
  base_total_minor     bigint NOT NULL DEFAULT 0 CHECK (base_total_minor >= 0),
  settled_minor        bigint NOT NULL DEFAULT 0 CHECK (settled_minor >= 0),
  base_settled_minor   bigint NOT NULL DEFAULT 0 CHECK (base_settled_minor >= 0),
  tax_detail           jsonb NOT NULL DEFAULT '{}',
  status               text NOT NULL DEFAULT 'draft'
                         CHECK (status IN ('draft', 'submitted', 'posted', 'rejected', 'void')),
  reason               text CHECK (reason IS NULL OR length(reason) <= 1000),
  notes                text CHECK (notes IS NULL OR length(notes) <= 2000),
  approval_request_id  uuid,
  posted_entry_id      uuid,
  posted_at            timestamptz,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, customer_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, original_invoice_id) REFERENCES invoices (org_id, id),
  FOREIGN KEY (org_id, lut_id) REFERENCES export_luts (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK (due_date >= invoice_date),
  CHECK (settled_minor <= total_minor),
  CHECK (base_settled_minor <= base_total_minor),
  CHECK ((currency = 'INR') = (fx_rate_e8 IS NULL)),
  CHECK ((doc_type = 'invoice') OR original_invoice_id IS NOT NULL),
  CHECK ((status = 'posted') = (posted_entry_id IS NOT NULL)),
  CHECK ((status = 'posted') = (number IS NOT NULL)),
  CHECK ((number IS NULL) = (seq_no IS NULL) AND (number IS NULL) = (fiscal_year_start IS NULL))
);
CREATE UNIQUE INDEX invoices_number ON invoices (org_id, entity_id, number) WHERE number IS NOT NULL;
CREATE UNIQUE INDEX invoices_seq ON invoices (org_id, entity_id, fiscal_year_start, doc_type, seq_no)
  WHERE seq_no IS NOT NULL;
CREATE INDEX invoices_customer_date ON invoices (org_id, customer_id, invoice_date DESC);
CREATE INDEX invoices_status ON invoices (org_id, status, due_date);
CREATE INDEX invoices_original ON invoices (org_id, original_invoice_id) WHERE original_invoice_id IS NOT NULL;
CREATE TRIGGER invoices_touch BEFORE UPDATE ON invoices FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.invoices');
REVOKE DELETE ON invoices FROM koshai_app;

CREATE FUNCTION app.invoices_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.number IS NOT NULL AND (NEW.number, NEW.seq_no, NEW.fiscal_year_start)
       IS DISTINCT FROM (OLD.number, OLD.seq_no, OLD.fiscal_year_start) THEN
    RAISE EXCEPTION 'an issued document number can never change' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('draft', 'rejected') THEN
    RETURN NEW;
  END IF;
  IF (NEW.entity_id, NEW.customer_id, NEW.doc_type, NEW.original_invoice_id, NEW.invoice_date, NEW.currency,
      NEW.fx_rate_e8, NEW.taxable_minor, NEW.cgst_minor, NEW.sgst_minor, NEW.igst_minor, NEW.round_off_minor,
      NEW.total_minor, NEW.base_total_minor, NEW.supply_type)
     IS DISTINCT FROM
     (OLD.entity_id, OLD.customer_id, OLD.doc_type, OLD.original_invoice_id, OLD.invoice_date, OLD.currency,
      OLD.fx_rate_e8, OLD.taxable_minor, OLD.cgst_minor, OLD.sgst_minor, OLD.igst_minor, OLD.round_off_minor,
      OLD.total_minor, OLD.base_total_minor, OLD.supply_type) THEN
    RAISE EXCEPTION 'a submitted or posted invoice is frozen; issue a credit or debit note instead' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('posted', 'void') AND NEW.status <> OLD.status THEN
    RAISE EXCEPTION 'a posted or void invoice cannot change state; issue a credit note' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER invoices_frozen BEFORE UPDATE ON invoices FOR EACH ROW EXECUTE FUNCTION app.invoices_guard();

-- The only way to obtain a document number. Locks the sequence row until commit.
CREATE FUNCTION app.next_document_number(p_entity uuid, p_fy_start date, p_doc_type text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE
  v_org uuid := app.require_org();
  v_n   integer;
BEGIN
  IF p_doc_type NOT IN ('invoice', 'credit_note', 'debit_note') THEN
    RAISE EXCEPTION 'unknown document type %', p_doc_type USING ERRCODE = 'KX012';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM entities e WHERE e.org_id = v_org AND e.id = p_entity) THEN
    RAISE EXCEPTION 'unknown entity' USING ERRCODE = 'KX404';
  END IF;
  INSERT INTO invoice_sequences (org_id, entity_id, fiscal_year_start, doc_type)
  VALUES (v_org, p_entity, p_fy_start, p_doc_type) ON CONFLICT DO NOTHING;
  UPDATE invoice_sequences s SET last_number = s.last_number + 1
   WHERE s.org_id = v_org AND s.entity_id = p_entity AND s.fiscal_year_start = p_fy_start AND s.doc_type = p_doc_type
  RETURNING s.last_number INTO v_n;
  RETURN v_n;
END $$;
REVOKE ALL ON FUNCTION app.next_document_number(uuid, date, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.next_document_number(uuid, date, text) TO koshai_app;

CREATE TABLE invoice_lines (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  invoice_id      uuid NOT NULL,
  line_no         integer NOT NULL CHECK (line_no >= 1),
  description     text NOT NULL CHECK (length(description) BETWEEN 1 AND 500),
  hsn_sac         text CHECK (hsn_sac IS NULL OR hsn_sac ~ '^[0-9]{4,8}$'),
  quantity_milli  bigint NOT NULL CHECK (quantity_milli > 0),
  rate_minor      bigint NOT NULL CHECK (rate_minor >= 0),
  amount_minor    bigint NOT NULL CHECK (amount_minor >= 0),
  discount_minor  bigint NOT NULL DEFAULT 0 CHECK (discount_minor >= 0),
  taxable_minor   bigint NOT NULL CHECK (taxable_minor >= 0),
  gst_rate_bps    integer NOT NULL DEFAULT 0 CHECK (gst_rate_bps BETWEEN 0 AND 10000),
  cgst_minor      bigint NOT NULL DEFAULT 0 CHECK (cgst_minor >= 0),
  sgst_minor      bigint NOT NULL DEFAULT 0 CHECK (sgst_minor >= 0),
  igst_minor      bigint NOT NULL DEFAULT 0 CHECK (igst_minor >= 0),
  account_id      uuid NOT NULL,
  cost_center_id  uuid,
  project_id      uuid,
  UNIQUE (org_id, id),
  UNIQUE (invoice_id, line_no),
  FOREIGN KEY (org_id, invoice_id) REFERENCES invoices (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES dimension_values (org_id, id),
  CHECK (taxable_minor = amount_minor - discount_minor)
);
SELECT app.enable_tenant_rls('public.invoice_lines');

CREATE FUNCTION app.invoice_lines_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_status text;
BEGIN
  SELECT i.status INTO v_status FROM invoices i
   WHERE i.org_id = coalesce(NEW.org_id, OLD.org_id) AND i.id = coalesce(NEW.invoice_id, OLD.invoice_id);
  IF v_status IS NOT NULL AND v_status NOT IN ('draft', 'rejected') THEN
    RAISE EXCEPTION 'invoice lines are frozen once the invoice is submitted' USING ERRCODE = 'KX010';
  END IF;
  RETURN coalesce(NEW, OLD);
END $$;
CREATE TRIGGER invoice_lines_frozen BEFORE INSERT OR UPDATE OR DELETE ON invoice_lines
  FOR EACH ROW EXECUTE FUNCTION app.invoice_lines_guard();

-- Applications of a posted credit note against invoices / debit notes of the same customer.
-- No journal: both sides sit in the receivables control account, so the total is unchanged.
CREATE TABLE credit_applications (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  credit_note_id  uuid NOT NULL,
  invoice_id      uuid NOT NULL,
  amount_minor    bigint NOT NULL CHECK (amount_minor > 0),
  base_minor      bigint NOT NULL CHECK (base_minor >= 0),
  applied_on      date NOT NULL,
  applied_by      uuid,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, credit_note_id) REFERENCES invoices (org_id, id),
  FOREIGN KEY (org_id, invoice_id) REFERENCES invoices (org_id, id),
  CHECK (credit_note_id <> invoice_id)
);
CREATE INDEX credit_applications_invoice ON credit_applications (org_id, invoice_id);
CREATE INDEX credit_applications_note ON credit_applications (org_id, credit_note_id);
SELECT app.enable_tenant_rls('public.credit_applications', 'append_only');

-- Collection reminders are DRAFTS. Nothing here sends anything; a human approves each one
-- and the mail module picks up the `ar.reminder_approved` event.
CREATE TABLE ar_reminders (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  invoice_id    uuid NOT NULL,
  customer_id   uuid NOT NULL,
  level         smallint NOT NULL CHECK (level BETWEEN 1 AND 3),
  days_overdue  integer NOT NULL CHECK (days_overdue >= 1),
  outstanding_minor bigint NOT NULL CHECK (outstanding_minor > 0),
  to_email      text,
  subject       text NOT NULL CHECK (length(subject) BETWEEN 1 AND 300),
  body          text NOT NULL CHECK (length(body) BETWEEN 1 AND 5000),
  status        text NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'approved', 'dismissed')),
  decided_by    uuid,
  decided_at    timestamptz,
  created_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, invoice_id, level),
  FOREIGN KEY (org_id, invoice_id) REFERENCES invoices (org_id, id),
  FOREIGN KEY (org_id, customer_id) REFERENCES parties (org_id, id)
);
CREATE INDEX ar_reminders_status ON ar_reminders (org_id, status, created_at DESC);
SELECT app.enable_tenant_rls('public.ar_reminders');
