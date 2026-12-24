-- =============================================================================
-- 0230 · What the deployment has spent on its AI key
-- -----------------------------------------------------------------------------
-- One Sarvam key serves the whole deployment and Sarvam has no balance endpoint,
-- so the running cost is counted here. Totals only: no workspace, user or content.
-- The API role cannot touch the table, only add to it and read the totals.
-- =============================================================================

CREATE TABLE ai_spend (
  day        date NOT NULL,
  capability text NOT NULL CHECK (length(capability) <= 40),
  model      text NOT NULL CHECK (length(model) <= 80),
  calls      bigint NOT NULL DEFAULT 0,
  cost_micro bigint NOT NULL DEFAULT 0 CHECK (cost_micro >= 0),   -- millionths of a rupee
  PRIMARY KEY (day, capability, model)
);
REVOKE ALL ON ai_spend FROM PUBLIC;

CREATE FUNCTION app.ai_spend_total() RETURNS bigint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT coalesce(sum(cost_micro), 0)::bigint FROM ai_spend
$$;

CREATE FUNCTION app.ai_spend_add(p_capability text, p_model text, p_cost_micro bigint) RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
BEGIN
  INSERT INTO ai_spend (day, capability, model, calls, cost_micro)
  VALUES ((now() AT TIME ZONE 'Asia/Kolkata')::date, left(p_capability, 40), left(p_model, 80), 1, greatest(p_cost_micro, 0))
  ON CONFLICT (day, capability, model) DO UPDATE
    SET calls = ai_spend.calls + 1, cost_micro = ai_spend.cost_micro + excluded.cost_micro;
  RETURN app.ai_spend_total();
END $$;

CREATE FUNCTION app.ai_spend_by_capability() RETURNS TABLE (capability text, calls bigint, cost_micro bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT s.capability, sum(s.calls)::bigint, sum(s.cost_micro)::bigint FROM ai_spend s GROUP BY 1 ORDER BY 3 DESC
$$;

REVOKE ALL ON FUNCTION app.ai_spend_total(), app.ai_spend_add(text, text, bigint), app.ai_spend_by_capability() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.ai_spend_total(), app.ai_spend_add(text, text, bigint), app.ai_spend_by_capability() TO koshai_app, koshai_auditor;
