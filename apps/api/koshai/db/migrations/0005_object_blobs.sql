-- =============================================================================
-- 0005 · Durable database-backed ciphertext storage for ephemeral PaaS hosts
--        (e.g. Render free tier) where local container disk resets on restart.
--        Bytes stored here are already AES-256-GCM encrypted under the tenant DEK.
-- =============================================================================

CREATE TABLE stored_object_blobs (
  object_id  uuid NOT NULL PRIMARY KEY,
  org_id     uuid NOT NULL REFERENCES organizations(id),
  ciphertext bytea NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (org_id, object_id) REFERENCES stored_objects (org_id, id) ON DELETE CASCADE
);
SELECT app.enable_tenant_rls('public.stored_object_blobs', 'append_only');
