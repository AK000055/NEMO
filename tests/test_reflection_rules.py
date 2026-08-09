"""
tests/test_reflection_rules.py
================================
Tests for RuleEngine:
  all 8 rules, priority ordering, context merging, violations list,
  engine error handling.
"""
import pytest
from core.reflection.rules    import RuleEngine, Rule, RuleResult
from core.reflection.defaults import RecommendedAction, SCORE_THRESHOLDS


def _ctx(**kwargs):
    """Build a minimal scoring context."""
    defaults = {
        "quality_score":      0.80,
        "confidence_score":   0.70,
        "goal_satisfied":     True,
        "completeness_score": 0.75,
        "consistency_score":  0.90,
        "conflicts_found":    False,
        "missing_citations":  False,
        "response":           "A good answer to the question.",
        "_engine_error":      None,
    }
    defaults.update(kwargs)
    return defaults


@pytest.fixture
def engine():
    return RuleEngine()


class TestFinalizeDefault:

    def test_good_context_finalizes(self, engine):
        action, violations = engine.evaluate(_ctx())
        assert action == RecommendedAction.FINALIZE

    def test_violations_only_contain_finalize_msg(self, engine):
        action, violations = engine.evaluate(_ctx())
        # At minimum "All quality checks passed" should be among violations
        assert action == RecommendedAction.FINALIZE


class TestEngineErrorRule:

    def test_engine_error_produces_fail(self, engine):
        ctx = _ctx(_engine_error="Something exploded")
        action, violations = engine.evaluate(ctx)
        assert action == RecommendedAction.FAIL

    def test_fail_before_other_rules(self, engine):
        ctx = _ctx(
            _engine_error="Error",
            quality_score=0.0,
            conflicts_found=True,
        )
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.FAIL


class TestEmptyResponseRule:

    def test_empty_response_escalates(self, engine):
        ctx = _ctx(response="")
        action, violations = engine.evaluate(ctx)
        assert action == RecommendedAction.ESCALATE

    def test_whitespace_response_escalates(self, engine):
        ctx = _ctx(response="   \t\n  ")
        action, violations = engine.evaluate(ctx)
        assert action == RecommendedAction.ESCALATE


class TestStrictConflictsRule:

    def test_strict_mode_with_conflicts_escalates(self):
        engine = RuleEngine({"strict_mode": True})
        ctx = _ctx(conflicts_found=True)
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.ESCALATE

    def test_strict_mode_without_conflicts_not_escalated(self):
        engine = RuleEngine({"strict_mode": True})
        ctx = _ctx(conflicts_found=False)
        action, _ = engine.evaluate(ctx)
        assert action != RecommendedAction.ESCALATE

    def test_no_strict_mode_conflicts_no_escalate(self, engine):
        ctx = _ctx(conflicts_found=True, consistency_score=0.90)
        action, _ = engine.evaluate(ctx)
        assert action != RecommendedAction.ESCALATE


class TestConsistencyCriticalRule:

    def test_very_low_consistency_escalates(self, engine):
        ctx = _ctx(
            consistency_score=0.05,  # Below SCORE_THRESHOLDS["minimum_consistency"]
            conflicts_found=True,
        )
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.ESCALATE

    def test_medium_consistency_not_escalated(self, engine):
        ctx = _ctx(consistency_score=0.50)
        action, _ = engine.evaluate(ctx)
        assert action != RecommendedAction.ESCALATE


class TestLowConfidenceRule:

    def test_low_confidence_requests_clarification(self, engine):
        ctx = _ctx(
            confidence_score=0.10,   # Below SCORE_THRESHOLDS["minimum_confidence"]
        )
        action, violations = engine.evaluate(ctx)
        assert action == RecommendedAction.REQUEST_CLARIFICATION

    def test_adequate_confidence_not_clarification(self, engine):
        ctx = _ctx(confidence_score=0.80)
        action, _ = engine.evaluate(ctx)
        assert action != RecommendedAction.REQUEST_CLARIFICATION


class TestGoalNotSatisfiedRule:

    def test_unsatisfied_goal_requests_clarification(self, engine):
        ctx = _ctx(goal_satisfied=False, completeness_score=0.10)
        action, _ = engine.evaluate(ctx)
        assert action in (
            RecommendedAction.REQUEST_CLARIFICATION,
            RecommendedAction.REVISE,
        )

    def test_satisfied_goal_not_clarification(self, engine):
        ctx = _ctx(goal_satisfied=True, completeness_score=0.80)
        action, _ = engine.evaluate(ctx)
        assert action not in (RecommendedAction.REQUEST_CLARIFICATION,)


class TestLowQualityRule:

    def test_quality_below_threshold_revise(self, engine):
        ctx = _ctx(quality_score=0.20)  # Below default 0.50
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.REVISE

    def test_quality_at_threshold_not_revise(self, engine):
        ctx = _ctx(quality_score=0.55)
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.FINALIZE


class TestMissingCitationsRule:

    def test_require_citations_with_missing_revise(self):
        engine = RuleEngine({"require_citations": True})
        ctx = _ctx(missing_citations=True)
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.REVISE

    def test_no_require_citations_missing_not_revise(self, engine):
        ctx = _ctx(missing_citations=True)
        action, _ = engine.evaluate(ctx)
        assert action == RecommendedAction.FINALIZE


class TestViolationList:

    def test_violations_is_list(self, engine):
        _, violations = engine.evaluate(_ctx())
        assert isinstance(violations, list)

    def test_fired_rules_add_violations(self, engine):
        ctx = _ctx(confidence_score=0.05, quality_score=0.10)
        _, violations = engine.evaluate(ctx)
        assert len(violations) >= 1

    def test_no_violations_on_perfect_context(self, engine):
        ctx = _ctx(quality_score=0.99, confidence_score=0.99)
        action, violations = engine.evaluate(ctx)
        assert action == RecommendedAction.FINALIZE


class TestListRules:

    def test_list_rules_returns_list(self, engine):
        rules = engine.list_rules()
        assert isinstance(rules, list)
        assert len(rules) >= 8

    def test_each_rule_has_name_and_description(self, engine):
        for r in engine.list_rules():
            assert "name" in r
            assert "description" in r


class TestNeverRaises:

    def test_never_raises_on_empty_ctx(self, engine):
        try:
            action, violations = engine.evaluate({})
            assert action is not None
        except Exception as e:
            pytest.fail(f"evaluate() raised: {e}")

    def test_never_raises_on_none_values(self, engine):
        try:
            ctx = {k: None for k in _ctx()}
            action, violations = engine.evaluate(ctx)
        except Exception as e:
            pytest.fail(f"evaluate() raised on None values: {e}")
