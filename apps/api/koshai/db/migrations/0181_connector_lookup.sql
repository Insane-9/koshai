-- Narrow SECURITY DEFINER lookup so inbound webhooks can resolve tenant org_id
-- before entering the tenant-pinned transaction (koshai_app is subject to forced RLS).

CREATE POLICY connectors_system_lookup ON public.connectors
  FOR SELECT TO koshai_owner USING (true);

CREATE OR REPLACE FUNCTION app.connector_org(p_connector_id uuid)
RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, app, pg_temp AS $$
  SELECT org_id FROM public.connectors WHERE id = p_connector_id;
$$;

REVOKE ALL ON FUNCTION app.connector_org(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app.connector_org(uuid) TO koshai_app;
