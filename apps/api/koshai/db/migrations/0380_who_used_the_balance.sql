-- =============================================================================
-- 0380 · Whose use came off the Sarvam balance
-- -----------------------------------------------------------------------------
-- Every call is taken off the person's credits (0350) and off the one balance
-- everyone shares (0230). This gives the shares of both, so the operator can see
-- that demo visitors and other accounts are in it. Totals only: no names.
-- =============================================================================

CREATE FUNCTION app.ai_spend_by_who() RETURNS TABLE (demo_micro bigint, account_micro bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT coalesce(sum(cost_micro) FILTER (WHERE is_demo), 0)::bigint, coalesce(sum(cost_micro) FILTER (WHERE NOT is_demo), 0)::bigint FROM ai_person_spend
$$;
REVOKE ALL ON FUNCTION app.ai_spend_by_who() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.ai_spend_by_who() TO koshai_app;
