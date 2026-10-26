"""
tests/test_phase25d1_durable_confirmation.py
=============================================
NEMO Phase 25D-1 — Durable Confirmation Replay Protection Tests

Covers all requirements from STEP 5:
  1. First valid consumption succeeds (ConsumeOutcome.CONSUMED)
  2. Repeated consumption rejected (ConsumeOutcome.ALREADY_CONSUMED)
  3. Consumption persists across store instances (cross-instance durability)
  4. Concurrent consumption — at most one succeeds (threading.Thread concurrency)
  5. Expired confirmation rejected (ConsumeOutcome.EXPIRED)
  6. Cancelled confirmation rejected (ConsumeOutcome.CANCELLED)
  7. Wrong plan_id rejected (ConsumeOutcome.PLAN_STEP_MISMATCH)
  8. Wrong step_id rejected (ConsumeOutcome.PLAN_STEP_MISMATCH)
  9. Wrong operation_fingerprint rejected (ConsumeOutcome.FINGERPRINT_MISMATCH)
  10. Unknown binding rejected (ConsumeOutcome.UNKNOWN_BINDING)
  11. Restart after consumption does not enable replay
  12. AMBIGUOUS plan/step not auto-retried (rejected fail-closed)
  13. Credential material absent from persisted record
  14. Stage 7.6 single-step behavior unchanged
  15. Storage error fails closed (STORAGE_ERROR)
  16. Schema version mismatch rejected
  17. Malformed JSON rejected
  18. Register duplicate binding rejected
  19. Cancel idempotency
  20. Delete cleanup
  21. Prune expired records
  22. Security constants and invariants
  23. Record properties and serialization
  24. Stage 7.7 pre-dispatch consume and cleanup integration
  25. Stage 7.7 replay blocked by durable store
  26. Stage 7.7a resume pre-dispatch consume integration
  27. Stage 7.7a resume replay blocked by durable store

Total: 27 tests (all using tmp_path, never touching project data/).
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from core.durable_confirmation_store import (
    CONFIRMATION_NEVER_IN_LLM_CONTEXT,
    CONFIRMATION_TOKENS_NEVER_IN_LOGS,
    ConfirmationRecord,
    ConsumeOutcome,
    DurableConfirmationStore,
    SCHEMA_VERSION,
)
from core.external_api.orchestration_models import (
    DataBinding,
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)
from core.plan_execution_store import PlanExecutionStore


# ══════════════════════════════════════════════════════════════════════════════
# Test Fixtures & Helpers
# ══════════════════════════════════════════════════════════════════════════════

def _make_controller(
    *,
    api_service: Any = None,
    capability_planner: Any = None,
    orchestration_engine: Any = None,
    plan_store: Any = None,
    durable_confirmation_store: Any = None,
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

    return ctrl


def _make_step(
    op_id: str = "test_op",
    step_id: str = "step-0",
    side_effect: SideEffectClassification = SideEffectClassification.READ_ONLY,
    step_state: StepState = StepState.AWAITING_CONFIRMATION,
    confirmation_binding_id: Optional[str] = None,
) -> PlanStep:
    step = PlanStep(
        step_id=step_id,
        step_index=0,
        catalog_id="cat-test",
        operation_id=op_id,
        method="GET",
        path="/test",
        base_url="https://api.example.com",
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
        goal="Test multi-step execution",
        steps=steps,
        state=state,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Group A: Schema, Invariants, and Constants (3 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_record_schema_and_constants():
    """Verify schema version, module invariants, and ConsumeOutcome enum."""
    assert SCHEMA_VERSION == "25d1"
    assert CONFIRMATION_NEVER_IN_LLM_CONTEXT is True
    assert CONFIRMATION_TOKENS_NEVER_IN_LOGS is True

    expected_outcomes = {
        "CONSUMED",
        "ALREADY_CONSUMED",
        "EXPIRED",
        "CANCELLED",
        "FINGERPRINT_MISMATCH",
        "PLAN_STEP_MISMATCH",
        "UNKNOWN_BINDING",
        "STORAGE_ERROR",
    }
    actual_outcomes = {o.name for o in ConsumeOutcome}
    assert actual_outcomes == expected_outcomes


def test_record_dataclass_properties_and_serialization():
    """Verify ConfirmationRecord fields, properties, and dictionary round-trip."""
    now = time.time()
    rec = ConfirmationRecord(
        binding_id="bind-123",
        plan_id="plan-456",
        step_id="step-789",
        operation_fingerprint="sha256:abc",
        created_at=now,
        expires_at=now + 300.0,
    )

    assert rec.binding_id == "bind-123"
    assert rec.is_consumed is False
    assert rec.is_cancelled is False
    assert rec.is_expired is False

    d = rec.to_dict()
    assert d["binding_id"] == "bind-123"
    assert d["schema_version"] == "25d1"
    assert d["consumed_at"] is None
    assert d["cancelled_at"] is None

    restored = ConfirmationRecord.from_dict(d)
    assert restored.binding_id == rec.binding_id
    assert restored.operation_fingerprint == rec.operation_fingerprint
    assert restored.expires_at == rec.expires_at


def test_record_never_stores_token_or_credential():
    """Verify that ConfirmationRecord does not define or serialize credential/token fields."""
    forbidden_terms = {"token", "secret", "password", "credential", "auth_header", "jwt"}
    record_fields = set(ConfirmationRecord.__dataclass_fields__.keys())

    for f in record_fields:
        for term in forbidden_terms:
            assert term not in f.lower(), f"Forbidden credential/token term '{term}' found in record field '{f}'"

    rec = ConfirmationRecord(
        binding_id="b-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
        created_at=100.0,
        expires_at=200.0,
    )
    serialized = json.dumps(rec.to_dict())
    for term in forbidden_terms:
        assert f'"{term}"' not in serialized.lower()


# ══════════════════════════════════════════════════════════════════════════════
# Group B: Registration and Lifecycle Transitions (7 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_registration_success_and_initial_state(tmp_path: Path):
    """Registering a binding persists it to disk with unconsumed state."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    res = store.register(
        binding_id="bind-test-1",
        plan_id="plan-test-1",
        step_id="step-0",
        operation_fingerprint="fingerprint-abc",
        ttl_seconds=120.0,
    )
    assert res is True
    assert store.is_consumed("bind-test-1") is False

    # Check file exists on disk
    expected_path = tmp_path / "bind-test-1.json"
    assert expected_path.exists()


