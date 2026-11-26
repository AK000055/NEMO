"""
tests/test_phase25d4h.py
========================
Phase 25D-4H — Cross-Store Recovery Integrity and Operation-Level Replay Protection

Tests for all five fixes:
  Fix A: Operation-level ambiguous-dispatch detection
  Fix B: Reconcile PENDING_CONSUME records against DurableConfirmationStore at startup
  Fix C: Malformed dispatch-intent files prevent dispatch recovery readiness
  Fix D: Duplicate DISPATCHING protection (block second dispatch)
  Fix E: Separate _approval_recovery_ready state

Constraints:
  - No frozen Phase 22 files imported or modified.
  - No real HTTP calls or live credentials.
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
from typing import Any, Optional
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

class _FakeResult:
    def __init__(self, success: bool = True):
        from core.external_api.execution_models import ExecutionOutcome
        self.outcome = ExecutionOutcome.SUCCESS if success else ExecutionOutcome.INTERNAL_ERROR
        self.http_status_code = 200 if success else 500


class _FakeRequest:
    def __init__(self, binding_id: str = "", catalog_id: str = "cat1",
                 operation_id: str = "op1", method: str = "POST",
                 path: str = "/endpoint"):
        self.binding_id = binding_id
        self.catalog_id = catalog_id
        self.operation_id = operation_id
        self.method = method
        self.path = path


class _FakeEngine:
    def __init__(self, result_factory=None):
        self.calls: list = []
        self._result_factory = result_factory or (lambda req: _FakeResult(success=True))

    def execute(self, request: Any) -> Any:
        self.calls.append(request)
        return self._result_factory(request)


def _make_test_controller(durable_confirmation_store=None):
    """Build a minimal AgentController with mock subsystems (no plan store -> no ASS)."""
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
        durable_confirmation_store=durable_confirmation_store,
    )


def _inject_ass_and_rescan(ctrl, ass, dcs=None):
    """
    Set a mock ApprovalStateStore and optionally DCS on an existing controller,
    then re-run _detect_stranded_approval_states() to pick them up.
    """
    ctrl._approval_state_store = ass
    if dcs is not None:
        ctrl._durable_confirmation_store = dcs
    # Reset stranded set before rescan
    ctrl._stranded_plan_ids = set()
    ctrl._detect_stranded_approval_states()


def _write_intent_file(intent_dir: Path, binding_id: str, data: dict) -> Path:
    """Write an intent JSON file directly."""
    intent_dir.mkdir(parents=True, exist_ok=True)
    f = intent_dir / f"{binding_id}.intent.json"
    f.write_text(json.dumps(data), encoding="utf-8")
    return f


def _get_schema():
    from core.dispatch_intent_engine import _SUPPORTED_SCHEMA_VERSIONS
    return next(iter(_SUPPORTED_SCHEMA_VERSIONS))


# ---------------------------------------------------------------------------
# Fix A: Operation-level ambiguous-dispatch detection
# ---------------------------------------------------------------------------

class TestPhase25D4H_FixA_OperationLevelProtection:
    """
    Fix A: A new binding for the same underlying operation is blocked when
    an AMBIGUOUS intent exists for that operation, even if the binding_id differs.

    Important: find_ambiguous_by_operation_key() reconstructs the op key from
    the stored record's catalog_id, operation_id, method, path fields.
    Files must be written with those individual fields, not an 'operation_key' field.
    """

    def test_same_operation_new_binding_blocked_by_op_ambiguous(self, tmp_path):
        """
        AMBIGUOUS intent stored with (cat1, op1, POST, /endpoint).
        Execute with DIFFERENT binding_id for same operation.
        Must return INTERNAL_ERROR; underlying engine must NOT be called.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        # Write AMBIGUOUS record for binding-A with per-field identity
        _write_intent_file(intent_dir, "binding-A-original", {
            "_schema": _get_schema(),
            "binding_id": "binding-A-original",
            "state": AMBIGUOUS,
            # Individual identity fields (how find_ambiguous_by_operation_key reads them)
            "catalog_id": "cat1",
            "operation_id": "op1",
            "method": "POST",
            "path": "/endpoint",
            "dispatched_at": time.time() - 100,
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        # Execute with a DIFFERENT binding_id but same operation coords
        req = _FakeRequest(
            binding_id="binding-B-new",
            catalog_id="cat1", operation_id="op1",
            method="POST", path="/endpoint",
        )
        result = wrapper.execute(req)

        assert result.outcome == ExecutionOutcome.INTERNAL_ERROR, (
            f"Operation-level AMBIGUOUS must block new binding; got {result.outcome!r}"
        )
        assert len(fake_engine.calls) == 0, (
            f"Engine must NOT be called when op-level AMBIGUOUS exists; calls={fake_engine.calls}"
        )

    def test_different_operation_not_blocked(self, tmp_path):
        """
        AMBIGUOUS intent for path /a does not block execution for path /b.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        _write_intent_file(intent_dir, "binding-op-a", {
            "_schema": _get_schema(),
            "binding_id": "binding-op-a",
            "state": AMBIGUOUS,
            "catalog_id": "cat1",
            "operation_id": "op1",
            "method": "POST",
            "path": "/a",
            "dispatched_at": time.time() - 100,
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        # Different path: /b
        req = _FakeRequest(binding_id="binding-op-b", catalog_id="cat1",
                           operation_id="op1", method="POST", path="/b")
        result = wrapper.execute(req)

        assert result.outcome == ExecutionOutcome.SUCCESS, (
            f"Different operation must not be blocked; got {result.outcome!r}"
        )
        assert len(fake_engine.calls) == 1

    def test_compute_operation_key_excludes_secrets(self):
        """
        _compute_operation_key() must not include authorization, credentials,
        or any secret-bearing fields.
        """
        from core.dispatch_intent_engine import _compute_operation_key

        req = _FakeRequest(binding_id="b", catalog_id="cat1",
                           operation_id="op1", method="GET", path="/secure")
        req.authorization = "Bearer secret-token"
        req.api_key = "sk-super-secret"
        req.password = "hunter2"

        key = _compute_operation_key(req)

        assert "secret-token" not in key
        assert "sk-super-secret" not in key
        assert "hunter2" not in key
        assert "cat1" in key
        assert "op1" in key
        assert "GET" in key
        assert "/secure" in key

    def test_find_ambiguous_by_operation_key_returns_none_when_empty(self, tmp_path):
        """Empty intent directory -> find_ambiguous_by_operation_key returns None."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        result = wrapper.find_ambiguous_by_operation_key("cat1|op1|POST|/x")
        assert result is None

    def test_find_ambiguous_by_operation_key_finds_matching_record(self, tmp_path):
        """find_ambiguous_by_operation_key returns the record when it matches."""
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        # Write with individual identity fields
        _write_intent_file(intent_dir, "b-xyz", {
            "_schema": _get_schema(),
            "binding_id": "b-xyz",
            "state": AMBIGUOUS,
            "catalog_id": "svc",
            "operation_id": "getuser",   # Phase 25D-4I Fix C: operation_id lowercased in key
            "method": "GET",
            "path": "/users/123",
            "dispatched_at": time.time() - 50,
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        # Phase 25D-4I Fix C: key uses lowercased catalog_id and operation_id.
        # "svc|getuser|GET|/users/123" (normalized from "svc" + "getuser").
        found = wrapper.find_ambiguous_by_operation_key("svc|getuser|GET|/users/123")
        assert found is not None
        assert found.get("binding_id") == "b-xyz"

    def test_find_ambiguous_by_operation_key_ignores_non_ambiguous(self, tmp_path):
        """COMPLETED record with same op fields must not be returned."""
        from core.dispatch_intent_engine import DispatchIntentEngine, COMPLETED

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        _write_intent_file(intent_dir, "b-done", {
            "_schema": _get_schema(),
            "binding_id": "b-done",
            "state": COMPLETED,
            "catalog_id": "svc",
            "operation_id": "deleteItem",
            "method": "DELETE",
            "path": "/items/7",
            "dispatched_at": time.time() - 200,
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        found = wrapper.find_ambiguous_by_operation_key("svc|deleteItem|DELETE|/items/7")
        assert found is None


# ---------------------------------------------------------------------------
# Fix B: PENDING_CONSUME reconciliation against DurableConfirmationStore
# ---------------------------------------------------------------------------

class TestPhase25D4H_FixB_PendingConsumeReconciliation:
    """
    Fix B: PENDING_CONSUME records must be reconciled against DCS at startup.
    Uses _inject_ass_and_rescan() to set the ASS after init, then re-runs the scan.
    """

    def _make_cr(self, consumed=False, cancelled=False, expired=False):
        cr = MagicMock()
        cr.is_consumed = consumed
        cr.is_cancelled = cancelled
        cr.check_expired = MagicMock(return_value=expired)
        return cr

    def _make_ass_with_records(self, records):
        ass = MagicMock()
        ass.load_all_for_plan.return_value = records
        return ass

    def test_pending_consume_binding_unconsumed_not_stranded(self):
        """PENDING_CONSUME + DCS says binding is NOT consumed -> plan NOT stranded."""
        dcs = MagicMock()
        dcs.load.return_value = self._make_cr(consumed=False, cancelled=False, expired=False)
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-A", "binding_id": "bid-1", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert "plan-A" not in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True

    def test_pending_consume_binding_consumed_in_dcs_stranded(self):
        """PENDING_CONSUME + DCS says binding IS consumed -> plan stranded."""
        dcs = MagicMock()
        dcs.load.return_value = self._make_cr(consumed=True)
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-B", "binding_id": "bid-2", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert "plan-B" in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True

    def test_pending_consume_binding_missing_from_dcs_stranded(self):
        """PENDING_CONSUME + DCS returns None -> plan stranded."""
        dcs = MagicMock()
        dcs.load.return_value = None
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-C", "binding_id": "bid-3", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert "plan-C" in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True

    def test_pending_consume_binding_cancelled_stranded(self):
        """PENDING_CONSUME + DCS says binding is cancelled -> plan stranded."""
        dcs = MagicMock()
        dcs.load.return_value = self._make_cr(cancelled=True)
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-D", "binding_id": "bid-4", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert "plan-D" in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True

    def test_pending_consume_binding_expired_stranded(self):
        """PENDING_CONSUME + DCS says binding is expired -> plan stranded."""
        dcs = MagicMock()
        dcs.load.return_value = self._make_cr(expired=True)
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-E", "binding_id": "bid-5", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert "plan-E" in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True

    def test_pending_consume_dcs_raises_blocks_approval_recovery(self):
        """DCS.load() raises -> _all_reconciled=False -> approval_recovery_ready=False."""
        dcs = MagicMock()
        dcs.load.side_effect = RuntimeError("DCS disk error")
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-F", "binding_id": "bid-6", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert ctrl._approval_recovery_ready is False
        assert ctrl._approval_recovery_failure_reason
        assert "bid-6" in ctrl._approval_recovery_failure_reason

    def test_pending_consume_no_dcs_stranded(self):
        """PENDING_CONSUME + no DCS -> plan stranded (cannot reconcile)."""
        ass = self._make_ass_with_records([{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-G", "binding_id": "bid-7", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=None)
        _inject_ass_and_rescan(ctrl, ass, dcs=None)

        assert "plan-G" in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True

    def test_consumed_record_always_stranded(self):
        """CONSUMED approval state -> plan stranded; DCS NOT consulted."""
        dcs = MagicMock()
        ass = self._make_ass_with_records([{
            "state": "CONSUMED",
            "plan_id": "plan-H", "binding_id": "bid-8", "step_id": "step-1",
        }])
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert "plan-H" in ctrl._stranded_plan_ids
        dcs.load.assert_not_called()

    def test_plan_updated_record_not_stranded(self):
        """PLAN_UPDATED record -> plan NOT stranded, recovery IS ready."""
        ass = self._make_ass_with_records([{
            "state": "PLAN_UPDATED",
            "plan_id": "plan-I", "binding_id": "bid-9", "step_id": "step-1",
        }])
        ctrl = _make_test_controller()
        _inject_ass_and_rescan(ctrl, ass)

        assert "plan-I" not in ctrl._stranded_plan_ids
        assert ctrl._approval_recovery_ready is True


# ---------------------------------------------------------------------------
# Fix C: Malformed dispatch-intent files prevent recovery readiness
# ---------------------------------------------------------------------------

class TestPhase25D4H_FixC_MalformedIntentHandling:
    """
    Fix C: Malformed intent files must raise ValueError from load_all_ambiguous()
    and prevent dispatch recovery readiness.
    """

    def test_malformed_json_raises_in_load_all_ambiguous(self, tmp_path):
        """Truncated / invalid JSON -> load_all_ambiguous raises ValueError."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        (intent_dir / "bad.intent.json").write_text("{not valid json", encoding="utf-8")

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        with pytest.raises(ValueError):
            wrapper.load_all_ambiguous()

    def test_unsupported_schema_raises_in_load_all_ambiguous(self, tmp_path):
        """Unsupported _schema version -> load_all_ambiguous raises ValueError."""
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        _write_intent_file(intent_dir, "b-old", {
            "_schema": "unsupported-schema-version-99x",
            "binding_id": "b-old",
            "state": AMBIGUOUS,
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        with pytest.raises(ValueError):
            wrapper.load_all_ambiguous()

    def test_missing_binding_id_raises_in_load_all_ambiguous(self, tmp_path):
        """Intent file missing binding_id field -> load_all_ambiguous raises ValueError."""
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        _write_intent_file(intent_dir, "b-no-bid", {
            "_schema": _get_schema(),
            # missing binding_id
            "state": AMBIGUOUS,
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        with pytest.raises(ValueError):
            wrapper.load_all_ambiguous()

    def test_missing_state_raises_in_load_all_ambiguous(self, tmp_path):
        """Intent file missing state field -> load_all_ambiguous raises ValueError."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        _write_intent_file(intent_dir, "b-no-state", {
            "_schema": _get_schema(),
            "binding_id": "b-no-state",
            # missing state
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        with pytest.raises(ValueError):
            wrapper.load_all_ambiguous()

    def test_one_malformed_among_valid_prevents_recovery(self, tmp_path):
        """One malformed file among valid AMBIGUOUS files -> ValueError raised."""
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        _write_intent_file(intent_dir, "b-good", {
            "_schema": _get_schema(),
            "binding_id": "b-good",
            "state": AMBIGUOUS,
            "catalog_id": "cat", "operation_id": "op",
            "method": "POST", "path": "/x",
        })
        (intent_dir / "bad.intent.json").write_bytes(b"\x00\x01\x02")

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        with pytest.raises(ValueError):
            wrapper.load_all_ambiguous()

    def test_valid_files_with_no_dispatching_returns_empty(self, tmp_path):
        """All valid COMPLETED files -> load_all_ambiguous returns empty list."""
        from core.dispatch_intent_engine import DispatchIntentEngine, COMPLETED

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        _write_intent_file(intent_dir, "b-done-1", {
            "_schema": _get_schema(),
            "binding_id": "b-done-1",
            "state": COMPLETED,
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        result = wrapper.load_all_ambiguous()
        assert result == []

    def test_malformed_file_prevents_dispatch_recovery_readiness_in_controller(self, tmp_path):
        """
        Malformed intent file causes _scan_ambiguous_dispatch_intents to
        set _dispatch_recovery_ready=False on the controller.
        """
        from core.dispatch_intent_engine import DispatchIntentEngine

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        (intent_dir / "bad.intent.json").write_bytes(b"\xff\xfe{bad}")

        engine = DispatchIntentEngine(_FakeEngine(), tmp_path)
        ctrl = _make_test_controller()
        ctrl._scan_ambiguous_dispatch_intents(engine)

        assert ctrl._dispatch_recovery_ready is False
        assert ctrl._dispatch_recovery_failure_reason


# ---------------------------------------------------------------------------
# Fix C (extra): scan_intent_directory categorization
# ---------------------------------------------------------------------------

class TestPhase25D4H_ScanIntentDirectory:
    """Tests for the scan_intent_directory() categorization helper."""

    def test_scan_empty_dir_returns_all_empty(self, tmp_path):
        """No intent files -> all categories empty."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        (tmp_path / "dispatch_intents").mkdir(parents=True, exist_ok=True)
        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        result = wrapper.scan_intent_directory()

        assert result["dispatching"] == []
        assert result["ambiguous"] == []
        assert result["completed"] == []
        assert result["failed"] == []
        assert result["malformed"] == []

    def test_scan_categorizes_states_correctly(self, tmp_path):
        """One file per state -> each lands in correct category."""
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING, AMBIGUOUS, COMPLETED

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        _write_intent_file(intent_dir, "b-dispatching", {
            "_schema": _get_schema(), "binding_id": "b-dispatching", "state": DISPATCHING,
        })
        _write_intent_file(intent_dir, "b-ambiguous", {
            "_schema": _get_schema(), "binding_id": "b-ambiguous", "state": AMBIGUOUS,
            "catalog_id": "x", "operation_id": "y", "method": "GET", "path": "/p",
        })
        _write_intent_file(intent_dir, "b-completed", {
            "_schema": _get_schema(), "binding_id": "b-completed", "state": COMPLETED,
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        result = wrapper.scan_intent_directory()

        assert any(r.get("binding_id") == "b-dispatching" for r in result["dispatching"])
        assert any(r.get("binding_id") == "b-ambiguous" for r in result["ambiguous"])
        assert any(r.get("binding_id") == "b-completed" for r in result["completed"])

    def test_scan_detects_truncated_json(self, tmp_path):
        """Truncated JSON -> malformed category."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        (intent_dir / "truncated.intent.json").write_text('{"binding_id": "x"', encoding="utf-8")

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        result = wrapper.scan_intent_directory()
        assert len(result["malformed"]) >= 1

    def test_scan_detects_unknown_state(self, tmp_path):
        """Unknown state -> malformed category."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        _write_intent_file(intent_dir, "b-weird", {
            "_schema": _get_schema(),
            "binding_id": "b-weird",
            "state": "WEIRD_UNKNOWN_STATE_XYZ",
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        result = wrapper.scan_intent_directory()
        assert len(result["malformed"]) >= 1

    def test_scan_detects_unsupported_schema(self, tmp_path):
        """Unsupported _schema -> malformed category."""
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        _write_intent_file(intent_dir, "b-old-schema", {
            "_schema": "legacy-v0.0.0",
            "binding_id": "b-old-schema",
            "state": AMBIGUOUS,
        })

        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)
        result = wrapper.scan_intent_directory()
        assert len(result["malformed"]) >= 1

    def test_scan_raises_on_directory_error(self, tmp_path):
        """Directory listing error -> scan_intent_directory raises OSError."""
        from core.dispatch_intent_engine import DispatchIntentEngine

        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        wrapper = DispatchIntentEngine(_FakeEngine(), tmp_path)

        # Patch Path.glob to simulate an OS-level error on directory listing
        with patch.object(Path, "glob", side_effect=OSError("permission denied")):
            with pytest.raises(OSError):
                wrapper.scan_intent_directory()


# ---------------------------------------------------------------------------
# Fix D: Duplicate DISPATCHING protection
# ---------------------------------------------------------------------------

class TestPhase25D4H_FixD_DuplicateDispatchingProtection:
    """
    Fix D: A pre-existing DISPATCHING record must block a second execute(),
    returning INTERNAL_ERROR without calling the underlying engine.
    """

    def test_existing_dispatching_blocks_execute(self, tmp_path):
        """Pre-written DISPATCHING record -> execute returns INTERNAL_ERROR."""
        from core.dispatch_intent_engine import DispatchIntentEngine, DISPATCHING
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        b_id = "bid-in-progress"

        _write_intent_file(intent_dir, b_id, {
            "_schema": _get_schema(),
            "binding_id": b_id,
            "state": DISPATCHING,
            "dispatched_at": time.time() - 1,
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        result = wrapper.execute(_FakeRequest(binding_id=b_id))

        assert result.outcome == ExecutionOutcome.INTERNAL_ERROR, (
            f"DISPATCHING must block; got {result.outcome!r}"
        )
        assert len(fake_engine.calls) == 0, "Engine must NOT be called"

    def test_no_existing_record_allows_execute(self, tmp_path):
        """No intent file -> execute proceeds normally."""
        from core.dispatch_intent_engine import DispatchIntentEngine
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        result = wrapper.execute(_FakeRequest(binding_id="bid-fresh"))

        assert result.outcome == ExecutionOutcome.SUCCESS
        assert len(fake_engine.calls) == 1

    def test_completed_record_does_not_block(self, tmp_path):
        """COMPLETED intent -> execute proceeds (normal lifecycle)."""
        from core.dispatch_intent_engine import DispatchIntentEngine, COMPLETED
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        b_id = "bid-completed"
        _write_intent_file(intent_dir, b_id, {
            "_schema": _get_schema(),
            "binding_id": b_id,
            "state": COMPLETED,
            "dispatched_at": time.time() - 60,
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        result = wrapper.execute(_FakeRequest(binding_id=b_id))

        assert result.outcome == ExecutionOutcome.SUCCESS
        assert len(fake_engine.calls) == 1

    def test_ambiguous_record_blocks_execute_with_internal_error(self, tmp_path):
        """AMBIGUOUS intent -> execute returns INTERNAL_ERROR."""
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)
        b_id = "bid-ambiguous"
        _write_intent_file(intent_dir, b_id, {
            "_schema": _get_schema(),
            "binding_id": b_id,
            "state": AMBIGUOUS,
            "catalog_id": "x", "operation_id": "y", "method": "GET", "path": "/z",
        })

        wrapper = DispatchIntentEngine(fake_engine, tmp_path)
        result = wrapper.execute(_FakeRequest(binding_id=b_id))

        assert result.outcome == ExecutionOutcome.INTERNAL_ERROR
        assert len(fake_engine.calls) == 0

    def test_second_execute_different_binding_after_first_succeeds(self, tmp_path):
        """Two independent executes with different binding_ids both succeed."""
        from core.dispatch_intent_engine import DispatchIntentEngine
        from core.external_api.execution_models import ExecutionOutcome

        fake_engine = _FakeEngine()
        wrapper = DispatchIntentEngine(fake_engine, tmp_path)

        r1 = wrapper.execute(_FakeRequest(binding_id="bid-first"))
        assert r1.outcome == ExecutionOutcome.SUCCESS

        r2 = wrapper.execute(_FakeRequest(binding_id="bid-second"))
        assert r2.outcome == ExecutionOutcome.SUCCESS
        assert len(fake_engine.calls) == 2


# ---------------------------------------------------------------------------
# Fix E: Approval recovery readiness
# ---------------------------------------------------------------------------

class TestPhase25D4H_FixE_ApprovalRecoveryReadiness:
    """
    Fix E: _approval_recovery_ready starts False; set True only after
    _detect_stranded_approval_states() completes without error.
    """

    def test_approval_recovery_ready_true_when_no_approval_store(self):
        """No ApprovalStateStore -> trivially ready (nothing to reconcile)."""
        ctrl = _make_test_controller()
        # With no plan_store, _approval_state_store is None -> trivially ready
        assert ctrl._approval_recovery_ready is True

    def test_approval_recovery_ready_true_after_clean_scan(self):
        """ASS with only PLAN_UPDATED records -> ready=True, nothing stranded."""
        ass = MagicMock()
        ass.load_all_for_plan.return_value = [
            {"state": "PLAN_UPDATED", "plan_id": "p1", "binding_id": "b1", "step_id": "s1"},
            {"state": "PLAN_UPDATED", "plan_id": "p2", "binding_id": "b2", "step_id": "s2"},
        ]
        ctrl = _make_test_controller()
        _inject_ass_and_rescan(ctrl, ass)

        assert ctrl._approval_recovery_ready is True
        assert ctrl._stranded_plan_ids == set()

    def test_approval_recovery_ready_false_on_scan_exception(self):
        """ASS.load_all_for_plan() raises -> _approval_recovery_ready=False."""
        ass = MagicMock()
        ass.load_all_for_plan.side_effect = RuntimeError("disk read error")
        ctrl = _make_test_controller()
        _inject_ass_and_rescan(ctrl, ass)

        assert ctrl._approval_recovery_ready is False
        assert ctrl._approval_recovery_failure_reason

    def test_approval_recovery_ready_false_when_dcs_raises(self):
        """PENDING_CONSUME + DCS raises -> approval_recovery_ready=False."""
        dcs = MagicMock()
        dcs.load.side_effect = OSError("DCS file gone")
        ass = MagicMock()
        ass.load_all_for_plan.return_value = [{
            "state": "PENDING_CONSUME",
            "plan_id": "plan-Q", "binding_id": "bid-Q", "step_id": "step-Q",
        }]
        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert ctrl._approval_recovery_ready is False
        assert "bid-Q" in ctrl._approval_recovery_failure_reason

    def test_approval_recovery_failure_reason_set_on_failure(self):
        """Failure reason string must reference the exception."""
        ass = MagicMock()
        exc_msg = "intentional-test-error-xyz-phase25d4h"
        ass.load_all_for_plan.side_effect = ValueError(exc_msg)
        ctrl = _make_test_controller()
        _inject_ass_and_rescan(ctrl, ass)

        assert ctrl._approval_recovery_ready is False
        assert exc_msg in ctrl._approval_recovery_failure_reason

    def test_approval_recovery_ready_independent_of_dispatch_recovery(self):
        """_approval_recovery_ready and _dispatch_recovery_ready are independent."""
        # Make approval NOT ready
        ass = MagicMock()
        ass.load_all_for_plan.side_effect = RuntimeError("approval scan failed")
        ctrl = _make_test_controller()
        _inject_ass_and_rescan(ctrl, ass)

        assert ctrl._approval_recovery_ready is False

        # Install a working dispatch engine -> dispatch becomes ready
        mock_die = MagicMock()
        mock_die.load_all_ambiguous.return_value = []
        ctrl._scan_ambiguous_dispatch_intents(mock_die)

        # Dispatch should now be ready; approval must still be False
        assert ctrl._dispatch_recovery_ready is True
        assert ctrl._approval_recovery_ready is False

    def test_multiple_pending_consume_one_dcs_error_blocks_recovery(self):
        """
        Three PENDING_CONSUME records; last DCS lookup raises.
        _approval_recovery_ready must be False even though two succeeded.
        """
        call_count = [0]

        def load_side_effect(binding_id):
            call_count[0] += 1
            if binding_id == "bid-fail":
                raise RuntimeError("DCS error for bid-fail")
            cr = MagicMock()
            cr.is_consumed = False
            cr.is_cancelled = False
            cr.check_expired = MagicMock(return_value=False)
            return cr

        dcs = MagicMock()
        dcs.load.side_effect = load_side_effect

        ass = MagicMock()
        ass.load_all_for_plan.return_value = [
            {"state": "PENDING_CONSUME", "plan_id": "p1", "binding_id": "bid-ok1", "step_id": "s1"},
            {"state": "PENDING_CONSUME", "plan_id": "p2", "binding_id": "bid-ok2", "step_id": "s2"},
            {"state": "PENDING_CONSUME", "plan_id": "p3", "binding_id": "bid-fail", "step_id": "s3"},
        ]

        ctrl = _make_test_controller(durable_confirmation_store=dcs)
        _inject_ass_and_rescan(ctrl, ass, dcs=dcs)

        assert ctrl._approval_recovery_ready is False
        # p1 and p2 were fine (unconsumed) -> not stranded
        assert "p1" not in ctrl._stranded_plan_ids
        assert "p2" not in ctrl._stranded_plan_ids


# ---------------------------------------------------------------------------
# Integration: Operation key format and all three dispatch layers
# ---------------------------------------------------------------------------

class TestPhase25D4H_Integration:
    """Integration tests verifying Fix A, Fix D, and binding-level AMBIGUOUS together."""

    def test_operation_key_format_is_pipe_delimited(self):
        """_compute_operation_key returns a pipe-delimited 4-part string."""
        from core.dispatch_intent_engine import _compute_operation_key

        req = _FakeRequest(
            binding_id="b", catalog_id="my-catalog",
            operation_id="search-items", method="GET", path="/items/search",
        )
        key = _compute_operation_key(req)
        parts = key.split("|")
        assert len(parts) == 4, f"Expected 4 pipe-separated parts, got: {key!r}"
        assert parts[0] == "my-catalog"
        assert parts[1] == "search-items"
        assert parts[2] == "GET"
        assert parts[3] == "/items/search"

    def test_three_layers_of_protection_all_block_independently(self, tmp_path):
        """
        Each protection layer independently blocks execute with INTERNAL_ERROR.
        Layer 1: AMBIGUOUS by binding_id.
        Layer 2: DISPATCHING (Fix D).
        Layer 3: Op-level AMBIGUOUS via different binding_id (Fix A).
        """
        from core.dispatch_intent_engine import DispatchIntentEngine, AMBIGUOUS, DISPATCHING
        from core.external_api.execution_models import ExecutionOutcome

        schema = _get_schema()
        intent_dir = tmp_path / "dispatch_intents"
        intent_dir.mkdir(parents=True, exist_ok=True)

        # --- Layer 1: AMBIGUOUS by binding_id ---
        eng1 = _FakeEngine()
        _write_intent_file(intent_dir, "bid-layer1", {
            "_schema": schema, "binding_id": "bid-layer1",
            "state": AMBIGUOUS,
            "catalog_id": "c", "operation_id": "o", "method": "POST", "path": "/l1",
        })
        w1 = DispatchIntentEngine(eng1, tmp_path)
        r1 = w1.execute(_FakeRequest(binding_id="bid-layer1"))
        assert r1.outcome == ExecutionOutcome.INTERNAL_ERROR
        assert len(eng1.calls) == 0

        # --- Layer 2: DISPATCHING by binding_id (Fix D) ---
        with tempfile.TemporaryDirectory() as td2:
            td2_path = Path(td2)
            id2 = td2_path / "dispatch_intents"
            id2.mkdir()
            _write_intent_file(id2, "bid-layer2", {
                "_schema": schema, "binding_id": "bid-layer2", "state": DISPATCHING,
                "dispatched_at": time.time() - 1,
            })
            eng2 = _FakeEngine()
            w2 = DispatchIntentEngine(eng2, td2_path)
            r2 = w2.execute(_FakeRequest(binding_id="bid-layer2"))
        assert r2.outcome == ExecutionOutcome.INTERNAL_ERROR
        assert len(eng2.calls) == 0

        # --- Layer 3: Op-level AMBIGUOUS (Fix A) — different binding, same op ---
        with tempfile.TemporaryDirectory() as td3:
            td3_path = Path(td3)
            id3 = td3_path / "dispatch_intents"
            id3.mkdir()
            _write_intent_file(id3, "bid-original", {
                "_schema": schema, "binding_id": "bid-original",
                "state": AMBIGUOUS,
                "catalog_id": "c", "operation_id": "o", "method": "POST", "path": "/layer3",
            })
            eng3 = _FakeEngine()
            w3 = DispatchIntentEngine(eng3, td3_path)
            r3 = w3.execute(_FakeRequest(
                binding_id="bid-new-different",
                catalog_id="c", operation_id="o", method="POST", path="/layer3",
            ))
        assert r3.outcome == ExecutionOutcome.INTERNAL_ERROR, (
            f"Op-level AMBIGUOUS must block new binding for same op; got {r3.outcome!r}"
        )
        assert len(eng3.calls) == 0
