"""
core/user_intelligence/metrics.py
===================================
UserIntelligenceMetrics — thread-safe performance counters.

Tracks 20 counters as specified in Phase 13 requirements.
No I/O. No network. No LLM.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict

from core.user_intelligence.defaults import UI_VERSION

__all__ = ["UserIntelligenceMetrics"]


class UserIntelligenceMetrics:
    """
    Thread-safe counters for the User Intelligence System.

    All mutating operations acquire a reentrant lock.
    to_dict() produces a JSON-serialisable snapshot.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._reset()

    # ── Public API ─────────────────────────────────────────────────────────────

    def record_observation(self, latency_ms: float = 0.0) -> None:
        """Record one successful observation."""
        with self._lock:
            self._observations          += 1
            self._total_latency_ms      += latency_ms
            self._peak_latency_ms        = max(self._peak_latency_ms, latency_ms)

    def record_pattern(self, state: str) -> None:
        """Record a pattern promotion event."""
        with self._lock:
            self._patterns              += 1
            if state == "stable":
                self._stable_patterns   += 1
            elif state == "verified":
                self._verified_patterns += 1

    def record_recommendation(self, accepted: bool) -> None:
        """Record a recommendation shown and whether it was accepted."""
        with self._lock:
            self._recommendations       += 1
            if accepted:
                self._accepted_recommendations += 1
            else:
                self._dismissed_recommendations += 1

    def record_prediction(self, correct: bool) -> None:
        """Record a prediction and whether it was correct."""
        with self._lock:
            self._predictions           += 1
            if correct:
                self._correct_predictions += 1

    def record_workflow(self, success: bool) -> None:
        """Record workflow completion."""
        with self._lock:
            if success:
                self._workflow_success  += 1
            else:
                self._workflow_failure  += 1

    def record_preference_update(self, is_model_pref: bool = False) -> None:
        """Record a preference update."""
        with self._lock:
            self._preference_updates    += 1
            if is_model_pref:
                self._model_preference_updates += 1

    def record_storage_failure(self) -> None:
        with self._lock:
            self._storage_failures      += 1

    def record_redaction(self) -> None:
        with self._lock:
            self._redactions            += 1

    def to_dict(self) -> Dict[str, Any]:
        """Return JSON-serialisable snapshot."""
        with self._lock:
            n   = self._observations
            avg = round(self._total_latency_ms / n, 3) if n else 0.0
            pr  = self._predictions
            rec = self._recommendations
            return {
                "ui_version":                 UI_VERSION,
                "observations":               self._observations,
                "patterns":                   self._patterns,
                "candidate_patterns":         self._patterns - self._verified_patterns - self._stable_patterns,
                "verified_patterns":          self._verified_patterns,
                "stable_patterns":            self._stable_patterns,
                "recommendations":            rec,
                "accepted_recommendations":   self._accepted_recommendations,
                "dismissed_recommendations":  self._dismissed_recommendations,
                "predictions":                pr,
                "correct_predictions":        self._correct_predictions,
                "prediction_accuracy":        round(self._correct_predictions / max(1, pr), 4),
                "workflow_success":           self._workflow_success,
                "workflow_failure":           self._workflow_failure,
                "workflow_accuracy":          round(
                    self._workflow_success / max(1, self._workflow_success + self._workflow_failure), 4
                ),
                "preference_updates":         self._preference_updates,
                "model_preference_updates":   self._model_preference_updates,
                "avg_learning_latency_ms":    avg,
                "peak_learning_latency_ms":   round(self._peak_latency_ms, 3),
                "storage_failures":           self._storage_failures,
                "redactions":                 self._redactions,
            }

    def reset(self) -> None:
        with self._lock:
            self._reset()

    # ── Internal ────────────────────────────────────────────────────────────────

    def _reset(self) -> None:
        self._observations:               int   = 0
        self._patterns:                   int   = 0
        self._verified_patterns:          int   = 0
        self._stable_patterns:            int   = 0
        self._recommendations:            int   = 0
        self._accepted_recommendations:   int   = 0
        self._dismissed_recommendations:  int   = 0
        self._predictions:                int   = 0
        self._correct_predictions:        int   = 0
        self._workflow_success:           int   = 0
        self._workflow_failure:           int   = 0
        self._preference_updates:         int   = 0
        self._model_preference_updates:   int   = 0
        self._storage_failures:           int   = 0
        self._redactions:                 int   = 0
        self._total_latency_ms:           float = 0.0
        self._peak_latency_ms:            float = 0.0
