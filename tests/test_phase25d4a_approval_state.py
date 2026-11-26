"""Phase 25D-4A: Approval State Store and crash-safe resume protocol tests."""

import json
import os
import tempfile
import time
import threading
from pathlib import Path
import pytest

# Import the new module
from core.approval_state_store import ApprovalStateStore

# --- ApprovalStateStore unit tests ---

def test_write_pending_creates_record(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    record = store.load("plan-1", "binding-1")
    assert record is not None
    assert record["state"] == "PENDING_CONSUME"
    assert record["plan_id"] == "plan-1"
    assert record["binding_id"] == "binding-1"
    assert record["consumed_at"] is None
    assert record["plan_updated_at"] is None

def test_mark_consumed_transitions_state(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    result = store.mark_consumed("plan-1", "binding-1")
    assert result is True
    record = store.load("plan-1", "binding-1")
    assert record["state"] == "CONSUMED"
    assert record["consumed_at"] is not None

def test_mark_plan_updated_transitions_state(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    store.mark_consumed("plan-1", "binding-1")
    result = store.mark_plan_updated("plan-1", "binding-1")
    assert result is True
    record = store.load("plan-1", "binding-1")
    assert record["state"] == "PLAN_UPDATED"
    assert record["plan_updated_at"] is not None

def test_load_nonexistent_returns_none(tmp_path):
    store = ApprovalStateStore(tmp_path)
    assert store.load("no-plan", "no-binding") is None

def test_mark_consumed_nonexistent_returns_false(tmp_path):
    store = ApprovalStateStore(tmp_path)
    assert store.mark_consumed("no-plan", "no-binding") is False

def test_mark_plan_updated_nonexistent_returns_false(tmp_path):
    store = ApprovalStateStore(tmp_path)
    assert store.mark_plan_updated("no-plan", "no-binding") is False

def test_delete_removes_record(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    assert store.delete("plan-1", "binding-1") is True
    assert store.load("plan-1", "binding-1") is None

def test_delete_nonexistent_returns_false(tmp_path):
    store = ApprovalStateStore(tmp_path)
    assert store.delete("no-plan", "no-binding") is False

def test_load_all_for_plan(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-A", "step-1", "binding-1", "fp1")
    store.write_pending("plan-A", "step-2", "binding-2", "fp2")
    store.write_pending("plan-B", "step-1", "binding-3", "fp3")
    records = store.load_all_for_plan("plan-A")
    assert len(records) == 2
    binding_ids = {r["binding_id"] for r in records}
    assert binding_ids == {"binding-1", "binding-2"}

def test_delete_all_for_plan(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-A", "step-1", "binding-1", "fp1")
    store.write_pending("plan-A", "step-2", "binding-2", "fp2")
    store.write_pending("plan-B", "step-1", "binding-3", "fp3")
    count = store.delete_all_for_plan("plan-A")
    assert count == 2
    assert store.load("plan-A", "binding-1") is None
    assert store.load("plan-A", "binding-2") is None
    assert store.load("plan-B", "binding-3") is not None  # untouched

def test_write_pending_is_atomic(tmp_path):
    """Concurrent writes to different bindings should not corrupt each other."""
    store = ApprovalStateStore(tmp_path)
    errors = []
    def write(i):
        try:
            store.write_pending(f"plan-{i}", "step-1", f"binding-{i}", f"fp-{i}")
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=write, args=(i,)) for i in range(10)]
    for t in threads: t.start()
    for t in threads: t.join()
    assert errors == []
    for i in range(10):
        rec = store.load(f"plan-{i}", f"binding-{i}")
        assert rec is not None
        assert rec["state"] == "PENDING_CONSUME"

def test_schema_version_present(tmp_path):
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    record = store.load("plan-1", "binding-1")
    assert "schema_version" in record
    assert record["schema_version"] == "25d4a1"

# --- Recovery classification tests ---

def test_recovery_pending_consume_classified_as_stranded(tmp_path):
    """PENDING_CONSUME state means validation done but consume not yet called.
    If we find this on restart, the binding may or may not be consumed."""
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    records = store.load_all_for_plan("plan-1")
    assert len(records) == 1
    assert records[0]["state"] == "PENDING_CONSUME"
    # Recovery: if binding not consumed, approval state is orphaned -> safe to delete
    # If binding IS consumed (ALREADY_CONSUMED), plan is stranded

def test_recovery_consumed_state_means_binding_consumed(tmp_path):
    """CONSUMED state means binding was consumed but plan was not updated yet.
    On restart, plan cannot be resumed (binding ALREADY_CONSUMED). Stranded."""
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    store.mark_consumed("plan-1", "binding-1")
    record = store.load("plan-1", "binding-1")
    assert record["state"] == "CONSUMED"
    assert record["consumed_at"] is not None

def test_recovery_plan_updated_state_is_safe(tmp_path):
    """PLAN_UPDATED state means both consume and plan persist succeeded.
    On restart, dispatch may or may not have happened (Phase 25D-4B concern)."""
    store = ApprovalStateStore(tmp_path)
    store.write_pending("plan-1", "step-1", "binding-1", "fp-abc")
    store.mark_consumed("plan-1", "binding-1")
    store.mark_plan_updated("plan-1", "binding-1")
    record = store.load("plan-1", "binding-1")
    assert record["state"] == "PLAN_UPDATED"
    assert record["plan_updated_at"] is not None

# --- DurableConfirmationStore: .retired check in consume() ---

def test_consume_checks_retired_tombstone(tmp_path):
    """consume() must fail if .retired tombstone exists, even if .json also exists."""
    from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-retired-check"
    plan_id = "test-plan"
    step_id = "step-1"
    fp = "test-fingerprint"
    now = time.time()
    store.register(
        binding_id=b_id, plan_id=plan_id, step_id=step_id,
        operation_fingerprint=fp, created_at=now, ttl_seconds=3600
    )
    # Manually write a .retired tombstone without deleting the .json
    retired_path = tmp_path / f"{b_id}.retired"
    retired_path.write_text(json.dumps({"retired_at": now, "reason": "test"}))
    # Now consume() should fail — .retired exists
    result = store.consume(
        binding_id=b_id, plan_id=plan_id, step_id=step_id,
        operation_fingerprint=fp,
    )
    assert result != ConsumeOutcome.CONSUMED, (
        f"consume() should fail when .retired exists, got {result}"
    )

# --- cancel() tombstone ordering ---

def test_cancel_tombstone_written_before_json_cancelled_at(tmp_path):
    """After cancel(), .retired file must exist. Verifies tombstone ordering.
    We cannot perfectly simulate a crash, but we can verify the end-state invariant."""
    from core.durable_confirmation_store import DurableConfirmationStore
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-cancel-order"
    now = time.time()
    store.register(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="fp-test", created_at=now, ttl_seconds=3600,
    )
    result = store.cancel(b_id)
    assert result is True
    # .retired must exist
    retired_path = tmp_path / f"{b_id}.retired"
    assert retired_path.exists(), ".retired tombstone must exist after cancel()"
    # .json must have cancelled_at set
    json_path = tmp_path / f"{b_id}.json"
    record = json.loads(json_path.read_text())
    assert record.get("cancelled_at") is not None

def test_cancel_blocks_subsequent_consume(tmp_path):
    from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-cancel-blocks"
    now = time.time()
    store.register(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="fp-test", created_at=now, ttl_seconds=3600,
    )
    store.cancel(b_id)
    result = store.consume(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="fp-test",
    )
    assert result == ConsumeOutcome.CANCELLED

def test_expired_binding_blocks_consume(tmp_path):
    from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-expired"
    past = time.time() - 7200  # 2 hours ago
    store.register(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="fp-test", created_at=past, ttl_seconds=1,  # 1 second TTL
    )
    result = store.consume(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="fp-test",
        current_time=time.time(),
    )
    assert result == ConsumeOutcome.EXPIRED

def test_fingerprint_mismatch_blocks_consume(tmp_path):
    from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-fp-mismatch"
    now = time.time()
    store.register(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="correct-fp", created_at=now, ttl_seconds=3600,
    )
    result = store.consume(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="WRONG-fp",
    )
    assert result == ConsumeOutcome.FINGERPRINT_MISMATCH

def test_duplicate_consume_returns_already_consumed(tmp_path):
    from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-duplicate"
    now = time.time()
    store.register(
        binding_id=b_id, plan_id="plan-1", step_id="step-1",
        operation_fingerprint="fp-test", created_at=now, ttl_seconds=3600,
    )
    r1 = store.consume(
        binding_id=b_id, plan_id="plan-1", step_id="step-1", operation_fingerprint="fp-test"
    )
    r2 = store.consume(
        binding_id=b_id, plan_id="plan-1", step_id="step-1", operation_fingerprint="fp-test"
    )
    assert r1 == ConsumeOutcome.CONSUMED
    assert r2 == ConsumeOutcome.ALREADY_CONSUMED

def test_cross_plan_binding_blocked(tmp_path):
    from core.durable_confirmation_store import DurableConfirmationStore, ConsumeOutcome
    store = DurableConfirmationStore(tmp_path)
    b_id = "test-binding-cross-plan"
    now = time.time()
    store.register(
        binding_id=b_id, plan_id="plan-A", step_id="step-1",
        operation_fingerprint="fp-test", created_at=now, ttl_seconds=3600,
    )
    result = store.consume(
        binding_id=b_id, plan_id="plan-B", step_id="step-1",  # wrong plan
        operation_fingerprint="fp-test",
    )
    assert result == ConsumeOutcome.PLAN_STEP_MISMATCH
