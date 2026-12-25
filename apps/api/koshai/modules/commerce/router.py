"""Commerce API surface. Each area lives in its own ``routes_*.py``; this module only assembles them
so ``koshai.main`` finds a single ``router``."""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter()

# -- sub-routers (one include per area; keep alphabetical) --------------------------------
from koshai.modules.commerce import routes_cards, routes_commerce, routes_talks  # noqa: E402

router.include_router(routes_cards.router)
router.include_router(routes_commerce.router)
router.include_router(routes_talks.router)
router.include_router(routes_talks.customer)
