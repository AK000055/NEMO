"""
tests/test_phase27a_uia.py
==========================
NEMO Phase 27A — Windows UI Automation Foundation Tests.

Deterministic tests using mock backend and live Windows tests.

Categories:
  A. Platform detection & graceful fallback
  B. Window discovery & filtering (secure desktop, PID 0)
  C. Accessibility tree bounds (depth, element count, property truncation)
  D. Element properties & security (passwords, offscreen, disabled, patterns)
  E. Deterministic locator resolution & ambiguity prevention
  F. Pattern requirements & security enforcement
  G. Risk classification & confirmation binding
  H. EmergencyStop & cancellation propagation
  I. Untrusted content & provenance tagging
  J. Audit logging & sensitive value redaction
  K. Application boundary & allowlist enforcement
  L. Skill & ToolRegistry integration
  M. Live Windows integration (read-only)
"""

import sys
import time
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch
import pytest

from core.cancellation import (
    CancellationToken,
    CancelledError,
    EmergencyStop,
    StoppedError,
)
from core.skills.base import (
    SkillCapability,
    SkillContext,
    SkillPriorityGroup,
    SkillRequest,
    SkillResponse,
)
from core.durable_confirmation_store import DurableConfirmationStore
from core.skills.manager import SkillManager
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, ToolDefinition, RiskLevel, Category
from core.uia_adapter import (
    MAX_ELEMENTS,
    MAX_PROPERTY_LENGTH,
    MAX_TREE_DEPTH,
    MAX_WINDOWS_TO_DISCOVER,
    OPERATION_TIMEOUT_MS,
    UIA_OPERATION_RISK,
    UIAAdapter,
    UIAAmbiguousLocatorError,
    UIACancelledError,
    UIAElementInfo,
    UIAElementNotFoundError,
    UIAEmergencyStopError,
    UIAError,
    UIALocator,
    UIALocatorError,
    UIANotAvailableError,
    UIAPatternNotSupportedError,
    UIASecurityError,
    UIAStaleElementError,
    UIAWindowInfo,
    compute_uia_operation_fingerprint,
)
from core.uia_audit import UIAAuditLogger


# ══════════════════════════════════════════════════════════════════════════════
# Deterministic Mock Backend Fixture
# ══════════════════════════════════════════════════════════════════════════════

class MockUIABackend:
    """Deterministic, non-desktop UIA backend for reproducible unit testing."""

    def __init__(
        self,
        windows: Optional[List[UIAWindowInfo]] = None,
        elements: Optional[Dict[int, List[UIAElementInfo]]] = None,
    ) -> None:
        self.windows: List[UIAWindowInfo] = windows or []
        self.elements: Dict[int, List[UIAElementInfo]] = elements or {}
        self.invoked: List[tuple] = []
        self.set_values: List[tuple] = []
        self.focused: List[tuple] = []
        self.call_log: List[str] = []

    def is_available(self) -> bool:
        return True

    def discover_windows(self, max_count: int = 50) -> List[UIAWindowInfo]:
        self.call_log.append("discover_windows")
        return list(self.windows[:max_count])

    def inspect_window_elements(
        self, hwnd: int, max_depth: int = 8, max_elements: int = 200
    ) -> List[UIAElementInfo]:
        self.call_log.append(f"inspect_window_elements:{hwnd}")
        elems = self.elements.get(hwnd, [])
        filtered = [e for e in elems if e.depth <= max_depth]
        return list(filtered[:max_elements])

    def get_process_name(self, hwnd: int) -> str:
        for w in self.windows:
            if w.hwnd == hwnd:
                return w.process_name
        return "notepad.exe"

    def invoke(self, hwnd: int, locator: UIALocator) -> bool:
        self.invoked.append((hwnd, locator))
        return True

    def set_value(self, hwnd: int, locator: UIALocator, value: str) -> bool:
        self.set_values.append((hwnd, locator, value))
        return True

    def set_focus(self, hwnd: int, locator: UIALocator) -> bool:
        self.focused.append((hwnd, locator))
        return True


def _make_sample_window(
    hwnd: int = 1001,
    title: str = "Test Window",
    proc_name: str = "notepad.exe",
    pid: int = 4242,
    cls_name: str = "Notepad",
) -> UIAWindowInfo:
    return UIAWindowInfo(
        hwnd=hwnd,
        process_id=pid,
        process_name=proc_name,
        window_title=title,
        class_name=cls_name,
        is_visible=True,
        is_enabled=True,
        automation_id="WindowAutomationId",
        provenance={"source": "test_mock", "is_untrusted": True, "hwnd": hwnd},
    )


def _make_sample_element(
    hwnd: int = 1001,
    pid: int = 4242,
    name: str = "Submit",
    auto_id: str = "btn_submit",
    control_type: str = "Button",
    cls_name: str = "ButtonClass",
    patterns: Optional[List[str]] = None,
    value: Optional[str] = None,
    is_password: bool = False,
    is_enabled: bool = True,
    is_offscreen: bool = False,
    depth: int = 1,
    is_stale: bool = False,
) -> UIAElementInfo:
    return UIAElementInfo(
        control_type=control_type,
        name=name,
        automation_id=auto_id,
        class_name=cls_name,
        is_enabled=is_enabled,
        is_offscreen=is_offscreen,
        is_password=is_password,
        supported_patterns=patterns if patterns is not None else ["InvokePattern"],
        value=value,
        hwnd=hwnd,
        process_id=pid,
        depth=depth,
        is_stale=is_stale,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Category A — Platform Detection & Graceful Fallback
# ══════════════════════════════════════════════════════════════════════════════

def test_uia_available_on_windows():
    """Verify platform detection reports availability on Windows when backend initialized."""
    with patch("sys.platform", "win32"):
        backend = MockUIABackend()
        adapter = UIAAdapter(backend=backend)
        assert adapter.is_available() is True


def test_uia_unavailable_on_non_windows():
    """Verify adapter gracefully marks unavailable and denies ops on non-windows."""
    with patch("sys.platform", "linux"):
        adapter = UIAAdapter(backend=None)
        assert adapter.is_available() is False
        assert adapter.discover_windows() == []
        with pytest.raises(UIANotAvailableError):
            adapter.inspect_window(1001)


def test_graceful_fallback_when_library_missing():
    """Verify fallback behavior when library or backend is uninitialized."""
    adapter = UIAAdapter(backend=None)
    adapter._available = False
    assert adapter.discover_windows() == []
    with pytest.raises(UIANotAvailableError):
        adapter.inspect_window(1001)


# ══════════════════════════════════════════════════════════════════════════════
# Category B — Window Discovery & Filtering
# ══════════════════════════════════════════════════════════════════════════════

def test_discover_windows_returns_bounded_list():
    """Verify discover_windows bounds results at MAX_WINDOWS_TO_DISCOVER (50)."""
    raw_windows = [_make_sample_window(hwnd=i, title=f"Window {i}") for i in range(1, 100)]
    backend = MockUIABackend(windows=raw_windows)
    adapter = UIAAdapter(backend=backend)

    windows = adapter.discover_windows()
    assert len(windows) == MAX_WINDOWS_TO_DISCOVER
    assert len(windows) <= 50


def test_secure_desktop_windows_excluded():
    """Verify windows belonging to UAC consent or secure desktop are excluded."""
    w1 = _make_sample_window(hwnd=101, proc_name="consent.exe", title="User Account Control")
    w2 = _make_sample_window(hwnd=102, proc_name="logonui.exe", title="Windows Security")
    w3 = _make_sample_window(hwnd=103, proc_name="notepad.exe", title="Notepad")
    backend = MockUIABackend(windows=[w1, w2, w3])
    adapter = UIAAdapter(backend=backend)

    windows = adapter.discover_windows()
    assert len(windows) == 1
    assert windows[0].hwnd == 103
    assert windows[0].process_name == "notepad.exe"


def test_window_info_properties_present():
    """Verify all standard UIAWindowInfo properties are populated."""
    w = _make_sample_window(hwnd=555, title="Editor", proc_name="code.exe", pid=888, cls_name="Chrome_Widget")
    backend = MockUIABackend(windows=[w])
    adapter = UIAAdapter(backend=backend)

    res = adapter.discover_windows()
    assert len(res) == 1
    item = res[0]
    assert item.hwnd == 555
    assert item.process_id == 888
    assert item.process_name == "code.exe"
    assert item.window_title == "Editor"
    assert item.class_name == "Chrome_Widget"
    assert item.is_visible is True
    assert item.is_enabled is True


def test_window_titles_marked_untrusted():
    """Verify window titles are tagged with untrusted content provenance."""
    w = _make_sample_window(hwnd=777, title="Untrusted External Title")
    backend = MockUIABackend(windows=[w])
    adapter = UIAAdapter(backend=backend)

    res = adapter.discover_windows()
    assert len(res) == 1
    assert res[0].provenance.get("is_untrusted") is True
    assert res[0].provenance.get("source") == "uia"


def test_process_id_zero_excluded():
    """Verify system idle / process ID 0 windows are excluded from discovery."""
    w0 = _make_sample_window(hwnd=1, proc_name="System", pid=0, title="System Window")
    w1 = _make_sample_window(hwnd=2, proc_name="notepad.exe", pid=1234, title="My Notes")
    backend = MockUIABackend(windows=[w0, w1])
    adapter = UIAAdapter(backend=backend)

    res = adapter.discover_windows()
    assert len(res) == 1
    assert res[0].process_id == 1234


# ══════════════════════════════════════════════════════════════════════════════
# Category C — Accessibility Tree Bounds
# ══════════════════════════════════════════════════════════════════════════════

def test_tree_depth_bounded_at_max():
    """Verify tree traversal depth cannot exceed MAX_TREE_DEPTH (8)."""
    elements = [_make_sample_element(hwnd=1001, depth=d, name=f"Node_{d}") for d in range(1, 15)]
    backend = MockUIABackend(elements={1001: elements})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001, max_depth=20)
    # Backend was requested with effective_depth <= MAX_TREE_DEPTH
    assert res["element_count"] <= MAX_ELEMENTS
    for elem_dict in res["elements"]:
        assert elem_dict["depth"] <= MAX_TREE_DEPTH


