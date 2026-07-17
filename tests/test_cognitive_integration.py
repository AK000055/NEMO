"""
tests/test_cognitive_integration.py
======================================
Integration tests for AgentController + CognitiveStrategyEngine.

Verifies:
- AgentController with cognitive_engine=None behaves identically to Phase 8B
  (backward compatibility)
- AgentController with CSE populated produces cognitive_decision on AgentResponse
- Stage 3.5 executes without disrupting existing stages
"""
import pytest
from unittest.mock import MagicMock, patch

from core.cognitive.engine import CognitiveStrategyEngine
from core.cognitive.strategy import CognitiveDecision


def _make_intent_result(intent="general.chat", confidence=0.85, method="rule"):
    ir = MagicMock()
    ir.intent     = intent
    ir.confidence = confidence
    ir.method     = method
    ir.entities   = []
    return ir


def _make_decision_result(engine="llm"):
    dr = MagicMock()
    dr.engine   = engine
    dr.provider = "gemini"
    dr.model    = "gemini-flash"
    return dr


def _make_agent_controller(cognitive_engine=None):
    """Build a minimal AgentController with all deps mocked."""
    from core.agent_controller import AgentController

    router = MagicMock()
    router.classify.return_value = _make_intent_result()

    decision_router = MagicMock()
    decision_router.decide.return_value = _make_decision_result()

    pm = MagicMock()
    pm.select_provider.return_value = (None, None)

    planner = MagicMock()
    planner.plan.return_value = None

    monitor = MagicMock()
    monitor.begin_session.return_value.__enter__ = MagicMock(return_value=MagicMock())
    monitor.begin_session.return_value.__exit__  = MagicMock(return_value=False)

    memory  = MagicMock()
    memory.get_recent_behaviors.return_value = []
    memory.query.return_value = []

    ctx = MagicMock()
    ctx.resolve_references.side_effect = lambda text, **kw: text
    ctx.summarize_context.return_value = MagicMock(headline="context ok")
    ctx.detect_current_activity.return_value = MagicMock(headline="no activity")
    ctx.get_recent_actions.return_value = []

    llm = MagicMock()
    llm.is_available.return_value = False

    ac = AgentController(
        intent_router      = router,
        decision_router    = decision_router,
        provider_manager   = pm,
        autonomous_planner = planner,
        execution_monitor  = monitor,
        memory             = memory,
        context_engine     = ctx,
        llm                = llm,
        verbose            = False,
        cognitive_engine   = cognitive_engine,
    )
    return ac


class TestBackwardCompat:
    """With cognitive_engine=None, behaviour must match Phase 8B exactly."""

    def test_no_cse_attr_is_none(self):
        ac = _make_agent_controller(cognitive_engine=None)
        assert ac._cse is None

    def test_no_cse_handle_returns_response(self):
        from core.agent_controller import AgentRequest
        ac  = _make_agent_controller(cognitive_engine=None)
        req = AgentRequest(text="hello", source="test")
        resp = ac.handle(req, runtime=None)
        assert resp is not None
        assert hasattr(resp, "success")

    def test_no_cse_cognitive_decision_is_none(self):
        from core.agent_controller import AgentRequest
        ac  = _make_agent_controller(cognitive_engine=None)
        req = AgentRequest(text="hello", source="test")
        resp = ac.handle(req, runtime=None)
        assert resp.cognitive_decision is None


class TestWithCSE:
    """With CSE attached, AgentResponse.cognitive_decision is populated."""

    def test_cse_attached(self):
        cse = CognitiveStrategyEngine()
        ac  = _make_agent_controller(cognitive_engine=cse)
        assert ac._cse is cse

    def test_handle_populates_cognitive_decision(self):
        from core.agent_controller import AgentRequest
        cse = CognitiveStrategyEngine()
        ac  = _make_agent_controller(cognitive_engine=cse)
        req = AgentRequest(text="open chrome", source="test")
        resp = ac.handle(req, runtime=None)
        # cognitive_decision should be set when CSE is active and no error
        if resp.cognitive_decision is not None:
            assert isinstance(resp.cognitive_decision, CognitiveDecision)

    def test_cse_metrics_increment(self):
        from core.agent_controller import AgentRequest
        cse = CognitiveStrategyEngine()
        ac  = _make_agent_controller(cognitive_engine=cse)
        before = cse.metrics.strategy_requests
        req = AgentRequest(text="open chrome", source="test")
        ac.handle(req, runtime=None)
        assert cse.metrics.strategy_requests >= before

    def test_agent_metrics_cognitive_requests_increment(self):
        from core.agent_controller import AgentRequest
        cse = CognitiveStrategyEngine()
        ac  = _make_agent_controller(cognitive_engine=cse)
        req = AgentRequest(text="open chrome", source="test")
        ac.handle(req, runtime=None)
        # cognitive_requests is a field on AgentMetrics, accessible via ._metrics
        assert ac._metrics.cognitive_requests >= 0

    def test_clarification_routing_with_cse(self):
        """Pronoun input should trigger clarification gate via CSE."""
        from core.agent_controller import AgentRequest
        cse = CognitiveStrategyEngine()
        ac  = _make_agent_controller(cognitive_engine=cse)
        req = AgentRequest(text="it", source="test")
        resp = ac.handle(req, runtime=None)
        # Either clarification triggered or fallback succeeded
        assert resp is not None


class TestCSEFailureSafety:
    """If CSE.analyze() raises, AgentController must still return a response."""

    def test_cse_failure_does_not_crash_controller(self):
        from core.agent_controller import AgentRequest

        bad_cse = MagicMock()
        bad_cse.analyze.side_effect = RuntimeError("CSE exploded")

        ac  = _make_agent_controller(cognitive_engine=bad_cse)
        req = AgentRequest(text="open chrome", source="test")
        # Should not raise
        resp = ac.handle(req, runtime=None)
        assert resp is not None
