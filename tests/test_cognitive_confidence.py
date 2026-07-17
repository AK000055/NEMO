"""
tests/test_cognitive_confidence.py
=====================================
Tests for ConfidenceEngine — deterministic, weighted scoring.
"""
import pytest
from core.cognitive.confidence import ConfidenceEngine, ConfidenceResult
from core.cognitive.strategy import ExecutionMode, StrategyType
from core.cognitive.thinking_profiles import ThinkingProfile


@pytest.fixture
def engine():
    return ConfidenceEngine()


class TestConfidenceScore:
    def test_score_in_range(self, engine):
        cr = engine.compute(
            text="open chrome", intent="browser.open",
            intent_confidence=0.95,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.SYSTEM,
            execution_mode=ExecutionMode.SYSTEM_ACTION,
        )
        assert 0.0 <= cr.score <= 1.0

    def test_high_intent_conf_yields_high_score(self, engine):
        cr = engine.compute(
            text="open chrome", intent="browser.open",
            intent_confidence=0.95,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.SYSTEM,
            execution_mode=ExecutionMode.SYSTEM_ACTION,
        )
        assert cr.score >= 0.75

    def test_low_intent_conf_yields_low_score(self, engine):
        cr = engine.compute(
            text="it", intent="unknown",
            intent_confidence=0.20,
            profile=ThinkingProfile.BALANCED, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        assert cr.score < 0.50

    def test_pronoun_only_input_scores_low(self, engine):
        cr = engine.compute(
            text="it", intent="unknown",
            intent_confidence=0.30,
            profile=ThinkingProfile.BALANCED, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        assert cr.score < 0.40

    def test_coding_intent_coding_profile_bonus(self, engine):
        cr_match = engine.compute(
            text="write a function", intent="coding",
            intent_confidence=0.80,
            profile=ThinkingProfile.CODING, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        cr_no_match = engine.compute(
            text="write a function", intent="coding",
            intent_confidence=0.80,
            profile=ThinkingProfile.BALANCED, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        assert cr_match.score > cr_no_match.score

    def test_hybrid_mode_penalty(self, engine):
        cr_direct = engine.compute(
            text="compare X and Y", intent="knowledge.question",
            intent_confidence=0.80,
            profile=ThinkingProfile.ANALYTICAL, strategy_type=StrategyType.RESEARCH,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        cr_hybrid = engine.compute(
            text="compare X and Y", intent="knowledge.question",
            intent_confidence=0.80,
            profile=ThinkingProfile.ANALYTICAL, strategy_type=StrategyType.RESEARCH,
            execution_mode=ExecutionMode.HYBRID,
        )
        assert cr_hybrid.score <= cr_direct.score


class TestConfidenceResult:
    def test_returns_confidence_result(self, engine):
        cr = engine.compute(
            text="hello", intent="general.greeting",
            intent_confidence=0.90,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        assert isinstance(cr, ConfidenceResult)

    def test_factors_non_empty(self, engine):
        cr = engine.compute(
            text="hello", intent="general.greeting",
            intent_confidence=0.90,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        assert len(cr.factors) > 0

    def test_reason_is_string(self, engine):
        cr = engine.compute(
            text="hello", intent="general.chat",
            intent_confidence=0.90,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
        )
        assert isinstance(cr.reason, str) and len(cr.reason) > 5


class TestCustomWeights:
    def test_custom_weights_applied(self):
        e1 = ConfidenceEngine(weights={"intent_confidence": 0.90})
        e2 = ConfidenceEngine(weights={"intent_confidence": 0.10})
        cr1 = e1.compute(
            text="open chrome", intent="browser.open", intent_confidence=0.95,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.SYSTEM,
            execution_mode=ExecutionMode.SYSTEM_ACTION,
        )
        cr2 = e2.compute(
            text="open chrome", intent="browser.open", intent_confidence=0.95,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.SYSTEM,
            execution_mode=ExecutionMode.SYSTEM_ACTION,
        )
        # Higher intent_confidence weight → higher score when intent_confidence is high
        assert cr1.score >= cr2.score

    def test_per_call_weights_override(self):
        engine = ConfidenceEngine()
        cr1 = engine.compute(
            text="test", intent="general.chat", intent_confidence=0.80,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
            weights={"intent_confidence": 0.95},
        )
        cr2 = engine.compute(
            text="test", intent="general.chat", intent_confidence=0.80,
            profile=ThinkingProfile.FAST, strategy_type=StrategyType.DIRECT,
            execution_mode=ExecutionMode.DIRECT_RESPONSE,
            weights={"intent_confidence": 0.05},
        )
        assert cr1.score != cr2.score
