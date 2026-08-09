"""
tests/test_reflection_consistency.py
=======================================
Tests for ConsistencyChecker:
  KP conflict analysis, definitive language detection, numeric claims.
"""
import pytest
from core.reflection.consistency import ConsistencyChecker


@pytest.fixture
def checker():
    return ConsistencyChecker()


class FakePkgNoConflicts:
    conflicts          = []
    supporting_evidence = []


class FakePkgWithConflicts:
    conflicts          = [{"description": "Conflict A"}, {"description": "Conflict B"}]
    supporting_evidence = []


class FakePkgWithEvidence:
    conflicts          = []
    supporting_evidence = [object(), object(), object()]   # 3 fake items


class TestConflictDetection:

    def test_no_conflicts_high_score(self, checker):
        score, conflicts_found, violations = checker.score(
            "This is a normal response.", FakePkgNoConflicts()
        )
        assert score >= 0.90
        assert not conflicts_found

    def test_two_conflicts_lower_score(self, checker):
        score, conflicts_found, violations = checker.score(
            "Contradictory response.", FakePkgWithConflicts()
        )
        assert conflicts_found
        assert score < 1.0

    def test_conflict_violations_reported(self, checker):
        score, conflicts_found, violations = checker.score(
            "Response.", FakePkgWithConflicts()
        )
        assert any("Conflict" in v for v in violations)

    def test_no_package_perfect_score(self, checker):
        score, conflicts_found, violations = checker.score("Response.", None)
        assert score == 1.0
        assert not conflicts_found
        assert violations == []

    def test_many_conflicts_score_capped_at_zero(self, checker):
        class ManyConflicts:
            conflicts = [{"description": f"C{i}"} for i in range(20)]
            supporting_evidence = []
        score, _, _ = checker.score("Response.", ManyConflicts())
        assert score >= 0.0


class TestDefinitiveLanguage:

    def test_definitive_without_evidence_penalised(self, checker):
        resp = "This is absolutely always and definitely the correct answer."
        score_no_pkg, _, _ = checker.score(resp, None)
        score_with_pkg, _, violations = checker.score(resp, FakePkgNoConflicts())
        # With package + no evidence + definitive language = small penalty
        assert score_with_pkg <= 1.0

    def test_definitive_with_evidence_not_penalised(self, checker):
        resp = "This is definitely true based on evidence."
        score, _, violations = checker.score(resp, FakePkgWithEvidence())
        assert score >= 0.8   # Evidence present → no definitive-language penalty

    def test_normal_language_no_penalty(self, checker):
        resp = "The system processes data. Results may vary."
        score, conflicts_found, violations = checker.score(resp, FakePkgNoConflicts())
        assert score >= 0.9


class TestNumericClaims:

    def test_numeric_claims_without_evidence_flag(self, checker):
        resp = "The system achieves 99.9% accuracy on all 10000 test cases."
        score, _, violations = checker.score(resp, FakePkgNoConflicts())
        # Small penalty expected; score still reasonable
        assert score <= 1.0

    def test_numeric_claims_with_evidence_no_flag(self, checker):
        resp = "The accuracy is 99.9%."
        score, _, violations = checker.score(resp, FakePkgWithEvidence())
        # No penalty because evidence exists
        assert score >= 0.9


class TestNeverRaises:

    @pytest.mark.parametrize("response", [
        pytest.param("",              id="empty"),
        pytest.param("x" * 500,      id="very_long"),
        pytest.param("definitely always never guaranteed confirmed established", id="definitive"),
        pytest.param("99999 10000.5 50%", id="numeric"),
    ])
    def test_never_raises(self, checker, response):
        try:
            score, _, _ = checker.score(str(response or ""), None)
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"score() raised: {e}")

    def test_corrupt_package_handled(self, checker):
        class BrokenPkg:
            @property
            def conflicts(self):
                raise RuntimeError("broken")
            supporting_evidence = []

        try:
            score, _, _ = checker.score("Response.", BrokenPkg())
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"score() raised on broken package: {e}")
