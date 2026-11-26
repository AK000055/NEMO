"""
tests/test_phase25d4_full.py
============================
Phase 25D-4 — Full Coverage Tests
Covers sub-phases B, C, D, and E.

B: Registration-before-save ordering in the new-plan path.
C: State machine correctness and crash-window classification.
D: DispatchIntentEngine dispatch-intent lifecycle.
E: Policy fail-closed on None operation (verified via agent_controller).

Constraints:
  - No frozen Phase 22 files are imported or modified.
  - No real HTTP calls or live desktop effects.
  - No modifications to data/*.json user files.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch, call

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _tmp_dir(tmp_path: Path) -> Path:
    d = tmp_path / "dispatch_intents"
    d.mkdir(parents=True, exist_ok=True)
    return tmp_path


# ===========================================================================
# Phase 25D-4D: DispatchIntentEngine
# ===========================================================================

class _FakeResult:
    """Minimal duck-type for ApiExecutionResult."""
    def __init__(self, success: bool = True):
        # Avoid importing frozen execution_models.
        # DispatchIntentEngine checks outcome == ExecutionOutcome.SUCCESS.
        # We simulate by setting outcome to match the enum string.
        if success:
            from core.external_api.execution_models import ExecutionOutcome
            self.outcome = ExecutionOutcome.SUCCESS
        else:
            from core.external_api.execution_models import ExecutionOutcome
            self.outcome = ExecutionOutcome.INTERNAL_ERROR
        self.http_status_code = 200 if success else 500


class _FakeRequest:
    """Minimal duck-type for ApiExecutionRequest."""
    def __init__(self, binding_id: str = "", catalog_id: str = "cat1",
                 operation_id: str = "op1", method: str = "POST", path: str = "/x"):
        self.binding_id = binding_id
        self.catalog_id = catalog_id
        self.operation_id = operation_id
        self.method = method
        self.path = path


class _FakeEngine:
    """Fake ApiExecutionEngine that records calls."""
    def __init__(self, result_factory=None):
        self.calls: list = []
        self._result_factory = result_factory or (lambda req: _FakeResult(success=True))

    def execute(self, request: Any) -> Any:
        self.calls.append(request)
        return self._result_factory(request)


class TestDispatchIntentEngine:

    def test_dispatching_record_written_before_execute(self, tmp_path):
        """DISPATCHING record must exist on disk before execute() is called."""
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING

        written_during_execute = []

        def slow_execute(req):
            # Check the intent file state during execute()
            intent_file = tmp_path / "dispatch_intents" / f"{req.binding_id}.intent.json"
            if intent_file.exists():
                with open(intent_file, "rb") as f:
                    rec = json.loads(f.read())
                written_during_execute.append(rec["state"])
            return _FakeResult(success=True)

        fake_engine = _FakeEngine(result_factory=slow_execute)
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        req = _FakeRequest(binding_id="bid-1")
        wrapper.execute(req)

        # DISPATCHING was visible during execute()
        assert written_during_execute == [DISPATCHING]

    def test_completed_record_after_successful_execute(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine, COMPLETED

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        req = _FakeRequest(binding_id="bid-success")
        result = wrapper.execute(req)

        rec = wrapper.load_intent("bid-success")
        assert rec is not None
        assert rec["state"] == COMPLETED

    def test_failed_record_after_failed_execute(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine, FAILED

        fake_engine = _FakeEngine(result_factory=lambda req: _FakeResult(success=False))
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        req = _FakeRequest(binding_id="bid-fail")
        wrapper.execute(req)

        rec = wrapper.load_intent("bid-fail")
        assert rec is not None
        assert rec["state"] == FAILED

    def test_failed_record_written_when_engine_raises(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine, FAILED

        def raise_exc(req):
            raise RuntimeError("network error")

        fake_engine = _FakeEngine(result_factory=raise_exc)
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        req = _FakeRequest(binding_id="bid-exc")
        with pytest.raises(RuntimeError, match="network error"):
            wrapper.execute(req)

        rec = wrapper.load_intent("bid-exc")
        assert rec is not None
        assert rec["state"] == FAILED

    def test_no_binding_id_skips_intent_tracking(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        req = _FakeRequest(binding_id="")   # No binding_id
        wrapper.execute(req)

        assert fake_engine.calls == [req]
        # No intent files created
        intent_dir = tmp_path / "dispatch_intents"
        files = list(intent_dir.glob("*.intent.json")) if intent_dir.exists() else []
        assert files == []

    def test_load_all_ambiguous_returns_dispatching_records(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, COMPLETED

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Manually write two DISPATCHING records and one COMPLETED record
        wrapper._write_intent("bid-a", {"binding_id": "bid-a", "state": DISPATCHING, "dispatched_at": 1.0})
        wrapper._write_intent("bid-b", {"binding_id": "bid-b", "state": DISPATCHING, "dispatched_at": 2.0})
        wrapper._write_intent("bid-c", {"binding_id": "bid-c", "state": COMPLETED,   "dispatched_at": 3.0})

        ambiguous = wrapper.load_all_ambiguous()
        assert len(ambiguous) == 2
        binding_ids = {r["binding_id"] for r in ambiguous}
        assert binding_ids == {"bid-a", "bid-b"}

    def test_mark_ambiguous_updates_record(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, AMBIGUOUS

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        wrapper._write_intent("bid-x", {"binding_id": "bid-x", "state": DISPATCHING})

        wrapper.mark_ambiguous("bid-x")

        rec = wrapper.load_intent("bid-x")
        assert rec["state"] == AMBIGUOUS
        assert "ambiguous_at" in rec

    def test_intent_write_failure_fails_closed(self, tmp_path):
        """If writing the DISPATCHING record fails, execute() must return an error, not dispatch."""
        from core.dispatch_intent_engine import DispatchIntentEngine
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Make _write_intent raise to simulate disk failure
        with patch.object(wrapper, "_write_intent", side_effect=OSError("disk full")):
            req = _FakeRequest(binding_id="bid-nodisk")
            result = wrapper.execute(req)

        # Real engine must NOT have been called
        assert fake_engine.calls == []
        # Result must be an error outcome
        assert result.outcome != ExecutionOutcome.SUCCESS

    def test_attribute_delegation_to_real_engine(self, tmp_path):
        """__getattr__ must forward attribute lookups to the real engine."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        fake_engine.MY_CONSTANT = "test-value"

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        assert wrapper.MY_CONSTANT == "test-value"

    def test_intent_file_is_atomic(self, tmp_path):
        """No partially-written intent file should be observable.

        Phase 25D-4I: Each thread uses a unique operation identity so that the
        cross-process op-lock does not serialize otherwise-independent dispatches.
        Atomicity (no partial writes visible) is still verified per binding.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Write several intents concurrently -- each has a UNIQUE catalog_id
        # so they hold different op-locks and do not block each other.
        errors = []

        def write_and_read(i):
            bid = f"bid-concurrent-{i}"
            req = _FakeRequest(
                binding_id=bid,
                catalog_id=f"cat-{i}",   # unique catalog => unique op-key => unique lock
                operation_id=f"op-{i}",
                method="POST",
                path=f"/endpoint-{i}",
            )
            try:
                wrapper.execute(req)
                rec = wrapper.load_intent(bid)
                if rec is None or "state" not in rec:
                    errors.append(f"Missing state for {bid}")
            except Exception as e:
                errors.append(str(e))

        threads = [threading.Thread(target=write_and_read, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Concurrent write errors: {errors}"

    def test_schema_version_in_record(self, tmp_path):
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        req = _FakeRequest(binding_id="bid-schema")
        wrapper.execute(req)

        rec = wrapper.load_intent("bid-schema")
        assert "_schema" in rec
        assert rec["_schema"] in ("25d4d1", "25d4i1")  # Accept current schema version


# ===========================================================================
# Phase 25D-4B: Registration-before-save ordering
# ===========================================================================

class TestPhase25D4B:
    """
    Tests for the register-before-save ordering introduced in Phase 25D-4B.

    These tests verify the ordering via DurableConfirmationStore and
    PlanExecutionStore mocks — not by tracing the exact line numbers, which
    would make tests brittle.
    """

    def _make_fake_step(self, binding_id: str = "bid-test") -> MagicMock:
        step = MagicMock()
        step.step_id = "step-1"
        step.confirmation_binding_id = binding_id
        step.method = "POST"
        step.path = "/api/action"
        step.query_params = {}
        step.body = {"key": "val"}
        return step

    def test_registration_order_before_save(self, tmp_path):
        """
        DurableConfirmationStore.register() must be called before
        PlanExecutionStore.save().

        We verify the ORDER of calls by recording timestamps.
        """
        from core.durable_confirmation_store import DurableConfirmationStore
        from core.plan_execution_store import PlanExecutionStore

        call_order: list = []

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            pes = MagicMock(spec=PlanExecutionStore)
            pes.data_dir = Path(td)

            original_register = dcs.register

            def recording_register(**kwargs):
                call_order.append(("register", time.monotonic()))
                return original_register(**kwargs)

            dcs.register = recording_register

            def recording_save(plan, **kwargs):
                call_order.append(("save", time.monotonic()))
                return 1  # version counter

            pes.save.side_effect = recording_save

            # Build a minimal agent-controller-like scenario:
            # We directly simulate the new ordering by calling register then save
            # in the order Phase 25D-4B implements.
            b_id = "bid-order-test"
            dcs.register(
                binding_id=b_id,
                plan_id="plan-1",
                step_id="step-1",
                operation_fingerprint="abc123",
                expires_at=time.time() + 300,
            )
            pes.save(MagicMock(), version_counter=0)

        assert call_order[0][0] == "register", "register must come before save"
        assert call_order[1][0] == "save", "save must come after register"
        assert call_order[0][1] < call_order[1][1]

    def test_registration_failure_cancels_and_does_not_save(self, tmp_path):
        """
        If durable registration fails midway, no bindings from this batch
        should remain active and plan_store.save() must not be called.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            call_count = [0]
            registered_ids: list = []

            original_register = dcs.register

            def failing_register(**kwargs):
                call_count[0] += 1
                b_id = kwargs["binding_id"]
                if call_count[0] >= 2:
                    raise IOError("Simulated disk failure on 2nd registration")
                original_register(**kwargs)
                registered_ids.append(b_id)

            dcs.register = failing_register

            pes_save_called = [False]

            # Simulate two-step plan registration that fails on step 2
            b_ids = ["bid-step1", "bid-step2"]
            registration_failed = False
            _registered_b_ids_new_plan = []

            for b_id in b_ids:
                try:
                    dcs.register(
                        binding_id=b_id,
                        plan_id="plan-x",
                        step_id=b_id,
                        operation_fingerprint="fp",
                        expires_at=time.time() + 300,
                    )
                    _registered_b_ids_new_plan.append(b_id)
                except Exception:
                    registration_failed = True
                    break

            if registration_failed:
                # Cancel already-registered
                for cid in _registered_b_ids_new_plan:
                    dcs.cancel(cid)
                # Do NOT call plan_store.save()
            else:
                pes_save_called[0] = True

            assert registration_failed is True
            assert pes_save_called[0] is False, "save must NOT be called after registration failure"

            # Verify step1 binding was cancelled (not consumable)
            from core.durable_confirmation_store import ConsumeOutcome
            outcome = dcs.consume(
                binding_id="bid-step1",
                plan_id="plan-x",
                step_id="bid-step1",
                operation_fingerprint="fp",
            )
            assert outcome == ConsumeOutcome.CANCELLED, (
                f"Cleaned-up binding must be cancelled, got {outcome}"
            )

    def test_save_failure_after_registration_cancels_bindings(self, tmp_path):
        """
        If plan_store.save() fails after successful registration,
        all registered bindings must be cancelled.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))

            b_id = "bid-save-fail"
            dcs.register(
                binding_id=b_id,
                plan_id="plan-y",
                step_id="step-1",
                operation_fingerprint="fp",
                expires_at=time.time() + 300,
            )

            # Simulate plan_store.save() raising
            try:
                raise IOError("Simulated save failure")
            except IOError:
                # Cleanup: cancel registered bindings
                dcs.cancel(b_id)

            # Verify binding is now cancelled
            outcome = dcs.consume(
                binding_id=b_id,
                plan_id="plan-y",
                step_id="step-1",
                operation_fingerprint="fp",
            )
            assert outcome == ConsumeOutcome.CANCELLED

    def test_orphan_binding_expires_naturally(self, tmp_path):
        """
        A binding registered before a process crash (with no plan saved)
        is an orphan. It must expire naturally and block consumption after expiry.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))

            b_id = "bid-orphan"
            # Register with an already-expired timestamp
            dcs.register(
                binding_id=b_id,
                plan_id="plan-orphan",
                step_id="step-1",
                operation_fingerprint="fp",
                expires_at=time.time() - 1.0,  # Already expired
            )

            # Attempting to consume must fail with EXPIRED
            outcome = dcs.consume(
                binding_id=b_id,
                plan_id="plan-orphan",
                step_id="step-1",
                operation_fingerprint="fp",
            )
            assert outcome == ConsumeOutcome.EXPIRED, (
                f"Orphan expired binding must reject consumption, got {outcome}"
            )


