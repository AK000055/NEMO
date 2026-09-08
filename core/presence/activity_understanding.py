
"""
core/presence/activity_understanding.py
=========================================
NEMO Phase 21B -- Activity Inference Engine

Transforms multi-signal observations into temporally-stable
ActivityHypothesis instances.

Key design properties
---------------------
- Fully deterministic and local: no LLM, no cloud calls.
- Temporal smoothing via exponential moving average (EMA) on confidence.
- Hysteresis: activity type changes only when new candidate exceeds current
  by HYSTERESIS_DELTA (default 0.15), preventing rapid oscillation.
- Debounce: minimum DEBOUNCE_S (default 8s) in new app before activity locks.
- Stability score increases the longer a hypothesis holds unchanged.
- OFF mode: always returns UNKNOWN/0.0 hypothesis.
- Thread-safe.
"""
from __future__ import annotations

import logging
import time
import threading
from typing import Dict, List, Optional, Tuple

from core.presence.activity_models import (
    ActivityHistory, ActivityHypothesis, ActivitySignalType, ActivityTransition,
    ActivityType,
)
from core.presence.activity_signals import (
    aggregate_signals, compute_duration_boost, compute_idle_penalty,
    extract_application_signals, extract_window_title_signals,
)
from core.presence.models import (
    PresenceEvent, PresenceEventType, PresenceMode, PresenceState, PrivacyLevel,
    UserActivityState,
)

log = logging.getLogger("orbit.presence.activity")

# ─────────────────────────────────────────────────────────────────────────────
# Tuning constants
# ─────────────────────────────────────────────────────────────────────────────

EMA_ALPHA        = 0.35   # Exponential moving average alpha (0=slow, 1=instant)
HYSTERESIS_DELTA = 0.15   # Confidence margin required to change activity type
DEBOUNCE_S       = 8.0    # Minimum seconds in new app before locking activity
STABILITY_RATE   = 0.02   # Stability accrual per inference cycle
MAX_CONFIDENCE   = 0.95   # Cap to prevent false certainty
MIN_CONFIDENCE   = 0.05   # Floor for non-UNKNOWN hypotheses


