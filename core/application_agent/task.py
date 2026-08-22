"""
core/application_agent/task.py
================================
NEMO Phase 18 -- Application Agent: Task and Step Types

Defines TaskStep, ApplicationTask, TaskState, and StepStatus.
Pure data types -- no I/O, no external dependencies.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# =============================================================================
# StepStatus
# =============================================================================

class StepStatus(str, Enum):
    """Execution status for a single task step."""
    PENDING   = "pending"
    RUNNING   = "running"
    SUCCESS   = "success"
    FAILED    = "failed"
    SKIPPED   = "skipped"
    CANCELLED = "cancelled"
    NEEDS_CONFIRMATION = "needs_confirmation"

    def is_terminal(self) -> bool:
        return self in (
            StepStatus.SUCCESS, StepStatus.FAILED,
            StepStatus.SKIPPED, StepStatus.CANCELLED,
        )


# =============================================================================
# TaskState
# =============================================================================

class TaskState(str, Enum):
    """Overall state of an ApplicationTask."""
    PENDING   = "pending"
    PLANNING  = "planning"
    RUNNING   = "running"
    PAUSED    = "paused"
    SUCCESS   = "success"
    FAILED    = "failed"
    CANCELLED = "cancelled"

    def is_terminal(self) -> bool:
        return self in (TaskState.SUCCESS, TaskState.FAILED, TaskState.CANCELLED)


# =============================================================================
# TaskStep
# =============================================================================

@dataclass
class TaskStep:
    """
    One atomic step in an ApplicationTask.

    Attributes
    ----------
    step_id : str
        Unique ID for this step (auto-generated UUID).
    label : str
        Human-readable description (e.g. "Insert title 'Case Study'").
    action : str
        Dotted action name dispatched by ActionDispatcher
        (e.g. "word.insert_heading", "launcher.launch", "gui.click").
    parameters : dict
        Action-specific parameters (text, level, filename, etc.).
        MUST NOT contain secrets.
    requires_confirmation : bool
        If True, AgentController confirmation gate must fire before execution.
    depends_on : list[str]
        step_ids that must succeed before this step runs.
    allow_failure : bool
        If True, task continues even if this step fails.
    timeout_s : float
        Maximum seconds to wait for this step.  0 = no limit.
    status : StepStatus
        Current execution status (set by executor).
    result : dict
        Step execution result (set by executor after completion).
    error : str
        Error message if status == FAILED.
    started_at : float
        Unix timestamp when execution started (0 = not started).
    completed_at : float
        Unix timestamp when execution completed (0 = not completed).
    verification : dict
        Verification spec: {"strategy": "file_exists", "path": "..."}.
    """
    label:                str
    action:               str
    parameters:           Dict[str, Any]  = field(default_factory=dict)
    requires_confirmation: bool           = False
    depends_on:           List[str]       = field(default_factory=list)
    allow_failure:        bool            = False
    timeout_s:            float           = 60.0
    verification:         Dict[str, Any]  = field(default_factory=dict)

    # Runtime state (set by executor)
    step_id:              str             = field(default_factory=lambda: str(uuid.uuid4())[:8])
    status:               StepStatus      = StepStatus.PENDING
    result:               Dict[str, Any]  = field(default_factory=dict)
    error:                str             = ""
    started_at:           float           = 0.0
    completed_at:         float           = 0.0

    @property
    def duration_s(self) -> float:
        if self.started_at and self.completed_at:
            return self.completed_at - self.started_at
        return 0.0

    def mark_started(self) -> None:
        self.status = StepStatus.RUNNING
        self.started_at = time.time()

    def mark_success(self, result: Optional[Dict[str, Any]] = None) -> None:
        self.status = StepStatus.SUCCESS
        self.completed_at = time.time()
        if result:
            self.result = result

    def mark_failed(self, error: str, result: Optional[Dict[str, Any]] = None) -> None:
        self.status = StepStatus.FAILED
        self.completed_at = time.time()
        self.error = error
        if result:
            self.result = result

    def mark_skipped(self, reason: str = "") -> None:
        self.status = StepStatus.SKIPPED
        self.completed_at = time.time()
        self.error = reason

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id":     self.step_id,
            "label":       self.label,
            "action":      self.action,
            "status":      self.status.value,
            "duration_s":  round(self.duration_s, 3),
            "error":       self.error,
            "requires_confirmation": self.requires_confirmation,
        }

    def __repr__(self) -> str:
        return f"TaskStep(label={self.label!r}, action={self.action!r}, status={self.status.value})"


# =============================================================================
# ApplicationTask
# =============================================================================

@dataclass
class ApplicationTask:
    """
    A complete multi-step task for the Application Agent.

    Created by ApplicationTaskPlanner from a user goal string.
    Executed by ApplicationTaskExecutor step by step.

    Attributes
    ----------
    task_id : str
        Unique task identifier.
    goal : str
        Original user goal (e.g. "Create a case study on AI in Word").
    application_id : str
        Target application (e.g. "word", "powerpoint").
    steps : list[TaskStep]
        Ordered list of steps to execute.
    state : TaskState
        Overall task state.
    max_steps : int
        Safety cap -- task fails if steps exceed this count.
    max_recovery_attempts : int
        Maximum recovery attempts per step.
    context : dict
        Shared context available to all steps (e.g. generated content,
        file path, slide count). MUST NOT contain secrets.
    created_at : float
        Unix timestamp of task creation.
    started_at : float
        Unix timestamp when execution began.
    completed_at : float
        Unix timestamp when execution ended.
    error : str
        Overall error if task failed.
    """
    goal:                   str
    application_id:         str
    steps:                  List[TaskStep]   = field(default_factory=list)
    state:                  TaskState        = TaskState.PENDING
    max_steps:              int              = 50
    max_recovery_attempts:  int              = 2

    # Shared execution context (content, paths, generated text -- no secrets)
    context:                Dict[str, Any]   = field(default_factory=dict)

    # Timestamps / IDs
    task_id:                str              = field(default_factory=lambda: str(uuid.uuid4())[:12])
    created_at:             float            = field(default_factory=time.time)
    started_at:             float            = 0.0
    completed_at:           float            = 0.0
    error:                  str              = ""

    @property
    def total_steps(self) -> int:
        return len(self.steps)

    @property
    def completed_steps(self) -> int:
        return sum(1 for s in self.steps if s.status == StepStatus.SUCCESS)

    @property
    def failed_steps(self) -> int:
        return sum(1 for s in self.steps if s.status == StepStatus.FAILED)

    @property
    def skipped_steps(self) -> int:
        return sum(1 for s in self.steps if s.status == StepStatus.SKIPPED)

    @property
    def pending_steps(self) -> int:
        return sum(1 for s in self.steps if s.status == StepStatus.PENDING)

    @property
    def duration_s(self) -> float:
        if self.started_at and self.completed_at:
            return self.completed_at - self.started_at
        return 0.0

    @property
    def progress_pct(self) -> float:
        if not self.steps:
            return 0.0
        terminal = sum(1 for s in self.steps if s.status.is_terminal())
        return round(terminal / len(self.steps) * 100, 1)

    def mark_started(self) -> None:
        self.state = TaskState.RUNNING
        self.started_at = time.time()

    def mark_success(self) -> None:
        self.state = TaskState.SUCCESS
        self.completed_at = time.time()

    def mark_failed(self, error: str) -> None:
        self.state = TaskState.FAILED
        self.completed_at = time.time()
        self.error = error

    def mark_cancelled(self) -> None:
        self.state = TaskState.CANCELLED
        self.completed_at = time.time()

    def add_step(self, step: TaskStep) -> None:
        """Append a step, enforcing max_steps cap."""
        if len(self.steps) >= self.max_steps:
            raise ValueError(
                f"Task {self.task_id!r} exceeds max_steps={self.max_steps}. "
                "Cannot add more steps."
            )
        self.steps.append(step)

    def get_step(self, step_id: str) -> Optional[TaskStep]:
        for s in self.steps:
            if s.step_id == step_id:
                return s
        return None

    def current_step(self) -> Optional[TaskStep]:
        """Return the first RUNNING or PENDING step."""
        for s in self.steps:
            if s.status in (StepStatus.RUNNING, StepStatus.PENDING):
                return s
        return None

    def summary(self) -> Dict[str, Any]:
        return {
            "task_id":       self.task_id,
            "goal":          self.goal,
            "application":   self.application_id,
            "state":         self.state.value,
            "progress_pct":  self.progress_pct,
            "total_steps":   self.total_steps,
            "completed":     self.completed_steps,
            "failed":        self.failed_steps,
            "skipped":       self.skipped_steps,
            "pending":       self.pending_steps,
            "duration_s":    round(self.duration_s, 2),
            "error":         self.error,
        }

    def __repr__(self) -> str:
        return (
            f"ApplicationTask(id={self.task_id!r}, "
            f"app={self.application_id!r}, "
            f"state={self.state.value}, "
            f"steps={self.total_steps})"
        )
