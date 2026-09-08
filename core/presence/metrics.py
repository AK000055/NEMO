
from __future__ import annotations
import threading, time
from typing import Dict

class PresenceMetrics:
    """Thread-safe lightweight counters for the Presence subsystem."""
    def __init__(self):
        self._lock = threading.Lock()
        # Phase 21A counters
        self.events_published: int = 0
        self.window_polls: int = 0
        self.context_aggregations: int = 0
        self.mode_switches: int = 0
        self.privacy_blocks: int = 0
        self.observation_errors: int = 0
        # Phase 21B counters
        self.activity_inferences: int = 0
        self.activity_changes: int = 0
        self.confidence_updates: int = 0
        self.context_updates: int = 0
        self._inference_latency_ewm: float = 0.0  # exponential weighted mean ms
        self.start_ts: float = time.time()

    @property
    def uptime_s(self) -> float: return time.time() - self.start_ts

    @property
    def inference_latency_ms(self) -> float:
        with self._lock: return self._inference_latency_ewm

    def record_event_published(self):
        with self._lock: self.events_published += 1
    def record_window_poll(self):
        with self._lock: self.window_polls += 1
    def record_context_aggregation(self):
        with self._lock: self.context_aggregations += 1
    def record_mode_switch(self):
        with self._lock: self.mode_switches += 1
    def record_privacy_block(self):
        with self._lock: self.privacy_blocks += 1
    def record_error(self):
        with self._lock: self.observation_errors += 1
    def record_activity_inference(self, latency_ms: float = 0.0):
        with self._lock:
            self.activity_inferences += 1
            alpha = 0.2
            self._inference_latency_ewm = (alpha * latency_ms +
                                           (1 - alpha) * self._inference_latency_ewm)
    def record_activity_change(self):
        with self._lock: self.activity_changes += 1
    def record_confidence_update(self):
        with self._lock: self.confidence_updates += 1
    def record_context_update(self):
        with self._lock: self.context_updates += 1

    def to_dict(self) -> Dict:
        with self._lock:
            return {
                "events_published":    self.events_published,
                "window_polls":        self.window_polls,
                "context_aggregations":self.context_aggregations,
                "mode_switches":       self.mode_switches,
                "privacy_blocks":      self.privacy_blocks,
                "observation_errors":  self.observation_errors,
                "activity_inferences": self.activity_inferences,
                "activity_changes":    self.activity_changes,
                "confidence_updates":  self.confidence_updates,
                "context_updates":     self.context_updates,
                "inference_latency_ms":round(self._inference_latency_ewm, 2),
                "uptime_s":            round(self.uptime_s, 1),
            }

    def reset(self):
        with self._lock:
            self.events_published = self.window_polls = self.context_aggregations = 0
            self.mode_switches = self.privacy_blocks = self.observation_errors = 0
            self.activity_inferences = self.activity_changes = 0
            self.confidence_updates = self.context_updates = 0

    def __repr__(self):
        return (f"PresenceMetrics(events={self.events_published},"
                f"inferences={self.activity_inferences},"
                f"uptime={self.uptime_s:.0f}s)")
