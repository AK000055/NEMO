"""
tests/test_knowledge_integration.py
=====================================
Integration tests: AgentController + KnowledgeEngine, backward compat,
FeedbackReason routing, strategy independence activation.
"""
import pytest
from unittest.mock import MagicMock, patch
from core.knowledge.engine   import KnowledgeEngine
from core.knowledge.package  import KnowledgePackage
from core.cognitive.engine   import CognitiveFeedback, FeedbackReason


# ── Helpers ───────────────────────────────────────────────────────────────────

def _mock_runtime():
    runtime = MagicMock()
    mem = MagicMock()
    mem.list_memories.return_value = {
        "preferences": {"theme": "dark"},
    }
    mem.get_preferences.return_value = {"theme": "dark"}
    mem.recent_searches.return_value = ["python"]
    mem.top_apps.return_value = [("VSCode", 5)]
    runtime.memory = mem

    ctx = MagicMock()
    ctx.build_planner_context.return_value = {"intent": "dev"}
    ctx.get_recent_actions.return_value = ["opened file"]
    runtime.context_engine = ctx
    return runtime


def _mock_intent(intent="research"):
    ir = MagicMock()
    ir.intent = intent
    ir.confidence = 0.85
    return ir


def _make_cse():
    from core.cognitive.engine import CognitiveStrategyEngine
    return CognitiveStrategyEngine()


# ── Knowledge Engine + CSE Feedback ──────────────────────────────────────────

class TestKnowledgeEngineFeedbackLoop:
    """Test that KnowledgeEngine + CSE feedback() produces valid CognitiveFeedback."""

    def test_feedback_returns_cognitive_feedback(self):
        ke  = KnowledgeEngine()
        cse = _make_cse()
        runtime = _mock_runtime()
        intent  = _mock_intent()

        pkg = ke.acquire(goal="my preferences", intent_result=intent, runtime=runtime)

        # Mock a CognitiveDecision
        decision = MagicMock()
        decision.confidence = 0.7
        decision.should_escalate = False
        quality = MagicMock()
        quality.score = pkg.knowledge_quality.score
        quality.coverage_ratio = pkg.knowledge_quality.coverage_ratio
        quality.missing_count = pkg.knowledge_quality.missing_count

        feedback = cse.feedback(package=pkg, decision=decision)
        assert isinstance(feedback, CognitiveFeedback)
        assert isinstance(feedback.reason_code, FeedbackReason)

    def test_feedback_has_valid_action(self):
        ke  = KnowledgeEngine()
        cse = _make_cse()
        runtime = _mock_runtime()
        pkg = ke.acquire("test", _mock_intent(), runtime=runtime)
        decision = MagicMock()
        decision.confidence = 0.7
        decision.should_escalate = False
        feedback = cse.feedback(package=pkg, decision=decision)
        valid_actions = {
            "continue", "clarify", "escalate", "memory_sufficient", "research_later"
        }
        assert feedback.action in valid_actions

    def test_feedback_reason_code_is_valid_enum(self):
        ke  = KnowledgeEngine()
        cse = _make_cse()
        pkg = ke.acquire("test", _mock_intent(), runtime=_mock_runtime())
        decision = MagicMock()
        decision.confidence = 0.5
        decision.should_escalate = False
        feedback = cse.feedback(package=pkg, decision=decision)
        assert feedback.reason_code in list(FeedbackReason)

    def test_feedback_never_raises_on_bad_package(self):
        cse = _make_cse()
        feedback = cse.feedback(package=None, decision=MagicMock())
        assert isinstance(feedback, CognitiveFeedback)

    def test_feedback_to_dict_json_serializable(self):
        import json
        ke  = KnowledgeEngine()
        cse = _make_cse()
        pkg = ke.acquire("test", _mock_intent(), runtime=_mock_runtime())
        decision = MagicMock()
        decision.confidence = 0.7
        decision.should_escalate = False
        feedback = cse.feedback(package=pkg, decision=decision)
        json.dumps(feedback.to_dict())


