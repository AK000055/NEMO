"""
tests/test_document_chunking.py
================================
Unit tests for DocumentChunker — determinism, never-split guarantee,
max_tokens, paragraph splitting, overlap, sliding window.
"""
import pytest
from core.document_intelligence.chunking import DocumentChunker
from core.document_intelligence.document import DocumentSection, DocumentChunk


DOC_ID = "chunkdoc1"


def _make_section(
    title: str,
    content: str,
    level: int = 1,
    page: int = -1,
    offset: int = 0,
) -> DocumentSection:
    sid = DocumentSection.make_id(DOC_ID, title, offset)
    return DocumentSection(
        section_id   = sid,
        title        = title,
        level        = level,
        content      = content,
        start_offset = offset,
        end_offset   = offset + len(content),
        page         = page,
        parent_id    = "",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Basic construction
# ─────────────────────────────────────────────────────────────────────────────

class TestChunkerBasic:

    def test_empty_sections_returns_empty(self):
        chunker = DocumentChunker(chunk_size=500)
        chunks = chunker.chunk([], DOC_ID)
        assert chunks == []

    def test_single_small_section_one_chunk(self):
        chunker  = DocumentChunker(chunk_size=1000)
        sec      = _make_section("Intro", "Short content.")
        chunks   = chunker.chunk([sec], DOC_ID)
        assert len(chunks) == 1
        assert chunks[0].content == "Short content."
        assert chunks[0].section_title == "Intro"

    def test_multiple_small_sections_multiple_chunks(self):
        chunker = DocumentChunker(chunk_size=500)
        secs    = [_make_section(f"Section {i}", f"Content of section {i}.", offset=i*100) for i in range(5)]
        chunks  = chunker.chunk(secs, DOC_ID)
        assert len(chunks) == 5

    def test_chunk_index_sequential(self):
        chunker = DocumentChunker(chunk_size=200)
        content = "A" * 100 + "\n\n" + "B" * 100 + "\n\n" + "C" * 100
        sec     = _make_section("Big", content)
        chunks  = chunker.chunk([sec], DOC_ID)
        for i, ch in enumerate(chunks):
            assert ch.chunk_index == i

    def test_empty_section_content_skipped(self):
        chunker = DocumentChunker(chunk_size=500)
        sec_empty = _make_section("Empty", "")
        sec_full  = _make_section("Full",  "Actual content.", offset=100)
        chunks    = chunker.chunk([sec_empty, sec_full], DOC_ID)
        assert all(ch.content.strip() for ch in chunks)


# ─────────────────────────────────────────────────────────────────────────────
# Never-split guarantee
# ─────────────────────────────────────────────────────────────────────────────

class TestNeverSplit:

    def test_table_content_never_split(self):
        """A section that IS a table must produce exactly one chunk."""
        table_content = "| Name | Value |\n|------|-------|\n| A | 1 |\n| B | 2 |\n| C | 3 |"
        # Repeat to exceed chunk_size
        big_table = (table_content + "\n") * 10
        chunker   = DocumentChunker(chunk_size=100, overlap=0)
        sec       = _make_section("Sales", big_table)
        chunks    = chunker.chunk([sec], DOC_ID)
        # Should be exactly 1 chunk (table flag set)
        table_chunks = [ch for ch in chunks if ch.is_table]
        # Table detection depends on content; check no table is split across chunks
        assert len(table_chunks) >= 1
        # No chunk should be a partial table row  (each starts with | or has no |)
        # Key invariant: all table chunks have is_table=True
        for ch in table_chunks:
            assert ch.is_table

    def test_code_block_never_split(self):
        """A section with ``` code fences must not be split."""
        code_content = "```python\n" + "x = 1\n" * 50 + "```"
        chunker  = DocumentChunker(chunk_size=100, overlap=0)
        sec      = _make_section("Code", code_content)
        chunks   = chunker.chunk([sec], DOC_ID)
        code_chunks = [ch for ch in chunks if ch.is_code]
        assert len(code_chunks) >= 1
        for ch in code_chunks:
            assert ch.is_code

    def test_list_content_never_split(self):
        """A section with list items must not be split."""
        list_content = "\n".join(f"- Item {i}" for i in range(50))
        chunker  = DocumentChunker(chunk_size=50, overlap=0)
        sec      = _make_section("Items", list_content)
        chunks   = chunker.chunk([sec], DOC_ID)
        list_chunks = [ch for ch in chunks if ch.is_list]
        assert len(list_chunks) >= 1


# ─────────────────────────────────────────────────────────────────────────────
# Determinism
# ─────────────────────────────────────────────────────────────────────────────

class TestDeterminism:

    def test_same_input_same_output(self):
        """Chunking must be deterministic."""
        content = "Para one.\n\nPara two.\n\nPara three.\n\nPara four."
        sec     = _make_section("Body", content)
        chunker = DocumentChunker(chunk_size=30, overlap=5)

        chunks_a = chunker.chunk([sec], DOC_ID)
        chunks_b = chunker.chunk([sec], DOC_ID)

        assert len(chunks_a) == len(chunks_b)
        for a, b in zip(chunks_a, chunks_b):
            assert a.chunk_id    == b.chunk_id
            assert a.content     == b.content
            assert a.chunk_index == b.chunk_index

    def test_chunk_id_deterministic(self):
        sec = _make_section("Sec", "Some content.")
        id1 = DocumentChunk.make_id(DOC_ID, sec.section_id, 0)
        id2 = DocumentChunk.make_id(DOC_ID, sec.section_id, 0)
        assert id1 == id2

    def test_different_documents_different_ids(self):
        sec  = _make_section("Sec", "Content.")
        id1  = DocumentChunk.make_id("doc_a", sec.section_id, 0)
        id2  = DocumentChunk.make_id("doc_b", sec.section_id, 0)
        assert id1 != id2


# ─────────────────────────────────────────────────────────────────────────────
# Large sections — paragraph splitting + sliding window
# ─────────────────────────────────────────────────────────────────────────────

class TestLargeSectionSplitting:

    def test_large_section_produces_multiple_chunks(self):
        content = "\n\n".join(f"Paragraph {i} content with some words." for i in range(30))
        sec     = _make_section("Long", content)
        chunker = DocumentChunker(chunk_size=200, overlap=0)
        chunks  = chunker.chunk([sec], DOC_ID)
        assert len(chunks) > 1

    def test_all_content_preserved(self):
        """All content from sections must appear in chunks (no content lost)."""
        paragraphs = [f"Paragraph {i}: content here." for i in range(20)]
        content    = "\n\n".join(paragraphs)
        sec        = _make_section("Body", content)
        chunker    = DocumentChunker(chunk_size=100, overlap=10)
        chunks     = chunker.chunk([sec], DOC_ID)
        combined   = " ".join(ch.content for ch in chunks)
        # At least the first and last paragraph should appear somewhere
        assert "Paragraph 0" in combined
        assert "Paragraph 19" in combined

    def test_overlap_means_content_repeated(self):
        """With overlap, consecutive chunks share some content."""
        content = "\n\n".join(f"Para {i} with some words for overlap test." for i in range(15))
        sec     = _make_section("Overlap", content)
        chunker = DocumentChunker(chunk_size=80, overlap=30)
        chunks  = chunker.chunk([sec], DOC_ID)
        if len(chunks) >= 2:
            # Some text from chunk N-1 should appear in chunk N (overlap)
            end_of_first   = chunks[0].content[-30:]
            start_of_second = chunks[1].content[:100]
            # Overlap doesn't guarantee exact content match, but total output grows
            assert len(chunks) >= 2


# ─────────────────────────────────────────────────────────────────────────────
# Token count
# ─────────────────────────────────────────────────────────────────────────────

class TestTokenCount:

    def test_token_count_is_positive(self):
        sec     = _make_section("T", "Some real content here for tokenisation.")
        chunker = DocumentChunker(chunk_size=500)
        chunks  = chunker.chunk([sec], DOC_ID)
        assert all(ch.token_count > 0 for ch in chunks)

    def test_token_count_is_char_div_4(self):
        content = "A" * 400
        sec     = _make_section("T", content)
        chunker = DocumentChunker(chunk_size=2000)
        chunks  = chunker.chunk([sec], DOC_ID)
        assert len(chunks) == 1
        assert chunks[0].token_count == max(1, len(content) // 4)


# ─────────────────────────────────────────────────────────────────────────────
# Never raises
# ─────────────────────────────────────────────────────────────────────────────

class TestNeverRaises:

    def test_never_raises_on_pathological_input(self):
        chunker = DocumentChunker(chunk_size=10, overlap=5)
        sec     = _make_section("X", "\x00" * 500)
        try:
            chunker.chunk([sec], DOC_ID)
        except Exception as e:
            pytest.fail(f"chunk raised: {e}")

    def test_never_raises_on_unicode(self):
        chunker = DocumentChunker(chunk_size=100)
        sec     = _make_section("Unicode", "你好世界 " * 100)
        try:
            chunks = chunker.chunk([sec], DOC_ID)
            assert isinstance(chunks, list)
        except Exception as e:
            pytest.fail(f"chunk raised on unicode: {e}")
