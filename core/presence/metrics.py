
from __future__ import annotations
import threading, time
from typing import Dict

class PresenceMetrics:
    """Thread-safe lightweight counters for the Presence subsystem."""
    def __init__(self):
        self._lock = threading.Lock()
        self.events_published: int = 0
        self.window_polls: int = 0
        self.context_aggregations: int = 0
        self.mode_switches: int = 0
        self.privacy_blocks: int = 0
        self.observation_errors: int = 0
        self.start_ts: float = time.time()
    @property
    def uptime_s(self) -> float: return time.time() - self.start_ts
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
    def to_dict(self) -> Dict:
        with self._lock:
            return {"events_published": self.events_published,
                    "window_polls": self.window_polls,
                    "context_aggregations": self.context_aggregations,
                    "mode_switches": self.mode_switches,
                    "privacy_blocks": self.privacy_blocks,
                    "observation_errors": self.observation_errors,
                    "uptime_s": round(self.uptime_s, 1)}
    def reset(self):
        with self._lock:
            self.events_published = self.window_polls = self.context_aggregations = 0
            self.mode_switches = self.privacy_blocks = self.observation_errors = 0
    def __repr__(self):
        return (f"PresenceMetrics(events={self.events_published},"
                f"polls={self.window_polls},uptime={self.uptime_s:.0f}s)")
