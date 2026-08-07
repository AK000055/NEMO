"""
tests/test_document_bridge.py
================================
Unit tests for DocumentToEvidenceAdapter — Document → EvidenceItem[]
conversion, metadata stamps, state=RAW, confidence, authority.
"""
import pytest
from pathlib import Path

from core.document_intelligence.bridge   import DocumentToEvidenceAdapter
from core.document_intelligence.document import (
    Document, DocumentSection, DocumentChunk, DocumentCitation,
)
from core.knowledge.package import KnowledgeState
from core.knowledge.defaults import KnowledgeSource


DOC_ID = "bridgedoc1"


def _make_section(title: str, content: str, i: int = 0) -> DocumentSection:
    sid = DocumentSection.make_id(DOC_ID, title, i * 100)
    return DocumentSection(
        section_id=sid, title=title, level=1, content=content,
        start_offset=i * 100, end_offset=i * 100 + len(content),
        page=1, parent_id="",
    )


def _make_chunk(section: DocumentSection, index: int = 0,
                is_table=False, is_code=False, is_list=False) -> DocumentChunk:
    cid = DocumentChunk.make_id(DOC_ID, section.section_id, index)
    return DocumentChunk(
        chunk_id=cid, document_id=DOC_ID, section_id=section.section_id,
        section_title=section.title, content=section.content[:200],
        page=1, chunk_index=index, token_count=50,
        is_table=is_table, is_code=is_code, is_list=is_list,
        citation=f"file:///doc.txt#page=1",
    )


def _make_doc(
    sections=None, chunks=None, tables=(), images=(), citations=(),
    author="Alice", modified_date="2024-06-01",
) -> Document:
    secs = sections or (_make_section("Intro", "Introduction content."),)
    chks = chunks or tuple(_make_chunk(s, i) for i, s in enumerate(secs))
    return Document(
        document_id=DOC_ID, title="Test Doc", author=author,
        subject="Testing", creation_date="2024-01-01",
        modified_date=modified_date, language="en",
        page_count=2, mime_type="text/plain", fmt="txt",
        sections=secs, tables=tables, images=images,
        citations=citations, chunks=chks,
        metadata={"parser_version": "1.0", "extraction_quality": "full"},
        content_hash="abc123",
    )


@pytest.fixture
def adapter():
    return DocumentToEvidenceAdapter()


# ─────────────────────────────────────────────────────────────────────────────
# Basic conversion
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeBasic:

    def test_one_chunk_one_item(self, adapter):
        doc = _make_doc()
        items = adapter.convert(doc)
        assert len(items) == 1

    def test_multiple_chunks_multiple_items(self, adapter):
        secs = tuple(_make_section(f"Sec{i}", f"Content {i}.", i) for i in range(4))
        chks = tuple(_make_chunk(s, i) for i, s in enumerate(secs))
        doc  = _make_doc(sections=secs, chunks=chks)
        items = adapter.convert(doc)
        assert len(items) == 4

    def test_empty_document_returns_empty(self, adapter):
        doc   = Document.empty("empty.txt")
        items = adapter.convert(doc)
        assert items == []

    def test_empty_chunk_content_skipped(self, adapter):
        sec = _make_section("Sec", "Valid content.")
        empty_chunk = DocumentChunk(
            chunk_id="c_empty", document_id=DOC_ID, section_id=sec.section_id,
            section_title=sec.title, content="",
            page=1, chunk_index=0, token_count=0,
            is_table=False, is_code=False, is_list=False, citation="",
        )
        doc = _make_doc(sections=(sec,), chunks=(empty_chunk,))
        items = adapter.convert(doc)
        assert items == []


