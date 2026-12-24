-- =============================================================================
-- 0135 · Commerce: cards, statements, card transactions, reconciliation,
--        subscriptions and alerts
-- -----------------------------------------------------------------------------
-- PCI-DSS minimisation: the ONLY card identifier stored is the masked last four
-- digits. There is no column that could hold a card number, an expiry date or a
-- CVV, and CHECK constraints keep 13–19 digit runs out of the free-text columns
-- even if application code is bypassed.
-- Amount convention: `amount_minor` on a card transaction is signed — positive
-- increases what is owed to the issuer (purchase, fee, interest), negative
-- reduces it (refund, payment).
-- =============================================================================

-- True when the text holds a run of 13–19 digits (optionally grouped by spaces or dashes).
-- Deliberately stricter than the application's Luhn test: the database refuses the shape.
CREATE FUNCTION app.has_card_like_digits(p text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT p IS NOT NULL AND p ~ '(^|[^0-9])([0-9][ -]?){12,18}[0-9]([^0-9]|$)'
$$;

CREATE TABLE cards (
  id                    uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                uuid NOT NULL REFERENCES organizations(id),
  entity_id             uuid NOT NULL,
  nickname              text NOT NULL CHECK (length(nickname) BETWEEN 1 AND 80 AND NOT app.has_card_like_digits(nickname)),
  last4                 char(4) NOT NULL CHECK (last4 ~ '^[0-9]{4}$'),
  issuer                text NOT NULL CHECK (length(issuer) BETWEEN 1 AND 80 AND NOT app.has_card_like_digits(issuer)),
  network               text NOT NULL DEFAULT 'other'
                          CHECK (network IN ('visa', 'mastercard', 'rupay', 'amex', 'diners', 'other')),
  holder_user_id        uuid REFERENCES users(id),
  holder_name           text CHECK (holder_name IS NULL OR (length(holder_name) <= 120 AND NOT app.has_card_like_digits(holder_name))),
  statement_day         smallint CHECK (statement_day IS NULL OR statement_day BETWEEN 1 AND 31),
  credit_limit_minor    bigint CHECK (credit_limit_minor IS NULL OR credit_limit_minor > 0),
  liability_account_id  uuid NOT NULL,
  csv_mapping           jsonb,
  status                text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'closed')),
  created_by            uuid,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, liability_account_id) REFERENCES accounts (org_id, id)
);
CREATE UNIQUE INDEX cards_identity ON cards (org_id, lower(issuer), last4) WHERE status = 'active';
CREATE TRIGGER cards_touch BEFORE UPDATE ON cards FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.cards');
REVOKE DELETE ON cards FROM koshai_app;

CREATE TABLE card_statements (
  id                    uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                uuid NOT NULL REFERENCES organizations(id),
  card_id               uuid NOT NULL,
  period_start          date NOT NULL,
  period_end            date NOT NULL,
  statement_date        date NOT NULL,
  due_date              date,
  closing_balance_minor bigint,                   -- as printed; positive = owed to the issuer
  source                text NOT NULL CHECK (source IN ('csv', 'pdf')),
  parser                text NOT NULL CHECK (parser IN ('csv', 'ai', 'pdf_text')),
  object_id             uuid NOT NULL,
  file_sha256           bytea NOT NULL,
  row_count             integer NOT NULL DEFAULT 0 CHECK (row_count >= 0),
  new_count             integer NOT NULL DEFAULT 0 CHECK (new_count >= 0),
  duplicate_count       integer NOT NULL DEFAULT 0 CHECK (duplicate_count >= 0),
  imported_by           uuid,
  imported_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, card_id, file_sha256),          -- the same file is one statement, however often it is uploaded
  FOREIGN KEY (org_id, card_id) REFERENCES cards (org_id, id),
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id),
  CHECK (period_end >= period_start)
);
CREATE INDEX card_statements_card ON card_statements (org_id, card_id, period_end DESC);
SELECT app.enable_tenant_rls('public.card_statements');
REVOKE DELETE ON card_statements FROM koshai_app;

