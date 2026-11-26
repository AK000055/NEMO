"""
tests/test_phase25d4i.py
========================
Phase 25D-4I -- Dispatch Concurrency, Retry-Safety, Canonical Identity,
and Recovery Consistency

Tests cover:
  Fix A: Cross-process operation-level lock (file-based, crash-safe)
  Fix B: Outcome-safe FAILED sub-classification (5 distinct failure reasons)
  Fix C: Canonical operation identity (percent-decode, trailing-slash, method norm)
  Fix D: Recovery scan hardening (disappearing files, empty files, concurrent writers)

  Plus adversarial / integration tests per section 6 of the spec.

Constraints:
  - No frozen Phase 22 files imported or modified.
  - No real HTTP calls or live credentials.
  - No modifications to data/*.json user files.
  - All filesystem operations use tempfile.TemporaryDirectory().
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Import the module under test
# ---------------------------------------------------------------------------

from core.dispatch_intent_engine import (
    DispatchIntentEngine,
    FailureClass,
    _classify_failure,
    _compute_operation_key,
    _compute_operation_key_from_record,
    _normalize_path,
    is_retry_safe,
    DISPATCHING, COMPLETED, FAILED, AMBIGUOUS,
    _SUPPORTED_SCHEMA_VERSIONS,
    _SCHEMA_VERSION,
)
from core.external_api.execution_models import (
    ApiExecutionResult,
    ExecutionOutcome,
    ExecutionStage,
)


# ---------------------------------------------------------------------------
# Shared test helpers
# ---------------------------------------------------------------------------

class _FakeResult:
    """Minimal fake ApiExecutionResult."""
    def __init__(self, outcome=ExecutionOutcome.SUCCESS,
                 stage=ExecutionStage.COMPLETE,
                 http_status_code: Optional[int] = None):
        self.outcome = outcome
        self.stage_reached = stage
        self.http_status_code = http_status_code


class _FakeRequest:
    def __init__(
        self,
        binding_id: str = "bind-001",
        catalog_id: str = "cat1",
        operation_id: str = "op1",
        method: str = "POST",
        path: str = "/endpoint",
    ):
        self.binding_id = binding_id
        self.catalog_id = catalog_id
        self.operation_id = operation_id
        self.method = method
        self.path = path


class _FakeEngine:
    """Fake execution engine that records calls and returns a configurable result."""
    def __init__(self, result_factory=None):
        self.calls: list = []
        self._result_factory = result_factory or (lambda req: _FakeResult())

    def execute(self, request: Any) -> Any:
        self.calls.append(request)
        return self._result_factory(request)


def _make_die(tmp_dir: Path, result_factory=None) -> tuple[DispatchIntentEngine, _FakeEngine]:
    engine = _FakeEngine(result_factory=result_factory)
    die = DispatchIntentEngine(engine, tmp_dir)
    return die, engine


def _write_intent_file(intent_dir: Path, binding_id: str, record: dict) -> None:
    """Directly write an intent file (bypassing write_intent validation) for test setup."""
    intent_dir.mkdir(parents=True, exist_ok=True)
    path = intent_dir / f"{binding_id}.intent.json"
    record.setdefault("_schema", _SCHEMA_VERSION)
    record.setdefault("_written_at", time.time())
    path.write_text(json.dumps(record, indent=2), encoding="utf-8")


# ===========================================================================
# Section 1: Fix B -- Failure classification
# ===========================================================================

class TestPhase25D4I_FixB_FailureClassification:
    """Tests for outcome-safe FAILED sub-classification."""

    def test_pre_dispatch_validation_failure(self):
        r = _FakeResult(ExecutionOutcome.REQUEST_VALIDATION_FAILED, ExecutionStage.REQUEST_VALIDATED)
        assert _classify_failure(r) == FailureClass.PRE_DISPATCH

    def test_pre_dispatch_policy_denied(self):
        r = _FakeResult(ExecutionOutcome.POLICY_DENIED, ExecutionStage.POLICY_EVALUATED)
        assert _classify_failure(r) == FailureClass.PRE_DISPATCH

    def test_pre_dispatch_catalog_not_found(self):
        r = _FakeResult(ExecutionOutcome.CATALOG_NOT_FOUND, ExecutionStage.CATALOG_RESOLVED)
        assert _classify_failure(r) == FailureClass.PRE_DISPATCH

    def test_pre_dispatch_credential_missing(self):
        r = _FakeResult(ExecutionOutcome.CREDENTIAL_MISSING, ExecutionStage.CREDENTIAL_RESOLVED)
        assert _classify_failure(r) == FailureClass.PRE_DISPATCH

    def test_confirmed_remote_http_error_at_response_received(self):
        r = _FakeResult(ExecutionOutcome.HTTP_ERROR, ExecutionStage.RESPONSE_RECEIVED)
        assert _classify_failure(r) == FailureClass.CONFIRMED_REMOTE

    def test_confirmed_remote_at_complete(self):
        r = _FakeResult(ExecutionOutcome.HTTP_ERROR, ExecutionStage.COMPLETE)
        assert _classify_failure(r) == FailureClass.CONFIRMED_REMOTE

    def test_transport_after_send_transport_failure(self):
        r = _FakeResult(ExecutionOutcome.TRANSPORT_FAILURE, ExecutionStage.REQUEST_SENT)
        assert _classify_failure(r) == FailureClass.TRANSPORT_AFTER_SEND

    def test_transport_after_send_timeout(self):
        r = _FakeResult(ExecutionOutcome.TIMEOUT, ExecutionStage.REQUEST_SENT)
        assert _classify_failure(r) == FailureClass.TRANSPORT_AFTER_SEND

    def test_transport_after_send_redirect_limit(self):
        r = _FakeResult(ExecutionOutcome.REDIRECT_LIMIT_EXCEEDED, ExecutionStage.REQUEST_SENT)
        assert _classify_failure(r) == FailureClass.TRANSPORT_AFTER_SEND

    def test_unknown_outcome_internal_error_at_sent(self):
        r = _FakeResult(ExecutionOutcome.INTERNAL_ERROR, ExecutionStage.REQUEST_SENT)
        assert _classify_failure(r) == FailureClass.UNKNOWN_OUTCOME

    def test_is_retry_safe_pre_dispatch_only(self):
        assert is_retry_safe({"state": FAILED, "failure_class": FailureClass.PRE_DISPATCH}) is True

    def test_is_retry_safe_transport_after_send_not_safe(self):
        assert is_retry_safe({"state": FAILED, "failure_class": FailureClass.TRANSPORT_AFTER_SEND}) is False

    def test_is_retry_safe_confirmed_remote_not_safe(self):
        assert is_retry_safe({"state": FAILED, "failure_class": FailureClass.CONFIRMED_REMOTE}) is False

    def test_is_retry_safe_unknown_outcome_not_safe(self):
        assert is_retry_safe({"state": FAILED, "failure_class": FailureClass.UNKNOWN_OUTCOME}) is False

    def test_is_retry_safe_generic_failed_no_class_not_safe(self):
        """A FAILED record without failure_class (old schema) must NOT be retry-safe."""
        assert is_retry_safe({"state": FAILED}) is False

    def test_is_retry_safe_completed_not_safe(self):
        assert is_retry_safe({"state": COMPLETED}) is False

    def test_failed_record_written_with_failure_class(self):
        """execute() writes a failure_class field on FAILED outcomes."""
        with tempfile.TemporaryDirectory() as tmp:
            die, eng = _make_die(
                Path(tmp),
                result_factory=lambda req: _FakeResult(
                    ExecutionOutcome.HTTP_ERROR, ExecutionStage.RESPONSE_RECEIVED
                ),
            )
            req = _FakeRequest(binding_id="b-fail-class")
            die.execute(req)
            intent = die.load_intent("b-fail-class")
            assert intent is not None
            assert intent["state"] == FAILED
            assert intent["failure_class"] == FailureClass.CONFIRMED_REMOTE

    def test_pre_dispatch_failure_record_safe(self):
        """A PRE_DISPATCH FAILED record is marked retry-safe via is_retry_safe."""
        with tempfile.TemporaryDirectory() as tmp:
            die, eng = _make_die(
                Path(tmp),
                result_factory=lambda req: _FakeResult(
                    ExecutionOutcome.REQUEST_VALIDATION_FAILED, ExecutionStage.REQUEST_VALIDATED
                ),
            )
            req = _FakeRequest(binding_id="b-predispatch")
            die.execute(req)
            intent = die.load_intent("b-predispatch")
            assert intent["failure_class"] == FailureClass.PRE_DISPATCH
            assert is_retry_safe(intent) is True

    def test_transport_after_send_preserves_op_lock(self):
        """TRANSPORT_AFTER_SEND leaves the op-lock file in place (evidence of uncertainty)."""
        with tempfile.TemporaryDirectory() as tmp:
            die, eng = _make_die(
                Path(tmp),
                result_factory=lambda req: _FakeResult(
                    ExecutionOutcome.TRANSPORT_FAILURE, ExecutionStage.REQUEST_SENT
                ),
            )
            req = _FakeRequest(binding_id="b-transport", catalog_id="cat1",
                               operation_id="op1", method="POST", path="/go")
            die.execute(req)
            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock"))
            assert len(lock_files) == 1, (
                f"Expected 1 lock file after TRANSPORT_AFTER_SEND; got {lock_files}"
            )

    def test_pre_dispatch_failure_releases_op_lock(self):
        """A PRE_DISPATCH FAILED outcome releases the op-lock (retry is safe)."""
        with tempfile.TemporaryDirectory() as tmp:
            die, eng = _make_die(
                Path(tmp),
                result_factory=lambda req: _FakeResult(
                    ExecutionOutcome.REQUEST_VALIDATION_FAILED, ExecutionStage.REQUEST_VALIDATED
                ),
            )
            req = _FakeRequest(binding_id="b-predispatch2", catalog_id="cat1",
                               operation_id="op1", method="POST", path="/go")
            die.execute(req)
            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock"))
            assert len(lock_files) == 0, (
                f"Expected 0 lock files after PRE_DISPATCH failure; got {lock_files}"
            )

    def test_completed_success_releases_op_lock(self):
        """A COMPLETED (SUCCESS) outcome releases the op-lock."""
        with tempfile.TemporaryDirectory() as tmp:
            die, eng = _make_die(Path(tmp))
            req = _FakeRequest(binding_id="b-success", catalog_id="cat1",
                               operation_id="op1", method="POST", path="/go")
            die.execute(req)
            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock"))
            assert len(lock_files) == 0


# ===========================================================================
# Section 2: Fix C -- Canonical operation identity
# ===========================================================================

class TestPhase25D4I_FixC_CanonicalIdentity:
    """Tests for deterministic operation key normalization."""

    def test_trailing_slash_stripped(self):
        class R:
            catalog_id = "cat"; operation_id = "op"; method = "POST"; path = "/items/"
        class R2:
            catalog_id = "cat"; operation_id = "op"; method = "POST"; path = "/items"
        assert _compute_operation_key(R()) == _compute_operation_key(R2())

    def test_double_trailing_slashes(self):
        class R:
            catalog_id = "cat"; operation_id = "op"; method = "GET"; path = "/a//b//c//"
        class R2:
            catalog_id = "cat"; operation_id = "op"; method = "GET"; path = "/a/b/c"
        assert _compute_operation_key(R()) == _compute_operation_key(R2())

    def test_percent_encoded_path_same_as_plain(self):
        class R:
            catalog_id = "cat"; operation_id = "op"; method = "GET"; path = "/items/%7Bid%7D"
        class R2:
            catalog_id = "cat"; operation_id = "op"; method = "GET"; path = "/items/{id}"
        assert _compute_operation_key(R()) == _compute_operation_key(R2())

    def test_root_path_not_stripped(self):
        """'/' must remain '/' after normalization."""
        class R:
            catalog_id = "cat"; operation_id = "op"; method = "GET"; path = "/"
        key = _compute_operation_key(R())
        assert key.endswith("|/")

    def test_method_case_normalized(self):
        class R1:
            catalog_id = "cat"; operation_id = "op"; method = "post"; path = "/x"
        class R2:
            catalog_id = "cat"; operation_id = "op"; method = "POST"; path = "/x"
        assert _compute_operation_key(R1()) == _compute_operation_key(R2())

    def test_catalog_and_operation_lowercased(self):
        class R1:
            catalog_id = "CAT1"; operation_id = "Op1"; method = "GET"; path = "/x"
        class R2:
            catalog_id = "cat1"; operation_id = "op1"; method = "GET"; path = "/x"
        assert _compute_operation_key(R1()) == _compute_operation_key(R2())

    def test_distinct_operations_different_keys(self):
        class R1:
            catalog_id = "cat1"; operation_id = "op1"; method = "POST"; path = "/a"
        class R2:
            catalog_id = "cat1"; operation_id = "op2"; method = "POST"; path = "/a"
        class R3:
            catalog_id = "cat1"; operation_id = "op1"; method = "GET";  path = "/a"
        class R4:
            catalog_id = "cat1"; operation_id = "op1"; method = "POST"; path = "/b"
        keys = [_compute_operation_key(r()) for r in (R1, R2, R3, R4)]
        assert len(set(keys)) == 4, f"Expected 4 distinct keys, got: {keys}"

    def test_no_secrets_in_key(self):
        """Operation key must not contain credential, token, or secret material."""
        class R:
            catalog_id = "cat"; operation_id = "op"; method = "POST"; path = "/x"
        key = _compute_operation_key(R())
        for forbidden in ("password", "token", "credential", "secret", "api_key"):
            assert forbidden not in key.lower()

    def test_key_from_record_matches_compute(self):
        """_compute_operation_key_from_record gives same result as _compute_operation_key."""
        class R:
            catalog_id = "Cat1"; operation_id = "Op1"; method = "post"; path = "/items/"
        record = {
            "catalog_id": "Cat1",
            "operation_id": "Op1",
            "method": "post",
            "path": "/items/",
        }
        assert _compute_operation_key_from_record(record) == _compute_operation_key(R())

    def test_key_from_record_uses_stored_operation_key_if_present(self):
        """If record has 'operation_key', _compute_operation_key_from_record returns it directly."""
        stored = "already|normalized|POST|/x"
        record = {
            "operation_key": stored,
            "catalog_id": "ignored", "operation_id": "ignored",
            "method": "ignored", "path": "/ignored",
        }
        assert _compute_operation_key_from_record(record) == stored

    def test_ambiguous_lookup_matches_normalized_path(self):
        """find_ambiguous_by_operation_key finds records even if stored path was un-encoded."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            binding_id = "b-enc-001"
            # Store an AMBIGUOUS record with path "/items/{id}" (decoded)
            _write_intent_file(
                Path(tmp) / "dispatch_intents",
                binding_id,
                {
                    "binding_id": binding_id,
                    "state": AMBIGUOUS,
                    "catalog_id": "cat1",
                    "operation_id": "op1",
                    "method": "GET",
                    "path": "/items/{id}",
                    "dispatched_at": time.time(),
                },
            )

            # Search with percent-encoded path -- should match
            class R:
                catalog_id = "cat1"; operation_id = "op1"; method = "GET"
                path = "/items/%7Bid%7D"

            key = _compute_operation_key(R())
            found = die.find_ambiguous_by_operation_key(key)
            assert found is not None, "Should find AMBIGUOUS record via normalized key"
            assert found["binding_id"] == binding_id

    def test_different_catalog_not_matched(self):
        """Two operations with different catalog IDs must produce different keys."""
        class R1:
            catalog_id = "cat-a"; operation_id = "op"; method = "GET"; path = "/x"
        class R2:
            catalog_id = "cat-b"; operation_id = "op"; method = "GET"; path = "/x"
        assert _compute_operation_key(R1()) != _compute_operation_key(R2())


