"""
core/application_agent/state.py
==================================
NEMO Phase 18 -- Application Agent: Execution State Tracker

Maintains inspectable execution state for the Application Agent.
Thread-safe via threading.Lock.

State is inspectable for debugging and diagnostic output.
No secrets are stored in state.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.application_agent.task import ApplicationTask, TaskStep


# =============================================================================
# ApplicationStateTracker
# =============================================================================

class ApplicationStateTracker:
    """
    Thread-safe tracker of current Application Agent execution state.

    Tracks:
      - Current application ID
      - Active task
      - Current step
      - Completed / failed steps
      - Recovery attempts
      - Overall timeline

    The state is always inspectable -- no action is taken here.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current_application_id: Optional[str] = None
        self._active_task: Optional[ApplicationTask] = None
        self._history: List[Dict[str, Any]] = []   # completed task summaries (capped at 20)
        self._recovery_attempts: Dict[str, int] = {}  # step_id -> attempt count
        self._created_at: float = time.time()

    # -------------------------------------------------------------------------
    # Application tracking
    # -------------------------------------------------------------------------

    def set_application(self, application_id: Optional[str]) -> None:
        with self._lock:
            self._current_application_id = application_id

    @property
    def current_application(self) -> Optional[str]:
        with self._lock:
            return self._current_application_id

    # -------------------------------------------------------------------------
    # Task tracking
    # -------------------------------------------------------------------------

    def start_task(self, task: ApplicationTask) -> None:
        with self._lock:
            self._active_task = task
            self._recovery_attempts.clear()

    def complete_task(self, task: ApplicationTask) -> None:
        with self._lock:
            summary = task.summary()
            self._history.append(summary)
            if len(self._history) > 20:
                self._history.pop(0)
            self._active_task = None
            self._recovery_attempts.clear()

    @property
    def active_task(self) -> Optional[ApplicationTask]:
        with self._lock:
            return self._active_task

    @property
    def has_active_task(self) -> bool:
        with self._lock:
            return self._active_task is not None

    # -------------------------------------------------------------------------
    # Step tracking
    # -------------------------------------------------------------------------

    def record_recovery_attempt(self, step_id: str) -> int:
        """Increment and return the recovery attempt count for step_id."""
        with self._lock:
            self._recovery_attempts[step_id] = self._recovery_attempts.get(step_id, 0) + 1
            return self._recovery_attempts[step_id]

    def recovery_attempts_for(self, step_id: str) -> int:
        with self._lock:
            return self._recovery_attempts.get(step_id, 0)

    # -------------------------------------------------------------------------
    # Inspection
    # -------------------------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        """Return a JSON-serialisable state snapshot (no secrets)."""
        with self._lock:
            task_summary = None
            current_step_info = None
            if self._active_task:
                task_summary = self._active_task.summary()
                cs = self._active_task.current_step()
                if cs:
                    current_step_info = cs.to_dict()

            return {
                "current_application":  self._current_application_id,
                "active_task":          task_summary,
                "current_step":         current_step_info,
                "recovery_attempts":    dict(self._recovery_attempts),
                "recent_tasks":         list(self._history[-5:]),
                "uptime_s":             round(time.time() - self._created_at, 1),
            }

    def clear(self) -> None:
        """Reset all state (does NOT cancel any running task -- call cancel first)."""
        with self._lock:
            self._current_application_id = None
            self._active_task = None
            self._recovery_attempts.clear()

    def __repr__(self) -> str:
        task_id = self._active_task.task_id if self._active_task else None
        return (
            f"<ApplicationStateTracker "
            f"app={self._current_application_id!r} "
            f"task={task_id!r}>"
        )
