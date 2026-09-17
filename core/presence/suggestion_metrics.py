"""
core/presence/suggestion_metrics.py
========================================
NEMO Phase 21D -- Suggestion Metrics

Thread-safe, bounded counters for the Suggestion subsystem.

Metric semantics (Phase 21D)
-----------------------------
policy_evaluations      : Number of times evaluate() was called.
suggestions_created     : Suggestions that passed all policy gates.
suggestions_eligible    : Same as created -- eligible for future delivery.
                          (No actual delivery occurs in Phase 21D.)
suggestions_suppressed  : Suggestions blocked by any policy gate.
suggestions_deduplicated: Suggestions suppressed by cooldown/dedup.
suggestions_expired     : Suggestions whose expires_at has passed.
suggestions_by_type     : Counter per SuggestionType string.
suggestions_by_mode     : Counter per DeliveryMode string.
average_policy_latency_ms: EWM of evaluate() call latency.
interruption_budget_hits: Times the hourly budget gate was hit.

Note: "surfaced" / "delivered" / "dismissed" / "accepted" metrics
belong to the future Conversation layer, not Phase 21D.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import Dict


class SuggestionMetrics:
    """Thread-safe lightweight counters for the Suggestion subsystem."""

    def __init__(self):
        self._lock                       = threading.Lock()
        self.policy_evaluations: int     = 0
        self.suggestions_created: int    = 0
        self.suggestions_eligible: int   = 0
        self.suggestions_suppressed: int = 0
        self.suggestions_deduplicated: int = 0
        self.suggestions_expired: int    = 0
        self.interruption_budget_hits: int = 0
        self.suggestions_by_type: Dict[str, int] = defaultdict(int)
        self.suggestions_by_mode: Dict[str, int] = defaultdict(int)
        self._policy_latency_ewm: float  = 0.0
        self.start_ts: float             = time.time()

    def record_evaluation(self, latency_ms: float = 0.0) -> None:
        with self._lock:
            self.policy_evaluations += 1
            alpha = 0.2
            self._policy_latency_ewm = (
                alpha * latency_ms + (1 - alpha) * self._policy_latency_ewm
            )

    def record_created(self, suggestion_type: str, delivery_mode: str) -> None:
        with self._lock:
            self.suggestions_created += 1
            self.suggestions_eligible += 1
            self.suggestions_by_type[suggestion_type] += 1
            self.suggestions_by_mode[delivery_mode] += 1

    def record_suppressed(self) -> None:
        with self._lock:
            self.suggestions_suppressed += 1

    def record_deduplicated(self) -> None:
        with self._lock:
            self.suggestions_deduplicated += 1

    def record_expired(self) -> None:
        with self._lock:
            self.suggestions_expired += 1

    def record_budget_hit(self) -> None:
        with self._lock:
            self.interruption_budget_hits += 1

    @property
    def average_policy_latency_ms(self) -> float:
        with self._lock:
            return self._policy_latency_ewm

    @property
    def uptime_s(self) -> float:
        return time.time() - self.start_ts

    def to_dict(self) -> Dict:
        with self._lock:
            return {
                "policy_evaluations":         self.policy_evaluations,
                "suggestions_created":        self.suggestions_created,
                "suggestions_eligible":       self.suggestions_eligible,
                "suggestions_suppressed":     self.suggestions_suppressed,
                "suggestions_deduplicated":   self.suggestions_deduplicated,
                "suggestions_expired":        self.suggestions_expired,
                "interruption_budget_hits":   self.interruption_budget_hits,
                "suggestions_by_type":        dict(self.suggestions_by_type),
                "suggestions_by_mode":        dict(self.suggestions_by_mode),
                "average_policy_latency_ms":  round(self._policy_latency_ewm, 2),
                "uptime_s":                   round(self.uptime_s, 1),
            }

    def reset(self) -> None:
        with self._lock:
            self.policy_evaluations = 0
            self.suggestions_created = 0
            self.suggestions_eligible = 0
            self.suggestions_suppressed = 0
            self.suggestions_deduplicated = 0
            self.suggestions_expired = 0
            self.interruption_budget_hits = 0
            self.suggestions_by_type.clear()
            self.suggestions_by_mode.clear()
            self._policy_latency_ewm = 0.0

    def __repr__(self) -> str:
        return (f"SuggestionMetrics(evals={self.policy_evaluations}, "
                f"eligible={self.suggestions_eligible}, "
                f"latency={self._policy_latency_ewm:.1f}ms)")
