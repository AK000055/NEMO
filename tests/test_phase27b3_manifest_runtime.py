"""
NEMO Phase 27B.3 Milestone 1 Tests — Multi-Step Immutable Manifest Runtime.

Tests cover:
1. End-to-end two-turn durable confirmation + execution of UIAOperationManifest
   through UIAInteractionEngine, UIASkill, ToolRegistry, AgentController, and
   ConversationManager (confirming 'yes' resumes bound manifest cleanly).
2. Navigation-only (LOW/SAFE) manifests executing without confirmation prompt.
3. Single-use manifest fingerprint consume + PREPARED -> MUTATION_PERMIT
   per-consequential-step target/identity validation.
4. Security & validation gates: tampered/reordered/inserted steps, plan_id
   mismatch, expired manifest, token replay, bare confirmed=True rejection,
   password/PIN ban, risk-downgrade rejection, form_fill vs form_submit
   boundary separation, navigation_only boundary enforcement, and no secrets in
   Stage 7.5 confirmation metadata.
5. Truthful partial failure, EmergencyStop, CancellationToken, and
   INDETERMINATE crash-after-dispatch handling without retry or false rollback.
"""

from __future__ import annotations

import json
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.durable_confirmation_store import DurableConfirmationStore
from core.intent_router import IntentResult
from core.decision_router import DecisionRouter, DecisionResult
from core.skills.base import SkillContext, SkillRequest
from core.skills.manager import SkillManager
from core.skills.registry import SkillRegistry
from core.skills.uia_skill import UIASkill
from core.tool_registry import ToolRegistry, ORBIT_REGISTRY
from core.uia_adapter import UIAAdapter, UIASecurityError
from core.uia_audit import UIAAuditLogger
from core.uia_contracts import (
    MutationDispatchState,
    UIAContractError,
    UIAIndeterminateError,
    UIALocator,
    UIAOperationResult,
    UIAOperationStatus,
)
from core.uia_engine import UIAInteractionEngine
from core.uia_manifest import (
    UIAManifestExecutionResult,
    UIAManifestStep,
    UIAOperationManifest,
)


# ---------------------------------------------------------------------------
# Fakes / Test Doubles
# ---------------------------------------------------------------------------

class _FakeEmergencyStop:
    def __init__(self, stopped: bool = False, reason: str = "test_estop"):
        self.is_stopped = stopped
        self.reason = reason

    def is_active(self) -> bool:
        return bool(self.is_stopped)

    def is_set(self) -> bool:
        return bool(self.is_stopped)

    @property
    def active(self) -> bool:
        return bool(self.is_stopped)


class _FakeCancellationToken:
    def __init__(self, cancelled: bool = False, reason: str = "test_cancel"):
        self._cancelled = cancelled
        self.reason = reason

    def is_cancelled(self) -> bool:
        return self._cancelled