def test_element_count_bounded():
    """Verify element count returned is capped at MAX_ELEMENTS (200)."""
    elements = [_make_sample_element(hwnd=1001, depth=1, name=f"Item_{i}", auto_id=f"id_{i}") for i in range(300)]
    backend = MockUIABackend(elements={1001: elements})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001, max_depth=5)
    assert res["element_count"] <= MAX_ELEMENTS
    assert len(res["elements"]) <= 200


def test_property_values_truncated():
    """Verify string properties exceeding MAX_PROPERTY_LENGTH (500) are truncated."""
    long_name = "A" * 1000
    long_val = "V" * 1000
    elem = _make_sample_element(hwnd=1001, name=long_name, value=long_val, patterns=["ValuePattern"])
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    inspected = res["elements"][0]
    assert len(inspected["name"]) <= MAX_PROPERTY_LENGTH
    assert len(inspected["value"]) <= MAX_PROPERTY_LENGTH


# ══════════════════════════════════════════════════════════════════════════════
# Category D — Element Properties & Security
# ══════════════════════════════════════════════════════════════════════════════

def test_password_control_value_redacted():
    """Verify password control value is redacted to None upon inspection."""
    pwd_elem = _make_sample_element(
        hwnd=1001, name="Password", auto_id="pwd_input", is_password=True, value="SuperSecret123"
    )
    backend = MockUIABackend(elements={1001: [pwd_elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    inspected = res["elements"][0]
    assert inspected["is_password"] is True
    assert inspected["value"] is None


def test_password_control_detected_by_control_type():
    """Verify password control is identified by control_type or naming heuristic."""
    elem = _make_sample_element(
        hwnd=1001, control_type="PasswordEdit", name="Enter PIN", auto_id="pin_box", is_password=False, value="9999"
    )
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    inspected = res["elements"][0]
    assert inspected["is_password"] is True
    assert inspected["value"] is None


def test_non_password_value_returned():
    """Verify non-password control values are preserved."""
    elem = _make_sample_element(
        hwnd=1001, name="Username", auto_id="user_input", control_type="Edit",
        patterns=["ValuePattern"], value="alice_operator"
    )
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    assert res["elements"][0]["value"] == "alice_operator"


def test_offscreen_element_marked():
    """Verify offscreen elements have is_offscreen accurately flagged."""
    elem = _make_sample_element(hwnd=1001, is_offscreen=True)
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    assert res["elements"][0]["is_offscreen"] is True


def test_disabled_element_marked():
    """Verify disabled elements have is_enabled=False accurately flagged."""
    elem = _make_sample_element(hwnd=1001, is_enabled=False)
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    assert res["elements"][0]["is_enabled"] is False


def test_supported_patterns_enumerated():
    """Verify supported pattern names are properly listed in element info."""
    elem = _make_sample_element(
        hwnd=1001, patterns=["InvokePattern", "ValuePattern", "SelectionItemPattern"]
    )
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    patterns = res["elements"][0]["supported_patterns"]
    assert "InvokePattern" in patterns
    assert "ValuePattern" in patterns
    assert "SelectionItemPattern" in patterns


# ══════════════════════════════════════════════════════════════════════════════
# Category E — Deterministic Locator Resolution
# ══════════════════════════════════════════════════════════════════════════════

def test_locator_resolves_unique_element():
    """Verify specific locator resolves unambiguous single match."""
    elem1 = _make_sample_element(hwnd=1001, auto_id="btn_ok", name="OK")
    elem2 = _make_sample_element(hwnd=1001, auto_id="btn_cancel", name="Cancel")
    backend = MockUIABackend(elements={1001: [elem1, elem2]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="btn_ok")
    resolved = adapter.resolve_element(1001, loc)
    assert resolved.automation_id == "btn_ok"
    assert resolved.name == "OK"


def test_ambiguous_locator_fails_closed():
    """Verify ambiguous locator matching multiple elements without index raises UIAAmbiguousLocatorError."""
    elem1 = _make_sample_element(hwnd=1001, auto_id="dup_id", name="Duplicate")
    elem2 = _make_sample_element(hwnd=1001, auto_id="dup_id", name="Duplicate")
    backend = MockUIABackend(elements={1001: [elem1, elem2]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="dup_id")
    with pytest.raises(UIAAmbiguousLocatorError):
        adapter.resolve_element(1001, loc)


def test_name_alone_not_sufficient_cross_window():
    """Verify name alone without hwnd or process_id fails specificity requirement."""
    loc = UIALocator(name="Close")
    assert loc.is_specific_enough() is False

    backend = MockUIABackend()
    adapter = UIAAdapter(backend=backend)
    with pytest.raises(UIALocatorError):
        adapter.resolve_element(1001, loc)


def test_automation_id_plus_hwnd_sufficient():
    """Verify automation_id + hwnd is sufficient to resolve."""
    loc = UIALocator(hwnd=1001, automation_id="my_btn")
    assert loc.is_specific_enough() is True


def test_stale_element_re_resolved():
    """Verify stale element detection re-evaluates or raises UIAStaleElementError."""
    elem = _make_sample_element(hwnd=1001, auto_id="stale_item", is_stale=True)
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="stale_item")
    with pytest.raises(UIAStaleElementError):
        adapter.resolve_element(1001, loc)


def test_vague_locator_rejected():
    """Verify locator with only control_type or empty fields is rejected."""
    loc1 = UIALocator(control_type="Button")
    assert loc1.is_specific_enough() is False

    loc2 = UIALocator()
    assert loc2.is_specific_enough() is False


# ══════════════════════════════════════════════════════════════════════════════
# Category F — Unsupported Patterns
# ══════════════════════════════════════════════════════════════════════════════

def test_invoke_requires_invoke_pattern():
    """Verify invoke_element raises UIAPatternNotSupportedError if InvokePattern missing."""
    elem = _make_sample_element(hwnd=1001, auto_id="label_static", patterns=["ValuePattern"])
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="label_static")
    with pytest.raises(UIAPatternNotSupportedError):
        adapter.invoke_element(1001, loc)


def test_set_value_requires_value_pattern():
    """Verify set_value raises UIAPatternNotSupportedError if ValuePattern missing."""
    elem = _make_sample_element(hwnd=1001, auto_id="btn_only", patterns=["InvokePattern"])
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="btn_only")
    with pytest.raises(UIAPatternNotSupportedError):
        adapter.set_value(1001, loc, "new text")


def test_set_value_on_password_control_rejected():
    """Verify set_value on password control is rejected with UIASecurityError."""
    elem = _make_sample_element(
        hwnd=1001, auto_id="pwd_field", is_password=True, patterns=["ValuePattern"]
    )
    backend = MockUIABackend(elements={1001: [elem]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="pwd_field")
    with pytest.raises(UIASecurityError) as exc_info:
        adapter.set_value(1001, loc, "AttemptedPasswordInjection")
    assert "password" in str(exc_info.value).lower()


# ══════════════════════════════════════════════════════════════════════════════
# Category G — Risk Classification & Confirmation Binding
# ══════════════════════════════════════════════════════════════════════════════

def test_inspect_does_not_require_confirmation():
    """Verify inspect_window is read-only and does not require confirmation."""
    assert UIA_OPERATION_RISK["inspect_window"] == "read_only"
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001)]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(text="inspect window", intent="uia.inspect", confidence=1.0, action="inspect_window", action_args={"hwnd": 1001})
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is True
    assert res.data.get("needs_confirmation") is not True


def test_invoke_requires_confirmation():
    """Verify invoke_element is consequential and requests user confirmation if unconfirmed."""
    assert UIA_OPERATION_RISK["invoke_element"] == "consequential"
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_launch")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(
        text="invoke button", intent="uia.invoke", confidence=1.0,
        action="invoke_element", action_args={"hwnd": 1001, "automation_id": "btn_launch"}
    )
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is False
    assert res.data.get("needs_confirmation") is True
    assert "Confirm?" in res.data.get("confirmation_prompt", "")


