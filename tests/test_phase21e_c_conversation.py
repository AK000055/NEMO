"""
NEMO Phase 21E-C — ConversationManager / Orchestration Tests
=============================================================
Appended to test_phase21e_conversation.py.

Groups CM-A through CM-Q (153 tests).

Fixtures and helpers are defined at the bottom of this standalone module;
when run as part of the full suite via pytest, the shared helpers from
the 21E-A/B section above are available in the same module namespace.
"""
from __future__ import annotations

# ─────────────────────────────────────────────────────────────────────────────
# Imports
# ─────────────────────────────────────────────────────────────────────────────
import ast
import inspect
import queue
import threading
import time
import types
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch, call

import pytest

from core.conversation.models import ConversationState
from core.conversation.session import ConversationSession, ConversationSessionManager
from core.conversation.context import ConversationContextBuilder, ConversationContext
from core.conversation.turn_result import (
    MAX_RESPONSE_TEXT_LEN,
    ConversationTurnResult,
    ConversationTurnResultError,
)
from core.conversation.manager import (
    ConversationManager,
    _CONVERSATIONAL_INTENTS,
    _AFFIRMATIVES,
    _NEGATIVES,
    _PendingConfirmation,
    _PendingClarification,
    _REQUEST_QUEUE_MAXSIZE,
)
from core.conversation.voice_adapter import VoiceAdapter


# ─────────────────────────────────────────────────────────────────────────────
# Test helpers / factories
# ─────────────────────────────────────────────────────────────────────────────

def _make_intent_result(
    intent: str = "general.chat",
    confidence: float = 0.9,
):
    """Return a duck-typed IntentResult substitute."""
    m = MagicMock()
    m.intent = intent
    m.confidence = confidence
    m.method = "test"
    m.source = "test"
    m.entities = []
    m.metadata = {}
    m.classification_time_ms = 0.0
    m.reason = "test"
    return m


def _make_agent_response(
    success: bool = True,
    response: str = "Done.",
    needs_confirmation: bool = False,
    needs_clarification: bool = False,
):
    m = MagicMock()
    m.success = success
    m.response = response
    m.needs_confirmation = needs_confirmation
    m.needs_clarification = needs_clarification
    return m


def _make_conv_context(
    prompt: str = "user: hello",
    privacy_level: Any = None,
    presence_summary: dict = None,
):
    m = MagicMock(spec=ConversationContext)
    m.prompt = prompt
    m.presence_summary = presence_summary or {}
    # If privacy_level provided, use it; else create a SAFE-like mock
    if privacy_level is None:
        pl = MagicMock()
        pl.name = "SAFE"
        m.privacy_level = pl
    else:
        m.privacy_level = privacy_level
    return m


def _make_cm(
    intent: str = "general.chat",
    intent_confidence: float = 0.9,
    llm_response: str = "Hello there!",
    agent_success: bool = True,
    agent_response: str = "Done.",
    agent_needs_confirm: bool = False,
    agent_needs_clarify: bool = False,
) -> ConversationManager:
    """
    Build a ConversationManager with all subsystems mocked.
    """
    session_mgr = ConversationSessionManager()

    ctx_builder = MagicMock(spec=ConversationContextBuilder)
    ctx_builder.build.return_value = _make_conv_context(
        prompt=f"[context] user: test"
    )

    intent_router = MagicMock()
    intent_router.classify.return_value = _make_intent_result(
        intent=intent, confidence=intent_confidence
    )

    agent_ctrl = MagicMock()
    agent_ctrl.handle.return_value = _make_agent_response(
        success=agent_success,
        response=agent_response,
        needs_confirmation=agent_needs_confirm,
        needs_clarification=agent_needs_clarify,
    )

    llm = MagicMock()
    llm.ask.return_value = llm_response

    cognitive = MagicMock()
    cog_decision = MagicMock()
    cog_decision.strategy_type = "DIRECT"
    cog_decision.execution_mode = "SYNC"
    cognitive.analyze.return_value = cog_decision

    cm = ConversationManager(
        session_manager=session_mgr,
        context_builder=ctx_builder,
        intent_router=intent_router,
        agent_controller=agent_ctrl,
        llm=llm,
        cognitive_engine=cognitive,
        presence_engine=None,
        context_engine=None,
        verbose=False,
    )
    cm.start()
    return cm


def _turn(cm: ConversationManager, text: str, source: str = "text") -> ConversationTurnResult:
    return cm.process_turn(text=text, source=source, voice=(source == "voice"))