CREATE TABLE card_subscriptions (
  id                    uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id                uuid NOT NULL REFERENCES organizations(id),
  card_id               uuid NOT NULL,
  merchant_norm         text NOT NULL CHECK (length(merchant_norm) BETWEEN 1 AND 200),
  display_name          text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 300),
  cadence               text NOT NULL CHECK (cadence IN ('weekly', 'monthly', 'quarterly', 'yearly')),
  expected_amount_minor bigint NOT NULL CHECK (expected_amount_minor > 0),
  occurrences           integer NOT NULL CHECK (occurrences >= 3),
  first_charged_on      date NOT NULL,
  last_charged_on       date NOT NULL,
  next_expected_on      date NOT NULL,
  status                text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'dismissed')),
  dismissed_by          uuid,
  dismissed_at          timestamptz,
  created_at            timestamptz NOT NULL DEFAULT now(),
  updated_at            timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, card_id, merchant_norm),
  FOREIGN KEY (org_id, card_id) REFERENCES cards (org_id, id)
);
CREATE TRIGGER card_subscriptions_touch BEFORE UPDATE ON card_subscriptions
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.card_subscriptions');

CREATE TABLE card_transactions (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  card_id              uuid NOT NULL,
  statement_id         uuid NOT NULL,              -- statement in which the row was first seen
  txn_date             date NOT NULL,
  description          text NOT NULL CHECK (length(description) BETWEEN 1 AND 500 AND NOT app.has_card_like_digits(description)),
  merchant_norm        text NOT NULL CHECK (length(merchant_norm) BETWEEN 1 AND 200),
  amount_minor         bigint NOT NULL CHECK (amount_minor <> 0),
  kind                 text NOT NULL CHECK (kind IN ('charge', 'refund', 'payment', 'fee', 'interest')),
  reference            text CHECK (reference IS NULL OR length(reference) <= 80),   -- bank reference; Luhn-screened by the importer
  fingerprint          text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
  status               text NOT NULL DEFAULT 'unmatched'
                         CHECK (status IN ('unmatched', 'suggested', 'matched', 'pending_approval', 'expensed', 'ignored')),
  match_type           text CHECK (match_type IS NULL OR match_type IN ('ledger_entry', 'payment', 'bill', 'refund_of')),
  match_confidence     smallint CHECK (match_confidence IS NULL OR match_confidence BETWEEN 0 AND 100),
  match_detail         jsonb NOT NULL DEFAULT '{}',
  matched_entry_id     uuid,
  matched_line_id      uuid,
  matched_bill_id      uuid,
  matched_payment_id   uuid,
  refund_of_txn_id     uuid,
  expense_account_id   uuid,
  cost_center_id       uuid,
  memo                 text CHECK (memo IS NULL OR (length(memo) <= 500 AND NOT app.has_card_like_digits(memo))),
  expense_entry_id     uuid,
  approval_request_id  uuid,
  subscription_id      uuid,
  receipt_object_id    uuid,
  reviewed_by          uuid,
  reviewed_at          timestamptz,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, card_id, fingerprint),           -- re-importing a statement can never double a transaction
  FOREIGN KEY (org_id, card_id) REFERENCES cards (org_id, id),
  FOREIGN KEY (org_id, statement_id) REFERENCES card_statements (org_id, id),
  FOREIGN KEY (org_id, matched_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, matched_line_id) REFERENCES ledger_lines (org_id, id),
  FOREIGN KEY (org_id, matched_bill_id) REFERENCES bills (org_id, id),
  FOREIGN KEY (org_id, matched_payment_id) REFERENCES payments (org_id, id),
  FOREIGN KEY (org_id, refund_of_txn_id) REFERENCES card_transactions (org_id, id),
  FOREIGN KEY (org_id, expense_account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, expense_entry_id) REFERENCES journal_entries (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, subscription_id) REFERENCES card_subscriptions (org_id, id),
  FOREIGN KEY (org_id, receipt_object_id) REFERENCES stored_objects (org_id, id),
  CHECK ((kind IN ('charge', 'fee', 'interest')) = (amount_minor > 0)),
  CHECK ((status = 'expensed') = (expense_entry_id IS NOT NULL)),
  CHECK (refund_of_txn_id IS NULL OR refund_of_txn_id <> id)
);
CREATE INDEX card_transactions_card_date ON card_transactions (org_id, card_id, txn_date DESC);
CREATE INDEX card_transactions_status ON card_transactions (org_id, status, txn_date DESC);
CREATE INDEX card_transactions_merchant ON card_transactions (org_id, card_id, merchant_norm, txn_date);
CREATE INDEX card_transactions_statement ON card_transactions (org_id, statement_id);
-- One ledger line reconciles at most one card transaction.
CREATE UNIQUE INDEX card_transactions_line_once ON card_transactions (org_id, matched_line_id)
  WHERE matched_line_id IS NOT NULL AND status = 'matched';