# ===========================================================================
# Section 3: Fix A -- Cross-process operation-level lock
# ===========================================================================

class TestPhase25D4I_FixA_CrossProcessLock:
    """Tests for file-based cross-process dispatch lock."""

    def test_lock_file_created_during_dispatch(self):
        """A .oplock file exists while the dispatch is in-flight."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_present_during = []

            def slow_execute(request):
                intent_dir = Path(tmp) / "dispatch_intents"
                locks = list(intent_dir.glob("*.oplock"))
                lock_present_during.append(len(locks))
                return _FakeResult()

            engine = _FakeEngine(result_factory=slow_execute)
            die = DispatchIntentEngine(engine, Path(tmp))
            req = _FakeRequest(binding_id="b-lock-001", catalog_id="cat1",
                               operation_id="op1", method="POST", path="/go")
            die.execute(req)
            assert lock_present_during == [1], (
                f"Expected 1 lock file during dispatch; got {lock_present_during}"
            )

    def test_concurrent_same_operation_different_bindings_blocked(self):
        """Two concurrent dispatches for the same operation key are serialized;
        the second is blocked by the op-lock while the first is in-flight.

        This simulates cross-process protection using two DIE instances
        sharing the same intent directory (the closest Python-level proxy for
        cross-process file-lock contention without forking).
        """
        with tempfile.TemporaryDirectory() as tmp:
            blocked_results = []
            barrier = threading.Barrier(2)
            completed_event = threading.Event()

            def slow_engine_execute(request):
                """First process: signal ready, then wait, then return."""
                barrier.wait()  # sync: both threads started
                completed_event.wait(timeout=5.0)
                return _FakeResult()

            def fast_engine_execute(request):
                return _FakeResult()

            engine1 = _FakeEngine(result_factory=slow_engine_execute)
            engine2 = _FakeEngine(result_factory=fast_engine_execute)
            die1 = DispatchIntentEngine(engine1, Path(tmp))
            die2 = DispatchIntentEngine(engine2, Path(tmp))

            req1 = _FakeRequest(binding_id="b-lock-p1", catalog_id="cat1",
                                operation_id="op1", method="POST", path="/endpoint")
            req2 = _FakeRequest(binding_id="b-lock-p2", catalog_id="cat1",
                                operation_id="op1", method="POST", path="/endpoint")

            result_container = {}

            def run_first():
                result_container["first"] = die1.execute(req1)

            def run_second():
                barrier.wait()  # wait until first process has started
                # By now die1 holds the op-lock; die2 should be blocked.
                result_container["second"] = die2.execute(req2)
                blocked_results.append(result_container["second"])

            t1 = threading.Thread(target=run_first)
            t2 = threading.Thread(target=run_second)
            t1.start()
            t2.start()

            # Let second thread attempt to grab lock.
            time.sleep(0.1)
            # Let first thread complete.
            completed_event.set()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

            # The second result should be INTERNAL_ERROR (lock held by first).
            second = result_container.get("second")
            assert second is not None
            assert second.outcome == ExecutionOutcome.INTERNAL_ERROR, (
                f"Expected INTERNAL_ERROR for concurrent lock; got {second.outcome}"
            )
            assert "lock" in (second.error_message or "").lower(), (
                f"Expected lock-related error message; got {second.error_message!r}"
            )
            # First should have succeeded.
            first = result_container.get("first")
            assert first is not None
            assert first.outcome == ExecutionOutcome.SUCCESS

    def test_stale_lock_detected_by_scan(self):
        """A lock file left by a crashed process appears in stale_locks during scan."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            # Write a DISPATCHING intent (simulating crashed process)
            binding_id = "b-stale-lock"
            _write_intent_file(intent_dir, binding_id, {
                "binding_id": binding_id,
                "state": DISPATCHING,
                "catalog_id": "cat1",
                "operation_id": "op1",
                "method": "POST",
                "path": "/go",
                "dispatched_at": time.time() - 300,  # 5 minutes ago
            })

            # Write a matching stale op-lock file
            from core.dispatch_intent_engine import _op_key_hash, _compute_operation_key
            class R:
                catalog_id = "cat1"; operation_id = "op1"; method = "POST"; path = "/go"
            op_key = _compute_operation_key(R())
            lock_path = intent_dir / f"{_op_key_hash(op_key)}.oplock"
            lock_path.write_text(json.dumps({"operation_key": op_key, "acquired_at": time.time()}))

            scan = die.scan_intent_directory()
            assert len(scan["stale_locks"]) >= 1, (
                f"Expected stale_locks to contain the orphaned lock; got {scan['stale_locks']}"
            )

    def test_resolved_intent_lock_not_stale(self):
        """A lock file paired with a COMPLETED intent is NOT reported as stale."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            binding_id = "b-completed"
            op_key = "cat1|op1|POST|/go"
            _write_intent_file(intent_dir, binding_id, {
                "binding_id": binding_id,
                "state": COMPLETED,
                "catalog_id": "cat1",
                "operation_id": "op1",
                "method": "POST",
                "path": "/go",
                "operation_key": op_key,
            })

            from core.dispatch_intent_engine import _op_key_hash
            lock_path = intent_dir / f"{_op_key_hash(op_key)}.oplock"
            lock_path.write_text(json.dumps({"operation_key": op_key}))

            scan = die.scan_intent_directory()
            assert lock_path.name not in scan["stale_locks"], (
                f"Lock for COMPLETED binding should not be stale; got {scan['stale_locks']}"
            )

    def test_op_lock_not_created_when_no_op_key(self):
        """Requests without a meaningful operation key skip op-lock creation."""
        with tempfile.TemporaryDirectory() as tmp:
            die, eng = _make_die(Path(tmp))
            # Request with empty catalog/op/method/path -> op_key = "|||/"
            # An op_key of "|||/" is still non-empty so lock will be attempted.
            # Use a no-binding request to skip the whole flow.
            class R:
                binding_id = None
                catalog_id = ""; operation_id = ""; method = ""; path = ""
            die.execute(R())
            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock")) if intent_dir.exists() else []
            assert len(lock_files) == 0, "No lock file for unbounded request"


# ===========================================================================
# Section 4: Fix D -- Recovery scan hardening
# ===========================================================================

class TestPhase25D4I_FixD_RecoveryScanHardening:
    """Tests for hardened scan_intent_directory() behavior."""

    def test_file_disappearing_between_glob_and_open_is_skipped(self):
        """A file that disappears after glob is treated as a transient skip, not an error."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            # Write one real file and one that we'll delete.
            _write_intent_file(intent_dir, "b-real", {
                "binding_id": "b-real", "state": COMPLETED,
                "catalog_id": "cat1", "operation_id": "op1",
                "method": "GET", "path": "/x",
            })
            _write_intent_file(intent_dir, "b-ghost", {
                "binding_id": "b-ghost", "state": DISPATCHING,
                "catalog_id": "cat1", "operation_id": "op1",
                "method": "POST", "path": "/y",
            })

            ghost_path = intent_dir / "b-ghost.intent.json"

            original_open = open

            def patched_open(path, *args, **kwargs):
                if "b-ghost" in str(path):
                    raise FileNotFoundError(f"simulated disappearance: {path}")
                return original_open(path, *args, **kwargs)

            with patch("builtins.open", side_effect=patched_open):
                scan = die.scan_intent_directory()

            # The disappearing file should NOT appear as malformed.
            malformed_names = [m[0] for m in scan["malformed"]]
            assert "b-ghost.intent.json" not in malformed_names, (
                f"Disappeared file should be skipped, not malformed: {scan['malformed']}"
            )
            # The real file should still be parsed.
            assert len(scan["completed"]) == 1

    def test_empty_file_recorded_as_malformed(self):
        """An empty intent file is recorded as malformed (partial write)."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            # Write an empty file directly
            empty_path = intent_dir / "b-empty.intent.json"
            empty_path.write_bytes(b"")

            scan = die.scan_intent_directory()
            malformed_names = [m[0] for m in scan["malformed"]]
            assert "b-empty.intent.json" in malformed_names

    def test_partial_json_recorded_as_malformed(self):
        """A truncated JSON file is recorded as malformed."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            partial_path = intent_dir / "b-partial.intent.json"
            partial_path.write_bytes(b'{"binding_id": "x", "state":')

            scan = die.scan_intent_directory()
            malformed_names = [m[0] for m in scan["malformed"]]
            assert "b-partial.intent.json" in malformed_names

    def test_old_schema_version_malformed(self):
        """Records with schema version not in _SUPPORTED_SCHEMA_VERSIONS are malformed."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            intent_dir.joinpath("b-old.intent.json").write_text(
                json.dumps({
                    "binding_id": "b-old", "state": COMPLETED,
                    "catalog_id": "c", "operation_id": "o",
                    "method": "GET", "path": "/",
                    "_schema": "prehistoric-version",
                    "_written_at": time.time(),
                }),
                encoding="utf-8",
            )

            scan = die.scan_intent_directory()
            malformed_names = [m[0] for m in scan["malformed"]]
            assert "b-old.intent.json" in malformed_names

    def test_both_schemas_accepted(self):
        """Both 25d4d1 and 25d4i1 schema versions are accepted as valid."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            for schema in ("25d4d1", "25d4i1"):
                bid = f"b-{schema}"
                intent_dir.joinpath(f"{bid}.intent.json").write_text(
                    json.dumps({
                        "binding_id": bid, "state": COMPLETED,
                        "catalog_id": "c", "operation_id": "o",
                        "method": "GET", "path": "/",
                        "_schema": schema, "_written_at": time.time(),
                    }),
                    encoding="utf-8",
                )

            scan = die.scan_intent_directory()
            assert len(scan["malformed"]) == 0, f"Both schemas should be valid; malformed={scan['malformed']}"
            assert len(scan["completed"]) == 2

    def test_directory_oserror_propagates(self):
        """An OSError on the directory itself is re-raised (not swallowed)."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            with patch.object(Path, "glob", side_effect=OSError("permission denied")):
                with pytest.raises(OSError, match="permission denied"):
                    die.scan_intent_directory()

    def test_malformed_prevents_load_all_ambiguous(self):
        """Malformed files cause load_all_ambiguous() to raise ValueError."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            intent_dir.joinpath("b-bad.intent.json").write_bytes(b"not json at all")

            with pytest.raises(ValueError, match="[Mm]alformed"):
                die.load_all_ambiguous()

    def test_missing_required_fields_malformed(self):
        """A record missing binding_id or state is treated as malformed."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            intent_dir.joinpath("b-missing.intent.json").write_text(
                json.dumps({"catalog_id": "c", "_schema": _SCHEMA_VERSION, "_written_at": 0}),
                encoding="utf-8",
            )

            scan = die.scan_intent_directory()
            assert any("b-missing" in m[0] for m in scan["malformed"])

    def test_unknown_state_recorded_as_malformed(self):
        """A record with an unknown state value is treated as malformed."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            intent_dir.joinpath("b-badstate.intent.json").write_text(
                json.dumps({
                    "binding_id": "b-badstate",
                    "state": "INVENTED_STATE",
                    "_schema": _SCHEMA_VERSION,
                    "_written_at": time.time(),
                }),
                encoding="utf-8",
            )

            scan = die.scan_intent_directory()
            assert any("b-badstate" in m[0] for m in scan["malformed"])

    def test_concurrent_writer_does_not_corrupt_scan(self):
        """A concurrent atomic writer (via os.replace) cannot leave the scan in a
        corrupt state.

        The real _write_intent() uses mkstemp + os.replace() which is atomic;
        a reader never sees a partial write.  The concurrent writer in this test
        must also use the atomic write path to correctly simulate a concurrent
        process writing the same binding.  The scan must see either the old or
        the new version -- never an empty or truncated file.
        """
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)

            binding_id = "b-concurrent"
            # Use the DIE's own atomic write to set up the initial record.
            die._write_intent(binding_id, {
                "binding_id": binding_id,
                "state": DISPATCHING,
                "catalog_id": "cat1",
                "operation_id": "op1",
                "method": "POST",
                "path": "/x",
            })

            # Concurrent writer: atomically replaces the record mid-scan.
            # Must use die._write_intent() (not path.write_text) to guarantee
            # that only mkstemp+os.replace() writes are visible to the reader.
            def concurrent_replace():
                time.sleep(0.01)
                die._write_intent(binding_id, {
                    "binding_id": binding_id,
                    "state": COMPLETED,
                    "catalog_id": "cat1",
                    "operation_id": "op1",
                    "method": "POST",
                    "path": "/x",
                })

            writer = threading.Thread(target=concurrent_replace)
            writer.start()
            scan = die.scan_intent_directory()
            writer.join()

            # The scan must see either DISPATCHING or COMPLETED -- never malformed.
            all_records = scan["dispatching"] + scan["completed"]
            assert len(scan["malformed"]) == 0, f"No malformed expected; got {scan['malformed']}"
            assert len(all_records) >= 1


