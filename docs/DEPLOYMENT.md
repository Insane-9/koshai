# Deploying KoshAI

KoshAI supports both **simple free/low-cost PaaS hosting** (Render, Railway, Fly.io, Neon)
and **hardened self-hosted Docker Compose** without changing any security invariants:
tenant RLS (`NOBYPASSRLS`), three separate Postgres roles (`koshai_app`, `koshai_auth`,
`koshai_owner`), AES-256-GCM encryption, mandatory TOTP, and same-origin proxied cookies all
work in both setups.

---

## Option A: Render and Supabase

[`render.yaml`](../render.yaml) describes the two services. The database is a Supabase project.

1. **Supabase:** create a project with **Enable Data API** off: KoshAI never uses it, and it would be a second way in to the
   database. Copy **Connect > Session pooler** (port 5432) and add `?sslmode=require`. Render cannot use the direct address
   on the free plan, because it is IPv6 only. Do not use port 6543.
2. **Render:** choose **New > Blueprint**, pick this repo, and paste that address as `KOSHAI_OWNER_DATABASE_URL`. The other
   keys it asks for can stay empty.
3. On first start the API creates its own restricted roles and applies the migrations. It never serves requests as Supabase's `postgres` user.
4. If Render adds a suffix to a service name, correct `KOSHAI_PUBLIC_URL` and `KOSHAI_API_URL`.

**Back up `KOSHAI_MASTER_SECRET`** (Render generates it). It unlocks every encrypted file, bank number and two-step secret;
if it is lost, they are lost.

| Free plan limit | What it means |
|---|---|
| Render sleeps after 15 minutes without visitors | While it runs, the API visits both services every 10 minutes from 9:30 am to 7:30 pm IST (`KOSHAI_KEEP_AWAKE_URLS`; nights too until `KOSHAI_KEEP_AWAKE_ALL_DAY_UNTIL`), and two cron-job.org jobs do the same from outside, which also wakes it in the morning (`*/10 4-13 * * *` UTC, to `/login` and `/readyz`). Outside that, the next visit waits about a minute and reminders wait until someone visits |
| 750 free hours a month, shared by every free service in the workspace | Two services for ten hours a day use about 640. If the hours run out, Render suspends them all until the next month |
| Supabase pauses after a week without activity | Resume it in the dashboard |
| 500 MB database | Uploaded bills are stored in it too |

Render has no region in India; Singapore is the nearest.

### Sample businesses and credits

"Try it now" opens a sample business without an account. Making one takes hundreds of database steps, so a public
server keeps five ready (`KOSHAI_DEMO_READY`, 0 to 10). Each takes about 0.3 MB; it is closed after a day, not deleted.
One address can open 10 an hour, and everyone together 150 a day.

Set `KOSHAI_OPERATOR_EMAILS` to your own sign-in, or nobody can give credits. New accounts start with 10 credits and
demo visitors with 50, and all demo visitors together may use 150 a day. Change all three in **Settings > Admin**.

---

## Option B: Production Docker Compose

For a VPS or self-hosted server with dedicated worker, Redis rate-limiting, and ClamAV:

```bash
cp .env.example .env    # fill in KOSHAI_PUBLIC_URL, DB passwords, KEK, PEPPER
docker compose -f infra/docker/compose.yaml --env-file .env up --build -d
```

Put a TLS-terminating reverse proxy (Caddy, Nginx, or Cloudflare Tunnel) in front of
`127.0.0.1:3000`.

---

## Before going live with real customer money

Review **Section 8 of [SECURITY.md](SECURITY.md)** (KMS integration, SMTP verification,
CA attestation of seeded statutory rules, S3/R2 object storage in `ap-south-1`, and DAST).
