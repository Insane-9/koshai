-- =============================================================================
-- 0211 · Platform: plugin registry and signed outbound webhooks
-- -----------------------------------------------------------------------------
-- A plugin is out-of-process. Its way in is one scoped API key (identity plane,
-- hashed there); its way out is one HTTPS endpoint. The webhook signing secret
-- is stored encrypted under the tenant DEK and is never readable by the
-- auditor role (these tables are 'private').
-- =============================================================================

CREATE TABLE platform_plugins (
  id                   uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id               uuid NOT NULL REFERENCES organizations(id),
  name                 text NOT NULL CHECK (name ~ '^[a-z][a-z0-9-]{1,48}[a-z0-9]$'),
  display_name         text NOT NULL CHECK (length(display_name) BETWEEN 1 AND 80),
  version              text NOT NULL CHECK (length(version) BETWEEN 1 AND 40),
  publisher            text NOT NULL CHECK (length(publisher) BETWEEN 1 AND 120),
  homepage             text CHECK (homepage IS NULL OR length(homepage) <= 300),
  description          text CHECK (description IS NULL OR length(description) <= 1000),
  manifest             jsonb NOT NULL,
  scopes               text[] NOT NULL DEFAULT '{}',
  events               text[] NOT NULL DEFAULT '{}',
  endpoint_url         text NOT NULL CHECK (endpoint_url LIKE 'https://%' AND length(endpoint_url) <= 500),
  status               text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'uninstalled')),
  suspended_reason     text CHECK (suspended_reason IS NULL OR length(suspended_reason) <= 300),
  suspended_at         timestamptz,
  api_key_id           uuid,                     -- identity-plane key; only its id and public prefix live here
  api_key_prefix       text,
  signing_secret_enc   bytea,                    -- AES-256-GCM under the tenant DEK; NULL once uninstalled
  consecutive_failures integer NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
  installed_by         uuid NOT NULL REFERENCES users(id),
  installed_at         timestamptz NOT NULL DEFAULT now(),
  updated_at           timestamptz NOT NULL DEFAULT now(),
  uninstalled_at       timestamptz,
  UNIQUE (org_id, id),
  CHECK (status = 'uninstalled' OR signing_secret_enc IS NOT NULL)
);
CREATE UNIQUE INDEX platform_plugins_name ON platform_plugins (org_id, name) WHERE status <> 'uninstalled';
CREATE INDEX platform_plugins_events ON platform_plugins USING gin (events) WHERE status = 'active';
CREATE TRIGGER platform_plugins_touch BEFORE UPDATE ON platform_plugins
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.platform_plugins', 'private');

CREATE TABLE platform_webhook_deliveries (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,   -- sent as X-Kosh-Delivery
  org_id          uuid NOT NULL REFERENCES organizations(id),
  plugin_id       uuid NOT NULL,
  origin          text NOT NULL DEFAULT 'event' CHECK (origin IN ('event', 'workflow', 'replay', 'test')),
  event_id        bigint,
  event_type      text NOT NULL,
  payload         jsonb NOT NULL DEFAULT '{}',   -- already minimised: ids and amounts only
  dedupe_key      text,
  replay_of       uuid,
  status          text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed', 'cancelled')),
  attempts        integer NOT NULL DEFAULT 0,
  max_attempts    integer NOT NULL DEFAULT 6 CHECK (max_attempts BETWEEN 1 AND 10),
  next_attempt_at timestamptz DEFAULT now(),
  last_status_code integer,
  last_error      text CHECK (last_error IS NULL OR length(last_error) <= 500),
  created_at      timestamptz NOT NULL DEFAULT now(),
  finished_at     timestamptz,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, plugin_id) REFERENCES platform_plugins (org_id, id),
  FOREIGN KEY (org_id, replay_of) REFERENCES platform_webhook_deliveries (org_id, id)
);
CREATE UNIQUE INDEX platform_webhook_deliveries_once ON platform_webhook_deliveries (org_id, plugin_id, dedupe_key)
  WHERE dedupe_key IS NOT NULL;
CREATE INDEX platform_webhook_deliveries_plugin ON platform_webhook_deliveries (org_id, plugin_id, created_at DESC);
CREATE INDEX platform_webhook_deliveries_pending ON platform_webhook_deliveries (org_id, next_attempt_at)
  WHERE status = 'pending';
SELECT app.enable_tenant_rls('public.platform_webhook_deliveries', 'private');

-- One row per HTTP attempt. Append-only: the delivery log cannot be rewritten.
CREATE TABLE platform_webhook_attempts (
  id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  delivery_id uuid NOT NULL,
  attempt_no  integer NOT NULL,
  at          timestamptz NOT NULL DEFAULT now(),
  outcome     text NOT NULL CHECK (outcome IN ('delivered', 'http_error', 'network_error', 'blocked', 'timeout')),
  status_code integer,
  error       text CHECK (error IS NULL OR length(error) <= 500),
  duration_ms integer,
  resolved_ip inet,
  FOREIGN KEY (org_id, delivery_id) REFERENCES platform_webhook_deliveries (org_id, id)
);
CREATE INDEX platform_webhook_attempts_delivery ON platform_webhook_attempts (org_id, delivery_id, attempt_no);
SELECT app.enable_tenant_rls('public.platform_webhook_attempts', 'append_only');
REVOKE SELECT ON platform_webhook_attempts FROM koshai_auditor;
