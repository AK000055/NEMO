"""
core/reflection/confidence.py
================================
ConfidenceEvaluator — deterministic confidence from KnowledgePackage.

No model confidence.
No LLM.
Only deterministic computation from structured evidence.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

__all__ = ["ConfidenceEvaluator"]


class ConfidenceEvaluator:
    """
    Computes a deterministic confidence score for a reflection cycle.

    Inputs (all from KnowledgePackage):
    - knowledge_quality.score
    - confidence (final package confidence)
    - len(conflicts)
    - len(supporting_evidence)
    - len(missing_information)

    Returns a single float in [0.0, 1.0].

    When no KnowledgePackage is available, returns a neutral 0.5.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg = config or {}

    # ── Public API ────────────────────────────────────────────────────────────

    def evaluate(self, package: Optional[Any]) -> float:
        """
        Compute confidence score from a KnowledgePackage.

        Parameters
        ----------
        package : KnowledgePackage or None.

        Returns
        -------
        confidence : float in [0.0, 1.0]
        """
        try:
            return self._evaluate_internal(package)
        except Exception:
            return 0.5

    # ── Internal ──────────────────────────────────────────────────────────────

    def _evaluate_internal(self, package: Optional[Any]) -> float:
        if package is None:
            return 0.5   # No knowledge → neutral confidence

        # Base: package confidence
        base = float(package.confidence)

        # Quality multiplier
        try:
            quality = float(package.knowledge_quality.score)
        except Exception:
            quality = 0.5

        # Conflict penalty
        try:
            n_conflicts = len(package.conflicts)
            conflict_penalty = min(0.40, n_conflicts * 0.08)
        except Exception:
            conflict_penalty = 0.0

        # Evidence bonus (up to +0.10 for rich evidence)
        try:
            n_evidence = len(package.supporting_evidence)
            evidence_bonus = min(0.10, n_evidence * 0.01)
        except Exception:
            evidence_bonus = 0.0

        # Missing information penalty
        try:
            n_missing = len(package.missing_information)
            missing_penalty = min(0.20, n_missing * 0.05)
        except Exception:
            missing_penalty = 0.0

        # Composite
        raw = (
            base * 0.50
            + quality * 0.30
            + evidence_bonus
            - conflict_penalty
            - missing_penalty
        )
        return max(0.0, min(1.0, raw))