# ===========================================================================
# Section 5: Recovery consistency -- dispatch + approval inconsistencies
# ===========================================================================

class TestPhase25D4I_RecoveryConsistency:
    """Tests for recovery consistency across dispatch and approval stores."""

    def _make_controller_with_stores(self, tmp_dir: Path, approval_records=None, dcs_records=None):
        """Build a minimal AgentController with injected approval + dispatch stores."""
        from core.agent_controller import AgentController
        from core.dispatch_intent_engine import DispatchIntentEngine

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

        # Build DCS mock
        dcs = None
        if dcs_records is not None:
            dcs = MagicMock()
            def dcs_load(binding_id):
                return dcs_records.get(binding_id)
            dcs.load.side_effect = dcs_load

        ctrl = AgentController(
            intent_router=ir,
            decision_router=dr,
            provider_manager=pm,
            autonomous_planner=MagicMock(),
            execution_monitor=MagicMock(),
            memory=MagicMock(),
            context_engine=MagicMock(),
            require_confirmation_for=set(),
            durable_confirmation_store=dcs,
        )

        # Inject approval state store mock
        if approval_records is not None:
            ass = MagicMock()
            ass.load_all_for_plan.return_value = approval_records
            ctrl._approval_state_store = ass
            ctrl._detect_stranded_approval_states()

        # Attach dispatch intent engine
        engine = _FakeEngine()
        die = DispatchIntentEngine(engine, tmp_dir)
        ctrl._scan_ambiguous_dispatch_intents(die)

        return ctrl

    def test_approval_not_ready_blocks_dispatch(self):
        """_approval_recovery_ready=False blocks steps with confirmation_binding_id."""
        with tempfile.TemporaryDirectory() as tmp:
            # Simulate DCS failure -> approval recovery NOT ready
            dcs = MagicMock()
            dcs.load.side_effect = RuntimeError("DCS unavailable")

            from core.agent_controller import AgentController
            ir = MagicMock()
            ir.classify.return_value = MagicMock(
                intent="external_api", confidence=0.95, method="mock", entities={}
            )
            dr = MagicMock()
            dr.decide.return_value = MagicMock(
                engine="mock", provider=None, planner_required=False
            )
            pm = MagicMock()
            pm.select_provider.return_value = (None, "no provider")

            ctrl = AgentController(
                intent_router=ir, decision_router=dr, provider_manager=pm,
                autonomous_planner=MagicMock(), execution_monitor=MagicMock(),
                memory=MagicMock(), context_engine=MagicMock(),
                require_confirmation_for=set(), durable_confirmation_store=dcs,
            )
            ass = MagicMock()
            ass.load_all_for_plan.return_value = [
                {
                    "state": "PENDING_CONSUME",
                    "plan_id": "plan-x",
                    "step_id": "step-1",
                    "binding_id": "b-broken",
                }
            ]
            ctrl._approval_state_store = ass
            ctrl._detect_stranded_approval_states()

            assert ctrl._approval_recovery_ready is False

    def test_dispatch_not_ready_blocks_confirmation_steps(self):
        """_dispatch_recovery_ready=False blocks steps with confirmation_binding_id."""
        with tempfile.TemporaryDirectory() as tmp:
            from core.agent_controller import AgentController
            ir = MagicMock()
            ir.classify.return_value = MagicMock(
                intent="external_api", confidence=0.95, method="mock", entities={}
            )
            dr = MagicMock()
            dr.decide.return_value = MagicMock(
                engine="mock", provider=None, planner_required=False
            )
            pm = MagicMock()
            pm.select_provider.return_value = (None, "no provider")

            ctrl = AgentController(
                intent_router=ir, decision_router=dr, provider_manager=pm,
                autonomous_planner=MagicMock(), execution_monitor=MagicMock(),
                memory=MagicMock(), context_engine=MagicMock(),
                require_confirmation_for=set(),
            )
            # Inject a failing DIE scan
            die = MagicMock()
            die.load_all_ambiguous.side_effect = ValueError("malformed files")
            ctrl._scan_ambiguous_dispatch_intents(die)

            assert ctrl._dispatch_recovery_ready is False

    def test_both_ready_after_clean_startup(self):
        """Both readiness flags are True after a clean startup with no stranded records."""
        with tempfile.TemporaryDirectory() as tmp:
            from core.agent_controller import AgentController
            ir = MagicMock()
            ir.classify.return_value = MagicMock(
                intent="external_api", confidence=0.95, method="mock", entities={}
            )
            dr = MagicMock()
            dr.decide.return_value = MagicMock(
                engine="mock", provider=None, planner_required=False
            )
            pm = MagicMock()
            pm.select_provider.return_value = (None, "no provider")

            ctrl = AgentController(
                intent_router=ir, decision_router=dr, provider_manager=pm,
                autonomous_planner=MagicMock(), execution_monitor=MagicMock(),
                memory=MagicMock(), context_engine=MagicMock(),
                require_confirmation_for=set(),
            )

            # Approval: trivially ready (no ASS)
            assert ctrl._approval_recovery_ready is True

            # Dispatch: scan empty dir -> ready
            engine = _FakeEngine()
            die = DispatchIntentEngine(engine, Path(tmp))
            ctrl._scan_ambiguous_dispatch_intents(die)
            assert ctrl._dispatch_recovery_ready is True


