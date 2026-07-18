"""
core/knowledge/conflict.py
===========================
ConflictDetector — deterministic detection of knowledge conflicts.

Pipeline position: Evaluate → **Conflict Detection** → Synthesize

Conflict types:
    CONTRADICTION — two claims with opposing content
    DUPLICATE     — two items with Jaccard similarity ≥ threshold
    OUTDATED      — item with recency_score < threshold
    MISSING       — required source contributed 0 items

Design rules
------------
* Completely deterministic (same input → same output).
* Conflicts are NEVER silently discarded.
* All conflicts are represented explicitly in the output list.
* Items transition to state=CONFLICT_ANALYZED after processing.
* Emits one ConfidenceSnapshot("conflict", …) per batch.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Tuple

from core.knowledge.defaults import (
    CONTRADICTION_PAIRS,
    DEFAULT_DUPLICATE_THRESHOLD,
    DEFAULT_OUTDATED_RECENCY,
    KnowledgeSource,
)
from core.knowledge.package import ConfidenceSnapshot, EvidenceItem, KnowledgeState

__all__ = ["ConflictDetector", "ConflictType"]

_log = logging.getLogger("orbit.knowledge.conflict")


class ConflictType:
    CONTRADICTION = "contradiction"
    DUPLICATE     = "duplicate"
    OUTDATED      = "outdated"
    MISSING       = "missing"


class ConflictDetector:
    """
    Detects contradictions, duplicates, outdated evidence, and missing sources.

    Parameters
    ----------
    duplicate_threshold : float
        Jaccard similarity at or above this → DUPLICATE (default 0.80).
    outdated_recency : float
        Recency score below this → OUTDATED (default 0.20).
    """

    def __init__(
        self,
        duplicate_threshold: float = DEFAULT_DUPLICATE_THRESHOLD,
        outdated_recency:    float = DEFAULT_OUTDATED_RECENCY,
    ) -> None:
        self._dup_threshold = duplicate_threshold
        self._old_threshold = outdated_recency

    def detect(
        self,
        items:            List[EvidenceItem],
        required_sources: Tuple[KnowledgeSource, ...] = (),
    ) -> Tuple[List[Dict[str, Any]], List[EvidenceItem], ConfidenceSnapshot]:
        """
        Run all conflict checks on the evaluated item list.

        Parameters
        ----------
        items : List[EvidenceItem]
            Items with state=EVALUATED.
        required_sources : tuple[KnowledgeSource, ...]
            Sources that must contribute evidence (missing → MISSING conflict).

        Returns
        -------
        (conflicts, annotated_items, snapshot)
            conflicts       : List of conflict descriptor dicts.
            annotated_items : Items with state=CONFLICT_ANALYZED.
            snapshot        : ConfidenceSnapshot for the conflict stage.
        """
        conflicts: List[Dict[str, Any]] = []

        conflicts.extend(self._detect_contradictions(items))
        conflicts.extend(self._detect_duplicates(items))
        conflicts.extend(self._detect_outdated(items))
        conflicts.extend(self._detect_missing(items, required_sources))

        # Transition state
        annotated = [self._mark_analyzed(it) for it in items]

        # Confidence penalty: each conflict reduces confidence slightly
        base_conf = (
            sum(i.confidence for i in annotated) / len(annotated)
            if annotated else 0.0
        )
        penalty   = min(len(conflicts) * 0.05, 0.30)
        adj_conf  = max(0.0, base_conf - penalty)

        snap = ConfidenceSnapshot(
            stage  = "conflict",
            value  = round(adj_conf, 4),
            reason = (
                f"{len(conflicts)} conflict(s) detected "
                f"(penalty={penalty:.2f}); "
                f"base={base_conf:.2f}"
            ),
        )

        if conflicts:
            _log.info("[CONFLICT] %d conflicts detected", len(conflicts))

        return conflicts, annotated, snap

    # ── Contradiction ─────────────────────────────────────────────────────────

    def _detect_contradictions(
        self,
        items: List[EvidenceItem],
    ) -> List[Dict[str, Any]]:
        """
        Detect pairs of items with opposing content.

        Uses CONTRADICTION_PAIRS keyword antonym list.
        """
        conflicts: List[Dict[str, Any]] = []
        checked: set = set()

        for i, a in enumerate(items):
            tokens_a = _tokenize(a.content + " " + a.title)
            for j, b in enumerate(items):
                if i >= j:
                    continue
                pair_key = (a.id, b.id)
                if pair_key in checked:
                    continue
                checked.add(pair_key)

                tokens_b = _tokenize(b.content + " " + b.title)
                reason = self._find_contradiction(tokens_a, tokens_b)
                if reason:
                    conflicts.append({
                        "type":   ConflictType.CONTRADICTION,
                        "items":  [a.id, b.id],
                        "reason": reason,
                    })
        return conflicts

    def _find_contradiction(
        self,
        tokens_a: List[str],
        tokens_b: List[str],
    ) -> str:
        """Return reason string if a contradiction is found, else empty string."""
        set_a, set_b = set(tokens_a), set(tokens_b)
        for w1, w2 in CONTRADICTION_PAIRS:
            a_has_w1 = w1 in set_a
            b_has_w2 = w2 in set_b
            a_has_w2 = w2 in set_a
            b_has_w1 = w1 in set_b
            if (a_has_w1 and b_has_w2) or (a_has_w2 and b_has_w1):
                return f"Opposing terms detected: '{w1}' vs '{w2}'"
        return ""

    # ── Duplicate ─────────────────────────────────────────────────────────────

    def _detect_duplicates(
        self,
        items: List[EvidenceItem],
    ) -> List[Dict[str, Any]]:
        """Detect pairs with Jaccard similarity ≥ duplicate_threshold."""
        conflicts: List[Dict[str, Any]] = []
        checked: set = set()

        for i, a in enumerate(items):
            tokens_a = _tokenize(a.content)
            for j, b in enumerate(items):
                if i >= j:
                    continue
                pair_key = (a.id, b.id)
                if pair_key in checked:
                    continue
                checked.add(pair_key)

                tokens_b = _tokenize(b.content)
                sim = _jaccard(tokens_a, tokens_b)
                if sim >= self._dup_threshold:
                    conflicts.append({
                        "type":       ConflictType.DUPLICATE,
                        "items":      [a.id, b.id],
                        "similarity": round(sim, 3),
                        "reason":     (
                            f"Jaccard similarity {sim:.2f} ≥ "
                            f"threshold {self._dup_threshold:.2f}"
                        ),
                    })
        return conflicts

    # ── Outdated ──────────────────────────────────────────────────────────────

    def _detect_outdated(
        self,
        items: List[EvidenceItem],
    ) -> List[Dict[str, Any]]:
        """Flag items with recency_score below the outdated threshold."""
        conflicts: List[Dict[str, Any]] = []
        for item in items:
            if 0.0 < item.recency_score < self._old_threshold:
                conflicts.append({
                    "type":   ConflictType.OUTDATED,
                    "items":  [item.id],
                    "reason": (
                        f"Recency score {item.recency_score:.2f} < "
                        f"threshold {self._old_threshold:.2f}"
                    ),
                })
        return conflicts

    # ── Missing ───────────────────────────────────────────────────────────────

    def _detect_missing(
        self,
        items:            List[EvidenceItem],
        required_sources: Tuple[KnowledgeSource, ...],
    ) -> List[Dict[str, Any]]:
        """Flag required sources that produced 0 items."""
        if not required_sources:
            return []
        present = {item.source for item in items}
        conflicts: List[Dict[str, Any]] = []
        for src in required_sources:
            if src not in present:
                conflicts.append({
                    "type":   ConflictType.MISSING,
                    "source": src.value,
                    "reason": (
                        f"Required source '{src.value}' produced no evidence items"
                    ),
                })
        return conflicts

    # ── State transition ──────────────────────────────────────────────────────

    @staticmethod
    def _mark_analyzed(item: EvidenceItem) -> EvidenceItem:
        """Return a copy of item with state=CONFLICT_ANALYZED."""
        return EvidenceItem(
            id              = item.id,
            source          = item.source,
            title           = item.title,
            content         = item.content,
            citation        = item.citation,
            timestamp       = item.timestamp,
            confidence      = item.confidence,
            authority_score = item.authority_score,
            recency_score   = item.recency_score,
            state           = KnowledgeState.CONFLICT_ANALYZED,
            metadata        = dict(item.metadata),
        )


# ── Helpers ──────────────────────────────────────────────────────────────────

def _tokenize(text: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", text.lower()) if text else []


def _jaccard(a: List[str], b: List[str]) -> float:
    sa, sb = set(a), set(b)
    union = len(sa | sb)
    return 0.0 if union == 0 else len(sa & sb) / union