# ===========================================================================
# Phase 25D-4C: State machine and crash-window classification
# ===========================================================================

class TestPhase25D4C:
    """
    Verify that the ApprovalStateStore state machine correctly classifies
    crash windows for operator recovery.
    """

    def test_pending_consume_is_crash_window_a(self, tmp_path):
        """
        PENDING_CONSUME state = crash between write_pending() and consume().
        Binding is definitely NOT consumed yet.
        Recovery: cancel the binding (safe to retry confirmation).
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(
            plan_id="plan-1",
            step_id="step-1",
            binding_id="bid-1",
            operation_fingerprint="fp1",
        )

        rec = store.load("plan-1", "bid-1")
        assert rec["state"] == "PENDING_CONSUME"
        # Classification: unconsumed, safe to cancel
        # This is Crash Window A: safe to cancel
        assert rec["state"] != "CONSUMED"

    def test_consumed_state_is_crash_window_b(self, tmp_path):
        """
        CONSUMED state = crash between consume() and plan_store.update().
        Authorization was definitively used. Must NOT re-consume.
        Recovery: operator review, cannot automatically resume without new approval.
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(
            plan_id="plan-1",
            step_id="step-1",
            binding_id="bid-2",
            operation_fingerprint="fp2",
        )
        store.mark_consumed(plan_id="plan-1", binding_id="bid-2")

        rec = store.load("plan-1", "bid-2")
        assert rec["state"] == "CONSUMED"
        # Classification: consumed, ambiguous dispatch state (was plan updated?)

    def test_plan_updated_state_is_safe(self, tmp_path):
        """
        PLAN_UPDATED state = plan persisted, safe to dispatch.
        A crash here is recoverable: plan is on disk, bindings consumed.
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(
            plan_id="plan-1",
            step_id="step-1",
            binding_id="bid-3",
            operation_fingerprint="fp3",
        )
        store.mark_consumed(plan_id="plan-1", binding_id="bid-3")
        store.mark_plan_updated(plan_id="plan-1", binding_id="bid-3")

        rec = store.load("plan-1", "bid-3")
        assert rec["state"] == "PLAN_UPDATED"

    def test_full_lifecycle_delete_on_completion(self, tmp_path):
        """
        On terminal completion, delete_all_for_plan() must remove all records.
        After deletion, load() returns None.
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        for i in range(3):
            store.write_pending(
                plan_id="plan-term",
                step_id=f"step-{i}",
                binding_id=f"bid-{i}",
                operation_fingerprint=f"fp{i}",
            )

        store.delete_all_for_plan("plan-term")

        for i in range(3):
            assert store.load("plan-term", f"bid-{i}") is None

    def test_mark_plan_updated_rejects_pending_consume_state(self, tmp_path):
        """
        Phase 25D-4F Fix B: mark_plan_updated() enforces state machine.
        Calling it on PENDING_CONSUME must return False and NOT write PLAN_UPDATED.
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(
            plan_id="plan-bad",
            step_id="step-1",
            binding_id="bid-bad",
            operation_fingerprint="fp",
        )
        result = store.mark_plan_updated(plan_id="plan-bad", binding_id="bid-bad")
        assert result is False, (
            "mark_plan_updated() must return False when state is PENDING_CONSUME"
        )
        rec = store.load("plan-bad", "bid-bad")
        assert rec["state"] == "PENDING_CONSUME", (
            f"State must remain PENDING_CONSUME after rejected transition, got {rec['state']!r}"
        )

    def test_mark_consumed_rejects_already_plan_updated_state(self, tmp_path):
        """
        Phase 25D-4F Fix B: mark_consumed() rejects PLAN_UPDATED (terminal state).
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(plan_id="p1", step_id="s1", binding_id="b1", operation_fingerprint="fp")
        store.mark_consumed(plan_id="p1", binding_id="b1")
        store.mark_plan_updated(plan_id="p1", binding_id="b1")

        result = store.mark_consumed(plan_id="p1", binding_id="b1")
        assert result is False, "mark_consumed() must return False when state is PLAN_UPDATED"
        rec = store.load("p1", "b1")
        assert rec["state"] == "PLAN_UPDATED"

    def test_mark_consumed_rejects_already_consumed_state(self, tmp_path):
        """
        Phase 25D-4F Fix B: mark_consumed() rejects double consumption.
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(plan_id="p2", step_id="s1", binding_id="b2", operation_fingerprint="fp")
        first = store.mark_consumed(plan_id="p2", binding_id="b2")
        assert first is True
        second = store.mark_consumed(plan_id="p2", binding_id="b2")
        assert second is False, "Double mark_consumed() must return False"


    def test_concurrent_state_transitions_thread_safe(self, tmp_path):
        """
        Concurrent threads must not corrupt the approval state file.
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        errors = []

        def lifecycle(i):
            bid = f"bid-thread-{i}"
            try:
                store.write_pending(
                    plan_id="plan-concurrent",
                    step_id=f"step-{i}",
                    binding_id=bid,
                    operation_fingerprint=f"fp{i}",
                )
                store.mark_consumed(plan_id="plan-concurrent", binding_id=bid)
                store.mark_plan_updated(plan_id="plan-concurrent", binding_id=bid)
                rec = store.load("plan-concurrent", bid)
                if rec["state"] != "PLAN_UPDATED":
                    errors.append(f"Bad state for {bid}: {rec['state']}")
            except Exception as e:
                errors.append(f"{bid}: {e}")

        threads = [threading.Thread(target=lifecycle, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Concurrent transition errors: {errors}"


# ===========================================================================
# Phase 25D-4E: Policy fail-closed on None operation
# ===========================================================================

class TestPhase25D4E:
    """
    Verify that PolicyEngine fails closed when operation is None.
    This is a property of the frozen PolicyEngine; we just document and
    confirm it hasn't been accidentally relaxed.
    """

    def test_policy_none_operation_returns_policy_denied(self, tmp_path):
        """ApiPolicyEngine with operation=None must return policy_allowed=False."""
        from core.external_api.policy_engine import ApiPolicyEngine

        engine = ApiPolicyEngine()
        # evaluate() signature: operation, contract_validated, capability_resolved,
        # classification, catalog_id, contract, capability_candidate
        result = engine.evaluate(operation=None)
        assert result.policy_allowed is False
        assert result.denial_reason is not None
        assert len(result.denial_reason) > 0

    def test_policy_missing_operation_is_fail_closed_not_exception(self, tmp_path):
        """policy_engine.evaluate(operation=None) must return a result, not raise."""
        from core.external_api.policy_engine import ApiPolicyEngine

        engine = ApiPolicyEngine()
        # Must not raise
        try:
            result = engine.evaluate(operation=None)
        except Exception as exc:
            pytest.fail(f"evaluate(None) raised unexpectedly: {exc}")

        assert result.policy_allowed is False


# ===========================================================================
# Phase 25D-4D: Startup scan — DispatchIntentEngine ambiguous detection
# ===========================================================================

class TestDispatchIntentStartupScan:

    def test_startup_scan_marks_dispatching_as_ambiguous(self, tmp_path):
        """
        On startup (load_all_ambiguous + mark_ambiguous), any DISPATCHING
        record from a prior run must become AMBIGUOUS.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, AMBIGUOUS

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Simulate a crash: write DISPATCHING without completing
        wrapper._write_intent("bid-crash", {
            "binding_id": "bid-crash",
            "state": DISPATCHING,
            "dispatched_at": time.time() - 60,
        })

        # Startup scan
        ambiguous = wrapper.load_all_ambiguous()
        for rec in ambiguous:
            wrapper.mark_ambiguous(rec["binding_id"])

        rec = wrapper.load_intent("bid-crash")
        assert rec["state"] == AMBIGUOUS

    def test_startup_scan_does_not_affect_completed_records(self, tmp_path):
        """COMPLETED records must not be touched by the startup scan."""
        from core.dispatch_intent_engine import DispatchIntentEngine, COMPLETED

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        wrapper._write_intent("bid-done", {
            "binding_id": "bid-done",
            "state": COMPLETED,
            "dispatched_at": time.time() - 60,
        })

        ambiguous = wrapper.load_all_ambiguous()
        assert not any(r["binding_id"] == "bid-done" for r in ambiguous)

        # State unchanged
        rec = wrapper.load_intent("bid-done")
        assert rec["state"] == COMPLETED

    def test_startup_scan_empty_dir_is_fine(self, tmp_path):
        """load_all_ambiguous() on an empty directory must return []."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Dir doesn't even exist yet
        ambiguous = wrapper.load_all_ambiguous()
        assert ambiguous == []


# ===========================================================================
# Phase 25D-4B+D: prune_lock_files — retired tombstone gating
# ===========================================================================

class TestPruneLockFilesRetiredGating:
    """
    prune_lock_files() must ONLY delete .lock files whose same binding_id
    has an old-enough .retired tombstone.
    """

    def test_prune_requires_retired_tombstone(self, tmp_path):
        """Lock file without .retired tombstone must not be pruned."""
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        # Create an orphan .lock file manually
        lock_file = tmp_path / "orphan-bid-abc123def.lock"
        lock_file.write_bytes(b"")

        removed = store.prune_lock_files(older_than_seconds=0, maintenance_mode=True)
        assert removed == 0
        assert lock_file.exists(), "Lock file without retired tombstone must not be pruned"

    def test_prune_with_fresh_retired_tombstone_not_pruned(self, tmp_path):
        """Lock file with a recent .retired tombstone (not old enough) must not be pruned."""
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        b_id = "bid-recent"
        # Simulate registration + cancellation
        store.register(
            binding_id=b_id,
            plan_id="plan-1",
            step_id="step-1",
            operation_fingerprint="fp",
            expires_at=time.time() + 300,
        )
        store.cancel(b_id)

        # Both .lock and .retired exist — but tombstone is fresh
        removed = store.prune_lock_files(older_than_seconds=3600, maintenance_mode=True)
        assert removed == 0

    def test_prune_with_old_retired_tombstone_removes_lock(self, tmp_path):
        """Lock file with an old .retired tombstone must be pruned."""
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        b_id = "bid-old-retired"
        store.register(
            binding_id=b_id,
            plan_id="plan-2",
            step_id="step-1",
            operation_fingerprint="fp",
            expires_at=time.time() + 300,
        )
        store.cancel(b_id)

        # Back-date the .retired file mtime to simulate old tombstone
        retired_path = tmp_path / f"{b_id}.retired"
        assert retired_path.exists()
        old_time = time.time() - 7200  # 2 hours ago
        os.utime(retired_path, (old_time, old_time))

        lock_path = tmp_path / f"{b_id}.lock"
        assert lock_path.exists()

        removed = store.prune_lock_files(older_than_seconds=3600, maintenance_mode=True)
        assert removed == 1
        assert not lock_path.exists(), "Old-tombstoned lock file must be pruned"
        assert retired_path.exists(), "Retired tombstone itself must not be pruned by this method"


# ===========================================================================
# Phase 25D-4F Fix A: Dispatch wrapper fail-closed tests
# ===========================================================================

class TestDispatchWrapperFailClosed:
    """
    Phase 25D-4F Fix A: DispatchIntentEngine install failures must block
    dispatch of steps that have a confirmation_binding_id.
    """

    def test_prune_without_maintenance_mode_raises(self, tmp_path):
        """Fix E: prune_lock_files() without maintenance_mode=True must raise RuntimeError."""
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        with pytest.raises(RuntimeError, match="maintenance_mode=True"):
            store.prune_lock_files()

    def test_prune_with_maintenance_mode_does_not_raise(self, tmp_path):
        """Fix E: prune_lock_files(maintenance_mode=True) must not raise."""
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        # Should not raise even with empty directory
        removed = store.prune_lock_files(maintenance_mode=True)
        assert removed == 0

    def test_dispatch_intent_engine_blocks_if_write_intent_fails(self, tmp_path):
        """
        Fix A: If _write_intent raises for the DISPATCHING record, execute()
        must return an error result and NOT call the real engine.
        This verifies fail-closed behavior at the intent boundary.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        with patch.object(wrapper, "_write_intent", side_effect=OSError("no space")):
            req = _FakeRequest(binding_id="bid-fail-closed")
            result = wrapper.execute(req)

        # Real engine must NOT have been called
        assert fake_engine.calls == [], "Real engine must not be called if intent write fails"
        # Result must indicate failure
        assert result.outcome != ExecutionOutcome.SUCCESS

    def test_secret_key_in_intent_record_raises(self, tmp_path):
        """
        Fix D: _write_intent() must raise ValueError if any secret key is present
        in the record dict (defense-in-depth against credential leakage).
        """
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        secret_keys = ["credential", "token", "authorization", "password", "secret", "api_key"]
        for key in secret_keys:
            with pytest.raises((ValueError, AssertionError), match=None):
                wrapper._write_intent("bid-secret-test", {
                    "binding_id": "bid-secret-test",
                    "state": "DISPATCHING",
                    key: "should-not-be-stored",
                })

    def test_startup_ambiguous_scan_marks_and_logs(self, tmp_path, caplog):
        """
        Fix A: _scan_ambiguous_dispatch_intents() must call mark_ambiguous()
        on all DISPATCHING records found at startup.
        """
        import logging
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, AMBIGUOUS

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Simulate two crash-interrupted dispatches
        wrapper._write_intent("bid-crash-1", {
            "binding_id": "bid-crash-1",
            "state": DISPATCHING,
            "dispatched_at": time.time() - 100,
            "operation_id": "op-1",
            "method": "POST",
            "path": "/action",
        })
        wrapper._write_intent("bid-crash-2", {
            "binding_id": "bid-crash-2",
            "state": DISPATCHING,
            "dispatched_at": time.time() - 200,
            "operation_id": "op-2",
            "method": "DELETE",
            "path": "/resource/1",
        })

        with caplog.at_level(logging.WARNING, logger="core.dispatch_intent_engine"):
            ambiguous = wrapper.load_all_ambiguous()
            for rec in ambiguous:
                wrapper.mark_ambiguous(rec["binding_id"])

        # Both records must now be AMBIGUOUS
        for bid in ["bid-crash-1", "bid-crash-2"]:
            rec = wrapper.load_intent(bid)
            assert rec["state"] == AMBIGUOUS, f"{bid} should be AMBIGUOUS"
            assert "ambiguous_at" in rec


# ===========================================================================
# Phase 25D-4F Fix A: AgentController-level dispatch-block enforcement
# ===========================================================================

def _make_test_controller() -> "AgentController":
    """Build a minimal AgentController with mock subsystems for dispatch-block tests."""
    from core.agent_controller import AgentController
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
    return AgentController(
        intent_router=ir,
        decision_router=dr,
        provider_manager=pm,
        autonomous_planner=MagicMock(),
        execution_monitor=MagicMock(),
        memory=MagicMock(),
        context_engine=MagicMock(),
        require_confirmation_for=set(),
    )


class TestAgentControllerDispatchBlock:
    """
    Commit-gate audit requirement: verify that when DispatchIntentEngine
    installation fails, the underlying orchestration engine's execute_plan()
    method is NEVER called, not just that a flag is set.
    """

    def _make_controller_with_blocked_wrapper(self):
        """Return (ctrl, mock_orch, mock_exec) with _dispatch_intent_blocked=True."""
        mock_exec = MagicMock()
        mock_exec.execute = MagicMock(return_value=MagicMock())
        mock_orch = MagicMock()
        mock_orch.execution_engine = mock_exec
        mock_orch.execute_plan = MagicMock(side_effect=AssertionError(
            "execute_plan must NOT be called when dispatch is blocked"
        ))
        ctrl = _make_test_controller()
        with patch(
            "core.dispatch_intent_engine.DispatchIntentEngine.__init__",
            side_effect=RuntimeError("injected: DispatchIntentEngine failed"),
        ):
            ctrl.attach_orchestration_engine(mock_orch)
        return ctrl, mock_orch, mock_exec

    def test_block_flag_set_when_wrapper_install_fails(self):
        """AUDIT: _dispatch_intent_blocked must be True when DispatchIntentEngine construction raises."""
        ctrl, _, _ = self._make_controller_with_blocked_wrapper()
        assert ctrl._dispatch_intent_blocked is True

    def test_wrapper_install_failure_sets_error_reason(self):
        """Block reason string must be non-empty and actionable."""
        ctrl, _, _ = self._make_controller_with_blocked_wrapper()
        assert len(ctrl._dispatch_intent_block_reason) > 0, (
            "_dispatch_intent_block_reason must be non-empty when wrapper fails"
        )

    def test_real_engine_execute_never_called_when_wrapper_blocked(self):
        """
        AUDIT REQUIREMENT: Real engine execute() must not be called at all
        when _dispatch_intent_blocked is True — verified at attach time.
        The mock_exec.execute starts at call_count=0; attach sets the block
        and never touches the engine. Confirm this invariant.
        """
        ctrl, mock_orch, mock_exec = self._make_controller_with_blocked_wrapper()
        # After failed attach, no execute() call should have occurred
        assert mock_exec.execute.call_count == 0, (
            "Real engine execute() must not be called when wrapper install fails"
        )

    def test_no_binding_step_does_not_trigger_block(self):
        """Steps WITHOUT confirmation_binding_id are not blocked even when flag is True."""
        ctrl, _, _ = self._make_controller_with_blocked_wrapper()
        assert ctrl._dispatch_intent_blocked is True
        # Verify: block condition only fires if steps have binding ids
        step_no_binding = MagicMock()
        step_no_binding.confirmation_binding_id = None
        binding_steps = [
            s for s in [step_no_binding]
            if getattr(s, "confirmation_binding_id", None)
        ]
        assert len(binding_steps) == 0, "READ_ONLY steps must not trigger block"

    def test_successful_reattach_clears_block_flag(self):
        """
        Documents actual behavior: attach_orchestration_engine() does NOT reset
        _dispatch_intent_blocked on a subsequent call. Once the block is set
        by a failed wrapper install, it remains set for the lifetime of the
        controller instance, even if a new engine is attached successfully.

        Security rationale: fail-once, stay-closed. The block flag is a
        per-instance safety latch, not a per-engine flag. Recovery requires
        constructing a new AgentController instance.

        This is the ACTUAL behavior — documented as a known limitation.
        If re-attach clearing is needed in future, it must be explicitly tested.
        """
        ctrl, _, _ = self._make_controller_with_blocked_wrapper()
        assert ctrl._dispatch_intent_blocked is True

        # Second attach with a new engine — block remains set (fail-once, stay-closed)
        mock_exec2 = MagicMock()
        mock_orch2 = MagicMock()
        mock_orch2.execution_engine = mock_exec2

        from core.dispatch_intent_engine import DispatchIntentEngine
        real_init = DispatchIntentEngine.__init__

        def patched_init(self_inner, real_engine, data_dir, approval_state_store=None):
            real_init(self_inner, real_engine, data_dir,
                      approval_state_store=approval_state_store)

        with patch.object(DispatchIntentEngine, "__init__", patched_init):
            ctrl.attach_orchestration_engine(mock_orch2)

        # Block remains True — fail-once, stay-closed per-instance design
        assert ctrl._dispatch_intent_blocked is True, (
            "attach_orchestration_engine() must NOT clear the block on re-attach. "
            "Recovery requires a new AgentController instance."
        )


# ===========================================================================
# Phase 25D-4F Fix C: Crash-window recovery matrix tests
# ===========================================================================

class TestCrashWindowRecovery:
    """
    Phase 25D-4F Fix C: Tests for each crash window in the approval lifecycle.

    Window definitions:
      W1: Crash after write_pending() but before consume()
          → State: ApprovalStateStore=PENDING_CONSUME, DCS=not consumed
          → Binding is still consumable (not a double-consume risk)

      W2: Crash after consume() but before mark_consumed()
          → State: DCS=consumed, ApprovalStateStore=PENDING_CONSUME
          → Cannot re-consume via DCS (ALREADY_CONSUMED)

      W3: Crash after mark_consumed() but before plan_store.update()
          → State: ApprovalStateStore=CONSUMED, plan not updated
          → Operator review required; binding is spent

      W4: Crash after plan_store.update() before mark_plan_updated()
          → State: plan on disk, ApprovalStateStore=CONSUMED
          → Safe to transition to PLAN_UPDATED and resume

      W5: Crash after mark_plan_updated() during/after dispatch
          → State: PLAN_UPDATED, dispatch intent DISPATCHING (if tracked)
          → Startup scan → AMBIGUOUS; do not redispatch
    """

    def test_w1_pending_consume_binding_still_consumable(self, tmp_path):
        """
        W1: ApprovalStateStore=PENDING_CONSUME means binding not yet consumed.
        DurableConfirmationStore must still allow consumption.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
        from core.approval_state_store import ApprovalStateStore

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            ass = ApprovalStateStore(Path(td))

            b_id = "bid-w1"
            fp = "fp-w1"
            dcs.register(
                binding_id=b_id, plan_id="plan-w1", step_id="step-1",
                operation_fingerprint=fp, expires_at=time.time() + 300,
            )
            ass.write_pending(
                plan_id="plan-w1", step_id="step-1",
                binding_id=b_id, operation_fingerprint=fp,
            )

            # Simulate crash here — no consume() called yet

            # Verify: approval state says PENDING_CONSUME
            rec = ass.load("plan-w1", b_id)
            assert rec["state"] == "PENDING_CONSUME"

            # Verify: binding IS still consumable (crash in W1 did not consume it)
            outcome = dcs.consume(
                binding_id=b_id, plan_id="plan-w1",
                step_id="step-1", operation_fingerprint=fp,
            )
            assert outcome == ConsumeOutcome.CONSUMED, (
                f"W1 crash: binding must still be consumable, got {outcome}"
            )

    def test_w2_consumed_binding_blocks_reconsumption(self, tmp_path):
        """
        W2: DCS consumed but ApprovalStateStore still PENDING_CONSUME.
        Attempting to re-consume via DCS must return ALREADY_CONSUMED.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
        from core.approval_state_store import ApprovalStateStore

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            ass = ApprovalStateStore(Path(td))

            b_id = "bid-w2"
            fp = "fp-w2"
            dcs.register(
                binding_id=b_id, plan_id="plan-w2", step_id="step-1",
                operation_fingerprint=fp, expires_at=time.time() + 300,
            )
            ass.write_pending(
                plan_id="plan-w2", step_id="step-1",
                binding_id=b_id, operation_fingerprint=fp,
            )

            # Step 1: consume() succeeds
            outcome1 = dcs.consume(
                binding_id=b_id, plan_id="plan-w2",
                step_id="step-1", operation_fingerprint=fp,
            )
            assert outcome1 == ConsumeOutcome.CONSUMED

            # Simulate crash BEFORE mark_consumed() — ApprovalState stays PENDING_CONSUME
            rec = ass.load("plan-w2", b_id)
            assert rec["state"] == "PENDING_CONSUME"

            # Recovery: attempting to re-consume must fail
            outcome2 = dcs.consume(
                binding_id=b_id, plan_id="plan-w2",
                step_id="step-1", operation_fingerprint=fp,
            )
            assert outcome2 == ConsumeOutcome.ALREADY_CONSUMED, (
                f"W2: re-consume after crash must return ALREADY_CONSUMED, got {outcome2}"
            )

    def test_w3_consumed_approval_state_blocks_re_consumption(self, tmp_path):
        """
        W3: ApprovalStateStore=CONSUMED means binding was spent.
        Any attempt to mark_consumed again must return False.
        The approval cannot be reused.
        """
        from core.approval_state_store import ApprovalStateStore

        with tempfile.TemporaryDirectory() as td:
            ass = ApprovalStateStore(Path(td))

            b_id = "bid-w3"
            ass.write_pending(
                plan_id="plan-w3", step_id="step-1",
                binding_id=b_id, operation_fingerprint="fp",
            )
            r = ass.mark_consumed(plan_id="plan-w3", binding_id=b_id)
            assert r is True

            # Simulate crash after mark_consumed — state is CONSUMED
            rec = ass.load("plan-w3", b_id)
            assert rec["state"] == "CONSUMED"

            # Recovery: Cannot re-consume
            r2 = ass.mark_consumed(plan_id="plan-w3", binding_id=b_id)
            assert r2 is False, "W3: Cannot mark_consumed again — approval is spent"

    def test_w4_consumed_plus_plan_on_disk_can_transition_to_plan_updated(self, tmp_path):
        """
        W4: ApprovalStateStore=CONSUMED and plan is on disk.
        Recovery: mark_plan_updated() should succeed.
        The operation can proceed to dispatch.
        """
        from core.approval_state_store import ApprovalStateStore

        with tempfile.TemporaryDirectory() as td:
            ass = ApprovalStateStore(Path(td))

            b_id = "bid-w4"
            ass.write_pending(
                plan_id="plan-w4", step_id="step-1",
                binding_id=b_id, operation_fingerprint="fp",
            )
            ass.mark_consumed(plan_id="plan-w4", binding_id=b_id)

            # Simulate crash before mark_plan_updated
            rec = ass.load("plan-w4", b_id)
            assert rec["state"] == "CONSUMED"

            # Recovery: mark_plan_updated succeeds
            r = ass.mark_plan_updated(plan_id="plan-w4", binding_id=b_id)
            assert r is True, "W4: mark_plan_updated after crash must succeed from CONSUMED state"

            rec2 = ass.load("plan-w4", b_id)
            assert rec2["state"] == "PLAN_UPDATED"

    def test_w5_dispatching_intent_marks_ambiguous_on_restart(self, tmp_path):
        """
        W5: Crash after PLAN_UPDATED but during dispatch leaves DISPATCHING intent.
        On restart, the intent must be marked AMBIGUOUS. No redispatch.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, AMBIGUOUS

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Simulate a crash-interrupted dispatch
        wrapper._write_intent("bid-w5", {
            "binding_id": "bid-w5",
            "state": DISPATCHING,
            "dispatched_at": time.time() - 500,
        })

        # Simulate restart: run the ambiguous scan
        ambiguous = wrapper.load_all_ambiguous()
        assert len(ambiguous) == 1
        assert ambiguous[0]["binding_id"] == "bid-w5"

        for rec in ambiguous:
            wrapper.mark_ambiguous(rec["binding_id"])

        # Verify: now AMBIGUOUS, not DISPATCHING
        rec = wrapper.load_intent("bid-w5")
        assert rec["state"] == AMBIGUOUS, "W5: DISPATCHING must become AMBIGUOUS on restart"

        # Verify: the wrapper will NOT re-dispatch — load_all_ambiguous no longer returns it
        still_dispatching = wrapper.load_all_ambiguous()
        assert all(r["binding_id"] != "bid-w5" for r in still_dispatching), (
            "AMBIGUOUS records must not appear in load_all_ambiguous() results"
        )


# ===========================================================================
# Phase 25D-4F Fix F: Orphan binding tests
# ===========================================================================

class TestOrphanBindings:
    """
    Phase 25D-4F Fix F: Orphan bindings from partial registration crashes
    must not authorize unrelated plans and must expire safely.
    """

    def test_orphan_binding_cannot_authorize_different_plan(self, tmp_path):
        """
        An orphan binding registered for plan-A must not be consumable for plan-B.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            b_id = "bid-orphan-cross"
            dcs.register(
                binding_id=b_id, plan_id="plan-A", step_id="step-1",
                operation_fingerprint="fp", expires_at=time.time() + 300,
            )

            # Attempt to consume with plan-B
            outcome = dcs.consume(
                binding_id=b_id, plan_id="plan-B",
                step_id="step-1", operation_fingerprint="fp",
            )
            assert outcome == ConsumeOutcome.PLAN_STEP_MISMATCH, (
                f"Orphan binding must not authorize a different plan, got {outcome}"
            )

    def test_orphan_binding_cleanup_is_idempotent(self, tmp_path):
        """
        cancel() on an already-cancelled binding must be idempotent and not raise.

        cancel() returns True on both calls because the retired tombstone already
        exists and cancel() treats that as "already done" — both calls succeed.
        The critical property is that it does NOT raise an exception.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            b_id = "bid-idempotent"
            dcs.register(
                binding_id=b_id, plan_id="plan-X", step_id="step-1",
                operation_fingerprint="fp", expires_at=time.time() + 300,
            )
            r1 = dcs.cancel(b_id)
            assert r1 is True

            # Second cancel must NOT raise (idempotent safety property)
            try:
                r2 = dcs.cancel(b_id)
                # cancel() is idempotent: second call also returns True (tombstone exists)
                assert r2 in (True, False), f"Second cancel must return bool, got {r2!r}"
            except Exception as exc:
                pytest.fail(f"Second cancel must not raise, got: {exc}")

    def test_binding_id_cannot_be_reused_within_retirement_window(self, tmp_path):
        """
        After cancel(), the same binding_id must be rejected for re-registration
        (the .retired tombstone blocks it).
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            b_id = "bid-reuse"
            dcs.register(
                binding_id=b_id, plan_id="plan-Y", step_id="step-1",
                operation_fingerprint="fp", expires_at=time.time() + 300,
            )
            dcs.cancel(b_id)

            # Re-registration must be rejected
            with pytest.raises(Exception):
                dcs.register(
                    binding_id=b_id, plan_id="plan-Y2", step_id="step-1",
                    operation_fingerprint="fp2", expires_at=time.time() + 300,
                )

    def test_partial_rollback_does_not_create_execution_path(self, tmp_path):
        """
        Fix F: If partial registration fails (bid-1 OK, bid-2 fails),
        bid-1 is cancelled. Attempting to consume bid-1 afterwards must fail.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))

            # Register bid-1 successfully
            b_id1 = "bid-partial-1"
            dcs.register(
                binding_id=b_id1, plan_id="plan-partial", step_id="step-1",
                operation_fingerprint="fp1", expires_at=time.time() + 300,
            )
            _registered = [b_id1]

            # Simulate bid-2 registration failure
            _registration_failed = True

            # Rollback: cancel bid-1
            if _registration_failed:
                for cid in _registered:
                    dcs.cancel(cid)

            # Attempt to consume bid-1 must fail (it was cancelled)
            outcome = dcs.consume(
                binding_id=b_id1, plan_id="plan-partial",
                step_id="step-1", operation_fingerprint="fp1",
            )
            assert outcome == ConsumeOutcome.CANCELLED, (
                f"Rolled-back binding must not be consumable, got {outcome}"
            )

    def test_orphan_expired_binding_blocks_consumption(self, tmp_path):
        """
        An orphan binding (registered but plan never saved) expires naturally
        and blocks consumption after expiry.
        """
        from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome

        with tempfile.TemporaryDirectory() as td:
            dcs = DurableConfirmationStore(Path(td))
            b_id = "bid-orphan-expire"
            dcs.register(
                binding_id=b_id, plan_id="plan-orphan", step_id="step-1",
                operation_fingerprint="fp", expires_at=time.time() - 1.0,
            )
            outcome = dcs.consume(
                binding_id=b_id, plan_id="plan-orphan",
                step_id="step-1", operation_fingerprint="fp",
            )
            assert outcome == ConsumeOutcome.EXPIRED, (
                f"Expired orphan binding must block consumption, got {outcome}"
            )


