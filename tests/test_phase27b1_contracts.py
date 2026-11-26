"""
tests/test_phase27b1_contracts.py
==================================
Unit tests for Phase 27B.1 M0 core UIA contracts (`core/uia_contracts.py`).
"""

from __future__ import annotations

import ctypes
import dataclasses

import pytest

from core.cancellation import CancellationToken, EmergencyStop
from core.durable_confirmation_store import DurableConfirmationStore
from core.skills.base import SkillContext
from core.uia_contracts import (
    AuthContext,
    MutationDispatchState,
    PROTOCOL_VERSION,
    UIAContractError,
    UIAIPCSerializationError,
    UIALocator,
    UIAOperationRequest,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
    select_unique_match,
)


def test_request_and_result_serialization_round_trip():
    loc = UIALocator(
        hwnd=12345,
        pid=999,
        process_name="notepad.exe",
        expected_window_title="Untitled - Notepad",
        automation_id="AddButton",
        control_type=50000,
        element_name="Add New Tab",
        class_name="Button",
        parent_scope=UIALocator(hwnd=12345, automation_id="TabBand"),
        runtime_id=[42, 12345, 7],
        require_unique=True,
    )
    req = UIAOperationRequest.create(
        operation_type="invoke_element",
        control_pattern=UIAPatternType.INVOKE,
        locator=loc,
        arguments={"timeout_hint": 1000},
        deadline_ms=3000,
        verify_state_after=True,
        request_id="req-001",
        operation_id="op-001",
    )
    raw = req.to_json()
    restored = UIAOperationRequest.from_json(raw)
    assert restored == req
    assert restored.protocol_version == PROTOCOL_VERSION
    assert restored.locator.parent_scope is not None
    assert restored.locator.parent_scope.automation_id == "TabBand"

    res = UIAOperationResult(
        request_id="req-001",
        operation_id="op-001",
        status=UIAOperationStatus.SUCCESS,
        may_have_mutated=True,
        requires_reinspection=False,
        element_info={"name": "Add New Tab", "control_type": "Button"},
        verified_state={"invoked": True},
        execution_ms=14.5,
    )
    assert res.element_info["is_untrusted"] is True
    res_round = UIAOperationResult.from_dict(res.to_dict())
    assert res_round.status == UIAOperationStatus.SUCCESS
    assert res_round.verified_state == {"invoked": True}
    assert res_round.element_info["is_untrusted"] is True


def test_request_immutability():
    req = UIAOperationRequest.create(
        operation_type="set_focus",
        control_pattern=UIAPatternType.FOCUS,
        locator=UIALocator(hwnd=1, automation_id="btn"),
    )
    with pytest.raises(dataclasses.FrozenInstanceError):
        req.operation_type = "invoke_element"  # type: ignore[misc]


def test_schema_rejection_missing_and_unknown_fields():
    req = UIAOperationRequest.create(
        operation_type="set_focus",
        control_pattern=UIAPatternType.FOCUS,
        locator=UIALocator(hwnd=1, automation_id="btn"),
    )
    d = req.to_dict()

    for key in ("request_id", "operation_id", "control_pattern", "locator", "protocol_version"):
        bad = dict(d)
        del bad[key]
        with pytest.raises(UIAContractError):
            UIAOperationRequest.from_dict(bad)

    with pytest.raises(UIAContractError):
        bad_ver = dict(d)
        bad_ver["protocol_version"] = "27a"
        UIAOperationRequest.from_dict(bad_ver)

    with pytest.raises(UIAContractError):
        extra = dict(d)
        extra["unexpected"] = 123
        UIAOperationRequest.from_dict(extra)

    with pytest.raises(UIAContractError):
        UIAOperationResult.from_dict({"request_id": "r1"})


