"""
tests/test_cognitive_serialization.py
========================================
Tests that all cognitive data structures serialize correctly with no secrets.
"""
import json
import pytest

from core.cognitive.strategy import (
    CognitiveDecision, CognitiveStage, ExecutionMode,
    StrategyHints, StrategyType, TaskComplexity, TaskComplexityLevel,
)
from core.cognitive.thinking_profiles import ThinkingProfile


SECRET_WORDS = ["api_key", "token", "secret", "password", "credential", "bearer", "auth"]


def _make_hints() -> StrategyHints:
    return StrategyHints(
        estimated_complexity=0.35, requires_multiple_sources=True,
        requires_long_context=False, requires_reasoning_depth=2,
        requires_sequential_steps=False, expected_latency="moderate",
        offline_preferred=False, cloud_allowed=True,
    )


def _make_complexity() -> TaskComplexity:
    return TaskComplexity(
        level=TaskComplexityLevel.MODERATE,
        estimated_steps=4, estimated_reasoning_depth=3,
        estimated_information_sources=2, estimated_context_requirement="medium",
        estimated_execution_time="moderate", reason="Serialisation test",
    )


def _make_decision(**overrides) -> CognitiveDecision:
    defaults = dict(
        decision_id="abc123def456", analysis_time_ms=1.2,
        thinking_profile=ThinkingProfile.ANALYTICAL,
        strategy_type=StrategyType.RESEARCH,
        execution_mode=ExecutionMode.HYBRID,
        confidence=0.80, reason="Test decision",
        requires_reasoning=True, requires_planner=False, requires_model=True,
        requires_memory=False, requires_tools=False, requires_execution=True,
        requires_vision=False, requires_clarification=False, requires_confirmation=False,
        stages=(), hints=_make_hints(), complexity=_make_complexity(),
        should_escalate=False,
        decision_trace=("Intent: knowledge.question", "Research detected"),
        alternatives_rejected=("direct/balanced (research keyword overrides)",),
        reflection_enabled=False,
        metadata={},
    )
    defaults.update(overrides)
    return CognitiveDecision(**defaults)


class TestCognitiveDecisionSerialization:
    def test_to_dict_is_json_serialisable(self):
        d = _make_decision()
        assert json.dumps(d.to_dict())

    def test_no_secret_words_in_output(self):
        d = _make_decision()
        flat = json.dumps(d.to_dict()).lower()
        for word in SECRET_WORDS:
            assert word not in flat, f"Secret word '{word}' found in output"

    def test_complexity_nested_in_dict(self):
        d   = _make_decision()
        dct = d.to_dict()
        assert "complexity" in dct
        assert isinstance(dct["complexity"], dict)
        assert dct["complexity"]["level"] == "moderate"

    def test_hints_nested_in_dict(self):
        d   = _make_decision()
        dct = d.to_dict()
        assert "hints" in dct
        assert isinstance(dct["hints"], dict)
        assert len(dct["hints"]) == 8

    def test_stages_is_list_in_dict(self):
        stage = CognitiveStage(
            thinking_profile=ThinkingProfile.ANALYTICAL,
            strategy_type=StrategyType.RESEARCH,
            execution_mode=ExecutionMode.RESEARCH,
            reason="Research phase",
        )
        d = _make_decision(stages=(stage,))
        dct = d.to_dict()
        assert isinstance(dct["stages"], list)
        assert len(dct["stages"]) == 1
        assert isinstance(dct["stages"][0], dict)

    def test_decision_trace_is_list_in_dict(self):
        d   = _make_decision()
        dct = d.to_dict()
        assert isinstance(dct["decision_trace"], list)

    def test_alternatives_rejected_is_list(self):
        d   = _make_decision()
        dct = d.to_dict()
        assert isinstance(dct["alternatives_rejected"], list)

    def test_reflection_enabled_in_dict(self):
        d   = _make_decision()
        dct = d.to_dict()
        assert "reflection_enabled" in dct
        assert dct["reflection_enabled"] is False


class TestStrategyHintsSerialization:
    def test_exactly_8_fields(self):
        h = _make_hints()
        assert len(h.to_dict()) == 8

    def test_json_serialisable(self):
        h = _make_hints()
        assert json.dumps(h.to_dict())

    def test_no_secrets(self):
        h    = _make_hints()
        flat = json.dumps(h.to_dict()).lower()
        for word in SECRET_WORDS:
            assert word not in flat


class TestTaskComplexitySerialization:
    def test_exactly_7_fields(self):
        c = _make_complexity()
        assert len(c.to_dict()) == 7

    def test_json_serialisable(self):
        c = _make_complexity()
        assert json.dumps(c.to_dict())

    def test_no_secrets_no_provider(self):
        c    = _make_complexity()
        flat = json.dumps(c.to_dict()).lower()
        for word in SECRET_WORDS + ["provider", "model"]:
            assert word not in flat

    def test_level_is_string_value(self):
        c   = _make_complexity()
        dct = c.to_dict()
        assert isinstance(dct["level"], str)
        assert dct["level"] == "moderate"


class TestCognitiveStageDict:
    def test_stage_to_dict(self):
        s = CognitiveStage(
            thinking_profile = ThinkingProfile.ANALYTICAL,
            strategy_type    = StrategyType.RESEARCH,
            execution_mode   = ExecutionMode.RESEARCH,
            reason           = "Gather data",
        )
        d = s.to_dict()
        assert set(d.keys()) == {"thinking_profile", "strategy_type", "execution_mode", "reason"}
        assert json.dumps(d)
