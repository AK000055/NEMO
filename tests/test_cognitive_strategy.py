"""
tests/test_cognitive_strategy.py
==================================
Tests for core immutable data structures:
CognitiveDecision, StrategyHints, TaskComplexity, ExecutionStrategy alias.
"""
import json
import uuid
import pytest
from dataclasses import FrozenInstanceError

from core.cognitive.strategy import (
    CognitiveDecision,
    CognitiveStage,
    ExecutionMode,
    ExecutionStrategy,
    StrategyHints,
    StrategyType,
    TaskComplexity,
    TaskComplexityLevel,
)
from core.cognitive.thinking_profiles import ThinkingProfile


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _hints() -> StrategyHints:
    return StrategyHints(
        estimated_complexity       = 0.15,
        requires_multiple_sources  = False,
        requires_long_context      = False,
        requires_reasoning_depth   = 1,
        requires_sequential_steps  = False,
        expected_latency           = "fast",
        offline_preferred          = False,
        cloud_allowed              = True,
    )


def _complexity() -> TaskComplexity:
    return TaskComplexity(
        level                         = TaskComplexityLevel.SIMPLE,
        estimated_steps               = 2,
        estimated_reasoning_depth     = 2,
        estimated_information_sources = 1,
        estimated_context_requirement = "small",
        estimated_execution_time      = "fast",
        reason                        = "Simple analytical task",
    )


def _decision(**overrides) -> CognitiveDecision:
    defaults = dict(
        decision_id            = str(uuid.uuid4())[:12],
        analysis_time_ms       = 0.5,
        thinking_profile       = ThinkingProfile.BALANCED,
        strategy_type          = StrategyType.DIRECT,
        execution_mode         = ExecutionMode.DIRECT_RESPONSE,
        confidence             = 0.80,
        reason                 = "Test reason",
        requires_reasoning     = False,
        requires_planner       = False,
        requires_model         = True,
        requires_memory        = False,
        requires_tools         = False,
        requires_execution     = True,
        requires_vision        = False,
        requires_clarification = False,
        requires_confirmation  = False,
        stages                 = (),
        hints                  = _hints(),
        complexity             = _complexity(),
        should_escalate        = False,
        decision_trace         = ("Intent: general.chat", "Base rule applied"),
        alternatives_rejected  = (),
        reflection_enabled     = False,
        metadata               = {},
    )
    defaults.update(overrides)
    return CognitiveDecision(**defaults)


# ── CognitiveDecision tests ───────────────────────────────────────────────────

class TestCognitiveDecision:
    def test_is_frozen(self):
        d = _decision()
        with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
            d.confidence = 0.99  # type: ignore

    def test_to_dict_keys(self):
        d = _decision()
        dct = d.to_dict()
        required = {
            "decision_id", "analysis_time_ms", "thinking_profile",
            "strategy_type", "execution_mode", "confidence", "reason",
            "requires_reasoning", "requires_planner", "requires_model",
            "requires_memory", "requires_tools", "requires_execution",
            "requires_vision", "requires_clarification", "requires_confirmation",
            "stages", "hints", "complexity", "should_escalate",
            "decision_trace", "alternatives_rejected", "reflection_enabled",
        }
        assert required.issubset(dct.keys())

    def test_to_dict_is_json_serialisable(self):
        d   = _decision()
        dct = d.to_dict()
        serialised = json.dumps(dct)
        assert isinstance(serialised, str)

    def test_no_secret_keys_in_dict(self):
        d   = _decision()
        dct = d.to_dict()
        all_keys_flat = json.dumps(dct).lower()
        for word in ("api_key", "token", "secret", "password", "credential"):
            assert word not in all_keys_flat, f"Secret word '{word}' found in to_dict()"

    def test_reflection_enabled_defaults_false(self):
        d = _decision()
        assert d.reflection_enabled is False

    def test_reflection_enabled_in_dict(self):
        d = _decision()
        assert d.to_dict()["reflection_enabled"] is False

    def test_should_escalate_present(self):
        d = _decision(should_escalate=True)
        assert d.should_escalate is True
        assert d.to_dict()["should_escalate"] is True

    def test_should_escalate_defaults_false(self):
        d = _decision()
        assert d.should_escalate is False

    def test_complexity_field_present(self):
        d = _decision()
        assert d.complexity is not None
        assert d.complexity.level == TaskComplexityLevel.SIMPLE

    def test_stages_coerced_to_tuple(self):
        stage = CognitiveStage(
            thinking_profile = ThinkingProfile.ANALYTICAL,
            strategy_type    = StrategyType.RESEARCH,
            execution_mode   = ExecutionMode.RESEARCH,
            reason           = "Gather info",
        )
        d = _decision(stages=[stage])  # list should be coerced to tuple
        assert isinstance(d.stages, tuple)

    def test_decision_trace_coerced_to_tuple(self):
        d = _decision(decision_trace=["step1", "step2"])
        assert isinstance(d.decision_trace, tuple)

    def test_repr_contains_key_info(self):
        d   = _decision()
        rep = repr(d)
        assert "balanced" in rep
        assert "direct" in rep