def test_register_duplicate_binding_rejected(tmp_path: Path):
    """Registering a duplicate binding_id is rejected (returns False or raises ValueError)."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    assert store.register("dup-1", "p-1", "s-1", "fp-1") is True

    # Duplicate registration must fail
    with pytest.raises(ValueError):
        store.register("dup-1", "p-1", "s-1", "fp-1")


def test_successful_consume(tmp_path: Path):
    """Valid consume updates consumed_at and returns CONSUMED."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-cons-1",
        plan_id="plan-1",
        step_id="step-1",
        operation_fingerprint="fp-valid",
    )

    outcome = store.consume(
        binding_id="bind-cons-1",
        plan_id="plan-1",
        step_id="step-1",
        operation_fingerprint="fp-valid",
    )

    assert outcome == ConsumeOutcome.CONSUMED
    assert store.is_consumed("bind-cons-1") is True

    # Check disk state
    loaded = store.load("bind-cons-1")
    assert loaded is not None
    assert loaded.is_consumed is True
    assert loaded.consumed_at is not None


def test_double_consume_rejected(tmp_path: Path):
    """Attempting to consume an already consumed binding returns ALREADY_CONSUMED."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-double-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )

    outcome1 = store.consume(
        binding_id="bind-double-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )
    assert outcome1 == ConsumeOutcome.CONSUMED

    first_consumed_at = store.load("bind-double-1").consumed_at

    time.sleep(0.01)
    outcome2 = store.consume(
        binding_id="bind-double-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )
    assert outcome2 == ConsumeOutcome.ALREADY_CONSUMED
    assert store.load("bind-double-1").consumed_at == first_consumed_at


def test_cancelled_consume_rejected(tmp_path: Path):
    """Attempting to consume a cancelled binding returns CANCELLED."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-canc-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )

    assert store.cancel("bind-canc-1") is True

    outcome = store.consume(
        binding_id="bind-canc-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )
    assert outcome == ConsumeOutcome.CANCELLED
    assert store.is_consumed("bind-canc-1") is False


def test_cancel_idempotency(tmp_path: Path):
    """Cancelling a binding multiple times is idempotent and returns True."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register("idem-canc", "p-1", "s-1", "fp-1")

    assert store.cancel("idem-canc") is True
    assert store.cancel("idem-canc") is True
    assert store.load("idem-canc").is_cancelled is True


def test_cancel_already_consumed_rejected(tmp_path: Path):
    """Cancelling an already consumed binding fails and returns False."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-consumed-canc",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )
    store.consume("bind-consumed-canc", "p-1", "s-1", "fp-1")

    # Cancel must fail
    res = store.cancel("bind-consumed-canc")
    assert res is False
    assert store.load("bind-consumed-canc").is_cancelled is False


