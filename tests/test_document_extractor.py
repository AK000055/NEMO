"""
tests/test_document_extractor.py
==================================
Unit tests for FormatDetector — format detection and text extraction
for all 8 supported formats + unknown.
"""
import io
import json
import pytest
import tempfile
from pathlib import Path

from core.document_intelligence.extractor import FormatDetector
from core.document_intelligence.defaults  import DocumentFormat


@pytest.fixture
def fd():
    return FormatDetector()


def _write(tmp_path: Path, name: str, content: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(content)
    return p


# ─────────────────────────────────────────────────────────────────────────────
# detect_format
# ─────────────────────────────────────────────────────────────────────────────

class TestDetectFormat:

    def test_txt_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.txt", b"hello")
        assert fd.detect_format(p, b"hello") == DocumentFormat.TXT

    def test_md_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.md", b"# Title")
        assert fd.detect_format(p, b"# Title") == DocumentFormat.MARKDOWN

    def test_pdf_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.pdf", b"%PDF-1.4 content")
        assert fd.detect_format(p, b"%PDF-1.4") == DocumentFormat.PDF

    def test_json_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.json", b'{"a":1}')
        assert fd.detect_format(p, b'{"a":1}') == DocumentFormat.JSON

    def test_yaml_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.yaml", b"key: value")
        assert fd.detect_format(p, b"key: value") == DocumentFormat.YAML

    def test_yml_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.yml", b"key: value")
        assert fd.detect_format(p, b"key: value") == DocumentFormat.YAML

    def test_csv_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "data.csv", b"a,b,c\n1,2,3")
        assert fd.detect_format(p, b"a,b,c") == DocumentFormat.CSV

    def test_html_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "page.html", b"<html><body></body></html>")
        assert fd.detect_format(p, b"<html>") == DocumentFormat.HTML

    def test_htm_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "page.htm", b"<html></html>")
        assert fd.detect_format(p, b"<html>") == DocumentFormat.HTML

    def test_xml_by_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.xml", b"<?xml version='1.0'?><root/>")
        assert fd.detect_format(p, b"<?xml") == DocumentFormat.XML

    def test_unknown_extension(self, fd, tmp_path):
        p = _write(tmp_path, "doc.xyz", b"random content")
        assert fd.detect_format(p, b"random content") == DocumentFormat.UNKNOWN

    def test_pdf_magic_fallback(self, fd, tmp_path):
        # File has no extension but starts with %PDF
        p = _write(tmp_path, "doc_noext", b"%PDF-1.4 some content")
        assert fd.detect_format(p, b"%PDF-1.4") == DocumentFormat.PDF


# ─────────────────────────────────────────────────────────────────────────────
# detect_and_extract
# ─────────────────────────────────────────────────────────────────────────────

class TestDetectAndExtract:

    def test_txt_extract(self, fd, tmp_path):
        content = "Hello world from a text file."
        p = _write(tmp_path, "doc.txt", content.encode())
        text, fmt = fd.detect_and_extract(p, content.encode())
        assert fmt == DocumentFormat.TXT
        assert "Hello world" in text

    def test_md_extract(self, fd, tmp_path):
        content = "# Title\n\nSome body text here."
        p = _write(tmp_path, "doc.md", content.encode())
        text, fmt = fd.detect_and_extract(p, content.encode())
        assert fmt == DocumentFormat.MARKDOWN
        assert "Title" in text

    def test_json_extract_valid(self, fd, tmp_path):
        data = {"name": "ORBIT", "version": "1.0"}
        raw  = json.dumps(data).encode()
        p    = _write(tmp_path, "data.json", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.JSON
        assert "ORBIT" in text

    def test_json_extract_invalid_fallback(self, fd, tmp_path):
        raw = b"{ bad json ..."
        p   = _write(tmp_path, "bad.json", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.JSON
        # Should not raise; may return raw text

    def test_csv_extract(self, fd, tmp_path):
        raw = b"name,age\nAlice,30\nBob,25"
        p   = _write(tmp_path, "data.csv", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.CSV
        assert "Alice" in text
        assert "Bob" in text

    def test_html_extract_strips_tags(self, fd, tmp_path):
        raw = b"<html><head><title>T</title></head><body><p>Hello World</p></body></html>"
        p   = _write(tmp_path, "page.html", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.HTML
        assert "Hello World" in text
        assert "<html>" not in text

    def test_xml_extract(self, fd, tmp_path):
        raw = b"<?xml version='1.0'?><root><item>Value</item></root>"
        p   = _write(tmp_path, "doc.xml", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.XML
        assert "Value" in text

    def test_unknown_returns_empty(self, fd, tmp_path):
        raw = b"binary gibberish \x00\x01\x02"
        p   = _write(tmp_path, "doc.xyz", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.UNKNOWN
        assert text == ""

    def test_never_raises_on_malformed(self, fd, tmp_path):
        """detect_and_extract must never raise."""
        raw = b"\x00" * 1000
        p   = _write(tmp_path, "malformed.html", raw)
        try:
            text, fmt = fd.detect_and_extract(p, raw)
        except Exception as e:
            pytest.fail(f"detect_and_extract raised: {e}")

    def test_pdf_extract_returns_string(self, fd, tmp_path):
        """PDF extraction should return a string (possibly empty) — never raise."""
        raw = b"%PDF-1.4\n1 0 obj\n<</Type /Catalog>>\nendobj\n"
        p   = _write(tmp_path, "doc.pdf", raw)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.PDF
        assert isinstance(text, str)

    def test_yaml_extract_fallback_no_pyyaml(self, fd, tmp_path, monkeypatch):
        """YAML extraction falls back to raw text if yaml import fails."""
        raw = b"key: value\nother: 42"
        p   = _write(tmp_path, "doc.yaml", raw)
        # Force ImportError on yaml
        import builtins
        real_import = builtins.__import__
        def mock_import(name, *args, **kwargs):
            if name == "yaml":
                raise ImportError("no yaml")
            return real_import(name, *args, **kwargs)
        monkeypatch.setattr(builtins, "__import__", mock_import)
        text, fmt = fd.detect_and_extract(p, raw)
        assert fmt == DocumentFormat.YAML
        assert isinstance(text, str)
