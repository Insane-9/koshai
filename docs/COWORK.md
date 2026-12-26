# KoshAI inside Sarvam Cowork

Cowork is Sarvam's place for work agents. With the KoshAI connector, an agent there can answer questions about your books
and move approvals along, without anyone opening KoshAI first.

**Status, 26 December 2026:** the connector, its keys and its limits are built and tested against KoshAI itself. A full run inside
Cowork has not been done yet. Sarvam may review a new connector before it can be used.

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
3. For Authentication choose **API key: each person adds their own key**, press **Add and Test**, and paste the key when asked. KoshAI shows it once.
4. Create an agent, attach the connector, and paste the instructions KoshAI shows on the same page.
5. Ask "What needs me today?"

## For a team

An owner turns on **Let teammates connect their own assistant** in the same place. Share the connector with your Cowork
workspace; **each person then adds their own key**. Do not use one shared key: everyone would act as the same person.

- A key never sees more than its owner's role. A clerk's assistant cannot read what the clerk cannot.
- Turning the setting off disconnects every teammate at once.
- A key lasts 90 days. Making a new one ends the old one.

## Good to know

What the agent reads is sent to Sarvam Cowork, and the chat is kept there. Every use is recorded in KoshAI's audit trail.
The technical details are in [PLUGINS.md](PLUGINS.md#4-mcp-server).
