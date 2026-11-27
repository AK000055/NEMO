"""
tests/test_phase27b2_toggle.py
=============================
Unit and governance tests for Phase 27B.2 TogglePattern:
  - COM definitions, property ID, vtable indices, capability probe
  - UIAPatternType.TOGGLE contract roundtrip
  - ToolRegistry risk classification: get_toggle_state SAFE, toggle & set_toggle_state DANGEROUS
  - TogglePatternHandler prepare, verify_state, transition-bound SHA-256 fingerprint
  - Durable-only confirmation enforcement (boolean confirmed=True rejected, TOCTOU state flip rejected)
  - Already-in-desired-state set_toggle_state succeeds as no-op WITHOUT consuming token
  - RadioButton without TogglePattern rejected with UNSUPPORTED_PATTERN
  - Worker two-phase PREPARED/INDETERMINATE no-retry invariants
"""

from __future__ import annotations

import pytest

from core.durable_confirmation_store import ConsumeOutcome, DurableConfirmationStore
from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import (
    UIAAdapter,
    UIAElementInfo,
    UIAPatternNotSupportedError,
    UIASecurityError,
    UIAWindowInfo,
)
from core.uia_com_defs import (
    IID_IUIAutomationTogglePattern,
    IUIAutomationTogglePatternVtbl,
    ToggleState,
    UIA_TogglePatternId,
    UIA_ToggleToggleStatePropertyId,
    UIACapabilityProbe,
)
from core.uia_contracts import (
    UIAIndeterminateError,
    UIALocator,
    UIAOperationRequest,
    UIAOperationResult,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_engine import TogglePatternHandler, UIAInteractionEngine


class _MockToggleBackend:
    def __init__(
        self,
        *,
        initial_state: int = int(ToggleState.OFF),
        cycle: tuple[int, ...] = (0, 1),
        has_toggle: bool = True,
        control_type: str = "CheckBox",
        automation_id: str = "chk_1",
    ) -> None:
        self.hwnd = 7001
        self.state = initial_state
        self.cycle = cycle
        self.has_toggle = has_toggle
        self.control_type = control_type
        self.automation_id = automation_id
        self.toggle_calls = 0

    def is_available(self) -> bool:
        return True

    def discover_windows(self, cancellation_token=None):
        return [
            UIAWindowInfo(
                hwnd=self.hwnd,
                process_id=3456,
                process_name="mock_app.exe",
                window_title="Mock Settings",
                class_name="MockDialog",
                is_visible=True,
                is_enabled=True,
                automation_id="SettingsWin",
                provenance={"is_untrusted": True},
            )
        ]

    def get_process_name(self, hwnd: int) -> str:
        return "mock_app.exe"

    def inspect_window_elements(self, hwnd: int, max_depth: int = 8, max_elements: int = 200):
        return [self.resolve_element(hwnd, None)]

    def resolve_element(self, hwnd: int, locator, cancellation_token=None):
        elem = UIAElementInfo(
            control_type=self.control_type,
            name="Enable Telemetry",
            automation_id=getattr(locator, "automation_id", None) or self.automation_id,
            class_name="Button",
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=["TogglePattern"] if self.has_toggle else ["SelectionItemPattern"],
            value=None,
            hwnd=hwnd,
            process_id=3456,
            depth=1,
        )
        object.__setattr__(elem, "toggle_state", self.state)
        object.__setattr__(elem, "process_name", "mock_app.exe")
        return elem

    def get_toggle_state(self, hwnd, locator, **_kw):
        return {"operation": "get_toggle_state", "toggle_state": self.state}

    def toggle(self, hwnd, locator, **_kw):
        pre = self.state
        self.toggle_calls += 1
        if pre in self.cycle:
            idx = (self.cycle.index(pre) + 1) % len(self.cycle)
            self.state = self.cycle[idx]
        else:
            self.state = self.cycle[0]
        return {
            "operation": "toggle",
            "toggle_state": self.state,
            "pre_toggle_state": pre,
            "toggles_executed": 1,
        }

    def set_toggle_state(self, hwnd, locator, *, desired_state: int, **_kw):
        pre = self.state
        if pre == desired_state:
            return {
                "operation": "set_toggle_state",
                "toggle_state": pre,
                "pre_toggle_state": pre,
                "desired_state": desired_state,
                "noop": True,
                "toggles_executed": 0,
            }
        executed = 0
        for _ in range(2):
            self.toggle(hwnd, locator)
            executed += 1
            if self.state == desired_state:
                break
        return {
            "operation": "set_toggle_state",
            "toggle_state": self.state,
            "pre_toggle_state": pre,
            "desired_state": desired_state,
            "noop": False,
            "toggles_executed": executed,
        }


class _MockToggleAdapter(UIAAdapter):
    def get_toggle_state(self, hwnd, locator, **kw):
        return self._backend.get_toggle_state(hwnd, locator, **kw)

    def toggle(self, hwnd, locator, **kw):
        return self._backend.toggle(hwnd, locator, **kw)

    def set_toggle_state(self, hwnd, locator, **kw):
        return self._backend.set_toggle_state(hwnd, locator, **kw)


def test_toggle_com_defs_contract_and_risk_tiers():
    assert UIA_TogglePatternId == 10015
    assert UIA_ToggleToggleStatePropertyId == 30086
    assert str(IID_IUIAutomationTogglePattern).upper() == "{94CF8058-9B8D-4AB9-8BFD-4CD0A33C8C70}"
    assert ToggleState.OFF == 0
    assert ToggleState.ON == 1
    assert ToggleState.INDETERMINATE == 2
    assert IUIAutomationTogglePatternVtbl.Toggle == 3
    assert IUIAutomationTogglePatternVtbl.get_CurrentToggleState == 4
    assert hasattr(UIACapabilityProbe, "probe_toggle_pattern")

    assert UIAPatternType.TOGGLE.value == "toggle"
    req = UIAOperationRequest.create(
        operation_type="toggle",
        control_pattern=UIAPatternType.TOGGLE,
        locator=UIALocator(hwnd=7001, automation_id="chk_1"),
    )
    assert UIAOperationRequest.from_dict(req.to_dict()).control_pattern == UIAPatternType.TOGGLE

    assert ORBIT_REGISTRY.get_tool("uia::get_toggle_state").risk == RiskLevel.SAFE
    assert ORBIT_REGISTRY.get_tool("uia::toggle").risk == RiskLevel.DANGEROUS
    assert ORBIT_REGISTRY.get_tool("uia::set_toggle_state").risk == RiskLevel.DANGEROUS


def test_toggle_handler_and_transition_bound_fingerprint():
    handler = TogglePatternHandler()
    assert handler.risk_level == "DANGEROUS"
    assert handler.requires_mutation_permit is True

    # RadioButton without TogglePattern -> UNSUPPORTED_PATTERN
    prep_radio = handler.prepare(
        {"control_type": "RadioButton", "supported_patterns": ["SelectionItemPattern"]},
        "toggle",
        {},
    )
    assert prep_radio["supported"] is False
    assert prep_radio["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    req = UIAOperationRequest.create(
        operation_type="set_toggle_state",
        control_pattern=UIAPatternType.TOGGLE,
        locator=UIALocator(hwnd=7001, process_name="mock_app.exe", automation_id="chk_1"),
        arguments={"desired_state": 1},
    )
    fp_0_to_1 = handler.build_confirmation_fingerprint(req, 0, 1, element_info={"process_name": "mock_app.exe", "automation_id": "chk_1"})
    fp_1_to_0 = handler.build_confirmation_fingerprint(req, 1, 0, element_info={"process_name": "mock_app.exe", "automation_id": "chk_1"})
    fp_0_to_2 = handler.build_confirmation_fingerprint(req, 0, 2, element_info={"process_name": "mock_app.exe", "automation_id": "chk_1"})
    assert len(fp_0_to_1) == 64
    assert fp_0_to_1 != fp_1_to_0
    assert fp_0_to_1 != fp_0_to_2

    # Transition check
    assert handler.verify_state({"toggle_state": 0}, {"toggle_state": 1}, "set_toggle_state", {"desired_state": 1}) is True
    assert handler.verify_state({"toggle_state": 0}, {"toggle_state": 0}, "set_toggle_state", {"desired_state": 1}) is False
    assert handler.verify_state({"toggle_state": 0}, {"toggle_state": 1}, "toggle", {}) is True
    assert handler.verify_state({"toggle_state": 0}, {"toggle_state": 0}, "toggle", {}) is False


def test_toggle_two_turn_durable_confirmation_and_toctou_protection(tmp_path):
    backend = _MockToggleBackend(initial_state=int(ToggleState.OFF))
    adapter = _MockToggleAdapter(backend=backend)
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    skill = UIASkill(adapter=adapter, audit_log_path=tmp_path / "toggle_audit.jsonl")
    ctx = SkillContext(runtime=None)

    # Boolean confirmed=True MUST be rejected
    r_bool = skill.execute(
        SkillRequest(
            text="toggle checkbox",
            intent="uia.toggle",
            confidence=1.0,
            action="toggle",
            action_args={"hwnd": 7001, "automation_id": "chk_1", "confirmed": True},
        ),
        ctx,
    )
    assert r_bool.success is False
    assert r_bool.data["needs_confirmation"] is True
    assert backend.toggle_calls == 0
    fp = r_bool.data["operation_fingerprint"]

    # Mint durable token bound to transition (OFF -> ON)
    binding_id = "bind_tog_t1"
    assert store.register(
        binding_id=binding_id,
        plan_id="plan_t1",
        step_id="step_1",
        operation_fingerprint=fp,
    ) is True

    # Simulate TOCTOU state change BEFORE Turn 2: state flips externally from OFF to ON
    backend.state = int(ToggleState.ON)
    r_toctou = skill.execute(
        SkillRequest(
            text="toggle checkbox",
            intent="uia.toggle",
            confidence=1.0,
            action="toggle",
            action_args={
                "hwnd": 7001,
                "automation_id": "chk_1",
                "confirmation_token": binding_id,
                "plan_id": "plan_t1",
                "step_id": "step_1",
                "confirmation_store": store,
            },
        ),
        ctx,
    )
    assert r_toctou.success is False
    assert r_toctou.data["status"] == "security_error"
    assert "mismatch" in r_toctou.data["error"].lower()
    assert backend.toggle_calls == 0

    # Restore expected state OFF and execute Turn 2 with durable token -> succeeds
    backend.state = int(ToggleState.OFF)
    r_ok = skill.execute(
        SkillRequest(
            text="toggle checkbox",
            intent="uia.toggle",
            confidence=1.0,
            action="toggle",
            action_args={
                "hwnd": 7001,
                "automation_id": "chk_1",
                "confirmation_token": binding_id,
                "plan_id": "plan_t1",
                "step_id": "step_1",
                "confirmation_store": store,
            },
        ),
        ctx,
    )
    assert r_ok.success is True
    assert r_ok.data["verified_state"]["toggle_state"] == int(ToggleState.ON)
    assert backend.toggle_calls == 1


def test_set_toggle_state_noop_without_consuming_token_and_tristate(tmp_path):
    # CheckBox already ON (1) -> set_toggle_state(1) returns SUCCESS no-op without needing/consuming token
    backend = _MockToggleBackend(initial_state=int(ToggleState.ON), cycle=(0, 1, 2))
    adapter = _MockToggleAdapter(backend=backend)
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs2")
    skill = UIASkill(adapter=adapter, audit_log_path=tmp_path / "toggle_noop.jsonl")
    ctx = SkillContext(runtime=None)

    r_noop = skill.execute(
        SkillRequest(
            text="check box",
            intent="uia.set_toggle_state",
            confidence=1.0,
            action="set_toggle_state",
            action_args={"hwnd": 7001, "automation_id": "chk_1", "desired_state": 1},
        ),
        ctx,
    )
    assert r_noop.success is True
    assert r_noop.data["verified_state"]["noop"] is True
    assert backend.toggle_calls == 0

    # ToolRegistry uia::set_toggle_state also returns no-op cleanly when already in desired state
    reg_noop = ORBIT_REGISTRY.get_tool("uia::set_toggle_state").handler(
        hwnd=7001,
        automation_id="chk_1",
        desired_state=1,
        backend=backend,
    )
    assert reg_noop["verified_state"]["noop"] is True
    assert backend.toggle_calls == 0

    # Non-noop without token through ORBIT_REGISTRY MUST raise PermissionError
    with pytest.raises(PermissionError):
        ORBIT_REGISTRY.get_tool("uia::set_toggle_state").handler(
            hwnd=7001,
            automation_id="chk_1",
            desired_state=0,
            backend=backend,
        )

    # Tri-state check: ON (1) -> OFF (0) across cycle (0, 1, 2) takes 2 Toggle() calls (1 -> 2 -> 0)
    r_turn1 = skill.execute(
        SkillRequest(
            text="uncheck box",
            intent="uia.set_toggle_state",
            confidence=1.0,
            action="set_toggle_state",
            action_args={"hwnd": 7001, "automation_id": "chk_1", "desired_state": 0},
        ),
        ctx,
    )
    assert r_turn1.success is False
    binding_tri = "bind_tri_1"
    assert store.register(
        binding_id=binding_tri,
        plan_id="plan_tri",
        step_id="step_tri",
        operation_fingerprint=r_turn1.data["operation_fingerprint"],
    ) is True
    r_turn2 = skill.execute(
        SkillRequest(
            text="uncheck box",
            intent="uia.set_toggle_state",
            confidence=1.0,
            action="set_toggle_state",
            action_args={
                "hwnd": 7001,
                "automation_id": "chk_1",
                "desired_state": 0,
                "confirmation_token": binding_tri,
                "plan_id": "plan_tri",
                "step_id": "step_tri",
                "confirmation_store": store,
            },
        ),
        ctx,
    )
    assert r_turn2.success is True
    assert r_turn2.data["verified_state"]["toggle_state"] == 0
    assert r_turn2.data["verified_state"]["toggles_executed"] == 2

    # RadioButton without TogglePattern rejected with UIAPatternNotSupportedError
    radio_backend = _MockToggleBackend(has_toggle=False, control_type="RadioButton", automation_id="rad_1")
    with pytest.raises(UIAPatternNotSupportedError):
        ORBIT_REGISTRY.get_tool("uia::get_toggle_state").handler(
            hwnd=7001,
            automation_id="rad_1",
            backend=radio_backend,
        )