def test_may_have_mutated_and_success_invariants():
    with pytest.raises(UIAContractError, match="INDETERMINATE"):
        UIAOperationResult(
            request_id="r1",
            operation_id="o1",
            status=UIAOperationStatus.INDETERMINATE,
            may_have_mutated=False,
            requires_reinspection=True,
        )

    ok_indet = UIAOperationResult(
        request_id="r1",
        operation_id="o1",
        status=UIAOperationStatus.INDETERMINATE,
        may_have_mutated=True,
        requires_reinspection=True,
        last_known_state=MutationDispatchState.MUTATION_DISPATCHED.value,
    )
    assert ok_indet.may_have_mutated is True

    with pytest.raises(UIAContractError, match="verified_state"):
        UIAOperationResult(
            request_id="r1",
            operation_id="o1",
            status=UIAOperationStatus.SUCCESS,
            may_have_mutated=False,
            requires_reinspection=False,
            verified_state=None,
        )


def test_locator_ambiguity_with_require_unique_true():
    loc_strict = UIALocator(hwnd=100, element_name="OK", require_unique=True)
    chosen, status, msg = select_unique_match(["elem1", "elem2"], loc_strict)
    assert chosen is None
    assert status == UIAOperationStatus.AMBIGUOUS_ELEMENT
    assert "require_unique=True" in (msg or "")

    # Even if index is accidentally supplied, require_unique=True must still reject >1 matches
    loc_strict_idx = UIALocator(hwnd=100, element_name="OK", index=0, require_unique=True)
    chosen2, status2, _ = select_unique_match(["elem1", "elem2"], loc_strict_idx)
    assert chosen2 is None
    assert status2 == UIAOperationStatus.AMBIGUOUS_ELEMENT

    # Explicit opt-out with index disambiguates
    loc_indexed = UIALocator(hwnd=100, element_name="OK", index=1, require_unique=False)
    chosen3, status3, _ = select_unique_match(["elem1", "elem2"], loc_indexed)
    assert chosen3 == "elem2"
    assert status3 is None


def test_auth_context_and_governance_objects_never_enter_ipc(tmp_path):
    auth = AuthContext(
        binding_id="b-1",
        operation_fingerprint="fp-1",
        confirmation_token="tok-secret",
    )
    with pytest.raises(UIAIPCSerializationError):
        auth.to_dict()

    forbidden_objects = [
        ("auth", auth),
        ("token", CancellationToken()),
        ("estop", EmergencyStop()),
        ("store", DurableConfirmationStore(data_dir=tmp_path / "dcs")),
        ("ctx", SkillContext(runtime=None)),
        ("com_ptr", ctypes.c_void_p(0x1234)),
    ]
    for label, obj in forbidden_objects:
        with pytest.raises(UIAIPCSerializationError):
            UIAOperationRequest.create(
                operation_type="invoke_element",
                control_pattern=UIAPatternType.INVOKE,
                locator=UIALocator(hwnd=1, automation_id="btn"),
                arguments={label: obj},
            )


def test_status_enum_and_dispatch_states():
    expected_statuses = {
        "SUCCESS",
        "FAILED",
        "UNSUPPORTED_PATTERN",
        "ELEMENT_NOT_FOUND",
        "AMBIGUOUS_ELEMENT",
        "STALE_ELEMENT",
        "ACCESS_DENIED",
        "CONFIRMATION_REQUIRED",
        "CANCELLED",
        "EMERGENCY_STOP",
        "TIMEOUT",
        "INDETERMINATE",
        "TARGET_UNAVAILABLE",
    }
    assert {s.value for s in UIAOperationStatus} == expected_statuses

    expected_states = [
        "RECEIVED",
        "VALIDATED",
        "PREPARED",
        "AUTHORIZED",
        "MUTATION_DISPATCH_ARMED",
        "MUTATION_DISPATCHED",
        "COM_RETURNED",
        "STATE_VERIFIED",
        "COMPLETED",
    ]
    assert [s.value for s in MutationDispatchState] == expected_states
