"""
core/user_intelligence/habits.py
==================================
HabitEngine — time and frequency based repeated action detection.

Design rules
------------
* Follows 1→3→7 observation lifecycle: CANDIDATE→VERIFIED→STABLE.
* Stores time_of_day and day_of_week distributions for context-sensitivity.
* Thread-safe via RLock.
* No LLM. No network.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.user_intelligence.defaults import (
    PatternState,
    HABIT_MIN_OCCURRENCES, HABIT_VERIFIED_THRESHOLD, HABIT_STABLE_THRESHOLD,
    CONFIDENCE_DECAY_RATE, DEFAULT_CONFIG,
)

__all__ = ["HabitEngine", "Habit"]


@dataclass
class Habit:
    """
    A single detected behavioural habit.

    Follows the 1→3→7 lifecycle (CANDIDATE→VERIFIED→STABLE).
    Never reported as STABLE before reaching the stable threshold.
    """
    action:      str
    frequency:   int                 = 0    # total observation count
    state:       PatternState        = PatternState.CANDIDATE
    confidence:  float               = 0.10
    recency:     float               = field(default_factory=time.time)
    # Distributions (hour 0-23) and (weekday 0-6)
    hour_dist:   Dict[int, int]      = field(default_factory=dict)
    day_dist:    Dict[int, int]      = field(default_factory=dict)
    reason:      str                 = ""    # explainability

    def observe(self, timestamp: float, cfg: Dict[str, Any]) -> None:
        """Record one occurrence at the given timestamp."""
        import datetime
        dt  = datetime.datetime.fromtimestamp(timestamp)
        self.hour_dist[dt.hour]    = self.hour_dist.get(dt.hour, 0) + 1
        self.day_dist[dt.weekday()] = self.day_dist.get(dt.weekday(), 0) + 1
        self.frequency  += 1
        self.recency     = timestamp
        self._promote(cfg)
        self._update_confidence(cfg)
        self._update_reason()

    def apply_decay(self, weeks_inactive: float) -> None:
        """Decay confidence by DECAY_RATE per inactive week."""
        self.confidence = max(0.0, self.confidence - CONFIDENCE_DECAY_RATE * weeks_inactive)

    def _promote(self, cfg: Dict[str, Any]) -> None:
        stable   = cfg.get("habit_stable_threshold",   HABIT_STABLE_THRESHOLD)
        verified = cfg.get("habit_verified_threshold", HABIT_VERIFIED_THRESHOLD)
        if self.frequency >= stable:
            self.state = PatternState.STABLE
        elif self.frequency >= verified:
            self.state = PatternState.VERIFIED
        else:
            self.state = PatternState.CANDIDATE

    def _update_confidence(self, cfg: Dict[str, Any]) -> None:
        stable   = cfg.get("habit_stable_threshold",   HABIT_STABLE_THRESHOLD)
        verified = cfg.get("habit_verified_threshold", HABIT_VERIFIED_THRESHOLD)
        n        = self.frequency
        if n >= stable:
            self.confidence = min(1.00, 0.70 + (n - stable) * 0.03)
        elif n >= verified:
            self.confidence = 0.40 + (n - verified) / max(1, stable - verified) * 0.30
        else:
            self.confidence = max(0.10, n * 0.10)

    def _update_reason(self) -> None:
        import datetime
        if self.frequency >= HABIT_STABLE_THRESHOLD:
            top_hour = max(self.hour_dist, key=self.hour_dist.get, default=None)
            if top_hour is not None:
                hr = datetime.time(top_hour).strftime("%I %p").lstrip("0")
                self.reason = (
                    f"You have done '{self.action}' {self.frequency} times; "
                    f"most often around {hr}."
                )
            else:
                self.reason = f"You have done '{self.action}' {self.frequency} times."
        else:
            self.reason = f"Observed '{self.action}' {self.frequency} time(s)."

    @property
    def pattern(self) -> str:
        """Alias for action to support pattern representation in context builders."""
        return self.action

    def peak_hour(self) -> Optional[int]:
        """Return the most common hour (0-23) for this habit, or None."""
        if not self.hour_dist:
            return None
        return max(self.hour_dist, key=self.hour_dist.get)

    def peak_day(self) -> Optional[int]:
        """Return the most common weekday (0=Mon, 6=Sun), or None."""
        if not self.day_dist:
            return None
        return max(self.day_dist, key=self.day_dist.get)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action":     self.action,
            "frequency":  self.frequency,
            "state":      self.state.value,
            "confidence": round(self.confidence, 4),
            "recency":    self.recency,
            "hour_dist":  {str(k): v for k, v in self.hour_dist.items()},
            "day_dist":   {str(k): v for k, v in self.day_dist.items()},
            "reason":     self.reason,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Habit":
        h = cls(
            action     = d.get("action", ""),
            frequency  = int(d.get("frequency", 0)),
            state      = PatternState(d.get("state", "candidate")),
            confidence = float(d.get("confidence", 0.10)),
            recency    = float(d.get("recency", time.time())),
            reason     = d.get("reason", ""),
        )
        h.hour_dist = {int(k): v for k, v in d.get("hour_dist", {}).items()}
        h.day_dist  = {int(k): v for k, v in d.get("day_dist",  {}).items()}
        return h


class HabitEngine:
    """
    Detects repeated behavioural habits from observed actions.
    Follows 1→3→7 lifecycle (CANDIDATE→VERIFIED→STABLE).
    Thread-safe via RLock.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        self._cfg:   Dict[str, Any] = {**DEFAULT_CONFIG, **(config or {})}
        self._habits: Dict[str, Habit] = {}
        self._lock   = threading.RLock()

    def observe(self, action: str, timestamp: Optional[float] = None) -> None:
        """Record one occurrence of `action` at the given timestamp."""
        if not action or not str(action).strip():
            return
        action = str(action).strip().lower()
        ts     = timestamp if timestamp is not None else time.time()
        with self._lock:
            if action not in self._habits:
                self._habits[action] = Habit(action=action)
            self._habits[action].observe(ts, self._cfg)

    def get_active_habits(self, min_state: PatternState = PatternState.CANDIDATE) -> List[Habit]:
        """Return habits at or above `min_state`, sorted by confidence descending."""
        order = {PatternState.CANDIDATE: 0, PatternState.VERIFIED: 1, PatternState.STABLE: 2}
        min_order = order[min_state]
        with self._lock:
            result = [
                h for h in self._habits.values()
                if order.get(h.state, 0) >= min_order
            ]
        return sorted(result, key=lambda h: h.confidence, reverse=True)

    def get_habits_for_time(self, hour: int, weekday: int,
                            min_state: PatternState = PatternState.VERIFIED) -> List[Habit]:
        """Return habits commonly occurring at the given hour and weekday."""
        order = {PatternState.CANDIDATE: 0, PatternState.VERIFIED: 1, PatternState.STABLE: 2}
        min_order = order[min_state]
        result = []
        with self._lock:
            for h in self._habits.values():
                if order.get(h.state, 0) < min_order:
                    continue
                ph = h.peak_hour()
                pd = h.peak_day()
                hour_match = ph is not None and abs(ph - hour) <= 2
                day_match  = pd is not None and pd == weekday
                if hour_match or day_match:
                    result.append(h)
        return sorted(result, key=lambda h: h.confidence, reverse=True)

    def to_dict(self) -> Dict[str, Any]:
        with self._lock:
            return {k: v.to_dict() for k, v in self._habits.items()}

    def load_dict(self, data: Dict[str, Any]) -> None:
        with self._lock:
            for k, v in data.items():
                try:
                    self._habits[k] = Habit.from_dict(v)
                except Exception:
                    pass

    def reset(self) -> None:
        with self._lock:
            self._habits.clear()
