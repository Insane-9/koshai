"""Capture tunables. Defaults live here; a workspace can override the per-language Prism
thresholds and a few behaviours under ``organizations.settings -> "capture"``:

    {"capture": {"retain_audio": false,
                 "default_payment_account_id": "<account uuid>",
                 "prism_thresholds": {"english": 0.9, "indic": 0.8, "ta-IN": 0.78}}}

``KOSHAI_CAPTURE_PRISM_THRESHOLDS`` (JSON, same shape as ``prism_thresholds``) changes the
deployment-wide defaults.
"""

from __future__ import annotations

import contextlib
import json
import os
from typing import Any

# Sarvam's own calibration note: at a 0.9 probability cut-off roughly 68% of English inputs clear
# the bar but only ~38% of Indian-language inputs do. One threshold for every language would
# therefore send most Hindi / Hinglish captures to manual review, so the bar is set per language
# class. Whatever the threshold, a person still confirms the draft before anything is posted.
DEFAULT_PRISM_THRESHOLDS: dict[str, float] = {"english": 0.90, "indic": 0.80}
PRISM_SUGGEST_FLOOR = 0.50  # below this the model's pick is not even shown as the first suggestion

MAX_TEXT_CHARS = 2000
MAX_AUDIO_BYTES = 10 * 1024 * 1024
UNKNOWN_DURATION_AUDIO_BYTES = 2 * 1024 * 1024  # compressed clip whose length cannot be probed: ~30 s at 512 kbps
MAX_SYNC_ITEMS = 100
MAX_KEYTERMS = 50
STREAM_START_TIMEOUT_SECONDS = 10.0
STREAM_IDLE_TIMEOUT_SECONDS = 15.0
STREAM_MAX_FRAME_BYTES = 64 * 1024
STREAMS_PER_MINUTE = 20
AI_ASSIST_TIMEOUT_SECONDS = 8.0
DOCUMENT_TYPES = frozenset({"application/pdf", "image/png", "image/jpeg"})  # what Sarvam Document AI accepts
RUPEE_TOLERANCE_MINOR = 100  # invoices round to the rupee: sums may differ by up to ₹1 per rounding step


def _clean_thresholds(raw: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(raw, dict):
        for key, value in raw.items():
            if isinstance(key, str) and isinstance(value, int | float) and not isinstance(value, bool) and 0.5 <= value <= 0.999:
                out[key] = float(value)
    return out


def prism_thresholds(workspace_settings: dict[str, Any] | None = None) -> dict[str, float]:
    merged = dict(DEFAULT_PRISM_THRESHOLDS)
    env = os.environ.get("KOSHAI_CAPTURE_PRISM_THRESHOLDS")
    if env:
        with contextlib.suppress(ValueError):
            merged.update(_clean_thresholds(json.loads(env)))
    merged.update(_clean_thresholds((workspace_settings or {}).get("prism_thresholds")))
    return merged


def threshold_for(language: str | None, thresholds: dict[str, float]) -> float:
    """Exact language tag first, then its class ('english' / 'indic')."""
    tag = language or "en-IN"
    if tag in thresholds:
        return thresholds[tag]
    group = "english" if tag.lower().startswith("en") else "indic"
    return thresholds.get(group, DEFAULT_PRISM_THRESHOLDS[group])
