"""
core/presence/suggestion_engine.py
========================================
NEMO Phase 21D -- Suggestion Engine

Orchestrates policy evaluation, interruption assessment, cooldown,
history recording, and event emission.

Design contract
---------------
- evaluate() is the single entry point; called from PresenceEngine._loop().
- No new daemon threads -- uses the existing PresenceEngine observation cadence.
- No LLM calls. No network. No subprocess. No screen capture.
- OFF mode -> always returns SUGGESTION_NONE.
- BLOCKED privacy -> always returns SUGGESTION_NONE.
- Thread-safe: evaluate() is called from the PresenceEngine thread;
  dismiss() and accept() may be called from any thread.

SUGGESTION_READY semantics
--------------------------
SUGGESTION_READY means:
  "A new suggestion has passed proactive policy and is eligible to be
   handed to a future delivery/conversation layer."

It does NOT mean:
  - NEMO should speak now
  - NEMO has permission to interrupt
  - Any voice/UI/TTS operation

It is emitted only when a NEW suggestion crosses the eligibility threshold.
It is never emitted every PresenceEngine cycle.

Metric semantics
----------------
suggestions_created / suggestions_eligible:
  A suggestion that passed all policy gates. No user-facing delivery
  occurs in Phase 21D. The future Conversation layer will handle delivery.

suggestions_suppressed:
  Blocked by any policy gate other than cooldown.

suggestions_deduplicated:
  Suppressed specifically by cooldown/dedup check.

Performance target: < 5ms average evaluate() call.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from core.presence.models import PresenceMode, PresenceState, PrivacyLevel
from core.presence.opportunity_models import Opportunity, OPPORTUNITY_NONE
from core.presence.suggestion_history import SuggestionHistory
from core.presence.suggestion_metrics import SuggestionMetrics
from core.presence.suggestion_models import (
    SUGGESTION_NONE, Suggestion, SuggestionType,
)
from core.presence.task_context import TaskContext

log = logging.getLogger("orbit.presence.suggestion")


_DEFAULT_ENGINE_CONFIG: Dict[str, Any] = {
    "suggestion_policy": {
        "enabled":                           True,
        "max_proactive_suggestions_per_hour": 6,
        "minimum_gap_seconds":               300,
        "dismissal_cooldown_seconds":        900,
        "repeated_dismissal_multiplier":     2.0,
        "max_history":                       100,
        "inferred_min_confidence":           0.75,
        "explicit_request_priority":         "HIGH",
        "min_stability_window_s":            30.0,
        "idle_suppression_threshold_s":      60.0,
    }
}


def _default_config() -> Dict[str, Any]:
    import copy
    return copy.deepcopy(_DEFAULT_ENGINE_CONFIG)


class SuggestionEngine:
    """
    Main suggestion engine for Phase 21D.

    Call evaluate(opportunity, task_ctx, state) from the PresenceEngine
    observation loop. The result is a Suggestion (advisory data only)
    or SUGGESTION_NONE.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._config  = config or _default_config()
        self._lock    = threading.Lock()
        self._history = SuggestionHistory(self._config)
        self._metrics = SuggestionMetrics()
        self._last_suggestion: Suggestion = SUGGESTION_NONE
        self._event_callbacks: List[Callable[[Suggestion], None]] = []

    # ── Public API ────────────────────────────────────────────────────────────

    def evaluate(
        self,
        opportunity: Opportunity,
        task_ctx: TaskContext,
        state: PresenceState,
    ) -> Suggestion:
        """
        Evaluate whether the given Opportunity should become a Suggestion.

        Flow
        ----
        1. Mode gate (OFF -> SUGGESTION_NONE)
        2. Privacy gate (BLOCKED -> SUGGESTION_NONE)
        3. Enabled gate
        4. Opportunity gate (NONE -> SUGGESTION_NONE)
        5. Budget check
        6. Min gap check
        7. suggestion_policy.evaluate() (all remaining gates)
        8. interruption_policy.compute() (sets interruptibility)
        9. Cooldown check (dedup)
        10. Record + notify
        11. Return Suggestion
        """
        t0 = time.perf_counter()
        mode = state.mode

        try:
            # Fast gates before importing policy modules
            if mode == PresenceMode.OFF:
                self._metrics.record_suppressed()
                return SUGGESTION_NONE

            if state.privacy_level == PrivacyLevel.BLOCKED:
                self._metrics.record_suppressed()
                return SUGGESTION_NONE

            if opportunity.is_none():
                self._metrics.record_suppressed()
                return SUGGESTION_NONE

            # Budget and gap checks (fast, lock-free reads)
            is_explicit = False
            try:
                from core.presence.opportunity_models import OpportunityType
                is_explicit = (opportunity.opportunity_type == OpportunityType.USER_EXPLICIT_REQUEST)
            except Exception:
                pass

            if not is_explicit:
                if self._history.budget_exceeded():
                    self._metrics.record_suppressed()
                    self._metrics.record_budget_hit()
                    return SUGGESTION_NONE
                if not self._history.min_gap_elapsed():
                    self._metrics.record_suppressed()
                    return SUGGESTION_NONE

            # Policy evaluation
            from core.presence import suggestion_policy
            candidate = suggestion_policy.evaluate(
                opportunity, mode, state, task_ctx, self._history, self._config
            )

            if candidate.is_none():
                self._metrics.record_suppressed()
                return SUGGESTION_NONE

            # Cooldown dedup
            if self._history.is_in_cooldown(candidate.cooldown_key):
                self._metrics.record_deduplicated()
                return SUGGESTION_NONE

            # Interruption policy: compute and apply interruptibility
            from core.presence import interruption_policy
            interruptibility = interruption_policy.compute_interruptibility(
                candidate, state, self._history, self._config
            )
            # Rebuild with correct interruptibility (frozen dataclass)
            import dataclasses
            candidate = dataclasses.replace(candidate, interruptibility=interruptibility)

            # Record as eligible
            self._history.record_eligible(candidate)
            self._metrics.record_created(
                str(candidate.suggestion_type),
                str(candidate.delivery_mode),
            )

            with self._lock:
                self._last_suggestion = candidate

            # Notify subscribers
            self._notify(candidate)
            log.debug("[SUGGESTION] Eligible: %s conf=%.2f interruptibility=%s",
                      candidate.suggestion_type, candidate.confidence,
                      candidate.interruptibility)
            return candidate

        finally:
            latency_ms = (time.perf_counter() - t0) * 1000
            self._metrics.record_evaluation(latency_ms)

    def dismiss(self, cooldown_key: str) -> None:
        """
        Mark a suggestion as dismissed by the user.
        Escalates cooldown for repeated dismissals.
        """
        self._history.record_dismissed(cooldown_key)
        log.debug("[SUGGESTION] Dismissed: %s (count=%d)",
                  cooldown_key, self._history.dismissal_count(cooldown_key))

    def accept(self, cooldown_key: str) -> None:
        """
        Mark a suggestion as accepted (user took action).
        Reserved for future Conversation layer integration.
        """
        self._history.record_accepted(cooldown_key)

    def last_suggestion(self) -> Suggestion:
        """Return the most recent eligible Suggestion, or SUGGESTION_NONE."""
        with self._lock:
            return self._last_suggestion

    def subscribe_suggestion(self, callback: Callable[[Suggestion], None]) -> None:
        """Register a callback to be called when a new Suggestion becomes eligible."""
        with self._lock:
            self._event_callbacks.append(callback)

    def get_metrics(self) -> Dict:
        return self._metrics.to_dict()

    def reset(self) -> None:
        """Reset state. Primarily for testing."""
        with self._lock:
            self._last_suggestion = SUGGESTION_NONE
            self._event_callbacks.clear()
        self._history.clear()
        self._metrics.reset()

    # ── Internal ──────────────────────────────────────────────────────────────

    def _notify(self, suggestion: Suggestion) -> None:
        with self._lock:
            callbacks = list(self._event_callbacks)
        for cb in callbacks:
            try:
                cb(suggestion)
            except Exception as exc:
                log.debug("[SUGGESTION] Callback error: %s", exc)
