"""
tests/test_cognitive_engine.py
================================
Tests for CognitiveStrategyEngine — the main public entry point.

Verifies:
- analyze() never raises
- analyze() returns a CognitiveDecision always
- explain() output contains required sections
- metrics increment after each call
- disabled engine returns fallback
- config-driven threshold override
"""
import pytest
from unittest.mock import MagicMock

from core.cognitive.engine import CognitiveStrategyEngine, CognitiveMetrics
from core.cognitive.strategy import CognitiveDecision


def _mock_intent(intent="general.chat", confidence=0.85, entities=None):
    ir = MagicMock()
    ir.intent       = intent
    ir.confidence   = confidence
    ir.entities     = entities or []
    ir.method       = "rule"
    return ir


@pytest.fixture
def cse():
    return CognitiveStrategyEngine()


@pytest.fixture
def cse_custom():
    return CognitiveStrategyEngine(config={
        "enabled": True,
        "clarification_threshold": 0.50,
        "default_profile": "balanced",
        "confidence_weights": {
            "intent_confidence": 0.60,
            "text_length": 0.10,
            "ambiguity": 0.20,
            "profile_match": 0.10,
        },
    })


class TestAnalyze:
    def test_returns_cognitive_decision(self, cse):
        ir = _mock_intent()
        result = cse.analyze("open chrome", ir)
        assert isinstance(result, CognitiveDecision)

    def test_never_raises_on_pronoun(self, cse):
        ir = _mock_intent("unknown", 0.10)
        result = cse.analyze("it", ir)
        assert isinstance(result, CognitiveDecision)

    def test_never_raises_on_empty_text(self, cse):
        ir = _mock_intent("general.chat", 0.50)
        result = cse.analyze("", ir)
        assert isinstance(result, CognitiveDecision)

    def test_never_raises_on_extreme_input(self, cse):
        ir = _mock_intent("automation.workflow", 0.70)
        result = cse.analyze("design an autonomous AI operating layer from scratch" * 10, ir)
        assert isinstance(result, CognitiveDecision)

    def test_decision_id_is_12_chars(self, cse):
        ir = _mock_intent()
        result = cse.analyze("open chrome", ir)
        assert len(result.decision_id) == 12

    def test_confidence_in_range(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        result = cse.analyze("open chrome", ir)
        assert 0.0 <= result.confidence <= 1.0

    def test_reflection_always_false(self, cse):
        ir = _mock_intent()
        result = cse.analyze("open chrome", ir)
        assert result.reflection_enabled is False

    def test_should_escalate_complex(self, cse):
        ir = _mock_intent("automation.workflow", 0.70)
        result = cse.analyze("build a full system from scratch", ir)
        assert result.should_escalate is True

    def test_should_escalate_trivial(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        result = cse.analyze("open chrome", ir)
        assert result.should_escalate is False

    def test_disabled_engine_returns_fallback(self):
        cse_off = CognitiveStrategyEngine(config={"enabled": False})
        ir = _mock_intent()
        result = cse_off.analyze("open chrome", ir)
        assert isinstance(result, CognitiveDecision)
        assert result.confidence < 0.5  # fallback has low confidence


class TestExplain:
    def test_explain_returns_string(self, cse):
        ir = _mock_intent("knowledge.question", 0.85)
        out = cse.explain("explain recursion", ir)
        assert isinstance(out, str)

    def test_explain_contains_thinking_profile(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        out = cse.explain("open chrome", ir)
        assert "Thinking Profile" in out

    def test_explain_contains_strategy_type(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        out = cse.explain("open chrome", ir)
        assert "Strategy" in out

    def test_explain_contains_confidence(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        out = cse.explain("open chrome", ir)
        assert "Confidence" in out

    def test_explain_contains_trace(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        out = cse.explain("open chrome", ir)
        assert "Trace" in out

    def test_explain_contains_complexity(self, cse):
        ir = _mock_intent("browser.open", 0.95)
        out = cse.explain("open chrome", ir)
        assert "Complexity" in out

    def test_explain_escalation_shown(self, cse):
        ir = _mock_intent("automation.workflow", 0.70)
        out = cse.explain("build a full system from scratch", ir)
        assert "Escalate" in out


class TestMetrics:
    def test_metrics_start_zero(self):
        cse_fresh = CognitiveStrategyEngine()
        m = cse_fresh.metrics
        assert m.strategy_requests == 0
        assert m.avg_confidence == 0.0

    def test_metrics_increment_after_analyze(self, cse):
        cse_fresh = CognitiveStrategyEngine()
        ir = _mock_intent()
        before = cse_fresh.metrics.strategy_requests
        cse_fresh.analyze("test", ir)
        assert cse_fresh.metrics.strategy_requests == before + 1

    def test_metrics_track_profile(self):
        cse_fresh = CognitiveStrategyEngine()
        ir = _mock_intent("browser.open", 0.95)
        cse_fresh.analyze("open chrome", ir)
        assert "fast" in cse_fresh.metrics.thinking_profile_usage

    def test_metrics_track_escalation(self):
        cse_fresh = CognitiveStrategyEngine()
        ir = _mock_intent("automation.workflow", 0.70)
        cse_fresh.analyze("build everything from scratch", ir)
        assert cse_fresh.metrics.escalation_count >= 1

    def test_reset_metrics(self):
        cse_fresh = CognitiveStrategyEngine()
        ir = _mock_intent()
        cse_fresh.analyze("test", ir)
        assert cse_fresh.metrics.strategy_requests > 0
        cse_fresh.reset_metrics()
        assert cse_fresh.metrics.strategy_requests == 0

    def test_get_metrics_dict(self):
        cse_fresh = CognitiveStrategyEngine()
        d = cse_fresh.get_metrics_dict()
        assert "strategy_requests" in d
        assert "avg_confidence" in d

    def test_avg_confidence_updates(self):
        cse_fresh = CognitiveStrategyEngine()
        ir = _mock_intent("browser.open", 0.95)
        cse_fresh.analyze("open chrome", ir)
        assert cse_fresh.metrics.avg_confidence > 0


class TestConfigInit:
    def test_invalid_profile_falls_back(self):
        cse_bad = CognitiveStrategyEngine(config={"default_profile": "nonexistent"})
        from core.cognitive.thinking_profiles import ThinkingProfile
        assert cse_bad._default_profile == ThinkingProfile.BALANCED

    def test_missing_config_works(self):
        cse_none = CognitiveStrategyEngine(config=None)
        assert cse_none.enabled is True

    def test_custom_threshold_applied(self, cse_custom):
        assert cse_custom._clr_threshold == 0.50
