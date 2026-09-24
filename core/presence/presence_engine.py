
from __future__ import annotations
import logging, threading, time, uuid
from typing import Any, Callable, Dict, List, Optional
from core.presence.models import (PresenceContext, PresenceEvent, PresenceEventType,
    PresenceMode, PresenceState, PrivacyLevel, ResourceLoadState, UserActivityState)
log = logging.getLogger("orbit.presence")

class PresenceEngine:
    """Central Presence orchestrator. Single background observation thread.
    All sub-monitors are lazy-loaded on first use.

    Safety invariants (Phase 21A/21B):
      1. Never calls open_application() or any execution function.
      2. Never sends data to any cloud provider directly.
      3. Never bypasses ModelRouter.
      4. Never bypasses UniversalDesktopAgent.
      5. OFF mode immediately stops all observation.
      6. autonomous_actions_enabled is always False.
      7. No subprocess usage in Presence subsystem.
    """
    def __init__(self, config: Optional[Dict[str, Any]] = None):
        self._config = config or {}
        self._lock = threading.RLock()
        self._mode: PresenceMode = PresenceMode.OFF
        # Sub-components (lazy-loaded)
        self._privacy_policy = None; self._resource_policy = None
        self._window_monitor = None; self._screen_monitor = None
        self._activity_tracker = None; self._event_monitor = None
        self._context_aggregator = None; self._metrics = None
        # Phase 21B components (lazy-loaded)
        self._activity_understanding = None
        self._task_context_manager = None
        # Phase 21C components (lazy-loaded)
        self._opportunity_detector = None
        # Phase 21D components (lazy-loaded)
        self._suggestion_engine = None
        # State
        self._state = PresenceState(mode=PresenceMode.OFF)
        self._context = PresenceContext(mode=PresenceMode.OFF)
        # Thread
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._running: bool = False
        self._last_agg_ts: float = 0.0
        self._last_poll_ts: float = 0.0
        self._apply_config(self._config)

    def _apply_config(self, config: Dict[str, Any]) -> None:
        self._config = config or {}
        self._idle_threshold_s: float = float(self._config.get("idle_threshold_s", 60.0))
        self._autonomous_actions_enabled: bool = False  # always False in Phase 21A/21B

    # Lazy accessors
    def _get_privacy_policy(self):
        if self._privacy_policy is None:
            from core.presence.privacy_policy import PrivacyPolicy
            self._privacy_policy = PrivacyPolicy(self._config)
        return self._privacy_policy
    def _get_resource_policy(self):
        if self._resource_policy is None:
            from core.presence.resource_policy import ResourcePolicy
            self._resource_policy = ResourcePolicy(self._config)
        return self._resource_policy
    def _get_window_monitor(self):
        if self._window_monitor is None:
            from core.presence.window_monitor import WindowMonitor
            self._window_monitor = WindowMonitor(privacy_policy=self._get_privacy_policy())
        return self._window_monitor
    def _get_screen_monitor(self):
        if self._screen_monitor is None:
            from core.presence.screen_monitor import ScreenMonitor
            self._screen_monitor = ScreenMonitor(privacy_policy=self._get_privacy_policy())
        return self._screen_monitor
    def _get_activity_tracker(self):
        if self._activity_tracker is None:
            from core.presence.activity_tracker import ActivityTracker
            self._activity_tracker = ActivityTracker(idle_threshold_s=self._idle_threshold_s)
        return self._activity_tracker
    def _get_event_monitor(self):
        if self._event_monitor is None:
            from core.presence.event_monitor import EventMonitor
            self._event_monitor = EventMonitor()
        return self._event_monitor
    def _get_context_aggregator(self):
        if self._context_aggregator is None:
            from core.presence.context_aggregator import ContextAggregator
            self._context_aggregator = ContextAggregator()
        return self._context_aggregator
    def _get_metrics(self):
        if self._metrics is None:
            from core.presence.metrics import PresenceMetrics
            self._metrics = PresenceMetrics()
        return self._metrics

    def _get_activity_understanding(self):
        if self._activity_understanding is None:
            from core.presence.activity_understanding import ActivityUnderstanding
            self._activity_understanding = ActivityUnderstanding(self._config)
        return self._activity_understanding

    def _get_task_context_manager(self):
        if self._task_context_manager is None:
            from core.presence.task_context import TaskContextManager
            self._task_context_manager = TaskContextManager(self._config)
        return self._task_context_manager

    def _get_opportunity_detector(self):
        if self._opportunity_detector is None:
            from core.presence.opportunity_detector import OpportunityDetector
            self._opportunity_detector = OpportunityDetector(self._config)
        return self._opportunity_detector

    def _get_suggestion_engine(self):
        if self._suggestion_engine is None:
            from core.presence.suggestion_engine import SuggestionEngine
            self._suggestion_engine = SuggestionEngine(self._config)
        return self._suggestion_engine

    # Public API
    @property
    def mode(self) -> PresenceMode:
        with self._lock: return self._mode

    def set_mode(self, mode: PresenceMode) -> PresenceEvent:
        """Switch presence mode. Thread-safe, immediate effect."""
        with self._lock:
            previous_mode = self._mode
            self._mode = mode
        event = PresenceEvent(event_type=PresenceEventType.MODE_CHANGED,
                              timestamp=time.time(), mode=mode,
                              privacy_level=PrivacyLevel.SAFE,
                              metadata={"previous_mode": str(previous_mode)})
        try:
            self._get_event_monitor().publish(event)
            self._get_metrics().record_mode_switch()
        except Exception: pass
        if mode == PresenceMode.OFF:
            self._stop_event.set()
            log.info("[PRESENCE] Mode: %s -> OFF. Observation disabled.", previous_mode)
        else:
            self._stop_event.clear()
            if not self._running: self.start()
            log.info("[PRESENCE] Mode: %s -> %s.", previous_mode, mode)
        with self._lock:
            self._state.mode = mode
            self._state.observation_enabled = mode.is_observing()
            self._state.updated_at = time.time()
        return event

    def start(self) -> None:
        """Start observation thread. Safe to call multiple times."""
        with self._lock:
            if self._running or self._mode == PresenceMode.OFF: return
            self._running = True
            self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="nemo-presence", daemon=True)
        self._thread.start()
        log.info("[PRESENCE] Observation thread started (mode=%s).", self._mode)

    def stop(self) -> None:
        """Stop observation thread. Blocks until thread exits (max 5s)."""
        self._stop_event.set()
        with self._lock: self._running = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5.0)
        log.info("[PRESENCE] Observation thread stopped.")

    def get_state(self) -> PresenceState:
        with self._lock: return self._state

    def get_context(self) -> PresenceContext:
        with self._lock: return self._context

    def subscribe(self, callback: Callable[[PresenceEvent], None]) -> None:
        self._get_event_monitor().subscribe(callback)

    def unsubscribe(self, callback: Callable[[PresenceEvent], None]) -> None:
        self._get_event_monitor().unsubscribe(callback)

    def get_metrics(self) -> Dict:
        try: return self._get_metrics().to_dict()
        except Exception: return {}

    def get_activity(self):
        """Return the current ActivityHypothesis, or None if inference unavailable."""
        try:
            au = self._get_activity_understanding()
            return au.current_hypothesis()
        except Exception:
            return None

    def get_task_context(self):
        """Return the current TaskContext, or None if unavailable."""
        try:
            tcm = self._get_task_context_manager()
            return tcm.current()
        except Exception:
            return None

    def get_opportunity(self):
        """Return the most recent Opportunity, or OPPORTUNITY_NONE if unavailable.

        Phase 21C. Opportunity is advisory data only — NOT an action.
        """
        try:
            od = self._get_opportunity_detector()
            return od.last_opportunity()
        except Exception:
            from core.presence.opportunity_models import OPPORTUNITY_NONE
            return OPPORTUNITY_NONE

    def get_suggestion(self):
        """Return the most recent eligible Suggestion, or SUGGESTION_NONE if unavailable.

        Phase 21D. Suggestion is advisory data only — NOT an action.
        No delivery occurs in Phase 21D. The future Conversation layer
        will handle actual delivery to the user.
        """
        try:
            se = self._get_suggestion_engine()
            return se.last_suggestion()
        except Exception:
            from core.presence.suggestion_models import SUGGESTION_NONE
            return SUGGESTION_NONE

    def dismiss(self, cooldown_key: str) -> None:
        """Record user dismissal into the authoritative SuggestionHistory.

        Delegates to SuggestionEngine.dismiss() which records the dismissal
        with escalating cooldown in the authoritative SuggestionHistory.

        Phase 21E-D Slice 2A — Authoritative History Bridge.

        This method is exception-safe: if the underlying SuggestionEngine is
        unavailable or raises, the error is logged and the caller is not
        affected.

        Parameters
        ----------
        cooldown_key : str
            The suggestion cooldown key to dismiss (e.g. ``"CODING:BREAK"``).
        """
        try:
            se = self._get_suggestion_engine()
            se.dismiss(cooldown_key)
        except Exception as exc:
            log.debug("[PRESENCE] dismiss() error: %s", exc)

    def accept(self, cooldown_key: str) -> None:
        """Record user acceptance into the authoritative SuggestionHistory.

        Delegates to SuggestionEngine.accept() which records the acceptance
        in the authoritative SuggestionHistory.  Currently a no-op in the
        underlying history (accepted suggestions do not add extra cooldown),
        but the write path is established for future use.

        Phase 21E-D Slice 2A — Authoritative History Bridge.

        This method is exception-safe: if the underlying SuggestionEngine is
        unavailable or raises, the error is logged and the caller is not
        affected.

        Parameters
        ----------
        cooldown_key : str
            The suggestion cooldown key to accept.
        """
        try:
            se = self._get_suggestion_engine()
            se.accept(cooldown_key)
        except Exception as exc:
            log.debug("[PRESENCE] accept() error: %s", exc)

    def status(self) -> Dict:
        s = self.get_state()
        d = {
            "mode":               str(s.mode),
            "observation":        "enabled" if s.observation_enabled else "disabled",
            "application":        s.active_application or "(none)",
            "window":             s.active_window_title or "(none)",
            "user_activity":      str(s.user_activity),
            "idle_s":             round(s.idle_duration_s, 0),
            "privacy":            str(s.privacy_level),
            "resource_state":     str(s.resource_state),
            "autonomous_actions": self._autonomous_actions_enabled,
        }
        # Phase 21B: add activity understanding fields
        try:
            ctx = self.get_context()
            d["activity_type"]       = ctx.activity_type
            d["activity_confidence"] = round(ctx.activity_confidence, 2)
            d["activity_duration_s"] = round(ctx.activity_duration_s, 0)
            d["activity_stability"]  = round(ctx.activity_stability, 2)
        except Exception:
            d["activity_type"]       = "UNKNOWN"
            d["activity_confidence"] = 0.0
            d["activity_duration_s"] = 0.0
            d["activity_stability"]  = 0.0
        # Phase 21C: add opportunity fields
        try:
            opp = self.get_opportunity()
            d["opportunity"] = {
                "type":            str(opp.opportunity_type),
                "confidence":      round(opp.confidence, 2),
                "priority":        str(opp.priority),
                "interruptibility": str(opp.interruptibility),
            }
        except Exception:
            d["opportunity"] = {
                "type": "NONE", "confidence": 0.0,
                "priority": "NONE", "interruptibility": "NEVER",
            }
        # Phase 21D: add suggestion fields
        try:
            sug = self.get_suggestion()
            d["suggestion"] = {
                "type":            str(sug.suggestion_type),
                "confidence":      round(sug.confidence, 2),
                "priority":        str(sug.priority),
                "delivery_mode":   str(sug.delivery_mode),
                "interruptibility": str(sug.interruptibility),
                "intent_source":   str(sug.intent_source),
            }
        except Exception:
            d["suggestion"] = {
                "type": "NONE", "confidence": 0.0, "priority": "NONE",
                "delivery_mode": "SILENT", "interruptibility": "NEVER",
                "intent_source": "INFERRED",
            }
        return d


    def _loop(self) -> None:
        """Background observation loop (daemon thread nemo-presence)."""
        log.debug("[PRESENCE] Loop started.")
        privacy  = self._get_privacy_policy()
        resource = self._get_resource_policy()
        window   = self._get_window_monitor()
        activity = self._get_activity_tracker()
        events   = self._get_event_monitor()
        agg      = self._get_context_aggregator()
        metrics  = self._get_metrics()
        # Phase 21B components
        au  = self._get_activity_understanding()
        tcm = self._get_task_context_manager()
        # Phase 21C components
        od  = self._get_opportunity_detector()
        # Phase 21D components
        se  = self._get_suggestion_engine()
        sleep_s = 0.5
        _prev_activity_type = "UNKNOWN"
        while not self._stop_event.is_set():
            try:
                mode = self.mode
                if mode == PresenceMode.OFF: break
                try:
                    import psutil
                    cpu = psutil.cpu_percent(interval=None)
                except Exception:
                    cpu = 0.0
                throttle   = resource.get_throttle(mode, cpu)
                load_state = resource.classify_load(cpu)
                now = time.monotonic()
                # ── Window polling ────────────────────────────────────────────
                if (now - self._last_poll_ts) >= throttle.window_poll_s:
                    self._last_poll_ts = now
                    metrics.record_window_poll()
                    try:
                        app, title = window.get_active_window()
                        priv_level = privacy.classify(app, title)
                        if priv_level == PrivacyLevel.BLOCKED:
                            metrics.record_privacy_block()
                            title = privacy.filter_window_title(title, priv_level)
                        evt = window.poll(mode=mode, privacy_level=priv_level)
                        if evt is not None:
                            activity.record_event(evt)
                            events.publish(evt)
                            metrics.record_event_published()
                        with self._lock:
                            self._state.active_application  = app
                            self._state.active_window_title = privacy.filter_window_title(title, priv_level)
                            self._state.privacy_level       = priv_level
                            self._state.resource_state      = load_state
                            self._state.user_activity       = activity.get_state()
                            self._state.idle_duration_s     = activity.idle_duration_s()
                            self._state.last_activity_ts    = activity.last_activity_timestamp()
                            self._state.updated_at          = time.time()
                    except Exception as e:
                        metrics.record_error()
                        log.debug("[PRESENCE] Poll error: %s", e)
                # ── Context aggregation + Activity inference ───────────────────
                if (now - self._last_agg_ts) >= throttle.context_agg_s:
                    self._last_agg_ts = now
                    metrics.record_context_aggregation()
                    try:
                        recent     = events.recent_events(5)
                        with self._lock: state_snap = self._state
                        # Phase 21B: run activity inference
                        hypothesis = au.infer(state_snap, recent, mode)
                        metrics.record_activity_inference(au.last_inference_latency_ms)
                        metrics.record_confidence_update()
                        # Emit ACTIVITY_CHANGED event if type changed
                        new_act = str(hypothesis.activity_type)
                        if new_act != _prev_activity_type and _prev_activity_type != "UNKNOWN":
                            act_evt = PresenceEvent(
                                event_type    = PresenceEventType.ACTIVITY_CHANGED,
                                timestamp     = time.time(),
                                application   = state_snap.active_application,
                                window_title  = state_snap.active_window_title,
                                mode          = mode,
                                privacy_level = state_snap.privacy_level,
                                metadata      = {
                                    "previous_activity": _prev_activity_type,
                                    "new_activity":      new_act,
                                    "confidence":        round(hypothesis.confidence, 3),
                                },
                            )
                            events.publish(act_evt)
                            metrics.record_event_published()
                            metrics.record_activity_change()
                            log.info("[PRESENCE] Activity: %s -> %s (conf=%.2f)",
                                     _prev_activity_type, new_act, hypothesis.confidence)
                        _prev_activity_type = new_act
                        # Build task context
                        task_ctx = tcm.build(state_snap, hypothesis,
                                             au.recent_transitions(5))
                        metrics.record_context_update()
                        # Phase 21C: opportunity detection
                        try:
                            opp = od.detect(task_ctx, state_snap)
                            if not opp.is_none():
                                opp_evt = PresenceEvent(
                                    event_type    = PresenceEventType.OPPORTUNITY_DETECTED,
                                    timestamp     = time.time(),
                                    application   = state_snap.active_application,
                                    window_title  = state_snap.active_window_title,
                                    mode          = mode,
                                    privacy_level = state_snap.privacy_level,
                                    metadata      = {
                                        "opportunity_type": str(opp.opportunity_type),
                                        "confidence":       round(opp.confidence, 3),
                                        "priority":         str(opp.priority),
                                        "task_id":          opp.task_id,
                                    },
                                )
                                events.publish(opp_evt)
                                metrics.record_event_published()
                        except Exception as opp_exc:
                            log.debug("[PRESENCE] Opportunity detection error: %s", opp_exc)
                        # Phase 21D: suggestion evaluation
                        # SUGGESTION_READY is emitted only when a NEW suggestion
                        # crosses the eligibility threshold — never every cycle.
                        try:
                            sug = se.evaluate(opp, task_ctx, state_snap)
                            if not sug.is_none():
                                sug_evt = PresenceEvent(
                                    event_type    = PresenceEventType.SUGGESTION_READY,
                                    timestamp     = time.time(),
                                    application   = state_snap.active_application,
                                    window_title  = state_snap.active_window_title,
                                    mode          = mode,
                                    privacy_level = state_snap.privacy_level,
                                    metadata      = {
                                        "suggestion_type": str(sug.suggestion_type),
                                        "confidence":      round(sug.confidence, 3),
                                        "priority":        str(sug.priority),
                                        "delivery_mode":   str(sug.delivery_mode),
                                        "task_id":         sug.task_id,
                                    },
                                )
                                events.publish(sug_evt)
                                metrics.record_event_published()
                        except Exception as sug_exc:
                            log.debug("[PRESENCE] Suggestion evaluation error: %s", sug_exc)
                        # Aggregate context (with hypothesis)
                        ctx = agg.aggregate(state_snap, recent, hypothesis)
                        with self._lock:
                            self._context = ctx
                            self._state.context_summary = (
                                f"{ctx.application} [{ctx.activity_type}] "
                                f"conf={ctx.activity_confidence:.2f}"
                                if ctx.application else "No context")
                            self._state.last_event_ts = time.time()
                    except Exception as e:
                        metrics.record_error()
                        log.debug("[PRESENCE] Agg/inference error: %s", e)
            except Exception as e:
                if self._metrics: self._metrics.record_error()
                log.debug("[PRESENCE] Loop error: %s", e)
            self._stop_event.wait(timeout=sleep_s)
        with self._lock: self._running = False
        # Reset activity state on loop exit
        try:
            au.reset()
            tcm.reset_session()
        except Exception:
            pass
        log.debug("[PRESENCE] Loop exited.")
