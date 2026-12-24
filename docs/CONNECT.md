# Connecting mailboxes, payment channels, banks and cards

People add accounts under **Integrations → Add an account**. Most need nothing from you. The three
"Sign in with" buttons need the app registered once with each provider; until then they show these steps.

| To add | What it needs |
|---|---|
| Any mailbox by app password (Gmail, Zoho Mail, own domain) | Nothing |
| Razorpay with an API key | Nothing; the person pastes their key |
| Any payment channel, UPI app, wallet or bank, by name | Nothing; upload its CSV or send signed webhooks |
| Any card | Nothing; upload its statement |
| Sign in with Google | Google registration, below |
| Sign in with Microsoft | Microsoft registration, below |
| Sign in with Razorpay | Razorpay partner approval, below |

The redirect address for all three is `<KOSHAI_PUBLIC_URL>/connect/callback`
(locally `http://localhost:3000/connect/callback`). It must match exactly. Restart the API after editing `.env`.

## Before you register anything

1. Buy a domain and host KoshAI on it with HTTPS ([DEPLOYMENT.md](DEPLOYMENT.md)). Local testing does not need this.
2. Publish a privacy policy and terms on that domain, linked from the landing page. KoshAI does not ship these pages yet.
3. Use company accounts for the registrations, not one person's, with two-step verification on.
4. Set `KOSHAI_PUBLIC_URL` to the exact address people open. The redirect address is built from it.
5. Make separate registrations for local testing and for the live site.

## Google

**Set up**

