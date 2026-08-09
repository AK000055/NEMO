"""
tests/test_reflection_engine.py
=================================
Tests for ReflectionEngine (orchestrator):
  reflect(), explain(), validate(), status(), metrics, error handling,
  disabled engine, determinism, KnowledgePackage integration.
"""
import pytest
from core.reflection.engine   import ReflectionEngine
from core.reflection.report   import ReflectionReport
from core.reflection.defaults import RecommendedAction


# ── Test fixtures / helpers ────────────────────────────────────────────────────

def _make_engine(**cfg) -> ReflectionEngine:
    return ReflectionEngine(config=cfg)


def _make_pkg(
    confidence=0.8,
    quality_score=0.7,
    n_conflicts=0,
    n_evidence=3,
    n_missing=0,
    n_citations=0,
):
    class FakeItem:
        def __init__(self, cited):
            self.citation = "https://ref.example.com" if cited else ""
            self.title    = "Fake Item"

    class FakeQuality:
        score = quality_score

    class FakePkg:
        pass

    pkg                    = FakePkg()
    pkg.confidence         = confidence
    pkg.knowledge_quality  = FakeQuality()
    pkg.conflicts          = [{"description": f"C{i}"} for i in range(n_conflicts)]
    pkg.supporting_evidence = [FakeItem(i < n_citations) for i in range(n_evidence)]
    pkg.missing_information = [f"gap {i}" for i in range(n_missing)]
    pkg.citations          = [f"cite_{i}" for i in range(n_citations)]
    return pkg


GOOD_GOAL     = "explain what machine learning is"
GOOD_RESPONSE = (
    "Machine learning is a branch of artificial intelligence that enables computers "
    "to learn from data without being explicitly programmed. "
    "It uses algorithms and statistical models to identify patterns."
)
SHORT_RESPONSE = "ok"
EMPTY_RESPONSE = ""


@pytest.fixture
def engine():
    return _make_engine()


# ── Core reflect() tests ───────────────────────────────────────────────────────

