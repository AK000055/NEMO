"""
tests/test_cognitive_analysis.py
===================================
Tests for StrategyAnalyzer — deterministic rule-based analysis.

Verifies:
- All intent patterns produce correct StrategyType
- Research keyword upgrades DIRECT → RESEARCH
- decision_trace determinism (100 runs)
- StrategyHints populated for every StrategyType
- HYBRID stages built correctly
"""
import pytest

from core.cognitive.analysis import StrategyAnalyzer
from core.cognitive.strategy import StrategyType, ExecutionMode, TaskComplexityLevel
from core.cognitive.thinking_profiles import ThinkingProfile


@pytest.fixture(scope="module")
def analyzer():
    return StrategyAnalyzer()


class TestIntentMapping:
    @pytest.mark.parametrize("intent,expected_type", [
        ("browser.open",         StrategyType.SYSTEM),
        ("browser.search",       StrategyType.SYSTEM),
        ("desktop.open",         StrategyType.SYSTEM),
        ("desktop.close",        StrategyType.SYSTEM),
        ("system.control",       StrategyType.SYSTEM),
        ("vision.describe",      StrategyType.VISION),
        ("vision.click",         StrategyType.VISION),
        ("memory.query",         StrategyType.MEMORY),
        ("context.query",        StrategyType.MEMORY),
        ("coding",               StrategyType.DIRECT),
        ("knowledge.question",   StrategyType.DIRECT),
        ("general.chat",         StrategyType.DIRECT),
        ("general.greeting",     StrategyType.DIRECT),
        ("automation.workflow",  StrategyType.PLANNING),
    ])
    def test_intent_strategy_type(self, analyzer, intent, expected_type):
        ar = analyzer.analyze(intent=intent, text="dummy text", intent_confidence=0.9, entities=[])
        assert ar.strategy_type == expected_type, (
            f"Intent '{intent}': expected {expected_type.value}, got {ar.strategy_type.value}"
        )


class TestThinkingProfileMapping:
    @pytest.mark.parametrize("intent,expected_profile", [
        ("browser.open",       ThinkingProfile.FAST),
        ("system.control",     ThinkingProfile.FAST),
        ("vision.describe",    ThinkingProfile.FAST),
        ("coding",             ThinkingProfile.CODING),
        ("knowledge.question", ThinkingProfile.ANALYTICAL),
        ("memory.query",       ThinkingProfile.BALANCED),
        ("general.chat",       ThinkingProfile.FAST),
    ])
    def test_intent_profile(self, analyzer, intent, expected_profile):
        ar = analyzer.analyze(intent=intent, text="dummy", intent_confidence=0.9, entities=[])
        assert ar.thinking_profile == expected_profile, (
            f"Intent '{intent}': expected {expected_profile.value}, got {ar.thinking_profile.value}"
        )


class TestResearchKeywordOverride:
    """Research keywords should upgrade DIRECT → RESEARCH."""

    def test_compare_keyword_upgrades_to_research(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare NVIDIA and Gemini APIs",
            intent_confidence=0.80,
            entities=["NVIDIA", "Gemini"],
        )
        assert ar.strategy_type == StrategyType.RESEARCH

    def test_versus_keyword_upgrades(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="Python versus JavaScript for backend",
            intent_confidence=0.80,
            entities=[],
        )
        assert ar.strategy_type == StrategyType.RESEARCH

    def test_research_mode_becomes_hybrid(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare Python and Rust performance",
            intent_confidence=0.80,
            entities=[],
        )
        assert ar.execution_mode == ExecutionMode.HYBRID

    def test_system_intent_not_upgraded_by_research_kw(self, analyzer):
        """System intents should NOT be upgraded even if research keywords present."""
        ar = analyzer.analyze(
            intent="browser.open",
            text="compare",  # research keyword present
            intent_confidence=0.90,
            entities=[],
        )
        assert ar.strategy_type == StrategyType.SYSTEM


