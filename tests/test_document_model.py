"""
tests/test_document_model.py
==============================
Unit tests for Document, DocumentSection, DocumentTable,
DocumentImage, DocumentCitation, DocumentChunk.

All objects are immutable frozen dataclasses — tests verify:
- Construction succeeds with valid data
- Immutability (cannot mutate after creation)
- to_dict() produces correct JSON-serialisable output
- make_id() produces stable deterministic IDs
- Document.empty() produces a valid empty document
"""
import pytest
from core.document_intelligence.document import (
    Document, DocumentSection, DocumentTable,
    DocumentImage, DocumentCitation, DocumentChunk,
)


# ─────────────────────────────────────────────────────────────────────────────
# DocumentSection
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentSection:

    def _make(self, title="Introduction", level=1) -> DocumentSection:
        sid = DocumentSection.make_id("doc1", title, 0)
        return DocumentSection(
            section_id   = sid,
            title        = title,
            level        = level,
            content      = "This is the content of the section.",
            start_offset = 0,
            end_offset   = 36,
            page         = 1,
            parent_id    = "",
        )

    def test_construction(self):
        s = self._make()
        assert s.title == "Introduction"
        assert s.level == 1
        assert s.page == 1

    def test_immutability(self):
        s = self._make()
        with pytest.raises((AttributeError, TypeError)):
            s.title = "Changed"  # type: ignore[misc]

    def test_to_dict_keys(self):
        s = self._make()
        d = s.to_dict()
        for key in ("section_id", "title", "level", "content", "start_offset",
                    "end_offset", "page", "parent_id"):
            assert key in d

    def test_to_dict_content_truncated(self):
        long_content = "x" * 1000
        sid = DocumentSection.make_id("doc1", "T", 0)
        s = DocumentSection(
            section_id="sid", title="T", level=1, content=long_content,
            start_offset=0, end_offset=1000, page=-1, parent_id="",
        )
        d = s.to_dict()
        assert len(d["content"]) <= 500

    def test_make_id_deterministic(self):
        id1 = DocumentSection.make_id("doc1", "Intro", 0)
        id2 = DocumentSection.make_id("doc1", "Intro", 0)
        id3 = DocumentSection.make_id("doc1", "Intro", 5)
        assert id1 == id2
        assert id1 != id3
        assert len(id1) == 12


# ─────────────────────────────────────────────────────────────────────────────
# DocumentTable
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentTable:

    def _make(self) -> DocumentTable:
        return DocumentTable(
            table_id   = DocumentTable.make_id("doc1", 1, 0),
            caption    = "Sales Data",
            headers    = ("Month", "Revenue", "Units"),
            rows       = (("Jan", "1000", "50"), ("Feb", "1200", "60")),
            row_count  = 2,
            col_count  = 3,
            page       = 1,
            section_id = "sec1",
            col_types  = ("str", "float", "int"),
        )

    def test_construction(self):
        t = self._make()
        assert t.col_count == 3
        assert t.row_count == 2
        assert t.headers[0] == "Month"

    def test_immutability(self):
        t = self._make()
        with pytest.raises((AttributeError, TypeError)):
            t.caption = "Changed"  # type: ignore[misc]

    def test_to_dict_keys(self):
        d = self._make().to_dict()
        for key in ("table_id", "caption", "headers", "row_count", "col_count",
                    "page", "col_types", "rows"):
            assert key in d

    def test_make_id_deterministic(self):
        id1 = DocumentTable.make_id("doc1", 1, 0)
        id2 = DocumentTable.make_id("doc1", 1, 0)
        assert id1 == id2
        assert len(id1) == 12


# ─────────────────────────────────────────────────────────────────────────────
# DocumentImage
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentImage:

    def _make(self) -> DocumentImage:
        return DocumentImage(
            image_id   = DocumentImage.make_id("doc1", 1, 0),
            caption    = "Figure 1: Sales chart",
            alt_text   = "bar chart of sales",
            page       = 1,
            position   = "block",
            width      = 640,
            height     = 480,
            reference  = "images/sales.png",
            section_id = "sec1",
        )

    def test_construction(self):
        img = self._make()
        assert img.width == 640
        assert img.position == "block"

    def test_immutability(self):
        img = self._make()
        with pytest.raises((AttributeError, TypeError)):
            img.caption = "Changed"  # type: ignore[misc]

    def test_to_dict_keys(self):
        d = self._make().to_dict()
        for key in ("image_id", "caption", "alt_text", "page", "position",
                    "width", "height", "reference", "section_id"):
            assert key in d

    def test_reference_truncated(self):
        long_ref = "x" * 600
        img = DocumentImage(
            image_id="i", caption="", alt_text="", page=-1,
            position="inline", width=-1, height=-1,
            reference=long_ref, section_id="",
        )
        assert len(img.to_dict()["reference"]) <= 200


