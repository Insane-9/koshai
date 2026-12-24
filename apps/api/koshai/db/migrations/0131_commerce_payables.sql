-- =============================================================================
-- 0131 · Commerce: purchase orders, receipt notes, bills (payables)
-- -----------------------------------------------------------------------------
-- Amount conventions
--   * `*_minor` on a document are in the DOCUMENT currency (paise / cents).
--   * `base_*_minor` are INR paise at the document-date rate; these are the amounts
--     carried in the control account, so sub-ledger and ledger tie to the paisa.
--   * quantities are thousandths (`*_milli`), GST rates are basis points.
-- A bill's financial content is frozen by trigger once it leaves draft/rejected.
-- =============================================================================

CREATE TABLE purchase_orders (
  id                  uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id              uuid NOT NULL REFERENCES organizations(id),
  entity_id           uuid NOT NULL,
  vendor_id           uuid NOT NULL,
  po_number           text NOT NULL CHECK (po_number ~ '^[A-Za-z0-9][A-Za-z0-9/_.-]{0,39}$'),
  po_date             date NOT NULL,
  expected_on         date,
  currency            char(3) NOT NULL DEFAULT 'INR',
  status              text NOT NULL DEFAULT 'draft'
                        CHECK (status IN ('draft', 'submitted', 'open', 'partially_received', 'received', 'closed',
                                          'rejected', 'cancelled')),
  total_minor         bigint NOT NULL DEFAULT 0 CHECK (total_minor >= 0),
  notes               text CHECK (notes IS NULL OR length(notes) <= 2000),
  approval_request_id uuid,
  created_by          uuid,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, po_number),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, vendor_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id)
);
CREATE INDEX purchase_orders_vendor ON purchase_orders (org_id, vendor_id, po_date DESC);
CREATE TRIGGER purchase_orders_touch BEFORE UPDATE ON purchase_orders
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.purchase_orders');

CREATE TABLE purchase_order_lines (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  po_id           uuid NOT NULL,
  line_no         integer NOT NULL CHECK (line_no >= 1),
  description     text NOT NULL CHECK (length(description) BETWEEN 1 AND 500),
  hsn_sac         text CHECK (hsn_sac IS NULL OR hsn_sac ~ '^[0-9]{4,8}$'),
  quantity_milli  bigint NOT NULL CHECK (quantity_milli > 0),
  rate_minor      bigint NOT NULL CHECK (rate_minor >= 0),
  amount_minor    bigint NOT NULL CHECK (amount_minor >= 0),
  gst_rate_bps    integer NOT NULL DEFAULT 0 CHECK (gst_rate_bps BETWEEN 0 AND 10000),
  account_id      uuid NOT NULL,
  cost_center_id  uuid,
  project_id      uuid,
  UNIQUE (org_id, id),
  UNIQUE (po_id, line_no),
  FOREIGN KEY (org_id, po_id) REFERENCES purchase_orders (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES dimension_values (org_id, id)
);
SELECT app.enable_tenant_rls('public.purchase_order_lines');

CREATE FUNCTION app.purchase_order_lines_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_status text;
BEGIN
  SELECT p.status INTO v_status FROM purchase_orders p
   WHERE p.org_id = coalesce(NEW.org_id, OLD.org_id) AND p.id = coalesce(NEW.po_id, OLD.po_id);
  IF v_status IS NOT NULL AND v_status NOT IN ('draft', 'rejected') THEN
    RAISE EXCEPTION 'purchase order lines are frozen once the order is submitted' USING ERRCODE = 'KX010';
  END IF;
  RETURN coalesce(NEW, OLD);
END $$;
CREATE TRIGGER purchase_order_lines_frozen BEFORE INSERT OR UPDATE OR DELETE ON purchase_order_lines
  FOR EACH ROW EXECUTE FUNCTION app.purchase_order_lines_guard();

-- Goods / service receipt notes: the second leg of the 3-way match. Append-only.
CREATE TABLE goods_receipts (
  id           uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id       uuid NOT NULL REFERENCES organizations(id),
  po_id        uuid NOT NULL,
  grn_number   text NOT NULL CHECK (grn_number ~ '^[A-Za-z0-9][A-Za-z0-9/_.-]{0,39}$'),
  kind         text NOT NULL DEFAULT 'goods' CHECK (kind IN ('goods', 'service')),
  received_on  date NOT NULL,
  notes        text CHECK (notes IS NULL OR length(notes) <= 2000),
  received_by  uuid,
  created_at   timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, grn_number),
  FOREIGN KEY (org_id, po_id) REFERENCES purchase_orders (org_id, id)
);
SELECT app.enable_tenant_rls('public.goods_receipts', 'append_only');