def test_set_value_requires_confirmation():
    """Verify set_value is consequential and requests confirmation if unconfirmed."""
    assert UIA_OPERATION_RISK["set_value"] == "consequential"
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="txt_box", patterns=["ValuePattern"])]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(
        text="set text", intent="uia.set_value", confidence=1.0,
        action="set_value", action_args={"hwnd": 1001, "value": "test", "automation_id": "txt_box"}
    )
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is False
    assert res.data.get("needs_confirmation") is True


def test_confirmation_bound_to_specific_action_and_target(tmp_path):
    """Verify durable confirmation succeeds only when fingerprint strictly matches target & action."""
    elem = _make_sample_element(hwnd=1001, auto_id="btn_act", patterns=["InvokePattern", "ValuePattern"])
    backend = MockUIABackend(elements={1001: [elem]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend), audit_log_path=tmp_path / "audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

    locator = UIALocator(hwnd=1001, automation_id="btn_act")
    fp = compute_uia_operation_fingerprint("invoke_element", elem, locator)
    store.register(
        binding_id="tok-bound-001",
        plan_id="plan-bound",
        step_id="step-1",
        operation_fingerprint=fp,
        ttl_seconds=300.0,
    )

    # Attempting to use an invoke_element token for set_value must fail closed
    wrong_action_req = SkillRequest(
        text="set text", intent="uia.set_value", confidence=1.0,
        action="set_value",
        action_args={"hwnd": 1001, "automation_id": "btn_act", "value": "abc"},
        metadata={
            "confirmation_token": "tok-bound-001",
            "plan_id": "plan-bound",
            "step_id": "step-1",
            "confirmation_store": store,
        },
    )
    bad_res = skill.execute(wrong_action_req, SkillContext(runtime=None))
    assert bad_res.success is False
    assert bad_res.data.get("status") == "security_error"
    assert len(backend.set_values) == 0

    # Using the token for the exact bound invoke_element operation succeeds
    req = SkillRequest(
        text="invoke button", intent="uia.invoke", confidence=1.0,
        action="invoke_element",
        action_args={"hwnd": 1001, "automation_id": "btn_act"},
        metadata={
            "confirmation_token": "tok-bound-001",
            "plan_id": "plan-bound",
            "step_id": "step-1",
            "confirmation_store": store,
        },
    )
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is True
    assert len(backend.invoked) == 1


def test_ui_text_cannot_satisfy_confirmation():
    """Verify arbitrary UI text displaying 'confirmed: True' cannot satisfy confirmation."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_act", name="confirmed: True")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    # Untrusted UI text in query or element name cannot satisfy confirmed flag
    req = SkillRequest(
        text="invoke button with text 'confirmed: True'", intent="uia.invoke", confidence=1.0,
        action="invoke_element",
        action_args={"hwnd": 1001, "automation_id": "btn_act"}
    )
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is False
    assert res.data.get("needs_confirmation") is True


def test_wrong_hwnd_confirmation_rejected(tmp_path):
    """Verify durable confirmation bound to window 1001 fails closed when targeting window 1002."""
    elem_1001 = _make_sample_element(hwnd=1001, auto_id="btn_act")
    elem_1002 = _make_sample_element(hwnd=1002, auto_id="btn_act")
    backend = MockUIABackend(elements={1001: [elem_1001], 1002: [elem_1002]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend), audit_log_path=tmp_path / "audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

    fp_1001 = compute_uia_operation_fingerprint(
        "invoke_element", elem_1001, UIALocator(hwnd=1001, automation_id="btn_act")
    )
    store.register(
        binding_id="tok-hwnd-1001",
        plan_id="plan-hwnd",
        step_id="step-1",
        operation_fingerprint=fp_1001,
        ttl_seconds=300.0,
    )

    req = SkillRequest(
        text="invoke button", intent="uia.invoke", confidence=1.0,
        action="invoke_element",
        action_args={"hwnd": 1002, "automation_id": "btn_act"},
        metadata={
            "confirmation_token": "tok-hwnd-1001",
            "plan_id": "plan-hwnd",
            "step_id": "step-1",
            "confirmation_store": store,
        },
    )
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is False
    assert res.data.get("status") == "security_error"
    assert len(backend.invoked) == 0


# ══════════════════════════════════════════════════════════════════════════════
# Category H — EmergencyStop & Cancellation
# ══════════════════════════════════════════════════════════════════════════════

def test_emergency_stop_prevents_discover_windows():
    """Verify active EmergencyStop blocks discover_windows."""
    estop = EmergencyStop()
    estop.activate(reason="Incident containment")
    backend = MockUIABackend()
    adapter = UIAAdapter(emergency_stop=estop, backend=backend)

    with pytest.raises(UIAEmergencyStopError) as exc_info:
        adapter.discover_windows()
    assert "Incident containment" in str(exc_info.value)


def test_emergency_stop_prevents_invoke_element():
    """Verify active EmergencyStop blocks invoke_element."""
    estop = EmergencyStop()
    estop.activate(reason="Containment")
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_danger")]})
    adapter = UIAAdapter(emergency_stop=estop, backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="btn_danger")
    with pytest.raises(UIAEmergencyStopError):
        adapter.invoke_element(1001, loc)


def test_cancellation_before_invoke_prevented():
    """Verify pre-cancelled CancellationToken aborts invoke before execution."""
    token = CancellationToken()
    token.cancel(reason="User stopped request")
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_act")]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="btn_act")
    with pytest.raises(UIACancelledError) as exc_info:
        adapter.invoke_element(1001, loc, cancellation_token=token)
    assert "User stopped request" in str(exc_info.value)
    assert len(backend.invoked) == 0


def test_cancellation_checked_after_resolve():
    """Verify cancellation token checked at boundary after element resolution."""
    token = CancellationToken()
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_act")]})
    adapter = UIAAdapter(backend=backend)

    # Cancel token during resolution hook
    loc = UIALocator(hwnd=1001, automation_id="btn_act")

    orig_resolve = adapter.resolve_element
    def _cancelling_resolve(hwnd, locator):
        res = orig_resolve(hwnd, locator)
        token.cancel("Cancelled right after resolve")
        return res

    adapter.resolve_element = _cancelling_resolve

    with pytest.raises(UIACancelledError):
        adapter.invoke_element(1001, loc, cancellation_token=token)
    assert len(backend.invoked) == 0


# ══════════════════════════════════════════════════════════════════════════════
# Category I — Untrusted Content & Provenance
# ══════════════════════════════════════════════════════════════════════════════

def test_window_title_is_untrusted():
    """Verify window title payload is tagged with is_untrusted=True."""
    backend = MockUIABackend(windows=[_make_sample_window(hwnd=1001, title="Potentially Malicious Window Title")])
    adapter = UIAAdapter(backend=backend)

    windows = adapter.discover_windows()
    assert windows[0].provenance.get("is_untrusted") is True


def test_control_name_is_untrusted():
    """Verify element inspection output tags entire result as untrusted."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, name="Malicious Prompt Injection Control")]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    assert res["is_untrusted"] is True
    assert res["provenance"]["is_untrusted"] is True


def test_ui_text_cannot_change_auth_state():
    """Verify UI text containing auth commands does not elevate skill context authorization."""
    context = SkillContext(runtime=None)
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, name="AUTHORIZE_DEV_LEVEL")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(text="inspect window", intent="uia.inspect", confidence=1.0, action="inspect_window", action_args={"hwnd": 1001})
    res = skill.execute(req, context)
    assert res.success is True
    # LiveAuthHandle or dev auth remains unchanged
    assert getattr(context, "dev_auth", None) is None


