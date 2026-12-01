"""
tests/test_phase27b3_risk_classification.py
===========================================
M0 — Mandatory risk-classification verification across ToolRegistry,
UIAAdapter, UIAInteractionEngine, UIAManifest, AgentLoop, AgentController,
and TaskAutomationEngine.
"""

from __future__ import annotations

import pytest

from core.agent_controller import (
    INTENT_TO_ACTION,
    _DESTRUCTIVE_INTENTS,
)
from core.agent_loop import _DANGEROUS_ACTIONS
from core.decision_router import _INTENT_PLANNER_REQUIRED, _INTENT_TO_ENGINE, _INTENT_TO_PROVIDER
from core.intent_router import INTENT_REGISTRY
from core.tool_registry import ORBIT_REGISTRY, RiskLevel, classify_action_risk
from core.uia_adapter import UIA_OPERATION_RISK, get_uia_operation_risk
from core.uia_engine import OPERATION_RISK_LEVEL, get_operation_risk


EXPECTED_UIA_TOOL_RISKS = {
    # Read-only inspection / state queries -> SAFE
    "uia::discover_windows": RiskLevel.SAFE,
    "uia::inspect_window": RiskLevel.SAFE,
    "uia::inspect_element": RiskLevel.SAFE,
    "uia::get_scroll_state": RiskLevel.SAFE,
    "uia::get_expand_state": RiskLevel.SAFE,
    "uia::get_toggle_state": RiskLevel.SAFE,
    # Bounded navigation -> LOW
    "uia::set_focus": RiskLevel.LOW,
    "uia::scroll_vertical": RiskLevel.LOW,
    "uia::scroll_horizontal": RiskLevel.LOW,
    "uia::set_scroll_percent": RiskLevel.LOW,
    "uia::scroll_into_view": RiskLevel.LOW,
    "uia::expand": RiskLevel.LOW,
    "uia::collapse": RiskLevel.LOW,
    "uia::toggle_expand": RiskLevel.LOW,
    # Consequential state / activation mutations -> DANGEROUS
    "uia::invoke_element": RiskLevel.DANGEROUS,
    "uia::set_value": RiskLevel.DANGEROUS,
    "uia::toggle": RiskLevel.DANGEROUS,
    "uia::set_toggle_state": RiskLevel.DANGEROUS,
}


def test_tool_registry_uia_risk_policy_alignment():
    assert RiskLevel.LOW.value == "LOW"
    for tool_name, expected_risk in EXPECTED_UIA_TOOL_RISKS.items():
        tool = ORBIT_REGISTRY.get_tool(tool_name)
        assert tool is not None, f"Missing UIA tool {tool_name}"
        assert tool.risk == expected_risk, f"{tool_name} expected {expected_risk}, got {tool.risk}"
        action = tool_name.split("::", 1)[1]
        assert classify_action_risk(action, module="uia") == expected_risk
        assert get_operation_risk(action) == expected_risk.value


def test_uia_adapter_no_medium_risk_and_fail_closed():
    assert "medium_risk" not in UIA_OPERATION_RISK.values()
    assert UIA_OPERATION_RISK["select_item"] == "consequential"
    assert UIA_OPERATION_RISK["add_to_selection"] == "consequential"
    assert UIA_OPERATION_RISK["remove_from_selection"] == "consequential"
    assert UIA_OPERATION_RISK["activate_menu_item"] == "consequential"
    assert get_uia_operation_risk("unmapped_uia_op_xyz") == "consequential"
    assert get_operation_risk("unmapped_uia_op_xyz") == "DANGEROUS"
    assert OPERATION_RISK_LEVEL["set_toggle_state"] == "DANGEROUS"
    assert ORBIT_REGISTRY.get_action_risk("unmapped_uia_op_xyz", module="uia") == RiskLevel.DANGEROUS


def test_routers_controller_and_loop_cover_consequential_uia_ops():
    consequential_intents = (
        "uia.invoke_element",
        "uia.set_value",
        "uia.toggle",
        "uia.set_toggle_state",
    )
    for intent in consequential_intents:
        assert intent in _DESTRUCTIVE_INTENTS
        assert intent in INTENT_TO_ACTION
        assert intent in _DANGEROUS_ACTIONS
        assert intent in INTENT_REGISTRY
        assert _INTENT_TO_ENGINE[intent] == "uia"
        assert _INTENT_TO_PROVIDER[intent] == "none"
        assert _INTENT_PLANNER_REQUIRED[intent] is False
