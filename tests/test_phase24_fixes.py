"""
tests/test_phase24_fixes.py
===========================
Phase 24: Bug fix verification test suite:
- Task 1: Stage 6 Confirmation Bypass when request.metadata["confirmed"] is True (test_b1)
- Task 2: Keyboard Resolver registration and type_text execution in TaskAutomationEngine (test_b2, test_b3, test_b4)
"""
from __future__ import annotations

import unittest
from unittest import mock
from unittest.mock import MagicMock, patch

import pytest

from core.agent_controller import AgentController, AgentRequest, AgentResponse, AgentState
from modules.task_automation import TaskAutomationEngine
from core.nlp_workflow_parser import NLPWorkflowParser
from core.computer_use.input import InputManager, InputResult


# ── Test Fixtures ─────────────────────────────────────────────────────────────

def _build_test_controller() -> AgentController:
    """Create an AgentController with mock subsystems for testing Stage 6."""
    intent_router = mock.MagicMock()
    decision_router = mock.MagicMock()
    provider_manager = mock.MagicMock()
    autonomous_planner = mock.MagicMock()
    execution_monitor = mock.MagicMock()
    memory = mock.MagicMock()
    context_engine = mock.MagicMock()

    intent_res = mock.MagicMock()
    intent_res.intent = "system.shutdown"
    intent_res.confidence = 0.95
    intent_res.method = "keyword"
    intent_res.source = "cli"
    intent_res.entities = {}
    intent_res.reason = "matched shutdown"
    intent_res.classification_time_ms = 1.0

    dec_res = mock.MagicMock()
    dec_res.engine = "system"
    dec_res.provider = "none"
    dec_res.planner_required = False
    dec_res.confidence = 0.95
    dec_res.decision_time_ms = 1.0
    dec_res.reason = "system"

    intent_router.classify.return_value = intent_res
    decision_router.decide.return_value = dec_res
    provider_manager.select_provider.return_value = ("gemini", "best score")
    provider_manager.record_request.return_value = None
    memory.resolve_alias.return_value = ("test", None)
    memory.get_preferences.return_value = {}
    context_engine._context = None

    return AgentController(
        intent_router=intent_router,
        decision_router=decision_router,
        provider_manager=provider_manager,
        autonomous_planner=autonomous_planner,
        execution_monitor=execution_monitor,
        memory=memory,
        context_engine=context_engine,
        verbose=False,
    )


# ── Task 1 Tests: Stage 6 Confirmation Bypass ────────────────────────────────

def test_b1_confirmed_flag_bypasses_stage6_reprompt():
    """
    Phase 25A update (FIND-SEC-01 fix):
    Stage 6 now requires confirmed=True AND confirmed_intent == classified intent.

    Verifies three cases:
    1. Unconfirmed request → WAITING_CONFIRMATION (unchanged).
    2. Bare confirmed=True (no confirmed_intent) → WAITING_CONFIRMATION
       (FIND-SEC-01: bare boolean is no longer sufficient to bypass gate).
    3. confirmed=True + confirmed_intent matching classified intent → proceeds.
    """
    controller = _build_test_controller()
    # The fixture classifies intent as "system.shutdown"
    classified_intent = "system.shutdown"

    # 1. Unconfirmed — must prompt for confirmation
    unconfirmed_req = AgentRequest(
        text="shutdown computer",
        metadata={"confirmed": False},
    )
    with mock.patch.object(controller, "_needs_confirmation", return_value=True):
        resp_unconfirmed = controller.handle(unconfirmed_req, runtime=None)
        assert resp_unconfirmed.state == AgentState.WAITING_CONFIRMATION
        assert resp_unconfirmed.needs_confirmation is True

    # 2. Bare confirmed=True without confirmed_intent — must still prompt
    #    (FIND-SEC-01 fix: generic boolean is no longer an intent-bound approval)
    bare_req = AgentRequest(
        text="shutdown computer",
        metadata={"confirmed": True},
    )
    with mock.patch.object(controller, "_needs_confirmation", return_value=True):
        resp_bare = controller.handle(bare_req, runtime=None)
        assert resp_bare.state == AgentState.WAITING_CONFIRMATION, (
            "Phase 25A: bare confirmed=True must NOT bypass Stage 6 (FIND-SEC-01)"
        )
        assert resp_bare.needs_confirmation is True

    # 3. Intent-bound approval — must bypass Stage 6 and complete
    confirmed_req = AgentRequest(
        text="shutdown computer",
        metadata={"confirmed": True, "confirmed_intent": classified_intent},
    )
    with mock.patch.object(controller, "_needs_confirmation", return_value=True):
        resp_confirmed = controller.handle(confirmed_req, runtime=None)
        assert resp_confirmed.state != AgentState.WAITING_CONFIRMATION
        assert resp_confirmed.needs_confirmation is False
        assert resp_confirmed.state == AgentState.COMPLETED
        assert resp_confirmed.success is True


