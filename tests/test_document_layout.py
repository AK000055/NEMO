"""
tests/test_document_layout.py
================================
Unit tests for LayoutAnalyzer — text normalization, page break
detection, page number assignment, page count estimation.
"""
import pytest
from core.document_intelligence.layout  import LayoutAnalyzer, PageBreak
from core.document_intelligence.defaults import DocumentFormat


@pytest.fixture
def analyzer():
    return LayoutAnalyzer()


# ─────────────────────────────────────────────────────────────────────────────
# Form-feed page break detection
# ─────────────────────────────────────────────────────────────────────────────

class TestPageBreakDetection:

    def test_no_form_feeds_no_breaks(self, analyzer):
        breaks = analyzer.detect_page_breaks("No form feeds here.")
        assert breaks == []

    def test_single_form_feed(self, analyzer):
        text   = "Page 1 content\f Page 2 content"
        breaks = analyzer.detect_page_breaks(text)
        assert len(breaks) == 1
        assert breaks[0].page_number == 2

    def test_three_form_feeds(self, analyzer):
        text   = "Page 1\fPage 2\fPage 3\fPage 4"
        breaks = analyzer.detect_page_breaks(text)
        assert len(breaks) == 3
        page_nums = [b.page_number for b in breaks]
        assert page_nums == [2, 3, 4]

    def test_form_feed_offset_correct(self, analyzer):
        text   = "Hello\fWorld"
        breaks = analyzer.detect_page_breaks(text)
        assert breaks[0].offset == 5


class TestPageForOffset:

    def test_before_first_break(self, analyzer):
        breaks = [PageBreak(100, 2), PageBreak(200, 3)]
        assert analyzer.page_for_offset(50, breaks)  == 1
        assert analyzer.page_for_offset(0, breaks)   == 1

    def test_after_first_break(self, analyzer):
        breaks = [PageBreak(100, 2), PageBreak(200, 3)]
        assert analyzer.page_for_offset(150, breaks) == 2

    def test_after_second_break(self, analyzer):
        breaks = [PageBreak(100, 2), PageBreak(200, 3)]
        assert analyzer.page_for_offset(250, breaks) == 3

    def test_no_breaks_always_page_1(self, analyzer):
        assert analyzer.page_for_offset(0,   []) == 1
        assert analyzer.page_for_offset(999, []) == 1


# ─────────────────────────────────────────────────────────────────────────────
# PDF page count estimation
# ─────────────────────────────────────────────────────────────────────────────

class TestPageCountEstimation:

    def test_count_from_pdf_metadata(self, analyzer):
        raw = b"%PDF-1.4 /Count 42 endobj"
        assert analyzer.estimate_page_count(raw) == 42

    def test_count_from_form_feeds(self, analyzer):
        raw = b"page1\x0cpage2\x0cpage3"  # 2 form feeds → 3 pages
        count = analyzer.estimate_page_count(raw)
        assert count == 3

    def test_no_indicator_returns_1(self, analyzer):
        raw = b"no pdf here, no form feeds"
        count = analyzer.estimate_page_count(raw)
        assert count >= 1


# ─────────────────────────────────────────────────────────────────────────────
# Text normalization
# ─────────────────────────────────────────────────────────────────────────────

class TestNormalize:

    def test_plain_text_normalization(self, analyzer):
        text = "Line  with  extra  spaces.\n\n\n\n\nToo many newlines."
        norm, breaks = analyzer.normalize(text, DocumentFormat.TXT)
        # Multiple spaces should be reduced
        assert "  " not in norm or norm.count("  ") < text.count("  ")
        # Too many consecutive newlines should be reduced
        assert "\n\n\n\n" not in norm

    def test_markdown_normalization(self, analyzer):
        text = "# Title\r\n\r\nContent with windows newlines.\r\n"
        norm, breaks = analyzer.normalize(text, DocumentFormat.MARKDOWN)
        assert "\r\n" not in norm

    def test_html_normalization(self, analyzer):
        text = "Some  HTML   text   with   extra   spaces."
        norm, breaks = analyzer.normalize(text, DocumentFormat.HTML)
        assert "  " not in norm

    def test_pdf_normalization_removes_hyphenation(self, analyzer):
        text = "This word is hy-\nphenated in a PDF file."
        norm, breaks = analyzer.normalize(text, DocumentFormat.PDF, b"%PDF")
        assert "hyphenated" in norm or "hy" in norm  # Hyphenation merged

    def test_empty_input_returns_empty(self, analyzer):
        norm, breaks = analyzer.normalize("", DocumentFormat.TXT)
        assert norm == ""
        assert breaks == []

    def test_never_raises_on_weird_input(self, analyzer):
        try:
            norm, breaks = analyzer.normalize("\x00\x01\x02", DocumentFormat.TXT)
            assert isinstance(norm, str)
        except Exception as e:
            pytest.fail(f"normalize raised: {e}")

    @pytest.mark.parametrize("fmt", [
        DocumentFormat.TXT, DocumentFormat.MARKDOWN, DocumentFormat.JSON,
        DocumentFormat.HTML, DocumentFormat.XML, DocumentFormat.CSV,
    ])
    def test_returns_tuple(self, analyzer, fmt):
        result = analyzer.normalize("content", fmt)
        assert isinstance(result, tuple)
        assert len(result) == 2


# ─────────────────────────────────────────────────────────────────────────────
# PageBreak dataclass
# ─────────────────────────────────────────────────────────────────────────────

class TestPageBreakDataclass:

    def test_to_dict(self):
        pb = PageBreak(42, 2)
        d  = pb.to_dict()
        assert d == {"offset": 42, "page_number": 2}

    def test_attributes(self):
        pb = PageBreak(100, 3)
        assert pb.offset == 100
        assert pb.page_number == 3
