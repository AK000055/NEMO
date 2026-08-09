"""
core/reflection/quality.py
============================
QualityScorer — combines all dimension scores into an overall quality score.

Receives pre-computed dimension scores and applies configurable weights.
Never performs its own analysis — it only combines.
"""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

from core.reflection.defaults import SCORE_WEIGHTS

__all__ = ["QualityScorer"]


class QualityScorer:
    """
    Computes the overall ``quality_score`` for a ReflectionReport.

    Dimensions (configurable weights; must sum to 1.0):
    - goal_satisfaction  (default 0.30)
    - completeness       (default 0.25)
    - consistency        (default 0.20)
    - citation           (default 0.10)
    - clarity            (default 0.15)

    Missing dimensions default to 0.5 (neutral).
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg     = config or {}
        self._weights = dict(SCORE_WEIGHTS)
        # Allow config override of individual weights
        for key in self._weights:
            if key in self._cfg:
                self._weights[key] = float(self._cfg[key])
        # Normalise weights to sum to 1.0
        total = sum(self._weights.values())
        if total > 0:
            self._weights = {k: v / total for k, v in self._weights.items()}

    # ── Public API ────────────────────────────────────────────────────────────

    def compute(
        self,
        dimension_scores: Dict[str, float],
    ) -> float:
        """
        Compute overall quality score from dimension scores.

        Parameters
        ----------
        dimension_scores : Dict mapping dimension name → score [0.0, 1.0].

        Returns
        -------
        quality : float in [0.0, 1.0]
        """
        try:
            return self._compute_internal(dimension_scores)
        except Exception:
            return 0.5

    def weights(self) -> Dict[str, float]:
        """Return the current weight configuration."""
        return dict(self._weights)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _compute_internal(self, dimension_scores: Dict[str, float]) -> float:
        total = 0.0
        for dim, weight in self._weights.items():
            score = dimension_scores.get(dim, 0.5)   # neutral default
            score = max(0.0, min(1.0, float(score)))
            total += score * weight
        return max(0.0, min(1.0, total))