CREATE TABLE goods_receipt_lines (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  grn_id          uuid NOT NULL,
  po_line_id      uuid NOT NULL,
  accepted_milli  bigint NOT NULL CHECK (accepted_milli >= 0),
  rejected_milli  bigint NOT NULL DEFAULT 0 CHECK (rejected_milli >= 0),
  UNIQUE (org_id, id),
  UNIQUE (grn_id, po_line_id),
  FOREIGN KEY (org_id, grn_id) REFERENCES goods_receipts (org_id, id),
  FOREIGN KEY (org_id, po_line_id) REFERENCES purchase_order_lines (org_id, id),
  CHECK (accepted_milli + rejected_milli > 0)
);
CREATE INDEX goods_receipt_lines_po_line ON goods_receipt_lines (org_id, po_line_id);
SELECT app.enable_tenant_rls('public.goods_receipt_lines', 'append_only');

-- ---------------------------------------------------------------------------
-- Bills
-- ---------------------------------------------------------------------------
CREATE TABLE bills (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  entity_id            uuid NOT NULL,
  vendor_id            uuid NOT NULL,
  po_id                uuid,
  invoice_number       text NOT NULL CHECK (length(invoice_number) BETWEEN 1 AND 64),
  invoice_number_norm  text NOT NULL CHECK (length(invoice_number_norm) BETWEEN 1 AND 64),
  bill_date            date NOT NULL,
  due_date             date NOT NULL,
  currency             char(3) NOT NULL DEFAULT 'INR',
  fx_rate_e8           bigint CHECK (fx_rate_e8 IS NULL OR fx_rate_e8 > 0),
  place_of_supply      text CHECK (place_of_supply IS NULL OR place_of_supply ~ '^[A-Z]{2}$'),
  supply_type          text NOT NULL DEFAULT 'none' CHECK (supply_type IN ('intra_state', 'inter_state', 'import', 'none')),
  reverse_charge       boolean NOT NULL DEFAULT false,
  rcm_category         text,
  subtotal_minor       bigint NOT NULL DEFAULT 0 CHECK (subtotal_minor >= 0),
  discount_minor       bigint NOT NULL DEFAULT 0 CHECK (discount_minor >= 0),
  taxable_minor        bigint NOT NULL DEFAULT 0 CHECK (taxable_minor >= 0),
  cgst_minor           bigint NOT NULL DEFAULT 0 CHECK (cgst_minor >= 0),
  sgst_minor           bigint NOT NULL DEFAULT 0 CHECK (sgst_minor >= 0),
  igst_minor           bigint NOT NULL DEFAULT 0 CHECK (igst_minor >= 0),
  round_off_minor      bigint NOT NULL DEFAULT 0 CHECK (round_off_minor BETWEEN -99 AND 99),
  total_minor          bigint NOT NULL DEFAULT 0 CHECK (total_minor >= 0),        -- payable to the vendor
  base_total_minor     bigint NOT NULL DEFAULT 0 CHECK (base_total_minor >= 0),
  settled_minor        bigint NOT NULL DEFAULT 0 CHECK (settled_minor >= 0),      -- cash + TDS + advances applied
  base_settled_minor   bigint NOT NULL DEFAULT 0 CHECK (base_settled_minor >= 0),
  tds_key              text,
  tds_base_minor       bigint NOT NULL DEFAULT 0 CHECK (tds_base_minor >= 0),
  tds_rate_bps         integer NOT NULL DEFAULT 0 CHECK (tds_rate_bps BETWEEN 0 AND 10000),
  tds_minor            bigint NOT NULL DEFAULT 0 CHECK (tds_minor >= 0),          -- to be withheld on settlement
  tds_withheld_minor   bigint NOT NULL DEFAULT 0 CHECK (tds_withheld_minor >= 0),
  tax_detail           jsonb NOT NULL DEFAULT '{}',                               -- rule citations + threshold workings
  match_status         text NOT NULL DEFAULT 'not_applicable'
                         CHECK (match_status IN ('not_applicable', 'matched', 'within_tolerance', 'mismatch', 'overridden')),
  match_detail         jsonb NOT NULL DEFAULT '{}',
  match_override_by    uuid,
  match_override_at    timestamptz,
  match_override_reason text CHECK (match_override_reason IS NULL OR length(match_override_reason) <= 1000),
  duplicate_flags      jsonb NOT NULL DEFAULT '[]',
  duplicates_cleared_by uuid,
  duplicates_cleared_at timestamptz,
  duplicates_cleared_reason text CHECK (duplicates_cleared_reason IS NULL OR length(duplicates_cleared_reason) <= 1000),
  status               text NOT NULL DEFAULT 'draft'
                         CHECK (status IN ('draft', 'submitted', 'posted', 'rejected', 'void', 'reversed')),
  source               text NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'capture', 'import', 'mail')),
  capture_draft_id     uuid,
  notes                text CHECK (notes IS NULL OR length(notes) <= 2000),
  approval_request_id  uuid,
  posted_entry_id      uuid,
  posted_at            timestamptz,
  reversal_entry_id    uuid,
  reversed_on          date,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, vendor_id) REFERENCES parties (org_id, id),
  FOREIGN KEY (org_id, po_id) REFERENCES purchase_orders (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, reversal_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK (due_date >= bill_date),
  CHECK (settled_minor <= total_minor),
  CHECK (base_settled_minor <= base_total_minor),
  CHECK (tds_withheld_minor <= tds_minor),
  CHECK (tds_minor <= total_minor),
  CHECK ((currency = 'INR') = (fx_rate_e8 IS NULL)),
  CHECK ((status IN ('posted', 'reversed')) = (posted_entry_id IS NOT NULL))
);
-- One live bill per vendor invoice number: the first line of duplicate-payment defence.
CREATE UNIQUE INDEX bills_vendor_invoice ON bills (org_id, vendor_id, invoice_number_norm)
  WHERE status NOT IN ('void', 'reversed');