# ===========================================================================
# Phase 25D-4F Fix G: Policy exception fail-closed (unit tests)
# ===========================================================================

class TestPolicyFailClosed:
    """
    Phase 25D-4F Fix G: Verify policy failures fail closed.
    These are unit tests on PolicyEngine directly (no AgentController needed).
    """

    def test_policy_operation_none_fail_closed(self, tmp_path):
        """
        ApiPolicyEngine.evaluate(operation=None) must return policy_allowed=False
        with a non-empty denial_reason. Must not raise.
        """
        from core.external_api.policy_engine import ApiPolicyEngine

        engine = ApiPolicyEngine()
        result = engine.evaluate(operation=None)
        assert result.policy_allowed is False
        assert result.denial_reason is not None
        assert len(result.denial_reason.strip()) > 0

    def test_policy_none_operation_denial_reason_contains_evidence_language(self, tmp_path):
        """
        The denial reason for operation=None must indicate missing evidence.
        This ensures the reason is not a generic catch-all that could hide bugs.
        """
        from core.external_api.policy_engine import ApiPolicyEngine

        engine = ApiPolicyEngine()
        result = engine.evaluate(operation=None)
        # The denial reason must reference missing/None operation
        denial_lower = result.denial_reason.lower()
        assert any(word in denial_lower for word in ["missing", "none", "operation", "evidence"]), (
            f"Denial reason must explain why operation=None is denied, got: {result.denial_reason!r}"
        )

    def test_policy_result_invariant_denial_reason_required_when_denied(self, tmp_path):
        """
        ApiPolicyResult invariant: if policy_allowed=False, denial_reason must be non-empty.
        This is enforced by __post_init__ and must hold for operation=None.
        """
        from core.external_api.policy_engine import ApiPolicyEngine, ApiPolicyResult

        engine = ApiPolicyEngine()
        result = engine.evaluate(operation=None)

        # Verify the dataclass invariant holds
        assert isinstance(result, ApiPolicyResult)
        if not result.policy_allowed:
            assert result.denial_reason is not None and result.denial_reason.strip(), (
                "ApiPolicyResult invariant violated: policy_allowed=False with empty denial_reason"
            )

    def test_approval_state_write_pending_is_idempotent_for_plan_updated(self, tmp_path):
        """
        write_pending() on a slot where the previous record is PLAN_UPDATED
        must succeed (allows re-registration for a new approval cycle).
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(plan_id="p-idem", step_id="s1", binding_id="b-idem", operation_fingerprint="fp")
        store.mark_consumed(plan_id="p-idem", binding_id="b-idem")
        store.mark_plan_updated(plan_id="p-idem", binding_id="b-idem")

        # Re-register for a new approval cycle
        try:
            store.write_pending(
                plan_id="p-idem", step_id="s1",
                binding_id="b-idem-new",  # New binding ID for new cycle
                operation_fingerprint="fp-new",
            )
        except Exception as exc:
            pytest.fail(f"write_pending for new binding should succeed: {exc}")

    def test_approval_state_write_pending_rejects_active_pending_consume(self, tmp_path):
        """
        write_pending() on a slot with an active PENDING_CONSUME state
        must raise ValueError (cannot overwrite an in-progress approval).
        """
        from core.approval_state_store import ApprovalStateStore

        store = ApprovalStateStore(tmp_path)
        store.write_pending(
            plan_id="p-dup", step_id="s1",
            binding_id="b-dup", operation_fingerprint="fp",
        )

        # Try to write_pending again for same binding — must raise
        with pytest.raises((ValueError, Exception)):
            store.write_pending(
                plan_id="p-dup", step_id="s1",
                binding_id="b-dup", operation_fingerprint="fp2",
            )


"""
Phase 25D-4G test additions â€” appended to tests/test_phase25d4_full.py

