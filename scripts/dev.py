#!/usr/bin/env python3
"""Local development stack without Docker.

    apps/api/.venv/bin/python scripts/dev.py            # database + migrations + API on :8000
    cd apps/web && npm run dev                          # web on :3000 (separate terminal)

Starts an embedded PostgreSQL 16 (pgserver, data in .data/pg), applies migrations with the
same role separation as production, loads the regulatory corpus as the owner role, then runs
the API with auto-reload. Without
KOSHAI_SARVAM_API_KEY the AI layer runs in deterministic offline mode.
"""

from __future__ import annotations

import argparse
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
API = ROOT / "apps" / "api"
DATA = ROOT / ".data"
sys.path.insert(0, str(API))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--migrate-only", action="store_true")
    parser.add_argument("--no-reload", action="store_true")
    parser.add_argument("--data-dir", type=Path, default=DATA,
                        help="where the dev database, credentials and files live (default: .data/ in the repo)")
    parser.add_argument("--no-ai", action="store_true", help="ignore the Sarvam key, so testing costs nothing")
    parser.add_argument("--send-email", action="store_true",
                        help="really send verification codes from the Gmail account in .env (otherwise none are asked for)")
    parser.add_argument("--practice-logins", action="store_true",
                        help="use the practice Google, Microsoft and Razorpay (port 9400) instead of the real ones")
    args = parser.parse_args()

    # The project's private settings. Read here only, so the test suite can never pick up a real key.
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if args.no_ai:
        os.environ["KOSHAI_AI_PROVIDER"] = "offline"
    if not args.send_email:  # tests sign up with made-up addresses
        os.environ["KOSHAI_GMAIL_SENDER_TOKEN"] = ""

    practice = None
    if args.practice_logins:
        import subprocess

        import practice_providers

        os.environ.update(practice_providers.environment("http://localhost:9400"))
        practice = subprocess.Popen([sys.executable, str(ROOT / "scripts" / "practice_providers.py")],  # noqa: S603
                                    stdout=subprocess.DEVNULL)

    import pgserver
    import psycopg

    data = args.data_dir.resolve()
    data.mkdir(parents=True, exist_ok=True)
    server = pgserver.get_server(data / "pg", cleanup_mode="stop")
    admin = server.get_uri()
    with psycopg.connect(admin, autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_database WHERE datname = 'koshai'").fetchone():
            conn.execute("CREATE DATABASE koshai")
    owner_url = admin.replace("/postgres?", "/koshai?")
    host = owner_url.split("host=")[1]

    # Role passwords are generated once and kept in .data/ (git-ignored); never commit them.
    secrets_file = data / "dev-db-passwords"
    if secrets_file.exists():
        app_pw, auth_pw = secrets_file.read_text().split()
    else:
        app_pw, auth_pw = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
        secrets_file.write_text(f"{app_pw}\n{auth_pw}\n")
        secrets_file.chmod(0o600)

    from koshai.db.migrate import migrate

    ran = migrate(owner_url, app_password=app_pw, auth_password=auth_pw)
    print(f"database ready ({len(ran)} migration(s) applied)")

    os.environ.setdefault("KOSHAI_ENV", "dev")
    os.environ["KOSHAI_DATABASE_URL"] = f"postgresql://koshai_app:{app_pw}@/koshai?host={host}"
    os.environ["KOSHAI_AUTH_DATABASE_URL"] = f"postgresql://koshai_auth:{auth_pw}@/koshai?host={host}"
    os.environ.setdefault("KOSHAI_STORAGE_DIR", str(data / "objects"))
    os.chdir(API)

    # The regulatory corpus is written by the owner role, as a deploy step would do; the API
    # process itself never gets owner credentials. Unchanged seeds make this a no-op.
    import subprocess

    subprocess.run([sys.executable, "-m", "koshai.modules.copilot.corpus"], check=True,
                   env={**os.environ, "KOSHAI_OWNER_DATABASE_URL": owner_url})
    if args.migrate_only:
        return

    import uvicorn

    try:
        uvicorn.run("koshai.main:create_app", factory=True, host="127.0.0.1", port=args.port,
                    reload=not args.no_reload, reload_dirs=[str(API / "koshai")], access_log=False)
    finally:
        server.cleanup()
        if practice is not None:
            practice.terminate()


if __name__ == "__main__":
    main()
