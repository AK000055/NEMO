"""
ORBIT — core/conversation/models.py
=====================================
NEMO Phase 21E-A — Conversation State Foundation

Immutable data models for the Conversation subsystem.

Import-safe: zero side effects, no I/O.

Public types
------------
TurnRole          — "user" | "assistant" | "system"
TurnSource        — "text" | "voice" | "system"
ConversationState — IDLE / ACTIVE / WAITING_CONFIRMATION / WAITING_CLARIFICATION /
                    EXPIRED / CLOSED
ConversationTurn  — frozen, immutable record of a single turn
ConversationSessionSnapshot — frozen read-only view of session state

Architecture contracts
-----------------------
* ConversationTurn must NOT contain raw audio, screen images, screen contents,
  or secrets.
* All text fields are bounded (see _MAX_TEXT_LEN, _MAX_METADATA_SIZE).
* ConversationTurn is frozen — no mutation after construction.
* ConversationSessionSnapshot is a frozen point-in-time view of a session.

Integration position (Phase 21E-A only)
-----------------------------------------
This module has zero runtime imports from the rest of ORBIT.
No IntentRouter, AgentController, ModelRouter, VoiceEngine, PresenceEngine,
MemoryEngine, ContextEngine, LLMEngine, providers, network, subprocess.
"""
from __future__ import annotations

import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Deque, Dict, Optional, Tuple

import logging

_log = logging.getLogger("orbit.conversation.models")


# ─────────────────────────────────────────────────────────────────────────────
# Configurable bounds
# ─────────────────────────────────────────────────────────────────────────────

MAX_TURNS: int             = 20     # maximum turns in a bounded session history
SESSION_TTL_SECONDS: float = 1800.0 # 30 minutes of inactivity → session expires

_MAX_TEXT_LEN:     int = 8_000   # max characters in a single turn's text
_MAX_METADATA_KEYS: int = 16     # max keys in turn metadata
_MAX_METADATA_STR:  int = 512    # max length of any single metadata string value


# ─────────────────────────────────────────────────────────────────────────────
# Allowed enum literals (validated at construction)
# ─────────────────────────────────────────────────────────────────────────────

_VALID_ROLES:   frozenset = frozenset({"user", "assistant", "system"})
_VALID_SOURCES: frozenset = frozenset({"text", "voice", "system"})


# ─────────────────────────────────────────────────────────────────────────────
# ConversationState
# ─────────────────────────────────────────────────────────────────────────────

class ConversationState(str, Enum):
    """
    Lifecycle state of a ConversationSession.

    IDLE                — session created, no turns yet
    ACTIVE              — at least one turn present, within TTL
    WAITING_CONFIRMATION — controller awaiting user yes/no
    WAITING_CLARIFICATION — controller awaiting disambiguation input
    EXPIRED             — inactivity exceeded SESSION_TTL_SECONDS
    CLOSED              — explicitly closed by caller
    """
    IDLE                   = "IDLE"
    ACTIVE                 = "ACTIVE"
    WAITING_CONFIRMATION   = "WAITING_CONFIRMATION"
    WAITING_CLARIFICATION  = "WAITING_CLARIFICATION"
    EXPIRED                = "EXPIRED"
    CLOSED                 = "CLOSED"

    def __str__(self) -> str:
        return self.value

    def is_terminal(self) -> bool:
        """Return True when no further state transitions are expected."""
        return self in (ConversationState.EXPIRED, ConversationState.CLOSED)

    def is_accepting_turns(self) -> bool:
        """Return True when new turns may be appended."""
        return self in (
            ConversationState.IDLE,
            ConversationState.ACTIVE,
            ConversationState.WAITING_CONFIRMATION,
            ConversationState.WAITING_CLARIFICATION,
        )


# ─────────────────────────────────────────────────────────────────────────────
# ConversationTurnError
# ─────────────────────────────────────────────────────────────────────────────

class ConversationTurnError(ValueError):
    """Raised when a ConversationTurn has invalid or rejected fields."""


