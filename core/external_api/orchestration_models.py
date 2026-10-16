"""
core/external_api/orchestration_models.py
==========================================
NEMO Phase 22H — Multi-Capability Orchestration Domain Models

Data models for representing, planning, and executing multi-step
API capability workflows with dependency tracking, per-step authorization,
and explicit failure handling.

SECURITY INVARIANTS:
  ALL_API_EXECUTION_USES_SINGLE_EXECUTION_ENGINE = True
  EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION = True
  POLICY_DENIAL_CANNOT_BE_OVERRIDDEN = True
  EXTERNAL_CONTENT_IS_UNTRUSTED_DATA = True
  EXECUTED_DOES_NOT_MEAN_VERIFIED = True
  UNKNOWN_SIDE_EFFECTS_ARE_CONSERVATIVE = True
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


# =============================================================================
# Security Invariants
# =============================================================================

ALL_API_EXECUTION_USES_SINGLE_EXECUTION_ENGINE: bool = True
EACH_OPERATION_REQUIRES_ITS_OWN_VALID_AUTHORIZATION: bool = True
POLICY_DENIAL_CANNOT_BE_OVERRIDDEN: bool = True
EXTERNAL_CONTENT_IS_UNTRUSTED_DATA: bool = True
EXECUTED_DOES_NOT_MEAN_VERIFIED: bool = True
UNKNOWN_SIDE_EFFECTS_ARE_CONSERVATIVE: bool = True
API_DISCOVERY_NEVER_EXECUTES: bool = True


# =============================================================================
# Enumerations
# =============================================================================

class StepState(str, Enum):
    """Lifecycle states of a plan step."""

    PLANNED                 = "planned"
    VALIDATED               = "validated"
    AWAITING_CONFIRMATION   = "awaiting_confirmation"
    AUTHORIZED              = "authorized"
    DISPATCHED              = "dispatched"
    RESPONSE_RECEIVED       = "response_received"
    RESPONSE_VALIDATED      = "response_validated"
    RESULT_VERIFIED         = "result_verified"
    FAILED                  = "failed"
    CANCELLED               = "cancelled"
    AMBIGUOUS               = "ambiguous"
    DEPENDENCY_FAILED       = "dependency_failed"
    SKIPPED                 = "skipped"


class SideEffectClassification(str, Enum):
    """Side effect risk classification for plan steps."""

    READ_ONLY        = "read_only"
    LOW_IMPACT_WRITE = "low_impact_write"
    WRITE            = "write"
    DESTRUCTIVE      = "destructive"
    UNKNOWN          = "unknown"


class PlanState(str, Enum):
    """Execution state of a multi-capability execution plan."""

    DRAFT                = "draft"
    VALIDATED            = "validated"
    PARTIALLY_AUTHORIZED = "partially_authorized"
    EXECUTING            = "executing"
    COMPLETED            = "completed"
    PARTIALLY_COMPLETED  = "partially_completed"
    FAILED               = "failed"
    CANCELLED            = "cancelled"
    DEADLINE_EXHAUSTED   = "deadline_exhausted"


# =============================================================================
# Domain Models
# =============================================================================

@dataclass
class DataBinding:
    """Declares that step B takes its input from step A's output field."""

    source_step_id: str
    source_field: str
    target_parameter: str
    is_required: bool = True
    transform: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_step_id": self.source_step_id,
            "source_field": self.source_field,
            "target_parameter": self.target_parameter,
            "is_required": self.is_required,
            "transform": self.transform,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DataBinding":
        return cls(
            source_step_id=str(d.get("source_step_id", "")),
            source_field=str(d.get("source_field", "")),
            target_parameter=str(d.get("target_parameter", "")),
            is_required=bool(d.get("is_required", True)),
            transform=d.get("transform"),
        )


