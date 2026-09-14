"""
core/presence/opportunity_rules.py
=====================================
NEMO Phase 21C — Opportunity Detection Rules

Stateless, deterministic rule functions.

Design contract
---------------
- All rule functions are PURE FUNCTIONS (no I/O, no state, no side effects).
- Each rule returns an Opportunity or None.
- Rules apply conservative thresholds — false positives are worse than
  missing a weak opportunity.
- No LLM calls. No network. No subprocess. No screen capture.
- Only privacy-filtered, already-available context is used.

Silence contract (applies to all rules)
----------------------------------------
- PresenceMode.OFF → no opportunity.
- UserActivityState.IDLE + idle_duration_s > threshold → suppressed.
- PrivacyLevel.BLOCKED → suppressed.
- PRESENTATION activity → unsolicited assistance suppressed.
- MEDIA_CONSUMPTION → productivity assistance suppressed.
- Low activity confidence (< floor) → suppressed.
- Low activity stability (< floor) → suppressed.
- Short activity duration → suppressed.
- Cooldown managed externally by OpportunityHistory.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Tuple

from core.presence.activity_models import ActivityType, ActivityTransition
from core.presence.models import (
    PresenceMode, PresenceState, PrivacyLevel, UserActivityState,
)
from core.presence.opportunity_models import (
    Interruptibility, Opportunity, OpportunityPriority, OpportunitySource,
    OpportunityType,
)
from core.presence.task_context import TaskContext


# ─────────────────────────────────────────────────────────────────────────────
# Interruptibility mapping
# ─────────────────────────────────────────────────────────────────────────────

#: Advisory interruptibility per activity type.
#: This is NOT permission to interrupt — it is metadata for the future layer.
_INTERRUPTIBILITY_MAP: Dict[ActivityType, Interruptibility] = {
    ActivityType.PRESENTATION      : Interruptibility.NEVER,
    ActivityType.MEDIA_CONSUMPTION : Interruptibility.LOW,
    ActivityType.COMMUNICATION     : Interruptibility.LOW,
    ActivityType.CODING            : Interruptibility.NORMAL,
    ActivityType.DEBUGGING         : Interruptibility.NORMAL,
    ActivityType.WRITING           : Interruptibility.NORMAL,
    ActivityType.DOCUMENT_EDITING  : Interruptibility.NORMAL,
    ActivityType.SPREADSHEET_WORK  : Interruptibility.NORMAL,
    ActivityType.RESEARCH          : Interruptibility.NORMAL,
    ActivityType.BROWSING          : Interruptibility.NORMAL,
    ActivityType.DEVELOPMENT       : Interruptibility.NORMAL,
    ActivityType.FILE_MANAGEMENT   : Interruptibility.LOW,
}


def compute_interruptibility(activity_type: ActivityType) -> Interruptibility:
    """Return advisory interruptibility for the given activity type."""
    return _INTERRUPTIBILITY_MAP.get(activity_type, Interruptibility.LOW)


# ─────────────────────────────────────────────────────────────────────────────
# Common guard helpers
# ─────────────────────────────────────────────────────────────────────────────

def _is_suppressed(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
    *,
    min_confidence: Optional[float] = None,
    min_stability: Optional[float] = None,
    min_duration_s: Optional[float] = None,
    allow_idle: bool = False,
) -> bool:
    """
    Return True if the global silence rules would suppress any opportunity.

    Parameters
    ----------
    allow_idle : bool
        If True, do not suppress when the user is idle (used only for
        POSSIBLE_TASK_RESUMPTION which is specifically for after-idle moments).
    """
    hyp    = ctx.inferred_activity
    mode   = state.mode
    _cfg   = config.get("opportunity_detection", {})

    # Mode guard
    if mode == PresenceMode.OFF:
        return True

    # Privacy guard
    if state.privacy_level == PrivacyLevel.BLOCKED:
        return True

    # Idle guard
    if not allow_idle:
        idle_thresh = float(_cfg.get("idle_suppression_threshold_s", 60.0))
        if (state.user_activity == UserActivityState.IDLE
                and state.idle_duration_s > idle_thresh):
            return True

    # Confidence guard
    _min_conf = (min_confidence
                 if min_confidence is not None
                 else float(_cfg.get("min_confidence", 0.50)))
    if hyp.confidence < _min_conf:
        return True

    # Stability guard
    _min_stab = (min_stability
                 if min_stability is not None
                 else float(_cfg.get("min_stability", 0.20)))
    if hyp.stability < _min_stab:
        return True

    # Duration guard
    _min_dur = (min_duration_s
                if min_duration_s is not None
                else float(_cfg.get("min_activity_duration_s", 90.0)))
    if hyp.duration_s < _min_dur:
        return True

    return False


def _activity_suppresses_productivity(activity_type: ActivityType) -> bool:
    """Return True for activities that should suppress productivity assistance."""
    return activity_type in {
        ActivityType.PRESENTATION,
        ActivityType.MEDIA_CONSUMPTION,
    }


def _count_recent_transitions(
    ctx: TaskContext,
    *,
    window_s: float = 120.0,
) -> int:
    """Count activity transitions within the last ``window_s`` seconds."""
    now = time.time()
    count = 0
    for t in ctx.recent_transitions:
        if (now - t.timestamp) <= window_s:
            count += 1
    return count


def _count_distinct_apps(ctx: TaskContext) -> int:
    """Return the number of distinct apps in recent_apps."""
    return len(set(ctx.recent_apps))


# ─────────────────────────────────────────────────────────────────────────────
# Individual rule functions
# ─────────────────────────────────────────────────────────────────────────────

def evaluate_debugging_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Possible debugging help may be useful when the user appears to have been
    in a debugging-like activity for a sustained period.

    Requirements (conservative):
    - DEBUGGING or DEVELOPMENT activity.
    - Confidence >= 0.55.
    - Stability >= 0.35 (sustained, not just transient).
    - Duration >= 120s (not a freshly opened app).
    - Productivity activity not suppressed by mode.
    - Global silence rules must not fire.
    """
    hyp = ctx.inferred_activity
    if hyp.activity_type not in {ActivityType.DEBUGGING, ActivityType.DEVELOPMENT}:
        return None
    if _activity_suppresses_productivity(hyp.activity_type):
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.55, min_stability=0.35,
                      min_duration_s=120.0):
        return None

    # Additional signal: evidence of debug-related context
    evidence_score = sum(
        1 for e in hyp.evidence
        if any(k in e.lower() for k in ("debug", "error", "exception",
                                         "traceback", "breakpoint", "terminal",
                                         "stack", "test", "fail"))
    )
    conf_bonus = min(0.10, evidence_score * 0.04)
    raw_conf = hyp.confidence * 0.75 + conf_bonus   # activity conf ≠ opp conf

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_DEBUGGING_HELP,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            "Possible debugging activity detected — evidence suggests "
            "the user may be troubleshooting or investigating an issue."
        ),
        supporting_evidence = hyp.evidence,
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        interruptibility    = compute_interruptibility(hyp.activity_type),
        source              = OpportunitySource.ACTIVITY_SIGNAL,
    )


