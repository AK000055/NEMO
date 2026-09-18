"""
ORBIT — core/conversation/turn_result.py
==========================================
NEMO Phase 21E-C — ConversationManager / Orchestration

ConversationTurnResult: the immutable result returned by ConversationManager
for each processed turn.

Design rules
------------
* Frozen dataclass — immutable after construction.
* Contains only conversation-layer information required by callers.
* NO raw audio, screen images, window contents, or secrets.
* response_text is bounded to MAX_RESPONSE_TEXT_LEN characters.
* Validates source against allowed values at construction.
* Does not mirror AgentResponse — it is a conversation-layer abstraction.

Architecture
------------
ConversationManager.process_turn() → ConversationTurnResult

Callers:
  - REPL (main.py): uses response_text, needs_confirmation, needs_clarification
  - VoiceAdapter: uses response_text → voice_engine.speak()
  - Future UI: uses full result

Import safety
-------------
Zero side-effects, no I/O, no network, no subprocess.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional

# ─────────────────────────────────────────────────────────────────────────────
# Configurable bounds
# ─────────────────────────────────────────────────────────────────────────────

MAX_RESPONSE_TEXT_LEN: int = 16_000  # characters — generous upper bound
_MAX_INTENT_LEN:       int = 64
_VALID_SOURCES:  frozenset = frozenset({"text", "voice", "system"})

# ─────────────────────────────────────────────────────────────────────────────
# Errors
# ─────────────────────────────────────────────────────────────────────────────


class ConversationTurnResultError(ValueError):
    """Raised when ConversationTurnResult construction fails validation."""


# ─────────────────────────────────────────────────────────────────────────────
# ConversationTurnResult
# ─────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ConversationTurnResult:
    """
    Immutable result of one conversation turn processed by ConversationManager.

    This is a *conversation-layer* result — it describes what happened at the
    orchestration layer, not what happened inside any individual subsystem.

    Attributes
    ----------
    response_text : str
        Human-readable response to deliver to the user.
        Bounded to MAX_RESPONSE_TEXT_LEN characters.
    session_state : str
        The conversation session state after this turn:
        ``"idle"`` | ``"active"`` | ``"waiting_confirmation"`` |
        ``"waiting_clarification"`` | ``"expired"`` | ``"closed"``.
    intent : str
        The classified intent for this turn (e.g. ``"general.chat"``).
        Empty string when classification was not performed.
    confidence : float
        Intent classification confidence [0.0, 1.0].
    source : str
        The input channel: ``"text"`` | ``"voice"`` | ``"system"``.
    needs_confirmation : bool
        True when the conversation is waiting for user yes/no before
        executing a potentially significant action.
    needs_clarification : bool
        True when the conversation is waiting for the user to provide
        additional information before processing can continue.
    success : bool
        True when the turn was handled without a terminal failure.
        A clarification or confirmation request is still success=True.
    privacy_level : str
        The effective privacy level that governed context building
        for this turn: ``"SAFE"`` | ``"SENSITIVE"`` | ``"PRIVATE"`` | ``"BLOCKED"``.
    session_id : str
        The conversation session ID this turn belongs to.
    request_id : str
        The unique ID for this specific turn request.
    """

    response_text:       str
    session_state:       str
    intent:              str
    confidence:          float
    source:              str
    needs_confirmation:  bool
    needs_clarification: bool
    success:             bool
    privacy_level:       str
    session_id:          str
    request_id:          str

    def __post_init__(self) -> None:
        """Validate all fields at construction time."""
        # session_state: normalize to lowercase
        if isinstance(self.session_state, str) and self.session_state:
            object.__setattr__(self, "session_state", self.session_state.lower())
        # response_text: bounded, not None
        if not isinstance(self.response_text, str):
            raise ConversationTurnResultError(
                f"response_text must be str, got {type(self.response_text).__name__}"
            )
        if len(self.response_text) > MAX_RESPONSE_TEXT_LEN:
            object.__setattr__(
                self,
                "response_text",
                self.response_text[:MAX_RESPONSE_TEXT_LEN],
            )
        # source: must be valid
        if self.source not in _VALID_SOURCES:
            raise ConversationTurnResultError(
                f"source {self.source!r} must be one of {sorted(_VALID_SOURCES)}"
            )
        # confidence: must be in [0.0, 1.0]
        if not (0.0 <= self.confidence <= 1.0):
            object.__setattr__(
                self,
                "confidence",
                max(0.0, min(1.0, self.confidence)),
            )
        # intent: bounded length
        if len(self.intent) > _MAX_INTENT_LEN:
            object.__setattr__(self, "intent", self.intent[:_MAX_INTENT_LEN])

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary (no secrets)."""
        return {
            "session_id":          self.session_id[:12] if self.session_id else "",
            "request_id":          self.request_id[:12] if self.request_id else "",
            "success":             self.success,
            "response_text":       self.response_text[:120],
            "session_state":       self.session_state,
            "intent":              self.intent,
            "confidence":          round(self.confidence, 3),
            "source":              self.source,
            "needs_confirmation":  self.needs_confirmation,
            "needs_clarification": self.needs_clarification,
            "privacy_level":       self.privacy_level,
        }

    def __repr__(self) -> str:
        return (
            f"ConversationTurnResult("
            f"intent={self.intent!r}, "
            f"state={self.session_state!r}, "
            f"success={self.success}, "
            f"needs_confirm={self.needs_confirmation}, "
            f"needs_clarify={self.needs_clarification})"
        )
