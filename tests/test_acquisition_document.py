"""
tests/test_acquisition_document.py
=====================================
Tests for LocalDocumentAdapter: format parsing, size limits, search path guards,
metadata stamping, never-raises guarantee.
"""
import json
import os
import pytest
import tempfile
from pathlib import Path
from core.knowledge.adapters.document import LocalDocumentAdapter
from core.knowledge.defaults           import KnowledgeSource
from core.knowledge.package            import KnowledgeState


def _adapter(tmp_dir: str, **extra) -> LocalDocumentAdapter:
    cfg = {
        "document_search_paths": [tmp_dir],
        "enabled": True,
        **extra,
    }
    return LocalDocumentAdapter(config=cfg)


def _write(tmp_dir: str, filename: str, content) -> Path:
    p = Path(tmp_dir) / filename
    if isinstance(content, bytes):
        p.write_bytes(content)
    else:
        p.write_text(content, encoding="utf-8")
    return p


class TestLocalDocumentAdapterBasics:
    def test_disabled_without_search_paths(self):
        a = LocalDocumentAdapter(config={})
        assert a.enabled is False

    def test_disabled_acquire_returns_empty(self):
        a = LocalDocumentAdapter(config={})
        result = a.acquire("goal", None)
        assert result == []

    def test_source_name(self):
        assert LocalDocumentAdapter.source_name == KnowledgeSource.DOCUMENT.value

    def test_priority_non_zero(self):
        assert LocalDocumentAdapter.priority > 0

    def test_health_check_false_without_path(self):
        a = LocalDocumentAdapter(config={})
        assert a.health_check() is False

    def test_health_check_true_with_valid_path(self, tmp_path):
        a = _adapter(str(tmp_path))
        assert a.health_check() is True


class TestLocalDocumentAdapterTextParsing:
    def test_parse_txt_file(self, tmp_path):
        _write(str(tmp_path), "notes.txt", "This is test content")
        a = _adapter(str(tmp_path))
        items = a.acquire("notes", None)
        assert len(items) >= 1
        assert items[0].state == KnowledgeState.RAW
        assert items[0].source == KnowledgeSource.DOCUMENT

    def test_parse_md_file(self, tmp_path):
        _write(str(tmp_path), "readme.md", "# Heading\nContent here")
        a = _adapter(str(tmp_path))
        items = a.acquire("readme", None)
        assert len(items) >= 1

    def test_parse_json_file(self, tmp_path):
        content = json.dumps({"key": "value", "number": 42})
        _write(str(tmp_path), "data.json", content)
        a = _adapter(str(tmp_path))
        items = a.acquire("data", None)
        assert len(items) >= 1
        assert "key" in items[0].content or "number" in items[0].content

    def test_parse_csv_file(self, tmp_path):
        _write(str(tmp_path), "table.csv", "col1,col2\nval1,val2\nval3,val4")
        a = _adapter(str(tmp_path))
        items = a.acquire("table", None)
        assert len(items) >= 1

    def test_parse_pdf_meta_only(self, tmp_path):
        # Write minimal PDF bytes (magic bytes only)
        _write(str(tmp_path), "doc.pdf", b"%PDF-1.4\n%%EOF")
        a = _adapter(str(tmp_path))
        items = a.acquire("doc", None)
        # Either 0 (empty content) or 1 (metadata)
        assert isinstance(items, list)


class TestLocalDocumentAdapterMetadataFields:
    def test_metadata_fields_present(self, tmp_path):
        _write(str(tmp_path), "info.txt", "some content")
        a = _adapter(str(tmp_path))
        items = a.acquire("info", None)
        assert len(items) >= 1
        m = items[0].metadata
        assert "adapter_name"   in m
        assert "source_uri"     in m
        assert "content_hash"   in m
        assert "version"        in m

    def test_adapter_name_value(self, tmp_path):
        _write(str(tmp_path), "info.txt", "content")
        a = _adapter(str(tmp_path))
        items = a.acquire("info", None)
        assert items[0].metadata["adapter_name"] == "LocalDocumentAdapter"

    def test_source_uri_contains_path(self, tmp_path):
        _write(str(tmp_path), "doc.txt", "content")
        a = _adapter(str(tmp_path))
        items = a.acquire("doc", None)
        assert "doc.txt" in items[0].metadata["source_uri"]


class TestLocalDocumentAdapterLimits:
    def test_max_documents_respected(self, tmp_path):
        for i in range(10):
            _write(str(tmp_path), f"file{i}.txt", f"content {i}")
        a = _adapter(str(tmp_path), max_documents_per_call=3)
        items = a.acquire("file", None)
        assert len(items) <= 3

    def test_max_size_kb_respected(self, tmp_path):
        big_content = "x" * 600_000  # 600 KB
        _write(str(tmp_path), "big.txt", big_content)
        a = _adapter(str(tmp_path), max_document_size_kb=500)
        items = a.acquire("big", None)
        assert len(items) == 0

    def test_nonexistent_search_path_returns_empty(self):
        a = LocalDocumentAdapter(config={
            "document_search_paths": ["/nonexistent/path/xyz"],
            "enabled": True,
        })
        items = a.acquire("test", None)
        assert items == []


class TestLocalDocumentAdapterNeverRaises:
    def test_empty_goal_returns_list(self, tmp_path):
        a = _adapter(str(tmp_path))
        result = a.acquire("", None)
        assert isinstance(result, list)

    def test_runtime_none_returns_list(self, tmp_path):
        a = _adapter(str(tmp_path))
        result = a.acquire("test", None)
        assert isinstance(result, list)

    def test_corrupted_json_returns_empty(self, tmp_path):
        _write(str(tmp_path), "bad.json", "{invalid json}")
        a = _adapter(str(tmp_path))
        items = a.acquire("bad", None)
        # Should not raise; may return 0 items
        assert isinstance(items, list)