def evaluate_research_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Possible research help when the user has been browsing/researching for
    a sustained period with repeated context transitions.

    Requirements:
    - RESEARCH or BROWSING activity.
    - Confidence >= 0.50.
    - Duration >= 180s.
    - Global silence rules not triggered.

    Note: Browser usage does NOT automatically imply "user needs help".
    Additional duration and transition signals are required.
    """
    hyp = ctx.inferred_activity
    if hyp.activity_type not in {ActivityType.RESEARCH, ActivityType.BROWSING}:
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.50, min_stability=0.25,
                      min_duration_s=180.0):
        return None

    # Require some transition activity (user is actively switching contexts)
    transitions = _count_recent_transitions(ctx, window_s=180.0)
    if transitions < 2:
        return None   # single-page passive browsing — not a research signal

    raw_conf = hyp.confidence * 0.65   # browsing ≠ needing research help

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_RESEARCH_HELP,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            "Possible research activity detected — the user may be "
            "gathering information across multiple sources."
        ),
        supporting_evidence = hyp.evidence,
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        interruptibility    = compute_interruptibility(hyp.activity_type),
        source              = OpportunitySource.ACTIVITY_SIGNAL,
    )


def evaluate_writing_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Possible writing help after sustained writing activity.

    Requirements:
    - WRITING activity.
    - Confidence >= 0.55, stability >= 0.35.
    - Duration >= 90s.
    """
    hyp = ctx.inferred_activity
    if hyp.activity_type != ActivityType.WRITING:
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.55, min_stability=0.35,
                      min_duration_s=90.0):
        return None

    raw_conf = hyp.confidence * 0.70

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_WRITING_HELP,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            "Possible sustained writing activity detected — "
            "the user may be composing or editing text content."
        ),
        supporting_evidence = hyp.evidence,
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        interruptibility    = compute_interruptibility(hyp.activity_type),
        source              = OpportunitySource.ACTIVITY_SIGNAL,
    )