# ══════════════════════════════════════════════════════════════════════════════
# Group C: Validation, Matching, and Mismatch Rejection (5 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_expired_consume_rejected(tmp_path: Path):
    """Consuming an expired binding returns EXPIRED."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    now = time.time()
    store.register(
        binding_id="bind-exp-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
        created_at=now - 200.0,
        expires_at=now - 100.0,
    )

    outcome = store.consume(
        binding_id="bind-exp-1",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )
    assert outcome == ConsumeOutcome.EXPIRED
    assert store.is_consumed("bind-exp-1") is False


def test_fingerprint_mismatch_rejected(tmp_path: Path):
    """Consuming with an altered operation fingerprint returns FINGERPRINT_MISMATCH."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-fp-mismatch",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-original",
    )

    outcome = store.consume(
        binding_id="bind-fp-mismatch",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-tampered",
    )
    assert outcome == ConsumeOutcome.FINGERPRINT_MISMATCH
    assert store.is_consumed("bind-fp-mismatch") is False


def test_step_id_mismatch_rejected(tmp_path: Path):
    """Consuming with a different step_id returns PLAN_STEP_MISMATCH."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-step-mismatch",
        plan_id="p-1",
        step_id="step-0",
        operation_fingerprint="fp-1",
    )

    outcome = store.consume(
        binding_id="bind-step-mismatch",
        plan_id="p-1",
        step_id="step-1",
        operation_fingerprint="fp-1",
    )
    assert outcome == ConsumeOutcome.PLAN_STEP_MISMATCH
    assert store.is_consumed("bind-step-mismatch") is False


def test_wrong_plan_id_rejected(tmp_path: Path):
    """Consuming with a different plan_id returns PLAN_STEP_MISMATCH."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register(
        binding_id="bind-plan-mismatch",
        plan_id="plan-original",
        step_id="step-0",
        operation_fingerprint="fp-1",
    )

    outcome = store.consume(
        binding_id="bind-plan-mismatch",
        plan_id="plan-different",
        step_id="step-0",
        operation_fingerprint="fp-1",
    )
    assert outcome == ConsumeOutcome.PLAN_STEP_MISMATCH
    assert store.is_consumed("bind-plan-mismatch") is False


