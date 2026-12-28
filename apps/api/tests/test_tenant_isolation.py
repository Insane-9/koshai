"""Gate 4 — multi-tenant isolation. Two competing companies share one database; neither may
see, reference or influence the other, through the API or through raw SQL as the app role."""

from __future__ import annotations

import uuid
from datetime import date

import psycopg
import pytest

from tests.helpers import cr, dr

pytestmark = pytest.mark.security
TODAY = date.today().isoformat()


async def test_schema_lint_every_tenant_table_is_rls_forced_and_app_role_is_powerless(world):
    """A new table with org_id that forgets app.enable_tenant_rls() fails the build here."""
    rows = world.sql(
        "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity, "
        "       (SELECT count(*) FROM pg_policy p WHERE p.polrelid = c.oid) "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id' AND NOT a.attisdropped "
        "WHERE n.nspname = 'public' AND c.relkind = 'r'")
    exempt = {"sessions", "api_keys", "invitations", "demo_businesses"}  # identity plane: no grants to koshai_app at all
    bad = [r[0] for r in rows if r[0] not in exempt and not (r[1] and r[2] and r[3] >= 1)]
    assert not bad, f"tenant tables without forced RLS + policy: {bad}"
    for table in exempt:
        assert world.sql("SELECT has_table_privilege('koshai_app', %s, 'SELECT')", (f"public.{table}",))[0][0] is False

    flags = world.sql("SELECT rolname, rolbypassrls, rolsuper FROM pg_roles WHERE rolname LIKE 'koshai_%%'")
    assert flags and all(not bypass and not superuser for _, bypass, superuser in flags)
    for table in ("user_secrets", "recovery_codes", "sessions", "auth_challenges", "api_keys", "login_events"):
        assert world.sql("SELECT has_table_privilege('koshai_app', %s, 'SELECT')", (f"public.{table}",))[0][0] is False
    for table in ("journal_entries", "ledger_lines", "accounts", "audit_log"):
        assert world.sql("SELECT has_table_privilege('koshai_auth', %s, 'SELECT')", (f"public.{table}",))[0][0] is False
        for verb in ("INSERT", "UPDATE", "DELETE"):
            assert world.sql("SELECT has_table_privilege('koshai_auditor', %s, %s)", (f"public.{table}", verb))[0][0] is False


async def test_no_tenant_context_means_no_rows(world):
    founder = await world.founder()
    await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    async with world.container.db.system() as tx:
        for table in ("accounts", "journal_entries", "ledger_lines", "audit_log", "entities", "memberships",
                      "organizations", "approval_requests", "events", "jobs"):
            assert await tx.fetch_val(f"SELECT count(*) FROM {table}") == 0, table


async def test_cross_tenant_reads_writes_and_references_fail(world):
    a = await world.founder("Alpha Pvt Ltd")
    b = await world.founder("Bravo LLP")
    posted = await a.journal([dr("rent_expense", 100), cr("bank_primary", 100)], narration="alpha secret")
    a_entry = posted["posted_entry_id"]
    a_accounts = {x["system_key"]: x["id"] for x in (await a.ok("get", "/ledger/accounts"))["items"]}

    # API: B asks for A's objects by id.
    assert (await b.get(f"/ledger/journals/{a_entry}")).status_code == 404
    assert (await b.get(f"/reports/general-ledger?account_id={a_accounts['bank_primary']}&date_from={TODAY}&date_to={TODAY}")).status_code == 404
    assert (await b.post(f"/ledger/journals/{a_entry}/reverse", {"on": TODAY, "reason": "not mine"})).status_code == 404
    r = await b.post("/ledger/journals", {"entry_date": TODAY, "narration": "x", "lines": [
        {"account": a_accounts["rent_expense"], "debit_minor": 100}, {"account": "bank_primary", "credit_minor": 100}]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "unknown_account"
    assert (await b.ok("get", "/ledger/journals"))["total"] == 0

    # Raw SQL as the app role, pinned to B: A's rows do not exist, and cannot be written or referenced.
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        assert await tx.fetch_val("SELECT count(*) FROM journal_entries WHERE id = %(i)s", {"i": a_entry}) == 0
        assert await tx.fetch_val("SELECT count(*) FROM accounts WHERE org_id = %(o)s", {"o": a.org_id}) == 0
        assert await tx.execute("UPDATE accounts SET name = 'pwned' WHERE org_id = %(o)s", {"o": a.org_id}) == 0
        assert await tx.execute("DELETE FROM org_nodes WHERE org_id = %(o)s", {"o": a.org_id}) == 0
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:  # RLS WITH CHECK: cannot plant rows in another tenant
            await tx.execute("INSERT INTO accounts (org_id, code, name, type, subtype) VALUES (%(o)s, '9999', 'x', 'asset', 'cash')",
                             {"o": a.org_id})
    assert exc.value.sqlstate == "42501"
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        entity_b = await tx.fetch_val("SELECT id FROM entities LIMIT 1")
        with pytest.raises(psycopg.Error) as exc:  # kernel refuses foreign accounts even with a valid entity
            await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": psycopg.types.json.Jsonb({
                "entity_id": str(entity_b), "entry_date": TODAY, "narration": "x-tenant",
                "lines": [{"account_id": a_accounts["rent_expense"], "debit_minor": 1},
                          {"account_id": a_accounts["bank_primary"], "credit_minor": 1}]})})
    assert exc.value.sqlstate == "KX013"
    assert (await a.ok("get", "/ledger/verify"))["ok"] and (await a.ok("get", "/ledger/journals"))["total"] == 1


