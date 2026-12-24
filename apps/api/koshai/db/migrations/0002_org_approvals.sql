-- =============================================================================
-- 0002 · Organisation hierarchy, positions, delegation and the approval engine
-- -----------------------------------------------------------------------------
-- Solo and Enterprise share ONE schema. A solo workspace simply has no org nodes
-- and one active member; the approval engine resolves that to an audited
-- self-approval. Nothing is migrated when a team grows: policies start to bite
-- the moment a second approving member exists.
-- =============================================================================

-- ---------------------------------------------------------------------------
-- Org tree: business units -> departments -> cost centres -> teams
-- ---------------------------------------------------------------------------
CREATE TABLE org_nodes (
  id          uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id      uuid NOT NULL REFERENCES organizations(id),
  entity_id   uuid NOT NULL,
  parent_id   uuid,
  kind        text NOT NULL CHECK (kind IN ('business_unit', 'department', 'cost_center', 'team')),
  code        text NOT NULL CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$'),
  name        text NOT NULL CHECK (length(name) BETWEEN 1 AND 160),
  owner_user_id uuid REFERENCES users(id),
  status      text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'locked', 'archived')),
  created_at  timestamptz NOT NULL DEFAULT now(),
  updated_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (org_id, code),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, parent_id) REFERENCES org_nodes (org_id, id)
);
CREATE INDEX org_nodes_parent ON org_nodes (org_id, parent_id);
CREATE TRIGGER org_nodes_touch BEFORE UPDATE ON org_nodes FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

CREATE FUNCTION app.org_nodes_no_cycle() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_cursor uuid := NEW.parent_id;
  v_depth  integer := 0;
BEGIN
  WHILE v_cursor IS NOT NULL LOOP
    IF v_cursor = NEW.id THEN
      RAISE EXCEPTION 'org structure cycle: a unit cannot sit beneath itself' USING ERRCODE = 'KX020';
    END IF;
    v_depth := v_depth + 1;
    IF v_depth > 32 THEN
      RAISE EXCEPTION 'org structure is deeper than 32 levels' USING ERRCODE = 'KX020';
    END IF;
    SELECT n.parent_id INTO v_cursor FROM org_nodes n WHERE n.org_id = NEW.org_id AND n.id = v_cursor;
  END LOOP;
  RETURN NEW;
END $$;
CREATE TRIGGER org_nodes_cycle BEFORE INSERT OR UPDATE OF parent_id ON org_nodes
  FOR EACH ROW EXECUTE FUNCTION app.org_nodes_no_cycle();
SELECT app.enable_tenant_rls('public.org_nodes');

-- ---------------------------------------------------------------------------
-- Positions & reporting lines. A position can be vacant (holder_user_id NULL);
-- approvals routed to a vacant seat fall through to the escalation proxy.
-- ---------------------------------------------------------------------------
CREATE TABLE positions (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  node_id         uuid,
  title           text NOT NULL CHECK (length(title) BETWEEN 1 AND 160),
  reports_to_id   uuid,
  holder_user_id  uuid REFERENCES users(id),
  approval_limit_minor bigint CHECK (approval_limit_minor IS NULL OR approval_limit_minor >= 0),
  status          text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, node_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, reports_to_id) REFERENCES positions (org_id, id)
);
CREATE INDEX positions_holder ON positions (org_id, holder_user_id);
CREATE TRIGGER positions_touch BEFORE UPDATE ON positions FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();

CREATE FUNCTION app.positions_no_cycle() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_cursor uuid := NEW.reports_to_id;
  v_depth  integer := 0;
BEGIN
  WHILE v_cursor IS NOT NULL LOOP
    IF v_cursor = NEW.id THEN
      RAISE EXCEPTION 'circular reporting line: a position cannot report to itself, directly or indirectly'
        USING ERRCODE = 'KX021';
    END IF;
    v_depth := v_depth + 1;
    IF v_depth > 32 THEN
      RAISE EXCEPTION 'reporting chain is deeper than 32 levels' USING ERRCODE = 'KX021';
    END IF;
    SELECT p.reports_to_id INTO v_cursor FROM positions p WHERE p.org_id = NEW.org_id AND p.id = v_cursor;
  END LOOP;
  RETURN NEW;
END $$;
CREATE TRIGGER positions_cycle BEFORE INSERT OR UPDATE OF reports_to_id ON positions
  FOR EACH ROW EXECUTE FUNCTION app.positions_no_cycle();
SELECT app.enable_tenant_rls('public.positions');

-- ---------------------------------------------------------------------------
-- Temporary delegation ("acting manager"). One hop only: delegated authority can
-- not be re-delegated, and loops (A -> B -> A) are rejected at write time.
-- ---------------------------------------------------------------------------
CREATE TABLE delegations (
  id               uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id           uuid NOT NULL REFERENCES organizations(id),
  from_user_id     uuid NOT NULL REFERENCES users(id),
  to_user_id       uuid NOT NULL REFERENCES users(id),
  starts_at        timestamptz NOT NULL DEFAULT now(),
  ends_at          timestamptz NOT NULL,
  max_amount_minor bigint CHECK (max_amount_minor IS NULL OR max_amount_minor >= 0),
  subject_types    text[],                 -- NULL = everything the delegator may approve
  reason           text,
  revoked_at       timestamptz,
  created_by       uuid REFERENCES users(id),
  created_at       timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  CHECK (from_user_id <> to_user_id),
  CHECK (ends_at > starts_at),
  CHECK (ends_at <= starts_at + interval '180 days')
);
CREATE INDEX delegations_to ON delegations (org_id, to_user_id) WHERE revoked_at IS NULL;

