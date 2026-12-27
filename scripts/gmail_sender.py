"""Get the permission that lets KoshAI send verification codes from a Gmail account (docs/EMAIL.md).

    apps/api/.venv/bin/python scripts/gmail_sender.py you@gmail.com

Opens Google's own page in your browser. The permission can send mail and nothing else: it cannot
read the mailbox. It is written to .env and never printed. Nothing else may be using port 3000.
"""

from __future__ import annotations

import base64
import hashlib
import secrets
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "apps" / "api"))
from koshai.config import Settings  # noqa: E402
from koshai.core.account_mail import SEND_SCOPE  # noqa: E402

ENV = ROOT / ".env"
REDIRECT = "http://localhost:3000/connect/callback"


def main() -> int:
    if len(sys.argv) != 2 or "@" not in sys.argv[1]:
        print(__doc__)
        return 2
    sender = sys.argv[1].strip()
    s = Settings(_env_file=str(ENV))
    if not (s.google_client_id and s.google_client_secret):
        print(f"KOSHAI_GOOGLE_CLIENT_ID and KOSHAI_GOOGLE_CLIENT_SECRET are not in {ENV}. See docs/CONNECT.md, Google.")
        return 1
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    answer: dict[str, str] = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path != "/connect/callback":
                self.send_error(404)
                return
            answer.update({k: v[0] for k, v in parse_qs(url.query).items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Done. You can close this page.")

        def log_message(self, *args: object) -> None:  # the address carries a one-time code
            pass

    server = HTTPServer(("127.0.0.1", 3000), Callback)
    address = f"{s.google_auth_url}/o/oauth2/v2/auth?" + urlencode({
        "client_id": s.google_client_id, "response_type": "code", "redirect_uri": REDIRECT, "scope": SEND_SCOPE,
        "state": state, "access_type": "offline", "prompt": "consent", "login_hint": sender,
        "code_challenge": challenge, "code_challenge_method": "S256"})
    print("Sign in on the page that opens, as", sender, "\nIf nothing opens, open this yourself:\n", address)
    webbrowser.open(address)
    while "state" not in answer and "error" not in answer:
        server.handle_request()
    server.server_close()
    if answer.get("state") != state or "code" not in answer:
        print("Google did not give the permission:", answer.get("error", "the answer did not match"))
        return 1
    reply = httpx.post(f"{s.google_token_url}/token", timeout=20, data={
        "client_id": s.google_client_id, "client_secret": s.google_client_secret.get_secret_value(), "code": answer["code"],
        "code_verifier": verifier, "grant_type": "authorization_code", "redirect_uri": REDIRECT})
    body = reply.json() if reply.status_code == 200 else {}
    if not body.get("refresh_token") or SEND_SCOPE not in str(body.get("scope")):
        print("Google did not give the permission to send. Try again, and tick the box if it shows one.")
        return 1
    keep = [line for line in ENV.read_text().splitlines() if not line.startswith("KOSHAI_GMAIL_SENDER")]
    ENV.write_text("\n".join([*keep, f"KOSHAI_GMAIL_SENDER={sender}", f"KOSHAI_GMAIL_SENDER_TOKEN={body['refresh_token']}"]) + "\n")
    print(f"Saved in {ENV}. Restart the API. For the live site, add the same two values on Render.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
