"""
tests/test_phase25d3_concurrency_hardening.py
==============================================
NEMO Phase 25D-3 — Durable Confirmation Concurrency Hardening Tests

Covers all 20 required scenarios + bonus invariants:
  1. Multi-process race: exactly one CONSUMED (4 processes, 5 trials, reports counts)
  2. Multi-process concurrent registration (3 processes, exactly 1 succeeds, 2 fail)
  3. Process termination during lock hold (child terminated, OS releases lock, consume succeeds)
  4. Lock timeout returns STORAGE_ERROR (simulated lock hold with short timeout)
  5. Consumed binding retirement (.retired created, final_state='consumed', .json unlinked)
  6. Cancelled binding retirement (.retired created, final_state='cancelled', .json unlinked)
  7. Re-registration after retirement blocked (raises ValueError with 'retired' in msg)
  8. Re-registration after retirement blocked — cross-process (subprocess attempt fails)
  9. is_retired() returns True after retirement
  10. prune_retired() removes old tombstones, preserves active
  11. Truncated JSON file returns STORAGE_ERROR
  12. Wrong schema version in record returns STORAGE_ERROR
  13. Empty file returns STORAGE_ERROR
  14. Corrupt retirement record fails closed (raise ValueError on register)
  15. Cancel-then-consume race (never CONSUMED + uncancelled simultaneously)
  16. Double cancel idempotency (cancel twice returns True without error)
  17. In-process multi-thread race (10 threads, exactly 1 CONSUMED, 9 ALREADY_CONSUMED)
  18. Integration: non-CONSUMED blocks dispatch (all non-CONSUMED outcomes block execute_plan)
  19. Retirement record contains no secrets (no credentials, tokens, fingerprints, bodies)
  20. READ_ONLY gate unchanged (WRITE / DESTRUCTIVE multi-step rejected)
  21. Retirement constants and security invariants
  22. Expired binding retirement (final_state='expired')
  23. Invalid binding ID format validation rejects traversal
  24. Lock file cleanup on delete
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock

import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from core.plan_execution_store import PlanExecutionStore
from core.durable_confirmation_store import (
    CONFIRMATION_NEVER_IN_LLM_CONTEXT,
    CONFIRMATION_TOKENS_NEVER_IN_LOGS,
    DEFAULT_CONFIRMATION_TTL_SECONDS,
    DEFAULT_LOCK_TIMEOUT_SECONDS,
    RETIREMENT_PREVENTS_ID_REUSE,
    RETIREMENT_PREVENTS_ID_REUSE_WITHIN_RETENTION_WINDOW,
    RETIREMENT_RECORDS_NEVER_CONTAIN_SECRETS,
    RETIREMENT_SCHEMA_VERSION,
    SCHEMA_VERSION,
    ConfirmationRecord,
    ConsumeOutcome,
    DurableConfirmationStore,
)
from core.external_api.orchestration_models import (
    ExecutionPlan,
    OrchestrationResult,
    PlanState,
    PlanStep,
    SideEffectClassification,
    StepState,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ══════════════════════════════════════════════════════════════════════════════
# Test Helpers & Fixtures
# ══════════════════════════════════════════════════════════════════════════════

def _make_controller(
    *,
    capability_planner: Any = None,
    orchestration_engine: Any = None,
    plan_store: Any = None,
    durable_confirmation_store: Any = None,
) -> AgentController:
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
    )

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
        state=StepState.AWAITING_CONFIRMATION,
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
# Workstream A: Cross-Process Concurrency Tests (Tests 1-4)
# ══════════════════════════════════════════════════════════════════════════════

def test_1_multiprocess_race_exactly_one_consumed(tmp_path: Path):
    """
    Test 1: Multi-process race: exactly one CONSUMED.
    Spawns 4 independent OS processes that all attempt consume() concurrently on the same binding.
    Runs 5 trials. Exactly 1 must return CONSUMED per trial, all others ALREADY_CONSUMED or STORAGE_ERROR.
    Reports counts for each trial.
    """
    python_exe = sys.executable
    num_processes = 4
    num_trials = 5
    trial_results: List[List[str]] = []
    trials_with_exactly_one_consumed = 0
    trials_with_multiple_consumed = 0

    worker_code = """
import sys, time, json
from pathlib import Path
repo_root = Path(sys.argv[1])
data_dir = Path(sys.argv[2])
barrier_dir = Path(sys.argv[3])
proc_idx = sys.argv[4]
binding_id = sys.argv[5]
plan_id = sys.argv[6]
step_id = sys.argv[7]
fingerprint = sys.argv[8]

sys.path.insert(0, str(repo_root))
from core.durable_confirmation_store import DurableConfirmationStore

store = DurableConfirmationStore(data_dir=data_dir)

# 1. Signal ready
ready_file = barrier_dir / f"ready_{proc_idx}"
ready_file.write_text("ready", encoding="utf-8")

# 2. Wait for go signal
go_file = barrier_dir / "go"
start_wait = time.monotonic()
while not go_file.exists():
    time.sleep(0.005)
    if time.monotonic() - start_wait > 10.0:
        break

# 3. Attempt consume
outcome = store.consume(
    binding_id=binding_id,
    plan_id=plan_id,
    step_id=step_id,
    operation_fingerprint=fingerprint,
)

