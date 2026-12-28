-- =============================================================================
-- 0360 · A demo's credits are set when a visitor opens it
-- -----------------------------------------------------------------------------
-- Sample businesses are made ahead of time (0350) and carried the amount of that
-- moment, so a change by the operator missed the ones already waiting.
-- =============================================================================

CREATE OR REPLACE FUNCTION app.demo_take() RETURNS uuid
LANGUAGE sql SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  WITH taken AS (
    UPDATE demo_businesses SET taken_at = now() WHERE org_id = (
      SELECT d.org_id FROM demo_businesses d
      WHERE d.taken_at IS NULL AND NOT d.closed AND (d.made_at AT TIME ZONE 'Asia/Kolkata')::date >= app.ai_today() - 1
      ORDER BY d.made_at DESC LIMIT 1 FOR UPDATE SKIP LOCKED) RETURNING user_id),
  given AS (
    UPDATE ai_credits c SET granted_micro = w.demo_micro FROM taken t, ai_welcome w WHERE c.user_id = t.user_id RETURNING c.user_id)
  SELECT user_id FROM given
$$;
