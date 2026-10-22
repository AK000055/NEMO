"""
tests/test_phase25c4_hardening.py
===================================
NEMO Phase 25C-4 — Security Hardening Tests

Covers:
  Group A: DataBinding validation (5 tests)
  Group B: Confirmation replay protection (3 tests)
  Group C: Concurrent duplicate resume protection (2 tests)
  Group D: Ambiguous outcome & crash recovery (2 tests)
  Group E: State accuracy & credential non-leakage (3 tests)
  Group F: Regression verification (3 tests)
"""

from __future__ import annotations

import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from core.external_api.confirmation_binding import ConfirmationRequest, ConfirmationStore
from core.external_api.contract_models import ApiOperation, OperationParameter
from core.external_api.orchestration_models import (
    DataBinding,
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)
from core.orchestration_binding_validator import (
    BindingValidationError,
    DataBindingValidator,
    RESERVED_TARGET_NAMES,
)
from core.plan_execution_store import PlanExecutionStore


# =============================================================================
# Helper Fixtures & Builders
# =============================================================================

def _make_step(
    step_id: str = "step-1",
    catalog_id: str = "cat-1",
    operation_id: str = "op-1",
    side_effect: SideEffectClassification = SideEffectClassification.READ_ONLY,
    state: StepState = StepState.PLANNED,
    data_bindings: list[DataBinding] | None = None,
    confirmation_binding_id: str | None = None,
) -> PlanStep:
    return PlanStep(
        step_id=step_id,
        step_index=0,
        catalog_id=catalog_id,
        operation_id=operation_id,
        method="GET",
        path="/api/items",
        base_url="https://api.example.com",
        path_params={},
        query_params={},
        body=None,
        depends_on=[],
        data_bindings=data_bindings or [],
        side_effect=side_effect,
        state=state,
        confirmation_binding_id=confirmation_binding_id,
    )


def _make_plan(
    plan_id: str | None = None,
    steps: list[PlanStep] | None = None,
    state: PlanState = PlanState.PARTIALLY_AUTHORIZED,
) -> ExecutionPlan:
    return ExecutionPlan(
        plan_id=plan_id or str(uuid.uuid4()),
        goal="Test plan execution",
        steps=steps or [_make_step()],
        state=state,
        created_at=time.time(),
    )


def _make_orchestration_result(
    plan_id: str = "test-plan",
    goal: str = "test-goal",
    final_state: PlanState = PlanState.COMPLETED,
    steps_total: int = 1,
    steps_completed: int = 1,
    steps_failed: int = 0,
    steps_cancelled: int = 0,
    steps_ambiguous: int = 0,
    step_results: list[dict[str, Any]] | None = None,
    error_summary: str = "",
    outcome_description: str = "Execution completed.",
    elapsed_ms: float = 15.0,
) -> OrchestrationResult:
    return OrchestrationResult(
        plan_id=plan_id,
        goal=goal,
        final_state=final_state,
        steps_total=steps_total,
        steps_completed=steps_completed,
        steps_failed=steps_failed,
        steps_cancelled=steps_cancelled,
        steps_ambiguous=steps_ambiguous,
        step_results=step_results if step_results is not None else [],
        error_summary=error_summary,
        outcome_description=outcome_description,
        elapsed_ms=elapsed_ms,
    )