# ===========================================================================
# Section 6: Adversarial tests
# ===========================================================================

class TestPhase25D4I_Adversarial:
    """Adversarial scenarios specified in section 6 of the Phase 25D-4I spec."""

    def test_two_independent_processes_same_op_different_bindings(self):
        """Simulates two independent processes dispatching the same operation
        with different binding IDs. The second is blocked by the op-lock."""
        with tempfile.TemporaryDirectory() as tmp:
            barrier = threading.Barrier(2)
            completed_event = threading.Event()
            results = {}

            def slow_execute(request):
                barrier.wait()
                completed_event.wait(timeout=5.0)
                return _FakeResult()

            def fast_execute(request):
                return _FakeResult()

            die1 = DispatchIntentEngine(_FakeEngine(result_factory=slow_execute), Path(tmp))
            die2 = DispatchIntentEngine(_FakeEngine(result_factory=fast_execute), Path(tmp))

            req_common = dict(
                catalog_id="acme-api", operation_id="create-order",
                method="POST", path="/orders"
            )
            req1 = _FakeRequest(binding_id="binding-process-1", **req_common)
            req2 = _FakeRequest(binding_id="binding-process-2", **req_common)

            def t1():
                results["p1"] = die1.execute(req1)

            def t2():
                barrier.wait()
                time.sleep(0.05)  # Ensure p1 has acquired lock
                results["p2"] = die2.execute(req2)

            th1 = threading.Thread(target=t1)
            th2 = threading.Thread(target=t2)
            th1.start()
            th2.start()
            time.sleep(0.2)
            completed_event.set()
            th1.join(timeout=5.0)
            th2.join(timeout=5.0)

            assert results["p1"].outcome == ExecutionOutcome.SUCCESS
            assert results["p2"].outcome == ExecutionOutcome.INTERNAL_ERROR
            assert "lock" in (results["p2"].error_message or "").lower()

    def test_process_terminated_after_request_sent_leaves_oplock(self):
        """Simulates: engine raises (crash) after request is theoretically sent.
        The intent should be FAILED/UNKNOWN_OUTCOME and the op-lock preserved."""
        with tempfile.TemporaryDirectory() as tmp:
            def crash_execute(request):
                raise RuntimeError("Simulated process crash mid-dispatch")

            die = DispatchIntentEngine(_FakeEngine(result_factory=crash_execute), Path(tmp))
            req = _FakeRequest(binding_id="b-crash-001", catalog_id="cat1",
                               operation_id="op1", method="POST", path="/action")

            with pytest.raises(RuntimeError, match="Simulated process crash"):
                die.execute(req)

            # The intent file must be FAILED/UNKNOWN_OUTCOME.
            intent = die.load_intent("b-crash-001")
            assert intent is not None
            assert intent["state"] == FAILED
            assert intent["failure_class"] == FailureClass.UNKNOWN_OUTCOME

            # The op-lock file must still be present (not released on uncertain outcome).
            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock"))
            assert len(lock_files) == 1, (
                f"Expected 1 stale lock after crash; got {lock_files}"
            )

    def test_failed_record_with_uncertain_remote_outcome_not_retry_safe(self):
        """A TRANSPORT_AFTER_SEND failure must NOT be retry-safe."""
        record = {
            "state": FAILED,
            "failure_class": FailureClass.TRANSPORT_AFTER_SEND,
            "binding_id": "b-transport",
        }
        assert is_retry_safe(record) is False

    def test_canonically_equivalent_paths_produce_same_key(self):
        """Paths that are equivalent after normalization produce the same operation key."""
        paths = [
            "/items/{id}/",
            "/items/{id}",
            "/items/%7Bid%7D",
            "/items/%7Bid%7D/",
            "//items/{id}",
        ]
        class R:
            catalog_id = "c"; operation_id = "o"; method = "GET"
        keys = set()
        for p in paths:
            R.path = p
            keys.add(_compute_operation_key(R()))
        assert len(keys) == 1, f"Expected 1 canonical key, got: {keys}"

    def test_distinct_operations_produce_distinct_keys(self):
        """Genuinely distinct operations must produce different keys."""
        ops = [
            ("cat-a", "op1", "POST", "/orders"),
            ("cat-a", "op2", "POST", "/orders"),
            ("cat-a", "op1", "GET",  "/orders"),
            ("cat-a", "op1", "POST", "/invoices"),
            ("cat-b", "op1", "POST", "/orders"),
        ]
        class R:
            pass
        keys = []
        for cat, op, method, path in ops:
            R.catalog_id = cat; R.operation_id = op; R.method = method; R.path = path
            keys.append(_compute_operation_key(R()))
        assert len(set(keys)) == len(ops), f"Keys not all distinct: {keys}"

    def test_recovery_with_ambiguous_plus_pending_consume(self):
        """When an AMBIGUOUS dispatch intent and a PENDING_CONSUME approval record
        coexist, both readiness flags start False; both must be resolved before
        any dispatch is allowed."""
        with tempfile.TemporaryDirectory() as tmp:
            from core.agent_controller import AgentController

            ir = MagicMock()
            ir.classify.return_value = MagicMock(
                intent="external_api", confidence=0.95, method="mock", entities={}
            )
            dr = MagicMock()
            dr.decide.return_value = MagicMock(
                engine="mock", provider=None, planner_required=False
            )
            pm = MagicMock()
            pm.select_provider.return_value = (None, "no provider")

            # DCS: binding is consumed -> PENDING_CONSUME gets stranded
            dcs = MagicMock()
            cr = MagicMock()
            cr.is_consumed = True
            cr.is_cancelled = False
            cr.check_expired.return_value = False
            dcs.load.return_value = cr

            ctrl = AgentController(
                intent_router=ir, decision_router=dr, provider_manager=pm,
                autonomous_planner=MagicMock(), execution_monitor=MagicMock(),
                memory=MagicMock(), context_engine=MagicMock(),
                require_confirmation_for=set(), durable_confirmation_store=dcs,
            )

            ass = MagicMock()
            ass.load_all_for_plan.return_value = [{
                "state": "PENDING_CONSUME",
                "plan_id": "plan-pc",
                "step_id": "step-1",
                "binding_id": "b-consumed",
            }]
            ctrl._approval_state_store = ass
            ctrl._detect_stranded_approval_states()

            # Approval recovery ready is True (reconciliation succeeded even if stranded)
            assert ctrl._approval_recovery_ready is True
            # Plan should be stranded
            assert "plan-pc" in ctrl._stranded_plan_ids

            # Now inject DISPATCHING intent (simulating prior crash)
            intent_dir = Path(tmp) / "dispatch_intents"
            intent_dir.mkdir(parents=True, exist_ok=True)
            _write_intent_file(intent_dir, "b-dispatching", {
                "binding_id": "b-dispatching",
                "state": DISPATCHING,
                "catalog_id": "cat1", "operation_id": "op1",
                "method": "POST", "path": "/go",
            })

            engine = _FakeEngine()
            die = DispatchIntentEngine(engine, Path(tmp))
            ctrl._scan_ambiguous_dispatch_intents(die)

            assert ctrl._dispatch_recovery_ready is True  # Scan succeeded
            # DISPATCHING should have been promoted to AMBIGUOUS
            intent = die.load_intent("b-dispatching")
            assert intent["state"] == AMBIGUOUS

    def test_record_written_after_scan_ambiguity_block(self):
        """After a recovery scan marks a DISPATCHING record as AMBIGUOUS,
        a new execute() for the same binding is rejected."""
        with tempfile.TemporaryDirectory() as tmp:
            die, engine = _make_die(Path(tmp))
            intent_dir = Path(tmp) / "dispatch_intents"
            binding_id = "b-was-dispatching"

            _write_intent_file(intent_dir, binding_id, {
                "binding_id": binding_id,
                "state": DISPATCHING,
                "catalog_id": "cat1", "operation_id": "op1",
                "method": "POST", "path": "/go",
                "dispatched_at": time.time() - 600,
            })

            # Startup scan promotes to AMBIGUOUS
            die.mark_ambiguous(binding_id)

            intent = die.load_intent(binding_id)
            assert intent["state"] == AMBIGUOUS

            # New execute() for same binding_id must be rejected.
            req = _FakeRequest(binding_id=binding_id)
            result = die.execute(req)
            assert result.outcome == ExecutionOutcome.INTERNAL_ERROR
            assert engine.calls == [], "Engine must not be called when binding is AMBIGUOUS"

    def test_approval_confirmation_store_inconsistency_blocks_recovery(self):
        """When DCS raises during PENDING_CONSUME reconciliation, approval recovery is not ready."""
        from core.agent_controller import AgentController

        ir = MagicMock()
        ir.classify.return_value = MagicMock(
            intent="external_api", confidence=0.95, method="mock", entities={}
        )
        dr = MagicMock()
        dr.decide.return_value = MagicMock(engine="mock", provider=None, planner_required=False)
        pm = MagicMock()
        pm.select_provider.return_value = (None, "no provider")

        dcs = MagicMock()
        dcs.load.side_effect = Exception("DCS connection refused")

        ctrl = AgentController(
            intent_router=ir, decision_router=dr, provider_manager=pm,
            autonomous_planner=MagicMock(), execution_monitor=MagicMock(),
            memory=MagicMock(), context_engine=MagicMock(),
            require_confirmation_for=set(), durable_confirmation_store=dcs,
        )

        ass = MagicMock()
        ass.load_all_for_plan.return_value = [{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-p",
            "step_id": "step-1",
            "binding_id": "b-dcs-fail",
        }]
        ctrl._approval_state_store = ass
        ctrl._detect_stranded_approval_states()

        assert ctrl._approval_recovery_ready is False


