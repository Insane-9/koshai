# Payment links, and letting customers talk to Mira

A founder opens an unpaid invoice, presses **Ask when they will pay**, and sends the link. The customer opens it without an
account, in one of eleven languages, and picks a day. The answer shows beside the invoice and in the cash plan. This works
with no setup and costs nothing. An optional note from the founder is translated by Sarvam's Mayura (₹2 per 1,000 characters).

## Optional: the customer can talk instead

With a Sarvam Voice Agent, the page also offers **Talk to Mira**. The call runs in the browser, so no phone number is needed.

1. Sign in at <https://indus.sarvam.ai/samvaad>, create an agent, add the variables and instructions below, and **commit** it.
2. Copy the agent ID from the agent's menu. The organisation and workspace IDs are on **Settings > API Key**.
3. On that same page create an API key. Voice Agents refuses the key used for Sarvam's other services.
4. Useful settings: maximum call length 3 minutes, a nudge after 12 quiet seconds, background sound and voicemail off.
5. Set these on the API and restart it:

   ```
   KOSHAI_SARVAM_TALK_ORG=
   KOSHAI_SARVAM_TALK_WORKSPACE=
   KOSHAI_SARVAM_TALK_AGENT=
   KOSHAI_SARVAM_TALK_KEY=
   ```

If any of the four is empty, the button does not appear.

### Variables the agent receives

`customer_name`, `seller_name`, `invoice_number`, `amount_due`, `due_date`, `today`. All of them are already printed on the
customer's own invoice. Nothing else from the books is sent.

### Instructions for the agent

> You are Mira, calling for {{seller_name}} about invoice {{invoice_number}} to {{customer_name}}. {{amount_due}} is due; the
> payment date was {{due_date}}. Today is {{today}}. Say you are an AI assistant. Speak in the customer's language. Ask on which
> day they will pay. When they name a day, repeat the full date and the amount, then thank them and end the call. If they say it
> is already paid, or have a question, tell them to choose that on the page. Never threaten, never argue, never offer a discount,
> and never ask for a card number, a UPI PIN or a one-time code. If they ask you to stop, apologise and end the call.

## Limits that are always on

| | |
|---|---|
| A link works for | 14 days, or until it is withdrawn or answered |
| Calls for each link | 3, each at most 3 minutes |
| Cost of a call | about ₹3.50 a minute, counted at the full 3 minutes before it starts |
| When credits reach the stop share | the talk button disappears; picking a day still works |

What Mira hears only fills in the form. The customer checks it and presses the button, so a misheard date is never saved.
The API key stays on the server: the browser gets a one-use address.

A real call was tested on 26 December 2026, in English: the customer said a date and it was filled in. `e2e/talk_live.mjs` repeats it and
spends credits. Other languages have not been tried in a real call; `e2e/talk.mjs` uses a stand-in and costs nothing.