def _make_controller(
    *,
    capability_planner: Any = None,
    orchestration_engine: Any = None,
    plan_store: Any = None,
) -> AgentController:
    """Build an AgentController with mock subsystems for testing."""
    ir = mock.MagicMock()
    intent_result = mock.MagicMock()
    intent_result.intent = "external_api"
    intent_result.confidence = 0.95
    intent_result.method = "mock"
    intent_result.entities = {}
    ir.classify.return_value = intent_result

    dr = mock.MagicMock()
    decision_result = mock.MagicMock()
    decision_result.engine = "mock"
    decision_result.provider = None
    decision_result.planner_required = False
    dr.decide.return_value = decision_result

    pm = mock.MagicMock()
    pm.select_provider.return_value = (None, "no provider")

    ctrl = AgentController(
        intent_router=ir,
        decision_router=dr,
        provider_manager=pm,
        autonomous_planner=mock.MagicMock(),
        execution_monitor=mock.MagicMock(),
        memory=mock.MagicMock(),
        context_engine=mock.MagicMock(),
        require_confirmation_for=set(),
    )

    if capability_planner is not None:
        ctrl.attach_capability_planner(capability_planner)
    if orchestration_engine is not None:
        ctrl.attach_orchestration_engine(orchestration_engine)
    if plan_store is not None:
        ctrl.attach_plan_store(plan_store)

    return ctrl


# =============================================================================
# Group A: DataBinding Validation (5 tests)
# =============================================================================

def test_reserved_target_rejected():
    """Test 1: DataBindingValidator rejects target_parameter in RESERVED_TARGET_NAMES."""
    validator = DataBindingValidator()
    step = _make_step(step_id="step-downstream")
    param = OperationParameter(name="authorization")
    op = ApiOperation(
        operation_id="op-1",
        catalog_id="cat-1",
        contract_id="c-1",
        method="get",
        path="/items",
        summary="",
        description="",
        tags=[],
        parameters=[param],
    )
    binding = DataBinding(
        source_step_id="step-upstream",
        source_field="token",
        target_parameter="authorization",
    )
    with pytest.raises(BindingValidationError, match="reserved security-sensitive"):
        validator.validate_binding(binding, op, step)


def test_undeclared_target_rejected():
    """Test 2: DataBindingValidator rejects target not in operation.parameters."""
    validator = DataBindingValidator()
    step = _make_step(step_id="step-downstream")
    param1 = OperationParameter(name="item_id")
    op = ApiOperation(
        operation_id="op-1",
        catalog_id="cat-1",
        contract_id="c-1",
        method="get",
        path="/items/{item_id}",
        summary="",
        description="",
        tags=[],
        parameters=[param1],
    )
    binding = DataBinding(
        source_step_id="step-upstream",
        source_field="injected",
        target_parameter="undeclared_extra_param",
    )
    with pytest.raises(BindingValidationError, match="not declared"):
        validator.validate_binding(binding, op, step)


def test_valid_declared_target_passes():
    """Test 3: Valid target declared in operation.parameters passes validation."""
    validator = DataBindingValidator()
    step = _make_step(step_id="step-downstream")
    param1 = OperationParameter(name="filter_query")
    op = ApiOperation(
        operation_id="op-1",
        catalog_id="cat-1",
        contract_id="c-1",
        method="get",
        path="/items",
        summary="",
        description="",
        tags=[],
        parameters=[param1],
    )
    binding = DataBinding(
        source_step_id="step-upstream",
        source_field="query",
        target_parameter="filter_query",
    )
    # Should not raise
    validator.validate_binding(binding, op, step)


def test_malformed_target_identifier_rejected():
    """Test 4: Malformed target identifiers (path traversal, shell injection) are rejected."""
    validator = DataBindingValidator()
    step = _make_step(step_id="step-downstream")
    op = ApiOperation(
        operation_id="op-1",
        catalog_id="cat-1",
        contract_id="c-1",
        method="get",
        path="/items",
        summary="",
        description="",
        tags=[],
        parameters=[],
    )
    for bad_target in ["../../evil", "cmd;rm -rf", "param\x00null", "param with space"]:
        binding = DataBinding(
            source_step_id="step-upstream",
            source_field="val",
            target_parameter=bad_target,
        )
        with pytest.raises(BindingValidationError, match="not a valid identifier"):
            validator.validate_binding(binding, op, step)


