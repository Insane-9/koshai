"""The time limits must hold on pooled connections, however the platform treats startup options."""

from __future__ import annotations


async def test_pools_set_the_time_limits(db, settings) -> None:
    for plane in (db.system, db.auth):
        async with plane() as tx:
            row = await (
                await tx.conn.execute(
                    "SELECT current_setting('statement_timeout')::interval = make_interval(secs => %s) AS statement,"
                    "       current_setting('idle_in_transaction_session_timeout')::interval = '60 s' AS idle",
                    (settings.db_statement_timeout_ms / 1000,),
                )
            ).fetchone()
        assert row == {"statement": True, "idle": True}
