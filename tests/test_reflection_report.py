"""
tests/test_reflection_report.py
==================================
Tests for ReflectionReport dataclass:
  fields, to_dict, failure(), empty(), properties, immutability.
"""
import pytest
from core.reflection.report   import ReflectionReport
from core.reflection.defaults import RecommendedAction


def _make_report(**kwargs) -> ReflectionReport:
    defaults = dict(
        report_id           = "abc123def456",
        quality_score       = 0.75,
        confidence_score    = 0.80,
        goal_satisfied      = True,
        completeness_score  = 0.70,
        consistency_score   = 0.90,
        citation_score      = 0.60,
        clarity_score       = 0.85,
        conflicts_found     = False,
        missing_information = (),
        missing_citations   = False,
        recommended_action  = RecommendedAction.FINALIZE,
        reflection_time_ms  = 1.5,
    )
    defaults.update(kwargs)
    return ReflectionReport(**defaults)


class TestReflectionReportFields:

    def test_report_id_set(self):
        r = _make_report()
        assert r.report_id == "abc123def456"

    def test_quality_score_stored(self):
        r = _make_report(quality_score=0.42)
        assert abs(r.quality_score - 0.42) < 1e-9

    def test_recommended_action_stored(self):
        r = _make_report(recommended_action=RecommendedAction.REVISE)
        assert r.recommended_action == RecommendedAction.REVISE

    def test_missing_information_is_tuple(self):
        r = _make_report(missing_information=["gap 1", "gap 2"])
        assert isinstance(r.missing_information, tuple)
        assert r.missing_information == ("gap 1", "gap 2")

    def test_rule_violations_is_tuple(self):
        r = _make_report(rule_violations=["violation 1"])
        assert isinstance(r.rule_violations, tuple)

    def test_dimension_scores_is_dict(self):
        r = _make_report(dimension_scores={"clarity": 0.9})
        assert isinstance(r.dimension_scores, dict)
        assert r.dimension_scores["clarity"] == 0.9

    def test_metadata_is_dict(self):
        r = _make_report(metadata={"key": "value"})
        assert isinstance(r.metadata, dict)
        assert r.metadata["key"] == "value"


class TestImmutability:

    def test_cannot_set_attribute(self):
        r = _make_report()
        with pytest.raises((AttributeError, TypeError)):
            r.quality_score = 0.99

    def test_missing_information_is_frozen_tuple(self):
        r = _make_report(missing_information=["gap"])
        assert isinstance(r.missing_information, tuple)


class TestConvenienceProperties:

    def test_passed_true_for_finalize(self):
        r = _make_report(recommended_action=RecommendedAction.FINALIZE)
        assert r.passed

    def test_passed_false_for_revise(self):
        r = _make_report(recommended_action=RecommendedAction.REVISE)
        assert not r.passed

    def test_needs_revision(self):
        r = _make_report(recommended_action=RecommendedAction.REVISE)
        assert r.needs_revision

    def test_needs_clarification(self):
        r = _make_report(recommended_action=RecommendedAction.REQUEST_CLARIFICATION)
        assert r.needs_clarification

    def test_is_escalation(self):
        r = _make_report(recommended_action=RecommendedAction.ESCALATE)
        assert r.is_escalation

    def test_failed(self):
        r = _make_report(recommended_action=RecommendedAction.FAIL)
        assert r.failed

    @pytest.mark.parametrize("q,label", [
        (0.95, "excellent"),
        (0.80, "good"),
        (0.60, "acceptable"),
        (0.30, "poor"),
        (0.10, "very poor"),
    ])
    def test_quality_label(self, q, label):
        r = _make_report(quality_score=q)
        assert r.quality_label == label


class TestToDict:

    def test_to_dict_is_dict(self):
        r = _make_report()
        d = r.to_dict()
        assert isinstance(d, dict)

    def test_to_dict_has_report_id(self):
        r = _make_report()
        d = r.to_dict()
        assert "report_id" in d

    def test_to_dict_scores_rounded(self):
        r = _make_report(quality_score=0.123456789)
        d = r.to_dict()
        assert d["quality_score"] == round(0.123456789, 4)

    def test_to_dict_action_is_string(self):
        r = _make_report(recommended_action=RecommendedAction.REVISE)
        d = r.to_dict()
        assert d["recommended_action"] == "revise"

    def test_to_dict_missing_information_is_list(self):
        r = _make_report(missing_information=["gap"])
        d = r.to_dict()
        assert isinstance(d["missing_information"], list)

    def test_to_dict_has_reflection_version(self):
        r = _make_report()
        assert "reflection_version" in r.to_dict()

    def test_to_dict_serialisable(self):
        import json
        r = _make_report()
        json.dumps(r.to_dict())   # Should not raise


class TestFactories:

    def test_make_id_is_12_chars(self):
        assert len(ReflectionReport.make_id()) == 12

    def test_make_id_is_string(self):
        assert isinstance(ReflectionReport.make_id(), str)

    def test_different_make_ids(self):
        a = ReflectionReport.make_id()
        b = ReflectionReport.make_id()
        assert a != b

    def test_failure_factory(self):
        r = ReflectionReport.failure("some error", 2.5)
        assert r.recommended_action == RecommendedAction.FAIL
        assert r.quality_score == 0.0
        assert r.failed
        assert r.reflection_time_ms == 2.5
        assert len(r.rule_violations) > 0

    def test_empty_factory_finalize(self):
        r = ReflectionReport.empty()
        assert r.recommended_action == RecommendedAction.FINALIZE
        assert r.quality_score == 1.0
        assert r.passed
        assert r.metadata.get("disabled") is True

    def test_empty_factory_serialisable(self):
        import json
        json.dumps(ReflectionReport.empty().to_dict())
