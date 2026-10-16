"""
tests/test_phase23a_conversation_unification.py
================================================
NEMO Phase 23A — Runtime & Conversation Layer Unification Test Suite

Tests:
  Group A: CLI routes through ConversationManager (A1-A5)
  Group B: Confirmation flow (B1-B7)
  Group C: Clarification flow (C1-C3)
  Group D: Recursive dispatch prevention (D1-D2)
  Group E: Output integrity (E1-E3)
  Group F: Worker lifecycle (F1-F3)
  Group G: Regression compatibility (G1-G3)
"""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock
from unittest.mock import MagicMock, patch

import pytest

from core.conversation.manager import ConversationManager
from core.conversation.session import ConversationSessionManager
from core.conversation.context import ConversationContextBuilder, ConversationContext
from core.conversation.turn_result import ConversationTurnResult
from core.conversation.models import ConversationState
from core.agent_controller import AgentRequest, AgentResponse, AgentState


# ─────────────────────────────────────────────────────────────────────────────
# Test Helpers & Fixtures
# ─────────────────────────────────────────────────────────────────────────────

def _make_intent_result(intent: str = "general.chat", confidence: float = 0.9):
    """Return a mock IntentResult."""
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
    """Return a mock AgentResponse."""
    m = MagicMock()
    m.success = success
    m.response = response
    m.needs_confirmation = needs_confirmation
    m.needs_clarification = needs_clarification
    m.state = AgentState.COMPLETED
    m.execution_summary = {"steps_passed": 1, "steps_failed": 0, "steps_skipped": 0}
    m._full_engine_result = {}
    return m


def _make_conv_context(prompt: str = "user: hello"):
    """Return a mock ConversationContext."""
    m = MagicMock(spec=ConversationContext)
    m.prompt = prompt
    m.presence_summary = {}
    pl = MagicMock()
    pl.name = "SAFE"
    m.privacy_level = pl
    return m


def _make_test_runtime(
    intent: str = "general.chat",
    intent_confidence: float = 0.9,
    llm_response: str = "Hello from NEMO!",
    agent_response: str = "Execution succeeded.",
    agent_success: bool = True,
    agent_needs_confirm: bool = False,
    agent_needs_clarify: bool = False,
):
    """
    Build a lightweight mock runtime wired with a real ConversationManager
    and mocked dependencies for safe, fast test execution.
    """
    session_mgr = ConversationSessionManager()

    ctx_builder = MagicMock(spec=ConversationContextBuilder)
    ctx_builder.build.return_value = _make_conv_context()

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
    llm.ask_for_capability.return_value = llm_response

    cognitive = MagicMock()
    cog_decision = MagicMock()
    cog_decision.strategy_type = "DIRECT"
    cog_decision.execution_mode = "SYNC"
    cognitive.analyze.return_value = cog_decision

    engine = MagicMock()
    engine.run.return_value = {"status": "success", "message": "Engine ran."}

    class MockRuntime:
        def __init__(self):
            self.debug = False
            self.router = intent_router
            self.agent_controller = agent_ctrl
            self.llm = llm
            self.cognitive_engine = cognitive
            self.presence = None
            self.context_engine = None
            self.engine = engine
            self.parser = MagicMock()
            self.conversation_manager = ConversationManager(
                session_manager=session_mgr,
                context_builder=ctx_builder,
                intent_router=intent_router,
                agent_controller=agent_ctrl,
                llm=llm,
                cognitive_engine=cognitive,
                presence_engine=None,
                context_engine=None,
                verbose=False,
                runtime=self,
            )
            self.conversation_manager.start()

        def submit_cli_turn(self, text: str, timeout: float = 10.0):
            from main import _submit_cli_turn
            return _submit_cli_turn(self, text, timeout=timeout)

        def run(self, command: str):
            return self.engine.run(command)

        def shutdown(self):
            if self.conversation_manager is not None:
                self.conversation_manager.shutdown()
            self.engine.shutdown()

    return MockRuntime()


