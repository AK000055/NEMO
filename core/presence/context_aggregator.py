
from __future__ import annotations
import logging, time
from typing import List, Optional
from core.presence.models import (PresenceContext, PresenceEvent, PresenceEventType,
                                  PresenceMode, PresenceState, PrivacyLevel, UserActivityState)
log = logging.getLogger("orbit.presence.context")

class ContextAggregator:
    """Combines Presence state + recent events into a PresenceContext snapshot.
    Phase 21B: also accepts an ActivityHypothesis to populate activity fields.
    Output is CONTEXT DATA -- not a suggestion, not a command, not an action."""
    def __init__(self):
        self._previous_app: str = ""
        self._aggregation_count: int = 0

    def aggregate(self, state: PresenceState,
                  events: Optional[List[PresenceEvent]] = None,
                  hypothesis=None) -> PresenceContext:
        """
        Build a PresenceContext from state + events + optional ActivityHypothesis.

        Parameters
        ----------
        state     : Current PresenceState snapshot.
        events    : Recent PresenceEvents for transition detection.
        hypothesis: Optional ActivityHypothesis (Phase 21B). If None,
                    activity fields default to UNKNOWN/0.0.
        """
        self._aggregation_count += 1
        events = events or []
        transition = self._build_transition(state.active_application, events)
        if state.active_application and state.active_application != self._previous_app:
            if self._previous_app:
                transition = f"{self._previous_app} -> {state.active_application}"
            self._previous_app = state.active_application

        # Phase 21B: extract activity fields from hypothesis (if provided)
        activity_type       = "UNKNOWN"
        activity_confidence = 0.0
        activity_evidence   = []
        activity_duration_s = 0.0
        activity_stability  = 0.0
        if hypothesis is not None:
            activity_type       = str(hypothesis.activity_type)
            activity_confidence = hypothesis.confidence
            activity_evidence   = list(hypothesis.evidence)
            activity_duration_s = hypothesis.duration_s
            activity_stability  = hypothesis.stability

        return PresenceContext(
            application          = state.active_application,
            window_title         = state.active_window_title,
            user_state           = state.user_activity,
            recent_transition    = transition,
            mode                 = state.mode,
            privacy_level        = state.privacy_level,
            idle_duration_s      = state.idle_duration_s,
            timestamp            = time.time(),
            activity_type        = activity_type,
            activity_confidence  = activity_confidence,
            activity_evidence    = activity_evidence,
            activity_duration_s  = activity_duration_s,
            activity_stability   = activity_stability,
        )

    def _build_transition(self, current_app: str, events: List[PresenceEvent]) -> str:
        for evt in events:
            if evt.event_type == PresenceEventType.APPLICATION_ACTIVATED:
                prev = evt.metadata.get("previous_app", "")
                if prev and evt.application:
                    return f"{prev} -> {evt.application}"
        return ""

    def aggregate_empty(self, mode: PresenceMode) -> PresenceContext:
        return PresenceContext(application="", window_title="",
                               user_state=UserActivityState.UNKNOWN, recent_transition="",
                               mode=mode, privacy_level=PrivacyLevel.SAFE,
                               idle_duration_s=0.0, timestamp=time.time())

    @property
    def aggregation_count(self) -> int: return self._aggregation_count