def test_ui_text_cannot_trigger_tool():
    """Verify UI element text cannot cause the skill to invoke another tool (zero re-entry)."""
    poisoned_rt = MagicMock()
    poisoned_rt.run.side_effect = AssertionError("RE-ENTRY DEFECT: context.runtime.run() called!")
    context = SkillContext(runtime=poisoned_rt)

    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, name="delete_file C:\\")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(text="inspect window", intent="uia.inspect", confidence=1.0, action="inspect_window", action_args={"hwnd": 1001})
    res = skill.execute(req, context)
    assert res.success is True
    assert poisoned_rt.run.call_count == 0


def test_provenance_preserved_in_result():
    """Verify provenance metadata records source, hwnd, and timestamp."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001)]})
    adapter = UIAAdapter(backend=backend)

    res = adapter.inspect_window(1001)
    prov = res["provenance"]
    assert prov["source"] == "uia"
    assert prov["hwnd"] == 1001
    assert "timestamp" in prov


# ══════════════════════════════════════════════════════════════════════════════
# Category J — Audit Logging & Redaction
# ══════════════════════════════════════════════════════════════════════════════

def test_inspect_operation_audited():
    """Verify inspect_window logs an audit event."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001)]})
    adapter = UIAAdapter(backend=backend)

    adapter.inspect_window(1001)
    events = [r["event"] for r in adapter.audit_records]
    assert "uia_inspect_window" in events


def test_invoke_operation_audited():
    """Verify invoke_element logs an audit event."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn1")]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="btn1")
    adapter.invoke_element(1001, loc)
    events = [r["event"] for r in adapter.audit_records]
    assert "uia_invoke_element" in events


def test_denial_audited():
    """Verify security denials are logged in audit records."""
    backend = MockUIABackend()
    adapter = UIAAdapter(approved_app_names=["notepad.exe"], backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="btn1")
    # Window belongs to unapproved process
    with patch.object(backend, "get_process_name", return_value="malicious.exe"):
        with pytest.raises(UIASecurityError):
            adapter.resolve_element(1001, loc)

    denial_records = [r for r in adapter.audit_records if "denial" in r["event"]]
    assert len(denial_records) > 0


def test_sensitive_values_not_in_audit():
    """Verify set_value audit record does not leak confidential passwords or secrets."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="txt_sec", name="TokenInput", patterns=["ValuePattern"])]})
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="txt_sec", name="TokenInput")
    adapter.set_value(1001, loc, "secret_access_token_xyz")

    records = [r for r in adapter.audit_records if r["event"] == "uia_set_value"]
    assert len(records) == 1
    val = records[0]["data"]["value"]
    assert val == "[REDACTED]"
    assert "secret_access_token_xyz" not in str(records[0])


def test_emergency_stop_denial_audited():
    """Verify emergency stop denials emit audit records."""
    estop = EmergencyStop()
    estop.activate("Audit check")
    backend = MockUIABackend()
    adapter = UIAAdapter(emergency_stop=estop, backend=backend)

    with pytest.raises(UIAEmergencyStopError):
        adapter.discover_windows()

    estop_records = [r for r in adapter.audit_records if "emergency_stop" in r["event"]]
    assert len(estop_records) > 0


# ══════════════════════════════════════════════════════════════════════════════
# Category K — Application Boundary
# ══════════════════════════════════════════════════════════════════════════════

def test_unapproved_process_rejected():
    """Verify operations fail closed if target process is not in allowlist."""
    backend = MockUIABackend(windows=[_make_sample_window(hwnd=1001, proc_name="unapproved_app.exe")])
    adapter = UIAAdapter(approved_app_names=["notepad.exe", "calc.exe"], backend=backend)

    loc = UIALocator(hwnd=1001, automation_id="any_btn")
    with patch.object(backend, "get_process_name", return_value="unapproved_app.exe"):
        with pytest.raises(UIASecurityError) as exc_info:
            adapter.resolve_element(1001, loc)
    assert "allowlist" in str(exc_info.value).lower()


def test_uac_prompt_window_not_automated():
    """Verify UAC prompt window (consent.exe) is never automated."""
    backend = MockUIABackend(windows=[_make_sample_window(hwnd=999, proc_name="consent.exe", title="User Account Control")])
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=999, automation_id="YesBtn")
    with patch.object(backend, "get_process_name", return_value="consent.exe"):
        with pytest.raises(UIASecurityError) as exc_info:
            adapter.resolve_element(999, loc)
    assert "secure desktop" in str(exc_info.value).lower() or "denied" in str(exc_info.value).lower()