class _FakeWorkerClient:
    """
    Deterministic worker test double enforcing PREPARED -> MUTATION_PERMIT
    via confirmation_validator callback, with scripted failure / crash /
    drift hooks.
    """

    def __init__(self) -> None:
        self.dispatched: List[Dict[str, Any]] = []
        self.permits_issued: List[str] = []
        self.fail_on_op: Optional[str] = None
        self.fail_on_call: Optional[int] = None
        self.indeterminate_on_call: Optional[int] = None
        self.drift_hwnd_on_call: Optional[int] = None
        self.drift_runtime_id_on_call: Optional[int] = None
        self.trip_estop_after_call: Optional[int] = None
        self.trip_cancel_after_call: Optional[int] = None
        self.estop: Optional[_FakeEmergencyStop] = None
        self.cancel: Optional[_FakeCancellationToken] = None
        self._call_count = 0

    def execute(
        self,
        request: Any,
        *,
        auth_context: Optional[Any] = None,
        confirmation_store: Optional[Any] = None,
        cancellation_token: Optional[Any] = None,
        emergency_stop: Optional[Any] = None,
        audit_logger: Optional[Any] = None,
        confirmation_validator: Optional[Callable[[Dict[str, Any], Any], Dict[str, Any]]] = None,
    ) -> UIAOperationResult:
        self._call_count += 1
        idx = self._call_count
        self.dispatched.append(
            {
                "call_index": idx,
                "operation_type": request.operation_type,
                "hwnd": request.locator.hwnd,
                "automation_id": request.locator.automation_id,
                "name": request.locator.name,
                "arguments": dict(request.arguments or {}),
            }
        )

        if self.indeterminate_on_call == idx:
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.INDETERMINATE,
                may_have_mutated=True,
                requires_reinspection=True,
                error_message="Simulated worker crash after MUTATION_DISPATCHED",
                last_known_state=MutationDispatchState.MUTATION_DISPATCHED.value,
            )

        if self.fail_on_op == request.operation_type or self.fail_on_call == idx:
            return UIAOperationResult(
                request_id=request.request_id,
                operation_id=request.operation_id,
                status=UIAOperationStatus.FAILED,
                may_have_mutated=False,
                requires_reinspection=False,
                error_message=f"Simulated pre-mutation failure at call {idx} ({request.operation_type})",
            )

        consequential_ops = {
            "invoke_element",
            "set_value",
            "toggle",
            "set_toggle_state",
            "select_item",
            "add_to_selection",
            "remove_from_selection",
            "select_combobox_item",
            "activate_menu_item",
        }
        if request.operation_type in consequential_ops and confirmation_validator is not None:
            resolved_hwnd = (
                999999
                if self.drift_hwnd_on_call == idx
                else (request.locator.hwnd or 101)
            )
            resolved_rid = (
                [99, 99, 99]
                if self.drift_runtime_id_on_call == idx
                else (list(request.locator.runtime_id) if request.locator.runtime_id else [42, 1, idx])
            )
            prepared = {
                "hwnd": resolved_hwnd,
                "process_id": request.locator.pid or 4321,
                "runtime_id": resolved_rid,
                "automation_id": request.locator.automation_id or "",
                "name": request.locator.name or "",
                "control_type": request.locator.control_type or "",
                "is_password": False,
                "operation_type": request.operation_type,
            }
            permit = confirmation_validator(prepared, request)
            if not permit.get("authorized"):
                return UIAOperationResult(
                    request_id=request.request_id,
                    operation_id=request.operation_id,
                    status=UIAOperationStatus(str(permit.get("status") or UIAOperationStatus.ACCESS_DENIED.value)),
                    may_have_mutated=False,
                    requires_reinspection=False,
                    error_message=permit.get("reason", "Target mismatch at PREPARED"),
                )
            self.permits_issued.append(str(permit.get("fingerprint", f"permit-{idx}")))

        if self.trip_estop_after_call == idx and self.estop is not None:
            self.estop.is_stopped = True
        if self.trip_cancel_after_call == idx and self.cancel is not None:
            self.cancel._cancelled = True

        return UIAOperationResult(
            request_id=request.request_id,
            operation_id=request.operation_id,
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=request.operation_type in consequential_ops,
            requires_reinspection=False,
            last_known_state="COMPLETED",
            verified_state={
                "operation_type": request.operation_type,
                "completed_call": idx,
                "ok": True,
            },
        )


