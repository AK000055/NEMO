"""
core/knowledge/normalize.py
============================
EvidenceNormalizer — converts raw adapter output into canonical EvidenceItem format.

Pipeline position: Acquire → **Normalize** → Evaluate → Conflict → Synthesize

Design rules
------------
* Stateless — no instance state carries between calls.
* All scores clamped to [0.0, 1.0].
* Sensitive keys stripped from metadata using SENSITIVE_KEYS pattern.
* Malformed items are logged and skipped (never crash).
* Output items always have state=NORMALIZED.
* NORMALIZATION_VERSION stamped on each item via metadata.
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List

from core.knowledge.defaults import (
    NORMALIZATION_VERSION,
    SENSITIVE_KEYS,
)
from core.knowledge.package import EvidenceItem, KnowledgeState

__all__ = ["EvidenceNormalizer"]

_log = logging.getLogger("orbit.knowledge.normalize")


class EvidenceNormalizer:
    """
    Converts raw EvidenceItems (state=RAW) into normalised canonical form.

    Normalisation steps (in order):
    1. Validate mandatory fields (id, content non-empty).
    2. Clamp confidence, authority_score, recency_score to [0.0, 1.0].
    3. Strip sensitive keys from metadata.
    4. Set state = NORMALIZED.
    5. Stamp normalization_version in metadata.

    Malformed items (empty id, empty content) are discarded with a warning.
    """

    def normalize(self, items: List[EvidenceItem]) -> List[EvidenceItem]:
        """
        Normalize a list of EvidenceItems.

        Parameters
        ----------
        items : List[EvidenceItem]
            Items in any lifecycle state (typically RAW).

        Returns
        -------
        List[EvidenceItem]
            Items with state=NORMALIZED.  Malformed items omitted.
        """
        result: List[EvidenceItem] = []
        for item in items:
            normalized = self._normalize_one(item)
            if normalized is not None:
                result.append(normalized)
        return result

    # ── Internal ─────────────────────────────────────────────────────────────

    def _normalize_one(self, item: EvidenceItem) -> EvidenceItem | None:
        """Normalize a single item. Returns None if item is malformed."""
        # Validate mandatory fields
        if not item.id or not item.id.strip():
            _log.warning("[NORM] Discarding item with empty id")
            return None
        if not item.content or not item.content.strip():
            _log.warning("[NORM] Discarding item id=%r with empty content", item.id)
            return None

        # Clamp scores
        confidence     = _clamp(item.confidence)
        authority      = _clamp(item.authority_score)
        recency        = _clamp(item.recency_score)

        # Sanitize metadata
        clean_meta = _strip_sensitive(dict(item.metadata))
        clean_meta["normalization_version"] = NORMALIZATION_VERSION

        # Rebuild frozen item with normalized values
        return EvidenceItem(
            id              = item.id.strip(),
            source          = item.source,
            title           = (item.title or "").strip(),
            content         = item.content.strip(),
            citation        = (item.citation or "").strip(),
            timestamp       = item.timestamp if item.timestamp > 0 else 0.0,
            confidence      = confidence,
            authority_score = authority,
            recency_score   = recency,
            state           = KnowledgeState.NORMALIZED,
            metadata        = clean_meta,
        )


# ── Helpers ──────────────────────────────────────────────────────────────────

def _clamp(value: float) -> float:
    """Clamp value to [0.0, 1.0], replacing NaN with 0.0."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return 0.0
    if v != v:  # NaN check
        return 0.0
    return max(0.0, min(1.0, v))


def _strip_sensitive(meta: Dict[str, Any]) -> Dict[str, Any]:
    """
    Remove sensitive keys from a metadata dict.

    Case-insensitive match against SENSITIVE_KEYS.
    Returns a new dict (does not mutate input).
    """
    return {
        k: v for k, v in meta.items()
        if k.lower() not in SENSITIVE_KEYS
    }
