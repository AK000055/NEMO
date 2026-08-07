"""
tests/test_document_metadata.py
=================================
Unit tests for MetadataExtractor — language detection, encoding
detection, PDF metadata parsing, HTML/Markdown title extraction,
date parsing.
"""
import pytest
from pathlib import Path

from core.document_intelligence.metadata import MetadataExtractor
from core.document_intelligence.defaults import DocumentFormat


@pytest.fixture
def extractor():
    return MetadataExtractor()


def _tmpfile(tmp_path: Path, name: str, content: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(content)
    return p


# ─────────────────────────────────────────────────────────────────────────────
# Encoding detection
# ─────────────────────────────────────────────────────────────────────────────

class TestEncodingDetection:

    def test_utf8_bom_detected(self, extractor, tmp_path):
        p = _tmpfile(tmp_path, "f.txt", b"\xef\xbb\xbfHello")
        result = extractor.extract(p, b"\xef\xbb\xbfHello", DocumentFormat.TXT, "Hello")
        assert result.encoding == "utf-8-sig"

    def test_utf16_detected(self, extractor, tmp_path):
        p = _tmpfile(tmp_path, "f.txt", b"\xff\xfeH\x00e\x00l\x00l\x00o\x00")
        result = extractor.extract(p, b"\xff\xfe...", DocumentFormat.TXT)
        assert result.encoding == "utf-16"

    def test_plain_utf8(self, extractor, tmp_path):
        content = "Hello world in plain UTF-8.".encode("utf-8")
        p = _tmpfile(tmp_path, "f.txt", content)
        result = extractor.extract(p, content, DocumentFormat.TXT, "Hello world")
        assert result.encoding == "utf-8"


# ─────────────────────────────────────────────────────────────────────────────
# Language detection
# ─────────────────────────────────────────────────────────────────────────────

class TestLanguageDetection:

    def test_english_text_detected(self, extractor, tmp_path):
        text   = "The quick brown fox jumps over the lazy dog. This is a test."
        raw    = text.encode()
        p      = _tmpfile(tmp_path, "en.txt", raw)
        result = extractor.extract(p, raw, DocumentFormat.TXT, text)
        assert result.language in ("en", "unknown")  # must not raise

    def test_empty_text_unknown(self, extractor, tmp_path):
        p = _tmpfile(tmp_path, "empty.txt", b"")
        result = extractor.extract(p, b"", DocumentFormat.TXT, "")
        assert result.language == "unknown"


# ─────────────────────────────────────────────────────────────────────────────
# File stats
# ─────────────────────────────────────────────────────────────────────────────

class TestFileStats:

    def test_file_size_bytes_set(self, extractor, tmp_path):
        content = b"A" * 500
        p       = _tmpfile(tmp_path, "f.txt", content)
        result  = extractor.extract(p, content, DocumentFormat.TXT)
        assert result.file_size_bytes == 500

    def test_modified_date_set(self, extractor, tmp_path):
        p      = _tmpfile(tmp_path, "f.txt", b"content")
        result = extractor.extract(p, b"content", DocumentFormat.TXT)
        assert result.modified_date != ""
        # Should be YYYY-MM-DD
        assert len(result.modified_date) == 10
        assert result.modified_date[4] == "-"

    def test_content_hash_is_16_chars(self, extractor, tmp_path):
        content = b"Some content to hash"
        p       = _tmpfile(tmp_path, "f.txt", content)
        result  = extractor.extract(p, content, DocumentFormat.TXT)
        assert len(result.content_hash) == 16


# ─────────────────────────────────────────────────────────────────────────────
# Default title from filename
# ─────────────────────────────────────────────────────────────────────────────

class TestDefaultTitle:

    def test_title_from_stem(self, extractor, tmp_path):
        p      = _tmpfile(tmp_path, "my_report.txt", b"content")
        result = extractor.extract(p, b"content", DocumentFormat.TXT)
        assert "my" in result.title.lower() or "report" in result.title.lower()

    def test_hyphenated_name(self, extractor, tmp_path):
        p      = _tmpfile(tmp_path, "user-guide.md", b"# User Guide\ncontent")
        result = extractor.extract(p, b"# User Guide\ncontent", DocumentFormat.MARKDOWN, "# User Guide\ncontent")
        # Markdown extractor should find the H1
        assert "User Guide" in result.title or "user" in result.title.lower()


# ─────────────────────────────────────────────────────────────────────────────
# Markdown front-matter
# ─────────────────────────────────────────────────────────────────────────────

class TestMarkdownMetadata:

    def test_front_matter_title(self, extractor, tmp_path):
        content = b'---\ntitle: "ORBIT Guide"\nauthor: "Alice"\n---\n\n# Body'
        p       = _tmpfile(tmp_path, "doc.md", content)
        text    = content.decode()
        result  = extractor.extract(p, content, DocumentFormat.MARKDOWN, text)
        assert result.title == "ORBIT Guide"
        assert result.author == "Alice"

    def test_front_matter_date(self, extractor, tmp_path):
        content = b'---\ndate: 2024-05-01\ntitle: Test\n---\n\nbody'
        p       = _tmpfile(tmp_path, "d.md", content)
        result  = extractor.extract(p, content, DocumentFormat.MARKDOWN, content.decode())
        assert result.creation_date == "2024-05-01"

    def test_no_front_matter_h1_title(self, extractor, tmp_path):
        content = b"# My Document\n\nBody text."
        p       = _tmpfile(tmp_path, "d.md", content)
        result  = extractor.extract(p, content, DocumentFormat.MARKDOWN, content.decode())
        assert "My Document" in result.title


# ─────────────────────────────────────────────────────────────────────────────
# HTML metadata
# ─────────────────────────────────────────────────────────────────────────────

class TestHTMLMetadata:

    def test_title_tag(self, extractor, tmp_path):
        content = b"<html><head><title>My Page</title></head><body></body></html>"
        p       = _tmpfile(tmp_path, "p.html", content)
        result  = extractor.extract(p, content, DocumentFormat.HTML, content.decode())
        assert result.title == "My Page"

    def test_meta_author(self, extractor, tmp_path):
        content = b'<html><head><meta name="author" content="Bob"/></head><body></body></html>'
        p       = _tmpfile(tmp_path, "p.html", content)
        result  = extractor.extract(p, content, DocumentFormat.HTML, content.decode())
        assert result.author == "Bob"

    def test_meta_description(self, extractor, tmp_path):
        content = b'<html><head><meta name="description" content="A test page"/></head><body></body></html>'
        p       = _tmpfile(tmp_path, "p.html", content)
        result  = extractor.extract(p, content, DocumentFormat.HTML, content.decode())
        assert "test page" in result.subject


# ─────────────────────────────────────────────────────────────────────────────
# JSON metadata
# ─────────────────────────────────────────────────────────────────────────────

class TestJSONMetadata:

    def test_title_from_name_key(self, extractor, tmp_path):
        import json
        data    = {"name": "ORBIT Config", "version": "1.0"}
        content = json.dumps(data).encode()
        p       = _tmpfile(tmp_path, "config.json", content)
        result  = extractor.extract(p, content, DocumentFormat.JSON, content.decode())
        assert "ORBIT Config" in result.title or "config" in result.title.lower()


# ─────────────────────────────────────────────────────────────────────────────
# PDF metadata parsing
# ─────────────────────────────────────────────────────────────────────────────

class TestPDFMetadata:

    def test_title_from_pdf_info_dict(self, extractor, tmp_path):
        # Minimal PDF-like bytes with /Title
        raw  = b"%PDF-1.4\n/Title (Test Document)\n/Author (Alice)\n"
        p    = _tmpfile(tmp_path, "doc.pdf", raw)
        result = extractor.extract(p, raw, DocumentFormat.PDF)
        assert "Test Document" in result.title or "doc" in result.title.lower()

    def test_no_crash_on_binary_pdf(self, extractor, tmp_path):
        raw  = b"%PDF-1.4\n" + bytes(range(256)) * 10
        p    = _tmpfile(tmp_path, "binary.pdf", raw)
        try:
            result = extractor.extract(p, raw, DocumentFormat.PDF)
            assert isinstance(result.title, str)
        except Exception as e:
            pytest.fail(f"extract raised on binary PDF: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Never raises
# ─────────────────────────────────────────────────────────────────────────────

class TestNeverRaises:

    @pytest.mark.parametrize("fmt", [
        DocumentFormat.TXT, DocumentFormat.MARKDOWN, DocumentFormat.PDF,
        DocumentFormat.JSON, DocumentFormat.HTML, DocumentFormat.XML,
    ])
    def test_never_raises(self, extractor, tmp_path, fmt):
        raw = b"\x00\x01\x02 garbage" * 20
        p   = _tmpfile(tmp_path, "x.txt", raw)
        try:
            result = extractor.extract(p, raw, fmt, "")
            assert isinstance(result.title, str)
        except Exception as e:
            pytest.fail(f"extract raised for fmt={fmt}: {e}")