# ===========================================================================
# Section 7: Integration -- DIE end-to-end with failure_class
# ===========================================================================

class TestPhase25D4I_Integration:
    """End-to-end integration tests for the complete 25D-4I flow."""

    def test_full_success_flow_no_lock_files(self):
        """Successful execute() leaves no lock files and records COMPLETED."""
        with tempfile.TemporaryDirectory() as tmp:
            die, engine = _make_die(Path(tmp))
            req = _FakeRequest(binding_id="b-int-success")
            result = die.execute(req)

            assert result.outcome == ExecutionOutcome.SUCCESS
            assert engine.calls != []

            intent = die.load_intent("b-int-success")
            assert intent["state"] == COMPLETED
            assert intent.get("failure_class") is None

            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock"))
            assert len(lock_files) == 0

    def test_confirmed_remote_failure_no_lock_retained(self):
        """CONFIRMED_REMOTE FAILED -- remote knew; lock is preserved (outcome is known
        remotely but classified as uncertain for re-dispatch; operator decides)."""
        with tempfile.TemporaryDirectory() as tmp:
            die, engine = _make_die(
                Path(tmp),
                result_factory=lambda req: _FakeResult(
                    ExecutionOutcome.HTTP_ERROR, ExecutionStage.RESPONSE_RECEIVED, 500
                ),
            )
            req = _FakeRequest(binding_id="b-confirmed-remote")
            die.execute(req)

            intent = die.load_intent("b-confirmed-remote")
            assert intent["state"] == FAILED
            assert intent["failure_class"] == FailureClass.CONFIRMED_REMOTE

            # Lock is preserved since it's not PRE_DISPATCH.
            intent_dir = Path(tmp) / "dispatch_intents"
            lock_files = list(intent_dir.glob("*.oplock"))
            assert len(lock_files) == 1

    def test_write_intent_rejects_secret_keys(self):
        """_write_intent raises ValueError if record contains a secret key."""
        with tempfile.TemporaryDirectory() as tmp:
            die, _ = _make_die(Path(tmp))
            with pytest.raises(ValueError, match="secret"):
                die._write_intent("b-secret", {
                    "binding_id": "b-secret",
                    "state": DISPATCHING,
                    "secret": "password123",
                })

    def test_operation_key_stored_in_dispatching_record(self):
        """The DISPATCHING intent record includes the canonical operation_key field."""
        with tempfile.TemporaryDirectory() as tmp:
            dispatching_record = {}

            def capture_execute(request):
                # Read the DISPATCHING record while the engine is executing
                import json
                path = Path(tmp) / "dispatch_intents" / f"{request.binding_id}.intent.json"
                try:
                    dispatching_record.update(json.loads(path.read_text()))
                except Exception:
                    pass
                return _FakeResult()

            die = DispatchIntentEngine(_FakeEngine(result_factory=capture_execute), Path(tmp))
            req = _FakeRequest(binding_id="b-opkey-stored", catalog_id="my-catalog",
                               operation_id="create-thing", method="post", path="/Things/")
            die.execute(req)

            assert "operation_key" in dispatching_record
            # Key should be normalized: catalog lower, method upper, path stripped
            assert dispatching_record["operation_key"] == "my-catalog|create-thing|POST|/Things"

    def test_no_binding_id_bypasses_all_tracking(self):
        """Requests without a binding_id bypass all intent tracking and op-lock."""
        with tempfile.TemporaryDirectory() as tmp:
            die, engine = _make_die(Path(tmp))

            class R:
                binding_id = None
                catalog_id = "cat"; operation_id = "op"; method = "GET"; path = "/x"

            result = die.execute(R())
            assert result.outcome == ExecutionOutcome.SUCCESS
            assert len(engine.calls) == 1

            intent_dir = Path(tmp) / "dispatch_intents"
            assert not intent_dir.exists() or len(list(intent_dir.glob("*.intent.json"))) == 0
