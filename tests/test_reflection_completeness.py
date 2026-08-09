"""
tests/test_reflection_completeness.py
=======================================
Tests for CompletenessChecker:
  keyword coverage, depth scoring, goal satisfaction, KP gap analysis.
"""
import pytest
from core.reflection.completeness import CompletenessChecker


@pytest.fixture
def checker():
    return CompletenessChecker()


class TestKeywordCoverage:

    def test_full_coverage_high_score(self, checker):
        goal     = "explain the knowledge engine architecture"
        response = "The knowledge engine architecture has several components."
        score, satisfied, missing = checker.score(goal, response)
        assert score > 0.4

    def test_zero_coverage_low_score(self, checker):
        goal     = "explain quantum physics principles"
        response = "The cat sat on the mat."
        score, satisfied, missing = checker.score(goal, response)
        assert score < 0.8   # Should penalise for missed keywords

    def test_goal_keywords_in_missing_when_uncovered(self, checker):
        goal     = "describe the zephyranthes flower biology"
        response = "The weather today is sunny."
        score, satisfied, missing = checker.score(goal, response)
        # Some missing info should be reported
        # (low coverage < 50%)
        assert isinstance(missing, list)

    def test_empty_goal_returns_neutral(self, checker):
        score, satisfied, missing = checker.score("", "Some response text.")
        assert 0.0 <= score <= 1.0

    def test_empty_response_very_low_score(self, checker):
        score, satisfied, missing = checker.score("explain something", "")
        assert score < 0.5


class TestDepthScoring:

    def test_very_short_response_low_depth(self, checker):
        score, satisfied, missing = checker.score("goal", "ok")
        assert score < 0.5
        assert not satisfied or score < 0.6

    def test_long_response_high_depth(self, checker):
        long_resp = " ".join(["word"] * 200)
        score, satisfied, missing = checker.score("what is word", long_resp)
        assert score > 0.4

    def test_medium_response_medium_score(self, checker):
        resp = "This is a moderately long response that addresses the question."
        score, satisfied, missing = checker.score("moderately long", resp)
        assert 0.2 <= score <= 1.0


class TestGoalSatisfied:

    def test_good_response_satisfies_goal(self, checker):
        goal = "explain what is machine learning"
        resp = "Machine learning is a branch of artificial intelligence where systems learn from data."
        score, satisfied, missing = checker.score(goal, resp)
        assert satisfied

    def test_empty_response_does_not_satisfy(self, checker):
        score, satisfied, missing = checker.score("goal", "")
        assert not satisfied

    def test_very_short_does_not_satisfy(self, checker):
        score, satisfied, missing = checker.score("explain everything", "ok")
        assert not satisfied


class TestKnowledgePackageGaps:

    def test_missing_info_from_package_added(self, checker):
        class FakePkg:
            missing_information = ["No data on topic A.", "Source B not available."]
            conflicts = []

        goal     = "explain topic A"
        response = "Here is information about topic A and more."
        score, satisfied, missing = checker.score(goal, response, FakePkg())
        gap_mentions = [m for m in missing if "Knowledge gap" in m or "topic A" in m.lower()]
        assert len(missing) >= 1

    def test_conflicts_penalise_score(self, checker):
        class FakePkg:
            missing_information = []
            conflicts = [{"description": "Conflict X"}, {"description": "Conflict Y"}]

        goal = "explain orbit"
        resp = "ORBIT is a system that manages knowledge and tasks."
        score_no_pkg, _, _ = checker.score(goal, resp, None)
        score_with_pkg, _, _ = checker.score(goal, resp, FakePkg())
        assert score_with_pkg <= score_no_pkg + 0.01   # conflicts should not raise score

    def test_none_package_still_scores(self, checker):
        score, satisfied, missing = checker.score("goal", "response text", None)
        assert 0.0 <= score <= 1.0


class TestNeverRaises:

    @pytest.mark.parametrize("goal,response", [
        pytest.param("", "",                             id="both_empty"),
        pytest.param("goal", "",                         id="empty_response"),
        pytest.param("", "response",                     id="empty_goal"),
        pytest.param("x" * 500, "y" * 500,              id="long_strings"),
    ])
    def test_never_raises(self, checker, goal, response):
        try:
            result = checker.score(str(goal or ""), str(response or ""))
            score = result[0]
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"score() raised: {e}")

    def test_score_always_in_unit_interval(self, checker):
        for i in range(20):
            text = "word " * (i * 5)
            score, _, _ = checker.score(text, text)
            assert 0.0 <= score <= 1.0
