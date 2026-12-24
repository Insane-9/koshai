"""Platform: event-driven workflows, the natural-language workflow drafter, plugins with
signed outbound webhooks and the authenticated MCP server.

The one rule of this module: automation may **notify, draft and propose**. It may never
approve, post to the ledger, change bank details, move money or alter permissions. That is
enforced structurally — the action catalogue (:mod:`.catalogue`) has no entry that could do
any of those things, so an unsafe workflow cannot be written down, let alone run.
"""
