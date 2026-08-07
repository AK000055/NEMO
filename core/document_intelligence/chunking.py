"""
core/document_intelligence/chunking.py
========================================
DocumentChunker — deterministic document chunking.

Rules
-----
* Never split tables (is_table=True → whole table = one chunk)
* Never split code blocks (is_code=True → whole block = one chunk)
* Never split lists (is_list=True → whole list = one chunk)
* One chunk per section if section fits within max_chunk_size
* Split large sections at paragraph boundaries
* Fallback: sliding window on characters

Chunk IDs are deterministic:
  SHA-256(document_id + ":" + section_id + ":" + chunk_index)[:12]

Design rules
------------
* Stdlib only.
* No LLM, no tokenizer — token_count = len(content) // 4.
* Never raises — returns [] on any error.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import List, Optional

from core.document_intelligence.defaults import DEFAULT_CHUNK_SIZE, DEFAULT_CHUNK_OVERLAP
from core.document_intelligence.document import DocumentChunk, DocumentSection

__all__ = ["DocumentChunker"]

_log = logging.getLogger("orbit.document_intelligence.chunking")

# Patterns that must not be split
_TABLE_MARKER  = re.compile(r"^\|.+\|$", re.MULTILINE)
_TAB_TABLE_MARKER = re.compile(r"^[^\t\n]+\t[^\t\n]+", re.MULTILINE)  # tab-separated table
_CODE_FENCE    = re.compile(r"^```", re.MULTILINE)
_LIST_ITEM     = re.compile(r"^[\s]*[-*+]\s|^[\s]*\d+\.\s", re.MULTILINE)


class DocumentChunker:
    """
    Splits document sections into DocumentChunk objects.

    Usage
    -----
    >>> chunker = DocumentChunker(chunk_size=1000, overlap=100)
    >>> chunks  = chunker.chunk(sections, document_id, path)
    """

    def __init__(
        self,
        chunk_size: int = DEFAULT_CHUNK_SIZE,
        overlap:    int = DEFAULT_CHUNK_OVERLAP,
    ) -> None:
        self._chunk_size = max(200, chunk_size)
        self._overlap    = max(0, min(overlap, chunk_size // 2))

    def chunk(
        self,
        sections:    List[DocumentSection],
        document_id: str,
        path:        Optional[Path] = None,
    ) -> List[DocumentChunk]:
        """
        Generate all chunks for a document.

        Parameters
        ----------
        sections    : ordered list of DocumentSections
        document_id : parent document id
        path        : source file path (for citation building)

        Returns
        -------
        Ordered list of DocumentChunk.
        """
        if not sections:
            return []

        chunks: List[DocumentChunk] = []
        source_path = str(path) if path else ""

        try:
            chunk_index = 0
            for section in sections:
                new_chunks = self._chunk_section(
                    section, document_id, source_path, chunk_index
                )
                chunks.extend(new_chunks)
                chunk_index += len(new_chunks)
        except Exception as exc:
            _log.debug("[CHUNK] chunking failed: %s", exc)

        return chunks

    # ── Section chunking ──────────────────────────────────────────────────────

    def _chunk_section(
        self,
        section:      DocumentSection,
        document_id:  str,
        source_path:  str,
        start_index:  int,
    ) -> List[DocumentChunk]:
        """
        Chunk a single section.

        Strategy
        1. If section is a table/code/list → one chunk (no split)
        2. If section content ≤ chunk_size → one chunk
        3. Else → paragraph-boundary split
        4. Fallback → character sliding window
        """
        content = section.content
        if not content:
            return []

        is_table = (
            (bool(_TABLE_MARKER.search(content)) and "|" in content)
            or (bool(_TAB_TABLE_MARKER.search(content)) and "\t" in content and "\n" in content)
        )
        is_code  = "```" in content or ("    " in content and "\ndef " in content)
        is_list  = bool(_LIST_ITEM.search(content))

        # Rule: never split structural elements
        if is_table or is_code or is_list:
            return [self._make_chunk(
                document_id, section, content, start_index, source_path,
                is_table=is_table, is_code=is_code, is_list=is_list,
            )]

        # Fits in one chunk
        if len(content) <= self._chunk_size:
            return [self._make_chunk(
                document_id, section, content, start_index, source_path,
            )]

        # Paragraph-boundary split
        return self._split_by_paragraphs(
            document_id, section, content, start_index, source_path,
        )

    def _split_by_paragraphs(
        self,
        document_id:  str,
        section:      DocumentSection,
        content:      str,
        start_index:  int,
        source_path:  str,
    ) -> List[DocumentChunk]:
        """
        Split content on paragraph boundaries (double newline).

        Merges small paragraphs until the chunk size is reached.
        Adds overlap from the end of the previous chunk.
        """
        paragraphs = re.split(r"\n{2,}", content)
        if not paragraphs:
            return []

        chunks: List[DocumentChunk] = []
        buf    = ""
        prev_tail = ""   # for overlap
        idx    = start_index

        for para in paragraphs:
            para = para.strip()
            if not para:
                continue

            candidate = (buf + "\n\n" + para).strip() if buf else para

            if len(candidate) <= self._chunk_size:
                buf = candidate
            else:
                # Flush buf
                if buf:
                    flush = (prev_tail + "\n\n" + buf).strip() if prev_tail else buf
                    chunks.append(self._make_chunk(document_id, section, flush, idx, source_path))
                    # Record tail for overlap
                    prev_tail = buf[-self._overlap:] if self._overlap else ""
                    idx += 1
                # Para itself may be larger than chunk_size → sliding window
                if len(para) > self._chunk_size:
                    sub = self._sliding_window(para, document_id, section, idx, source_path, prev_tail)
                    chunks.extend(sub)
                    idx += len(sub)
                    prev_tail = para[-self._overlap:] if self._overlap else ""
                    buf = ""
                else:
                    buf = para

        if buf:
            flush = (prev_tail + "\n\n" + buf).strip() if prev_tail else buf
            chunks.append(self._make_chunk(document_id, section, flush, idx, source_path))

        return chunks if chunks else [
            self._make_chunk(document_id, section, content[:self._chunk_size], start_index, source_path)
        ]

    def _sliding_window(
        self,
        text:        str,
        document_id: str,
        section:     DocumentSection,
        start_index: int,
        source_path: str,
        prev_tail:   str = "",
    ) -> List[DocumentChunk]:
        """Character sliding window for paragraphs larger than chunk_size."""
        chunks: List[DocumentChunk] = []
        step   = self._chunk_size - self._overlap
        pos    = 0
        idx    = start_index
        while pos < len(text):
            end     = min(pos + self._chunk_size, len(text))
            snippet = text[pos:end]
            if pos == 0 and prev_tail:
                snippet = (prev_tail + " " + snippet).strip()
            chunks.append(self._make_chunk(document_id, section, snippet, idx, source_path))
            idx += 1
            pos += step
            if pos >= len(text):
                break
        return chunks

    # ── Factory ───────────────────────────────────────────────────────────────

    def _make_chunk(
        self,
        document_id: str,
        section:     DocumentSection,
        content:     str,
        chunk_index: int,
        source_path: str,
        is_table:    bool = False,
        is_code:     bool = False,
        is_list:     bool = False,
    ) -> DocumentChunk:
        cid     = DocumentChunk.make_id(document_id, section.section_id, chunk_index)
        tok_cnt = max(1, len(content) // 4)
        page    = section.page
        ref     = _make_reference(source_path, page, section.start_offset)

        return DocumentChunk(
            chunk_id      = cid,
            document_id   = document_id,
            section_id    = section.section_id,
            section_title = section.title,
            content       = content,
            page          = page,
            chunk_index   = chunk_index,
            token_count   = tok_cnt,
            is_table      = is_table,
            is_code       = is_code,
            is_list       = is_list,
            citation      = ref,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _make_reference(source_path: str, page: int, offset: int) -> str:
    base = f"file:///{source_path.lstrip('/').lstrip('\\')}"
    parts = []
    if page != -1:
        parts.append(f"page={page}")
    if offset > 0:
        parts.append(f"offset={offset}")
    return f"{base}#{'&'.join(parts)}" if parts else base