class TestHybridStages:
    def test_research_stages_built(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare Python and Rust",
            intent_confidence=0.80,
            entities=[],
        )
        assert len(ar.stages) >= 2

    def test_stages_are_cognitive_stages(self, analyzer):
        from core.cognitive.strategy import CognitiveStage
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare X and Y",
            intent_confidence=0.80,
            entities=["X", "Y"],
        )
        for stage in ar.stages:
            assert isinstance(stage, CognitiveStage)

    def test_non_research_has_no_stages(self, analyzer):
        ar = analyzer.analyze(
            intent="general.chat",
            text="hello there",
            intent_confidence=0.95,
            entities=[],
        )
        assert ar.stages == ()


class TestStrategyHints:
    def test_hints_present_for_every_strategy(self, analyzer):
        from core.cognitive.strategy import StrategyHints
        for intent in ["browser.open", "knowledge.question", "memory.query",
                       "vision.describe", "automation.workflow"]:
            ar = analyzer.analyze(intent=intent, text="test", intent_confidence=0.9, entities=[])
            assert isinstance(ar.hints, StrategyHints)

    def test_system_offline_preferred(self, analyzer):
        ar = analyzer.analyze(intent="desktop.open", text="open chrome", intent_confidence=0.95, entities=[])
        assert ar.hints.offline_preferred is True

    def test_research_multiple_sources(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare X and Y",
            intent_confidence=0.80,
            entities=[],
        )
        assert ar.hints.requires_multiple_sources is True


class TestDecisionTrace:
    def test_trace_is_tuple_of_strings(self, analyzer):
        ar = analyzer.analyze(intent="general.chat", text="hello", intent_confidence=0.9, entities=[])
        assert isinstance(ar.decision_trace, tuple)
        for entry in ar.decision_trace:
            assert isinstance(entry, str)

    def test_trace_max_10_entries(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare A vs B step by step from scratch",
            intent_confidence=0.80,
            entities=["A", "B"],
        )
        assert len(ar.decision_trace) <= 10

    def test_trace_deterministic_100_runs(self, analyzer):
        traces = []
        for _ in range(100):
            ar = analyzer.analyze(
                intent="knowledge.question",
                text="compare Python and Rust performance",
                intent_confidence=0.80,
                entities=[],
            )
            traces.append(ar.decision_trace)
        assert all(t == traces[0] for t in traces), "Trace is not deterministic!"

    def test_trace_contains_intent(self, analyzer):
        ar = analyzer.analyze(intent="coding", text="write a function", intent_confidence=0.9, entities=[])
        combined = " ".join(ar.decision_trace)
        assert "coding" in combined.lower()


class TestComplexityAssessment:
    def test_system_is_trivial(self, analyzer):
        ar = analyzer.analyze(intent="desktop.open", text="open chrome", intent_confidence=0.95, entities=[])
        assert ar.complexity.level == TaskComplexityLevel.TRIVIAL

    def test_research_is_moderate(self, analyzer):
        ar = analyzer.analyze(
            intent="knowledge.question",
            text="compare A and B",
            intent_confidence=0.80,
            entities=[],
        )
        assert ar.complexity.level == TaskComplexityLevel.MODERATE

    def test_extreme_scope_keyword(self, analyzer):
        ar = analyzer.analyze(
            intent="automation.workflow",
            text="build a full system from scratch",
            intent_confidence=0.80,
            entities=[],
        )
        assert ar.complexity.level == TaskComplexityLevel.EXTREME

    def test_simple_chat(self, analyzer):
        ar = analyzer.analyze(intent="general.chat", text="hello", intent_confidence=0.95, entities=[])
        assert ar.complexity.level == TaskComplexityLevel.SIMPLE


class TestRequirementFlags:
    def test_vision_requires_vision(self, analyzer):
        ar = analyzer.analyze(intent="vision.describe", text="describe screen", intent_confidence=0.9, entities=[])
        assert ar.requires_vision is True

    def test_planning_requires_planner(self, analyzer):
        ar = analyzer.analyze(intent="automation.workflow", text="automate this", intent_confidence=0.9, entities=[])
        assert ar.requires_planner is True

    def test_memory_requires_memory(self, analyzer):
        ar = analyzer.analyze(intent="memory.query", text="what did I do yesterday", intent_confidence=0.9, entities=[])
        assert ar.requires_memory is True

    def test_system_not_requires_model(self, analyzer):
        ar = analyzer.analyze(intent="desktop.open", text="open chrome", intent_confidence=0.95, entities=[])
        assert ar.requires_model is False
