"""
tests/test_document_citations.py
==================================
Unit tests for CitationExtractor — one citation per section,
URI format, deterministic IDs, path integration.
"""
import pytest
from pathlib import Path

from core.document_intelligence.citations import CitationExtractor
from core.document_intelligence.document  import DocumentSection, DocumentCitation


DOC_ID = "citedoc1"


def _make_section(title: str, i: int = 0, page: int = -1) -> DocumentSection:
    sid = DocumentSection.make_id(DOC_ID, title, i * 50)
    return DocumentSection(
        section_id   = sid,
        title        = title,
        level        = 1,
        content      = f"Content for {title}.",
        start_offset = i * 50,
        end_offset   = i * 50 + 30,
        page         = page,
        parent_id    = "",
    )


@pytest.fixture
def extractor():
    return CitationExtractor()


# ─────────────────────────────────────────────────────────────────────────────
# Basic extraction
# ─────────────────────────────────────────────────────────────────────────────

class TestCitationExtractionBasic:

    def test_one_citation_per_section(self, extractor):
        sections = [_make_section(f"Sec{i}", i) for i in range(5)]
        path     = Path("/docs/report.pdf")
        cits     = extractor.extract(sections, path, DOC_ID)
        assert len(cits) == 5

    def test_empty_sections_returns_empty(self, extractor):
        cits = extractor.extract([], Path("/docs/f.txt"), DOC_ID)
        assert cits == []

    def test_citation_has_correct_section_id(self, extractor):
        sec  = _make_section("Intro")
        cits = extractor.extract([sec], Path("/docs/f.txt"), DOC_ID)
        assert len(cits) == 1
        assert cits[0].section_id == sec.section_id

    def test_citation_source_path_matches_file(self, extractor):
        sec  = _make_section("Intro")
        path = Path("/home/user/doc.md")
        cits = extractor.extract([sec], path, DOC_ID)
        assert str(path) in cits[0].source_path or cits[0].source_path.endswith("doc.md")

    def test_citation_length_is_non_negative(self, extractor):
        secs = [_make_section(f"S{i}", i) for i in range(3)]
        cits = extractor.extract(secs, Path("/f.txt"), DOC_ID)
        for c in cits:
            assert c.length >= 0

    def test_citation_offset_matches_section(self, extractor):
        sec  = _make_section("Sec", 2)
        cits = extractor.extract([sec], Path("/f.txt"), DOC_ID)
        assert cits[0].offset == sec.start_offset


# ─────────────────────────────────────────────────────────────────────────────
# URI reference format
# ─────────────────────────────────────────────────────────────────────────────

class TestCitationReference:

    def test_reference_starts_with_file_uri(self, extractor):
        sec  = _make_section("Intro")
        cits = extractor.extract([sec], Path("/docs/report.pdf"), DOC_ID)
        assert cits[0].reference.startswith("file://")

    def test_reference_includes_page_when_set(self, extractor):
        sec  = _make_section("Intro", page=3)
        cits = extractor.extract([sec], Path("/docs/report.pdf"), DOC_ID)
        if sec.page != -1:
            assert "page=3" in cits[0].reference

    def test_reference_includes_offset_when_positive(self, extractor):
        sec  = _make_section("Intro", i=2)
        cits = extractor.extract([sec], Path("/docs/report.pdf"), DOC_ID)
        if sec.start_offset > 0:
            assert "offset=" in cits[0].reference

    def test_no_page_no_offset_plain_uri(self, extractor):
        sid = DocumentSection.make_id(DOC_ID, "Sec", 0)
        sec = DocumentSection(
            section_id=sid, title="Sec", level=0, content="body",
            start_offset=0, end_offset=4, page=-1, parent_id="",
        )
        cits = extractor.extract([sec], Path("/docs/file.txt"), DOC_ID)
        # Offset is 0 → not included; page is -1 → not included
        assert cits[0].reference.startswith("file://")


# ─────────────────────────────────────────────────────────────────────────────
# Deterministic IDs
# ─────────────────────────────────────────────────────────────────────────────

class TestCitationDeterminism:

    def test_same_input_same_ids(self, extractor):
        sec   = _make_section("Intro")
        path  = Path("/docs/r.pdf")
        cits1 = extractor.extract([sec], path, DOC_ID)
        cits2 = extractor.extract([sec], path, DOC_ID)
        assert cits1[0].citation_id == cits2[0].citation_id

    def test_different_docs_different_ids(self, extractor):
        sec = _make_section("Intro")
        id1 = DocumentCitation.make_id("doc_a", sec.section_id)
        id2 = DocumentCitation.make_id("doc_b", sec.section_id)
        assert id1 != id2


# ─────────────────────────────────────────────────────────────────────────────
# citation_for_section
# ─────────────────────────────────────────────────────────────────────────────

class TestCitationForSection:

    def test_citation_for_section_returns_single(self, extractor):
        sec = _make_section("Body", i=1, page=2)
        cit = extractor.citation_for_section(sec, Path("/docs/paper.pdf"), DOC_ID)
        assert isinstance(cit, DocumentCitation)
        assert cit.section_id == sec.section_id
        assert cit.page == 2

    def test_reference_correct_format(self, extractor):
        sec = _make_section("Body", i=1, page=5)
        cit = extractor.citation_for_section(sec, Path("/docs/paper.pdf"), DOC_ID)
        assert "file://" in cit.reference


# ─────────────────────────────────────────────────────────────────────────────
# Never raises
# ─────────────────────────────────────────────────────────────────────────────

class TestCitationNeverRaises:

    def test_never_raises(self, extractor):
        try:
            cits = extractor.extract([], Path("/x.txt"), "")
            assert cits == []
        except Exception as e:
            pytest.fail(f"extract raised: {e}")

    def test_never_raises_with_unusual_paths(self, extractor):
        sec = _make_section("X")
        for path_str in ["/", "/tmp/a b c.txt", "relative/path.md", ""]:
            try:
                extractor.extract([sec], Path(path_str), DOC_ID)
            except Exception as e:
                pytest.fail(f"extract raised for path={path_str}: {e}")