1. Open [Google Cloud](https://console.cloud.google.com) and create a project.
2. In **APIs & Services > Library**, find **Gmail API** and select **Enable**.
3. Open **Google Auth Platform** and fill in **Branding**: app name, support email, developer contact.
4. In **Audience**, choose **External**. Choose **Internal** only if every mailbox is in your own Google Workspace.
5. In **Data Access**, select **Add or remove scopes**, tick `https://www.googleapis.com/auth/gmail.readonly`,
   select **Update**, and save.
6. In **Audience**, add the Gmail address of every person who will try it as a test user.
7. In **Clients**, select **Create client**, type **Web application**.
8. Under **Authorized redirect URIs**, add the redirect address. Leave JavaScript origins empty. Create.
9. Copy the client ID and the secret now. The full secret is shown only once.
10. Set `KOSHAI_GOOGLE_CLIENT_ID` and `KOSHAI_GOOGLE_CLIENT_SECRET`, and restart the API.

In testing, up to 100 listed users can connect, and each must sign in again every 7 days.

**Open it to everyone**

1. Verify your domain in [Search Console](https://search.google.com/search-console/about) with an account that is an
   Owner or Editor of the project.
2. In **Branding**, add the domain, logo, home page, privacy policy and terms. The home page must explain the app and
   link the same privacy policy. A login page alone is refused.
3. The privacy policy must say what Google data is read, used, stored and shared, and that its use follows the Google
   API Services User Data Policy, including the Limited Use requirements.
4. Select **Verify branding**, then **Publish branding**.
5. In **Audience**, select **Publish app**.
6. Record an unlisted YouTube video, in English: the sign-in, the consent screen with the app name and scope, the
   client ID in the address bar, and KoshAI using the mail.
7. In the **Verification Center**, submit the scope with a written reason why nothing narrower is enough.
8. Pass the CASA security assessment when Google asks. Google charges nothing itself; an assessor may.
9. Repeat the assessment every 12 months. Google estimates about 6 weeks for the first review, not guaranteed.

## Microsoft

**Set up**

1. Get a directory: a company Microsoft 365 already has one, otherwise create an Azure account. Register with a **work or
   school account** of that directory. An app registered with a personal account can never be publisher verified.
2. In [Entra](https://entra.microsoft.com), open **Entra ID > App registrations > New registration**.
3. Name it, and choose **Any Entra ID Tenant + Personal Microsoft accounts**. Register.
4. Copy the **Application (client) ID** from **Overview**.
5. In **Authentication**, add a platform, choose **Web**, and enter the redirect address.
6. In **API permissions > Add a permission > Microsoft Graph > Delegated permissions**, add `User.Read`, `Mail.Read`
   and `offline_access`.
7. In **Certificates & secrets > Client secrets**, select **New client secret**. The longest life is 24 months.
8. Copy the **Value**, not the Secret ID. It is never shown again. Put its expiry date in a calendar: sign-in stops then.
9. Set `KOSHAI_MICROSOFT_CLIENT_ID` and `KOSHAI_MICROSOFT_CLIENT_SECRET`, and restart the API.

**Open it to everyone**

1. Join the Microsoft AI Cloud Partner Program and complete its verification. Note the global Partner ID.
2. Its email domain must match the app's publisher domain, which cannot be `*.onmicrosoft.com`.
3. In the app's **Branding & properties**, set the publisher domain, home page, terms and privacy links.
4. On the same page select **Add Partner ID to verify publisher**, enter the ID, then **Verify and save**. It is free.

Many companies require their administrator to approve an app before staff can use it with their mail. KoshAI
recognises this and shows an approval link to send them. They approve once, then the person signs in again.

## Razorpay

**With an API key (works today, each merchant does it)**

1. In the Razorpay dashboard open **Account & Settings > API Keys > Generate Key**.
2. In KoshAI choose **Razorpay with an API key** and paste both parts.
3. Optional, for instant updates: copy the webhook address and secret KoshAI shows into a new Razorpay webhook, with the
   events listed below. Without it, payments are fetched every 30 minutes.

**With the sign-in button (optional, you do it once)**

1. Create a Razorpay account. In its dashboard open **Partner > Home > Explore Now** and ask for the Technology Partner type.
   Approval takes around 2 to 3 weeks and is not guaranteed. Complete the KYC they ask for.
2. As the account **Owner**, open **Applications > Create Application**. Enter the name, website and square logo.
3. The application has two clients. The **development** client allows localhost; the **production** client needs HTTPS.
   Add the redirect address to the one you use, and save.
4. Set `KOSHAI_RAZORPAY_CLIENT_ID` and `KOSHAI_RAZORPAY_CLIENT_SECRET` from that client. Set `KOSHAI_RAZORPAY_MODE` to
   `test` for the development client or `live` for production.
5. On the application select **Manage Webhook**. The address is `<KOSHAI_PUBLIC_URL>/api/v1/hooks/razorpay-app`. Invent a
   long random secret, enter it there, and set the same one as `KOSHAI_RAZORPAY_WEBHOOK_SECRET`.
6. Restart the API.

Events: `payment.authorized`, `payment.captured`, `payment.failed`, `order.paid`, the `refund.` and `payment.dispute.`
events, and for the application `account.app.authorization_revoked`.

## Stripe

KoshAI asks for Stripe's secret before it can show its own address, so the address is filled in afterwards.

1. In Stripe, open **Workbench > Webhooks > Add destination**. Choose **Webhook endpoint** with a temporary address
   on your own domain, and the events `payment_intent.created`, `payment_intent.processing`,
   `payment_intent.payment_failed`, `payment_intent.succeeded`, `charge.succeeded` and `charge.refunded`.
2. Open the endpoint, select **Reveal secret**, and copy the value starting `whsec_`.
3. In KoshAI choose **Stripe**, paste it, and copy the webhook address it shows.
4. Back in Stripe, edit the endpoint and replace the temporary address.

Stripe must be able to reach the address, so this does not work on localhost.

## Notion

1. As a workspace owner, create a connection in Notion's developer portal with an API token. Allow **Read content** only.
2. On each page to share, open **••• > Connections** and add it. Pages inside a shared page are included.
3. In KoshAI choose **Notion** and paste the token.

## Mailboxes with an app password

1. Turn on 2-step verification for the mailbox, then create an app password
   (Gmail: `myaccount.google.com/apppasswords`; some company accounts block this).
2. In KoshAI choose **Any other mailbox** and enter the address, IMAP server and app password.
   Gmail is `imap.gmail.com` and Zoho in India is `imap.zoho.in`.

## Sending transactions from any system

Adding a channel shows a webhook address and a signing secret, once. Post JSON like this:

```json
{"id": "evt-1", "transaction": {"id": "txn-881", "kind": "payment", "amount_minor": 250000, "fee_minor": 5000,
  "currency": "INR", "status": "settled", "reference": "Order 881", "utr": "N123", "occurred_at": "2026-12-24T10:00:00+05:30"}}
```

- `kind` is `payment`, `debit`, `refund` or `settlement`. `status` is `pending`, `failed` or `settled`.
- Amounts are in paise. Sending the same transaction `id` again updates it and never adds a second one.
- Headers: `X-Kosh-Timestamp: <unix seconds>` and
  `X-Kosh-Signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>." + body)>`.

## What happens to the data

- Access is read-only. Tokens, keys and passwords are encrypted per workspace and are never shown again.
- Personal mail is dropped in memory; only a count is kept.
- Transactions wait under **Transactions**. They reach the books only when someone records them, through the usual
  approvals. A Razorpay or Stripe payment that names its KoshAI invoice is the one exception: it is recorded automatically.
- Disconnecting deletes the stored sign-in and asks the provider to revoke it where the provider allows that.

## Known limits

- Outlook reads the Inbox only.
- Channel and bank statements must be CSV.
- Refunds and foreign-currency payments are listed but not booked automatically.
- Automatic bank feeds need a licensed Account Aggregator partner. Automatic card feeds need an agreement with each issuer.

## Trying it without real accounts

```bash
apps/api/.venv/bin/python scripts/dev.py --no-ai --practice-logins
cd apps/web && node e2e/connect.mjs
```

This starts invented Google, Microsoft and Razorpay sign-in pages on port 9400, clearly marked as practice.
