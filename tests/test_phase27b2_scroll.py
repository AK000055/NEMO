"""
tests/test_phase27b2_scroll.py
=============================
Unit and integration tests for Phase 27B.2 ScrollPattern & ScrollItemPattern:
  - COM definitions, property IDs, vtable indices, capability probe
  - UIAPatternType.SCROLL / SCROLL_ITEM contract roundtrip
  - RequestInterpreter validation (percentage bounds, -1.0 sentinel, ScrollAmount, steps)
  - ScrollPatternHandler (prepare, verify_state +/-2% tolerance, axis checks, scroll_into_view)
  - Mock UIAAdapter parity across UIAInteractionEngine, UIASkill, and ORBIT_REGISTRY
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import pytest

from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import (
    UIAAdapter,
    UIAElementInfo,
    UIALocatorError,
    UIAPatternNotSupportedError,
    UIAWindowInfo,
)
from core.uia_com_defs import (
    IID_IUIAutomationScrollItemPattern,
    IID_IUIAutomationScrollPattern,
    IUIAutomationElementVtbl,
    IUIAutomationScrollItemPatternVtbl,
    IUIAutomationScrollPatternVtbl,
    ScrollAmount,
    UIA_ScrollHorizontallyScrollablePropertyId,
    UIA_ScrollHorizontalScrollPercentPropertyId,
    UIA_ScrollHorizontalViewSizePropertyId,
    UIA_ScrollItemPatternId,
    UIA_ScrollPatternId,
    UIA_ScrollPatternNoScroll,
    UIA_ScrollVerticallyScrollablePropertyId,
    UIA_ScrollVerticalScrollPercentPropertyId,
    UIA_ScrollVerticalViewSizePropertyId,
    UIACapabilityProbe,
)
from core.uia_contracts import (
    UIAContractError,
    UIALocator,
    UIAOperationRequest,
    UIAOperationStatus,
    UIAPatternType,
)
from core.uia_engine import (
    RequestInterpreter,
    ScrollPatternHandler,
    UIAInteractionEngine,
    parse_scroll_amount,
    validate_scroll_percent,
)


class _MockScrollBackend:
    def __init__(
        self,
        *,
        h_scrollable: bool = True,
        v_scrollable: bool = True,
        h_pct: float = 0.0,
        v_pct: float = 0.0,
        has_scroll: bool = True,
        has_scroll_item: bool = True,
    ) -> None:
        self.hwnd = 5001
        self.h_scrollable = h_scrollable
        self.v_scrollable = v_scrollable
        self.h_pct = h_pct
        self.v_pct = v_pct
        self.has_scroll = has_scroll
        self.has_scroll_item = has_scroll_item
        self.scroll_calls: List[Dict[str, Any]] = []
        self.siv_calls: List[Any] = []

    def is_available(self) -> bool:
        return True

    def discover_windows(self, cancellation_token=None):
        return [
            UIAWindowInfo(
                hwnd=self.hwnd,
                process_id=1234,
                process_name="mock.exe",
                window_title="Mock Scroll Window",
                class_name="MockClass",
                is_visible=True,
                is_enabled=True,
                automation_id="MockWin",
                provenance={"is_untrusted": True},
            )
        ]

    def inspect_window(self, hwnd: int, max_depth: int = 5, cancellation_token=None):
        return {"window": {"hwnd": hwnd}, "elements": [], "element_count": 0, "is_untrusted": True}

    def get_process_name(self, hwnd: int) -> str:
        return "mock.exe"

    def inspect_window_elements(self, hwnd: int, max_depth: int = 8, max_elements: int = 200):
        return [self.resolve_element(hwnd, None)]

    def resolve_element(self, hwnd: int, locator, cancellation_token=None):
        patterns: List[str] = []
        if self.has_scroll:
            patterns.append("ScrollPattern")
        if self.has_scroll_item:
            patterns.append("ScrollItemPattern")
        elem = UIAElementInfo(
            control_type="List",
            name="Items",
            automation_id=getattr(locator, "automation_id", None) or "list_1",
            class_name="ListBox",
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=patterns,
            value=None,
            hwnd=hwnd,
            process_id=1234,
            depth=1,
        )
        object.__setattr__(elem, "horizontally_scrollable", self.h_scrollable)
        object.__setattr__(elem, "vertically_scrollable", self.v_scrollable)
        object.__setattr__(elem, "horizontal_scroll_percent", self.h_pct)
        object.__setattr__(elem, "vertical_scroll_percent", self.v_pct)
        return elem

    def _state(self, op: str) -> Dict[str, Any]:
        return {
            "operation": op,
            "horizontal_scroll_percent": self.h_pct if self.h_scrollable else UIA_ScrollPatternNoScroll,
            "vertical_scroll_percent": self.v_pct if self.v_scrollable else UIA_ScrollPatternNoScroll,
            "horizontal_view_size": 50.0,
            "vertical_view_size": 25.0,
            "horizontally_scrollable": self.h_scrollable,
            "vertically_scrollable": self.v_scrollable,
        }

    def scroll_vertical(self, hwnd, locator, *, amount=ScrollAmount.SMALL_INCREMENT, steps=1, **_kw):
        amt = parse_scroll_amount(amount)
        self.scroll_calls.append({"axis": "vertical", "amount": amt, "steps": steps})
        delta = 10.0 * steps if amt in (ScrollAmount.SMALL_INCREMENT, ScrollAmount.LARGE_INCREMENT) else -10.0 * steps
        self.v_pct = max(0.0, min(100.0, self.v_pct + delta))
        st = self._state("scroll_vertical")
        st["scrolled"] = True
        return st

    def scroll_horizontal(self, hwnd, locator, *, amount=ScrollAmount.SMALL_INCREMENT, steps=1, **_kw):
        amt = parse_scroll_amount(amount)
        self.scroll_calls.append({"axis": "horizontal", "amount": amt, "steps": steps})
        delta = 10.0 * steps if amt in (ScrollAmount.SMALL_INCREMENT, ScrollAmount.LARGE_INCREMENT) else -10.0 * steps
        self.h_pct = max(0.0, min(100.0, self.h_pct + delta))
        st = self._state("scroll_horizontal")
        st["scrolled"] = True
        return st

    def set_scroll_percent(self, hwnd, locator, *, horizontal_percent=-1.0, vertical_percent=-1.0, **_kw):
        if float(horizontal_percent) != UIA_ScrollPatternNoScroll:
            self.h_pct = float(horizontal_percent)
        if float(vertical_percent) != UIA_ScrollPatternNoScroll:
            self.v_pct = float(vertical_percent)
        st = self._state("set_scroll_percent")
        st["within_tolerance"] = True
        return st

    def scroll_into_view(self, hwnd, locator, **_kw):
        self.siv_calls.append(locator)
        return {
            "operation": "scroll_into_view",
            "scrolled_into_view": True,
            "is_offscreen": False,
            "bounding_rectangle": [10.0, 20.0, 120.0, 24.0],
            "in_viewport": True,
        }

    def get_scroll_state(self, hwnd, locator, **_kw):
        return self._state("get_scroll_state")


class _MockScrollAdapter(UIAAdapter):
    def scroll_vertical(self, hwnd, locator, **kw):
        return self._backend.scroll_vertical(hwnd, locator, **kw)

    def scroll_horizontal(self, hwnd, locator, **kw):
        return self._backend.scroll_horizontal(hwnd, locator, **kw)

    def set_scroll_percent(self, hwnd, locator, **kw):
        return self._backend.set_scroll_percent(hwnd, locator, **kw)

    def scroll_into_view(self, hwnd, locator, **kw):
        return self._backend.scroll_into_view(hwnd, locator, **kw)

    def get_scroll_state(self, hwnd, locator, **kw):
        return self._backend.get_scroll_state(hwnd, locator, **kw)


def test_scroll_com_defs_and_vtable_indices():
    assert UIA_ScrollPatternId == 10004
    assert UIA_ScrollItemPatternId == 10017
    assert str(IID_IUIAutomationScrollPattern).upper() == "{88F4D42A-E881-459D-A77C-73BBBB7E02DC}"
    assert str(IID_IUIAutomationScrollItemPattern).upper() == "{B488300F-D015-4F19-9C29-BB595E3645EF}"
    assert UIA_ScrollHorizontalScrollPercentPropertyId == 30053
    assert UIA_ScrollHorizontalViewSizePropertyId == 30054
    assert UIA_ScrollVerticalScrollPercentPropertyId == 30055
    assert UIA_ScrollVerticalViewSizePropertyId == 30056
    assert UIA_ScrollHorizontallyScrollablePropertyId == 30057
    assert UIA_ScrollVerticallyScrollablePropertyId == 30058
    assert UIA_ScrollPatternNoScroll == -1.0

    assert ScrollAmount.LARGE_DECREMENT == 0
    assert ScrollAmount.SMALL_DECREMENT == 1
    assert ScrollAmount.NO_AMOUNT == 2
    assert ScrollAmount.LARGE_INCREMENT == 3
    assert ScrollAmount.SMALL_INCREMENT == 4

    assert IUIAutomationScrollPatternVtbl.Scroll == 3
    assert IUIAutomationScrollPatternVtbl.SetScrollPercent == 4
    assert IUIAutomationScrollPatternVtbl.get_CurrentHorizontalScrollPercent == 5
    assert IUIAutomationScrollPatternVtbl.get_CurrentVerticalScrollPercent == 6
    assert IUIAutomationScrollPatternVtbl.get_CurrentHorizontalViewSize == 7
    assert IUIAutomationScrollPatternVtbl.get_CurrentVerticalViewSize == 8
    assert IUIAutomationScrollPatternVtbl.get_CurrentHorizontallyScrollable == 9
    assert IUIAutomationScrollPatternVtbl.get_CurrentVerticallyScrollable == 10
    assert IUIAutomationScrollItemPatternVtbl.ScrollIntoView == 3
    assert IUIAutomationElementVtbl.get_CurrentBoundingRectangle == 43

    assert hasattr(UIACapabilityProbe, "probe_scroll_pattern")
    assert hasattr(UIACapabilityProbe, "probe_scroll_item_pattern")


def test_scroll_contract_enum_roundtrip():
    assert UIAPatternType.SCROLL.value == "scroll"
    assert UIAPatternType.SCROLL_ITEM.value == "scroll_item"

    req = UIAOperationRequest.create(
        operation_type="set_scroll_percent",
        control_pattern=UIAPatternType.SCROLL,
        locator=UIALocator(hwnd=5001, automation_id="list_1"),
        arguments={"horizontal_percent": -1.0, "vertical_percent": 50.0},
    )
    rehydrated = UIAOperationRequest.from_dict(req.to_dict())
    assert rehydrated.control_pattern == UIAPatternType.SCROLL
    assert rehydrated.arguments["vertical_percent"] == 50.0


def test_scroll_request_interpreter_validation():
    loc = UIALocator(hwnd=5001, automation_id="list_1")

    # Valid percentages and -1.0 NoScroll sentinel
    req = RequestInterpreter.interpret(
        "set_scroll_percent",
        hwnd=5001,
        locator=loc,
        arguments={"horizontal_percent": -1.0, "vertical_percent": 75.5},
    )
    assert req.arguments["horizontal_percent"] == -1.0
    assert req.arguments["vertical_percent"] == 75.5

    # Invalid percentage bounds
    for bad in (-2.0, -0.5, 100.1, float("nan"), float("inf"), True, "not_a_num"):
        with pytest.raises(UIAContractError):
            validate_scroll_percent(bad, "vertical_percent")

    # Both axes set to NoScroll (-1.0) is rejected
    with pytest.raises(UIAContractError):
        RequestInterpreter.interpret(
            "set_scroll_percent",
            hwnd=5001,
            locator=loc,
            arguments={"horizontal_percent": -1.0, "vertical_percent": -1.0},
        )

    # Scroll amount aliases & step bounds
    req_sv = RequestInterpreter.interpret(
        "scroll_vertical",
        hwnd=5001,
        locator=loc,
        arguments={"amount": "page_down", "steps": 3},
    )
    assert req_sv.arguments["amount"] == int(ScrollAmount.LARGE_INCREMENT)
    assert req_sv.arguments["steps"] == 3

    for bad_steps in (0, -1, 51, True, "3"):
        with pytest.raises(UIAContractError):
            RequestInterpreter.interpret(
                "scroll_vertical",
                hwnd=5001,
                locator=loc,
                arguments={"amount": "small_increment", "steps": bad_steps},
            )

    with pytest.raises(UIAContractError):
        RequestInterpreter.interpret(
            "scroll_horizontal",
            hwnd=5001,
            locator=loc,
            arguments={"amount": "diagonal"},
        )

    # Missing hwnd or vague locator rejected
    with pytest.raises(UIALocatorError):
        RequestInterpreter.interpret("scroll_into_view", hwnd=5001, locator=UIALocator(hwnd=5001))


def test_scroll_handler_prepare_and_verify_state():
    handler = ScrollPatternHandler()
    assert handler.risk_level == "LOW"
    assert handler.requires_mutation_permit is False

    # Missing ScrollPattern -> UNSUPPORTED_PATTERN
    prep_no_pat = handler.prepare({"supported_patterns": ["InvokePattern"]}, "scroll_vertical", {})
    assert prep_no_pat["supported"] is False
    assert prep_no_pat["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    # Missing ScrollItemPattern -> UNSUPPORTED_PATTERN
    prep_no_siv = handler.prepare({"supported_patterns": ["ScrollPattern"]}, "scroll_into_view", {})
    assert prep_no_siv["supported"] is False
    assert prep_no_siv["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    # Non-scrollable vertical axis -> UNSUPPORTED_PATTERN
    prep_no_v = handler.prepare(
        {
            "supported_patterns": ["ScrollPattern"],
            "vertically_scrollable": False,
            "horizontally_scrollable": True,
        },
        "scroll_vertical",
        {},
    )
    assert prep_no_v["supported"] is False
    assert prep_no_v["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    # Non-scrollable horizontal axis -> UNSUPPORTED_PATTERN
    prep_no_h = handler.prepare(
        {
            "supported_patterns": ["ScrollPattern"],
            "vertically_scrollable": True,
            "horizontally_scrollable": False,
        },
        "set_scroll_percent",
        {"horizontal_percent": 40.0, "vertical_percent": -1.0},
    )
    assert prep_no_h["supported"] is False
    assert prep_no_h["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    # verify_state +/-2% tolerance
    assert handler.verify_state({}, {"vertical_scroll_percent": 50.0}, "set_scroll_percent", {"vertical_percent": 50.0, "horizontal_percent": -1.0}) is True
    assert handler.verify_state({}, {"vertical_scroll_percent": 52.0}, "set_scroll_percent", {"vertical_percent": 50.0, "horizontal_percent": -1.0}) is True
    assert handler.verify_state({}, {"vertical_scroll_percent": 48.0}, "set_scroll_percent", {"vertical_percent": 50.0, "horizontal_percent": -1.0}) is True
    assert handler.verify_state({}, {"vertical_scroll_percent": 52.1}, "set_scroll_percent", {"vertical_percent": 50.0, "horizontal_percent": -1.0}) is False
    assert handler.verify_state({}, {"horizontal_scroll_percent": -1.0}, "set_scroll_percent", {"horizontal_percent": 25.0, "vertical_percent": -1.0}) is False

    # verify_state scroll_into_view & get_scroll_state
    assert handler.verify_state({}, {"is_offscreen": False}, "scroll_into_view", {}) is True
    assert handler.verify_state({"vertical_scroll_percent": 0.0}, {"vertical_scroll_percent": 30.0}, "scroll_into_view", {}) is True
    assert handler.verify_state({}, {"horizontal_scroll_percent": -1.0}, "get_scroll_state", {}) is True


def test_scroll_engine_skill_and_registry_mock_parity(tmp_path):
    backend = _MockScrollBackend(h_scrollable=True, v_scrollable=True)
    adapter = _MockScrollAdapter(backend=backend)
    engine = UIAInteractionEngine(adapter=adapter)
    loc = UIALocator(hwnd=5001, automation_id="list_1")

    r_state = engine.execute_action("get_scroll_state", hwnd=5001, locator=loc)
    assert r_state.status == UIAOperationStatus.SUCCESS
    assert r_state.may_have_mutated is False

    r_sv = engine.execute_action("scroll_vertical", hwnd=5001, locator=loc, arguments={"amount": "small_increment", "steps": 2})
    assert r_sv.status == UIAOperationStatus.SUCCESS
    assert r_sv.verified_state["vertical_scroll_percent"] == 20.0

    r_sh = engine.execute_action("scroll_horizontal", hwnd=5001, locator=loc, arguments={"amount": "large_increment", "steps": 1})
    assert r_sh.status == UIAOperationStatus.SUCCESS
    assert r_sh.verified_state["horizontal_scroll_percent"] == 10.0

    r_pct = engine.execute_action("set_scroll_percent", hwnd=5001, locator=loc, arguments={"vertical_percent": 65.0})
    assert r_pct.status == UIAOperationStatus.SUCCESS
    assert r_pct.verified_state["vertical_scroll_percent"] == 65.0

    r_siv = engine.execute_action("scroll_into_view", hwnd=5001, locator=loc)
    assert r_siv.status == UIAOperationStatus.SUCCESS
    assert r_siv.verified_state["in_viewport"] is True

    # Non-scrollable axis fails cleanly with UNSUPPORTED_PATTERN
    no_h_adapter = _MockScrollAdapter(backend=_MockScrollBackend(h_scrollable=False, v_scrollable=True))
    no_h_engine = UIAInteractionEngine(adapter=no_h_adapter)
    r_unsup = no_h_engine.execute_action("scroll_horizontal", hwnd=5001, locator=loc)
    assert r_unsup.status == UIAOperationStatus.UNSUPPORTED_PATTERN

    # UIASkill routing without confirmation token (LOW risk)
    skill = UIASkill(adapter=adapter, audit_log_path=tmp_path / "scroll_audit.jsonl")
    ctx = SkillContext(runtime=None)
    skill_res = skill.execute(
        SkillRequest(
            text="scroll list",
            intent="uia.scroll_vertical",
            confidence=1.0,
            action="scroll_vertical",
            action_args={"hwnd": 5001, "automation_id": "list_1", "amount": "small_increment"},
        ),
        ctx,
    )
    assert skill_res.success is True
    assert skill_res.data["is_untrusted"] is True

    # ToolRegistry registrations: navigation scroll ops are LOW, get_scroll_state is SAFE
    expected_risk = {
        "uia::scroll_vertical": RiskLevel.LOW,
        "uia::scroll_horizontal": RiskLevel.LOW,
        "uia::set_scroll_percent": RiskLevel.LOW,
        "uia::scroll_into_view": RiskLevel.LOW,
        "uia::get_scroll_state": RiskLevel.SAFE,
    }
    for tool_name, exp_r in expected_risk.items():
        td = ORBIT_REGISTRY.get_tool(tool_name)
        assert td is not None, f"Missing tool {tool_name}"
        assert td.risk == exp_r
        assert callable(td.handler)

    reg_out = ORBIT_REGISTRY.get_tool("uia::set_scroll_percent").handler(
        hwnd=5001,
        automation_id="list_1",
        vertical_percent=80.0,
        backend=backend,
    )
    assert reg_out["success"] is True
    assert reg_out["verified_state"]["vertical_scroll_percent"] == 80.0
