"""
ORBIT — core/model_routing/reliability.py
==========================================
ModelPerformanceStore — EWMA-based reliability tracking per (provider, model_id).

Design rules
------------
* Thread-safe via threading.Lock.
* EWMA (Exponentially Weighted Moving Average) with configurable decay.
* Cold-start models start at neutral reliability score (0.7).
* No online ML, no self-modifying weights — deterministic arithmetic only.
* No raw API keys, no prompt content stored.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger("orbit.model_routing.reliability")

_DEFAULT_EWMA_DECAY    = 0.9
_COLD_START_SCORE      = 0.7


@dataclass
class _ModelRecord:
    """Internal EWMA reliability record for one (provider, model_id)."""
    provider:       str
    model_id:       str
    ewma_score:     float = _COLD_START_SCORE
    total_requests: int   = 0
    successes:      int   = 0
    failures:       int   = 0
    total_latency:  float = 0.0
    error_counts:   Dict[str, int] = field(default_factory=dict)
    last_seen:      float = field(default_factory=time.time)

    @property
    def raw_success_rate(self) -> float:
        if self.total_requests == 0:
            return _COLD_START_SCORE
        return self.successes / self.total_requests

    @property
    def avg_latency_s(self) -> float:
        if self.total_requests == 0:
            return 0.0
        return round(self.total_latency / self.total_requests, 3)

    def update(
        self,
        success:        bool,
        latency_s:      float,
        decay:          float,
        error_category: Optional[Any] = None,
    ) -> None:
        self.total_requests += 1
        self.total_latency  += latency_s
        self.last_seen       = time.time()
        if success:
            self.successes += 1
            observation = 1.0
        else:
            self.failures += 1
            observation = 0.0
            if error_category is not None:
                key = str(error_category.name if hasattr(error_category, "name") else error_category)
                self.error_counts[key] = self.error_counts.get(key, 0) + 1
        self.ewma_score = decay * self.ewma_score + (1.0 - decay) * observation
        self.ewma_score = max(0.0, min(1.0, self.ewma_score))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "provider":         self.provider,
            "model_id":         self.model_id,
            "ewma_score":       round(self.ewma_score, 4),
            "raw_success_rate": round(self.raw_success_rate, 4),
            "total_requests":   self.total_requests,
            "successes":        self.successes,
            "failures":         self.failures,
            "avg_latency_s":    self.avg_latency_s,
            "error_counts":     dict(self.error_counts),
            "last_seen":        self.last_seen,
        }


class ModelPerformanceStore:
    """
    Thread-safe EWMA reliability store for all (provider, model_id) pairs.

    Usage::

        store = ModelPerformanceStore()
        store.record_outcome("nvidia", "meta/llama-3.1-70b-instruct",
                             success=True, latency_s=0.6)
        score = store.get_reliability_score("nvidia", "meta/llama-3.1-70b-instruct")
        # → float in [0.0, 1.0]; 0.7 if never observed (cold start)
    """

    def __init__(
        self,
        ewma_decay:       float = _DEFAULT_EWMA_DECAY,
        cold_start_score: float = _COLD_START_SCORE,
    ) -> None:
        if not (0.0 < ewma_decay < 1.0):
            raise ValueError(f"ewma_decay must be in (0, 1); got {ewma_decay!r}")
        if not (0.0 <= cold_start_score <= 1.0):
            raise ValueError(f"cold_start_score must be in [0, 1]; got {cold_start_score!r}")
        self._decay = ewma_decay
        self._cold  = cold_start_score
        self._lock:    threading.Lock = threading.Lock()
        self._records: Dict[Tuple[str, str], _ModelRecord] = {}

    def record_outcome(
        self,
        provider:       str,
        model_id:       str,
        success:        bool,
        latency_s:      float,
        error_category: Optional[Any] = None,
    ) -> None:
        """Record the outcome of one inference request."""
        key = (provider.lower().strip(), model_id.strip())
        latency_s = max(0.0, float(latency_s))
        with self._lock:
            if key not in self._records:
                self._records[key] = _ModelRecord(
                    provider   = key[0],
                    model_id   = key[1],
                    ewma_score = self._cold,
                )
            self._records[key].update(
                success        = bool(success),
                latency_s      = latency_s,
                decay          = self._decay,
                error_category = error_category,
            )
        _log.debug(
            "[RELIABILITY] %s/%s success=%s latency=%.3fs",
            key[0], key[1], success, latency_s,
        )

    def get_reliability_score(self, provider: str, model_id: str) -> float:
        """
        Return the EWMA reliability score for a model.
        Returns cold_start_score (0.7) for models never observed.
        """
        key = (provider.lower().strip(), model_id.strip())
        with self._lock:
            record = self._records.get(key)
        return record.ewma_score if record is not None else self._cold

    def get_record(self, provider: str, model_id: str) -> Optional[Dict[str, Any]]:
        """Return the full diagnostic record for a model, or None if unobserved."""
        key = (provider.lower().strip(), model_id.strip())
        with self._lock:
            record = self._records.get(key)
        return record.to_dict() if record is not None else None

    def list_records(self) -> List[Dict[str, Any]]:
        """Return all performance records sorted by provider + model_id."""
        with self._lock:
            records = list(self._records.values())
        return sorted(
            [r.to_dict() for r in records],
            key=lambda r: (r["provider"], r["model_id"]),
        )

    def reset(self, provider: Optional[str] = None, model_id: Optional[str] = None) -> int:
        """Reset reliability records. Returns number of records cleared."""
        with self._lock:
            if provider is None:
                count = len(self._records)
                self._records.clear()
                return count
            provider = provider.lower().strip()
            if model_id is not None:
                key = (provider, model_id.strip())
                removed = 1 if key in self._records else 0
                self._records.pop(key, None)
                return removed
            to_remove = [k for k in self._records if k[0] == provider]
            for k in to_remove:
                del self._records[k]
            return len(to_remove)

    @property
    def cold_start_score(self) -> float:
        return self._cold

    @property
    def ewma_decay(self) -> float:
        return self._decay

    def __len__(self) -> int:
        with self._lock:
            return len(self._records)

    def __repr__(self) -> str:
        with self._lock:
            n = len(self._records)
        return f"<ModelPerformanceStore models={n} decay={self._decay}>"
