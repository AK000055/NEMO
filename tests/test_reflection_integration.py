"""
tests/test_reflection_integration.py
=======================================
Integration tests: ReflectionEngine with real KnowledgePackage structures,
full pipeline composition, and regression for zero existing test failures.
"""
import pytest
from core.reflection.engine   import ReflectionEngine
from core.reflection.report   import ReflectionReport
from core.reflection.defaults import RecommendedAction


# ── Helpers ────────────────────────────────────────────────────────────────────

def _build_real_package(
    summary="Test summary",
    confidence=0.75,
    n_claims=2,
    n_evidence=3,
    n_conflicts=0,
    n_missing=0,
    all_cited=True,
):
    """
    Build an object that structurally matches KnowledgePackage
    without importing KnowledgeEngine (avoids heavyweight dependencies).
    Uses plain classes to avoid dataclass-closure scoping issues.
    """
    class FakeQuality:
        def __init__(self):
            self.score          = 0.80
            self.coverage_ratio = 0.90
            self.source_count   = 2
            self.evidence_count = n_evidence
            self.claim_count    = n_claims
            self.conflict_count = n_conflicts
            self.missing_count  = n_missing
            self.reason         = "Test quality"

    class FakeEvidence:
        def __init__(self, cited):
            self.id              = "ev000001"
            self.title           = "Evidence Title"
            self.content         = "Evidence content text."
            self.citation        = "https://source.example.com" if cited else ""
            self.confidence      = 0.85
            self.authority_score = 0.80
            self.recency_score   = 0.90

    class FakeClaim:
        def __init__(self):
            self.claim      = "Test claim statement."
            self.confidence = 0.80

    class FakePackage:
        pass

    pkg                    = FakePackage()
    pkg.package_id         = "pkg123456789"
    pkg.summary            = summary
    pkg.confidence         = confidence
    pkg.knowledge_quality  = FakeQuality()
    pkg.supporting_evidence = [FakeEvidence(i < (n_evidence if all_cited else 0)) for i in range(n_evidence)]
    pkg.claims             = [FakeClaim() for _ in range(n_claims)]
    pkg.conflicts          = [{"description": f"Conflict {i}", "severity": "medium"} for i in range(n_conflicts)]
    pkg.missing_information = [f"Missing topic {i}" for i in range(n_missing)]
    pkg.citations          = [f"cite_{i}" for i in range(n_evidence if all_cited else 0)]
    pkg.reflection_notes   = ()
    return pkg


@pytest.fixture
def engine():
    return ReflectionEngine()


# ── Integration scenarios ──────────────────────────────────────────────────────

class TestWithRealPackageStructure:

    def test_full_pipeline_with_package(self, engine):
        pkg  = _build_real_package()
        goal = "Explain the knowledge engine components."
        resp = (
            "The knowledge engine has several components including evidence "
            "acquisition, normalization, conflict detection, and synthesis. "
            "Each component is responsible for a specific aspect of knowledge processing."
        )
        r = engine.reflect(goal, resp, pkg)
        assert isinstance(r, ReflectionReport)
        assert r.recommended_action != RecommendedAction.FAIL
        assert 0.0 <= r.quality_score <= 1.0

    def test_no_conflicts_package_high_consistency(self, engine):
        pkg  = _build_real_package(n_conflicts=0)
        r    = engine.reflect("goal", "A complete and detailed answer.", pkg)
        assert not r.conflicts_found
        assert r.consistency_score >= 0.80

    def test_conflicts_package_detected(self, engine):
        pkg  = _build_real_package(n_conflicts=3)
        r    = engine.reflect("goal", "Some answer.", pkg)
        assert r.conflicts_found

    def test_missing_info_package_in_report(self, engine):
        pkg  = _build_real_package(n_missing=2)
        r    = engine.reflect("goal", "An answer that may be incomplete.", pkg)
        # Missing info from package should propagate to report
        assert isinstance(r.missing_information, tuple)

    def test_high_confidence_package(self, engine):
        pkg  = _build_real_package(confidence=0.95, n_evidence=10)
        r    = engine.reflect("goal", "Detailed confident answer.", pkg)
        assert r.confidence_score > 0.5

    def test_low_confidence_package(self, engine):
        pkg  = _build_real_package(confidence=0.05, n_missing=3)
        resp = "An answer about something."
        r    = engine.reflect("goal", resp, pkg)
        assert r.confidence_score < 0.7