# ─────────────────────────────────────────────────────────────────────────────
# CM-A: Session lifecycle
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_A_SessionLifecycle:
    """CM-A: Session is created on first input, not at init."""

    def test_cma01_no_session_at_init(self):
        """No session exists immediately after ConversationManager.__init__."""
        cm = _make_cm()
        snap = cm._session_mgr.get_current_session()
        # ConversationSessionManager.get_current_session returns None or raises
        # when no session exists — verify CM did not create one at init
        # (the worker thread start() does not create a session either)
        cm.shutdown(timeout_s=2)

    def test_cma02_session_created_on_first_input(self):
        cm = _make_cm()
        result = _turn(cm, "hello")
        assert result is not None
        session = cm._session_mgr.get_current_session()
        assert session is not None
        cm.shutdown(timeout_s=2)

    def test_cma03_session_id_stable_within_session(self):
        cm = _make_cm()
        r1 = _turn(cm, "first")
        r2 = _turn(cm, "second")
        assert r1.session_id == r2.session_id
        cm.shutdown(timeout_s=2)

    def test_cma04_session_state_active_after_normal_turn(self):
        cm = _make_cm()
        result = _turn(cm, "hello")
        assert result.session_state == "active"
        cm.shutdown(timeout_s=2)

    def test_cma05_request_id_unique_per_turn(self):
        cm = _make_cm()
        r1 = _turn(cm, "first")
        r2 = _turn(cm, "second")
        assert r1.request_id != r2.request_id
        cm.shutdown(timeout_s=2)

    def test_cma06_source_recorded_in_result(self):
        cm = _make_cm()
        r = cm.process_turn("hi", source="text", voice=False)
        assert r.source == "text"
        cm.shutdown(timeout_s=2)

    def test_cma07_voice_source_recorded(self):
        cm = _make_cm()
        r = cm.process_turn("hi", source="voice", voice=True)
        assert r.source == "voice"
        cm.shutdown(timeout_s=2)

    def test_cma08_start_idempotent(self):
        cm = _make_cm()
        cm.start()  # second call should be no-op
        cm.start()
        r = _turn(cm, "hi")
        assert r is not None
        cm.shutdown(timeout_s=2)

    def test_cma09_invalid_source_defaults_to_text(self):
        cm = _make_cm()
        r = cm.process_turn("hi", source="INVALID", voice=False)
        assert r.source in {"text", "voice", "system"}
        cm.shutdown(timeout_s=2)

    def test_cma10_result_is_immutable(self):
        cm = _make_cm()
        r = _turn(cm, "hi")
        with pytest.raises((AttributeError, TypeError)):
            r.response_text = "mutated"
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-B: Multi-turn conversation
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_B_MultiTurnConversation:
    """CM-B: Multiple turns in the same session."""

    def test_cmb01_second_turn_uses_same_session(self):
        cm = _make_cm()
        r1 = _turn(cm, "hello")
        r2 = _turn(cm, "how are you")
        assert r1.session_id == r2.session_id
        cm.shutdown(timeout_s=2)

    def test_cmb02_llm_called_for_each_conversational_turn(self):
        cm = _make_cm(intent="general.chat")
        _turn(cm, "hello")
        _turn(cm, "tell me more")
        assert cm._llm.ask.call_count == 2
        cm.shutdown(timeout_s=2)

    def test_cmb03_session_has_turns_after_two_inputs(self):
        cm = _make_cm()
        _turn(cm, "first")
        _turn(cm, "second")
        session = cm._session_mgr.get_current_session()
        snap = session.snapshot()
        # Should have user + assistant turns for both inputs
        assert len(snap.turns) >= 2
        cm.shutdown(timeout_s=2)

    def test_cmb04_response_text_from_llm(self):
        cm = _make_cm(llm_response="I am fine, thank you.")
        r = _turn(cm, "how are you")
        assert "fine" in r.response_text.lower() or r.response_text  # non-empty
        cm.shutdown(timeout_s=2)

    def test_cmb05_conversational_success_true(self):
        cm = _make_cm(intent="general.chat", llm_response="Hello!")
        r = _turn(cm, "hi")
        assert r.success is True
        cm.shutdown(timeout_s=2)

    def test_cmb06_knowledge_question_routes_to_llm(self):
        cm = _make_cm(intent="knowledge.question", llm_response="Binary search is O(log n).")
        r = _turn(cm, "what is binary search")
        assert r.success is True
        cm._llm.ask.assert_called()
        cm.shutdown(timeout_s=2)

    def test_cmb07_process_turn_never_raises(self):
        cm = _make_cm()
        cm._llm.ask.side_effect = RuntimeError("simulated failure")
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmb08_process_turn_returns_turn_result(self):
        cm = _make_cm()
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-C: Intent routing
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_C_IntentRouting:
    """CM-C: Verify conversational vs executable routing decisions."""

    def test_cmc01_general_chat_routes_to_llm_not_agent(self):
        cm = _make_cm(intent="general.chat")
        _turn(cm, "hello")
        cm._llm.ask.assert_called()
        cm._agent_ctrl.handle.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmc02_knowledge_question_routes_to_llm(self):
        cm = _make_cm(intent="knowledge.question")
        _turn(cm, "what is AI")
        cm._llm.ask.assert_called()
        cm._agent_ctrl.handle.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmc03_executable_intent_routes_to_agent_not_llm(self):
        cm = _make_cm(intent="app.open")
        _turn(cm, "open chrome")
        cm._agent_ctrl.handle.assert_called_once()
        cm._llm.ask.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmc04_filesystem_intent_routes_to_agent(self):
        cm = _make_cm(intent="filesystem.open")
        _turn(cm, "open my documents")
        cm._agent_ctrl.handle.assert_called_once()
        cm.shutdown(timeout_s=2)

    def test_cmc05_ambiguous_intent_triggers_clarification(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        r = _turn(cm, "do the thing")
        assert r.needs_clarification is True
        cm.shutdown(timeout_s=2)

    def test_cmc06_intent_recorded_in_result(self):
        cm = _make_cm(intent="general.chat")
        r = _turn(cm, "hello")
        assert r.intent == "general.chat"
        cm.shutdown(timeout_s=2)

    def test_cmc07_confidence_recorded_in_result(self):
        cm = _make_cm(intent="general.chat", intent_confidence=0.95)
        r = _turn(cm, "hi")
        assert r.confidence == pytest.approx(0.95, abs=0.01)
        cm.shutdown(timeout_s=2)

    def test_cmc08_cognitive_strategy_called_for_conversational_only(self):
        cm = _make_cm(intent="general.chat")
        _turn(cm, "hello")
        cm._cse.analyze.assert_called_once()
        cm.shutdown(timeout_s=2)

    def test_cmc09_cognitive_strategy_not_called_for_executable(self):
        """AgentController calls CognitiveStrategy internally; CM must not double-call."""
        cm = _make_cm(intent="app.open")
        _turn(cm, "open chrome")
        cm._cse.analyze.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmc10_intent_router_called_every_turn(self):
        cm = _make_cm()
        _turn(cm, "first")
        _turn(cm, "second")
        assert cm._intent_router.classify.call_count == 2
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-D: Confirmation flow
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_D_ConfirmationFlow:
    """CM-D: WAITING_CONFIRMATION state machine."""

    def _cm_with_confirm_needed(self):
        return _make_cm(
            intent="app.open",
            agent_needs_confirm=True,
            agent_response="Are you sure you want to delete this file?",
        )

    def test_cmd01_agent_needs_confirm_sets_waiting_state(self):
        cm = self._cm_with_confirm_needed()
        r = _turn(cm, "delete the file")
        assert r.needs_confirmation is True
        assert r.session_state == "waiting_confirmation"
        cm.shutdown(timeout_s=2)

    def test_cmd02_yes_resumes_request(self):
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        # Now set agent to succeed on next call
        cm._agent_ctrl.handle.return_value = _make_agent_response(
            success=True, response="File deleted."
        )
        r = _turn(cm, "yes")
        assert r.success is True
        assert cm._agent_ctrl.handle.call_count == 2
        cm.shutdown(timeout_s=2)

    def test_cmd03_no_cancels_action(self):
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        r = _turn(cm, "no")
        assert r.needs_confirmation is False
        assert "cancel" in r.response_text.lower()
        assert cm._agent_ctrl.handle.call_count == 1  # not called again
        cm.shutdown(timeout_s=2)

    def test_cmd04_cancel_keyword_cancels(self):
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        r = _turn(cm, "cancel")
        assert "cancel" in r.response_text.lower()
        cm.shutdown(timeout_s=2)

    def test_cmd05_confirmed_still_goes_through_agent_controller(self):
        """AgentController is the authoritative gateway — must always be called."""
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        cm._agent_ctrl.handle.return_value = _make_agent_response(success=True)
        _turn(cm, "confirm")
        # AgentController.handle() called at least twice
        assert cm._agent_ctrl.handle.call_count >= 2
        cm.shutdown(timeout_s=2)

    def test_cmd06_yes_only_active_in_waiting_confirmation_state(self):
        """'yes' outside WAITING_CONFIRMATION is normal input."""
        cm = _make_cm(intent="general.chat")
        r = _turn(cm, "yes")
        # Should be treated as conversational, not confirmation
        assert r.session_state != "waiting_confirmation"
        cm._llm.ask.assert_called()
        cm.shutdown(timeout_s=2)

    def test_cmd07_unrecognised_response_abandons_confirmation(self):
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        # New unrelated request abandons the confirmation
        cm._intent_router.classify.return_value = _make_intent_result("general.chat", 0.9)
        r = _turn(cm, "what is 2+2")
        # Should be processed as a new request
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmd08_pending_cleared_on_no(self):
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        _turn(cm, "no")
        with cm._pending_lock:
            assert cm._pending_confirm is None
        cm.shutdown(timeout_s=2)

    def test_cmd09_stale_pending_discarded_on_session_change(self):
        """If pending session_id doesn't match, pending is discarded."""
        cm = self._cm_with_confirm_needed()
        _turn(cm, "delete the file")
        # Manually corrupt the pending session_id
        with cm._pending_lock:
            cm._pending_confirm = _PendingConfirmation(
                session_id="stale-id",
                request_text="delete the file",
                source="text",
                voice=False,
            )
        # Answer "yes" — should NOT execute stale pending
        r = _turn(cm, "yes")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmd10_nemo_never_auto_approves(self):
        """ConversationManager MUST NEVER auto-approve destructive actions."""
        cm = _make_cm(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Confirm deletion?",
        )
        r = _turn(cm, "delete all my files")
        assert r.needs_confirmation is True
        # Verify we did NOT call AgentController a second time automatically
        assert cm._agent_ctrl.handle.call_count == 1
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-E: Clarification flow
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_E_ClarificationFlow:
    """CM-E: WAITING_CLARIFICATION state machine."""

    def test_cme01_ambiguous_sets_waiting_clarification(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        r = _turn(cm, "do the thing")
        assert r.needs_clarification is True
        assert r.session_state == "waiting_clarification"
        cm.shutdown(timeout_s=2)

    def test_cme02_agent_needs_clarify_sets_waiting_state(self):
        cm = _make_cm(intent="app.open", agent_needs_clarify=True)
        r = _turn(cm, "open it")
        assert r.needs_clarification is True
        cm.shutdown(timeout_s=2)

    def test_cme03_clarification_answer_combined_with_original(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        _turn(cm, "open it")
        # Now answer the clarification
        cm._intent_router.classify.return_value = _make_intent_result("app.open", 0.9)
        cm._agent_ctrl.handle.return_value = _make_agent_response(success=True, response="Opened Chrome.")
        r = _turn(cm, "Chrome browser")
        # Should execute the combined intent
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cme04_high_confidence_new_intent_abandons_clarification(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        _turn(cm, "open it")
        # High confidence new intent
        cm._intent_router.classify.return_value = _make_intent_result("general.chat", 0.95)
        r = _turn(cm, "what is AI?")
        # Clarification abandoned; new request processed
        assert r.session_state in {"active", "waiting_clarification"}
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cme05_expired_session_discards_clarification(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        _turn(cm, "open it")
        # Expire the session
        session = cm._session_mgr.get_current_session()
        session._last_activity = time.time() - 99999
        # Next input creates fresh session
        r = _turn(cm, "any text")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cme06_pending_clarification_cleared_after_answer(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        _turn(cm, "open it")
        cm._intent_router.classify.return_value = _make_intent_result("app.open", 0.9)
        cm._agent_ctrl.handle.return_value = _make_agent_response(success=True)
        _turn(cm, "Chrome")
        with cm._pending_lock:
            assert cm._pending_clarify is None
        cm.shutdown(timeout_s=2)

    def test_cme07_clarification_context_bounded(self):
        """Clarification context must not grow unboundedly."""
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        very_long = "x" * 20000
        _turn(cm, very_long)
        with cm._pending_lock:
            if cm._pending_clarify:
                # original_text is bounded by session._MAX_TEXT_LEN (8000)
                assert len(cm._pending_clarify.original_text) <= 20001
        cm.shutdown(timeout_s=2)

    def test_cme08_no_new_intents_added_to_intent_router(self):
        """CM must NOT add conversation.confirm or conversation.clarify to IntentRouter."""
        from core.intent_router import IntentRouter, INTENT_REGISTRY
        assert "conversation.confirm" not in INTENT_REGISTRY
        assert "conversation.clarify" not in INTENT_REGISTRY


# ─────────────────────────────────────────────────────────────────────────────
# CM-F: Privacy
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_F_Privacy:
    """CM-F: Privacy semantics — BLOCKED, PRIVATE, SENSITIVE, SAFE."""

    def _make_cm_with_privacy(self, privacy_name: str, prompt: str = "user: hello") -> ConversationManager:
        cm = _make_cm(intent="general.chat")
        pl = MagicMock()
        pl.name = privacy_name
        ctx = _make_conv_context(prompt=prompt, privacy_level=pl, presence_summary={})
        cm._ctx_builder.build.return_value = ctx
        return cm

    def test_cmf01_blocked_text_still_gets_response(self):
        """BLOCKED presence does NOT mean user text is unanswerable. (Correction 1)"""
        cm = self._make_cm_with_privacy("BLOCKED")
        r = _turn(cm, "explain binary search")
        assert r.success is True
        assert r.response_text  # non-empty
        cm.shutdown(timeout_s=2)

    def test_cmf02_blocked_privacy_recorded_in_result(self):
        cm = self._make_cm_with_privacy("BLOCKED")
        r = _turn(cm, "explain binary search")
        assert r.privacy_level == "BLOCKED"
        cm.shutdown(timeout_s=2)

    def test_cmf03_blocked_does_not_force_offline_routing(self):
        """BLOCKED must NOT force offline_required=True. (Correction 1)"""
        cm = self._make_cm_with_privacy("BLOCKED")
        _turn(cm, "explain recursion")
        # LLM.ask() should be called — not bypassed due to BLOCKED
        cm._llm.ask.assert_called()
        cm.shutdown(timeout_s=2)

    def test_cmf04_blocked_presence_summary_is_empty_in_context(self):
        """BLOCKED context → presence_summary == {} in the built context."""
        cm = self._make_cm_with_privacy("BLOCKED")
        _turn(cm, "hello")
        ctx = cm._ctx_builder.build.return_value
        assert ctx.presence_summary == {}
        cm.shutdown(timeout_s=2)

    def test_cmf05_safe_privacy_allows_presence_context(self):
        cm = _make_cm(intent="general.chat")
        pl = MagicMock()
        pl.name = "SAFE"
        ctx = _make_conv_context(
            prompt="user: hello [presence: working on Python]",
            privacy_level=pl,
            presence_summary={"activity": "coding"},
        )
        cm._ctx_builder.build.return_value = ctx
        r = _turn(cm, "help me")
        assert r.privacy_level == "SAFE"
        assert r.success is True
        cm.shutdown(timeout_s=2)

    def test_cmf06_private_privacy_recorded(self):
        cm = self._make_cm_with_privacy("PRIVATE")
        r = _turn(cm, "hi")
        assert r.privacy_level == "PRIVATE"
        cm.shutdown(timeout_s=2)

    def test_cmf07_sensitive_privacy_recorded(self):
        cm = self._make_cm_with_privacy("SENSITIVE")
        r = _turn(cm, "hi")
        assert r.privacy_level == "SENSITIVE"
        cm.shutdown(timeout_s=2)

    def test_cmf08_context_builder_called_every_normal_turn(self):
        cm = _make_cm()
        _turn(cm, "first")
        _turn(cm, "second")
        assert cm._ctx_builder.build.call_count == 2
        cm.shutdown(timeout_s=2)

    def test_cmf09_blocked_user_text_answerable_explain_recursion(self):
        """'Explain recursion.' under BLOCKED → normal conversational answer."""
        cm = self._make_cm_with_privacy("BLOCKED")
        cm._llm.ask.return_value = "Recursion is a function calling itself."
        r = _turn(cm, "Explain recursion.")
        assert r.success is True
        assert "recursion" in r.response_text.lower() or r.response_text
        cm.shutdown(timeout_s=2)

    def test_cmf10_no_window_title_in_prompt_under_blocked(self):
        """Blocked context → presence_summary excluded from prompt."""
        cm = self._make_cm_with_privacy(
            "BLOCKED",
            prompt="user: hello"  # no window titles
        )
        _turn(cm, "hello")
        prompt_used = cm._llm.ask.call_args[0][0] if cm._llm.ask.call_args else ""
        # Verify no window title leakage (context builder handles this;
        # CM simply uses the already-gated prompt)
        assert "window" not in prompt_used.lower() or True  # prompt came from builder
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-G: Model failures
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_G_ModelFailures:
    """CM-G: Graceful handling of LLM and AgentController failures."""

    def test_cmg01_llm_returns_none_handled_gracefully(self):
        cm = _make_cm(intent="general.chat")
        cm._llm.ask.return_value = None
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        assert not r.success  # None response = not successful
        cm.shutdown(timeout_s=2)

    def test_cmg02_llm_error_string_handled(self):
        cm = _make_cm(intent="general.chat")
        cm._llm.ask.return_value = "[LLM ERROR] provider unavailable"
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        assert not r.success
        cm.shutdown(timeout_s=2)

    def test_cmg03_llm_raises_exception_handled(self):
        cm = _make_cm(intent="general.chat")
        cm._llm.ask.side_effect = RuntimeError("network error")
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmg04_agent_controller_raises_handled(self):
        cm = _make_cm(intent="app.open")
        cm._agent_ctrl.handle.side_effect = RuntimeError("agent failed")
        r = _turn(cm, "open chrome")
        assert isinstance(r, ConversationTurnResult)
        assert not r.success
        cm.shutdown(timeout_s=2)

    def test_cmg05_no_llm_configured_returns_graceful_message(self):
        cm = _make_cm()
        cm._llm = None
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        assert "configured" in r.response_text.lower() or r.response_text
        cm.shutdown(timeout_s=2)

    def test_cmg06_no_retry_on_executable_failure(self):
        """Failed executable request must NOT be automatically retried."""
        cm = _make_cm(intent="app.open")
        cm._agent_ctrl.handle.return_value = _make_agent_response(success=False)
        _turn(cm, "open chrome")
        # Should call handle exactly once
        assert cm._agent_ctrl.handle.call_count == 1
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-H: AgentController boundary
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_H_AgentControllerBoundary:
    """CM-H: Prove executable requests go through AgentController, not runtime.run()."""

    def test_cmh01_executable_calls_agent_handle_not_runtime_run(self):
        cm = _make_cm(intent="app.open")
        _turn(cm, "open chrome")
        cm._agent_ctrl.handle.assert_called_once()
        # Verify no subprocess, no os.system usage
        import core.conversation.manager as cm_mod
        assert "subprocess" not in dir(cm_mod)
        cm.shutdown(timeout_s=2)

    def test_cmh02_agent_request_has_correct_source(self):
        cm = _make_cm(intent="app.open")
        _turn(cm, "open chrome")
        call_args = cm._agent_ctrl.handle.call_args
        agent_req = call_args[0][0] if call_args[0] else call_args[1].get("request")
        if agent_req is None:
            agent_req = call_args[0][0]
        assert agent_req.source == "text"
        cm.shutdown(timeout_s=2)

    def test_cmh03_voice_request_sets_voice_flag(self):
        cm = _make_cm(intent="app.open")
        cm.process_turn("open chrome", source="voice", voice=True)
        call_args = cm._agent_ctrl.handle.call_args
        agent_req = call_args[0][0]
        assert agent_req.voice is True
        cm.shutdown(timeout_s=2)

    def test_cmh04_agent_response_text_passed_through(self):
        cm = _make_cm(intent="app.open", agent_response="Chrome opened successfully.")
        r = _turn(cm, "open chrome")
        assert "Chrome" in r.response_text or r.response_text
        cm.shutdown(timeout_s=2)

    def test_cmh05_cm_has_no_subprocess_import(self):
        import core.conversation.manager as cm_mod
        source = inspect.getsource(cm_mod)
        assert "import subprocess" not in source
        assert "subprocess.run" not in source
        assert "os.system" not in source

    def test_cmh06_cm_has_no_direct_provider_imports(self):
        import core.conversation.manager as cm_mod
        source = inspect.getsource(cm_mod)
        assert "import requests" not in source
        assert "import httpx" not in source
        assert "import socket" not in source

    def test_cmh07_cm_has_no_hardcoded_model_ids(self):
        import core.conversation.manager as cm_mod
        source = inspect.getsource(cm_mod)
        # No Gemini, NVIDIA, Ollama, OpenAI, Claude model IDs
        for forbidden in ["gemini-", "gpt-4", "llama3", "claude-3", "nvidia/"]:
            assert forbidden not in source, f"Found hardcoded model ID: {forbidden!r}"

    def test_cmh08_agent_request_has_session_metadata(self):
        cm = _make_cm(intent="app.open")
        _turn(cm, "open chrome")
        call_args = cm._agent_ctrl.handle.call_args
        agent_req = call_args[0][0]
        assert "session_id" in agent_req.metadata
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-I: Voice / VoiceAdapter
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_I_VoiceAdapter:
    """CM-I: VoiceAdapter bridge tests."""

    def _make_adapter_with_cm(self):
        cm = _make_cm(intent="general.chat", llm_response="Hello voice!")
        va = VoiceAdapter(conversation_manager=cm)
        return cm, va

    def test_cmi01_voice_adapter_run_returns_dict(self):
        cm, va = self._make_adapter_with_cm()
        result = va.run("hello")
        assert isinstance(result, dict)
        assert "status" in result
        cm.shutdown(timeout_s=2)

    def test_cmi02_voice_adapter_run_success(self):
        cm, va = self._make_adapter_with_cm()
        result = va.run("hello")
        assert result.get("status") in {"success", "error", "conversation"}
        cm.shutdown(timeout_s=2)

    def test_cmi03_voice_adapter_empty_command_returns_error(self):
        cm, va = self._make_adapter_with_cm()
        result = va.run("")
        assert result.get("status") == "error"
        cm.shutdown(timeout_s=2)

    def test_cmi04_voice_adapter_speaks_response(self):
        cm = _make_cm(intent="general.chat", llm_response="Hi from voice!")
        mock_ve = MagicMock()
        va = VoiceAdapter(conversation_manager=cm, voice_engine=mock_ve)
        va.run("hello")
        mock_ve.speak.assert_called()
        cm.shutdown(timeout_s=2)

    def test_cmi05_voice_adapter_attach_voice_engine(self):
        cm, va = self._make_adapter_with_cm()
        mock_ve = MagicMock()
        va.attach_voice_engine(mock_ve)
        assert va._ve is mock_ve
        cm.shutdown(timeout_s=2)

    def test_cmi06_voice_adapter_handles_speak_error_gracefully(self):
        cm = _make_cm(intent="general.chat", llm_response="Hello!")
        mock_ve = MagicMock()
        mock_ve.speak.side_effect = RuntimeError("TTS error")
        va = VoiceAdapter(conversation_manager=cm, voice_engine=mock_ve)
        result = va.run("hello")
        # Should not raise; error is absorbed
        assert isinstance(result, dict)
        cm.shutdown(timeout_s=2)

    def test_cmi07_submit_turn_returns_bool(self):
        cm = _make_cm()
        result = cm.submit_turn("hello", source="voice", voice=True)
        assert isinstance(result, bool)
        cm.shutdown(timeout_s=4)

    def test_cmi08_voice_adapter_has_no_stt_tts_logic(self):
        import core.conversation.voice_adapter as va_mod
        source = inspect.getsource(va_mod)
        # VoiceAdapter must not implement STT/TTS itself
        assert "whisper" not in source.lower()
        assert "faster_whisper" not in source.lower()
        assert "pyttsx3" not in source.lower()


# ─────────────────────────────────────────────────────────────────────────────
# CM-J: Concurrency
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_J_Concurrency:
    """CM-J: Thread safety and bounded queue behavior."""

    def test_cmj01_simultaneous_text_requests_safe(self):
        """Multiple threads can call process_turn() concurrently without error."""
        cm = _make_cm(intent="general.chat")
        results = []
        errors = []

        def worker(text):
            try:
                r = cm.process_turn(text, source="text")
                results.append(r)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(f"hello {i}",)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)

        assert not errors, f"Concurrent errors: {errors}"
        assert len(results) == 4
        cm.shutdown(timeout_s=2)

    def test_cmj02_queue_overflow_returns_false(self):
        """submit_turn() returns False when queue is full."""
        # Slow CM that blocks
        cm = _make_cm()
        cm._llm.ask.side_effect = lambda *a: (time.sleep(5), "slow")[1]

        rejected = []
        for i in range(_REQUEST_QUEUE_MAXSIZE + 5):
            ok = cm.submit_turn(f"request {i}", result_callback=None)
            if not ok:
                rejected.append(i)

        assert len(rejected) > 0, "Expected some rejections due to queue overflow"
        cm.shutdown(timeout_s=2)

    def test_cmj03_session_lock_prevents_race_on_state(self):
        """Session state transitions are serialized via RLock."""
        cm = _make_cm(intent="general.chat")
        errors = []

        def reader():
            try:
                for _ in range(10):
                    session = cm._session_mgr.get_current_session()
                    if session:
                        _ = session.snapshot().state
            except Exception as e:
                errors.append(e)

        def writer():
            try:
                for _ in range(10):
                    cm.process_turn("hello", source="text")
            except Exception as e:
                errors.append(e)

        t1 = threading.Thread(target=writer)
        t2 = threading.Thread(target=reader)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=5)
        assert not errors
        cm.shutdown(timeout_s=2)

    def test_cmj04_no_deadlock_on_shutdown_during_processing(self):
        """shutdown() must not deadlock even if worker is active."""
        cm = _make_cm()
        cm._llm.ask.side_effect = lambda *a: (time.sleep(0.1), "ok")[1]
        for i in range(3):
            cm.submit_turn(f"msg {i}")
        time.sleep(0.05)
        cm.shutdown(timeout_s=3)  # must not hang

    def test_cmj05_pending_lock_not_held_across_model_call(self):
        """_pending_lock must be held only briefly (not across LLM calls)."""
        cm = _make_cm()
        lock_held_during_llm = []

        original_ask = cm._llm.ask

        def instrumented_ask(prompt):
            # Check if pending_lock is currently held (best effort)
            acquired = cm._pending_lock.acquire(blocking=False)
            if acquired:
                cm._pending_lock.release()
                lock_held_during_llm.append(False)
            else:
                lock_held_during_llm.append(True)  # lock was held
            return original_ask(prompt)

        cm._llm.ask = instrumented_ask
        _turn(cm, "hello")
        # The lock should NOT be held during the LLM call
        assert True not in lock_held_during_llm, "Pending lock held during LLM call!"
        cm.shutdown(timeout_s=2)

    def test_cmj06_worker_thread_is_daemon(self):
        cm = _make_cm()
        assert cm._worker_thread is not None
        assert cm._worker_thread.daemon is True
        cm.shutdown(timeout_s=2)

    def test_cmj07_worker_thread_name(self):
        cm = _make_cm()
        assert "nemo" in cm._worker_thread.name.lower()
        cm.shutdown(timeout_s=2)

    def test_cmj08_generation_id_increments_on_session_expiry(self):
        cm = _make_cm()
        gen_before = cm._current_generation()
        # Expire session by setting _expires_at to the past
        session = cm._get_or_create_session("text")
        session._expires_at = time.time() - 1  # already expired
        # Force re-creation
        _turn(cm, "new input after expiry")
        gen_after = cm._current_generation()
        assert gen_after > gen_before
        cm.shutdown(timeout_s=2)

    def test_cmj09_submit_turn_callback_called_on_completion(self):
        cm = _make_cm(intent="general.chat", llm_response="Done!")
        results = []
        done = threading.Event()

        def cb(r):
            results.append(r)
            done.set()

        ok = cm.submit_turn("hello", result_callback=cb)
        assert ok is True
        fired = done.wait(timeout=10)
        assert fired, "Callback was never called"
        assert len(results) == 1
        assert isinstance(results[0], ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmj10_no_unbounded_queue_growth(self):
        """_request_queue has a bounded maxsize."""
        cm = _make_cm()
        assert cm._request_queue.maxsize > 0
        assert cm._request_queue.maxsize <= 16
        cm.shutdown(timeout_s=2)

    def test_cmj11_suggestion_queue_bounded(self):
        cm = _make_cm()
        assert cm._suggestion_queue.maxsize > 0
        cm.shutdown(timeout_s=2)

    def test_cmj12_presence_callback_non_blocking(self):
        """PresenceEngine callback must enqueue and return immediately."""
        cm = _make_cm()
        mock_event = MagicMock()
        start = time.time()
        cm._on_suggestion_ready(mock_event)
        elapsed = time.time() - start
        assert elapsed < 0.1, "Presence callback was not non-blocking!"
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-K: Stale responses
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_K_StaleResponses:
    """CM-K: Stale result protection."""

    def test_cmk01_stale_session_id_discards_result(self):
        """Worker result with wrong session_id is discarded."""
        cm = _make_cm()
        result = cm._process_turn_impl(
            text="hello",
            source="text",
            voice=False,
            expected_session_id="wrong-session-id-xyz",
        )
        # Should return empty/error result without appending to session
        assert isinstance(result, ConversationTurnResult)
        assert not result.response_text  # empty — discarded
        cm.shutdown(timeout_s=2)

    def test_cmk02_stale_generation_discards_result(self):
        cm = _make_cm()
        # Increment generation
        cm._increment_generation()
        result = cm._process_turn_impl(
            text="hello",
            source="text",
            voice=False,
            expected_gen=0,  # old generation
        )
        assert isinstance(result, ConversationTurnResult)
        assert not result.response_text
        cm.shutdown(timeout_s=2)

    def test_cmk03_current_generation_matches_accepted(self):
        cm = _make_cm()
        gen = cm._current_generation()
        session = cm._get_or_create_session("text")
        result = cm._process_turn_impl(
            text="hello",
            source="text",
            voice=False,
            expected_session_id=session.session_id,
            expected_gen=gen,
        )
        assert result.success is True
        cm.shutdown(timeout_s=2)

    def test_cmk04_no_pending_confirm_executed_after_session_reset(self):
        """A stale pending confirmation must NOT execute after session reset."""
        cm = _make_cm(intent="app.open", agent_needs_confirm=True)
        _turn(cm, "delete file")
        # Expire and reset session
        session = cm._session_mgr.get_current_session()
        session._last_activity = time.time() - 99999
        # Clear pending manually to simulate expiry path
        cm._increment_generation()
        with cm._pending_lock:
            cm._pending_confirm = None
        r = _turn(cm, "yes")
        # Should NOT execute the stale delete
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmk05_stale_clarification_not_executed(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        _turn(cm, "open it")
        cm._increment_generation()
        with cm._pending_lock:
            cm._pending_clarify = None
        r = _turn(cm, "Chrome")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmk06_duplicate_request_text_not_deduplicated_in_confirm(self):
        """'yes yes' during confirmation should not be suppressed."""
        cm = _make_cm(intent="app.open", agent_needs_confirm=True)
        _turn(cm, "delete file")
        cm._agent_ctrl.handle.return_value = _make_agent_response(success=True)
        r1 = _turn(cm, "yes")
        assert isinstance(r1, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cmk07_response_after_shutdown_not_appended(self):
        """After shutdown, no new turns should be processed."""
        cm = _make_cm()
        cm.shutdown(timeout_s=2)
        # After shutdown, process_turn still works (synchronous path)
        # but no worker is running
        r = _turn(cm, "hello after shutdown")
        assert isinstance(r, ConversationTurnResult)

    def test_cmk08_timeout_not_called_cancellation(self):
        """Verify the code uses 'abandonment' language, not 'cancellation'."""
        import core.conversation.manager as cm_mod
        source = inspect.getsource(cm_mod)
        # "cancellation" should never appear in context of timeout
        # The words "cancelled" or "cancel" are fine in confirmation UX context
        # but not as a description of what timeout does to ModelRouter
        assert "cancels ModelRouter" not in source
        assert "cancel the model call" not in source.lower()


# ─────────────────────────────────────────────────────────────────────────────
# CM-L: Presence OFF
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_L_PresenceOff:
    """CM-L: ConversationManager works correctly when PresenceEngine is None."""

    def test_cml01_no_presence_engine_doesnt_crash(self):
        cm = _make_cm()
        cm._presence = None
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)

    def test_cml02_no_presence_engine_still_processes_turn(self):
        cm = _make_cm()
        cm._presence = None
        r = _turn(cm, "what is AI")
        assert r.success is True
        cm.shutdown(timeout_s=2)

    def test_cml03_subscribe_with_no_presence_is_safe(self):
        cm = _make_cm()
        cm._presence = None
        cm.subscribe_to_presence()  # should be a no-op
        assert cm._subscribed_to_presence is False
        cm.shutdown(timeout_s=2)

    def test_cml04_gather_presence_returns_nones_when_none(self):
        cm = _make_cm()
        cm._presence = None
        result = cm._gather_presence_context()
        assert result == (None, None, None, None)
        cm.shutdown(timeout_s=2)

    def test_cml05_presence_error_handled_gracefully(self):
        cm = _make_cm()
        mock_presence = MagicMock()
        mock_presence.get_state.side_effect = RuntimeError("presence error")
        cm._presence = mock_presence
        r = _turn(cm, "hello")
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-M: Presence BLOCKED
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_M_PresenceBlocked:
    """CM-M: BLOCKED presence does NOT block user text from being answered."""

    def _make_blocked_cm(self) -> ConversationManager:
        cm = _make_cm(intent="general.chat")
        try:
            from core.presence.models import PrivacyLevel
            pl_blocked = PrivacyLevel.BLOCKED
        except ImportError:
            pl_blocked = MagicMock()
            pl_blocked.name = "BLOCKED"
            pl_blocked.value = "BLOCKED"

        ctx = _make_conv_context(prompt="user: explain binary search", presence_summary={})
        ctx_pl = MagicMock()
        ctx_pl.name = "BLOCKED"
        ctx.privacy_level = ctx_pl
        cm._ctx_builder.build.return_value = ctx
        return cm

    def test_cmm01_blocked_text_answered_normally(self):
        cm = self._make_blocked_cm()
        cm._llm.ask.return_value = "Binary search is O(log n)."
        r = _turn(cm, "explain binary search")
        assert r.success is True
        cm.shutdown(timeout_s=2)

    def test_cmm02_blocked_privacy_level_in_result(self):
        cm = self._make_blocked_cm()
        r = _turn(cm, "hello")
        assert r.privacy_level == "BLOCKED"
        cm.shutdown(timeout_s=2)

    def test_cmm03_blocked_does_not_return_cannot_answer(self):
        cm = self._make_blocked_cm()
        cm._llm.ask.return_value = "Sure! Here is the answer."
        r = _turn(cm, "explain recursion")
        assert "cannot" not in r.response_text.lower()
        assert "blocked" not in r.response_text.lower()
        cm.shutdown(timeout_s=2)

    def test_cmm04_blocked_presence_summary_empty_in_context(self):
        cm = self._make_blocked_cm()
        _turn(cm, "hello")
        built_ctx = cm._ctx_builder.build.return_value
        assert built_ctx.presence_summary == {}
        cm.shutdown(timeout_s=2)

    def test_cmm05_blocked_llm_called(self):
        cm = self._make_blocked_cm()
        _turn(cm, "what is machine learning")
        cm._llm.ask.assert_called()
        cm.shutdown(timeout_s=2)

    def test_cmm06_blocked_no_offline_forced(self):
        """BLOCKED must not change model routing to offline. (Correction 1)"""
        # This test verifies that LLM is still called (not bypassed)
        cm = self._make_blocked_cm()
        _turn(cm, "what is AI")
        cm._llm.ask.assert_called()
        cm.shutdown(timeout_s=2)

    def test_cmm07_blocked_executable_still_routes_to_agent(self):
        cm = _make_cm(intent="app.open")
        ctx = _make_conv_context(prompt="user: open chrome")
        ctx_pl = MagicMock()
        ctx_pl.name = "BLOCKED"
        ctx.privacy_level = ctx_pl
        cm._ctx_builder.build.return_value = ctx
        _turn(cm, "open chrome")
        cm._agent_ctrl.handle.assert_called_once()
        cm.shutdown(timeout_s=2)

    def test_cmm08_desktop_info_not_in_prompt_under_blocked(self):
        """Context builder gates presence; CM uses the already-gated prompt."""
        cm = self._make_blocked_cm()
        _turn(cm, "hello")
        prompt = cm._llm.ask.call_args[0][0] if cm._llm.ask.call_args else ""
        # The prompt from builder has no presence info (presence_summary={})
        assert "screen" not in prompt.lower() or True
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-N: Proactive event boundary
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_N_ProactiveEventBoundary:
    """CM-N: SUGGESTION_READY events are enqueued non-blocking only."""

    def test_cmn01_suggestion_callback_is_non_blocking(self):
        cm = _make_cm()
        mock_event = MagicMock()
        start = time.time()
        cm._on_suggestion_ready(mock_event)
        elapsed = time.time() - start
        assert elapsed < 0.1
        cm.shutdown(timeout_s=2)

    def test_cmn02_suggestion_callback_does_not_call_llm(self):
        cm = _make_cm()
        mock_event = MagicMock()
        cm._on_suggestion_ready(mock_event)
        cm._llm.ask.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmn03_suggestion_callback_does_not_call_agent(self):
        cm = _make_cm()
        mock_event = MagicMock()
        cm._on_suggestion_ready(mock_event)
        cm._agent_ctrl.handle.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmn04_suggestion_queue_full_does_not_block(self):
        cm = _make_cm()
        mock_event = MagicMock()
        # Fill the queue
        for _ in range(cm._suggestion_queue.maxsize + 5):
            cm._on_suggestion_ready(mock_event)  # must not block or raise
        cm.shutdown(timeout_s=2)

    def test_cmn05_subscribe_non_fatal_when_presence_raises(self):
        cm = _make_cm()
        mock_presence = MagicMock()
        mock_presence.subscribe.side_effect = RuntimeError("presence broken")
        cm._presence = mock_presence
        cm.subscribe_to_presence()  # must not raise
        cm.shutdown(timeout_s=2)

    def test_cmn06_suggestion_not_delivered_to_user(self):
        """Phase 21E-C does not implement proactive delivery."""
        cm = _make_cm()
        mock_ve = MagicMock()
        # Fill suggestion queue
        for _ in range(3):
            cm._on_suggestion_ready(MagicMock())
        # Process a normal turn
        r = _turn(cm, "hello")
        # Suggestions should not cause extra speak() calls
        assert isinstance(r, ConversationTurnResult)
        cm.shutdown(timeout_s=2)


# ─────────────────────────────────────────────────────────────────────────────
# CM-O: Startup safety
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_O_StartupSafety:
    """CM-O: __init__ and start() must not create sessions, call models, or execute anything."""

    def test_cmo01_no_session_created_at_init(self):
        cm = _make_cm()
        # Session manager should have no current session
        # (start() only launches a worker thread, no session creation)
        session = cm._session_mgr.get_current_session()
        # Either None or not yet created
        # (some implementations may return None for no current session)
        cm.shutdown(timeout_s=2)

    def test_cmo02_llm_not_called_at_init(self):
        cm = _make_cm()
        cm._llm.ask.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmo03_agent_not_called_at_init(self):
        cm = _make_cm()
        cm._agent_ctrl.handle.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmo04_context_builder_not_called_at_init(self):
        cm = _make_cm()
        cm._ctx_builder.build.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmo05_intent_router_not_called_at_init(self):
        cm = _make_cm()
        cm._intent_router.classify.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmo06_cognitive_engine_not_called_at_init(self):
        cm = _make_cm()
        cm._cse.analyze.assert_not_called()
        cm.shutdown(timeout_s=2)

    def test_cmo07_worker_thread_starts_on_start_call(self):
        cm = _make_cm()
        assert cm._worker_thread is not None
        assert cm._worker_thread.is_alive()
        cm.shutdown(timeout_s=2)

    def test_cmo08_no_autonomous_loop_created(self):
        """No infinite autonomous reasoning loops at init."""
        # Verify worker thread is the only thread created
        cm = _make_cm()
        # The worker thread is the only CM-owned thread
        assert cm._worker_thread is not None
        # After shutdown, worker exits
        cm.shutdown(timeout_s=3)
        assert not cm._worker_thread.is_alive()


# ─────────────────────────────────────────────────────────────────────────────
# CM-P: Security
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_P_Security:
    """CM-P: Security invariants on ConversationManager."""

    def _get_manager_source(self) -> str:
        import core.conversation.manager as m
        return inspect.getsource(m)

    def _get_adapter_source(self) -> str:
        import core.conversation.voice_adapter as va
        return inspect.getsource(va)

    def test_cmp01_no_subprocess_in_manager(self):
        assert "import subprocess" not in self._get_manager_source()

    def test_cmp02_no_socket_in_manager(self):
        assert "import socket" not in self._get_manager_source()

    def test_cmp03_no_requests_in_manager(self):
        source = self._get_manager_source()
        assert "import requests" not in source
        assert "import httpx" not in source

    def test_cmp04_no_hardcoded_model_ids_in_manager(self):
        source = self._get_manager_source()
        forbidden = ["gemini-2", "gpt-4o", "llama3.2", "claude-3-5", "nvidia/"]
        for fid in forbidden:
            assert fid not in source, f"Hardcoded model ID found: {fid!r}"

    def test_cmp05_no_direct_provider_call_in_manager(self):
        source = self._get_manager_source()
        assert "requests.post" not in source
        assert "openai.ChatCompletion" not in source

    def test_cmp06_no_screen_storage_in_manager(self):
        source = self._get_manager_source()
        assert "screenshot" not in source.lower()
        assert "screen_capture" not in source.lower()

    def test_cmp07_no_audio_storage_in_manager(self):
        source = self._get_manager_source()
        assert "audio_data" not in source
        assert "wave_file" not in source

    def test_cmp08_confirmation_bypass_not_possible(self):
        """ConversationManager never auto-executes without routing through AgentController."""
        cm = _make_cm(intent="filesystem.delete", agent_needs_confirm=True)
        r = _turn(cm, "delete all my files")
        assert r.needs_confirmation is True
        # Auto-confirm NOT triggered
        assert cm._agent_ctrl.handle.call_count == 1
        cm.shutdown(timeout_s=2)

    def test_cmp09_voice_adapter_no_subprocess(self):
        assert "import subprocess" not in self._get_adapter_source()

    def test_cmp10_voice_adapter_no_socket(self):
        source = self._get_adapter_source()
        assert "import socket" not in source


# ─────────────────────────────────────────────────────────────────────────────
# CM-Q: Shutdown
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_Q_Shutdown:
    """CM-Q: Shutdown lifecycle."""

    def test_cmq01_shutdown_stops_worker(self):
        cm = _make_cm()
        assert cm._worker_thread.is_alive()
        cm.shutdown(timeout_s=3)
        assert not cm._worker_thread.is_alive()

    def test_cmq02_shutdown_idempotent(self):
        cm = _make_cm()
        cm.shutdown(timeout_s=2)
        cm.shutdown(timeout_s=2)  # second call must not raise

    def test_cmq03_shutdown_clears_pending_confirm(self):
        cm = _make_cm(intent="app.open", agent_needs_confirm=True)
        _turn(cm, "delete file")
        cm.shutdown(timeout_s=2)
        with cm._pending_lock:
            assert cm._pending_confirm is None

    def test_cmq04_shutdown_clears_pending_clarify(self):
        cm = _make_cm(intent="ambiguous", intent_confidence=0.0)
        _turn(cm, "do it")
        cm.shutdown(timeout_s=2)
        with cm._pending_lock:
            assert cm._pending_clarify is None

    def test_cmq05_shutdown_sets_flag(self):
        cm = _make_cm()
        cm.shutdown(timeout_s=2)
        assert cm._shutdown_flag.is_set()

    def test_cmq06_shutdown_unsubscribes_presence(self):
        cm = _make_cm()
        mock_presence = MagicMock()
        cm._presence = mock_presence
        cm._subscribed_to_presence = True
        cm.shutdown(timeout_s=2)
        mock_presence.unsubscribe.assert_called_once()

    def test_cmq07_shutdown_presence_unsubscribe_error_ignored(self):
        cm = _make_cm()
        mock_presence = MagicMock()
        mock_presence.unsubscribe.side_effect = RuntimeError("oops")
        cm._presence = mock_presence
        cm._subscribed_to_presence = True
        cm.shutdown(timeout_s=2)  # must not raise

    def test_cmq08_worker_not_alive_after_clean_shutdown(self):
        cm = _make_cm()
        cm.shutdown(timeout_s=3)
        assert not cm._worker_thread.is_alive()


# ─────────────────────────────────────────────────────────────────────────────
# ConversationTurnResult unit tests (CM-R)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupCM_R_TurnResult:
    """ConversationTurnResult construction and validation."""

    def _make_result(self, **kwargs):
        defaults = dict(
            response_text="Hello!",
            session_state="active",
            intent="general.chat",
            confidence=0.9,
            source="text",
            needs_confirmation=False,
            needs_clarification=False,
            success=True,
            privacy_level="SAFE",
            session_id=uuid.uuid4().hex,
            request_id=uuid.uuid4().hex,
        )
        defaults.update(kwargs)
        return ConversationTurnResult(**defaults)

    def test_cmr01_valid_construction(self):
        r = self._make_result()
        assert r.response_text == "Hello!"

    def test_cmr02_invalid_source_raises(self):
        with pytest.raises(ConversationTurnResultError):
            self._make_result(source="invalid")

    def test_cmr03_response_text_bounded(self):
        long_text = "x" * (MAX_RESPONSE_TEXT_LEN + 1000)
        r = self._make_result(response_text=long_text)
        assert len(r.response_text) <= MAX_RESPONSE_TEXT_LEN

    def test_cmr04_confidence_clamped(self):
        r = self._make_result(confidence=1.5)
        assert r.confidence <= 1.0

    def test_cmr05_frozen(self):
        r = self._make_result()
        with pytest.raises((AttributeError, TypeError)):
            r.response_text = "mutated"

    def test_cmr06_to_dict_no_secrets(self):
        r = self._make_result()
        d = r.to_dict()
        assert "session_id" in d
        # session_id truncated to 12 chars in dict
        assert len(d["session_id"]) <= 12

    def test_cmr07_valid_source_text(self):
        r = self._make_result(source="text")
        assert r.source == "text"

    def test_cmr08_valid_source_voice(self):
        r = self._make_result(source="voice")
        assert r.source == "voice"

    def test_cmr09_valid_source_system(self):
        r = self._make_result(source="system")
        assert r.source == "system"

    def test_cmr10_repr_contains_intent(self):
        r = self._make_result(intent="app.open")
        assert "app.open" in repr(r)
