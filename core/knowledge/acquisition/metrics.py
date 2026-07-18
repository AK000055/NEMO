"""
core/knowledge/acquisition/metrics.py
========================================
AcquisitionMetrics — rolling runtime counters for Phase 10B acquisition layer.

Tracks per-adapter and aggregate statistics.
Thread-safe for concurrent adapter execution.
"""
from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Deque, Dict

__all__ = ["AcquisitionMetrics"]

_ROLLING_WINDOW = 200   # items kept for average computations


@dataclass
class AcquisitionMetrics:
    """
    Rolling runtime metrics for the AcquisitionManager.

    All per-adapter dicts are keyed by adapter ``source_name``.

    Attributes
    ----------
    total_runs : int
        Total AcquisitionManager.run() calls.
    total_evidence : int
        Total EvidenceItems produced across all runs.
    parallel_runs : int
        Runs that used parallel execution.
    sequential_runs : int
        Runs that used sequential execution.
    documents_scanned : int
        Total documents read by LocalDocumentAdapter.
    files_scanned : int
        Total files inspected by LocalFileAdapter.
    adapter_requests : dict[str, int]
        Per-adapter call counts.
    adapter_failures : dict[str, int]
        Per-adapter failure counts.
    adapter_evidence : dict[str, int]
        Per-adapter total evidence items produced.
    """
    total_runs:        int           = 0
    total_evidence:    int           = 0
    parallel_runs:     int           = 0
    sequential_runs:   int           = 0
    documents_scanned: int           = 0
    files_scanned:     int           = 0

    adapter_requests:  Dict[str, int]   = field(default_factory=dict)
    adapter_failures:  Dict[str, int]   = field(default_factory=dict)
    adapter_evidence:  Dict[str, int]   = field(default_factory=dict)

    # Rolling latencies — keyed by adapter name
    _adapter_latencies: Dict[str, Deque[float]] = field(
        default_factory=lambda: {}
    )
    # Rolling total acquisition times
    _total_latencies:   Deque[float] = field(
        default_factory=lambda: deque(maxlen=_ROLLING_WINDOW)
    )
    # Thread safety
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # ── Recording ─────────────────────────────────────────────────────────────

    def record_run(
        self,
        adapter_timings:         Dict[str, float],
        adapter_evidence_counts: Dict[str, int],
        adapter_failure_names:   Dict[str, str],   # name → error msg
        parallel_used:           bool,
        total_time_ms:           float,
        documents_scanned:       int = 0,
        files_scanned:           int = 0,
    ) -> None:
        """Record the result of one AcquisitionManager.run() call."""
        with self._lock:
            self.total_runs += 1
            if parallel_used:
                self.parallel_runs += 1
            else:
                self.sequential_runs += 1

            self.documents_scanned += documents_scanned
            self.files_scanned     += files_scanned
            self._total_latencies.append(total_time_ms)

            for name, ms in adapter_timings.items():
                self.adapter_requests[name] = self.adapter_requests.get(name, 0) + 1
                if name not in self._adapter_latencies:
                    self._adapter_latencies[name] = deque(maxlen=_ROLLING_WINDOW)
                self._adapter_latencies[name].append(ms)

            for name, count in adapter_evidence_counts.items():
                self.adapter_evidence[name] = (
                    self.adapter_evidence.get(name, 0) + count
                )
                self.total_evidence += count

            for name in adapter_failure_names:
                self.adapter_failures[name] = (
                    self.adapter_failures.get(name, 0) + 1
                )

    # ── Computed properties ───────────────────────────────────────────────────

    @property
    def avg_acquisition_time_ms(self) -> float:
        """Rolling average total acquisition time in milliseconds."""
        lats = list(self._total_latencies)
        return round(sum(lats) / len(lats), 4) if lats else 0.0

    @property
    def parallel_efficiency(self) -> float:
        """
        Ratio of parallel_runs to total_runs.
        1.0 = all runs were parallel; 0.0 = all sequential.
        """
        return round(self.parallel_runs / self.total_runs, 4) if self.total_runs else 0.0

    def avg_adapter_latency_ms(self, adapter_name: str) -> float:
        """Rolling average latency for a specific adapter."""
        lats = list(self._adapter_latencies.get(adapter_name, []))
        return round(sum(lats) / len(lats), 4) if lats else 0.0

    def adapter_failure_rate(self, adapter_name: str) -> float:
        """Failure rate for a specific adapter (0.0 – 1.0)."""
        total = self.adapter_requests.get(adapter_name, 0)
        fails = self.adapter_failures.get(adapter_name, 0)
        return round(fails / total, 4) if total else 0.0

    # ── Reset ─────────────────────────────────────────────────────────────────

    def reset(self) -> None:
        """Reset all counters to zero."""
        with self._lock:
            self.total_runs        = 0
            self.total_evidence    = 0
            self.parallel_runs     = 0
            self.sequential_runs   = 0
            self.documents_scanned = 0
            self.files_scanned     = 0
            self.adapter_requests  = {}
            self.adapter_failures  = {}
            self.adapter_evidence  = {}
            self._adapter_latencies = {}
            self._total_latencies   = deque(maxlen=_ROLLING_WINDOW)

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable metrics snapshot."""
        with self._lock:
            per_adapter = {}
            for name in set(
                list(self.adapter_requests.keys()) +
                list(self.adapter_failures.keys())
            ):
                per_adapter[name] = {
                    "requests":      self.adapter_requests.get(name, 0),
                    "failures":      self.adapter_failures.get(name, 0),
                    "evidence":      self.adapter_evidence.get(name, 0),
                    "avg_latency_ms": self.avg_adapter_latency_ms(name),
                    "failure_rate":  self.adapter_failure_rate(name),
                }
            return {
                "total_runs":              self.total_runs,
                "total_evidence":          self.total_evidence,
                "parallel_runs":           self.parallel_runs,
                "sequential_runs":         self.sequential_runs,
                "parallel_efficiency":     self.parallel_efficiency,
                "avg_acquisition_time_ms": self.avg_acquisition_time_ms,
                "documents_scanned":       self.documents_scanned,
                "files_scanned":           self.files_scanned,
                "per_adapter":             per_adapter,
            }