# ─────────────────────────────────────────────────────────────────────────────
# DocumentCitation
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentCitation:

    def _make(self) -> DocumentCitation:
        return DocumentCitation(
            citation_id = DocumentCitation.make_id("doc1", "sec1"),
            source_path = "/path/to/doc.pdf",
            page        = 3,
            offset      = 1024,
            length      = 512,
            section_id  = "sec1",
            reference   = "file:///path/to/doc.pdf#page=3&offset=1024",
        )

    def test_construction(self):
        c = self._make()
        assert c.page == 3
        assert c.offset == 1024

    def test_immutability(self):
        c = self._make()
        with pytest.raises((AttributeError, TypeError)):
            c.page = 5  # type: ignore[misc]

    def test_to_dict_keys(self):
        d = self._make().to_dict()
        for key in ("citation_id", "source_path", "page", "offset",
                    "length", "section_id", "reference"):
            assert key in d

    def test_make_id_deterministic(self):
        id1 = DocumentCitation.make_id("doc1", "sec1")
        id2 = DocumentCitation.make_id("doc1", "sec1")
        id3 = DocumentCitation.make_id("doc1", "sec2")
        assert id1 == id2
        assert id1 != id3


# ─────────────────────────────────────────────────────────────────────────────
# DocumentChunk
# ─────────────────────────────────────────────────────────────────────────────

class TestDocumentChunk:

    def _make(self, is_table=False, is_code=False, is_list=False) -> DocumentChunk:
        content = "This is chunk content for testing."
        return DocumentChunk(
            chunk_id      = DocumentChunk.make_id("doc1", "sec1", 0),
            document_id   = "doc1",
            section_id    = "sec1",
            section_title = "Introduction",
            content       = content,
            page          = 1,
            chunk_index   = 0,
            token_count   = len(content) // 4,
            is_table      = is_table,
            is_code       = is_code,
            is_list       = is_list,
            citation      = "file:///doc.pdf#page=1",
        )

    def test_construction(self):
        ch = self._make()
        assert ch.chunk_index == 0
        assert ch.token_count > 0
        assert not ch.is_table
        assert not ch.is_code
        assert not ch.is_list

    def test_table_flag(self):
        ch = self._make(is_table=True)
        assert ch.is_table

    def test_immutability(self):
        ch = self._make()
        with pytest.raises((AttributeError, TypeError)):
            ch.content = "Changed"  # type: ignore[misc]

    def test_to_dict_keys(self):
        d = self._make().to_dict()
        for key in ("chunk_id", "document_id", "section_id", "section_title",
                    "content", "page", "chunk_index", "token_count",
                    "is_table", "is_code", "is_list", "citation"):
            assert key in d

    def test_make_id_deterministic(self):
        id1 = DocumentChunk.make_id("doc1", "sec1", 0)
        id2 = DocumentChunk.make_id("doc1", "sec1", 0)
        id3 = DocumentChunk.make_id("doc1", "sec1", 1)
        assert id1 == id2
        assert id1 != id3


# ─────────────────────────────────────────────────────────────────────────────
# Document
# ─────────────────────────────────────────────────────────────────────────────

class TestDocument:

    def _make_section(self, i=0) -> DocumentSection:
        sid = DocumentSection.make_id("d1", f"Section{i}", i * 100)
        return DocumentSection(
            section_id=sid, title=f"Section {i}", level=1,
            content=f"Content of section {i}",
            start_offset=i * 100, end_offset=i * 100 + 50,
            page=1, parent_id="",
        )

    def _make_doc(self) -> Document:
        sec = self._make_section(0)
        chunk = DocumentChunk(
            chunk_id="c1", document_id="d1", section_id=sec.section_id,
            section_title=sec.title, content=sec.content,
            page=1, chunk_index=0, token_count=10,
            is_table=False, is_code=False, is_list=False,
            citation="file:///doc.txt",
        )
        return Document(
            document_id="d1", title="Test Doc", author="Alice",
            subject="Testing", creation_date="2024-01-01",
            modified_date="2024-06-01", language="en",
            page_count=-1, mime_type="text/plain", fmt="txt",
            sections=(sec,), tables=(), images=(), citations=(),
            chunks=(chunk,),
            metadata={"parser_version": "1.0"},
            content_hash="abc123",
        )

    def test_construction(self):
        doc = self._make_doc()
        assert doc.title == "Test Doc"
        assert doc.section_count == 1
        assert doc.chunk_count == 1

    def test_immutability(self):
        doc = self._make_doc()
        with pytest.raises((AttributeError, TypeError)):
            doc.title = "Changed"  # type: ignore[misc]

    def test_sections_tuple(self):
        doc = self._make_doc()
        assert isinstance(doc.sections, tuple)

    def test_full_text(self):
        doc = self._make_doc()
        assert "Content of section" in doc.full_text

    def test_is_not_empty(self):
        doc = self._make_doc()
        assert not doc.is_empty

    def test_empty_factory(self):
        doc = Document.empty(title="empty.txt", fmt="txt")
        assert doc.is_empty
        assert doc.title == "empty.txt"
        assert doc.sections == ()
        assert doc.chunks == ()

    def test_to_dict_keys(self):
        doc = self._make_doc()
        d = doc.to_dict()
        for key in ("document_id", "title", "author", "section_count",
                    "table_count", "chunk_count", "content_hash"):
            assert key in d

    def test_to_dict_full_has_sections(self):
        doc = self._make_doc()
        d = doc.to_dict_full()
        assert "sections" in d
        assert "chunks" in d
        assert len(d["sections"]) == 1

    def test_make_id_12_chars(self):
        id1 = Document.make_id()
        id2 = Document.make_id()
        assert len(id1) == 12
        assert id1 != id2   # UUIDs are unique

    def test_metadata_is_dict(self):
        doc = self._make_doc()
        assert isinstance(doc.metadata, dict)
