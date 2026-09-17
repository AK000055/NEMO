
"""
core/presence/__init__.py
===========================
NEMO Phase 21A/21B/21C/21D -- Presence Foundation + Activity Intelligence
                             + Opportunity Detection + Suggestion Intelligence

Public API + module-level singleton PRESENCE_ENGINE.

Quick start
-----------
  from core.presence import PRESENCE_ENGINE, PresenceMode
  PRESENCE_ENGINE.set_mode(PresenceMode.SIMPLE)
  state    = PRESENCE_ENGINE.get_state()
  activity = PRESENCE_ENGINE.get_activity()    # Phase 21B ActivityHypothesis
  opp      = PRESENCE_ENGINE.get_opportunity() # Phase 21C Opportunity
  sug      = PRESENCE_ENGINE.get_suggestion()  # Phase 21D Suggestion
  PRESENCE_ENGINE.set_mode(PresenceMode.OFF)

Security invariants
-------------------
  SCREEN_DATA_CLOUD_UPLOAD = False          (always)
  autonomous_actions_enabled = False        (Phase 21A/21B)
  Presence cannot call open_application()   (observation only)
  Presence cannot bypass ModelRouter        (no direct cloud calls)
  Presence cannot bypass UniversalDesktopAgent
  Opportunity is advisory data only         (Phase 21C)
  Suggestion is advisory data only          (Phase 21D)
  requires_user_confirmation = True         (always enforced)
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
# Phase 21C exports
from core.presence.opportunity_models import (
    OpportunityType, OpportunityPriority, Interruptibility, OpportunitySource,
    Opportunity, OPPORTUNITY_NONE, MAX_OPPORTUNITY_CONFIDENCE,
)
from core.presence.opportunity_detector import OpportunityDetector
from core.presence.opportunity_history import OpportunityHistory
from core.presence.opportunity_metrics import OpportunityMetrics
# Phase 21D exports
from core.presence.suggestion_models import (
    SuggestionType, SuggestionPriority, DeliveryMode, IntentSource,
    Suggestion, SUGGESTION_NONE, MAX_SUGGESTION_CONFIDENCE,
)
from core.presence.suggestion_engine import SuggestionEngine
from core.presence.suggestion_history import SuggestionHistory
from core.presence.suggestion_metrics import SuggestionMetrics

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
    # Phase 21C
    "OpportunityType", "OpportunityPriority", "Interruptibility", "OpportunitySource",
    "Opportunity", "OPPORTUNITY_NONE", "MAX_OPPORTUNITY_CONFIDENCE",
    "OpportunityDetector", "OpportunityHistory", "OpportunityMetrics",
    # Phase 21D
    "SuggestionType", "SuggestionPriority", "DeliveryMode", "IntentSource",
    "Suggestion", "SUGGESTION_NONE", "MAX_SUGGESTION_CONFIDENCE",
    "SuggestionEngine", "SuggestionHistory", "SuggestionMetrics",
]