CREATE INDEX bills_vendor_date ON bills (org_id, vendor_id, bill_date DESC);
CREATE INDEX bills_status ON bills (org_id, status, due_date);
CREATE INDEX bills_po ON bills (org_id, po_id) WHERE po_id IS NOT NULL;
CREATE TRIGGER bills_touch BEFORE UPDATE ON bills FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.bills');
REVOKE DELETE ON bills FROM koshai_app;

CREATE FUNCTION app.bills_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.status IN ('draft', 'rejected') THEN
    RETURN NEW;
  END IF;
  IF (NEW.entity_id, NEW.vendor_id, NEW.invoice_number_norm, NEW.bill_date, NEW.currency, NEW.fx_rate_e8,
      NEW.taxable_minor, NEW.cgst_minor, NEW.sgst_minor, NEW.igst_minor, NEW.round_off_minor, NEW.total_minor,
      NEW.base_total_minor, NEW.reverse_charge, NEW.tds_key, NEW.tds_minor, NEW.tds_rate_bps, NEW.tds_base_minor)
     IS DISTINCT FROM
     (OLD.entity_id, OLD.vendor_id, OLD.invoice_number_norm, OLD.bill_date, OLD.currency, OLD.fx_rate_e8,
      OLD.taxable_minor, OLD.cgst_minor, OLD.sgst_minor, OLD.igst_minor, OLD.round_off_minor, OLD.total_minor,
      OLD.base_total_minor, OLD.reverse_charge, OLD.tds_key, OLD.tds_minor, OLD.tds_rate_bps, OLD.tds_base_minor) THEN
    RAISE EXCEPTION 'a submitted or posted bill is frozen; reject or reverse it instead' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status IN ('void', 'reversed') AND NEW.status <> OLD.status THEN
    RAISE EXCEPTION 'a void or reversed bill cannot change state' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status = 'posted' AND NEW.status NOT IN ('posted', 'reversed') THEN
    RAISE EXCEPTION 'a posted bill can only be reversed' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER bills_frozen BEFORE UPDATE ON bills FOR EACH ROW EXECUTE FUNCTION app.bills_guard();

CREATE TABLE bill_lines (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  bill_id         uuid NOT NULL,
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
  itc_eligible    boolean NOT NULL DEFAULT true,
  account_id      uuid NOT NULL,
  cost_center_id  uuid,
  project_id      uuid,
  po_line_id      uuid,
  UNIQUE (org_id, id),
  UNIQUE (bill_id, line_no),
  FOREIGN KEY (org_id, bill_id) REFERENCES bills (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, project_id) REFERENCES dimension_values (org_id, id),
  FOREIGN KEY (org_id, po_line_id) REFERENCES purchase_order_lines (org_id, id),
  CHECK (taxable_minor = amount_minor - discount_minor)
);
CREATE INDEX bill_lines_po_line ON bill_lines (org_id, po_line_id) WHERE po_line_id IS NOT NULL;
SELECT app.enable_tenant_rls('public.bill_lines');

CREATE FUNCTION app.bill_lines_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_status text;
BEGIN
  SELECT b.status INTO v_status FROM bills b
   WHERE b.org_id = coalesce(NEW.org_id, OLD.org_id) AND b.id = coalesce(NEW.bill_id, OLD.bill_id);
  IF v_status IS NOT NULL AND v_status NOT IN ('draft', 'rejected') THEN
    RAISE EXCEPTION 'bill lines are frozen once the bill is submitted' USING ERRCODE = 'KX010';
  END IF;
  RETURN coalesce(NEW, OLD);
END $$;
CREATE TRIGGER bill_lines_frozen BEFORE INSERT OR UPDATE OR DELETE ON bill_lines
  FOR EACH ROW EXECUTE FUNCTION app.bill_lines_guard();

CREATE TABLE bill_attachments (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  bill_id     uuid NOT NULL,
  object_id   uuid NOT NULL,
  uploaded_by uuid,
  created_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (bill_id, object_id),
  FOREIGN KEY (org_id, bill_id) REFERENCES bills (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id)
);
CREATE INDEX bill_attachments_object ON bill_attachments (org_id, object_id);
SELECT app.enable_tenant_rls('public.bill_attachments');
