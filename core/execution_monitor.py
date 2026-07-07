"""
ORBIT — core/execution_monitor.py
====================================
Execution Monitor: Phase 4 of the ORBIT Brain.

Supervises execution of ORBIT plans, observing progress, recording timing,
tracking failures, enforcing retry policy, and maintaining execution history.

Architecture
------------

    User goal
      └─ IntentRouter            (Phase 1 — classify)
           └─ DecisionRouter       (Phase 2 — route)
                └─ AutonomousPlanner  (Phase 3 — plan)
                     └─ ExecutionMonitor  (Phase 4 — supervise)
                          └─ TaskAutomationEngine  (unchanged — executes)

The monitor is NOT an execution engine.
  • It does not call tools directly.
  • It does not modify the workflow or steps.
  • It wraps the existing engine call to observe before, during, and after.
  • All execution logic remains in TaskAutomationEngine.

Execution states
----------------
  PENDING   → step queued, not yet started
  RUNNING   → step currently executing
  SUCCESS   → step completed successfully
  FAILED    → step failed, no more retries
  RETRYING  → step failed, retry in progress
  SKIPPED   → step skipped (dependency failed or halted workflow)
  CANCELLED → session cancelled before step ran
  COMPLETED → session-level terminal state (all steps resolved)

Retry policy
------------
  Retry only when PlanStep.can_retry == True.
  Maximum retries per step: configurable (default 3).
  On retry exhaustion: record FAILED, expose retriable metadata.
  Future Agent Controller will decide recovery strategy.

History
-------
  Rolling buffer of last 25 ExecutionSession objects.
  Each session records goal, duration, success/failure counts, retry counts.
  Future Memory Engine will consume this history.

Future compatibility
--------------------
  Designed for ORBIT Agent Mode.  Future components will consume:
    • session.history         — step-level execution trace
    • session.failed_steps    — retry-eligible failures
    • get_retriable_steps()   — list of steps that can be replanned
    • session.metadata        — arbitrary planner / provider context

Usage
-----
  from core.execution_monitor import ExecutionMonitor, RetryPolicy

  monitor = ExecutionMonitor(retry_policy=RetryPolicy(max_retries=3))

  session = monitor.start_session(plan, goal="open my workspace")
  result  = engine.run(executable_steps)
  monitor.record_result(session, result, executable_steps)

  print(session.progress)           # 0.85
  print(session.status)             # ExecutionState.COMPLETED
  print(monitor.format_progress(session))
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from core.autonomous_planner import ExecutionPlan, PlanStep

_log = logging.getLogger("orbit.execution_monitor")

# History capacity (shared with Intent/Decision history)
MONITOR_HISTORY_SIZE = 25


# ══════════════════════════════════════════════════════════════════════════════
# Execution States
# ══════════════════════════════════════════════════════════════════════════════

class ExecutionState(str, Enum):
    """
    Canonical execution states for both steps and sessions.

    Inherits from ``str`` so values compare equal to plain strings
    (e.g. ``state == "success"``).
    """
    PENDING   = "pending"
    RUNNING   = "running"
    SUCCESS   = "success"
    FAILED    = "failed"
    RETRYING  = "retrying"
    SKIPPED   = "skipped"
    CANCELLED = "cancelled"
    COMPLETED = "completed"

    def is_terminal(self) -> bool:
        """True if the state is a final (non-transient) state."""
        return self in (
            ExecutionState.SUCCESS,
            ExecutionState.FAILED,
            ExecutionState.SKIPPED,
            ExecutionState.CANCELLED,
            ExecutionState.COMPLETED,
        )

    def is_ok(self) -> bool:
        """True if the state represents a successful outcome."""
        return self in (ExecutionState.SUCCESS, ExecutionState.COMPLETED)


# ══════════════════════════════════════════════════════════════════════════════
# Retry Policy
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class RetryPolicy:
    """
    Configurable retry rules for the Execution Monitor.

    Attributes
    ----------
    max_retries : int
        Maximum retry attempts per step (0 = no retries).
    retry_on_partial : bool
        Whether to retry steps that partially succeeded.
    backoff_s : float
        Base back-off delay in seconds between retries.
        Delay = backoff_s × attempt_number.
    """
    max_retries:      int   = 3
    retry_on_partial: bool  = False
    backoff_s:        float = 0.0   # Non-blocking — kept as metadata only in Phase 4

    def can_retry(self, step_can_retry: bool, attempt: int) -> bool:
        """
        Return True if another retry is permitted.

        Args:
            step_can_retry: The ``can_retry`` flag from the PlanStep.
            attempt:        Number of attempts already made (0-based).
        """
        return step_can_retry and attempt < self.max_retries


# ══════════════════════════════════════════════════════════════════════════════
# StepExecutionState dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class StepExecutionState:
    """
    Runtime execution state for a single :class:`~core.autonomous_planner.PlanStep`.

    Attributes
    ----------
    step_id : int
        Matches ``PlanStep.id``.
    engine : str
        Engine that executed (or was planned to execute) this step.
    action : str
        Action name for this step.
    status : ExecutionState
        Current execution state.
    started_at : float
        ``time.time()`` when the step started, or 0.0 if not yet started.
    completed_at : float
        ``time.time()`` when the step completed, or 0.0 if not yet complete.
    duration : float
        Wall-clock duration in seconds (0.0 while running).
    retry_count : int
        Number of retry attempts so far.
    error : str
        Error message on failure, empty string otherwise.
    result : Any
        Raw result returned by the engine for this step.
    """
    step_id:      int
    engine:       str
    action:       str
    status:       ExecutionState = ExecutionState.PENDING
    started_at:   float          = 0.0
    completed_at: float          = 0.0
    duration:     float          = 0.0
    retry_count:  int            = 0
    error:        str            = ""
    result:       Any            = None

    def mark_running(self) -> None:
        """Transition to RUNNING, recording start time."""
        self.status     = ExecutionState.RUNNING
        self.started_at = time.time()

    def mark_success(self, result: Any = None) -> None:
        """Transition to SUCCESS, recording completion time and duration."""
        self.status       = ExecutionState.SUCCESS
        self.completed_at = time.time()
        self.duration     = round(self.completed_at - self.started_at, 4)
        self.result       = result

    def mark_failed(self, error: str = "") -> None:
        """Transition to FAILED."""
        self.status       = ExecutionState.FAILED
        self.completed_at = time.time()
        self.duration     = round(self.completed_at - self.started_at, 4)
        self.error        = error

    def mark_retrying(self) -> None:
        """Transition to RETRYING, incrementing retry_count."""
        self.status      = ExecutionState.RETRYING
        self.retry_count += 1

    def mark_skipped(self, reason: str = "") -> None:
        """Transition to SKIPPED."""
        self.status = ExecutionState.SKIPPED
        self.error  = reason

    def mark_cancelled(self) -> None:
        """Transition to CANCELLED."""
        self.status = ExecutionState.CANCELLED

    def to_dict(self) -> Dict[str, Any]:
        """Return a JSON-serialisable dict of this step's state."""
        return {
            "step_id":      self.step_id,
            "engine":       self.engine,
            "action":       self.action,
            "status":       self.status.value,
            "started_at":   self.started_at,
            "completed_at": self.completed_at,
            "duration":     self.duration,
            "retry_count":  self.retry_count,
            "error":        self.error,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"StepExecutionState(id={self.step_id}, engine={self.engine!r}, "
            f"status={self.status.value!r}, duration={self.duration:.2f}s)"
        )