# 4. Write result
result_file = barrier_dir / f"result_{proc_idx}.txt"
result_file.write_text(str(outcome.value), encoding="utf-8")
"""

    for trial in range(num_trials):
        trial_dir = tmp_path / f"trial_{trial}"
        data_dir = trial_dir / "data"
        barrier_dir = trial_dir / "barrier"
        data_dir.mkdir(parents=True, exist_ok=True)
        barrier_dir.mkdir(parents=True, exist_ok=True)

        binding_id = f"race-binding-{trial}"
        plan_id = f"plan-{trial}"
        step_id = "step-0"
        fingerprint = f"fp-{trial}"

        # Setup initial record
        parent_store = DurableConfirmationStore(data_dir=data_dir)
        parent_store.register(
            binding_id=binding_id,
            plan_id=plan_id,
            step_id=step_id,
            operation_fingerprint=fingerprint,
        )

        # Launch 4 independent worker subprocesses
        processes: List[subprocess.Popen] = []
        for i in range(num_processes):
            cmd = [
                python_exe,
                "-c",
                worker_code,
                str(REPO_ROOT),
                str(data_dir),
                str(barrier_dir),
                str(i),
                binding_id,
                plan_id,
                step_id,
                fingerprint,
            ]
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            processes.append(p)

        # Wait for all processes to be ready
        ready_start = time.monotonic()
        while True:
            ready_count = len(list(barrier_dir.glob("ready_*")))
            if ready_count == num_processes:
                break
            if time.monotonic() - ready_start > 10.0:
                for p in processes:
                    p.kill()
                pytest.fail(f"Trial {trial}: Subprocesses failed to reach ready barrier within 10s")
            time.sleep(0.01)

        # Release the barrier
        (barrier_dir / "go").write_text("go", encoding="utf-8")

        # Wait for all processes to finish
        for p in processes:
            p.wait(timeout=10.0)

        # Read results
        trial_outcomes: List[str] = []
        for i in range(num_processes):
            res_file = barrier_dir / f"result_{i}.txt"
            assert res_file.exists(), f"Result file for proc {i} missing in trial {trial}"
            trial_outcomes.append(res_file.read_text(encoding="utf-8").strip())

        consumed_count = trial_outcomes.count("CONSUMED")
        if consumed_count == 1:
            trials_with_exactly_one_consumed += 1
        elif consumed_count >= 2:
            trials_with_multiple_consumed += 1

        trial_results.append(trial_outcomes)

    # Print report for visibility
    print("\n" + "=" * 60)
    print("TEST 1: MULTI-PROCESS RACE TRIAL RESULTS")
    print("=" * 60)
    for idx, outcomes in enumerate(trial_results, 1):
        print(f"Trial {idx}: {outcomes}")
    print(f"Trials with exactly 1 CONSUMED: {trials_with_exactly_one_consumed}/{num_trials}")
    print(f"Trials with 2+ CONSUMED (must be 0): {trials_with_multiple_consumed}")
    print("=" * 60)

    assert trials_with_multiple_consumed == 0, f"Critical race: {trials_with_multiple_consumed} trials had double-CONSUMED!"
    assert trials_with_exactly_one_consumed == num_trials, f"Expected all {num_trials} trials to have exactly 1 CONSUMED"


def test_2_multiprocess_concurrent_registration(tmp_path: Path):
    """
    Test 2: Multi-process concurrent registration.
    Spawns 3 processes that concurrently attempt to register the exact same binding_id.
    Exactly 1 must succeed; the other 2 must raise ValueError.
    """
    python_exe = sys.executable
    data_dir = tmp_path / "data"
    barrier_dir = tmp_path / "barrier"
    data_dir.mkdir(parents=True, exist_ok=True)
    barrier_dir.mkdir(parents=True, exist_ok=True)

    binding_id = "race-reg-binding"
    num_processes = 3

    worker_code = """
import sys, time
from pathlib import Path
repo_root = Path(sys.argv[1])
data_dir = Path(sys.argv[2])
barrier_dir = Path(sys.argv[3])
proc_idx = sys.argv[4]
binding_id = sys.argv[5]

sys.path.insert(0, str(repo_root))
from core.durable_confirmation_store import DurableConfirmationStore

store = DurableConfirmationStore(data_dir=data_dir)

# Signal ready
(barrier_dir / f"ready_{proc_idx}").write_text("ready", encoding="utf-8")

# Wait for go
go_file = barrier_dir / "go"
start_wait = time.monotonic()
while not go_file.exists():
    time.sleep(0.005)
    if time.monotonic() - start_wait > 10.0:
        break

try:
    store.register(
        binding_id=binding_id,
        plan_id="p-1",
        step_id="s-0",
        operation_fingerprint="fp-1",
    )
    result = "SUCCESS"
except ValueError:
    result = "VALUE_ERROR"
except Exception as exc:
    result = f"UNEXPECTED_{type(exc).__name__}"

(barrier_dir / f"result_{proc_idx}.txt").write_text(result, encoding="utf-8")
"""

    processes: List[subprocess.Popen] = []
    for i in range(num_processes):
        cmd = [
            python_exe,
            "-c",
            worker_code,
            str(REPO_ROOT),
            str(data_dir),
            str(barrier_dir),
            str(i),
            binding_id,
        ]
        processes.append(subprocess.Popen(cmd))

    # Wait for ready barrier
    ready_start = time.monotonic()
    while len(list(barrier_dir.glob("ready_*"))) < num_processes:
        if time.monotonic() - ready_start > 10.0:
            for p in processes:
                p.kill()
            pytest.fail("Subprocesses failed to reach ready barrier")
        time.sleep(0.01)

    # Signal go
    (barrier_dir / "go").write_text("go", encoding="utf-8")

    for p in processes:
        p.wait(timeout=10.0)

    outcomes = [
        (barrier_dir / f"result_{i}.txt").read_text(encoding="utf-8").strip()
        for i in range(num_processes)
    ]

    assert outcomes.count("SUCCESS") == 1, f"Expected exactly 1 registration success, got {outcomes}"
    assert outcomes.count("VALUE_ERROR") == 2, f"Expected 2 VALUE_ERROR rejections, got {outcomes}"


def test_3_process_termination_during_lock_hold(tmp_path: Path):
    """
    Test 3: Process termination during lock hold.
    Start a process that acquires the binding lock and sleeps. Terminate the child process.
    Verify another process / caller can subsequently acquire the lock and successfully consume.
    Demonstrates OS kernel releases byte-range locks upon process death.
    """
    python_exe = sys.executable
    data_dir = tmp_path / "data"
    barrier_dir = tmp_path / "barrier"
    data_dir.mkdir(parents=True, exist_ok=True)
    barrier_dir.mkdir(parents=True, exist_ok=True)

    binding_id = "term-test-binding"
    plan_id = "p-term"
    step_id = "s-0"
    fp = "fp-term"

    # Register record
    parent_store = DurableConfirmationStore(data_dir=data_dir)
    parent_store.register(binding_id, plan_id, step_id, fp)

    lock_holder_code = """
