"""
core/presence/opportunity_metrics.py
=======================================
NEMO Phase 21C — Opportunity Detection Metrics

Thread-safe, bounded counters.

Design contract
---------------
- All counters are non-negative integers.
- opportunities_by_type uses a defaultdict but is bounded in practice by
  the finite set of OpportunityType values.
- No unbounded memory growth.
- Thread-safe via threading.Lock.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict
from typing import Dict


class OpportunityMetrics:
    """Thread-safe lightweight counters for the Opportunity subsystem."""

    def __init__(self):
        self._lock = threading.Lock()
        self.detection_cycles: int          = 0
        self.opportunities_evaluated: int   = 0
        self.opportunities_created: int     = 0
        self.opportunities_suppressed: int  = 0
        self.opportunities_deduplicated: int = 0
        self.opportunities_expired: int     = 0
        self.opportunities_by_type: Dict[str, int] = defaultdict(int)
        self._detection_latency_ewm: float  = 0.0   # EWM ms
        self.start_ts: float                = time.time()

    # ── Record methods (all thread-safe) ─────────────────────────────────────

    def record_detection_cycle(self, latency_ms: float = 0.0) -> None:
        with self._lock:
            self.detection_cycles += 1
            alpha = 0.2
            self._detection_latency_ewm = (
                alpha * latency_ms + (1 - alpha) * self._detection_latency_ewm
            )

    def record_evaluated(self, n: int = 1) -> None:
        with self._lock:
            self.opportunities_evaluated += n

    def record_created(self, opportunity_type: str) -> None:
        with self._lock:
            self.opportunities_created += 1
            self.opportunities_by_type[opportunity_type] += 1

    def record_suppressed(self) -> None:
        with self._lock:
            self.opportunities_suppressed += 1

    def record_deduplicated(self) -> None:
        with self._lock:
            self.opportunities_deduplicated += 1

    def record_expired(self) -> None:
        with self._lock:
            self.opportunities_expired += 1

    # ── Properties ───────────────────────────────────────────────────────────

    @property
    def average_detection_latency_ms(self) -> float:
        with self._lock:
            return self._detection_latency_ewm

    @property
    def uptime_s(self) -> float:
        return time.time() - self.start_ts

    # ── Serialisation ────────────────────────────────────────────────────────

    def to_dict(self) -> Dict:
        with self._lock:
            return {
                "detection_cycles":           self.detection_cycles,
                "opportunities_evaluated":    self.opportunities_evaluated,
                "opportunities_created":      self.opportunities_created,
                "opportunities_suppressed":   self.opportunities_suppressed,
                "opportunities_deduplicated": self.opportunities_deduplicated,
                "opportunities_expired":      self.opportunities_expired,
                "opportunities_by_type":      dict(self.opportunities_by_type),
                "average_detection_latency_ms": round(self._detection_latency_ewm, 2),
                "uptime_s":                   round(self.uptime_s, 1),
            }

    def reset(self) -> None:
        with self._lock:
            self.detection_cycles = 0
            self.opportunities_evaluated = 0
            self.opportunities_created = 0
            self.opportunities_suppressed = 0
            self.opportunities_deduplicated = 0
            self.opportunities_expired = 0
            self.opportunities_by_type.clear()
            self._detection_latency_ewm = 0.0

    def __repr__(self) -> str:
        return (f"OpportunityMetrics(cycles={self.detection_cycles}, "
                f"created={self.opportunities_created}, "
                f"latency={self._detection_latency_ewm:.1f}ms)")
