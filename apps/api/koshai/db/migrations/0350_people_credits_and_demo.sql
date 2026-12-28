-- =============================================================================
-- 0350 · AI credits for each person, and sample businesses anyone can open
-- -----------------------------------------------------------------------------
-- One Sarvam key serves the whole server. Each person gets a share of it: one
-- credit is one rupee of our estimate (0230). New accounts and demo visitors start
-- with the amounts in ai_welcome; the operator can add more. Totals only, never
-- what was asked. The app role cannot touch the tables, only call the functions.
--
-- A demo is an ordinary workspace with an ordinary user, both marked is_demo. It is
-- made ahead of time, given to one visitor, and closed after a day. Recurring jobs
-- skip it, so many demos cost nothing while nobody looks at them.
-- =============================================================================

ALTER TABLE users ADD COLUMN is_demo boolean NOT NULL DEFAULT false;
ALTER TABLE organizations ADD COLUMN is_demo boolean NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION app.list_active_org_ids() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT o.id FROM organizations o WHERE o.status = 'active' AND NOT o.is_demo
$$;

CREATE TABLE ai_welcome (
  singleton      boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  account_micro  bigint NOT NULL CHECK (account_micro >= 0),
  demo_micro     bigint NOT NULL CHECK (demo_micro >= 0),
  demo_day_micro bigint NOT NULL CHECK (demo_day_micro >= 0)      -- all demo visitors together, in one day
);
INSERT INTO ai_welcome (account_micro, demo_micro, demo_day_micro) VALUES (10000000, 50000000, 150000000);

CREATE TABLE ai_credits (
  user_id       uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
  is_demo       boolean NOT NULL DEFAULT false,
  granted_micro bigint NOT NULL CHECK (granted_micro >= 0),
  used_micro    bigint NOT NULL DEFAULT 0 CHECK (used_micro >= 0),
  asked_at      timestamptz,                                      -- set while a request for more is waiting
  created_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ai_credits_waiting ON ai_credits (asked_at) WHERE asked_at IS NOT NULL;

CREATE TABLE ai_person_spend (
  user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  day        date NOT NULL,
  capability text NOT NULL CHECK (length(capability) <= 40),
  is_demo    boolean NOT NULL,
  calls      bigint NOT NULL DEFAULT 0,
  cost_micro bigint NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, day, capability)
);
CREATE INDEX ai_person_spend_demo ON ai_person_spend (day) WHERE is_demo;

CREATE TABLE demo_businesses (
  org_id   uuid PRIMARY KEY REFERENCES organizations(id),
  user_id  uuid NOT NULL REFERENCES users(id),
  made_at  timestamptz NOT NULL DEFAULT now(),
  taken_at timestamptz,
  closed   boolean NOT NULL DEFAULT false
);
CREATE INDEX demo_businesses_open ON demo_businesses (made_at) WHERE NOT closed;

REVOKE ALL ON ai_welcome, ai_credits, ai_person_spend, demo_businesses FROM PUBLIC;

-- Everyone who can sign in has a row, made with the account.
CREATE FUNCTION app.give_welcome_credits() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  INSERT INTO ai_credits (user_id, is_demo, granted_micro)
  SELECT NEW.id, NEW.is_demo, CASE WHEN NEW.is_demo THEN w.demo_micro ELSE w.account_micro END FROM ai_welcome w
  ON CONFLICT DO NOTHING;
  RETURN NULL;
END $$;
REVOKE ALL ON FUNCTION app.give_welcome_credits() FROM PUBLIC;
CREATE TRIGGER users_welcome_credits AFTER INSERT ON users FOR EACH ROW EXECUTE FUNCTION app.give_welcome_credits();
INSERT INTO ai_credits (user_id, granted_micro) SELECT u.id, w.account_micro FROM users u, ai_welcome w;

CREATE FUNCTION app.ai_today() RETURNS date LANGUAGE sql STABLE AS $$ SELECT (now() AT TIME ZONE 'Asia/Kolkata')::date $$;

-- What a person may still use. Demo visitors also share a daily amount.
CREATE FUNCTION app.ai_credit_left(p_user uuid) RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT greatest(0, CASE WHEN NOT c.is_demo THEN c.granted_micro - c.used_micro
    ELSE least(c.granted_micro - c.used_micro, w.demo_day_micro - (SELECT coalesce(sum(s.cost_micro), 0) FROM ai_person_spend s
                                                                    WHERE s.is_demo AND s.day = app.ai_today())) END)::bigint
  FROM ai_credits c, ai_welcome w WHERE c.user_id = p_user