CREATE TRIGGER card_transactions_touch BEFORE UPDATE ON card_transactions
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.card_transactions');
REVOKE DELETE ON card_transactions FROM koshai_app;

-- What the bank said happened is not editable: only the reconciliation fields may change.
CREATE FUNCTION app.card_transactions_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  IF (NEW.card_id, NEW.statement_id, NEW.txn_date, NEW.description, NEW.amount_minor, NEW.reference, NEW.fingerprint)
     IS DISTINCT FROM
     (OLD.card_id, OLD.statement_id, OLD.txn_date, OLD.description, OLD.amount_minor, OLD.reference, OLD.fingerprint) THEN
    RAISE EXCEPTION 'imported card transactions are immutable' USING ERRCODE = 'KX010';
  END IF;
  IF OLD.status = 'expensed' AND (NEW.status <> 'expensed' OR NEW.expense_entry_id IS DISTINCT FROM OLD.expense_entry_id
                                  OR NEW.expense_account_id IS DISTINCT FROM OLD.expense_account_id) THEN
    RAISE EXCEPTION 'a card transaction that has been posted to the ledger cannot be re-opened' USING ERRCODE = 'KX010';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER card_transactions_frozen BEFORE UPDATE ON card_transactions
  FOR EACH ROW EXECUTE FUNCTION app.card_transactions_guard();

-- Payments made to the card issuer (card liability DR, bank CR), each an approval subject.
CREATE TABLE card_payments (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  card_id              uuid NOT NULL,
  statement_id         uuid,
  amount_minor         bigint NOT NULL CHECK (amount_minor > 0),
  paid_on              date NOT NULL,
  bank_account_id      uuid NOT NULL,
  reference            text CHECK (reference IS NULL OR length(reference) <= 140),  -- UTR / cheque no.; Luhn-screened by the API
  status               text NOT NULL DEFAULT 'submitted' CHECK (status IN ('submitted', 'posted', 'rejected')),
  approval_request_id  uuid,
  posted_entry_id      uuid,
  created_by           uuid,
  created_at           timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, card_id) REFERENCES cards (org_id, id),
  FOREIGN KEY (org_id, statement_id) REFERENCES card_statements (org_id, id),
  FOREIGN KEY (org_id, bank_account_id) REFERENCES accounts (org_id, id),
  FOREIGN KEY (org_id, approval_request_id) REFERENCES approval_requests (org_id, id),
  FOREIGN KEY (org_id, posted_entry_id) REFERENCES journal_entries (org_id, id),
  CHECK ((status = 'posted') = (posted_entry_id IS NOT NULL))
);
CREATE INDEX card_payments_card ON card_payments (org_id, card_id, paid_on DESC);
CREATE TRIGGER card_payments_touch BEFORE UPDATE ON card_payments FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.card_payments');
REVOKE DELETE ON card_payments FROM koshai_app;

CREATE TABLE card_alerts (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  card_id         uuid NOT NULL,
  kind            text NOT NULL CHECK (kind IN ('price_change', 'duplicate_charge', 'limit_utilisation')),
  transaction_id  uuid,
  subscription_id uuid,
  detail          jsonb NOT NULL DEFAULT '{}',
  status          text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'resolved')),
  resolved_by     uuid,
  resolved_at     timestamptz,
  resolution_note text CHECK (resolution_note IS NULL OR length(resolution_note) <= 1000),
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, card_id) REFERENCES cards (org_id, id),
  FOREIGN KEY (org_id, transaction_id) REFERENCES card_transactions (org_id, id),
  FOREIGN KEY (org_id, subscription_id) REFERENCES card_subscriptions (org_id, id),
  CHECK ((kind = 'limit_utilisation') = (transaction_id IS NULL))
);
-- An anomaly is raised once per transaction; a limit alert once per card until it is resolved.
CREATE UNIQUE INDEX card_alerts_txn_once ON card_alerts (org_id, kind, transaction_id) WHERE transaction_id IS NOT NULL;
CREATE UNIQUE INDEX card_alerts_limit_open ON card_alerts (org_id, card_id)
  WHERE kind = 'limit_utilisation' AND status = 'open';
CREATE INDEX card_alerts_status ON card_alerts (org_id, status, created_at DESC);
SELECT app.enable_tenant_rls('public.card_alerts');
REVOKE DELETE ON card_alerts FROM koshai_app;
