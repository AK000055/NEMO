"""
tests/test_knowledge_engine.py
================================
Tests for KnowledgeEngine — never raises, FeedbackReason, strategy independence.
"""
import pytest
from unittest.mock import MagicMock, PropertyMock
from core.knowledge.engine  import KnowledgeEngine
from core.knowledge.package import KnowledgePackage
from core.cognitive.engine  import CognitiveFeedback, FeedbackReason


def _mock_runtime(with_memory=True, with_context=True):
    """Create a minimal mock runtime object."""
    runtime = MagicMock()
    if with_memory:
        mem = MagicMock()
        mem.list_memories.return_value = {
            "preferences": {"theme": "dark", "language": "Python"},
            "locations":   {"home": "C:/Users/user"},
        }
        mem.get_preferences.return_value = {"theme": "dark"}
        mem.recent_searches.return_value = ["python tutorial", "fastapi"]
        mem.top_apps.return_value = [("VSCode", 15), ("Chrome", 10)]
        runtime.memory = mem
    else:
        del runtime.memory

    if with_context:
        ctx = MagicMock()
        ctx.build_planner_context.return_value = {
            "last_intent": "development",
            "current_app": "VSCode",
        }
        ctx.get_recent_actions.return_value = ["opened file", "ran tests"]
        runtime.context_engine = ctx
    else:
        del runtime.context_engine

    return runtime


def _mock_intent(intent="research"):
    ir = MagicMock()
    ir.intent = intent
    ir.confidence = 0.85
    return ir


def _mock_decision(strategy_type_value="research", should_escalate=False):
    d = MagicMock()
    st = MagicMock()
    st.value = strategy_type_value
    d.strategy_type = st
    d.confidence = 0.80
    d.should_escalate = should_escalate
    return d


class TestKnowledgeEngineNeverRaises:
    def test_acquire_never_raises_with_none_runtime(self):
        ke = KnowledgeEngine()
        pkg = ke.acquire(goal="test", intent_result=_mock_intent(), runtime=None)
        assert isinstance(pkg, KnowledgePackage)

    def test_acquire_never_raises_with_no_memory(self):
        ke = KnowledgeEngine()
        pkg = ke.acquire(
            goal="test", intent_result=_mock_intent(),
            runtime=_mock_runtime(with_memory=False)
        )
        assert isinstance(pkg, KnowledgePackage)

    def test_acquire_never_raises_with_exception_in_memory(self):
        runtime = _mock_runtime()
        runtime.memory.list_memories.side_effect = RuntimeError("DB fail")
        ke = KnowledgeEngine()
        pkg = ke.acquire(goal="test", intent_result=_mock_intent(), runtime=runtime)
        assert isinstance(pkg, KnowledgePackage)

    def test_acquire_when_disabled_returns_empty_package(self):
        ke = KnowledgeEngine(config={"enabled": False})
        pkg = ke.acquire(goal="test", intent_result=_mock_intent(), runtime=_mock_runtime())
        assert isinstance(pkg, KnowledgePackage)
        assert pkg.confidence == 0.0


class TestKnowledgeEngineOutput:
    def test_package_has_confidence_history(self):
        ke = KnowledgeEngine()
        runtime = _mock_runtime()
        pkg = ke.acquire(goal="my preferences", intent_result=_mock_intent(), runtime=runtime)
        assert len(pkg.confidence_history) >= 1
        stages = [s.stage for s in pkg.confidence_history]
        assert "acquisition" in stages

    def test_package_reflection_notes_empty(self):
        ke = KnowledgeEngine()
        pkg = ke.acquire(goal="test", intent_result=_mock_intent(), runtime=_mock_runtime())
        assert pkg.reflection_notes == ()

    def test_package_has_graph_snapshot(self):
        ke = KnowledgeEngine()
        pkg = ke.acquire(goal="test", intent_result=_mock_intent(), runtime=_mock_runtime())
        assert "graph_version" in pkg.graph_snapshot

    def test_package_id_is_12_chars(self):
        ke = KnowledgeEngine()
        pkg = ke.acquire(goal="test", intent_result=_mock_intent(), runtime=_mock_runtime())
        assert len(pkg.package_id) == 12


class TestKnowledgeEngineMetrics:
    def test_metrics_updated_after_acquire(self):
        ke = KnowledgeEngine()
        assert ke.metrics.knowledge_requests == 0
        ke.acquire(goal="test", intent_result=_mock_intent(), runtime=_mock_runtime())
        assert ke.metrics.knowledge_requests == 1

    def test_metrics_reset(self):
        ke = KnowledgeEngine()
        ke.acquire(goal="test", intent_result=_mock_intent(), runtime=_mock_runtime())
        ke.reset_metrics()
        assert ke.metrics.knowledge_requests == 0


class TestKnowledgeEngineStrategyIndependence:
    """
    Improvement 9: KnowledgeEngine.acquire() must NOT inspect strategy_type.
    The engine is called unconditionally once the AC decides to call it.
    """
    def test_engine_does_not_use_strategy_type(self):
        """acquire() should work identically regardless of the cognitive arg passed."""
        ke = KnowledgeEngine()
        runtime = _mock_runtime()

        pkg_with    = ke.acquire("test", _mock_intent(), _mock_decision("research"), runtime)
        pkg_without = ke.acquire("test", _mock_intent(), None, runtime)

        # Both should return valid packages
        assert isinstance(pkg_with, KnowledgePackage)
        assert isinstance(pkg_without, KnowledgePackage)

    def test_engine_source_code_has_no_strategy_type_check(self):
        """Verify strategy_type not accessed inside engine._acquire_evidence()."""
        import inspect
        from core.knowledge.engine import KnowledgeEngine as KE
        src = inspect.getsource(KE._acquire_evidence)
        assert "strategy_type" not in src


class TestKnowledgeEngineExplain:
    def test_explain_returns_string(self):
        ke = KnowledgeEngine()
        explanation = ke.explain("Compare NVIDIA and Gemini APIs", _mock_intent())
        assert isinstance(explanation, str)
        assert len(explanation) > 20

    def test_explain_contains_pipeline_stages(self):
        ke = KnowledgeEngine()
        explanation = ke.explain("test query")
        assert "Acquire" in explanation or "acquire" in explanation

    def test_explain_never_raises(self):
        ke = KnowledgeEngine()
        explanation = ke.explain("", None)
        assert isinstance(explanation, str)


class TestKnowledgeEngineEnabled:
    def test_enabled_property(self):
        ke = KnowledgeEngine(config={"enabled": True})
        assert ke.enabled is True

    def test_disabled_property(self):
        ke = KnowledgeEngine(config={"enabled": False})
        assert ke.enabled is False
