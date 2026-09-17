"""
core/presence/interruption_policy.py
========================================
NEMO Phase 21D -- Interruption Intelligence

Computes the advisory Interruptibility level for a candidate Suggestion.

Design contract
---------------
InterruptionPolicy answers:
  "If this suggestion is eventually delivered, how interruptible is
   the current context?"

It does NOT answer:
  "Should this suggestion be created?" (that is SuggestionPolicy's job)
  "Should NEMO speak now?" (that is the future Conversation layer's job)

Pipeline position:
  Opportunity
      -> SuggestionPolicy (should we create a suggestion?)
      -> Eligible?
      -> InterruptionPolicy (how interruptible is the context?)
      -> Suggestion metadata
      -> SUGGESTION_READY
      -> Future Conversation Layer

Interruption levels
-------------------
NEVER  -- Under no circumstances surface unsolicited interruption.
LOW    -- Minimal interruption; only for very high-confidence or explicit.
NORMAL -- Standard productive context; conservative suggestions acceptable.
HIGH   -- User has explicitly requested or is in an unblocked interactive context.

Conservative default: when in doubt, return NEVER or LOW.
High opportunity confidence does NOT equal permission to interrupt.
Repeated dismissal always lowers to NEVER until cooldown expires.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from core.presence.activity_models import ActivityType
from core.presence.models import PresenceMode, PresenceState, UserActivityState
from core.presence.opportunity_models import Interruptibility
from core.presence.suggestion_history import SuggestionHistory
from core.presence.suggestion_models import (
    IntentSource, Suggestion, SuggestionType,
)


def compute_interruptibility(
    suggestion: Suggestion,
    state: PresenceState,
    history: SuggestionHistory,
    config: Optional[Dict[str, Any]] = None,
) -> Interruptibility:
    """
    Compute the advisory Interruptibility for a candidate Suggestion.

    Parameters
    ----------
    suggestion : Candidate Suggestion (not yet eligible -- being evaluated).
    state      : Current PresenceState snapshot.
    history    : SuggestionHistory for dismissal/cooldown checks.
    config     : Optional configuration dict.

    Returns
    -------
    Interruptibility level (advisory metadata, NOT permission to interrupt).
    """
    cfg = (config or {}).get("suggestion_policy", {})

    # 1. OFF mode -> NEVER
    if state.mode == PresenceMode.OFF:
        return Interruptibility.NEVER

    # 2. Repeated dismissal -> NEVER until cooldown expires
    if suggestion.cooldown_key and history.dismissal_count(suggestion.cooldown_key) >= 2:
        return Interruptibility.NEVER

    # 3. BLOCKED privacy -> NEVER
    from core.presence.models import PrivacyLevel
    if state.privacy_level == PrivacyLevel.BLOCKED:
        return Interruptibility.NEVER

    # 4. IDLE user -> NEVER (user is not engaged)
    idle_threshold = float(cfg.get("idle_suppression_threshold_s", 60.0))
    if (state.user_activity == UserActivityState.IDLE and
            state.idle_duration_s > idle_threshold):
        return Interruptibility.NEVER

    # 5. Explicit request -> HIGH
    if suggestion.intent_source == IntentSource.EXPLICIT:
        return Interruptibility.HIGH

    # 6. Activity-specific rules (inferred only from here)
    act = suggestion.activity_type

    if act == ActivityType.PRESENTATION:
        return Interruptibility.NEVER

    if act in (ActivityType.MEDIA_CONSUMPTION,):
        return Interruptibility.LOW

    if act == ActivityType.COMMUNICATION:
        return Interruptibility.LOW

    if act == ActivityType.SYSTEM_CONFIGURATION:
        return Interruptibility.LOW

    if act == ActivityType.UNKNOWN:
        return Interruptibility.NEVER

    # 7. Low confidence -> NEVER
    if suggestion.confidence < 0.55:
        return Interruptibility.NEVER

    # 8. Low activity confidence -> LOW
    if suggestion.activity_confidence < 0.50:
        return Interruptibility.LOW

    # 9. HYPER mode: one level boost (capped at NORMAL for inferred)
    if state.mode == PresenceMode.HYPER:
        # HYPER raises LOW -> NORMAL, but does not go above NORMAL for inferred
        return Interruptibility.NORMAL

    # 10. SIMPLE mode: conservative
    if state.mode == PresenceMode.SIMPLE:
        return Interruptibility.LOW

    # 11. Default: NORMAL for productive activities in LIVE mode
    productive = {
        ActivityType.CODING, ActivityType.DEBUGGING,
        ActivityType.WRITING, ActivityType.DOCUMENT_EDITING,
        ActivityType.RESEARCH, ActivityType.SPREADSHEET_WORK,
    }
    if act in productive:
        return Interruptibility.NORMAL

    return Interruptibility.LOW
