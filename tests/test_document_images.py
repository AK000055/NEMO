"""
tests/test_document_images.py
================================
Unit tests for ImageExtractor — Markdown images, HTML img tags,
PDF figure-caption detection.
"""
import pytest
from core.document_intelligence.images  import ImageExtractor
from core.document_intelligence.defaults import DocumentFormat


DOC_ID = "imgdoc1"
SEC_ID = "sec1"


@pytest.fixture
def extractor():
    return ImageExtractor()


# ─────────────────────────────────────────────────────────────────────────────
# Markdown
# ─────────────────────────────────────────────────────────────────────────────

class TestMarkdownImages:

    def test_single_image(self, extractor):
        text = "![Alt Text](images/fig1.png)"
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(imgs) == 1
        assert imgs[0].reference == "images/fig1.png"
        assert imgs[0].alt_text  == "Alt Text"

    def test_image_with_title(self, extractor):
        text = '![Chart](charts/sales.png "Sales Chart")'
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(imgs) == 1
        assert imgs[0].caption == "Sales Chart"
        assert imgs[0].reference == "charts/sales.png"

    def test_multiple_images(self, extractor):
        text = "![A](a.png)\nSome text\n![B](b.jpg)\n![C](c.gif)"
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(imgs) == 3

    def test_no_images_returns_empty(self, extractor):
        text = "Just some text with no images at all."
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert imgs == []

    def test_empty_alt_text_ok(self, extractor):
        text = "![](image.png)"
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(imgs) == 1
        assert imgs[0].alt_text == ""

    def test_image_id_is_12_chars(self, extractor):
        text = "![Alt](photo.jpg)"
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(imgs[0].image_id) == 12

    def test_section_id_preserved(self, extractor):
        text = "![X](x.png)"
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, "my_section")
        assert imgs[0].section_id == "my_section"

    def test_position_is_inline(self, extractor):
        text = "![X](x.png)"
        imgs = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert imgs[0].position == "inline"

    def test_reference_capped_at_500(self, extractor):
        long_ref = "http://example.com/" + "x" * 600
        text     = f"![img]({long_ref})"
        imgs     = extractor.extract(text, DocumentFormat.MARKDOWN, DOC_ID, SEC_ID)
        assert len(imgs[0].reference) <= 500


# ─────────────────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────────────────

class TestHTMLImages:

    def test_single_img_tag(self, extractor):
        html = '<img src="photo.jpg" alt="A photo"/>'
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert len(imgs) == 1
        assert imgs[0].reference == "photo.jpg"
        assert imgs[0].alt_text  == "A photo"

    def test_img_with_dimensions(self, extractor):
        html = '<img src="fig.png" width="640" height="480"/>'
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert len(imgs) == 1
        assert imgs[0].width  == 640
        assert imgs[0].height == 480

    def test_multiple_img_tags(self, extractor):
        html = '<img src="a.png"/><p>text</p><img src="b.jpg"/>'
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert len(imgs) == 2

    def test_no_src_img_skipped(self, extractor):
        html = '<img alt="no src"/>'
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert imgs == []

    def test_no_images_returns_empty(self, extractor):
        html = "<p>Just a paragraph.</p>"
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert imgs == []

    def test_position_is_block(self, extractor):
        html = '<img src="x.png"/>'
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert imgs[0].position == "block"

    def test_invalid_dimensions_default_to_minus_one(self, extractor):
        html = '<img src="x.png" width="auto" height="none"/>'
        imgs = extractor.extract(html, DocumentFormat.HTML, DOC_ID, SEC_ID)
        assert imgs[0].width  == -1
        assert imgs[0].height == -1


# ─────────────────────────────────────────────────────────────────────────────
# PDF figure detection
# ─────────────────────────────────────────────────────────────────────────────

class TestPDFImages:

    def test_figure_caption_detected(self, extractor):
        text = "Some text. Figure 1: Sales performance over Q1 2024. More text."
        imgs = extractor.extract(text, DocumentFormat.PDF, DOC_ID, SEC_ID)
        assert len(imgs) >= 1
        assert "Sales performance" in imgs[0].caption

    def test_multiple_figures(self, extractor):
        text = "Figure 1: First chart.\n\nContent.\n\nFigure 2: Second chart.\n"
        imgs = extractor.extract(text, DocumentFormat.PDF, DOC_ID, SEC_ID)
        assert len(imgs) >= 2

    def test_no_figures_returns_empty(self, extractor):
        text = "No figures or images referenced in this text."
        imgs = extractor.extract(text, DocumentFormat.PDF, DOC_ID, SEC_ID)
        assert imgs == []

    def test_fig_abbreviation_detected(self, extractor):
        text = "As shown in Fig. 3: comparison of methods."
        imgs = extractor.extract(text, DocumentFormat.PDF, DOC_ID, SEC_ID)
        assert len(imgs) >= 1


# ─────────────────────────────────────────────────────────────────────────────
# Unsupported formats
# ─────────────────────────────────────────────────────────────────────────────

class TestUnsupportedFormats:

    @pytest.mark.parametrize("fmt", [
        DocumentFormat.TXT, DocumentFormat.JSON, DocumentFormat.YAML,
        DocumentFormat.CSV, DocumentFormat.XML, DocumentFormat.UNKNOWN,
    ])
    def test_unsupported_returns_empty(self, extractor, fmt):
        imgs = extractor.extract("some text", fmt, DOC_ID, SEC_ID)
        assert imgs == []


# ─────────────────────────────────────────────────────────────────────────────
# Never raises
# ─────────────────────────────────────────────────────────────────────────────

class TestNeverRaises:

    @pytest.mark.parametrize("fmt,text", [
        (DocumentFormat.MARKDOWN, "![broken]("),
        (DocumentFormat.HTML,     "< img broken >>"),
        (DocumentFormat.PDF,      "Figure garbage $$$ content"),
    ])
    def test_never_raises(self, extractor, fmt, text):
        try:
            extractor.extract(text, fmt, DOC_ID, SEC_ID)
        except Exception as e:
            pytest.fail(f"extract raised for fmt={fmt}: {e}")

    def test_never_raises_on_empty(self, extractor):
        for fmt in DocumentFormat:
            try:
                extractor.extract("", fmt, DOC_ID, SEC_ID)
            except Exception as e:
                pytest.fail(f"extract raised on empty for fmt={fmt}: {e}")
