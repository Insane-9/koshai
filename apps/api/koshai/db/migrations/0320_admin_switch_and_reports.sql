-- =============================================================================
-- 0320 · The Sarvam on/off switch, and problems people report
-- -----------------------------------------------------------------------------
-- Both belong to whoever runs the server, not to a workspace. The app role has no
-- rights on the tables: it can only call the functions below, and the API lets only
-- an operator (KOSHAI_OPERATOR_EMAILS) read reports or use the switch.
-- =============================================================================

CREATE TABLE ai_switch (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  is_off    boolean NOT NULL,
  set_at    timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON ai_switch FROM PUBLIC;

CREATE FUNCTION app.ai_switch_off() RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT coalesce((SELECT is_off FROM ai_switch), false)
$$;
CREATE FUNCTION app.ai_switch_set(p_off boolean) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  INSERT INTO ai_switch (is_off) VALUES (p_off) ON CONFLICT (singleton) DO UPDATE SET is_off = excluded.is_off, set_at = now()
$$;

CREATE TABLE problem_reports (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  source       text NOT NULL CHECK (source IN ('error', 'mira', 'page', 'other', 'server')),
  shown        text NOT NULL CHECK (length(shown) BETWEEN 1 AND 2000),   -- the message that was on the screen
  said         text CHECK (length(said) <= 1000),                        -- what the person had typed or spoken to Mira
  note         text CHECK (length(note) <= 1000),                        -- what they add in their own words
  page         text CHECK (length(page) <= 200),
  code         text CHECK (length(code) <= 80),
  request_id   text CHECK (length(request_id) <= 64),
  browser      text CHECK (length(browser) <= 300),
  reporter     uuid REFERENCES users(id) ON DELETE SET NULL,
  workspace    uuid REFERENCES organizations(id) ON DELETE SET NULL,
  status       text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'fixed')),
  created_at   timestamptz NOT NULL DEFAULT now(),
  closed_at    timestamptz,
  CHECK ((status = 'fixed') = (closed_at IS NOT NULL))
);
CREATE INDEX problem_reports_newest ON problem_reports (status, id DESC);
REVOKE ALL ON problem_reports FROM PUBLIC;

CREATE FUNCTION app.problem_report_add(p_source text, p_shown text, p_said text, p_note text, p_page text, p_code text,
                                       p_request_id text, p_browser text, p_reporter uuid, p_workspace uuid) RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  INSERT INTO problem_reports (source, shown, said, note, page, code, request_id, browser, reporter, workspace)
  VALUES (p_source, p_shown, p_said, p_note, p_page, p_code, p_request_id, p_browser, p_reporter, p_workspace) RETURNING id
$$;

CREATE FUNCTION app.problem_report_list(p_status text, p_before bigint, p_limit integer)
RETURNS TABLE (id bigint, source text, shown text, said text, note text, page text, code text, request_id text, browser text,
               reporter_name text, reporter_email text, workspace_name text, status text, created_at timestamptz, closed_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT r.id, r.source, r.shown, r.said, r.note, r.page, r.code, r.request_id, r.browser, u.full_name::text, u.email::text, o.name::text,
         r.status, r.created_at, r.closed_at
  FROM problem_reports r LEFT JOIN users u ON u.id = r.reporter LEFT JOIN organizations o ON o.id = r.workspace
  WHERE r.status = p_status AND (p_before IS NULL OR r.id < p_before) ORDER BY r.id DESC LIMIT least(p_limit, 100)
$$;

CREATE FUNCTION app.problem_report_count() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$ SELECT count(*) FROM problem_reports WHERE status = 'open' $$;

CREATE FUNCTION app.problem_report_set(p_id bigint, p_status text) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  WITH done AS (UPDATE problem_reports SET status = p_status, closed_at = CASE WHEN p_status = 'fixed' THEN now() END WHERE id = p_id RETURNING 1)
  SELECT EXISTS (SELECT 1 FROM done)
$$;

DO $$
DECLARE f text;
BEGIN
  FOREACH f IN ARRAY ARRAY['app.ai_switch_off()', 'app.ai_switch_set(boolean)', 'app.problem_report_count()', 'app.problem_report_set(bigint, text)',
      'app.problem_report_list(text, bigint, integer)', 'app.problem_report_add(text, text, text, text, text, text, text, text, uuid, uuid)'] LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f);
    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO koshai_app', f);
  END LOOP;
END $$;