# ── ExecutionStrategy alias ───────────────────────────────────────────────────

class TestExecutionStrategyAlias:
    def test_alias_is_same_class(self):
        assert ExecutionStrategy is CognitiveDecision

    def test_isinstance_works(self):
        d = _decision()
        assert isinstance(d, ExecutionStrategy)

    def test_can_construct_via_alias(self):
        d = ExecutionStrategy(**{
            "decision_id":            "abc123def456",
            "analysis_time_ms":       0.1,
            "thinking_profile":       ThinkingProfile.FAST,
            "strategy_type":          StrategyType.SYSTEM,
            "execution_mode":         ExecutionMode.SYSTEM_ACTION,
            "confidence":             0.95,
            "reason":                 "Alias test",
            "requires_reasoning":     False,
            "requires_planner":       False,
            "requires_model":         False,
            "requires_memory":        False,
            "requires_tools":         True,
            "requires_execution":     True,
            "requires_vision":        False,
            "requires_clarification": False,
            "requires_confirmation":  False,
            "stages":                 (),
            "hints":                  _hints(),
            "complexity":             _complexity(),
            "should_escalate":        False,
            "decision_trace":         (),
            "alternatives_rejected":  (),
        })
        assert isinstance(d, CognitiveDecision)


# ── StrategyHints ─────────────────────────────────────────────────────────────

class TestStrategyHints:
    def test_all_8_fields_in_dict(self):
        h   = _hints()
        dct = h.to_dict()
        assert len(dct) == 8
        expected_keys = {
            "estimated_complexity", "requires_multiple_sources",
            "requires_long_context", "requires_reasoning_depth",
            "requires_sequential_steps", "expected_latency",
            "offline_preferred", "cloud_allowed",
        }
        assert set(dct.keys()) == expected_keys

    def test_json_serialisable(self):
        h   = _hints()
        out = json.dumps(h.to_dict())
        assert isinstance(out, str)

    def test_is_frozen(self):
        h = _hints()
        with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
            h.cloud_allowed = False  # type: ignore


# ── TaskComplexity ────────────────────────────────────────────────────────────

class TestTaskComplexity:
    def test_to_dict_7_fields(self):
        c   = _complexity()
        dct = c.to_dict()
        assert len(dct) == 7

    def test_json_serialisable(self):
        c   = _complexity()
        out = json.dumps(c.to_dict())
        assert isinstance(out, str)

    def test_no_provider_or_model_keys(self):
        c    = _complexity()
        text = json.dumps(c.to_dict()).lower()
        for word in ("provider", "model", "api_key", "token"):
            assert word not in text

    def test_is_frozen(self):
        c = _complexity()
        with pytest.raises((FrozenInstanceError, AttributeError, TypeError)):
            c.level = TaskComplexityLevel.EXTREME  # type: ignore

    def test_repr(self):
        c = _complexity()
        assert "simple" in repr(c)
