
from __future__ import annotations
import logging, time
from typing import List, Optional
from core.presence.models import (PresenceContext, PresenceEvent, PresenceEventType,
                                  PresenceMode, PresenceState, PrivacyLevel, UserActivityState)
log = logging.getLogger("orbit.presence.context")

class ContextAggregator:
    """Combines Presence state + recent events into a PresenceContext snapshot.
    Output is CONTEXT DATA -- not a suggestion, not a command, not an action."""
    def __init__(self):
        self._previous_app: str = ""
        self._aggregation_count: int = 0
    def aggregate(self, state: PresenceState,
                  events: Optional[List[PresenceEvent]] = None) -> PresenceContext:
        self._aggregation_count += 1
        events = events or []
        transition = self._build_transition(state.active_application, events)
        if state.active_application and state.active_application != self._previous_app:
            if self._previous_app:
                transition = f"{self._previous_app} -> {state.active_application}"
            self._previous_app = state.active_application
        return PresenceContext(
            application=state.active_application, window_title=state.active_window_title,
            user_state=state.user_activity, recent_transition=transition,
            mode=state.mode, privacy_level=state.privacy_level,
            idle_duration_s=state.idle_duration_s, timestamp=time.time())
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