def evaluate_document_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """Possible document editing help after sustained document activity."""
    hyp = ctx.inferred_activity
    if hyp.activity_type != ActivityType.DOCUMENT_EDITING:
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.55, min_stability=0.30,
                      min_duration_s=120.0):
        return None

    raw_conf = hyp.confidence * 0.70

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_DOCUMENT_HELP,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            "Possible document editing activity detected — "
            "the user may be working on a document."
        ),
        supporting_evidence = hyp.evidence,
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        interruptibility    = compute_interruptibility(hyp.activity_type),
        source              = OpportunitySource.ACTIVITY_SIGNAL,
    )


def evaluate_presentation_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Presentation mode: strongly suppress unsolicited assistance.

    PRESENTATION always returns None for unsolicited opportunities.
    This rule always suppresses. It exists to make the policy explicit
    and testable.
    """
    hyp = ctx.inferred_activity
    if hyp.activity_type == ActivityType.PRESENTATION:
        # Strongly suppressed — return None unconditionally.
        return None
    return None   # not applicable to other activities


def evaluate_spreadsheet_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """Possible spreadsheet help after sustained spreadsheet activity."""
    hyp = ctx.inferred_activity
    if hyp.activity_type != ActivityType.SPREADSHEET_WORK:
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.55, min_stability=0.30,
                      min_duration_s=120.0):
        return None

    raw_conf = hyp.confidence * 0.70

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_SPREADSHEET_HELP,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            "Possible spreadsheet activity detected — "
            "the user may be working with tabular data."
        ),
        supporting_evidence = hyp.evidence,
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        interruptibility    = compute_interruptibility(hyp.activity_type),
        source              = OpportunitySource.ACTIVITY_SIGNAL,
    )


def evaluate_workflow_help(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Possible workflow assistance when a repeated multi-app pattern is observed.

    Requirements:
    - >= 3 distinct apps visited recently.
    - >= 5 activity transitions in the recent window.
    - Global silence rules not triggered.
    - NOT triggered merely by a user opening an app.

    This does NOT claim the user is stuck — it observes a complex pattern.
    """
    hyp = ctx.inferred_activity
    if _activity_suppresses_productivity(hyp.activity_type):
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.40, min_stability=0.15,
                      min_duration_s=60.0):
        return None

    distinct_apps = _count_distinct_apps(ctx)
    transitions   = _count_recent_transitions(ctx, window_s=300.0)

    if distinct_apps < 3 or transitions < 5:
        return None   # insufficient pattern evidence

    raw_conf = min(0.65, 0.40 + distinct_apps * 0.05 + transitions * 0.02)

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_WORKFLOW_HELP,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            f"Possible complex workflow detected — {distinct_apps} distinct "
            f"applications visited with {transitions} recent context transitions."
        ),
        supporting_evidence = tuple(ctx.recent_apps[:5]) + hyp.evidence[:3],
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        cooldown_key        = f"workflow:{ctx.task_id}",
        interruptibility    = Interruptibility.LOW,
        source              = OpportunitySource.TRANSITION_PATTERN,
    )


