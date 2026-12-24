"""Background work for cards.

The books keep moving after a statement is imported: expenses get captured, bills get posted. This
job re-runs matching for every active card so that open card transactions find their counterpart
without anyone pressing "reconcile". It links rows only — nothing is posted to the ledger.
"""

from __future__ import annotations

from typing import Any

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import recurring
from koshai.modules.commerce import cards


@recurring("commerce.cards_reconcile", every_minutes=360)
async def reconcile_cards(c: Container, tx: Tx, payload: dict[str, Any]) -> None:
    rows = await tx.fetch_all(
        "SELECT c.id FROM cards c WHERE c.org_id = app.current_org() AND c.status = 'active' AND EXISTS ("
        " SELECT 1 FROM card_transactions t WHERE t.org_id = c.org_id AND t.card_id = c.id "
        " AND t.status IN ('unmatched', 'suggested')) ORDER BY c.created_at")
    for row in rows:
        await cards.reconcile(tx, None, row["id"])