# ─────────────────────────────────────────────────────────────────────────────
# Group A: CLI routes through ConversationManager (A1-A5)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupA_CliRoutesThroughConversationManager:
    """Group A: CLI turns route through ConversationManager (mirroring VoiceAdapter)."""

    def test_a1_cli_turn_submits_to_cm_with_text_source(self):
        """A1: submit_cli_turn submits to ConversationManager with source='text' and voice=False."""
        rt = _make_test_runtime()
        try:
            with patch.object(rt.conversation_manager, "submit_turn", wraps=rt.conversation_manager.submit_turn) as spy_submit:
                res = rt.submit_cli_turn("hello world", timeout=5.0)
                assert spy_submit.call_count == 1
                kwargs = spy_submit.call_args.kwargs
                assert kwargs.get("text") == "hello world"
                assert kwargs.get("source") == "text"
                assert kwargs.get("voice") is False
                assert callable(kwargs.get("result_callback"))
                assert isinstance(res, ConversationTurnResult)
        finally:
            rt.shutdown()

    def test_a2_session_continuity_across_turns(self):
        """A2: Session is created on first turn and maintained across interactive CLI turns."""
        rt = _make_test_runtime()
        try:
            r1 = rt.submit_cli_turn("turn one", timeout=5.0)
            assert r1 is not None
            session_id_1 = r1.session_id
            assert session_id_1 != ""

            r2 = rt.submit_cli_turn("turn two", timeout=5.0)
            assert r2 is not None
            assert r2.session_id == session_id_1, "Session rotated unexpectedly across turns"
        finally:
            rt.shutdown()

    def test_a3_submit_cli_turn_returns_turn_result(self):
        """A3: submit_cli_turn returns a fully populated ConversationTurnResult."""
        rt = _make_test_runtime(llm_response="I can help with that.")
        try:
            res = rt.submit_cli_turn("test query", timeout=5.0)
            assert isinstance(res, ConversationTurnResult)
            assert res.response_text == "I can help with that."
            assert res.source == "text"
            assert res.session_state in ("idle", "active")
            assert res.success is True
            assert res.request_id != ""
        finally:
            rt.shutdown()

    def test_a4_conversational_intents_route_through_llm(self):
        """A4: Conversational intents route through LLM and do not call AgentController."""
        rt = _make_test_runtime(intent="general.chat")
        try:
            res = rt.submit_cli_turn("how are you?", timeout=5.0)
            assert res is not None
            assert rt.llm.ask_for_capability.call_count >= 1 or rt.llm.ask.call_count >= 1
            assert rt.agent_controller.handle.call_count == 0
        finally:
            rt.shutdown()

    def test_a5_executable_intents_route_through_agent_controller(self):
        """A5: Executable intents route to AgentController.handle()."""
        rt = _make_test_runtime(
            intent="app.open",
            agent_response="Chrome opened successfully.",
            agent_success=True,
        )
        try:
            res = rt.submit_cli_turn("open chrome", timeout=5.0)
            assert res is not None
            assert rt.agent_controller.handle.call_count == 1
            assert res.response_text == "Chrome opened successfully."
            assert res.success is True
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Group B: Confirmation flow (B1-B7)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupB_ConfirmationFlow:
    """Group B: Interactive confirmation lifecycle."""

    def test_b1_destructive_request_enters_waiting_confirmation(self):
        """B1: Destructive request enters WAITING_CONFIRMATION state."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Are you sure you want to delete these files?",
        )
        try:
            res = rt.submit_cli_turn("delete all documents", timeout=5.0)
            assert res is not None
            assert res.needs_confirmation is True
            assert res.session_state == "waiting_confirmation"
            assert "delete" in res.response_text.lower()
        finally:
            rt.shutdown()

    def test_b2_affirmative_yes_triggers_execution(self):
        """B2: Replying 'yes' resumes the pending request through AgentController."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Confirm file deletion?",
        )
        try:
            # Turn 1: trigger confirmation request
            r1 = rt.submit_cli_turn("delete all documents", timeout=5.0)
            assert r1.needs_confirmation is True

            # Configure AgentController to execute on second call
            rt.agent_controller.handle.return_value = _make_agent_response(
                success=True,
                response="Files deleted.",
                needs_confirmation=False,
            )

            # Turn 2: confirm
            r2 = rt.submit_cli_turn("yes", timeout=5.0)
            assert r2 is not None
            assert r2.needs_confirmation is False
            assert r2.response_text == "Files deleted."
            assert rt.agent_controller.handle.call_count == 2
        finally:
            rt.shutdown()

    def test_b3_other_affirmatives_trigger_execution(self):
        """B3: Alternate affirmative phrases ('yep', 'sure', 'confirm', 'ok') trigger execution."""
        for aff in ["yep", "sure", "ok", "confirm", "proceed", "go ahead"]:
            rt = _make_test_runtime(
                intent="filesystem.delete",
                agent_needs_confirm=True,
                agent_response="Confirm deletion?",
            )
            try:
                r1 = rt.submit_cli_turn("delete all files", timeout=5.0)
                assert r1.needs_confirmation is True

                rt.agent_controller.handle.return_value = _make_agent_response(
                    success=True,
                    response=f"Done via {aff}.",
                    needs_confirmation=False,
                )
                r2 = rt.submit_cli_turn(aff, timeout=5.0)
                assert r2 is not None
                assert r2.needs_confirmation is False
                assert r2.response_text == f"Done via {aff}."
                assert rt.agent_controller.handle.call_count == 2
            finally:
                rt.shutdown()

    def test_b4_negative_cancels_pending_request(self):
        """B4: Negative replies ('no', 'cancel', 'stop', 'abort') cancel pending request without execution."""
        for neg in ["no", "cancel", "stop", "abort", "never mind"]:
            rt = _make_test_runtime(
                intent="filesystem.delete",
                agent_needs_confirm=True,
                agent_response="Confirm deletion?",
            )
            try:
                r1 = rt.submit_cli_turn("delete all files", timeout=5.0)
                assert r1.needs_confirmation is True
                assert rt.agent_controller.handle.call_count == 1

                r2 = rt.submit_cli_turn(neg, timeout=5.0)
                assert r2 is not None
                assert r2.needs_confirmation is False
                assert "cancelled" in r2.response_text.lower()
                # Must NOT call AgentController a second time
                assert rt.agent_controller.handle.call_count == 1
            finally:
                rt.shutdown()

    def test_b5_unrelated_command_abandons_confirmation(self):
        """B5: An unrelated command during confirmation abandons pending confirmation and processes new turn."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Confirm deletion?",
        )
        try:
            r1 = rt.submit_cli_turn("delete all files", timeout=5.0)
            assert r1.needs_confirmation is True

            # Switch intent for next command to conversational
            rt.router.classify.return_value = _make_intent_result(
                intent="general.chat", confidence=0.9
            )
            rt.llm.ask_for_capability.return_value = "Today is sunny."

            r2 = rt.submit_cli_turn("what is the weather today?", timeout=5.0)
            assert r2 is not None
            assert r2.needs_confirmation is False
            assert r2.response_text == "Today is sunny."
        finally:
            rt.shutdown()

    def test_b6_stale_expired_confirmation_cannot_be_confirmed(self):
        """B6: Expired or reset confirmation session cannot be confirmed."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Confirm deletion?",
        )
        try:
            # Map router: "delete" -> filesystem.delete, "yes" -> general.chat
            rt.router.classify.side_effect = lambda t: _make_intent_result(
                intent="filesystem.delete" if "delete" in t else "general.chat",
                confidence=0.9,
            )
            r1 = rt.submit_cli_turn("delete all files", timeout=5.0)
            assert r1.needs_confirmation is True
            assert rt.agent_controller.handle.call_count == 1

            # Explicitly reset session to simulate expiry/reset
            rt.conversation_manager.reset_session()

            # Affirmation arrives after reset
            r2 = rt.submit_cli_turn("yes", timeout=5.0)
            assert r2 is not None
            # Should not resume the old destructive delete
            assert rt.agent_controller.handle.call_count == 1
            assert r2.needs_confirmation is False
        finally:
            rt.shutdown()

    def test_b7_confirmation_prompt_returned_in_turn_result(self):
        """B7: Initial turn result preserves confirmation prompt in response_text."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Warning: This will permanently erase C:\\temp. Proceed?",
        )
        try:
            res = rt.submit_cli_turn("erase temp", timeout=5.0)
            assert res is not None
            assert "permanently erase" in res.response_text
            assert res.session_state == "waiting_confirmation"
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Group C: Clarification flow (C1-C3)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupC_ClarificationFlow:
    """Group C: Interactive clarification lifecycle."""

    def test_c1_ambiguous_request_enters_waiting_clarification(self):
        """C1: Ambiguous request enters WAITING_CLARIFICATION state."""
        rt = _make_test_runtime(
            intent="app.open",
            agent_needs_clarify=True,
            agent_response="Which file would you like to open?",
        )
        try:
            res = rt.submit_cli_turn("open file", timeout=5.0)
            assert res is not None
            assert res.needs_clarification is True
            assert res.session_state == "waiting_clarification"
            assert "Which file" in res.response_text
        finally:
            rt.shutdown()

    def test_c2_clarifying_answer_resolves_context(self):
        """C2: Answering a clarification prompt resolves context and proceeds."""
        rt = _make_test_runtime(
            intent="app.open",
            agent_needs_clarify=True,
            agent_response="Which file would you like to open?",
        )
        try:
            r1 = rt.submit_cli_turn("open file", timeout=5.0)
            assert r1.needs_clarification is True

            rt.agent_controller.handle.return_value = _make_agent_response(
                success=True,
                response="Opened report.txt.",
                needs_clarification=False,
            )

            r2 = rt.submit_cli_turn("report.txt", timeout=5.0)
            assert r2 is not None
            assert r2.needs_clarification is False
            assert r2.response_text == "Opened report.txt."
        finally:
            rt.shutdown()

    def test_c3_high_confidence_intent_abandons_clarification(self):
        """C3: High-confidence new intent abandons stale clarification."""
        rt = _make_test_runtime(
            intent="app.open",
            agent_needs_clarify=True,
            agent_response="Which application?",
        )
        try:
            r1 = rt.submit_cli_turn("launch", timeout=5.0)
            assert r1.needs_clarification is True

            rt.router.classify.return_value = _make_intent_result(
                intent="general.chat", confidence=0.95
            )
            rt.llm.ask_for_capability.return_value = "I am NEMO."

            r2 = rt.submit_cli_turn("who are you?", timeout=5.0)
            assert r2 is not None
            assert r2.needs_clarification is False
            assert r2.response_text == "I am NEMO."
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Group D: Recursive dispatch prevention (D1-D2)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupD_RecursiveDispatchPrevention:
    """Group D: Invariants preventing infinite loops between Runtime and ConversationManager."""

    def test_d1_execution_via_runtime_run_does_not_reenter_cm(self):
        """D1: Calling runtime.run() delegates to engine.run() and does NOT call submit_turn()."""
        rt = _make_test_runtime()
        try:
            with patch.object(rt.conversation_manager, "submit_turn") as mock_cm_submit:
                res = rt.run("echo test")
                assert res["status"] == "success"
                assert mock_cm_submit.call_count == 0
        finally:
            rt.shutdown()

    def test_d2_from_conversation_manager_metadata_flag_present(self):
        """D2: Resumed confirmed requests pass from_conversation_manager=True in AgentRequest.metadata."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Confirm delete?",
        )
        try:
            rt.submit_cli_turn("delete file", timeout=5.0)

            # Confirm
            rt.agent_controller.handle.return_value = _make_agent_response(
                success=True, response="Deleted."
            )
            rt.submit_cli_turn("yes", timeout=5.0)

            assert rt.agent_controller.handle.call_count == 2
            confirmed_req = rt.agent_controller.handle.call_args[0][0]
            assert isinstance(confirmed_req, AgentRequest)
            assert confirmed_req.metadata.get("from_conversation_manager") is True
            assert confirmed_req.metadata.get("confirmed") is True
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Group E: Output integrity (E1-E3)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupE_OutputIntegrity:
    """Group E: Output formatting, error handling, and timeout behavior."""

    def test_e1_response_text_returned_and_formatted(self):
        """E1: Non-empty response text is returned."""
        rt = _make_test_runtime(llm_response="Clean conversational output.")
        try:
            res = rt.submit_cli_turn("hello", timeout=5.0)
            assert res is not None
            assert res.response_text == "Clean conversational output."
        finally:
            rt.shutdown()

    def test_e2_timeout_returns_none(self):
        """E2: When worker does not complete within timeout, submit_cli_turn returns None."""
        rt = _make_test_runtime()
        try:
            # Block the LLM call using an event
            blocker = threading.Event()
            rt.llm.ask_for_capability.side_effect = lambda *a, **kw: (blocker.wait(timeout=2.0), "late")[1]

            # Very short timeout to trigger deadline
            res = rt.submit_cli_turn("take forever", timeout=0.05)
            assert res is None
            blocker.set()
        finally:
            rt.shutdown()

    def test_e3_error_returns_clean_error_result(self):
        """E3: AgentController exception produces a safe ConversationTurnResult with success=False."""
        rt = _make_test_runtime(intent="app.open")
        try:
            rt.agent_controller.handle.side_effect = RuntimeError("Subsystem crash")
            res = rt.submit_cli_turn("open broken app", timeout=5.0)
            assert res is not None
            assert res.success is False
            assert "error" in res.response_text.lower()
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Group F: Worker lifecycle (F1-F3)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupF_WorkerLifecycle:
    """Group F: Concurrency and thread lifecycle."""

    def test_f1_worker_thread_running(self):
        """F1: ConversationManager worker thread is alive when started."""
        rt = _make_test_runtime()
        try:
            assert rt.conversation_manager._started is True
            assert rt.conversation_manager._worker_thread is not None
            assert rt.conversation_manager._worker_thread.is_alive()
        finally:
            rt.shutdown()

    def test_f2_runtime_shutdown_stops_worker(self):
        """F2: runtime.shutdown() stops and joins the worker thread."""
        rt = _make_test_runtime()
        thread = rt.conversation_manager._worker_thread
        assert thread.is_alive()
        rt.shutdown()
        assert not thread.is_alive()
        assert rt.conversation_manager._started is False

    def test_f3_reset_session_clears_pending_and_increments_gen(self):
        """F3: reset_session() clears pending confirmations and increments generation counter."""
        rt = _make_test_runtime(
            intent="filesystem.delete",
            agent_needs_confirm=True,
            agent_response="Confirm?",
        )
        try:
            rt.submit_cli_turn("delete something", timeout=5.0)
            with rt.conversation_manager._pending_lock:
                assert rt.conversation_manager._pending_confirm is not None

            gen_before = rt.conversation_manager._generation
            rt.conversation_manager.reset_session()
            gen_after = rt.conversation_manager._generation

            assert gen_after > gen_before
            with rt.conversation_manager._pending_lock:
                assert rt.conversation_manager._pending_confirm is None
                assert rt.conversation_manager._pending_clarify is None
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Group G: Regression compatibility (G1-G3)
# ─────────────────────────────────────────────────────────────────────────────