$$;

CREATE FUNCTION app.ai_credit_spend(p_user uuid, p_capability text, p_cost_micro bigint) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE v_demo boolean;
BEGIN
  UPDATE ai_credits SET used_micro = used_micro + greatest(p_cost_micro, 0) WHERE user_id = p_user RETURNING is_demo INTO v_demo;
  IF v_demo IS NULL THEN RETURN 0; END IF;
  INSERT INTO ai_person_spend (user_id, day, capability, is_demo, calls, cost_micro)
  VALUES (p_user, app.ai_today(), left(p_capability, 40), v_demo, 1, greatest(p_cost_micro, 0))
  ON CONFLICT (user_id, day, capability) DO UPDATE
    SET calls = ai_person_spend.calls + 1, cost_micro = ai_person_spend.cost_micro + excluded.cost_micro;
  RETURN app.ai_credit_left(p_user);
END $$;

CREATE FUNCTION app.ai_credit_payer(p_user uuid) RETURNS TABLE (email text, left_micro bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT u.email::text, app.ai_credit_left(u.id) FROM users u WHERE u.id = p_user
$$;

CREATE FUNCTION app.ai_credit_mine(p_user uuid) RETURNS TABLE (granted_micro bigint, used_micro bigint, left_micro bigint, asked_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT c.granted_micro, c.used_micro, app.ai_credit_left(c.user_id), c.asked_at FROM ai_credits c WHERE c.user_id = p_user
$$;

CREATE FUNCTION app.ai_credit_uses(p_user uuid) RETURNS TABLE (capability text, calls bigint, cost_micro bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT s.capability, sum(s.calls)::bigint, sum(s.cost_micro)::bigint FROM ai_person_spend s WHERE s.user_id = p_user GROUP BY 1 ORDER BY 3 DESC
$$;

-- True when this is a new request, so that one person cannot send many emails.
CREATE FUNCTION app.ai_credit_ask(p_user uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  WITH asked AS (UPDATE ai_credits SET asked_at = now() WHERE user_id = p_user AND asked_at IS NULL RETURNING 1) SELECT EXISTS (SELECT 1 FROM asked)
$$;

CREATE FUNCTION app.ai_credit_waiting() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$ SELECT count(*) FROM ai_credits WHERE asked_at IS NOT NULL $$;

-- For the operator's list. p_show: 'waiting', 'accounts' or 'demos'.
CREATE FUNCTION app.ai_credit_people(p_show text, p_find text, p_offset integer, p_limit integer)
RETURNS TABLE (id uuid, full_name text, email text, is_demo boolean, joined_at timestamptz, last_seen_at timestamptz, workspace_name text,
               granted_micro bigint, used_micro bigint, left_micro bigint, asked_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT u.id, u.full_name::text, u.email::text, c.is_demo, u.created_at, s.last_seen_at, o.name::text,
         c.granted_micro, c.used_micro, greatest(0, c.granted_micro - c.used_micro), c.asked_at
  FROM ai_credits c JOIN users u ON u.id = c.user_id
  LEFT JOIN LATERAL (SELECT x.last_seen_at, x.org_id FROM sessions x WHERE x.user_id = u.id ORDER BY x.last_seen_at DESC LIMIT 1) s ON true
  LEFT JOIN organizations o ON o.id = s.org_id
  WHERE CASE p_show WHEN 'waiting' THEN c.asked_at IS NOT NULL WHEN 'demos' THEN c.is_demo AND s.last_seen_at IS NOT NULL ELSE NOT c.is_demo END
    AND (p_find = '' OR strpos(lower(u.full_name), lower(p_find)) > 0 OR strpos(lower(u.email), lower(p_find)) > 0)
  ORDER BY CASE WHEN p_show = 'waiting' THEN c.asked_at END, s.last_seen_at DESC NULLS LAST, u.created_at DESC, u.id
  OFFSET greatest(p_offset, 0) LIMIT least(p_limit, 101)
$$;

-- The operator's answer: add to what is left, or set it. Either way the request is settled.
CREATE FUNCTION app.ai_credit_give(p_user uuid, p_add_micro bigint, p_left_micro bigint)
RETURNS TABLE (full_name text, email text, is_demo boolean, left_micro bigint)
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  WITH done AS (
    UPDATE ai_credits c SET asked_at = NULL, granted_micro = CASE WHEN p_left_micro IS NOT NULL THEN c.used_micro + p_left_micro
      ELSE greatest(c.granted_micro, c.used_micro) + coalesce(p_add_micro, 0) END
    WHERE c.user_id = p_user RETURNING c.user_id, c.is_demo, c.granted_micro - c.used_micro AS remaining)
  SELECT u.full_name::text, u.email::text, d.is_demo, d.remaining FROM done d JOIN users u ON u.id = d.user_id
$$;

CREATE FUNCTION app.ai_welcome_get() RETURNS TABLE (account_micro bigint, demo_micro bigint, demo_day_micro bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$ SELECT w.account_micro, w.demo_micro, w.demo_day_micro FROM ai_welcome w $$;
CREATE FUNCTION app.ai_welcome_set(p_account bigint, p_demo bigint, p_demo_day bigint) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  UPDATE ai_welcome SET account_micro = p_account, demo_micro = p_demo, demo_day_micro = p_demo_day
$$;

-- --- Demo businesses. Called by the sign-in role only. ----------------------------------------

-- Marks a workspace that has just been made, and still has no other member, as a demo.
CREATE FUNCTION app.demo_mark(p_org uuid, p_user uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM users u WHERE u.id = p_user AND u.is_demo) THEN
    RAISE EXCEPTION 'not a demo user' USING ERRCODE = 'KX002';
  END IF;
  PERFORM set_config('app.current_org_id', p_org::text, true);
  UPDATE organizations SET is_demo = true WHERE id = p_org;
END $$;

CREATE FUNCTION app.demo_ready(p_org uuid, p_user uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$ INSERT INTO demo_businesses (org_id, user_id) VALUES (p_org, p_user) $$;

CREATE FUNCTION app.demo_ready_count() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT count(*) FROM demo_businesses d WHERE d.taken_at IS NULL AND NOT d.closed AND (d.made_at AT TIME ZONE 'Asia/Kolkata')::date >= app.ai_today() - 1
$$;

CREATE FUNCTION app.demo_take() RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  UPDATE demo_businesses SET taken_at = now() WHERE org_id = (
    SELECT d.org_id FROM demo_businesses d
    WHERE d.taken_at IS NULL AND NOT d.closed AND (d.made_at AT TIME ZONE 'Asia/Kolkata')::date >= app.ai_today() - 1
    ORDER BY d.made_at DESC LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING user_id
$$;

-- Its dates grow old and nobody can come back to it, so a demo is closed after a day.
CREATE FUNCTION app.demo_close_old() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
DECLARE r record; n integer := 0;
BEGIN
  FOR r IN SELECT d.org_id, d.user_id FROM demo_businesses d WHERE NOT d.closed AND (d.taken_at < now() - interval '1 day'
             OR (d.taken_at IS NULL AND (d.made_at AT TIME ZONE 'Asia/Kolkata')::date < app.ai_today() - 1)) LIMIT 20 FOR UPDATE SKIP LOCKED LOOP
    PERFORM set_config('app.current_org_id', r.org_id::text, true);
    UPDATE organizations SET status = 'offboarded' WHERE id = r.org_id AND is_demo;
    UPDATE sessions SET revoked_at = now(), revoked_reason = 'demo_over' WHERE user_id = r.user_id AND revoked_at IS NULL;
    UPDATE ai_credits SET asked_at = NULL WHERE user_id = r.user_id;
    UPDATE demo_businesses SET closed = true WHERE org_id = r.org_id;
    n := n + 1;
  END LOOP;
  RETURN n;
END $$;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['app.ai_today()', 'app.ai_credit_left(uuid)', 'app.ai_credit_spend(uuid, text, bigint)', 'app.ai_credit_payer(uuid)',
      'app.ai_credit_mine(uuid)', 'app.ai_credit_uses(uuid)', 'app.ai_credit_ask(uuid)', 'app.ai_credit_waiting()',
      'app.ai_credit_people(text, text, integer, integer)', 'app.ai_credit_give(uuid, bigint, bigint)', 'app.ai_welcome_get()',
      'app.ai_welcome_set(bigint, bigint, bigint)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO koshai_app', f);
  END LOOP;
  GRANT EXECUTE ON FUNCTION app.ai_credit_left(uuid), app.ai_credit_waiting() TO koshai_auth;
  FOREACH f IN ARRAY ARRAY['app.demo_mark(uuid, uuid)', 'app.demo_ready(uuid, uuid)', 'app.demo_ready_count()', 'app.demo_take()', 'app.demo_close_old()'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO koshai_auth', f);
  END LOOP;
END $$;