# ── Task 2 Tests: Keyboard Resolver in TaskAutomationEngine ───────────────────

def test_b2_keyboard_resolver_registered():
    """Verify 'keyboard' key exists in TaskAutomationEngine._resolvers."""
    engine = TaskAutomationEngine(verbose=False)
    assert "keyboard" in engine._resolvers
    assert callable(engine._resolvers["keyboard"])


def test_b3_type_text_executes_via_keyboard_resolver():
    """
    Parse 'type hello world' -> run through TaskAutomationEngine ->
    verify unconfirmed execution fails closed, and bound-confirmed execution calls
    InputManager.type_text with 'hello world'.
    Mock pyautogui.write to avoid typing on the real desktop.
    """
    parser = NLPWorkflowParser(verbose=False)
    steps = parser.parse("type hello world")
    assert len(steps) == 1
    assert steps[0]["module"] == "keyboard"
    assert steps[0]["action"] == "type_text"
    assert steps[0]["params"] == {"text": "hello world"}

    engine = TaskAutomationEngine(verbose=False)

    # Unconfirmed step must fail closed under Phase 26I governance
    unconfirmed = engine.run(steps, workflow_name="Test Type Text Unconfirmed")
    assert unconfirmed["status"] == "failed"

    with mock.patch("pyautogui.write") as mock_write, \
         mock.patch.object(InputManager, "type_text", wraps=InputManager().type_text) as spy_type:
        result = engine.run(
            steps,
            workflow_name="Test Type Text",
            confirmation_context={"confirmed": True, "confirmed_action": "type_text"},
        )

        assert result["status"] == "success"
        assert result["steps_passed"] == 1
        assert result["steps_failed"] == 0
        spy_type.assert_called_once_with("hello world")
        mock_write.assert_called_once_with("hello world", interval=0.02)


def test_b4_keyboard_resolver_missing_text_returns_error():
    """If step has no text param, resolver returns an error result dict (does not raise)."""
    engine = TaskAutomationEngine(verbose=False)
    resolver = engine._resolvers["keyboard"]

    # 1. Missing text in params dict
    res1 = resolver("type_text", {})
    assert isinstance(res1, dict)
    assert res1.get("status") == "error"
    assert "Missing" in res1.get("message", "")

    # 2. None text param
    res2 = resolver("type_text", {"text": None})
    assert isinstance(res2, dict)
    assert res2.get("status") == "error"
    assert "Missing" in res2.get("message", "")

    # 3. Passed as step dictionary without text
    res3 = engine._call_keyboard({"action": "type_text", "params": {}}, None)
    assert isinstance(res3, dict)
    assert res3.get("status") == "error"

    # 4. Run step through engine.run without text param (with bound confirmation)
    step = {"module": "keyboard", "action": "type_text", "params": {}}
    run_res = engine.run(
        [step],
        stop_on_fail=False,
        confirmation_context={"confirmed": True, "confirmed_action": "type_text"},
    )
    assert run_res["status"] == "success" or run_res["steps_failed"] == 0
    assert run_res["results"][0]["status"] == "success"
    assert run_res["results"][0]["result"]["status"] == "error"
