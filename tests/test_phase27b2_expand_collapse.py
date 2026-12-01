"""
tests/test_phase27b2_expand_collapse.py
======================================
Unit and integration tests for Phase 27B.2 ExpandCollapsePattern:
  - COM definitions, property ID, vtable indices, capability probe
  - UIAPatternType.EXPAND_COLLAPSE contract roundtrip
  - ExpandCollapsePatternHandler (prepare, LeafNode rejection, idempotent no-op, verify_state)
  - Mock UIAAdapter parity across UIAInteractionEngine, UIASkill, and ORBIT_REGISTRY
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest

from core.skills.base import SkillContext, SkillRequest
from core.skills.uia_skill import UIASkill
from core.tool_registry import ORBIT_REGISTRY, RiskLevel
from core.uia_adapter import UIAAdapter, UIAElementInfo, UIAWindowInfo
from core.uia_com_defs import (
    ExpandCollapseState,
    IID_IUIAutomationExpandCollapsePattern,
    IUIAutomationExpandCollapsePatternVtbl,
    UIA_ExpandCollapseExpandCollapseStatePropertyId,
    UIA_ExpandCollapsePatternId,
    UIACapabilityProbe,
)
from core.uia_contracts import UIALocator, UIAOperationRequest, UIAOperationStatus, UIAPatternType
from core.uia_engine import ExpandCollapsePatternHandler, UIAInteractionEngine


class _MockExpandBackend:
    def __init__(self, initial_state: int = int(ExpandCollapseState.COLLAPSED), supported: bool = True) -> None:
        self.hwnd = 6001
        self.state = initial_state
        self.supported = supported
        self.expand_calls = 0
        self.collapse_calls = 0

    def is_available(self) -> bool:
        return True

    def discover_windows(self, cancellation_token=None):
        return [
            UIAWindowInfo(
                hwnd=self.hwnd,
                process_id=2345,
                process_name="mock.exe",
                window_title="Mock Tree",
                class_name="MockTree",
                is_visible=True,
                is_enabled=True,
                automation_id="TreeWin",
                provenance={"is_untrusted": True},
            )
        ]

    def get_process_name(self, hwnd: int) -> str:
        return "mock.exe"

    def inspect_window_elements(self, hwnd: int, max_depth: int = 8, max_elements: int = 200):
        return [self.resolve_element(hwnd, None)]

    def resolve_element(self, hwnd: int, locator, cancellation_token=None):
        elem = UIAElementInfo(
            control_type="TreeItem",
            name="Folder",
            automation_id=getattr(locator, "automation_id", None) or "node_1",
            class_name="SysTreeView32",
            is_enabled=True,
            is_offscreen=False,
            is_password=False,
            supported_patterns=["ExpandCollapsePattern"] if self.supported else ["InvokePattern"],
            value=None,
            hwnd=hwnd,
            process_id=2345,
            depth=1,
        )
        object.__setattr__(elem, "expand_collapse_state", self.state)
        return elem

    def expand(self, hwnd, locator):
        self.expand_calls += 1
        self.state = int(ExpandCollapseState.EXPANDED)
        return {"operation": "expand", "expand_collapse_state": self.state, "noop": False}

    def collapse(self, hwnd, locator):
        self.collapse_calls += 1
        self.state = int(ExpandCollapseState.COLLAPSED)
        return {"operation": "collapse", "expand_collapse_state": self.state, "noop": False}

    def toggle_expand(self, hwnd, locator):
        if self.state == int(ExpandCollapseState.COLLAPSED):
            res = self.expand(hwnd, locator)
        else:
            res = self.collapse(hwnd, locator)
        res["operation"] = "toggle_expand"
        return res

    def get_expand_state(self, hwnd, locator):
        return {"operation": "get_expand_state", "expand_collapse_state": self.state}


class _MockExpandAdapter(UIAAdapter):
    def expand(self, hwnd, locator):
        return self._backend.expand(hwnd, locator)

    def collapse(self, hwnd, locator):
        return self._backend.collapse(hwnd, locator)

    def toggle_expand(self, hwnd, locator):
        return self._backend.toggle_expand(hwnd, locator)

    def get_expand_state(self, hwnd, locator):
        return self._backend.get_expand_state(hwnd, locator)


def test_expand_collapse_com_defs_and_contract():
    assert UIA_ExpandCollapsePatternId == 10005
    assert UIA_ExpandCollapseExpandCollapseStatePropertyId == 30070
    assert str(IID_IUIAutomationExpandCollapsePattern).upper() == "{619BE086-1F4E-4EE4-BAFA-210128738730}"

    assert ExpandCollapseState.COLLAPSED == 0
    assert ExpandCollapseState.EXPANDED == 1
    assert ExpandCollapseState.PARTIALLY_EXPANDED == 2
    assert ExpandCollapseState.LEAF_NODE == 3

    assert IUIAutomationExpandCollapsePatternVtbl.Expand == 3
    assert IUIAutomationExpandCollapsePatternVtbl.Collapse == 4
    assert IUIAutomationExpandCollapsePatternVtbl.get_CurrentExpandCollapseState == 5
    assert hasattr(UIACapabilityProbe, "probe_expand_collapse_pattern")

    assert UIAPatternType.EXPAND_COLLAPSE.value == "expand_collapse"
    req = UIAOperationRequest.create(
        operation_type="expand",
        control_pattern=UIAPatternType.EXPAND_COLLAPSE,
        locator=UIALocator(hwnd=6001, automation_id="node_1"),
    )
    assert UIAOperationRequest.from_dict(req.to_dict()).control_pattern == UIAPatternType.EXPAND_COLLAPSE


def test_expand_collapse_handler_prepare_and_verify():
    handler = ExpandCollapsePatternHandler()
    assert handler.risk_level == "LOW"
    assert handler.requires_mutation_permit is False

    # Missing pattern
    prep_missing = handler.prepare({"supported_patterns": ["InvokePattern"]}, "expand", {})
    assert prep_missing["supported"] is False
    assert prep_missing["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    # LeafNode rejected for mutating expand/collapse/toggle_expand, allowed for get_expand_state
    for op in ("expand", "collapse", "toggle_expand"):
        prep_leaf = handler.prepare(
            {"supported_patterns": ["ExpandCollapsePattern"], "expand_collapse_state": int(ExpandCollapseState.LEAF_NODE)},
            op,
            {},
        )
        assert prep_leaf["supported"] is False
        assert prep_leaf["status"] == UIAOperationStatus.UNSUPPORTED_PATTERN

    prep_leaf_read = handler.prepare(
        {"supported_patterns": ["ExpandCollapsePattern"], "expand_collapse_state": int(ExpandCollapseState.LEAF_NODE)},
        "get_expand_state",
        {},
    )
    assert prep_leaf_read["supported"] is True

    # Already-in-state triggers noop flag
    assert handler.prepare(
        {"supported_patterns": ["ExpandCollapsePattern"], "expand_collapse_state": 1},
        "expand",
        {},
    )["noop"] is True
    assert handler.prepare(
        {"supported_patterns": ["ExpandCollapsePattern"], "expand_collapse_state": 0},
        "collapse",
        {},
    )["noop"] is True

    # verify_state transitions
    assert handler.verify_state({}, {"expand_collapse_state": 1}, "expand", {}) is True
    assert handler.verify_state({}, {"expand_collapse_state": 2}, "expand", {}) is True
    assert handler.verify_state({}, {"expand_collapse_state": 0}, "expand", {}) is False
    assert handler.verify_state({}, {"expand_collapse_state": 0}, "collapse", {}) is True
    assert handler.verify_state({}, {"expand_collapse_state": 1}, "collapse", {}) is False
    assert handler.verify_state({"expand_collapse_state": 0}, {"expand_collapse_state": 1}, "toggle_expand", {}) is True
    assert handler.verify_state({"expand_collapse_state": 1}, {"expand_collapse_state": 0}, "toggle_expand", {}) is True


def test_expand_collapse_idempotent_noop_and_mock_parity(tmp_path):
    backend = _MockExpandBackend(initial_state=int(ExpandCollapseState.COLLAPSED))
    adapter = _MockExpandAdapter(backend=backend)
    engine = UIAInteractionEngine(adapter=adapter)
    loc = UIALocator(hwnd=6001, automation_id="node_1")

    # Collapse while already collapsed -> SUCCESS no-op without calling backend.collapse
    r_noop_col = engine.execute_action("collapse", hwnd=6001, locator=loc)
    assert r_noop_col.status == UIAOperationStatus.SUCCESS
    assert r_noop_col.may_have_mutated is False
    assert r_noop_col.verified_state["noop"] is True
    assert backend.collapse_calls == 0

    # Expand -> mutates to EXPANDED
    r_exp = engine.execute_action("expand", hwnd=6001, locator=loc)
    assert r_exp.status == UIAOperationStatus.SUCCESS
    assert r_exp.verified_state["expand_collapse_state"] == int(ExpandCollapseState.EXPANDED)
    assert backend.expand_calls == 1

    # Expand while already expanded -> SUCCESS no-op without calling backend.expand again
    r_noop_exp = engine.execute_action("expand", hwnd=6001, locator=loc)
    assert r_noop_exp.status == UIAOperationStatus.SUCCESS
    assert r_noop_exp.may_have_mutated is False
    assert r_noop_exp.verified_state["noop"] is True
    assert backend.expand_calls == 1

    # toggle_expand collapses back
    r_tog = engine.execute_action("toggle_expand", hwnd=6001, locator=loc)
    assert r_tog.status == UIAOperationStatus.SUCCESS
    assert r_tog.verified_state["expand_collapse_state"] == int(ExpandCollapseState.COLLAPSED)
    assert backend.collapse_calls == 1

    # LeafNode -> UNSUPPORTED_PATTERN
    leaf_adapter = _MockExpandAdapter(backend=_MockExpandBackend(initial_state=int(ExpandCollapseState.LEAF_NODE)))
    leaf_engine = UIAInteractionEngine(adapter=leaf_adapter)
    r_leaf = leaf_engine.execute_action("expand", hwnd=6001, locator=loc)
    assert r_leaf.status == UIAOperationStatus.UNSUPPORTED_PATTERN

    # UIASkill + ToolRegistry SAFE verification
    skill = UIASkill(adapter=adapter, audit_log_path=tmp_path / "ec_audit.jsonl")
    res_skill = skill.execute(
        SkillRequest(
            text="expand node",
            intent="uia.expand",
            confidence=1.0,
            action="expand",
            action_args={"hwnd": 6001, "automation_id": "node_1"},
        ),
        SkillContext(runtime=None),
    )
    assert res_skill.success is True
    assert res_skill.data["is_untrusted"] is True

    expected_risk = {
        "uia::expand": RiskLevel.LOW,
        "uia::collapse": RiskLevel.LOW,
        "uia::toggle_expand": RiskLevel.LOW,
        "uia::get_expand_state": RiskLevel.SAFE,
    }
    for tool_name, exp_r in expected_risk.items():
        td = ORBIT_REGISTRY.get_tool(tool_name)
        assert td is not None, f"Missing tool {tool_name}"
        assert td.risk == exp_r
        assert callable(td.handler)

    reg_res = ORBIT_REGISTRY.get_tool("uia::get_expand_state").handler(
        hwnd=6001,
        automation_id="node_1",
        backend=backend,
    )
    assert reg_res["verified_state"]["expand_collapse_state"] == int(ExpandCollapseState.EXPANDED)
