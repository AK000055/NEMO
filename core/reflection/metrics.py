"""
core/reflection/metrics.py
============================
ReflectionMetrics — thread-safe performance counters for the Reflection Engine.

Tracks:
- Total reflections
- Actions distribution (FINALIZE / REVISE / REQUEST_CLARIFICATION / ESCALATE / FAIL)
- Average quality score
- Average reflection time (ms)
- Quality distribution buckets

No network.  No I/O.  No LLM.
"""
from __future__ import annotations

import threading
from typing import Any, Dict

from core.reflection.defaults import RecommendedAction, REFLECTION_VERSION

__all__ = ["ReflectionMetrics"]


class ReflectionMetrics:
    """
    Thread-safe counters for the Reflection Engine.

    All mutating operations acquire a reentrant lock.
    ``to_dict()`` produces a JSON-serialisable snapshot.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._reset()

    # ── Public API ────────────────────────────────────────────────────────────

    def record(self, report: Any) -> None:
        """
        Record one completed ReflectionReport.

        Parameters
        ----------
        report : ReflectionReport instance.
        """
        try:
            with self._lock:
                self._record_internal(report)
        except Exception:
            pass

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable snapshot of current metrics."""
        with self._lock:
            n = self._reflections
            return {
                "reflection_version":     REFLECTION_VERSION,
                "reflections":            n,
                "avg_quality":            round(self._quality_sum  / n, 4) if n else 0.0,
                "avg_reflection_time_ms": round(self._time_sum_ms  / n, 3) if n else 0.0,
                "action_distribution":    dict(self._action_dist),
                "quality_distribution":   dict(self._quality_dist),
                "clarification_requests": self._action_dist.get(RecommendedAction.REQUEST_CLARIFICATION.value, 0),
                "revision_requests":      self._action_dist.get(RecommendedAction.REVISE.value,                0),
                "escalations":            self._action_dist.get(RecommendedAction.ESCALATE.value,              0),
                "failures":               self._action_dist.get(RecommendedAction.FAIL.value,                  0),
                "finalizations":          self._action_dist.get(RecommendedAction.FINALIZE.value,              0),
            }

    def reset(self) -> None:
        """Reset all counters to zero."""
        with self._lock:
            self._reset()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _reset(self) -> None:
        self._reflections: int   = 0
        self._quality_sum: float = 0.0
        self._time_sum_ms: float = 0.0
        self._action_dist: Dict[str, int] = {a.value: 0 for a in RecommendedAction}
        self._quality_dist: Dict[str, int] = {
            "excellent":   0,   # >= 0.90
            "good":        0,   # >= 0.75
            "acceptable":  0,   # >= 0.50
            "poor":        0,   # >= 0.25
            "very_poor":   0,   # <  0.25
        }

    def _record_internal(self, report: Any) -> None:
        self._reflections += 1
        self._quality_sum += float(report.quality_score)
        self._time_sum_ms += float(report.reflection_time_ms)

        action_key = report.recommended_action.value
        self._action_dist[action_key] = self._action_dist.get(action_key, 0) + 1

        q = float(report.quality_score)
        if   q >= 0.90: self._quality_dist["excellent"]  += 1
        elif q >= 0.75: self._quality_dist["good"]        += 1
        elif q >= 0.50: self._quality_dist["acceptable"]  += 1
        elif q >= 0.25: self._quality_dist["poor"]        += 1
        else:           self._quality_dist["very_poor"]   += 1