# ══════════════════════════════════════════════════════════════════════════════
# ExecutionSession dataclass
# ══════════════════════════════════════════════════════════════════════════════

@dataclass
class ExecutionSession:
    """
    A single execution session — lifecycle of one ORBIT command from plan to result.

    Attributes
    ----------
    session_id : str
        UUID4 identifying this session uniquely.
    goal : str
        The resolved user goal for this session.
    plan : ExecutionPlan | None
        The associated autonomous plan (may be None for legacy commands).
    status : ExecutionState
        Overall session status.
    started_at : float
        ``time.time()`` when the session started.
    completed_at : float
        ``time.time()`` when the session ended (0.0 while running).
    current_step : int
        ID of the step currently executing (0 = none started).
    completed_steps : List[int]
        Step IDs that completed successfully.
    failed_steps : List[int]
        Step IDs that failed after all retries.
    skipped_steps : List[int]
        Step IDs that were skipped.
    retry_count : int
        Total retry attempts across all steps.
    progress : float
        Fraction of steps resolved in [0.0, 1.0].
    estimated_remaining_time : float
        Estimated remaining execution time in seconds.
    history : List[StepExecutionState]
        Ordered step execution records.
    metadata : Dict[str, Any]
        Arbitrary session metadata (plan mode, provider, timing…).
    """
    session_id:               str
    goal:                     str
    plan:                     Optional[Any]   = None
    status:                   ExecutionState  = ExecutionState.PENDING
    started_at:               float           = 0.0
    completed_at:             float           = 0.0
    current_step:             int             = 0
    completed_steps:          List[int]       = field(default_factory=list)
    failed_steps:             List[int]       = field(default_factory=list)
    skipped_steps:            List[int]       = field(default_factory=list)
    retry_count:              int             = 0
    progress:                 float           = 0.0
    estimated_remaining_time: float           = 0.0
    history:                  List[StepExecutionState] = field(default_factory=list)
    metadata:                 Dict[str, Any]  = field(default_factory=dict)

    @property
    def total_steps(self) -> int:
        """Total steps planned (from history length)."""
        return len(self.history)

    @property
    def duration(self) -> float:
        """Wall-clock duration so far (seconds)."""
        end = self.completed_at if self.completed_at else time.time()
        return round(end - self.started_at, 3) if self.started_at else 0.0

    @property
    def success_count(self) -> int:
        return len(self.completed_steps)

    @property
    def failure_count(self) -> int:
        return len(self.failed_steps)

    @property
    def skipped_count(self) -> int:
        return len(self.skipped_steps)

    def to_summary(self) -> Dict[str, Any]:
        """Return a compact summary suitable for history storage."""
        return {
            "session_id":    self.session_id,
            "goal":          self.goal,
            "status":        self.status.value,
            "duration":      self.duration,
            "total_steps":   self.total_steps,
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "skipped_count": self.skipped_count,
            "retry_count":   self.retry_count,
            "started_at":    self.started_at,
        }

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"ExecutionSession(id={self.session_id[:8]}, "
            f"goal={self.goal[:40]!r}, "
            f"status={self.status.value!r}, "
            f"progress={self.progress:.0%})"
        )


