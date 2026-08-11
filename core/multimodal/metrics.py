"""
core/multimodal/metrics.py
===========================
MultimodalMetrics — thread-safe counters for all Phase 14 metric categories.

Design rules
------------
* All increment operations are atomic via threading.Lock.
* Metrics are never persisted here — caller decides storage strategy.
* No provider-specific counters — only modality and outcome categories.
* get_snapshot() returns a plain dict — safe to serialise / display.
"""
from __future__ import annotations

import threading
import time
from typing import Any, Dict


class MultimodalMetrics:
    """
    Thread-safe metrics store for the multimodal layer.

    19 counters as specified in Phase 14 §19, plus latency tracking.
    """

    def __init__(self) -> None:
        self._lock   = threading.Lock()
        self._counts: Dict[str, int]   = {
            "multimodal_requests":  0,
            "image_requests":       0,
            "document_requests":    0,
            "ocr_requests":         0,
            "table_requests":       0,
            "layout_requests":      0,
            "graphic_requests":     0,
            "audio_requests":       0,
            "video_requests":       0,
            "voice_requests":       0,
            "lipsync_requests":     0,
            "successful_requests":  0,
            "failed_requests":      0,
            "fallbacks":            0,
        }
        self._latency: Dict[str, float] = {
            "model_selection_latency_ms_total": 0.0,
            "processing_latency_ms_total":      0.0,
            "media_processing_time_ms_total":   0.0,
            "inference_latency_ms_total":       0.0,
            "total_latency_ms_total":           0.0,
        }
        self._request_count_for_avg = 0

    # ── Increment helpers ─────────────────────────────────────────────────────

    def _inc(self, key: str, n: int = 1) -> None:
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + n

    def record_request(self, modality: str) -> None:
        """Record one incoming multimodal request by modality category."""
        self._inc("multimodal_requests")
        key = f"{modality}_requests"
        if key in self._counts:
            self._inc(key)

    def record_success(self) -> None:
        self._inc("successful_requests")

    def record_failure(self) -> None:
        self._inc("failed_requests")

    def record_fallback(self) -> None:
        self._inc("fallbacks")

    def record_latencies(
        self,
        *,
        routing_ms:    float = 0.0,
        processing_ms: float = 0.0,
        media_ms:      float = 0.0,
        inference_ms:  float = 0.0,
        total_ms:      float = 0.0,
    ) -> None:
        """Accumulate latency totals for computing averages."""
        with self._lock:
            self._latency["model_selection_latency_ms_total"] += routing_ms
            self._latency["processing_latency_ms_total"]      += processing_ms
            self._latency["media_processing_time_ms_total"]   += media_ms
            self._latency["inference_latency_ms_total"]        += inference_ms
            self._latency["total_latency_ms_total"]            += total_ms
            self._request_count_for_avg += 1

    # ── Snapshot ──────────────────────────────────────────────────────────────

    def get_snapshot(self) -> Dict[str, Any]:
        """Return a plain dict snapshot safe for CLI display / serialisation."""
        with self._lock:
            snap: Dict[str, Any] = dict(self._counts)
            n = max(self._request_count_for_avg, 1)
            snap["avg_routing_latency_ms"]    = round(self._latency["model_selection_latency_ms_total"] / n, 2)
            snap["avg_processing_latency_ms"] = round(self._latency["processing_latency_ms_total"]      / n, 2)
            snap["avg_media_latency_ms"]      = round(self._latency["media_processing_time_ms_total"]   / n, 2)
            snap["avg_inference_latency_ms"]  = round(self._latency["inference_latency_ms_total"]       / n, 2)
            snap["avg_total_latency_ms"]      = round(self._latency["total_latency_ms_total"]           / n, 2)
        return snap

    def reset(self) -> None:
        """Reset all counters and latency totals to zero."""
        with self._lock:
            for k in self._counts:
                self._counts[k] = 0
            for k in self._latency:
                self._latency[k] = 0.0
            self._request_count_for_avg = 0
