"""
tests/test_acquisition_files.py
==================================
Tests for LocalFileAdapter: file search, keyword matching, evidence fields,
metadata stamping, max_files limit, never-raises.
"""
import os
import pytest
from pathlib import Path
from core.knowledge.adapters.files import LocalFileAdapter
from core.knowledge.defaults        import KnowledgeSource
from core.knowledge.package         import KnowledgeState


def _adapter(tmp_dir: str, **extra) -> LocalFileAdapter:
    cfg = {
        "file_search_paths": [tmp_dir],
        "enabled": True,
        **extra,
    }
    return LocalFileAdapter(config=cfg)


def _write(tmp_dir: str, filename: str, content: str = "x") -> Path:
    p = Path(tmp_dir) / filename
    p.write_text(content, encoding="utf-8")
    return p


class TestLocalFileAdapterBasics:
    def test_disabled_without_search_paths(self):
        a = LocalFileAdapter(config={})
        assert a.enabled is False

    def test_disabled_acquire_returns_empty(self):
        a = LocalFileAdapter(config={})
        assert a.acquire("goal", None) == []

    def test_source_name(self):
        assert LocalFileAdapter.source_name == KnowledgeSource.LOCAL_FILES.value

    def test_priority_non_zero(self):
        assert LocalFileAdapter.priority > 0

    def test_health_check_false_without_paths(self):
        a = LocalFileAdapter(config={})
        assert a.health_check() is False

    def test_health_check_true_with_valid_path(self, tmp_path):
        a = _adapter(str(tmp_path))
        assert a.health_check() is True


class TestLocalFileAdapterSearch:
    def test_finds_file_by_keyword(self, tmp_path):
        _write(str(tmp_path), "config.txt", "key=value")
        a    = _adapter(str(tmp_path))
        items = a.acquire("config", None)
        assert len(items) >= 1
        assert any("config" in item.title for item in items)

    def test_no_match_returns_empty(self, tmp_path):
        _write(str(tmp_path), "readme.txt", "hello")
        a    = _adapter(str(tmp_path))
        items = a.acquire("zzz_no_match_keyword", None)
        assert len(items) == 0

    def test_max_files_respected(self, tmp_path):
        for i in range(20):
            _write(str(tmp_path), f"file{i}.txt", "x")
        a    = _adapter(str(tmp_path), max_files_per_call=5)
        items = a.acquire("file", None)
        assert len(items) <= 5


class TestLocalFileAdapterEvidenceFields:
    def test_evidence_state_raw(self, tmp_path):
        _write(str(tmp_path), "data.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("data", None)
        assert all(item.state == KnowledgeState.RAW for item in items)

    def test_evidence_source_local_files(self, tmp_path):
        _write(str(tmp_path), "file.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("file", None)
        assert all(item.source == KnowledgeSource.LOCAL_FILES for item in items)

    def test_evidence_content_has_filename(self, tmp_path):
        _write(str(tmp_path), "myfile.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("myfile", None)
        assert len(items) >= 1
        assert "myfile.txt" in items[0].content

    def test_evidence_confidence_in_range(self, tmp_path):
        _write(str(tmp_path), "notes.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("notes", None)
        for item in items:
            assert 0.0 <= item.confidence <= 1.0

    def test_evidence_recency_in_range(self, tmp_path):
        _write(str(tmp_path), "notes.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("notes", None)
        for item in items:
            assert 0.0 <= item.recency_score <= 1.0


class TestLocalFileAdapterMetadataFields:
    def test_metadata_fields_present(self, tmp_path):
        _write(str(tmp_path), "info.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("info", None)
        assert len(items) >= 1
        m = items[0].metadata
        assert "adapter_name"   in m
        assert "source_uri"     in m
        assert "content_hash"   in m
        assert "version"        in m

    def test_adapter_name_value(self, tmp_path):
        _write(str(tmp_path), "info.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("info", None)
        assert items[0].metadata["adapter_name"] == "LocalFileAdapter"

    def test_source_uri_contains_filename(self, tmp_path):
        _write(str(tmp_path), "test.txt", "data")
        a    = _adapter(str(tmp_path))
        items = a.acquire("test", None)
        assert "test.txt" in items[0].metadata["source_uri"]

    def test_no_secrets_in_metadata(self, tmp_path):
        _write(str(tmp_path), "file.txt", "content")
        a    = _adapter(str(tmp_path))
        items = a.acquire("file", None)
        if items:
            # Only check values (not keys or paths which contain test dir names)
            m = items[0].metadata
            for key, val in m.items():
                if key in ("source_uri", "content_hash", "adapter_name", "version",
                           "file_extension", "file_size_bytes", "file_modified",
                           "acquisition_time_ms"):
                    continue  # structural fields — skip path checks
                val_str = str(val).lower()
                for word in ("password", "api_key", "token", "bearer"):
                    assert word not in val_str, f"Secret '{word}' found in {key}={val}"


class TestLocalFileAdapterNeverRaises:
    def test_empty_goal(self, tmp_path):
        a = _adapter(str(tmp_path))
        # Empty keyword list means all files match (no filter applied)
        result = a.acquire("", None)
        assert isinstance(result, list)

    def test_nonexistent_path(self):
        a = LocalFileAdapter(config={
            "file_search_paths": ["/nonexistent/path/xyz"],
            "enabled": True,
        })
        result = a.acquire("test", None)
        assert result == []

    def test_runtime_none(self, tmp_path):
        a    = _adapter(str(tmp_path))
        result = a.acquire("test", None)
        assert isinstance(result, list)

    def test_text_preview_small_file(self, tmp_path):
        _write(str(tmp_path), "small.py", "def foo():\n    pass")
        a    = _adapter(str(tmp_path))
        items = a.acquire("small", None)
        assert isinstance(items, list)

    def test_binary_file_no_crash(self, tmp_path):
        p = Path(tmp_path) / "binary.bin"
        p.write_bytes(bytes(range(256)))
        a    = _adapter(str(tmp_path))
        result = a.acquire("binary", None)
        assert isinstance(result, list)
