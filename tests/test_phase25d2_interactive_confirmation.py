"""
tests/test_phase25d2_interactive_confirmation.py
=================================================
NEMO Phase 25D-2 — Interactive, Step-Specific Confirmation Tests

Covers all 23 required test scenarios:
  1. Confirmation presentation — build_confirmation_summary() returns correct fields
  2. Secret redaction — credentials/tokens absent from confirmation summary
  3. Approval of exact pending step — correct binding_id + plan_id + step_id -> CONSUMED, dispatch succeeds
  4. Rejection of altered method — fingerprint mismatch -> dispatch blocked
  5. Rejection of altered target — fingerprint mismatch -> dispatch blocked
  6. Rejection of altered path — fingerprint mismatch -> dispatch blocked
  7. Rejection of altered parameters — fingerprint mismatch -> dispatch blocked
  8. Rejection of altered body — fingerprint mismatch -> dispatch blocked
  9. Expired confirmation — EXPIRED -> dispatch blocked
  10. Cancelled confirmation — CANCELLED -> dispatch blocked
  11. Previously consumed confirmation — ALREADY_CONSUMED -> dispatch blocked
  12. Policy denial after approval — consumption succeeds but policy denies -> dispatch blocked
  13. Client-supplied plan ID mismatch — PLAN_STEP_MISMATCH -> blocked
  14. Client-supplied step ID mismatch — PLAN_STEP_MISMATCH -> blocked
  15. Generic confirmed=True without binding — no durable consume -> blocked
  16. Approval cannot authorize another step — binding for step A cannot approve step B
  17. Rejection blocks execution — rejected_binding_ids -> step CANCELLED, no dispatch
  18. Completed steps not re-executed during resume — verify only pending steps run
  19. AMBIGUOUS steps remain blocked — mock AMBIGUOUS step in plan; verify resume fails closed
  20. Persistence failure blocks dispatch — mock store write failure -> dispatch blocked
  21. Concurrent approval attempts — two threads attempting approve -> exactly 1 dispatches
  22. Single-step behavior unchanged — Stage 7.6 path unaffected by Phase 25D-2 changes
  23. WRITE/DESTRUCTIVE multi-step rejected — non-READ_ONLY gate still fires
"""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from core.durable_confirmation_store import (
    ConfirmationRecord,
    ConsumeOutcome,
    DurableConfirmationStore,
)
from core.external_api.confirmation_binding import (
    ConfirmationRequest,
    ConfirmationStore,
    compute_request_fingerprint,
)
from core.external_api.orchestration_models import (
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)
from core.external_api.security_auditor import REDACTED_PLACEHOLDER, SecurityAuditor
from core.plan_execution_store import PlanExecutionStore
from core.step_confirmation_presenter import (
    STEP_CONFIRMATION_SECRETS_NEVER_IN_PRESENTATION,
    StepConfirmationPresenter,
)


# ══════════════════════════════════════════════════════════════════════════════
# Fixtures & Helpers
# ══════════════════════════════════════════════════════════════════════════════

def _make_controller(
    *,
    api_service: Any = None,
    capability_planner: Any = None,
    orchestration_engine: Any = None,
    plan_store: Any = None,
    durable_confirmation_store: Any = None,
    step_confirmation_presenter: Any = None,
) -> AgentController:
    """Build an AgentController with mock subsystems for testing."""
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

    ctrl = AgentController(
        intent_router=ir,
        decision_router=dr,
        provider_manager=pm,
        autonomous_planner=MagicMock(),
        execution_monitor=MagicMock(),
        memory=MagicMock(),
        context_engine=MagicMock(),
        require_confirmation_for=set(),
        durable_confirmation_store=durable_confirmation_store,
        step_confirmation_presenter=step_confirmation_presenter,
    )

    if api_service is not None:
        ctrl.attach_api_capability_service(api_service)
    if capability_planner is not None:
        ctrl.attach_capability_planner(capability_planner)
    if orchestration_engine is not None:
        ctrl.attach_orchestration_engine(orchestration_engine)
    if plan_store is not None:
        ctrl.attach_plan_store(plan_store)
    if durable_confirmation_store is not None:
        ctrl.attach_durable_confirmation_store(durable_confirmation_store)
    if step_confirmation_presenter is not None:
        ctrl.attach_step_confirmation_presenter(step_confirmation_presenter)

    return ctrl