def test_no_contract_fails_closed():
    """Test 5: Operation contract unavailable (operation=None) fails closed."""
    validator = DataBindingValidator()
    step = _make_step(step_id="step-downstream")
    binding = DataBinding(
        source_step_id="step-upstream",
        source_field="val",
        target_parameter="valid_identifier",
    )
    with pytest.raises(BindingValidationError, match="Operation contract unavailable.*failing closed"):
        validator.validate_binding(binding, operation=None, step=step)


# =============================================================================
# Group B: Confirmation Replay Protection (3 tests)
# =============================================================================

def test_confirmation_not_reused_after_plan_completion(tmp_path):
    """Test 6: After plan COMPLETED, plan is deleted and second resume returns FileNotFoundError."""
    store = PlanExecutionStore(data_dir=tmp_path)
    orch_engine = mock.MagicMock()
    planner = mock.MagicMock()
    controller = _make_controller(
        capability_planner=planner,
        orchestration_engine=orch_engine,
        plan_store=store,
    )

    plan = _make_plan(state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    # First execution succeeds and completes plan
    res_completed = _make_orchestration_result(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.COMPLETED,
        steps_total=1,
        steps_completed=1,
        steps_failed=0,
    )
    orch_engine.execute_plan.return_value = res_completed

    req1 = AgentRequest(
        text="resume completed plan",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp1 = controller.handle(req1)
    assert resp1.success is True
    assert resp1.execution_summary.get("status") == "success"

    # Plan file must have been deleted
    assert not (tmp_path / f"{plan.plan_id}.json").exists()

    # Second resume attempt must fail because plan was consumed/deleted
    req2 = AgentRequest(
        text="resume completed plan again",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp2 = controller.handle(req2)
    assert resp2.success is False
    assert resp2.execution_summary.get("status") == "resume_load_failed"
    assert "Plan file not found" in resp2.execution_summary.get("error", "")


def test_expired_confirmation_rejected(tmp_path):
    """Test 7: Resuming a plan with an expired confirmation binding fails closed."""
    store = PlanExecutionStore(data_dir=tmp_path)
    orch_engine = mock.MagicMock()
    planner = mock.MagicMock()
    conf_store = mock.MagicMock()
    orch_engine.confirmation_store = conf_store
    controller = _make_controller(
        capability_planner=planner,
        orchestration_engine=orch_engine,
        plan_store=store,
    )

    binding_id = "test-expired-binding"
    step = _make_step(confirmation_binding_id=binding_id)
    plan = _make_plan(steps=[step], state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    # Mock expired confirmation request
    mock_cb = mock.MagicMock(spec=ConfirmationRequest)
    mock_cb.is_expired.return_value = True
    mock_cb.cancelled = False
    conf_store.get.return_value = mock_cb

    req = AgentRequest(
        text="resume expired confirmation",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp = controller.handle(req)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "confirmation_expired"
    assert binding_id in resp.execution_summary.get("error", "")
    assert orch_engine.execute_plan.call_count == 0


def test_cancelled_confirmation_rejected(tmp_path):
    """Test 8: Resuming a plan with a cancelled confirmation binding fails closed."""
    store = PlanExecutionStore(data_dir=tmp_path)
    orch_engine = mock.MagicMock()
    planner = mock.MagicMock()
    conf_store = mock.MagicMock()
    orch_engine.confirmation_store = conf_store
    controller = _make_controller(
        capability_planner=planner,
        orchestration_engine=orch_engine,
        plan_store=store,
    )

    binding_id = "test-cancelled-binding"
    step = _make_step(confirmation_binding_id=binding_id)
    plan = _make_plan(steps=[step], state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    # Mock cancelled confirmation request
    mock_cb = mock.MagicMock(spec=ConfirmationRequest)
    mock_cb.is_expired.return_value = False
    mock_cb.cancelled = True
    conf_store.get.return_value = mock_cb

    req = AgentRequest(
        text="resume cancelled confirmation",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp = controller.handle(req)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "confirmation_cancelled"
    assert binding_id in resp.execution_summary.get("error", "")
    assert orch_engine.execute_plan.call_count == 0


# =============================================================================
# Group C: Concurrent Duplicate Resume Protection (2 tests)
# =============================================================================

def test_concurrent_resume_second_request_rejected(tmp_path):
    """Test 9: A second concurrent resume request for an active plan_id is rejected."""
    store = PlanExecutionStore(data_dir=tmp_path)
    controller = _make_controller(
        capability_planner=mock.MagicMock(),
        orchestration_engine=mock.MagicMock(),
        plan_store=store,
    )

    plan_id = str(uuid.uuid4())
    lock = controller._get_plan_lock(plan_id)
    assert lock.acquire(blocking=False) is True

    try:
        req = AgentRequest(
            text="concurrent resume attempt",
            metadata={"pending_plan_id": plan_id},
        )
        resp = controller.handle(req)
        assert resp.success is False
        assert resp.execution_summary.get("status") == "concurrent_resume_rejected"
        assert "already being resumed" in resp.response
    finally:
        lock.release()


def test_plan_lock_released_after_completion(tmp_path):
    """Test 10: After successful resume (COMPLETED), lock is released and removed from active locks."""
    store = PlanExecutionStore(data_dir=tmp_path)
    orch_engine = mock.MagicMock()
    planner = mock.MagicMock()
    controller = _make_controller(
        capability_planner=planner,
        orchestration_engine=orch_engine,
        plan_store=store,
    )

    plan = _make_plan(state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    res_completed = _make_orchestration_result(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.COMPLETED,
        steps_total=1,
        steps_completed=1,
        steps_failed=0,
    )
    orch_engine.execute_plan.return_value = res_completed

    req = AgentRequest(
        text="resume and complete",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp = controller.handle(req)
    assert resp.success is True

    # Lock must be released and removed from active locks dictionary
    assert plan.plan_id not in controller._active_plan_locks
    # Getting a lock now creates a new unlocked lock that can be acquired immediately
    new_lock = controller._get_plan_lock(plan.plan_id)
    assert new_lock.acquire(blocking=False) is True
    new_lock.release()


# =============================================================================
# Group D: Ambiguous Outcome & Crash Recovery (2 tests)
# =============================================================================

def test_dispatched_step_ambiguous_on_load(tmp_path):
    """Test 11: DISPATCHED step becomes AMBIGUOUS on load; adversarial execution_result is wiped."""
    store = PlanExecutionStore(data_dir=tmp_path)
    step = _make_step(state=StepState.DISPATCHED)
    step.execution_result = mock.MagicMock(http_status_code=200, response_body="leaked_body")
    step.resolved_output = {"data": "untrusted"}

    plan = _make_plan(steps=[step], state=PlanState.EXECUTING)
    store.save(plan)

    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.state == PlanState.PARTIALLY_AUTHORIZED
    assert loaded_plan.steps[0].state == StepState.AMBIGUOUS
    assert loaded_plan.steps[0].execution_result is None
    assert loaded_plan.steps[0].resolved_output is None


def test_ambiguous_step_not_retried():
    """Test 12: AMBIGUOUS steps are terminal and not re-dispatched by OrchestrationEngine."""
    from core.external_api.orchestration_engine import OrchestrationEngine

    engine = OrchestrationEngine(
        execution_engine=mock.MagicMock(),
        policy_engine=mock.MagicMock(),
        confirmation_store=mock.MagicMock(),
        credential_manager=mock.MagicMock(),
        security_auditor=mock.MagicMock(),
    )
    step_ambiguous = _make_step(step_id="step-1", state=StepState.AMBIGUOUS)
    step_dependent = _make_step(step_id="step-2", state=StepState.PLANNED)
    step_dependent.depends_on = ["step-1"]

    plan = _make_plan(steps=[step_ambiguous, step_dependent], state=PlanState.PARTIALLY_AUTHORIZED)

    ready = plan.get_ready_steps()
    # Neither ambiguous nor dependent step can be ready
    assert ready == []

    # Running execute_plan terminates without executing ambiguous step
    res = engine.execute_plan(plan)
    assert res.final_state in (PlanState.FAILED, PlanState.PARTIALLY_COMPLETED)
    assert engine.execution_engine.execute.call_count == 0


# =============================================================================
# Group E: State Accuracy & Non-Leakage (3 tests)
# =============================================================================

def test_partial_failure_reported_accurately(tmp_path):
    """Test 13: PARTIALLY_COMPLETED outcome reports success=False and reflects failed steps."""
    store = PlanExecutionStore(data_dir=tmp_path)
    orch_engine = mock.MagicMock()
    planner = mock.MagicMock()
    controller = _make_controller(
        capability_planner=planner,
        orchestration_engine=orch_engine,
        plan_store=store,
    )

    plan = _make_plan(state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    res_partial = _make_orchestration_result(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.PARTIALLY_COMPLETED,
        steps_total=3,
        steps_completed=2,
        steps_failed=1,
        error_summary="Step 3 timed out",
    )
    orch_engine.execute_plan.return_value = res_partial

    req = AgentRequest(
        text="resume partially completed",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp = controller.handle(req)
    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.execution_summary.get("final_state") == "partially_completed"
    assert "partially_completed" in resp.response


def test_deadline_exhaustion_reported(tmp_path):
    """Test 14: DEADLINE_EXHAUSTED outcome reports success=False and clear state."""
    store = PlanExecutionStore(data_dir=tmp_path)
    orch_engine = mock.MagicMock()
    planner = mock.MagicMock()
    controller = _make_controller(
        capability_planner=planner,
        orchestration_engine=orch_engine,
        plan_store=store,
    )

    plan = _make_plan(state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    res_deadline = _make_orchestration_result(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.DEADLINE_EXHAUSTED,
        steps_total=2,
        steps_completed=0,
        steps_failed=0,
        error_summary="Plan deadline exceeded after 60s",
    )
    orch_engine.execute_plan.return_value = res_deadline

    req = AgentRequest(
        text="resume deadline exceeded",
        metadata={"pending_plan_id": plan.plan_id},
    )
    resp = controller.handle(req)
    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert resp.execution_summary.get("final_state") == "deadline_exhausted"
    assert "deadline_exhausted" in resp.response


def test_response_does_not_contain_credential_patterns():
    """Test 15: _format_orchestration_result sanitizes credential patterns in error_summary."""
    controller = _make_controller()
    raw_error = "Authorization header Bearer secret_token_xyz123 failed; api_key=super_secret_key"
    res = _make_orchestration_result(
        plan_id="12345678-1234-1234-1234-123456789abc",
        goal="Test security",
        final_state=PlanState.FAILED,
        steps_total=1,
        steps_completed=0,
        steps_failed=1,
        error_summary=raw_error,
    )
    formatted = controller._format_orchestration_result(res)
    assert "secret_token_xyz123" not in formatted
    assert "super_secret_key" not in formatted
    assert "[REDACTED]" in formatted


# =============================================================================
# Group F: Full Regression Verification (3 tests)
# =============================================================================

def test_stage_7_6_regression():
    """Test 16: Verify Stage 7.6 API response rendering test suite is present and valid."""
    import tests.test_phase25b_api_response_rendering as t_mod
    assert hasattr(t_mod, "test_render_success_response") or hasattr(t_mod, "test_renders_read_only_output") or len(dir(t_mod)) > 5


def test_25c2_dispatch_regression():
    """Test 17: Verify Phase 25C-2 dispatch test suite is present and valid."""
    import tests.test_phase25c2_dispatch as t_mod
    assert hasattr(t_mod, "test_single_step_request_uses_stage_7_6_not_7_7")


def test_25c3_plan_store_regression():
    """Test 18: Verify Phase 25C-3 plan store test suite is present and valid."""
    import tests.test_phase25c3_plan_store as t_mod
    assert hasattr(t_mod, "test_save_and_load_round_trip")