CREATE FUNCTION app.delegations_no_loop() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
  v_frontier uuid[] := ARRAY[NEW.to_user_id];
  v_seen     uuid[] := ARRAY[NEW.to_user_id];
  v_next     uuid[];
  v_depth    integer := 0;
BEGIN
  -- Walk outgoing delegations that overlap the new window, starting at the delegate.
  WHILE array_length(v_frontier, 1) IS NOT NULL LOOP
    SELECT array_agg(DISTINCT d.to_user_id) INTO v_next
      FROM delegations d
     WHERE d.org_id = NEW.org_id
       AND d.id <> NEW.id
       AND d.revoked_at IS NULL
       AND d.from_user_id = ANY (v_frontier)
       AND tstzrange(d.starts_at, d.ends_at) && tstzrange(NEW.starts_at, NEW.ends_at);
    IF v_next IS NULL THEN EXIT; END IF;
    IF NEW.from_user_id = ANY (v_next) THEN
      RAISE EXCEPTION 'delegation loop: authority would flow back to the delegator' USING ERRCODE = 'KX022';
    END IF;
    SELECT array_agg(x) INTO v_frontier FROM unnest(v_next) x WHERE NOT (x = ANY (v_seen));
    v_seen := v_seen || coalesce(v_frontier, ARRAY[]::uuid[]);
    v_depth := v_depth + 1;
    IF v_depth > 16 THEN EXIT; END IF;
  END LOOP;
  RETURN NEW;
END $$;
CREATE TRIGGER delegations_loop BEFORE INSERT OR UPDATE OF to_user_id, from_user_id, starts_at, ends_at, revoked_at
  ON delegations FOR EACH ROW WHEN (NEW.revoked_at IS NULL) EXECUTE FUNCTION app.delegations_no_loop();
SELECT app.enable_tenant_rls('public.delegations');

-- ---------------------------------------------------------------------------
-- Approval policies. The first active policy (lowest priority number) whose
-- conditions match a submission wins.
--   conditions: {"min_amount_minor": 0, "max_amount_minor": null,
--                "entity_ids": [...], "cost_center_ids": [...]}
--   steps: [{"mode": "any" | "all" | "quorum", "quorum": 2,
--            "approvers": [{"type": "role", "ref": "finance_manager"},
--                          {"type": "user", "ref": "<uuid>"},
--                          {"type": "position", "ref": "<uuid>"},
--                          {"type": "manager_of_submitter"},
--                          {"type": "cost_center_owner"}],
--            "escalate_after_hours": 48}]
-- ---------------------------------------------------------------------------
CREATE TABLE approval_policies (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  name          text NOT NULL CHECK (length(name) BETWEEN 1 AND 160),
  subject_type  text NOT NULL,            -- 'journal', 'bill', 'payment', 'payroll_run', ... or '*'
  priority      integer NOT NULL DEFAULT 100,
  conditions    jsonb NOT NULL DEFAULT '{}',
  steps         jsonb NOT NULL CHECK (jsonb_typeof(steps) = 'array' AND jsonb_array_length(steps) BETWEEN 1 AND 8),
  require_sod   boolean NOT NULL DEFAULT true,   -- maker can never be a checker
  active        boolean NOT NULL DEFAULT true,
  created_by    uuid REFERENCES users(id),
  created_at    timestamptz NOT NULL DEFAULT now(),
  updated_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id)
);
CREATE INDEX approval_policies_lookup ON approval_policies (org_id, subject_type, priority) WHERE active;
CREATE TRIGGER approval_policies_touch BEFORE UPDATE ON approval_policies
  FOR EACH ROW EXECUTE FUNCTION app.touch_updated_at();
SELECT app.enable_tenant_rls('public.approval_policies');