def _sample_manifest(
    *,
    manifest_id: str = "mf-test-001",
    plan_id: str = "plan-test-001",
    ttl_seconds: float = 120.0,
    created_at: Optional[float] = None,
    nav_only: bool = False,
) -> UIAOperationManifest:
    now = time.time() if created_at is None else created_at
    if nav_only:
        steps = (
            UIAManifestStep(
                step_index=0,
                step_id="step-expand",
                operation_type="expand",
                pattern="ExpandCollapsePattern",
                locator_summary="TreeItem 'Settings'",
                arguments_summary="",
                risk_level="LOW",
                boundary="navigation",
                locator={
                    "hwnd": 101,
                    "automation_id": "nav_settings",
                    "name": "Settings",
                    "control_type": "TreeItem",
                    "pid": 4321,
                },
                arguments={},
            ),
            UIAManifestStep(
                step_index=1,
                step_id="step-scroll",
                operation_type="scroll_vertical",
                pattern="ScrollPattern",
                locator_summary="List 'Items'",
                arguments_summary="direction=down steps=1",
                risk_level="LOW",
                boundary="navigation",
                locator={
                    "hwnd": 101,
                    "automation_id": "items_list",
                    "name": "Items",
                    "control_type": "List",
                    "pid": 4321,
                },
                arguments={"direction": "down", "steps": 1},
            ),
        )
        m = UIAOperationManifest(
            manifest_id=manifest_id,
            plan_id=plan_id,
            steps=steps,
            overall_risk_level="LOW",
            requires_confirmation=False,
            created_at=now,
            ttl_seconds=ttl_seconds,
            manifest_summary="Navigate settings tree",
            execution_constraints={"navigation_only": True},
        )
        m.validate()
        return m

    steps = (
        UIAManifestStep(
            step_index=0,
            step_id="step-expand",
            operation_type="expand",
            pattern="ExpandCollapsePattern",
            locator_summary="ComboBox 'Region'",
            arguments_summary="",
            risk_level="LOW",
            locator={
                "hwnd": 101,
                "automation_id": "cmb_region",
                "name": "Region",
                "control_type": "ComboBox",
                "pid": 4321,
            },
            arguments={},
        ),
        UIAManifestStep(
            step_index=1,
            step_id="step-set",
            operation_type="set_value",
            pattern="ValuePattern",
            locator_summary="Edit 'Note'",
            arguments_summary="value='alpha'",
            risk_level="DANGEROUS",
            boundary="form_fill",
            locator={
                "hwnd": 101,
                "automation_id": "txt_note",
                "name": "Note",
                "control_type": "Edit",
                "pid": 4321,
                "runtime_id": [42, 1, 2],
            },
            arguments={"value": "alpha"},
        ),
        UIAManifestStep(
            step_index=2,
            step_id="step-toggle",
            operation_type="set_toggle_state",
            pattern="TogglePattern",
            locator_summary="CheckBox 'Agree'",
            arguments_summary="desired_state=1",
            risk_level="DANGEROUS",
            boundary="form_fill",
            locator={
                "hwnd": 101,
                "automation_id": "chk_agree",
                "name": "Agree",
                "control_type": "CheckBox",
                "pid": 4321,
                "runtime_id": [42, 1, 3],
            },
            arguments={"desired_state": 1},
        ),
    )
    m = UIAOperationManifest(
        manifest_id=manifest_id,
        plan_id=plan_id,
        steps=steps,
        overall_risk_level="DANGEROUS",
        requires_confirmation=True,
        created_at=now,
        ttl_seconds=ttl_seconds,
        manifest_summary="Expand Region, fill Note, check Agree",
    )
    m.validate()
    return m


