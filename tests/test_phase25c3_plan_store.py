"""
tests/test_phase25c3_plan_store.py
==================================
NEMO Phase 25C-3 — Durable Orchestration Plan State Tests

Validates PlanExecutionStore persistence, state transition safety,
security invariants, concurrency handling, and AgentController resume integration:
  Group A: Basic persistence (4 tests)
  Group B: Security (4 tests)
  Group C: State transitions (4 tests)
  Group D: Concurrency and atomicity (2 tests)
  Group E: Controller integration (3 tests)
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from core.external_api.orchestration_models import (
    DataBinding,
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)
from core.plan_execution_store import ConcurrentUpdateError, PlanExecutionStore


# ══════════════════════════════════════════════════════════════════════════════
# Test Helpers
# ══════════════════════════════════════════════════════════════════════════════

def make_plan(
    state: PlanState = PlanState.PARTIALLY_AUTHORIZED,
    step_state: StepState = StepState.AWAITING_CONFIRMATION,
    side_effect: SideEffectClassification = SideEffectClassification.READ_ONLY,
    step_id: Optional[str] = None,
    plan_id: Optional[str] = None,
) -> ExecutionPlan:
    step = PlanStep(
        step_id=step_id or str(uuid.uuid4()),
        step_index=0,
        catalog_id="test_catalog",
        operation_id="test_op",
        method="GET",
        path="/test",
        base_url="https://example.com",
        side_effect=side_effect,
        requires_confirmation=False,
        state=step_state,
        data_bindings=[
            DataBinding(
                source_step_id="source-1",
                source_field="token",
                target_parameter="auth_token",
            )
        ],
    )
    plan = ExecutionPlan(
        plan_id=plan_id or str(uuid.uuid4()),
        goal="test goal",
        steps=[step],
        state=state,
    )
    return plan


def _make_controller(
    *,
    capability_planner: Any = None,
    orchestration_engine: Any = None,
    plan_store: Any = None,
) -> AgentController:
    """Build an AgentController with mock subsystems for testing Stage 7.7a."""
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
    )

    if capability_planner is not None:
        ctrl.attach_capability_planner(capability_planner)
    if orchestration_engine is not None:
        ctrl.attach_orchestration_engine(orchestration_engine)
    if plan_store is not None:
        ctrl.attach_plan_store(plan_store)

    return ctrl


# ══════════════════════════════════════════════════════════════════════════════
# Group A: Basic Persistence (4 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_save_and_load_round_trip(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan()
    version = store.save(plan)
    assert version == 1

    loaded_plan, loaded_version = store.load(plan.plan_id)
    assert loaded_version == 1
    assert loaded_plan.plan_id == plan.plan_id
    assert loaded_plan.goal == plan.goal
    assert len(loaded_plan.steps) == len(plan.steps)

    s0_orig = plan.steps[0]
    s0_loaded = loaded_plan.steps[0]
    assert s0_loaded.step_id == s0_orig.step_id
    assert s0_loaded.operation_id == s0_orig.operation_id
    assert s0_loaded.method == s0_orig.method
    assert s0_loaded.path == s0_orig.path
    assert s0_loaded.base_url == s0_orig.base_url
    assert s0_loaded.side_effect == s0_orig.side_effect
    assert s0_loaded.execution_result is None
    assert s0_loaded.resolved_output is None


def test_state_survives_new_store_instance(tmp_path: Path):
    store1 = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan()
    store1.save(plan)

    store2 = PlanExecutionStore(data_dir=tmp_path)
    loaded_plan, v = store2.load(plan.plan_id)
    assert loaded_plan.plan_id == plan.plan_id
    assert v == 1


def test_invalid_schema_version_rejected(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan_id = str(uuid.uuid4())
    file_path = tmp_path / f"{plan_id}.json"
    file_path.write_text(json.dumps({"version": "wrong", "plan": {"plan_id": plan_id}}), encoding="utf-8")

    with pytest.raises(ValueError):
        store.load(plan_id)


def test_corrupt_data_handled_safely(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan_id = str(uuid.uuid4())
    file_path = tmp_path / f"{plan_id}.json"
    file_path.write_text("{{not json", encoding="utf-8")

    with pytest.raises((ValueError, FileNotFoundError)):
        store.load(plan_id)


# ══════════════════════════════════════════════════════════════════════════════
# Group B: Security (4 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_path_traversal_rejected(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan()
    store.save(plan)

    with pytest.raises(ValueError):
        store.load("../evil")


def test_invalid_plan_id_rejected(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    with pytest.raises(ValueError):
        store.load("not-a-uuid")


def test_execution_result_not_serialized(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan()
    plan.steps[0].execution_result = MagicMock()

    store.save(plan)
    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.steps[0].execution_result is None


def test_resolved_output_not_serialized(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan()
    plan.steps[0].resolved_output = {"secret": "s3cr3t"}

    store.save(plan)
    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.steps[0].resolved_output is None


# ══════════════════════════════════════════════════════════════════════════════
# Group C: State Transitions (4 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_completed_steps_preserved(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan(step_state=StepState.RESULT_VERIFIED)

    store.save(plan)
    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.steps[0].state == StepState.RESULT_VERIFIED


def test_dispatched_step_becomes_ambiguous_on_load(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan(step_state=StepState.DISPATCHED)

    store.save(plan)
    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.steps[0].state == StepState.AMBIGUOUS


def test_executing_plan_becomes_partially_authorized_on_load(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan(state=PlanState.EXECUTING, step_state=StepState.PLANNED)

    store.save(plan)
    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.state == PlanState.PARTIALLY_AUTHORIZED


def test_failed_steps_preserved(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan(step_state=StepState.FAILED)

    store.save(plan)
    loaded_plan, _ = store.load(plan.plan_id)
    assert loaded_plan.steps[0].state == StepState.FAILED


# ══════════════════════════════════════════════════════════════════════════════
# Group D: Concurrency and Atomicity (2 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_stale_update_rejected(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan()
    v1 = store.save(plan)
    assert v1 == 1

    with pytest.raises(ConcurrentUpdateError):
        store.update(plan, expected_version=0)


def test_list_pending_returns_partially_authorized(tmp_path: Path):
    store = PlanExecutionStore(data_dir=tmp_path)
    plan = make_plan(state=PlanState.PARTIALLY_AUTHORIZED)
    store.save(plan)

    completed_plan = make_plan(state=PlanState.COMPLETED)
    store.save(completed_plan)

    pending = store.list_pending()
    assert plan.plan_id in pending
    assert completed_plan.plan_id not in pending


# ══════════════════════════════════════════════════════════════════════════════
# Group E: Controller Integration (3 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_resume_path_in_controller():
    mock_store = MagicMock()
    mock_planner = MagicMock()
    mock_engine = MagicMock()

    plan = make_plan(state=PlanState.PARTIALLY_AUTHORIZED)
    mock_store.load.return_value = (plan, 1)

    completed_result = OrchestrationResult(
        plan_id=plan.plan_id,
        goal=plan.goal,
        final_state=PlanState.COMPLETED,
        steps_total=1,
        steps_completed=1,
        steps_failed=0,
        steps_cancelled=0,
        steps_ambiguous=0,
        step_results=[{"operation_id": "test_op", "state": "result_verified"}],
        error_summary="",
        outcome_description="All steps executed successfully.",
        elapsed_ms=10.0,
    )
    mock_engine.execute_plan.return_value = completed_result

    ctrl = _make_controller(
        capability_planner=mock_planner,
        orchestration_engine=mock_engine,
        plan_store=mock_store,
    )

    req = AgentRequest(
        text="resume my plan",
        metadata={"pending_plan_id": plan.plan_id, "plan_version": 1},
    )

    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    mock_store.load.assert_called_once_with(plan.plan_id)
    mock_engine.execute_plan.assert_called_once_with(plan)
    mock_planner.plan.assert_not_called()


def test_resume_rejects_completed_plan():
    mock_store = MagicMock()
    mock_planner = MagicMock()
    mock_engine = MagicMock()

    plan = make_plan(state=PlanState.COMPLETED)
    mock_store.load.return_value = (plan, 1)

    ctrl = _make_controller(
        capability_planner=mock_planner,
        orchestration_engine=mock_engine,
        plan_store=mock_store,
    )

    req = AgentRequest(
        text="resume completed plan",
        metadata={"pending_plan_id": plan.plan_id, "plan_version": 1},
    )

    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "not resumable" in resp.response
    mock_store.load.assert_called_once_with(plan.plan_id)
    mock_engine.execute_plan.assert_not_called()
    mock_planner.plan.assert_not_called()


def test_resume_enforces_readonly_gate():
    mock_store = MagicMock()
    mock_planner = MagicMock()
    mock_engine = MagicMock()

    plan = make_plan(
        state=PlanState.PARTIALLY_AUTHORIZED,
        side_effect=SideEffectClassification.WRITE,
    )
    mock_store.load.return_value = (plan, 1)

    ctrl = _make_controller(
        capability_planner=mock_planner,
        orchestration_engine=mock_engine,
        plan_store=mock_store,
    )

    req = AgentRequest(
        text="resume plan with write",
        metadata={"pending_plan_id": plan.plan_id, "plan_version": 1},
    )

    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "restricted to READ_ONLY" in resp.response
    mock_store.load.assert_called_once_with(plan.plan_id)
    mock_engine.execute_plan.assert_not_called()
    mock_planner.plan.assert_not_called()