def evaluate_context_switch(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Possible context-switch opportunity when the user is rapidly switching
    between activities with low stability.

    Requirements:
    - >= 3 transitions within the last 60 seconds.
    - Low activity stability (< 0.35).
    - Not idle.
    - Suppressed in PRESENTATION/MEDIA_CONSUMPTION.

    This does NOT infer the user is confused — it observes rapid switching.
    """
    hyp = ctx.inferred_activity
    if _activity_suppresses_productivity(hyp.activity_type):
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.30, min_stability=0.0,
                      min_duration_s=30.0):
        return None

    # Override: only fire when stability is LOW
    if hyp.stability >= 0.35:
        return None

    rapid = _count_recent_transitions(ctx, window_s=60.0)
    if rapid < 3:
        return None

    raw_conf = min(0.60, 0.35 + rapid * 0.05)

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_CONTEXT_SWITCH,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            f"Possible context-switch pattern — {rapid} activity transitions "
            "in the last 60 seconds with low activity stability."
        ),
        supporting_evidence = hyp.evidence[:3],
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 180.0,
        cooldown_key        = f"context_switch:{ctx.task_id}",
        interruptibility    = Interruptibility.LOW,
        source              = OpportunitySource.TRANSITION_PATTERN,
    )


def evaluate_productivity_assist(
    ctx: TaskContext,
    state: PresenceState,
    config: Dict[str, Any],
) -> Optional[Opportunity]:
    """
    Generic productivity assistance fallback for moderate-confidence
    productive activities not covered by a specific rule.

    This is a last-resort, low-confidence rule.  Its threshold is higher
    than specific rules so it only fires when specific rules don't apply.

    Requirements:
    - Productive activity (is_productive() == True).
    - Not covered by a specific rule (caller responsibility).
    - Confidence >= 0.65.
    - Stability >= 0.40.
    - Duration >= 150s.
    """
    hyp = ctx.inferred_activity
    if not hyp.activity_type.is_productive():
        return None
    if _activity_suppresses_productivity(hyp.activity_type):
        return None
    if _is_suppressed(ctx, state, config,
                      min_confidence=0.65, min_stability=0.40,
                      min_duration_s=150.0):
        return None

    raw_conf = hyp.confidence * 0.60   # conservative

    return Opportunity(
        opportunity_type    = OpportunityType.POSSIBLE_PRODUCTIVITY_ASSIST,
        confidence          = raw_conf,
        priority            = OpportunityPriority.from_confidence(raw_conf),
        reason              = (
            f"Possible productive activity ({hyp.activity_type}) detected — "
            "NEMO may be able to assist with a related task."
        ),
        supporting_evidence = hyp.evidence,
        activity_type       = hyp.activity_type,
        activity_confidence = hyp.confidence,
        task_id             = ctx.task_id,
        expires_at          = time.time() + 300.0,
        interruptibility    = compute_interruptibility(hyp.activity_type),
        source              = OpportunitySource.ACTIVITY_SIGNAL,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Rule registry (ordered by specificity — most specific first)
# ─────────────────────────────────────────────────────────────────────────────

#: All rule functions in evaluation order.
#: More specific rules come first; generic fallback last.
ALL_RULES = [
    evaluate_debugging_help,
    evaluate_research_help,
    evaluate_writing_help,
    evaluate_document_help,
    evaluate_spreadsheet_help,
    evaluate_workflow_help,
    evaluate_context_switch,
    evaluate_productivity_assist,
]