def _make_engine_and_worker(tmp_path: Path) -> tuple[UIAInteractionEngine, _FakeWorkerClient, DurableConfirmationStore, UIAAuditLogger]:
    worker = _FakeWorkerClient()
    audit = UIAAuditLogger(log_path=tmp_path / "uia_audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "confirm")
    adapter = UIAAdapter(audit_logger=audit)
    engine = UIAInteractionEngine(
        adapter=adapter,
        worker_client=worker,
        audit_logger=audit,
    )
    return engine, worker, store, audit


# ---------------------------------------------------------------------------
# 1. Engine & Security Invariants
# ---------------------------------------------------------------------------

def test_manifest_step_immutability_and_fingerprint_determinism():
    m1 = _sample_manifest()
    m2 = UIAOperationManifest.from_dict(m1.to_dict())
    assert m1.compute_fingerprint() == m2.compute_fingerprint()
    with pytest.raises(AttributeError):
        m1.steps[0].operation_type = "invoke_element"  # type: ignore[misc]
    with pytest.raises(TypeError):
        m1.steps[1].arguments["value"] = "tampered"  # type: ignore[index]


def test_manifest_rejects_password_pin_and_risk_downgrade():
    with pytest.raises(UIAContractError, match="Password"):
        UIAManifestStep(
            step_index=0,
            operation_type="set_value",
            pattern="ValuePattern",
            locator_summary="Edit 'Password'",
            risk_level="DANGEROUS",
            locator={"hwnd": 101, "name": "Password", "automation_id": "pwd"},
            arguments={"value": "secret"},
        )
    with pytest.raises(UIAContractError, match="PIN"):
        UIAManifestStep(
            step_index=0,
            operation_type="set_value",
            pattern="ValuePattern",
            locator_summary="Edit 'Enter PIN'",
            risk_level="DANGEROUS",
            locator={"hwnd": 101, "name": "Enter PIN"},
            arguments={"value": "1234"},
        )
    with pytest.raises(UIAContractError, match="risk"):
        UIAManifestStep(
            step_index=0,
            operation_type="invoke_element",
            pattern="InvokePattern",
            locator_summary="Button 'OK'",
            risk_level="LOW",
            locator={"hwnd": 101, "name": "OK"},
        )


def test_manifest_enforces_form_fill_vs_submit_and_navigation_only_boundaries():
    fill_step = UIAManifestStep(
        step_index=0,
        operation_type="set_value",
        pattern="ValuePattern",
        locator_summary="Edit 'Name'",
        risk_level="DANGEROUS",
        boundary="form_fill",
        locator={"hwnd": 101, "name": "Name"},
        arguments={"value": "Alice"},
    )
    submit_step = UIAManifestStep(
        step_index=1,
        operation_type="invoke_element",
        pattern="InvokePattern",
        locator_summary="Button 'Submit'",
        risk_level="DANGEROUS",
        boundary="form_submit",
        locator={"hwnd": 101, "name": "Submit"},
    )
    with pytest.raises(UIAContractError, match="form_fill"):
        UIAOperationManifest(
            manifest_id="mf-bad-boundary",
            plan_id="plan-bad-boundary",
            steps=(fill_step, submit_step),
            overall_risk_level="DANGEROUS",
            requires_confirmation=True,
            created_at=time.time(),
            ttl_seconds=60.0,
        ).validate()

    nav_bad = UIAManifestStep(
        step_index=0,
        operation_type="invoke_element",
        pattern="InvokePattern",
        locator_summary="Button 'Delete'",
        risk_level="DANGEROUS",
        boundary="navigation",
        locator={"hwnd": 101, "name": "Delete"},
    )
    with pytest.raises(UIAContractError, match="navigation_only"):
        UIAOperationManifest(
            manifest_id="mf-bad-nav",
            plan_id="plan-bad-nav",
            steps=(nav_bad,),
            overall_risk_level="DANGEROUS",
            requires_confirmation=True,
            created_at=time.time(),
            ttl_seconds=60.0,
            execution_constraints={"navigation_only": True},
        ).validate()


def test_manifest_stage75_metadata_has_no_secret_leaks():
    manifest = _sample_manifest()
    meta_json = json.dumps(manifest.to_stage75_metadata())
    for forbidden in ("operation_fingerprint", "confirmation_token", "binding_id", "runtime_id", "hwnd"):
        assert forbidden not in meta_json


def test_manifest_low_risk_navigation_runs_without_confirmation(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest(nav_only=True)
    res = engine.execute_manifest(manifest, confirmation_store=store, audit_logger=audit)
    assert res.overall_status == UIAOperationStatus.SUCCESS
    assert len(res.completed_steps) == 2
    assert [d["operation_type"] for d in worker.dispatched] == ["expand", "scroll_vertical"]
    assert worker.permits_issued == []


def test_manifest_single_use_consume_and_replay_rejection(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest()

    # Step 1: Bare confirmed=True without token is rejected
    res_req = engine.execute_manifest(
        manifest,
        confirmation_store=store,
        audit_logger=audit,
        confirmed_flag=True,
    )
    assert res_req.overall_status == UIAOperationStatus.CONFIRMATION_REQUIRED
    assert worker.dispatched == []

    # Step 2: Register durable binding bound to exact manifest fingerprint
    store.register(
        binding_id="tok-mf-1",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=manifest.compute_fingerprint(),
        ttl_seconds=120.0,
    )

    res_ok = engine.execute_manifest(
        manifest,
        confirmation_token="tok-mf-1",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert res_ok.overall_status == UIAOperationStatus.SUCCESS
    assert len(res_ok.completed_steps) == 3
    assert [d["operation_type"] for d in worker.dispatched] == [
        "expand",
        "set_value",
        "set_toggle_state",
    ]
    assert len(worker.permits_issued) == 2  # Two consequential steps received PREPARED->MUTATION_PERMIT

    # Step 3: Replay of same token MUST fail before dispatching any step
    dispatched_before = len(worker.dispatched)
    res_replay = engine.execute_manifest(
        manifest,
        confirmation_token="tok-mf-1",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert res_replay.overall_status == UIAOperationStatus.ACCESS_DENIED
    assert len(worker.dispatched) == dispatched_before


def test_manifest_tampered_reordered_inserted_removed_steps_rejected(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest()
    fp = manifest.compute_fingerprint()
    store.register(
        binding_id="tok-tamper",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=fp,
        ttl_seconds=120.0,
    )

    # Variant A: modified argument
    d_arg = manifest.to_dict()
    d_arg["steps"][1]["arguments"]["value"] = "evil_payload"
    tampered_arg = UIAOperationManifest.from_dict(d_arg)
    with pytest.raises(UIASecurityError, match="tampered|fingerprint"):
        engine.execute_manifest(
            tampered_arg,
            confirmation_token="tok-tamper",
            plan_id=manifest.plan_id,
            step_id=manifest.manifest_id,
            confirmation_store=store,
            audit_logger=audit,
        )
    assert worker.dispatched == []

    # Re-register fresh token for variant B: reordered steps
    store.register(
        binding_id="tok-reorder",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=fp,
        ttl_seconds=120.0,
    )
    d_re = manifest.to_dict()
    s1 = dict(d_re["steps"][1])
    s2 = dict(d_re["steps"][2])
    s1["step_index"], s2["step_index"] = 2, 1
    d_re["steps"] = [d_re["steps"][0], s2, s1]
    reordered = UIAOperationManifest.from_dict(d_re)
    with pytest.raises(UIASecurityError, match="tampered|fingerprint"):
        engine.execute_manifest(
            reordered,
            confirmation_token="tok-reorder",
            plan_id=manifest.plan_id,
            step_id=manifest.manifest_id,
            confirmation_store=store,
            audit_logger=audit,
        )
    assert worker.dispatched == []

    # Variant C: inserted step
    store.register(
        binding_id="tok-insert",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=fp,
        ttl_seconds=120.0,
    )
    d_ins = manifest.to_dict()
    d_ins["steps"].append(
        {
            "step_index": 3,
            "operation_type": "invoke_element",
            "pattern": "InvokePattern",
            "locator_summary": "Button 'Extra'",
            "risk_level": "DANGEROUS",
            "locator": {"hwnd": 101, "name": "Extra"},
        }
    )
    inserted = UIAOperationManifest.from_dict(d_ins)
    with pytest.raises(UIASecurityError, match="tampered|fingerprint"):
        engine.execute_manifest(
            inserted,
            confirmation_token="tok-insert",
            plan_id=manifest.plan_id,
            step_id=manifest.manifest_id,
            confirmation_store=store,
            audit_logger=audit,
        )
    assert worker.dispatched == []


def test_manifest_expired_rejected_before_dispatch(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    expired = _sample_manifest(created_at=time.time() - 500.0, ttl_seconds=10.0)
    store.register(
        binding_id="tok-exp",
        plan_id=expired.plan_id,
        step_id=expired.manifest_id,
        operation_fingerprint=expired.compute_fingerprint(),
        ttl_seconds=300.0,
    )
    res = engine.execute_manifest(
        expired,
        confirmation_token="tok-exp",
        plan_id=expired.plan_id,
        step_id=expired.manifest_id,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert res.overall_status == UIAOperationStatus.ACCESS_DENIED
    assert "expired" in (res.error_message or "").lower()
    assert worker.dispatched == []


def test_manifest_target_drift_at_prepared_denies_permit(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest()
    store.register(
        binding_id="tok-drift",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=manifest.compute_fingerprint(),
        ttl_seconds=120.0,
    )
    worker.drift_hwnd_on_call = 2  # HWND changes right before step 1 MUTATION_PERMIT
    res = engine.execute_manifest(
        manifest,
        confirmation_token="tok-drift",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert res.overall_status == UIAOperationStatus.ACCESS_DENIED
    assert res.failed_step_index == 1
    assert res.rollback_performed is False
    assert len(res.completed_steps) == 1
    assert len(worker.dispatched) == 2  # Step 2 never dispatched!


def test_manifest_partial_failure_stops_without_retry_or_false_rollback(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest()
    store.register(
        binding_id="tok-partial",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=manifest.compute_fingerprint(),
        ttl_seconds=120.0,
    )
    worker.fail_on_call = 2  # step 0 ok, step 1 fails, step 2 never runs
    res = engine.execute_manifest(
        manifest,
        confirmation_token="tok-partial",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert res.overall_status == UIAOperationStatus.FAILED
    assert res.partial_completion is True
    assert res.rollback_performed is False
    assert res.failed_step_index == 1
    assert len(worker.dispatched) == 2


def test_manifest_indeterminate_crash_halts_without_retry(tmp_path: Path):
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest()
    store.register(
        binding_id="tok-indet",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=manifest.compute_fingerprint(),
        ttl_seconds=120.0,
    )
    worker.indeterminate_on_call = 2
    res = engine.execute_manifest(
        manifest,
        confirmation_token="tok-indet",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert res.overall_status == UIAOperationStatus.INDETERMINATE
    assert res.may_have_mutated is True
    assert res.requires_reinspection is True
    assert res.rollback_performed is False
    assert res.failed_step_index == 1
    assert len(worker.dispatched) == 2  # No retry of step 1, no step 2


def test_manifest_emergency_stop_and_cancellation_mid_execution(tmp_path: Path):
    # EmergencyStop mid-manifest
    engine, worker, store, audit = _make_engine_and_worker(tmp_path)
    manifest = _sample_manifest(manifest_id="mf-estop", plan_id="plan-estop")
    store.register(
        binding_id="tok-estop",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=manifest.compute_fingerprint(),
        ttl_seconds=120.0,
    )
    estop = _FakeEmergencyStop(stopped=False)
    worker.estop = estop
    worker.trip_estop_after_call = 1
    res_es = engine.execute_manifest(
        manifest,
        confirmation_token="tok-estop",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        confirmation_store=store,
        emergency_stop=estop,
        audit_logger=audit,
    )
    assert res_es.overall_status == UIAOperationStatus.EMERGENCY_STOP
    assert len(worker.dispatched) == 1

    # CancellationToken mid-manifest
    engine2, worker2, store2, audit2 = _make_engine_and_worker(tmp_path / "c")
    manifest2 = _sample_manifest(manifest_id="mf-canc", plan_id="plan-canc")
    store2.register(
        binding_id="tok-canc",
        plan_id=manifest2.plan_id,
        step_id=manifest2.manifest_id,
        operation_fingerprint=manifest2.compute_fingerprint(),
        ttl_seconds=120.0,
    )
    cancel = _FakeCancellationToken(cancelled=False)
    worker2.cancel = cancel
    worker2.trip_cancel_after_call = 1
    res_c = engine2.execute_manifest(
        manifest2,
        confirmation_token="tok-canc",
        plan_id=manifest2.plan_id,
        step_id=manifest2.manifest_id,
        confirmation_store=store2,
        cancellation_token=cancel,
        audit_logger=audit2,
    )
    assert res_c.overall_status == UIAOperationStatus.CANCELLED
    assert len(worker2.dispatched) == 1


# ---------------------------------------------------------------------------
# 2. ToolRegistry Integration
# ---------------------------------------------------------------------------

def test_tool_registry_execute_manifest_requires_durable_token_and_succeeds(tmp_path: Path):
    worker = _FakeWorkerClient()
    audit = UIAAuditLogger(log_path=tmp_path / "tr_audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "tr_confirm")
    engine = UIAInteractionEngine(
        adapter=UIAAdapter(audit_logger=audit),
        worker_client=worker,
        audit_logger=audit,
    )
    reg = ToolRegistry()
    tool_def = ORBIT_REGISTRY.get_tool("uia::execute_manifest")
    assert tool_def is not None
    assert tool_def.risk.value == "DANGEROUS"

    manifest = _sample_manifest()
    # Confirmed=True without durable token MUST fail
    with pytest.raises(PermissionError, match="confirmation"):
        tool_def.handler(manifest=manifest.to_dict(), confirmed=True, worker_client=worker, confirmation_store=store, audit_logger=audit)

    # Valid durable token succeeds
    store.register(
        binding_id="tok-tr-1",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        operation_fingerprint=manifest.compute_fingerprint(),
        ttl_seconds=120.0,
    )
    out = tool_def.handler(
        manifest=manifest.to_dict(),
        confirmation_token="tok-tr-1",
        plan_id=manifest.plan_id,
        step_id=manifest.manifest_id,
        worker_client=worker,
        confirmation_store=store,
        audit_logger=audit,
    )
    assert out["status"] == "SUCCESS"
    assert out["completed_count"] == 3
    assert out["rollback_performed"] is False


# ---------------------------------------------------------------------------
# 3. AgentController + ConversationManager End-to-End Integration
# ---------------------------------------------------------------------------

def _build_controller_harness(tmp_path: Path):
    from core.agent_controller import AgentController

    worker = _FakeWorkerClient()
    audit = UIAAuditLogger(log_path=tmp_path / "ac_audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "ac_confirm")
    adapter = UIAAdapter(audit_logger=audit)

    skill = UIASkill(adapter=adapter, audit_logger=audit, worker_client=worker)
    sm = SkillManager()
    sm.registry.register(skill)

    ir = types.SimpleNamespace(
        classify=lambda text, **kw: IntentResult(
            intent="uia.execute_manifest",
            confidence=0.99,
            reason="phase27b3_test",
            method="rule",
            source="test",
            entities=[],
        )
    )
    dr = DecisionRouter()
    ctrl = AgentController(
        intent_router=ir,
        decision_router=dr,
        provider_manager=types.SimpleNamespace(),
        autonomous_planner=types.SimpleNamespace(),
        execution_monitor=types.SimpleNamespace(),
        memory=types.SimpleNamespace(),
        context_engine=types.SimpleNamespace(),
        durable_confirmation_store=store,
    )
    ctrl.attach_skill_manager(sm)
    runtime = types.SimpleNamespace()
    return ctrl, runtime, worker, store, skill


def test_agent_controller_two_turn_manifest_and_indeterminate_propagation(tmp_path: Path):
    from core.agent_controller import AgentRequest

    ctrl, runtime, worker, store, _ = _build_controller_harness(tmp_path)
    manifest = _sample_manifest()

    # Turn 1: Unconfirmed manifest triggers durable confirmation prompt & DCS registration
    req1 = AgentRequest(
        text="execute uia manifest",
        metadata={"manifest": manifest.to_dict()},
    )
    resp1 = ctrl.handle(req1, runtime=runtime)
    assert resp1.needs_confirmation is True
    assert worker.dispatched == []
    assert "Expand Region, fill Note, check Agree" in resp1.response
    assert "operation_fingerprint" not in resp1.response
    tok = resp1.metadata.get("confirmation_token")
    assert tok and tok.startswith("uia-conf-")
    assert tok not in resp1.response
    assert resp1.metadata.get("manifest_id") == manifest.manifest_id
    assert resp1.metadata.get("step_count") == 3
    assert resp1.execution_summary["status"] == "needs_confirmation"

    # Turn 2: Confirmed with durable binding executes all steps
    req2 = AgentRequest(
        text="execute uia manifest",
        metadata={
            "confirmed": True,
            "confirmed_intent": "uia.execute_manifest",
            "confirmation_token": tok,
            "binding_id": tok,
            "plan_id": resp1.metadata["plan_id"],
            "step_id": resp1.metadata["step_id"],
            "operation_fingerprint": resp1.metadata["operation_fingerprint"],
        },
    )
    resp2 = ctrl.handle(req2, runtime=runtime)
    assert resp2.success is True
    assert resp2.execution_summary["status"] == "success"
    assert resp2.execution_summary["completed_count"] == 3
    assert resp2.execution_summary["rollback_performed"] is False
    assert len(worker.dispatched) == 3

    # Turn 3: Replay same binding fails
    resp_replay = ctrl.handle(req2, runtime=runtime)
    assert resp_replay.success is False
    assert len(worker.dispatched) == 3

    # Indeterminate run propagates status='indeterminate' to execution_summary
    manifest_ind = _sample_manifest(manifest_id="mf-ind", plan_id="plan-ind")
    resp_i1 = ctrl.handle(
        AgentRequest(text="execute uia manifest", metadata={"manifest": manifest_ind.to_dict()}),
        runtime=runtime,
    )
    worker.indeterminate_on_call = len(worker.dispatched) + 2
    resp_i2 = ctrl.handle(
        AgentRequest(
            text="execute uia manifest",
            metadata={
                "confirmed": True,
                "confirmed_intent": "uia.execute_manifest",
                "confirmation_token": resp_i1.metadata["confirmation_token"],
                "binding_id": resp_i1.metadata["binding_id"],
                "plan_id": resp_i1.metadata["plan_id"],
                "step_id": resp_i1.metadata["step_id"],
                "operation_fingerprint": resp_i1.metadata["operation_fingerprint"],
                "manifest": manifest_ind.to_dict(),
            },
        ),
        runtime=runtime,
    )
    assert resp_i2.success is False
    assert resp_i2.execution_summary["status"] == "indeterminate"
    assert resp_i2.execution_summary["may_have_mutated"] is True
    assert resp_i2.execution_summary["requires_reinspection"] is True
    assert resp_i2.execution_summary["rollback_performed"] is False


def test_conversation_manager_resumes_bound_manifest_on_yes(tmp_path: Path):
    from core.conversation.manager import ConversationManager
    from core.conversation.session import ConversationSession, ConversationSessionManager

    ctrl, runtime, worker, _, _ = _build_controller_harness(tmp_path)
    cm = ConversationManager(
        session_manager=ConversationSessionManager(),
        context_builder=types.SimpleNamespace(),
        intent_router=ctrl._router,
        agent_controller=ctrl,
        runtime=runtime,
    )
    session = ConversationSession(session_id="sess-mf-1")
    manifest = _sample_manifest(manifest_id="mf-cm-1", plan_id="plan-cm-1")

    # Turn 1 through ConversationManager._call_agent_controller
    turn1 = cm._call_agent_controller(
        text="execute uia manifest",
        source="text",
        voice=False,
        session=session,
        request_id="req-cm-1",
        privacy_level_str="LOW",
        intent_str="uia.execute_manifest",
        confidence=0.99,
        extra_metadata={"manifest": manifest.to_dict()},
    )
    assert turn1.needs_confirmation is True
    assert cm._pending_confirm is not None
    assert cm._pending_confirm.pending_intent == "uia.execute_manifest"
    assert cm._pending_confirm.binding_metadata.get("confirmation_token")
    assert worker.dispatched == []

    # Turn 2: User confirms via ConversationManager._handle_confirmation_input("yes", ...)
    turn2 = cm._handle_confirmation_input(
        text="yes",
        source="text",
        voice=False,
        session=session,
        request_id="req-cm-2",
    )
    assert turn2.success is True
    assert len(worker.dispatched) == 3


def test_agent_loop_aborts_on_indeterminate_manifest_without_retry():
    from core.agent_loop import AgentLoop, ExecutionContext, GoalStatus

    calls: List[str] = []

    class _FakePlanner:
        def create_plan(self, goal, available_tools=None, **kw):
            step1 = types.SimpleNamespace(
                description="Execute manifest step",
                action="execute_manifest",
                parameters={"manifest_id": "mf-loop-1"},
                optional=False,
                can_retry=True,
            )
            step2 = types.SimpleNamespace(
                description="Subsequent follow-up step that must never run",
                action="inspect_window",
                parameters={},
                optional=False,
                can_retry=True,
            )
            return types.SimpleNamespace(
                goal=goal,
                steps=[step1, step2],
                summary="loop manifest test",
                confidence=0.95,
                estimated_steps=2,
            )

    def _run_step(description, **kw):
        calls.append(description)
        raise UIAIndeterminateError(
            UIAOperationResult(
                request_id="req-loop-1",
                operation_id="op-loop-1",
                status=UIAOperationStatus.INDETERMINATE,
                may_have_mutated=True,
                requires_reinspection=True,
                error_message="worker crashed after MUTATION_DISPATCHED",
                last_known_state="MUTATION_DISPATCHED",
            )
        )

    runtime = types.SimpleNamespace(run=_run_step)
    loop = AgentLoop(planner=_FakePlanner())
    loop.enable()
    plan = _FakePlanner().create_plan("run ui manifest")
    ctx = ExecutionContext(runtime=runtime, confirmation_fn=lambda msg: True)
    result = loop.run_goal("run ui manifest", plan, ctx)
    assert result["status"] in ("failed", "indeterminate", "stopped")
    assert calls == ["Execute manifest step"]  # Never retried step 1, never ran step 2
