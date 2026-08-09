"""
tests/test_reflection_quality.py
==================================
Tests for QualityScorer:
  weight normalization, dimension combination, boundary values, custom weights.
"""
import pytest
from core.reflection.quality import QualityScorer


@pytest.fixture
def scorer():
    return QualityScorer()


class TestWeightNormalization:

    def test_default_weights_sum_to_one(self, scorer):
        w = scorer.weights()
        total = sum(w.values())
        assert abs(total - 1.0) < 1e-9

    def test_custom_weights_normalized(self):
        s = QualityScorer({"goal_satisfaction": 2.0, "completeness": 2.0,
                           "consistency": 1.0, "citation": 1.0, "clarity": 1.0})
        w = s.weights()
        total = sum(w.values())
        assert abs(total - 1.0) < 1e-9

    def test_all_weights_positive(self, scorer):
        for k, v in scorer.weights().items():
            assert v > 0


class TestDimensionCombination:

    def test_all_ones_returns_one(self, scorer):
        scores = {
            "goal_satisfaction": 1.0,
            "completeness":      1.0,
            "consistency":       1.0,
            "citation":          1.0,
            "clarity":           1.0,
        }
        result = scorer.compute(scores)
        assert abs(result - 1.0) < 1e-9

    def test_all_zeros_returns_zero(self, scorer):
        scores = {
            "goal_satisfaction": 0.0,
            "completeness":      0.0,
            "consistency":       0.0,
            "citation":          0.0,
            "clarity":           0.0,
        }
        result = scorer.compute(scores)
        assert result == 0.0

    def test_mixed_scores_between_zero_and_one(self, scorer):
        scores = {
            "goal_satisfaction": 0.8,
            "completeness":      0.6,
            "consistency":       0.9,
            "citation":          0.4,
            "clarity":           0.7,
        }
        result = scorer.compute(scores)
        assert 0.0 < result < 1.0

    def test_missing_dimension_defaults_to_neutral(self, scorer):
        scores = {"goal_satisfaction": 1.0}   # others default to 0.5
        result = scorer.compute(scores)
        # Result should be between 0.5 and 1.0
        assert 0.5 <= result <= 1.0

    def test_empty_dict_returns_neutral(self, scorer):
        result = scorer.compute({})
        assert abs(result - 0.5) < 1e-6   # All defaults to 0.5


class TestBoundaryValues:

    @pytest.mark.parametrize("val", [0.0, 0.25, 0.5, 0.75, 1.0])
    def test_uniform_score_returns_same(self, scorer, val):
        scores = {dim: val for dim in scorer.weights()}
        result = scorer.compute(scores)
        assert abs(result - val) < 1e-6

    def test_out_of_range_clamped(self, scorer):
        scores = {
            "goal_satisfaction": 2.0,   # Over 1.0
            "completeness":     -0.5,   # Under 0.0
            "consistency":       0.5,
            "citation":          0.5,
            "clarity":           0.5,
        }
        result = scorer.compute(scores)
        assert 0.0 <= result <= 1.0


class TestCustomWeights:

    def test_goal_weight_dominates(self):
        """When goal has 90% weight, goal score should dominate result."""
        s = QualityScorer({"goal_satisfaction": 9.0, "completeness": 0.25,
                           "consistency": 0.25, "citation": 0.25, "clarity": 0.25})
        scores_high_goal = {
            "goal_satisfaction": 1.0,
            "completeness":      0.0,
            "consistency":       0.0,
            "citation":          0.0,
            "clarity":           0.0,
        }
        scores_low_goal = {
            "goal_satisfaction": 0.0,
            "completeness":      1.0,
            "consistency":       1.0,
            "citation":          1.0,
            "clarity":           1.0,
        }
        assert s.compute(scores_high_goal) > s.compute(scores_low_goal)


class TestNeverRaises:

    def test_never_raises_on_empty(self, scorer):
        try:
            result = scorer.compute({})
            assert 0.0 <= result <= 1.0
        except Exception as e:
            pytest.fail(f"compute() raised: {e}")

    def test_never_raises_on_bad_types(self, scorer):
        try:
            result = scorer.compute({"goal_satisfaction": "bad", "completeness": None})
            assert 0.0 <= result <= 1.0
        except Exception as e:
            pytest.fail(f"compute() raised on bad types: {e}")