class ActivityUnderstanding:
    """
    Multi-signal, temporally-smoothed activity inference engine.

    Usage
    -----
    au = ActivityUnderstanding()
    hypothesis = au.infer(presence_state, recent_events, mode)

    The engine is stateful: it tracks current activity, confidence EMA,
    and stability across calls.  Call reset() when Presence mode changes
    to OFF, or when a new session starts.

    Security invariants
    -------------------
    - No execute(), open_application(), or process-launch methods.
    - No subprocess usage.
    - No cloud calls; no ModelRouter calls during normal inference.
    - Protected (BLOCKED) context produces no signals.
    """

    def __init__(self, config: Optional[Dict] = None):
        self._config = config or {}
        self._lock = threading.Lock()
        # Current state
        self._current_type: ActivityType = ActivityType.UNKNOWN
        self._ema_confidence: float = 0.0
        self._stability: float = 0.0
        self._started_at: float = time.monotonic()
        self._last_app: str = ""
        self._app_entered_at: float = time.monotonic()
        self._inference_count: int = 0
        self._history = ActivityHistory(maxlen=int(self._config.get("history_maxlen", 50)))
        # Inference timing
        self._last_inference_ts: float = 0.0
        self._last_inference_latency_ms: float = 0.0

    def infer(self,
              state: PresenceState,
              recent_events: Optional[List[PresenceEvent]] = None,
              mode: Optional[PresenceMode] = None) -> ActivityHypothesis:
        """
        Produce a new ActivityHypothesis from the current PresenceState
        and optional recent events.

        Returns UNKNOWN/0.0 when:
          - mode is OFF
          - state.observation_enabled is False
          - no signals are available
        """
        t0 = time.perf_counter()
        mode = mode or state.mode
        if mode == PresenceMode.OFF or not state.observation_enabled:
            h = self._unknown_hypothesis(state)
            with self._lock:
                self._reset_state()
            return h

        recent_events = recent_events or []
        with self._lock:
            result = self._infer_locked(state, recent_events, mode)

        self._last_inference_latency_ms = (time.perf_counter() - t0) * 1000
        return result

    def _infer_locked(self, state: PresenceState,
                      events: List[PresenceEvent],
                      mode: PresenceMode) -> ActivityHypothesis:
        app   = state.active_application or ""
        title = state.active_window_title or ""
        is_blocked = state.privacy_level == PrivacyLevel.BLOCKED

        # Track per-app duration
        now = time.monotonic()
        if app != self._last_app:
            self._last_app = app
            self._app_entered_at = now
        app_duration_s = now - self._app_entered_at

        # ── Signal extraction ─────────────────────────────────────────────
        all_signals = []

        # 1. Application signal
        app_sigs = extract_application_signals(app)
        all_signals.extend(app_sigs)

        # 2. Window title signal (only if SAFE)
        if not is_blocked:
            title_sigs = extract_window_title_signals(title)
            all_signals.extend(title_sigs)

        # 3. Duration boost to top signal
        dur_boost, dur_ev = compute_duration_boost(app_duration_s)
        if dur_boost > 0 and all_signals:
            # Apply boost to the dominant signal
            top_act = all_signals[0][0]
            all_signals.append((top_act, dur_boost,
                                 dur_ev if dur_ev else f"Duration: {app_duration_s:.0f}s"))

        # 4. Event-based signals
        for evt in events[-5:]:
            if evt.event_type == PresenceEventType.WINDOW_CHANGED:
                # Window changed within same app → hints at active work
                if evt.application == app and not is_blocked:
                    # Re-extract title signals from event's title
                    ev_title_sigs = extract_window_title_signals(evt.window_title)
                    all_signals.extend([(a, w * 0.5, ev) for a, w, ev in ev_title_sigs])

        # 5. Aggregate
        aggregated = aggregate_signals(all_signals)

        # ── Find best candidate ───────────────────────────────────────────
        if not aggregated:
            candidate_type = ActivityType.GENERAL_DESKTOP
            candidate_conf = 0.15
            candidate_evidence = ["No specific signals available"]
        else:
            best_act, (best_weight, best_ev) = max(
                aggregated.items(), key=lambda kv: kv[1][0])
            # Normalise weight to 0-1 range (weights are additive, cap at 1.0)
            candidate_conf = min(MAX_CONFIDENCE, best_weight)
            candidate_type = best_act
            candidate_evidence = best_ev[:6]  # cap evidence list

        # ── Debounce: don't lock new app < DEBOUNCE_S ────────────────────
        debounce_s = float(self._config.get("debounce_s", DEBOUNCE_S))
        if app_duration_s < debounce_s and candidate_type != self._current_type:
            # Still in debounce window — keep current type but with reduced conf
            candidate_type = self._current_type if self._current_type != ActivityType.UNKNOWN else candidate_type
            candidate_conf = candidate_conf * (app_duration_s / debounce_s)
            candidate_evidence = [f"Debouncing ({app_duration_s:.1f}s < {debounce_s}s)"] + candidate_evidence[:3]

        # ── Idle penalty ──────────────────────────────────────────────────
        idle_mult = compute_idle_penalty(state.idle_duration_s,
                                         float(self._config.get("idle_threshold_s", 60.0)))
        candidate_conf = candidate_conf * idle_mult

        # ── EMA smoothing on confidence ───────────────────────────────────
        alpha = float(self._config.get("ema_alpha", EMA_ALPHA))
        self._ema_confidence = alpha * candidate_conf + (1 - alpha) * self._ema_confidence

        # ── Hysteresis: change type only if clearly better ────────────────
        hysteresis = float(self._config.get("hysteresis_delta", HYSTERESIS_DELTA))
        if (candidate_type != self._current_type and
                candidate_conf < self._ema_confidence + hysteresis and
                self._current_type != ActivityType.UNKNOWN):
            # Stay with current type
            candidate_type = self._current_type

        # ── Update stability ──────────────────────────────────────────────
        if candidate_type == self._current_type:
            self._stability = min(1.0, self._stability + STABILITY_RATE)
        else:
            self._stability = 0.0
            self._started_at = now
            self._ema_confidence = candidate_conf  # reset EMA on type change

        self._current_type = candidate_type
        self._inference_count += 1

        # ── Source signals ────────────────────────────────────────────────
        sources = []
        if app_sigs:     sources.append(ActivitySignalType.APPLICATION)
        if not is_blocked and len(all_signals) > len(app_sigs):
            sources.append(ActivitySignalType.WINDOW_TITLE)
        if dur_boost > 0: sources.append(ActivitySignalType.DURATION)
        if state.user_activity == UserActivityState.IDLE:
            sources.append(ActivitySignalType.IDLE_STATE)

        # ── Build final hypothesis ────────────────────────────────────────
        final_conf = min(MAX_CONFIDENCE, max(MIN_CONFIDENCE if candidate_type != ActivityType.UNKNOWN else 0.0,
                                              self._ema_confidence))
        hypothesis = ActivityHypothesis(
            activity_type   = candidate_type,
            confidence      = final_conf,
            evidence        = tuple(candidate_evidence),
            started_at      = self._started_at,
            last_updated_at = now,
            duration_s      = now - self._started_at,
            application     = app,
            window_title    = title if not is_blocked else "",
            stability       = self._stability,
            source_signals  = tuple(sources),
        )

        # Record in history (returns transition if type changed)
        self._history.record(hypothesis)
        return hypothesis

    def _unknown_hypothesis(self, state: PresenceState) -> ActivityHypothesis:
        return ActivityHypothesis(
            activity_type   = ActivityType.UNKNOWN,
            confidence      = 0.0,
            evidence        = ("Presence observation disabled",),
            started_at      = time.monotonic(),
            last_updated_at = time.monotonic(),
            duration_s      = 0.0,
            application     = "",
            window_title    = "",
            stability       = 0.0,
            source_signals  = (),
        )

    def _reset_state(self) -> None:
        """Reset internal inference state (call when going to OFF)."""
        self._current_type = ActivityType.UNKNOWN
        self._ema_confidence = 0.0
        self._stability = 0.0
        self._started_at = time.monotonic()
        self._last_app = ""
        self._app_entered_at = time.monotonic()
        self._inference_count = 0

    # ── Public accessors ──────────────────────────────────────────────────────

    def current_hypothesis(self) -> Optional[ActivityHypothesis]:
        """Return the most recent hypothesis from history."""
        return self._history.current()

    def history(self) -> ActivityHistory:
        return self._history

    def recent_transitions(self, n: int = 5) -> List[ActivityTransition]:
        return self._history.recent_transitions(n)

    @property
    def inference_count(self) -> int:
        return self._inference_count

    @property
    def last_inference_latency_ms(self) -> float:
        return self._last_inference_latency_ms

    def reset(self) -> None:
        """Public reset (call when mode changes to OFF or session ends)."""
        with self._lock:
            self._reset_state()
            self._history.clear()
