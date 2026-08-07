"""
core/document_intelligence/engine.py
======================================
DocumentIntelligenceEngine — main entry point for Phase 11.

Pipeline
--------
1. Security checks (size, extension)
2. Read raw bytes
3. FormatDetector  → detect format + extract text
4. LayoutAnalyzer  → normalize text, detect page breaks
5. MetadataExtractor → title, author, dates, hash, language
6. StructureParser → sections + heading hierarchy
7. TableExtractor  → structured tables (per format)
8. ImageExtractor  → image references (per format)
9. CitationExtractor → one citation per section
10. DocumentChunker → deterministic chunks
11. Assemble Document (immutable)
12. Update DocumentMetrics

Design rules
------------
* Never raises — returns Document.empty() on any error.
* No LLM, no provider references.
* Stdlib only (no pypdf, no lxml, no BeautifulSoup).
* Deterministic: same file → same Document always.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.document_intelligence.defaults  import (
    DocumentFormat,
    DIE_PARSER_VERSION,
    DEFAULT_CHUNK_SIZE,
    DEFAULT_CHUNK_OVERLAP,
    DEFAULT_MAX_FILE_SIZE_MB,
    DEFAULT_MAX_PAGES,
    MAX_SAFE_FILE_SIZE_MB,
    FORMAT_CAPABILITIES,
    mime_for_extension,
    SUPPORTED_EXTENSIONS,
)
from core.document_intelligence.document  import Document
from core.document_intelligence.extractor import FormatDetector
from core.document_intelligence.layout    import LayoutAnalyzer
from core.document_intelligence.metadata  import MetadataExtractor
from core.document_intelligence.structure import StructureParser
from core.document_intelligence.tables    import TableExtractor
from core.document_intelligence.images    import ImageExtractor
from core.document_intelligence.citations import CitationExtractor
from core.document_intelligence.chunking  import DocumentChunker
from core.document_intelligence.metrics   import DocumentMetrics

__all__ = ["DocumentIntelligenceEngine"]

_log = logging.getLogger("orbit.document_intelligence.engine")


class DocumentIntelligenceEngine:
    """
    Transforms a local file into a structured, immutable Document.

    Usage
    -----
    >>> engine = DocumentIntelligenceEngine(config={...})
    >>> doc = engine.process(path)

    Configuration keys (from document_intelligence section)
    -------------------------------------------------------
    enabled             : bool     — master switch (default True)
    max_file_size_mb    : int      — reject files larger than this (default 50)
    max_pages           : int      — cap processing at this page count (default 500)
    chunk_size          : int      — target chunk size in chars (default 1000)
    chunk_overlap       : int      — overlap in chars (default 100)
    extract_images      : bool     — run ImageExtractor (default True)
    extract_tables      : bool     — run TableExtractor (default True)
    extract_citations   : bool     — run CitationExtractor (default True)
    supported_formats   : list[str] — override supported extensions
    """

    def __init__(self, config: Optional[Dict[str, Any]] = None) -> None:
        cfg = config or {}
        self._enabled          = bool(cfg.get("enabled", True))
        self._max_file_size_mb = int(cfg.get("max_file_size_mb", DEFAULT_MAX_FILE_SIZE_MB))
        self._max_pages        = int(cfg.get("max_pages", DEFAULT_MAX_PAGES))
        self._extract_images   = bool(cfg.get("extract_images", True))
        self._extract_tables   = bool(cfg.get("extract_tables", True))
        self._extract_citations = bool(cfg.get("extract_citations", True))

        chunk_size    = int(cfg.get("chunk_size",    DEFAULT_CHUNK_SIZE))
        chunk_overlap = int(cfg.get("chunk_overlap", DEFAULT_CHUNK_OVERLAP))

        # Cap at hard security ceiling
        self._max_file_size_mb = min(self._max_file_size_mb, MAX_SAFE_FILE_SIZE_MB)

        # Pipeline stages
        self._detector   = FormatDetector()
        self._layout     = LayoutAnalyzer()
        self._meta       = MetadataExtractor()
        self._structure  = StructureParser()
        self._tables     = TableExtractor()
        self._images     = ImageExtractor()
        self._citations  = CitationExtractor()
        self._chunker    = DocumentChunker(chunk_size=chunk_size, overlap=chunk_overlap)

        # Metrics
        self._metrics    = DocumentMetrics()

        _log.info(
            "[DIE] DocumentIntelligenceEngine initialised  enabled=%s  "
            "max_file_size=%dMB  chunk_size=%d  chunk_overlap=%d",
            self._enabled, self._max_file_size_mb, chunk_size, chunk_overlap,
        )

    # ── Properties ────────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def metrics(self) -> DocumentMetrics:
        return self._metrics

    # ── Public API ─────────────────────────────────────────────────────────────

    def process(self, path: Path) -> Document:
        """
        Parse a document file and return a structured Document.

        Parameters
        ----------
        path : absolute path to the file

        Returns
        -------
        Document — never raises; returns Document.empty() on any failure.
        """
        if not self._enabled:
            _log.debug("[DIE] disabled — returning empty document for %s", path.name)
            return Document.empty(title=path.stem, fmt="unknown")

        t_start = time.perf_counter()

        try:
            doc = self._process_internal(path)
        except Exception as exc:
            _log.warning("[DIE] unexpected error processing %s: %s", path.name, exc)
            self._metrics.record_failure()
            return Document.empty(title=path.stem)

        elapsed = (time.perf_counter() - t_start) * 1000

        self._metrics.record_parse(
            fmt      = doc.fmt,
            pages    = max(0, doc.page_count),
            tables   = doc.table_count,
            images   = doc.image_count,
            sections = doc.section_count,
            chunks   = doc.chunk_count,
            time_ms  = elapsed,
        )

        _log.debug(
            "[DIE] parsed %s  fmt=%s  sections=%d  tables=%d  images=%d  "
            "chunks=%d  %.1fms",
            path.name, doc.fmt, doc.section_count, doc.table_count,
            doc.image_count, doc.chunk_count, elapsed,
        )

        return doc

    def is_supported(self, path: Path) -> bool:
        """Return True if this file can be processed."""
        return path.suffix.lower() in SUPPORTED_EXTENSIONS

    def explain(self) -> Dict[str, Any]:
        """Return a configuration and capability summary."""
        return {
            "enabled":           self._enabled,
            "max_file_size_mb":  self._max_file_size_mb,
            "max_pages":         self._max_pages,
            "extract_images":    self._extract_images,
            "extract_tables":    self._extract_tables,
            "extract_citations": self._extract_citations,
            "supported_formats": sorted(SUPPORTED_EXTENSIONS),
            "parser_version":    DIE_PARSER_VERSION,
            "metrics":           self._metrics.to_dict(),
        }

    # ── Internal pipeline ─────────────────────────────────────────────────────

    def _process_internal(self, path: Path) -> Document:
        """Run the full processing pipeline. May raise — caller catches."""
        # ── Step 0: Security checks ──────────────────────────────────────
        if not path.exists() or not path.is_file():
            _log.debug("[DIE] file not found: %s", path)
            return Document.empty(title=path.stem)

        file_size_mb = path.stat().st_size / (1024 * 1024)
        if file_size_mb > self._max_file_size_mb:
            _log.debug(
                "[DIE] file too large: %.1fMB > %dMB limit (%s)",
                file_size_mb, self._max_file_size_mb, path.name,
            )
            self._metrics.record_failure()
            return Document.empty(title=path.stem)

        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            _log.debug("[DIE] unsupported extension: %s", path.suffix)
            self._metrics.record_failure()
            return Document.empty(title=path.stem)

        # ── Step 1: Read raw bytes ───────────────────────────────────────
        raw_bytes = path.read_bytes()

        # ── Step 2: Format detection + text extraction ───────────────────
        text, fmt = self._detector.detect_and_extract(path, raw_bytes)

        if fmt == DocumentFormat.UNKNOWN:
            _log.debug("[DIE] unknown format: %s", path.name)
            self._metrics.record_failure(fmt="unknown")
            return Document.empty(title=path.stem, fmt="unknown")

        # Keep pre-normalization text for extractors that need the original
        # format (HTML table/image detection needs raw HTML, not stripped text)
        raw_text = text

        # ── Step 3: Layout normalization + page break detection ──────────
        text, page_breaks = self._layout.normalize(text, fmt, raw_bytes)

        # Page count estimate
        page_count = -1
        if fmt == DocumentFormat.PDF:
            page_count = self._layout.estimate_page_count(raw_bytes)
            if self._max_pages > 0 and page_count > self._max_pages:
                _log.debug(
                    "[DIE] page count %d exceeds limit %d — processing first %d pages",
                    page_count, self._max_pages, self._max_pages,
                )
                # Trim text to an approximation of max_pages content
                avg_chars_per_page = max(1, len(text) // max(1, page_count))
                text = text[: avg_chars_per_page * self._max_pages]

        # ── Step 4: Metadata extraction ──────────────────────────────────
        meta_result = self._meta.extract(path, raw_bytes, fmt, text)

        # Override page count from metadata if PDF
        if fmt == DocumentFormat.PDF and "pdf_page_count" in meta_result.extra:
            page_count = meta_result.extra["pdf_page_count"]

        # ── Step 5: Structure parsing ────────────────────────────────────
        doc_id   = Document.make_id()
        sections = self._structure.parse(text, fmt, doc_id, raw_bytes)

        # ── Step 6: Table extraction ─────────────────────────────────────────
        tables = []
        if self._extract_tables:
            sec_id = sections[0].section_id if sections else ""
            # HTML/CSV: use the original raw bytes (decoded) so the extractor
            # sees <table> tags and comma-separated columns (not stripped text).
            if fmt in (DocumentFormat.HTML, DocumentFormat.CSV):
                _extract_text = raw_bytes.decode("utf-8", errors="replace")
            else:
                _extract_text = text
            tables = self._tables.extract(_extract_text, fmt, doc_id, sec_id)

        # ── Step 7: Image extraction ─────────────────────────────────────────
        images = []
        if self._extract_images:
            sec_id = sections[0].section_id if sections else ""
            # HTML: use original raw bytes so <img> tags are visible.
            _img_text = raw_bytes.decode("utf-8", errors="replace") if fmt == DocumentFormat.HTML else text
            images = self._images.extract(_img_text, fmt, doc_id, sec_id)

        # ── Step 8: Citation extraction ──────────────────────────────────
        citations = []
        if self._extract_citations and sections:
            citations = self._citations.extract(sections, path, doc_id)

        # ── Step 9: Chunking ─────────────────────────────────────────────
        chunks = self._chunker.chunk(sections, doc_id, path)

        # ── Step 10: Assemble Document ───────────────────────────────────
        caps = FORMAT_CAPABILITIES.get(fmt, FORMAT_CAPABILITIES[DocumentFormat.UNKNOWN])
        metadata: Dict[str, Any] = {
            "parser_version":    DIE_PARSER_VERSION,
            "encoding":          meta_result.encoding,
            "file_size_bytes":   meta_result.file_size_bytes,
            "extraction_quality": caps.extraction_quality,
            "page_breaks":       len(page_breaks),
        }
        if meta_result.extra:
            metadata.update({k: v for k, v in meta_result.extra.items() if k != "pdf_page_count"})

        return Document(
            document_id   = doc_id,
            title         = meta_result.title or path.stem,
            author        = meta_result.author,
            subject       = meta_result.subject,
            creation_date = meta_result.creation_date,
            modified_date = meta_result.modified_date,
            language      = meta_result.language,
            page_count    = page_count,
            mime_type     = mime_for_extension(path.suffix),
            fmt           = fmt.value,
            sections      = tuple(sections),
            tables        = tuple(tables),
            images        = tuple(images),
            citations     = tuple(citations),
            chunks        = tuple(chunks),
            metadata      = metadata,
            content_hash  = meta_result.content_hash,
        )