import sys, time
from pathlib import Path
repo_root = Path(sys.argv[1])
data_dir = Path(sys.argv[2])
barrier_dir = Path(sys.argv[3])
binding_id = sys.argv[4]

sys.path.insert(0, str(repo_root))
from core.durable_confirmation_store import DurableConfirmationStore

store = DurableConfirmationStore(data_dir=data_dir)
with store._acquire_binding_lock(binding_id, timeout=10.0):
    (barrier_dir / "locked").write_text("locked", encoding="utf-8")
    # Hold lock until terminated
    time.sleep(30.0)
"""

    p = subprocess.Popen(
        [
            python_exe,
            "-c",
            lock_holder_code,
            str(REPO_ROOT),
            str(data_dir),
            str(barrier_dir),
            binding_id,
        ]
    )

    # Wait for child to acquire lock
    start = time.monotonic()
    while not (barrier_dir / "locked").exists():
        if time.monotonic() - start > 10.0:
            p.kill()
            pytest.fail("Child did not acquire lock within 10s")
        time.sleep(0.01)

    assert p.poll() is None, "Child terminated prematurely"

    # Terminate child abruptly (simulates SIGKILL / abnormal crash)
    p.terminate()
    p.wait(timeout=5.0)

    # Fresh store instance in parent should immediately acquire lock and consume
    fresh_store = DurableConfirmationStore(data_dir=data_dir, lock_timeout=2.0)
    outcome = fresh_store.consume(binding_id, plan_id, step_id, fp)
    assert outcome == ConsumeOutcome.CONSUMED
    assert fresh_store.is_consumed(binding_id) is True


def test_4_lock_timeout_returns_storage_error(tmp_path: Path):
    """
    Test 4: Lock timeout returns STORAGE_ERROR.
    Simulate scenario where lock cannot be acquired within timeout.
    Verify consume() returns STORAGE_ERROR (not CONSUMED or unhandled exception).
    """
    python_exe = sys.executable
    data_dir = tmp_path / "data"
    barrier_dir = tmp_path / "barrier"
    data_dir.mkdir(parents=True, exist_ok=True)
    barrier_dir.mkdir(parents=True, exist_ok=True)

    binding_id = "timeout-test-binding"
    plan_id = "p-to"
    step_id = "s-0"
    fp = "fp-to"

    store = DurableConfirmationStore(data_dir=data_dir, lock_timeout=0.2)
    store.register(binding_id, plan_id, step_id, fp)

    # Spawn child that holds the lock for 3 seconds
    lock_holder_code = """
import sys, time
from pathlib import Path
repo_root = Path(sys.argv[1])
data_dir = Path(sys.argv[2])
barrier_dir = Path(sys.argv[3])
binding_id = sys.argv[4]

sys.path.insert(0, str(repo_root))
from core.durable_confirmation_store import DurableConfirmationStore

store = DurableConfirmationStore(data_dir=data_dir)
with store._acquire_binding_lock(binding_id, timeout=10.0):
    (barrier_dir / "locked").write_text("locked", encoding="utf-8")
    time.sleep(3.0)
