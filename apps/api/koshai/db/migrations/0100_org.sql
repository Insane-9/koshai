-- =============================================================================
-- 0100 · Org module: invitations, roles, entities and notifications hardening
-- -----------------------------------------------------------------------------
-- Additive only. Every object touched here is owned by the org module
-- (entities, roles, memberships, invitations, notifications).
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Invitations carry the approval limit the new member will receive.
-- ---------------------------------------------------------------------------
ALTER TABLE invitations
  ADD COLUMN approval_limit_minor bigint CHECK (approval_limit_minor IS NULL OR approval_limit_minor >= 0);

-- ---------------------------------------------------------------------------
-- Custom roles that are referenced by history (old invitations, removed
-- memberships) are retired rather than deleted: the audit trail keeps its
-- provenance and the key becomes free for reuse.
-- ---------------------------------------------------------------------------
ALTER TABLE roles ADD COLUMN archived_at timestamptz;
ALTER TABLE roles ADD CONSTRAINT roles_system_never_archived CHECK (NOT (is_system AND archived_at IS NOT NULL));

-- ---------------------------------------------------------------------------
-- Entities.
--   * pan_last4 lets lists show a masked PAN without unwrapping the tenant key
--     (the full PAN lives only in pan_enc).
--   * A GSTIN identifies one registration: it cannot sit on two live entities.
--   * A converted entity (sole prop -> pvt ltd) has exactly one live successor.
-- ---------------------------------------------------------------------------
ALTER TABLE entities
  ADD COLUMN pan_last4 text CHECK (pan_last4 IS NULL OR pan_last4 ~ '^[0-9]{3}[A-Z]$');
ALTER TABLE entities
  ADD CONSTRAINT entities_pan_pair CHECK ((pan_enc IS NULL) = (pan_last4 IS NULL));
ALTER TABLE entities
  ADD CONSTRAINT entities_not_own_parent CHECK (parent_entity_id IS NULL OR parent_entity_id <> id);
ALTER TABLE entities
  ADD CONSTRAINT entities_not_own_successor CHECK (converted_from_entity_id IS NULL OR converted_from_entity_id <> id);
CREATE UNIQUE INDEX entities_gstin_live ON entities (org_id, gstin) WHERE gstin IS NOT NULL AND status = 'active';
CREATE UNIQUE INDEX entities_one_live_successor ON entities (org_id, converted_from_entity_id)
  WHERE converted_from_entity_id IS NOT NULL AND status = 'active';

-- ---------------------------------------------------------------------------
-- A workspace always keeps at least one active owner. The API checks this first
-- and explains itself; this trigger is the backstop for races and for any other
-- code path that edits memberships. The advisory lock serialises competing
-- demotions so two owners cannot remove each other in the same instant.
-- ---------------------------------------------------------------------------
CREATE FUNCTION app.memberships_keep_an_owner() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_owner_role uuid;
BEGIN
  SELECT r.id INTO v_owner_role
    FROM roles r WHERE r.org_id = OLD.org_id AND r.key = 'owner' AND r.is_system;
  IF v_owner_role IS NULL OR OLD.role_id <> v_owner_role OR OLD.status <> 'active' THEN
    RETURN NULL;                                   -- the row was not an active owner
  END IF;
  IF TG_OP = 'UPDATE' AND NEW.role_id = v_owner_role AND NEW.status = 'active' THEN
    RETURN NULL;                                   -- still an active owner
  END IF;
  IF EXISTS (SELECT 1 FROM organizations o WHERE o.id = OLD.org_id AND o.status = 'offboarded') THEN
    RETURN NULL;                                   -- offboarding tears everything down
  END IF;
  PERFORM pg_advisory_xact_lock(hashtextextended(OLD.org_id::text || ':org.owners', 0));
  IF NOT EXISTS (SELECT 1 FROM memberships m
                  WHERE m.org_id = OLD.org_id AND m.role_id = v_owner_role AND m.status = 'active') THEN
    RAISE EXCEPTION 'a workspace must keep at least one active owner' USING ERRCODE = 'KX023';
  END IF;
  RETURN NULL;
END $$;
CREATE TRIGGER memberships_keep_owner AFTER UPDATE OF role_id, status OR DELETE ON memberships
  FOR EACH ROW EXECUTE FUNCTION app.memberships_keep_an_owner();

-- ---------------------------------------------------------------------------
-- Notifications addressed to a permission ("everyone who can approve") are one
-- row seen by many people, so "read" has to be remembered per reader.
-- ---------------------------------------------------------------------------
CREATE TABLE notification_reads (
  org_id          uuid NOT NULL REFERENCES organizations(id),
  notification_id uuid NOT NULL,
  user_id         uuid NOT NULL REFERENCES users(id),
  read_at         timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (notification_id, user_id),
  UNIQUE (org_id, notification_id, user_id),
  FOREIGN KEY (org_id, notification_id) REFERENCES notifications (org_id, id) ON DELETE CASCADE
);
CREATE INDEX notification_reads_user ON notification_reads (org_id, user_id);
SELECT app.enable_tenant_rls('public.notification_reads', 'private');

CREATE INDEX notifications_audience ON notifications (org_id, audience_permission, created_at DESC)
  WHERE user_id IS NULL;