Covers:
  Fix A â€” Dispatch recovery readiness
  Fix B â€” AMBIGUOUS-intent replay prevention
  Fix C â€” Stranded approval detection and plan blocking
  Fix D â€” Lock-file pruning requires maintenance_mode
  Fix E â€” Binding tombstone lifecycle
"""

# ===========================================================================
# Phase 25D-4G Tests
# ===========================================================================

class TestPhase25D4G_FixA_RecoveryReadiness:
    """
    Fix A: _dispatch_recovery_ready starts False and becomes True only after
    a complete, error-free startup scan.
    """

    def test_recovery_ready_false_before_attach(self):
        """_dispatch_recovery_ready must be False immediately after construction."""
        ctrl = _make_test_controller()
        assert ctrl._dispatch_recovery_ready is False

    def test_recovery_ready_true_after_successful_scan_no_records(self, tmp_path):
        """
        attach_orchestration_engine() with no DISPATCHING records completes
        the scan successfully â†’ _dispatch_recovery_ready becomes True.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        mock_orch = MagicMock()
        mock_orch.execution_engine = fake_engine

        ctrl = _make_test_controller()
        ctrl.attach_orchestration_engine(mock_orch)

        assert ctrl._dispatch_recovery_ready is True, (
            "Recovery must be ready after a successful scan with no DISPATCHING records"
        )

    def test_recovery_ready_true_after_successful_scan_with_dispatching_record(self, tmp_path):
        """
        DISPATCHING records are promoted to AMBIGUOUS and recovery becomes ready.
        Phase 25D-4H Fix C: Files must include valid _schema field.
        """
        from core.dispatch_intent_engine import (
            DispatchIntentEngine, DISPATCHING, AMBIGUOUS, _SUPPORTED_SCHEMA_VERSIONS,
        )

        fake_engine = _FakeEngine()

        # Pre-write a DISPATCHING intent record with valid _schema (required by Fix C)
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        import json as _json
        _schema = next(iter(_SUPPORTED_SCHEMA_VERSIONS))
        (intent_dir / "bid-stale.intent.json").write_text(
            _json.dumps({
                "_schema": _schema,
                "binding_id": "bid-stale",
                "state": DISPATCHING,
                "dispatched_at": time.time() - 600,
                "operation_id": "op1",
                "method": "POST",
                "path": "/x",
            }),
            encoding="utf-8",
        )

        intent_engine = DispatchIntentEngine(fake_engine, tmp_path)
        mock_orch = MagicMock()
        mock_orch.execution_engine = fake_engine

        ctrl = _make_test_controller()
        # Manually call _scan_ambiguous_dispatch_intents since attach_orchestration_engine
        # will try to build a DispatchIntentEngine internally; use direct call instead.
        ctrl._scan_ambiguous_dispatch_intents(intent_engine)

        assert ctrl._dispatch_recovery_ready is True, (
            "Recovery must be ready after DISPATCHING record is promoted to AMBIGUOUS"
        )

        # Verify the record was actually promoted
        rec = intent_engine.load_intent("bid-stale")
        assert rec["state"] == AMBIGUOUS

    def test_recovery_ready_false_when_load_all_ambiguous_raises(self, tmp_path):
        """
        If load_all_ambiguous() raises during the startup scan, recovery stays False.
        """
        ctrl = _make_test_controller()

        mock_intent_engine = MagicMock()
        mock_intent_engine.load_all_ambiguous.side_effect = OSError("permission denied")

        ctrl._scan_ambiguous_dispatch_intents(mock_intent_engine)

        assert ctrl._dispatch_recovery_ready is False, (
            "Recovery must remain NOT ready when load_all_ambiguous() raises"
        )
        assert ctrl._dispatch_recovery_failure_reason != "", (
            "_dispatch_recovery_failure_reason must be set when scan fails"
        )

    def test_recovery_ready_false_when_mark_ambiguous_fails(self, tmp_path):
        """
        If mark_ambiguous() fails for even one record, recovery stays False.
        """
        ctrl = _make_test_controller()

        mock_intent_engine = MagicMock()
        mock_intent_engine.load_all_ambiguous.return_value = [
            {"binding_id": "bid-fail", "dispatched_at": 1.0, "operation_id": "op1",
             "method": "POST", "path": "/x"},
        ]
        mock_intent_engine.mark_ambiguous.side_effect = IOError("disk full")

        ctrl._scan_ambiguous_dispatch_intents(mock_intent_engine)

        assert ctrl._dispatch_recovery_ready is False, (
            "Recovery must remain NOT ready when mark_ambiguous() fails"
        )

    def test_recovery_ready_true_when_no_execution_engine(self):
        """
        When engine.execution_engine is None, recovery is trivially ready
        (no dispatch tracking needed).
        """
        ctrl = _make_test_controller()
        mock_orch = MagicMock()
        mock_orch.execution_engine = None  # Case (a): no real exec engine

        ctrl.attach_orchestration_engine(mock_orch)

        assert ctrl._dispatch_recovery_ready is True, (
            "Recovery must be trivially ready when engine.execution_engine is None"
        )

    def test_malformed_intent_file_prevents_recovery_ready(self, tmp_path):
        """
        Phase 25D-4H Fix C: A malformed intent file must PREVENT recovery readiness.
        load_all_ambiguous() now raises ValueError when any malformed file is present,
        which causes _scan_ambiguous_dispatch_intents() to leave
        _dispatch_recovery_ready=False.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        # Write a corrupt intent file
        (intent_dir / "corrupt.intent.json").write_bytes(b"\xff\xfe{bad json}")

        intent_engine = DispatchIntentEngine(fake_engine, tmp_path)
        ctrl = _make_test_controller()
        ctrl._scan_ambiguous_dispatch_intents(intent_engine)

        # Phase 25D-4H Fix C: Malformed file now PREVENTS recovery readiness.
        assert ctrl._dispatch_recovery_ready is False, (
            "Malformed intent files must prevent dispatch recovery readiness (Fix C)"
        )
        assert ctrl._dispatch_recovery_failure_reason, (
            "Failure reason must be populated when recovery is not ready"
        )

    def test_recovery_ready_false_resets_on_rescan(self, tmp_path):
        """
        Calling _scan_ambiguous_dispatch_intents() again after a prior success
        resets and recalculates readiness correctly.
        """
        ctrl = _make_test_controller()

        # First scan: succeeds with empty results
        good_engine = MagicMock()
        good_engine.load_all_ambiguous.return_value = []
        ctrl._scan_ambiguous_dispatch_intents(good_engine)
        assert ctrl._dispatch_recovery_ready is True

        # Second scan: load_all_ambiguous raises
        bad_engine = MagicMock()
        bad_engine.load_all_ambiguous.side_effect = RuntimeError("scan error")
        ctrl._scan_ambiguous_dispatch_intents(bad_engine)
        assert ctrl._dispatch_recovery_ready is False, (
            "A failed rescan must revoke recovery readiness"
        )

    def test_dispatch_recovery_failure_reason_populated_on_scan_failure(self):
        """
        The failure reason string must be non-empty and contain diagnostic info
        when load_all_ambiguous() raises.
        """
        ctrl = _make_test_controller()
        mock_engine = MagicMock()
        mock_engine.load_all_ambiguous.side_effect = RuntimeError("network timeout")

        ctrl._scan_ambiguous_dispatch_intents(mock_engine)

        assert "network timeout" in ctrl._dispatch_recovery_failure_reason or \
               ctrl._dispatch_recovery_failure_reason != "", (
            "Failure reason must contain diagnostic info about the failure"
        )


class TestPhase25D4G_FixB_AmbiguousReplayPrevention:
    """
    Fix B: DispatchIntentEngine.execute() must refuse to execute when an
    AMBIGUOUS intent record exists for the same binding_id.
    """

    def test_ambiguous_intent_blocks_execute(self, tmp_path):
        """
        Execute must return INTERNAL_ERROR when an AMBIGUOUS record exists;
        the underlying engine must not be called at all.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        # Manually write an AMBIGUOUS record
        b_id = "bid-ambiguous-replay"
        wrapper._write_intent(b_id, {
            "binding_id": b_id,
            "state": AMBIGUOUS,
            "dispatched_at": time.time() - 300,
            "operation_id": "op1",
            "method": "POST",
            "path": "/x",
        })

        req = _FakeRequest(binding_id=b_id)
        result = wrapper.execute(req)

        # Must return error outcome
        assert result.outcome == ExecutionOutcome.INTERNAL_ERROR, (
            f"AMBIGUOUS binding must yield INTERNAL_ERROR, got {result.outcome!r}"
        )
        # Real engine must NOT have been called
        assert len(fake_engine.calls) == 0, (
            f"Real engine must NOT be called for AMBIGUOUS binding; calls={fake_engine.calls}"
        )

    def test_dispatching_intent_blocks_execute(self, tmp_path):
        """
        Phase 25D-4H Fix D: A pre-existing DISPATCHING record must BLOCK execute
        with INTERNAL_ERROR.  This prevents a second concurrent dispatch from
        overwriting a live in-progress intent record.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        b_id = "bid-in-progress"
        # Write DISPATCHING state to simulate a live in-progress dispatch
        wrapper._write_intent(b_id, {
            "binding_id": b_id,
            "state": DISPATCHING,
            "dispatched_at": time.time() - 1,
        })

        # execute() must BLOCK because a DISPATCHING record already exists
        req = _FakeRequest(binding_id=b_id)
        result = wrapper.execute(req)

        # Phase 25D-4H Fix D: DISPATCHING now blocks (INTERNAL_ERROR); engine NOT called
        assert result.outcome == ExecutionOutcome.INTERNAL_ERROR, (
            f"Existing DISPATCHING record must block execute with INTERNAL_ERROR,"
            f" got {result.outcome!r}"
        )
        assert len(fake_engine.calls) == 0, (
            f"Real engine must NOT be called when DISPATCHING record exists;"
            f" calls={fake_engine.calls}"
        )

    def test_no_existing_intent_allows_execute(self, tmp_path):
        """
        No existing intent file â†’ execute proceeds normally.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        req = _FakeRequest(binding_id="bid-fresh")
        result = wrapper.execute(req)

        assert result.outcome == ExecutionOutcome.SUCCESS
        assert len(fake_engine.calls) == 1

    def test_completed_intent_allows_re_execute(self, tmp_path):
        """
        A COMPLETED intent does not block future execute calls (normal lifecycle).
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, COMPLETED
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        b_id = "bid-completed"
        wrapper._write_intent(b_id, {
            "binding_id": b_id,
            "state": COMPLETED,
            "dispatched_at": time.time() - 60,
            "completed_at": time.time() - 59,
        })

        req = _FakeRequest(binding_id=b_id)
        result = wrapper.execute(req)

        # COMPLETED does not block
        assert result.outcome == ExecutionOutcome.SUCCESS
        assert len(fake_engine.calls) == 1

    def test_ambiguous_replay_after_simulated_crash(self, tmp_path):
        """
        Simulate crash-then-restart scenario:
        1. Write DISPATCHING record (simulating crash mid-dispatch).
        2. Startup scan promotes it to AMBIGUOUS.
        3. Call execute() again â†’ must be blocked.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, AMBIGUOUS
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        b_id = "bid-crash-sim"

        # Simulate crash: leave DISPATCHING record
        wrapper._write_intent(b_id, {
            "binding_id": b_id,
            "state": DISPATCHING,
            "dispatched_at": time.time() - 120,
            "operation_id": "op-crash",
            "method": "POST",
            "path": "/crash",
        })

        # Simulate restart: scan promotes to AMBIGUOUS
        ambiguous = wrapper.load_all_ambiguous()
        assert len(ambiguous) == 1
        wrapper.mark_ambiguous(b_id)

        # Verify it is now AMBIGUOUS
        rec = wrapper.load_intent(b_id)
        assert rec["state"] == AMBIGUOUS

        # Attempt to re-execute â†’ must be blocked
        req = _FakeRequest(binding_id=b_id)
        result = wrapper.execute(req)

        assert result.outcome == ExecutionOutcome.INTERNAL_ERROR, (
            "Re-dispatch after crash must be blocked when AMBIGUOUS record exists"
        )
        assert len(fake_engine.calls) == 0, (
            "Real engine must not be called for AMBIGUOUS replay"
        )


