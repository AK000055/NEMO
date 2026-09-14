"""
core/presence/opportunity_detector.py
========================================
NEMO Phase 21C — Opportunity Detector

Orchestrates rule evaluation, mode policy, cooldown, and history.

Design contract
---------------
- detect() is the single entry point; called from PresenceEngine._loop().
- No new daemon threads — uses the existing PresenceEngine observation cadence.
- No LLM calls. No network. No subprocess. No screen capture.
- OFF mode → always returns OPPORTUNITY_NONE.
- BLOCKED privacy → always returns OPPORTUNITY_NONE.
- SIMPLE mode applies a higher confidence floor.
- HYPER mode applies a lower confidence floor, preserving all safety invariants.
- Thread-safe: detect() may be called from the PresenceEngine thread;
  dismiss() may be called from any thread.

Performance target: < 5ms average (all rules are pure Python, no I/O).

Security invariants
-------------------
- No execute(), no open_application(), no subprocess.
- No ModelRouter calls.
- No cloud / network calls.
- Does not modify User Intelligence.
- Does not modify ActivityUnderstanding.
- Does not create uncontrolled background threads.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from core.presence.models import PresenceMode, PresenceState, PrivacyLevel
from core.presence.opportunity_history import OpportunityHistory
from core.presence.opportunity_metrics import OpportunityMetrics
from core.presence.opportunity_models import (
    OPPORTUNITY_NONE, Opportunity, OpportunityType, MAX_OPPORTUNITY_CONFIDENCE,
)
from core.presence.opportunity_rules import ALL_RULES
from core.presence.task_context import TaskContext

log = logging.getLogger("orbit.presence.opportunity")

# Default configuration for opportunity detection
_DEFAULT_OPPORTUNITY_CONFIG: Dict[str, Any] = {
    "enabled":                       True,
    "min_confidence":                 0.50,
    "simple_mode_min_confidence":     0.75,
    "hyper_mode_confidence_reduction": 0.15,
    "cooldown_seconds":               300,
    "dismissed_cooldown_seconds":     900,
    "max_history":                    100,
    "max_opportunities_per_window":   3,
    "min_activity_duration_s":        90.0,
    "min_stability":                  0.20,
    "idle_suppression_threshold_s":   60.0,
}


def _default_config() -> Dict[str, Any]:
    return {"opportunity_detection": dict(_DEFAULT_OPPORTUNITY_CONFIG)}


class OpportunityDetector:
    """
    Main opportunity detector for Phase 21C.

    Call detect(task_ctx, state) from the PresenceEngine observation loop.
    The result is an Opportunity (data only) or OPPORTUNITY_NONE.

    Thread safety
    -------------
    detect() is called from the PresenceEngine thread.
    dismiss() may be called from any thread.
    Both acquire self._lock for state access.
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._config = config or _default_config()
        self._lock = threading.Lock()
        self._history = OpportunityHistory(self._config)
        self._metrics = OpportunityMetrics()
        self._last_opportunity: Opportunity = OPPORTUNITY_NONE
        self._event_callbacks: List[Callable[[Opportunity], None]] = []

    # ── Public API ────────────────────────────────────────────────────────────

    def detect(
        self,
        task_ctx: TaskContext,
        state: PresenceState,
    ) -> Opportunity:
        """
        Run opportunity detection for the current context snapshot.

        Returns an Opportunity (possibly OPPORTUNITY_NONE).
        Never raises — errors are logged and OPPORTUNITY_NONE is returned.

        Parameters
        ----------
        task_ctx : TaskContext
            Current task context from TaskContextManager.
        state : PresenceState
            Current presence state from PresenceEngine.
        """
        t0 = time.perf_counter()
        try:
            opp = self._detect_internal(task_ctx, state)
        except Exception as exc:
            log.debug("[OPP] detect() error: %s", exc)
            opp = OPPORTUNITY_NONE
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000
            self._metrics.record_detection_cycle(elapsed_ms)

        return opp

    def dismiss(self, cooldown_key: str) -> None:
        """
        Mark an opportunity as dismissed by the user.

        The cooldown key can be obtained from opportunity.cooldown_key.
        Dismissed opportunities have a longer cooldown.
        """
        self._history.record_dismissed(cooldown_key)
        log.debug("[OPP] Dismissed: %s", cooldown_key)

    def get_metrics(self) -> Dict:
        """Return a copy of current metrics."""
        return self._metrics.to_dict()

    def last_opportunity(self) -> Opportunity:
        """Return the most recent non-NONE opportunity (or OPPORTUNITY_NONE)."""
        with self._lock:
            return self._last_opportunity

    def reset(self) -> None:
        """Reset history, cooldowns, and metrics. Primarily for testing."""
        self._history.clear()
        self._metrics.reset()
        with self._lock:
            self._last_opportunity = OPPORTUNITY_NONE

    def subscribe_opportunity(self, callback: Callable[[Opportunity], None]) -> None:
        """Subscribe to opportunity detection events (called on non-NONE results)."""
        with self._lock:
            self._event_callbacks.append(callback)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _detect_internal(
        self,
        task_ctx: TaskContext,
        state: PresenceState,
    ) -> Opportunity:
        """Core detection logic."""
        cfg = self._config.get("opportunity_detection", {})

        # ── Gate: OFF mode ────────────────────────────────────────────────────
        if state.mode == PresenceMode.OFF:
            return OPPORTUNITY_NONE

        # ── Gate: detection disabled ──────────────────────────────────────────
        if not cfg.get("enabled", True):
            return OPPORTUNITY_NONE

        # ── Gate: blocked privacy context ─────────────────────────────────────
        if state.privacy_level == PrivacyLevel.BLOCKED:
            self._metrics.record_suppressed()
            return OPPORTUNITY_NONE

        # ── Compute mode-adjusted confidence floor ────────────────────────────
        base_floor = float(cfg.get("min_confidence", 0.50))
        mode = state.mode
        if mode == PresenceMode.SIMPLE:
            confidence_floor = float(cfg.get("simple_mode_min_confidence", 0.75))
        elif mode == PresenceMode.HYPER:
            reduction = float(cfg.get("hyper_mode_confidence_reduction", 0.15))
            confidence_floor = max(0.30, base_floor - reduction)
        else:
            confidence_floor = base_floor

        # ── Evaluate all rules ────────────────────────────────────────────────
        candidates: List[Opportunity] = []
        for rule_fn in ALL_RULES:
            try:
                result = rule_fn(task_ctx, state, self._config)
                self._metrics.record_evaluated()
                if result is not None and not result.is_none():
                    candidates.append(result)
            except Exception as exc:
                log.debug("[OPP] Rule %s error: %s", rule_fn.__name__, exc)

        if not candidates:
            self._metrics.record_suppressed()
            return OPPORTUNITY_NONE

        # ── Apply confidence floor ────────────────────────────────────────────
        above_floor = [c for c in candidates if c.confidence >= confidence_floor]
        if not above_floor:
            self._metrics.record_suppressed()
            return OPPORTUNITY_NONE

        # ── Sort by confidence (highest first) ────────────────────────────────
        above_floor.sort(key=lambda o: o.confidence, reverse=True)

        # ── Apply cooldown / deduplication ────────────────────────────────────
        selected: Optional[Opportunity] = None
        for candidate in above_floor:
            if self._history.is_in_cooldown(candidate.cooldown_key):
                self._metrics.record_deduplicated()
                log.debug("[OPP] Cooled down: %s", candidate.cooldown_key)
                continue
            selected = candidate
            break

        if selected is None:
            return OPPORTUNITY_NONE

        # ── Record + emit ────────────────────────────────────────────────────
        self._history.record(selected)
        self._metrics.record_created(str(selected.opportunity_type))
        with self._lock:
            self._last_opportunity = selected

        log.info(
            "[OPP] %s conf=%.2f priority=%s interruptibility=%s",
            selected.opportunity_type,
            selected.confidence,
            selected.priority,
            selected.interruptibility,
        )

        # Notify subscribers (non-blocking; errors are swallowed)
        callbacks = []
        with self._lock:
            callbacks = list(self._event_callbacks)
        for cb in callbacks:
            try:
                cb(selected)
            except Exception as exc:
                log.debug("[OPP] Subscriber error: %s", exc)

        return selected

    def __repr__(self) -> str:
        return (f"OpportunityDetector("
                f"cycles={self._metrics.detection_cycles}, "
                f"created={self._metrics.opportunities_created})")
