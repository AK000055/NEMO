
"""
core/presence/__init__.py
===========================
NEMO Phase 21A/21B -- Presence Foundation + Activity Intelligence

Public API + module-level singleton PRESENCE_ENGINE.

Quick start
-----------
  from core.presence import PRESENCE_ENGINE, PresenceMode
  PRESENCE_ENGINE.set_mode(PresenceMode.SIMPLE)
  state    = PRESENCE_ENGINE.get_state()
  activity = PRESENCE_ENGINE.get_activity()   # Phase 21B ActivityHypothesis
  PRESENCE_ENGINE.set_mode(PresenceMode.OFF)

Security invariants
-------------------
  SCREEN_DATA_CLOUD_UPLOAD = False          (always)
  autonomous_actions_enabled = False        (Phase 21A/21B)
  Presence cannot call open_application()   (observation only)
  Presence cannot bypass ModelRouter        (no direct cloud calls)
  Presence cannot bypass UniversalDesktopAgent
"""
from core.presence.models import (
    PresenceMode, PresenceState, PresenceEvent, PresenceContext,
    PresenceEventType, PrivacyLevel, UserActivityState, ResourceLoadState,
    PRESENCE_MODE_COMMANDS, detect_mode_from_command,
)
from core.presence.privacy_policy import PrivacyPolicy, SCREEN_DATA_CLOUD_UPLOAD
from core.presence.resource_policy import ResourcePolicy, ObservationThrottle
from core.presence.presence_engine import PresenceEngine
# Phase 21B exports
from core.presence.activity_models import (
    ActivityType, ActivityHypothesis, ActivityTransition, ActivityHistory,
)
from core.presence.activity_understanding import ActivityUnderstanding
from core.presence.task_context import TaskContext, TaskContextManager

# Module-level singleton -- import this, never instantiate directly
PRESENCE_ENGINE: PresenceEngine = PresenceEngine()

__all__ = [
    # Core
    "PRESENCE_ENGINE", "PresenceEngine",
    "PresenceMode", "PresenceState", "PresenceEvent", "PresenceContext",
    "PresenceEventType", "PrivacyLevel", "UserActivityState", "ResourceLoadState",
    "PRESENCE_MODE_COMMANDS", "detect_mode_from_command",
    "PrivacyPolicy", "SCREEN_DATA_CLOUD_UPLOAD",
    "ResourcePolicy", "ObservationThrottle",
    # Phase 21B
    "ActivityType", "ActivityHypothesis", "ActivityTransition", "ActivityHistory",
    "ActivityUnderstanding", "TaskContext", "TaskContextManager",
]