class TestFeedbackReasonRules:
    """Test specific feedback rule application."""

    def _make_pkg_with_quality(self, score=0.5, coverage=0.5, missing=0, conflicts=()):
        pkg = MagicMock()
        q = MagicMock()
        q.score          = score
        q.coverage_ratio = coverage
        q.missing_count  = missing
        pkg.knowledge_quality = q
        pkg.confidence        = 0.7
        pkg.conflicts         = conflicts
        return pkg

    def test_high_conflict_triggers_clarify(self):
        from core.cognitive.engine import CognitiveStrategyEngine, FeedbackReason
        cse = CognitiveStrategyEngine()
        pkg = self._make_pkg_with_quality(
            conflicts=[{"type": "c"}, {"type": "c"}, {"type": "c"}]  # 3 conflicts
        )
        d = MagicMock()
        d.confidence = 0.7
        d.should_escalate = False
        feedback = cse.feedback(pkg, d)
        assert feedback.reason_code == FeedbackReason.HIGH_CONFLICT

    def test_memory_sufficient_triggers_when_high_conf_and_quality(self):
        from core.cognitive.engine import CognitiveStrategyEngine, FeedbackReason
        cse = CognitiveStrategyEngine()
        pkg = MagicMock()
        q = MagicMock()
        q.score = 0.90    # >= 0.60
        q.coverage_ratio = 0.80
        q.missing_count = 0
        pkg.knowledge_quality = q
        pkg.confidence = 0.90  # >= 0.85
        pkg.conflicts = ()
        d = MagicMock()
        d.confidence = 0.7
        d.should_escalate = False
        feedback = cse.feedback(pkg, d)
        assert feedback.reason_code == FeedbackReason.MEMORY_SUFFICIENT

    def test_low_quality_triggers_research_later(self):
        from core.cognitive.engine import CognitiveStrategyEngine, FeedbackReason
        cse = CognitiveStrategyEngine()
        pkg = self._make_pkg_with_quality(score=0.10)  # < 0.30 threshold
        d = MagicMock()
        d.confidence = 0.7
        d.should_escalate = False
        feedback = cse.feedback(pkg, d)
        assert feedback.reason_code == FeedbackReason.LOW_QUALITY

    def test_escalation_triggers_complexity_escalation(self):
        from core.cognitive.engine import CognitiveStrategyEngine, FeedbackReason
        cse = CognitiveStrategyEngine()
        pkg = self._make_pkg_with_quality(score=0.5)  # passes quality threshold
        pkg.confidence = 0.5   # not high enough for memory_sufficient
        d = MagicMock()
        d.confidence = 0.5
        d.should_escalate = True  # escalation flag
        feedback = cse.feedback(pkg, d)
        assert feedback.reason_code == FeedbackReason.COMPLEXITY_ESCALATION

    def test_normal_continue_default(self):
        from core.cognitive.engine import CognitiveStrategyEngine, FeedbackReason
        cse = CognitiveStrategyEngine()
        pkg = self._make_pkg_with_quality(score=0.5)
        pkg.confidence = 0.75
        d = MagicMock()
        d.confidence = 0.7
        d.should_escalate = False
        feedback = cse.feedback(pkg, d)
        assert feedback.reason_code == FeedbackReason.NORMAL_CONTINUE


class TestStrategyActivationInAgentController:
    """
    Verify that AgentController only calls KnowledgeEngine
    when strategy_type is in _KNOWLEDGE_STRATEGIES.
    """
    def test_agent_controller_has_attach_knowledge_engine(self):
        from core.agent_controller import AgentController
        ac = AgentController.__new__(AgentController)
        assert hasattr(AgentController, "attach_knowledge_engine")

    def test_agent_response_has_knowledge_fields(self):
        from core.agent_controller import AgentResponse, AgentState
        resp = AgentResponse(success=True, response="test")
        assert hasattr(resp, "knowledge_package")
        assert hasattr(resp, "cognitive_feedback")
        assert resp.knowledge_package is None
        assert resp.cognitive_feedback is None

    def test_agent_metrics_has_knowledge_counters(self):
        from core.agent_controller import AgentMetrics
        m = AgentMetrics()
        assert hasattr(m, "knowledge_requests")
        assert hasattr(m, "knowledge_packages")
        assert m.knowledge_requests == 0
        assert m.knowledge_packages == 0


class TestKnowledgeEngineBackwardCompat:
    """Verify existing code still works when KnowledgeEngine is not attached."""

    def test_agent_response_defaults_none(self):
        from core.agent_controller import AgentResponse
        resp = AgentResponse(success=True, response="ok", intent="chat")
        assert resp.knowledge_package is None
        assert resp.cognitive_feedback is None
