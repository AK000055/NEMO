"""
core/presence/opportunity_models.py
=====================================
NEMO Phase 21C — Opportunity Detection & Proactive Intelligence Foundation

Canonical data models for the Opportunity subsystem.

Import-safe: zero side effects, no I/O.

Semantic contract
-----------------
An Opportunity is a *possibility*, not a fact.
- It is NOT an action.
- It is NOT a command.
- It is NOT a claim about user intent.
- It is advisory data for a future Conversation/Suggestion layer.

Confidence is capped at MAX_OPPORTUNITY_CONFIDENCE (0.95).
The system never claims certainty about user needs.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Optional, Tuple

from core.presence.activity_models import ActivityType


# Maximum confidence an Opportunity may carry.
# The system never claims certainty.
MAX_OPPORTUNITY_CONFIDENCE: float = 0.95


# ─────────────────────────────────────────────────────────────────────────────
# OpportunityType
# ─────────────────────────────────────────────────────────────────────────────

class OpportunityType(str, Enum):
    """
    Canonical opportunity categories.

    Design notes
    ------------
    - NONE is the safe default — no opportunity detected.
    - All other values represent *possible* assistance opportunities.
    - Values are stable strings for serialisation compatibility.
    - The enum is intentionally conservative — do not add speculative categories.
    """
    NONE                         = "NONE"
    POSSIBLE_DEBUGGING_HELP      = "POSSIBLE_DEBUGGING_HELP"
    POSSIBLE_RESEARCH_HELP       = "POSSIBLE_RESEARCH_HELP"
    POSSIBLE_WRITING_HELP        = "POSSIBLE_WRITING_HELP"
    POSSIBLE_DOCUMENT_HELP       = "POSSIBLE_DOCUMENT_HELP"
    POSSIBLE_PRESENTATION_HELP   = "POSSIBLE_PRESENTATION_HELP"
    POSSIBLE_SPREADSHEET_HELP    = "POSSIBLE_SPREADSHEET_HELP"
    POSSIBLE_WORKFLOW_HELP       = "POSSIBLE_WORKFLOW_HELP"
    POSSIBLE_REPEATED_ACTION     = "POSSIBLE_REPEATED_ACTION"
    POSSIBLE_BLOCKER             = "POSSIBLE_BLOCKER"
    POSSIBLE_CONTEXT_SWITCH      = "POSSIBLE_CONTEXT_SWITCH"
    POSSIBLE_TASK_RESUMPTION     = "POSSIBLE_TASK_RESUMPTION"
    POSSIBLE_PRODUCTIVITY_ASSIST = "POSSIBLE_PRODUCTIVITY_ASSIST"
    USER_EXPLICIT_REQUEST        = "USER_EXPLICIT_REQUEST"

    def __str__(self) -> str:
        return self.value

    def is_none(self) -> bool:
        return self == OpportunityType.NONE

    @classmethod
    def safe_parse(cls, value: str) -> "OpportunityType":
        """Parse string to OpportunityType, returning NONE on failure."""
        try:
            return cls(value)
        except (ValueError, KeyError):
            return cls.NONE


# ─────────────────────────────────────────────────────────────────────────────
# OpportunityPriority
# ─────────────────────────────────────────────────────────────────────────────

class OpportunityPriority(str, Enum):
    """Priority advisory for the future Conversation/Suggestion layer."""
    NONE     = "NONE"
    LOW      = "LOW"
    MEDIUM   = "MEDIUM"
    HIGH     = "HIGH"
    CRITICAL = "CRITICAL"

    def __str__(self) -> str:
        return self.value

    @classmethod
    def from_confidence(cls, confidence: float) -> "OpportunityPriority":
        """Derive a priority advisory from a confidence score."""
        if confidence <= 0.0:
            return cls.NONE
        if confidence < 0.55:
            return cls.LOW
        if confidence < 0.70:
            return cls.MEDIUM
        if confidence < 0.85:
            return cls.HIGH
        return cls.CRITICAL


# ─────────────────────────────────────────────────────────────────────────────
# Interruptibility
# ─────────────────────────────────────────────────────────────────────────────

class Interruptibility(str, Enum):
    """
    Advisory interruptibility level for the future Conversation layer.

    This is NOT permission to interrupt the user.
    It is metadata to inform the future suggestion/notification system.

    NEVER  — Under no circumstances generate unsolicited interruption
             (e.g., PRESENTATION, MEDIA_CONSUMPTION, private context).
    LOW    — Interruption should be rare, only for very high-confidence
             explicit requests or critical events.
    NORMAL — Standard productive activity; light-touch suggestions acceptable
             when confidence is high.
    HIGH   — User has explicitly requested assistance or is in an unblocked
             interactive context.
    """
    NEVER  = "NEVER"
    LOW    = "LOW"
    NORMAL = "NORMAL"
    HIGH   = "HIGH"

    def __str__(self) -> str:
        return self.value


# ─────────────────────────────────────────────────────────────────────────────
# OpportunitySource
# ─────────────────────────────────────────────────────────────────────────────

class OpportunitySource(str, Enum):
    """Which signal category produced this opportunity."""
    ACTIVITY_SIGNAL    = "ACTIVITY_SIGNAL"
    TRANSITION_PATTERN = "TRANSITION_PATTERN"
    SESSION_DURATION   = "SESSION_DURATION"
    USER_INTELLIGENCE  = "USER_INTELLIGENCE"
    USER_EXPLICIT      = "USER_EXPLICIT"

    def __str__(self) -> str:
        return self.value


# ─────────────────────────────────────────────────────────────────────────────
# Opportunity  (immutable data container)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Opportunity:
    """
    A detected *possible* assistance opportunity.

    Semantic contract
    -----------------
    An Opportunity is ADVISORY DATA — not an action, not a command,
    not a claim about user intent.

    - ``opportunity_type`` is a *possible* category of assistance.
    - ``confidence`` is a probabilistic estimate, capped at
      MAX_OPPORTUNITY_CONFIDENCE (0.95).  Never implies certainty.
    - ``supporting_evidence`` lists the signals that raised this possibility.
      Evidence is observational only — it does not prove user intent.
    - ``interruptibility`` is metadata for a future layer.
      It is NOT permission to interrupt the user.

    The Opportunity must flow through:
        Conversation / User Approval → AgentController → UniversalDesktopAgent
    before any action is taken.  No autonomous execution may be triggered
    solely by reading an Opportunity.

    Fields
    ------
    opportunity_id       : Unique identifier for this instance.
    opportunity_type     : The inferred opportunity category (never factual).
    confidence           : Probabilistic estimate in [0.0, 0.95].
    priority             : Advisory priority for the suggestion layer.
    reason               : Human-readable description of why this opportunity
                           was detected.  Privacy-safe only.
    supporting_evidence  : Tuple of evidence strings that raised confidence.
    activity_type        : The ActivityType at detection time.
    activity_confidence  : The activity confidence at detection time.
    task_id              : Task context identifier at detection time.
    created_at           : Wall-clock timestamp when detected.
    expires_at           : Wall-clock timestamp after which this is stale.
    cooldown_key         : Deduplication key for cooldown tracking.
    interruptibility     : Advisory for the future notification layer.
    source               : Which signal category produced this opportunity.
    """
    opportunity_type    : OpportunityType    = OpportunityType.NONE
    confidence          : float              = 0.0
    priority            : OpportunityPriority = OpportunityPriority.NONE
    reason              : str                = ""
    supporting_evidence : Tuple[str, ...]   = field(default_factory=tuple)
    activity_type       : ActivityType      = ActivityType.UNKNOWN
    activity_confidence : float             = 0.0
    task_id             : str               = ""
    created_at          : float             = field(default_factory=time.time)
    expires_at          : float             = field(default_factory=lambda: time.time() + 300.0)
    cooldown_key        : str               = ""
    interruptibility    : Interruptibility  = Interruptibility.NEVER
    source              : OpportunitySource = OpportunitySource.ACTIVITY_SIGNAL
    opportunity_id      : str               = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def __post_init__(self) -> None:
        # Clamp confidence
        object.__setattr__(self, "confidence",
                           max(0.0, min(MAX_OPPORTUNITY_CONFIDENCE, self.confidence)))
        object.__setattr__(self, "activity_confidence",
                           max(0.0, min(1.0, self.activity_confidence)))
        # Ensure immutable sequences
        if isinstance(self.supporting_evidence, list):
            object.__setattr__(self, "supporting_evidence",
                                tuple(self.supporting_evidence))
        # Auto-derive cooldown_key if not set
        if not self.cooldown_key:
            key = f"{self.activity_type}:{self.opportunity_type}"
            object.__setattr__(self, "cooldown_key", key)

    def is_none(self) -> bool:
        """True when no opportunity was detected."""
        return self.opportunity_type == OpportunityType.NONE

    def is_expired(self) -> bool:
        """True when this opportunity is no longer fresh."""
        return time.time() >= self.expires_at

    def to_dict(self) -> Dict:
        return {
            "opportunity_id":      self.opportunity_id,
            "opportunity_type":    str(self.opportunity_type),
            "confidence":          round(self.confidence, 3),
            "priority":            str(self.priority),
            "reason":              self.reason,
            "supporting_evidence": list(self.supporting_evidence),
            "activity_type":       str(self.activity_type),
            "activity_confidence": round(self.activity_confidence, 3),
            "task_id":             self.task_id,
            "created_at":          self.created_at,
            "expires_at":          self.expires_at,
            "cooldown_key":        self.cooldown_key,
            "interruptibility":    str(self.interruptibility),
            "source":              str(self.source),
        }

    def __repr__(self) -> str:
        return (
            f"Opportunity({self.opportunity_type}, "
            f"conf={self.confidence:.2f}, "
            f"priority={self.priority}, "
            f"interruptibility={self.interruptibility})"
        )


# ─────────────────────────────────────────────────────────────────────────────
# Sentinel: OPPORTUNITY_NONE
# ─────────────────────────────────────────────────────────────────────────────

#: The canonical "no opportunity detected" sentinel.
#: Returned by OpportunityDetector when no rule fires above threshold.
OPPORTUNITY_NONE: Opportunity = Opportunity(
    opportunity_type    = OpportunityType.NONE,
    confidence          = 0.0,
    priority            = OpportunityPriority.NONE,
    reason              = "No opportunity detected.",
    supporting_evidence = (),
    activity_type       = ActivityType.UNKNOWN,
    activity_confidence = 0.0,
    task_id             = "",
    created_at          = 0.0,
    expires_at          = float("inf"),
    cooldown_key        = "NONE:NONE",
    interruptibility    = Interruptibility.NEVER,
    source              = OpportunitySource.ACTIVITY_SIGNAL,
    opportunity_id      = "00000000000000000000000000000000"[:12],
)