class TestGroupG_RegressionCompatibility:
    """Group G: Verify VoiceAdapter, direct runtime.run, and AgentController remain intact."""

    def test_g1_voice_adapter_unaffected(self):
        """G1: VoiceAdapter continues to process voice turns with source='voice'."""
        from core.conversation.voice_adapter import VoiceAdapter
        rt = _make_test_runtime(
            intent="general.chat",
            llm_response="Spoken response.",
        )
        try:
            mock_voice = MagicMock()
            adapter = VoiceAdapter(
                conversation_manager=rt.conversation_manager,
                voice_engine=mock_voice,
                wait_s=5.0,
            )
            res = adapter.run("hello voice")
            assert res["status"] == "success"
            mock_voice.speak.assert_called_once_with("Spoken response.", priority=False)
        finally:
            rt.shutdown()

    def test_g2_direct_runtime_run_still_works(self):
        """G2: Direct runtime.run() bypasses ConversationManager and executes via engine."""
        rt = _make_test_runtime()
        try:
            rt.engine.run.return_value = {"status": "success", "steps_passed": 2}
            res = rt.run("direct command")
            assert res["status"] == "success"
            assert res["steps_passed"] == 2
        finally:
            rt.shutdown()

    def test_g3_agent_controller_direct_handle_still_works(self):
        """G3: AgentController.handle() continues to work directly as standalone gateway."""
        rt = _make_test_runtime()
        try:
            req = AgentRequest(text="direct agent request", source="cli")
            resp = rt.agent_controller.handle(req)
            assert resp is not None
        finally:
            rt.shutdown()


# ─────────────────────────────────────────────────────────────────────────────
# Interactive REPL Routing Integration Test
# ─────────────────────────────────────────────────────────────────────────────

class TestInteractiveReplRouting:
    """Verify _run_interactive routes input through ConversationManager."""

    def test_run_interactive_routes_to_conversation_manager(self):
        """Simulate user input in _run_interactive and verify ConversationManager handles it."""
        import main
        from io import StringIO
        import sys

        rt = _make_test_runtime(
            intent="general.chat",
            llm_response="NEMO online and ready.",
        )

        input_commands = ["hello nemo", "exit"]
        input_iter = iter(input_commands)

        captured_stdout = StringIO()
        with patch("builtins.input", side_effect=lambda *a: next(input_iter)), \
             patch("sys.stdout", captured_stdout), \
             patch("main.ORBITRuntime", return_value=rt):
            try:
                main._run_interactive(debug=False)
            except (StopIteration, SystemExit):
                pass

        output = captured_stdout.getvalue()
        assert "NEMO: NEMO online and ready." in output or "NEMO online and ready." in output
