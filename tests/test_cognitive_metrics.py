"""
tests/test_cognitive_metrics.py
=================================
Tests for CognitiveMetrics tracking, rolling averages, and reset.
"""
import pytest
from unittest.mock import MagicMock

from core.cognitive.engine import CognitiveMetrics
from core.cognitive.strategy import (
    CognitiveDecision, CognitiveStage, ExecutionMode,
    StrategyHints, StrategyType, TaskComplexity, TaskComplexityLevel,
)
from core.cognitive.thinking_profiles import ThinkingProfile


def _mock_decision(
    profile=ThinkingProfile.BALANCED,
    mode=ExecutionMode.DIRECT_RESPONSE,
    stype=StrategyType.DIRECT,
    confidence=0.80,
    clarification=False,
    planner=False,
    vision=False,
    escalate=False,
) -> CognitiveDecision:
    hints = StrategyHints(
        estimated_complexity=0.15, requires_multiple_sources=False,
        requires_long_context=False, requires_reasoning_depth=1,
        requires_sequential_steps=False, expected_latency="fast",
        offline_preferred=False, cloud_allowed=True,
    )
    complexity = TaskComplexity(
        level=TaskComplexityLevel.TRIVIAL if not escalate else TaskComplexityLevel.COMPLEX,
        estimated_steps=1, estimated_reasoning_depth=1,
        estimated_information_sources=1, estimated_context_requirement="small",
        estimated_execution_time="instant", reason="test",
    )
    return CognitiveDecision(
        decision_id="test_id_____",
        analysis_time_ms=1.5,
        thinking_profile=profile,
        strategy_type=stype,
        execution_mode=mode,
        confidence=confidence,
        reason="test",
        requires_reasoning=False,
        requires_planner=planner,
        requires_model=True,
        requires_memory=False,
        requires_tools=False,
        requires_execution=True,
        requires_vision=vision,
        requires_clarification=clarification,
        requires_confirmation=False,
        stages=(),
        hints=hints,
        complexity=complexity,
        should_escalate=escalate,
        decision_trace=(),
        alternatives_rejected=(),
    )


class TestMetricsRecording:
    def test_initial_state_zero(self):
        m = CognitiveMetrics()
        assert m.strategy_requests == 0
        assert m.avg_confidence == 0.0
        assert m.avg_latency_ms == 0.0

    def test_record_increments_requests(self):
        m = CognitiveMetrics()
        d = _mock_decision()
        m.record(d)
        assert m.strategy_requests == 1

    def test_record_tracks_profile(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(profile=ThinkingProfile.FAST))
        assert m.thinking_profile_usage.get("fast", 0) == 1

    def test_record_tracks_strategy_type(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(stype=StrategyType.RESEARCH))
        assert m.strategy_type_usage.get("research", 0) == 1

    def test_record_tracks_mode(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(mode=ExecutionMode.HYBRID))
        assert m.strategy_distribution.get("hybrid", 0) == 1

    def test_clarification_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(clarification=True))
        assert m.clarification_requests == 1

    def test_escalation_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(escalate=True))
        assert m.escalation_count == 1

    def test_planning_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(planner=True))
        assert m.planning_requests == 1

    def test_vision_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(vision=True))
        assert m.vision_requests == 1

    def test_research_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(stype=StrategyType.RESEARCH))
        assert m.research_requests == 1

    def test_system_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(stype=StrategyType.SYSTEM))
        assert m.system_requests == 1

    def test_hybrid_counter(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(mode=ExecutionMode.HYBRID))
        assert m.hybrid_strategy_count == 1


class TestRollingAverages:
    def test_avg_confidence_single(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(confidence=0.80))
        assert abs(m.avg_confidence - 0.80) < 0.001

    def test_avg_confidence_multiple(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(confidence=0.60))
        m.record(_mock_decision(confidence=0.80))
        expected = (0.60 + 0.80) / 2
        assert abs(m.avg_confidence - expected) < 0.01

    def test_avg_latency_updates(self):
        m = CognitiveMetrics()
        d = _mock_decision()
        m.record(d)
        assert m.avg_latency_ms > 0


class TestMetricsReset:
    def test_reset_zeros_all(self):
        m = CognitiveMetrics()
        m.record(_mock_decision(confidence=0.90, clarification=True, escalate=True))
        m.reset()
        assert m.strategy_requests == 0
        assert m.clarification_requests == 0
        assert m.escalation_count == 0
        assert m.avg_confidence == 0.0

    def test_to_dict_after_reset(self):
        m = CognitiveMetrics()
        m.record(_mock_decision())
        m.reset()
        d = m.to_dict()
        assert d["strategy_requests"] == 0

    def test_to_dict_keys(self):
        m = CognitiveMetrics()
        d = m.to_dict()
        required = {
            "strategy_requests", "avg_confidence", "avg_latency_ms",
            "strategy_distribution", "thinking_profile_usage",
            "strategy_type_usage", "clarification_requests",
            "hybrid_strategy_count", "planning_requests",
            "research_requests", "system_requests",
            "vision_requests", "escalation_count",
        }
        assert required.issubset(d.keys())
