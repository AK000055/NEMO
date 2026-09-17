"""
core/presence/suggestion_history.py
=====================================
NEMO Phase 21D -- Suggestion History, Cooldown & Budget Tracking

Bounded, thread-safe history with cooldown, dismissal tracking,
and hourly budget enforcement.

Design contract
---------------
- Bounded by max_history (default 100). No unbounded growth.
- Cooldown keys: suggestion_type+activity_type -> expiry timestamp.
- Repeated dismissal multiplies the cooldown by repeated_dismissal_multiplier.
- Hourly budget: tracks timestamps of eligible suggestions in a sliding window.
- Thread-safe via threading.Lock.
- No I/O, no network, no subprocess.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional

from core.presence.suggestion_models import Suggestion, SuggestionType


class SuggestionHistory:
    """
    Bounded, thread-safe suggestion history with cooldown and budget tracking.

    Responsibilities
    ----------------
    - Record eligible suggestions (bounded deque).
    - Track cooldown keys so the same suggestion is not re-emitted within
      the configured cooldown window.
    - Track dismissed cooldowns with escalating multiplier for repeated dismissal.
    - Track hourly eligible suggestion timestamps for global budget enforcement.
    - Track minimum gap between consecutive eligible suggestions.
    """

    DEFAULT_COOLDOWN_S               = 300.0   # 5 minutes
    DEFAULT_DISMISSED_COOLDOWN_S     = 900.0   # 15 minutes
    DEFAULT_REPEATED_MULTIPLIER      = 2.0
    DEFAULT_MAX_HISTORY              = 100
    DEFAULT_MAX_PER_HOUR             = 6
    DEFAULT_MIN_GAP_S                = 300.0
    BUDGET_WINDOW_S                  = 3600.0  # 1 hour

    def __init__(self, config: Optional[Dict] = None):
        cfg = (config or {}).get("suggestion_policy", {})
        self._cooldown_s         = float(cfg.get("dismissal_cooldown_seconds",
                                                  self.DEFAULT_DISMISSED_COOLDOWN_S))
        self._base_cooldown_s    = float(cfg.get("minimum_gap_seconds",
                                                  self.DEFAULT_COOLDOWN_S))
        self._dismissed_mult     = float(cfg.get("repeated_dismissal_multiplier",
                                                  self.DEFAULT_REPEATED_MULTIPLIER))
        self._max_history        = int(cfg.get("max_history", self.DEFAULT_MAX_HISTORY))
        self._max_per_hour       = int(cfg.get("max_proactive_suggestions_per_hour",
                                               self.DEFAULT_MAX_PER_HOUR))
        self._min_gap_s          = float(cfg.get("minimum_gap_seconds",
                                                  self.DEFAULT_MIN_GAP_S))

        self._lock               = threading.Lock()
        # Bounded history of eligible suggestions
        self._history: Deque[Suggestion] = deque(maxlen=self._max_history)
        # cooldown_key -> expiry timestamp
        self._cooldowns: Dict[str, float] = {}
        # cooldown_key -> (expiry timestamp, dismissal count)
        self._dismissed: Dict[str, tuple] = {}
        # Timestamps of eligible suggestions (for hourly budget)
        self._eligible_ts: List[float] = []
        # Timestamp of last eligible suggestion (for min gap)
        self._last_eligible_ts: float = 0.0

    # ── Public API ────────────────────────────────────────────────────────────

    def is_in_cooldown(self, cooldown_key: str) -> bool:
        """Return True if the given key is still within its cooldown window."""
        now = time.time()
        with self._lock:
            if cooldown_key in self._dismissed:
                exp, _ = self._dismissed[cooldown_key]
                if exp > now:
                    return True
                del self._dismissed[cooldown_key]
            if cooldown_key in self._cooldowns:
                if self._cooldowns[cooldown_key] > now:
                    return True
                del self._cooldowns[cooldown_key]
        return False

    def record_eligible(self, suggestion: Suggestion) -> None:
        """
        Record a suggestion that has passed policy gates (eligible for delivery).

        This is "created and eligible" — actual delivery has not occurred.
        Phase 21D does not implement delivery.
        """
        now = time.time()
        with self._lock:
            self._history.append(suggestion)
            if not suggestion.is_none() and suggestion.cooldown_key:
                self._cooldowns[suggestion.cooldown_key] = now + self._base_cooldown_s
            self._eligible_ts.append(now)
            self._last_eligible_ts = now
            # Prune old timestamps beyond budget window
            cutoff = now - self.BUDGET_WINDOW_S
            self._eligible_ts = [t for t in self._eligible_ts if t > cutoff]

    def record_dismissed(self, cooldown_key: str) -> None:
        """
        Mark a suggestion as dismissed by the user.

        Dismissed suggestions have a longer cooldown that escalates with
        repeated dismissals (multiplied by repeated_dismissal_multiplier).
        """
        now = time.time()
        with self._lock:
            _, count = self._dismissed.get(cooldown_key, (0.0, 0))
            count += 1
            # Escalate cooldown: base * multiplier^(count-1), capped at 24h
            escalated = min(
                self._cooldown_s * (self._dismissed_mult ** (count - 1)),
                86400.0,
            )
            self._dismissed[cooldown_key] = (now + escalated, count)
            # Normal cooldown is superseded
            self._cooldowns.pop(cooldown_key, None)

    def record_accepted(self, cooldown_key: str) -> None:
        """
        Mark a suggestion as accepted (user took action).

        Accepted suggestions do NOT add extra cooldown — the user wanted this.
        This is a no-op in Phase 21D (no delivery yet), provided for future use.
        """
        # No cooldown extension on accept — user was receptive
        pass

    def budget_exceeded(self) -> bool:
        """
        Return True if the hourly proactive suggestion budget is exhausted.
        Uses a sliding window of BUDGET_WINDOW_S (3600s).
        """
        now = time.time()
        with self._lock:
            cutoff = now - self.BUDGET_WINDOW_S
            active = sum(1 for t in self._eligible_ts if t > cutoff)
        return active >= self._max_per_hour

    def min_gap_elapsed(self) -> bool:
        """
        Return True if the minimum gap since the last eligible suggestion
        has elapsed.
        """
        with self._lock:
            last = self._last_eligible_ts
        if last == 0.0:
            return True
        return (time.time() - last) >= self._min_gap_s

    def dismissal_count(self, cooldown_key: str) -> int:
        """Return how many times this key has been dismissed."""
        with self._lock:
            _, count = self._dismissed.get(cooldown_key, (0.0, 0))
        return count

    def recent(self, n: int = 10) -> List[Suggestion]:
        """Return the last n eligible suggestions (most-recent first)."""
        with self._lock:
            items = list(self._history)
        return list(reversed(items[-n:]))

    def count_eligible_in_window(self, window_s: float = BUDGET_WINDOW_S) -> int:
        """Count eligible suggestions in the given time window (seconds)."""
        now = time.time()
        cutoff = now - window_s
        with self._lock:
            return sum(1 for t in self._eligible_ts if t > cutoff)

    def size(self) -> int:
        with self._lock:
            return len(self._history)

    def clear(self) -> None:
        """Clear all state. Primarily for testing."""
        with self._lock:
            self._history.clear()
            self._cooldowns.clear()
            self._dismissed.clear()
            self._eligible_ts.clear()
            self._last_eligible_ts = 0.0

    def active_cooldown_count(self) -> int:
        now = time.time()
        with self._lock:
            n = sum(1 for exp in self._cooldowns.values() if exp > now)
            n += sum(1 for exp, _ in self._dismissed.values() if exp > now)
        return n

    def __repr__(self) -> str:
        return (f"SuggestionHistory(size={self.size()}, "
                f"cooldowns={self.active_cooldown_count()}, "
                f"eligible_1h={self.count_eligible_in_window()})")
