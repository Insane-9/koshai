# KoshAI inside Sarvam Cowork

Cowork is Sarvam's place for work agents. With the KoshAI connector, an agent there can answer questions about your books
and move approvals along, without anyone opening KoshAI first.

**Tested in Cowork on 26 December 2026.** The connector passed Sarvam's automatic security check. Asked "what needs me today" and "what is
left before month end", the agent used seven KoshAI tools and its answer matched the books. That was a one-person workspace with nothing
due. Reminders have been tested on KoshAI's side, not yet from a Cowork chat.

## What to ask

| You work | Ask | What happens |
|---|---|---|
| Alone | "What needs me today?" | Overdue customers, bills due and anything waiting on you, in one answer |
| Alone | "What is left before I close the month?" | The month-end checklist, with what must be fixed first |
| In a team | "Who is holding my approvals?" | Each request, the person it waits on, and for how many days |
| In a team | "Remind them" | The agent shows whom it will remind. After your yes, they get a reminder in KoshAI, at most one every 20 hours |
| Either | "Paid 5,000 for chairs, note it" | A draft entry that a person must still check |

The agent **cannot approve, post or pay**. It gives a link to the right page in KoshAI instead.

## Set it up

1. In KoshAI open **Settings > Assistant** and press **Connect my assistant**. Your authenticator code is asked for.
2. In [Cowork](https://indus.sarvam.ai), open **Connectors** and press **Add Custom MCP**. Name it KoshAI and paste the address shown.
3. For Authentication choose **API key: one shared key for everyone**, paste the key, and press **Add and Test** once. KoshAI shows the key once.
   Cowork can be slow: if it says it could not save, wait a minute and refresh before trying again.
4. Create an agent, attach the connector, and paste the instructions KoshAI shows on the same page.
5. Ask "What needs me today?" If Cowork offers KoshAI, press **Use**.

## For a team

An owner turns on **Let teammates connect their own assistant** in the same place. **Each person then makes their
own connector with their own key, and does not share it**: whoever uses a shared connector acts as the person whose key is in it.

Cowork also has a setting where each person adds their own key to one common connector. It would be neater, but on 26 December 2026 it
reported our keys as rejected, and we have not found out why.

- A key never sees more than its owner's role. A clerk's assistant cannot read what the clerk cannot.
- Turning the setting off disconnects every teammate at once.
- A key lasts 90 days. Making a new one ends the old one.

## Good to know

What the agent reads is sent to Sarvam Cowork, and the chat is kept there. Every use is recorded in KoshAI's audit trail.
The technical details are in [PLUGINS.md](PLUGINS.md#4-mcp-server).
