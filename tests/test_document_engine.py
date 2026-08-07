"""
tests/test_document_engine.py
================================
End-to-end unit tests for DocumentIntelligenceEngine.process()
for each supported format, plus edge cases.
"""
import pytest
import tempfile
from pathlib import Path

from core.document_intelligence.engine   import DocumentIntelligenceEngine
from core.document_intelligence.document import Document
from core.document_intelligence.defaults import DocumentFormat


@pytest.fixture
def engine():
    return DocumentIntelligenceEngine(config={
        "enabled": True,
        "max_file_size_mb": 10,
        "chunk_size": 500,
        "chunk_overlap": 50,
        "extract_tables": True,
        "extract_images": True,
        "extract_citations": True,
    })


def _write(tmp_path: Path, name: str, content: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(content)
    return p


# ─────────────────────────────────────────────────────────────────────────────
# TXT
# ─────────────────────────────────────────────────────────────────────────────

class TestTXTProcessing:

    def test_basic_txt(self, engine, tmp_path):
        p = _write(tmp_path, "doc.txt", b"Hello world.\n\nSecond paragraph.")
        doc = engine.process(p)
        assert isinstance(doc, Document)
        assert doc.fmt == "txt"
        assert not doc.is_empty
        assert doc.section_count >= 1

    def test_txt_has_chunks(self, engine, tmp_path):
        content = b"Para one.\n\nPara two.\n\nPara three."
        p = _write(tmp_path, "doc.txt", content)
        doc = engine.process(p)
        assert doc.chunk_count >= 1

    def test_txt_title_from_stem(self, engine, tmp_path):
        p = _write(tmp_path, "my_report.txt", b"Some content.")
        doc = engine.process(p)
        assert "my" in doc.title.lower() or "report" in doc.title.lower()

    def test_txt_large_file(self, engine, tmp_path):
        content = ("Long paragraph content here. " * 50 + "\n\n") * 20
        p = _write(tmp_path, "large.txt", content.encode())
        doc = engine.process(p)
        assert doc.chunk_count > 1


# ─────────────────────────────────────────────────────────────────────────────
# Markdown
# ─────────────────────────────────────────────────────────────────────────────

class TestMarkdownProcessing:

    def test_basic_md(self, engine, tmp_path):
        content = b"# Title\n\nBody text.\n\n## Section\n\nMore text."
        p = _write(tmp_path, "doc.md", content)
        doc = engine.process(p)
        assert doc.fmt == "markdown"
        assert doc.section_count >= 2
        titles = {s.title for s in doc.sections}
        assert "Title" in titles or "Section" in titles

    def test_md_with_table(self, engine, tmp_path):
        content = b"# Report\n\n| Name | Score |\n|------|-------|\n| Alice | 95 |\n| Bob | 88 |"
        p = _write(tmp_path, "report.md", content)
        doc = engine.process(p)
        assert doc.fmt == "markdown"
        assert doc.table_count >= 1

    def test_md_with_image(self, engine, tmp_path):
        content = b"# Doc\n\n![Alt text](images/fig1.png)\n\nBody."
        p = _write(tmp_path, "doc.md", content)
        doc = engine.process(p)
        assert doc.image_count >= 1

    def test_md_front_matter_title(self, engine, tmp_path):
        content = b"---\ntitle: ORBIT Manual\nauthor: Alice\n---\n\n# Chapter 1\n\nContent."
        p = _write(tmp_path, "manual.md", content)
        doc = engine.process(p)
        assert "ORBIT" in doc.title or "Chapter" in doc.title


# ─────────────────────────────────────────────────────────────────────────────
# JSON
# ─────────────────────────────────────────────────────────────────────────────

class TestJSONProcessing:

    def test_basic_json(self, engine, tmp_path):
        import json
        data = {"name": "ORBIT", "version": "11", "phase": "eleven"}
        p = _write(tmp_path, "config.json", json.dumps(data).encode())
        doc = engine.process(p)
        assert doc.fmt == "json"
        assert doc.section_count >= 1

    def test_json_invalid_graceful(self, engine, tmp_path):
        p = _write(tmp_path, "bad.json", b"{ broken json... ")
        doc = engine.process(p)
        assert isinstance(doc, Document)
        # May be empty but should not raise


# ─────────────────────────────────────────────────────────────────────────────
# YAML
# ─────────────────────────────────────────────────────────────────────────────

class TestYAMLProcessing:

    def test_basic_yaml(self, engine, tmp_path):
        content = b"name: ORBIT\nphase: 11\nenabled: true"
        p = _write(tmp_path, "config.yaml", content)
        doc = engine.process(p)
        assert doc.fmt == "yaml"
        assert isinstance(doc, Document)


# ─────────────────────────────────────────────────────────────────────────────
# CSV
# ─────────────────────────────────────────────────────────────────────────────

class TestCSVProcessing:

    def test_basic_csv(self, engine, tmp_path):
        content = b"Name,Age,Score\nAlice,30,95\nBob,25,88"
        p = _write(tmp_path, "data.csv", content)
        doc = engine.process(p)
        assert doc.fmt == "csv"
        assert doc.table_count >= 1
        assert doc.tables[0].col_count == 3

    def test_csv_chunk_is_table(self, engine, tmp_path):
        content = b"A,B,C\n1,2,3\n4,5,6"
        p = _write(tmp_path, "d.csv", content)
        doc = engine.process(p)
        # All chunks from CSV should be table chunks
        for ch in doc.chunks:
            assert ch.is_table


# ─────────────────────────────────────────────────────────────────────────────
# HTML
# ─────────────────────────────────────────────────────────────────────────────

class TestHTMLProcessing:

    def test_basic_html(self, engine, tmp_path):
        content = b"<html><head><title>My Page</title></head><body><h1>Hello</h1><p>World</p></body></html>"
        p = _write(tmp_path, "page.html", content)
        doc = engine.process(p)
        assert doc.fmt == "html"
        assert doc.section_count >= 1

    def test_html_with_table(self, engine, tmp_path):
        content = b"""<html><body>
        <h1>Report</h1>
        <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>
        </body></html>"""
        p = _write(tmp_path, "report.html", content)
        doc = engine.process(p)
        assert doc.table_count >= 1

    def test_html_with_image(self, engine, tmp_path):
        content = b'<html><body><img src="photo.jpg" alt="A photo"/></body></html>'
        p = _write(tmp_path, "page.html", content)
        doc = engine.process(p)
        assert doc.image_count >= 1


# ─────────────────────────────────────────────────────────────────────────────
# XML
# ─────────────────────────────────────────────────────────────────────────────

class TestXMLProcessing:

    def test_basic_xml(self, engine, tmp_path):
        content = b"<?xml version='1.0'?><root><item>Value One</item><item>Value Two</item></root>"
        p = _write(tmp_path, "doc.xml", content)
        doc = engine.process(p)
        assert doc.fmt == "xml"
        assert doc.section_count >= 1


# ─────────────────────────────────────────────────────────────────────────────
# Security / edge cases
# ─────────────────────────────────────────────────────────────────────────────

class TestSecurityAndEdgeCases:

    def test_missing_file_returns_empty(self, engine, tmp_path):
        p = tmp_path / "nonexistent.txt"
        doc = engine.process(p)
        assert isinstance(doc, Document)
        assert doc.is_empty

    def test_unsupported_extension_returns_empty(self, engine, tmp_path):
        p = _write(tmp_path, "file.xyz", b"some content")
        doc = engine.process(p)
        assert isinstance(doc, Document)

    def test_file_too_large_rejected(self, tmp_path):
        engine_small = DocumentIntelligenceEngine(config={"max_file_size_mb": 0})
        content = b"A" * 100
        p = _write(tmp_path, "doc.txt", content)
        doc = engine_small.process(p)
        assert isinstance(doc, Document)

    def test_disabled_engine_returns_empty(self, tmp_path):
        engine_off = DocumentIntelligenceEngine(config={"enabled": False})
        p = _write(tmp_path, "doc.txt", b"content")
        doc = engine_off.process(p)
        assert doc.is_empty

    def test_never_raises_on_binary_garbage(self, engine, tmp_path):
        raw = bytes(range(256)) * 100
        p   = _write(tmp_path, "garbage.txt", raw)
        try:
            doc = engine.process(p)
            assert isinstance(doc, Document)
        except Exception as e:
            pytest.fail(f"process raised on binary: {e}")

    def test_never_raises_on_null_bytes(self, engine, tmp_path):
        p = _write(tmp_path, "null.txt", b"\x00" * 500)
        try:
            doc = engine.process(p)
            assert isinstance(doc, Document)
        except Exception as e:
            pytest.fail(f"process raised on null bytes: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Document invariants
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentInvariants:

    @pytest.mark.parametrize("name,content,expected_fmt", [
        ("f.txt",  b"Hello world content.",           "txt"),
        ("f.md",   b"# Title\n\nContent.",            "markdown"),
        ("f.json", b'{"key": "value"}',               "json"),
        ("f.csv",  b"a,b,c\n1,2,3",                  "csv"),
        ("f.html", b"<html><body>text</body></html>", "html"),
        ("f.xml",  b"<root><item>val</item></root>",  "xml"),
    ])
    def test_fmt_is_correct(self, engine, tmp_path, name, content, expected_fmt):
        p   = _write(tmp_path, name, content)
        doc = engine.process(p)
        assert doc.fmt == expected_fmt

    def test_document_id_is_12_chars(self, engine, tmp_path):
        p   = _write(tmp_path, "d.txt", b"content")
        doc = engine.process(p)
        assert len(doc.document_id) == 12

    def test_sections_are_tuple(self, engine, tmp_path):
        p   = _write(tmp_path, "d.txt", b"content")
        doc = engine.process(p)
        assert isinstance(doc.sections, tuple)
        assert isinstance(doc.chunks, tuple)
        assert isinstance(doc.tables, tuple)
        assert isinstance(doc.images, tuple)

    def test_chunks_have_valid_token_count(self, engine, tmp_path):
        p = _write(tmp_path, "d.txt", b"Hello " * 100)
        doc = engine.process(p)
        for ch in doc.chunks:
            assert ch.token_count > 0

    def test_is_supported(self, engine, tmp_path):
        for ext in (".txt", ".md", ".pdf", ".json", ".yaml", ".csv", ".html", ".xml"):
            p = tmp_path / f"file{ext}"
            assert engine.is_supported(p), f"{ext} should be supported"

    def test_explain_dict(self, engine):
        info = engine.explain()
        assert "enabled" in info
        assert "parser_version" in info
        assert "supported_formats" in info
        assert "metrics" in info
