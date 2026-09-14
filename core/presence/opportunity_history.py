"""
core/presence/opportunity_history.py
=======================================
NEMO Phase 21C — Opportunity History & Cooldown

Bounded, thread-safe history with cooldown / deduplication.

Design contract
---------------
- Bounded by max_history (default 100). No unbounded growth.
- Cooldown keys map opportunity type+context → expiry timestamp.
- Dismissed cooldowns are longer than normal cooldowns.
- Thread-safe via threading.Lock.
- No I/O, no network, no subprocess.
"""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict, List, Optional

from core.presence.opportunity_models import Opportunity, OpportunityType


class OpportunityHistory:
    """
    Bounded, thread-safe opportunity history with cooldown tracking.

    Responsibilities
    ----------------
    - Record emitted opportunities (bounded deque).
    - Track cooldown keys so the same opportunity is not re-emitted
      within the configured cooldown window.
    - Track dismissed cooldown keys (longer window).
    - Expire stale cooldown entries on each query (lazy cleanup).

    Thread safety
    -------------
    All public methods acquire self._lock before reading/writing state.
    """

    DEFAULT_COOLDOWN_S          = 300    # 5 minutes
    DEFAULT_DISMISSED_COOLDOWN_S = 900   # 15 minutes
    DEFAULT_MAX_HISTORY          = 100

    def __init__(self, config: Optional[Dict] = None):
        cfg = (config or {}).get("opportunity_detection", {})
        self._cooldown_s          = float(cfg.get("cooldown_seconds",
                                                   self.DEFAULT_COOLDOWN_S))
        self._dismissed_cooldown_s = float(cfg.get("dismissed_cooldown_seconds",
                                                    self.DEFAULT_DISMISSED_COOLDOWN_S))
        self._max_history         = int(cfg.get("max_history",
                                                 self.DEFAULT_MAX_HISTORY))
        self._lock = threading.Lock()
        self._history: Deque[Opportunity] = deque(maxlen=self._max_history)
        # cooldown_key -> expiry wall-clock timestamp
        self._cooldowns: Dict[str, float] = {}
        # dismissed cooldown_key -> expiry wall-clock timestamp
        self._dismissed: Dict[str, float] = {}

    # ── Public API ────────────────────────────────────────────────────────────

    def is_in_cooldown(self, cooldown_key: str) -> bool:
        """Return True if the given key is still within its cooldown window."""
        now = time.time()
        with self._lock:
            # Check dismissed (longer) first
            if cooldown_key in self._dismissed:
                if self._dismissed[cooldown_key] > now:
                    return True
                del self._dismissed[cooldown_key]
            # Check normal cooldown
            if cooldown_key in self._cooldowns:
                if self._cooldowns[cooldown_key] > now:
                    return True
                del self._cooldowns[cooldown_key]
        return False

    def record(self, opp: Opportunity) -> None:
        """
        Record an emitted opportunity and start its cooldown.

        NONE opportunities are recorded in history but do NOT start a cooldown.
        """
        with self._lock:
            self._history.append(opp)
            if not opp.is_none() and opp.cooldown_key:
                self._cooldowns[opp.cooldown_key] = time.time() + self._cooldown_s

    def record_dismissed(self, cooldown_key: str) -> None:
        """
        Mark an opportunity as dismissed by the user.

        Dismissed opportunities have a longer cooldown to avoid pestering.
        """
        with self._lock:
            self._dismissed[cooldown_key] = time.time() + self._dismissed_cooldown_s
            # Remove any normal cooldown — dismissed takes precedence
            self._cooldowns.pop(cooldown_key, None)

    def recent(self, n: int = 10) -> List[Opportunity]:
        """Return the last n opportunities (most-recent first)."""
        with self._lock:
            items = list(self._history)
        return list(reversed(items[-n:]))

    def size(self) -> int:
        with self._lock:
            return len(self._history)

    def clear(self) -> None:
        """Clear history and all cooldown entries. Primarily for testing."""
        with self._lock:
            self._history.clear()
            self._cooldowns.clear()
            self._dismissed.clear()

    def active_cooldown_count(self) -> int:
        """Return the number of currently active (non-expired) cooldown entries."""
        now = time.time()
        with self._lock:
            n = sum(1 for exp in self._cooldowns.values() if exp > now)
            n += sum(1 for exp in self._dismissed.values() if exp > now)
        return n

    def __repr__(self) -> str:
        return (f"OpportunityHistory(size={self.size()}, "
                f"cooldowns={self.active_cooldown_count()})")
