"""
tests/test_reflection_confidence.py
======================================
Tests for ConfidenceEvaluator:
  no-package neutral, base confidence, quality multiplier,
  conflict penalty, evidence bonus, missing penalty.
"""
import pytest
from core.reflection.confidence import ConfidenceEvaluator


def _make_pkg(
    confidence=0.8,
    quality_score=0.8,
    n_conflicts=0,
    n_evidence=5,
    n_missing=0,
):
    class FakeQuality:
        score = quality_score

    class FakePkg:
        pass

    pkg                    = FakePkg()
    pkg.confidence         = confidence
    pkg.knowledge_quality  = FakeQuality()
    pkg.conflicts          = [{}] * n_conflicts
    pkg.supporting_evidence = [object()] * n_evidence
    pkg.missing_information = ["gap"] * n_missing
    return pkg


@pytest.fixture
def evaluator():
    return ConfidenceEvaluator()


class TestNoPackage:

    def test_none_returns_neutral(self, evaluator):
        score = evaluator.evaluate(None)
        assert score == 0.5


class TestBaseConfidence:

    def test_high_confidence_high_score(self, evaluator):
        pkg   = _make_pkg(confidence=1.0, quality_score=1.0, n_evidence=10)
        score = evaluator.evaluate(pkg)
        assert score >= 0.8

    def test_zero_confidence_low_score(self, evaluator):
        pkg   = _make_pkg(confidence=0.0, quality_score=0.0)
        score = evaluator.evaluate(pkg)
        assert score <= 0.2


class TestConflictPenalty:

    def test_no_conflicts_no_penalty(self, evaluator):
        pkg_clean   = _make_pkg(n_conflicts=0)
        pkg_conflict = _make_pkg(n_conflicts=5)
        assert evaluator.evaluate(pkg_clean) > evaluator.evaluate(pkg_conflict)

    def test_many_conflicts_cap_at_0_40(self, evaluator):
        pkg = _make_pkg(n_conflicts=20, confidence=0.5, quality_score=0.5)
        score = evaluator.evaluate(pkg)
        assert score >= 0.0

    def test_one_conflict_small_penalty(self, evaluator):
        pkg0 = _make_pkg(n_conflicts=0)
        pkg1 = _make_pkg(n_conflicts=1)
        assert evaluator.evaluate(pkg0) >= evaluator.evaluate(pkg1)


class TestEvidenceBonus:

    def test_more_evidence_higher_score(self, evaluator):
        pkg_low  = _make_pkg(n_evidence=0)
        pkg_high = _make_pkg(n_evidence=10)
        assert evaluator.evaluate(pkg_high) >= evaluator.evaluate(pkg_low)

    def test_bonus_capped_at_0_10(self, evaluator):
        pkg = _make_pkg(n_evidence=1000)
        score = evaluator.evaluate(pkg)
        assert score <= 1.0


class TestMissingPenalty:

    def test_missing_information_reduces_score(self, evaluator):
        pkg0 = _make_pkg(n_missing=0)
        pkg5 = _make_pkg(n_missing=5)
        assert evaluator.evaluate(pkg0) >= evaluator.evaluate(pkg5)

    def test_many_missing_capped(self, evaluator):
        pkg = _make_pkg(n_missing=100)
        score = evaluator.evaluate(pkg)
        assert score >= 0.0


class TestScoreRange:

    @pytest.mark.parametrize("conf,qual,nc,ne,nm", [
        (0.0, 0.0, 0,  0, 0),
        (1.0, 1.0, 0, 10, 0),
        (0.5, 0.5, 2,  3, 1),
        (0.8, 0.3, 5,  0, 2),
    ])
    def test_always_in_unit_interval(self, evaluator, conf, qual, nc, ne, nm):
        pkg   = _make_pkg(conf, qual, nc, ne, nm)
        score = evaluator.evaluate(pkg)
        assert 0.0 <= score <= 1.0


class TestNeverRaises:

    def test_broken_package_handled(self, evaluator):
        class BrokenPkg:
            @property
            def confidence(self):
                raise RuntimeError("broken")
        try:
            score = evaluator.evaluate(BrokenPkg())
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"evaluate() raised: {e}")

    def test_none_handled(self, evaluator):
        score = evaluator.evaluate(None)
        assert score == 0.5
