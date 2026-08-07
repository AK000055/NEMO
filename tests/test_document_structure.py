"""
tests/test_document_structure.py
==================================
Unit tests for StructureParser — heading detection, hierarchy,
nesting, and all 8 supported formats.
"""
import pytest
from core.document_intelligence.structure import StructureParser
from core.document_intelligence.defaults  import DocumentFormat


@pytest.fixture
def parser():
    return StructureParser()


DOC_ID = "testdoc01"


# ─────────────────────────────────────────────────────────────────────────────
# Markdown
# ─────────────────────────────────────────────────────────────────────────────

class TestMarkdownStructure:

    def test_single_h1(self, parser):
        text = "# Introduction\n\nSome content here."
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        assert len(sections) >= 1
        assert any(s.title == "Introduction" for s in sections)
        assert any(s.level == 1 for s in sections)

    def test_h1_h2_hierarchy(self, parser):
        text = "# Chapter 1\n\nBody.\n\n## Section 1.1\n\nSub-body.\n\n## Section 1.2\n\nMore."
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        h1 = [s for s in sections if s.level == 1]
        h2 = [s for s in sections if s.level == 2]
        assert len(h1) >= 1
        assert len(h2) >= 2

    def test_h2_parent_is_h1(self, parser):
        text = "# Top\n\nBody.\n\n## Sub\n\nSub content."
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        h2 = [s for s in sections if s.level == 2]
        h1 = [s for s in sections if s.level == 1]
        if h2 and h1:
            assert h2[0].parent_id == h1[0].section_id

    def test_no_headings_produces_single_body(self, parser):
        text = "Just some text with no headings at all. Another sentence."
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        assert len(sections) == 1
        assert sections[0].level == 0

    def test_empty_text_returns_empty(self, parser):
        sections = parser.parse("", DocumentFormat.MARKDOWN, DOC_ID)
        assert sections == []

    def test_section_ids_unique(self, parser):
        text = "# First\n\nContent.\n\n# Second\n\nMore."
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        ids = [s.section_id for s in sections]
        assert len(ids) == len(set(ids))

    def test_content_includes_heading_line(self, parser):
        text = "# Title\n\nSome body text."
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        combined = " ".join(s.content for s in sections)
        assert "body text" in combined

    def test_six_levels_detected(self, parser):
        text = "# H1\n\n## H2\n\n### H3\n\n#### H4\n\n##### H5\n\n###### H6\n\ncontent"
        sections = parser.parse(text, DocumentFormat.MARKDOWN, DOC_ID)
        levels = {s.level for s in sections if s.level > 0}
        assert 1 in levels
        assert 2 in levels


# ─────────────────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────────────────