def _make_step(
    op_id: str = "test_op",
    step_id: str = "step-0",
    method: str = "GET",
    path: str = "/api/v1/resource",
    query_params: Optional[Dict[str, Any]] = None,
    path_params: Optional[Dict[str, Any]] = None,
    body: Optional[Any] = None,
    side_effect: SideEffectClassification = SideEffectClassification.READ_ONLY,
    step_state: StepState = StepState.AWAITING_CONFIRMATION,
    confirmation_binding_id: Optional[str] = None,
    catalog_id: str = "cat-test",
) -> PlanStep:
    step = PlanStep(
        step_id=step_id,
        step_index=0,
        catalog_id=catalog_id,
        operation_id=op_id,
        method=method,
        path=path,
        base_url="https://api.example.com",
        query_params=query_params or {},
        path_params=path_params or {},
        body=body,
        side_effect=side_effect,
        requires_confirmation=confirmation_binding_id is not None,
        state=step_state,
    )
    if confirmation_binding_id:
        step.confirmation_binding_id = confirmation_binding_id
    return step


def _make_plan(
    steps: List[PlanStep],
    plan_id: Optional[str] = None,
    state: PlanState = PlanState.PARTIALLY_AUTHORIZED,
) -> ExecutionPlan:
    return ExecutionPlan(
        plan_id=plan_id or str(uuid.uuid4()),
        goal="execute interactive multi-step plan",
        steps=steps,
        state=state,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Test 1 & 2: Presenter Presentation & Secret Redaction
# ══════════════════════════════════════════════════════════════════════════════

def test_1_confirmation_presentation_fields():
    """Test 1: build_confirmation_summary() returns all required fields safely."""
    presenter = StepConfirmationPresenter()
    step = _make_step(
        op_id="get_user",
        step_id="step-user-0",
        method="GET",
        path="/users/42",
        query_params={"include_details": "true"},
    )
    summary = presenter.build_confirmation_summary(
        plan_id="plan-123",
        step=step,
        binding_id="bind-456",
        expires_at=time.time() + 300.0,
    )

    expected_fields = {
        "plan_id",
        "step_id",
        "step_index",
        "operation_id",
        "catalog_id",
        "method",
        "path",
        "parameters",
        "query_params",
        "path_params",
        "body",
        "body_summary",
        "side_effect",
        "binding_id",
        "expires_at",
    }
    for field in expected_fields:
        assert field in summary, f"Missing required field {field}"

    assert summary["plan_id"] == "plan-123"
    assert summary["step_id"] == "step-user-0"
    assert summary["binding_id"] == "bind-456"
    assert summary["method"] == "GET"
    assert summary["side_effect"] == "read_only"
    assert summary["parameters"]["include_details"] == "true"


def test_2_secret_redaction_in_presentation():
    """Test 2: Credentials and sensitive tokens are completely absent from summary."""
    presenter = StepConfirmationPresenter()
    step = _make_step(
        op_id="create_key",
        step_id="step-sec-0",
        method="POST",
        path="/keys",
        query_params={"token": "secret_token_12345", "safe_q": "ok"},
        path_params={"api_key": "raw_secret_key_999"},
        body={"password": "supersecretpassword", "client_secret": "xyz", "name": "valid_user"},
    )
    summary = presenter.build_confirmation_summary(
        plan_id="plan-sec",
        step=step,
        binding_id="bind-sec",
        expires_at=time.time() + 300.0,
    )

    # Secret fields replaced with [REDACTED]
    assert summary["query_params"]["token"] == REDACTED_PLACEHOLDER
    assert summary["query_params"]["safe_q"] == "ok"
    assert summary["path_params"]["api_key"] == REDACTED_PLACEHOLDER
    assert summary["body"]["password"] == REDACTED_PLACEHOLDER
    assert summary["body"]["client_secret"] == REDACTED_PLACEHOLDER
    assert summary["body"]["name"] == "valid_user"

    # Verify no raw sensitive strings exist anywhere in string representation
    serialized = str(summary).lower()
    assert "secret_token_12345" not in serialized
    assert "raw_secret_key_999" not in serialized
    assert "supersecretpassword" not in serialized


# ══════════════════════════════════════════════════════════════════════════════
# Test 3: Approval of Exact Pending Step
# ══════════════════════════════════════════════════════════════════════════════

def test_3_approval_of_exact_pending_step_succeeds(tmp_path: Path):
    """Test 3: Correct binding_id + plan_id + step_id -> CONSUMED, dispatch succeeds."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)
    presenter = StepConfirmationPresenter()

    plan_id = str(uuid.uuid4())
    step_id = "step-approved-0"
    binding_id = "bind-exact-3"

    step = _make_step(
        op_id="read_profile",
        step_id=step_id,
        method="GET",
        path="/profile",
        confirmation_binding_id=binding_id,
    )
    fp = presenter.compute_step_fingerprint(step)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id, state=PlanState.PARTIALLY_AUTHORIZED)
    plan_store.save(plan)

    mock_engine = MagicMock()
    mock_engine.execute_plan.return_value = OrchestrationResult(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.COMPLETED,
        steps_total=1,
        steps_completed=1,
        steps_failed=0,
        steps_cancelled=0,
        steps_ambiguous=0,
        step_results=[{"operation_id": "read_profile", "state": "completed"}],
        error_summary="",
        outcome_description="Done",
        elapsed_ms=15.0,
    )
    conf_binding_mock = MagicMock()
    conf_binding_mock.request_fingerprint = fp
    conf_binding_mock.is_expired.return_value = False
    conf_binding_mock.cancelled = False
    mock_engine.confirmation_store.get.return_value = conf_binding_mock

    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
        step_confirmation_presenter=presenter,
    )

    req = AgentRequest(
        text="approve step",
        metadata={
            "pending_plan_id": plan.plan_id,
            "approved_binding_ids": [binding_id],
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    mock_engine.execute_plan.assert_called_once()
    assert durable_store.load(binding_id) is None  # terminal cleanup upon COMPLETED


# ══════════════════════════════════════════════════════════════════════════════
# Tests 4-8: Fingerprint Mismatches (Altered Method, Target, Path, Params, Body)
# ══════════════════════════════════════════════════════════════════════════════

def _setup_fingerprint_test(tmp_path: Path, mutate_fn: Any) -> AgentResponse:
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)
    presenter = StepConfirmationPresenter()

    plan_id = str(uuid.uuid4())
    step_id = "step-mod-0"
    binding_id = f"bind-mod-{uuid.uuid4().hex[:8]}"

    step = _make_step(
        op_id="read_data",
        step_id=step_id,
        method="GET",
        path="/data",
        query_params={"limit": 10},
        body={"safe": True},
        confirmation_binding_id=binding_id,
    )
    fp = presenter.compute_step_fingerprint(step)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    # Mutate the step
    mutate_fn(step)

    plan = _make_plan([step], plan_id=plan_id, state=PlanState.PARTIALLY_AUTHORIZED)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
        step_confirmation_presenter=presenter,
    )

    req = AgentRequest(
        text="resume modified step",
        metadata={
            "pending_plan_id": plan.plan_id,
            "approved_binding_ids": [binding_id],
        },
    )
    resp = ctrl.handle(req)
    mock_engine.execute_plan.assert_not_called()
    return resp


def test_4_rejection_altered_method(tmp_path: Path):
    """Test 4: Altering HTTP method after confirmation -> fingerprint mismatch -> blocked."""
    def mutate(s: PlanStep):
        s.method = "DELETE"

    resp = _setup_fingerprint_test(tmp_path, mutate)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "fingerprint_mismatch"


def test_5_rejection_altered_target(tmp_path: Path):
    """Test 5: Altering operation target / path after confirmation -> fingerprint mismatch -> blocked."""
    def mutate(s: PlanStep):
        s.path = "/data/v2/unauthorized"

    resp = _setup_fingerprint_test(tmp_path, mutate)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "fingerprint_mismatch"


def test_6_rejection_altered_path(tmp_path: Path):
    """Test 6: Altering path after confirmation -> fingerprint mismatch -> blocked."""
    def mutate(s: PlanStep):
        s.path = "/data/admin_dump"

    resp = _setup_fingerprint_test(tmp_path, mutate)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "fingerprint_mismatch"


def test_7_rejection_altered_parameters(tmp_path: Path):
    """Test 7: Altering query parameters after confirmation -> fingerprint mismatch -> blocked."""
    def mutate(s: PlanStep):
        s.query_params = {"limit": 999999}

    resp = _setup_fingerprint_test(tmp_path, mutate)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "fingerprint_mismatch"


def test_8_rejection_altered_body(tmp_path: Path):
    """Test 8: Altering request body after confirmation -> fingerprint mismatch -> blocked."""
    def mutate(s: PlanStep):
        s.body = {"safe": False, "escalate": True}

    resp = _setup_fingerprint_test(tmp_path, mutate)
    assert resp.success is False
    assert resp.execution_summary.get("status") == "fingerprint_mismatch"


# ══════════════════════════════════════════════════════════════════════════════
# Tests 9-11: Expiration, Cancellation, Already Consumed
# ══════════════════════════════════════════════════════════════════════════════

def test_9_expired_confirmation_blocked(tmp_path: Path):
    """Test 9: Confirmation with past expires_at is rejected as EXPIRED."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-exp-0"
    binding_id = "bind-exp-9"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    # Register with expired timestamp in the past
    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
        expires_at=time.time() - 50.0,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume expired",
        metadata={"pending_plan_id": plan_id, "approved_binding_ids": [binding_id]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "confirmation_expired"
    mock_engine.execute_plan.assert_not_called()


def test_10_cancelled_confirmation_blocked(tmp_path: Path):
    """Test 10: Cancelled confirmation binding is rejected as CANCELLED."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-canc-0"
    binding_id = "bind-canc-10"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )
    durable_store.cancel(binding_id)

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume cancelled",
        metadata={"pending_plan_id": plan_id, "approved_binding_ids": [binding_id]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "confirmation_cancelled"
    mock_engine.execute_plan.assert_not_called()


def test_11_previously_consumed_confirmation_blocked(tmp_path: Path):
    """Test 11: Replaying an already consumed binding is rejected as confirmation_replayed."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-rep-0"
    binding_id = "bind-rep-11"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )
    # Consume it once
    assert durable_store.consume(binding_id, plan_id, step_id, fp) == ConsumeOutcome.CONSUMED

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume replayed",
        metadata={"pending_plan_id": plan_id, "approved_binding_ids": [binding_id]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "confirmation_replayed"
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Test 12: Policy Denial After Approval
# ══════════════════════════════════════════════════════════════════════════════

def test_12_policy_denial_after_approval_blocks_dispatch(tmp_path: Path):
    """Test 12: Consumption succeeds, but policy engine evaluation denies -> dispatch blocked."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-pol-0"
    binding_id = "bind-pol-12"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    mock_policy_engine = MagicMock()
    mock_policy_result = MagicMock()
    mock_policy_result.policy_allowed = False
    mock_policy_result.denial_reason = "Policy restricted by administrative revocation."
    mock_policy_engine.evaluate.return_value = mock_policy_result
    mock_engine.policy_engine = mock_policy_engine

    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume with policy denial",
        metadata={"pending_plan_id": plan_id, "approved_binding_ids": [binding_id]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "policy_denied"
    assert "Policy denied execution" in resp.response
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Tests 13 & 14: Client-Supplied Plan/Step ID Mismatch
# ══════════════════════════════════════════════════════════════════════════════

def test_13_client_supplied_plan_id_mismatch(tmp_path: Path):
    """Test 13: Client-supplied plan_id doesn't match pending plan -> blocked."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-mismatch-plan"
    binding_id = "bind-plan-mismatch"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume plan mismatch",
        metadata={
            "pending_plan_id": plan_id,
            "plan_id": "wrong-different-plan-id",
            "approved_binding_ids": [binding_id],
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "plan_step_mismatch"
    mock_engine.execute_plan.assert_not_called()


def test_14_client_supplied_step_id_mismatch(tmp_path: Path):
    """Test 14: Client-supplied step_id doesn't match step -> blocked."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-mismatch-step"
    binding_id = "bind-step-mismatch"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume step mismatch",
        metadata={
            "pending_plan_id": plan_id,
            "step_id": "wrong-different-step-id",
            "approved_binding_ids": [binding_id],
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "plan_step_mismatch"
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Test 15: Generic confirmed=True without Binding
# ══════════════════════════════════════════════════════════════════════════════

def test_15_generic_confirmed_true_without_binding_fails_closed(tmp_path: Path):
    """Test 15: generic confirmed=True without approved binding IDs is rejected."""
    plan_store = PlanExecutionStore(data_dir=tmp_path)
    plan_id = str(uuid.uuid4())
    step_id = "step-gen-0"
    binding_id = "bind-gen-15"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
    )

    req = AgentRequest(
        text="resume without binding",
        metadata={
            "pending_plan_id": plan_id,
            "confirmed": True,
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "confirmation_validation_failed"
    assert "Generic confirmation" in resp.response
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Test 16: Approval Cannot Authorize Another Step
# ══════════════════════════════════════════════════════════════════════════════

def test_16_approval_cannot_authorize_another_step(tmp_path: Path):
    """Test 16: Binding registered for step A cannot be used to authorize step B."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_a_id = "step-A"
    step_b_id = "step-B"
    binding_a = "bind-for-step-A"

    step_a = _make_step(step_id=step_a_id, confirmation_binding_id=binding_a)
    step_b = _make_step(step_id=step_b_id, confirmation_binding_id="bind-for-step-B")

    fp_a = compute_request_fingerprint(step_a.method, step_a.path, step_a.query_params, step_a.body)
    # Register binding_a explicitly for step_a
    durable_store.register(
        binding_id=binding_a,
        plan_id=plan_id,
        step_id=step_a_id,
        operation_fingerprint=fp_a,
    )

    plan = _make_plan([step_b], plan_id=plan_id)  # Plan only has step_b pending
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    # Attempt to approve step_b using binding_a
    req = AgentRequest(
        text="approve step B with binding A",
        metadata={
            "pending_plan_id": plan_id,
            "approved_binding_ids": {step_b_id: binding_a},
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "plan_step_mismatch"
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Test 17: Rejection Blocks Execution
# ══════════════════════════════════════════════════════════════════════════════

def test_17_rejection_blocks_execution(tmp_path: Path):
    """Test 17: rejected_binding_ids cancels bindings, marks steps CANCELLED, stops execution."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-rej-0"
    binding_id = "bind-rej-17"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="reject binding",
        metadata={
            "pending_plan_id": plan_id,
            "rejected_binding_ids": [binding_id],
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.CANCELLED
    assert resp.execution_summary.get("status") == "confirmation_rejected"
    mock_engine.execute_plan.assert_not_called()

    # Verify durable store record is marked cancelled
    rec = durable_store.load(binding_id)
    assert rec is not None
    assert rec.is_cancelled is True

    # Verify plan state in store is CANCELLED
    loaded_plan, _ = plan_store.load(plan_id)
    assert loaded_plan.state == PlanState.CANCELLED
    assert loaded_plan.steps[0].state == StepState.CANCELLED


# ══════════════════════════════════════════════════════════════════════════════
# Test 18: Completed Steps Not Re-executed on Resume
# ══════════════════════════════════════════════════════════════════════════════

def test_18_completed_steps_not_reexecuted_during_resume(tmp_path: Path):
    """Test 18: Completed steps in a plan are ignored during resume validation and dispatch."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_0_id = "step-completed-0"
    step_1_id = "step-pending-1"
    binding_1_id = "bind-step-1"

    step_0 = _make_step(step_id=step_0_id, step_state=StepState.RESULT_VERIFIED, confirmation_binding_id="old-consumed-b0")
    step_1 = _make_step(step_id=step_1_id, step_state=StepState.AWAITING_CONFIRMATION, confirmation_binding_id=binding_1_id)

    fp_1 = compute_request_fingerprint(step_1.method, step_1.path, step_1.query_params, step_1.body)
    durable_store.register(
        binding_id=binding_1_id,
        plan_id=plan_id,
        step_id=step_1_id,
        operation_fingerprint=fp_1,
    )

    plan = _make_plan([step_0, step_1], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    mock_engine.execute_plan.return_value = OrchestrationResult(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.COMPLETED,
        steps_total=2,
        steps_completed=2,
        steps_failed=0,
        steps_cancelled=0,
        steps_ambiguous=0,
        step_results=[{"operation_id": "test_op", "state": "completed"}],
        error_summary="",
        outcome_description="Done",
        elapsed_ms=10.0,
    )

    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume remaining steps",
        metadata={
            "pending_plan_id": plan_id,
            "approved_binding_ids": [binding_1_id],
        },
    )
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    mock_engine.execute_plan.assert_called_once()


# ══════════════════════════════════════════════════════════════════════════════
# Test 19: AMBIGUOUS Steps Remain Blocked
# ══════════════════════════════════════════════════════════════════════════════

def test_19_ambiguous_steps_remain_blocked(tmp_path: Path):
    """Test 19: Plan with an AMBIGUOUS step fails closed on resume."""
    plan_store = PlanExecutionStore(data_dir=tmp_path)
    plan_id = str(uuid.uuid4())

    step_ambig = _make_step(step_id="step-ambig", step_state=StepState.AMBIGUOUS)
    plan = _make_plan([step_ambig], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
    )

    req = AgentRequest(
        text="resume ambiguous plan",
        metadata={"pending_plan_id": plan_id},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "not resumable" in resp.response
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Test 20: Persistence Failure Blocks Dispatch
# ══════════════════════════════════════════════════════════════════════════════

def test_20_persistence_failure_blocks_dispatch(tmp_path: Path):
    """Test 20: If plan_store.update fails before dispatch, execution is blocked."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-store-fail"
    binding_id = "bind-store-fail"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    # Mock store update to simulate a fatal storage exception
    plan_store.update = MagicMock(side_effect=IOError("Storage backend offline"))

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume with storage failure",
        metadata={"pending_plan_id": plan_id, "approved_binding_ids": [binding_id]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "persistence_failure"
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Test 21: Concurrent Approval Attempts
# ══════════════════════════════════════════════════════════════════════════════

def test_21_concurrent_approval_attempts(tmp_path: Path):
    """Test 21: Two concurrent approval threads on the same plan -> exactly 1 dispatches."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    plan_id = str(uuid.uuid4())
    step_id = "step-concurrent"
    binding_id = "bind-concurrent"

    step = _make_step(step_id=step_id, confirmation_binding_id=binding_id)
    fp = compute_request_fingerprint(step.method, step.path, step.query_params, step.body)

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    plan = _make_plan([step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    mock_engine.execute_plan.return_value = OrchestrationResult(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.COMPLETED,
        steps_total=1,
        steps_completed=1,
        steps_failed=0,
        steps_cancelled=0,
        steps_ambiguous=0,
        step_results=[{"operation_id": "test_op", "state": "completed"}],
        error_summary="",
        outcome_description="Done",
        elapsed_ms=10.0,
    )

    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    results: List[AgentResponse] = []
    lock = threading.Lock()

    def run_approval():
        req = AgentRequest(
            text="concurrent approve",
            metadata={"pending_plan_id": plan_id, "approved_binding_ids": [binding_id]},
        )
        res = ctrl.handle(req)
        with lock:
            results.append(res)

    t1 = threading.Thread(target=run_approval)
    t2 = threading.Thread(target=run_approval)

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(results) == 2
    successes = sum(1 for r in results if r.success)
    failures = sum(1 for r in results if not r.success)

    assert successes == 1
    assert failures == 1
    assert mock_engine.execute_plan.call_count == 1


# ══════════════════════════════════════════════════════════════════════════════
# Test 22: Single-Step Behavior Unchanged
# ══════════════════════════════════════════════════════════════════════════════

def test_22_single_step_behavior_unchanged():
    """Test 22: Stage 7.6 single-step confirmation path is unaffected by Phase 25D-2."""
    api_service = MagicMock()
    cand = MagicMock()
    op = MagicMock()
    op.operation_id = "single_op"
    op.catalog_id = "single_cat"
    cand.operation = op

    pol_res = MagicMock()
    pol_res.policy_allowed = True
    pol_res.requires_confirmation = True

    disc_result = MagicMock()
    disc_result.insufficient_evidence = False
    disc_result.top_candidate = cand
    disc_result.policy_results = {"single_op": pol_res}

    api_service.discover.return_value = disc_result

    conf_req = MagicMock()
    conf_req.binding_id = "single-step-binding-xyz"
    api_service.prepare_confirmation.return_value = conf_req

    ctrl = _make_controller(api_service=api_service)

    req = AgentRequest(text="run single capability")
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.WAITING_CONFIRMATION
    assert resp.needs_confirmation is True
    assert resp.metadata.get("binding_id") == "single-step-binding-xyz"


# ══════════════════════════════════════════════════════════════════════════════
# Test 23: WRITE/DESTRUCTIVE Multi-Step Rejected
# ══════════════════════════════════════════════════════════════════════════════

def test_23_write_destructive_multistep_rejected(tmp_path: Path):
    """Test 23: Resuming a plan containing WRITE or DESTRUCTIVE steps is rejected by READ_ONLY gate."""
    plan_store = PlanExecutionStore(data_dir=tmp_path)
    plan_id = str(uuid.uuid4())

    write_step = _make_step(
        op_id="create_user",
        step_id="step-write",
        side_effect=SideEffectClassification.WRITE,
    )
    plan = _make_plan([write_step], plan_id=plan_id)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
    )

    req = AgentRequest(
        text="resume write plan",
        metadata={"pending_plan_id": plan_id},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.execution_summary.get("status") == "rejected_non_readonly"
    assert "restricted to READ_ONLY steps" in resp.response
    mock_engine.execute_plan.assert_not_called()
