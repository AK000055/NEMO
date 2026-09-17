"""
core/presence/suggestion_models.py
=====================================
NEMO Phase 21D -- Suggestion & Interruption Intelligence

Canonical data models for the Suggestion subsystem.

Import-safe: zero side effects, no I/O.

Semantic contract
-----------------
A Suggestion is a *structured decision* -- not an action, not a command,
not permission to interrupt.

  Opportunity  ->  SuggestionPolicy  ->  Suggestion  ->  [Future Conversation Layer]

The Suggestion answers: "Should NEMO surface a suggestion about
this opportunity?"

A Suggestion never directly triggers any action.

Confidence is capped at MAX_SUGGESTION_CONFIDENCE (0.90).
This is intentionally lower than MAX_OPPORTUNITY_CONFIDENCE (0.95).

IntentSource
------------
INFERRED : derived from passive activity observation (Phase 21B/21C)
EXPLICIT : reserved for future IntentRouter integration

Integration decision (Phase 21D)
---------------------------------
IntentRouter classifies on-demand text commands entered by the user.
It does NOT maintain a live "current explicit intent" state that the
PresenceEngine can passively read.

Therefore, Phase 21D does NOT import or call IntentRouter.
IntentRouter remains the canonical owner of explicit intent classification.
If a user explicitly asks NEMO for help, that request flows through:
  IntentRouter -> AgentController -> UniversalDesktopAgent

Phase 21D handles the orthogonal concern: proactive inferred suggestions
generated from passive activity context. EXPLICIT is reserved for future
integration when the two pipelines are unified.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Tuple

from core.presence.activity_models import ActivityType
from core.presence.opportunity_models import (
    Interruptibility, OpportunitySource, OpportunityType,
)


MAX_SUGGESTION_CONFIDENCE: float = 0.90


class SuggestionType(str, Enum):
    """Canonical suggestion categories."""
    NONE                       = "NONE"
    OFFER_DEBUGGING_HELP       = "OFFER_DEBUGGING_HELP"
    OFFER_RESEARCH_HELP        = "OFFER_RESEARCH_HELP"
    OFFER_WRITING_HELP         = "OFFER_WRITING_HELP"
    OFFER_DOCUMENT_HELP        = "OFFER_DOCUMENT_HELP"
    OFFER_PRESENTATION_HELP    = "OFFER_PRESENTATION_HELP"
    OFFER_SPREADSHEET_HELP     = "OFFER_SPREADSHEET_HELP"
    OFFER_WORKFLOW_HELP        = "OFFER_WORKFLOW_HELP"
    OFFER_CONTEXTUAL_HELP      = "OFFER_CONTEXTUAL_HELP"
    EXPLICIT_REQUEST_RESPONSE  = "EXPLICIT_REQUEST_RESPONSE"

    def __str__(self) -> str:
        return self.value

    def is_none(self) -> bool:
        return self == SuggestionType.NONE

    @classmethod
    def from_opportunity_type(cls, opp_type: "OpportunityType") -> "SuggestionType":
        _MAP = {
            OpportunityType.POSSIBLE_DEBUGGING_HELP:      cls.OFFER_DEBUGGING_HELP,
            OpportunityType.POSSIBLE_RESEARCH_HELP:       cls.OFFER_RESEARCH_HELP,
            OpportunityType.POSSIBLE_WRITING_HELP:        cls.OFFER_WRITING_HELP,
            OpportunityType.POSSIBLE_DOCUMENT_HELP:       cls.OFFER_DOCUMENT_HELP,
            OpportunityType.POSSIBLE_PRESENTATION_HELP:   cls.OFFER_PRESENTATION_HELP,
            OpportunityType.POSSIBLE_SPREADSHEET_HELP:    cls.OFFER_SPREADSHEET_HELP,
            OpportunityType.POSSIBLE_WORKFLOW_HELP:       cls.OFFER_WORKFLOW_HELP,
            OpportunityType.POSSIBLE_REPEATED_ACTION:     cls.OFFER_WORKFLOW_HELP,
            OpportunityType.POSSIBLE_BLOCKER:             cls.OFFER_CONTEXTUAL_HELP,
            OpportunityType.POSSIBLE_CONTEXT_SWITCH:      cls.OFFER_CONTEXTUAL_HELP,
            OpportunityType.POSSIBLE_TASK_RESUMPTION:     cls.OFFER_CONTEXTUAL_HELP,
            OpportunityType.POSSIBLE_PRODUCTIVITY_ASSIST: cls.OFFER_CONTEXTUAL_HELP,
            OpportunityType.USER_EXPLICIT_REQUEST:        cls.EXPLICIT_REQUEST_RESPONSE,
        }
        return _MAP.get(opp_type, cls.NONE)

    @classmethod
    def safe_parse(cls, value: str) -> "SuggestionType":
        try:
            return cls(value)
        except (ValueError, KeyError):
            return cls.NONE


class SuggestionPriority(str, Enum):
    """Advisory priority for the future Conversation/Delivery layer."""
    NONE     = "NONE"
    LOW      = "LOW"
    MEDIUM   = "MEDIUM"
    HIGH     = "HIGH"
    CRITICAL = "CRITICAL"

    def __str__(self) -> str:
        return self.value

    @classmethod
    def from_confidence(cls, confidence: float) -> "SuggestionPriority":
        if confidence <= 0.0:
            return cls.NONE
        if confidence < 0.55:
            return cls.LOW
        if confidence < 0.70:
            return cls.MEDIUM
        if confidence < 0.85:
            return cls.HIGH
        return cls.CRITICAL


class DeliveryMode(str, Enum):
    """
    Advisory preferred delivery channel for the future Conversation layer.

    Phase 21D does NOT implement delivery. This is metadata only.
    VOICE is an advisory label -- TTS is not invoked.
    """
    SILENT = "SILENT"
    TEXT   = "TEXT"
    VOICE  = "VOICE"

    def __str__(self) -> str:
        return self.value


class IntentSource(str, Enum):
    """
    Whether this suggestion arose from inferred activity or explicit request.
    Phase 21D operates in INFERRED-only mode. See module docstring.
    """
    INFERRED = "INFERRED"
    EXPLICIT = "EXPLICIT"

    def __str__(self) -> str:
        return self.value


@dataclass(frozen=True)
class Suggestion:
    """
    A structured decision that a specific opportunity should be surfaced
    to the future Conversation layer.

    Semantic contract
    -----------------
    A Suggestion is ADVISORY DATA -- not an action, not a command,
    not permission to interrupt, not an instruction to speak or display.

    requires_user_confirmation is always True -- enforced in __post_init__.
    """
    suggestion_type           : SuggestionType        = SuggestionType.NONE
    confidence                : float                 = 0.0
    priority                  : SuggestionPriority    = SuggestionPriority.NONE
    reason                    : str                   = ""
    supporting_evidence       : Tuple[str, ...]       = field(default_factory=tuple)
    activity_type             : ActivityType          = ActivityType.UNKNOWN
    activity_confidence       : float                 = 0.0
    task_id                   : str                   = ""
    delivery_mode             : DeliveryMode          = DeliveryMode.SILENT
    interruptibility          : Interruptibility      = Interruptibility.NEVER
    intent_source             : IntentSource          = IntentSource.INFERRED
    created_at                : float                 = field(default_factory=time.time)
    expires_at                : float                 = field(default_factory=lambda: time.time() + 300.0)
    cooldown_key              : str                   = ""
    requires_user_confirmation: bool                  = True
    source                    : OpportunitySource     = OpportunitySource.ACTIVITY_SIGNAL
    opportunity_id            : str                   = ""
    suggestion_id             : str                   = field(default_factory=lambda: uuid.uuid4().hex[:12])

    def __post_init__(self) -> None:
        object.__setattr__(self, "confidence",
                           max(0.0, min(MAX_SUGGESTION_CONFIDENCE, self.confidence)))
        object.__setattr__(self, "activity_confidence",
                           max(0.0, min(1.0, self.activity_confidence)))
        # Safety: requires_user_confirmation is always True
        object.__setattr__(self, "requires_user_confirmation", True)
        if isinstance(self.supporting_evidence, list):
            object.__setattr__(self, "supporting_evidence",
                               tuple(self.supporting_evidence))
        if not self.cooldown_key:
            object.__setattr__(self, "cooldown_key",
                               f"{self.activity_type}:{self.suggestion_type}")

    def is_none(self) -> bool:
        return self.suggestion_type == SuggestionType.NONE

    def is_expired(self) -> bool:
        return time.time() >= self.expires_at

    def to_dict(self) -> Dict:
        return {
            "suggestion_id":            self.suggestion_id,
            "suggestion_type":          str(self.suggestion_type),
            "opportunity_id":           self.opportunity_id,
            "confidence":               round(self.confidence, 3),
            "priority":                 str(self.priority),
            "reason":                   self.reason,
            "supporting_evidence":      list(self.supporting_evidence),
            "activity_type":            str(self.activity_type),
            "activity_confidence":      round(self.activity_confidence, 3),
            "task_id":                  self.task_id,
            "delivery_mode":            str(self.delivery_mode),
            "interruptibility":         str(self.interruptibility),
            "intent_source":            str(self.intent_source),
            "created_at":               self.created_at,
            "expires_at":               self.expires_at,
            "cooldown_key":             self.cooldown_key,
            "requires_user_confirmation": self.requires_user_confirmation,
            "source":                   str(self.source),
        }

    def __repr__(self) -> str:
        return (
            f"Suggestion({self.suggestion_type}, "
            f"conf={self.confidence:.2f}, "
            f"priority={self.priority}, "
            f"mode={self.delivery_mode}, "
            f"interruptibility={self.interruptibility})"
        )


SUGGESTION_NONE: Suggestion = Suggestion(
    suggestion_type            = SuggestionType.NONE,
    confidence                 = 0.0,
    priority                   = SuggestionPriority.NONE,
    reason                     = "No suggestion.",
    supporting_evidence        = (),
    activity_type              = ActivityType.UNKNOWN,
    activity_confidence        = 0.0,
    task_id                    = "",
    delivery_mode              = DeliveryMode.SILENT,
    interruptibility           = Interruptibility.NEVER,
    intent_source              = IntentSource.INFERRED,
    created_at                 = 0.0,
    expires_at                 = float("inf"),
    cooldown_key               = "NONE:NONE",
    requires_user_confirmation = True,
    source                     = OpportunitySource.ACTIVITY_SIGNAL,
    opportunity_id             = "",
    suggestion_id              = "000000000000",
)
