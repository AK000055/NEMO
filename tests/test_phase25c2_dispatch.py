"""
tests/test_phase25c2_dispatch.py
=================================
NEMO Phase 25C-2 — Controlled Orchestration Dispatch Tests

Validates Stage 7.7 multi-step orchestration dispatch in AgentController:
  Group A: Stage 7.6 isolation (single-step vs multi-step)
  Group B: Structural validation of multi_step_hints
  Group C: Planning failures handling
  Group D: Side-effect gate (READ_ONLY enforcement)
  Group E: Orchestration execution outcomes
  Group F: Security invariants (no credentials leaked, policy denials reflected)
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from core.external_api.capability_planner import CapabilityPlanRequest, PlanningResult
from core.external_api.orchestration_models import (
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)


# ══════════════════════════════════════════════════════════════════════════════
# Test Helpers & Fixtures
# ══════════════════════════════════════════════════════════════════════════════

def _make_controller(
    *,
    capability_planner: Any = None,
    orchestration_engine: Any = None,
    api_service: Any = None,
) -> AgentController:
    """Build an AgentController with mock subsystems for testing Stage 7.7."""
    ir = MagicMock()
    intent_result = MagicMock()
    intent_result.intent = "external_api"
    intent_result.confidence = 0.95
    intent_result.method = "mock"
    intent_result.entities = {}
    ir.classify.return_value = intent_result

    dr = MagicMock()
    decision_result = MagicMock()
    decision_result.engine = "mock"
    decision_result.provider = None
    decision_result.planner_required = False
    dr.decide.return_value = decision_result

    pm = MagicMock()
    pm.select_provider.return_value = (None, "no provider")

    planner = MagicMock()
    monitor = MagicMock()
    memory = MagicMock()
    ctx = MagicMock()

    ctrl = AgentController(
        intent_router=ir,
        decision_router=dr,
        provider_manager=pm,
        autonomous_planner=planner,
        execution_monitor=monitor,
        memory=memory,
        context_engine=ctx,
        require_confirmation_for=set(),
    )

    if api_service is not None:
        ctrl.attach_api_capability_service(api_service)
    if capability_planner is not None:
        ctrl.attach_capability_planner(capability_planner)
    if orchestration_engine is not None:
        ctrl.attach_orchestration_engine(orchestration_engine)

    return ctrl


def _make_step(
    op_id: str,
    side_effect: SideEffectClassification = SideEffectClassification.READ_ONLY,
    step_index: int = 0,
) -> PlanStep:
    """Create a real PlanStep instance with specified side_effect classification."""
    return PlanStep(
        step_id=f"step-{step_index}",
        step_index=step_index,
        catalog_id="cat-test",
        operation_id=op_id,
        method="GET",
        path="/test",
        base_url="https://api.example.com",
        side_effect=side_effect,
    )


def _make_plan(
    steps: List[PlanStep],
    goal: str = "Multi-step test goal",
) -> ExecutionPlan:
    """Create a real ExecutionPlan instance."""
    return ExecutionPlan(
        plan_id=str(uuid.uuid4()),
        goal=goal,
        steps=steps,
    )


def _make_orch_result(
    *,
    final_state: PlanState = PlanState.COMPLETED,
    steps_total: int = 2,
    steps_completed: int = 2,
    steps_failed: int = 0,
    error_summary: str = "",
    goal: str = "Test goal",
    elapsed_ms: float = 15.0,
    step_results: Optional[List[Dict[str, Any]]] = None,
) -> OrchestrationResult:
    """Create a real OrchestrationResult instance."""
    if step_results is None:
        step_results = [
            {"step_id": "step-0", "operation_id": "op-1", "state": "result_verified", "http_status_code": 200},
            {"step_id": "step-1", "operation_id": "op-2", "state": "result_verified", "http_status_code": 200},
        ]
    return OrchestrationResult(
        plan_id=f"plan-{uuid.uuid4().hex[:8]}",
        goal=goal,
        final_state=final_state,
        steps_total=steps_total,
        steps_completed=steps_completed,
        steps_failed=steps_failed,
        steps_cancelled=0,
        steps_ambiguous=0,
        step_results=step_results,
        error_summary=error_summary,
        outcome_description=f"Execution finished in state {final_state.value}",
        elapsed_ms=elapsed_ms,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Group A: Stage 7.6 isolation (3 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_single_step_request_uses_stage_7_6_not_7_7():
    """Single-step request without multi_step_hints calls api_service.discover(), not orchestration."""
    api_service = MagicMock()
    api_service.discover.return_value = None  # no match, falls through
    planner = MagicMock()
    engine = MagicMock()

    ctrl = _make_controller(
        api_service=api_service,
        capability_planner=planner,
        orchestration_engine=engine,
    )
    req = AgentRequest(text="check weather", metadata={})
    resp = ctrl.handle(req)

    api_service.discover.assert_called_once()
    planner.plan.assert_not_called()
    engine.execute_plan.assert_not_called()


def test_empty_multi_step_hints_falls_through():
    """Empty multi_step_hints list does not activate Stage 7.7."""
    api_service = MagicMock()
    api_service.discover.return_value = None
    planner = MagicMock()
    engine = MagicMock()

    ctrl = _make_controller(
        api_service=api_service,
        capability_planner=planner,
        orchestration_engine=engine,
    )
    req = AgentRequest(text="fetch forecast", metadata={"multi_step_hints": []})
    resp = ctrl.handle(req)

    planner.plan.assert_not_called()
    engine.execute_plan.assert_not_called()


def test_none_multi_step_hints_falls_through():
    """Request with no multi_step_hints key does not activate Stage 7.7."""
    planner = MagicMock()
    engine = MagicMock()

    ctrl = _make_controller(
        capability_planner=planner,
        orchestration_engine=engine,
    )
    req = AgentRequest(text="do something", metadata={"other_param": "val"})
    resp = ctrl.handle(req)

    planner.plan.assert_not_called()
    engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Group B: Structural validation (3 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_malformed_hints_rejected():
    """Non-dict entry in multi_step_hints causes validation failure without planning."""
    planner = MagicMock()
    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="multi step run",
        metadata={"multi_step_hints": [{"description": "step 1"}, "not-a-dict"]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.metadata.get("orchestration_rejected") is True
    planner.plan.assert_not_called()
    engine.execute_plan.assert_not_called()


def test_missing_description_key_rejected():
    """Hint missing 'description' key is rejected without planning."""
    planner = MagicMock()
    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="multi step run",
        metadata={"multi_step_hints": [{"operation_id": "op1"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.metadata.get("orchestration_rejected") is True
    planner.plan.assert_not_called()
    engine.execute_plan.assert_not_called()


def test_oversized_hints_rejected():
    """Hints exceeding MAX_HINTS (10) are rejected immediately."""
    planner = MagicMock()
    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    hints = [{"description": f"step {i}"} for i in range(11)]
    req = AgentRequest(
        text="multi step run",
        metadata={"multi_step_hints": hints},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.metadata.get("orchestration_rejected") is True
    planner.plan.assert_not_called()
    engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Group C: Planning failures (2 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_unresolved_plan_rejected():
    """When planner returns success=False, controller rejects without dispatch."""
    planner = MagicMock()
    planner.plan.return_value = PlanningResult(
        success=False,
        plan=None,
        errors=["Capability cannot be resolved in registry"],
        unresolved_steps=[{"hint_index": 0}],
    )
    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="multi step run",
        metadata={"multi_step_hints": [{"description": "unknown operation"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.metadata.get("orchestration_rejected") is True
    planner.plan.assert_called_once()
    engine.execute_plan.assert_not_called()


def test_planner_exception_handled():
    """Planner exception is safely caught, returning FAILED without crashing."""
    planner = MagicMock()
    planner.plan.side_effect = RuntimeError("Planner internal failure")
    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="multi step run",
        metadata={"multi_step_hints": [{"description": "step 1"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "Planner internal failure" in resp.response or "error" in resp.response.lower()
    planner.plan.assert_called_once()
    engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Group D: Side-effect gate (3 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_readonly_steps_allowed_through_gate():
    """All steps with SideEffectClassification.READ_ONLY are permitted and dispatched."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    step2 = _make_step("op2", SideEffectClassification.READ_ONLY, 1)
    plan = _make_plan([step1, step2])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()
    engine.execute_plan.return_value = _make_orch_result(final_state=PlanState.COMPLETED)

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="fetch read-only data",
        metadata={"multi_step_hints": [{"description": "read op1"}, {"description": "read op2"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    engine.execute_plan.assert_called_once_with(plan)


def test_write_steps_rejected():
    """Any step with WRITE classification is rejected at the gate without dispatch."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    step2 = _make_step("op2", SideEffectClassification.WRITE, 1)
    plan = _make_plan([step1, step2])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="mixed workflow",
        metadata={"multi_step_hints": [{"description": "read op1"}, {"description": "write op2"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.metadata.get("orchestration_rejected") is True
    assert "op2" in resp.metadata.get("non_readonly_steps", [])
    assert "write" in resp.metadata.get("rejected_side_effects", [])
    engine.execute_plan.assert_not_called()


def test_unknown_side_effect_rejected():
    """Any step with UNKNOWN side effect classification is conservatively rejected."""
    step1 = _make_step("op1", SideEffectClassification.UNKNOWN, 0)
    plan = _make_plan([step1])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="unknown effect workflow",
        metadata={"multi_step_hints": [{"description": "unknown op"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.metadata.get("orchestration_rejected") is True
    assert "op1" in resp.metadata.get("non_readonly_steps", [])
    assert "unknown" in resp.metadata.get("rejected_side_effects", [])
    engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Group E: Orchestration results (3 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_completed_plan_returns_success():
    """OrchestrationResult with final_state=COMPLETED yields response success=True."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    plan = _make_plan([step1])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()
    engine.execute_plan.return_value = _make_orch_result(
        final_state=PlanState.COMPLETED,
        steps_total=1,
        steps_completed=1,
    )

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="run query",
        metadata={"multi_step_hints": [{"description": "query"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    assert "completed" in resp.response.lower()


def test_failed_plan_returns_failure():
    """OrchestrationResult with final_state=FAILED yields response success=False."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    plan = _make_plan([step1])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()
    engine.execute_plan.return_value = _make_orch_result(
        final_state=PlanState.FAILED,
        steps_total=1,
        steps_completed=0,
        steps_failed=1,
        error_summary="Upstream returned HTTP 503",
    )

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="run query",
        metadata={"multi_step_hints": [{"description": "query"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "failed" in resp.response.lower()


def test_orchestration_exception_handled():
    """Exception raised by orchestration_engine.execute_plan() is safely caught."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    plan = _make_plan([step1])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()
    engine.execute_plan.side_effect = ConnectionResetError("Connection reset by peer")

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="run query",
        metadata={"multi_step_hints": [{"description": "query"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "Connection reset" in resp.response or "error" in resp.response.lower()


# ══════════════════════════════════════════════════════════════════════════════
# Group F: Security (2 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_response_text_does_not_contain_credentials():
    """Response formatting ensures neither Bearer tokens nor API keys appear in output."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    plan = _make_plan([step1])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()
    engine.execute_plan.return_value = _make_orch_result(
        final_state=PlanState.FAILED,
        error_summary="Failed with Bearer secret-token-xyz and api_key=secret-key-12345",
    )

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="run query",
        metadata={"multi_step_hints": [{"description": "query"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert "Bearer" not in resp.response
    assert "api_key" not in resp.response
    assert "secret-token-xyz" not in resp.response
    assert "secret-key-12345" not in resp.response


def test_policy_denial_step_in_result_reflected():
    """Policy denial reflected in OrchestrationResult results in success=False and clear notice."""
    step1 = _make_step("op1", SideEffectClassification.READ_ONLY, 0)
    plan = _make_plan([step1])

    planner = MagicMock()
    planner.plan.return_value = PlanningResult(success=True, plan=plan)

    engine = MagicMock()
    engine.execute_plan.return_value = _make_orch_result(
        final_state=PlanState.FAILED,
        steps_total=1,
        steps_completed=0,
        steps_failed=1,
        error_summary="Step prohibited by API policy: policy denial enforced",
    )

    ctrl = _make_controller(capability_planner=planner, orchestration_engine=engine)
    req = AgentRequest(
        text="run query",
        metadata={"multi_step_hints": [{"description": "query"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "policy" in resp.response.lower() or "prohibited" in resp.response.lower()