"""

    p = subprocess.Popen(
        [
            python_exe,
            "-c",
            lock_holder_code,
            str(REPO_ROOT),
            str(data_dir),
            str(barrier_dir),
            binding_id,
        ]
    )

    start = time.monotonic()
    while not (barrier_dir / "locked").exists():
        if time.monotonic() - start > 10.0:
            p.kill()
            pytest.fail("Child did not acquire lock")
        time.sleep(0.01)

    try:
        # Parent attempts consume with short timeout (0.2s) -> should timeout and return STORAGE_ERROR
        outcome = store.consume(binding_id, plan_id, step_id, fp)
        assert outcome == ConsumeOutcome.STORAGE_ERROR
    finally:
        p.terminate()
        p.wait(timeout=5.0)


# ══════════════════════════════════════════════════════════════════════════════
# Workstream B: Durable Retirement Records Tests (Tests 5-10)
# ══════════════════════════════════════════════════════════════════════════════

def test_5_consumed_binding_retirement(tmp_path: Path):
    """
    Test 5: Consumed binding retirement.
    Consume a binding, then delete it.
    Verify .retired file exists with final_state='consumed', .json file is unlinked.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "retire-cons-1"
    store.register(b_id, "p-1", "s-1", "fp-1")
    outcome = store.consume(b_id, "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.CONSUMED

    # Delete (retires record)
    res = store.delete(b_id)
    assert res is True

    # Main .json must be gone
    json_path = tmp_path / f"{b_id}.json"
    assert not json_path.exists()

    # .retired must exist with correct schema
    retired_path = tmp_path / f"{b_id}.retired"
    assert retired_path.is_file()

    data = json.loads(retired_path.read_text(encoding="utf-8"))
    assert data["binding_id"] == b_id
    assert data["plan_id"] == "p-1"
    assert data["step_id"] == "s-1"
    assert data["final_state"] == "consumed"
    assert data["consumed_at"] is not None
    assert data["cancelled_at"] is None
    assert isinstance(data["retired_at"], float)
    assert data["schema_version"] == "25d3"


def test_6_cancelled_binding_retirement(tmp_path: Path):
    """
    Test 6: Cancelled binding retirement.
    Cancel a binding, then delete it.
    Verify .retired file exists with final_state='cancelled', .json file is unlinked.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "retire-canc-1"
    store.register(b_id, "p-1", "s-1", "fp-1")
    assert store.cancel(b_id) is True

    res = store.delete(b_id)
    assert res is True

    assert not (tmp_path / f"{b_id}.json").exists()

    retired_path = tmp_path / f"{b_id}.retired"
    assert retired_path.is_file()

    data = json.loads(retired_path.read_text(encoding="utf-8"))
    assert data["binding_id"] == b_id
    assert data["final_state"] == "cancelled"
    assert data["cancelled_at"] is not None
    assert data["consumed_at"] is None
    assert data["schema_version"] == "25d3"


def test_7_reregistration_after_retirement_blocked(tmp_path: Path):
    """
    Test 7: Re-registration after retirement blocked.
    Delete (retire) a binding, then attempt register() with same ID.
    Must raise ValueError with 'retired' in message.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "retire-block-1"
    store.register(b_id, "p-1", "s-1", "fp-1")
    store.consume(b_id, "p-1", "s-1", "fp-1")
    store.delete(b_id)

    # Attempt re-registration with same binding_id
    with pytest.raises(ValueError) as excinfo:
        store.register(b_id, "p-new", "s-new", "fp-new")

    assert "retired" in str(excinfo.value).lower()


def test_8_reregistration_after_retirement_blocked_cross_process(tmp_path: Path):
    """
    Test 8: Re-registration after retirement blocked — cross process.
    Spawn subprocess attempting register() after parent has retired the binding.
    Must fail closed.
    """
    python_exe = sys.executable
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "retire-xp-1"
    store.register(b_id, "p-1", "s-1", "fp-1")
    store.consume(b_id, "p-1", "s-1", "fp-1")
    store.delete(b_id)

    sub_code = """
import sys
from pathlib import Path
repo_root = Path(sys.argv[1])
data_dir = Path(sys.argv[2])
binding_id = sys.argv[3]

sys.path.insert(0, str(repo_root))
from core.durable_confirmation_store import DurableConfirmationStore

store = DurableConfirmationStore(data_dir=data_dir)
try:
    store.register(binding_id, "p-2", "s-2", "fp-2")
    print("SUCCESS")
except ValueError as e:
    print(f"VALUE_ERROR: {e}")
"""

    res = subprocess.run(
        [python_exe, "-c", sub_code, str(REPO_ROOT), str(tmp_path), b_id],
        capture_output=True,
        text=True,
    )

    assert "VALUE_ERROR" in res.stdout
    assert "retired" in res.stdout.lower()
    assert "SUCCESS" not in res.stdout


def test_9_is_retired_returns_true_after_retirement(tmp_path: Path):
    """
    Test 9: is_retired() returns True after retirement.
    Verify method works correctly before and after delete().
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "is-ret-check"

    assert store.is_retired(b_id) is False
    store.register(b_id, "p-1", "s-1", "fp-1")
    assert store.is_retired(b_id) is False

    store.consume(b_id, "p-1", "s-1", "fp-1")
    assert store.is_retired(b_id) is False

    store.delete(b_id)
    assert store.is_retired(b_id) is True


def test_10_prune_retired_removes_old_tombstones(tmp_path: Path):
    """
    Test 10: prune_retired() removes old tombstones.
    Verify retirement records older than TTL are deleted; newer ones are preserved.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    now = 1000000.0

    # Record 1: Old retirement (retired at now - 1000s)
    old_file = tmp_path / "old-b.retired"
    old_file.write_text(
        json.dumps({
            "binding_id": "old-b",
            "plan_id": "p-1",
            "step_id": "s-1",
            "final_state": "consumed",
            "consumed_at": now - 1100.0,
            "cancelled_at": None,
            "retired_at": now - 1000.0,
            "schema_version": "25d3",
        }),
        encoding="utf-8",
    )

    # Record 2: Recent retirement (retired at now - 100s)
    recent_file = tmp_path / "recent-b.retired"
    recent_file.write_text(
        json.dumps({
            "binding_id": "recent-b",
            "plan_id": "p-2",
            "step_id": "s-2",
            "final_state": "consumed",
            "consumed_at": now - 150.0,
            "cancelled_at": None,
            "retired_at": now - 100.0,
            "schema_version": "25d3",
        }),
        encoding="utf-8",
    )

    # Prune records older than 500s relative to `now`
    removed = store.prune_retired(max_age_seconds=500.0, current_time=now)
    assert removed == 1
    assert not old_file.exists()
    assert recent_file.exists()
    assert store.is_retired("old-b") is False
    assert store.is_retired("recent-b") is True


# ══════════════════════════════════════════════════════════════════════════════
# Corrupt / Malformed Record Tests (Tests 11-14)
# ══════════════════════════════════════════════════════════════════════════════

def test_11_truncated_json_file(tmp_path: Path):
    """
    Test 11: Truncated JSON file.
    Write partial JSON file to <binding_id>.json, then call consume().
    Must return STORAGE_ERROR.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "trunc-bind"
    file_path = tmp_path / f"{b_id}.json"
    file_path.write_text('{"binding_id": "trunc-bind", "plan_id":', encoding="utf-8")

    outcome = store.consume(b_id, "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.STORAGE_ERROR


def test_12_wrong_schema_version_in_record(tmp_path: Path):
    """
    Test 12: Wrong schema version in record.
    Write record with schema_version='BAD'. Call consume().
    Must return STORAGE_ERROR.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "bad-ver-bind"
    file_path = tmp_path / f"{b_id}.json"
    data = {
        "binding_id": b_id,
        "plan_id": "p-1",
        "step_id": "s-1",
        "operation_fingerprint": "fp-1",
        "created_at": 100.0,
        "expires_at": 9999999999.0,
        "schema_version": "BAD",
        "version": "BAD",
    }
    file_path.write_text(json.dumps(data), encoding="utf-8")

    outcome = store.consume(b_id, "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.STORAGE_ERROR


def test_13_empty_file(tmp_path: Path):
    """
    Test 13: Empty file.
    Write empty bytes to <binding_id>.json. Call consume().
    Must return STORAGE_ERROR.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "empty-bind"
    file_path = tmp_path / f"{b_id}.json"
    file_path.write_bytes(b"")

    outcome = store.consume(b_id, "p-1", "s-1", "fp-1")
    assert outcome == ConsumeOutcome.STORAGE_ERROR


def test_14_corrupt_retirement_record_fails_closed(tmp_path: Path):
    """
    Test 14: Corrupt retirement record.
    Write corrupt JSON to <binding_id>.retired. Call register().
    Must fail closed (raise ValueError).
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "corrupt-ret-bind"
    retired_path = tmp_path / f"{b_id}.retired"
    retired_path.write_text("{this is corrupted invalid json", encoding="utf-8")

    with pytest.raises(ValueError):
        store.register(b_id, "p-1", "s-1", "fp-1")


# ══════════════════════════════════════════════════════════════════════════════
# Cancellation / Consumption Races (Tests 15-16)
# ══════════════════════════════════════════════════════════════════════════════

def test_15_cancel_then_consume_race(tmp_path: Path):
    """
    Test 15: Cancel-then-consume race.
    Two threads: one calls cancel(), one calls consume().
    After both complete, binding must not be in a CONSUMED + uncancelled state simultaneously.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "race-canc-cons"
    store.register(b_id, "p-1", "s-1", "fp-1")

    barrier = threading.Barrier(2)
    results: Dict[str, Any] = {}

    def cancel_worker():
        barrier.wait()
        results["cancel"] = store.cancel(b_id)

    def consume_worker():
        barrier.wait()
        results["consume"] = store.consume(b_id, "p-1", "s-1", "fp-1")

    t1 = threading.Thread(target=cancel_worker)
    t2 = threading.Thread(target=consume_worker)

    t1.start()
    t2.start()
    t1.join()
    t2.join()

    rec = store.load(b_id)
    assert rec is not None
    # Cannot be both consumed and cancelled
    assert not (rec.is_consumed and rec.is_cancelled)

    if results["consume"] == ConsumeOutcome.CONSUMED:
        assert rec.is_consumed is True
        assert rec.is_cancelled is False
        assert results["cancel"] is False
    else:
        assert results["consume"] == ConsumeOutcome.CANCELLED
        assert rec.is_cancelled is True
        assert rec.is_consumed is False
        assert results["cancel"] is True


def test_16_double_cancel_idempotency(tmp_path: Path):
    """
    Test 16: Double cancel idempotency.
    Cancel the same binding twice. Second call must return True without unhandled exception.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "double-canc-b"
    store.register(b_id, "p-1", "s-1", "fp-1")

    res1 = store.cancel(b_id)
    assert res1 is True
    res2 = store.cancel(b_id)
    assert res2 is True
    assert store.load(b_id).is_cancelled is True


# ══════════════════════════════════════════════════════════════════════════════
# Existing Functionality & Regression (Tests 17-20)
# ══════════════════════════════════════════════════════════════════════════════

def test_17_inprocess_multithread_race(tmp_path: Path):
    """
    Test 17: In-process multi-thread race (existing Phase 25D-1 test).
    10 threads, same store instance, all attempt consume. Exactly 1 CONSUMED, 9 ALREADY_CONSUMED.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "thread-race-b"
    store.register(b_id, "p-1", "s-1", "fp-1")

    outcomes: List[ConsumeOutcome] = []
    threads: List[threading.Thread] = []
    barrier = threading.Barrier(10)

    def worker():
        barrier.wait()
        outcomes.append(store.consume(b_id, "p-1", "s-1", "fp-1"))

    for _ in range(10):
        t = threading.Thread(target=worker)
        threads.append(t)
        t.start()

    for t in threads:
        t.join()

    assert len(outcomes) == 10
    assert outcomes.count(ConsumeOutcome.CONSUMED) == 1
    assert outcomes.count(ConsumeOutcome.ALREADY_CONSUMED) == 9


def test_18_integration_non_consumed_blocks_dispatch(tmp_path: Path):
    """
    Test 18: Integration: non-CONSUMED blocks dispatch.
    For each non-CONSUMED outcome, verify AgentController does NOT dispatch execution.
    """
    non_consumed_outcomes = [
        ConsumeOutcome.ALREADY_CONSUMED,
        ConsumeOutcome.EXPIRED,
        ConsumeOutcome.CANCELLED,
        ConsumeOutcome.UNKNOWN_BINDING,
        ConsumeOutcome.STORAGE_ERROR,
        ConsumeOutcome.PLAN_STEP_MISMATCH,
        ConsumeOutcome.FINGERPRINT_MISMATCH,
    ]

    for outcome in non_consumed_outcomes:
        plan_id = str(uuid.uuid4())
        store = DurableConfirmationStore(data_dir=tmp_path)
        # Mock consume() to return this specific outcome
        store.consume = MagicMock(return_value=outcome)
        store.load = MagicMock(return_value=ConfirmationRecord(
            binding_id="b-test",
            plan_id=plan_id,
            step_id="step-0",
            operation_fingerprint="fp-1",
            created_at=time.time(),
            expires_at=time.time() + 300.0,
        ))

        mock_engine = MagicMock()
        mock_planner = MagicMock()
        step = _make_step(step_id="step-0", confirmation_binding_id="b-test")
        plan = _make_plan([step], plan_id=plan_id)

        ctrl = _make_controller(
            capability_planner=mock_planner,
            orchestration_engine=mock_engine,
            durable_confirmation_store=store,
        )

        plan_store = PlanExecutionStore(data_dir=tmp_path)
        plan_store.save(plan)
        ctrl.attach_plan_store(plan_store)

        req = AgentRequest(
            text="resume plan",
            metadata={
                "pending_plan_id": plan_id,
                "approved_binding_ids": ["b-test"],
            },
        )
        resp = ctrl.handle(req)

        assert resp.success is False
        assert resp.state == AgentState.FAILED
        mock_engine.execute_plan.assert_not_called()


def test_19_retirement_record_contains_no_secrets(tmp_path: Path):
    """
    Test 19: Retirement record contains no secrets.
    After consuming and retiring a binding created with sensitive parameters,
    load the .retired file and assert no credential material or operation fingerprints exist.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "test-sensitive-b1"
    store.register(b_id, "p-sec", "s-sec", "fp-sensitive-hash-xyz")
    store.consume(b_id, "p-sec", "s-sec", "fp-sensitive-hash-xyz")
    store.delete(b_id)

    retired_path = tmp_path / f"{b_id}.retired"
    assert retired_path.is_file()

    content = retired_path.read_text(encoding="utf-8")
    data = json.loads(content)

    # Check forbidden keys / values
    forbidden = [
        "password",
        "secret",
        "token",
        "api_key",
        "credential",
        "auth",
        "fp-sensitive-hash-xyz",
        "operation_fingerprint",
        "parameters",
        "body",
    ]
    for word in forbidden:
        assert word not in content.lower(), f"Forbidden key or secret '{word}' found in retirement record!"

    # Explicit whitelist of allowed fields
    allowed_keys = {
        "binding_id",
        "plan_id",
        "step_id",
        "final_state",
        "consumed_at",
        "cancelled_at",
        "retired_at",
        "schema_version",
    }
    assert set(data.keys()) == allowed_keys


def test_20_read_only_gate_unchanged():
    """
    Test 20: READ_ONLY gate unchanged.
    Verify Stage 7.7 still rejects WRITE and DESTRUCTIVE multi-step plans.
    """
    mock_planner = MagicMock()
    step_write = _make_step(
        op_id="create_user",
        side_effect=SideEffectClassification.WRITE,
        confirmation_binding_id="b-write",
    )
    plan = _make_plan([step_write])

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
    )

    req = AgentRequest(
        text="execute write plan",
        metadata={"multi_step_hints": [{"operation_id": "create_user", "description": "Create a new user"}]},
    )
    resp = ctrl.handle(req)

    assert resp.success is False
    assert resp.state == AgentState.FAILED
    assert "READ_ONLY" in resp.response or "read-only" in resp.response.lower()
    mock_engine.execute_plan.assert_not_called()


# ══════════════════════════════════════════════════════════════════════════════
# Invariants & Security Boundaries (Tests 21-24)
# ══════════════════════════════════════════════════════════════════════════════

def test_21_retirement_constants_and_invariants():
    """Verify security invariants and constants added in Phase 25D-3."""
    assert RETIREMENT_PREVENTS_ID_REUSE_WITHIN_RETENTION_WINDOW is True
    assert RETIREMENT_PREVENTS_ID_REUSE is True
    assert RETIREMENT_RECORDS_NEVER_CONTAIN_SECRETS is True
    assert RETIREMENT_SCHEMA_VERSION == "25d3"
    assert SCHEMA_VERSION == "25d1"
    assert DEFAULT_LOCK_TIMEOUT_SECONDS == 5.0
    assert CONFIRMATION_NEVER_IN_LLM_CONTEXT is True
    assert CONFIRMATION_TOKENS_NEVER_IN_LOGS is True


def test_22_expired_binding_retirement(tmp_path: Path):
    """Delete on an expired binding records final_state='expired'."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "exp-ret-b"
    now = time.time()
    store.register(b_id, "p-1", "s-1", "fp-1", created_at=now - 200.0, expires_at=now - 100.0)

    store.delete(b_id)
    retired_path = tmp_path / f"{b_id}.retired"
    assert retired_path.is_file()

    data = json.loads(retired_path.read_text(encoding="utf-8"))
    assert data["final_state"] == "expired"
    assert data["consumed_at"] is None
    assert data["cancelled_at"] is None


def test_23_invalid_binding_id_rejected(tmp_path: Path):
    """Path traversal and dangerous characters are rejected by ID validation."""
    store = DurableConfirmationStore(data_dir=tmp_path)
    dangerous_ids = [
        "../traversal",
        "..\\traversal",
        "hidden/.dot",
        "has space",
        "has*wildcard",
        "has;semi",
    ]
    for bad_id in dangerous_ids:
        with pytest.raises(ValueError):
            store._validate_binding_id(bad_id)
        assert store.is_retired(bad_id) is False
        assert store.consume(bad_id, "p", "s", "fp") == ConsumeOutcome.UNKNOWN_BINDING


def test_24_lock_cleanup_on_delete(tmp_path: Path):
    """
    Verify lock file behavior on delete and pruning during idle maintenance.

    Phase 25D-4F Fix E: prune_lock_files() now requires maintenance_mode=True.
    prune_lock_files() also requires a .retired tombstone that is old enough.

    delete() DOES create a .retired tombstone (it records the final_state of the
    binding durably so that re-registration is rejected after a process restart).
    Therefore prune_lock_files(older_than_seconds=0, maintenance_mode=True) called
    immediately after delete() WILL prune the lock file — the tombstone is fresh
    but older_than_seconds=0 allows it.

    cancel() also creates a .retired tombstone.

    For pruning to work: the binding must have been deleted OR cancelled (both create
    a .retired tombstone) AND the tombstone must be at least older_than_seconds old.
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "lock-clean-b"
    store.register(b_id, "p-1", "s-1", "fp-1")
    store.consume(b_id, "p-1", "s-1", "fp-1")

    lock_file = tmp_path / f"{b_id}.lock"
    # Lock file is retained during active operations (Phase 25D-3 Fix 3)
    assert lock_file.exists()

    # Phase 25D-4F: prune_lock_files() without maintenance_mode raises RuntimeError
    import pytest as _pytest
    with _pytest.raises(RuntimeError, match="maintenance_mode=True"):
        store.prune_lock_files(older_than_seconds=0)

    # delete() removes .json AND creates a .retired tombstone.
    # With older_than_seconds=0, the fresh tombstone qualifies immediately.
    store.delete(b_id)
    retired_path_b = tmp_path / f"{b_id}.retired"
    assert retired_path_b.exists(), (
        "delete() must create a .retired tombstone for durable replay-rejection"
    )
    pruned = store.prune_lock_files(older_than_seconds=0, maintenance_mode=True)
    assert pruned == 1, (
        "delete() creates a .retired tombstone; prune_lock_files with "
        "older_than_seconds=0 must prune the lock file"
    )
    assert not lock_file.exists(), "Lock file must be pruned after delete() tombstone is eligible"

    # With a non-zero older_than_seconds, a fresh tombstone is NOT yet eligible.
    b_id_fresh = "lock-clean-fresh-b"
    store.register(b_id_fresh, "p-fresh", "s-1", "fp-fresh")
    store.delete(b_id_fresh)
    lock_file_fresh = tmp_path / f"{b_id_fresh}.lock"
    assert lock_file_fresh.exists()
    pruned_fresh = store.prune_lock_files(older_than_seconds=3600, maintenance_mode=True)
    assert pruned_fresh == 0, (
        "Fresh tombstone must not be pruned before older_than_seconds threshold"
    )
    assert lock_file_fresh.exists(), "Lock file must remain when tombstone is too recent"

    # To prune an old tombstone: back-date it past the threshold.
    b_id2 = "lock-clean-cancel-b"
    store.register(b_id2, "p-2", "s-1", "fp-2")
    store.cancel(b_id2)
    lock_file2 = tmp_path / f"{b_id2}.lock"
    assert lock_file2.exists()

    # Back-date the tombstone to simulate old enough record
    retired_path = tmp_path / f"{b_id2}.retired"
    import os, time
    old_time = time.time() - 7200
    os.utime(retired_path, (old_time, old_time))

    pruned2 = store.prune_lock_files(older_than_seconds=3600, maintenance_mode=True)
    assert pruned2 == 1
    assert not lock_file2.exists()


# ══════════════════════════════════════════════════════════════════════════════
# Phase 25D-3 Follow-Up Patch Tests (Tests 25-31)
# ══════════════════════════════════════════════════════════════════════════════

def test_25_cancel_retire_restart_reregistration_rejected(tmp_path: Path):
    """
    Test 25: Cancel -> retire -> restart -> re-registration rejected.
    Register a binding, cancel it (now cancel() creates .retired).
    Simulate process restart by creating a fresh DurableConfirmationStore instance.
    Attempt to register the same binding ID -> raises ValueError with 'retired' in message.
    """
    store1 = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "canc-ret-restart-b"
    store1.register(b_id, "plan-1", "step-0", "fp-1")
    assert store1.cancel(b_id) is True

    # Verify .retired exists
    retired_file = tmp_path / f"{b_id}.retired"
    assert retired_file.is_file()
    ret_data = json.loads(retired_file.read_text(encoding="utf-8"))
    assert ret_data["final_state"] == "cancelled"
    assert ret_data["cancelled_at"] is not None

    # Simulate process restart with fresh store instance
    store2 = DurableConfirmationStore(data_dir=tmp_path)
    assert store2.is_retired(b_id) is True
    with pytest.raises(ValueError) as excinfo:
        store2.register(b_id, "plan-2", "step-0", "fp-2")
    assert "retired" in str(excinfo.value).lower()


def test_26_cancelled_record_expiry_cleanup_preserves_retirement(tmp_path: Path):
    """
    Test 26: Cancelled record expiry cleanup preserves retirement protection.
    Register and cancel a binding (.retired written, .json with cancelled_at exists).
    Call prune_expired() with a threshold that expires the .json.
    Verify: .json removed by prune_expired(), .retired still exists.
    Create fresh store instance, attempt re-registration -> must raise ValueError.
    """
    store1 = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "canc-exp-pres-b"
    now = 1000000.0
    store1.register(b_id, "plan-1", "step-0", "fp-1", created_at=now, expires_at=now + 100.0)
    assert store1.cancel(b_id, current_time=now + 10.0) is True

    json_file = tmp_path / f"{b_id}.json"
    retired_file = tmp_path / f"{b_id}.retired"
    assert json_file.exists()
    assert retired_file.exists()

    # Call prune_expired with a time past expires_at + max_age_seconds
    removed = store1.prune_expired(current_time=now + 200000.0, max_age_seconds=86400.0)
    assert removed == 1
    assert not json_file.exists()
    assert retired_file.exists()

    # Fresh store instance attempts re-registration
    store2 = DurableConfirmationStore(data_dir=tmp_path)
    assert store2.is_retired(b_id) is True
    with pytest.raises(ValueError) as excinfo:
        store2.register(b_id, "plan-2", "step-0", "fp-2")
    assert "retired" in str(excinfo.value).lower()


def test_27_concurrent_cancel_consume_cannot_both_succeed(tmp_path: Path):
    """
    Test 27: Concurrent cancel/consume cannot both succeed.
    Register a binding. Two threads: one calls cancel(), one calls consume().
    After both complete, binding must not be both consumed and unreported.
    Verify dispatch cannot happen twice (at most 1 CONSUMED result).
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "conc-canc-cons-b"
    store.register(b_id, "plan-1", "step-0", "fp-1")

    barrier = threading.Barrier(2)
    results: Dict[str, Any] = {}

    def cancel_worker():
        barrier.wait()
        results["cancel"] = store.cancel(b_id)

    def consume_worker():
        barrier.wait()
        results["consume"] = store.consume(b_id, "plan-1", "step-0", "fp-1")

    t1 = threading.Thread(target=cancel_worker)
    t2 = threading.Thread(target=consume_worker)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # At most 1 CONSUMED result; mutually exclusive terminal states
    if results["consume"] == ConsumeOutcome.CONSUMED:
        assert results["cancel"] is False
    else:
        assert results["consume"] == ConsumeOutcome.CANCELLED
        assert results["cancel"] is True


def test_28_lock_files_not_unlinked_during_active_operations(tmp_path: Path):
    """
    Test 28: Lock files not unlinked during active operations.
    Register and consume a binding using _acquire_binding_lock().
    Verify the .lock file still exists after consumption (not unlinked during active operation).
    """
    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "active-op-lock-b"
    store.register(b_id, "plan-1", "step-0", "fp-1")
    lock_file = tmp_path / f"{b_id}.lock"
    assert lock_file.exists(), "Lock file must exist after register"

    outcome = store.consume(b_id, "plan-1", "step-0", "fp-1")
    assert outcome == ConsumeOutcome.CONSUMED
    assert lock_file.exists(), "Lock file must still exist after consume (not unlinked during active operations)"


def test_29_windows_locking_correctness(tmp_path: Path):
    """
    Test 29: Windows locking correctness (skip if not Windows).
    If sys.platform == 'win32': Register, verify .lock file created, consume, verify .lock still exists.
    Verify ConsumeOutcome.CONSUMED returned.
    """
    if sys.platform != "win32":
        pytest.skip("Windows-specific locking test")

    store = DurableConfirmationStore(data_dir=tmp_path)
    b_id = "win-lock-b"
    store.register(b_id, "plan-1", "step-0", "fp-1")
    lock_file = tmp_path / f"{b_id}.lock"
    assert lock_file.exists(), "Lock file must be created on Windows"

    outcome = store.consume(b_id, "plan-1", "step-0", "fp-1")
    assert outcome == ConsumeOutcome.CONSUMED
    assert lock_file.exists(), "Lock file must remain on Windows after consume"


def test_30_multiprocess_race_regression(tmp_path: Path):
    """
    Test 30: Multi-process race still exactly 1 CONSUMED (regression).
    Repeat the 4-process x 3-trial race test using the same pattern as Test 1.
    Assert: 0 double-CONSUMED trials.
    """
    python_exe = sys.executable
    num_processes = 4
    num_trials = 3
    trials_with_multiple_consumed = 0
    trials_with_exactly_one = 0

    worker_code = """
import sys, time
from pathlib import Path
repo_root = Path(sys.argv[1])
data_dir = Path(sys.argv[2])
barrier_dir = Path(sys.argv[3])
proc_idx = sys.argv[4]
binding_id = sys.argv[5]
plan_id = sys.argv[6]
step_id = sys.argv[7]
fingerprint = sys.argv[8]

sys.path.insert(0, str(repo_root))
from core.durable_confirmation_store import DurableConfirmationStore

store = DurableConfirmationStore(data_dir=data_dir)
ready_file = barrier_dir / f"ready_{proc_idx}"
ready_file.write_text("ready", encoding="utf-8")

go_file = barrier_dir / "go"
start_wait = time.monotonic()
while not go_file.exists():
    time.sleep(0.005)
    if time.monotonic() - start_wait > 10.0:
        break

outcome = store.consume(binding_id, plan_id, step_id, fingerprint)
(barrier_dir / f"result_{proc_idx}.txt").write_text(str(outcome.value), encoding="utf-8")
"""

    for trial in range(num_trials):
        trial_dir = tmp_path / f"reg_trial_{trial}"
        data_dir = trial_dir / "data"
        barrier_dir = trial_dir / "barrier"
        data_dir.mkdir(parents=True, exist_ok=True)
        barrier_dir.mkdir(parents=True, exist_ok=True)

        binding_id = f"race-regress-{trial}"
        plan_id = f"plan-{trial}"
        step_id = "step-0"
        fingerprint = f"fp-{trial}"

        parent_store = DurableConfirmationStore(data_dir=data_dir)
        parent_store.register(binding_id, plan_id, step_id, fingerprint)

        processes = []
        for i in range(num_processes):
            cmd = [
                python_exe,
                "-c",
                worker_code,
                str(REPO_ROOT),
                str(data_dir),
                str(barrier_dir),
                str(i),
                binding_id,
                plan_id,
                step_id,
                fingerprint,
            ]
            processes.append(subprocess.Popen(cmd))

        ready_start = time.monotonic()
        while len(list(barrier_dir.glob("ready_*"))) < num_processes:
            if time.monotonic() - ready_start > 10.0:
                for p in processes:
                    p.kill()
                pytest.fail("Subprocesses failed to reach ready barrier")
            time.sleep(0.01)

        (barrier_dir / "go").write_text("go", encoding="utf-8")

        for p in processes:
            p.wait(timeout=10.0)

        trial_outcomes = [
            (barrier_dir / f"result_{i}.txt").read_text(encoding="utf-8").strip()
            for i in range(num_processes)
        ]
        consumed_count = trial_outcomes.count("CONSUMED")
        if consumed_count == 1:
            trials_with_exactly_one += 1
        elif consumed_count >= 2:
            trials_with_multiple_consumed += 1

    assert trials_with_multiple_consumed == 0, f"Critical race: {trials_with_multiple_consumed} trials had double-CONSUMED!"
    assert trials_with_exactly_one == num_trials


def test_31_all_non_consumed_outcomes_block_dispatch(tmp_path: Path):
    """
    Test 31: All non-CONSUMED outcomes block dispatch (regression).
    For outcomes: ALREADY_CONSUMED, EXPIRED, CANCELLED, STORAGE_ERROR,
    FINGERPRINT_MISMATCH, PLAN_STEP_MISMATCH, UNKNOWN_BINDING.
    Assert no dispatch occurs for any of them.
    """
    tested_outcomes = [
        ConsumeOutcome.ALREADY_CONSUMED,
        ConsumeOutcome.EXPIRED,
        ConsumeOutcome.CANCELLED,
        ConsumeOutcome.STORAGE_ERROR,
        ConsumeOutcome.FINGERPRINT_MISMATCH,
        ConsumeOutcome.PLAN_STEP_MISMATCH,
        ConsumeOutcome.UNKNOWN_BINDING,
    ]

    for outcome in tested_outcomes:
        plan_id = str(uuid.uuid4())
        store = DurableConfirmationStore(data_dir=tmp_path)
        store.consume = MagicMock(return_value=outcome)
        store.load = MagicMock(return_value=ConfirmationRecord(
            binding_id="b-test-31",
            plan_id=plan_id,
            step_id="step-0",
            operation_fingerprint="fp-31",
            created_at=time.time(),
            expires_at=time.time() + 300.0,
        ))

        mock_engine = MagicMock()
        mock_planner = MagicMock()
        step = _make_step(step_id="step-0", confirmation_binding_id="b-test-31")
        plan = _make_plan([step], plan_id=plan_id)

        ctrl = _make_controller(
            capability_planner=mock_planner,
            orchestration_engine=mock_engine,
            durable_confirmation_store=store,
        )

        plan_store = PlanExecutionStore(data_dir=tmp_path)
        plan_store.save(plan)
        ctrl.attach_plan_store(plan_store)

        req = AgentRequest(
            text="resume plan",
            metadata={
                "pending_plan_id": plan_id,
                "approved_binding_ids": ["b-test-31"],
            },
        )
        resp = ctrl.handle(req)

        assert resp.success is False
        assert resp.state == AgentState.FAILED
        mock_engine.execute_plan.assert_not_called()