# ─────────────────────────────────────────────────────────────────────────────
# State and source
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeState:

    def test_state_is_raw(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert item.state == KnowledgeState.RAW

    def test_source_is_document(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert item.source == KnowledgeSource.DOCUMENT


# ─────────────────────────────────────────────────────────────────────────────
# Metadata stamps
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeMetadata:

    def test_document_id_in_metadata(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert item.metadata["document_id"] == DOC_ID

    def test_chunk_id_in_metadata(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert "chunk_id" in item.metadata
            assert isinstance(item.metadata["chunk_id"], str)

    def test_format_in_metadata(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert item.metadata["format"] == "txt"

    def test_parser_version_in_metadata(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert item.metadata["parser_version"] == "1.0"

    def test_is_table_flag_propagated(self, adapter):
        sec   = _make_section("Data", "| A | B |\n|---|---|\n| 1 | 2 |")
        chunk = _make_chunk(sec, 0, is_table=True)
        doc   = _make_doc(sections=(sec,), chunks=(chunk,))
        items = adapter.convert(doc)
        assert len(items) == 1
        assert items[0].metadata["is_table"] is True

    def test_is_code_flag_propagated(self, adapter):
        sec   = _make_section("Code", "```python\nprint('hi')\n```")
        chunk = _make_chunk(sec, 0, is_code=True)
        doc   = _make_doc(sections=(sec,), chunks=(chunk,))
        items = adapter.convert(doc)
        assert items[0].metadata["is_code"] is True

    def test_language_in_metadata(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert "language" in item.metadata

    def test_author_in_metadata(self, adapter):
        doc   = _make_doc(author="Bob")
        items = adapter.convert(doc)
        for item in items:
            assert item.metadata["author"] == "Bob"


# ─────────────────────────────────────────────────────────────────────────────
# Title format
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeTitle:

    def test_title_includes_doc_title(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert "Test Doc" in item.title

    def test_title_includes_section_name_when_present(self, adapter):
        sec   = _make_section("Introduction", "Content.")
        chunk = _make_chunk(sec, 0)
        doc   = _make_doc(sections=(sec,), chunks=(chunk,))
        items = adapter.convert(doc)
        assert "Introduction" in items[0].title

    def test_title_max_length(self, adapter):
        sec   = _make_section("A" * 300, "Content.")
        chunk = _make_chunk(sec, 0)
        doc   = _make_doc(sections=(sec,), chunks=(chunk,))
        items = adapter.convert(doc)
        assert len(items[0].title) <= 300


# ─────────────────────────────────────────────────────────────────────────────
# Scores
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeScores:

    def test_confidence_in_range(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert 0.0 <= item.confidence <= 1.0

    def test_authority_in_range(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert 0.0 <= item.authority_score <= 1.0

    def test_recency_in_range(self, adapter):
        doc   = _make_doc()
        items = adapter.convert(doc)
        for item in items:
            assert 0.0 <= item.recency_score <= 1.0

    def test_author_raises_authority(self, adapter):
        doc_with    = _make_doc(author="Alice")
        doc_without = _make_doc(author="")
        items_with    = adapter.convert(doc_with)
        items_without = adapter.convert(doc_without)
        assert items_with[0].authority_score >= items_without[0].authority_score

    def test_table_has_higher_confidence(self, adapter):
        sec   = _make_section("Table", "| A | B |\n|---|---|\n| 1 | 2 |")
        chunk_table = _make_chunk(sec, 0, is_table=True)
        sec2  = _make_section("Text", "Some regular text.")
        chunk_text  = _make_chunk(sec2, 0, is_table=False)
        doc_table = _make_doc(sections=(sec,),  chunks=(chunk_table,))
        doc_text  = _make_doc(sections=(sec2,), chunks=(chunk_text,))
        items_table = adapter.convert(doc_table)
        items_text  = adapter.convert(doc_text)
        assert items_table[0].confidence >= items_text[0].confidence


# ─────────────────────────────────────────────────────────────────────────────
# Fallback: section-based conversion
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeSectionFallback:

    def test_no_chunks_uses_sections(self, adapter):
        sec = _make_section("Section", "Section content goes here.")
        doc = Document(
            document_id=DOC_ID, title="Fallback Doc", author="",
            subject="", creation_date="", modified_date="2024-01-01",
            language="en", page_count=-1, mime_type="text/plain", fmt="txt",
            sections=(sec,), tables=(), images=(), citations=(),
            chunks=(),
            metadata={}, content_hash="xyz",
        )
        items = adapter.convert(doc)
        assert len(items) == 1
        assert "Section" in items[0].title or "Fallback" in items[0].title

    def test_section_content_appears_in_evidence(self, adapter):
        sec = _make_section("Body", "The important research finding here.")
        doc = Document(
            document_id=DOC_ID, title="Paper", author="",
            subject="", creation_date="", modified_date="",
            language="en", page_count=-1, mime_type="text/plain", fmt="txt",
            sections=(sec,), tables=(), images=(), citations=(),
            chunks=(),
            metadata={}, content_hash="",
        )
        items = adapter.convert(doc)
        assert any("research finding" in item.content for item in items)


# ─────────────────────────────────────────────────────────────────────────────
# Never raises
# ─────────────────────────────────────────────────────────────────────────────

class TestBridgeNeverRaises:

    def test_never_raises_on_empty_doc(self, adapter):
        try:
            items = adapter.convert(Document.empty("x.txt"))
            assert items == []
        except Exception as e:
            pytest.fail(f"convert raised on empty doc: {e}")

    def test_path_arg_accepted(self, adapter):
        doc   = _make_doc()
        try:
            items = adapter.convert(doc, path=Path("/some/fake/path.txt"))
            assert isinstance(items, list)
        except Exception as e:
            pytest.fail(f"convert raised with path arg: {e}")