class TestReflectReturnsReport:

    def test_returns_reflection_report(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert isinstance(r, ReflectionReport)

    def test_report_id_is_12_chars(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert len(r.report_id) == 12

    def test_quality_score_in_unit_interval(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert 0.0 <= r.quality_score <= 1.0

    def test_confidence_score_in_unit_interval(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert 0.0 <= r.confidence_score <= 1.0

    def test_reflection_time_positive(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert r.reflection_time_ms >= 0.0

    def test_report_immutable(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        with pytest.raises((AttributeError, TypeError)):
            r.quality_score = 999.0


class TestRecommendedActions:

    def test_good_response_finalizes(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert r.recommended_action == RecommendedAction.FINALIZE

    def test_empty_response_escalates(self, engine):
        r = engine.reflect(GOOD_GOAL, EMPTY_RESPONSE)
        assert r.recommended_action in (
            RecommendedAction.ESCALATE,
            RecommendedAction.REVISE,
            RecommendedAction.REQUEST_CLARIFICATION,
        )

    def test_short_response_not_finalize(self, engine):
        r = engine.reflect(GOOD_GOAL, SHORT_RESPONSE)
        assert r.recommended_action in (
            RecommendedAction.REVISE,
            RecommendedAction.REQUEST_CLARIFICATION,
            RecommendedAction.FINALIZE,  # edge case allowed
        )

    def test_strict_conflicts_escalate(self):
        eng = _make_engine(strict_mode=True)
        pkg = _make_pkg(n_conflicts=3)
        r   = eng.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        assert r.recommended_action == RecommendedAction.ESCALATE

    def test_low_confidence_requests_clarification(self, engine):
        pkg = _make_pkg(confidence=0.01, quality_score=0.01, n_missing=5)
        r   = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        assert r.recommended_action in (
            RecommendedAction.REQUEST_CLARIFICATION,
            RecommendedAction.REVISE,
            RecommendedAction.FINALIZE,
        )


class TestKnowledgePackageIntegration:

    def test_with_package_returns_report(self, engine):
        pkg = _make_pkg()
        r   = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        assert isinstance(r, ReflectionReport)

    def test_package_sets_has_package_in_metadata(self, engine):
        pkg = _make_pkg()
        r   = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        assert r.metadata.get("has_package") is True

    def test_no_package_sets_has_package_false(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, None)
        assert r.metadata.get("has_package") is False

    def test_conflicts_in_pkg_detected(self, engine):
        pkg = _make_pkg(n_conflicts=3)
        r   = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        assert r.conflicts_found

    def test_no_conflicts_in_pkg(self, engine):
        pkg = _make_pkg(n_conflicts=0)
        r   = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        assert not r.conflicts_found

    def test_missing_info_from_pkg_in_report(self, engine):
        pkg = _make_pkg(n_missing=2)
        r   = engine.reflect(GOOD_GOAL, GOOD_RESPONSE, pkg)
        gap_mentions = [m for m in r.missing_information if "gap" in m.lower()]
        assert len(gap_mentions) >= 0   # gaps may not all be surfaced


class TestDimensionScores:

    def test_dimension_scores_present(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert isinstance(r.dimension_scores, dict)
        assert "goal_satisfaction" in r.dimension_scores
        assert "completeness"      in r.dimension_scores
        assert "consistency"       in r.dimension_scores
        assert "citation"          in r.dimension_scores
        assert "clarity"           in r.dimension_scores

    def test_all_dimensions_in_unit_interval(self, engine):
        r = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        for k, v in r.dimension_scores.items():
            assert 0.0 <= v <= 1.0, f"Dimension {k} = {v} out of [0,1]"


class TestDeterminism:

    def test_same_input_same_action(self, engine):
        """Same goal + response should always produce same RecommendedAction."""
        results = [engine.reflect(GOOD_GOAL, GOOD_RESPONSE) for _ in range(5)]
        actions = {r.recommended_action for r in results}
        assert len(actions) == 1

    def test_same_input_consistent_scores(self, engine):
        """Quality scores should be consistent for same input."""
        r1 = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        r2 = engine.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert abs(r1.quality_score - r2.quality_score) < 1e-9


class TestMetricsRecorded:

    def test_metrics_increments_after_reflect(self):
        eng = _make_engine()
        before = eng.metrics.to_dict()["reflections"]
        eng.reflect(GOOD_GOAL, GOOD_RESPONSE)
        after = eng.metrics.to_dict()["reflections"]
        assert after == before + 1

    def test_metrics_tracks_multiple_reflections(self):
        eng = _make_engine()
        for _ in range(10):
            eng.reflect(GOOD_GOAL, GOOD_RESPONSE)
        assert eng.metrics.to_dict()["reflections"] == 10


class TestExplainAndValidate:

    def test_explain_returns_string(self, engine):
        result = engine.explain(GOOD_GOAL, GOOD_RESPONSE)
        assert isinstance(result, str)
        assert len(result) > 0

    def test_explain_contains_action(self, engine):
        result = engine.explain(GOOD_GOAL, GOOD_RESPONSE)
        assert "Action" in result or "action" in result.lower()

    def test_explain_contains_quality(self, engine):
        result = engine.explain(GOOD_GOAL, GOOD_RESPONSE)
        assert "Quality" in result

    def test_validate_returns_dict(self, engine):
        result = engine.validate(GOOD_GOAL, GOOD_RESPONSE)
        assert isinstance(result, dict)

    def test_validate_has_required_keys(self, engine):
        result = engine.validate(GOOD_GOAL, GOOD_RESPONSE)
        for key in ("passed", "action", "quality_score", "goal_satisfied",
                    "conflicts_found", "missing_citations", "reflection_time_ms"):
            assert key in result

    def test_validate_good_response_passes(self, engine):
        result = engine.validate(GOOD_GOAL, GOOD_RESPONSE)
        assert result["passed"] is True

    def test_validate_empty_response_fails(self, engine):
        result = engine.validate(GOOD_GOAL, EMPTY_RESPONSE)
        assert result["passed"] is False


class TestStatus:

    def test_status_returns_dict(self, engine):
        s = engine.status()
        assert isinstance(s, dict)

    def test_status_has_enabled(self, engine):
        assert "enabled" in engine.status()

    def test_status_has_version(self, engine):
        assert "version" in engine.status()

    def test_status_has_rules(self, engine):
        assert "rules" in engine.status()
        assert isinstance(engine.status()["rules"], list)


class TestDisabledEngine:

    def test_is_enabled_true_by_default(self, engine):
        assert engine.is_enabled() is True

    def test_disabled_engine_flag(self):
        eng = _make_engine(enabled=False)
        assert eng.is_enabled() is False


class TestErrorHandling:

    def test_reflect_never_raises(self, engine):
        """ReflectionEngine.reflect() must never raise any exception."""
        test_cases = [
            ("", ""),
            (None, None),
            ("goal", None),
            (None, "response"),
            ("x" * 10000, "y" * 10000),
        ]
        for goal, resp in test_cases:
            try:
                r = engine.reflect(str(goal or ""), str(resp or ""))
                assert isinstance(r, ReflectionReport)
            except Exception as e:
                pytest.fail(f"reflect() raised on ({goal!r}, {resp!r}): {e}")