CREATE TABLE approval_requests (
  id              uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id          uuid NOT NULL REFERENCES organizations(id),
  subject_type    text NOT NULL,
  subject_id      uuid NOT NULL,
  title           text NOT NULL,
  summary         jsonb NOT NULL DEFAULT '{}',   -- what the approver sees (deterministic, never model output)
  amount_minor    bigint NOT NULL DEFAULT 0 CHECK (amount_minor >= 0),
  currency        char(3) NOT NULL DEFAULT 'INR',
  entity_id       uuid,
  cost_center_id  uuid,
  submitted_by    uuid NOT NULL REFERENCES users(id),
  status          text NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled', 'failed')),
  resolution      text CHECK (resolution IN ('solo_self_approved', 'policy', 'default_dual_control', 'no_policy')),
  policy_id       uuid,
  current_step    integer NOT NULL DEFAULT 1,
  version         integer NOT NULL DEFAULT 1,    -- optimistic lock: decisions must quote it
  payload_hash    bytea NOT NULL,                -- SHA-256 of the subject at submission; re-checked at execution
  created_at      timestamptz NOT NULL DEFAULT now(),
  resolved_at     timestamptz,
  failure_reason  text,
  UNIQUE (org_id, id),
  FOREIGN KEY (org_id, entity_id) REFERENCES entities (org_id, id),
  FOREIGN KEY (org_id, cost_center_id) REFERENCES org_nodes (org_id, id),
  FOREIGN KEY (org_id, policy_id) REFERENCES approval_policies (org_id, id)
);
CREATE INDEX approval_requests_status ON approval_requests (org_id, status, created_at DESC);
CREATE INDEX approval_requests_subject ON approval_requests (org_id, subject_type, subject_id);
-- At most one live request per subject: resubmission requires the previous one to be resolved.
CREATE UNIQUE INDEX approval_requests_one_pending ON approval_requests (org_id, subject_type, subject_id)
  WHERE status = 'pending';
SELECT app.enable_tenant_rls('public.approval_requests');

CREATE TABLE approval_steps (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  request_id    uuid NOT NULL,
  step_no       integer NOT NULL CHECK (step_no >= 1),
  mode          text NOT NULL CHECK (mode IN ('any', 'all', 'quorum')),
  quorum        integer NOT NULL DEFAULT 1 CHECK (quorum >= 1),
  approver_ids  uuid[] NOT NULL,           -- resolved snapshot (people, not roles) at activation
  status        text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'active', 'approved', 'rejected', 'skipped')),
  escalate_at   timestamptz,
  escalated     boolean NOT NULL DEFAULT false,
  activated_at  timestamptz,
  completed_at  timestamptz,
  UNIQUE (org_id, id),
  UNIQUE (request_id, step_no),
  FOREIGN KEY (org_id, request_id) REFERENCES approval_requests (org_id, id) ON DELETE CASCADE
);
CREATE INDEX approval_steps_active ON approval_steps USING gin (approver_ids) WHERE status = 'active';
CREATE INDEX approval_steps_escalation ON approval_steps (escalate_at) WHERE status = 'active' AND NOT escalated;
SELECT app.enable_tenant_rls('public.approval_steps');

CREATE TABLE approval_decisions (
  id            uuid NOT NULL DEFAULT gen_random_uuid() PRIMARY KEY,
  org_id        uuid NOT NULL REFERENCES organizations(id),
  request_id    uuid NOT NULL,
  step_id       uuid NOT NULL,
  decided_by    uuid NOT NULL REFERENCES users(id),
  on_behalf_of  uuid REFERENCES users(id),       -- set when acting under a delegation
  delegation_id uuid,
  decision      text NOT NULL CHECK (decision IN ('approve', 'reject')),
  comment       text CHECK (comment IS NULL OR length(comment) <= 2000),
  decided_at    timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, id),
  UNIQUE (step_id, decided_by),                  -- nobody signs the same step twice
  FOREIGN KEY (org_id, request_id) REFERENCES approval_requests (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, step_id) REFERENCES approval_steps (org_id, id) ON DELETE CASCADE,
  FOREIGN KEY (org_id, delegation_id) REFERENCES delegations (org_id, id)
);
SELECT app.enable_tenant_rls('public.approval_decisions', 'append_only');

-- Active, non-auditor members who can take part in dual control. Drives solo detection.
CREATE FUNCTION app.controlling_member_count() RETURNS integer
LANGUAGE sql STABLE AS $$
  SELECT count(*)::integer
    FROM memberships m
    JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id
   WHERE m.org_id = app.current_org()
     AND m.status = 'active'
     AND (m.expires_at IS NULL OR m.expires_at > now())
     AND EXISTS (
       SELECT 1 FROM role_permissions rp
        WHERE rp.role_id = r.id AND rp.permission IN ('*', 'approvals.decide', 'approvals.*'))
$$;
GRANT EXECUTE ON FUNCTION app.controlling_member_count() TO koshai_app, koshai_auditor;

-- Is this person one of those controlling members? Self-approval ("solo mode") is only ever
-- available to the sole controlling member — never to a preparer who happens to work in a
-- workspace that currently has one approver.
CREATE FUNCTION app.is_controlling_member(p_user uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (
    SELECT 1
      FROM memberships m
      JOIN roles r ON r.org_id = m.org_id AND r.id = m.role_id
     WHERE m.org_id = app.current_org()
       AND m.user_id = p_user
       AND m.status = 'active'
       AND (m.expires_at IS NULL OR m.expires_at > now())
       AND EXISTS (
         SELECT 1 FROM role_permissions rp
          WHERE rp.role_id = r.id AND rp.permission IN ('*', 'approvals.decide', 'approvals.*')))
$$;
GRANT EXECUTE ON FUNCTION app.is_controlling_member(uuid) TO koshai_app, koshai_auditor;