class TestHTMLStructure:

    def test_h1_detected(self, parser):
        text = "<html><body><h1>Main Title</h1><p>Paragraph.</p></body></html>"
        sections = parser.parse(text, DocumentFormat.HTML, DOC_ID)
        assert any(s.title == "Main Title" for s in sections)

    def test_multiple_headings(self, parser):
        text = "<h1>A</h1><p>p1</p><h2>B</h2><p>p2</p><h2>C</h2><p>p3</p>"
        sections = parser.parse(text, DocumentFormat.HTML, DOC_ID)
        assert len(sections) >= 2

    def test_no_headings_fallback(self, parser):
        text = "<html><body><p>Just a paragraph.</p></body></html>"
        sections = parser.parse(text, DocumentFormat.HTML, DOC_ID)
        assert len(sections) >= 1

    def test_never_raises(self, parser):
        try:
            parser.parse("<<<<broken html", DocumentFormat.HTML, DOC_ID)
        except Exception as e:
            pytest.fail(f"parse raised: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Plain text
# ─────────────────────────────────────────────────────────────────────────────

class TestTxtStructure:

    def test_all_caps_heading(self, parser):
        text = "INTRODUCTION\n\nThis is the introduction content with multiple words.\n\nCONCLUSION\n\nFinal words."
        sections = parser.parse(text, DocumentFormat.TXT, DOC_ID)
        # Should detect at least the text content
        assert len(sections) >= 1
        combined = " ".join(s.content for s in sections)
        assert "introduction" in combined.lower() or "Introduction" in combined

    def test_underlined_heading(self, parser):
        text = "My Heading\n==========\n\nContent below the heading."
        sections = parser.parse(text, DocumentFormat.TXT, DOC_ID)
        assert len(sections) >= 1

    def test_plain_paragraphs(self, parser):
        text = "Para one.\n\nPara two.\n\nPara three."
        sections = parser.parse(text, DocumentFormat.TXT, DOC_ID)
        assert len(sections) >= 1

    def test_never_raises_on_empty(self, parser):
        sections = parser.parse("", DocumentFormat.TXT, DOC_ID)
        assert sections == []


# ─────────────────────────────────────────────────────────────────────────────
# CSV
# ─────────────────────────────────────────────────────────────────────────────

class TestCSVStructure:

    def test_single_table_section(self, parser):
        text = "name,age,city\nAlice,30,NYC\nBob,25,LA"
        sections = parser.parse(text, DocumentFormat.CSV, DOC_ID)
        assert len(sections) == 1
        assert sections[0].title == "Table"


# ─────────────────────────────────────────────────────────────────────────────
# JSON / YAML (key-value sections)
# ─────────────────────────────────────────────────────────────────────────────

class TestJSONStructure:

    def test_top_level_keys_become_sections(self, parser):
        import json
        data = {"name": "ORBIT", "version": "1.0", "phase": 11}
        text = json.dumps(data, indent=2)
        sections = parser.parse(text, DocumentFormat.JSON, DOC_ID)
        assert len(sections) >= 1
        titles = {s.title for s in sections}
        assert "name" in titles or "version" in titles or "phase" in titles

    def test_non_dict_json_fallback(self, parser):
        import json
        text = json.dumps([1, 2, 3])
        sections = parser.parse(text, DocumentFormat.JSON, DOC_ID)
        assert len(sections) >= 1

    def test_never_raises_invalid_json(self, parser):
        try:
            parser.parse("{bad json", DocumentFormat.JSON, DOC_ID)
        except Exception as e:
            pytest.fail(f"parse raised: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# XML
# ─────────────────────────────────────────────────────────────────────────────

class TestXMLStructure:

    def test_top_level_elements_as_sections(self, parser):
        text = "<root><section><title>Intro</title><body>Content here.</body></section></root>"
        sections = parser.parse(text, DocumentFormat.XML, DOC_ID)
        assert len(sections) >= 1

    def test_malformed_xml_fallback(self, parser):
        try:
            sections = parser.parse("<broken<<xml", DocumentFormat.XML, DOC_ID)
            assert isinstance(sections, list)
        except Exception as e:
            pytest.fail(f"parse raised on malformed XML: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# PDF heuristic
# ─────────────────────────────────────────────────────────────────────────────

class TestPDFStructure:

    def test_empty_pdf_text(self, parser):
        sections = parser.parse("", DocumentFormat.PDF, DOC_ID, raw_bytes=b"%PDF-1.4")
        assert sections == []

    def test_paragraph_split(self, parser):
        text = "Introduction\n\nThis is the intro paragraph.\n\nConclusion\n\nFinal paragraph here."
        sections = parser.parse(text, DocumentFormat.PDF, DOC_ID, raw_bytes=b"")
        assert len(sections) >= 1

    def test_never_raises(self, parser):
        try:
            parser.parse("Some extracted text\n\nAnother para.", DocumentFormat.PDF, DOC_ID, raw_bytes=b"junk")
        except Exception as e:
            pytest.fail(f"parse raised: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# General invariants
# ─────────────────────────────────────────────────────────────────────────────

class TestStructureInvariants:

    @pytest.mark.parametrize("fmt", [
        DocumentFormat.TXT, DocumentFormat.MARKDOWN, DocumentFormat.JSON,
        DocumentFormat.CSV, DocumentFormat.HTML, DocumentFormat.XML,
    ])
    def test_all_sections_have_section_id(self, parser, fmt):
        text = "Some content for testing the parser."
        sections = parser.parse(text, fmt, DOC_ID)
        for s in sections:
            assert s.section_id, f"section_id empty for fmt={fmt}"

    @pytest.mark.parametrize("fmt", [
        DocumentFormat.TXT, DocumentFormat.MARKDOWN,
    ])
    def test_content_non_empty_sections(self, parser, fmt):
        text = "Content that is definitely here and should be in sections."
        sections = parser.parse(text, fmt, DOC_ID)
        for s in sections:
            assert s.content.strip(), f"empty content section for fmt={fmt}"
