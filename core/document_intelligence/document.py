"""
core/document_intelligence/document.py
========================================
Immutable Document object and all sub-objects produced by the
Document Intelligence Engine.

All classes are frozen dataclasses — no mutation after construction.
to_dict() on every class produces a JSON-serialisable dict.

Design rules
------------
* No I/O, no network, no LLM, no provider references.
* No secrets or credentials in any field.
* Every sub-object has its own to_dict() and make_id().
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional, Tuple

__all__ = [
    "DocumentSection",
    "DocumentTable",
    "DocumentImage",
    "DocumentCitation",
    "DocumentChunk",
    "Document",
]


# ─────────────────────────────────────────────────────────────────────────────
# DocumentSection
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DocumentSection:
    """
    A single section within a document.

    Attributes
    ----------
    section_id   : deterministic hash of (document_id + title + start_offset)
    title        : heading text, or "" for body sections
    level        : heading level (1=H1, 2=H2 … 6=H6, 0=body)
    content      : full text content of the section
    start_offset : character offset from document start
    end_offset   : character offset to section end
    page         : 1-based page number, -1 if not applicable
    parent_id    : section_id of the parent section, or "" for top-level
    """
    section_id:   str
    title:        str
    level:        int
    content:      str
    start_offset: int
    end_offset:   int
    page:         int
    parent_id:    str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "section_id":   self.section_id,
            "title":        self.title,
            "level":        self.level,
            "content":      self.content[:500],   # truncated for safety
            "start_offset": self.start_offset,
            "end_offset":   self.end_offset,
            "page":         self.page,
            "parent_id":    self.parent_id,
        }

    @staticmethod
    def make_id(doc_id: str, title: str, offset: int) -> str:
        raw = f"{doc_id}:{title}:{offset}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


# ─────────────────────────────────────────────────────────────────────────────
# DocumentTable
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DocumentTable:
    """
    A table extracted from a document.

    Attributes
    ----------
    table_id    : deterministic id
    caption     : table title/caption, or ""
    headers     : column header names (may be empty if no header row detected)
    rows        : tuple of rows; each row is a tuple of cell strings
    row_count   : number of data rows (excluding header)
    col_count   : number of columns
    page        : 1-based page number, -1 if not applicable
    section_id  : id of the section this table belongs to
    col_types   : inferred column types ("str", "int", "float", "date", "bool")
    """
    table_id:   str
    caption:    str
    headers:    Tuple[str, ...]
    rows:       Tuple[Tuple[str, ...], ...]
    row_count:  int
    col_count:  int
    page:       int
    section_id: str
    col_types:  Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "table_id":  self.table_id,
            "caption":   self.caption,
            "headers":   list(self.headers),
            "row_count": self.row_count,
            "col_count": self.col_count,
            "page":      self.page,
            "col_types": list(self.col_types),
            "rows":      [list(r) for r in self.rows[:5]],  # sample only
        }

    @staticmethod
    def make_id(doc_id: str, page: int, index: int) -> str:
        raw = f"{doc_id}:table:{page}:{index}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


# ─────────────────────────────────────────────────────────────────────────────
# DocumentImage
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DocumentImage:
    """
    An image reference extracted from a document.

    Note: Phase 11 extracts references only — no image understanding.
    Image understanding arrives in a later phase.

    Attributes
    ----------
    image_id    : deterministic id
    caption     : figure caption or alt text, or ""
    alt_text    : alt attribute text (HTML), or ""
    page        : 1-based page number, -1 if not applicable
    position    : "inline" | "block" | "float" | "unknown"
    width       : pixel width if available, -1 otherwise
    height      : pixel height if available, -1 otherwise
    reference   : src URL or embedded reference string
    section_id  : id of the containing section
    """
    image_id:   str
    caption:    str
    alt_text:   str
    page:       int
    position:   str
    width:      int
    height:     int
    reference:  str
    section_id: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "image_id":  self.image_id,
            "caption":   self.caption,
            "alt_text":  self.alt_text,
            "page":      self.page,
            "position":  self.position,
            "width":     self.width,
            "height":    self.height,
            "reference": self.reference[:200],
            "section_id": self.section_id,
        }

    @staticmethod
    def make_id(doc_id: str, page: int, index: int) -> str:
        raw = f"{doc_id}:image:{page}:{index}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


# ─────────────────────────────────────────────────────────────────────────────
# DocumentCitation
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DocumentCitation:
    """
    A precise citation record for a piece of extracted content.

    Every section and chunk carries a citation so that downstream
    systems can trace evidence back to its exact document location.

    Attributes
    ----------
    citation_id : deterministic id
    source_path : absolute file path or URI
    page        : 1-based page number, -1 if not applicable
    offset      : character offset within the document
    length      : character length of the cited passage
    section_id  : id of the section this citation is for
    reference   : full URI-style reference string (file://path#page=N&offset=M)
    """
    citation_id: str
    source_path: str
    page:        int
    offset:      int
    length:      int
    section_id:  str
    reference:   str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "citation_id": self.citation_id,
            "source_path": self.source_path,
            "page":        self.page,
            "offset":      self.offset,
            "length":      self.length,
            "section_id":  self.section_id,
            "reference":   self.reference,
        }

    @staticmethod
    def make_id(doc_id: str, section_id: str) -> str:
        raw = f"{doc_id}:citation:{section_id}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


# ─────────────────────────────────────────────────────────────────────────────
# DocumentChunk
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class DocumentChunk:
    """
    A deterministic chunk of document content for downstream processing.

    Chunking rules
    --------------
    * Tables, code blocks and lists are never split across chunks.
    * chunk_id is deterministic: hash(document_id + section_id + chunk_index).
    * token_count is estimated as len(content) // 4.

    Attributes
    ----------
    chunk_id      : deterministic id
    document_id   : parent document id
    section_id    : parent section id
    section_title : parent section title
    content       : chunk text
    page          : 1-based page number, -1 if not applicable
    chunk_index   : 0-based index within the document
    token_count   : estimated token count
    is_table      : True if this chunk contains a table
    is_code       : True if this chunk contains a code block
    is_list       : True if this chunk contains a list
    citation      : full URI-style reference string
    """
    chunk_id:      str
    document_id:   str
    section_id:    str
    section_title: str
    content:       str
    page:          int
    chunk_index:   int
    token_count:   int
    is_table:      bool
    is_code:       bool
    is_list:       bool
    citation:      str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chunk_id":      self.chunk_id,
            "document_id":   self.document_id,
            "section_id":    self.section_id,
            "section_title": self.section_title,
            "content":       self.content[:300],
            "page":          self.page,
            "chunk_index":   self.chunk_index,
            "token_count":   self.token_count,
            "is_table":      self.is_table,
            "is_code":       self.is_code,
            "is_list":       self.is_list,
            "citation":      self.citation,
        }

    @staticmethod
    def make_id(document_id: str, section_id: str, chunk_index: int) -> str:
        raw = f"{document_id}:{section_id}:{chunk_index}"
        return hashlib.sha256(raw.encode()).hexdigest()[:12]


# ─────────────────────────────────────────────────────────────────────────────
# Document
# ─────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Document:
    """
    Immutable, fully-structured representation of a parsed document.

    Produced by DocumentIntelligenceEngine.process().
    Consumed by DocumentToEvidenceAdapter.convert() to produce EvidenceItems.

    Attributes
    ----------
    document_id   : 12-char UUID-based identifier
    title         : document title (from metadata or filename)
    author        : document author, or ""
    subject       : document subject/description, or ""
    creation_date : ISO-8601 date string, or ""
    modified_date : ISO-8601 date string, or ""
    language      : detected language code ("en", "unknown", etc.)
    page_count    : number of pages (-1 if not applicable)
    mime_type     : MIME type string
    fmt           : DocumentFormat enum value
    sections      : tuple of DocumentSection (ordered, top-level first)
    tables        : tuple of DocumentTable
    images        : tuple of DocumentImage
    citations     : tuple of DocumentCitation
    chunks        : tuple of DocumentChunk (ordered by chunk_index)
    metadata      : encoding, hash, file size, parser_version, etc.
    content_hash  : SHA-256[:16] of first 8KB of raw content
    """
    document_id:   str
    title:         str
    author:        str
    subject:       str
    creation_date: str
    modified_date: str
    language:      str
    page_count:    int
    mime_type:     str
    fmt:           str       # DocumentFormat.value (str enum)
    sections:      Tuple["DocumentSection", ...]
    tables:        Tuple["DocumentTable", ...]
    images:        Tuple["DocumentImage", ...]
    citations:     Tuple["DocumentCitation", ...]
    chunks:        Tuple["DocumentChunk", ...]
    metadata:      Dict[str, Any]
    content_hash:  str

    def __post_init__(self) -> None:
        # Freeze all mutable containers
        object.__setattr__(self, "sections",  tuple(self.sections))
        object.__setattr__(self, "tables",    tuple(self.tables))
        object.__setattr__(self, "images",    tuple(self.images))
        object.__setattr__(self, "citations", tuple(self.citations))
        object.__setattr__(self, "chunks",    tuple(self.chunks))
        object.__setattr__(self, "metadata",  dict(self.metadata))

    # ── Derived properties ────────────────────────────────────────────────────

    @property
    def section_count(self) -> int:
        return len(self.sections)

    @property
    def table_count(self) -> int:
        return len(self.tables)

    @property
    def image_count(self) -> int:
        return len(self.images)

    @property
    def chunk_count(self) -> int:
        return len(self.chunks)

    @property
    def full_text(self) -> str:
        """Concatenation of all section content."""
        return "\n\n".join(s.content for s in self.sections if s.content)

    @property
    def is_empty(self) -> bool:
        return not self.sections and not self.tables and not self.chunks

    # ── Serialisation ─────────────────────────────────────────────────────────

    def to_dict(self) -> Dict[str, Any]:
        return {
            "document_id":   self.document_id,
            "title":         self.title,
            "author":        self.author,
            "subject":       self.subject,
            "creation_date": self.creation_date,
            "modified_date": self.modified_date,
            "language":      self.language,
            "page_count":    self.page_count,
            "mime_type":     self.mime_type,
            "fmt":           self.fmt,
            "section_count": self.section_count,
            "table_count":   self.table_count,
            "image_count":   self.image_count,
            "chunk_count":   self.chunk_count,
            "content_hash":  self.content_hash,
            "metadata":      self.metadata,
        }

    def to_dict_full(self) -> Dict[str, Any]:
        """Full serialisation including all sub-objects."""
        d = self.to_dict()
        d["sections"]  = [s.to_dict() for s in self.sections]
        d["tables"]    = [t.to_dict() for t in self.tables]
        d["images"]    = [i.to_dict() for i in self.images]
        d["citations"] = [c.to_dict() for c in self.citations]
        d["chunks"]    = [ch.to_dict() for ch in self.chunks]
        return d

    # ── Factory ───────────────────────────────────────────────────────────────

    @staticmethod
    def make_id() -> str:
        return str(uuid.uuid4())[:12]

    @staticmethod
    def empty(title: str = "", fmt: str = "unknown") -> "Document":
        """Return a minimal empty Document for error cases."""
        return Document(
            document_id   = Document.make_id(),
            title         = title,
            author        = "",
            subject       = "",
            creation_date = "",
            modified_date = "",
            language      = "unknown",
            page_count    = -1,
            mime_type     = "application/octet-stream",
            fmt           = fmt,
            sections      = (),
            tables        = (),
            images        = (),
            citations     = (),
            chunks        = (),
            metadata      = {"parser_version": "1.0", "empty": True},
            content_hash  = "",
        )
