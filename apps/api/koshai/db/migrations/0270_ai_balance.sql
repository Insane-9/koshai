-- =============================================================================
-- 0270 · The Sarvam balance and stopping point, as set in the app
-- -----------------------------------------------------------------------------
-- Sarvam has no balance endpoint. After a top-up someone types the balance in the
-- app; what is counted from that moment is taken off it. One row per deployment.
-- key_mark says which key it was for (a short hash), so a new key starts clean.
-- The stopping point is a share of the credits and stays when the key changes.
-- =============================================================================

CREATE TABLE ai_balance (
  singleton     boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  key_mark      text NOT NULL CHECK (length(key_mark) <= 32),
  balance_micro bigint NOT NULL CHECK (balance_micro >= 0),
  counted_micro bigint NOT NULL,                              -- app.ai_spend_total() when it was typed
  set_at        timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON ai_balance FROM PUBLIC;

CREATE FUNCTION app.ai_balance_get(p_key_mark text) RETURNS TABLE (balance_micro bigint, counted_micro bigint, set_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT b.balance_micro, b.counted_micro, b.set_at FROM ai_balance b WHERE b.key_mark = p_key_mark
$$;

CREATE FUNCTION app.ai_balance_set(p_key_mark text, p_balance_micro bigint) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  INSERT INTO ai_balance (key_mark, balance_micro, counted_micro) VALUES (p_key_mark, p_balance_micro, app.ai_spend_total())
  ON CONFLICT (singleton) DO UPDATE SET key_mark = excluded.key_mark, balance_micro = excluded.balance_micro,
    counted_micro = excluded.counted_micro, set_at = now()
$$;

REVOKE ALL ON FUNCTION app.ai_balance_get(text), app.ai_balance_set(text, bigint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.ai_balance_get(text), app.ai_balance_set(text, bigint) TO koshai_app, koshai_auditor;
REVOKE EXECUTE ON FUNCTION app.ai_balance_set(text, bigint) FROM koshai_auditor;

CREATE TABLE ai_limit (
  singleton    boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  stop_percent smallint NOT NULL CHECK (stop_percent BETWEEN 1 AND 100),
  set_at       timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON ai_limit FROM PUBLIC;

CREATE FUNCTION app.ai_limit_get() RETURNS smallint
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT stop_percent FROM ai_limit
$$;

CREATE FUNCTION app.ai_limit_set(p_stop_percent smallint) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  INSERT INTO ai_limit (stop_percent) VALUES (p_stop_percent)
  ON CONFLICT (singleton) DO UPDATE SET stop_percent = excluded.stop_percent, set_at = now()
$$;

REVOKE ALL ON FUNCTION app.ai_limit_get(), app.ai_limit_set(smallint) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.ai_limit_get(), app.ai_limit_set(smallint) TO koshai_app;
