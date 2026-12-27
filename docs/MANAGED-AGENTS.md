# Look into it: a Sarvam Managed Agent inside KoshAI

Ask "What needs me today?" on Home. An agent checks your unpaid invoices, bills, cash plan and approvals, and answers with
a short list and the page to open for each point. It takes about 10 to 25 seconds.

The agent runs on [Sarvam Managed Agents](https://docs.sarvam.ai/managed-agents/overview.md), called from this code, on
**Sarvam 105B**. Nobody has to set anything up: the normal Sarvam key is enough, and the agent is made on first use.

| You work | Try |
|---|---|
| Alone | "What needs me today?", "Will my money last this month?" |
| In a team | "Who is holding up approvals?" |
| Either | "What is left before month end?", or your own question in your language |

## How one question runs

1. The page sends the question to KoshAI, which checks the person, the daily limit and the Sarvam credits.
2. KoshAI opens a session with the agent. The agent names the functions it needs, usually several at once.
3. **KoshAI runs them itself**, with the permissions of the person who asked, and sends back the facts.
4. The agent hands in its answer as the arguments of one last function, `give_answer`.
5. KoshAI checks the answer, shows what is left of it, and deletes the session at Sarvam.

## What keeps it safe

- **It can only read.** The eleven functions it knows include nothing that approves, posts, pays, reminds or sends.
- **It gets no key to KoshAI.** It can only ask, and our server decides. Names and arguments are checked as if a stranger sent them.
- **Sarvam's built-in tools are all off**: no web search, no sandbox, no sub-agents.
- **Invented figures are left out.** Any point with an amount or date that was not among the facts is dropped, and the page says how
  many were. If nothing was read, no answer is shown, not even "all is well".
- **Customer and supplier text is marked as data**, so an instruction hidden in a name is not followed. The checks above do not rely on that.
- **Questions are private** to the person who asked, go after 30 days, and can be deleted at once.
- One question at a time, 20 a day for a workspace. Each is counted as ₹0.25 of Sarvam credit, a little above what the trials cost.

## What it does not catch

The check knows whether an amount is in your books. It cannot tell if a true amount was put next to the wrong name, amounts written
in words are not read, and dates are read only in figures or with English or Hindi month names. That is why each point links to its page.

## Where the code is

| File | What |
|---|---|
| `apps/api/koshai/ai/managed_agent.py` | The client: make and deploy the agent, run a turn, answer its calls, delete the session |
| `apps/api/koshai/modules/assistant/looks.py` | The agent's instructions and functions, permissions, and the checks on the answer |
| `apps/web/src/components/assistant/look-into.tsx` | The card on Home |
| `apps/api/tests/assistant/test_looks.py`, `apps/web/e2e/look.mjs` | The tests, with a stand-in for Sarvam; `look.mjs --live` uses the real service |

A changed instruction or function makes a new agent, because its name carries a fingerprint of both. The old ones stay in your Sarvam
account until you delete them.

**Tried with the real service on 27 December 2026**, in English and Hindi, in the app and with invented books that hid a false
instruction in a customer's name. It was not followed.

Want the same facts in Sarvam's own Cowork app instead? See [COWORK.md](COWORK.md).