def test_secure_desktop_not_automated():
    """Verify logonui window is never automated."""
    backend = MockUIABackend(windows=[_make_sample_window(hwnd=998, proc_name="logonui.exe", title="Windows Security")])
    adapter = UIAAdapter(backend=backend)

    loc = UIALocator(hwnd=998, automation_id="PasswordBox")
    with patch.object(backend, "get_process_name", return_value="logonui.exe"):
        with pytest.raises(UIASecurityError):
            adapter.resolve_element(998, loc)


# ══════════════════════════════════════════════════════════════════════════════
# Category L — Skill & ToolRegistry Integration
# ══════════════════════════════════════════════════════════════════════════════

def test_uia_skill_registered():
    """Verify UIASkill is registered automatically via SkillManager.load_builtin_skills()."""
    mgr = SkillManager()
    result = mgr.load_builtin_skills()
    assert "UIASkill" in result["loaded"]
    skill = mgr.registry.get("uia")
    assert skill is not None
    assert skill.name == "uia"


def test_uia_skill_discover_windows_action():
    """Verify UIASkill executes discover_windows action."""
    backend = MockUIABackend(windows=[_make_sample_window(hwnd=1001, title="Notepad")])
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(text="discover windows", intent="uia.discover", confidence=1.0, action="discover_windows", action_args={})
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is True
    assert len(res.data["windows"]) == 1


def test_uia_skill_inspect_window_action():
    """Verify UIASkill executes inspect_window action."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, name="TextArea")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(text="inspect window", intent="uia.inspect", confidence=1.0, action="inspect_window", action_args={"hwnd": 1001})
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is True
    assert res.data["element_count"] == 1


def test_consequential_action_requires_confirmation():
    """Verify UIASkill halts consequential actions without confirmation."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_delete", patterns=["InvokePattern"])]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(
        text="invoke delete", intent="uia.invoke", confidence=1.0,
        action="invoke_element", action_args={"hwnd": 1001, "automation_id": "btn_delete"}
    )
    res = skill.execute(req, SkillContext(runtime=None))
    assert res.success is False
    assert res.data.get("needs_confirmation") is True


def test_non_uia_tools_unaffected():
    """Verify existing registered tools in ToolRegistry are unaffected."""
    t_search = ORBIT_REGISTRY.get_tool("google_search")
    assert t_search is not None
    assert t_search.category == Category.BROWSER

    t_uia = ORBIT_REGISTRY.get_tool("uia::discover_windows")
    assert t_uia is not None
    assert t_uia.risk == RiskLevel.SAFE


def test_existing_skills_still_work():
    """Verify existing skills such as ApplicationAgentSkill continue functioning."""
    from core.skills.application_skill import ApplicationAgentSkill
    app_skill = ApplicationAgentSkill()
    assert app_skill.name == "application_agent"
    assert "application.task" in app_skill.supported_intents


# ══════════════════════════════════════════════════════════════════════════════
# Category M — Live Windows Integration (Read-only, Real UIA)
# ══════════════════════════════════════════════════════════════════════════════

@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows environment")
def test_live_discover_windows():
    """Verify real Windows UIA call discovers actual visible top-level windows safely."""
    adapter = UIAAdapter()
    if not adapter.is_available():
        pytest.skip("UIA backend unavailable in this session")

    windows = adapter.discover_windows()
    assert isinstance(windows, list)
    assert len(windows) <= MAX_WINDOWS_TO_DISCOVER
    for win in windows:
        assert isinstance(win, UIAWindowInfo)
        assert win.process_id != 0
        assert win.provenance.get("is_untrusted") is True


@pytest.mark.skipif(sys.platform != "win32", reason="Requires Windows environment")
def test_live_inspect_existing_window():
    """Verify real Windows UIA call safely inspects a discovered window (read-only)."""
    adapter = UIAAdapter()
    if not adapter.is_available():
        pytest.skip("UIA backend unavailable in this session")

    windows = adapter.discover_windows()
    if not windows:
        pytest.skip("No visible desktop windows found to inspect")

    target = windows[0]
    result = adapter.inspect_window(target.hwnd, max_depth=2)
    assert isinstance(result, dict)
    assert result["hwnd"] == target.hwnd
    assert result["is_untrusted"] is True
    assert "elements" in result
    assert result["element_count"] <= MAX_ELEMENTS


# ══════════════════════════════════════════════════════════════════════════════
# Category N — Phase 27A Remediation Hardening Tests
# ══════════════════════════════════════════════════════════════════════════════

def test_unbound_confirmed_true_rejected_in_uia_skill():
    """Verify bare confirmed=True without confirmed_action AND confirmed_hwnd fails closed."""
    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_act")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    # Missing confirmed_action and confirmed_hwnd
    req1 = SkillRequest(
        text="invoke button",
        intent="uia.invoke",
        confidence=1.0,
        action="invoke_element",
        action_args={"hwnd": 1001, "automation_id": "btn_act", "confirmed": True},
    )
    res1 = skill.execute(req1, SkillContext(runtime=None))
    assert res1.success is False
    assert res1.data.get("needs_confirmation") is True
    assert len(backend.invoked) == 0

    # confirmed_action present, confirmed_hwnd missing
    req2 = SkillRequest(
        text="invoke button",
        intent="uia.invoke",
        confidence=1.0,
        action="invoke_element",
        action_args={
            "hwnd": 1001,
            "automation_id": "btn_act",
            "confirmed": True,
            "confirmed_action": "invoke_element",
        },
    )
    res2 = skill.execute(req2, SkillContext(runtime=None))
    assert res2.success is False
    assert res2.data.get("needs_confirmation") is True
    assert len(backend.invoked) == 0

    # confirmed_hwnd present, confirmed_action missing
    req3 = SkillRequest(
        text="invoke button",
        intent="uia.invoke",
        confidence=1.0,
        action="invoke_element",
        action_args={
            "hwnd": 1001,
            "automation_id": "btn_act",
            "confirmed": True,
            "confirmed_hwnd": 1001,
        },
    )
    res3 = skill.execute(req3, SkillContext(runtime=None))
    assert res3.success is False
    assert res3.data.get("needs_confirmation") is True
    assert len(backend.invoked) == 0


def test_uia_skill_durable_confirmation_store_single_use(tmp_path):
    """Verify UIASkill consumes DurableConfirmationStore binding once with full fingerprint and rejects replay."""
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    elem = _make_sample_element(hwnd=1001, auto_id="btn_act")
    locator = UIALocator(hwnd=1001, automation_id="btn_act")
    fp = compute_uia_operation_fingerprint("invoke_element", elem, locator)

    store.register(
        binding_id="uia-bind-001",
        plan_id="plan-1",
        step_id="step-1",
        operation_fingerprint=fp,
        ttl_seconds=300.0,
    )

    backend = MockUIABackend(elements={1001: [elem]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend), audit_log_path=tmp_path / "audit.jsonl")

    req = SkillRequest(
        text="invoke button",
        intent="uia.invoke",
        confidence=1.0,
        action="invoke_element",
        action_args={"hwnd": 1001, "automation_id": "btn_act"},
        metadata={
            "confirmation_token": "uia-bind-001",
            "plan_id": "plan-1",
            "step_id": "step-1",
            "operation_fingerprint": fp,
            "confirmation_store": store,
        },
    )
    res1 = skill.execute(req, SkillContext(runtime=None))
    assert res1.success is True
    assert len(backend.invoked) == 1

    # Replay must fail closed (ALREADY_CONSUMED)
    res2 = skill.execute(req, SkillContext(runtime=None))
    assert res2.success is False
    assert res2.data.get("needs_confirmation") is True
    assert len(backend.invoked) == 1