# ══════════════════════════════════════════════════════════════════════════════
# ExecutionMonitor
# ══════════════════════════════════════════════════════════════════════════════

class ExecutionMonitor:
    """
    Phase 4 of the ORBIT Brain — runtime supervisor for execution plans.

    The monitor is **not** an execution engine.  It observes execution,
    records step-level state, enforces retry policy, and maintains history.

    All execution logic remains in :class:`~modules.task_automation.TaskAutomationEngine`.

    Parameters
    ----------
    retry_policy : RetryPolicy
        Configurable retry rules applied during ``record_result()``.
    verbose : bool
        Emit ``[EXECUTION]`` progress lines to stdout.

    Thread safety
    -------------
    :meth:`start_session` and :meth:`record_result` are stateless with
    respect to the session object and safe to call from multiple threads
    if sessions are not shared.
    """

    def __init__(
        self,
        retry_policy: Optional[RetryPolicy] = None,
        verbose:      bool = False,
    ) -> None:
        self.retry_policy: RetryPolicy      = retry_policy or RetryPolicy()
        self.verbose:      bool             = verbose
        self._current_session: Optional[ExecutionSession] = None
        self._history: List[ExecutionSession] = []

    # ── Public API ────────────────────────────────────────────────────────────

    def start_session(
        self,
        plan:     Optional[Any] = None,
        goal:     str           = "",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> ExecutionSession:
        """
        Create and begin a new :class:`ExecutionSession`.

        Initialises :class:`StepExecutionState` records from ``plan.steps``
        (if plan is provided), sets ``status = RUNNING``, and caches as the
        current active session.

        Parameters
        ----------
        plan : ExecutionPlan, optional
            The autonomous plan to supervise.
        goal : str
            The user goal string (falls back to ``plan.goal`` if omitted).
        metadata : dict, optional
            Extra key/value pairs to attach to the session.

        Returns
        -------
        ExecutionSession
        """
        resolved_goal = goal or (plan.goal if plan else "")

        session = ExecutionSession(
            session_id   = str(uuid.uuid4()),
            goal         = resolved_goal,
            plan         = plan,
            status       = ExecutionState.RUNNING,
            started_at   = time.time(),
            metadata     = dict(metadata or {}),
        )

        # Pre-populate step states from the plan
        if plan is not None and hasattr(plan, "steps"):
            for step in plan.steps:
                session.history.append(StepExecutionState(
                    step_id = step.id,
                    engine  = step.engine,
                    action  = step.action,
                    status  = ExecutionState.PENDING,
                ))
            # Estimate remaining time from plan
            session.estimated_remaining_time = getattr(plan, "estimated_duration", 0.0)

        self._current_session = session
        _log.info(
            "[EXECUTION] Session started  id=%s  goal=%r  steps=%d",
            session.session_id[:8], resolved_goal, len(session.history),
        )
        self._verbose_print(
            f"[EXECUTION] Session started: {resolved_goal!r}  "
            f"(steps={len(session.history)}, id={session.session_id[:8]})"
        )
        return session

    def record_result(
        self,
        session:          ExecutionSession,
        engine_result:    Dict[str, Any],
        workflow_steps:   Optional[List[Dict[str, Any]]] = None,
    ) -> ExecutionSession:
        """
        Observe the engine result and update session state.

        Maps each engine step result to the corresponding
        :class:`StepExecutionState` in ``session.history``.
        Applies retry policy to failed steps.
        Calculates progress and remaining time estimate.
        Closes the session with a terminal status.

        Parameters
        ----------
        session : ExecutionSession
            The session returned by :meth:`start_session`.
        engine_result : dict
            The dict returned by ``TaskAutomationEngine.run()``.
        workflow_steps : list, optional
            The executable step list passed to the engine.
            Used to correlate engine results with ``PlanStep`` IDs.

        Returns
        -------
        ExecutionSession (mutated in place, also returned for chaining).
        """
        try:
            self._record_internal(session, engine_result, workflow_steps or [])
        except Exception as exc:
            _log.warning("[EXECUTION] record_result error: %s", exc)
            # Best-effort: set session status from engine status
            overall = engine_result.get("status", "failed")
            session.status = _map_status(overall)
            session.completed_at = time.time()

        # Add to history (capped at MONITOR_HISTORY_SIZE)
        self._history.append(session)
        if len(self._history) > MONITOR_HISTORY_SIZE:
            self._history.pop(0)

        _log.info(
            "[EXECUTION] Session closed   id=%s  status=%s  "
            "passed=%d  failed=%d  retries=%d  duration=%.2fs",
            session.session_id[:8], session.status.value,
            session.success_count, session.failure_count,
            session.retry_count, session.duration,
        )
        self._verbose_print(
            f"[EXECUTION] Session closed: {session.status.value.upper()}  "
            f"({session.success_count}/{session.total_steps} steps)  "
            f"{session.duration:.2f}s"
        )
        return session

    def record_step_start(
        self, session: ExecutionSession, step_id: int
    ) -> Optional[StepExecutionState]:
        """
        Mark a step as RUNNING in the session history.

        Called immediately before the step is passed to the engine.
        In Phase 4 this is called retroactively from ``record_result()``
        — future phases may call it in real-time.

        Returns the :class:`StepExecutionState` or None if not found.
        """
        state = self._find_step_state(session, step_id)
        if state is not None:
            state.mark_running()
            session.current_step = step_id
            _log.debug("[EXECUTION] Step %d RUNNING  [%s] %s",
                       step_id, state.engine, state.action)
        return state

    def record_step_end(
        self,
        session:    ExecutionSession,
        step_id:    int,
        success:    bool,
        error:      str  = "",
        result:     Any  = None,
        can_retry:  bool = True,
    ) -> Optional[StepExecutionState]:
        """
        Mark a step as SUCCESS, FAILED, or RETRYING.

        Applies retry policy to failed steps:
          • If ``can_retry`` and retries remaining → RETRYING
          • Otherwise → FAILED and appended to ``session.failed_steps``

        Returns the updated :class:`StepExecutionState`.
        """
        state = self._find_step_state(session, step_id)
        if state is None:
            return None

        if success:
            state.mark_success(result=result)
            if step_id not in session.completed_steps:
                session.completed_steps.append(step_id)
            _log.debug("[EXECUTION] Step %d SUCCESS  %.2fs",
                       step_id, state.duration)
            self._verbose_print(
                f"  [EXECUTION] Step {step_id} [{state.engine}] {state.action} "
                f"→ SUCCESS ({state.duration:.2f}s)"
            )
        else:
            # Apply retry policy
            attempt = state.retry_count
            if self.retry_policy.can_retry(can_retry, attempt):
                state.mark_retrying()
                session.retry_count += 1
                _log.info("[EXECUTION] Step %d RETRY %d/%d  reason=%r",
                          step_id, state.retry_count,
                          self.retry_policy.max_retries, error)
                self._verbose_print(
                    f"  [EXECUTION] Step {step_id} → RETRY "
                    f"{state.retry_count}/{self.retry_policy.max_retries}  "
                    f"({error})"
                )
            else:
                state.mark_failed(error=error)
                if step_id not in session.failed_steps:
                    session.failed_steps.append(step_id)
                _log.warning("[EXECUTION] Step %d FAILED  reason=%r", step_id, error)
                self._verbose_print(
                    f"  [EXECUTION] Step {step_id} [{state.engine}] {state.action} "
                    f"→ FAILED  {error}"
                )

        return state

    def cancel_session(self, session: ExecutionSession, reason: str = "") -> None:
        """
        Cancel a running session, marking all pending/running steps as CANCELLED.

        Args:
            session: The active session to cancel.
            reason:  Human-readable cancellation reason (stored in metadata).
        """
        session.status = ExecutionState.CANCELLED
        session.completed_at = time.time()
        if reason:
            session.metadata["cancel_reason"] = reason
        for state in session.history:
            if state.status in (ExecutionState.PENDING, ExecutionState.RUNNING):
                state.mark_cancelled()
        self._recalculate_progress(session)
        _log.info("[EXECUTION] Session cancelled  reason=%r", reason)

    # ── Query API ─────────────────────────────────────────────────────────────

    @property
    def current_session(self) -> Optional[ExecutionSession]:
        """The most recently started session (None before first command)."""
        return self._current_session

    @property
    def session_history(self) -> List[ExecutionSession]:
        """Read-only view of the last ``MONITOR_HISTORY_SIZE`` sessions."""
        return list(self._history)

    def get_retriable_steps(
        self, session: ExecutionSession
    ) -> List[StepExecutionState]:
        """
        Return step states that failed but whose ``can_retry`` policy permits replay.

        The future Agent Controller uses this to decide whether to replan.

        Returns
        -------
        List of FAILED :class:`StepExecutionState` objects where retries remain.
        """
        retriable = []
        for state in session.history:
            if state.status == ExecutionState.FAILED:
                # Check the original plan step's can_retry flag
                plan_can_retry = self._step_can_retry(session, state.step_id)
                if self.retry_policy.can_retry(plan_can_retry, state.retry_count):
                    retriable.append(state)
        return retriable

    def get_step_state(
        self, session: ExecutionSession, step_id: int
    ) -> Optional[StepExecutionState]:
        """Retrieve the execution state for a specific step ID."""
        return self._find_step_state(session, step_id)

    # ── Progress formatting ───────────────────────────────────────────────────

    def format_progress(self, session: ExecutionSession) -> str:
        """
        Return a multi-line ASCII progress display.

        Example output::

            Goal:    Continue developing ORBIT
            Status:  RUNNING
            Progress ██████░░░░  6 / 10 steps  60%
            Elapsed: 12.3s   Remaining: ~18.0s

        """
        total    = session.total_steps
        resolved = session.success_count + session.failure_count + session.skipped_count
        pct      = session.progress
        bar      = _progress_bar(pct)
        status   = session.status.value.upper()
        elapsed  = session.duration
        remaining = session.estimated_remaining_time

        lines = [
            f"Goal:     {session.goal}",
            f"Status:   {status}",
            f"Progress  {bar}  {resolved} / {total} steps  {pct:.0%}",
            f"Elapsed:  {elapsed:.1f}s   Remaining: ~{remaining:.1f}s",
        ]
        if session.failed_steps:
            lines.append(
                f"Failed:   {len(session.failed_steps)} step(s) "
                f"(IDs: {session.failed_steps})"
            )
        if session.retry_count:
            lines.append(f"Retries:  {session.retry_count}")
        return "\n".join(lines)

    def format_session_summary(self, session: ExecutionSession) -> str:
        """Return a single-line session summary for logging / debug views."""
        return (
            f"[{session.session_id[:8]}] "
            f"{session.status.value.upper():10s}  "
            f"{session.success_count}/{session.total_steps} steps  "
            f"{session.duration:.2f}s  "
            f"retries={session.retry_count}  "
            f"goal={session.goal[:50]!r}"
        )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"ExecutionMonitor("
            f"sessions={len(self._history)}, "
            f"max_retries={self.retry_policy.max_retries})"
        )

    # ── Private helpers ───────────────────────────────────────────────────────

    def _record_internal(
        self,
        session:       ExecutionSession,
        engine_result: Dict[str, Any],
        workflow_steps: List[Dict[str, Any]],
    ) -> None:
        """Core logic for record_result — called inside try/except."""
        step_results: List[Dict[str, Any]] = engine_result.get("results", [])
        elapsed_s: float = engine_result.get("elapsed_s", 0.0)

        # If session has no pre-populated step states (plan was None),
        # create synthetic states from the engine result
        if not session.history:
            for idx, sr in enumerate(step_results, start=1):
                session.history.append(StepExecutionState(
                    step_id = idx,
                    engine  = "unknown",
                    action  = sr.get("label", f"step_{idx}"),
                ))

        # Map engine step results → StepExecutionState
        # Engine returns results in order; match by position
        avg_step_dur = (elapsed_s / max(len(step_results), 1))
        t_cursor = session.started_at  # synthetic start time per step

        for idx, sr in enumerate(step_results):
            step_id = idx + 1   # 1-based
            state   = self._find_step_state(session, step_id)
            if state is None:
                # Create a synthetic state for this result
                state = StepExecutionState(
                    step_id = step_id,
                    engine  = "unknown",
                    action  = sr.get("label", f"step_{step_id}"),
                )
                session.history.append(state)

            # Reconstruct timing (engine does not expose per-step timing)
            state.started_at = t_cursor
            t_cursor += avg_step_dur

            sr_status = sr.get("status", "failed")

            if sr_status == "success":
                state.mark_success(result=sr.get("result"))
                if step_id not in session.completed_steps:
                    session.completed_steps.append(step_id)
                _log.debug("[EXECUTION] Step %d SUCCESS  [%s] %s",
                           step_id, state.engine, state.action)
                self._verbose_print(
                    f"  [EXECUTION] Step {step_id} [{state.engine}] "
                    f"{state.action} → SUCCESS"
                )

            elif sr_status == "skipped":
                reason = sr.get("reason", "")
                state.mark_skipped(reason=reason)
                if step_id not in session.skipped_steps:
                    session.skipped_steps.append(step_id)
                _log.debug("[EXECUTION] Step %d SKIPPED  reason=%r", step_id, reason)

            else:  # failed
                error   = sr.get("message", "")
                # Determine can_retry from the original plan step (if available)
                can_retry = self._step_can_retry(session, step_id)
                attempt   = state.retry_count

                if self.retry_policy.can_retry(can_retry, attempt):
                    state.mark_retrying()
                    session.retry_count += 1
                    # In Phase 4 we do not actually re-execute —
                    # mark final state as FAILED for observability
                    state.mark_failed(error=error)
                    if step_id not in session.failed_steps:
                        session.failed_steps.append(step_id)
                    _log.info("[EXECUTION] Step %d RETRIED→FAILED  reason=%r",
                              step_id, error)
                    self._verbose_print(
                        f"  [EXECUTION] Step {step_id} "
                        f"→ RETRY (limit reached) → FAILED  {error}"
                    )
                else:
                    state.mark_failed(error=error)
                    if step_id not in session.failed_steps:
                        session.failed_steps.append(step_id)
                    _log.warning("[EXECUTION] Step %d FAILED  reason=%r", step_id, error)
                    self._verbose_print(
                        f"  [EXECUTION] Step {step_id} [{state.engine}] "
                        f"{state.action} → FAILED  {error}"
                    )

        # Mark any PENDING steps as SKIPPED if the engine skipped them
        for state in session.history:
            if state.status == ExecutionState.PENDING:
                state.mark_skipped(reason="Not reached")
                if state.step_id not in session.skipped_steps:
                    session.skipped_steps.append(state.step_id)

        # Set final session state
        overall = engine_result.get("status", "failed")
        session.status       = _map_status(overall)
        session.completed_at = time.time()
        session.current_step = 0  # no longer running a step

        self._recalculate_progress(session)
        session.estimated_remaining_time = self._estimate_remaining(session)

    def _recalculate_progress(self, session: ExecutionSession) -> None:
        """Recompute ``session.progress`` from current step states."""
        total = session.total_steps
        if total == 0:
            session.progress = 1.0
            return
        resolved = (
            session.success_count
            + session.failure_count
            + session.skipped_count
        )
        session.progress = round(min(resolved / total, 1.0), 4)

    def _estimate_remaining(self, session: ExecutionSession) -> float:
        """
        Estimate remaining execution time.

        Uses the average duration of completed steps to extrapolate
        the time needed for remaining pending/retrying steps.
        """
        completed_states = [
            s for s in session.history
            if s.status in (ExecutionState.SUCCESS, ExecutionState.FAILED)
            and s.duration > 0
        ]
        pending_count = sum(
            1 for s in session.history
            if s.status in (ExecutionState.PENDING, ExecutionState.RETRYING)
        )

        if not completed_states or pending_count == 0:
            return 0.0

        avg_dur = sum(s.duration for s in completed_states) / len(completed_states)
        return round(avg_dur * pending_count, 2)

    def _find_step_state(
        self, session: ExecutionSession, step_id: int
    ) -> Optional[StepExecutionState]:
        """Find a StepExecutionState by step_id (linear scan — plans are small)."""
        for state in session.history:
            if state.step_id == step_id:
                return state
        return None

    def _step_can_retry(self, session: ExecutionSession, step_id: int) -> bool:
        """Return True if the associated PlanStep has can_retry == True."""
        if session.plan is None or not hasattr(session.plan, "steps"):
            return True  # default: allow retry when no plan info
        for step in session.plan.steps:
            if step.id == step_id:
                return step.can_retry
        return True

    def _verbose_print(self, msg: str) -> None:
        if self.verbose:
            print(msg)


# ══════════════════════════════════════════════════════════════════════════════
# Module helpers
# ══════════════════════════════════════════════════════════════════════════════

def _map_status(engine_status: str) -> ExecutionState:
    """Map a TaskAutomationEngine status string to an ExecutionState."""
    _MAP = {
        "success": ExecutionState.COMPLETED,
        "partial": ExecutionState.COMPLETED,   # partial = some steps succeeded
        "failed":  ExecutionState.FAILED,
        "error":   ExecutionState.FAILED,
    }
    return _MAP.get(engine_status.lower(), ExecutionState.FAILED)


def _progress_bar(progress: float, width: int = 10) -> str:
    """
    Render a compact Unicode block progress bar.

    Example::

        _progress_bar(0.6)  →  "██████░░░░"

    Args:
        progress: Float in [0.0, 1.0].
        width:    Bar character width (default 10).
    """
    filled = round(progress * width)
    return "█" * filled + "░" * (width - filled)