@dataclass
class PlanStep:
    """A single step in a multi-capability execution plan."""

    step_id: str
    step_index: int
    catalog_id: str
    operation_id: str
    method: str
    path: str
    base_url: str

    path_params: Dict[str, Any] = field(default_factory=dict)
    query_params: Dict[str, Any] = field(default_factory=dict)
    body: Optional[Any] = None

    depends_on: List[str] = field(default_factory=list)
    data_bindings: List[DataBinding] = field(default_factory=list)

    credential_ref_name: Optional[str] = None
    side_effect: SideEffectClassification = SideEffectClassification.UNKNOWN
    requires_confirmation: bool = True

    state: StepState = StepState.PLANNED
    confirmation_binding_id: Optional[str] = None
    execution_result: Optional[Any] = None
    error_message: Optional[str] = None
    resolved_output: Optional[Dict[str, Any]] = None

    verification_criteria: Optional[str] = None
    verified: bool = False

    def to_dict(self) -> Dict[str, Any]:
        """Safe serialization containing NO credential values."""
        return {
            "step_id": self.step_id,
            "step_index": self.step_index,
            "catalog_id": self.catalog_id,
            "operation_id": self.operation_id,
            "method": self.method,
            "path": self.path,
            "base_url": self.base_url,
            "path_params": dict(self.path_params),
            "query_params": dict(self.query_params),
            "body": self.body,
            "depends_on": list(self.depends_on),
            "data_bindings": [b.to_dict() for b in self.data_bindings],
            "credential_ref_name": self.credential_ref_name,
            "side_effect": self.side_effect.value if isinstance(self.side_effect, SideEffectClassification) else str(self.side_effect),
            "requires_confirmation": self.requires_confirmation,
            "state": self.state.value if isinstance(self.state, StepState) else str(self.state),
            "confirmation_binding_id": self.confirmation_binding_id,
            "error_message": self.error_message,
            "verification_criteria": self.verification_criteria,
            "verified": self.verified,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "PlanStep":
        side_effect_raw = d.get("side_effect", SideEffectClassification.UNKNOWN.value)
        try:
            side_effect = SideEffectClassification(side_effect_raw)
        except ValueError:
            side_effect = SideEffectClassification.UNKNOWN

        state_raw = d.get("state", StepState.PLANNED.value)
        try:
            state = StepState(state_raw)
        except ValueError:
            state = StepState.PLANNED

        bindings = [DataBinding.from_dict(b) for b in d.get("data_bindings", [])]

        return cls(
            step_id=str(d.get("step_id", "")),
            step_index=int(d.get("step_index", 0)),
            catalog_id=str(d.get("catalog_id", "")),
            operation_id=str(d.get("operation_id", "")),
            method=str(d.get("method", "GET")),
            path=str(d.get("path", "")),
            base_url=str(d.get("base_url", "")),
            path_params=dict(d.get("path_params", {})),
            query_params=dict(d.get("query_params", {})),
            body=d.get("body"),
            depends_on=list(d.get("depends_on", [])),
            data_bindings=bindings,
            credential_ref_name=d.get("credential_ref_name"),
            side_effect=side_effect,
            requires_confirmation=bool(d.get("requires_confirmation", True)),
            state=state,
            confirmation_binding_id=d.get("confirmation_binding_id"),
            error_message=d.get("error_message"),
            verification_criteria=d.get("verification_criteria"),
            verified=bool(d.get("verified", False)),
        )


@dataclass
class ExecutionPlan:
    """A validated multi-step API execution plan."""

    plan_id: str
    goal: str
    steps: List[PlanStep]

    state: PlanState = PlanState.DRAFT
    created_at: float = field(default_factory=time.time)
    started_at: Optional[float] = None
    completed_at: Optional[float] = None
    deadline_at: Optional[float] = None
    max_steps: int = 20

    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def get_step(self, step_id: str) -> Optional[PlanStep]:
        for s in self.steps:
            if s.step_id == step_id:
                return s
        return None

    def get_ready_steps(self) -> List[PlanStep]:
        """
        Return steps whose dependencies are all satisfied and which are ready to execute.
        A step is considered ready if it is in PLANNED, VALIDATED, AWAITING_CONFIRMATION, or AUTHORIZED
        and all of its depends_on step IDs have reached RESULT_VERIFIED or RESPONSE_VALIDATED.
        """
        ready = []
        terminal_success_states = {StepState.RESULT_VERIFIED, StepState.RESPONSE_VALIDATED}
        for s in self.steps:
            if s.state in (
                StepState.PLANNED,
                StepState.VALIDATED,
                StepState.AWAITING_CONFIRMATION,
                StepState.AUTHORIZED,
            ):
                deps_satisfied = True
                for dep_id in s.depends_on:
                    dep_step = self.get_step(dep_id)
                    if not dep_step or dep_step.state not in terminal_success_states:
                        deps_satisfied = False
                        break
                if deps_satisfied:
                    ready.append(s)
        return ready

    def is_complete(self) -> bool:
        if not self.steps:
            return True
        terminal_states = {
            StepState.RESULT_VERIFIED,
            StepState.RESPONSE_VALIDATED,
            StepState.FAILED,
            StepState.CANCELLED,
            StepState.DEPENDENCY_FAILED,
            StepState.SKIPPED,
        }
        return all(s.state in terminal_states for s in self.steps)

    def has_failed(self) -> bool:
        return any(
            s.state in (StepState.FAILED, StepState.DEPENDENCY_FAILED, StepState.AMBIGUOUS)
            for s in self.steps
        )

    def is_deadline_exceeded(self, current_time: Optional[float] = None) -> bool:
        if self.deadline_at is None:
            return False
        now = current_time if current_time is not None else time.time()
        return now > self.deadline_at

    def summary(self) -> Dict[str, Any]:
        """Safe summary containing no credentials."""
        completed_count = sum(
            1 for s in self.steps if s.state in (StepState.RESULT_VERIFIED, StepState.RESPONSE_VALIDATED)
        )
        failed_count = sum(
            1 for s in self.steps if s.state in (StepState.FAILED, StepState.DEPENDENCY_FAILED)
        )
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "state": self.state.value if isinstance(self.state, PlanState) else str(self.state),
            "step_count": len(self.steps),
            "completed_steps": completed_count,
            "failed_steps": failed_count,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "steps": [s.to_dict() for s in self.steps],
            "state": self.state.value if isinstance(self.state, PlanState) else str(self.state),
            "created_at": self.created_at,
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "deadline_at": self.deadline_at,
            "max_steps": self.max_steps,
            "errors": list(self.errors),
            "warnings": list(self.warnings),
        }


@dataclass
class OrchestrationResult:
    """Result of executing an ExecutionPlan."""

    plan_id: str
    goal: str
    final_state: PlanState
    steps_total: int
    steps_completed: int
    steps_failed: int
    steps_cancelled: int
    steps_ambiguous: int
    step_results: List[Dict[str, Any]]
    error_summary: str
    outcome_description: str
    elapsed_ms: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "goal": self.goal,
            "final_state": self.final_state.value if isinstance(self.final_state, PlanState) else str(self.final_state),
            "steps_total": self.steps_total,
            "steps_completed": self.steps_completed,
            "steps_failed": self.steps_failed,
            "steps_cancelled": self.steps_cancelled,
            "steps_ambiguous": self.steps_ambiguous,
            "step_results": self.step_results,
            "error_summary": self.error_summary,
            "outcome_description": self.outcome_description,
            "elapsed_ms": self.elapsed_ms,
        }