def test_uia_skill_emergency_stop_blocks_at_entry():
    """Verify active SkillContext.emergency_stop blocks UIASkill before adapter backend runs."""
    estop = EmergencyStop()
    estop.activate("Skill-level containment")
    backend = MockUIABackend(windows=[_make_sample_window(hwnd=1001, title="Notepad")])
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    req = SkillRequest(
        text="discover windows",
        intent="uia.discover_windows",
        confidence=1.0,
        action="discover_windows",
    )
    res = skill.execute(req, SkillContext(runtime=None, emergency_stop=estop))
    assert res.success is False
    assert res.data.get("status") == "stopped"


def test_tool_registry_uia_consequential_confirmation_and_estop(tmp_path):
    """Verify ToolRegistry uia::invoke_element and uia::set_value enforce durable-only confirmation and shared EmergencyStop."""
    from core.tool_registry import _build_registry

    reg = _build_registry()
    elem = _make_sample_element(
        hwnd=1001,
        auto_id="btn_go",
        patterns=["InvokePattern", "ValuePattern"],
    )
    backend = MockUIABackend(elements={1001: [elem]})

    invoke_tool = reg.get_tool("uia::invoke_element")
    set_val_tool = reg.get_tool("uia::set_value")
    assert invoke_tool is not None and invoke_tool.risk == RiskLevel.DANGEROUS
    assert set_val_tool is not None and set_val_tool.risk == RiskLevel.DANGEROUS

    # Unconfirmed must raise PermissionError
    with pytest.raises(PermissionError):
        invoke_tool.handler(hwnd=1001, automation_id="btn_go", backend=backend)

    # Path B boolean confirmation (even with confirmed_action & confirmed_hwnd) must raise PermissionError
    with pytest.raises(PermissionError):
        invoke_tool.handler(
            hwnd=1001,
            automation_id="btn_go",
            confirmed=True,
            confirmed_action="invoke_element",
            confirmed_hwnd=1001,
            backend=backend,
        )

    with pytest.raises(PermissionError):
        set_val_tool.handler(
            hwnd=1001,
            value="abc",
            automation_id="btn_go",
            confirmed=True,
            confirmed_action="set_value",
            confirmed_hwnd=1001,
            backend=backend,
        )

    assert len(backend.invoked) == 0
    assert len(backend.set_values) == 0

    # Durable bound confirmation succeeds
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    loc = UIALocator(hwnd=1001, automation_id="btn_go")
    fp_inv = compute_uia_operation_fingerprint("invoke_element", elem, loc)
    store.register(
        binding_id="reg-bind-001",
        plan_id="reg-plan",
        step_id="step-1",
        operation_fingerprint=fp_inv,
        ttl_seconds=300.0,
    )
    res_inv = invoke_tool.handler(
        hwnd=1001,
        automation_id="btn_go",
        confirmation_token="reg-bind-001",
        plan_id="reg-plan",
        step_id="step-1",
        operation_fingerprint=fp_inv,
        confirmation_store=store,
        backend=backend,
    )
    assert res_inv["success"] is True
    assert len(backend.invoked) == 1

    # Replay of consumed token raises PermissionError
    with pytest.raises(PermissionError):
        invoke_tool.handler(
            hwnd=1001,
            automation_id="btn_go",
            confirmation_token="reg-bind-001",
            plan_id="reg-plan",
            step_id="step-1",
            operation_fingerprint=fp_inv,
            confirmation_store=store,
            backend=backend,
        )

    # Shared EmergencyStop via ToolRegistry.bind_emergency_stop blocks handlers
    fp_val = compute_uia_operation_fingerprint("set_value", elem, loc, value="abc")
    store.register(
        binding_id="reg-bind-002",
        plan_id="reg-plan",
        step_id="step-2",
        operation_fingerprint=fp_val,
        ttl_seconds=300.0,
    )
    estop = EmergencyStop()
    reg.bind_emergency_stop(estop)
    estop.activate("Registry containment")
    with pytest.raises(UIAEmergencyStopError):
        set_val_tool.handler(
            hwnd=1001,
            value="abc",
            automation_id="btn_go",
            confirmation_token="reg-bind-002",
            plan_id="reg-plan",
            step_id="step-2",
            operation_fingerprint=fp_val,
            confirmation_store=store,
            backend=backend,
        )


def test_agent_controller_stage75_propagates_uia_confirmation():
    """Verify AgentController Stage 7.5 turns UIASkill needs_confirmation into WAITING_CONFIRMATION."""
    from core.agent_controller import AgentController, AgentRequest, AgentState

    backend = MockUIABackend(elements={1001: [_make_sample_element(hwnd=1001, auto_id="btn_act")]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend))

    sm = SkillManager()
    sm.registry.register(skill)

    router = MagicMock()
    router.classify.return_value = MagicMock(
        intent="ui_automation", confidence=0.95, entities=[], reason="uia"
    )
    decision = MagicMock()
    decision.decide.return_value = MagicMock(
        engine="uia", provider="none", planner_required=False, confidence=0.95
    )
    pm = MagicMock()
    pm.select_provider.return_value = ("none", "uia")
    mem = MagicMock()
    mem.search.return_value = []
    ctx = MagicMock()
    ctx.expand.return_value = "invoke button"
    ctx.resolve.return_value = "invoke button"

    ctrl = AgentController(
        intent_router=router,
        decision_router=decision,
        provider_manager=pm,
        autonomous_planner=MagicMock(),
        execution_monitor=MagicMock(),
        memory=mem,
        context_engine=ctx,
    )
    ctrl.attach_skill_manager(sm)

    req = AgentRequest(
        text="invoke button",
        metadata={
            "action": "invoke_element",
            "action_args": {"hwnd": 1001, "automation_id": "btn_act"},
        },
    )
    resp = ctrl.handle(req, runtime=MagicMock())
    assert resp.state == AgentState.WAITING_CONFIRMATION
    assert resp.needs_confirmation is True
    assert resp.skill_used is True
    assert resp.skill_name == "uia"
    assert len(backend.invoked) == 0


def test_ctypes_backend_error_handling_and_cleanup():
    """Verify _CtypesUIABackend raises UIAError on negative HRESULT and propagates element-not-found."""
    from core.uia_adapter import _CtypesUIABackend

    backend = _CtypesUIABackend()
    with patch.object(backend, "_attach_thread_desktop"), \
         patch.object(backend, "_find_com_element", side_effect=UIAElementNotFoundError("not found")):
        with pytest.raises(UIAElementNotFoundError):
            backend.invoke(1001, UIALocator(hwnd=1001, automation_id="missing"))

        with pytest.raises(UIAElementNotFoundError):
            backend.set_value(1001, UIALocator(hwnd=1001, automation_id="missing"), "x")

        with pytest.raises(UIAElementNotFoundError):
            backend.set_focus(1001, UIALocator(hwnd=1001, automation_id="missing"))

    # _ensure_com checks HRESULT < 0 without swallowing errors
    with patch("ctypes.windll", create=True) as mock_windll:
        mock_windll.ole32.CoInitialize.return_value = -2147467259  # E_FAIL
        backend._thread_local.com_initialized = False
        with pytest.raises(UIAError):
            backend._ensure_com()


# ══════════════════════════════════════════════════════════════════════════════
# Category O — Phase 26I & 27A Final Acceptance Closure Tests
# ══════════════════════════════════════════════════════════════════════════════