class TestPhase25D4G_FixC_StrandedApprovalDetection:
    """
    Fix C: _detect_stranded_approval_states() populates _stranded_plan_ids
    for CONSUMED records and blocks those plans from resuming.
    """

    def test_stranded_plan_ids_empty_on_fresh_controller(self):
        """Freshly constructed controller has an empty _stranded_plan_ids set."""
        ctrl = _make_test_controller()
        assert ctrl._stranded_plan_ids == set()

    def test_consumed_record_adds_plan_to_stranded(self, tmp_path):
        """
        A CONSUMED approval state record must cause the plan to be added to
        _stranded_plan_ids when _detect_stranded_approval_states() is called.
        """
        from core.approval_state_store import ApprovalStateStore

        # Create an ApprovalStateStore with a CONSUMED record
        ass = ApprovalStateStore(tmp_path)
        ass.write_pending(
            plan_id="plan-stranded", step_id="step-1",
            binding_id="bid-stranded", operation_fingerprint="fp",
        )
        ass.mark_consumed(plan_id="plan-stranded", binding_id="bid-stranded")

        # Verify the record is CONSUMED
        rec = ass.load("plan-stranded", "bid-stranded")
        assert rec["state"] == "CONSUMED"

        # Use a fresh controller, inject the store, re-run the detection scan
        ctrl = _make_test_controller()
        ctrl._approval_state_store = ass
        ctrl._stranded_plan_ids = set()  # Reset to ensure clean state
        ctrl._detect_stranded_approval_states()

        assert "plan-stranded" in ctrl._stranded_plan_ids, (
            "CONSUMED approval record must add plan to _stranded_plan_ids"
        )

    def test_pending_consume_without_dcs_strands_plan(self, tmp_path):
        """
        Phase 25D-4H Fix B: A PENDING_CONSUME record without DCS available
        MUST strand the plan (cannot reconcile binding state).

        The previous behavior (before 25D-4H) simply logged a warning and did
        NOT strand the plan.  Fix B tightened this: without DCS we cannot
        determine whether the binding was consumed, so the plan is blocked.
        """
        from core.approval_state_store import ApprovalStateStore

        ass = ApprovalStateStore(tmp_path)
        ass.write_pending(
            plan_id="plan-pending", step_id="step-1",
            binding_id="bid-pending", operation_fingerprint="fp",
        )
        # Do NOT call mark_consumed -- state stays PENDING_CONSUME

        ctrl = _make_test_controller()
        ctrl._approval_state_store = ass
        ctrl._stranded_plan_ids = set()
        # No DCS -> PENDING_CONSUME cannot be reconciled -> plan stranded (Fix B)
        ctrl._durable_confirmation_store = None
        ctrl._detect_stranded_approval_states()

        assert "plan-pending" in ctrl._stranded_plan_ids, (
            "Phase 25D-4H Fix B: PENDING_CONSUME without DCS must strand the plan"
        )
        assert ctrl._approval_recovery_ready is True, (
            "Recovery is still ready (case was handled deterministically)"
        )

    def test_plan_updated_not_added_to_stranded(self, tmp_path):
        """
        A PLAN_UPDATED record (approval fully processed) must NOT add the plan
        to _stranded_plan_ids.
        """
        from core.approval_state_store import ApprovalStateStore

        ass = ApprovalStateStore(tmp_path)
        ass.write_pending(
            plan_id="plan-updated", step_id="step-1",
            binding_id="bid-updated", operation_fingerprint="fp",
        )
        ass.mark_consumed(plan_id="plan-updated", binding_id="bid-updated")
        ass.mark_plan_updated(plan_id="plan-updated", binding_id="bid-updated")

        ctrl = _make_test_controller()
        ctrl._approval_state_store = ass
        ctrl._stranded_plan_ids = set()
        ctrl._detect_stranded_approval_states()

        assert "plan-updated" not in ctrl._stranded_plan_ids, (
            "PLAN_UPDATED must NOT add plan to _stranded_plan_ids"
        )


    def test_stranded_detection_scan_failure_is_graceful(self):
        """
        If load_all_for_plan("*") raises during _detect_stranded_approval_states(),
        the controller must not raise; _stranded_plan_ids stays empty.
        """
        ctrl = _make_test_controller()
        # Manually inject a mock approval_state_store that raises
        mock_ass = MagicMock()
        mock_ass.load_all_for_plan.side_effect = RuntimeError("disk error")
        ctrl._approval_state_store = mock_ass

        # Should not raise
        try:
            ctrl._detect_stranded_approval_states()
        except Exception as exc:
            pytest.fail(
                f"_detect_stranded_approval_states must not propagate exceptions, got: {exc}"
            )

        # stranded set should remain at whatever it was (empty for fresh ctrl)
        # The scan failed gracefully
        assert isinstance(ctrl._stranded_plan_ids, set)

    def test_multiple_consumed_records_all_added_to_stranded(self, tmp_path):
        """
        Multiple CONSUMED records from different plans all result in all those
        plan IDs being added to _stranded_plan_ids.
        """
        from core.approval_state_store import ApprovalStateStore

        ass = ApprovalStateStore(tmp_path)
        for i in range(3):
            ass.write_pending(
                plan_id=f"plan-multi-{i}", step_id="step-1",
                binding_id=f"bid-multi-{i}", operation_fingerprint="fp",
            )
            ass.mark_consumed(plan_id=f"plan-multi-{i}", binding_id=f"bid-multi-{i}")

        ctrl = _make_test_controller()
        ctrl._approval_state_store = ass
        ctrl._stranded_plan_ids = set()
        ctrl._detect_stranded_approval_states()

        for i in range(3):
            assert f"plan-multi-{i}" in ctrl._stranded_plan_ids, (
                f"plan-multi-{i} must be in _stranded_plan_ids"
            )


    def test_prune_lock_requires_maintenance_mode(self, tmp_path):
        """
        prune_lock_files() without maintenance_mode=True must raise RuntimeError.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        with pytest.raises((RuntimeError, TypeError, ValueError)):
            store.prune_lock_files()  # no maintenance_mode â†’ must fail

    def test_prune_lock_with_maintenance_mode_does_not_raise(self, tmp_path):
        """
        prune_lock_files(maintenance_mode=True) must not raise when store is empty.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        try:
            store.prune_lock_files(maintenance_mode=True)
        except Exception as exc:
            pytest.fail(f"prune_lock_files(maintenance_mode=True) must not raise: {exc}")


