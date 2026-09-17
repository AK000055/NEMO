"""
core/presence/suggestion_policy.py
========================================
NEMO Phase 21D -- Suggestion Policy

Deterministic policy that decides whether an Opportunity should
become an eligible Suggestion.

Design contract
---------------
SuggestionPolicy answers:
  "Should this opportunity become a suggestion?"

InterruptionPolicy (separate module) answers:
  "If this suggestion is eventually delivered, how interruptible is
   the current context?"

These are separate responsibilities. Do not merge them.

No LLM. No network. No cloud. No external APIs.
Pure deterministic Python. Target < 5ms average.

Policy pipeline (all gates are AND conditions):
  1. OFF mode -> SUGGESTION_NONE
  2. Suggestion disabled in config -> SUGGESTION_NONE
  3. BLOCKED privacy -> SUGGESTION_NONE
  4. Opportunity is NONE -> SUGGESTION_NONE
  5. Opportunity confidence < inferred_min_confidence -> SUGGESTION_NONE
  6. IDLE user above threshold -> SUGGESTION_NONE
  7. PRESENTATION activity -> SUGGESTION_NONE (inferred suggestions)
  8. MEDIA_CONSUMPTION -> SUGGESTION_NONE
  9. UNKNOWN activity -> SUGGESTION_NONE
 10. Recent activity transition (low stability) -> SUGGESTION_NONE
 11. Global hourly budget exhausted -> SUGGESTION_NONE
 12. Minimum gap not elapsed -> SUGGESTION_NONE
 13. Cooldown active for this key -> SUGGESTION_NONE
 14. All gates passed -> build Suggestion

Delivery mode by PresenceMode:
  OFF    -> SILENT
  SIMPLE -> TEXT (conservative)
  LIVE   -> TEXT (standard)
  HYPER  -> TEXT (advisory VOICE possible in future; no TTS in Phase 21D)
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

from core.presence.activity_models import ActivityType
from core.presence.models import PresenceMode, PresenceState, PrivacyLevel, UserActivityState
from core.presence.opportunity_models import Opportunity, OpportunityType
from core.presence.suggestion_history import SuggestionHistory
from core.presence.suggestion_models import (
    SUGGESTION_NONE, DeliveryMode, IntentSource, MAX_SUGGESTION_CONFIDENCE,
    Suggestion, SuggestionPriority, SuggestionType,
)
from core.presence.task_context import TaskContext


_DEFAULT_POLICY_CONFIG: Dict[str, Any] = {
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


def _get_cfg(config: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    base = dict(_DEFAULT_POLICY_CONFIG)
    if config:
        base.update(config.get("suggestion_policy", {}))
    return base


def _delivery_mode_for_mode(mode: PresenceMode) -> DeliveryMode:
    """Advisory delivery mode based on PresenceMode. Does NOT invoke TTS."""
    if mode == PresenceMode.OFF:
        return DeliveryMode.SILENT
    if mode == PresenceMode.SIMPLE:
        return DeliveryMode.TEXT
    if mode == PresenceMode.HYPER:
        # VOICE is advisory only -- no TTS is invoked in Phase 21D
        return DeliveryMode.TEXT
    return DeliveryMode.TEXT  # LIVE


# Activities that unconditionally suppress inferred proactive suggestions
_SUPPRESSED_ACTIVITIES = frozenset({
    ActivityType.PRESENTATION,
    ActivityType.MEDIA_CONSUMPTION,
    ActivityType.UNKNOWN,
})


def evaluate(
    opportunity: Opportunity,
    mode: PresenceMode,
    state: PresenceState,
    task_ctx: TaskContext,
    history: SuggestionHistory,
    config: Optional[Dict[str, Any]] = None,
) -> Suggestion:
    """
    Evaluate whether the given Opportunity should become a Suggestion.

    Parameters
    ----------
    opportunity : The Opportunity from Phase 21C.
    mode        : Current PresenceMode.
    state       : Current PresenceState snapshot.
    task_ctx    : Current TaskContext.
    history     : SuggestionHistory for cooldown/budget checks.
    config      : Optional config dict (key: "suggestion_policy").

    Returns
    -------
    Suggestion if all gates pass, otherwise SUGGESTION_NONE.
    """
    cfg = _get_cfg(config)

    # Gate 1: OFF mode
    if mode == PresenceMode.OFF:
        return SUGGESTION_NONE

    # Gate 2: disabled in config
    if not cfg.get("enabled", True):
        return SUGGESTION_NONE

    # Gate 3: BLOCKED privacy
    if state.privacy_level == PrivacyLevel.BLOCKED:
        return SUGGESTION_NONE

    # Gate 4: no opportunity
    if opportunity.is_none():
        return SUGGESTION_NONE

    # Gate 5: opportunity confidence below inferred minimum
    inferred_min = float(cfg.get("inferred_min_confidence", 0.75))
    # Explicit requests bypass the inferred floor
    is_explicit = (opportunity.opportunity_type == OpportunityType.USER_EXPLICIT_REQUEST)
    if not is_explicit and opportunity.confidence < inferred_min:
        return SUGGESTION_NONE

    # Gate 6: IDLE suppression
    idle_threshold = float(cfg.get("idle_suppression_threshold_s", 60.0))
    if (state.user_activity == UserActivityState.IDLE and
            state.idle_duration_s > idle_threshold):
        return SUGGESTION_NONE

    # Gate 7-9: activity-specific suppression (inferred only)
    act = opportunity.activity_type
    if not is_explicit and act in _SUPPRESSED_ACTIVITIES:
        return SUGGESTION_NONE

    # Gate 10: activity stability window (recent transition -> wait)
    inferred_act = task_ctx.inferred_activity
    min_stab = float(cfg.get("min_stability_window_s", 30.0))
    if not is_explicit:
        # Use duration as proxy: very short duration suggests recent transition
        if inferred_act.duration_s < min_stab:
            return SUGGESTION_NONE
        # Low stability means context is still settling
        if inferred_act.stability < 0.25:
            return SUGGESTION_NONE

    # Gate 11: hourly budget
    if not is_explicit and history.budget_exceeded():
        return SUGGESTION_NONE

    # Gate 12: minimum gap
    if not is_explicit and not history.min_gap_elapsed():
        return SUGGESTION_NONE

    # Gate 13: cooldown deduplication
    cooldown_key = f"{act}:{SuggestionType.from_opportunity_type(opportunity.opportunity_type)}"
    if history.is_in_cooldown(cooldown_key):
        return SUGGESTION_NONE

    # All gates passed -- build the Suggestion
    stype = SuggestionType.from_opportunity_type(opportunity.opportunity_type)
    if stype == SuggestionType.NONE:
        return SUGGESTION_NONE

    # Scale confidence: suggestion confidence is slightly below opportunity confidence
    conf = min(opportunity.confidence * 0.92, MAX_SUGGESTION_CONFIDENCE)

    intent_src = IntentSource.EXPLICIT if is_explicit else IntentSource.INFERRED
    priority = SuggestionPriority.from_confidence(conf)
    delivery = _delivery_mode_for_mode(mode)

    # Expire at same time as opportunity or 5 minutes, whichever is sooner
    expires_at = min(opportunity.expires_at, time.time() + 300.0)

    return Suggestion(
        suggestion_type            = stype,
        confidence                 = conf,
        priority                   = priority,
        reason                     = (
            f"Possible {stype} based on {act} activity "
            f"(conf={opportunity.confidence:.2f})"
        ),
        supporting_evidence        = opportunity.supporting_evidence,
        activity_type              = act,
        activity_confidence        = opportunity.activity_confidence,
        task_id                    = task_ctx.task_id,
        delivery_mode              = delivery,
        interruptibility           = opportunity.interruptibility,  # will be overridden by InterruptionPolicy
        intent_source              = intent_src,
        created_at                 = time.time(),
        expires_at                 = expires_at,
        cooldown_key               = cooldown_key,
        requires_user_confirmation = True,
        source                     = opportunity.source,
        opportunity_id             = opportunity.opportunity_id,
    )