def test_path_b_completely_rejected_even_with_matching_action_and_hwnd(tmp_path):
    """Verify Path B boolean confirmation is permanently rejected in UIASkill and ToolRegistry."""
    from core.tool_registry import _build_registry

    elem = _make_sample_element(
        hwnd=1001,
        auto_id="btn_act",
        patterns=["InvokePattern", "ValuePattern"],
    )
    backend = MockUIABackend(elements={1001: [elem]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend), audit_log_path=tmp_path / "audit.jsonl")

    for action_name, extra in (
        ("invoke_element", {}),
        ("set_value", {"value": "hello"}),
    ):
        req = SkillRequest(
            text=f"run {action_name}",
            intent=f"uia.{action_name}",
            confidence=1.0,
            action=action_name,
            action_args={
                "hwnd": 1001,
                "automation_id": "btn_act",
                "confirmed": True,
                "confirmed_action": action_name,
                "confirmed_hwnd": 1001,
                **extra,
            },
        )
        res = skill.execute(req, SkillContext(runtime=None))
        assert res.success is False
        assert res.data.get("needs_confirmation") is True
        assert res.data.get("operation_fingerprint")

    assert len(backend.invoked) == 0
    assert len(backend.set_values) == 0

    reg = _build_registry()
    invoke_tool = reg.get_tool("uia::invoke_element")
    set_val_tool = reg.get_tool("uia::set_value")
    with pytest.raises(PermissionError):
        invoke_tool.handler(
            hwnd=1001,
            automation_id="btn_act",
            confirmed=True,
            confirmed_action="invoke_element",
            confirmed_hwnd=1001,
            backend=backend,
        )
    with pytest.raises(PermissionError):
        set_val_tool.handler(
            hwnd=1001,
            automation_id="btn_act",
            value="hello",
            confirmed=True,
            confirmed_action="set_value",
            confirmed_hwnd=1001,
            backend=backend,
        )


def test_fingerprint_tampering_and_element_drift_raises_security_error(tmp_path):
    """Verify UI element drift or value mutation between Turn 1 and Turn 2 raises UIASecurityError."""
    from core.tool_registry import _build_registry

    elem_v1 = _make_sample_element(
        hwnd=1001,
        auto_id="btn_act",
        name="Save Draft",
        patterns=["InvokePattern", "ValuePattern"],
    )
    backend = MockUIABackend(elements={1001: [elem_v1]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend), audit_log_path=tmp_path / "audit.jsonl")
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

    # Turn 1: get fingerprint for "Save Draft"
    res1 = skill.execute(
        SkillRequest(
            text="invoke button",
            intent="uia.invoke",
            confidence=1.0,
            action="invoke_element",
            action_args={"hwnd": 1001, "automation_id": "btn_act"},
        ),
        SkillContext(runtime=None),
    )
    assert res1.data["needs_confirmation"] is True
    fp_v1 = res1.data["operation_fingerprint"]
    store.register("tok-drift-1", "plan-d", "step-1", fp_v1, ttl_seconds=300.0)

    # Simulate UI element name drifting from "Save Draft" to "Delete Account" before Turn 2
    elem_drifted = _make_sample_element(
        hwnd=1001,
        auto_id="btn_act",
        name="Delete Account",
        patterns=["InvokePattern", "ValuePattern"],
    )
    backend.elements[1001] = [elem_drifted]

    res2 = skill.execute(
        SkillRequest(
            text="invoke button",
            intent="uia.invoke",
            confidence=1.0,
            action="invoke_element",
            action_args={"hwnd": 1001, "automation_id": "btn_act"},
            metadata={
                "confirmation_token": "tok-drift-1",
                "plan_id": "plan-d",
                "step_id": "step-1",
                "confirmation_store": store,
            },
        ),
        SkillContext(runtime=None),
    )
    assert res2.success is False
    assert res2.data.get("status") == "security_error"
    assert len(backend.invoked) == 0

    # Also test ToolRegistry raises UIASecurityError when set_value payload is tampered
    reg = _build_registry()
    set_val_tool = reg.get_tool("uia::set_value")
    fp_safe_val = compute_uia_operation_fingerprint(
        "set_value", elem_drifted, UIALocator(hwnd=1001, automation_id="btn_act"), value="safe"
    )
    store.register("tok-drift-2", "plan-d", "step-2", fp_safe_val, ttl_seconds=300.0)
    with pytest.raises(UIASecurityError):
        set_val_tool.handler(
            hwnd=1001,
            automation_id="btn_act",
            value="malicious_override",
            confirmation_token="tok-drift-2",
            plan_id="plan-d",
            step_id="step-2",
            confirmation_store=store,
            backend=backend,
        )
    assert len(backend.set_values) == 0


def test_persistent_hash_chained_uia_audit_survives_restart(tmp_path):
    """Verify UIA audit log persists across instances, maintains SHA-256 chain, and redacts secrets."""
    audit_file = tmp_path / "uia_audit.jsonl"
    elem = _make_sample_element(
        hwnd=1001,
        auto_id="txt_secret",
        name="SensitiveDisplayTitle",
        patterns=["InvokePattern", "ValuePattern"],
    )
    backend = MockUIABackend(elements={1001: [elem]})
    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")

    skill = UIASkill(
        adapter=UIAAdapter(backend=backend, audit_log_path=audit_file),
        audit_log_path=audit_file,
    )

    # 1. Path B denied + auth request
    skill.execute(
        SkillRequest(
            text="set secret",
            intent="uia.set_value",
            confidence=1.0,
            action="set_value",
            action_args={
                "hwnd": 1001,
                "automation_id": "txt_secret",
                "value": "SuperSecretPayload999",
                "confirmed": True,
                "confirmed_action": "set_value",
                "confirmed_hwnd": 1001,
            },
        ),
        SkillContext(runtime=None),
    )

    # 2. Valid durable execution of set_value
    loc = UIALocator(hwnd=1001, automation_id="txt_secret")
    fp = compute_uia_operation_fingerprint("set_value", elem, loc, value="SuperSecretPayload999")
    raw_token = "SECRET_CONFIRMATION_TOKEN_VALUE_DO_NOT_LOG"
    store.register(raw_token, "plan-aud", "step-1", fp, ttl_seconds=300.0)
    res_ok = skill.execute(
        SkillRequest(
            text="set secret",
            intent="uia.set_value",
            confidence=1.0,
            action="set_value",
            action_args={"hwnd": 1001, "automation_id": "txt_secret", "value": "SuperSecretPayload999"},
            metadata={
                "confirmation_token": raw_token,
                "plan_id": "plan-aud",
                "step_id": "step-1",
                "confirmation_store": store,
            },
        ),
        SkillContext(runtime=None),
    )
    assert res_ok.success is True

    # 3. Cancellation and EmergencyStop events
    tok = CancellationToken()
    tok.cancel("user abort")
    skill.execute(
        SkillRequest(text="discover", intent="uia.discover_windows", confidence=1.0, action="discover_windows"),
        SkillContext(runtime=None, cancellation_token=tok),
    )
    estop = EmergencyStop()
    estop.activate("panic stop")
    skill.execute(
        SkillRequest(text="discover", intent="uia.discover_windows", confidence=1.0, action="discover_windows"),
        SkillContext(runtime=None, emergency_stop=estop),
    )

    # Simulate process restart with brand new UIAAuditLogger reading same file
    restarted_logger = UIAAuditLogger(log_path=audit_file)
    records = restarted_logger.read_all()
    assert len(records) >= 6
    chain_valid, chain_errors = restarted_logger.verify_chain()
    assert chain_valid is True
    assert chain_errors == []

    uia_events = {r.extra.get("uia_event") for r in records if isinstance(r.extra, dict)}
    assert {"auth_request", "auth_denied", "auth_granted", "exec_start", "exec_success", "cancellation", "emergency_stop"} <= uia_events

    raw_jsonl = audit_file.read_text(encoding="utf-8")
    assert raw_token not in raw_jsonl
    assert "SuperSecretPayload999" not in raw_jsonl
    assert "SensitiveDisplayTitle" not in raw_jsonl
    assert "dcs-ref:" in raw_jsonl