def test_unknown_binding_rejected(tmp_path: Path):
    """Consuming an unknown binding_id returns UNKNOWN_BINDING."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    outcome = store.consume(
        binding_id="unknown-binding-id",
        plan_id="p-1",
        step_id="s-1",
        operation_fingerprint="fp-1",
    )
    assert outcome == ConsumeOutcome.UNKNOWN_BINDING
    assert store.is_consumed("unknown-binding-id") is False


# ══════════════════════════════════════════════════════════════════════════════
# Group D: Durability, Atomicity, Error Handling, and Concurrency (7 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_load_and_cross_instance_durability(tmp_path: Path):
    """Record consumed in instance 1 is durably recognized by instance 2 (restart simulation)."""
    store1 = DurableConfirmationStore(data_dir=tmp_path)
    store1.register("restart-b1", "p-1", "s-1", "fp-1")
    store1.consume("restart-b1", "p-1", "s-1", "fp-1")

    # Instance 2 represents process restart
    store2 = DurableConfirmationStore(data_dir=tmp_path)
    assert store2.is_consumed("restart-b1") is True

    # Replay attempt in instance 2 must be rejected
    outcome = store2.consume("restart-b1", "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.ALREADY_CONSUMED


def test_atomic_file_write_durability(tmp_path: Path):
    """Verify write uses atomic replace and leaves no orphaned temporary files."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register("atomic-b1", "p-1", "s-1", "fp-1")
    store.consume("atomic-b1", "p-1", "s-1", "fp-1")

    # Exclude persistent .lock files retained under Phase 25D-3 concurrency hardening
    files = [f for f in tmp_path.iterdir() if not f.name.endswith(".lock")]
    assert len(files) == 1
    assert files[0].name == "atomic-b1.json"

    # Ensure no .tmp files exist
    tmp_files = [f for f in tmp_path.glob("*.tmp*")]
    assert len(tmp_files) == 0


