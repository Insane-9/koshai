"""PaaS / single-command boot entrypoint.

    python -m koshai.boot

Runs idempotent migrations (bootstrapping the 3 least-privilege Postgres roles if
needed) when ``KOSHAI_AUTO_MIGRATE=true`` (or whenever ``KOSHAI_OWNER_DATABASE_URL`` /
``DATABASE_URL`` is present without an explicit ``KOSHAI_AUTO_MIGRATE=false``), then
execs uvicorn on ``$PORT`` (default 8000).
"""

from __future__ import annotations

import os
import sys

import uvicorn

from koshai.config import get_settings
from koshai.db.migrate import migrate


def main() -> None:
    settings = get_settings()
    should_migrate = settings.auto_migrate or (
        bool(settings.owner_database_url) and os.environ.get("KOSHAI_AUTO_MIGRATE", "").lower() != "false"
    )
    if should_migrate:
        if not settings.owner_database_url:
            sys.exit("KOSHAI_AUTO_MIGRATE requires KOSHAI_OWNER_DATABASE_URL or DATABASE_URL")
        ran = migrate(
            settings.owner_database_url,
            app_password=settings.resolved_role_password("koshai_app"),
            auth_password=settings.resolved_role_password("koshai_auth"),
        )
        print(f"koshai.boot: {len(ran)} migration(s) applied" if ran else "koshai.boot: database is up to date")

    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run(
        "koshai.main:create_app",
        factory=True,
        host=os.environ.get("HOST", "0.0.0.0"),  # noqa: S104 - PaaS container bind address
        port=port,
        proxy_headers=True,
        server_header=False,
        # The app logs every request itself (path only, never the query string). uvicorn's access log
        # would record full URLs, which can carry search terms such as a mistyped card number.
        access_log=False,
    )


if __name__ == "__main__":
    main()