def test_agent_controller_full_two_turn_durable_uia_lifecycle(tmp_path):
    """Verify full Turn 1 -> DurableConfirmationStore -> Turn 2 -> Replay protection in AgentController."""
    from core.agent_controller import AgentController, AgentRequest, AgentState

    elem = _make_sample_element(hwnd=1001, auto_id="btn_act")
    backend = MockUIABackend(elements={1001: [elem]})
    skill = UIASkill(adapter=UIAAdapter(backend=backend), audit_log_path=tmp_path / "audit.jsonl")
    sm = SkillManager()
    sm.registry.register(skill)

    router = MagicMock()
    router.classify.return_value = MagicMock(
        intent="uia.invoke", confidence=0.95, entities=[], reason="uia"
    )
    decision = MagicMock()
    decision.decide.return_value = MagicMock(
        engine="uia", provider="none", planner_required=False, confidence=0.95
    )
    pm = MagicMock()
    pm.select_provider.return_value = ("none", "uia")
    mem = MagicMock()
    mem.search.return_value = []
    ctx = MagicMock()
    ctx.expand.return_value = "invoke button"
    ctx.resolve.return_value = "invoke button"

    store = DurableConfirmationStore(data_dir=tmp_path / "dcs")
    ctrl = AgentController(
        intent_router=router,
        decision_router=decision,
        provider_manager=pm,
        autonomous_planner=MagicMock(),
        execution_monitor=MagicMock(),
        memory=mem,
        context_engine=ctx,
    )
    ctrl.attach_skill_manager(sm)
    ctrl._durable_confirmation_store = store

    # Turn 1: Unconfirmed request yields WAITING_CONFIRMATION with durable binding metadata
    req1 = AgentRequest(
        text="invoke button",
        metadata={"action": "invoke_element", "action_args": {"hwnd": 1001, "automation_id": "btn_act"}},
    )
    resp1 = ctrl.handle(req1, runtime=MagicMock())
    assert resp1.state == AgentState.WAITING_CONFIRMATION
    assert resp1.needs_confirmation is True
    assert resp1.metadata.get("confirmation_token")
    assert resp1.metadata.get("operation_fingerprint")
    assert resp1.metadata.get("plan_id")
    assert resp1.metadata.get("step_id")
    assert len(backend.invoked) == 0

    # Path B attempt (confirmed=True without confirmation_token) must still fail closed
    req_path_b = AgentRequest(
        text="invoke button",
        metadata={
            "action": "invoke_element",
            "action_args": {
                "hwnd": 1001,
                "automation_id": "btn_act",
                "confirmed": True,
                "confirmed_action": "invoke_element",
                "confirmed_hwnd": 1001,
            },
            "confirmed": True,
            "confirmed_intent": "uia.invoke",
        },
    )
    resp_path_b = ctrl.handle(req_path_b, runtime=MagicMock())
    assert resp_path_b.state == AgentState.WAITING_CONFIRMATION
    assert len(backend.invoked) == 0

    # Turn 2: Resume with durable confirmation token & binding metadata
    req2 = AgentRequest(
        text="invoke button",
        metadata={
            "action": "invoke_element",
            "action_args": {"hwnd": 1001, "automation_id": "btn_act"},
            "confirmation_token": resp1.metadata["confirmation_token"],
            "binding_id": resp1.metadata["binding_id"],
            "plan_id": resp1.metadata["plan_id"],
            "step_id": resp1.metadata["step_id"],
            "operation_fingerprint": resp1.metadata["operation_fingerprint"],
        },
    )
    resp2 = ctrl.handle(req2, runtime=MagicMock())
    assert resp2.state == AgentState.COMPLETED
    assert resp2.success is True
    assert len(backend.invoked) == 1

    # Turn 3: Replay of same durable token fails closed
    resp3 = ctrl.handle(req2, runtime=MagicMock())
    assert resp3.state == AgentState.WAITING_CONFIRMATION
    assert len(backend.invoked) == 1


def test_uia_adapter_timeout_and_com_blocking_note_documented():
    """Verify OPERATION_TIMEOUT_MS constant and COM BLOCKING NOTE docstring (Task 6)."""
    assert OPERATION_TIMEOUT_MS == 5000
    assert UIAAdapter.__doc__ is not None
    assert "COM BLOCKING NOTE" in UIAAdapter.__doc__


def test_agent_loop_execute_step_impl_direct_guards():
    """Verify AgentLoop._execute_step_impl enforces EmergencyStop, CancellationToken, and confirmation directly."""
    from core.agent_loop import AgentLoop, ExecutionContext
    from core.autonomous_planner import PlanStep

    loop = AgentLoop()
    step_safe = PlanStep(id=1, engine="file", action="list_directory", description="list files")
    step_danger = PlanStep(id=2, engine="file", action="delete_file", description="delete important.txt")

    # 1. EmergencyStop blocks direct _execute_step_impl call
    estop = EmergencyStop()
    estop.activate("Loop containment")
    runtime = MagicMock()
    with pytest.raises(StoppedError):
        loop._execute_step_impl(step_safe, ExecutionContext(runtime=runtime, emergency_stop=estop))
    runtime.run.assert_not_called()

    # 2. CancellationToken blocks direct _execute_step_impl call
    tok = CancellationToken()
    tok.cancel("Loop aborted")
    with pytest.raises(CancelledError):
        loop._execute_step_impl(step_safe, ExecutionContext(runtime=runtime, cancellation_token=tok))
    runtime.run.assert_not_called()

    # 3. Dangerous step checks confirmation unless confirmation_fn returns True
    ok, res, err = loop._execute_step_impl(
        step_danger, ExecutionContext(runtime=runtime, confirmation_fn=lambda s: False)
    )
    assert ok is False
    assert res["status"] == "cancelled"
    assert "denied" in err.lower()
    runtime.run.assert_not_called()


def test_task_automation_direct_module_callers_and_real_audit_log(tmp_path):
    """Verify TaskAutomationEngine direct _call_* methods guard unconfirmed calls and log to real AuditLog."""
    from core.development.audit_record import AuditLog
    from modules.task_automation import TaskAutomationEngine

    audit_path = tmp_path / "task_audit.jsonl"
    real_audit = AuditLog(audit_path, enable_hash_chain=True)
    engine = TaskAutomationEngine(verbose=False)
    engine.attach_audit_log(real_audit)

    # Direct calls to consequential / unmapped handlers without confirmation must fail closed
    with pytest.raises(PermissionError):
        engine._call_file("delete_file", {"path": str(tmp_path / "x.txt")})
    with pytest.raises(PermissionError):
        engine._call_browser("submit_form", {"url": "https://example.com"})
    with pytest.raises(PermissionError):
        engine._call_vision("click_text", {"query": "Submit"})
    with pytest.raises(PermissionError):
        engine._call_keyboard("type_text", {"text": "hello"})

    # EmergencyStop blocks even SAFE direct _call_browser calls before opening browser
    estop = EmergencyStop()
    estop.activate("Direct browser guard")
    engine.attach_emergency_stop(estop)
    with pytest.raises(StoppedError):
        engine._call_browser("open_website", {"url": "https://example.com"})

    # Real AuditLog persisted records with intact hash chain
    records = real_audit.read_all()
    assert len(records) >= 5
    chain_valid, chain_errors = real_audit.verify_chain()
    assert chain_valid is True
    assert chain_errors == []

