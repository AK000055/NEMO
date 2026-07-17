"""
tests/test_cognitive_pipeline.py
===================================
Tests for CognitivePipeline — full pipeline integration.
"""
import pytest
from unittest.mock import MagicMock

from core.cognitive.analysis      import StrategyAnalyzer
from core.cognitive.clarification import ClarificationEngine
from core.cognitive.confidence    import ConfidenceEngine
from core.cognitive.pipeline      import CognitivePipeline
from core.cognitive.strategy      import CognitiveDecision, ExecutionMode, StrategyType
from core.cognitive.thinking_profiles import ThinkingProfile


@pytest.fixture
def pipeline():
    return CognitivePipeline(
        analyzer             = StrategyAnalyzer(),
        confidence_engine    = ConfidenceEngine(),
        clarification_engine = ClarificationEngine(threshold=0.35),
    )


class TestPipelineRun:
    def test_returns_cognitive_decision(self, pipeline):
        d = pipeline.run(
            text="open chrome", intent="browser.open",
            intent_confidence=0.95, entities=[],
        )
        assert isinstance(d, CognitiveDecision)

    def test_decision_id_present(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        assert len(d.decision_id) == 12

    def test_analysis_time_positive(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        assert d.analysis_time_ms >= 0.0

    def test_reflection_always_false(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        assert d.reflection_enabled is False

    def test_should_escalate_extreme(self, pipeline):
        d = pipeline.run(
            text="design an autonomous AI operating layer from scratch",
            intent="automation.workflow",
            intent_confidence=0.80,
            entities=[],
        )
        assert d.should_escalate is True

    def test_should_escalate_trivial_false(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        assert d.should_escalate is False

    def test_clarification_on_pronoun(self, pipeline):
        d = pipeline.run(text="it", intent="unknown",
                         intent_confidence=0.20, entities=[])
        assert d.requires_clarification is True

    def test_no_clarification_on_clear_command(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        assert d.requires_clarification is False

    def test_research_keyword_produces_hybrid(self, pipeline):
        d = pipeline.run(
            text="compare NVIDIA and Gemini APIs",
            intent="knowledge.question",
            intent_confidence=0.80,
            entities=["NVIDIA", "Gemini"],
        )
        assert d.strategy_type == StrategyType.RESEARCH

    def test_trace_includes_confidence(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        combined = " ".join(d.decision_trace)
        assert "Confidence" in combined or "confidence" in combined.lower()

    def test_metadata_passed_through(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[],
                         metadata={"caller": "test"})
        assert d.metadata.get("caller") == "test"


class TestHybridStages:
    def test_research_has_stages(self, pipeline):
        d = pipeline.run(
            text="compare Python and Rust performance",
            intent="knowledge.question",
            intent_confidence=0.80,
            entities=[],
        )
        assert len(d.stages) >= 2

    def test_non_hybrid_has_empty_stages(self, pipeline):
        d = pipeline.run(text="open chrome", intent="browser.open",
                         intent_confidence=0.95, entities=[])
        assert d.stages == ()


class TestDeterminism:
    def test_same_input_same_output(self, pipeline):
        kwargs = dict(
            text="compare Python and Rust",
            intent="knowledge.question",
            intent_confidence=0.80,
            entities=[],
        )
        first = pipeline.run(**kwargs)
        for _ in range(100):
            later = pipeline.run(**kwargs)
            assert later.thinking_profile == first.thinking_profile
            assert later.strategy_type    == first.strategy_type
            assert later.execution_mode   == first.execution_mode
            assert later.decision_trace   == first.decision_trace
            assert later.complexity.level == first.complexity.level