async def test_the_app_cannot_switch_tenant_mid_transaction_to_escape(world):
    a = await world.founder("Alpha")
    b = await world.founder("Bravo")
    await a.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    # Even if injected SQL flips the GUC, it only ever *becomes* another tenant it already knows the id of;
    # it cannot widen to "all". The audit trail is per tenant, and identity tables stay unreachable.
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        await tx.execute("SELECT set_config('app.current_org_id', '', true)")
        assert await tx.fetch_val("SELECT count(*) FROM journal_entries") == 0
        with pytest.raises(psycopg.Error):
            await tx.fetch_all("SELECT * FROM user_secrets")


async def test_thousand_guessed_ids_leak_nothing(world):
    a = await world.founder("Alpha")
    b = await world.founder("Bravo")
    await a.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    ids = [r[0] for r in world.sql("SELECT id FROM accounts WHERE org_id = %s", (a.org_id,))]
    ids += [r[0] for r in world.sql("SELECT id FROM journal_entries WHERE org_id = %s", (a.org_id,))]
    ids += [uuid.uuid4() for _ in range(1000 - len(ids))]
    async with world.container.db.tenant(b.org_id, b.user_id) as tx:
        for table in ("accounts", "journal_entries", "ledger_lines", "entities", "audit_log"):
            column = "entry_id" if table == "ledger_lines" else "id"
            hits = await tx.fetch_val(
                f"SELECT count(*) FROM {table} WHERE {column}::text = ANY (%(ids)s)",
                {"ids": [str(i) for i in ids]})
            assert hits == 0, table


async def test_auditor_is_read_only_at_the_database_not_just_the_api(world):
    founder = await world.founder()
    await founder.journal([dr("rent_expense", 100), cr("bank_primary", 100)])
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    assert (await auditor.ok("get", "/ledger/journals"))["total"] == 1
    assert (await auditor.ok("get", f"/reports/trial-balance?as_of={TODAY}"))["checks"]["balanced"]
    r = await auditor.post("/ledger/journals", {"entry_date": TODAY, "narration": "auditor write",
                                                "lines": [dr("rent_expense", 1), cr("bank_primary", 1)]})
    assert r.status_code == 403
    # Bypass the API: an auditor-role transaction cannot write anything, anywhere.
    async with world.container.db.tenant(founder.org_id, auditor.user_id, db_role="auditor") as tx:
        assert await tx.fetch_val("SELECT count(*) FROM journal_entries") == 1
        for statement in ("UPDATE accounts SET name = 'x'", "INSERT INTO dimension_values (org_id, kind, code, name) "
                          "VALUES (app.current_org(), 'project', 'A1', 'x')", "DELETE FROM org_nodes",
                          "SELECT app.post_journal('{}'::jsonb)", "SELECT app.set_org_status('frozen', 'x')"):
            await tx.execute("SAVEPOINT s")
            with pytest.raises(psycopg.Error) as exc:
                await tx.execute(statement)
            assert exc.value.sqlstate == "42501", statement
            await tx.execute("ROLLBACK TO SAVEPOINT s")


async def test_expired_auditor_access_stops_working(world):
    founder = await world.founder()
    auditor = await world.member(founder, "auditor", "Anita Auditor")
    assert (await auditor.get("/ledger/accounts")).status_code == 200
    world.sql("UPDATE memberships SET expires_at = now() - interval '1 minute' WHERE user_id = %s", (auditor.user_id,))
    r = await auditor.get("/ledger/accounts")
    assert r.status_code == 403 and r.json()["error"]["code"] == "no_workspace"


async def test_frozen_workspace_is_read_only(world):
    founder = await world.founder()
    world.sql("UPDATE organizations SET status = 'frozen', frozen_reason = 'incident' WHERE id = %s", (founder.org_id,))
    assert (await founder.get("/ledger/accounts")).status_code == 200
    r = await founder.post("/ledger/journals", {"entry_date": TODAY, "narration": "x",
                                                "lines": [dr("rent_expense", 1), cr("bank_primary", 1)]})
    assert r.status_code == 423
    entity = world.sql("SELECT id FROM entities WHERE org_id = %s", (founder.org_id,))[0][0]
    async with world.container.db.tenant(founder.org_id, founder.user_id) as tx:
        with pytest.raises(psycopg.Error) as exc:
            await tx.fetch_val("SELECT app.post_journal(%(p)s)", {"p": psycopg.types.json.Jsonb(
                {"entity_id": str(entity), "entry_date": TODAY, "narration": "x", "lines": []})})
    assert exc.value.sqlstate == "KX003"