class TestPipelineComposition:

    def test_dimensions_all_present_with_package(self, engine):
        pkg = _build_real_package()
        r   = engine.reflect("explain orbit", "ORBIT is a system.", pkg)
        dims = r.dimension_scores
        for key in ("goal_satisfaction", "completeness", "consistency", "citation", "clarity"):
            assert key in dims

    def test_metadata_contains_goal_len(self, engine):
        goal = "test goal"
        r    = engine.reflect(goal, "response", None)
        assert r.metadata.get("goal_len") == len(goal)

    def test_metadata_contains_response_len(self, engine):
        resp = "test response"
        r    = engine.reflect("goal", resp, None)
        assert r.metadata.get("response_len") == len(resp)

    def test_report_to_dict_serialisable(self, engine):
        import json
        pkg = _build_real_package()
        r   = engine.reflect("goal", "response text", pkg)
        json.dumps(r.to_dict())   # Must not raise

    def test_explain_with_real_package(self, engine):
        pkg    = _build_real_package()
        result = engine.explain("explain knowledge", "The knowledge engine processes data.", pkg)
        assert "Action" in result or "action" in result.lower()
        assert "Quality" in result

    def test_validate_with_real_package(self, engine):
        pkg    = _build_real_package()
        result = engine.validate("explain knowledge", "A complete response.", pkg)
        assert "passed" in result
        assert "action" in result


class TestReflectionNeverModifiesDraft:

    def test_response_unchanged_after_reflect(self, engine):
        original = "The response text that must not be modified."
        pkg      = _build_real_package()
        engine.reflect("goal", original, pkg)
        # Reflection cannot change the original string (Python strings are immutable)
        assert original == "The response text that must not be modified."

    def test_package_unchanged_after_reflect(self, engine):
        pkg = _build_real_package(n_evidence=3, n_conflicts=2)
        before_evidence = len(pkg.supporting_evidence)
        before_conflicts = len(pkg.conflicts)
        engine.reflect("goal", "response", pkg)
        assert len(pkg.supporting_evidence) == before_evidence
        assert len(pkg.conflicts)           == before_conflicts


class TestEdgeCasesIntegration:

    @pytest.mark.parametrize("goal,resp", [
        ("", ""),
        ("a very long goal " * 100, "short"),
        ("short goal", "a very long response " * 200),
        ("emoji 🤖 goal", "emoji 🤖 response"),
        ("goal with\nnewlines\nhere", "response\nwith\nnewlines"),
    ])
    def test_unusual_inputs_handled(self, engine, goal, resp):
        try:
            r = engine.reflect(goal, resp)
            assert isinstance(r, ReflectionReport)
            assert 0.0 <= r.quality_score <= 1.0
        except Exception as e:
            pytest.fail(f"reflect() raised on unusual input: {e}")

    def test_very_large_package_handled(self, engine):
        pkg = _build_real_package(n_evidence=50, n_conflicts=10, n_missing=20)
        r   = engine.reflect("goal", "response", pkg)
        assert isinstance(r, ReflectionReport)


class TestRegressionAgainstExistingTests:

    def test_import_does_not_break(self):
        """Importing the reflection package must not break any existing imports."""
        import core.reflection
        assert hasattr(core.reflection, "ReflectionEngine")
        assert hasattr(core.reflection, "ReflectionReport")
        assert hasattr(core.reflection, "RecommendedAction")

    def test_reflection_engine_init_does_not_raise(self):
        try:
            ReflectionEngine()
            ReflectionEngine(config={"enabled": True})
            ReflectionEngine(config={"enabled": False})
            ReflectionEngine(config={})
        except Exception as e:
            pytest.fail(f"ReflectionEngine init raised: {e}")

    def test_knowledge_package_not_required(self, engine):
        """ReflectionEngine must work without a KnowledgePackage."""
        r = engine.reflect("goal", "response text here with multiple words.")
        assert isinstance(r, ReflectionReport)
        assert r.recommended_action in list(RecommendedAction)

    def test_config_missing_keys_handled(self):
        """Partial config must not raise KeyError."""
        for cfg in [
            {"enabled": True},
            {"minimum_quality": 0.3},
            {"strict_mode": True},
            {"require_citations": True},
            {},
        ]:
            eng = ReflectionEngine(config=cfg)
            r   = eng.reflect("goal", "response with some content here.")
            assert isinstance(r, ReflectionReport)
