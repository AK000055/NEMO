"""
ORBIT — core/conversation/session.py
======================================
NEMO Phase 21E-A — Conversation State Foundation

ConversationSession and ConversationSessionManager.

Architecture
------------
ConversationSession
    Mutable, thread-safe single-session state holder.
    All mutations require holding _lock (RLock).
    Produces immutable snapshots via .snapshot().

ConversationSessionManager
    Single-user session lifecycle controller.
    MAX_CONCURRENT_SESSIONS = 1 (one active session at a time).
    Thread-safe via internal RLock.

Design rules
------------
* No persistence to disk.
* No global conversation history across sessions.
* No LLM, network, subprocess, ModelRouter, VoiceEngine, AgentController calls.
* No PresenceEngine, MemoryEngine, ContextEngine calls.
* No external dependencies beyond Python stdlib.
* Session expiration is based on inactivity (last_activity_at + TTL).
* Expired sessions are not reused — a new session is created on next access.
* Bounded turn history: deque(maxlen=MAX_TURNS).
* Turn eviction is silent (oldest turn dropped when maxlen exceeded).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from typing import Any, Deque, Dict, List, Optional

from core.conversation.models import (
    MAX_TURNS,
    SESSION_TTL_SECONDS,
    ConversationSessionSnapshot,
    ConversationState,
    ConversationTurn,
    ConversationTurnError,
    _VALID_SOURCES,
)

_log = logging.getLogger("orbit.conversation.session")


# ─────────────────────────────────────────────────────────────────────────────
# Session-level error
# ─────────────────────────────────────────────────────────────────────────────

class ConversationSessionError(RuntimeError):
    """Raised on invalid session operations (e.g., mutating a terminal session)."""


# ─────────────────────────────────────────────────────────────────────────────
# ConversationSession
# ─────────────────────────────────────────────────────────────────────────────

class ConversationSession:
    """
    Mutable, thread-safe holder for a single conversation session's state.

    Parameters
    ----------
    session_id : str
        Unique session identifier (auto-generated UUID if not provided).
    source : str
        The primary input channel for this session: ``"text"`` | ``"voice"`` | ``"system"``.
    ttl_seconds : float
        Inactivity timeout after which the session is considered expired.
    max_turns : int
        Maximum number of turns kept in history (oldest evicted automatically).

    Thread safety
    -------------
    All public methods acquire ``_lock`` (a threading.RLock) before reading or
    mutating internal state.  The only exception is :meth:`snapshot()`, which
    reads state under the lock and returns an immutable value.
    """

    def __init__(
        self,
        session_id:  Optional[str]   = None,
        source:      str             = "text",
        ttl_seconds: float           = SESSION_TTL_SECONDS,
        max_turns:   int             = MAX_TURNS,
    ) -> None:
        if source not in _VALID_SOURCES:
            raise ConversationSessionError(
                f"source={source!r} is not allowed. "
                f"Valid values: {sorted(_VALID_SOURCES)}"
            )
        if ttl_seconds <= 0:
            raise ConversationSessionError(
                f"ttl_seconds must be positive; got {ttl_seconds!r}."
            )
        if not (1 <= max_turns <= 1000):
            raise ConversationSessionError(
                f"max_turns must be in [1, 1000]; got {max_turns!r}."
            )

        self._lock: threading.RLock = threading.RLock()

        self._session_id:            str             = session_id or str(uuid.uuid4())
        self._source:                str             = source
        self._ttl_seconds:           float           = ttl_seconds
        self._max_turns:             int             = max_turns

        now = time.time()
        self._started_at:            float           = now
        self._last_activity_at:      float           = now
        self._expires_at:            float           = now + ttl_seconds

        self._state:                 ConversationState = ConversationState.IDLE
        self._turns:                 Deque[ConversationTurn] = deque(maxlen=max_turns)

        self._pending_confirmation:  Optional[str]   = None
        self._pending_clarification: Optional[str]   = None
        self._referenced_task_id:    Optional[str]   = None
        self._current_topic:         str             = ""

    # ── Identity / read-only properties ──────────────────────────────────────

    @property
    def session_id(self) -> str:
        return self._session_id

    @property
    def source(self) -> str:
        return self._source

    @property
    def ttl_seconds(self) -> float:
        return self._ttl_seconds

    @property
    def max_turns(self) -> int:
        return self._max_turns

    # ── Thread-safe state accessors ───────────────────────────────────────────

    @property
    def state(self) -> ConversationState:
        with self._lock:
            return self._state

    @property
    def started_at(self) -> float:
        return self._started_at  # immutable after construction

    @property
    def last_activity_at(self) -> float:
        with self._lock:
            return self._last_activity_at

    @property
    def expires_at(self) -> float:
        with self._lock:
            return self._expires_at

    @property
    def turn_count(self) -> int:
        with self._lock:
            return len(self._turns)

    @property
    def pending_confirmation(self) -> Optional[str]:
        with self._lock:
            return self._pending_confirmation

    @property
    def pending_clarification(self) -> Optional[str]:
        with self._lock:
            return self._pending_clarification

    @property
    def referenced_task_id(self) -> Optional[str]:
        with self._lock:
            return self._referenced_task_id

    @property
    def current_topic(self) -> str:
        with self._lock:
            return self._current_topic

    # ── Expiration check ──────────────────────────────────────────────────────

    def is_expired(self) -> bool:
        """
        Return True if the session has exceeded its inactivity TTL or is
        already in a terminal state.
        """
        with self._lock:
            if self._state.is_terminal():
                return True
            return time.time() > self._expires_at

    # ── Turn management ───────────────────────────────────────────────────────

    def add_turn(self, turn: ConversationTurn) -> None:
        """
        Append *turn* to the bounded history.

        When the history is full (maxlen=:data:`MAX_TURNS`), the oldest turn
        is silently evicted.

        Raises
        ------
        ConversationSessionError
            When the session is in a terminal state (EXPIRED or CLOSED).
        ConversationTurnError
            When *turn* is not a :class:`ConversationTurn` instance.
        """
        if not isinstance(turn, ConversationTurn):
            raise ConversationTurnError(
                f"Expected ConversationTurn, got {type(turn).__name__!r}."
            )
        with self._lock:
            if self._state.is_terminal():
                raise ConversationSessionError(
                    f"Cannot add a turn to a {self._state.value} session "
                    f"(id={self._session_id[:8]})."
                )
            evicted = len(self._turns) == self._max_turns
            self._turns.append(turn)
            self._touch()
            if self._state == ConversationState.IDLE:
                self._state = ConversationState.ACTIVE
            if evicted:
                _log.debug(
                    "[SESSION %s] Oldest turn evicted (max_turns=%d).",
                    self._session_id[:8], self._max_turns,
                )

    def get_turns(self) -> List[ConversationTurn]:
        """Return an ordered list copy of all turns in history (oldest first)."""
        with self._lock:
            return list(self._turns)

    def get_recent_turns(self, n: int) -> List[ConversationTurn]:
        """Return the *n* most recent turns (oldest first among those selected)."""
        if n <= 0:
            return []
        with self._lock:
            turns = list(self._turns)
        return turns[-n:]

    # ── Pending confirmation ──────────────────────────────────────────────────

    def set_pending_confirmation(self, prompt: str) -> None:
        """
        Record that the session is waiting for user confirmation.

        Parameters
        ----------
        prompt : str
            The confirmation question presented to the user.
        """
        if not isinstance(prompt, str) or not prompt.strip():
            raise ConversationSessionError(
                "pending_confirmation prompt must be a non-empty str."
            )
        with self._lock:
            if self._state.is_terminal():
                raise ConversationSessionError(
                    f"Cannot set pending_confirmation on a {self._state.value} session."
                )
            self._pending_confirmation = prompt
            self._state = ConversationState.WAITING_CONFIRMATION
            self._touch()

    def clear_pending_confirmation(self) -> None:
        """Clear the pending confirmation and return to ACTIVE state."""
        with self._lock:
            self._pending_confirmation = None
            if self._state == ConversationState.WAITING_CONFIRMATION:
                self._state = (
                    ConversationState.ACTIVE
                    if len(self._turns) > 0
                    else ConversationState.IDLE
                )
            self._touch()

    # ── Pending clarification ─────────────────────────────────────────────────

    def set_pending_clarification(self, prompt: str) -> None:
        """
        Record that the session is waiting for user clarification.

        Parameters
        ----------
        prompt : str
            The clarification question presented to the user.
        """
        if not isinstance(prompt, str) or not prompt.strip():
            raise ConversationSessionError(
                "pending_clarification prompt must be a non-empty str."
            )
        with self._lock:
            if self._state.is_terminal():
                raise ConversationSessionError(
                    f"Cannot set pending_clarification on a {self._state.value} session."
                )
            self._pending_clarification = prompt
            self._state = ConversationState.WAITING_CLARIFICATION
            self._touch()

    def clear_pending_clarification(self) -> None:
        """Clear the pending clarification and return to ACTIVE state."""
        with self._lock:
            self._pending_clarification = None
            if self._state == ConversationState.WAITING_CLARIFICATION:
                self._state = (
                    ConversationState.ACTIVE
                    if len(self._turns) > 0
                    else ConversationState.IDLE
                )
            self._touch()

    # ── Metadata fields ───────────────────────────────────────────────────────

    def set_referenced_task(self, task_id: Optional[str]) -> None:
        """Set the AgentRequest.request_id of the currently referenced task."""
        with self._lock:
            if self._state.is_terminal():
                raise ConversationSessionError(
                    f"Cannot set referenced_task_id on a {self._state.value} session."
                )
            self._referenced_task_id = task_id
            self._touch()

    def set_current_topic(self, topic: str) -> None:
        """Set the inferred topic label for the current session."""
        if not isinstance(topic, str):
            raise ConversationSessionError("current_topic must be a str.")
        with self._lock:
            if self._state.is_terminal():
                raise ConversationSessionError(
                    f"Cannot set current_topic on a {self._state.value} session."
                )
            self._current_topic = topic
            self._touch()

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def expire(self) -> None:
        """
        Transition session to EXPIRED state.

        Expired sessions are not reused.  The manager will create a new session
        on next access.  No state is persisted.
        """
        with self._lock:
            if self._state == ConversationState.CLOSED:
                return
            _log.info(
                "[SESSION %s] Expired (turns=%d topic=%r).",
                self._session_id[:8], len(self._turns), self._current_topic,
            )
            self._state = ConversationState.EXPIRED

    def close(self) -> None:
        """
        Explicitly close the session.

        A closed session is terminal and accepts no further turns.
        """
        with self._lock:
            _log.info(
                "[SESSION %s] Closed (turns=%d).",
                self._session_id[:8], len(self._turns),
            )
            self._state = ConversationState.CLOSED

    # ── Snapshot ──────────────────────────────────────────────────────────────

    def snapshot(self) -> ConversationSessionSnapshot:
        """
        Return a frozen immutable point-in-time view of this session.

        Safe to read from any thread without holding the session lock.
        """
        with self._lock:
            return ConversationSessionSnapshot(
                session_id             = self._session_id,
                state                  = self._state,
                started_at             = self._started_at,
                last_activity_at       = self._last_activity_at,
                expires_at             = self._expires_at,
                source                 = self._source,
                turns                  = tuple(self._turns),
                pending_confirmation   = self._pending_confirmation,
                pending_clarification  = self._pending_clarification,
                referenced_task_id     = self._referenced_task_id,
                current_topic          = self._current_topic,
                turn_count             = len(self._turns),
            )

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _touch(self) -> None:
        """Update last_activity_at and extend expiry. Caller must hold _lock."""
        now = time.time()
        self._last_activity_at = now
        self._expires_at = now + self._ttl_seconds

    def __repr__(self) -> str:
        with self._lock:
            return (
                f"<ConversationSession id={self._session_id[:8]} "
                f"state={self._state.value} "
                f"turns={len(self._turns)}/{self._max_turns} "
                f"source={self._source!r}>"
            )


# ─────────────────────────────────────────────────────────────────────────────
# ConversationSessionManager
# ─────────────────────────────────────────────────────────────────────────────

MAX_CONCURRENT_SESSIONS: int = 1


class ConversationSessionManager:
    """
    Single-user conversation session lifecycle controller.

    Design rules
    ------------
    * At most :data:`MAX_CONCURRENT_SESSIONS` (= 1) active session at a time.
    * An expired or closed session is replaced by a new one on next access.
    * All public methods are thread-safe.
    * No persistence.  No LLM, network, subprocess calls.

    Parameters
    ----------
    ttl_seconds : float
        Session inactivity timeout (default :data:`SESSION_TTL_SECONDS`).
    max_turns : int
        Bounded history per session (default :data:`MAX_TURNS`).
    default_source : str
        Default input channel for newly created sessions.

    Usage
    -----
    .. code-block:: python

        manager = ConversationSessionManager()

        # Add a turn (creates a session automatically):
        manager.add_turn(ConversationTurn(role="user", text="hello"))

        # Read current session snapshot:
        snap = manager.get_current_session().snapshot()

        # Pending confirmation:
        manager.set_pending_confirmation("Delete file X. Confirm?")
        manager.clear_pending_confirmation()

        # Full reset:
        manager.reset()
    """

    def __init__(
        self,
        ttl_seconds:    float = SESSION_TTL_SECONDS,
        max_turns:      int   = MAX_TURNS,
        default_source: str   = "text",
    ) -> None:
        if default_source not in _VALID_SOURCES:
            raise ConversationSessionError(
                f"default_source={default_source!r} is not allowed. "
                f"Valid values: {sorted(_VALID_SOURCES)}"
            )
        self._ttl_seconds    = ttl_seconds
        self._max_turns      = max_turns
        self._default_source = default_source

        self._lock: threading.RLock = threading.RLock()
        self._session: Optional[ConversationSession] = None

    # ── Session lifecycle ─────────────────────────────────────────────────────

    def create_session(self, source: Optional[str] = None) -> ConversationSession:
        """
        Create a new session, discarding any current session.

        Parameters
        ----------
        source : str, optional
            Input channel override.  Defaults to :attr:`default_source`.

        Returns
        -------
        ConversationSession
            The newly created session.
        """
        effective_source = source or self._default_source
        with self._lock:
            if self._session is not None and not self._session.state.is_terminal():
                _log.debug(
                    "[MANAGER] Replacing active session %s with new one.",
                    self._session.session_id[:8],
                )
                # Close the old session rather than leaving it dangling
                try:
                    self._session.close()
                except Exception:
                    pass
            self._session = ConversationSession(
                source      = effective_source,
                ttl_seconds = self._ttl_seconds,
                max_turns   = self._max_turns,
            )
            _log.info(
                "[MANAGER] Session created: id=%s source=%r ttl=%.0fs max_turns=%d.",
                self._session.session_id[:8],
                effective_source,
                self._ttl_seconds,
                self._max_turns,
            )
            return self._session

    def get_current_session(self) -> Optional[ConversationSession]:
        """
        Return the current active session, or None if no session exists or
        the current session is expired/closed.

        Does NOT automatically create a new session.
        """
        with self._lock:
            sess = self._session
            if sess is None:
                return None
            if sess.is_expired() and not sess.state.is_terminal():
                sess.expire()
            if sess.state.is_terminal():
                return None
            return sess

    def get_or_create_session(self, source: Optional[str] = None) -> ConversationSession:
        """
        Return the current active session, or create a new one if none exists
        or the current one is expired/closed.

        Parameters
        ----------
        source : str, optional
            Passed to :meth:`create_session` when a new session is needed.

        Returns
        -------
        ConversationSession
            Always returns a non-terminal session.
        """
        with self._lock:
            sess = self._session
            if sess is not None:
                if sess.is_expired() and not sess.state.is_terminal():
                    sess.expire()
                if not sess.state.is_terminal():
                    return sess
            return self.create_session(source=source)

    # ── Delegating helpers ────────────────────────────────────────────────────
    # These methods get-or-create a session, then delegate.

    def add_turn(
        self,
        turn: ConversationTurn,
        source: Optional[str] = None,
    ) -> None:
        """
        Add *turn* to the current session (creating one if needed).

        Parameters
        ----------
        turn : ConversationTurn
            The turn to append.
        source : str, optional
            Session source used if a new session is created.
        """
        sess = self.get_or_create_session(source=source)
        sess.add_turn(turn)

    def set_pending_confirmation(self, prompt: str) -> None:
        """Set pending confirmation on the current session (creating if needed)."""
        self.get_or_create_session().set_pending_confirmation(prompt)

    def clear_pending_confirmation(self) -> None:
        """Clear pending confirmation.  No-op when no active session."""
        with self._lock:
            if self._session is not None and not self._session.state.is_terminal():
                self._session.clear_pending_confirmation()

    def set_pending_clarification(self, prompt: str) -> None:
        """Set pending clarification on the current session (creating if needed)."""
        self.get_or_create_session().set_pending_clarification(prompt)

    def clear_pending_clarification(self) -> None:
        """Clear pending clarification.  No-op when no active session."""
        with self._lock:
            if self._session is not None and not self._session.state.is_terminal():
                self._session.clear_pending_clarification()

    def set_current_topic(self, topic: str) -> None:
        """Set current topic on the current session (creating if needed)."""
        self.get_or_create_session().set_current_topic(topic)

    def set_referenced_task(self, task_id: Optional[str]) -> None:
        """Set referenced task ID on the current session (creating if needed)."""
        self.get_or_create_session().set_referenced_task(task_id)

    # ── Expiration check ──────────────────────────────────────────────────────

    def is_expired(self) -> bool:
        """
        Return True when there is no active non-terminal session.

        This includes: no session ever created, or current session expired/closed.
        """
        with self._lock:
            if self._session is None:
                return True
            if self._session.is_expired() and not self._session.state.is_terminal():
                self._session.expire()
            return self._session.state.is_terminal()

    # ── Lifecycle ─────────────────────────────────────────────────────────────

    def expire_current_session(self) -> None:
        """
        Mark the current session as EXPIRED.

        Next call to :meth:`get_or_create_session` will create a new session.
        """
        with self._lock:
            if self._session is not None and not self._session.state.is_terminal():
                self._session.expire()

    def reset(self) -> None:
        """
        Discard the current session entirely.

        After reset, :meth:`get_current_session` returns None until a new
        session is created.  No state is persisted.
        """
        with self._lock:
            if self._session is not None:
                try:
                    if not self._session.state.is_terminal():
                        self._session.close()
                except Exception:
                    pass
            self._session = None
            _log.info("[MANAGER] Session manager reset.")

    def close(self) -> None:
        """
        Close the current session explicitly.

        Equivalent to :meth:`expire_current_session` but uses CLOSED state.
        """
        with self._lock:
            if self._session is not None and not self._session.state.is_terminal():
                self._session.close()

    # ── Introspection ─────────────────────────────────────────────────────────

    def get_stats(self) -> Dict[str, Any]:
        """Return a dict of runtime statistics for this manager."""
        with self._lock:
            sess = self._session
            if sess is None:
                return {
                    "has_session":       False,
                    "session_state":     None,
                    "turn_count":        0,
                    "pending_confirm":   False,
                    "pending_clarify":   False,
                    "current_topic":     "",
                    "referenced_task":   None,
                }
            return {
                "has_session":       True,
                "session_id":        sess.session_id[:8],
                "session_state":     sess.state.value,
                "turn_count":        sess.turn_count,
                "pending_confirm":   sess.pending_confirmation is not None,
                "pending_clarify":   sess.pending_clarification is not None,
                "current_topic":     sess.current_topic,
                "referenced_task":   sess.referenced_task_id,
            }

    def __repr__(self) -> str:
        with self._lock:
            sid = self._session.session_id[:8] if self._session else "none"
            st  = self._session.state.value   if self._session else "—"
        return f"<ConversationSessionManager session={sid} state={st}>"
