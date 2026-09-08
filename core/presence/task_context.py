
"""
core/presence/task_context.py
================================
NEMO Phase 21B -- Task-Local Context

Lightweight task context that combines PresenceState + ActivityHypothesis
into a structured, bounded-history context object.

This is NOT a duplicate of the existing NEMO task manager.
It does NOT execute tasks.  It is CONTEXT DATA only.
"""
from __future__ import annotations

import logging
import time
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional

from core.presence.activity_models import ActivityHypothesis, ActivityTransition, ActivityType
from core.presence.models import PresenceState, PresenceMode

log = logging.getLogger("orbit.presence.task")


# ─────────────────────────────────────────────────────────────────────────────
# TaskContext  (data only)
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class TaskContext:
    """
    Snapshot of the current task-local context.

    This is CONTEXT DATA — not a command, not an execution request.

    Fields
    ------
    task_id             : Session-scoped identifier (changes on mode restart).
    inferred_activity   : Current ActivityHypothesis.
    active_application  : Current foreground app.
    recent_apps         : Last 5 distinct apps visited (most-recent first).
    recent_transitions  : Last 10 activity transitions.
    session_duration_s  : Seconds since session start.
    confidence          : Convenience alias for inferred_activity.confidence.
    metadata            : Non-sensitive supplementary key-value pairs.
    created_at          : When this context snapshot was taken.
    """
    task_id            : str
    inferred_activity  : ActivityHypothesis
    active_application : str                    = ""
    recent_apps        : List[str]              = field(default_factory=list)
    recent_transitions : List[ActivityTransition] = field(default_factory=list)
    session_duration_s : float                  = 0.0
    confidence         : float                  = 0.0
    metadata           : Dict                   = field(default_factory=dict)
    created_at         : float                  = field(default_factory=time.time)

    def to_dict(self) -> Dict:
        return {
            "task_id":             self.task_id,
            "inferred_activity":   self.inferred_activity.to_dict(),
            "active_application":  self.active_application,
            "recent_apps":         self.recent_apps,
            "recent_transitions":  [t.to_dict() for t in self.recent_transitions],
            "session_duration_s":  round(self.session_duration_s, 1),
            "confidence":          round(self.confidence, 3),
            "metadata":            self.metadata,
            "created_at":          self.created_at,
        }

    def __repr__(self) -> str:
        act = self.inferred_activity.activity_type
        return (f"TaskContext(task={self.task_id[:8]}, "
                f"activity={act}, conf={self.confidence:.2f})")


# ─────────────────────────────────────────────────────────────────────────────
# TaskContextManager
# ─────────────────────────────────────────────────────────────────────────────

class TaskContextManager:
    """
    Produces and maintains TaskContext snapshots.

    Maintains bounded history of recent TaskContext snapshots.
    Thread-safe.  Not a duplicate of any existing task engine.

    Security invariants
    -------------------
    - No execute() or process-launch methods.
    - No cloud calls.
    - No subprocess usage.
    - Context is DATA only.
    """
    DEFAULT_HISTORY_MAXLEN = 50
    DEFAULT_APP_HISTORY    = 5
    DEFAULT_TRANSITION_HISTORY = 10

    def __init__(self, config: Optional[Dict] = None):
        self._config = config or {}
        self._lock = threading.Lock()
        self._task_id: str = uuid.uuid4().hex[:16]
        self._session_start: float = time.monotonic()
        self._history: Deque[TaskContext] = deque(
            maxlen=int(self._config.get("history_maxlen", self.DEFAULT_HISTORY_MAXLEN)))
        self._app_history: Deque[str] = deque(
            maxlen=int(self._config.get("app_history_size", self.DEFAULT_APP_HISTORY)))
        self._last_app: str = ""

    def build(self, state: PresenceState,
              hypothesis: ActivityHypothesis,
              transitions: Optional[List[ActivityTransition]] = None) -> TaskContext:
        """
        Build a new TaskContext from current state + hypothesis.
        Updates internal app history.
        """
        transitions = transitions or []
        with self._lock:
            # Update app history
            if state.active_application and state.active_application != self._last_app:
                self._last_app = state.active_application
                self._app_history.appendleft(state.active_application)

            session_dur = time.monotonic() - self._session_start
            recent_apps = list(self._app_history)

            ctx = TaskContext(
                task_id            = self._task_id,
                inferred_activity  = hypothesis,
                active_application = state.active_application,
                recent_apps        = recent_apps[:self.DEFAULT_APP_HISTORY],
                recent_transitions = transitions[:self.DEFAULT_TRANSITION_HISTORY],
                session_duration_s = session_dur,
                confidence         = hypothesis.confidence,
                metadata           = {
                    "mode":           str(state.mode),
                    "privacy_level":  str(state.privacy_level),
                    "resource_state": str(state.resource_state),
                    "user_activity":  str(state.user_activity),
                },
            )
            self._history.append(ctx)
            return ctx

    def reset_session(self) -> None:
        """Reset session state (e.g., when mode changes to OFF)."""
        with self._lock:
            self._task_id = uuid.uuid4().hex[:16]
            self._session_start = time.monotonic()
            self._app_history.clear()
            self._last_app = ""

    def current(self) -> Optional[TaskContext]:
        with self._lock:
            return self._history[-1] if self._history else None

    def recent_contexts(self, n: int = 5) -> List[TaskContext]:
        with self._lock:
            items = list(self._history)
        return list(reversed(items[-n:]))

    @property
    def session_duration_s(self) -> float:
        return time.monotonic() - self._session_start

    @property
    def task_id(self) -> str:
        with self._lock:
            return self._task_id

    @property
    def history_size(self) -> int:
        with self._lock:
            return len(self._history)