def test_storage_error_handling_fail_closed(tmp_path: Path):
    """Corrupted JSON file fails closed and returns STORAGE_ERROR without crash."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register("corrupt-b1", "p-1", "s-1", "fp-1")

    # Corrupt the file on disk
    file_path = tmp_path / "corrupt-b1.json"
    with open(file_path, "w", encoding="utf-8") as f:
        f.write("{this is not valid json")

    # Create fresh store that reads from disk
    fresh_store = DurableConfirmationStore(data_dir=tmp_path)
    outcome = fresh_store.consume("corrupt-b1", "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.STORAGE_ERROR


def test_schema_version_mismatch_rejected(tmp_path: Path):
    """Record with unsupported schema version returns STORAGE_ERROR on consume."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register("ver-mismatch", "p-1", "s-1", "fp-1")

    file_path = tmp_path / "ver-mismatch.json"
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    data["version"] = "9999"
    data["schema_version"] = "9999"
    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(data, f)

    fresh_store = DurableConfirmationStore(data_dir=tmp_path)
    outcome = fresh_store.consume("ver-mismatch", "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.STORAGE_ERROR


def test_delete_record(tmp_path: Path):
    """delete() removes persisted file and subsequent load returns None."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register("del-b1", "p-1", "s-1", "fp-1")

    file_path = tmp_path / "del-b1.json"
    assert file_path.exists()

    assert store.delete("del-b1") is True
    assert not file_path.exists()
    assert store.load("del-b1") is None
    assert store.delete("del-b1") is False


def test_prune_expired(tmp_path: Path):
    """prune_expired removes unconsumed expired records and preserves active and consumed."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    now = time.time()

    # 1. Expired and unconsumed -> should be pruned
    store.register(
        "exp-unconsumed", "p-1", "s-1", "fp-1",
        created_at=now - 300.0, expires_at=now - 100.0,
    )
    # 2. Expired but consumed -> should NOT be pruned (replay audit preservation)
    store.register(
        "exp-consumed", "p-1", "s-1", "fp-1",
        created_at=now - 300.0, expires_at=now + 50.0,
    )
    store.consume("exp-consumed", "p-1", "s-1", "fp-1")

    # 3. Active unconsumed -> should NOT be pruned
    store.register("active-unconsumed", "p-1", "s-1", "fp-1", ttl_seconds=300.0)

    pruned_count = store.prune_expired(max_age_seconds=0.0)
    assert pruned_count == 1
    assert store.load("exp-unconsumed") is None
    assert store.load("exp-consumed") is not None
    assert store.load("active-unconsumed") is not None


def test_concurrent_consume_race_condition(tmp_path: Path):
    """10 threads concurrently consume the same binding; exactly 1 CONSUMED, 9 ALREADY_CONSUMED."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    store.register("race-b1", "p-1", "s-1", "fp-race")

    outcomes: List[ConsumeOutcome] = []
    threads: List[threading.Thread] = []
    start_barrier = threading.Barrier(10)

    def worker():
        start_barrier.wait()
        res = store.consume("race-b1", "p-1", "s-1", "fp-race")
        outcomes.append(res)

    for _ in range(10):
        t = threading.Thread(target=worker)
        threads.append(t)
        t.start()

    for t in threads:
        t.join()

    assert len(outcomes) == 10
    assert outcomes.count(ConsumeOutcome.CONSUMED) == 1
    assert outcomes.count(ConsumeOutcome.ALREADY_CONSUMED) == 9


# ══════════════════════════════════════════════════════════════════════════════
# Group E: AgentController Stage 7.7 and Stage 7.7a Integration (5 tests)
# ══════════════════════════════════════════════════════════════════════════════

def test_stage76_single_step_behavior_unchanged():
    """Stage 7.6 single-step execution functions normally with DurableConfirmationStore attached."""
    mock_api_service = MagicMock()
    mock_api_service.discover.return_value = None  # no match, falls through safely

    store = DurableConfirmationStore()
    ctrl = _make_controller(
        api_service=mock_api_service,
        durable_confirmation_store=store,
    )

    req = AgentRequest(
        text="get user alice",
        metadata={"operation_id": "get_user", "parameters": {"username": "alice"}},
    )
    resp = ctrl.handle(req)

    mock_api_service.discover.assert_called_once()


def test_agent_controller_stage77_registration_and_durable_consume(tmp_path: Path):
    """Stage 7.7 pre-dispatch consumes durable record, and cleans up on completion."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    binding_id = "test-stage77-b1"
    step_id = "step-0"
    fp = "fp-stage77"
    plan_id = str(uuid.uuid4())

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    mock_planner = MagicMock()
    step = _make_step(op_id="list_users", step_id=step_id, confirmation_binding_id=binding_id)
    plan = _make_plan([step], plan_id=plan_id)

    plan_result = MagicMock()
    plan_result.success = True
    plan_result.errors = []
    plan_result.unresolved_steps = []
    plan_result.plan = plan
    mock_planner.plan.return_value = plan_result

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
        step_results=[{"operation_id": "list_users", "state": "completed"}],
        error_summary="",
        outcome_description="Done",
        elapsed_ms=10.0,
    )
    conf_binding_mock = MagicMock()
    conf_binding_mock.request_fingerprint = fp
    conf_binding_mock.is_expired.return_value = False
    conf_binding_mock.cancelled = False
    mock_engine.confirmation_store.get.return_value = conf_binding_mock

    # Spy on durable_store.consume
    consume_spy = MagicMock(wraps=durable_store.consume)
    durable_store.consume = consume_spy

    ctrl = _make_controller(
        capability_planner=mock_planner,
        orchestration_engine=mock_engine,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="run query",
        metadata={"multi_step_hints": [{"operation_id": "list_users", "description": "Query users"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    # Pre-dispatch consume was executed
    consume_spy.assert_called_once_with(
        binding_id=binding_id,
        plan_id=plan.plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )
    # Backward-compatible in-memory tracking
    assert binding_id in ctrl._consumed_bindings
    # Terminal plan cleanup deleted durable record
    assert durable_store.load(binding_id) is None


def test_agent_controller_stage77_replay_prevented_by_durable_store(tmp_path: Path):
    """Stage 7.7 execution is rejected fail-closed if binding is already consumed."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    binding_id = "test-replay-b1"
    step_id = "step-0"
    fp = "fp-test"
    plan_id = str(uuid.uuid4())

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )
    # Pre-consume the binding
    durable_store.consume(binding_id, plan_id, step_id, fp)
    assert durable_store.is_consumed(binding_id) is True

    mock_planner = MagicMock()
    step = _make_step(op_id="list_users", step_id=step_id, confirmation_binding_id=binding_id)
    plan = _make_plan([step], plan_id=plan_id)

    plan_result = MagicMock()
    plan_result.success = True
    plan_result.errors = []
    plan_result.unresolved_steps = []
    plan_result.plan = plan
    mock_planner.plan.return_value = plan_result

    mock_engine = MagicMock()

    ctrl = _make_controller(
        capability_planner=mock_planner,
        orchestration_engine=mock_engine,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="run query again",
        metadata={"multi_step_hints": [{"operation_id": "list_users", "description": "Query users"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "has already been consumed" in resp.response
    mock_engine.execute_plan.assert_not_called()


def test_agent_controller_stage77a_resume_durable_consume(tmp_path: Path):
    """Stage 7.7a resume verifies and consumes durable confirmation binding, cleaning up on complete."""
    durable_store = DurableConfirmationStore(data_dir=tmp_path)
    plan_store = PlanExecutionStore(data_dir=tmp_path)

    binding_id = "test-resume-b1"
    step_id = "step-resume-0"
    fp = "fp-resume"
    plan_id = str(uuid.uuid4())

    durable_store.register(
        binding_id=binding_id,
        plan_id=plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )

    step = _make_step(op_id="read_profile", step_id=step_id, confirmation_binding_id=binding_id)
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
        elapsed_ms=12.0,
    )
    conf_binding_mock = MagicMock()
    conf_binding_mock.request_fingerprint = fp
    conf_binding_mock.is_expired.return_value = False
    conf_binding_mock.cancelled = False
    mock_engine.confirmation_store.get.return_value = conf_binding_mock

    consume_spy = MagicMock(wraps=durable_store.consume)
    durable_store.consume = consume_spy

    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
        durable_confirmation_store=durable_store,
    )

    req = AgentRequest(
        text="resume plan",
        metadata={"pending_plan_id": plan.plan_id, "plan_version": 1, "binding_id": binding_id},
    )
    resp = ctrl.handle(req)

    assert resp.success is True
    assert resp.state == AgentState.COMPLETED
    consume_spy.assert_called_once_with(
        binding_id=binding_id,
        plan_id=plan.plan_id,
        step_id=step_id,
        operation_fingerprint=fp,
    )
    mock_engine.execute_plan.assert_called_once()
    # Terminal cleanup
    assert durable_store.load(binding_id) is None


def test_agent_controller_stage77a_ambiguous_non_resumable(tmp_path: Path):
    """Stage 7.7a resume explicitly rejects plans with AMBIGUOUS steps as non-resumable."""
    plan_store = PlanExecutionStore(data_dir=tmp_path)
    plan_id = str(uuid.uuid4())

    # Step with AMBIGUOUS state
    step = _make_step(op_id="ambig_op", step_state=StepState.AMBIGUOUS)
    plan = _make_plan([step], plan_id=plan_id, state=PlanState.PARTIALLY_AUTHORIZED)
    plan_store.save(plan)

    mock_engine = MagicMock()
    ctrl = _make_controller(
        capability_planner=MagicMock(),
        orchestration_engine=mock_engine,
        plan_store=plan_store,
    )

    req = AgentRequest(
        text="resume ambiguous plan",
        metadata={"pending_plan_id": plan.plan_id, "plan_version": 1},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "not resumable" in resp.response
    mock_engine.execute_plan.assert_not_called()