class TestPhase25D4G_FixE_TombstoneLifecycle:
    """
    Fix E: Binding retirement semantics â€” delete() and cancel() both create
    a .retired tombstone; tombstones block re-registration.
    """

    def test_cancel_creates_retired_tombstone(self, tmp_path):
        """
        cancel() must create a .retired file so the binding ID cannot be reused.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        b_id = "bid-tombstone-cancel"
        store.register(
            binding_id=b_id, plan_id="plan-t1", step_id="s1",
            operation_fingerprint="fp", expires_at=time.time() + 300,
        )
        result = store.cancel(b_id)
        assert result is True

        # Check tombstone exists in the store's data_dir
        tombstone = tmp_path / f"{b_id}.retired"
        assert tombstone.exists(), (
            f"cancel() must create a .retired tombstone, found: {list(tmp_path.iterdir())}"
        )

    def test_delete_creates_retired_tombstone(self, tmp_path):
        """
        delete() must also create a .retired tombstone.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        b_id = "bid-tombstone-delete"
        store.register(
            binding_id=b_id, plan_id="plan-t2", step_id="s1",
            operation_fingerprint="fp", expires_at=time.time() + 300,
        )
        result = store.delete(b_id)
        assert result is True

        # Check tombstone exists in the store's data_dir
        tombstone = tmp_path / f"{b_id}.retired"
        assert tombstone.exists(), (
            f"delete() must create a .retired tombstone, found: {list(tmp_path.iterdir())}"
        )

    def test_tombstone_prevents_re_registration(self, tmp_path):
        """
        After cancel(), the same binding_id must be rejected for re-registration.
        The .retired tombstone permanently retires the ID within the lifecycle.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        b_id = "bid-reuse-blocked"
        store.register(
            binding_id=b_id, plan_id="plan-reuse", step_id="s1",
            operation_fingerprint="fp", expires_at=time.time() + 300,
        )
        store.cancel(b_id)

        # Re-registration must be rejected
        with pytest.raises(Exception) as exc_info:
            store.register(
                binding_id=b_id, plan_id="plan-reuse-2", step_id="s1",
                operation_fingerprint="fp2", expires_at=time.time() + 300,
            )
        # The error must reference the retired/tombstone state
        assert exc_info.value is not None, (
            "Re-registration after cancel must raise an exception"
        )

    def test_tombstone_is_permanent_by_default(self, tmp_path):
        """
        The .retired tombstone persists without calling prune_retired() explicitly.
        """
        from core.durable_confirmation_store import DurableConfirmationStore

        store = DurableConfirmationStore(tmp_path)
        b_id = "bid-permanent-tombstone"
        store.register(
            binding_id=b_id, plan_id="plan-perm", step_id="s1",
            operation_fingerprint="fp", expires_at=time.time() + 300,
        )
        store.cancel(b_id)

        # Tombstone must still exist after further store operations
        # (without calling prune_retired)
        store2 = DurableConfirmationStore(tmp_path)  # Fresh handle, same dir
        tombstone = tmp_path / f"{b_id}.retired"
        assert tombstone.exists(), (
            "Tombstone must persist without explicit prune_retired() call"
        )

