"""
NEMO — core/production/metrics.py
====================================
Production performance monitoring.

Wraps existing subsystem metrics (MultimodalMetrics, model routing
metrics) into a unified collector. Does NOT create a second metrics
framework — it aggregates what already exists.

SECURITY: No API keys, model API responses, or credentials are
ever collected or stored in metrics.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


@dataclass
class PerformanceSample:
    """A single latency measurement."""
    name:        str
    latency_ms:  float
    subsystem:   str
    timestamp:   datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def to_dict(self) -> dict:
        return {
            "name":       self.name,
            "latency_ms": round(self.latency_ms, 2),
            "subsystem":  self.subsystem,
            "timestamp":  self.timestamp.isoformat(),
        }


class ProductionMetrics:
    """
    Unified performance metric collector for NEMO.

    Thread-safe. Uses a lock for all counter updates.
    Does not replace any existing subsystem metrics.
    """

    def __init__(self) -> None:
        self._lock   = threading.Lock()
        self._startup_time_ms: Optional[float]  = None
        self._samples: List[PerformanceSample]  = []
        self._counters: Dict[str, int]          = {}

    # ── Startup timing ────────────────────────────────────────────────────────

    def record_startup_time(self, elapsed_ms: float) -> None:
        """Record the total NEMO startup time in milliseconds."""
        with self._lock:
            self._startup_time_ms = elapsed_ms

    def get_startup_time_ms(self) -> Optional[float]:
        with self._lock:
            return self._startup_time_ms

    # ── Latency samples ───────────────────────────────────────────────────────

    def record_latency(self, name: str, latency_ms: float, subsystem: str = "nemo") -> None:
        """Record a latency sample. Keeps the last 1000 samples total."""
        sample = PerformanceSample(name=name, latency_ms=latency_ms, subsystem=subsystem)
        with self._lock:
            self._samples.append(sample)
            if len(self._samples) > 1000:
                self._samples = self._samples[-1000:]

    def get_avg_latency(self, subsystem: Optional[str] = None) -> Optional[float]:
        """Return average latency in ms, optionally filtered by subsystem."""
        with self._lock:
            samples = [
                s.latency_ms for s in self._samples
                if subsystem is None or s.subsystem == subsystem
            ]
        if not samples:
            return None
        return sum(samples) / len(samples)

    # ── Event counters ────────────────────────────────────────────────────────

    def increment(self, name: str, by: int = 1) -> None:
        """Increment a named counter."""
        with self._lock:
            self._counters[name] = self._counters.get(name, 0) + by

    def get_counter(self, name: str) -> int:
        with self._lock:
            return self._counters.get(name, 0)

    # ── Snapshot ──────────────────────────────────────────────────────────────

    def get_snapshot(self) -> Dict[str, Any]:
        """Return a copy of all current metrics. Safe to serialise."""
        with self._lock:
            samples_copy   = list(self._samples)
            counters_copy  = dict(self._counters)
            startup        = self._startup_time_ms

        # Per-subsystem average latencies
        subsystems = set(s.subsystem for s in samples_copy)
        avg_latencies = {}
        for sub in subsystems:
            sub_samples = [s.latency_ms for s in samples_copy if s.subsystem == sub]
            avg_latencies[sub] = round(sum(sub_samples) / len(sub_samples), 2)

        return {
            "startup_time_ms":    round(startup, 2) if startup is not None else None,
            "total_samples":      len(samples_copy),
            "avg_latency_ms":     avg_latencies,
            "counters":           counters_copy,
            "snapshot_timestamp": datetime.now(timezone.utc).isoformat(),
        }

    def reset(self) -> None:
        """Reset all metrics. For testing only."""
        with self._lock:
            self._startup_time_ms = None
            self._samples.clear()
            self._counters.clear()


# ── Convenience timer context manager ────────────────────────────────────────

class TimedOperation:
    """
    Context manager that records operation latency into ProductionMetrics.

    Usage::

        with TimedOperation(metrics, "command_parse", subsystem="cli"):
            result = parse_command(text)
    """

    def __init__(self, metrics: ProductionMetrics, name: str, subsystem: str = "nemo") -> None:
        self._metrics   = metrics
        self._name      = name
        self._subsystem = subsystem
        self._t0: float = 0.0

    def __enter__(self) -> "TimedOperation":
        self._t0 = time.monotonic()
        return self

    def __exit__(self, *_) -> bool:
        elapsed = (time.monotonic() - self._t0) * 1000
        self._metrics.record_latency(self._name, elapsed, self._subsystem)
        return False


# ── Module-level singleton ────────────────────────────────────────────────────

# Shared production metrics instance — created once at import time.
# ORBITRuntime stores a reference to this on self.production_metrics.
PRODUCTION_METRICS = ProductionMetrics()
