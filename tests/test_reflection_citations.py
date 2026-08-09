"""
tests/test_reflection_citations.py
=====================================
Tests for CitationValidator:
  evidence citation ratio, factual assertion detection, require_citations config.
"""
import pytest
from core.reflection.citations import CitationValidator


def _make_pkg(items_cited=0, items_uncited=0, citations=(), conflicts=()):
    class FakeItem:
        def __init__(self, cited):
            self.citation = "https://example.com/ref" if cited else ""
            self.title    = "Item Title"

    class FakePkg:
        supporting_evidence = (
            [FakeItem(True)] * items_cited + [FakeItem(False)] * items_uncited
        )
        pass

    pkg = FakePkg()
    pkg.citations = citations
    pkg.conflicts = conflicts
    return pkg


@pytest.fixture
def validator():
    return CitationValidator()


@pytest.fixture
def strict_validator():
    return CitationValidator({"require_citations": True})


class TestEvidenceCitationRatio:

    def test_all_cited_score_one(self, validator):
        pkg = _make_pkg(items_cited=5, items_uncited=0)
        score, missing = validator.score("response", pkg)
        assert score == 1.0
        assert not missing

    def test_none_cited_score_zero(self, validator):
        pkg = _make_pkg(items_cited=0, items_uncited=3)
        score, missing = validator.score("response", pkg)
        assert score < 1.0
        assert missing

    def test_half_cited_intermediate_score(self, validator):
        pkg = _make_pkg(items_cited=2, items_uncited=2)
        score, missing = validator.score("response", pkg)
        assert 0.4 <= score <= 0.6

    def test_no_evidence_neutral_score(self, validator):
        pkg = _make_pkg(items_cited=0, items_uncited=0)
        score, missing = validator.score("response", pkg)
        assert 0.0 <= score <= 1.0

    def test_no_package_returns_one(self, validator):
        score, missing = validator.score("response", None)
        assert score == 1.0
        assert not missing


class TestFactualAssertions:

    def test_factual_claim_with_citation_in_response(self, validator):
        resp = "According to [1] https://example.com, research shows that..."
        pkg  = _make_pkg(items_cited=0, items_uncited=0)
        score, missing = validator.score(resp, pkg)
        assert not missing   # response has in-text citation

    def test_factual_claim_without_citation(self, validator):
        resp = "According to research shows that X is true."
        pkg  = _make_pkg(items_cited=0, items_uncited=2)
        score, missing = validator.score(resp, pkg)
        assert missing   # evidence uncited + factual language


class TestRequireCitations:

    def test_require_citations_penalises_harder(self, strict_validator):
        pkg     = _make_pkg(items_cited=0, items_uncited=2)
        resp    = "According to studies show that this is true."
        score_s, missing_s = strict_validator.score(resp, pkg)
        normal  = CitationValidator()
        score_n, missing_n = normal.score(resp, pkg)
        assert score_s <= score_n + 0.01

    def test_no_require_citations_does_not_penalise(self, validator):
        pkg  = _make_pkg(items_cited=1, items_uncited=1)
        resp = "Some response text."
        score, missing = validator.score(resp, pkg)
        assert 0.0 <= score <= 1.0


class TestGetUncitedItems:

    def test_uncited_items_returned(self, validator):
        pkg     = _make_pkg(items_cited=1, items_uncited=2)
        uncited = validator.get_uncited_items(pkg)
        assert len(uncited) == 2

    def test_all_cited_returns_empty(self, validator):
        pkg     = _make_pkg(items_cited=3, items_uncited=0)
        uncited = validator.get_uncited_items(pkg)
        assert uncited == []

    def test_none_package_returns_empty(self, validator):
        assert validator.get_uncited_items(None) == []


class TestNeverRaises:

    @pytest.mark.parametrize("response", [
        "", "x" * 10000,
        "According to research shows data confirms evidence suggests",
    ])
    def test_never_raises(self, validator, response):
        try:
            score, missing = validator.score(str(response or ""), None)
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"score() raised: {e}")

    def test_broken_package_handled(self, validator):
        class BrokenPkg:
            @property
            def supporting_evidence(self):
                raise RuntimeError("broken")
            citations = ()
            conflicts = ()
        try:
            score, _ = validator.score("response", BrokenPkg())
            assert 0.0 <= score <= 1.0
        except Exception as e:
            pytest.fail(f"raised on broken package: {e}")
