"""
core/plan_execution_store.py
===============================
NEMO Phase 25C-3 — Durable Orchestration Plan State

Provides atomic, versioned JSON persistence for ExecutionPlan objects
so that multi-step orchestration can be resumed safely after a
confirmation pause, process restart, or recoverable interruption.

SECURITY INVARIANTS:
  EXECUTION_RESULTS_NEVER_PERSISTED = True
  RESOLVED_OUTPUTS_NEVER_PERSISTED = True
  CREDENTIAL_VALUES_NEVER_PERSISTED = True
  PERSISTENCE_IS_NOT_AUTHORIZATION = True

STATE TRANSITION SAFETY:
  DISPATCHED_BECOMES_AMBIGUOUS_ON_LOAD = True
  EXECUTING_PLAN_BECOMES_PARTIALLY_AUTHORIZED_ON_LOAD = True
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from core.external_api.orchestration_models import (
    DataBinding,
    ExecutionPlan,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)

# =============================================================================
# Security & State Transition Invariants
# =============================================================================

EXECUTION_RESULTS_NEVER_PERSISTED: bool = True
RESOLVED_OUTPUTS_NEVER_PERSISTED: bool = True
CREDENTIAL_VALUES_NEVER_PERSISTED: bool = True
PERSISTENCE_IS_NOT_AUTHORIZATION: bool = True

DISPATCHED_BECOMES_AMBIGUOUS_ON_LOAD: bool = True
EXECUTING_PLAN_BECOMES_PARTIALLY_AUTHORIZED_ON_LOAD: bool = True

_log = logging.getLogger("orbit.plan_execution_store")


from core.atomic_io import atomic_replace as _atomic_replace


# =============================================================================
# Exceptions
# =============================================================================

class ConcurrentUpdateError(Exception):
    """Raised when a stale version_counter is used in update()."""


# =============================================================================
# Helper: Atomic File Write
# =============================================================================

def _atomic_write(path: Path, data: Dict[str, Any]) -> None:
    """
    Atomically write data as JSON to the target path using a temp file and replace.
    On POSIX, os.replace is atomic. On Windows, os.replace safely overwrites target.
    """
    tmp_fd, tmp_path = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        _atomic_replace(tmp_path, str(path))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


# =============================================================================
# Plan Execution Store
# =============================================================================

class PlanExecutionStore:
    VERSION = "25c3"
    PLAN_ID_PATTERN = re.compile(
        r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
        re.IGNORECASE,
    )

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        """
        Default data_dir: <project_root>/data/plans/
        Creates directory if it doesn't exist.
        project_root is the parent of this file's parent (core/).
        """
        if data_dir is not None:
            self.data_dir = Path(data_dir).resolve()
        else:
            project_root = Path(__file__).resolve().parent.parent
            self.data_dir = project_root / "data" / "plans"

        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _validate_plan_id(self, plan_id: str) -> None:
        """Raise ValueError for invalid plan IDs (prevents path traversal)."""
        if not isinstance(plan_id, str) or not self.PLAN_ID_PATTERN.match(plan_id):
            raise ValueError(f"Invalid plan_id format: {plan_id!r}")

    def _plan_path(self, plan_id: str) -> Path:
        """Return the canonical file path for a plan_id."""
        self._validate_plan_id(plan_id)
        return self.data_dir / f"{plan_id}.json"

    def save(self, plan: ExecutionPlan, version_counter: int = 0) -> int:
        """
        Atomically persist a plan. Returns new version_counter (input + 1).
        Raises ValueError if plan_id invalid.
        NEVER serializes execution_result or resolved_output.
        NEVER serializes credential values (credential_ref_name string is safe).
        """
        self._validate_plan_id(plan.plan_id)
        new_version = version_counter + 1
        serialized = self._serialize_plan(plan, new_version)
        path = self._plan_path(plan.plan_id)
        with self._lock:
            _atomic_write(path, serialized)
        return new_version

    def load(self, plan_id: str) -> Tuple[ExecutionPlan, int]:
        """
        Load plan by ID. Returns (ExecutionPlan, version_counter).
        Raises ValueError if plan_id invalid, schema mismatch, or required fields missing.
        Raises FileNotFoundError if plan file does not exist.

        STATE TRANSITIONS ON LOAD:
        - Step state DISPATCHED -> AMBIGUOUS (outcome unknown, fail closed)
        - Plan state EXECUTING -> PARTIALLY_AUTHORIZED (safe resume state)
        """
        self._validate_plan_id(plan_id)
        path = self._plan_path(plan_id)
        with self._lock:
            if not path.is_file():
                raise FileNotFoundError(f"Plan file not found for plan_id: {plan_id}")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupted JSON in plan file {path}: {exc}") from exc
            except OSError as exc:
                raise ValueError(f"Failed to read plan file {path}: {exc}") from exc

            return self._deserialize_plan(data)

    def update(self, plan: ExecutionPlan, expected_version: int) -> int:
        """
        Optimistic-concurrency update.
        Raises ConcurrentUpdateError if stored version_counter != expected_version.
        Returns new version_counter.
        """
        self._validate_plan_id(plan.plan_id)
        path = self._plan_path(plan.plan_id)
        with self._lock:
            if not path.is_file():
                raise FileNotFoundError(f"Plan file not found for plan_id: {plan.plan_id}")
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Corrupted JSON in plan file {path}: {exc}") from exc

            stored_version = int(data.get("version_counter", 0))
            if stored_version != expected_version:
                raise ConcurrentUpdateError(
                    f"Concurrent update conflict for plan {plan.plan_id}: "
                    f"expected version {expected_version}, but found {stored_version}"
                )

            new_version = expected_version + 1
            serialized = self._serialize_plan(plan, new_version)
            _atomic_write(path, serialized)
            return new_version

    def delete(self, plan_id: str) -> None:
        """Remove plan file. Silently succeeds if not found."""
        try:
            self._validate_plan_id(plan_id)
        except ValueError:
            return
        path = self._plan_path(plan_id)
        with self._lock:
            try:
                if path.is_file():
                    path.unlink()
            except OSError:
                pass

    def list_pending(self) -> List[str]:
        """
        Return plan_ids for plans in PARTIALLY_AUTHORIZED state.
        Silently skips corrupt or unreadable files.
        """
        with self._lock:
            pending: List[str] = []
            if not self.data_dir.exists():
                return pending
            for entry in self.data_dir.glob("*.json"):
                try:
                    with open(entry, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    plan, _ = self._deserialize_plan(data)
                    if plan.state == PlanState.PARTIALLY_AUTHORIZED:
                        pending.append(plan.plan_id)
                except Exception:
                    continue
            return pending

    def _serialize_plan(self, plan: ExecutionPlan, version_counter: int) -> Dict[str, Any]:
        """
        Convert plan to safe dict.
        EXCLUDES: execution_result, resolved_output from each step.
        INCLUDES: all other PlanStep fields, DataBinding fields as dicts.
        """
        plan_dict = plan.to_dict()
        # Guarantee exclusion of execution_result and resolved_output
        for step_dict in plan_dict.get("steps", []):
            step_dict.pop("execution_result", None)
            step_dict.pop("resolved_output", None)

        return {
            "version": self.VERSION,
            "version_counter": version_counter,
            "updated_at": time.time(),
            "plan": plan_dict,
        }

    def _deserialize_plan(self, data: Dict[str, Any]) -> Tuple[ExecutionPlan, int]:
        """
        Reconstruct ExecutionPlan from stored dict.
        Validates version == VERSION.
        Applies state transitions: DISPATCHED->AMBIGUOUS, EXECUTING plan->PARTIALLY_AUTHORIZED.
        """
        if not isinstance(data, dict):
            raise ValueError("PERSISTENCE ERROR: Persisted data root is not a dictionary")

        version = data.get("version") or data.get("schema_version")
        if version != self.VERSION:
            raise ValueError(
                f"PERSISTENCE ERROR: Schema version mismatch: expected {self.VERSION!r}, got {version!r}"
            )

        version_counter = int(data.get("version_counter", 0))

        plan_data = data.get("plan")
        if not isinstance(plan_data, dict):
            raise ValueError("PERSISTENCE ERROR: Missing or invalid 'plan' dictionary in envelope")

        plan_id = plan_data.get("plan_id")
        if not plan_id:
            raise ValueError("PERSISTENCE ERROR: Missing plan_id in stored plan")
        self._validate_plan_id(plan_id)

        # Plan state transition: EXECUTING -> PARTIALLY_AUTHORIZED
        raw_state = plan_data.get("state", PlanState.DRAFT.value)
        try:
            plan_state = PlanState(raw_state)
        except ValueError:
            raise ValueError(f"PERSISTENCE ERROR: Unknown plan state: {raw_state!r}")

        if plan_state == PlanState.EXECUTING:
            plan_state = PlanState.PARTIALLY_AUTHORIZED

        # Reconstruct steps
        raw_steps = plan_data.get("steps", [])
        if not isinstance(raw_steps, list):
            raise ValueError("PERSISTENCE ERROR: 'steps' in stored plan must be a list")

        steps: List[PlanStep] = []
        for step_dict in raw_steps:
            if not isinstance(step_dict, dict):
                raise ValueError("PERSISTENCE ERROR: Each step entry must be a dictionary")
            step = PlanStep.from_dict(step_dict)

            # SECURITY INVARIANT: Ensure execution_result & resolved_output are NEVER loaded
            step.execution_result = None
            step.resolved_output = None

            # STATE TRANSITION SAFETY: DISPATCHED -> AMBIGUOUS
            if step.state == StepState.DISPATCHED:
                step.state = StepState.AMBIGUOUS

            steps.append(step)

        plan = ExecutionPlan(
            plan_id=plan_id,
            goal=str(plan_data.get("goal", "")),
            steps=steps,
            state=plan_state,
            created_at=float(plan_data.get("created_at", time.time())),
            started_at=plan_data.get("started_at"),
            completed_at=plan_data.get("completed_at"),
            deadline_at=plan_data.get("deadline_at"),
            max_steps=int(plan_data.get("max_steps", 20)),
            errors=list(plan_data.get("errors", [])),
            warnings=list(plan_data.get("warnings", [])),
        )

        return plan, version_counter
