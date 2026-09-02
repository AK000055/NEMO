"""
core/application_agent/state.py
==================================
NEMO Phase 20 -- Application Agent: Execution State Tracker (hardened)

Maintains inspectable execution state for the Application Agent.
Thread-safe via threading.Lock.

Phase 20 additions:
  - elapsed_time per step
  - retries counter (updated by executor)
  - recovery_actions list (what was done during recovery)
  - verification_status per step
  - final_result (structured string set at task completion)
  - task_id top-level property
  - record_recovery_action() method
  - record_verification() method
  - set_final_result() method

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

    Tracks (Phase 20):
      - Current application ID
      - Active task / task_id
      - Current step index and info
      - Elapsed time (per step and total)
      - Recovery attempts and recovery actions per step
      - Verification status per step
      - Final result string
      - Overall timeline

    The state is always inspectable -- no action is taken here.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._current_application_id: Optional[str] = None
        self._active_task: Optional[ApplicationTask] = None
        self._history: List[Dict[str, Any]] = []   # completed task summaries (capped at 20)
        self._recovery_attempts: Dict[str, int] = {}    # step_id -> attempt count
        self._recovery_actions: Dict[str, List[str]] = {}  # step_id -> [action descriptions]
        self._verification_status: Dict[str, str] = {}   # step_id -> "passed"/"failed"/"skipped"
        self._step_start_times: Dict[str, float] = {}    # step_id -> perf_counter start
        self._step_elapsed: Dict[str, float] = {}        # step_id -> elapsed seconds
        self._final_result: Optional[str] = None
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
            self._recovery_actions.clear()
            self._verification_status.clear()
            self._step_start_times.clear()
            self._step_elapsed.clear()
            self._final_result = None

    def complete_task(self, task: ApplicationTask) -> None:
        with self._lock:
            summary = task.summary()
            self._history.append(summary)
            if len(self._history) > 20:
                self._history.pop(0)
            self._active_task = None
            self._recovery_attempts.clear()
            self._recovery_actions.clear()
            self._verification_status.clear()
            self._step_start_times.clear()

    @property
    def active_task(self) -> Optional[ApplicationTask]:
        with self._lock:
            return self._active_task

    @property
    def has_active_task(self) -> bool:
        with self._lock:
            return self._active_task is not None

    @property
    def task_id(self) -> Optional[str]:
        """Top-level task_id property for observability."""
        with self._lock:
            return self._active_task.task_id if self._active_task else None

    # -------------------------------------------------------------------------
    # Step timing
    # -------------------------------------------------------------------------

    def record_step_start(self, step_id: str) -> None:
        """Record the start time for a step (call at step begin)."""
        with self._lock:
            self._step_start_times[step_id] = time.perf_counter()

    def record_step_end(self, step_id: str) -> float:
        """Record the end time for a step. Returns elapsed seconds."""
        with self._lock:
            start = self._step_start_times.get(step_id)
            elapsed = (time.perf_counter() - start) if start is not None else 0.0
            self._step_elapsed[step_id] = elapsed
            return elapsed

    def elapsed_for_step(self, step_id: str) -> float:
        with self._lock:
            return self._step_elapsed.get(step_id, 0.0)

    # -------------------------------------------------------------------------
    # Recovery tracking
    # -------------------------------------------------------------------------

    def record_recovery_attempt(self, step_id: str) -> int:
        """Increment and return the recovery attempt count for step_id."""
        with self._lock:
            self._recovery_attempts[step_id] = self._recovery_attempts.get(step_id, 0) + 1
            return self._recovery_attempts[step_id]

    def recovery_attempts_for(self, step_id: str) -> int:
        with self._lock:
            return self._recovery_attempts.get(step_id, 0)

    def record_recovery_action(self, step_id: str, action_description: str) -> None:
        """
        Record a recovery action taken for a step.

        Parameters
        ----------
        step_id : str
            The step identifier.
        action_description : str
            Human-readable description of the recovery action taken
            (e.g. "refocus_window", "switch_to_vision", "wait_and_retry").
        """
        with self._lock:
            if step_id not in self._recovery_actions:
                self._recovery_actions[step_id] = []
            self._recovery_actions[step_id].append(action_description)

    def recovery_actions_for(self, step_id: str) -> List[str]:
        with self._lock:
            return list(self._recovery_actions.get(step_id, []))

    # -------------------------------------------------------------------------
    # Verification tracking
    # -------------------------------------------------------------------------

    def record_verification(self, step_id: str, passed: bool) -> None:
        """
        Record the verification outcome for a step.

        Parameters
        ----------
        step_id : str
            The step identifier.
        passed : bool
            True if verification passed, False if failed.
        """
        with self._lock:
            self._verification_status[step_id] = "passed" if passed else "failed"

    def verification_status_for(self, step_id: str) -> str:
        """Returns 'passed', 'failed', or 'unknown'."""
        with self._lock:
            return self._verification_status.get(step_id, "unknown")

    # -------------------------------------------------------------------------
    # Final result
    # -------------------------------------------------------------------------

    def set_final_result(self, result: str) -> None:
        """
        Set the final result string at task completion.

        Parameters
        ----------
        result : str
            Human-readable final result description, e.g.:
            "Task completed: 5/6 steps succeeded. File saved to /tmp/report.docx"
        """
        with self._lock:
            self._final_result = result

    @property
    def final_result(self) -> Optional[str]:
        with self._lock:
            return self._final_result

    # -------------------------------------------------------------------------
    # Inspection
    # -------------------------------------------------------------------------

    def snapshot(self) -> Dict[str, Any]:
        """Return a JSON-serialisable state snapshot (no secrets)."""
        with self._lock:
            task_summary = None
            current_step_info = None
            total_retries = 0
            all_recovery_actions: List[str] = []
            all_verification: Dict[str, str] = {}

            if self._active_task:
                task_summary = self._active_task.summary()
                cs = self._active_task.current_step()
                if cs:
                    current_step_info = cs.to_dict()

            total_retries = sum(self._recovery_attempts.values())
            for actions in self._recovery_actions.values():
                all_recovery_actions.extend(actions)
            all_verification = dict(self._verification_status)

            return {
                "task_id":              self._active_task.task_id if self._active_task else None,
                "current_application":  self._current_application_id,
                "active_task":          task_summary,
                "current_step":         current_step_info,
                "elapsed_time_s":       {k: round(v, 3) for k, v in self._step_elapsed.items()},
                "retries":              total_retries,
                "recovery_attempts":    dict(self._recovery_attempts),
                "recovery_actions":     all_recovery_actions,
                "verification_status":  all_verification,
                "final_result":         self._final_result,
                "recent_tasks":         list(self._history[-5:]),
                "uptime_s":             round(time.time() - self._created_at, 1),
            }

    def clear(self) -> None:
        """Reset all state (does NOT cancel any running task -- call cancel first)."""
        with self._lock:
            self._current_application_id = None
            self._active_task = None
            self._recovery_attempts.clear()
            self._recovery_actions.clear()
            self._verification_status.clear()
            self._step_start_times.clear()
            self._step_elapsed.clear()
            self._final_result = None

    def __repr__(self) -> str:
        with self._lock:
            task_id = self._active_task.task_id if self._active_task else None
            return (
                f"<ApplicationStateTracker "
                f"app={self._current_application_id!r} "
                f"task={task_id!r}>"
            )
