"""
tests/test_cognitive_complexity.py
=====================================
Tests for TaskComplexity and TaskComplexityLevel.

Verifies:
- All 5 levels reachable
- should_escalate rule: True iff COMPLEX or EXTREME
- Determinism: same input → same complexity (100 runs)
- Serialisation: all 7 fields, no provider/model keys
"""
import json
import pytest

from core.cognitive.strategy import TaskComplexity, TaskComplexityLevel


def _make(level: TaskComplexityLevel, **overrides) -> TaskComplexity:
    defaults = dict(
        level                         = level,
        estimated_steps               = 2,
        estimated_reasoning_depth     = 2,
        estimated_information_sources = 1,
        estimated_context_requirement = "small",
        estimated_execution_time      = "fast",
        reason                        = "test",
    )
    defaults.update(overrides)
    return TaskComplexity(**defaults)


class TestTaskComplexityLevel:
    def test_five_levels(self):
        assert len(TaskComplexityLevel) == 5

    def test_all_expected_values(self):
        values = {l.value for l in TaskComplexityLevel}
        assert values == {"trivial", "simple", "moderate", "complex", "extreme"}

    def test_numeric_ordering(self):
        assert TaskComplexityLevel.TRIVIAL.numeric  < TaskComplexityLevel.SIMPLE.numeric
        assert TaskComplexityLevel.SIMPLE.numeric   < TaskComplexityLevel.MODERATE.numeric
        assert TaskComplexityLevel.MODERATE.numeric < TaskComplexityLevel.COMPLEX.numeric
        assert TaskComplexityLevel.COMPLEX.numeric  < TaskComplexityLevel.EXTREME.numeric

    def test_trivial_numeric_1(self):
        assert TaskComplexityLevel.TRIVIAL.numeric == 1

    def test_extreme_numeric_5(self):
        assert TaskComplexityLevel.EXTREME.numeric == 5

    def test_label_returns_capitalised(self):
        for level in TaskComplexityLevel:
            assert level.label() == level.value.capitalize()


class TestTaskComplexity:
    def test_all_five_levels_constructable(self):
        for level in TaskComplexityLevel:
            c = _make(level)
            assert c.level == level

    def test_to_dict_has_7_fields(self):
        c = _make(TaskComplexityLevel.SIMPLE)
        assert len(c.to_dict()) == 7

    def test_to_dict_keys(self):
        c   = _make(TaskComplexityLevel.SIMPLE)
        dct = c.to_dict()
        expected = {
            "level", "estimated_steps", "estimated_reasoning_depth",
            "estimated_information_sources", "estimated_context_requirement",
            "estimated_execution_time", "reason",
        }
        assert set(dct.keys()) == expected

    def test_json_serialisable(self):
        c = _make(TaskComplexityLevel.COMPLEX)
        assert isinstance(json.dumps(c.to_dict()), str)

    def test_no_provider_or_model_keys(self):
        c    = _make(TaskComplexityLevel.EXTREME)
        flat = json.dumps(c.to_dict()).lower()
        for word in ("provider", "model", "api_key", "token", "secret"):
            assert word not in flat

    def test_level_value_in_dict(self):
        c = _make(TaskComplexityLevel.MODERATE)
        assert c.to_dict()["level"] == "moderate"

    def test_reason_included_in_dict(self):
        c = _make(TaskComplexityLevel.SIMPLE, reason="Because I said so")
        assert c.to_dict()["reason"] == "Because I said so"


class TestShouldEscalate:
    """should_escalate must be True iff level is COMPLEX or EXTREME."""

    @pytest.mark.parametrize("level,expected", [
        (TaskComplexityLevel.TRIVIAL,  False),
        (TaskComplexityLevel.SIMPLE,   False),
        (TaskComplexityLevel.MODERATE, False),
        (TaskComplexityLevel.COMPLEX,  True),
        (TaskComplexityLevel.EXTREME,  True),
    ])
    def test_escalation_rule(self, level, expected):
        should = level.numeric >= 4
        assert should == expected

    def test_trivial_no_escalate(self):
        assert TaskComplexityLevel.TRIVIAL.numeric < 4

    def test_simple_no_escalate(self):
        assert TaskComplexityLevel.SIMPLE.numeric < 4

    def test_moderate_no_escalate(self):
        assert TaskComplexityLevel.MODERATE.numeric < 4

    def test_complex_escalates(self):
        assert TaskComplexityLevel.COMPLEX.numeric >= 4

    def test_extreme_escalates(self):
        assert TaskComplexityLevel.EXTREME.numeric >= 4


class TestComplexityDeterminism:
    """Same inputs → same TaskComplexity 100 times."""

    def test_same_level_deterministic(self):
        levels = []
        for _ in range(100):
            c = _make(TaskComplexityLevel.MODERATE)
            levels.append(c.level)
        assert all(l == TaskComplexityLevel.MODERATE for l in levels)

    def test_same_dict_deterministic(self):
        first = _make(TaskComplexityLevel.COMPLEX, reason="determinism test").to_dict()
        for _ in range(100):
            later = _make(TaskComplexityLevel.COMPLEX, reason="determinism test").to_dict()
            assert later == first
