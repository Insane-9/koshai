# Verification codes and password links by email

With this set up, an account opens only after its email is verified with a six-digit code, and
"Forgot password" sends a real link. Without it, KoshAI asks for no code and cannot send a reset link.

The emails go out through the **Gmail API**, from a Gmail account you choose. That works on free
servers such as Render's, which block the ports ordinary mail (SMTP) uses. It costs nothing.
Google limits how many emails a personal Gmail account may send in a day.

Two more go this way: a mail to the operators (`KOSHAI_OPERATOR_EMAILS`) when someone asks for AI credits, and a mail
to that person when credits are added. Invitations, reminders and signing links do not, so a stranger can never make
your Gmail write to people of their choice.

## Set up (once)

1. Register KoshAI with Google as in [CONNECT.md](CONNECT.md), "Google", if it is not yet. The Gmail API must be enabled.
2. In **Clients**, the client needs `http://localhost:3000/connect/callback` among its redirect addresses.
3. In **Audience**, add the sending Gmail address as a test user.
4. Stop anything on port 3000, then run:

   ```bash
   apps/api/.venv/bin/python scripts/gmail_sender.py you@gmail.com
   ```

   Sign in on Google's page and allow "Send email on your behalf". The permission cannot read mail.
5. The script writes `KOSHAI_GMAIL_SENDER` and `KOSHAI_GMAIL_SENDER_TOKEN` to `.env`. Put the same two on your host. On your own computer `scripts/dev.py` ignores them unless you add `--send-email`, so tests never send real mail.

While the Google app is in **Testing**, Google ends the permission after 7 days: run step 4 again, or
publish the app in **Audience**. If it ends, nobody new can verify. To go back to no codes, remove the two values.

## What people see

- Signing up, or signing in with an email that is not verified, sends a code. It lasts ten minutes, works once and dies
  after five wrong tries. Five codes an hour for each person.
- Someone already signed in sees a bar at the top with **Verify now**.
