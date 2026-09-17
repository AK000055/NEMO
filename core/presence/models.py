"""
core/presence/models.py
========================
NEMO Phase 21A — Presence Foundation

Central data models for the Presence subsystem.
Import-safe: zero side effects.

Public types
------------
PresenceMode           — OFF / SIMPLE / LIVE / HYPER (user-facing)
UserActivityState      — ACTIVE / IDLE / UNKNOWN
PrivacyLevel           — SAFE / SENSITIVE / PRIVATE / BLOCKED
ResourceLoadState      — NORMAL / HIGH_LOAD / VERY_HIGH_LOAD
PresenceState          — canonical snapshot of current presence state
PresenceEvent          — normalised event emitted by monitors
PresenceEventType      — canonical event-type string constants
PresenceContext        — aggregated context snapshot (data only, not a command)
PRESENCE_MODE_COMMANDS — canonical voice command registry (single source of truth)
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional


# ─────────────────────────────────────────────────────────────────────────────
# Core enumerations
# ─────────────────────────────────────────────────────────────────────────────

class PresenceMode(str, Enum):
    """
    The four official NEMO Presence modes.

    OFF    — No active desktop presence observation.
    SIMPLE — Lightweight local observation: app/window tracking, activity state.
    LIVE   — Richer observation; foundation for live conversation.
    HYPER  — Higher-frequency observation; foundation for proactive assistance.

    Mode names and string values are identical (str(mode) == mode.value).
    """
    OFF    = "OFF"
    SIMPLE = "SIMPLE"
    LIVE   = "LIVE"
    HYPER  = "HYPER"

    def __str__(self) -> str:
        return self.value

    def is_observing(self) -> bool:
        """True when any active observation is enabled (SIMPLE / LIVE / HYPER)."""
        return self != PresenceMode.OFF


class UserActivityState(str, Enum):
    """Coarse user activity state inferred from desktop events."""
    ACTIVE  = "ACTIVE"
    IDLE    = "IDLE"
    UNKNOWN = "UNKNOWN"

    def __str__(self) -> str:
        return self.value


class PrivacyLevel(str, Enum):
    """
    Privacy classification for screen/window context.

    SAFE      — Context may be aggregated and exposed to downstream consumers.
    SENSITIVE — Context is present but should not be forwarded without review.
    PRIVATE   — Context must not leave the Presence subsystem.
    BLOCKED   — Context must be completely suppressed.
    """
    SAFE      = "SAFE"
    SENSITIVE = "SENSITIVE"
    PRIVATE   = "PRIVATE"
    BLOCKED   = "BLOCKED"

    def __str__(self) -> str:
        return self.value

    def allows_downstream(self) -> bool:
        """Return True only for SAFE context that may flow to downstream consumers."""
        return self == PrivacyLevel.SAFE


class ResourceLoadState(str, Enum):
    """System resource load classification used to throttle observation."""
    NORMAL         = "NORMAL"
    HIGH_LOAD      = "HIGH_LOAD"
    VERY_HIGH_LOAD = "VERY_HIGH_LOAD"

    def __str__(self) -> str:
        return self.value


# ─────────────────────────────────────────────────────────────────────────────
# Presence event types
# ─────────────────────────────────────────────────────────────────────────────

class PresenceEventType:
    """Canonical Presence event-type string constants."""
    APPLICATION_ACTIVATED  = "APPLICATION_ACTIVATED"
    WINDOW_CHANGED         = "WINDOW_CHANGED"
    USER_BECAME_ACTIVE     = "USER_BECAME_ACTIVE"
    USER_BECAME_IDLE       = "USER_BECAME_IDLE"
    APPLICATION_CLOSED     = "APPLICATION_CLOSED"
    SCREEN_CONTEXT_CHANGED = "SCREEN_CONTEXT_CHANGED"
    PRIVACY_STATE_CHANGED  = "PRIVACY_STATE_CHANGED"
    MODE_CHANGED           = "MODE_CHANGED"
    ACTIVITY_CHANGED       = "ACTIVITY_CHANGED"   # Phase 21B: activity type transition
    OPPORTUNITY_DETECTED   = "OPPORTUNITY_DETECTED"  # Phase 21C: opportunity above threshold
    SUGGESTION_READY       = "SUGGESTION_READY"   # Phase 21D: suggestion eligible for future delivery

    ALL: frozenset = frozenset({
        "APPLICATION_ACTIVATED",
        "WINDOW_CHANGED",
        "USER_BECAME_ACTIVE",
        "USER_BECAME_IDLE",
        "APPLICATION_CLOSED",
        "SCREEN_CONTEXT_CHANGED",
        "PRIVACY_STATE_CHANGED",
        "MODE_CHANGED",
        "ACTIVITY_CHANGED",
        "OPPORTUNITY_DETECTED",
        "SUGGESTION_READY",
    })



# ─────────────────────────────────────────────────────────────────────────────
# Voice command registry  (single source of truth)
# ─────────────────────────────────────────────────────────────────────────────

PRESENCE_MODE_COMMANDS: Dict[PresenceMode, List[str]] = {
    PresenceMode.OFF: [
        "turn off",
        "turn yourself off",
        "nemo turn off",
        "go offline",
    ],
    PresenceMode.SIMPLE: [
        "switch to simple mode",
        "go into simple mode",
        "simple mode",
        "go simple",
    ],
    PresenceMode.LIVE: [
        "switch to live mode",
        "go live",
        "go into live mode",
        "live mode",
        "enable live mode",
    ],
    PresenceMode.HYPER: [
        "switch to hyper mode",
        "go into hyper mode",
        "hyper mode",
        "enable hyper mode",
        "go hyper",
    ],
}


def detect_mode_from_command(text: str) -> Optional[PresenceMode]:
    """
    Detect the target PresenceMode from a voice/text command.

    Returns the matching PresenceMode or None.
    Used as fallback after intent router classifies 'presence.mode_switch'.
    """
    import re
    lower = text.lower().strip()
    for mode, commands in PRESENCE_MODE_COMMANDS.items():
        for cmd in commands:
            if cmd in lower:
                return mode
    _patterns = [
        (r"\boff\b",    PresenceMode.OFF),
        (r"\bsimple\b", PresenceMode.SIMPLE),
        (r"\blive\b",   PresenceMode.LIVE),
        (r"\bhyper\b",  PresenceMode.HYPER),
    ]
    for pat, mode in _patterns:
        if re.search(pat, lower):
            return mode
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Data containers  (pure data — no side effects)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PresenceEvent:
    """
    A normalised event emitted by a Presence monitor.

    Events are lightweight and carry only the minimum state needed to
    understand what changed.  They are NOT commands or actions.
    """
    event_type:    str
    timestamp:     float
    application:   str           = ""
    window_title:  str           = ""
    mode:          PresenceMode  = PresenceMode.OFF
    privacy_level: PrivacyLevel  = PrivacyLevel.SAFE
    metadata:      Dict          = field(default_factory=dict)
    event_id:      str           = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def to_dict(self) -> Dict:
        return {
            "event_id":      self.event_id,
            "event_type":    self.event_type,
            "timestamp":     self.timestamp,
            "application":   self.application,
            "window_title":  self.window_title,
            "mode":          str(self.mode),
            "privacy_level": str(self.privacy_level),
            "metadata":      self.metadata,
        }

    def __repr__(self) -> str:
        return (
            f"PresenceEvent({self.event_type!r}, "
            f"app={self.application!r}, "
            f"mode={self.mode})"
        )


@dataclass
class PresenceState:
    """
    Complete snapshot of the current Presence subsystem state.

    This is the canonical state object — not duplicated across modules.
    All state queries go through PresenceEngine.get_state().
    """
    mode:                PresenceMode       = PresenceMode.OFF
    observation_enabled: bool               = False
    active_application:  str               = ""
    active_window_title: str               = ""
    user_activity:       UserActivityState  = UserActivityState.UNKNOWN
    idle_duration_s:     float             = 0.0
    last_activity_ts:    float             = field(default_factory=time.time)
    last_event_ts:       float             = field(default_factory=time.time)
    privacy_level:       PrivacyLevel      = PrivacyLevel.SAFE
    resource_state:      ResourceLoadState = ResourceLoadState.NORMAL
    session_id:          str               = field(default_factory=lambda: uuid.uuid4().hex[:16])
    context_summary:     str               = "No context"
    updated_at:          float             = field(default_factory=time.time)

    def to_dict(self) -> Dict:
        return {
            "mode":                str(self.mode),
            "observation_enabled": self.observation_enabled,
            "active_application":  self.active_application,
            "active_window_title": self.active_window_title,
            "user_activity":       str(self.user_activity),
            "idle_duration_s":     round(self.idle_duration_s, 1),
            "last_activity_ts":    self.last_activity_ts,
            "last_event_ts":       self.last_event_ts,
            "privacy_level":       str(self.privacy_level),
            "resource_state":      str(self.resource_state),
            "session_id":          self.session_id,
            "context_summary":     self.context_summary,
            "updated_at":          self.updated_at,
        }

    def __repr__(self) -> str:
        return (
            f"PresenceState(mode={self.mode}, "
            f"app={self.active_application!r}, "
            f"activity={self.user_activity})"
        )


@dataclass
class PresenceContext:
    """
    Aggregated context snapshot produced by ContextAggregator.

    This is CONTEXT DATA — not a suggestion, not a command, not an action.
    It represents what the user appears to be doing right now.

    Phase 21A fields: application, window_title, user_state, recent_transition,
                      mode, privacy_level, idle_duration_s, timestamp
    Phase 21B fields: activity_type, activity_confidence, activity_evidence,
                      activity_duration_s, activity_stability
                      (all optional with safe defaults for backward compat)
    """
    application:          str               = ""
    window_title:         str               = ""
    user_state:           UserActivityState = UserActivityState.UNKNOWN
    recent_transition:    str               = ""
    mode:                 PresenceMode      = PresenceMode.OFF
    privacy_level:        PrivacyLevel      = PrivacyLevel.SAFE
    idle_duration_s:      float             = 0.0
    timestamp:            float             = field(default_factory=time.time)
    # Phase 21B — Activity Understanding fields
    activity_type:        str               = "UNKNOWN"   # ActivityType str value
    activity_confidence:  float             = 0.0
    activity_evidence:    List[str]         = field(default_factory=list)
    activity_duration_s:  float             = 0.0
    activity_stability:   float             = 0.0

    def to_dict(self) -> Dict:
        return {
            "application":         self.application,
            "window_title":        self.window_title,
            "user_state":          str(self.user_state),
            "recent_transition":   self.recent_transition,
            "mode":                str(self.mode),
            "privacy_level":       str(self.privacy_level),
            "idle_duration_s":     round(self.idle_duration_s, 1),
            "timestamp":           self.timestamp,
            "activity_type":       self.activity_type,
            "activity_confidence": round(self.activity_confidence, 3),
            "activity_evidence":   self.activity_evidence,
            "activity_duration_s": round(self.activity_duration_s, 1),
            "activity_stability":  round(self.activity_stability, 3),
        }

    def __repr__(self) -> str:
        return (
            f"PresenceContext(app={self.application!r}, "
            f"activity={self.activity_type}, "
            f"conf={self.activity_confidence:.2f}, "
            f"mode={self.mode})"
        )
