"""
tests/test_reflection_defaults.py
===================================
Tests for core/reflection/defaults.py:
  RecommendedAction, SCORE_WEIGHTS, SCORE_THRESHOLDS, DEFAULT_CONFIG, STOP_WORDS
"""
import pytest
from core.reflection.defaults import (
    RecommendedAction, SCORE_WEIGHTS, SCORE_THRESHOLDS,
    DEFAULT_CONFIG, STOP_WORDS, REFLECTION_VERSION,
)


class TestRecommendedAction:

    def test_all_values_are_strings(self):
        for a in RecommendedAction:
            assert isinstance(a.value, str)

    def test_exactly_five_actions(self):
        assert len(list(RecommendedAction)) == 5

    def test_finalize_is_terminal(self):
        assert RecommendedAction.FINALIZE.is_terminal

    def test_fail_is_terminal(self):
        assert RecommendedAction.FAIL.is_terminal

    def test_revise_is_not_terminal(self):
        assert not RecommendedAction.REVISE.is_terminal

    def test_request_clarification_not_terminal(self):
        assert not RecommendedAction.REQUEST_CLARIFICATION.is_terminal

    def test_escalate_not_terminal(self):
        assert not RecommendedAction.ESCALATE.is_terminal

    def test_severity_order(self):
        assert RecommendedAction.FINALIZE.severity < RecommendedAction.REVISE.severity
        assert RecommendedAction.REVISE.severity < RecommendedAction.REQUEST_CLARIFICATION.severity
        assert RecommendedAction.REQUEST_CLARIFICATION.severity < RecommendedAction.ESCALATE.severity
        assert RecommendedAction.ESCALATE.severity < RecommendedAction.FAIL.severity

    def test_label_no_underscores(self):
        for a in RecommendedAction:
            assert "_" not in a.label()

    def test_finalize_value(self):
        assert RecommendedAction.FINALIZE.value == "finalize"

    def test_fail_value(self):
        assert RecommendedAction.FAIL.value == "fail"


class TestScoreWeights:

    def test_weights_sum_to_one(self):
        total = sum(SCORE_WEIGHTS.values())
        assert abs(total - 1.0) < 1e-9

    def test_all_weights_positive(self):
        for k, v in SCORE_WEIGHTS.items():
            assert v > 0, f"Weight for {k} must be positive"

    def test_goal_satisfaction_is_largest(self):
        assert SCORE_WEIGHTS["goal_satisfaction"] >= max(
            v for k, v in SCORE_WEIGHTS.items() if k != "goal_satisfaction"
        )


class TestScoreThresholds:

    def test_all_thresholds_in_unit_interval(self):
        for k, v in SCORE_THRESHOLDS.items():
            assert 0.0 <= v <= 1.0, f"Threshold {k}={v} out of [0,1]"

    def test_minimum_quality_present(self):
        assert "minimum_quality" in SCORE_THRESHOLDS

    def test_minimum_confidence_present(self):
        assert "minimum_confidence" in SCORE_THRESHOLDS


class TestDefaultConfig:

    def test_enabled_is_true_by_default(self):
        assert DEFAULT_CONFIG["enabled"] is True

    def test_require_citations_is_false_by_default(self):
        assert DEFAULT_CONFIG["require_citations"] is False

    def test_strict_mode_is_false_by_default(self):
        assert DEFAULT_CONFIG["strict_mode"] is False

    def test_minimum_quality_matches_threshold(self):
        assert DEFAULT_CONFIG["minimum_quality"] == SCORE_THRESHOLDS["minimum_quality"]

    def test_minimum_confidence_matches_threshold(self):
        assert DEFAULT_CONFIG["minimum_confidence"] == SCORE_THRESHOLDS["minimum_confidence"]


class TestStopWords:

    def test_is_frozenset(self):
        assert isinstance(STOP_WORDS, frozenset)

    def test_common_words_excluded(self):
        for w in ["the", "a", "an", "is", "are", "and", "or"]:
            assert w in STOP_WORDS

    def test_meaningful_words_not_excluded(self):
        for w in ["knowledge", "reflection", "quality", "engine", "orbit"]:
            assert w not in STOP_WORDS


class TestVersion:

    def test_version_is_string(self):
        assert isinstance(REFLECTION_VERSION, str)

    def test_version_not_empty(self):
        assert REFLECTION_VERSION