# ─────────────────────────────────────────────────────────────────────────────
# ConversationTurn
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ConversationTurn:
    """
    Immutable record of a single conversational exchange.

    Attributes
    ----------
    turn_id : str
        Unique identifier for this turn (auto-generated UUID).
    role : str
        Who produced this turn: ``"user"`` | ``"assistant"`` | ``"system"``.
    text : str
        The utterance or response text.  Non-empty, bounded to
        :data:`_MAX_TEXT_LEN` characters.
    intent : str
        Classified intent string from IntentRouter (may be empty string
        when not yet classified).
    timestamp : float
        Unix timestamp when this turn was created (auto-set).
    source : str
        Input channel: ``"text"`` | ``"voice"`` | ``"system"``.
    metadata : dict
        Arbitrary caller-supplied metadata.  No secrets allowed.
        Keys and string values are bounded.

    Security invariants
    -------------------
    * ConversationTurn must NOT carry raw audio.
    * ConversationTurn must NOT carry screen images or screen contents.
    * ConversationTurn metadata must NOT contain secret-looking keys
      (api_key, token, password, secret, credential, auth, bearer).
    """

    role:       str
    text:       str
    intent:     str              = ""
    turn_id:    str              = field(default_factory=lambda: str(uuid.uuid4()))
    timestamp:  float            = field(default_factory=time.time)
    source:     str              = "text"
    metadata:   Dict[str, Any]   = field(default_factory=dict)

    # Patterns blocked in metadata keys
    _SECRET_PATTERNS: Tuple[str, ...] = field(
        default=(
            "api_key", "apikey", "secret", "password", "token",
            "bearer", "credential", "authorization", "auth",
            "private_key", "access_key",
        ),
        init=False, repr=False, compare=False,
    )

    def __post_init__(self) -> None:
        # role
        if self.role not in _VALID_ROLES:
            raise ConversationTurnError(
                f"role={self.role!r} is not allowed. "
                f"Valid values: {sorted(_VALID_ROLES)}"
            )
        # source
        if self.source not in _VALID_SOURCES:
            raise ConversationTurnError(
                f"source={self.source!r} is not allowed. "
                f"Valid values: {sorted(_VALID_SOURCES)}"
            )
        # text
        if not isinstance(self.text, str):
            raise ConversationTurnError("text must be a str.")
        stripped = self.text.strip()
        if not stripped:
            raise ConversationTurnError(
                "text must be non-empty and not whitespace-only."
            )
        if len(self.text) > _MAX_TEXT_LEN:
            raise ConversationTurnError(
                f"text length {len(self.text)} exceeds maximum {_MAX_TEXT_LEN}."
            )
        # intent
        if not isinstance(self.intent, str):
            raise ConversationTurnError("intent must be a str.")
        # timestamp
        if not isinstance(self.timestamp, (int, float)) or self.timestamp < 0:
            raise ConversationTurnError("timestamp must be a non-negative number.")
        # metadata
        self._validate_metadata(self.metadata)
        # Freeze metadata to prevent post-construction mutation
        object.__setattr__(self, "metadata", dict(self.metadata))

    def _validate_metadata(self, metadata: Dict[str, Any]) -> None:
        """Validate metadata: bounded, no secrets."""
        if not isinstance(metadata, dict):
            raise ConversationTurnError("metadata must be a dict.")
        if len(metadata) > _MAX_METADATA_KEYS:
            raise ConversationTurnError(
                f"metadata has {len(metadata)} keys; maximum is {_MAX_METADATA_KEYS}."
            )
        for key in metadata:
            key_lower = str(key).lower()
            if any(p in key_lower for p in self._SECRET_PATTERNS):
                raise ConversationTurnError(
                    f"metadata key {key!r} looks like a secret field. "
                    "No authentication data may be stored in ConversationTurn."
                )
            val = metadata[key]
            if isinstance(val, str) and len(val) > _MAX_METADATA_STR:
                raise ConversationTurnError(
                    f"metadata[{key!r}] string value exceeds {_MAX_METADATA_STR} characters."
                )

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary (safe to log)."""
        return {
            "turn_id":   self.turn_id[:8],
            "role":      self.role,
            "source":    self.source,
            "intent":    self.intent,
            "timestamp": self.timestamp,
            "text_len":  len(self.text),
            "text_preview": self.text[:60] + ("…" if len(self.text) > 60 else ""),
            "metadata_keys": list(self.metadata.keys()),
        }

    def __repr__(self) -> str:
        return (
            f"ConversationTurn("
            f"role={self.role!r}, "
            f"source={self.source!r}, "
            f"intent={self.intent!r}, "
            f"text={self.text[:40]!r}{'…' if len(self.text) > 40 else ''}, "
            f"id={self.turn_id[:8]})"
        )


# ─────────────────────────────────────────────────────────────────────────────
# ConversationSessionSnapshot — frozen read-only view
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class ConversationSessionSnapshot:
    """
    Frozen point-in-time view of a ConversationSession.

    Produced by :meth:`ConversationSession.snapshot()`.
    Safe to read from any thread without holding the session lock.

    Attributes
    ----------
    session_id             : str
    state                  : ConversationState
    started_at             : float
    last_activity_at       : float
    expires_at             : float
    source                 : str          — "text" | "voice" | "system"
    turns                  : tuple        — immutable ordered copy of turns
    pending_confirmation   : Optional[str]
    pending_clarification  : Optional[str]
    referenced_task_id     : Optional[str]
    current_topic          : str
    turn_count             : int
    """
    session_id:             str
    state:                  ConversationState
    started_at:             float
    last_activity_at:       float
    expires_at:             float
    source:                 str
    turns:                  Tuple[ConversationTurn, ...]
    pending_confirmation:   Optional[str]
    pending_clarification:  Optional[str]
    referenced_task_id:     Optional[str]
    current_topic:          str
    turn_count:             int

    def is_expired(self) -> bool:
        """Return True if this snapshot represents an expired session."""
        return (
            self.state == ConversationState.EXPIRED
            or time.time() > self.expires_at
        )

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable summary (safe to log)."""
        return {
            "session_id":           self.session_id[:8],
            "state":                self.state.value,
            "started_at":           self.started_at,
            "last_activity_at":     self.last_activity_at,
            "expires_at":           self.expires_at,
            "source":               self.source,
            "turn_count":           self.turn_count,
            "pending_confirmation": bool(self.pending_confirmation),
            "pending_clarification": bool(self.pending_clarification),
            "referenced_task_id":   self.referenced_task_id,
            "current_topic":        self.current_topic,
        }
