"""Event subscribers: keep a draft in step with the approval of the journal it proposed."""

from __future__ import annotations

import uuid

from koshai.core.container import Container
from koshai.core.db import Tx
from koshai.core.registry import Event, on_event
from koshai.modules.capture import service


async def _sync(c: Container, tx: Tx, event: Event) -> None:
    # ledger.propose_journal submits with subject_type "journal" and the proposal id as subject.
    if event.payload.get("subject_type") != "journal" or not event.payload.get("subject_id"):
        return
    try:
        proposal_id = uuid.UUID(str(event.payload["subject_id"]))
    except ValueError:
        return
    await service.sync_proposal_outcome(tx, proposal_id)


on_event("approval.approved")(_sync)
on_event("approval.rejected")(_sync)
